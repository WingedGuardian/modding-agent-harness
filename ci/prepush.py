"""Maintainer pre-push checks shared by the toolkit checkouts."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit


REQUIRED = {"CI required", "Full qualification / Full qualification required"}
TAG = re.compile(r"refs/tags/(v[0-9]+\.[0-9]+\.[0-9]+)")
SHA = re.compile(r"[0-9a-f]{40}")
ZERO = "0" * 40
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def capture(*argv):
    return subprocess.run(
        argv, check=True, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=20, creationflags=QUIET,
    ).stdout.strip()


def github(repo, path, *options):
    return json.loads(capture("gh", "api", *options, f"repos/{repo}/{path}"))


def qualified_run(repo, branch, commit):
    if github(repo, f"branches/{branch}")["commit"]["sha"] != commit:
        return None
    path = f"actions/workflows/ci.yml/runs?branch={branch}&event=push&head_sha={commit}&per_page=10"
    runs = github(repo, path)["workflow_runs"]
    exact = [run for run in runs if run["head_sha"] == commit and
             run["head_branch"] == branch and run["event"] == "push"]
    if not exact or exact[0]["status"] != "completed" or exact[0]["conclusion"] != "success":
        return None
    run_id = exact[0]["id"]
    pages = github(repo, f"actions/runs/{run_id}/jobs?filter=latest&per_page=100", "--paginate", "--slurp")
    jobs = [job for page in pages for job in page["jobs"]]
    if (not jobs or any(page["total_count"] != len(jobs) for page in pages)
            or len({job["id"] for job in jobs}) != len(jobs)
            or not REQUIRED.issubset(job["name"] for job in jobs)
            or any(job["status"] != "completed" or job["conclusion"] != "success" for job in jobs)):
        return None
    return run_id, len(jobs)


def verify(repo, branch, remote_url, updates):
    remote = urlsplit(remote_url)
    if (remote.scheme != "https" or remote.netloc.casefold() != "github.com"
            or remote.path.casefold() not in {f"/{repo.lower()}", f"/{repo.lower()}.git"}
            or remote.query or remote.fragment):
        return None
    rows = [line.split() for line in updates.splitlines() if line.strip()]
    if len(rows) != 1 or len(rows[0]) != 4:
        return None
    source, sha, destination, remote_sha = rows[0]
    tag = TAG.fullmatch(destination)
    if not tag or source != destination or not SHA.fullmatch(sha) or sha == ZERO or remote_sha != ZERO:
        return None
    version = tag.group(1)
    commit = capture("git", "rev-parse", "--verify", f"{sha}^{{commit}}")
    notes = capture("git", "show", f"{commit}:CHANGELOG.md")
    if not re.search(r"^## " + re.escape(version) + r"(?:\s|$)", notes, re.MULTILINE):
        return None
    qualification = qualified_run(repo, branch, commit)
    return (version, commit, *qualification) if qualification else None


def run_gate(gate, args, budget):
    """Run the focused gate and keep the machine-wide reserve managed by the local budget tool."""
    command = [sys.executable, "-B", gate, *args]
    budget_tool = Path.home() / ".claude" / "tools" / "resource-budget" / "rb.py"
    if budget_tool.is_file():
        command = [sys.executable, "-B", str(budget_tool), "run", "--name", "prepush-gate",
                   "--cpu", "36", "--ram", str(budget), "--wait-until-fits", "60", "--", *command]
    return subprocess.run(command, creationflags=QUIET).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    verify_args = modes.add_parser("qualify")
    verify_args.add_argument("repo")
    verify_args.add_argument("remote_url")
    verify_args.add_argument("--branch", default="master")
    run_args = modes.add_parser("run")
    run_args.add_argument("--ram", type=float, default=2)
    run_args.add_argument("gate")
    run_args.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.mode == "run":
        return run_gate(args.gate, args.args, args.ram)
    try:
        result = verify(args.repo, args.branch, args.remote_url, sys.stdin.read())
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print(f"pre-push: qualification unavailable ({type(error).__name__}); using the local gate", file=sys.stderr)
        return 1
    if result is None:
        return 1
    tag, commit, run, count = result
    print(f"pre-push: {tag} uses {count} passing CI jobs for {commit[:12]} (GitHub run {run}).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
