"""A program with one plain window, like a game's, for test_background_desktop.py. It ends when its window is closed, or
after 30 seconds. With an argument, it first starts a second copy of itself without naming a desktop."""
import ctypes
import subprocess
import sys
import time
from ctypes import wintypes as w

CLASS = "HarnessStandIn"


def main():
    if len(sys.argv) > 1:
        child = subprocess.Popen([sys.executable, __file__], stdout=sys.stdout, creationflags=subprocess.CREATE_NO_WINDOW)
        print("child", child.pid, flush=True)
        return child.wait(40) or 5
    user32 = ctypes.WinDLL("user32")
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]

    class WNDCLASS(ctypes.Structure):
        _fields_ = [("style", w.UINT), ("proc", proc_type), ("extra", ctypes.c_int), ("wextra", ctypes.c_int),
                    ("instance", w.HANDLE), ("icon", w.HANDLE), ("cursor", w.HANDLE), ("brush", w.HANDLE),
                    ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]

    def handle(hwnd, message, wparam, lparam):
        if message == 0x2:                                  # WM_DESTROY
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)
    wndclass = WNDCLASS(proc=proc_type(handle), name=CLASS)
    user32.RegisterClassW(ctypes.byref(wndclass))
    user32.CreateWindowExW.restype = w.HWND
    hwnd = user32.CreateWindowExW(0, CLASS, "stand-in", 0x10CF0000, 40, 40, 320, 200, None, None, None, None)
    for _ in range(2):                                      # the first call only repeats how the program was started: hidden
        user32.ShowWindow(w.HWND(hwnd), 5)
    user32.SetTimer(w.HWND(hwnd), 1, 1000, None)            # wakes the loop, so the time limit holds
    print("window", flush=True)
    message, end = w.MSG(), time.monotonic() + 30
    while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0 and time.monotonic() < end:
        user32.DispatchMessageW(ctypes.byref(message))
    return 0


if __name__ == "__main__":
    sys.exit(main())
