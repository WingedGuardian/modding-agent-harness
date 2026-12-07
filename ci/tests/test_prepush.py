import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("prepush", Path(__file__).resolve().parents[1] / "prepush.py")
prepush = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepush)
REPO = "example/toolkit"
REMOTE = f"https://github.com/{REPO}.git"
REF = "refs/tags/v4.4.0"
OID, COMMIT = "a" * 40, "b" * 40
ROWS = f"{REF} {OID} {REF} {prepush.ZERO}\n"


class PrepushTests(unittest.TestCase):
    def setUp(self):
        self.head = {"commit": {"sha": COMMIT}}
        self.run = {"id": 27, "head_sha": COMMIT, "head_branch": "master", "event": "push",
                    "status": "completed", "conclusion": "success"}
        self.jobs = [{"id": index, "name": name, "status": "completed", "conclusion": "success"}
                     for index, name in enumerate(sorted(prepush.REQUIRED | {"Suite"}), 1)]
        self.pages = [{"jobs": self.jobs[:1], "total_count": 3},
                      {"jobs": self.jobs[1:], "total_count": 3}]

    def check(self, remote=REMOTE, rows=ROWS, notes="## v4.4.0"):
        with patch.object(prepush, "capture", side_effect=[COMMIT, notes]), patch.object(
            prepush, "github", side_effect=[self.head, {"workflow_runs": [self.run]}, self.pages]
        ):
            return prepush.verify(REPO, "master", remote, rows)

    def test_exact_tag_reuses_every_passing_job(self):
        self.assertEqual(self.check(), ("v4.4.0", COMMIT, 27, 3))

    def test_other_refs_and_remotes_fall_back(self):
        for rows in (ROWS + ROWS, ROWS.replace(prepush.ZERO, "c" * 40),
                     ROWS.replace(OID, prepush.ZERO), ROWS.replace(REF, "refs/heads/master")):
            with self.subTest(rows=rows):
                self.assertIsNone(self.check(rows=rows))
        self.assertIsNone(self.check(remote="https://github.com/another/toolkit.git"))
        self.assertIsNone(self.check(notes="## v4.4.00"))

    def test_missing_cancelled_failed_and_duplicate_jobs_fall_back(self):
        self.pages.pop()
        self.assertIsNone(self.check())
        self.pages.append({"jobs": self.jobs[1:], "total_count": 3})
        for conclusion in ("cancelled", "failure", "skipped"):
            self.jobs[-1]["conclusion"] = conclusion
            self.assertIsNone(self.check())
        self.jobs[-1]["conclusion"] = "success"
        self.jobs[-1]["id"] = self.jobs[0]["id"]
        self.assertIsNone(self.check())

    def test_latest_workflow_must_be_for_the_public_head(self):
        self.head["commit"]["sha"] = "c" * 40
        self.assertIsNone(self.check())
        self.head["commit"]["sha"] = COMMIT
        self.run["head_sha"] = "c" * 40
        self.assertIsNone(self.check())
        self.run["head_sha"] = COMMIT
        self.run["conclusion"] = "failure"
        self.assertIsNone(self.check())

    def test_local_runner_reserves_two_gib(self):
        with patch.object(prepush.Path, "is_file", return_value=True), patch.object(
            prepush.subprocess, "run"
        ) as run:
            prepush.run_gate("scripts/prepush-gate.py", ["--root", "."], 2)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--ram") + 1], "2")
        self.assertEqual(command[-3:], ["scripts/prepush-gate.py", "--root", "."])

