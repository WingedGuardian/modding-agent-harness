"""Which ledger the launch queue uses: one per PC without any setup, so toolkits of different games wait for each other.
The queue itself is tested in the toolkits, against their vendored copy of this file."""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "modding_harness"
TURN = """
import sys; sys.path.insert(0, 'tools')
from modding_harness import shared_claims as s
import os
s.enqueue(sys.argv[1], 'test', os.getpid(), 'private', files=[])
s.take_turn(sys.argv[1], games=lambda: [])
print(s.write_ledger_path())
"""


class OneLedgerPerPC(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.data = self.base / "data"
        self.shared = self.data / "modding-agent-harness" / "shared-claims" / "shared-claims.json"
        for name in ("skyrim", "x4"):
            shutil.copytree(PACKAGE, self.base / name / "tools" / "modding_harness", ignore=shutil.ignore_patterns("__pycache__"))

    def run_in(self, toolkit, *args, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith("SHARED_CLAIMS_")}
        base.update(dict({"LOCALAPPDATA": str(self.data)}, **env))
        return subprocess.run([sys.executable, "-B"] + list(args), cwd=self.base / toolkit, env=base, capture_output=True,
                              text=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def claims(self, toolkit, *args, **env):
        done = self.run_in(toolkit, "tools/modding_harness/shared_claims.py", *args, **env)
        return done.returncode, json.loads(done.stdout)

    def own(self, toolkit, value):
        path = self.base / toolkit / ".claude" / "shared-claims.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def held(self, toolkit):
        code, rows = self.claims(toolkit, "status")
        self.assertEqual(code, 0, rows)
        return {row["owner"] for row in rows if row["owner"]}

    def claim(self, toolkit, owner):
        return self.claims(toolkit, "claim", "active_live_test_owner", "--owner", owner, "--reason", "r", "--session-claim")

    def test_a_claim_in_one_toolkit_is_seen_in_the_other(self):
        self.assertEqual(self.claim("skyrim", "souls")[0], 0)
        self.assertEqual(self.held("x4"), {"souls"})
        code, answer = self.claim("x4", "ships")
        self.assertEqual(code, 3, answer)
        self.assertTrue(self.shared.is_file())
        self.assertFalse((self.base / "skyrim" / ".claude").exists())

    def test_a_queue_turn_in_one_toolkit_is_seen_in_the_other(self):
        done = self.run_in("skyrim", "-c", TURN, "souls")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, str(self.shared)), done.stderr)
        self.assertEqual(self.held("x4"), {"souls"})

    def test_a_pin_goes_before_the_default_also_for_the_queue(self):
        pinned = self.base / "pinned.json"
        self.shared.parent.mkdir(parents=True)
        (self.shared.parent / "machine-ledger.json").write_text(json.dumps({"ledger": str(pinned)}), encoding="utf-8")
        done = self.run_in("x4", "-c", TURN, "ships")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, str(pinned)), done.stderr)
        self.assertFalse(self.shared.exists())
        done = self.run_in("x4", "-c", TURN, "ships", SHARED_CLAIMS_LEDGER=str(self.base / "private.json"))
        self.assertIn("not a private ledger", done.stderr)

    def test_a_configured_ledger_goes_before_the_default(self):
        self.assertEqual(self.claims("x4", "claim", "active_live_test_owner", "--owner", "a", "--reason", "r", "--session-claim",
                                     SHARED_CLAIMS_LEDGER=str(self.base / "named.json"))[0], 0)
        self.assertTrue((self.base / "named.json").is_file())
        self.assertFalse(self.shared.exists())

    def test_a_launch_with_a_ledger_of_its_own_is_told_that_others_may_not_see_it(self):
        note = "import sys; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\nprint(s.private_ledger_note())"
        self.assertEqual(self.run_in("skyrim", "-c", note).stdout.strip(), "None")
        self.assertEqual(self.run_in("skyrim", "-c", note, SHARED_CLAIMS_LEDGER=str(self.shared)).stdout.strip(), "None")
        named = self.base / "named.json"
        said = self.run_in("skyrim", "-c", note, SHARED_CLAIMS_LEDGER=str(named)).stdout
        for part in ("$SHARED_CLAIMS_LEDGER", str(named), str(self.shared)):
            self.assertIn(part, said)
        conf = self.base / "skyrim" / ".claude" / "shared-claims.conf"
        conf.parent.mkdir()
        conf.write_text("ledger = mine.json\n", encoding="utf-8")
        said = self.run_in("skyrim", "-c", note).stdout
        self.assertIn(str(conf), said)
        self.assertIn(str(self.base / "skyrim" / "mine.json"), said)
        self.shared.parent.mkdir(parents=True)
        (self.shared.parent / "machine-ledger.json").write_text(json.dumps({"ledger": str(named)}), encoding="utf-8")
        self.assertEqual(self.run_in("skyrim", "-c", note).stdout.strip(), "None")      # a launch uses the pinned one

    def test_a_claim_in_the_toolkits_own_older_ledger_counts_until_it_is_released(self):
        own = self.own("skyrim", {"updated": None})
        self.assertEqual(self.claims("skyrim", "--ledger", str(own), "claim", "active_live_test_owner", "--owner", "old",
                                     "--reason", "r", "--session-claim")[0], 0)
        self.assertEqual(self.held("skyrim"), {"old"})
        self.assertEqual(self.claims("skyrim", "release", "active_live_test_owner", "--owner", "old")[0], 0)
        self.assertEqual(self.claim("skyrim", "new")[0], 0)
        self.assertEqual(self.held("x4"), {"new"})

    def test_a_run_from_before_the_update_ends_in_its_own_ledger(self):
        """Its turn and the files it listed are in the old ledger; the calls that end it do not name one."""
        listed, own = self.base / "test.ini", self.own("skyrim", {"updated": None})
        listed.write_text("original", encoding="utf-8")
        done = self.run_in("skyrim", "-c", TURN.replace("files=[]", "files=[{!r}]".format(str(listed))), "old",
                           SHARED_CLAIMS_LEDGER=str(own))
        self.assertEqual(done.returncode, 0, done.stderr)
        listed.write_text("changed by the test", encoding="utf-8")
        self.assertEqual(self.claims("skyrim", "seal", "--owner", "old")[0], 0)
        # Not through the command: it looks for running games itself, so it refuses outside Windows and while one runs.
        done = self.run_in("skyrim", "-c", "import sys; sys.path.insert(0, 'tools')\nfrom modding_harness import "
                                           "shared_claims as s\ns.restore('old', games=lambda: [])")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(listed.read_text(encoding="utf-8"), "original")
        for slot in ("active_shared_config_owner", "active_live_test_owner"):
            self.assertEqual(self.claims("skyrim", "release", slot, "--owner", "old")[0], 0)
        self.assertEqual(self.held("skyrim"), set())
        self.assertFalse(self.shared.exists() and "old" in self.shared.read_text(encoding="utf-8"))

    def test_a_new_run_waits_for_the_older_ledger_and_every_toolkit_behind_it(self):
        """Its ticket goes into the shared ledger at once: in the old one, another toolkit would not see it."""
        own = self.own("skyrim", {"updated": None, "active_live_test_owner": "old"})      # by name only, of any age
        waits = TURN.replace("s.take_turn(sys.argv[1], games=lambda: [])", "print(s.take_turn(sys.argv[1], games=lambda: []))")
        done = self.run_in("skyrim", "-c", waits, "new")
        self.assertIn("'turn': False", done.stdout, done.stderr)
        self.assertIn("older ledger", done.stdout)
        self.assertTrue(self.shared.is_file())
        self.assertNotIn("new", own.read_text(encoding="utf-8"))
        self.assertEqual(self.claim("skyrim", "new")[0], 3)
        self.assertEqual(self.claims("skyrim", "claim", "active_shared_config_owner", "--owner", "new", "--reason", "r",
                                     "--session-claim")[0], 0)                    # that slot is free in both
        row = next(row for row in self.claims("skyrim", "status")[1] if row["owner"] == "old")
        self.assertEqual((row["verdict"], Path(row["ledger"])), ("legacy-ask-owner", own))
        self.assertEqual(self.claims("skyrim", "release", "active_live_test_owner", "--owner", "old")[0], 0)
        self.assertEqual(self.claims("skyrim", "release", "active_shared_config_owner", "--owner", "new")[0], 0)
        self.assertIn("'turn': True", self.run_in("skyrim", "-c", waits, "new").stdout)

    def test_a_queued_run_in_the_older_ledger_goes_first(self):
        own = self.own("skyrim", {"updated": None})
        ticket = "import sys, os; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\n" \
                 "s.enqueue('old', 'test', os.getpid(), 'private', files=[], path=sys.argv[1])\n" \
                 "s.enqueue('new', 'test', os.getpid(), 'private', files=[])\nprint(s.take_turn('new', games=lambda: []))"
        self.assertRegex(self.run_in("skyrim", "-c", ticket, str(own)).stdout, r"queued: \\*'old")

    def test_the_same_owner_does_not_start_beside_what_it_still_has_in_the_older_ledger(self):
        """A session uses one name for all its runs. A second one would start beside the first, or back up the edits of an
        unrestored test as originals."""
        self.own("skyrim", {"updated": None, "active_live_test_owner": "souls"})
        done = self.run_in("skyrim", "-c", TURN, "souls")
        self.assertIn("still has something in this toolkit's older ledger", done.stderr)
        self.assertIn("release", done.stderr)
        self.assertEqual(self.claims("skyrim", "claim", "active_shared_config_owner", "--owner", "souls", "--reason", "r",
                                     "--session-claim")[0], 0)                  # a slot free in both, not a start
        self.assertEqual(self.claims("skyrim", "release", "active_live_test_owner", "--owner", "souls")[0], 0)
        self.assertEqual(self.run_in("skyrim", "-c", TURN, "souls").returncode, 0)

    def test_a_waiting_session_is_not_told_to_release_the_older_run(self):
        """The holder may still prepare its launch with no game running: released, the waiter would start beside it."""
        own = self.own("skyrim", {"updated": None, "active_live_test_owner": "old"})
        code, answer = self.claim("skyrim", "new")
        self.assertEqual(code, 3)
        self.assertIn("nobody else does that for it", answer["refused"])
        self.assertIn('--ledger "{}" release active_live_test_owner --owner "old"'.format(own), answer["refused"])
        waits = TURN.replace("s.take_turn(sys.argv[1], games=lambda: [])", "print(s.take_turn(sys.argv[1], games=lambda: []))")
        self.assertIn("slot held: active_live_test_owner", self.run_in("skyrim", "-c", waits, "new").stdout)    # x4run looks for it

    def test_the_printed_command_ends_the_older_run_also_when_the_name_is_used_in_both_ledgers(self):
        own = self.own("skyrim", {"updated": None, "active_live_test_owner": "souls"})
        refused = self.claim("skyrim", "other")[1]["refused"]
        self.assertEqual(self.claim("x4", "souls")[0], 0)                      # X4 cannot see Skyrim's older ledger
        said = re.findall(r"`python tools/shared_claims.py ([^`]*release [^`]*)`", refused)
        self.assertEqual(len(said), 1, refused)
        code, answer = self.claims("skyrim", *shlex.split(said[0].replace("\\", "/")))
        self.assertEqual(code, 0, answer)
        self.assertEqual(self.held("x4"), {"souls"})
        self.assertIsNone(json.loads(own.read_text(encoding="utf-8"))["active_live_test_owner"])

    def test_renewing_an_older_claim_does_not_pass_by_a_run_of_another_toolkit(self):
        own = self.own("skyrim", {"updated": None})
        self.claims("skyrim", "--ledger", str(own), "claim", "active_live_test_owner", "--owner", "souls", "--reason", "r",
                    "--session-claim")
        self.assertEqual(self.claim("x4", "ships")[0], 0)
        code, answer = self.claim("skyrim", "souls")
        self.assertEqual(code, 3, answer)
        self.assertIn("'ships'", answer["refused"])

    def test_touch_keeps_a_claim_alive_in_both_ledgers(self):
        own = self.own("skyrim", {"updated": None})
        self.claims("skyrim", "--ledger", str(own), "claim", "active_live_test_owner", "--owner", "souls", "--reason", "r",
                    "--session-claim")
        text = own.read_text(encoding="utf-8")
        own.write_text(re.sub(r'"last_activity": "[^"]*"', '"last_activity": "2026-01-01T00:00:00+00:00"', text), encoding="utf-8")
        self.assertEqual(self.claims("skyrim", "claim", "active_shared_config_owner", "--owner", "souls", "--reason", "r",
                                     "--session-claim")[0], 0)
        code, answer = self.claims("skyrim", "touch", "--owner", "souls")
        self.assertEqual(code, 0, answer)
        self.assertNotIn("2026-01-01", own.read_text(encoding="utf-8"))

    def test_an_older_claim_cannot_wait_for_the_user(self):
        """Nobody starts beside the older ledger, so the mark would promise other sessions a slot they never get."""
        own = self.own("skyrim", {"updated": None})
        self.claims("skyrim", "--ledger", str(own), "claim", "active_live_test_owner", "--owner", "souls", "--reason", "r",
                    "--session-claim")
        code, answer = self.claims("skyrim", "await-user", "--owner", "souls")
        self.assertEqual(code, 3, answer)
        self.assertIn("release", answer["refused"])

    def test_a_setting_that_names_the_toolkits_own_ledger_makes_it_an_ordinary_one(self):
        own = self.own("skyrim", {"updated": None})
        self.assertEqual(self.claim("x4", "leftover")[0], 0)                   # in the PC's ledger, which is not used here
        for setting in ("variable", "pin"):
            env = {"SHARED_CLAIMS_LEDGER": str(own)} if setting == "variable" else {}
            if setting == "pin":
                (self.shared.parent / "machine-ledger.json").write_text(json.dumps({"ledger": str(own)}), encoding="utf-8")
            for step in (["claim", "active_live_test_owner", "--owner", "souls", "--reason", "r", "--session-claim"],
                         ["claim", "active_live_test_owner", "--owner", "souls", "--reason", "r", "--session-claim"],
                         ["await-user", "--owner", "souls"], ["release", "active_live_test_owner", "--owner", "souls"]):
                code, answer = self.claims("skyrim", *step, **env)
                self.assertEqual(code, 0, (setting, step, answer))

    def test_touch_refreshes_the_pcs_ledger_also_when_the_older_one_is_busy(self):
        own = self.own("skyrim", {"updated": None})
        self.claims("skyrim", "--ledger", str(own), "claim", "active_live_test_owner", "--owner", "souls", "--reason", "r",
                    "--session-claim")
        self.claims("skyrim", "claim", "active_shared_config_owner", "--owner", "souls", "--reason", "r", "--session-claim")
        self.shared.write_text(re.sub(r'"last_activity": "[^"]*"', '"last_activity": "2026-01-01T00:00:00+00:00"',
                                      self.shared.read_text(encoding="utf-8")), encoding="utf-8")
        busy = "import sys; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\ns.LOCK_TIMEOUT = 0.3\n" \
               "s._Lock.__init__.__defaults__ = (0.3,)\nwith s._Lock(s.lock_path(s.OWN_LEDGER)):\n    print(s.touch('souls'))"
        done = self.run_in("skyrim", "-c", busy)
        self.assertIn("active_shared_config_owner", done.stdout, done.stderr)
        self.assertNotIn("2026-01-01", self.shared.read_text(encoding="utf-8"))

    def test_a_launch_hold_beside_an_older_run_counts_as_that_runs(self):
        self.own("skyrim", {"updated": None, "active_live_test_owner": "old"})
        marker = self.base / "HOLD"
        marker.write_text("", encoding="utf-8")
        self.shared.parent.mkdir(parents=True)
        Path(str(self.shared) + ".launch-holds.json").write_text(json.dumps([{"path": str(marker)}]), encoding="utf-8")
        holds = "import sys; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\n" \
                "print([h['verdict'] for h in s.launch_holds()])"
        self.assertEqual(self.run_in("skyrim", "-c", holds).stdout.strip(), "['under-claim']")
        turn = TURN.replace("files=[])", "files=[], honors_holds=True)").replace(
            "s.take_turn(sys.argv[1], games=lambda: [])", "print(s.take_turn(sys.argv[1], games=lambda: []))")
        said = self.run_in("skyrim", "-c", turn, "new").stdout
        self.assertIn("'turn': False", said)
        self.assertNotIn("needs_decision", said)

    def test_a_run_in_the_pcs_ledger_ends_beside_an_older_one_that_cannot_be_read(self):
        self.assertEqual(self.claim("skyrim", "souls")[0], 0)
        self.own("skyrim", {}).write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.claims("skyrim", "release", "active_live_test_owner", "--owner", "souls"),
                         (0, {"slot": "active_live_test_owner", "released": True}))

    def test_a_second_run_under_the_same_name_does_not_queue_beside_the_first(self):
        """Both slots are already that owner's, so it would get a turn at once and could start a second game."""
        twice = "import sys, os, subprocess; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\n" \
                "s.enqueue('souls', 'test', os.getpid(), 'private', files=[])\ns.take_turn('souls', games=lambda: [])\n" \
                "child = subprocess.run([sys.executable, '-B', '-c', \"import sys, os; sys.path.insert(0, 'tools')\\n" \
                "from modding_harness import shared_claims as s\\ns.enqueue('souls', 'test', os.getpid(), 'private', files=[])\"], " \
                "capture_output=True, text=True)\nprint(child.returncode, child.stderr)"
        done = self.run_in("skyrim", "-c", twice)
        self.assertIn("still runs in process", done.stdout, done.stderr)

    def test_a_second_run_gets_no_turn_beside_one_that_took_over_the_first_turn_meanwhile(self):
        """A run kept with --hold: its process is gone, so another may queue. Then the reconfirmed run takes the turn over."""
        steps = "import sys, os; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\n" \
                "gone = lambda pid, start: False\nhere = lambda pid, start: True\nme, parent = os.getpid(), os.getppid()\n" \
                "s.enqueue('souls', 'test', parent, 'private', files=[])\ns.take_turn('souls', games=lambda: [])\n" \
                "s.enqueue('souls', 'test', me, 'private', files=[], alive=lambda pid, start: pid == me)\n" \
                "book = s.Ledger(s.machine_ledger())\n" \
                "if sys.argv[1] == 'child':\n" \
                "    for slot in s.SLOTS: book.details(slot).update(pid=99999999, child_run={'pid': parent, 'pid_start': 'x'})\n" \
                "    book.save(s.now_utc())\n" \
                "print(s.take_turn('souls', games=lambda: [], alive=lambda pid, start: pid in (me, parent)))"
        for run in ("rebound", "child"):
            done = self.run_in("skyrim", "-c", steps, run)
            self.assertIn("still runs in process", done.stderr, (run, done.stdout))
            self.shared.unlink()

    def test_a_turn_after_the_owners_own_play_session_is_not_marked_as_that_play_session(self):
        """The mark says: ended as soon as that game has exited. Another session could release the new run while it prepares."""
        steps = "import sys, os; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\nme = os.getpid()\n" \
                "book = s.Ledger(s.machine_ledger())\n" \
                "for slot in s.SLOTS:\n    book.value[slot] = 'souls'\n    book.table(s.DETAILS)[s.key(slot)] = {'owner': 'souls', " \
                "'kind': 'play', 'pid': 99999999, 'pid_start': 'x', 'reason': 'play session: queued launch: r', " \
                "'claimed_at': '2026-01-01T00:00:00+00:00', 'last_activity': '2026-01-01T00:00:00+00:00'}\n" \
                "book.save(s.now_utc())\ns.enqueue('souls', 'test', me, 'private', files=[])\n" \
                "print(s.take_turn('souls', games=lambda: [])['turn'], [(s.Ledger(s.machine_ledger()).details(x)['kind'], " \
                "s.Ledger(s.machine_ledger()).details(x)['pid'] == me) for x in s.SLOTS])"
        self.shared.parent.mkdir(parents=True, exist_ok=True)
        done = self.run_in("skyrim", "-c", steps)
        self.assertEqual(done.stdout.strip(), "True [('process', True), ('process', True)]", done.stderr)

    def test_a_play_session_that_cannot_be_checked_delays_the_turn_and_leaves_no_backup(self):
        """The game's process number may now belong to a system service. The next poll has to be able to take the turn."""
        listed = self.base / "test.ini"
        listed.write_text("original", encoding="utf-8")
        steps = "import sys, os; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\nme = os.getpid()\n" \
                "book = s.Ledger(s.machine_ledger())\n" \
                "for slot in s.SLOTS:\n    book.value[slot] = 'souls'\n    book.table(s.DETAILS)[s.key(slot)] = {'owner': 'souls', " \
                "'kind': 'play', 'pid': 4, 'pid_start': 'x', 'reason': 'play session: queued launch: r'}\n" \
                "book.save(s.now_utc())\ns.enqueue('souls', 'test', me, 'private', files=[sys.argv[1]])\n" \
                "def unknown(pid, start):\n    if pid == 4: raise s.Unknown('cannot be opened')\n    return True\n" \
                "try: s.take_turn('souls', games=lambda: [], alive=unknown)\nexcept s.Unknown: print('waits')\n" \
                "print(s.take_turn('souls', games=lambda: [], alive=lambda pid, start: pid != 4)['turn'])"
        self.shared.parent.mkdir(parents=True, exist_ok=True)
        done = self.run_in("skyrim", "-c", steps, str(listed))
        self.assertEqual(done.stdout.split(), ["waits", "True"], done.stderr)

    def test_the_queue_shows_what_waits_in_the_older_ledger(self):
        own = self.own("skyrim", {"updated": None})
        both = "import sys, os; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\n" \
               "s.enqueue('old', 'test', os.getpid(), 'private', files=[], path=sys.argv[1])\n" \
               "s.enqueue('new', 'test', os.getpid(), 'private', files=[])\n" \
               "print([(t['owner'], t['position'], 'ledger' in t) for t in s.queue_status()])"
        self.assertEqual(self.run_in("skyrim", "-c", both, str(own)).stdout.strip(), "[('old', 1, True), ('new', 2, False)]")

    def test_a_stale_claim_in_the_older_ledger_can_be_released(self):
        own = self.own("skyrim", {"updated": None})
        self.claims("skyrim", "--ledger", str(own), "claim", "active_live_test_owner", "--owner", "old", "--reason", "r", "--session-claim")
        text = own.read_text(encoding="utf-8")
        text = re.sub(r'"(claimed_at|last_activity)": "[^"]*"', r'"\1": "2026-01-01T00:00:00+00:00"', text)
        own.write_text(text, encoding="utf-8")
        release = "import sys; sys.path.insert(0, 'tools')\nfrom modding_harness import shared_claims as s\n" \
                  "print(s.release_stale(s.SLOTS[1], 'new', games=lambda: [])['prior_owner'])"
        done = self.run_in("skyrim", "-c", release)
        self.assertEqual(done.stdout.strip(), "old", done.stderr)
        self.assertEqual(self.claim("skyrim", "new")[0], 0)

    @unittest.skipUnless(sys.platform == "win32", "a Windows folder")
    def test_a_program_started_without_localappdata_uses_the_same_ledger(self):
        self.data = self.base / "AppData" / "Local"
        self.assertEqual(self.claim("skyrim", "souls")[0], 0)
        self.assertEqual({row["owner"] for row in self.claims("x4", "status", LOCALAPPDATA="", USERPROFILE=str(self.base))[1]
                          if row["owner"]}, {"souls"})

    def test_a_folder_that_cannot_be_made_is_named(self):
        self.data.write_text("a file", encoding="utf-8")
        code, answer = self.claim("skyrim", "souls")
        self.assertEqual(code, 3, answer)
        self.assertIn("Every toolkit on this PC shares it", answer["refused"])

    def test_an_own_ledger_that_cannot_be_read_is_heard_of(self):
        self.own("skyrim", {}).write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.claims("skyrim", "status")[0], 2)


if __name__ == "__main__":
    unittest.main()
