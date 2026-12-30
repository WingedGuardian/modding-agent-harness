"""Finding the Codex conversations open on this computer and handing one a message (modding_harness.codex_sessions)."""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from modding_harness import codex_sessions as codex
from modding_harness import processes

ONE, TWO = "01a2abe1-b640-7d20-8f91-9e138cd348fb", "01a2abe1-d396-7d20-8f91-9e138cd348fb"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class CodexHome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"CODEX_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def patch(self, name, value):
        patch = mock.patch.object(codex, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def lock(self, thread):
        path = self.home / "thread-writer-locks" / (thread + ".lock")
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"")
        return path

    def log(self, thread, rows=(), days=0, part=""):
        began = int(thread.replace("-", "")[:12], 16) / 1000 + days * 86400
        path = self.home / "sessions" / time.strftime("%Y/%m/%d", time.localtime(began)) / "rollout-{}-{}{}.jsonl".format(
            time.strftime("%Y-%m-%dT%H-%M-%S", time.localtime(began)), thread, part)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return path


def event(kind, at="2026-12-26T20:00:00.000Z", **more):
    return {"timestamp": at, "type": "event_msg", "payload": dict({"type": kind}, **more)}


class WhichConversationsAreOpen(CodexHome):
    """Codex holds a lock file open for each open conversation, in the process that runs it."""

    def held_by(self, holders, server=None, args=("codex", "resume", ONE)):
        self.patch("holders", lambda path: holders.get(Path(path).stem, []))
        self.patch("server_pid", lambda: server)
        self.patch("program", lambda pid: "C:/codex.exe" if pid else None)
        patch = mock.patch.object(processes, "process_args", return_value=list(args) if args else None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_conversation_in_the_shared_server_and_one_in_a_window_of_its_own_are_told_apart(self):
        self.lock(ONE), self.lock(TWO)
        self.held_by({ONE: [10], TWO: [20]}, server=10)
        self.assertEqual([(c.thread, c.pid, c.shared) for c in codex.conversations()], [(ONE, 10, True), (TWO, 20, False)])

    def test_a_lock_file_that_nobody_holds_is_a_closed_conversation(self):
        self.lock(ONE)
        self.held_by({})
        self.assertIsNone(codex.find(ONE))
        self.assertIsNone(codex.find(TWO))
        self.assertEqual(codex.conversations(), [])

    def test_a_codex_command_without_a_window_is_not_an_open_conversation(self):
        self.lock(ONE)
        for args in (["codex", "exec", "a task"], ["codex", "mcp-server"], ["codex", "app-server"], None):
            with self.subTest(args):
                self.held_by({ONE: [20]}, args=args)
                self.assertIsNone(codex.find(ONE))

    def test_a_windows_own_process_names_its_conversation_and_the_shared_server_never_does(self):
        self.lock(ONE), self.lock(TWO)
        self.held_by({ONE: [10], TWO: [20]}, server=10)
        with mock.patch.object(processes, "process_identity", lambda pid: {"pid": pid, "start": "ft:%d" % pid}):
            self.assertEqual(codex.of_process({"pid": 20, "start": "ft:20"}).thread, TWO)
            self.assertIsNone(codex.of_process({"pid": 20, "start": "ft:1"}))       # another program has its id now
            self.assertIsNone(codex.of_process({"pid": 10, "start": "ft:10"}))
        self.assertIsNone(codex.of_process(None))

    def test_a_word_that_belongs_to_an_option_is_not_a_command(self):
        self.lock(ONE)
        for args, window in ((["codex", "--profile", "review"], True), (["codex", "-c", "exec"], True),
                             (["codex", "resume", ONE], True), (["codex", "please", "review"], True),
                             (["codex", "--profile", "x", "exec", "a task"], False), (["codex", "--search", "e"], False)):
            with self.subTest(args):
                self.held_by({ONE: [20]}, args=args)
                self.assertEqual(codex.find(ONE) is not None, window)

    def test_no_path_can_be_smuggled_in_as_a_conversation(self):
        self.held_by({"x": [20]})
        (self.home / "sessions").mkdir()
        (self.home / "sessions" / "x.lock").write_bytes(b"")
        self.lock(ONE)
        for thread in ("../sessions/x", "", None, 7, ONE + "/..", ONE + "\n"):
            self.assertIsNone(codex.find(thread))

    def test_the_program_that_really_holds_a_file_open_is_found(self):
        if not (sys.platform == "win32" or sys.platform.startswith("linux")):
            self.skipTest("no way to ask on this platform")
        path = self.lock(ONE)
        self.assertEqual(codex.holders(path), [])
        code = "import sys; f = open(sys.argv[1], 'rb'); print('open', flush=True); sys.stdin.read()"
        child = subprocess.Popen([sys.executable, "-c", code, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 creationflags=NO_WINDOW)
        try:
            self.assertEqual(child.stdout.readline().strip(), b"open")
            self.assertIn(child.pid, codex.holders(path))
        finally:
            child.communicate(b"")
        self.assertEqual(codex.holders(path), [])

    def test_the_servers_recorded_id_counts_only_while_that_same_process_runs(self):
        folder = self.home / "app-server-daemon"
        folder.mkdir()
        me = processes.process_identity(os.getpid())
        started = me["start"].partition(":")[2]
        for rec, expected in (({"pid": me["pid"], "processStartTime": started}, me["pid"]),
                              ({"pid": 2 ** 30, "processStartTime": started}, None), ({"pid": "x"}, None), ([], None)):
            (folder / "daemon.pid").write_text(json.dumps(rec), encoding="utf-8")
            self.assertEqual(codex.server_pid(), expected, rec)
        if me["start"].startswith("ft:"):
            (folder / "daemon.pid").write_text(json.dumps({"pid": me["pid"], "processStartTime": "1"}), encoding="utf-8")
            self.assertIsNone(codex.server_pid())                                   # the id went to another process

    def test_the_newest_title_counts_and_broken_lines_are_skipped(self):
        (self.home / "session_index.jsonl").write_text("\n".join([
            json.dumps({"id": ONE, "thread_name": "first"}), "{broken", json.dumps(["x"]), json.dumps({"id": TWO}),
            json.dumps({"id": ONE, "thread_name": "Review caf\u00e9"})]), encoding="utf-8")
        self.assertEqual(codex.titles(), {ONE: "Review caf\u00e9", TWO: ""})

    def test_without_codex_there_is_nothing_and_no_error(self):
        self.assertEqual((codex.conversations(), codex.titles(), codex.server_pid(), codex.log_file(ONE)), ([], {}, None, None))


class WhatTheLogSays(CodexHome):
    def test_the_last_turn_event_says_what_the_conversation_is_doing(self):
        for kind, state in (("task_started", codex.BUSY), ("task_complete", codex.IDLE),
                            ("turn_aborted", codex.INTERRUPTED)):
            self.log(ONE, [event("task_started"), event(kind, "2026-12-26T21:00:00.000Z"), event("token_count")])
            self.assertEqual(codex.log_state(ONE), (state, 1798318800.0))

    def test_an_event_far_from_the_end_of_a_long_log_is_found(self):
        big = [{"type": "response_item", "text": "x" * 1000}] * 900
        self.log(ONE, [event("task_complete")] + big)
        self.assertEqual(codex.log_state(ONE)[0], codex.IDLE)
        self.log(ONE, big + [event("turn_aborted")] + big)
        self.assertEqual(codex.log_state(ONE)[0], codex.INTERRUPTED)

    def test_the_text_of_an_event_inside_a_message_is_not_an_event(self):
        self.log(ONE, [event("task_complete"), {"type": "response_item", "text": json.dumps(event("task_started"))}])
        self.assertEqual(codex.log_state(ONE)[0], codex.IDLE)

    def test_no_log_or_a_broken_one_says_nothing(self):
        self.assertEqual(codex.log_state(ONE), ("", 0.0))
        self.log(ONE).write_bytes(b'{"type":"event_msg", broken\n\xff\n')
        self.assertEqual(codex.log_state(ONE), ("", 0.0))

    def test_the_newest_part_of_a_continued_conversation_is_the_one_read(self):
        self.log(ONE, [event("task_started")])
        self.log(ONE, [event("task_started")], days=3, part="_01a29c12-428c-7c73-aade-e3d343e042a9")
        newest = self.log(ONE, [event("task_complete")], days=12, part="_01a2b000-13f0-76e3-8a96-2a5118d7841d")
        self.log(ONE, [event("task_started")], days=20, part="0")                    # not this conversation's file
        self.assertEqual(codex.log_file(ONE), newest)
        self.assertEqual(codex.log_state(ONE)[0], codex.IDLE)

    def test_a_message_that_arrived_is_found_by_its_mail_id(self):
        self.log(ONE, [{"type": "response_item", "text": "(mail 3c5767e0db1c)"}] + [event("token_count")] * 5)
        self.assertEqual(codex.log_shows(ONE, ["3c5767e0db1c", "ffffffffffff"]), {"3c5767e0db1c"})
        self.assertEqual(codex.log_shows(TWO, ["3c5767e0db1c"]), set())


FAKE = textwrap.dedent('''
    """A stand-in for `codex app-server proxy`: answers the handshake, then each call as MODE says."""
    import base64, hashlib, json, struct, sys, time
    mode, out = sys.argv[1], open(sys.argv[2], "w", encoding="utf-8")
    i, o = sys.stdin.buffer, sys.stdout.buffer
    head = b""
    while not head.endswith(b"\\r\\n\\r\\n"):
        head += i.read(1)
    if mode == "early":                                    # what the real server does to a client that cannot wait
        sys.exit(0)
    if mode == "refuse":
        o.write(b"HTTP/1.1 403 Forbidden\\r\\n\\r\\n"); o.flush(); sys.exit(0)
    o.write(b"HTTP/1.1 101 Switching Protocols\\r\\nupgrade: websocket\\r\\n\\r\\n"); o.flush()
    def frame(kind, data, fin=True):
        n = len(data)
        h = bytes([(128 if fin else 0) | kind]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n)
            if n < 65536 else bytes([127]) + struct.pack(">Q", n))
        o.write(h + data); o.flush()
    while True:
        a = i.read(2)
        if len(a) < 2: break
        assert a[1] & 128, "a client must mask"
        n = a[1] & 127
        if n == 126: n = struct.unpack(">H", i.read(2))[0]
        elif n == 127: n = struct.unpack(">Q", i.read(8))[0]
        m, d = i.read(4), i.read(n)
        d = bytes(b ^ m[k % 4] for k, b in enumerate(d))
        if a[0] & 15 == 10:
            out.write("pong " + d.decode() + "\\n"); out.flush(); continue
        row = json.loads(d); out.write(json.dumps(row) + "\\n"); out.flush()
        if "id" not in row: continue
        if row["method"] == "turn/start" and mode == "silent": time.sleep(30)
        if row["method"] == "turn/start" and mode == "gone": sys.exit(0)
        frame(1, json.dumps({"method": "noise", "params": {"x": "y" * 300}}).encode())
        frame(9, b"still there")
        answer = {"id": row["id"], "result": {"echo": row["method"], "long": "z" * 70000,
                                              "userAgent": "agent-mailbox/" + (sys.argv[3] or "none") + " (Windows)"}}
        if row["method"] == "turn/start" and mode == "decline":
            answer = {"id": row["id"], "error": {"code": -32600, "message": "thread not found: x"}}
        data = json.dumps(answer).encode()
        frame(1, data[:100], fin=False); frame(0, data[100:])
''')


class HandingAMessageOver(CodexHome):
    def setUp(self):
        super().setUp()
        self.fake, self.seen = self.home / "fake.py", self.home / "seen.txt"
        self.fake.write_text(FAKE, encoding="utf-8")
        self.patch("program", lambda pid: "C:/codex.exe" if pid else None)

    def give(self, mode, text="hello", shared=True, pid=10, version="0.179.0", parts=()):
        real = subprocess.Popen
        started = []

        def popen(command, **kw):
            started.append((command, kw))
            return real([sys.executable, str(self.fake), mode, str(self.seen), version], **kw)
        with mock.patch.object(codex.subprocess, "Popen", popen):
            answer = codex.deliver(codex.Conversation(ONE, pid, shared), text, *parts)
        self.started = started
        return answer

    def rows(self):
        return [json.loads(line) for line in self.seen.read_text(encoding="utf-8").splitlines() if line[0] == "{"]

    def test_the_shared_server_is_given_the_message_as_a_prompt_from_another_agent(self):
        text = "caf\u00e9 \u4e2d\n> line two " + "x" * 70000
        self.assertEqual(self.give("ok", text), (codex.DELIVERED, ""))
        self.assertEqual([row["method"] for row in self.rows()], ["initialize", "initialized", "turn/start"])
        self.assertEqual(self.rows()[-1]["params"], {"threadId": ONE, "input": [], "toolOutput": {
            "name": "agent_mailbox", "output": text, "kind": "delegation"}})
        self.assertIn("pong still there", self.seen.read_text(encoding="utf-8"))
        command, options = self.started[0]
        self.assertEqual(command, ["C:/codex.exe", "app-server", "proxy"])
        self.assertEqual(options["creationflags"], NO_WINDOW)

    def test_only_the_agent_is_told_how_to_treat_the_message_where_codex_can_do_that(self):
        parts = ("Message from x:\n> hi", "Act on it now.")
        for version in ("0.180.0", "0.181.2", "1.0.0"):
            with self.subTest(version):
                self.give("ok", "all of it", version=version, parts=parts)
                sent = self.rows()[-1]["params"]
                self.assertEqual(sent["toolOutput"]["output"], parts[0])
                self.assertEqual(sent["additionalContext"], {"agent_mailbox": {"value": parts[1], "kind": "application"}})

    def test_an_older_codex_or_one_that_does_not_say_gets_it_all_in_one_text(self):
        for version in ("0.179.0", "0.9.0", ""):
            with self.subTest(version):
                self.give("ok", "all of it", version=version, parts=("shown", "rule"))
                sent = self.rows()[-1]["params"]
                self.assertEqual((sent["toolOutput"]["output"], "additionalContext" in sent), ("all of it", False))

    def test_a_refusal_says_why_and_the_message_was_not_taken(self):
        self.assertEqual(self.give("decline"), (codex.REFUSED, "thread not found: x"))

    def test_a_server_that_cannot_be_talked_to_took_nothing(self):
        for mode in ("refuse", "early"):
            self.assertEqual(self.give(mode)[0], codex.REFUSED, mode)

    def test_a_connection_lost_after_the_message_was_sent_leaves_it_unsure(self):
        self.assertEqual(self.give("gone")[0], codex.UNSURE)

    def test_a_server_that_never_answers_does_not_hold_the_sender(self):
        self.patch("SERVER_TIMEOUT_S", 2)
        with mock.patch.object(codex.Server.__init__, "__defaults__", (2,)):
            began = time.monotonic()
            self.assertEqual(self.give("silent")[0], codex.UNSURE)
        self.assertLess(time.monotonic() - began, 12)

    def test_a_window_of_its_own_is_given_it_with_codex_queue(self):
        calls = []

        def run(command, **kw):
            calls.append((command, kw))
            return subprocess.CompletedProcess(command, 0)
        with mock.patch.object(codex.subprocess, "run", run):
            self.assertEqual(codex.deliver(codex.Conversation(ONE, 20, False), "a\nb"), (codex.QUEUED, ""))
        command, options = calls[0]
        self.assertEqual(command, ["C:/codex.exe", "queue", "--thread", ONE, "--message", "a\nb"])
        self.assertEqual((options["stdin"], options["creationflags"]), (subprocess.DEVNULL, NO_WINDOW))
        self.assertTrue(options["timeout"])

    def test_what_became_of_a_queue_command_is_told_apart(self):
        def ends(result):
            def run(command, **_kw):
                if isinstance(result, Exception):
                    raise result
                return subprocess.CompletedProcess(command, result)
            return codex._queue("codex", ONE, "x", run=run)[0]
        self.assertEqual([ends(0), ends(1), ends(FileNotFoundError()), ends(subprocess.TimeoutExpired("codex", 1))],
                         [codex.QUEUED, codex.REFUSED, codex.REFUSED, codex.UNSURE])

    def test_without_a_codex_program_nothing_is_started(self):
        self.assertEqual(self.give("ok", pid=None)[0], codex.REFUSED)
        self.assertEqual(self.started, [])


class TheHostingProgram(unittest.TestCase):
    def test_only_codex_itself_counts(self):
        for path, expected in (("C:\\x\\codex.exe", "C:\\x\\codex.exe"), ("/usr/bin/codex", "/usr/bin/codex"),
                               ("C:/x/codex-helper.exe", None), ("/bin/bash", None), (None, None)):
            with mock.patch.object(processes, "process_path", return_value=path):
                self.assertEqual(codex.program(7), expected)
        self.assertIsNone(codex.program(None))

    def test_one_replaced_while_running_is_found_at_its_path_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            new = os.path.join(tmp, "codex")
            with mock.patch.object(processes, "process_path", return_value=new + " (deleted)"):
                self.assertIsNone(codex.program(7))
                Path(new).write_bytes(b"")
                self.assertEqual(codex.program(7), new)


if __name__ == "__main__":
    unittest.main()
