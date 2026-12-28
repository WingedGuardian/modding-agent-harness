"""Which ledger the launch queue uses: one per PC without any setup, so toolkits of different games wait for each other.
The queue itself is tested in the toolkits, against their vendored copy of this file."""
import json
import os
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
        base.update(LOCALAPPDATA=str(self.data), **env)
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

    def test_a_claim_in_the_toolkits_own_older_ledger_counts_until_it_is_released(self):
        own = self.own("skyrim", {"updated": None})
        self.assertEqual(self.claims("skyrim", "--ledger", str(own), "claim", "active_live_test_owner", "--owner", "old",
                                     "--reason", "r", "--session-claim")[0], 0)
        self.assertEqual(self.held("skyrim"), {"old"})
        self.assertEqual(self.claims("skyrim", "release", "active_live_test_owner", "--owner", "old")[0], 0)
        self.assertEqual(self.claim("skyrim", "new")[0], 0)
        self.assertEqual(self.held("x4"), {"new"})

    def test_a_dead_claim_from_long_ago_does_not_keep_a_toolkit_apart(self):
        dead = {"owner": "old", "pid": None, "last_activity": "2026-01-01T00:00:00+00:00"}
        value = {"updated": None, "active_live_test_owner": "old", "claim_details": {"slot:active_live_test_owner": dead}}
        self.own("skyrim", value)
        self.assertEqual(self.held("skyrim"), set())
        for field in ("context", "restore_pending"):                # but files it has not put back do
            with self.subTest(field):
                self.own("skyrim", dict(value, claim_details={"slot:active_live_test_owner": dict(dead, **{field: "x.json"})}))
                self.assertEqual(self.held("skyrim"), {"old"})

    def test_an_own_ledger_that_cannot_be_read_is_heard_of(self):
        self.own("skyrim", {}).write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.claims("skyrim", "status")[0], 2)


if __name__ == "__main__":
    unittest.main()
