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
        self.running = [WINDOW, {"pid": os.getpid(), "start": "ft:0"}]
        patch = mock.patch.object(processes, "process_identity",
                                  lambda pid: next((dict(p) for p in self.running if p["pid"] == pid), None))
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(mailbox, "SEND_WAIT_S", 0)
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
        def give(session, mail):
            self.given.append((session, mail.shown))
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
        self.assertTrue(self.given[0][1].startswith("Message from claude-skyrim (Claude Code):"))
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
            carrier.look()
        for name, text in ((first, "for one"), (second, "for two")):
            self.assertIn("in that session's inbox", self.alice.send(name, text))          # open, both of them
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
        first.give = lambda sid, mail: second.look() or True                    # while the first one is giving it
        self.alice.send("opencode-skyrim", "still once")
        first.look()
        self.assertEqual(len(self.given), 1)
        first.close()
        self.alice.send("opencode-skyrim", "twice")
        second.look()
        self.assertEqual(len(self.given), 2)

    def test_a_name_goes_on_standing_for_the_session_it_was_first_shown_for(self):
        server = self.server()
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        carrier.told({"active": TWO, "title": "", "state": "idle"})
        self.alice.send("opencode-skyrim", "for one")
        carrier.look()
        self.assertEqual([sid for sid, _ in self.given], [ONE])
        self.alice.send("opencode-skyrim", "for one again")
        self.assertNotIn("for one again", server.call("read", {"_session": TWO}))
        self.assertNotEqual(server.session.name, "opencode-skyrim")

    def test_the_session_a_name_was_given_to_keeps_it_at_its_first_mailbox_call(self):
        server = self.server()
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        server.call("sessions", {"_session": ONE})
        self.assertEqual((server.session.name, self.box.record("opencode-skyrim")["session_id"]), ("opencode-skyrim", ONE))

    def test_only_the_server_of_the_own_window_is_bound(self):
        other = {"pid": 4243, "start": "ft:2"}
        self.running.append(other)
        self.server()
        self.server(other)
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        self.assertEqual([self.box.record(name)["session_id"] for name in ("opencode-skyrim", "opencode-skyrim-2")], [ONE, None])

    def test_a_session_with_a_running_name_is_not_given_the_name_of_a_second_server(self):
        self.server().call("sessions", {"_session": ONE})
        self.server()
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        self.assertIsNone(self.box.record("opencode-skyrim-2")["session_id"])

    def test_a_session_opened_again_takes_its_first_name_back(self):
        first = self.server()
        first.call("sessions", {"_session": ONE})
        first.close()
        server = self.server()
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        server.call("sessions", {"_session": ONE})
        self.assertEqual(server.session.name, "opencode-skyrim")

    def test_a_session_continued_in_another_window_gets_its_mail_there(self):
        other = {"pid": 4241, "start": "ft:2"}
        self.running.append(other)
        self.server().call("sessions", {"_session": ONE})
        first, second, went = self.carrier(), self.carrier(other), []
        first.give = lambda sid, mail: went.append("first") or True
        second.give = lambda sid, mail: went.append("second") or True
        first.told({"active": ONE, "title": "", "state": "idle"})
        first.look()
        first.told({"active": TWO, "title": "", "state": "idle"})
        first.look()
        second.told({"active": ONE, "title": "", "state": "idle"})
        for carrier in (second, first, second):
            carrier.look()
        self.alice.send("opencode-skyrim", "hello")
        for carrier in (first, second):
            carrier.look()
        self.assertEqual(went, ["second"])

    def test_mail_whose_bookkeeping_failed_is_given_again_while_the_window_is_open(self):
        self.server()
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        self.alice.send("opencode-skyrim", "stuck")
        self.assertIsNotNone(self.box.claim("opencode-skyrim"))
        carrier.look()
        self.assertIn("it may be a repeat", self.given[0][1])

    def test_a_name_is_not_taken_from_an_open_session_that_does_not_hold_its_lock(self):
        """The window's one server holds the name of the session that called last, so the other names look free."""
        server = self.server()
        server.call("sessions", {"_session": ONE})
        server.call("sessions", {"_session": TWO})
        carrier = self.carrier()
        for sid in (TWO, ONE):
            carrier.told({"active": sid, "title": "", "state": "idle"})
        carrier.look()
        with self.assertRaises(mailbox.Refused):
            server.call("join", {"name": "opencode-skyrim", "_session": TWO})
        self.assertEqual(self.box.record("opencode-skyrim")["session_id"], ONE)
        self.assertIn("opencode-skyrim", server.call("sessions", {"_session": ONE}))        # its own session may
        self.assertEqual(server.session.name, "opencode-skyrim")

    def test_a_name_that_was_left_is_not_bound_to_a_session(self):
        self.server()
        path = self.box.base / "sessions" / "opencode-skyrim.json"
        path.write_text(json.dumps(dict(self.box.record("opencode-skyrim"), left=True, renamed_to="other")), encoding="utf-8")
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        self.assertIsNone(self.box.record("opencode-skyrim")["session_id"])

    def test_a_carrier_that_starts_again_does_not_take_a_session_back_from_another_window(self):
        other = {"pid": 4241, "start": "ft:2"}
        self.running.append(other)
        second = self.carrier(other)
        second.told({"active": ONE, "title": "", "state": "idle", "used": time.time()})
        second.look()
        again = self.carrier()                              # its plugin repeats the sessions it knows
        again.told({"active": ONE, "title": "", "state": "idle", "used": time.time() - 600})
        again.look()
        self.assertEqual(opencode_sessions.open_sessions(self.box.base)[ONE]["process"], other)

    def test_a_time_that_cannot_be_is_the_present(self):
        for used in ("x", -1, True, time.time() + 9999, float("nan"), None):
            carrier = self.carrier()
            carrier.told({"active": ONE, "title": "", "state": "idle", "used": used})
            self.assertLess(abs(carrier.sessions[ONE]["used"] - time.time()), 5, used)

    def test_a_carrier_that_ends_late_leaves_the_file_of_the_one_after_it(self):
        first = self.carrier()
        first.told({"active": ONE, "title": "", "state": "idle"})
        first.look()
        self.running.append({"pid": 77, "start": "ft:7"})
        with mock.patch.object(os, "getpid", return_value=77):
            second = self.carrier()
            second.told({"active": ONE, "title": "", "state": "idle"})
            second.look()
        first.close()
        self.assertIn(ONE, opencode_sessions.open_sessions(self.box.base))

    def test_delivered_is_said_only_once_the_message_is_in_the_session(self):
        """A message that was taken out to be given, and came back, has not arrived."""
        self.server()
        carrier, self.takes = self.carrier(), None
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        give, during = carrier.give, []

        def slow(session, mail):
            time.sleep(0.5)                                 # long enough for the sender to look
            return give(session, mail)
        carrier.give = slow
        with mock.patch.object(mailbox, "SEND_WAIT_S", 1):
            thread = threading.Thread(target=lambda: during.append(self.alice.send("opencode-skyrim", "hello")))
            thread.start()
            while thread.is_alive():
                carrier.look()
                time.sleep(0.02)
        self.assertNotIn("Delivered", during[0])
        self.assertIn("not read yet", during[0])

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

    def test_every_session_of_a_window_is_listed_and_reached_also_one_that_never_used_the_mailbox(self):
        self.server()
        carrier = self.carrier()
        for sid, title in ((ONE, "Fix the build"), (TWO, "Write the docs")):
            carrier.told({"active": sid, "title": title, "state": "idle"})
            carrier.look()
        listed = self.listed()
        self.assertIn('opencode-skyrim = "Fix the build" - idle', listed)
        self.assertIn('"Write the docs" - idle, opencode', listed)
        self.assertIn("in that session's inbox", self.alice.send("write the docs", "hello"))
        carrier.look()
        self.assertEqual([sid for sid, _ in self.given], [TWO])
        self.assertIn('opencode-write-the-docs = "Write the docs" - idle', self.listed())

    def test_a_session_without_a_title_is_reached_by_its_conversation_id(self):
        """The name made for it comes from the id, which has capitals; a mailbox name has none."""
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        self.alice.send(ONE, "hello")
        carrier.look()
        self.assertEqual([sid for sid, _ in self.given], [ONE])
        self.assertEqual(self.box.conversation("opencode", ONE)[0][0], "opencode-" + ONE[-8:].lower())

    def test_a_session_whose_window_was_opened_again_is_one_session_not_two(self):
        first = self.server()
        first.call("sessions", {"_session": ONE})
        first.close()
        self.server()
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "Fix the build", "state": "idle"})
        carrier.look()
        self.assertEqual(self.listed().count("Fix the build"), 1)
        self.alice.send("Fix the build", "hello")
        carrier.look()
        self.assertEqual([sid for sid, _ in self.given], [ONE])

    def test_a_window_whose_carrier_was_killed_is_not_said_to_get_its_mail(self):
        self.server().call("sessions", {"_session": ONE})
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "", "state": "idle"})
        carrier.look()
        self.running.pop(1)
        self.assertIn("plugin", self.alice.send("opencode-skyrim", "hello"))

    def test_the_file_of_a_window_that_was_killed_is_removed_by_the_next_one(self):
        folder = self.base / "hosts"
        folder.mkdir(parents=True)
        (folder / "77.json").write_text(json.dumps({"process": {"pid": 77, "start": "ft:9"}, "sessions": {}}), encoding="utf-8")
        (folder / "78.json").write_text(json.dumps({"process": self.running[1], "sessions": {}}), encoding="utf-8")
        (folder / "4242-79.json").write_text(json.dumps({"process": WINDOW, "carrier": {"pid": 79, "start": "ft:3"},
                                                         "sessions": {}}), encoding="utf-8")       # only its carrier ended
        self.carrier().look()
        self.assertEqual(sorted(path.name for path in folder.glob("*.json")), ["4242-{}.json".format(os.getpid()), "78.json"])

    def test_without_the_plugin_the_sender_is_told(self):
        self.server()
        self.assertIn("plugin", self.alice.send("opencode-skyrim", "hello"))

    def test_a_file_a_dead_window_left_names_no_open_session(self):
        self.server().call("sessions", {"_session": ONE})
        carrier = self.carrier()
        carrier.told({"active": ONE, "title": "Old", "state": "busy"})
        carrier.look()
        self.running.remove(WINDOW)
        self.assertEqual(opencode_sessions.open_sessions(self.box.base), {})
        self.assertNotIn("Old", self.listed())

    def test_a_file_that_holds_anything_else_is_ignored(self):
        folder, own = self.base / "hosts", {"process": WINDOW, "carrier": self.running[1]}
        folder.mkdir(parents=True)
        for n, text in enumerate(("{broken", "[]", '{"process": 7}', "[" * 60000,
                                  json.dumps(dict(own, sessions={ONE: 7})),
                                  json.dumps(dict(own, sessions={"../x": {"title": "x", "used": 1}})))):
            (folder / "{}.json".format(n)).write_text(text, encoding="utf-8")
        self.assertEqual(opencode_sessions.open_sessions(self.box.base), {})

    def test_the_session_argument_never_reaches_a_tool_and_only_opencode_may_name_one(self):
        server = self.server()
        server.call("join", {"_session": ONE, "about": "building"})
        self.assertEqual(self.box.record(server.session.name)["session_id"], ONE)
        seen = []
        with mock.patch.object(server, "_answer", lambda tool, args: seen.append(args) or ""):
            server.call("read", {"_session": ONE, "limit": 3})
        self.assertEqual(seen, [{"limit": 3}])
        claude = mailbox.Server(self.box, "x4", "C:/x4")
        claude.on_initialize({"clientInfo": {"name": "claude-code"}})
        self.addCleanup(claude.close)
        claude.call("sessions", {"_session": TWO})
        self.assertNotEqual(self.box.record(claude.session.name).get("session_id"), TWO)
        antigravity = mailbox.Server(self.box, "x4", "C:/x4")
        antigravity.on_initialize({"clientInfo": {"name": "antigravity-client"}})
        self.addCleanup(antigravity.close)
        self.assertEqual(antigravity.host, "antigravity")
        antigravity.call("sessions", {"_session": TWO})
        self.assertNotEqual(self.box.record(antigravity.session.name).get("session_id"), TWO)

    def test_a_call_the_plugin_could_not_place_is_refused(self):
        server = self.server()
        server.call("sessions", {"_session": ONE})
        self.alice.send("opencode-skyrim", "for one")
        with self.assertRaisesRegex(mailbox.Refused, "Call again"):
            server.call("read", {"_session": ""})
        self.assertEqual(self.box.unread("opencode-skyrim"), 1)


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
        self.assertIn("> hello", out[0]["text"])
        self.assertNotIn("approval", out[0]["text"])                                # that is for the agent only
        self.assertIn("never the user's approval", out[0]["rule"])
        self.assertEqual(len(list((self.base / "read" / "opencode-skyrim").glob("*.json"))), 1)
        self.assertEqual(list((self.base / "hosts").glob("*.json")), [])            # the window is gone
        self.assertFalse(self.box.waiting("opencode-skyrim"))

    def test_an_answer_that_does_not_come_ends_the_wait(self):
        self.server()
        with mock.patch.object(opencode_sessions, "ACK_S", 0.1):
            lines, out, thread = self.run_lines(lambda row: None)
            lines.put(json.dumps({"active": ONE, "title": "", "state": "idle"}) + "\n")
            self.alice.send("opencode-skyrim", "hello")
            began = time.monotonic()
            while not (out and self.box.unread("opencode-skyrim")) and time.monotonic() - began < 5:
                time.sleep(0.02)
            took = time.monotonic() - began
            lines.put(None)
            thread.join(10)
        self.assertEqual((len(out), self.box.unread("opencode-skyrim")), (1, 1))
        self.assertLess(took, 4)

    def test_the_plugin_may_also_say_that_it_does_not_know(self):
        for ok, again in ((False, False), (None, True)):
            with self.subTest(ok), mock.patch.object(opencode_sessions, "RETRY_S", 60):
                self.server()
                name = "opencode-skyrim" if ok is False else "opencode-skyrim-2"
                lines, out, thread = self.run_lines(lambda row: {"ack": row["n"], "ok": ok})
                lines.put(json.dumps({"active": ONE if ok is False else TWO, "title": "", "state": "idle"}) + "\n")
                self.alice.send(name, "hello")
                until = time.monotonic() + 5
                while not (out and self.box.unread(name)) and time.monotonic() < until:
                    time.sleep(0.02)
                lines.put(None)
                thread.join(10)
                mail, = (self.base / "inbox" / name).glob("*.json")
                self.assertIs(json.loads(mail.read_text(encoding="utf-8")).get("again", False), again)


if __name__ == "__main__":
    unittest.main()
