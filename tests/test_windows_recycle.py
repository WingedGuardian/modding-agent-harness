import ctypes
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from modding_harness import windows_recycle

# A fake worker. It reads its request first (so the caller has already put it in its job), then: for an item named
# "ok-*" it reports success without touching anything; otherwise it stalls like a hung RecycleItem, starting a
# hidden grandchild and appending one line of pids (its own, the grandchild's, and on Windows its hidden console
# hosts) to the pid file. It never touches the item.
HANG_WORKER = r'''
import ctypes, json, os, subprocess, sys, time
path = json.loads(sys.stdin.read())["path"]
if os.path.basename(path).startswith("ok-"):
    print(json.dumps({"error": None}))
    sys.exit(0)
flags = {"creationflags": 0x08000000} if os.name == "nt" else {}
grandchild = subprocess.Popen([sys.executable, "-I", "-B", "-c", "import time; time.sleep(120)"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              **flags)
hosts = []
if os.name == "nt":
    # A venv's python.exe is a redirector that runs the real interpreter as its child; the console host then
    # belongs to the redirector (our parent), which is never the test process itself.
    owners = {os.getpid()} | ({os.getppid()} if os.getppid() != int(sys.argv[2]) else set())
    class Entry(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("usage", ctypes.c_uint32), ("pid", ctypes.c_uint32),
                    ("heap", ctypes.c_void_p), ("module", ctypes.c_uint32), ("threads", ctypes.c_uint32),
                    ("parent", ctypes.c_uint32), ("priority", ctypes.c_long), ("flags", ctypes.c_uint32),
                    ("exe", ctypes.c_wchar * 260)]
    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = (ctypes.c_void_p, ctypes.POINTER(Entry))
    k.CloseHandle.argtypes = (ctypes.c_void_p,)
    snap = k.CreateToolhelp32Snapshot(2, 0)
    entry = Entry(size=ctypes.sizeof(Entry))
    more = k.Process32FirstW(snap, ctypes.byref(entry))
    while more:
        if entry.parent in owners and entry.exe.lower() == "conhost.exe":
            hosts.append(entry.pid)
        more = k.Process32NextW(snap, ctypes.byref(entry))
    k.CloseHandle(snap)
with open(sys.argv[1], "a") as pids:
    pids.write(" ".join(str(pid) for pid in [os.getpid(), grandchild.pid, *hosts]) + "\n")
time.sleep(120)
'''

TIMED_OUT = "left in place, possibly partly recycled: recycle timed out; check the Recycle Bin"


def _bin_info_v2(original):
    """A Windows 10 ``$I`` record naming ``original`` (version 2, size, time, length-prefixed UTF-16 path)."""
    name = (original + chr(0)).encode("utf-16-le")
    return ((2).to_bytes(8, "little") + (0).to_bytes(8, "little") + (0).to_bytes(8, "little")
            + (len(name) // 2).to_bytes(4, "little") + name)


def _alive(pid):
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel.OpenProcess(0x00100000 | 0x1000, 0, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _stop_if_alive(pid):
    """Cleanup for processes this test started, only if its own assertion did not already see them gone."""
    if not _alive(pid):
        return
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
        kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel.OpenProcess(0x0001, 0, pid)
        if handle:
            kernel.TerminateProcess(handle, 1)
            kernel.CloseHandle(handle)
    else:
        os.kill(pid, signal.SIGKILL)


def _gone_soon(pid, seconds=5.0):
    deadline = time.monotonic() + seconds
    while _alive(pid):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


class RecycleDeadlineTests(unittest.TestCase):
    def test_expired_batch_does_not_touch_the_shell_or_items(self):
        with patch.object(windows_recycle, "_Shell") as shell, patch.object(windows_recycle, "_run_item") as run:
            result = windows_recycle.recycle(["first", "second"], deadline=0, _command=["worker"])
        self.assertEqual(list(result), ["first", "second"])
        self.assertTrue(all("not attempted" in why for why in result.values()))
        shell.assert_not_called()
        run.assert_not_called()

    def test_batch_limits_worker_and_preserves_previous_outcomes(self):
        clock = [10.0]

        def run(path, prior, timeout, commands, expected):
            clock[0] += 1.0 if path == "first" else timeout
            return (None, False) if path == "first" else ("unverified move", True)

        with patch.object(windows_recycle, "_Shell"), patch.object(windows_recycle.os, "lstat"), \
             patch.object(windows_recycle, "_record_spelling"), \
             patch.object(windows_recycle.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(windows_recycle, "_run_item", side_effect=run) as worker:
            result = windows_recycle.recycle(["first", "second", "third"], 2, deadline=12.5, _command=["worker"])
        self.assertIsNone(result["first"])
        self.assertEqual(result["second"], "unverified move")
        self.assertIn("not attempted", result["third"])
        self.assertEqual([call.args[2] for call in worker.call_args_list], [2, 1.5])


class RecycleTimeoutTests(unittest.TestCase):
    """The worker is a hidden child with a deadline; a stall never hangs the caller and never deletes."""

    def setUp(self):
        folder = TemporaryDirectory(prefix="recycle-timeout-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.item = self.root / "file.txt"
        self.item.write_bytes(b"scratch fixture")
        self.pidfile = self.root / "pids.txt"
        script = self.root / "hang_worker.py"
        script.write_text(HANG_WORKER, encoding="utf-8")
        self.hang = [sys.executable, "-I", "-B", str(script), str(self.pidfile), str(os.getpid())]
        self.addCleanup(self._stop_every_worker)

    def _stop_every_worker(self):
        if self.pidfile.exists():
            for pid in self.pidfile.read_text().split():
                _stop_if_alive(int(pid))

    def _pids(self):
        """Every stalled worker's pids, one list per worker (cleanup covers all of them)."""
        self.assertTrue(self.pidfile.exists(), "the fake worker never started")
        return [[int(part) for part in line.split()] for line in self.pidfile.read_text().splitlines() if line]

    def test_hanging_worker_returns_within_timeout_and_its_process_tree_is_gone(self):
        timeout = 2.0
        started = time.monotonic()
        result = windows_recycle.recycle([self.item], timeout=timeout, _command=self.hang)
        elapsed = time.monotonic() - started
        [[child, grandchild, *hosts]] = self._pids()
        self.assertLess(elapsed, timeout + 5.0)
        self.assertEqual(result, {str(self.item): TIMED_OUT})
        self.assertEqual(self.item.read_bytes(), b"scratch fixture")
        self.assertTrue(_gone_soon(child), "the worker survived its timeout")
        self.assertTrue(_gone_soon(grandchild), "the worker's child survived: the tree was not killed")
        if os.name == "nt":  # a CREATE_NO_WINDOW worker starts its own hidden conhost.exe; it must go too
            self.assertTrue(hosts, "the hidden worker reported no console host")
            for host in hosts:
                self.assertTrue(_gone_soon(host), "the worker's console host survived its timeout")

    def test_timeout_never_deletes_a_file_or_a_directory(self):
        folder = self.root / "directory"
        folder.mkdir()
        (folder / "nested.txt").write_bytes(b"nested fixture")
        result = windows_recycle.recycle([folder], timeout=1.0, _command=self.hang)
        self._pids()
        self.assertEqual(result[str(folder)], TIMED_OUT)
        self.assertEqual((folder / "nested.txt").read_bytes(), b"nested fixture")
        self.assertEqual(self.item.read_bytes(), b"scratch fixture")

    def test_repeated_timeouts_stop_the_batch_and_leave_every_item(self):
        items = [self.root / f"item{n}.txt" for n in range(windows_recycle.MAX_CONSECUTIVE_TIMEOUTS + 1)]
        for item in items:
            item.write_bytes(b"batch fixture")
        started = time.monotonic()
        result = windows_recycle.recycle(items, timeout=1.0, _command=self.hang)
        self.assertLess(time.monotonic() - started, windows_recycle.MAX_CONSECUTIVE_TIMEOUTS * 1.0 + 10.0)
        self.assertEqual(len(self._pids()), windows_recycle.MAX_CONSECUTIVE_TIMEOUTS)
        for item in items[:-1]:
            self.assertEqual(result[str(item)], TIMED_OUT)
        self.assertIn("not attempted", result[str(items[-1])])
        self.assertTrue(all(item.read_bytes() == b"batch fixture" for item in items))

    def test_a_success_resets_the_timeout_streak(self):
        names = ["a.txt", "b.txt", "ok-c.txt", "d.txt", "e.txt"]
        items = [self.root / name for name in names]
        for item in items:
            item.write_bytes(b"batch fixture")
        result = windows_recycle.recycle(items, timeout=1.0, _command=self.hang)
        self.assertEqual(len(self._pids()), 4)
        self.assertIsNone(result[str(items[2])])
        for index in (0, 1, 3, 4):
            self.assertEqual(result[str(items[index])], TIMED_OUT, names[index])

    def test_a_failed_kill_still_counts_as_a_timeout_and_says_the_worker_may_run(self):
        items = [self.root / f"item{n}.txt" for n in range(windows_recycle.MAX_CONSECUTIVE_TIMEOUTS + 1)]
        for item in items:
            item.write_bytes(b"batch fixture")
        stuck = subprocess.TimeoutExpired("taskkill", 10)
        started = time.monotonic()
        with patch.object(windows_recycle._ProcessTree, "kill_tree", side_effect=stuck) as kill:
            result = windows_recycle.recycle(items, timeout=1.0, _command=self.hang)
        self.assertEqual(kill.call_count, windows_recycle.MAX_CONSECUTIVE_TIMEOUTS, "one kill attempt per item")
        # A worker nobody could kill must not hold the caller past its own timeout either.
        self.assertLess(time.monotonic() - started, windows_recycle.MAX_CONSECUTIVE_TIMEOUTS * 1.0 + 15.0)
        for item in items[:-1]:
            self.assertIn("recycle timed out; the worker may still be running", result[str(item)])
            self.assertTrue(result[str(item)].startswith("left in place, possibly partly recycled"))
        self.assertIn("not attempted", result[str(items[-1])])
        self.assertTrue(all(item.read_bytes() == b"batch fixture" for item in items))

    def test_an_interrupted_caller_leaves_no_worker_running(self):
        trees = []
        real = windows_recycle._ProcessTree.__init__

        def record(tree, command):
            real(tree, command)
            trees.append(tree)

        # This worker ignores stdin: one that waits for its request would exit on its own once its pipe closed.
        sleeper = [sys.executable, "-I", "-B", "-c", "import time; time.sleep(120)"]
        with patch.object(windows_recycle._ProcessTree, "__init__", record), \
                patch.object(windows_recycle, "_deliver", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                windows_recycle._run_item(str(self.item), self.item.lstat(), 30, sleeper)
        self.addCleanup(_stop_if_alive, trees[0].proc.pid)
        self.assertTrue(_gone_soon(trees[0].proc.pid), "an interrupted caller left its worker running")
        self.assertEqual(self.item.read_bytes(), b"scratch fixture")

    @unittest.skipUnless(os.name == "nt", "the job object belongs to Windows")
    def test_a_killed_caller_takes_its_worker_with_it(self):
        caller = [sys.executable, "-I", "-B", "-c",
                  "import sys; sys.path.insert(0, sys.argv[1]); from modding_harness import windows_recycle as w; "
                  "w.recycle([sys.argv[2]], timeout=60, _command=sys.argv[3:])",
                  str(Path(windows_recycle.__file__).parents[1]), str(self.item), *self.hang]
        process = subprocess.Popen(caller, creationflags=0x08000000, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(_stop_if_alive, process.pid)
        deadline = time.monotonic() + 30
        while not self.pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        [[child, grandchild, *_]] = self._pids()
        process.kill()  # no finally, no cleanup code in the caller runs
        process.wait(timeout=10)
        self.assertTrue(_gone_soon(child), "a killed caller orphaned its worker")
        self.assertTrue(_gone_soon(grandchild), "a killed caller orphaned its worker's child")
        self.assertEqual(self.item.read_bytes(), b"scratch fixture")

    @unittest.skipUnless(os.name == "nt", "the job object belongs to Windows")
    def test_the_job_kills_on_close_and_on_an_unhandled_exception(self):
        quick = [sys.executable, "-I", "-B", "-c", "import sys; sys.stdin.read()"]
        tree = windows_recycle._ProcessTree(quick)
        self.addCleanup(tree.close)
        self.addCleanup(tree.proc.communicate, b"")
        self.assertTrue(tree.job, "the worker was not put in a job")
        limits = windows_recycle._ExtendedLimits()
        query = ctypes.WinDLL("kernel32").QueryInformationJobObject
        query.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
        self.assertTrue(query(tree.job, 9, ctypes.byref(limits), ctypes.sizeof(limits), None))
        self.assertTrue(limits.basic.flags & 0x2000, "no JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE")
        self.assertTrue(limits.basic.flags & 0x400, "no JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION")

    @unittest.skipUnless(os.name == "nt", "error modes belong to Windows")
    def test_the_real_worker_suppresses_error_dialogs(self):
        # The error mode is inherited, so the launcher clears it before starting the real worker: a caller that
        # already set it would prove nothing. The worker reports the mode it runs with.
        launcher = ("import ctypes, json, subprocess, sys; ctypes.WinDLL('kernel32').SetErrorMode(0); "
                    "r = subprocess.run(json.loads(sys.argv[1]), input=sys.argv[2].encode(), capture_output=True, "
                    "creationflags=0x08000000, timeout=60); sys.stdout.write(r.stdout.decode())")
        request = '{"path": "%s"}' % str(self.root / "missing").replace("\\", "\\\\")
        out = subprocess.run([sys.executable, "-I", "-B", "-c", launcher,
                              json.dumps(windows_recycle._worker_command()), request],
                             capture_output=True, text=True, timeout=90, creationflags=0x08000000, check=True)
        reply = json.loads(out.stdout)
        self.assertEqual(reply["error_mode"] & 0x3, 0x3, "the worker did not set its error mode")
        self.assertTrue(reply["error"], "a failed recycle must report a non-empty error")

    def test_the_worker_interpreter_is_picked_and_falls_back(self):
        base = self.root / "python-base.exe"
        base.write_bytes(b"")  # only has to exist: picking never runs it
        other = self.root / "not-an-interpreter.exe"
        other.write_bytes(b"")
        pick = windows_recycle._interpreters
        with patch.object(sys, "prefix", "venv"), patch.object(sys, "base_prefix", "base"):
            with patch.object(sys, "_base_executable", str(base), create=True):
                self.assertEqual(pick(), [str(base), sys.executable], "a venv starts its base interpreter first")
            with patch.object(sys, "_base_executable", str(self.root / "python-missing.exe"), create=True):
                self.assertEqual(pick(), [sys.executable], "a missing base interpreter is never chosen")
            with patch.object(sys, "_base_executable", str(other), create=True):
                self.assertEqual(pick(), [sys.executable], "a file not named python* is never chosen")
        with patch.object(sys, "prefix", "same"), patch.object(sys, "base_prefix", "same"), \
                patch.object(sys, "_base_executable", str(base), create=True):
            self.assertEqual(pick(), [sys.executable], "outside a venv the running interpreter is used")
        # Starting: an interpreter that cannot be launched falls back to the next, and the real worker answers.
        commands = [windows_recycle._worker_command(str(self.root / "python-missing.exe")),
                    windows_recycle._worker_command(sys.executable)]
        result, timed_out = windows_recycle._run_item(str(self.root / "missing"), self.item.lstat(), 60, commands)
        self.assertFalse(timed_out)
        self.assertIsInstance(result, str)
        self.assertTrue(result, "the fallback interpreter's worker should report the missing item")
        self.assertNotIn("could not run", result)

    def test_the_worker_skips_site(self):
        command = windows_recycle._worker_command()
        self.assertIn("-S", command, "site (and every .pth file in site-packages) must not run in the worker")
        self.assertIn("-I", command)

    def test_the_worker_output_files_never_outlive_the_item(self):
        folder = self.root / "tmp"
        folder.mkdir()
        quick = [sys.executable, "-I", "-B", "-c", "import sys; sys.stdin.read(); print('{\"error\": null}')"]
        sleeper = [sys.executable, "-I", "-B", "-c", "import time; time.sleep(120)"]
        with patch.object(tempfile, "tempdir", str(folder)):
            windows_recycle._run_item(str(self.item), self.item.lstat(), 30, quick)
            self.assertEqual(os.listdir(folder), [], "after a normal run")
            windows_recycle._run_item(str(self.item), self.item.lstat(), 1.0, sleeper)
            self.assertEqual(os.listdir(folder), [], "after a timeout")
            with patch.object(windows_recycle, "_deliver", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    windows_recycle._run_item(str(self.item), self.item.lstat(), 30, sleeper)
            self.assertEqual(os.listdir(folder), [], "after an interrupted caller")
            with patch.object(windows_recycle.os, "getcwd", return_value=str(folder)):
                with self.assertRaisesRegex(OSError, "working directory"):
                    windows_recycle._ProcessTree(quick)
            self.assertEqual(os.listdir(folder), [])

    def test_a_large_request_to_a_worker_that_never_reads_still_times_out(self):
        trees = []
        real = windows_recycle._ProcessTree.__init__

        def record(tree, command):
            real(tree, command)
            trees.append(tree)

        sleeper = [sys.executable, "-I", "-B", "-c", "import time; time.sleep(30)"]
        huge = str(self.root / ("\u00e9" * 200)) * 300  # far past a pipe buffer once JSON-escaped
        started = time.monotonic()
        with patch.object(windows_recycle._ProcessTree, "__init__", record):
            result, timed_out = windows_recycle._run_item(huge, self.item.lstat(), 2.0, sleeper)
        # The margin covers the kill and the read-only Bin lookup; a blocked write held this for 30 s.
        self.assertLess(time.monotonic() - started, 2.0 + 15.0, "writing the request blocked past the timeout")
        self.assertTrue(timed_out)
        self.assertIn("recycle timed out", result)
        self.addCleanup(_stop_if_alive, trees[0].proc.pid)
        self.assertTrue(_gone_soon(trees[0].proc.pid), "the worker survived its timeout")

    @unittest.skipUnless(os.name == "nt", "trailing dots and spaces are stripped only by Windows")
    def test_a_folder_ending_in_a_dot_in_the_middle_of_the_path_is_left_in_place(self):
        prefix = "\\\\?\\" + os.path.realpath(str(self.root))
        plain = self.root / "a"
        plain.mkdir()
        (plain / "file").write_bytes(b"the plain folder's file")
        for folder in ("a.", "a "):
            exact = prefix + "\\" + folder
            os.mkdir(exact)  # only a \\?\ path can create these names
            with open(exact + "\\file", "wb") as made:
                made.write(b"the odd folder's file")
            self.addCleanup(os.rmdir, exact)  # cleanups run last-in first-out: the file goes first
            self.addCleanup(os.remove, exact + "\\file")
            for spelled in (str(self.root) + "\\" + folder + "\\file", exact + "\\file"):
                result = windows_recycle.recycle([spelled])
                self.assertTrue(result[spelled].startswith("left in place"), result)
                self.assertTrue(os.path.exists(exact + "\\file"), "the odd folder's file went")
                self.assertEqual((plain / "file").read_bytes(), b"the plain folder's file", "the wrong file went")

    def test_the_bin_lookup_finds_dotfiles_and_extensionless_payloads(self):
        owner = self.root / "fake-bin" / "S-1-5-21-fixture"
        owner.mkdir(parents=True)
        root = str(self.root / "fake-bin")
        decoy = owner / "$RDECOY.txt"
        decoy.write_bytes(b"another recycled item")
        (owner / "$IDECOY.txt").write_bytes(_bin_info_v2("C:\\elsewhere\\decoy.txt"))
        # A dotfile (splitext sees no extension, the $R name keeps ".gitignore") and a dotted folder whose $R
        # name kept no extension: neither may be skipped.
        for name, payload_name in ((".gitignore", "$RX1.gitignore"), ("folder.v2", "$RX2")):
            item = self.root / name
            if name == "folder.v2":
                item.mkdir()
            else:
                item.write_bytes(b"fixture")
            prior = item.lstat()
            expected = windows_recycle._record_spelling(item)
            payload = owner / payload_name
            os.rename(item, payload)  # a rename keeps the identity, as RecycleItem's does
            (owner / ("$I" + payload_name[2:])).write_bytes(_bin_info_v2(expected))
            self.assertEqual(windows_recycle._find_in_bin(str(item), prior, root, expected), payload, name)

    def test_a_command_may_start_with_a_path_object(self):
        quick = [Path(sys.executable), "-I", "-B", "-c", "import sys; sys.stdin.read(); print('{\"error\": null}')"]
        self.assertEqual(windows_recycle._run_item(str(self.item), self.item.lstat(), 30, quick), (None, False))

    def test_the_request_is_written_in_full_even_in_pieces(self):
        class Trickle:
            def __init__(self):
                self.data, self.closed = b"", False

            def write(self, chunk):
                piece = bytes(chunk[:7])  # an unbuffered pipe may take only part of a write
                self.data += piece
                return len(piece)

            def close(self):
                self.closed = True

        stdin = Trickle()
        tree = type("Tree", (), {})()
        tree.proc = type("Proc", (), {"stdin": stdin})()
        request = b'{"path": "' + b"x" * 500 + b'"}'
        self.assertTrue(windows_recycle._deliver(tree, request, time.monotonic() + 10))
        self.assertEqual(stdin.data, request)
        self.assertTrue(stdin.closed)

    def test_a_caller_running_in_its_configured_temp_directory_is_not_refused(self):
        folder = self.root / "tmp"
        folder.mkdir()
        quick = [sys.executable, "-I", "-B", "-c", "import sys; sys.stdin.read(); print('{\"error\": null}')"]
        with patch.object(tempfile, "tempdir", str(folder)), \
                patch.object(windows_recycle.os, "getcwd", return_value=str(folder)), \
                patch.dict(os.environ, {"TEMP": str(folder), "TMP": str(folder), "TMPDIR": str(folder)}):
            self.assertEqual(windows_recycle._run_item(str(self.item), self.item.lstat(), 30, quick), (None, False))
        self.assertEqual(os.listdir(folder), [])

    @unittest.skipUnless(os.name == "nt", "trailing dots and spaces are stripped only by Windows")
    def test_a_name_ending_in_a_dot_or_space_is_left_in_place(self):
        prefix = "\\\\?\\" + os.path.realpath(str(self.root))
        sibling = self.root / "name"
        sibling.write_bytes(b"the sibling")
        for leaf in ("name.", "name "):
            exact = prefix + "\\" + leaf
            with open(exact, "wb") as made:  # only a \\?\ path can create these names
                made.write(b"the odd name")
            self.addCleanup(os.remove, exact)  # runs before the folder cleanup, which cannot spell it
            for spelled in (str(self.root) + "\\" + leaf, exact):
                result = windows_recycle.recycle([spelled])
                self.assertTrue(result[spelled].startswith("left in place"), result)
                self.assertTrue(os.path.exists(exact), "the odd-named item went")
                self.assertEqual(sibling.read_bytes(), b"the sibling", "its sibling went instead")

    @unittest.skipUnless(os.name == "nt", "taskkill belongs to Windows")
    def test_taskkill_is_named_by_its_full_system_path(self):
        command = windows_recycle._taskkill_command(1234)
        self.assertTrue(os.path.isabs(command[0]), command[0])
        self.assertEqual(Path(command[0]).name.casefold(), "taskkill.exe")
        self.assertEqual(Path(command[0]).parent.name.casefold(), "system32")
        self.assertEqual(command[1:], ["/T", "/F", "/PID", "1234"])
        environment = {k: v for k, v in os.environ.items() if k.casefold() not in ("systemroot", "windir")}
        with patch.dict(os.environ, environment, clear=True):
            fallback = windows_recycle._taskkill_command(1234)
        self.assertEqual(fallback[0].casefold(), command[0].casefold(),
                         "no SystemRoot/windir: the system directory comes from Windows")
        self.assertEqual(fallback[1:], command[1:])

    @unittest.skipUnless(os.name == "nt", "the job object belongs to Windows")
    def test_a_failed_kill_without_a_job_never_blocks_the_caller(self):
        stuck = subprocess.TimeoutExpired("taskkill", 10)
        started = time.monotonic()
        with patch.object(windows_recycle._ProcessTree, "_job_for", return_value=None), \
                patch.object(windows_recycle.subprocess, "run", side_effect=stuck):
            result = windows_recycle.recycle([self.item], timeout=1.0, _command=self.hang)
        elapsed = time.monotonic() - started
        self._pids()  # nobody could kill this worker: cleanup does
        self.assertLess(elapsed, 15.0, "closing the worker's output waited on a worker nobody could kill")
        self.assertIn("the worker may still be running", result[str(self.item)])
        self.assertEqual(self.item.read_bytes(), b"scratch fixture")

    def test_an_empty_error_is_never_reported_as_success(self):
        self.assertEqual(windows_recycle._describe(OSError()), "OSError")
        empty = [sys.executable, "-I", "-B", "-c", "import sys; sys.stdin.read(); print('{\"error\": \"\"}')"]
        result, _ = windows_recycle._run_item(str(self.item), self.item.lstat(), 30, empty)
        self.assertIsInstance(result, str)
        self.assertTrue(result, "an empty error string reads as success to every caller")

    def test_bin_records_are_read_in_both_versions_and_refused_when_malformed(self):
        original = "C:\\Users\\fixture\\file.txt"
        v1 = (1).to_bytes(8, "little") + bytes(16) + (original + chr(0)).encode("utf-16-le").ljust(520, b"\0")
        cases = {"v2": (_bin_info_v2(original), original), "v1": (v1, original),
                 "truncated v2": (_bin_info_v2(original)[:40], None), "garbage": (b"\xff" * 64, None),
                 "too short": (b"\x02\x00", None), "zero length": ((2).to_bytes(8, "little") + bytes(20), None), "short v1": (v1[:300], None)}
        for name, (data, expected) in cases.items():
            record = self.root / f"$I{name.replace(' ', '-')}.txt"
            record.write_bytes(data)
            self.assertEqual(windows_recycle._bin_record(record), expected, name)

    @unittest.skipUnless(os.name == "nt", "8.3 names and \\\\?\\ paths belong to Windows")
    def test_the_record_spelling_is_the_long_path_without_a_device_prefix(self):
        long_leaf = self.root / "a long file name for the bin.txt"
        long_leaf.write_bytes(b"fixture")
        spelled = windows_recycle._record_spelling(long_leaf)
        self.assertEqual(spelled.casefold(), os.path.realpath(long_leaf).casefold())
        self.assertFalse(spelled.startswith("\\\\?\\"))
        self.assertEqual(windows_recycle._record_spelling("\\\\?\\" + os.path.realpath(long_leaf)).casefold(),
                         spelled.casefold())
        short = _short_name(long_leaf)
        if short is not None and short.name.casefold() != long_leaf.name.casefold():  # 8.3 names enabled here
            self.assertEqual(windows_recycle._record_spelling(short).casefold(), spelled.casefold())
        self.assertTrue(windows_recycle._same_record(spelled.upper(), spelled.lower()))

    @unittest.skipUnless(os.name == "nt", "the Shell move belongs to Windows")
    def test_a_normal_recycle_requires_its_bin_record(self):
        payload = self.root / "$RFIXTURE.txt"
        record = self.root / "$IFIXTURE.txt"
        shell = Mock()
        shell.recycle_item.side_effect = lambda path, _bin: payload
        expected = windows_recycle._record_spelling(self.item)
        with patch.object(windows_recycle, "_confirmed_move"):
            with self.assertRaisesRegex(OSError, "record is missing or names another path"):
                windows_recycle._recycle_one(shell, self.item, object())
            record.write_bytes(_bin_info_v2(os.path.join(os.path.dirname(expected), "another.txt")))
            with self.assertRaisesRegex(OSError, "record is missing or names another path"):
                windows_recycle._recycle_one(shell, self.item, object())
            record.write_bytes(_bin_info_v2(expected.upper()))
            windows_recycle._recycle_one(shell, self.item, object())  # names the item: accepted

    def test_a_bin_payload_counts_only_with_its_record_naming_the_item(self):
        prior = self.item.lstat()
        expected = windows_recycle._record_spelling(self.item)  # taken while the item exists, as recycle() does
        owner = self.root / "fake-bin" / "S-1-5-21-fixture"
        owner.mkdir(parents=True)
        payload = owner / "$RFIXTURE.txt"
        os.rename(self.item, payload)  # a rename keeps the identity, as RecycleItem's does
        root = str(self.root / "fake-bin")
        find = windows_recycle._find_in_bin
        self.assertIsNone(find(str(self.item), prior, root, expected), "a payload without $I")
        record = owner / "$IFIXTURE.txt"
        record.write_bytes(_bin_info_v2(os.path.join(os.path.dirname(expected), "another.txt")))
        self.assertIsNone(find(str(self.item), prior, root, expected), "a $I naming another path")
        record.write_bytes(_bin_info_v2(os.path.join(os.path.realpath(str(self.root)), self.item.name)))
        self.assertEqual(find(str(self.item), prior, root, expected), payload)
        self.assertIsNone(find(str(self.item), (self.root / "fake-bin").lstat(), root, expected),
                          "a payload with another identity")

    def test_a_gone_source_is_recycled_only_when_the_bin_holds_the_same_item(self):
        prior = self.item.lstat()
        missing = self.root / "moved-away"
        with patch.object(windows_recycle, "_find_in_bin", return_value=Path("C:/$Recycle.Bin/sid/$Rfixture")):
            self.assertIsNone(windows_recycle._adjudicate(missing, prior, "recycle timed out"))
        with patch.object(windows_recycle, "_find_in_bin", return_value=None):
            self.assertEqual(windows_recycle._adjudicate(missing, prior, "recycle timed out"),
                             "unknown: recycle timed out; check the Recycle Bin")
        self.assertEqual(windows_recycle._adjudicate(self.item, prior, "recycle timed out"), TIMED_OUT)

    def test_worker_reply_is_passed_through_and_a_broken_worker_is_judged_from_disk(self):
        reply = [sys.executable, "-I", "-B", "-c",
                 "import sys; sys.stdin.read(); print('{\"error\": \"Windows rejected recycling\"}')"]
        result, timed_out = windows_recycle._run_item(str(self.item), self.item.lstat(), 30, reply)
        self.assertEqual((result, timed_out), ("Windows rejected recycling", False))
        broken = [sys.executable, "-I", "-B", "-c", "import sys; sys.stdin.read(); sys.exit('boom')"]
        result, timed_out = windows_recycle._run_item(str(self.item), self.item.lstat(), 30, broken)
        self.assertFalse(timed_out)
        self.assertTrue(result.startswith("left in place, possibly partly recycled: recycle worker failed"), result)
        self.assertIn("boom", result)
        self.assertEqual(self.item.read_bytes(), b"scratch fixture")

    @unittest.skipUnless(os.name == "nt", "console window flags exist only on Windows")
    def test_worker_is_started_hidden_and_never_detached(self):
        seen = []
        real = subprocess.Popen

        def spy(*args, **kwargs):
            seen.append(kwargs.get("creationflags", 0))
            return real(*args, **kwargs)

        quick = [sys.executable, "-I", "-B", "-c", "import sys; sys.stdin.read(); print('{\"error\": null}')"]
        with patch.object(windows_recycle.subprocess, "Popen", spy):
            windows_recycle._run_item(str(self.item), self.item.lstat(), 30, quick)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0] & 0x08000000, "worker not started with CREATE_NO_WINDOW")
        self.assertFalse(seen[0] & 0x00000008, "worker started with DETACHED_PROCESS")

    @unittest.skipUnless(os.name == "nt", "a real Recycle Bin exists only on Windows")
    def test_real_recycle_is_verified_and_found_in_the_bin_by_identity(self):
        prior = self.item.lstat()
        expected = windows_recycle._record_spelling(self.item)
        other = self.root / "other.txt"
        other.write_bytes(b"other fixture")
        result = windows_recycle.recycle([self.item])  # the worker also checks the $I record on this path
        self.assertEqual(result, {str(self.item): None})
        self.assertFalse(os.path.lexists(self.item))
        self.assertIsNotNone(windows_recycle._find_in_bin(str(self.item), prior, expected=expected))
        self.assertIsNone(windows_recycle._find_in_bin(str(self.item), other.lstat(), expected=expected),
                          "matched another item")
        self.assertIsNone(windows_recycle._find_in_bin(str(other), prior), "matched a record of another path")


class WindowsRecycleTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="recycle-receipt-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.original = self.root / "file.txt"
        self.original.write_bytes(b"scratch fixture")

    @unittest.skipUnless(os.name == "nt", "Windows Shell integration")
    def test_windows_recycles_a_file_and_a_directory_and_reports_missing_items(self):
        folder = self.root / "directory"
        folder.mkdir()
        (folder / "nested.txt").write_bytes(b"nested fixture")
        missing = self.root / "missing"
        result = windows_recycle.recycle([self.original, folder, missing])
        self.assertIsNone(result[str(self.original)])
        self.assertIsNone(result[str(folder)])
        self.assertFalse(self.original.exists())
        self.assertFalse(folder.exists())
        self.assertIsNotNone(result[str(missing)])
        self.assertTrue(result[str(missing)], "a missing item must report a non-empty error")

    def test_rejected_volume_does_not_call_the_move(self):
        shell = Mock()
        shell.check_volume.side_effect = OSError("The source volume disables recycling")
        with self.assertRaisesRegex(OSError, "disables recycling"):
            windows_recycle._recycle_one(shell, self.original, object())
        shell.recycle_item.assert_not_called()
        self.assertEqual(self.original.read_bytes(), b"scratch fixture")

    def test_receipt_outside_the_bin_is_refused(self):
        with self.assertRaisesRegex(OSError, "outside the Recycle Bin"):
            windows_recycle._confirmed_move(self.original, self.original.lstat(), self.original)

    def test_receipt_for_different_bytes_is_refused(self):
        destination = Mock(parts=("C:\\", "$Recycle.Bin", "sid", "fixture"))
        prior = self.original.lstat()
        destination.lstat.return_value = Mock(st_dev=prior.st_dev, st_ino=prior.st_ino + 1)
        with self.assertRaisesRegex(OSError, "does not match"):
            windows_recycle._confirmed_move(self.original, prior, destination)

    def test_receipt_does_not_hide_an_existing_source(self):
        destination = Mock(parts=("C:\\", "$Recycle.Bin", "sid", "fixture"))
        prior = self.original.lstat()
        destination.lstat.return_value = prior
        with self.assertRaisesRegex(OSError, "source path still exists"):
            windows_recycle._confirmed_move(self.original, prior, destination)


class _Stop(Exception):
    pass


def _short_name(path):
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    return Path(buf.value) if n else None


@unittest.skipUnless(os.name == "nt", "8.3 short names and junctions are Windows-only")
class WindowsRecycleLandingTests(unittest.TestCase):
    """GitHub's runner profile is RUNNER~1 (an 8.3 short name): a short name spells the same place, a junction does not."""

    def setUp(self):
        folder = TemporaryDirectory(prefix="recycle-landing-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.shell = Mock()
        self.shell.recycle_item.side_effect = _Stop

    def test_an_8dot3_short_name_reaches_the_move(self):
        long_dir = self.root / "a long folder name"
        long_dir.mkdir()
        (long_dir / "file.txt").write_bytes(b"fixture")
        short = _short_name(long_dir)
        if short is None or short.name.casefold() == long_dir.name.casefold():
            self.skipTest("8.3 short names are disabled on this volume")
        with self.assertRaises(_Stop):
            windows_recycle._recycle_one(self.shell, short / "file.txt", object())
        self.shell.recycle_item.assert_called_once()

    def test_a_case_difference_reaches_the_move(self):
        (self.root / "File.txt").write_bytes(b"fixture")
        with self.assertRaises(_Stop):
            windows_recycle._recycle_one(self.shell, self.root / "FILE.TXT", object())

    def test_a_junction_above_the_item_is_still_refused(self):
        import _winapi
        real = self.root / "real"
        real.mkdir()
        (real / "file.txt").write_bytes(b"fixture")
        link = self.root / "link"
        _winapi.CreateJunction(str(real), str(link))
        self.addCleanup(os.rmdir, link)
        with self.assertRaisesRegex(OSError, "link or mount"):
            windows_recycle._recycle_one(self.shell, link / "file.txt", object())
        self.shell.recycle_item.assert_not_called()
        self.assertEqual((real / "file.txt").read_bytes(), b"fixture")

    def test_an_unexpandable_path_is_refused(self):
        (self.root / "file.txt").write_bytes(b"fixture")
        original = windows_recycle._long_path if hasattr(windows_recycle, "_long_path") else None
        self.assertIsNotNone(original, "windows_recycle._long_path is missing")
        windows_recycle._long_path = Mock(side_effect=OSError("GetLongPathNameW failed"))
        self.addCleanup(setattr, windows_recycle, "_long_path", original)
        with self.assertRaisesRegex(OSError, "GetLongPathNameW"):
            windows_recycle._recycle_one(self.shell, self.root / "file.txt", object())
        self.shell.recycle_item.assert_not_called()
