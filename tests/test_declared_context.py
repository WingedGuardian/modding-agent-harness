"""Declared-files backup and restore for any test runner the launch queue serves."""
import tempfile
import unittest
from pathlib import Path

from modding_harness.declared_context import DeclaredConflict, DeclaredFiles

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

    def test_sealing_twice_refuses(self):
        context = self.capture([self.config])
        context.seal()
        with self.assertRaises(DeclaredConflict):
            context.seal()


if __name__ == "__main__":
    unittest.main()
