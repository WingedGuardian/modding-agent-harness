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


class BudgetScopeTests(unittest.TestCase):
    """User ruling 2026-11-29: hard caps bound the automatic background run only; a command the user runs is not
    throttled beyond below-normal priority."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.calls = []
        from contextlib import contextmanager

        @contextmanager
        def capped():
            self.calls.append("capped")
            yield None

        for name in ("windows_budget", "posix_budget"):
            original = getattr(budget, name)
            setattr(budget, name, capped)
            self.addCleanup(setattr, budget, name, original)
        original_priority = budget.directed_priority
        budget.directed_priority = lambda: self.calls.append("below-normal")
        self.addCleanup(setattr, budget, "directed_priority", original_priority)

    def test_the_background_run_is_capped(self):
        self.assertEqual(budget.run(self.root, lambda: 5), 5)
        self.assertEqual(self.calls, ["capped"])

    def test_a_directed_command_gets_priority_only(self):
        self.assertEqual(budget.run(self.root, lambda: 6, directed=True), 6)
        self.assertEqual(self.calls, ["below-normal"])

    def test_a_directed_command_never_runs_beside_a_background_worker(self):
        ran = []
        with budget.worker_slot(self.root) as acquired:
            self.assertTrue(acquired)
            self.assertEqual(budget.run(self.root, lambda: ran.append(1), busy_code=3, directed=True, wait=0), 1)
        self.assertEqual((ran, self.calls), ([], []))

    def test_a_directed_command_waits_for_the_background_worker_then_runs(self):
        import threading
        held, release = threading.Event(), threading.Event()

        def background():
            with budget.worker_slot(self.root) as acquired:
                self.assertTrue(acquired)
                held.set()
                release.wait(10)

        worker = threading.Thread(target=background)
        worker.start()
        self.addCleanup(worker.join, 10)
        self.assertTrue(held.wait(10))
        threading.Timer(1.5, release.set).start()
        self.assertEqual(budget.run(self.root, lambda: 7, directed=True, wait=20), 7)
        self.assertEqual(self.calls, ["below-normal"])

    def test_a_directed_command_holds_the_slot_while_it_works(self):
        def probe():
            with budget.worker_slot(self.root) as acquired:
                return 9 if acquired else 0
        self.assertEqual(budget.run(self.root, probe, directed=True, wait=0), 0)
        self.assertEqual(budget.run(self.root, probe), 0)   # and so does the background run

    def test_the_background_run_still_skips_a_busy_slot_at_once(self):
        with budget.worker_slot(self.root) as acquired:
            self.assertTrue(acquired)
            self.assertEqual(budget.run(self.root, lambda: 0, busy_code=0), 0)
        self.assertEqual(self.calls, [])

    def test_the_background_cpu_cap_is_ten_percent_of_the_machine(self):
        # Windows JOBOBJECT_CPU_RATE_CONTROL counts cycles per 10,000.
        self.assertEqual(budget.CPU_RATE, 1000)

    @unittest.skipUnless(os.name == "nt", "Windows priority classes")
    def test_directed_priority_really_sets_below_normal(self):
        # The child starts at NORMAL. A parent Job that pins the priority class (rb runs jobs at idle priority while a
        # game is running) overrides SetPriorityClass, so that environment cannot express the effect: skip, counted.
        script = """
import ctypes as c, sys
sys.path.insert(0, sys.argv[1])
from modding_harness.housekeep_budget import directed_priority
k = c.WinDLL("kernel32"); k.GetCurrentProcess.restype = c.c_void_p
k.GetPriorityClass.argtypes = (c.c_void_p,)
before = k.GetPriorityClass(k.GetCurrentProcess())
directed_priority()
print(hex(before), hex(k.GetPriorityClass(k.GetCurrentProcess())))
"""
        argv = [sys.executable, "-B", "-c", script, str(Path(budget.__file__).parents[1])]
        result = subprocess.run(argv, capture_output=True, text=True, timeout=15,
                                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.NORMAL_PRIORITY_CLASS)
        self.assertEqual(result.returncode, 0, result.stderr)
        before, after = result.stdout.split()
        if before != "0x20":
            self.skipTest("a parent Job pins this process's priority class at " + before)
        self.assertEqual(after, "0x4000")
