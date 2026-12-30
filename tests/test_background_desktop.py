"""Programs started on a private desktop stay there, and never reach the user's. Real Windows calls, a stand-in window."""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import venv
from pathlib import Path
from unittest import mock

from modding_harness import background_desktop as bd

STAND_IN = Path(__file__).with_name("stand_in_window.py")


class PortableTests(unittest.TestCase):
    def test_the_module_loads_on_every_system(self):
        self.assertEqual(bd.parse_start("2026-10-16T14:00:00.1234567Z").microsecond, 123456)

    def test_nothing_here_can_switch_the_shown_desktop(self):
        code = "\n".join(line.split("#")[0] for line in Path(bd.__file__).read_text(encoding="utf-8").splitlines())
        self.assertNotIn('"SwitchDesktop"', code)
        self.assertNotIn(".SwitchDesktop", code)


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
        if bd.process_alive(pid, record["start_time"]):
            bd.terminate_verified(pid, record["start_time"])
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
        windows = self.desktop.windows(pid)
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
        created = bd.process_generation(child)[0].isoformat()
        self.addCleanup(lambda: bd.process_alive(child, created) and bd.terminate_verified(child, created))
        self.said("window")
        self.assertEqual(self.desktop.boundary([child])["private_window_pids"], [child])
        self.assertTrue(self.desktop.boundary([child])["isolated"])
        self.close_window(child)
        self.assertEqual(self.desktop.wait(parent, 15), 5)

    def test_waiting_ends_without_an_answer_while_the_program_runs(self):
        pid = self.start()
        self.said("window")
        for timeout in (0.2, 0, -0.5, -0.001):
            with self.subTest(timeout):
                began = time.monotonic()
                self.assertIsNone(self.desktop.wait(pid, timeout))
                self.assertLess(time.monotonic() - began, 5)

    def run_python(self, code):
        pid, record = self.desktop.start([sys.executable, "-B", "-c", code], self.tmp.name, output=self.output)
        self.addCleanup(self._end, pid, record)
        return pid

    def test_a_program_with_an_output_file_gets_an_end_of_input_and_both_streams(self):
        pid = self.run_python("import sys; print('read', repr(sys.stdin.read()), flush=True); sys.exit('to stderr')")
        self.assertEqual(self.desktop.wait(pid, 15), 1)
        text = (Path(self.tmp.name) / "out.txt").read_text()
        self.assertIn("read ''", text)
        self.assertIn("to stderr", text)

    def test_a_program_gets_no_other_open_file_of_the_caller(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        os.set_inheritable(writer, True)
        pid = self.run_python("import time; time.sleep(6)")
        os.close(writer)
        began = time.monotonic()
        self.assertEqual(os.read(reader, 1), b"")               # end of file: nobody else holds the writing end
        self.assertLess(time.monotonic() - began, 3)
        self.assertFalse(os.get_inheritable(self.output.fileno()))
        self.assertIsNone(self.desktop.wait(pid, 0))

    def test_the_desktop_is_opened_without_the_right_to_switch_to_it(self):
        real, asked = bd._api, []

        def api():
            user32, kernel32, w = real()
            create = user32.CreateDesktopW

            class Recorder:
                def __getattr__(self, name):
                    return getattr(user32, name)

                @staticmethod
                def CreateDesktopW(*args):
                    asked.append(args[4])
                    return create(*args)
            return Recorder(), kernel32, w
        with mock.patch.object(bd, "_api", api):
            bd.BackgroundDesktop(prefix="HarnessTest_").close()
        self.assertEqual([right & 0x100 for right in asked], [0])

    def test_a_start_that_cannot_be_proved_names_the_running_program(self):
        checks = iter([None, RuntimeError("changed")])

        def verify():
            result = next(checks, None)
            if result:
                raise result
        with mock.patch.object(self.desktop, "verify", verify), self.assertRaises(bd.LaunchIdentityError) as caught:
            self.run_python("import time; time.sleep(20)")
        record = caught.exception.record
        self.assertTrue(bd.process_alive(record["pid"], record["start_time"]))
        self._end(record["pid"], record)

    def test_a_thread_list_that_breaks_off_is_an_error_not_a_short_list(self):
        self.assertTrue(bd.process_thread_ids(os.getpid()))
        real = ctypes.get_last_error
        with mock.patch.object(bd.ctypes, "get_last_error", lambda: 5 if real() == 18 else real()):
            with self.assertRaises(OSError):
                bd.process_thread_ids(os.getpid())
            self.assertFalse(self.desktop.process_on_desktop(os.getpid(), allow_ancestry_only=True))

    def test_windows_of_a_closed_desktop_are_unknown_not_absent(self):
        self.desktop.close()
        with self.assertRaises(RuntimeError):
            self.desktop.windows(os.getpid())

    def test_the_probe_proves_isolation_also_from_a_virtual_environment(self):
        venv.create(Path(self.tmp.name) / "venv", with_pip=False)
        output = Path(self.tmp.name) / "probe.json"
        run = subprocess.run([Path(self.tmp.name) / "venv/Scripts/python.exe", "-B", bd.__file__, "--probe", output],
                             capture_output=True, text=True, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(json.loads(output.read_text())["boundary_while_window_alive"]["isolated"])
        self.assertEqual([p.name for p in Path(self.tmp.name).glob("probe*")], ["probe.json"])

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
