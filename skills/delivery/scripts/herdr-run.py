#!/usr/bin/env python3
"""Track one durable delivery attempt per Herdr Core worker."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time


HANDOVER = Path(__file__).resolve().with_name("herdr-handover.py")
ISSUE_KEY = re.compile(r"([A-Z][A-Z0-9]*-[0-9]+|[1-9][0-9]*)-([A-Za-z][A-Za-z-]*?)(?:-[0-9]+)?")
ROLE_NAMES = {"build": "builder", "review": "reviewer", "screen": "reviewer", "fix": "fixer"}
STARTUP_SECONDS = 40


class RunError(Exception):
    pass


class CoreError(RunError):
    def __init__(self, action, kind, message):
        super().__init__(f"hc {action}: {message}")
        self.kind = kind


def hc(binary, *args, timeout=30, caller=None):
    env = {**os.environ, "HC_TERMINAL_ID": caller} if caller else None
    try:
        call = subprocess.run([binary, args[0], "--json", *args[1:]], capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        raise CoreError(args[0], "timeout", "command timed out; check the same attempt before retrying") from exc
    if call.returncode:
        # Core can return a structured wait timeout on stdout.
        if args[0] != "wait" or not call.stdout.strip():
            try:
                error = json.loads(call.stderr)["error"]
                message = " ".join(filter(None, (error["message"], error.get("hint"))))
            except (ValueError, KeyError, TypeError):
                raise CoreError(args[0], "unknown", f"exited {call.returncode}; inspect the Core terminal") from None
            raise CoreError(args[0], error["kind"], message)
    try:
        response = json.loads(call.stdout)
    except ValueError as exc:
        raise CoreError(args[0], "unknown", "no valid JSON receipt; check the same attempt") from exc
    if not isinstance(response, dict):
        raise CoreError(args[0], "unknown", "unexpected JSON receipt; check the same attempt")
    return response


def terminal(binary, target):
    try:
        response = hc(binary, "get", target)
    except CoreError as exc:
        if exc.kind != "not_found":
            raise
        return None
    return response.get("terminal", response)


def executable(command):
    path = shutil.which(command)
    if path is None:
        raise RunError(f"Cannot execute {command}; check PATH or supply the absolute Core path with --hc")
    return os.path.abspath(path)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def atomic_write(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def git(worktree, *args):
    call = subprocess.run(["git", "-C", str(worktree), *args], capture_output=True, text=True, timeout=10)
    return call.stdout.strip() if call.returncode == 0 else None


def handover(binary, *args):
    command = [sys.executable, str(HANDOVER), "--hc", binary, *map(str, args)]
    call = subprocess.run(command, capture_output=True, text=True, timeout=60)
    if call.returncode:
        raise RunError(call.stderr.strip() or f"herdr-handover.py {args[0]} exited {call.returncode}")
    return json.loads(call.stdout)


def ownership(key):
    """Read the issue and role from a key such as ENG-123-build-1."""
    match = ISSUE_KEY.fullmatch(key)
    if match is None:
        return None, None
    role = match[2].lower()
    return match[1], ROLE_NAMES.get(role, role)


def visible_names(worktree, key, attempt):
    issue, role = ownership(key)
    if issue:
        label = f"{issue}-{role}"
    else:
        common = git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir")
        # A linked worktree's folder is named for its task, so use the main checkout's.
        repo = Path(common).parent.name if common and Path(common).name == ".git" else worktree.name
        label = key if key.lower().startswith(repo.lower()) else f"{repo}-{key}"
    label = re.sub(r"[^a-z0-9-]+", "-", label.lower()).strip("-")
    suffixes = ["", *(f"-{number}" for number in range(2, 10)), f"-{attempt[:8]}"]
    return [label[:32 - len(suffix)].rstrip("-") + suffix for suffix in suffixes]


def read_text(path, description):
    if not path.is_file():
        raise RunError(f"{description} is missing or is not a file: {path}")
    with path.open(encoding="utf-8", newline="") as source:
        content = source.read()
    if not content.strip():
        raise RunError(f"{description} is empty: {path}")
    return content


class WorkerRun:
    def __init__(self, state_dir, key, binary):
        self.supplied_dir = state_dir
        self.state_dir = state_dir.resolve()
        self.key = key
        self.binary = binary
        self.path = self.state_dir / f"{key}.json"

    @contextmanager
    def locked(self):
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.state_dir / f"{self.key}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def read(self):
        try:
            record = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise RunError(f"No worker record for {self.key}; start that key first") from exc
        if not isinstance(record, dict) or record.get("key") != self.key:
            raise RunError(f"Worker key does not match its state file: {self.path}")
        return record

    def save(self, record):
        atomic_write(self.path, (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8"))

    def verify_terminal(self, record, observed):
        labels = observed.get("labels") or {}
        if (observed.get("name") != record["name"]
                or observed.get("cwd") != record["worktree"]
                or labels.get("simurgh-attempt") != record["attempt"]
                or labels.get("simurgh-worker") != self.key
                or not observed.get("address")):
            raise RunError(f"Terminal identity does not match worker {self.key}; inspect hc ls --all")
        if record["terminal_id"] is not None and observed["address"] != record["terminal_id"]:
            raise RunError(f"Core returned the wrong terminal ID for {self.key}; inspect hc ls --all")

    def observe(self, record):
        if record["phase"] == "released":
            return None
        if record["terminal_id"] is not None:
            observed = terminal(self.binary, record["terminal_id"])
            if observed is not None:
                self.verify_terminal(record, observed)
            return observed

        listed = hc(self.binary, "ls", "--all", "--label", f"simurgh-attempt={record['attempt']}")
        matches = listed.get("terminals")
        if not isinstance(matches, list):
            raise RunError("Core list receipt is missing terminals; inspect hc ls --all")
        if len(matches) > 1:
            raise RunError(f"Core returned multiple terminals for {self.key}; inspect hc ls --all")
        if not matches:
            return None
        match = matches[0]
        if not isinstance(match, dict) or not match.get("address"):
            raise RunError(f"Core list receipt is missing an address for {self.key}; inspect hc ls --all")
        observed = terminal(self.binary, match["address"])
        if observed is None:
            return None
        self.verify_terminal(record, observed)
        record.update(terminal_id=observed["address"], phase="active")
        record.pop("launch_error", None)
        self.save(record)
        return observed

    def view(self, record, observed=None):
        public = {key: value for key, value in record.items() if key != "token"}
        fields = ("address", "name", "cwd", "parent", "state", "status", "turn", "exit_code", "first_message")
        public["terminal"] = None if observed is None else {key: observed[key] for key in fields if key in observed}
        return public

    def start(self, args):
        started = self.dispatch(args)
        if (started["agent"] == "codex" and started["phase"] == "active"
                and not started["result"] and not self.has_started(started["terminal"] or {})):
            self.await_startup(started)
            started = self.status()
        if started.get("role") == "fixer" and started.get("supersedes") == "pending":
            if started["agent"] != "codex":
                self.await_startup(started)
            started["superseded"] = self.clean_superseded()
        return started

    def await_startup(self, started):
        deadline = time.monotonic() + STARTUP_SECONDS
        while started["terminal_id"] and time.monotonic() < deadline:
            observed = terminal(self.binary, started["terminal_id"])
            if observed is None or observed.get("state") != "live":
                if started["agent"] == "codex" and not self.read()["result"]:
                    raise RunError(f"{self.key} exited before startup was confirmed; inspect its terminal")
                return
            if self.has_started(observed):
                return
            if started["agent"] == "codex":
                self.verify_terminal(started, observed)
                if self.read()["result"]:
                    return
            time.sleep(0.5)
        if started["agent"] == "codex":
            raise RunError(f"Startup unconfirmed for {self.key}; inspect hc read {started['terminal_id']} before retrying")

    @staticmethod
    def has_started(observed):
        # A launch receipt or a blocked trust prompt does not show that the task began.
        return (observed.get("status") or {}).get("state") == "working" or observed.get("turn", 0) > 0

    def clean_superseded(self):
        """Release what this fix worker replaces, once it is known to have started."""
        with self.locked():
            record = self.read()
            if record.get("supersedes") != "pending":
                return {}
            observed = self.observe(record)
            if record["result"] is None and (observed is None or observed.get("state") != "live" or not self.has_started(observed)):
                return {self.key: "kept everything because startup is not confirmed"}
        outcomes = clean_issue(self.state_dir, self.binary, record["issue"], record["worktree"],
                               skip=self.key, before=record["created_at"])
        with self.locked():
            record = self.read()
            # Keep the entry open while something it replaces could still settle.
            if not any(outcome.startswith(RETRYABLE) for outcome in outcomes.values()):
                record["supersedes"] = "cleaned"
                self.save(record)
        return outcomes

    def dispatch(self, args):
        if args.codex_state_write and (args.agent != "codex" or self.state_dir.name != "workers"
                                       or self.supplied_dir.is_symlink()):
            raise RunError("--codex-state-write requires Codex and a dedicated workers directory that is not a symlink")
        with self.locked():
            worktree = args.worktree.resolve()
            if git(worktree, "rev-parse", "--show-toplevel") != str(worktree):
                raise RunError(f"--worktree must be the root of a Git worktree: {worktree}")
            spec = read_text(args.spec_file, "Spec")
            target = args.parent or os.environ.get("HC_TERMINAL_ID")
            values = {
                "worktree": str(worktree), "agent": args.agent, "model": args.model, "effort": args.effort,
                "spec_sha256": hashlib.sha256(spec.encode("utf-8")).hexdigest(),
                "codex_state_write": args.codex_state_write,
            }
            if self.path.exists():
                record = self.read()
                if any(record[key] != value for key, value in values.items()):
                    raise RunError(f"Worker key {self.key} already has different inputs; use a new attempt key")
                return self.view(record, self.observe(record))
            if (not args.model.strip() or args.model.startswith("-")
                    or not re.fullmatch(r"[a-z][a-z0-9-]*", args.effort)):
                raise RunError("Supply a model ID and a lowercase effort level from the routing table")
            if args.codex_state_write:
                self.check_codex_state_dir()
            issue, role = ownership(self.key)
            coordination = None
            if os.environ.get("CODEX_THREAD_ID") and not args.unarmed:
                claim = handover(self.binary, "register", self.state_dir, self.key, *(["--parent", args.parent] if args.parent else []))
                coordination = claim["coordination"]
                target = claim["parent"] or target
            parent = None
            if target:
                parent_terminal = terminal(self.binary, target)
                if parent_terminal is None or parent_terminal.get("state") != "live":
                    raise RunError(f"Parent terminal {target} is missing or finished; choose an active coordinator")
                parent = parent_terminal["address"]
            agent = executable(args.agent)
            record = {
                **values, "key": self.key, "name": None, "parent": parent, "coordination": coordination,
                "issue": issue, "role": role, "keep": None, "supersedes": "pending" if role == "fixer" else None,
                "attempt": secrets.token_hex(16), "token": secrets.token_hex(32), "created_at": now(),
                "terminal_id": None, "phase": "starting", "result": None,
            }
            if args.unarmed:
                record["unarmed"] = args.unarmed
            try:
                receipt = self.launch(record, agent, spec)
                address = receipt.get("address")
                if not address:
                    raise CoreError("run", "unknown", "launch receipt is missing its terminal address")
                observed = terminal(self.binary, address)
                if observed is None:
                    raise CoreError("run", "unknown", f"terminal {address} from the launch receipt was not found")
            except CoreError as exc:
                record["launch_error"] = str(exc)
                self.save(record)
                return self.view(record, self.observe(record))
            self.verify_terminal(record, observed)
            record.update(terminal_id=observed["address"], phase="active")
            self.save(record)
            return self.view(record, observed)

    def launch(self, record, agent, spec):
        names = visible_names(Path(record["worktree"]), self.key, record["attempt"])
        for name in names:
            record["name"] = name
            # Retrying an uncertain launch can start a duplicate after a lost receipt.
            self.save(record)
            try:
                return hc(self.binary, *self.launch_command(record, agent, spec), timeout=75)
            except CoreError as exc:
                # Core rejects a taken name before it starts anything.
                if exc.kind != "name_taken" or name == names[-1]:
                    raise

    def check_codex_state_dir(self):
        for entry in self.state_dir.iterdir():
            # A killed state writer can leave its atomic-write temporary file.
            name = entry.name.removeprefix(".")
            match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]{0,127}?)\.(lock|json|report\.md)(?:\.[a-z0-9_]{8})?", name)
            if (not match or entry.is_symlink() or not entry.is_file()
                    or not (self.state_dir / f"{match[1]}.lock").is_file()):
                raise RunError(f"--codex-state-write requires a dedicated workers directory; unexpected entry {entry.name}")

    def launch_command(self, record, agent, spec):
        finish = shlex.join([
            sys.executable, str(Path(__file__).resolve()), "--state", str(self.state_dir), "--hc", self.binary,
            "finish", self.key, "--token", record["token"], "--outcome", "OUTCOME",
            "--revision", "REVISION", "--report", "REPORT",
        ])
        prompt = (
            f"{spec.rstrip()}\n\n"
            "Write the full report to a file. Choose passed, findings or blocked for OUTCOME. "
            "Use the full Git commit SHA you checked for REVISION and the absolute report path for REPORT.\n"
            "Record the worker result with this command, replacing OUTCOME, REVISION and REPORT:\n"
            f"{finish}\n"
        )
        if record["parent"] is not None:
            notify = shlex.join([
                sys.executable, str(Path(__file__).resolve()), "--state", str(self.state_dir), "--hc", self.binary,
                "notify", self.key, "SUMMARY",
            ])
            prompt += f"After the result is recorded, replace SUMMARY with a brief outcome and notify the coordinator:\n{notify}\n"
        flags = ["--model", record["model"]]
        if record["agent"] == "codex":
            flags += ["--no-daemon", "--disable", "hooks", "-c", f"model_reasoning_effort={record['effort']}"]
            if record["codex_state_write"]:
                flags += ["--add-dir", str(self.state_dir)]
        else:
            flags += ["--effort", record["effort"]]
        parent = ["--parent", record["parent"]] if record["parent"] is not None else ["--no-parent"]
        return [
            "run", "--bg", "--outlive-parent", "--name", record["name"], "--cwd", record["worktree"],
            "--label", f"simurgh-worker={self.key}", "--label", f"simurgh-attempt={record['attempt']}",
            *parent, "--", agent, *flags, "--", prompt,
        ]

    def status(self):
        with self.locked():
            record = self.read()
            self.check_result(record)
            try:
                return self.view(record, self.observe(record))
            except CoreError as exc:
                return {**self.view(record), "terminal_error": str(exc)}

    def collect(self):
        """Read the recorded result and finish any cleanup this worker still owes."""
        require_coordinator(self.binary)
        outcomes = self.clean_superseded()
        return {**self.status(), **({"superseded": outcomes} if outcomes else {})}

    def keep(self, reason):
        require_coordinator(self.binary)
        with self.locked():
            record = self.read()
            record["keep"] = reason
            self.save(record)
            return self.view(record)

    def release_if_settled(self, issue, worktree, before=None):
        """Release this worker only if nothing can still need it. Otherwise say why it stays."""
        with self.locked():
            record = self.read()
            if record.get("issue") != issue or record["worktree"] != worktree or record["phase"] == "released":
                return None
            if record.get("keep"):
                return f"kept: {record['keep']}"
            result = record["result"]
            if result is None:
                return NO_RESULT
            if before and result["outcome"] == "blocked":
                return "kept: its result is blocked"
            if before and result["recorded_at"] > before:
                return "kept: it finished after the fix worker was dispatched"
            self.check_result(record)
            observed = self.observe(record)
            if observed is None and record["phase"] != "releasing":
                return "kept: its terminal cannot be found"
            if observed is not None and observed.get("state") == "live":
                if (observed.get("status") or {}).get("state") not in {"idle", "done"}:
                    return BUSY
                # The turn that recorded the result ends once. Another turn is a follow-up with no recorded result.
                if before and observed.get("turn", 0) > record["result_turn"] + 1:
                    return "kept: it had a follow-up after its result"
            try:
                self.release_terminal(record, observed)
            except RunError as exc:
                return f"{STOPPING}: {exc}"
            return "released"

    def report_path(self):
        return self.state_dir / f"{self.key}.report.md"

    def check_result(self, record):
        result = record["result"]
        if result is None:
            return
        snapshot = self.report_path()
        if (not record["terminal_id"] or result.get("terminal_id") != record["terminal_id"]
                or result.get("report") != str(snapshot)):
            raise RunError(f"Recorded result does not match the worker terminal or report path for {self.key}")
        if (snapshot.is_symlink() or not snapshot.is_file()
                or hashlib.sha256(snapshot.read_bytes()).hexdigest() != result.get("report_sha256")):
            raise RunError(f"Recorded report is missing or changed for {self.key}; recover {snapshot}")

    def finish(self, args):
        with self.locked():
            record = self.read()
            if not re.fullmatch(r"[0-9a-f]{64}", args.token) or not secrets.compare_digest(record["token"], args.token):
                raise RunError(f"Completion token does not match worker {self.key}")
            caller = os.environ.get("HC_TERMINAL_ID")
            if not caller:
                raise RunError("Run finish inside the launched worker terminal; HC_TERMINAL_ID is missing")
            observed = self.observe(record)
            if observed is None or observed["address"] != caller or observed.get("state") != "live":
                raise RunError(f"Only the live terminal launched for {self.key} can record its result")
            if record["phase"] not in {"active", "completed"}:
                raise RunError(f"Worker {self.key} is already being released")
            revision = args.revision.lower()
            if (not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision)
                    or git(record["worktree"], "rev-parse", "--verify", f"{revision}^{{commit}}") != revision):
                raise RunError("--revision must be the full Git SHA of a commit in the launched worktree")
            report = read_text(args.report, "Report").encode("utf-8")
            snapshot = self.report_path()
            result = {"outcome": args.outcome, "revision": revision, "report": str(snapshot),
                      "report_sha256": hashlib.sha256(report).hexdigest(), "terminal_id": caller}
            if record["result"] is not None:
                if any(record["result"].get(key) != value for key, value in result.items()):
                    raise RunError(f"Worker {self.key} already recorded a different result; use a new attempt key")
                return self.view(record, observed)
            atomic_write(snapshot, report)
            record["result_turn"] = observed.get("turn", 0)
            record.update(result={**result, "recorded_at": now()}, phase="completed")
            self.save(record)
            return self.view(record, observed)

    def notify(self, summary):
        record = self.read()
        target = record["parent"]
        if record.get("coordination"):
            # A handover can change the coordinator after this worker started.
            target = json.loads(Path(record["coordination"]).read_text(encoding="utf-8"))["owner"]["terminal"]
        if target is None:
            raise RunError(f"Worker {self.key} has no coordinator to notify; its recorded result is kept")
        return {"notified": target, "receipt": hc(self.binary, "send", target, summary, timeout=100)}

    def wait(self, timeout):
        before = self.status()
        if (before["result"] is not None or before["phase"] in {"releasing", "released"}
                or before["terminal"] is None):
            return before
        try:
            observed = hc(self.binary, "wait", "--timeout", str(timeout), before["terminal_id"], timeout=timeout + 15)
        except CoreError as exc:
            if exc.kind != "not_found":
                raise
            observed = {"reason": "not_found"}
        return {**self.status(), "wait": observed}

    def release(self):
        require_coordinator(self.binary)
        with self.locked():
            record = self.read()
            if record["phase"] == "released":
                return self.view(record)
            observed = self.observe(record)
            if observed is None and record["phase"] != "releasing":
                raise RunError(f"Cannot confirm worker {self.key}; check the same Core with hc ls --all before release")
            self.release_terminal(record, observed)
            return self.view(record)

    def release_terminal(self, record, observed):
        record.update(phase="releasing")
        self.save(record)
        # Core tells the parent about an exit unless the parent itself ended the program.
        if observed is not None and observed.get("state") == "live":
            hc(self.binary, "kill", record["terminal_id"], caller=record["parent"])
            observed = self.observe(record)
        if observed is not None:
            if observed.get("state") != "finished":
                raise RunError(f"Terminal {record['terminal_id']} is still stopping; retry release {self.key}")
            hc(self.binary, "rm", record["terminal_id"], caller=record["parent"])
        record.update(phase="released", released_at=now())
        self.save(record)


NO_RESULT = "kept: it has no recorded result"
BUSY = "kept: it is still active"
STOPPING = "kept: it is still stopping"
RETRYABLE = (NO_RESULT, BUSY, STOPPING)


def require_coordinator(binary):
    if os.environ.get("CODEX_THREAD_ID"):
        handover(binary, "check")


def clean_issue(state_dir, binary, issue, worktree, skip=None, before=None):
    outcomes = {}
    for path in sorted(state_dir.resolve().glob("*.json")):
        if path.stem == skip:
            continue
        try:
            outcome = WorkerRun(state_dir, path.stem, binary).release_if_settled(issue, str(worktree), before)
        except (RunError, OSError, ValueError, KeyError) as exc:
            outcome = f"kept: {exc}"
        if outcome is not None:
            outcomes[path.stem] = outcome
    return outcomes


def accept(state_dir, binary, issue, worktree):
    """Close an accepted issue's settled workers."""
    require_coordinator(binary)
    outcomes = clean_issue(state_dir, binary, issue, worktree.resolve())
    return {"issue": issue, "workers": outcomes, "kept": sorted(key for key, outcome in outcomes.items() if outcome != "released")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path, help="Private state directory shared by coordinators and workers")
    parser.add_argument("--hc", default="hc", help="Herdr Core executable")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("start", "status", "finish", "notify", "wait", "collect", "keep", "release"):
        command = actions.add_parser(action)
        command.add_argument("key", help="Unique worker attempt key")
    start = actions.choices["start"]
    start.add_argument("--worktree", type=Path, required=True)
    start.add_argument("--agent", choices=("codex", "claude"), required=True)
    start.add_argument("--model", required=True)
    start.add_argument("--effort", required=True)
    start.add_argument("--spec-file", type=Path, required=True)
    start.add_argument("--parent", help="Parent ID or name; defaults to HC_TERMINAL_ID if set")
    start.add_argument("--unarmed", metavar="REASON", help="Dispatch from a Codex coordinator without automatic handover")
    start.add_argument("--codex-state-write", action="store_true", help="Let a Codex worker write to the dedicated workers directory")
    finish = actions.choices["finish"]
    finish.add_argument("--token", required=True)
    finish.add_argument("--outcome", choices=("passed", "findings", "blocked"), required=True)
    finish.add_argument("--revision", required=True)
    finish.add_argument("--report", type=Path, required=True)
    actions.choices["keep"].add_argument("--reason", help="Why this worker is still needed; omit to let cleanup release it")
    accepted = actions.add_parser("accept", help="release an accepted issue's settled workers")
    accepted.add_argument("key", metavar="ISSUE")
    accepted.add_argument("--worktree", type=Path, required=True)
    actions.choices["notify"].add_argument("summary")
    actions.choices["wait"].add_argument("--timeout", type=int, default=45)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", args.key):
        parser.error("Worker keys must use letters, digits, dashes, underscores or dots and start with a letter or digit")
    if args.action == "wait" and args.timeout < 1:
        parser.error("--timeout must be at least one second")
    try:
        run = WorkerRun(args.state, args.key, executable(args.hc))
        if args.action == "accept":
            output = accept(args.state, run.binary, args.key, args.worktree)
        elif args.action == "keep":
            output = run.keep(args.reason)
        elif args.action in {"start", "finish"}:
            output = getattr(run, args.action)(args)
        elif args.action == "notify":
            output = run.notify(args.summary)
        elif args.action == "wait":
            output = run.wait(args.timeout)
        else:
            output = getattr(run, args.action)()
    except (RunError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc), "key": args.key}), file=sys.stderr)
        return 1
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
