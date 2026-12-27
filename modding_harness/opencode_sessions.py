"""Mail for OpenCode sessions, carried by a plugin that runs inside OpenCode (agent_mailbox.mjs).

An OpenCode window opens no port and its tool calls name no session (read and measured, 1.18.34), so nothing outside can
reach it. The plugin can: it knows the session of every message and tool call, and hands a text to a session with
OpenCode's own `promptAsync`, which starts an idle session and joins a busy one at its next step (measured).

The plugin starts one `mailbox.py carry` for its window and talks to it in JSON lines:

    plugin -> {"active": session, "title": ..., "state": "idle"|"busy"}   a turn of this session started
    plugin -> {"session": session, "title": ..., "state": ...}            its title or state changed
    plugin -> {"gone": session}                                           it was deleted
    carry  -> {"n": 1, "session": ..., "text": ...}                       give the session this
    plugin -> {"ack": 1, "ok": true|false}                                it was taken, or not

The end of its input is the end of the window. While it runs, `<store>/hosts/<pid>.json` says which sessions are open,
for `sessions` and for senders.
"""
from __future__ import annotations

import json
import queue
import re
import threading
import time
from pathlib import Path

if __package__:
    from . import durable, locking, processes
else:
    from modding_harness import durable, locking, processes

SESSION_RE = re.compile(r"ses_[A-Za-z0-9]{8,64}")
POLL_S = 1.0
ACK_S = 20                         # for the plugin's answer; OpenCode takes a prompt at once (measured: under 0.1 s)
RETRY_S = 15                       # after a message OpenCode did not take
STATES = ("idle", "busy")


def _file(base, process) -> Path:
    return Path(base) / "hosts" / "{}.json".format(int(process["pid"]))


def open_sessions(base) -> dict:
    """{session: {"title", "state", "process", "active"}} of the windows that run now. `active`: the one of its window
    that was used last."""
    found, folder = {}, Path(base) / "hosts"
    for path in folder.glob("*.json") if folder.is_dir() else ():
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
            process = rec["process"]
            if processes.process_identity(process["pid"]) != process:
                continue
            for sid, row in rec["sessions"].items():
                if SESSION_RE.fullmatch(sid):
                    found[sid] = {"title": str(row.get("title") or ""), "process": process,
                                  "state": row.get("state") if row.get("state") in STATES else "",
                                  "active": rec.get("active") == sid}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
    return found


class Carrier:
    """The mail of one window's sessions. GIVE(session, text) -> True: taken, False: not taken, None: not known."""

    def __init__(self, box, process, give):
        self.box, self.process, self.give = box, process, give
        self.sessions, self.active = {}, None
        self._held, self._refused, self._written = {}, {}, None

    def told(self, row) -> None:
        """One line from the plugin; anything else is ignored."""
        row = row if isinstance(row, dict) else {}
        gone, sid = row.get("gone"), row.get("active")
        if isinstance(gone, str):
            self.sessions.pop(gone, None)
            self.active = None if self.active == gone else self.active
        used = isinstance(sid, str) and SESSION_RE.fullmatch(sid)
        sid = sid if used else row.get("session")
        if used or isinstance(sid, str) and sid in self.sessions:
            self.sessions[sid] = {"title": str(row.get("title") or "")[:200], "state": str(row.get("state") or "")}
            self.active = sid if used else self.active

    def _names(self) -> dict:
        """{mailbox name: session}. A session that used the mailbox has names of its own, also ones it left mail under in
        a window that is closed; the window's server without a session yet belongs to the one in use."""
        names = {name: sid for sid in self.sessions for name, _ in self.box.conversation("opencode", sid)}
        if self.active and self.active not in names.values() or self.active and not any(
                self.box.live(name) for name, sid in names.items() if sid == self.active):
            for row in self.box.sessions():
                rec = self.box.record(row["name"]) or {}
                if row["live"] and rec.get("host") == "opencode" and not rec.get("session_id") and \
                        rec.get("host_process") == self.process:
                    names[row["name"]] = self.active
        return names

    def look(self) -> None:
        self._publish()
        names = self._names()
        for name in [name for name in self._held if name not in names]:
            self._release(name)
        for name, sid in sorted(names.items()):
            if name not in self._held and not self._hold(name):
                continue                                    # another window shows the same session
            if time.monotonic() - self._refused.get(name, -RETRY_S) < RETRY_S or not self.box.unread(name):
                continue
            claimed = self.box.claim(name, token=(self.box.record(name) or {}).get("token"))
            if claimed is None:
                continue
            taken = self.give(sid, "MAILBOX. " + claimed[1])
            self.box.settle(name, claimed[0], taken is True, again=taken is None)
            if taken is not True:
                self._refused[name] = time.monotonic()

    def _hold(self, name) -> bool:
        """The name's `.waiter` lock: it says that something carries this mail, and lets only one do it."""
        lock = locking.exclusive(self.box._dir("wake") / (name + ".waiter"), wait=0)
        try:
            lock.__enter__()
        except (TimeoutError, OSError):
            return False
        self._held[name] = lock
        self.box.give_back(name)
        return True

    def _release(self, name) -> None:
        try:
            self._held.pop(name).__exit__(None, None, None)
        except OSError:
            pass

    def _publish(self) -> None:
        data = {"process": self.process, "active": self.active, "sessions": self.sessions}
        text = json.dumps(data, sort_keys=True)
        if text != self._written:
            self.box._dir("hosts")
            path = _file(self.box.base, self.process)
            part = path.with_suffix(".part")
            part.write_text(text, encoding="utf-8")
            durable.replace(part, path, self.box.base / "hosts" / "in-use")
            self._written = text

    def close(self) -> None:
        for name in list(self._held):
            self._release(name)
        try:
            _file(self.box.base, self.process).unlink(missing_ok=True)
        except OSError:
            pass


def carry(box, process, stdin, stdout, poll=POLL_S) -> int:
    """Run a Carrier over JSON lines until STDIN ends."""
    lines, count = queue.Queue(), 0

    def read():
        try:
            for line in stdin:
                lines.put(line)
        except (OSError, ValueError):
            pass
        lines.put(None)
    threading.Thread(target=read, name="opencode-plugin", daemon=True).start()

    class Ended(Exception):
        pass

    def take(timeout):
        """One line from the plugin, told to the carrier -> it, or None when none came. Raises Ended."""
        try:
            line = lines.get(timeout=max(0, timeout))
        except queue.Empty:
            return None
        if line is None:
            raise Ended
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return {}
        carrier.told(row)
        return row if isinstance(row, dict) else {}

    def give(session, text):
        nonlocal count
        count += 1
        stdout.write(json.dumps({"n": count, "session": session, "text": text}) + "\n")
        stdout.flush()
        until = time.monotonic() + ACK_S
        while time.monotonic() < until:
            row = take(until - time.monotonic())
            if row and row.get("ack") == count:
                return row.get("ok") is True
        return None
    carrier = Carrier(box, process, give)
    try:
        while True:
            take(poll)
            try:
                carrier.look()
            except OSError:                                 # a file in use just now: the next look tries again
                pass
    except (Ended, BrokenPipeError):                        # what was on its way comes back with the next window
        return 0
    finally:
        carrier.close()
