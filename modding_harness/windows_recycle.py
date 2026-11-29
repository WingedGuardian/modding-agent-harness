"""Recycle individual Windows filesystem items and verify the returned payload.

Each item is recycled in its own hidden child Python process with a deadline. A Shell extension or a cloud
placeholder can stall ``ITransferSource::RecycleItem`` indefinitely; in-process, that stall would hold the
caller (and any worker lock it owns) forever. On a timeout the child's whole process tree is killed and the
item's outcome is read back from the filesystem. Nothing here ever deletes: a failed or timed-out recycle
leaves the item where it is.
"""
import ctypes as c
import json
import os
import signal
import stat
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import UUID

_PTR = c.c_void_p
_OUT = c.POINTER(_PTR)
_GUID = c.c_ubyte * 16
_REFGUID = c.POINTER(_GUID)
_HRESULT = c.c_int32
_DWORD = c.c_uint32
_REPARSE = 0x400
_FILESYSTEM_PATH = 0x80058000
_S_DONT_PROCESS_CHILDREN = 0x00270008


def _guid(text):
    return _GUID.from_buffer_copy(UUID(text).bytes_le)


_SHELL_ITEM = _guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")
_TRANSFER_SOURCE = _guid("00adb003-bde9-45c6-8e29-d09f9353e108")
_TRANSFER_HANDLER = _guid("d5e346a1-f753-4932-b403-4574800e2498")
_RECYCLE_FOLDER = _guid("b7534046-3ecb-4c18-be4e-64cd4cb7d6ac")


def _api(dll, name, result, *args):
    call = getattr(dll, name)
    call.restype, call.argtypes = result, args
    return call


def _method(obj, index, result, *args):
    table = c.cast(obj, c.POINTER(c.POINTER(_PTR))).contents
    return c.WINFUNCTYPE(result, _PTR, *args)(table[index])


def _check(operation, result, *accepted):
    if result not in (0, *accepted):
        raise OSError(f"{operation} returned HRESULT 0x{result & 0xffffffff:08x}")


class _Shell:
    """Use the Shell's distinct RecycleItem contract, which returns the new item."""

    def __init__(self):
        shell = c.WinDLL("shell32")
        ole = c.WinDLL("ole32")
        kernel = c.WinDLL("kernel32")
        self.init = _api(ole, "CoInitializeEx", _HRESULT, _PTR, _DWORD)
        self.uninit = _api(ole, "CoUninitialize", None)
        self.free = _api(ole, "CoTaskMemFree", None, _PTR)
        self.item = _api(shell, "SHCreateItemFromParsingName", _HRESULT, c.c_wchar_p, _PTR, _REFGUID, _OUT)
        self.folder = _api(shell, "SHGetKnownFolderItem", _HRESULT, _REFGUID, _DWORD, _PTR, _REFGUID, _OUT)
        self.drive_type = _api(kernel, "GetDriveTypeW", _DWORD, c.c_wchar_p)
        self.volume_name = _api(kernel, "GetVolumeNameForVolumeMountPointW", c.c_int,
                                c.c_wchar_p, c.c_wchar_p, _DWORD)
        self.volume_disabled = {}

    @contextmanager
    def apartment(self):
        _check("Initialize Windows Shell", self.init(None, 2), 1)
        try:
            yield
        finally:
            self.uninit()

    @staticmethod
    def _ref(stack, operation, call):
        obj = _PTR()
        result = call(c.byref(obj))
        if obj:
            stack.callback(_method(obj, 2, _DWORD), obj)  # IUnknown::Release
        _check(operation, result)
        if not obj:
            raise OSError(f"{operation} did not return a Shell item")
        return obj

    def destination(self, stack):
        return self._ref(stack, "Open Recycle Bin", lambda out: self.folder(
            c.byref(_RECYCLE_FOLDER), 0, None, c.byref(_SHELL_ITEM), out))

    @staticmethod
    def _setting(hive, key, name):
        import winreg

        try:
            with winreg.OpenKey(hive, key) as settings:
                return bool(winreg.QueryValueEx(settings, name)[0])
        except FileNotFoundError:
            return False

    def check_policy(self):
        import winreg

        key = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
        if any(self._setting(hive, key, "NoRecycleFiles")
               for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)):
            raise OSError("Windows policy disables recycling")

    def check_volume(self, anchor):
        import winreg

        if self.drive_type(anchor) != 3:  # DRIVE_FIXED
            raise OSError("Recycling requires an item on a local fixed drive")
        if anchor not in self.volume_disabled:
            name = c.create_unicode_buffer(64)
            if not self.volume_name(anchor, name, len(name)):
                raise OSError("Windows could not identify the source volume")
            start, end = name.value.index("{"), name.value.index("}")
            key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
            self.volume_disabled[anchor] = self._setting(
                winreg.HKEY_CURRENT_USER, key + "\\" + name.value[start:end + 1], "NukeOnDelete")
        if self.volume_disabled[anchor]:
            raise OSError("The source volume disables recycling")

    def recycle_item(self, source, bin_item):
        with ExitStack() as stack:
            def item(path):
                return self._ref(stack, "Open source item", lambda out: self.item(
                    str(path), None, c.byref(_SHELL_ITEM), out))

            parent, original = item(source.parent), item(source)
            bind = _method(parent, 3, _HRESULT, _PTR, _REFGUID, _REFGUID, _OUT)  # IShellItem::BindToHandler
            transfer = self._ref(stack, "Bind transfer handler", lambda out: bind(
                parent, None, c.byref(_TRANSFER_HANDLER), c.byref(_TRANSFER_SOURCE), out))
            move = _method(transfer, 8, _HRESULT, _PTR, _PTR, _DWORD, _OUT)  # ITransferSource::RecycleItem
            destination = _PTR()
            result = move(transfer, original, bin_item, 0, c.byref(destination))
            if destination:
                stack.callback(_method(destination, 2, _DWORD), destination)
            _check("Windows rejected recycling", result, _S_DONT_PROCESS_CHILDREN)
            if not destination:
                raise OSError("Windows returned no Recycle Bin destination")
            name = _PTR()
            display_name = _method(destination, 5, _HRESULT, _DWORD, _OUT)  # IShellItem::GetDisplayName
            status = display_name(destination, _FILESYSTEM_PATH, c.byref(name))
            if name:
                stack.callback(self.free, name)
            _check("Read recycled item's path", status)
            if not name:
                raise OSError("The recycled item has no filesystem path")
            return Path(c.wstring_at(name.value))


def _confirmed_move(source, prior, destination):
    if len(destination.parts) < 4 or destination.parts[1].casefold() != "$recycle.bin":
        raise OSError("Windows returned a destination outside the Recycle Bin")
    actual = destination.lstat()
    if not prior.st_ino or (actual.st_dev, actual.st_ino) != (prior.st_dev, prior.st_ino):
        raise OSError("Recycle Bin payload does not match the original filesystem item")
    try:
        source.lstat()
    except FileNotFoundError:
        return
    raise OSError("The source path still exists after recycling")


def _long_path(path):
    """`path` with every 8.3 short name expanded and the stored case restored, following NO link or mount.

    realpath expands short names too (GitHub's runner profile is RUNNER~1), so comparing it with the spelled path
    refused every such item as linked. Against this spelling only a junction, symlink or mount can still differ."""
    get = _api(c.WinDLL("kernel32", use_last_error=True), "GetLongPathNameW", _DWORD, c.c_wchar_p, c.c_wchar_p, _DWORD)
    size = 260
    while True:
        buffer = c.create_unicode_buffer(size)
        needed = get(str(path), buffer, size)
        if not needed:
            raise OSError("GetLongPathNameW failed for {} (error {})".format(path, c.get_last_error()))
        if needed < size:
            return buffer.value
        size = needed + 1


def _recycle_one(shell, original, bin_item):
    path = Path(os.path.abspath(original))
    if path.parent == path or path.parts[1].casefold() == "$recycle.bin":
        raise OSError("Recycling a volume root or existing Recycle Bin entry is unsupported")
    shell.check_volume(path.anchor)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE:
        raise OSError("Recycling a link or reparse point is unsupported")
    if os.path.normcase(os.path.realpath(path)) != os.path.normcase(_long_path(path)):
        raise OSError("The source resolves through a link or mount")
    _confirmed_move(path, info, shell.recycle_item(path, bin_item))


# Per-item deadline. A healthy RecycleItem is a same-volume rename (milliseconds even for a large tree) plus
# Shell bookkeeping; the slow-but-legitimate cases are an antivirus scan, a cloud provider hydrating or
# releasing a placeholder, or a busy disk, which take seconds to tens of seconds. 120 s is several times any
# of those, yet bounds a genuine stall to two minutes instead of forever. (The earlier PowerShell route
# allowed 3600 s for a whole batch.)
DEFAULT_ITEM_TIMEOUT = 120.0
# Stop attempting further items after this many timeouts in a row: a stalled Shell would otherwise cost
# timeout x N on a long batch while the caller holds its worker lock. Skipped items are left in place.
MAX_CONSECUTIVE_TIMEOUTS = 3
_CREATE_NO_WINDOW = 0x08000000  # never DETACHED_PROCESS (0x8), which gives a console child its own window
_KILL_GRACE = 10.0


def _worker_command():
    # This file run as a script in isolated mode: it imports only the stdlib, and -I keeps the script's own
    # directory (the rest of the package) off sys.path.
    return [sys.executable, "-I", "-B", os.path.abspath(__file__), "--recycle-worker"]


class _ProcessEntry(c.Structure):
    _fields_ = [("size", _DWORD), ("usage", _DWORD), ("pid", _DWORD), ("heap", _PTR), ("module", _DWORD),
                ("threads", _DWORD), ("parent", _DWORD), ("priority", c.c_long), ("flags", _DWORD),
                ("exe", c.c_wchar * 260)]


def _console_hosts():
    """Return the pids of conhost.exe processes whose parent is this process (Toolhelp; starts nothing)."""
    kernel = c.WinDLL("kernel32")
    snapshot = _api(kernel, "CreateToolhelp32Snapshot", _PTR, _DWORD, _DWORD)
    first = _api(kernel, "Process32FirstW", c.c_int, _PTR, c.POINTER(_ProcessEntry))
    following = _api(kernel, "Process32NextW", c.c_int, _PTR, c.POINTER(_ProcessEntry))
    close = _api(kernel, "CloseHandle", c.c_int, _PTR)
    handle = snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not handle or handle == c.c_void_p(-1).value:
        return set()
    found, me = set(), os.getpid()
    try:
        entry = _ProcessEntry(size=c.sizeof(_ProcessEntry))
        more = first(handle, c.byref(entry))
        while more:
            if entry.parent == me and entry.exe.casefold() == "conhost.exe":
                found.add(entry.pid)
            more = following(handle, c.byref(entry))
    finally:
        close(handle)
    return found


class _ProcessTree:
    """Own one hidden child and everything it starts, so a timeout can stop all of it and nothing else."""

    def __init__(self, command):
        options = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
        if os.name == "nt":
            options["creationflags"] = _CREATE_NO_WINDOW
        else:
            options["start_new_session"] = True
        self.job = None
        hosts = _console_hosts() if os.name == "nt" else set()
        self.proc = subprocess.Popen(command, **options)
        if os.name == "nt":
            # When this process has no console of its own, Windows starts a hidden conhost.exe for the
            # child as OUR child, outside any job we make afterwards. Measured: once the worker is killed,
            # that host lingers until this process exits. It joins the job so the kill takes it too.
            self.job = self._job_for(self.proc.pid, _console_hosts() - hosts)

    @staticmethod
    def _job_for(pid, hosts=()):
        # The worker blocks on stdin before doing anything, so assigning it here, before the request is
        # written, puts every process it later starts into the same job.
        kernel = c.WinDLL("kernel32")
        create = _api(kernel, "CreateJobObjectW", _PTR, _PTR, c.c_wchar_p)
        open_process = _api(kernel, "OpenProcess", _PTR, _DWORD, c.c_int, _DWORD)
        assign = _api(kernel, "AssignProcessToJobObject", c.c_int, _PTR, _PTR)
        close = _api(kernel, "CloseHandle", c.c_int, _PTR)

        def join(job, member):
            process = open_process(0x0001 | 0x0100, 0, member)  # PROCESS_TERMINATE | PROCESS_SET_QUOTA
            try:
                return bool(process and assign(job, process))
            finally:
                if process:
                    close(process)

        job = create(None, None)
        if not job:
            return None
        if not join(job, pid):
            close(job)
            return None
        for host in hosts:
            join(job, host)  # best effort: a host that already exited needs no kill
        return job

    def kill_tree(self):
        if os.name == "nt":
            terminate = _api(c.WinDLL("kernel32"), "TerminateJobObject", c.c_int, _PTR, c.c_uint)
            if not (self.job and terminate(self.job, 1)):
                # No job: taskkill on this child's pid only, its tree included, hidden like the child.
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=_CREATE_NO_WINDOW, timeout=_KILL_GRACE, check=False)
        else:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            self.proc.wait(timeout=_KILL_GRACE)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=_KILL_GRACE)

    def close(self):
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except OSError:
                pass
        if self.job:
            _api(c.WinDLL("kernel32"), "CloseHandle", c.c_int, _PTR)(self.job)
            self.job = None


def _find_in_bin(path, prior):
    """Return the Recycle Bin entry that is the same filesystem item as ``prior``, or None. Read-only."""
    if os.name != "nt" or not prior.st_ino:
        return None
    try:
        owners = list(os.scandir(os.path.join(Path(os.path.abspath(path)).anchor, "$Recycle.Bin")))
    except OSError:
        return None
    for owner in owners:
        try:
            entries = list(os.scandir(owner.path))
        except OSError:
            continue
        for entry in entries:
            if not entry.name.upper().startswith("$R"):
                continue
            try:
                info = os.lstat(entry.path)
            except OSError:
                continue
            if (info.st_dev, info.st_ino) == (prior.st_dev, prior.st_ino):
                return Path(entry.path)
    return None


def _adjudicate(path, prior, why):
    """Decide an item's outcome from the filesystem alone, when its worker could not report it."""
    if os.path.lexists(path):
        return f"left in place: {why}"
    if _find_in_bin(path, prior) is not None:
        return None
    return f"unknown: {why}; check the Recycle Bin"


def _run_item(path, prior, timeout, command):
    """Recycle one item in a hidden child; return (error or None, timed_out)."""
    tree = _ProcessTree(command)
    try:
        request = json.dumps({"path": path}).encode("utf-8")
        try:
            out, err = tree.proc.communicate(request, timeout=timeout)
        except subprocess.TimeoutExpired:
            tree.kill_tree()
            try:
                tree.proc.communicate(timeout=_KILL_GRACE)  # reap communicate's reader threads
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
            return _adjudicate(path, prior, "recycle timed out"), True
        try:
            reply = json.loads(out.decode("utf-8"))
            if not isinstance(reply, dict) or "error" not in reply:
                raise ValueError("no result")
        except ValueError:
            detail = err.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no output"]
            why = f"recycle worker failed (exit {tree.proc.returncode}: {detail[0][:200]})"
            return _adjudicate(path, prior, why), False
        return reply["error"], False
    finally:
        tree.close()


def recycle(paths, timeout=DEFAULT_ITEM_TIMEOUT, *, _command=None):
    """Return a per-path error or None after Windows confirms its payload in the Bin.

    ``timeout`` bounds each item's recycle, in seconds. ``_command`` replaces the worker (tests only).
    """
    paths = list(dict.fromkeys(str(path) for path in paths))
    if not paths:
        return {}
    if os.name != "nt" and _command is None:
        return dict.fromkeys(paths, "Recycle Bin is supported only on Windows")
    try:
        if os.name == "nt":
            _Shell().check_policy()
    except (OSError, ValueError) as exc:
        return dict.fromkeys(paths, str(exc))
    command = list(_command or _worker_command())
    results, streak = {}, 0
    for path in paths:
        if streak >= MAX_CONSECUTIVE_TIMEOUTS:
            results[path] = f"left in place: not attempted after {streak} consecutive recycle timeouts"
            continue
        try:
            prior = os.lstat(os.path.abspath(path))
        except (OSError, ValueError) as exc:
            results[path] = str(exc)
            continue
        try:
            results[path], timed_out = _run_item(path, prior, timeout, command)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            results[path] = _adjudicate(path, prior, f"recycle worker could not run ({exc})")
            timed_out = False
        streak = streak + 1 if timed_out else 0
    return results


def _recycle_in_this_process(path):
    shell = _Shell()
    with shell.apartment(), ExitStack() as stack:
        _recycle_one(shell, path, shell.destination(stack))


def _worker_main():
    try:
        path = json.loads(sys.stdin.buffer.read().decode("utf-8"))["path"]
        _recycle_in_this_process(path)
        error = None
    except (OSError, ValueError) as exc:
        error = str(exc)
    except Exception as exc:  # report it; a crash would leave the parent only "unknown"
        error = f"{type(exc).__name__}: {exc}"
    sys.stdout.write(json.dumps({"error": error}))
    sys.stdout.flush()
    return 0


if __name__ == "__main__" and sys.argv[1:] == ["--recycle-worker"]:
    sys.exit(_worker_main())
