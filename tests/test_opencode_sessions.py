"""OpenCode sessions in the agent mailbox: a plugin inside OpenCode names the session and hands messages over."""
import io
import json
import os
import queue
import threading
import time
import unittest
from unittest import mock

from modding_harness import mailbox, opencode_sessions, processes
from tests.test_mailbox import StoreCase

ONE, TWO = "ses_d4a811f22ffeT6e7SKHRqhcDw9", "ses_a4a811f22ffeT6e7SKHRqhcDw0"
WINDOW = {"pid": 4242, "start": "ft:1"}


class OpenCodeCase(StoreCase):
    def setUp(self):
        super().setUp()
        self.running = [WINDOW]
        patch = mock.patch.object(processes, "process_identity",
                                  lambda pid: next((dict(p) for p in self.running if p["pid"] == pid), None))
        patch.start()
        self.addCleanup(patch.stop)
        self.alice = self.join("claude-skyrim")
        self.given, self.takes = [], True

    def server(self, window=WINDOW):
        server = mailbox.Server(self.box, "skyrim", "C:/game")
        with mock.patch.object(processes, "host_process", return_value=window):
            server.on_initialize({"clientInfo": {"name": "opencode", "version": "1.18.34"}})
        self.addCleanup(server.close)
        return server

    def carrier(self, window=WINDOW):
        def give(session, text):
            self.given.append((session, text))
            return self.takes
        carrier = opencode_sessions.Carrier(self.box, window, give)
        self.addCleanup(carrier.close)
        return carrier


class CarryingMail(OpenCodeCase):
    def test_a_session_that_never_used_the_mailbox_gets_its_mail_from_its_first_turn_on(self):
        self.server()
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "Fix the build", "state": "busy"})
        carrier.look()
        self.assertIn("Delivered to opencode-skyrim", self.sent_while(carrier, "opencode-skyrim", "hello"))
        self.assertEqual(self.given[0][0], ONE)
        self.assertTrue(self.given[0][1].startswith("MAILBOX. From agent session"))
        self.assertIn("> hello", self.given[0][1])
        self.assertEqual(self.box.unread("opencode-skyrim"), 0)

    def sent_while(self, carrier, name, text):
        done = threading.Event()

        def looks():
            while not done.is_set():
                carrier.look()
                time.sleep(0.02)
        thread = threading.Thread(target=looks)
        thread.start()
        try:
            with mock.patch.object(mailbox, "SEND_WAIT_S", 10):
                return self.alice.send(name, text)
        finally:
            done.set()
            thread.join(10)

    def test_each_session_of_one_window_gets_its_own_mail(self):
        server = self.server()
        server.call("sessions", {"_session": ONE})
        first = server.session.name
        server.call("sessions", {"_session": TWO})
        second = server.session.name
        self.assertNotEqual(first, second)
        carrier = self.carrier()
        for sid in (ONE, TWO):
            carrier.told({"active": sid, "title": "", "state": "idle"})
        self.alice.send(first, "for one")
        self.alice.send(second, "for two")
        carrier.look()
        self.assertEqual(sorted((sid, "for one" in text) for sid, text in self.given), sorted([(ONE, True), (TWO, False)]))

    def test_a_reopened_session_gets_what_waited_under_its_name_and_the_name_back(self):
        first = self.server()
        first.call("sessions", {"_session": ONE})
        first.close()
        self.assertIn("not running now", self.alice.send("opencode-skyrim", "for later"))
        server = self.server()
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        self.assertIn("> for later", self.given[0][1])
        server.call("sessions", {"_session": ONE})
        self.assertEqual(server.session.name, "opencode-skyrim")

    def test_a_message_opencode_did_not_take_waits_and_is_not_tried_at_every_look(self):
        self.server()
        carrier, self.takes = self.carrier(), False
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        self.alice.send("opencode-skyrim", "hello")
        for _ in range(5):
            carrier.look()
        self.assertEqual((len(self.given), self.box.unread("opencode-skyrim")), (1, 1))
        self.takes = True
        with mock.patch.object(opencode_sessions, "RETRY_S", 0):
            carrier.look()
        self.assertEqual((len(self.given), self.box.unread("opencode-skyrim")), (2, 0))
        self.assertNotIn("repeat", self.given[1][1])

    def test_no_answer_from_the_plugin_means_it_may_have_arrived(self):
        self.server()
        carrier, self.takes = self.carrier(), None
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        self.alice.send("opencode-skyrim", "hello")
        carrier.look()
        self.takes = True
        with mock.patch.object(opencode_sessions, "RETRY_S", 0):
            carrier.look()
        self.assertIn("it may be a repeat", self.given[1][1])

    def test_mail_on_its_way_when_a_window_closed_comes_back_with_the_next_one(self):
        self.server()
        self.alice.send("opencode-skyrim", "on its way")
        self.box.claim("opencode-skyrim")
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        self.assertIn("it may be a repeat", self.given[0][1])

    def test_only_one_window_carries_the_mail_of_a_session(self):
        self.server().call("sessions", {"_session": ONE})
        first, second = self.carrier(), self.carrier()
        for carrier in (first, second):
            carrier.told({"active": ONE, "title": "", "state": "idle"})
            carrier.look()
        self.alice.send("opencode-skyrim", "once")
        for carrier in (first, second):
            carrier.look()
        self.assertEqual(len(self.given), 1)

    def test_a_window_with_two_sessions_that_never_used_the_mailbox_gives_mail_to_the_one_in_use(self):
        self.server()
        carrier = self.carrier()
        for sid in (TWO, ONE):
            carrier.told({"active": sid, "title": "", "state": "idle"})
        self.alice.send("opencode-skyrim", "hello")
        carrier.look()
        self.assertEqual([sid for sid, _ in self.given], [ONE])

    def test_a_deleted_session_gets_nothing(self):
        self.server().call("sessions", {"_session": ONE})
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.told({"gone": ONE})
        self.alice.send("opencode-skyrim", "hello")
        carrier.look()
        self.assertEqual(self.given, [])


class ListedAndReached(OpenCodeCase):
    def listed(self):
        asker = mailbox.Server(self.box, "x4", "C:/x4")
        asker.on_initialize({"clientInfo": {"name": "claude-code"}})
        self.addCleanup(asker.close)
        return asker.call("sessions", {})

    def test_it_is_listed_with_its_title_and_state_and_reached_by_title(self):
        self.server()
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "Fix the build", "state": "idle"})
        carrier.look()
        self.assertIn('opencode-skyrim = "Fix the build" - idle, opencode, C:/game', self.listed())
        self.alice.send("fix the BUILD", "hello")
        carrier.look()
        self.assertEqual(self.given[0][0], ONE)

    def test_without_the_plugin_the_sender_is_told(self):
        self.server()
        self.assertIn("plugin", self.alice.send("opencode-skyrim", "hello"))

    def test_a_file_a_dead_window_left_names_no_open_session(self):
        self.server().call("sessions", {"_session": ONE})
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "Old", "state": "busy"})
        carrier.look()
        self.running.clear()
        self.assertEqual(opencode_sessions.open_sessions(self.box.base), {})
        self.assertNotIn("Old", self.listed())

    def test_a_file_that_holds_anything_else_is_ignored(self):
        folder = self.base / "hosts"
        folder.mkdir(parents=True)
        for n, text in enumerate(("{broken", "[]", '{"process": 7}', "[" * 60000,
                                  json.dumps({"process": WINDOW, "sessions": {ONE: 7, "../x": {"title": "x"}}}))):
            (folder / "{}.json".format(n)).write_text(text, encoding="utf-8")
        self.assertEqual(opencode_sessions.open_sessions(self.box.base), {})

    def test_the_session_argument_never_reaches_a_tool_and_only_opencode_may_name_one(self):
        server = self.server()
        server.call("join", {"_session": ONE, "about": "building"})
        self.assertEqual(self.box.record(server.session.name)["session_id"], ONE)
        claude = mailbox.Server(self.box, "x4", "C:/x4")
        claude.on_initialize({"clientInfo": {"name": "claude-code"}})
        self.addCleanup(claude.close)
        claude.call("sessions", {"_session": TWO})
        self.assertNotEqual(self.box.record(claude.session.name).get("session_id"), TWO)


class TheProgramThePluginStarts(OpenCodeCase):
    """`mailbox.py carry`: JSON lines in, JSON lines out; it ends with the window."""

    def run_lines(self, answer):
        lines, out = queue.Queue(), []

        class In:
            def __iter__(self):
                return iter(lines.get, None)

        class Out(io.StringIO):
            def write(self, text):
                for line in text.splitlines():
                    out.append(json.loads(line))
                    reply = answer(out[-1])
                    if reply is not None:
                        lines.put(json.dumps(reply) + "\n")
                return len(text)
        thread = threading.Thread(target=opencode_sessions.carry, args=(self.box, WINDOW, In(), Out()),
                                  kwargs={"poll": 0.02})
        thread.start()
        return lines, out, thread

    def test_a_message_is_written_out_answered_and_read(self):
        self.server()
        lines, out, thread = self.run_lines(lambda row: {"ack": row["n"], "ok": True})
        lines.put(json.dumps({"active": ONE, "title": "", "state": "idle"}) + "\n")
        lines.put("no json\n")
        self.alice.send("opencode-skyrim", "hello")
        until = time.monotonic() + 10
        while self.box.unread("opencode-skyrim") + self.box._on_its_way("opencode-skyrim") and time.monotonic() < until:
            time.sleep(0.02)
        lines.put(None)
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual((len(out), out[0]["session"]), (1, ONE))
        self.assertEqual(len(list((self.base / "read" / "opencode-skyrim").glob("*.json"))), 1)
        self.assertEqual(list((self.base / "hosts").glob("*.json")), [])            # the window is gone
        self.assertFalse(self.box.waiting("opencode-skyrim"))

    def test_an_answer_that_does_not_come_ends_the_wait(self):
        self.server()
        with mock.patch.object(opencode_sessions, "ACK_S", 0.1):
            lines, out, thread = self.run_lines(lambda row: None)
            lines.put(json.dumps({"active": ONE, "title": "", "state": "idle"}) + "\n")
            self.alice.send("opencode-skyrim", "hello")
            until = time.monotonic() + 10
            while not (out and self.box.unread("opencode-skyrim")) and time.monotonic() < until:
                time.sleep(0.02)
            lines.put(None)
            thread.join(10)
        self.assertEqual((len(out), self.box.unread("opencode-skyrim")), (1, 1))


if __name__ == "__main__":
    unittest.main()
