"""Declared-files backup and restore for any test runner the launch queue serves."""
import json
import os
import stat
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from unittest import mock

from modding_harness import declared_context
from modding_harness.declared_context import DeclaredConflict, DeclaredFiles, DeclaredRetry

YAML = b"enabled: true\nperNPCCooldownSeconds: 60\neventHistoryCount: 35\n"


class DeclaredFilesCases(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.root = Path(self._folder.name).resolve()
        self.config = self.root / "live/NpcThoughts.yaml"
        self.config.parent.mkdir()
        self.config.write_bytes(YAML)
        self.plugin = self.root / "live/mods/fixture.dll"

    def tearDown(self):
        self._folder.cleanup()

    def capture(self, files=None):
        return DeclaredFiles.capture(self.root / "journal", "owner", "run-1",
                                     [self.config, self.plugin] if files is None else files)

    def test_only_the_test_wrote_everything_goes_back(self):
        context = self.capture()
        self.config.write_bytes(YAML.replace(b"true", b"false"))
        self.plugin.parent.mkdir()
        self.plugin.write_bytes(b"MZ\x00test build")
        context.seal()
        report = context.restore()
        self.assertEqual(self.config.read_bytes(), YAML)
        self.assertFalse(self.plugin.exists())
        self.assertEqual((self.root / "journal/0001.removed").read_bytes(), b"MZ\x00test build")
        self.assertEqual(report["restored"], [str(self.config)])
        self.assertEqual(report["removed"], [str(self.plugin)])
        self.assertEqual(report["left_directories"], [str(self.plugin.parent)])
        self.assertEqual(report["kept"], {})

    def test_another_sessions_edit_during_the_run_is_kept(self):
        context = self.capture([self.config])
        self.config.write_bytes(YAML.replace(b"enabled: true", b"enabled: false"))
        context.seal()
        self.config.write_bytes(self.config.read_bytes().replace(b"Seconds: 60", b"Seconds: 45"))  # mid-run edit
        report = context.restore()
        self.assertEqual(self.config.read_bytes(), YAML.replace(b"Seconds: 60", b"Seconds: 45"))
        self.assertEqual(report["merged"], [str(self.config)])

    def test_a_clash_keeps_the_live_file_and_the_original(self):
        context = self.capture([self.config])
        self.config.write_bytes(YAML.replace(b"enabled: true", b"enabled: false"))
        context.seal()
        live = YAML.replace(b"enabled: true", b"enabled: maybe")
        self.config.write_bytes(live)
        report = context.restore()
        self.assertEqual(self.config.read_bytes(), live)
        self.assertIn("same line", report["kept"][str(self.config)])
        self.assertEqual((self.root / "journal/0000.original").read_bytes(), YAML)

    def test_a_binary_file_changed_by_someone_else_is_kept(self):
        self.plugin.parent.mkdir()
        self.plugin.write_bytes(b"MZ\x00original")
        context = self.capture([self.plugin])
        self.plugin.write_bytes(b"MZ\x00test")
        context.seal()
        self.plugin.write_bytes(b"MZ\x00updated by someone else")
        report = context.restore()
        self.assertEqual(self.plugin.read_bytes(), b"MZ\x00updated by someone else")
        self.assertIn("not line-mergeable", report["kept"][str(self.plugin)])

    def test_oversized_concurrent_edit_is_kept_without_loading_the_payload(self):
        context = self.capture([self.config])
        self.config.write_bytes(b"test")
        context.seal()
        live = YAML + b"note: " + b"x" * 128
        self.config.write_bytes(live)
        with mock.patch.object(declared_context, "MAX_MERGE_BYTES", 128):
            report = context.restore()
        self.assertIn("text merge size limit", report["kept"][str(self.config)])
        self.assertEqual(self.config.read_bytes(), live)
        self.assertEqual((self.root / "journal/0000.original").read_bytes(), YAML)
        self.assertEqual((self.root / "journal/0000.published").read_bytes(), b"test")

    def test_failed_copy_during_seal_leaves_no_partial_copy_and_can_be_retried(self):
        context = self.capture([self.config])
        self.config.write_bytes(b"test")

        def partial_copy(source, part):
            part.write_bytes(b"partial")
            raise OSError("disk full")

        with mock.patch.object(declared_context.durable, "copy_verified", partial_copy):
            with self.assertRaisesRegex(OSError, "disk full"):
                context.seal()
        self.assertEqual({p.name for p in context.folder.iterdir()}, {"manifest.json", "0000.original"})
        context.seal()
        self.assertEqual(context.restore()["restored"], [str(self.config)])
        self.assertEqual(self.config.read_bytes(), YAML)

    def test_growing_source_cannot_extend_the_copy(self):
        source = self.config
        target = self.root / "partial"
        starting_size = source.stat().st_size
        identity = declared_context.durable.identity

        def grow_after_stat(path):
            before = identity(path)
            with source.open("ab") as stream:
                stream.write(b"late append")
            return before

        with mock.patch.object(declared_context.durable, "identity", grow_after_stat):
            with self.assertRaisesRegex(OSError, "file grew"):
                declared_context.durable.copy_verified(source, target)
        self.assertEqual(target.stat().st_size, starting_size)

    def test_same_size_live_edit_during_the_final_hash_is_kept(self):
        context = self.capture([self.config])
        candidate = b"t" * (declared_context.durable.CHUNK + 1)
        self.config.write_bytes(candidate)
        context.seal()
        chunks = declared_context.durable._chunks
        reads = 0

        def change_already_hashed_prefix(stream, size, deadline):
            nonlocal reads
            if Path(stream.name) == self.config:
                reads += 1
            for index, block in enumerate(chunks(stream, size, deadline)):
                yield block
                if Path(stream.name) == self.config and reads == 2 and index == 0:
                    with self.config.open("r+b") as live:
                        live.write(b"x")
                    info = self.config.stat()
                    os.utime(self.config, ns=(info.st_atime_ns, info.st_mtime_ns + 1000000000))

        with mock.patch.object(declared_context.durable, "_chunks", change_already_hashed_prefix):
            with self.assertRaisesRegex(declared_context.DeclaredRetry, "changed while being checked"):
                context.restore()                                    # the next try sees what the file holds then
            self.assertEqual(self.config.read_bytes(), b"x" + candidate[1:])
            reads = 9
            report = context.restore(give_up=True)
        self.assertTrue(report["merged"] or report["kept"] or report["restored"], report)

    def test_backup_changed_during_restore_is_never_installed(self):
        context = self.capture([self.config])
        self.config.write_bytes(b"test")
        context.seal()
        copy_verified = declared_context.durable.copy_verified

        def changed_copy(source, part):
            source.write_bytes(b"damaged")
            return copy_verified(source, part)

        with mock.patch.object(declared_context.durable, "copy_verified", changed_copy):
            report = context.restore()
        self.assertIn("changed while being preserved", report["kept"][str(self.config)])
        self.assertEqual(self.config.read_bytes(), b"test")
        self.assertEqual(list(self.config.parent.glob(".*.restore-*")), [])

    def test_a_file_above_64_mib_is_kept_and_put_back(self):
        """Until streaming, 64 MiB was the most a declared file could have, and the run was refused (#53)."""
        big, size = self.root / "live/large.bin", 65 * 1024**2
        with big.open("wb") as stream:
            stream.write(b"original")
            stream.truncate(size)
        before = declared_context.durable.digest(big)
        context = self.capture([big])
        with big.open("r+b") as stream:
            stream.write(b"the test")
        context.seal()
        self.assertEqual(context.restore()["restored"], [str(big)])
        self.assertEqual((big.stat().st_size, declared_context.durable.digest(big)), (size, before))

    def test_a_journal_the_code_before_streaming_wrote_is_restored(self):
        """An update between a run and its restore must not strand the run's files. The layout is that of core 6d11bb7."""
        test, folder, name = YAML.replace(b"true", b"false"), self.root / "journal", str(self.config)
        self.config.write_bytes(test)
        folder.mkdir()
        (folder / "0000.original").write_bytes(YAML)
        (folder / "0000.published").write_bytes(test)
        (folder / "manifest.json").write_text(json.dumps({"files": [{"original": sha256(YAML).hexdigest(), "path": name}],
                                                          "owner": "owner", "run": "run-1", "version": 1}) + "\n")
        (folder / "sealed.json").write_text(json.dumps({"files": [{"path": name, "published": sha256(test).hexdigest()}]}) + "\n")
        self.assertEqual(DeclaredFiles(folder).restore()["restored"], [name])
        self.assertEqual(self.config.read_bytes(), YAML)

    def test_untouched_files_are_left_alone(self):
        context = self.capture()
        context.seal()
        report = context.restore()
        self.assertEqual(sorted(report["unchanged"]), sorted([str(self.config), str(self.plugin)]))
        self.assertEqual(self.config.read_bytes(), YAML)

    def test_no_seal_means_the_game_never_ran_and_originals_go_back(self):
        context = self.capture([self.config])
        self.config.write_bytes(b"half-staged")
        report = context.restore()
        self.assertFalse(report["sealed"])
        self.assertEqual(self.config.read_bytes(), YAML)
        # Review B4: unsealed, the live bytes may hold someone else's edit; they are kept before the original goes back.
        self.assertEqual((self.root / "journal/0000.before-restore").read_bytes(), b"half-staged")
        self.assertEqual(report["before_restore"], {str(self.config): str(self.root / "journal/0000.before-restore")})

    def test_a_file_the_test_deleted_comes_back(self):
        context = self.capture([self.config])
        self.config.unlink()
        context.seal()
        context.restore()
        self.assertEqual(self.config.read_bytes(), YAML)

    def test_restore_is_recorded_once(self):
        context = self.capture([self.config])
        self.config.write_bytes(b"test")
        context.seal()
        first = context.restore()
        self.config.write_bytes(b"later, unrelated edit")
        self.assertEqual(DeclaredFiles(self.root / "journal").restore(), first)
        self.assertEqual(self.config.read_bytes(), b"later, unrelated edit")

    def test_a_damaged_journal_copy_keeps_the_live_file(self):
        context = self.capture([self.config])
        self.config.write_bytes(b"test")
        context.seal()
        (self.root / "journal/0000.original").write_bytes(b"damaged")
        report = context.restore()
        self.assertIn("failed verification", report["kept"][str(self.config)])
        self.assertEqual(self.config.read_bytes(), b"test")

    def test_an_empty_declaration_is_an_observation_only_run(self):
        context = self.capture([])
        context.seal()
        self.assertEqual(context.restore()["kept"], {})

    def test_bad_declarations_refuse(self):
        for files in ([Path("relative.yaml")], [self.config, self.config], [self.config.parent]):
            with self.subTest(files=files), self.assertRaises(DeclaredConflict):
                DeclaredFiles.capture(self.root / f"journal-{len(files)}-{files[0].name}", "owner", "run", files)
        self.capture([self.config])
        with self.assertRaises(FileExistsError):              # one journal per run, never reused
            self.capture([self.config])

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits")
    def test_a_restore_keeps_the_files_permissions(self):
        """PR #45 review: a restore replaces content only; the live file's mode survives (not the umask's)."""
        context = self.capture([self.config])
        self.config.write_bytes(YAML.replace(b"true", b"false"))
        os.chmod(self.config, 0o600)
        context.seal()
        context.restore()
        self.assertEqual(self.config.read_bytes(), YAML)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)

    def test_a_restored_run_cannot_be_sealed(self):
        context = self.capture([self.config])
        context.restore()
        with self.assertRaises(DeclaredConflict):
            context.seal()

    def test_a_transient_error_is_not_recorded_as_restored_and_a_retry_finishes(self):
        """Review B5: a sharing violation is retryable: no restored.json (the turn and the game-file hold stay), and
        the next restore completes."""
        context = self.capture([self.config])
        self.config.write_bytes(YAML.replace(b"true", b"false"))
        context.seal()
        with mock.patch.object(declared_context, "_replace", side_effect=PermissionError("in use")):
            with self.assertRaises(DeclaredRetry):
                context.restore()
        self.assertIsNone(context.restored())
        report = context.restore()
        self.assertEqual(report["restored"], [str(self.config)])
        self.assertEqual(self.config.read_bytes(), YAML)

    def test_a_missing_journal_copy_is_final_not_retried_forever(self):
        """Re-review N3: a permanent error reading the journal is a refusal (kept), so the turn can be released."""
        context = self.capture([self.config])
        self.config.write_bytes(YAML.replace(b"true", b"false"))
        context.seal()
        (self.root / "journal/0000.original").unlink()
        report = context.restore()
        self.assertIn("cannot be read", report["kept"][str(self.config)])
        self.assertIsNotNone(context.restored())

    def test_a_sharing_violation_on_a_journal_copy_stays_retryable(self):
        """Round 2: an antivirus scan holding the journal copy (WinError 32) is not a final refusal."""
        context = self.capture([self.config])
        self.config.write_bytes(YAML.replace(b"true", b"false"))
        context.seal()
        busy = PermissionError(13, "in use by another process")
        busy.winerror = 32
        real = declared_context.durable.digest

        def read(path):
            if path.name == "0000.original":
                raise busy
            return real(path)
        with mock.patch.object(declared_context.durable, "digest", read):
            with self.assertRaises(DeclaredRetry):
                context.restore()
        self.assertIsNone(context.restored())
        self.assertEqual(context.restore()["restored"], [str(self.config)])

    def test_give_up_records_a_persistent_os_error_as_kept(self):
        context = self.capture([self.config])
        self.config.write_bytes(YAML.replace(b"true", b"false"))
        context.seal()
        with mock.patch.object(declared_context, "_replace", side_effect=PermissionError("denied")):
            with self.assertRaises(DeclaredRetry):
                context.restore()
            report = context.restore(give_up=True)
        self.assertIn("given up by the user", report["kept"][str(self.config)])
        self.assertIsNotNone(context.restored())

    def test_a_deliberate_refusal_is_final(self):
        context = self.capture([self.config])
        self.config.write_bytes(YAML.replace(b"enabled: true", b"enabled: false"))
        context.seal()
        self.config.write_bytes(YAML.replace(b"enabled: true", b"enabled: maybe"))     # same line: a clash
        report = context.restore()
        self.assertIn(str(self.config), report["kept"])
        self.assertIsNotNone(context.restored())

    def test_sealing_twice_refuses(self):
        context = self.capture([self.config])
        context.seal()
        with self.assertRaises(DeclaredConflict):
            context.seal()


if __name__ == "__main__":
    unittest.main()


class GameFiles(unittest.TestCase):
    """User ruling 2026-12-09: files the test's game rewrites during the run go back whatever changed them."""

    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.root = Path(self._folder.name).resolve()
        self.settings = self.root / "SkyrimNet/config/Agents.yaml"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_bytes(b"model: a\ntemperature: 0.7\n")

    def tearDown(self):
        self._folder.cleanup()

    def test_a_game_file_changed_during_the_run_is_reset_and_its_live_copy_kept(self):
        context = DeclaredFiles.capture(self.root / "journal", "owner", "run", [], game_files=[self.settings])
        context.seal()
        live = b"model: b\ntemperature: 0.9\n"            # the game rewrote it while the test played
        self.settings.write_bytes(live)
        report = context.restore()
        self.assertEqual(self.settings.read_bytes(), b"model: a\ntemperature: 0.7\n")
        self.assertEqual(report["reset"], [str(self.settings)])
        self.assertEqual((self.root / "journal/0000.after-run").read_bytes(), live)
        self.assertEqual(report["after_run"], {str(self.settings): str(self.root / "journal/0000.after-run")})

    def test_a_retried_reset_still_names_the_reset_file_and_keeps_each_run_version(self):
        """Re-review N8: a retry after a failed attempt reports the game file as reset with its copy, and a second,
        different live version is kept beside the first (named by hash), never refused."""
        context = DeclaredFiles.capture(self.root / "journal", "owner", "run", [], game_files=[self.settings])
        context.seal()
        self.settings.write_bytes(b"model: first rewrite\n")
        with mock.patch.object(declared_context, "_replace", side_effect=PermissionError("in use")):
            with self.assertRaises(DeclaredRetry):
                context.restore()
        self.settings.write_bytes(b"model: second rewrite\n")        # the game wrote again before the retry
        report = context.restore()
        self.assertEqual(report["reset"], [str(self.settings)])
        self.assertEqual(self.settings.read_bytes(), b"model: a\ntemperature: 0.7\n")
        kept = sorted(p.read_bytes() for p in (self.root / "journal").glob("0000.after-run*"))
        self.assertEqual(kept, [b"model: first rewrite\n", b"model: second rewrite\n"])

    def test_a_retry_after_the_reset_landed_reports_it_as_reset(self):
        context = DeclaredFiles.capture(self.root / "journal", "owner", "run", [], game_files=[self.settings])
        context.seal()
        self.settings.write_bytes(b"model: b\n")
        real = DeclaredFiles._record

        def record(this, name, value):
            if name == "restored":
                raise PermissionError("disk")           # the reset landed, the final record did not
            return real(this, name, value)
        with mock.patch.object(DeclaredFiles, "_record", record):
            with self.assertRaises(PermissionError):
                context.restore()
        report = context.restore()
        self.assertEqual(report["reset"], [str(self.settings)])
        self.assertIn(str(self.settings), report["after_run"])

    def test_an_untouched_game_file_stays_and_a_created_one_is_removed(self):
        created = self.root / "SkyrimNet/config/new.yaml"
        context = DeclaredFiles.capture(self.root / "journal", "owner", "run", [], game_files=[self.settings, created])
        context.seal()
        created.write_bytes(b"made during the run\n")
        report = context.restore()
        self.assertEqual(report["unchanged"], [str(self.settings)])
        self.assertFalse(created.exists())
        self.assertEqual(list(report["after_run"]), [str(created)])
        self.assertEqual((self.root / "journal/0001.after-run").read_bytes(), b"made during the run\n")

    def test_test_files_and_game_files_are_handled_each_their_own_way(self):
        other = self.root / "mod.ini"
        other.write_bytes(b"a=1\nb=2\nc=3\n")
        context = DeclaredFiles.capture(self.root / "journal", "owner", "run", [other], game_files=[self.settings])
        other.write_bytes(b"a=9\nb=2\nc=3\n")
        context.seal()
        other.write_bytes(b"a=9\nb=2\nc=4\n")               # someone else's edit to a TEST file is kept
        self.settings.write_bytes(b"model: z\n")
        report = context.restore()
        self.assertEqual(other.read_bytes(), b"a=1\nb=2\nc=4\n")
        self.assertEqual(report["merged"], [str(other)])
        self.assertEqual(report["reset"], [str(self.settings)])

    def test_a_file_listed_both_ways_refuses(self):
        with self.assertRaises(DeclaredConflict):
            DeclaredFiles.capture(self.root / "journal", "owner", "run", [self.settings], game_files=[self.settings])
