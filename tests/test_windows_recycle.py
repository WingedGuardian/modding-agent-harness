import ctypes
import os
import signal
import subprocess
import sys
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
        with patch.object(windows_recycle._ProcessTree, "kill_tree", side_effect=stuck):
            result = windows_recycle.recycle(items, timeout=1.0, _command=self.hang)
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
                patch.object(windows_recycle.subprocess.Popen, "communicate", side_effect=KeyboardInterrupt):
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
    def test_the_worker_suppresses_error_dialogs(self):
        # The error mode is inherited, so the probe clears it first: a caller that already set it proves nothing.
        probe = ("import ctypes, sys; sys.path.insert(0, sys.argv[1]); from modding_harness import windows_recycle "
                 "as w; k = ctypes.WinDLL('kernel32'); k.SetErrorMode(0); w._quiet_errors(); print(k.GetErrorMode())")
        out = subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(Path(windows_recycle.__file__).parents[1])],
                             capture_output=True, text=True, timeout=60, creationflags=0x08000000, check=True)
        mode = int(out.stdout.strip())
        self.assertEqual(mode & 0x3, 0x3, "SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX not set")

    @unittest.skipUnless(os.name == "nt", "taskkill belongs to Windows")
    def test_taskkill_is_named_by_its_full_system_path(self):
        command = windows_recycle._taskkill_command(1234)
        self.assertTrue(os.path.isabs(command[0]), command[0])
        self.assertEqual(Path(command[0]).name.casefold(), "taskkill.exe")
        self.assertEqual(Path(command[0]).parent.name.casefold(), "system32")
        self.assertEqual(command[1:], ["/T", "/F", "/PID", "1234"])

    def test_a_bin_payload_counts_only_with_its_record_naming_the_item(self):
        prior = self.item.lstat()
        original = os.path.join(os.path.realpath(str(self.root)), self.item.name)
        owner = self.root / "fake-bin" / "S-1-5-21-fixture"
        owner.mkdir(parents=True)
        payload = owner / "$RFIXTURE.txt"
        os.rename(self.item, payload)  # a rename keeps the identity, as RecycleItem's does
        root = str(self.root / "fake-bin")
        self.assertIsNone(windows_recycle._find_in_bin(str(self.item), prior, root), "a payload without $I")
        record = owner / "$IFIXTURE.txt"
        record.write_bytes(_bin_info_v2(os.path.join(os.path.realpath(str(self.root)), "another.txt")))
        self.assertIsNone(windows_recycle._find_in_bin(str(self.item), prior, root), "a $I naming another path")
        record.write_bytes(_bin_info_v2(original))
        self.assertEqual(windows_recycle._find_in_bin(str(self.item), prior, root), payload)
        self.assertIsNone(windows_recycle._find_in_bin(str(self.item), (self.root / "fake-bin").lstat(), root),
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
        other = self.root / "other.txt"
        other.write_bytes(b"other fixture")
        result = windows_recycle.recycle([self.item])
        self.assertEqual(result, {str(self.item): None})
        self.assertFalse(os.path.lexists(self.item))
        self.assertIsNotNone(windows_recycle._find_in_bin(str(self.item), prior))
        self.assertIsNone(windows_recycle._find_in_bin(str(self.item), other.lstat()), "matched another item")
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
        self.assertTrue(result[str(missing)])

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
