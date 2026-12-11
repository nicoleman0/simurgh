"""Run with SIMURGH_HC=/path/to/hc python3 skills/delivery/tests/test_herdr_e2e.py."""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
import unittest

from core_fixture import IsolatedCoreTest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
REPOSITORY = "simurgh-fixture/delivery"
ORIGIN = f"https://github.com/{REPOSITORY}.git"
ISSUES = ("41", "42")
REPORT_MARKER = (
    "Record the worker result with this command, replacing OUTCOME, REVISION and REPORT:\n"
)


def git(*args):
    return subprocess.check_output(["git", *args], text=True, timeout=10).strip()


def await_file(path, seconds=12):
    until = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < until:
        time.sleep(0.05)
    if not path.exists():
        raise RuntimeError(f"Fixture did not produce {path.name}")


def worker_fixture(cli, arguments, root):
    model_flag, model = arguments[:2]
    assert model_flag == "--model" and model == f"fixture-{cli}"
    if cli == "codex":
        assert arguments[2:-1] == ["--no-daemon", "--disable", "hooks", "-c", "model_reasoning_effort=medium", "--"]
    else:
        assert arguments[2:-1] == ["--effort", "low", "--"]
    if cli == "codex":
        sys.stdout.write("\x1b]7501;state=working:app=codex\x1b\\")
        sys.stdout.flush()
    prompt = arguments[-1]
    spec = json.loads(prompt.splitlines()[0])
    assert Path.cwd() == Path(spec["worktree"])
    issue = spec["issue"]
    source = Path(f"{issue}.txt")
    if spec["role"] == "build":
        assert cli == "codex"
        if spec["pause"]:
            (root / "builder-ready").touch()
            await_file(root / "builder-continue")
        source.write_text(f"{issue} delivered\n", encoding="utf-8")
        git("add", source)
        git("commit", "-m", f"Deliver {issue}")
    else:
        assert cli == "claude"
        assert git("rev-parse", "HEAD") == spec["revision"]
    assert source.read_text(encoding="utf-8") == f"{issue} delivered\n"
    revision = git("rev-parse", "HEAD")
    finish = shlex.split(prompt.split(REPORT_MARKER, 1)[1].splitlines()[0])
    report = root / f"{finish[finish.index('finish') + 1]}.fixture-report.md"
    report.write_text(f"{cli} checked {issue} at {revision}\n", encoding="utf-8")
    values = {"OUTCOME": "passed", "REVISION": revision, "REPORT": str(report)}
    subprocess.run([values.get(arg, arg) for arg in finish], check=True, timeout=12)


def github_fixture(arguments, root):
    if arguments[:1] == ["api"]:
        assert arguments[1:] == [
            f"repos/{REPOSITORY}", "--jq", 'select(.permissions.push == true) | .default_branch',
        ]
        print("main")
        return
    command = arguments[1]
    database = root / "github.json"
    prs = json.loads(database.read_text(encoding="utf-8"))
    remote = root / "remote.git"

    def remote_git(*args):
        return git(f"--git-dir={remote}", *args)

    assert arguments[:1] == ["pr"]
    if command in {"create", "view", "merge"}:
        assert arguments[2:4] == ["--repo", REPOSITORY]
    if command == "create":
        assert arguments[4::2] == ["--head", "--base", "--title"]
        branch, base, issue = arguments[5::2]
        head = remote_git("rev-parse", f"refs/heads/{branch}")
        number = str(len(prs) + 1)
        pr = {
            "url": f"https://github.com/{REPOSITORY}/pull/{number}",
            "state": "OPEN", "headRefOid": head, "headRefName": branch, "baseRefName": base,
            "mergeCommit": None, "isCrossRepository": False, "issue": issue, "checkedHead": None,
        }
        prs[number] = pr
        print(number)
    elif command == "view":
        number, option, fields = arguments[4:]
        assert option == "--json"
        print(json.dumps({field: prs[number][field] for field in fields.split(",")}))
        return
    elif command == "checks":
        number, *flags = arguments[2:]
        assert flags == ["--required", "--watch"]
        pr = prs[number]
        head = remote_git("rev-parse", f"refs/heads/{pr['headRefName']}")
        assert remote_git("show", f"{head}:{pr['issue']}.txt") == f"{pr['issue']} delivered"
        pr["headRefOid"] = head
        pr["checkedHead"] = head
        print("fixture-check\tpass")
    else:
        assert command == "merge"
        number, method, match, reviewed = arguments[4:]
        assert (method, match) == ("--merge", "--match-head-commit")
        pr = prs[number]
        live = remote_git("rev-parse", f"refs/heads/{pr['headRefName']}")
        assert pr["state"] == "OPEN" and live == reviewed
        if live != pr["checkedHead"]:
            raise SystemExit("Required check has not passed for the current PR head")
        base_ref = f"refs/heads/{pr['baseRefName']}"
        base = remote_git("rev-parse", base_ref)
        remote_git("merge-base", "--is-ancestor", base, live)
        merged = remote_git("commit-tree", f"{live}^{{tree}}", "-p", base, "-p", live, "-m", f"Merge #{number}")
        remote_git("update-ref", base_ref, merged, base)
        pr.update(state="MERGED", mergeCommit={"oid": merged})
    database.write_text(json.dumps(prs), encoding="utf-8")


def issue_fixture(arguments, root):
    database = root / "tracker.json"
    issues = json.loads(database.read_text(encoding="utf-8"))
    command, issue, *values = arguments
    if command == "set":
        status, = values
        assert (issues[issue], status) == ("OPEN", "CLOSED")
        issues[issue] = status
        database.write_text(json.dumps(issues), encoding="utf-8")
    else:
        assert command == "get" and not values
        print(issues[issue])


def git_fixture(arguments, root):
    remote = str(root / "remote.git")
    if arguments[:2] == ["push", "origin"]:
        arguments[1] = remote
    elif arguments[:3] == ["push", "--dry-run", "origin"]:
        arguments[2] = remote
    elif arguments[:3] == ["ls-remote", "--exit-code", ORIGIN]:
        arguments[2] = remote
    real_git = os.environ["SIMURGH_FIXTURE_GIT"]
    os.execv(real_git, [real_git, *arguments])


class HerdrDeliveryTest(IsolatedCoreTest):
    def setUp(self):
        super().setUp()
        for command in ("claude", "codex", "gh", "git", "fixture-tracker"):
            prefix = [sys.executable, str(Path(__file__).resolve()), "fixture", command, str(self.root)]
            executable = self.bin_path / command
            executable.write_text(f"#!/bin/sh\nexec {shlex.join(prefix)} \"$@\"\n", encoding="utf-8")
            executable.chmod(0o700)
        self.remote = self.root / "remote.git"
        self.repo = self.root / "repo"
        self.run_state = self.root / "workers"
        self.batch_state = self.root / "handoff" / "batch.json"
        (self.root / "github.json").write_text("{}", encoding="utf-8")
        (self.root / "tracker.json").write_text(json.dumps(dict.fromkeys(ISSUES, "OPEN")), encoding="utf-8")
        self.run_command("git", "init", "--bare", "--initial-branch=main", self.remote)
        self.run_command("git", "init", "--initial-branch=main", self.repo)
        self.repo_git("remote", "add", "origin", ORIGIN)
        self.repo_git("commit", "--allow-empty", "-m", "Initial revision")
        self.repo_git("push", self.remote, "main")
        self.start_core()

    def repo_git(self, *args):
        return self.run_command("git", *args, cwd=self.repo)

    def runner(self, *args):
        return json.loads(self.run_command(
            sys.executable, SCRIPTS / "herdr-run.py", "--state", self.run_state, "--hc", self.core, *args,
        ))

    def batch(self, *args, reject=None):
        return self.run_command(
            sys.executable, SCRIPTS / "herdr-batch.py", "--state", self.batch_state, *args,
            cwd=self.repo, reject=reject,
        )

    def dispatch(self, key, issue, role, worktree, *, revision=None, parent=None):
        spec = self.root / f"{key}.spec"
        spec.write_text(json.dumps({
            "issue": issue, "role": role, "worktree": str(worktree),
            "revision": revision, "pause": parent is not None,
        }), encoding="utf-8")
        cli, effort = ("codex", "medium") if role == "build" else ("claude", "low")
        return (
            "start", key, "--worktree", worktree, "--agent", cli, "--model", f"fixture-{cli}",
            "--effort", effort, "--spec-file", spec, *(("--parent", parent) if parent else ()),
        )

    def complete(self, key, dispatch, *, parent=None):
        receipt = self.runner(*dispatch)
        terminal = receipt["terminal_id"]
        self.assertTrue(terminal, receipt)
        if parent is not None:
            await_file(self.root / "builder-ready")
            self.assertEqual(receipt["parent"], parent)
            self.hc("kill", parent)
            self.assertEqual(self.runner("status", key)["terminal"]["state"], "live")
            resumed = self.runner(*dispatch)
            self.assertEqual(resumed["terminal_id"], terminal)
            self.assertEqual(resumed["attempt"], receipt["attempt"])
            terminals = self.hc("ls", "--all", "--label", f"simurgh-worker={key}")["terminals"]
            self.assertEqual(len(terminals), 1, terminals)
            (self.root / "builder-continue").touch()
        result = self.runner("wait", key, "--timeout", "12")
        if not result["result"]:
            output = self.run_command(self.core, "read", terminal)
            self.fail(f"No result for {key}: {result}\n{output}")
        self.assertEqual(result["result"]["outcome"], "passed")
        self.assertTrue(Path(result["result"]["report"]).is_file())
        return result["result"]["revision"]

    def gate(self, issue, worktree, key, *, reject=None):
        return self.batch(
            "review-gate", "--issue", issue, "--worktree", worktree, "--run-state", self.run_state,
            "--hc", self.core, "--review-key", key, "--for-merge", reject=reject,
        )

    def pr(self, number, fields):
        return json.loads(self.run_command("gh", "pr", "view", "--repo", REPOSITORY, number, "--json", fields))

    def test_two_issues_merge_in_order_and_resume_after_parent_ends(self):
        delivery = SCRIPTS / "github-delivery.sh"
        self.run_command(delivery, "preflight", REPOSITORY, cwd=self.repo)
        self.batch(
            "init", "--repo", REPOSITORY, "--builder", "codex", "--base", "main",
            "--merge-authority", "reviewed", "--completed-status", "CLOSED", *ISSUES,
        )
        merges = []
        for index, issue in enumerate(ISSUES, start=1):
            with self.subTest(issue=issue):
                current = json.loads(self.batch("current"))
                self.assertEqual((current["position"], current["issue"]), (index, issue))
                self.assertIsNone(current["claim"])
                branch = f"delivery/{issue.lower()}"
                worktree = self.root / issue
                self.repo_git("fetch", self.remote, "main")
                self.repo_git("worktree", "add", "-b", branch, worktree, "FETCH_HEAD")
                claim = json.loads(self.batch("claim", "--issue", issue, "--worktree", worktree))
                self.assertEqual(claim["claim"], {"issue": issue, "branch": branch, "worktree": str(worktree)})
                build_key, review_key = f"{issue}-build-1", f"{issue}-review-1"
                workers = [build_key, review_key]
                parent = None
                if index == 1:
                    parent = self.hc(
                        "run", "--bg", "--no-parent", "--name", "fixture-parent",
                        "--", sys.executable, "-c", "import time; time.sleep(35)",
                    )["address"]
                    self.gate(ISSUES[1], worktree, f"{ISSUES[1]}-review-1", reject="out of order")
                built = self.complete(
                    build_key, self.dispatch(build_key, issue, "build", worktree, parent=parent), parent=parent,
                )
                self.assertEqual(json.loads(self.batch("current")), claim)
                self.assertIsNone(claim["review"])
                reviewed = self.complete(
                    review_key, self.dispatch(review_key, issue, "review", worktree, revision=built),
                )
                self.assertEqual(self.gate(issue, worktree, review_key), reviewed)
                self.run_command(delivery, "push", REPOSITORY, branch, reviewed, cwd=worktree)
                number = self.run_command(
                    "gh", "pr", "create", "--repo", REPOSITORY, "--head", branch, "--base", "main", "--title", issue,
                )
                close = ("close", "--issue", issue, "--pr", number, "--hc", self.core, "--issue-status")
                self.batch(*close, "CLOSED", reject="MERGED")
                checks = self.run_command("gh", "pr", "checks", number, "--required", "--watch")
                self.assertIn("fixture-check\tpass", checks)
                if index == 1:
                    self.run_command("git", "commit", "--allow-empty", "-m", "Amend after review", cwd=worktree)
                    changed = self.run_command("git", "rev-parse", "HEAD", cwd=worktree)
                    self.assertNotEqual(changed, reviewed)
                    self.gate(issue, worktree, review_key, reject="differs from current HEAD")
                    self.assertEqual(self.pr(number, "state")["state"], "OPEN")
                    self.assertEqual(self.run_command("fixture-tracker", "get", issue), "OPEN")
                    self.assertEqual(json.loads(self.batch("current"))["issue"], issue)
                    review_key = f"{issue}-review-2"
                    workers.append(review_key)
                    reviewed = self.complete(
                        review_key, self.dispatch(review_key, issue, "review", worktree, revision=changed),
                    )
                    self.assertEqual(self.gate(issue, worktree, review_key), reviewed)
                    self.run_command(delivery, "push", REPOSITORY, branch, reviewed, cwd=worktree)
                pinned = self.gate(issue, worktree, review_key)
                merge = (
                    "gh", "pr", "merge", "--repo", REPOSITORY, number, "--merge", "--match-head-commit", pinned,
                )
                if index == 1:
                    self.run_command(*merge, reject="Required check has not passed for the current PR head")
                    self.assertIn("fixture-check\tpass", self.run_command("gh", "pr", "checks", number, "--required", "--watch"))
                self.run_command(*merge)
                hosted = self.pr(number, "state,headRefOid,mergeCommit")
                self.assertEqual((hosted["state"], hosted["headRefOid"]), ("MERGED", pinned))
                merges.append(hosted["mergeCommit"]["oid"])
                observed = self.run_command("fixture-tracker", "get", issue)
                self.batch(*close, observed, reject="Expected 'CLOSED' for closeout")
                self.run_command("fixture-tracker", "set", issue, "CLOSED")
                observed = self.run_command("fixture-tracker", "get", issue)
                self.assertEqual(observed, "CLOSED")
                closed = json.loads(self.batch(*close, observed))
                self.assertEqual(closed["cleanup"]["workers"], dict.fromkeys(workers, "released"))
                self.assertIsNone(json.loads(self.batch("current"))["claim"])
                for key in workers:
                    self.assertEqual(self.runner("release", key)["phase"], "released")
                self.repo_git("worktree", "remove", worktree)
        checkpoint = json.loads(self.batch("status"))
        self.assertIsNone(json.loads(self.batch("current"))["issue"])
        self.assertEqual([row["issue"] for row in checkpoint["completed"]], list(ISSUES))
        self.assertEqual([row["merge_sha"] for row in checkpoint["completed"]], merges)
        self.assertEqual([row["issue_status"] for row in checkpoint["completed"]], ["CLOSED", "CLOSED"])
        self.assertEqual(self.run_command("git", f"--git-dir={self.remote}", "rev-parse", "main"), merges[-1])
        self.run_command("git", f"--git-dir={self.remote}", "merge-base", "--is-ancestor", *merges)
        self.assertEqual(self.hc("ls", "--all", "--label", f"simurgh-worker={ISSUES[0]}-build-1")["terminals"], [])


if __name__ == "__main__":
    if sys.argv[1:2] == ["fixture"]:
        command, root, *arguments = sys.argv[2:]
        if command in {"claude", "codex"}:
            worker_fixture(command, arguments, Path(root))
        elif command == "gh":
            github_fixture(arguments, Path(root))
        elif command == "git":
            git_fixture(arguments, Path(root))
        else:
            assert command == "fixture-tracker"
            issue_fixture(arguments, Path(root))
    else:
        unittest.main()
