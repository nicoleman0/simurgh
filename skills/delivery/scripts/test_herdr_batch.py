import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("herdr-batch.py")
REPOSITORY = "example/project"
MERGE_SHA = "a" * 40


class HerdrBatchTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repository = self.root / "repo"
        self.repository.mkdir()
        self.worktree = self.root / "eng-8"
        self.git(self.repository, "init", "-q", "--initial-branch=main")
        self.git(self.repository, "remote", "add", "origin", f"https://github.com/{REPOSITORY}.git")
        self.commit(self.repository, "initial")
        self.git(self.repository, "worktree", "add", "-q", "-b", "codex/eng-8", str(self.worktree))
        self.head = self.commit(self.worktree, "change")
        self.state = self.root / "checkpoints" / "batch.json"

        self.script = self.root / SCRIPT.name
        shutil.copyfile(SCRIPT, self.script)
        self.run_state = self.root / "workers"
        self.run_state.mkdir()
        (self.root / "herdr-run.py").write_text(
            "from pathlib import Path\n"
            "import sys\n"
            "_, flag, state, action, key, *rest = sys.argv\n"
            "assert flag == '--state' and action in ('status', 'accept')\n"
            "if action == 'accept':\n"
            "    sys.exit('fixture cleanup failed')\n"
            "print((Path(state) / (key + '.json')).read_text())\n"
        )
        self.pr_file = self.root / "pr.json"
        fake_gh = self.root / "gh"
        fake_gh.write_text(
            f"#!{sys.executable}\n"
            "from pathlib import Path\n"
            "import os, sys\n"
            "args = sys.argv[1:]\n"
            f"assert args[:4] == ['pr', 'view', '--repo', {REPOSITORY!r}], args\n"
            "assert args[5] == '--json'\n"
            "print(Path(os.environ['HERDR_BATCH_TEST_PR']).read_text())\n"
        )
        fake_gh.chmod(0o700)
        self.env = {
            **os.environ,
            "PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}",
            "HERDR_BATCH_TEST_PR": str(self.pr_file),
            "CODEX_THREAD_ID": "",
        }

    def git(self, worktree, *arguments):
        return subprocess.run(
            ["git", "-c", "user.name=Batch Test", "-c", "user.email=test@example.org", *arguments],
            cwd=worktree, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def commit(self, worktree, message):
        (worktree / "file.txt").write_text(message + "\n")
        self.git(worktree, "add", "file.txt")
        self.git(worktree, "commit", "-qm", message)
        return self.git(worktree, "rev-parse", "HEAD")

    def invoke(self, *arguments, error=None):
        result = subprocess.run(
            [sys.executable, self.script, "--state", self.state, *arguments],
            cwd=self.repository, env=self.env, capture_output=True, text=True,
        )
        if error is not None:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def init(self, authority="reviewed", *issues):
        return json.loads(self.invoke(
            "init", "--repo", REPOSITORY, "--builder", "codex", "--base", "main",
            "--merge-authority", authority, *(issues or ("ENG-8", "ENG-3")),
        ))

    def receipt(self, outcome="passed", agent="claude", phase="completed", worktree=None):
        key = "ENG-8-review-1"
        (self.run_state / f"{key}.json").write_text(json.dumps({
            "key": key,
            "worktree": str(worktree or self.worktree),
            "agent": agent,
            "phase": phase,
            "result": {"outcome": outcome, "revision": self.head},
        }))

    def gate(self, issue="ENG-8", key="ENG-8-review-1", for_merge=False, error=None):
        return self.invoke(
            "review-gate", "--issue", issue, "--worktree", self.worktree, "--run-state", self.run_state,
            "--review-key", key, *(["--for-merge"] if for_merge else []), error=error,
        )

    def hosted_pr(self, **changes):
        self.pr_file.write_text(json.dumps({
            "state": "MERGED",
            "headRefOid": self.head,
            "headRefName": "codex/eng-8",
            "baseRefName": "main",
            "mergeCommit": {"oid": MERGE_SHA},
            "url": f"https://github.com/{REPOSITORY}/pull/17",
            "isCrossRepository": False,
            **changes,
        }))

    def close(self, issue="ENG-8", status="Done", error=None):
        return self.invoke("close", "--issue", issue, "--pr", "17", "--issue-status", status, error=error)

    def claim(self, worktree=None, issue="ENG-8", error=None):
        return self.invoke("claim", "--issue", issue, "--worktree", worktree or self.worktree, error=error)

    def current(self):
        return json.loads(self.invoke("current"))

    def test_review_and_merged_closeout_resume_in_queue_order(self):
        self.assertEqual(self.init(), {"issue": "ENG-8", "position": 1, "count": 2, "claim": None, "review": None})
        self.receipt(phase="released")
        self.gate(error="Run claim for the current issue")
        self.claim()
        self.assertEqual(self.gate(), self.head)
        self.assertEqual(self.gate(for_merge=True), self.head)
        self.assertEqual(self.current()["review"]["head"], self.head)
        self.assertEqual(self.current()["claim"], {
            "issue": "ENG-8", "worktree": str(self.worktree), "branch": "codex/eng-8",
        })
        self.hosted_pr()
        next_issue = json.loads(self.close())
        # A cleanup problem is reported without undoing the recorded merge.
        self.assertIn("fixture cleanup failed", next_issue.pop("cleanup")["error"])
        self.assertEqual(next_issue, self.current())
        self.assertEqual(next_issue, {"issue": "ENG-3", "position": 2, "count": 2, "claim": None, "review": None})
        self.close(error="Current issue: ENG-3")
        completed, = json.loads(self.invoke("status"))["completed"]
        self.assertEqual(completed["issue"], "ENG-8")
        self.assertEqual(completed["branch"], "codex/eng-8")
        self.assertEqual(completed["head"], self.head)
        self.assertEqual(completed["pr"], 17)
        self.assertEqual(completed["merge_sha"], MERGE_SHA)
        self.assertEqual(completed["issue_status"], "Done")

    def test_existing_checkpoint_uses_original_completion_status(self):
        self.init()
        state = json.loads(self.state.read_text())
        del state["completed_status"]
        self.state.write_text(json.dumps(state))
        self.claim()
        self.receipt()
        self.gate()
        self.hosted_pr()
        self.close(status="Closed", error="Expected 'Done' for closeout")
        self.assertEqual(json.loads(self.close())["issue"], "ENG-3")

    def test_claim_pins_worktree_and_branch_before_dispatch(self):
        self.init()
        self.claim(issue="ENG-3", error="Current issue: ENG-8")
        self.claim(worktree=self.repository, error="Use the issue's linked worktree")
        self.assertIsNone(self.current()["claim"])
        expected = self.claim()
        alias = self.root / "worktree-alias"
        alias.symlink_to(self.worktree, target_is_directory=True)
        self.assertEqual(self.claim(alias), expected)
        self.assertEqual(json.loads(expected), self.current())
        self.assertEqual(self.current()["claim"], {
            "issue": "ENG-8", "worktree": str(self.worktree), "branch": "codex/eng-8",
        })
        other = self.root / "other-worktree"
        self.git(self.repository, "worktree", "add", "-q", "-b", "other-branch", str(other))
        self.claim(other, error="already claimed on codex/eng-8")

        self.receipt()
        self.git(self.worktree, "branch", "-m", "different-branch")
        self.gate(error="already claimed on codex/eng-8")
        self.assertIsNone(self.current()["review"])
        self.git(self.worktree, "branch", "-m", "codex/eng-8")
        self.assertEqual(self.gate(), self.head)

    def test_stale_review_does_not_pin_changed_head(self):
        self.init()
        self.claim()
        self.receipt()
        self.commit(self.worktree, "follow-up")
        self.gate(error="reviewed revision differs from current HEAD")
        self.assertIsNone(self.current()["review"])

    def test_review_must_pass_and_come_from_the_other_provider(self):
        self.init()
        self.claim()
        self.receipt(agent="codex")
        self.gate(error="independent claude agent")
        for outcome in ("blocked", "findings"):
            with self.subTest(outcome=outcome):
                self.receipt(outcome=outcome)
                self.gate(error="no passing result")
        self.receipt(phase="active")
        self.gate(error="no passing result")
        self.assertIsNone(self.current()["review"])

    def test_review_evidence_must_match_issue_and_worktree(self):
        self.init()
        self.claim()
        self.gate(key="ENG-3-review-1", error="Expected ENG-8-review-N")
        self.gate(key="ENG-8-build-1", error="Expected ENG-8-review-N")
        self.receipt(worktree=self.repository)
        self.gate(error="different dispatch or worktree")

    def test_close_requires_review_hosted_evidence_and_done_attestation(self):
        self.init()
        self.claim()
        self.hosted_pr()
        self.close(error="Run review-gate")
        self.receipt()
        self.gate()
        self.close(status="In Review", error="Expected 'Done' for closeout")
        for changes, error in (
            ({"state": "OPEN"}, "does not report PR #17 as MERGED"),
            ({"headRefOid": MERGE_SHA}, "head differs from the reviewed SHA"),
            ({"headRefName": "other"}, "branch or base differs"),
            ({"baseRefName": "staging"}, "branch or base differs"),
            ({"isCrossRepository": True}, "does not match the authorized repository"),
            ({"mergeCommit": None}, "no valid merge commit"),
        ):
            with self.subTest(changes=changes):
                self.hosted_pr(**changes)
                self.close(error=error)
                self.assertEqual(self.current()["issue"], "ENG-8")
        self.assertEqual(json.loads(self.invoke("status"))["completed"], [])

    def test_no_authority_holds_merge_gate_and_allows_external_merge_closeout(self):
        self.init("none")
        self.claim()
        self.receipt()
        self.assertEqual(self.gate(), self.head)
        self.gate(for_merge=True, error="no merge authority")
        self.hosted_pr(state="OPEN")
        self.close(error="does not report PR #17 as MERGED")
        self.assertEqual(self.current()["issue"], "ENG-8")
        self.hosted_pr()
        self.assertEqual(json.loads(self.close())["issue"], "ENG-3")

    def test_out_of_order_commands_and_reinit_cannot_advance(self):
        self.init()
        self.gate(issue="ENG-3", error="Current issue: ENG-8")
        self.close(issue="ENG-3", error="Current issue: ENG-8")
        self.invoke(
            "init", "--repo", REPOSITORY, "--builder", "claude", "--base", "main",
            "--merge-authority", "none", "ENG-3", error="Batch already exists",
        )
        self.assertEqual(self.current()["issue"], "ENG-8")


if __name__ == "__main__":
    unittest.main()
