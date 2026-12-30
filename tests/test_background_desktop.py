"""Programs started on a private desktop stay there, and never reach the user's. Real Windows calls, a stand-in window."""
import ctypes
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from modding_harness import background_desktop as bd

STAND_IN = Path(__file__).with_name("stand_in_window.py")


class PortableTests(unittest.TestCase):
    def test_the_module_loads_on_every_system(self):
        self.assertEqual(bd.parse_start("2026-10-16T14:00:00.1234567Z").microsecond, 123456)

    def test_the_right_to_switch_the_shown_desktop_is_never_asked_for(self):
        source = Path(bd.__file__).read_text(encoding="utf-8")
        self.assertNotIn("SwitchDesktop(", source)
        self.assertNotIn("0x100 ", source.split("def _api")[0])           # DESKTOP_SWITCHDESKTOP


@unittest.skipUnless(os.name == "nt", "Windows desktops")
class BackgroundDesktopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.desktop = bd.BackgroundDesktop(prefix="HarnessTest_")
        self.addCleanup(self.desktop.close)
        self.output = open(Path(self.tmp.name) / "out.txt", "w+b")
        self.addCleanup(self.output.close)

    def start(self, *args):
        # the base interpreter: a virtual environment's python.exe starts a second process, which owns the window
        python = getattr(sys, "_base_executable", sys.executable)
        pid, record = self.desktop.start([python, "-B", STAND_IN, *args], self.tmp.name, output=self.output)
        self.addCleanup(self._end, pid, record)
        return pid

    def _end(self, pid, record):
        if bd.process_alive(pid, record["start_time"].replace("+00:00", "Z")):
            bd.terminate_verified(pid, record["start_time"].replace("+00:00", "Z"))
        self.desktop.wait(pid, 10)

    def said(self, word):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            for line in (Path(self.tmp.name) / "out.txt").read_text().splitlines():
                if line.startswith(word):
                    return line
            time.sleep(0.05)
        self.fail("the stand-in never said {!r}".format(word))

    def close_window(self, pid):
        windows = bd.program_windows(pid, self.desktop.handle)
        self.assertEqual([x["class"] for x in windows], ["HarnessStandIn"])
        user32 = ctypes.WinDLL("user32")
        user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        self.assertTrue(user32.PostMessageW(windows[0]["hwnd"], 0x10, 0, 0))

    def test_the_window_is_on_the_private_desktop_and_not_on_the_users(self):
        before = bd.input_desktop()
        pid = self.start()
        self.said("window")
        boundary = self.desktop.boundary([pid])
        self.assertTrue(boundary["isolated"])
        self.assertEqual(boundary["private_window_pids"], [pid])
        # Windows may refuse to name another program's desktop; that is unknown, and never "somewhere else"
        self.assertTrue(self.desktop.process_on_desktop(pid, allow_ancestry_only=True))
        self.assertEqual(bd.input_desktop(), before)

    def test_only_the_programs_own_window_is_named_so_a_close_request_reaches_it(self):
        """On a private desktop Windows gives the program visible input-indicator windows of its own."""
        pid = self.start()
        self.said("window")
        time.sleep(1)
        self.close_window(pid)
        self.assertEqual(self.desktop.wait(pid, 15), 0)

    def test_a_program_it_starts_in_turn_stays_there_too(self):
        parent = self.start("starts-another")
        child = int(self.said("child").split()[1])
        self.said("window")
        self.assertEqual(self.desktop.boundary([child])["private_window_pids"], [child])
        self.assertTrue(self.desktop.boundary([child])["isolated"])
        self.close_window(child)
        self.assertEqual(self.desktop.wait(parent, 15), 5)

    def test_waiting_ends_without_an_answer_while_the_program_runs(self):
        pid = self.start()
        self.said("window")
        self.assertIsNone(self.desktop.wait(pid, 0.2))

    def test_a_name_without_the_callers_prefix_is_refused(self):
        for name in ("Default", "HarnessTest_", "HarnessTest_a\\b"):
            with self.subTest(name), self.assertRaises(ValueError):
                bd.BackgroundDesktop(name, prefix="HarnessTest_")
        with self.assertRaises(ValueError):
            bd.BackgroundDesktop(prefix="")

    def test_a_changed_input_desktop_refuses_the_start(self):
        self.desktop.original_input = "SomeOtherDesktop"
        with self.assertRaises(RuntimeError):
            self.desktop.start([sys.executable, "-c", "pass"], self.tmp.name)


if __name__ == "__main__":
    unittest.main()
