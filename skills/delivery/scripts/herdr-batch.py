#!/usr/bin/env python3
"""Checkpoint an ordered Herdr batch and verify its review and closeout evidence."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


RUNNER = Path(__file__).resolve().with_name("herdr-run.py")
HANDOVER = RUNNER.with_name("herdr-handover.py")
SLUG = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
ISSUE_ID = re.compile(r"(?:[A-Z][A-Z0-9]*-[0-9]+|[1-9][0-9]*)")
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
REVIEWER = {"claude": "codex", "codex": "claude"}
PR_FIELDS = "state,headRefOid,headRefName,baseRefName,mergeCommit,url,isCrossRepository"


class BatchError(Exception):
    pass


def run(*command, cwd=None, timeout=30):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        detail = result.stderr.strip() or f"exit {result.returncode}"
        raise BatchError(f"{Path(command[0]).name} failed: {detail}")
    return result.stdout


def git(worktree, *arguments):
    return run("git", *arguments, cwd=worktree).rstrip("\n")


def common_git_dir(worktree):
    return str((worktree / git(worktree, "rev-parse", "--git-common-dir")).resolve())


def verify_origin(worktree, repository):
    target = git(worktree, "remote", "get-url", "--push", "--all", "origin").removesuffix(".git")
    if target not in {
        f"https://github.com/{repository}",
        f"git@github.com:{repository}",
        f"ssh://git@github.com/{repository}",
    }:
        raise BatchError(f"Origin's push destination differs from {repository}.")


def write_state(path, state):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def init(args, path):
    if path.exists():
        raise BatchError(f"Batch already exists at {path}. Resume with status.")
    if not SLUG.fullmatch(args.repo):
        raise BatchError("Expected a GitHub OWNER/REPO.")
    if any(not ISSUE_ID.fullmatch(issue) for issue in args.issues):
        raise BatchError("Use a project issue key such as ENG-123 or a repository issue number such as 42.")
    if len(set(args.issues)) != len(args.issues):
        raise BatchError("Batch contains duplicate issues.")
    if not args.completed_status.strip():
        raise BatchError("Supply the project's completion status with --completed-status.")
    worktree = Path.cwd()
    git(worktree, "rev-parse", "--show-toplevel")
    git(worktree, "check-ref-format", f"refs/heads/{args.base}")
    verify_origin(worktree, args.repo)
    state = {
        "version": 1,
        "repository": args.repo,
        "git_common_dir": common_git_dir(worktree),
        "builder": args.builder,
        "base": args.base,
        "merge_authority": args.merge_authority,
        "completed_status": args.completed_status,
        "queue": args.issues,
        "completed": [],
        "claim": None,
        "review": None,
    }
    write_state(path, state)
    return current(state)


def read_state(path):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BatchError(f"No batch at {path}. Run init first.") from exc
    if not isinstance(state, dict) or state.get("version") != 1:
        raise BatchError(f"Unsupported batch state at {path}.")
    completed = [entry["issue"] for entry in state["completed"]]
    if completed != state["queue"][:len(completed)]:
        raise BatchError("Completed issues disagree with the batch queue. Reconcile the checkpoint.")
    state.setdefault("claim", None)
    return state


def current(state):
    queue = state["queue"]
    index = len(state["completed"])
    return {
        "issue": queue[index] if index < len(queue) else None,
        "position": index + 1 if index < len(queue) else None,
        "count": len(queue),
        "claim": state["claim"],
        "review": state["review"],
    }


def require_current(state, issue):
    active = current(state)["issue"]
    if active != issue:
        expected = active or "none; batch is complete"
        raise BatchError(f"{issue} is out of order. Current issue: {expected}.")


def require_merge_authority(state):
    if state["merge_authority"] != "reviewed":
        raise BatchError("This batch has no merge authority.")


def verified_claim(state, issue, worktree):
    if Path(git(worktree, "rev-parse", "--show-toplevel")).resolve() != worktree:
        raise BatchError("Use the exact issue worktree root.")
    if common_git_dir(worktree) != state["git_common_dir"]:
        raise BatchError("Worktree belongs to a different local repository.")
    if str(Path(git(worktree, "rev-parse", "--absolute-git-dir")).resolve()) == state["git_common_dir"]:
        raise BatchError("Use the issue's linked worktree.")
    verify_origin(worktree, state["repository"])
    branch = git(worktree, "symbolic-ref", "--short", "HEAD")
    if branch == state["base"]:
        raise BatchError("Check out the feature branch for this issue.")
    candidate = {"issue": issue, "worktree": str(worktree), "branch": branch}
    held = state["claim"]
    if held is not None and held != candidate:
        raise BatchError(f"{issue} is already claimed on {held['branch']} in {held['worktree']}.")
    return candidate


def claim_worktree(args, path, state):
    require_current(state, args.issue)
    candidate = verified_claim(state, args.issue, args.worktree.resolve())
    if state["claim"] is None:
        state["claim"] = candidate
        write_state(path, state)
    return current(state)


def review_gate(args, path, state):
    require_current(state, args.issue)
    if args.for_merge:
        require_merge_authority(state)
    if not re.fullmatch(fr"{re.escape(args.issue)}-review-[1-9][0-9]*", args.review_key):
        raise BatchError(f"Expected {args.issue}-review-N for the current issue's review.")
    if state["claim"] is None:
        raise BatchError("Run claim for the current issue before validating review.")
    worktree = args.worktree.resolve()
    candidate = verified_claim(state, args.issue, worktree)
    run_state = args.run_state.resolve()
    core_option = ["--hc", args.hc] if args.hc else []
    output = run(sys.executable, str(RUNNER), "--state", str(run_state), *core_option,
                 "status", args.review_key, timeout=45)
    record = json.loads(output)
    if record.get("key") != args.review_key or record.get("worktree") != str(worktree):
        raise BatchError("Review receipt belongs to a different dispatch or worktree.")
    reviewer = REVIEWER[state["builder"]]
    if record.get("agent") != reviewer:
        raise BatchError(f"The review must come from the independent {reviewer} agent.")
    result = record.get("result") or {}
    if record.get("phase") not in {"completed", "released"} or result.get("outcome") != "passed":
        raise BatchError("The independent review has no passing result.")
    if git(worktree, "status", "--porcelain", "--untracked-files=all"):
        raise BatchError("The issue worktree must be clean before validating review.")
    head = git(worktree, "rev-parse", "--verify", "HEAD^{commit}")
    if result.get("revision") != head:
        raise BatchError(f"The reviewed revision differs from current HEAD {head}.")
    if git(worktree, "symbolic-ref", "--short", "HEAD") != candidate["branch"]:
        raise BatchError("The issue branch changed during review verification. Reconcile and retry.")
    state["review"] = {
        **candidate,
        "head": head,
        "reviewer": reviewer,
        "review_key": args.review_key,
        "run_state": str(run_state),
    }
    write_state(path, state)
    return head


def close(args, path, state):
    require_current(state, args.issue)
    review = state["review"]
    if not review or review.get("issue") != args.issue:
        raise BatchError("Run review-gate for the current issue before closeout.")
    completed_status = state.get("completed_status", "Done")
    if args.issue_status != completed_status:
        raise BatchError(f"Tracker reports {args.issue_status!r}. Expected {completed_status!r} for closeout.")
    if args.pr <= 0:
        raise BatchError("Expected a positive PR number.")
    if any(row["pr"] == args.pr for row in state["completed"]):
        raise BatchError(f"PR #{args.pr} already closed an issue in this batch.")
    repository = state["repository"]
    pr = json.loads(run("gh", "pr", "view", "--repo", repository, str(args.pr), "--json", PR_FIELDS))
    expected_url = f"https://github.com/{repository}/pull/{args.pr}"
    if pr.get("url", "").lower() != expected_url.lower() or pr.get("isCrossRepository") is not False:
        raise BatchError(f"PR #{args.pr} does not match the authorized repository.")
    if pr.get("state") != "MERGED":
        raise BatchError(f"GitHub does not report PR #{args.pr} as MERGED.")
    if pr.get("headRefOid") != review["head"]:
        raise BatchError(f"PR #{args.pr} head differs from the reviewed SHA.")
    if pr.get("headRefName") != review["branch"] or pr.get("baseRefName") != state["base"]:
        raise BatchError(f"PR #{args.pr} branch or base differs from the batch checkpoint.")
    merge_sha = (pr.get("mergeCommit") or {}).get("oid", "")
    if not SHA.fullmatch(merge_sha):
        raise BatchError(f"GitHub returned no valid merge commit for PR #{args.pr}.")
    result = {
        **review,
        "pr": args.pr,
        "url": pr["url"],
        "merge_sha": merge_sha,
        "issue_status": args.issue_status,
    }
    state["completed"].append(result)
    state["claim"] = None
    state["review"] = None
    write_state(path, state)
    return {**current(state), "cleanup": clean_up(args, review)}


def clean_up(args, review):
    # The merge is already recorded, so a cleanup problem is reported and can be rerun.
    core_option = ["--hc", args.hc] if args.hc else []
    try:
        return json.loads(run(sys.executable, str(RUNNER), "--state", review["run_state"], *core_option,
                              "accept", review["issue"], "--worktree", review["worktree"], timeout=120))
    except (BatchError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"error": str(exc), "retry": f"herdr-run.py accept {review['issue']}"}


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True, help="durable batch JSON path")
    commands = parser.add_subparsers(dest="action", required=True)

    start = commands.add_parser("init", help="record the authorized queue in the target repository")
    start.add_argument("--repo", required=True)
    start.add_argument("--builder", choices=sorted(REVIEWER), required=True)
    start.add_argument("--base", required=True, help="GitHub base branch name, such as main")
    start.add_argument("--merge-authority", choices=("reviewed", "none"), required=True)
    start.add_argument("--completed-status", default="Done", help="project tracker completion state (default: Done)")
    start.add_argument("issues", nargs="+")
    commands.add_parser("status", help="show the entire checkpoint")
    commands.add_parser("current", help="show the current issue, checkout and review")

    claim = commands.add_parser("claim", help="record the current issue's linked worktree and branch")
    claim.add_argument("--issue", required=True)
    claim.add_argument("--worktree", type=Path, required=True)

    gate = commands.add_parser("review-gate", help="print the live SHA after verifying independent review")
    gate.add_argument("--issue", required=True)
    gate.add_argument("--worktree", type=Path, required=True)
    gate.add_argument("--run-state", type=Path, required=True, help="herdr-run.py state directory")
    gate.add_argument("--hc", help="Herdr Core executable used by herdr-run.py")
    gate.add_argument("--review-key", required=True)
    gate.add_argument("--for-merge", action="store_true", help="also require recorded merge authority")

    finish = commands.add_parser("close", help="verify the hosted merge and advance the queue")
    finish.add_argument("--issue", required=True)
    finish.add_argument("--pr", type=int, required=True)
    finish.add_argument("--hc", help="Herdr Core executable used by herdr-run.py")
    finish.add_argument("--issue-status", required=True, help="status read back from the project tracker")
    return parser.parse_args()


def command(args):
    path = args.state.resolve()
    if args.action == "init":
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.is_file():
        raise BatchError(f"No batch at {path}. Run init first.")
    if args.action in {"claim", "review-gate", "close"} and os.environ.get("CODEX_THREAD_ID"):
        run(sys.executable, str(HANDOVER), "check", timeout=60)
    lock_path = path.with_name(f"{path.name}.lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "init":
            return init(args, path)
        state = read_state(path)
        if args.action == "status":
            return state
        if args.action == "current":
            return current(state)
        if args.action == "claim":
            return claim_worktree(args, path, state)
        if args.action == "review-gate":
            return review_gate(args, path, state)
        return close(args, path, state)


def main():
    try:
        output = command(parse_args())
    except (BatchError, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as exc:
        print(f"Batch stopped: {exc}", file=sys.stderr)
        return 1
    print(output if isinstance(output, str) else json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
