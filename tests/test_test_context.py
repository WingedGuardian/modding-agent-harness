"""Portable lifecycle fixtures and actual Windows publication witnesses."""
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from modding_harness.context_windows import WindowsPublisher
from modding_harness.test_context import ContextConflict, Journal, sha256

CASES = json.loads((Path(__file__).parent / "fixtures/test_context_cases.json").read_text(encoding="utf-8"))


class MemoryPublisher:
    def __init__(self):
        self.rows = {}
        self.serial = 0
        self.interrupt = {}

    def require(self):
        pass

    def revise(self, path, data, *, fresh=False):
        self.serial += 1
        identity = self.serial if fresh or path not in self.rows else self.rows[path][0]["stat"][0]
        self.rows[path] = ({"stat": [identity, self.serial], "sha256": sha256(data)}, data)

    def capture(self, path):
        return self.rows.get(path, (None, None))

    @contextmanager
    def open(self, path, *, write=False, create=False, move=False):
        if create:
            if path in self.rows:
                raise FileExistsError(path)
            self.revise(path, b"")
        elif path not in self.rows:
            raise FileNotFoundError(path)
        yield path

    read = capture

    def write(self, path, payload):
        if path in self.interrupt:
            # A real cut-off in-place write: the payload's first bytes over the old file, no truncate yet.
            cut = len(self.interrupt.pop(path))
            old = self.rows[path][1]
            self.revise(path, payload[:cut] + old[cut:])
            raise OSError("interrupted publication")
        self.revise(path, payload)
        return self.capture(path)[0]

    def move(self, path, destination):
        if destination in self.rows:
            raise FileExistsError(destination)
        self.rows[destination] = self.rows.pop(path)


class TransactionCases(unittest.TestCase):
    def test_observation_only_context_fences_watched_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            backend = MemoryPublisher()
            target = root / "input"
            backend.revise(target, b"baseline")
            journal = Journal(root / "journal", "owner", "run", {})
            observe = lambda: {str(target): backend.capture(target)[0]}
            baseline = observe()
            journal.begin(backend, baseline)
            journal.prepare(baseline, observe)
            journal.verify(observe)
            backend.revise(target, b"independent")
            with self.assertRaises(ContextConflict):
                journal.verify(observe)
            report = journal.restore(backend, observe, lambda: None, lambda *_: self.fail("unexpected mutation"))
            self.assertEqual(report["preserved"], [str(target)])
            self.assertEqual(backend.capture(target)[1], b"independent")

    def test_an_inconsistent_restore_record_keeps_recovery_open(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / "input"
            backend = MemoryPublisher()
            backend.revise(target, b"original")
            observe = lambda: {str(target): backend.capture(target)[0]}
            baseline = observe()
            journal = Journal(root / "journal", "owner", "run", {target: (sha256(b"original"), sha256(b"staged"))})
            journal.begin(backend, baseline)
            journal.publish(target, b"staged", backend, baseline)
            journal.entry(target, "reverted").write_text(
                json.dumps({"target": str(target), "expected": baseline[str(target)]}), encoding="ascii")
            report = journal.restore(backend, observe, lambda: None, lambda *_: self.fail("unexpected mutation"))
            self.assertIn(str(target), report["conflicts"])
            self.assertFalse((journal.path / "restored.json").exists())

    def test_a_same_file_edit_on_other_lines_keeps_it_and_undoes_only_the_test(self):
        ordinary = b"enabled: true\ncooldown: 60\nhistory: 35\ninline: false\n"
        staged = b"enabled: false\ncooldown: 60\nhistory: 35\ninline: false\n"
        for name, edit, merges in (("other line", (b"history: 35", b"history: 50"), True),
                                   ("same line", (b"enabled: false", b"enabled: maybe"), False)):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                target = root / "NpcThoughts.yaml"
                backend = MemoryPublisher()
                backend.revise(target, ordinary)
                def observe():
                    return {str(target): backend.capture(target)[0]}
                baseline = observe()
                changes = {target: (sha256(ordinary), sha256(staged))}
                journal = Journal(root / "journal", "owner", "run", changes)
                journal.begin(backend, baseline)
                journal.publish(target, staged, backend, baseline)
                live = staged.replace(*edit)
                backend.revise(target, live)          # another session edits the file mid-run
                report = Journal(root / "journal", "owner", "run", changes).restore(
                    backend, observe, lambda: None, lambda *_: None)
                if merges:
                    self.assertEqual(backend.capture(target)[1], ordinary.replace(b"history: 35", b"history: 50"))
                    self.assertEqual(report["merged"], [str(target)])
                    self.assertFalse(report["conflicts"])
                    self.assertTrue((root / "journal/restored.json").is_file())
                    again = Journal(root / "journal", "owner", "run", changes).restore(
                        backend, observe, lambda: None, lambda *_: self.fail("restored twice"))
                    self.assertEqual(again, report)
                else:
                    self.assertEqual(backend.capture(target)[1], live)
                    self.assertIn("same line as the test", report["conflicts"][str(target)])
                    self.assertEqual(report["merged"], [])
                    self.assertFalse((root / "journal/restored.json").exists())

    def test_a_reset_file_rewritten_by_the_started_program_goes_back_and_its_copy_is_kept(self):
        """Review B3: SteamVR rewrites its settings when it starts and exits (often reformatting the whole JSON). A
        reset path is the run's own: the running fence skips it, and restore puts the original back."""
        ordinary = b'{"steamvr": {"enableHomeApp": true}}\n'
        staged = b'{"steamvr": {"forcedDriver": "null"}}\n'
        rewritten = b'{\n   "steamvr" : {\n      "forcedDriver" : "null"\n   }\n}\n'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / "steamvr.vrsettings"
            backend = MemoryPublisher()
            backend.revise(target, ordinary)
            observe = lambda: {str(target): backend.capture(target)[0]}
            baseline = observe()
            changes = {target: (sha256(ordinary), sha256(staged))}
            journal = Journal(root / "journal", "owner", "run", changes, reset=[target])
            journal.begin(backend, baseline)
            expected = dict(baseline, **{str(target): journal.publish(target, staged, backend, baseline)})
            journal.prepare(expected, observe)
            backend.revise(target, rewritten)                      # SteamVR starts and rewrites the file
            with self.assertRaises(ContextConflict):
                journal.verify(observe)                            # before the program runs: still compared
            journal.verify(observe, running=True)                  # once it runs: its own file
            report = Journal(root / "journal", "owner", "run", changes, reset=[target]).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertFalse(report["conflicts"])
            self.assertEqual(report["reset"], [str(target)])
            self.assertEqual(backend.capture(target)[1], ordinary)
            self.assertEqual(journal.entry(target, "after-run").read_bytes(), rewritten)

    def _published_journal(self, root, ordinary, staged, reset=()):
        target = root / "openvr_api.dll"
        backend = MemoryPublisher()
        backend.revise(target, ordinary)
        observe = lambda: {str(target): backend.capture(target)[0]}
        baseline = observe()
        changes = {target: (sha256(ordinary), sha256(staged))}
        journal = Journal(root / "journal", "owner", "run", changes, reset=reset and [target])
        journal.begin(backend, baseline)
        journal.publish(target, staged, backend, baseline)
        return target, backend, observe, changes

    def test_a_cut_off_restore_is_finished_by_the_next_one(self):
        """Re-review N4: `off` killed while writing the original back leaves original[:k] + test[k:]; the next `off`
        finds its own recorded restore and finishes it instead of conflicting forever."""
        ordinary, staged = b"MZ OpenComposite build 1234567890", b"MZ Valve openvr_api 0987654321!!"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target, backend, observe, changes = self._published_journal(root, ordinary, staged)
            backend.interrupt[target] = b"x" * 9                          # the restore's write stops after 9 bytes
            first = Journal(root / "journal", "owner", "run", changes).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertIn(str(target), first["conflicts"])
            self.assertEqual(backend.capture(target)[1], ordinary[:9] + staged[9:])
            report = Journal(root / "journal", "owner", "run", changes).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertFalse(report["conflicts"])
            self.assertEqual(backend.capture(target)[1], ordinary)

    def test_an_edit_after_a_cut_off_restore_is_kept(self):
        """A recorded restore was cut off, then someone wrote other bytes: the record alone never authorises
        overwriting them; LIVE must be exactly that cut-off write."""
        ordinary, staged = b"MZ OpenComposite build 1234567890", b"MZ Valve openvr_api 0987654321!!"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target, backend, observe, changes = self._published_journal(root, ordinary, staged)
            backend.interrupt[target] = b"x" * 9
            Journal(root / "journal", "owner", "run", changes).restore(backend, observe, lambda: None, lambda *_: None)
            backend.revise(target, b"MZ a newer build someone installed")
            report = Journal(root / "journal", "owner", "run", changes).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertIn(str(target), report["conflicts"])
            self.assertEqual(backend.capture(target)[1], b"MZ a newer build someone installed")

    def test_an_edit_that_looks_like_a_cut_off_restore_is_never_overwritten(self):
        """Round 3 (data loss before this fix): original `volume=50`, the test publishes `volume=99`, someone sets
        `volume=59`. Byte by byte that is original[:8] + test[8:], but no restore of this file was ever started, so it
        is someone's edit: it clashes with the test's line and is kept."""
        ordinary, staged, edited = b"volume=50\n", b"volume=99\n", b"volume=59\n"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target, backend, observe, changes = self._published_journal(root, ordinary, staged)
            backend.revise(target, edited)
            report = Journal(root / "journal", "owner", "run", changes).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertIn(str(target), report["conflicts"])
            self.assertEqual(backend.capture(target)[1], edited)

    def test_an_interrupted_publication_overwritten_by_an_edit_is_kept(self):
        """Round 3, the recovery side: the test's write was cut off, then someone edited the file into a byte mix."""
        ordinary, staged = b"volume=50\n", b"volume=99\n"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / "settings.cfg"
            backend = MemoryPublisher()
            backend.revise(target, ordinary)
            observe = lambda: {str(target): backend.capture(target)[0]}
            baseline = observe()
            changes = {target: (sha256(ordinary), sha256(staged))}
            journal = Journal(root / "journal", "owner", "run", changes)
            journal.begin(backend, baseline)
            backend.interrupt[target] = b"x" * 3
            with self.assertRaises(OSError):
                journal.publish(target, staged, backend, baseline)
            backend.revise(target, b"volume=59\n")
            report = Journal(root / "journal", "owner", "run", changes).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertIn(str(target), report["conflicts"])
            self.assertEqual(backend.capture(target)[1], b"volume=59\n")

    def test_a_foreign_binary_change_is_still_kept(self):
        ordinary, staged = b"MZ OpenComposite build 1234567890", b"MZ Valve openvr_api 0987654321!!"
        with tempfile.TemporaryDirectory() as folder:
            target, backend, observe, changes = self._published_journal(Path(folder).resolve(), ordinary, staged)
            backend.revise(target, b"MZ a newer build someone installed")
            report = Journal(Path(folder).resolve() / "journal", "owner", "run", changes).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertIn(str(target), report["conflicts"])
            self.assertEqual(backend.capture(target)[1], b"MZ a newer build someone installed")

    def test_a_second_rewrite_of_a_reset_file_is_kept_beside_the_first(self):
        """Re-review N8: SteamVR rewrote its settings again after a failed restore: both versions are kept."""
        ordinary, staged = b'{"a": 1}\n', b'{"a": 2}\n'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target, backend, observe, changes = self._published_journal(root, ordinary, staged, reset=True)
            journal = Journal(root / "journal", "owner", "run", changes, reset=[target])
            journal._keep_copy(target, "after-run", b'{"a": 3}\n')     # kept by the earlier, failed attempt
            backend.revise(target, b'{\n "a": 4\n}\n')
            report = journal.restore(backend, observe, lambda: None, lambda *_: None)
            self.assertFalse(report["conflicts"])
            self.assertEqual(report["reset"], [str(target)])
            kept = sorted(p.read_bytes() for p in (root / "journal").glob(journal.entry(target, "after-run").name + "*"))
            self.assertEqual(kept, sorted([b'{"a": 3}\n', b'{\n "a": 4\n}\n']))

    def test_a_reset_path_must_be_an_updated_planned_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with self.assertRaises(ContextConflict):
                Journal(root / "journal", "owner", "run", {root / "a": (sha256(b"a"), sha256(b"b"))},
                        reset=[root / "other"])

    def test_torn_write_shapes(self):
        from modding_harness.test_context import _torn_write
        original, payload = b"0123456789", b"abcdef"
        for cut in range(len(payload) + 1):
            self.assertTrue(_torn_write(original, payload, payload[:cut] + original[cut:]), cut)
        self.assertTrue(_torn_write(original, payload, payload))                       # written and truncated
        self.assertTrue(_torn_write(b"ab", b"xyzw", b"xyz"))                           # grew past the original
        self.assertFalse(_torn_write(original, payload, b"abcXYZ6789"))               # someone else's bytes
        self.assertFalse(_torn_write(original, payload, b"abc"))                      # shorter: not a cut-off write
        self.assertFalse(_torn_write(b"ab", b"xyzw", b"xyq"))
        self.assertFalse(_torn_write(b"volume=50\n", b"volume=99\n", b"volume=59\n"))   # round 3: a byte mix

    def test_a_cut_off_recovery_of_a_cut_off_write_is_finished_next_time(self):
        """Round-2 N4: the publication was cut off, and so was the restore that recovered it; the next restore still
        recognises only its own bytes and puts the original back."""
        ordinary, staged = b"enabled: true; mode: 1234\n", b"enabled: false; mode: 98\n"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / "settings.cfg"
            backend = MemoryPublisher()
            backend.revise(target, ordinary)
            observe = lambda: {str(target): backend.capture(target)[0]}
            baseline = observe()
            changes = {target: (sha256(ordinary), sha256(staged))}
            journal = Journal(root / "journal", "owner", "run", changes)
            journal.begin(backend, baseline)
            backend.interrupt[target] = b"x" * 12                  # the test's write stops after 12 bytes
            with self.assertRaises(OSError):
                journal.publish(target, staged, backend, baseline)
            backend.interrupt[target] = b"x" * 5                   # the recovering restore stops after 5 bytes
            first = Journal(root / "journal", "owner", "run", changes).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertIn(str(target), first["conflicts"])
            second = Journal(root / "journal", "owner", "run", changes).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertFalse(second["conflicts"])
            self.assertEqual(backend.capture(target)[1], ordinary)

    def test_an_interrupted_write_replaced_afterwards_is_kept(self):
        """An updater replaced the half-written file after the crash: its bytes are never overwritten with older ones."""
        ordinary, staged = b"enabled: true\n", b"enabled: false\n"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / "driver.cfg"
            backend = MemoryPublisher()
            backend.revise(target, ordinary)
            observe = lambda: {str(target): backend.capture(target)[0]}
            baseline = observe()
            changes = {target: (sha256(ordinary), sha256(staged))}
            journal = Journal(root / "journal", "owner", "run", changes)
            journal.begin(backend, baseline)
            backend.interrupt[target] = b"xxxx"
            with self.assertRaises(OSError):
                journal.publish(target, staged, backend, baseline)
            backend.revise(target, b"enabled: updated by an installer\n")
            report = Journal(root / "journal", "owner", "run", changes).restore(
                backend, observe, lambda: None, lambda *_: None)
            self.assertIn("no longer that partial write", report["conflicts"][str(target)])
            self.assertEqual(backend.capture(target)[1], b"enabled: updated by an installer\n")

    def test_merge_refuses_a_created_file_and_a_damaged_retained_copy(self):
        ordinary = b"a\nb\nc\nd\n"
        staged = b"A\nb\nc\nd\n"
        for name in ("created file", "damaged copy", "binary"):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                target = root / "file.yaml"
                backend = MemoryPublisher()
                if name == "binary":
                    ordinary, staged = b"MZ\x00a\nb\nc\nd\n", b"MZ\x00A\nb\nc\nd\n"
                if name != "created file":
                    backend.revise(target, ordinary)
                def observe():
                    return {str(target): backend.capture(target)[0]} if target in backend.rows else {}
                baseline = observe()
                changes = {target: (None if name == "created file" else sha256(ordinary), sha256(staged))}
                journal = Journal(root / "journal", "owner", "run", changes)
                journal.begin(backend, baseline)
                journal.publish(target, staged, backend, baseline)
                live = staged.replace(b"d\n", b"D\n")
                backend.revise(target, live)
                if name == "damaged copy":
                    journal.entry(target, "published").write_bytes(staged + b"tampered")
                report = journal.restore(backend, observe, lambda: None, lambda *_: None)
                self.assertEqual(backend.capture(target)[1], live)
                expected = {"created file": "no longer match", "damaged copy": "retained test publication",
                            "binary": "not line-mergeable"}[name]
                self.assertIn(expected, report["conflicts"][str(target)])

    def test_portable_contract_cases(self):
        for case in CASES["cases"]:
            with self.subTest(case=case["id"]), tempfile.TemporaryDirectory() as folder:
                self.run_case(Path(folder).resolve(), case)

    def run_case(self, root, case):
        backend = MemoryPublisher()
        live, evidence = root / "live", root / "evidence"
        ordinary = {live / p: data.encode() for p, data in CASES["baseline"].items()}
        staged = {live / p: data.encode() for p, data in CASES["stage"].items()}
        changes = {p: (sha256(ordinary[p]) if p in ordinary else None, sha256(data))
                   for p, data in staged.items()}
        for path, data in ordinary.items():
            backend.revise(path, data)
        state = {"owner": "owner", "active": None}
        dirs = {}
        at = case["at"]

        def observe():
            return {**dirs, **{str(p): stamp for p, (stamp, _) in backend.rows.items()
                              if p.is_relative_to(live)}}

        def authority():
            if state["owner"] != "owner" or state["active"] not in (None, "run"):
                raise ContextConflict("foreign or incomplete run")

        def actions():
            for step in case["actions"]:
                verb = step["op"]
                path = live / step["path"] if "path" in step else None
                data = step.get("text", "").encode()
                if verb == "claim_slot":
                    state["owner"] = step["owner"]
                elif verb in ("leave_prior_marker", "change_marker"):
                    state["active"] = step["run"]
                elif verb in ("create", "edit", "replace"):
                    backend.revise(path, data, fresh=verb == "replace")
                elif verb == "remove":
                    del backend.rows[path]
                elif verb == "rename":
                    backend.rows[live / step["to"]] = backend.rows.pop(path)
                elif verb == "mkdir":
                    dirs[str(path)] = {"directory": [1]}
                elif verb == "change_metadata":
                    backend.revise(path, backend.capture(path)[1])
                elif verb == "interrupt_publish":
                    backend.interrupt[path] = data
                else:
                    self.fail(f"unhandled fixture operation {verb}")

        if at == "before_capture":
            actions()
            unchanged = observe()
            with self.assertRaises(ContextConflict):
                authority()
                Journal(evidence, "owner", "run", changes).begin(backend, unchanged)
            self.assertEqual(observe(), unchanged)
            return
        journal = Journal(evidence, "owner", "run", changes)
        baseline = observe()
        journal.begin(backend, baseline)
        state["active"] = "run"
        if at == "stage_write_boundary":
            actions()
        intended = dict(baseline)
        error = None
        # Stage the fixture first so a later refused config operation has a real cleanup case.
        for path, data in reversed(tuple(staged.items())):
            try:
                intended[str(path)] = journal.publish(path, data, backend, baseline)
            except (ContextConflict, OSError) as exc:
                error = exc
        if "refuse_stage" in case["expect"] or case["id"] == "interrupted-publication":
            self.assertIsNotNone(error)
        else:
            self.assertIsNone(error)
            journal.prepare(intended, observe)
        if at == "before_launch":
            actions()
            with self.assertRaises(ContextConflict):
                authority()
                journal.verify(observe)
            if state["active"] != "run":
                self.assertTrue((evidence / "prepared.json").is_file())
                self.assertTrue((live / "mods/example/fixture") in backend.rows)
                return
        elif error is None:
            journal.verify(observe)
        if at == "while_running":
            actions()
        injected = False

        def authorize(path, _op, _destination):
            nonlocal injected
            if at == "restore_write_boundary" and path == live / "settings/config" and not injected:
                actions()
                injected = True

        # A new process reconstructs the journal using its approved plan.
        reopened = Journal(evidence, "owner", "run", changes)
        result = reopened.restore(backend, observe, authority, authorize)
        cfg = live / "settings/config"
        fixture = live / "mods/example/fixture"
        self.assertNotIn(fixture, backend.rows)
        self.assertEqual(backend.capture(reopened.archive(fixture))[1], staged[fixture])
        if "retain_recovery_evidence" in case["expect"]:
            self.assertIn(str(cfg), result["conflicts"])
            self.assertFalse((evidence / "restored.json").exists())
        else:
            self.assertFalse(result["conflicts"])
            self.assertTrue((evidence / "restored.json").exists())
        if "restore_interrupted_original" in case["expect"]:
            self.assertEqual(backend.capture(cfg)[1], ordinary[cfg])          # the original is back
            cut = len(b"part")
            self.assertEqual(reopened.entry(cfg, "interrupted").read_bytes(),   # the partial write is kept
                             staged[cfg][:cut] + ordinary[cfg][cut:])
        if case["id"] == "ordinary-edit-before-staging":

            self.assertIn(str(cfg), result["preserved"])
        if at == "while_running":
            self.assertEqual(len(result["preserved"]), 7)
        if at == "after_verified_restore":
            actions()
            unchanged = observe()
            self.assertEqual(reopened.restore(backend, observe, authority, authorize), result)
            self.assertEqual(observe(), unchanged)


@unittest.skipUnless(os.name == "nt", "requires Windows NTFS")
class WindowsOperations(unittest.TestCase):
    def test_parked_original_never_replaces_an_independent_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            backend = WindowsPublisher()
            target = root / "test-plugin"
            target.write_bytes(b"ordinary")
            original = backend.capture(target)[0]
            journal = Journal(root / "journal", "owner", "park", {target: (original["sha256"], None)})
            def observe():
                return {str(target): row} if (row := backend.capture(target)[0]) else {}
            baseline = observe()
            journal.begin(backend, baseline)
            journal.park(target, backend, baseline)
            self.assertFalse(target.exists())
            journal.prepare({}, observe)
            target.write_bytes(b"outside change")
            report = journal.restore(backend, observe, lambda: None, lambda *_: None)
            self.assertIn(str(target), report["conflicts"])
            self.assertEqual(target.read_bytes(), b"outside change")
            target.rename(root / "retained")
            report = journal.restore(backend, observe, lambda: None, lambda *_: None)
            self.assertFalse(report["conflicts"])
            self.assertEqual(target.read_bytes(), b"ordinary")

    def test_a_same_file_edit_merges_on_real_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            backend = WindowsPublisher()
            target = root / "SkyrimNet.yaml"
            ordinary = b"a: 1\r\nb: 2\r\nc: 3\r\nd: 4\r\n"
            staged = b"a: 9\r\nb: 2\r\nc: 3\r\nd: 4\r\n"
            target.write_bytes(ordinary)
            def observe():
                return {str(target): backend.capture(target)[0]}
            baseline = observe()
            changes = {target: (sha256(ordinary), sha256(staged))}
            journal = Journal(root / "journal", "owner", "run", changes)
            journal.begin(backend, baseline)
            journal.publish(target, staged, backend, baseline)
            # An editor saving through a temporary file gives the path a new file identity.
            (root / "editor.tmp").write_bytes(staged.replace(b"d: 4", b"d: 5"))
            os.replace(root / "editor.tmp", target)
            report = journal.restore(backend, observe, lambda: None, lambda *_: None)
            self.assertFalse(report["conflicts"])
            self.assertEqual(report["merged"], [str(target)])
            self.assertEqual(target.read_bytes(), b"a: 1\r\nb: 2\r\nc: 3\r\nd: 5\r\n")

    def test_windows_exclusivity_and_directory_ownership(self):
        backend = WindowsPublisher()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            private = root / "private"
            target = root / "fixture"
            private.mkdir()
            identity = backend.publish_directory(private, target)
            file = target / "test.txt"
            with backend.open(file, write=True, create=True) as handle:
                with self.assertRaises(PermissionError):
                    file.write_bytes(b"foreign")
                publication = backend.write(handle, b"fixture")
            with self.assertRaises(OSError):
                backend.remove_empty_directory(target, identity)
            archive = root / "archive.txt"
            with backend.open(file, move=True) as handle:
                self.assertEqual(backend.read(handle)[0], publication)
                backend.move(handle, archive)
            self.assertEqual(archive.read_bytes(), b"fixture")
            backend.remove_empty_directory(target, identity)
            self.assertFalse(target.exists())
