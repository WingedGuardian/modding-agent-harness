import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from modding_harness import housekeep_budget as budget


class HousekeepBudgetTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp_path = Path(folder.name)

    def test_paces_bytes_and_small_io_without_banking_idle_credit(self):
        clock = [0.0]
        counters = [(0, 0)]
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        pacer = budget.DiskPacer(lambda: counters[0], lambda: clock[0], sleep)
        clock[0] += 60
        counters[0] = (budget.BYTE_RATE, 0)
        pacer.checkpoint()
        counters[0] = (budget.BYTE_RATE, budget.OPERATION_RATE)
        pacer.checkpoint()
        self.assertEqual(len(sleeps), 2)
        for interval in sleeps:
            self.assertAlmostEqual(interval, 0.95)

    def test_single_slot_defers_a_second_process_and_reopens_after_exit(self):
        script = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]);"
                  "from modding_harness import housekeep_budget as b;"
                  "sys.exit(b.run(Path(sys.argv[2]), lambda: 0, busy_code=17))")
        argv = [sys.executable, "-B", "-c", script, str(Path(budget.__file__).parents[1]), str(self.tmp_path)]
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        with budget.worker_slot(self.tmp_path) as acquired:
            self.assertTrue(acquired)
            self.assertEqual(subprocess.run(argv, **flags, timeout=15).returncode, 17)
        self.assertEqual(subprocess.run(argv, **flags, timeout=15).returncode, 0)


    @unittest.skipUnless(os.name == "nt", "Windows process I/O accounting")
    def test_windows_budget_paces_a_real_zip_read(self):
        archive = self.tmp_path / "probe.zip"
        with zipfile.ZipFile(archive, "w") as zip_file:
            zip_file.writestr("payload", b"a" * (8 * 1024**2))
        script = """
import ctypes as c
import sys, time, zipfile
from ctypes import wintypes as w
sys.path.insert(0, sys.argv[1])
from modding_harness.housekeep_budget import CPU_RATE, MEMORY_LIMIT, JobLimits, windows_budget
query = c.WinDLL("kernel32", use_last_error=True).QueryInformationJobObject
query.argtypes = w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p
with windows_budget() as job:
    limits = JobLimits()
    assert query(job, 9, c.byref(limits), c.sizeof(limits), None)
    assert limits.job_memory == MEMORY_LIMIT
    rate = (w.DWORD * 2)()
    assert query(job, 15, c.byref(rate), c.sizeof(rate), None)
    assert list(rate) == [5, CPU_RATE]
    start = time.monotonic()
    with zipfile.ZipFile(sys.argv[2]) as archive, archive.open("payload") as stream:
        assert sum(map(len, iter(lambda: stream.read(64 * 1024), b""))) == 8 * 1024**2
    elapsed = time.monotonic() - start
    assert elapsed >= 1.7, elapsed
    print(elapsed)
"""
        argv = [sys.executable, "-B", "-c", script, str(Path(budget.__file__).parents[1]), str(archive)]
        result = subprocess.run(argv, capture_output=True, text=True,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
