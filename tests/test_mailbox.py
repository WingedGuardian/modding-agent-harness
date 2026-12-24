"""Messages between agent sessions on one machine (modding_harness.mailbox): the store, liveness and the notice."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from modding_harness import mailbox

ROOT = Path(__file__).resolve().parents[1]


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name) / "mailbox"
        self.box = mailbox.Mailbox(self.base)
        self.addCleanup(self._tmp.cleanup)

    def join(self, name, **kw):
        session = self.box.join(name, host=kw.get("host", "claude"), project=kw.get("project", "C:/game"),
                                about=kw.get("about", ""), host_process=kw.get("host_process"),
                                session_id=kw.get("session_id"))
        self.addCleanup(session.close)
        return session


class JoinAndSessions(StoreCase):
    def test_a_joined_session_is_listed_as_live(self):
        self.join("claude-skyrim", about="toolkit work")
        rows = self.box.sessions()
        self.assertEqual([r["name"] for r in rows], ["claude-skyrim"])
        self.assertTrue(rows[0]["live"])
        self.assertEqual(rows[0]["about"], "toolkit work")

    def test_a_name_held_by_a_live_session_cannot_be_taken(self):
        self.join("codex-souls")
        with self.assertRaises(mailbox.Refused) as caught:
            self.join("codex-souls")
        self.assertIn("live session", str(caught.exception))

    def test_a_closed_session_is_listed_as_not_live_and_its_name_can_be_taken_again(self):
        first = self.join("codex-souls")
        first.close()
        self.assertFalse(self.box.sessions()[0]["live"])
        self.join("codex-souls")
        self.assertTrue(self.box.sessions()[0]["live"])

    def test_a_name_outside_the_allowed_shape_is_refused(self):
        for bad in ("", "Has Space", "../up", "a" * 49, "-lead", "UPPER"):
            with self.assertRaises(mailbox.Refused, msg=bad):
                self.join(bad)

    def test_the_default_name_takes_the_next_number_when_the_plain_one_is_live(self):
        self.join(self.box.free_name("claude", "skyrim"))
        second = self.box.free_name("claude", "skyrim")
        self.assertEqual(second, "claude-skyrim-2")

    def test_renaming_releases_the_old_name(self):
        session = self.join("claude-skyrim")
        session.rename("claude-toolkit")
        names = {r["name"]: r["live"] for r in self.box.sessions()}
        self.assertEqual(names, {"claude-skyrim": False, "claude-toolkit": True})
        self.join("claude-skyrim")


class SendAndRead(StoreCase):
    def test_a_message_is_read_once_with_the_framing_line(self):
        alice, bob = self.join("claude-skyrim"), self.join("codex-souls")
        alice.send("codex-souls", "build done")
        text = bob.read()
        self.assertIn("From session claude-skyrim (an agent, not the user)", text)
        self.assertIn(mailbox.FRAME_TAIL, text)
        self.assertIn("build done", text)
        self.assertEqual(bob.read(), mailbox.NO_MAIL)

    def test_every_returned_message_carries_the_framing_line(self):
        alice, bob = self.join("claude-skyrim"), self.join("codex-souls")
        for n in range(3):
            alice.send("codex-souls", "note {}".format(n))
        text = bob.read()
        self.assertEqual(text.count(mailbox.FRAME_TAIL), 3)

    def test_sending_to_an_unknown_name_is_refused(self):
        alice = self.join("claude-skyrim")
        with self.assertRaises(mailbox.Refused) as caught:
            alice.send("nobody-here", "hi")
        self.assertIn("no session named", str(caught.exception))

    def test_a_message_to_a_session_that_is_not_live_waits_for_it(self):
        alice, bob = self.join("claude-skyrim"), self.join("codex-souls")
        bob.close()
        result = alice.send("codex-souls", "for later")
        self.assertIn("not live", result)
        self.assertIn("for later", self.join("codex-souls").read())

    def test_a_message_over_the_size_limit_is_refused(self):
        alice, _ = self.join("claude-skyrim"), self.join("codex-souls")
        with self.assertRaises(mailbox.Refused):
            alice.send("codex-souls", "x" * (mailbox.MAX_TEXT + 1))

    def test_an_empty_message_is_refused(self):
        alice, _ = self.join("claude-skyrim"), self.join("codex-souls")
        with self.assertRaises(mailbox.Refused):
            alice.send("codex-souls", " \n ")

    def test_a_full_inbox_refuses_the_sender(self):
        alice, _ = self.join("claude-skyrim"), self.join("codex-souls")
        with mock.patch.object(mailbox, "MAX_UNREAD", 2):
            alice.send("codex-souls", "one")
            alice.send("codex-souls", "two")
            with self.assertRaises(mailbox.Refused) as caught:
                alice.send("codex-souls", "three")
        self.assertIn("unread", str(caught.exception))

    def test_control_characters_are_removed_but_lines_kept(self):
        alice, bob = self.join("claude-skyrim"), self.join("codex-souls")
        alice.send("codex-souls", "line one\x1b[31m\nline two\x00")
        text = bob.read()
        self.assertIn("line one[31m\nline two", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x00", text)

    def test_two_senders_at_once_lose_nothing(self):
        senders = [self.join("sender-{}".format(n)) for n in range(4)]
        bob = self.join("codex-souls")
        errors = []

        def burst(session):
            try:
                for i in range(15):
                    session.send("codex-souls", "{} {}".format(session.name, i))
            except Exception as exc:                               # noqa: BLE001 -- reported below
                errors.append(exc)
        threads = [threading.Thread(target=burst, args=(s,)) for s in senders]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(bob.read(limit=100).count(mailbox.FRAME_TAIL), 60)

    def test_read_returns_at_most_its_limit_and_says_how_many_wait(self):
        alice, bob = self.join("claude-skyrim"), self.join("codex-souls")
        for n in range(5):
            alice.send("codex-souls", "m{}".format(n))
        text = bob.read(limit=2)
        self.assertEqual(text.count(mailbox.FRAME_TAIL), 2)
        self.assertIn("3 more waiting", text)
        self.assertIn("m0", text)                                  # oldest first


class Retention(StoreCase):
    def test_read_messages_older_than_the_keep_period_are_deleted_and_unread_ones_kept(self):
        alice, bob = self.join("claude-skyrim"), self.join("codex-souls")
        alice.send("codex-souls", "old and read")
        bob.read()
        alice.send("codex-souls", "old but unread")
        old = time.time() - (mailbox.READ_KEEP_DAYS + 1) * 86400
        for f in list((self.base / "read").rglob("*.json")) + list((self.base / "inbox").rglob("*.json")):
            os.utime(f, (old, old))
        self.box.prune()
        self.assertEqual(list((self.base / "read").rglob("*.json")), [])
        self.assertEqual(len(list((self.base / "inbox").rglob("*.json"))), 1)


class Notice(StoreCase):
    def test_the_notice_names_the_sender_for_the_session_of_this_host_process(self):
        host = mailbox.process_identity(os.getpid())
        alice = self.join("claude-skyrim")
        self.join("codex-souls", host_process=host)
        alice.send("codex-souls", "hi")
        alice.send("codex-souls", "again")
        line = self.box.notice(ancestors=[host], session_id=None)
        self.assertIn("2 unread", line)
        self.assertIn("codex-souls", line)
        self.assertIn("claude-skyrim", line)

    def test_the_notice_matches_on_the_host_session_id(self):
        alice = self.join("claude-skyrim")
        self.join("claude-toolkit", session_id="abc-123")
        alice.send("claude-toolkit", "hi")
        self.assertIn("1 unread", self.box.notice(ancestors=[], session_id="abc-123"))

    def test_no_notice_without_mail_or_for_another_session(self):
        alice = self.join("claude-skyrim")
        self.join("codex-souls", host_process={"pid": 999999, "start": "x"})
        self.assertEqual(self.box.notice(ancestors=[], session_id="other"), "")
        alice.send("codex-souls", "hi")
        self.assertEqual(self.box.notice(ancestors=[{"pid": 1, "start": "y"}], session_id="other"), "")

    def test_a_pending_marker_exists_exactly_while_an_inbox_has_unread_mail(self):
        alice, bob = self.join("claude-skyrim"), self.join("codex-souls")
        alice.send("codex-souls", "hi")
        self.assertTrue((self.base / "pending" / "codex-souls").exists())
        bob.read()
        self.assertFalse((self.base / "pending" / "codex-souls").exists())


class Processes(unittest.TestCase):
    def test_this_process_has_an_identity_and_ancestors(self):
        me = mailbox.process_identity(os.getpid())
        self.assertEqual(me["pid"], os.getpid())
        self.assertTrue(me["start"])
        chain = mailbox.ancestors()
        self.assertEqual(chain[0]["pid"], os.getpid())
        if sys.platform in ("win32", "linux"):
            self.assertIn(os.getppid(), [p["pid"] for p in chain])

    def test_a_dead_pid_has_no_identity(self):
        self.assertIsNone(mailbox.process_identity(2 ** 30))


class KilledServer(unittest.TestCase):
    def test_a_killed_server_drops_off_the_live_list_with_no_stale_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, MODDING_HARNESS_MAILBOX_DIR=str(Path(tmp) / "mailbox"), PYTHONPATH=str(ROOT))
            out = open(Path(tmp) / "out.txt", "wb")
            proc = subprocess.Popen([sys.executable, "-B", "-m", "modding_harness.mailbox", "serve", "--label", "test",
                                     "--project", tmp], stdin=subprocess.PIPE, stdout=out, stderr=subprocess.DEVNULL,
                                    env=env, cwd=str(ROOT))
            try:
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "codex-mcp-client", "version": "0"}}}).encode() + b"\n")
                proc.stdin.flush()
                box = mailbox.Mailbox(Path(tmp) / "mailbox")
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and not any(r["live"] for r in box.sessions()):
                    time.sleep(0.05)
                self.assertEqual([(r["name"], r["live"]) for r in box.sessions()], [("codex-test", True)])
                proc.kill()
                proc.wait(timeout=20)
                self.assertEqual([(r["name"], r["live"]) for r in box.sessions()], [("codex-test", False)])
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=20)
                proc.stdin.close()
                out.close()


if __name__ == "__main__":
    unittest.main()
