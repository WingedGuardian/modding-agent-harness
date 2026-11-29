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

# A fake worker that stalls like a hung RecycleItem: it starts a hidden grandchild, records its own pid, the
# grandchild's and (on Windows) its own conhost.exe, then sleeps. It never touches the item.
HANG_WORKER = r'''
import ctypes, os, subprocess, sys, time
flags = {"creationflags": 0x08000000} if os.name == "nt" else {}
grandchild = subprocess.Popen([sys.executable, "-I", "-B", "-c", "import time; time.sleep(120)"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              **flags)
hosts = []
if os.name == "nt":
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
        if entry.parent == os.getpid() and entry.exe.lower() == "conhost.exe":
            hosts.append(entry.pid)
        more = k.Process32NextW(snap, ctypes.byref(entry))
    k.CloseHandle(snap)
with open(sys.argv[1], "w") as pids:
    pids.write(" ".join(str(pid) for pid in [os.getpid(), grandchild.pid, *hosts]))
time.sleep(120)
'''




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
        self.hang = [sys.executable, "-I", "-B", str(script), str(self.pidfile)]

    def _pids(self):
        self.assertTrue(self.pidfile.exists(), "the fake worker never started")
        pids = [int(part) for part in self.pidfile.read_text().split()]
        for pid in pids:
            self.addCleanup(_stop_if_alive, pid)
        return pids

    def test_hanging_worker_returns_within_timeout_and_its_process_tree_is_gone(self):
        timeout = 2.0
        started = time.monotonic()
        result = windows_recycle.recycle([self.item], timeout=timeout, _command=self.hang)
        elapsed = time.monotonic() - started
        child, grandchild, *hosts = self._pids()
        self.assertLess(elapsed, timeout + 5.0)
        self.assertEqual(result, {str(self.item): "left in place: recycle timed out"})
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
        self.assertTrue(result[str(folder)].startswith("left in place: recycle timed out"))
        self.assertEqual((folder / "nested.txt").read_bytes(), b"nested fixture")
        self.assertEqual(self.item.read_bytes(), b"scratch fixture")

    def test_repeated_timeouts_stop_the_batch_and_leave_every_item(self):
        items = [self.root / f"item{n}.txt" for n in range(windows_recycle.MAX_CONSECUTIVE_TIMEOUTS + 1)]
        for item in items:
            item.write_bytes(b"batch fixture")
        started = time.monotonic()
        result = windows_recycle.recycle(items, timeout=1.0, _command=self.hang)
        self.assertLess(time.monotonic() - started, windows_recycle.MAX_CONSECUTIVE_TIMEOUTS * 1.0 + 10.0)
        self._pids()
        for item in items[:-1]:
            self.assertEqual(result[str(item)], "left in place: recycle timed out")
        self.assertIn("not attempted", result[str(items[-1])])
        self.assertTrue(all(item.read_bytes() == b"batch fixture" for item in items))

    def test_a_gone_source_is_recycled_only_when_the_bin_holds_the_same_item(self):
        prior = self.item.lstat()
        missing = self.root / "moved-away"
        with patch.object(windows_recycle, "_find_in_bin", return_value=Path("C:/$Recycle.Bin/sid/$Rfixture")):
            self.assertIsNone(windows_recycle._adjudicate(missing, prior, "recycle timed out"))
        with patch.object(windows_recycle, "_find_in_bin", return_value=None):
            self.assertEqual(windows_recycle._adjudicate(missing, prior, "recycle timed out"),
                             "unknown: recycle timed out; check the Recycle Bin")
        self.assertEqual(windows_recycle._adjudicate(self.item, prior, "recycle timed out"),
                         "left in place: recycle timed out")

    def test_worker_reply_is_passed_through_and_a_broken_worker_is_judged_from_disk(self):
        reply = [sys.executable, "-I", "-B", "-c",
                 "import sys; sys.stdin.read(); print('{\"error\": \"Windows rejected recycling\"}')"]
        result, timed_out = windows_recycle._run_item(str(self.item), self.item.lstat(), 30, reply)
        self.assertEqual((result, timed_out), ("Windows rejected recycling", False))
        broken = [sys.executable, "-I", "-B", "-c", "import sys; sys.stdin.read(); sys.exit('boom')"]
        result, timed_out = windows_recycle._run_item(str(self.item), self.item.lstat(), 30, broken)
        self.assertFalse(timed_out)
        self.assertTrue(result.startswith("left in place: recycle worker failed"), result)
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
        result = windows_recycle.recycle([self.item])
        self.assertEqual(result, {str(self.item): None})
        self.assertFalse(os.path.lexists(self.item))
        self.assertIsNotNone(windows_recycle._find_in_bin(str(self.item), prior))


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
