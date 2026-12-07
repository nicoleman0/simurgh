#!/usr/bin/env python3
"""Move a Codex coordinator to a fresh Herdr terminal before its context fills."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import shlex
import subprocess
import sys
import time

SCRIPT = Path(__file__).resolve()
spec = importlib.util.spec_from_file_location("herdr_run", SCRIPT.with_name("herdr-run.py"))
herdr_run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(herdr_run)
CoreError, RunError = herdr_run.CoreError, herdr_run.RunError

BIND_SECONDS = 900
ADOPT_SECONDS = 600
TRANSFER_PHASES = {"handoff", "launching", "awaiting"}
DISPATCH_PHASES = {"armed", "failed"}
STOPPED_PHASES = {"failed", "unbound"}
SECTIONS = ("Objective", "Owner approvals", "Exclusions", "State", "Next action")
SECRET = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY|\bgh[opsu]_[A-Za-z0-9]{20,}|\bgithub_pat_|\bsk-[A-Za-z0-9_-]{20,}"
                    r"|\bAKIA[0-9A-Z]{16}|\bxox[abprs]-|\blin_(?:api|oauth)_")
THREAD = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Codex session records. Read only the metadata needed for a handover.

def tail_lines(path):
    with path.open("rb") as source:
        position, rest = source.seek(0, os.SEEK_END), b""
        while position:
            size = min(1 << 16, position)
            position -= size
            source.seek(position)
            parts = (source.read(size) + rest).split(b"\n")
            rest = parts[0]
            yield from reversed(parts[1:])
        yield rest


def events(path):
    for line in tail_lines(path):
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # Codex may be part way through the last line.
        if isinstance(entry, dict) and isinstance(entry.get("payload"), dict):
            yield entry["type"], entry["payload"]


def find_rollout(codex_home, thread):
    if not THREAD.fullmatch(thread or ""):
        raise RunError("CODEX_THREAD_ID is missing or malformed; run this from the Codex coordinator")
    matches = list((codex_home / "sessions").rglob(f"rollout-*-{thread}.jsonl"))
    if len(matches) != 1:
        raise RunError(f"Expected one Codex session record for {thread}, found {len(matches)}")
    with matches[0].open(encoding="utf-8") as source:
        meta = json.loads(source.readline())["payload"]
    if meta.get("id") != thread or isinstance(meta.get("source"), dict):
        raise RunError(f"Codex session {thread} is a subagent or does not match its record")
    return matches[0], meta["cwd"]


def context_usage(rollout):
    for kind, payload in events(rollout):
        if kind == "event_msg" and payload.get("type") == "token_count" and payload.get("info"):
            info = payload["info"]
            window = info.get("model_context_window")
            return info["last_token_usage"]["total_tokens"] / window if window else None
    return None


def last_turn(rollout):
    """Return the newest turn ID and whether that turn has ended."""
    ended = set()
    for kind, payload in events(rollout):
        if kind != "event_msg":
            continue
        if payload.get("type") in {"task_complete", "turn_aborted"}:
            ended.add(payload.get("turn_id"))
        elif payload.get("type") == "task_started":
            return payload["turn_id"], payload["turn_id"] in ended
    return None, True


def received(rollout, text):
    for kind, payload in events(rollout):
        if kind == "response_item" and payload.get("type") == "message" and payload.get("role") == "user":
            if any(text in (part.get("text") or "") for part in payload.get("content", [])):
                return True
    return False


def latest_context(rollout):
    return next((payload for kind, payload in events(rollout) if kind == "turn_context"), {})


def model_flags(context):
    model, effort = context.get("model"), context.get("effort")
    if (not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]*", model)
            or not isinstance(effort, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", effort)):
        raise RunError("Cannot read the coordinator's current model and effort from the Codex session")
    return ["--model", model, "-c", f"model_reasoning_effort={effort}"]


def permission_flags(context):
    """Give the successor the permissions its predecessor has now."""
    sandbox = context.get("sandbox_policy") or {}
    approval, mode, reviewer = context.get("approval_policy"), sandbox.get("type"), context.get("approvals_reviewer")
    if approval not in ("on-request", "never", "untrusted") or mode not in ("read-only", "workspace-write", "danger-full-access"):
        raise RunError("Cannot reproduce the coordinator's approval and sandbox settings")
    flags = ["-a", approval, "-s", mode]
    if reviewer is not None:
        flags += ["-c", f"approvals_reviewer={json.dumps(reviewer)}"]
    if mode == "workspace-write":
        flags += ["-c", f"sandbox_workspace_write.network_access={json.dumps(bool(sandbox.get('network_access')))}"]
    return flags


def status_of(observed):
    return (observed.get("status") or {}).get("state")


def program_pid(observed):
    # Core omits the foreground of a directly launched program until it changes.
    return (observed.get("foreground") or observed)["pid"]


class Handover:
    def __init__(self, state_dir, binary, codex_home, name):
        self.state_dir, self.binary, self.codex_home, self.name = state_dir, binary, codex_home, name
        self.path = state_dir / f"{name}.json"

    @contextmanager
    def locked(self):
        with (self.state_dir / f"{self.name}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, state):
        herdr_run.atomic_write(self.path, (json.dumps(state, indent=2, sort_keys=True) + "\n").encode("utf-8"))

    def set_phase(self, state, phase, reason=None):
        state.update(phase=phase, reason=reason, phase_at=herdr_run.now())
        self.save(state)

    def command(self, *args):
        return [sys.executable, str(SCRIPT), "--state", str(self.state_dir), "--hc", self.binary,
                "--codex-home", str(self.codex_home), *args]

    def get(self, address):
        return herdr_run.terminal(self.binary, address) if address else None

    def owner_terminal(self, state):
        """Return the owner's terminal only if it is still the one that was bound."""
        owner = state["owner"]
        observed = self.get(owner["terminal"])
        if (observed is None or observed.get("state") != "live"
                or (observed.get("status") or {}).get("app") != "codex"
                or observed.get("created_ms") != owner["created_ms"]
                or program_pid(observed) != owner["pid"]):
            return None
        return observed

    def ensure_watcher(self, state):
        observed = self.get(state.get("watcher"))
        if observed is not None and observed.get("state") == "live":
            return
        # A spare watcher exits at once because only one can hold the watch lock.
        receipt = herdr_run.hc(
            self.binary, "run", "--bg", "--rm", "--no-parent", "--no-notify", "--outlive-parent",
            "--label", f"simurgh-handover={self.name}", "--cwd", str(self.state_dir),
            "--", *self.command("watch", self.name), timeout=75,
        )
        state["watcher"] = receipt["address"]
        self.save(state)

    # Worker boundary

    def worker(self, entry):
        folder, key = Path(entry["state"]), entry["key"]
        path = folder / f"{key}.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        return None

    def starting(self, entry):
        try:
            lock = os.open(Path(entry["state"]) / f"{entry['key']}.lock", os.O_RDONLY)
        except FileNotFoundError:
            return False
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(lock)

    def unsettled(self, state):
        """Explain every reason the workers are not at a safe boundary."""
        reasons, known = [], set()
        for entry in state["workers"]:
            record = self.worker(entry)
            if record is None:
                if self.starting(entry) or self.worker(entry) is not None:
                    reasons.append(f"{entry['key']} is starting")
                continue
            known.add(record["terminal_id"])
            if record["phase"] == "released":
                continue
            if record["result"] is None:
                reasons.append(f"{entry['key']} has no recorded result")
                continue
            observed = self.get(record["terminal_id"])
            # A worker still in its turn may not have sent its completion message yet.
            if observed is not None and observed.get("state") == "live" and status_of(observed) in {"working", "blocked"}:
                reasons.append(f"{entry['key']} is {status_of(observed)}")
        for child in self.children(state):
            if child["address"] not in known and status_of(child) in {None, "working", "blocked"}:
                reasons.append(f"untracked child {child['address']} is {status_of(child) or 'running'}")
        return reasons

    def children(self, state):
        found = []
        for listed in herdr_run.hc(self.binary, "ls")["terminals"]:
            if listed.get("parent") == state["owner"]["terminal"]:
                observed = self.get(listed["address"])
                if (observed is not None and observed.get("state") == "live"
                        and "simurgh-coordinator" not in (observed.get("labels") or {})):
                    found.append(observed)
        return found

    def idle(self, state, observed):
        turn, ended = last_turn(Path(state["owner"]["rollout"]))
        return (turn if status_of(observed) in {"idle", "done"} and ended else None)

    # Coordinator commands

    def register(self, folder, key, thread):
        with self.locked():
            state = self.read()
            self.require_owner(state, thread)
            if state["phase"] == "binding":
                raise RunError("The handover check has not reached this session yet. Continue; if this repeats, end the turn "
                               "and retry when the check message arrives")
            if state["phase"] not in DISPATCH_PHASES:
                raise RunError(f"Dispatch is held because handover is {state['phase']}. {self.next_step(state)}")
            entry = {"state": str(folder), "key": key}
            if entry not in state["workers"]:
                state["workers"].append(entry)
                self.save(state)
            if state["phase"] == "armed":
                self.ensure_watcher(state)
            return {"coordination": str(self.path), "parent": state["owner"]["terminal"]}

    def next_step(self, state):
        if state["phase"] in TRANSFER_PHASES:
            return "The handoff is already submitted. End the turn."
        if state["phase"] == "unbound":
            return f"Reason: {state['reason']}. Run herdr-handover.py arm again."
        command = shlex.join(self.command("handoff", "--file", "HANDOFF.md"))
        return (f"End the turn while a worker is running. Once workers are settled, write a Markdown handoff with the headings "
                f"{', '.join('## ' + name for name in SECTIONS)}, replace HANDOFF.md with its path, run this, then end the turn:\n{command}")

    def require_owner(self, state, thread):
        if state["owner"]["thread"] != thread:
            raise RunError(f"Coordination moved to {state['owner']['terminal']}. Do not dispatch, merge or release; "
                           "ask the owner to continue there")

    def handoff(self, file, thread):
        text = herdr_run.read_text(file, "Handoff")
        missing = [name for name in SECTIONS if not re.search(rf"^## {name}[ \t]*\n+(?!## )\S", text, re.MULTILINE)]
        if missing:
            raise RunError(f"Handoff needs content under: {', '.join('## ' + name for name in missing)}")
        if SECRET.search(text):
            raise RunError("Handoff appears to contain a credential; remove it and submit again")
        with self.locked():
            state = self.read()
            self.require_owner(state, thread)
            if state["phase"] not in {"due", "requested", "handoff"}:
                raise RunError(f"No handoff is wanted while handover is {state['phase']}")
            reasons = self.unsettled(state)
            if reasons:
                raise RunError(f"Workers are not settled: {'; '.join(reasons)}. End the turn and submit when they finish")
            turn, _ = last_turn(Path(state["owner"]["rollout"]))
            folder = self.state_dir / self.name / f"{state['generation']}-{secrets.token_hex(4)}"
            folder.mkdir(mode=0o700, parents=True)
            document = folder / "handoff.md"
            herdr_run.atomic_write(document, text.encode("utf-8"))
            workers = [self.preserve(entry, folder) for entry in state["workers"] if self.worker(entry)]
            state["handoff"] = {"path": str(document), "sha256": digest(text), "turn": turn, "workers": workers,
                                "other_terminals": [child["address"] for child in self.children(state)]}
            self.set_phase(state, "handoff")
            self.ensure_watcher(state)
            return {"phase": "handoff", "next": "End the turn now. If you are woken later, run the check command before acting"}

    def preserve(self, entry, folder):
        record = self.worker(entry)
        kept = {**entry, **{name: record[name] for name in ("phase", "worktree", "agent", "model", "terminal_id", "result")}}
        if record["result"] is not None:
            content = Path(record["result"]["report"]).read_bytes()
            if hashlib.sha256(content).hexdigest() != record["result"]["report_sha256"]:
                raise RunError(f"Report for {entry['key']} changed after it was recorded")
            copy = folder / f"{entry['key']}.report.md"
            herdr_run.atomic_write(copy, content)
            kept["report_copy"] = str(copy)
        return kept

    def adopt(self, token, thread):
        rollout, cwd = find_rollout(self.codex_home, thread)
        with self.locked():
            state = self.read()
            last = state["history"][-1] if state["history"] else None
            if last and last["token"] == digest(token) and state["owner"]["thread"] == thread:
                self.ensure_watcher(state)
                briefing = self.briefing(state, last, "already")
                if "retirement" in last:
                    briefing["retirement"] = self.retire_predecessor(state, last)
                return briefing
            pending = state["pending"]
            if state["phase"] not in {"launching", "awaiting"} or not pending or (
                    pending["token"] != digest(token) or time.time() > pending["deadline"]):
                raise RunError("This handover is no longer open. Do not act on it; the original coordinator remains in charge")
            # The launch label and the one-time token identify the successor without its inherited terminal ID.
            launched = self.launched(pending)
            observed = self.get(launched[0]["address"]) if len(launched) == 1 else None
            if observed is None or observed.get("state") != "live":
                raise RunError("The terminal launched for this handover is not live")
            if thread == state["owner"]["thread"] or not received(rollout, token):
                raise RunError("This Codex session did not receive the handover prompt")
            blocked = self.transfer_blocker(state)
            if blocked:
                action = self.revoke(state, blocked)
            else:
                return self.take_over(state, observed, thread, rollout, cwd)
        if action:
            self.act(action)
        raise RunError(f"Do not act; the original coordinator remains in charge because {blocked}")

    def launched(self, pending):
        return herdr_run.hc(self.binary, "ls", "--all", "--label", f"simurgh-coordinator={pending['attempt']}")["terminals"]

    def transfer_blocker(self, state):
        observed = self.owner_terminal(state)
        if observed is None or self.idle(state, observed) != state["handoff"]["turn"]:
            return "the original coordinator became active after its handoff"
        reasons = self.unsettled(state)
        return f"workers became active: {'; '.join(reasons)}" if reasons else None

    def take_over(self, state, observed, thread, rollout, cwd):
        self.ensure_watcher(state)
        entry = {**state["owner"], "generation": state["generation"], "token": state["pending"]["token"],
                 "handoff": state["handoff"], "adopted_at": herdr_run.now(), "retirement": {"state": "pending"}}
        state["history"].append(entry)
        state.update(
            owner={"terminal": observed["address"], "created_ms": observed["created_ms"], "thread": thread,
                   "pid": program_pid(observed), "rollout": str(rollout), "cwd": cwd},
            generation=state["generation"] + 1, pending=None, handoff=None, request=None, attempts=0,
        )
        briefing = self.briefing(state, entry, "now")
        self.set_phase(state, "armed")
        briefing["retirement"] = self.retire_predecessor(state, entry)
        return briefing

    def retire_predecessor(self, state, entry):
        retirement = entry["retirement"]
        if retirement["state"] != "pending":
            return retirement
        try:
            reason = self.close_predecessor(state, entry)
            retirement = {"state": "kept", "reason": reason} if reason else {"state": "closed"}
            entry["retirement"] = retirement
            self.save(state)
        except (CoreError, OSError) as exc:
            # Adoption already succeeded. A later check can retry the cleanup.
            retirement = {"state": "pending", "reason": str(exc)}
        return retirement

    def close_predecessor(self, state, entry):
        address = entry["terminal"]
        if address == state["owner"]["terminal"]:
            return "the original terminal is in use by the current coordinator"
        observed = self.get(address)
        if observed is None:
            return None
        if observed["created_ms"] != entry["created_ms"]:
            return "the original terminal identity changed"
        if observed["state"] == "live":
            former = {"owner": entry}
            if any(child.get("die_with_parent") for child in self.children(former)):
                return "a live child still depends on the original terminal"
            observed = self.owner_terminal(former)
            if observed is None or self.idle(former, observed) != entry["handoff"]["turn"]:
                return "the original coordinator is no longer idle at its handoff"
            herdr_run.hc(self.binary, "kill", address, caller=state["owner"]["terminal"])
            observed = self.get(address)
        if observed is not None:
            if observed["created_ms"] != entry["created_ms"]:
                return "the original terminal identity changed"
            if observed["state"] != "finished":
                raise CoreError("kill", "stopping", f"terminal {address} is still stopping")
            herdr_run.hc(self.binary, "rm", address, caller=state["owner"]["terminal"])
        return None

    def briefing(self, state, entry, adopted):
        text = Path(entry["handoff"]["path"]).read_text(encoding="utf-8")
        if digest(text) != entry["handoff"]["sha256"]:
            raise RunError("The recorded handoff changed; recover it before acting")
        return {"adopted": adopted, "terminal": state["owner"]["terminal"], "phase": state["phase"],
                "workers": entry["handoff"]["workers"], "other_terminals": entry["handoff"]["other_terminals"],
                "handoff": text}

    def revoke(self, state, reason):
        """Close this attempt. The original stays in charge and gets one more try."""
        state["attempts"] += 1
        if state["attempts"] >= 2:
            return self.fail(state, reason)
        state.update(pending=None, handoff=None, request=None)
        self.set_phase(state, "due", reason)
        return None

    def fail(self, state, reason):
        state.update(pending=None, handoff=None, request=None)
        self.set_phase(state, "failed", reason)
        return "send", (f"Simurgh handover failed: {reason}. You are still the coordinator and dispatch is open again. "
                        "Retry with herdr-handover.py arm --retry after fixing the cause.")

    # Watcher

    def tick(self, startup=False):
        """Make at most one durable transition, then return the outside action it allows."""
        with self.locked():
            state = self.read()
            phase = state["phase"]
            if phase in STOPPED_PHASES:
                return None
            if phase in {"launching", "awaiting"}:
                return self.check_successor(state, startup)
            observed = self.owner_terminal(state)
            if observed is None:
                self.set_phase(state, "unbound", "the bound Codex process is no longer in its terminal")
                return None
            if state["history"] and "retirement" in state["history"][-1]:
                self.retire_predecessor(state, state["history"][-1])
            rollout = Path(state["owner"]["rollout"])
            if phase == "binding":
                if state.get("nonce") and received(rollout, state["nonce"]):
                    state["nonce"] = None
                    self.set_phase(state, "armed")
                elif time.time() > state["deadline"]:
                    self.set_phase(state, "unbound", "the check message never reached this Codex session")
                elif startup or not state.get("nonce"):
                    state["nonce"] = f"simurgh-bind-{secrets.token_hex(16)}"
                    self.save(state)
                    return "send", f"Simurgh handover check {state['nonce']}. No reply is needed; continue your task."
                return None
            if phase == "armed":
                used = context_usage(rollout)
                if used is None or used < state["threshold"]:
                    return None
                state.update(attempts=0)
                self.set_phase(state, "due", f"context is {used:.0%} full")
                phase = "due"
            turn = self.idle(state, observed)
            if turn is None:
                return None
            if phase == "requested":
                if turn == state["request"]["turn"]:
                    return ("send", self.request_text(state)) if startup else None
                if state["request"]["sent"] >= 2:
                    return self.fail(state, "the coordinator ended two turns without a handoff")
            if phase == "handoff" and turn != state["handoff"]["turn"]:
                # A later turn may hold an owner approval that the handoff lacks.
                state["handoff"] = None
                self.set_phase(state, "due", "the coordinator had a new turn after its handoff")
                phase = "due"
            if self.unsettled(state):
                return None
            if phase == "handoff":
                return self.prepare_launch(state)
            sent = state["request"]["sent"] + 1 if phase == "requested" else 1
            state["request"] = {"turn": turn, "sent": sent}
            self.set_phase(state, "requested", state["reason"])
            return "send", self.request_text(state)

    def request_text(self, state):
        return f"Simurgh handover is due: {state['reason']}. Do not start new work. {self.next_step(state)}"

    def prepare_launch(self, state):
        try:
            context = latest_context(Path(state["owner"]["rollout"]))
            flags = model_flags(context) + permission_flags(context)
            codex = herdr_run.executable("codex")
        except RunError as exc:
            return self.fail(state, str(exc))
        token, attempt = secrets.token_hex(32), secrets.token_hex(16)
        state["pending"] = {"token": digest(token), "attempt": attempt, "terminal": None,
                            "deadline": time.time() + state["adopt_seconds"]}
        self.set_phase(state, "launching", state["reason"])
        adopt = shlex.join(self.command("adopt", self.name, "--token", token))
        prompt = (
            "You are the successor Simurgh delivery coordinator. Use the delivery skill and its Herdr guide. "
            f"First run this command:\n{adopt}\n"
            "If it fails, stop: the original coordinator remains in charge. On success, follow the handoff it prints. "
            "If it prints adopted: already, check recorded worker keys and hosted state before repeating any action. "
            "Automatic handover is already armed for you."
        )
        owner = self.get(state["owner"]["terminal"])
        space = (owner.get("labels") or {}).get("herdr.space")
        repo = Path(state["owner"]["cwd"]).name
        name = re.sub(r"[^a-z0-9-]+", "-", f"{repo}-coordinator-{state['generation'] + 2}".lower()).strip("-")[-32:].lstrip("-")
        return "launch", attempt, name, [
            "--cwd", state["owner"]["cwd"], "--parent", state["owner"]["terminal"],
            "--outlive-parent", "--no-notify", "--label", f"simurgh-coordinator={attempt}",
            *(["--label", f"herdr.space={space}"] if space else []),
            "--", codex, "--no-daemon", *flags, "--add-dir", str(self.state_dir), "--", prompt,
        ]

    def check_successor(self, state, startup):
        pending = state["pending"]
        if pending["terminal"] is None:
            # A known launch is still under way unless this watcher restarted during it.
            if not startup:
                return None
            listed = self.launched(pending)
            if not listed:
                return self.fail(state, "the successor did not start")
            pending["terminal"] = listed[0]["address"]
            self.set_phase(state, "awaiting", state["reason"])
        turn, ended = last_turn(Path(state["owner"]["rollout"]))
        if turn != state["handoff"]["turn"] or not ended:
            return self.revoke(state, "the original coordinator became active after its handoff")
        observed = self.get(pending["terminal"])
        if observed is None or observed.get("state") != "live":
            return self.fail(state, f"successor {pending['terminal']} exited before it took over")
        if time.time() > pending["deadline"]:
            return self.fail(state, f"successor {pending['terminal']} did not take over in time; it was left open and can no longer adopt")
        return None

    def act(self, action):
        if action[0] == "send":
            owner = self.read()["owner"]["terminal"]
            try:
                herdr_run.hc(self.binary, "send", owner, action[1], timeout=100)
            except CoreError as exc:
                print(f"send to {owner} failed: {exc}", flush=True)
            return
        _, attempt, name, arguments = action
        try:
            try:
                receipt = herdr_run.hc(self.binary, "run", "--bg", "--name", name, *arguments, timeout=75)
            except CoreError as exc:
                if exc.kind != "name_taken":
                    raise
                name = f"{name[:23].rstrip('-')}-{attempt[:8]}"
                receipt = herdr_run.hc(self.binary, "run", "--bg", "--name", name, *arguments, timeout=75)
            address = receipt.get("address")
        except CoreError as exc:
            print(f"launch receipt: {exc}", flush=True)
            address = None
        failure = None
        with self.locked():
            state = self.read()
            pending = state["pending"]
            # A fast successor may have adopted already.
            if pending and pending["attempt"] == attempt:
                if address is None:
                    failure = self.check_successor(state, startup=True)
                else:
                    pending["terminal"] = address
                    self.set_phase(state, "awaiting", state["reason"])
        if failure:
            self.act(failure)

    def watch(self):
        with (self.state_dir / f"{self.name}.watch").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"watching": False}
            startup, delay = True, 1
            while self.read()["phase"] not in STOPPED_PHASES:
                process = subprocess.Popen([self.binary, "events", "--json"], stdout=subprocess.PIPE)
                try:
                    if self.follow(process.stdout, startup):
                        break
                    startup = False
                finally:
                    process.kill()
                    process.wait()
                    process.stdout.close()
                # Core is restarting; its event stream resumes when it returns.
                time.sleep(delay)
                delay = min(delay * 2, 30)
        return {"watching": False}

    def follow(self, stream, startup):
        os.set_blocking(stream.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(stream, selectors.EVENT_READ)
            recheck, buffer = 0.0, b""
            while True:
                try:
                    if self.advance(startup):
                        return True
                except (RunError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
                    print(f"handover: {exc}", flush=True)
                    recheck = time.time() + 5
                startup = False
                while True:
                    state = self.read()
                    deadlines = [value for value in (recheck, (state["pending"] or {}).get("deadline"),
                                 state["deadline"] if state["phase"] == "binding" else None) if value]
                    if not selector.select(max(0.05, min(deadlines) - time.time() + 0.1) if deadlines else None):
                        recheck = 0.0
                        break
                    chunk = stream.read(1 << 16)
                    if chunk == b"":
                        return False
                    *lines, buffer = (buffer + (chunk or b"")).split(b"\n")
                    if any(b'"heartbeat"' not in line for line in lines if line):
                        # Codex may write its session record just after Core sees the status.
                        recheck = time.time() + 1.5
                        break

    def advance(self, startup):
        action = self.tick(startup)
        while action:
            self.act(action)
            action = self.tick()
        return self.read()["phase"] in STOPPED_PHASES


def coordinations(args):
    for path in sorted(args.state.glob("*.json")) if args.state.is_dir() else []:
        # Batch manifests may share this directory with the digest-named handovers.
        if re.fullmatch(r"[0-9a-f]{16}", path.stem):
            yield Handover(args.state, args.hc, args.codex_home, path.stem)


def lookup(args, thread):
    """Find the coordination this thread owns, or once owned."""
    former = None
    for handover in coordinations(args):
        state = handover.read()
        if state["owner"]["thread"] == thread:
            return handover
        if any(entry["thread"] == thread for entry in state["history"]):
            former = handover
    return former


def candidate(args, cwd):
    if args.terminal:
        observed = herdr_run.terminal(args.hc, args.terminal)
        if observed is None or observed.get("state") != "live" or (observed.get("status") or {}).get("app") != "codex":
            raise RunError(f"{args.terminal} is not a live Codex terminal")
        return observed
    # The inherited HC_TERMINAL_ID can belong to another session, so it is not used.
    found = []
    for listed in herdr_run.hc(args.hc, "ls")["terminals"]:
        observed = herdr_run.terminal(args.hc, listed["address"]) or {}
        if (observed.get("status") == {**(observed.get("status") or {}), "app": "codex", "state": "working"}
                and (observed.get("foreground") or observed).get("cwd") == cwd
                and "simurgh-worker" not in (observed.get("labels") or {})):
            found.append(observed)
    if len(found) != 1:
        names = ", ".join(item["address"] for item in found) or "none"
        raise RunError(f"Cannot tell which terminal is this coordinator (candidates: {names}). "
                       "Ask the owner, then pass --terminal")
    return found[0]


def existing_workers(folders, terminal):
    for folder in folders:
        for path in sorted(folder.resolve().glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("parent") == terminal and record.get("phase") != "released":
                yield {"state": str(path.parent), "key": record["key"]}


def arm(args, thread):
    if not 0 < args.threshold < 1:
        raise RunError("--threshold must be between 0 and 1")
    rollout, cwd = find_rollout(args.codex_home, thread)
    args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    handover = lookup(args, thread)
    if handover:
        with handover.locked():
            state = handover.read()
            handover.require_owner(state, thread)
            state["threshold"] = args.threshold
            for entry in existing_workers(args.workers, state["owner"]["terminal"]):
                if entry not in state["workers"]:
                    state["workers"].append(entry)
            handover.save(state)
            if state["phase"] == "failed" and args.retry:
                state["attempts"] = 0
                handover.set_phase(state, "armed")
            if state["phase"] not in STOPPED_PHASES:
                handover.ensure_watcher(state)
            if state["phase"] != "unbound":
                return summary(handover, state)
    observed = candidate(args, cwd)
    owner = {"terminal": observed["address"], "created_ms": observed["created_ms"], "thread": thread,
             "pid": program_pid(observed), "rollout": str(rollout), "cwd": cwd}
    # A new session in a bound terminal keeps that coordination and its workers.
    handover = handover or next((item for item in coordinations(args) if all(
        item.read()["owner"][name] == owner[name] for name in ("terminal", "created_ms"))), None)
    if handover is None:
        name = digest(f"{owner['terminal']} {owner['created_ms']} {thread}")[:16]
        handover = Handover(args.state, args.hc, args.codex_home, name)
    with handover.locked():
        state = handover.read() if handover.path.exists() else {
            "version": 1, "generation": 0, "history": [], "workers": [], "watcher": None,
        }
        if state.get("phase") in TRANSFER_PHASES:
            raise RunError(f"{owner['terminal']} is already handing over")
        state.update(owner=owner, threshold=args.threshold, attempts=0,
                     pending=None, handoff=None, request=None, nonce=None, deadline=time.time() + BIND_SECONDS,
                     adopt_seconds=ADOPT_SECONDS)
        for entry in existing_workers(args.workers, owner["terminal"]):
            if entry not in state["workers"]:
                state["workers"].append(entry)
        handover.set_phase(state, "binding")
        handover.ensure_watcher(state)
        return summary(handover, state)


def summary(handover, state):
    owner = state["owner"]
    used = context_usage(Path(owner["rollout"])) if Path(owner["rollout"]).is_file() else None
    return {"coordination": str(handover.path), "phase": state["phase"], "reason": state["reason"],
            "terminal": owner["terminal"], "generation": state["generation"], "context_used": used and round(used, 3),
            "threshold": state["threshold"], "unsettled": handover.unsettled(state),
            "workers": [entry["key"] for entry in state["workers"]], "watcher": state["watcher"]}


def command(args):
    thread = os.environ.get("CODEX_THREAD_ID")
    if args.action == "arm":
        return arm(args, thread)
    if args.action in {"watch", "adopt"}:
        handover = Handover(args.state, args.hc, args.codex_home, args.name)
        if args.action == "watch":
            return handover.watch()
        return handover.adopt(args.token, thread)
    if args.action == "status":
        return [summary(item, item.read()) for item in coordinations(args)]
    handover = lookup(args, thread)
    if args.action == "check":
        if handover is not None:
            state = handover.read()
            handover.require_owner(state, thread)
            if state["phase"] in TRANSFER_PHASES:
                raise RunError(f"Handover is {state['phase']}. Do not act; end the turn")
        return {"owner": handover is not None}
    if args.action == "register":
        if handover is not None:
            return handover.register(args.folder, args.key, thread)
        if os.environ.get("HC_TERMINAL_ID") and not args.parent:
            raise RunError("Pass --parent with the verified coordinator terminal for worker notifications")
        return {"coordination": None, "parent": args.parent}
    if handover is None:
        raise RunError("This Codex session has no armed handover")
    return handover.handoff(args.file, thread)


def main():
    home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path(os.environ.get("SIMURGH_HANDOVER_STATE") or home / "simurgh/handover"))
    parser.add_argument("--hc", default="hc", help="Herdr Core executable")
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("arm", help="bind this Codex session to its terminal and watch its context")
    # Previously required by arm; existing launch commands can still pass them.
    start.add_argument("--model", help=argparse.SUPPRESS)
    start.add_argument("--effort", help=argparse.SUPPRESS)
    start.add_argument("--terminal", help="this coordinator's terminal, when it cannot be identified")
    start.add_argument("--threshold", type=float, default=0.5)
    start.add_argument("--workers", type=Path, action="append", default=[], help="existing herdr-run.py state directory")
    start.add_argument("--retry", action="store_true", help="allow another attempt after a failed handover")
    submit = actions.add_parser("handoff", help="record the handoff once workers are settled")
    submit.add_argument("--file", type=Path, required=True)
    take = actions.add_parser("adopt", help="take over from the original coordinator")
    take.add_argument("name")
    take.add_argument("--token", required=True)
    actions.add_parser("status", help="show every coordination")
    actions.add_parser("check", help="fail if this session no longer coordinates")
    entry = actions.add_parser("register", help="used by herdr-run.py start")
    entry.add_argument("folder", type=Path)
    entry.add_argument("key")
    entry.add_argument("--parent")
    actions.add_parser("watch", help="internal").add_argument("name")
    args = parser.parse_args()
    args.state, args.codex_home = args.state.resolve(), args.codex_home.resolve()
    try:
        args.hc = herdr_run.executable(args.hc) if args.action != "check" else args.hc
        output = command(args)
    except (RunError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f"Handover: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
