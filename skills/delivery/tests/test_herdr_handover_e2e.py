"""Run with SIMURGH_HC=/path/to/hc python3 skills/delivery/tests/test_herdr_handover_e2e.py."""

import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import time
import tty
import unittest
from uuid import uuid4

from core_fixture import IsolatedCoreTest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
WINDOW = 100_000
HANDOFF = """# Handoff

## Objective
Deliver ENG-9.

## Owner approvals
Merge is approved after review. Marker approval-7.

## Exclusions
No deployment.

## State
Build finished.

## Next action
Start worker ENG-9-review-1.
"""


# Fixture programs. They copy how Codex and Claude behave in a terminal, with no model.

def report_status(state, app):
    sys.stdout.write(f"\x1b]7501;state={state}:app={app}\x1b\\")
    sys.stdout.flush()


def messages():
    """Yield each pasted message, as a TUI with bracketed paste does."""
    tty.setraw(0)
    sys.stdout.write("\x1b[?2004h")
    sys.stdout.flush()
    buffer = b""
    while chunk := os.read(0, 65536):
        buffer += chunk
        while match := re.search(rb"\x1b\[200~(.*?)\x1b\[201~\r", buffer, re.DOTALL):
            buffer = buffer[match.end():]
            yield match[1].decode()


class FakeCodex:
    def __init__(self, root, arguments):
        self.root, self.arguments, self.thread = root, arguments, str(uuid4())
        folder = root / "codex" / "sessions" / "2026" / "01" / "01"
        folder.mkdir(parents=True, exist_ok=True)
        self.rollout = folder / f"rollout-2026-01-01T00-00-00-{self.thread}.jsonl"
        self.log = root / f"codex-{os.environ['HC_TERMINAL_ID']}.jsonl"
        self.settings_file = root / f"settings-{os.environ['HC_TERMINAL_ID']}.json"
        model = arguments[arguments.index("--model") + 1] if "--model" in arguments else "initial-model"
        effort = next((arg.split("=", 1)[1] for arg in arguments if arg.startswith("model_reasoning_effort=")), "high")
        self.settings = {"model": model, "effort": effort}
        self.write("session_meta", id=self.thread, cwd=os.getcwd(), source="cli")
        self.record(thread=self.thread)

    def write(self, kind, **payload):
        with self.rollout.open("a") as output:
            output.write(json.dumps({"type": kind, "payload": payload}) + "\n")

    def record(self, **entry):
        with self.log.open("a") as output:
            output.write(json.dumps(entry) + "\n")

    def execute(self, command, **env):
        # A daemon-backed Codex gives its commands another session's terminal ID.
        stale = {"HC_TERMINAL_ID": os.environ.get("FIXTURE_STALE_ID", os.environ["HC_TERMINAL_ID"])}
        result = subprocess.run(command, env={**os.environ, "CODEX_THREAD_ID": self.thread, **stale, **env},
                                capture_output=True, text=True, timeout=90)
        self.record(command=command[3:], code=result.returncode, out=result.stdout, err=result.stderr)
        return result

    def turn(self, text):
        turn = str(uuid4())
        report_status("working", "codex")
        self.write("event_msg", type="task_started", turn_id=turn)
        settings = json.loads(self.settings_file.read_text()) if self.settings_file.exists() else self.settings
        self.write("turn_context", approval_policy="on-request", approvals_reviewer="user",
                   sandbox_policy={"type": "workspace-write", "network_access": True}, **settings)
        self.write("response_item", type="message", role="user", content=[{"type": "input_text", "text": text}])
        self.record(message=text)
        self.respond(text)
        tokens = int((self.root / "tokens").read_text())
        self.write("event_msg", type="token_count", info={
            "last_token_usage": {"total_tokens": tokens}, "model_context_window": WINDOW})
        self.write("event_msg", type="task_complete", turn_id=turn)
        report_status("done", "codex")

    def respond(self, text):
        if text.startswith("{"):
            for command in json.loads(text)["run"]:
                self.execute(command)
        elif "handover is due" in text and (self.root / "answer-handoff").exists():
            file = self.root / f"handoff-{self.thread}.md"
            file.write_text(HANDOFF)
            self.execute([str(file) if part == "HANDOFF.md" else part for part in shlex.split(text.rsplit("\n", 1)[1])])
        elif text.startswith("You are the successor"):
            self.succeed(shlex.split(text.splitlines()[1]))

    def succeed(self, adopt):
        mode = (self.root / "successor-mode").read_text()
        if mode == "exit":
            raise SystemExit(3)
        (self.root / "successor-waiting").touch()
        while mode == "hold" and not (self.root / "successor-go").exists():
            time.sleep(0.05)
        (self.root / "tokens").write_text("10000")
        first = self.execute(adopt)
        again = self.execute(adopt)
        if first.returncode == 0 and json.loads(first.stdout)["adopted"] == "now":
            assert json.loads(again.stdout)["adopted"] == "already"
            next_action = json.loads((self.root / "next-action.json").read_text())
            self.execute(next_action)
            self.execute(next_action)  # A retry after a lost receipt.


def codex_fixture(root, arguments):
    codex = FakeCodex(root, arguments)
    report_status("idle", "codex")
    codex.record(arguments=arguments[:-1] if "--" in arguments else arguments)
    if "--" in arguments:
        tty.setraw(0)
        codex.turn(arguments[-1])
    for text in messages():
        codex.turn(text)


def claude_fixture(root, arguments):
    prompt = arguments[-1]
    if "never starts" in prompt:
        report_status("blocked", "claude-code")
        time.sleep(300)
    report_status("working", "claude-code")
    commands = [shlex.split(line) for line in prompt.splitlines() if "herdr-run.py" in line]
    finish, notify = commands
    key = finish[finish.index("finish") + 1]
    while not (root / f"{key}.go").exists():
        time.sleep(0.05)
    report = root / f"{key}.out.md"
    report.write_text(f"{key} report\n")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    values = {"OUTCOME": "passed", "REVISION": revision, "REPORT": str(report), "SUMMARY": f"{key} summary"}
    subprocess.run([values.get(part, part) for part in finish], check=True)
    (root / f"{key}.recorded").touch()
    while not (root / f"{key}.notify").exists():
        time.sleep(0.05)
    subprocess.run([values.get(part, part) for part in notify], check=True)
    report_status("done", "claude-code")
    for _ in messages():
        report_status("working", "claude-code")
        time.sleep(0.5)
        report_status("done", "claude-code")


class FixtureTest(IsolatedCoreTest):
    def setUp(self):
        super().setUp()
        for command in ("claude", "codex"):
            prefix = [sys.executable, str(Path(__file__).resolve()), "fixture", command, str(self.root)]
            executable = self.bin_path / command
            executable.write_text(f"#!/bin/sh\nexec {shlex.join(prefix)} \"$@\"\n")
            executable.chmod(0o700)
        self.repo = self.root / "example"
        self.run_command("git", "init", "--initial-branch=main", self.repo)
        self.run_command("git", "commit", "--allow-empty", "-m", "Initial revision", cwd=self.repo)
        self.workers = self.root / "workers"
        self.state = self.root / "handover"
        self.env.update(CODEX_HOME=str(self.root / "codex"), SIMURGH_HANDOVER_STATE=str(self.state),
                        FIXTURE_STALE_ID="t1")
        self.set_tokens(10_000)
        (self.root / "successor-mode").write_text("adopt")
        (self.root / "next-action.json").write_text(json.dumps(self.start_command("ENG-9-review-1")))
        self.start_core()
        # t1 is a live Codex session elsewhere that the stale inherited ID points to.
        self.decoy = self.codex(self.root)
        self.assertEqual(self.decoy, "t1")
        self.owner = self.codex(self.repo)

    # Helpers

    def set_tokens(self, count):
        (self.root / "tokens").write_text(str(count))

    def until(self, check, what, seconds=30):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            time.sleep(0.1)
        logs = {path.name: path.read_text()[-1500:] for path in self.root.glob("codex-*.jsonl")}
        self.fail(f"Timed out: {what}\n{self.coordination()}\n{json.dumps(logs, indent=1)}")

    def codex(self, cwd):
        address = self.hc("run", "--bg", "--no-parent", "--cwd", cwd, "--", self.bin_path / "codex", "--no-daemon")["address"]
        self.until(lambda: self.hc("get", address).get("reported"), "fixture Codex ready")
        return address

    def coordination(self):
        paths = list(self.state.glob("*.json"))
        return json.loads(paths[0].read_text()) if paths else {}

    def phase(self, *wanted):
        return self.until(lambda: self.coordination().get("phase") in wanted and self.coordination(), f"phase {wanted}")

    def log(self, address):
        path = self.root / f"codex-{address}.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def runs(self, address, action):
        return [entry for entry in self.log(address) if action in entry.get("command", [])]

    def tell(self, address, *commands):
        before = self.hc("get", address)["turn"]
        self.hc("send", address, json.dumps({"run": [list(map(str, command)) for command in commands]}))
        self.until(lambda: self.hc("get", address)["turn"] > before, "coordinator turn")
        return [entry for entry in self.log(address) if "command" in entry][-len(commands):]

    def arm_command(self, *extra):
        return [sys.executable, str(SCRIPTS / "herdr-handover.py"), "--hc", self.core, "arm", *extra]

    def start_command(self, key):
        spec = self.root / "spec.md"
        spec.write_text("Do the fixture task.\n")
        return [sys.executable, str(SCRIPTS / "herdr-run.py"), "--state", str(self.workers), "--hc", self.core, "start", key,
                "--worktree", str(self.repo), "--agent", "claude", "--model", "fixture", "--effort", "low",
                "--spec-file", str(spec)]

    def arm(self):
        armed, = self.tell(self.owner, self.arm_command())
        self.assertEqual(armed["code"], 0, armed["err"])
        self.assertEqual(json.loads(armed["out"])["terminal"], self.owner)
        self.phase("armed")

    def finish_worker(self, key):
        (self.root / f"{key}.go").touch()
        (self.root / f"{key}.notify").touch()

    def labelled(self, label):
        return [item["address"] for item in self.hc("ls", "--all", "--label", label)["terminals"]]

    def successors(self):
        found = []
        for item in self.hc("ls", "--all")["terminals"]:
            labels = self.hc("get", item["address"]).get("labels") or {}
            if "simurgh-coordinator" in labels:
                found.append(item["address"])
        return found

    def reach_due(self):
        """Arm, start a build, and cross the threshold while it runs."""
        self.arm()
        started, = self.tell(self.owner, self.start_command("ENG-9-build-1"))
        self.assertEqual(started["code"], 0, started["err"])
        self.set_tokens(60_000)
        refused, = self.tell(self.owner, self.start_command("ENG-9-build-1"))
        self.assertEqual(refused["code"], 0, "a repeated key returns its record")
        self.phase("due")
        return json.loads(started["out"])


class HerdrHandoverTest(FixtureTest):
    def test_transfers_once_at_a_settled_boundary_and_rearms_the_successor(self):
        self.arm()
        again, = self.tell(self.owner, self.arm_command("--model", "outdated-model", "--effort", "low"))
        self.assertEqual(json.loads(again["out"])["phase"], "armed")
        self.assertFalse([e for e in self.log(self.decoy) if "message" in e], "the stale terminal got input")
        self.assertEqual(len(self.labelled(f"simurgh-handover={next(self.state.glob('*.json')).stem}")), 1)

        worker = json.loads(self.tell(self.owner, self.start_command("ENG-9-build-1"))[0]["out"])
        self.assertEqual((worker["name"], worker["parent"]), ("eng-9-builder", self.owner))

        (self.root / "answer-handoff").touch()
        (self.root / f"settings-{self.owner}.json").write_text(json.dumps({"model": "latest-model", "effort": "medium"}))
        self.hc("keep", self.owner)
        self.set_tokens(60_000)
        held, = self.tell(self.owner, ["true"])
        self.phase("due")
        held, = self.tell(self.owner, self.start_command("ENG-9-review-1"))
        self.assertNotEqual(held["code"], 0)
        self.assertIn("Dispatch is held because handover is due", held["err"])

        # The result is durable but the worker has not sent its message.
        (self.root / "ENG-9-build-1.go").touch()
        self.until((self.root / "ENG-9-build-1.recorded").exists, "recorded result")
        time.sleep(3)
        self.assertEqual(self.coordination()["phase"], "due")
        self.assertEqual(self.successors(), [])

        (self.root / "ENG-9-build-1.notify").touch()
        state = self.until(lambda: self.coordination()["generation"] == 1 and self.coordination(), "adoption")
        successor = state["owner"]["terminal"]
        self.assertEqual(self.successors(), [successor])
        self.assertIn("ENG-9-build-1 summary", "".join(e.get("message", "") for e in self.log(self.owner)))
        self.until(lambda: len(self.runs(successor, "start")) == 2, "next action")
        self.assertEqual(len(self.labelled("simurgh-worker=ENG-9-review-1")), 1)
        review = self.runs(successor, "start")
        self.assertEqual(json.loads(review[0]["out"])["attempt"], json.loads(review[1]["out"])["attempt"])
        self.assertEqual(json.loads(review[0]["out"])["parent"], successor)
        self.assertEqual(json.loads(review[0]["out"])["name"], "eng-9-reviewer")

        briefing = json.loads(self.runs(successor, "adopt")[0]["out"])
        self.assertIn("approval-7", briefing["handoff"])
        self.assertEqual(briefing["retirement"], {"state": "closed"})
        kept, = briefing["workers"]
        self.assertEqual(Path(kept["report_copy"]).read_text(), "ENG-9-build-1 report\n")
        arguments = next(e["arguments"] for e in self.log(successor) if "arguments" in e)
        for pair in (["--model", "latest-model"], ["-c", "model_reasoning_effort=medium"], ["-a", "on-request"],
                     ["-s", "workspace-write"], ["-c", 'approvals_reviewer="user"']):
            self.assertIn(" ".join(pair), " ".join(arguments))
        self.assertIn("--no-daemon", arguments)

        self.assertNotIn(self.owner, [item["address"] for item in self.hc("ls", "--all")["terminals"]])
        self.assertEqual(self.hc("get", self.decoy)["state"], "live")
        original_thread = self.log(self.owner)[0]["thread"]
        moved = f"Coordination moved to {successor}"
        self.run_command("env", f"CODEX_THREAD_ID={original_thread}", *self.start_command("ENG-9-fix-1"), reject=moved)
        self.run_command("env", f"CODEX_THREAD_ID={original_thread}", sys.executable, SCRIPTS / "herdr-batch.py",
                         "--state", self.handed_batch(), "claim", "--issue", "ENG-9", "--worktree", self.repo, reject=moved)
        self.assertEqual(self.labelled("simurgh-worker=ENG-9-fix-1"), [])

        # Its next worker reports to the successor, which hands over in turn.
        self.set_tokens(70_000)
        self.finish_worker("ENG-9-review-1")
        (self.root / "next-action.json").write_text(json.dumps(self.start_command("ENG-9-fix-1")))
        state = self.until(lambda: self.coordination()["generation"] == 2 and self.coordination(), "second adoption")
        self.assertIn("ENG-9-review-1 summary", "".join(e.get("message", "") for e in self.log(successor)))
        self.assertNotIn("ENG-9-review-1 summary", "".join(e.get("message", "") for e in self.log(self.owner)))
        self.until(lambda: self.labelled("simurgh-worker=ENG-9-fix-1"), "second next action")
        self.assertEqual(self.successors(), [state["owner"]["terminal"]])

    def handed_batch(self):
        path = self.root / "batch.json"
        path.write_text("{}")
        return path

    def test_completion_before_notification_goes_to_the_new_owner(self):
        """A worker that sends its message late still reaches whoever coordinates."""
        worker = self.reach_due()
        record = json.loads((self.workers / "ENG-9-build-1.json").read_text())
        self.assertEqual(record["coordination"], str(next(self.state.glob("*.json"))))
        (self.root / "answer-handoff").touch()
        self.finish_worker("ENG-9-build-1")
        state = self.until(lambda: self.coordination()["generation"] == 1 and self.coordination(), "adoption")
        self.run_command(sys.executable, SCRIPTS / "herdr-run.py", "--state", self.workers, "--hc", self.core,
                         "notify", worker["key"], "late duplicate")
        successor = state["owner"]["terminal"]
        self.until(lambda: any("late duplicate" in e.get("message", "") for e in self.log(successor)), "rerouted message")
        self.assertFalse(any("late duplicate" in e.get("message", "") for e in self.log(self.owner)))

    def test_failed_successor_leaves_the_original_working_and_retry_succeeds(self):
        (self.root / "successor-mode").write_text("exit")
        (self.root / "answer-handoff").touch()
        self.reach_due()
        self.finish_worker("ENG-9-build-1")
        state = self.phase("failed")
        self.assertIn("exited before it took over", state["reason"])
        self.assertEqual((state["owner"]["terminal"], state["generation"]), (self.owner, 0))
        self.assertEqual(self.hc("get", self.owner)["state"], "live")
        self.until(lambda: any("handover failed" in e.get("message", "") for e in self.log(self.owner)), "failure notice")
        time.sleep(3)
        self.assertEqual(len(self.successors()), 1, "a failure must not relaunch by itself")
        started, = self.tell(self.owner, self.start_command("ENG-9-fix-1"))
        self.assertEqual(started["code"], 0, started["err"])
        self.finish_worker("ENG-9-fix-1")
        (self.root / "successor-mode").write_text("adopt")
        self.until(lambda: any("ENG-9-fix-1 summary" in e.get("message", "") for e in self.log(self.owner)), "fix report")
        retried, = self.tell(self.owner, self.arm_command("--retry"))
        self.assertEqual(retried["code"], 0, retried["err"])
        self.until(lambda: self.coordination()["generation"] == 1, "adoption after retry")
        self.assertEqual(len(self.successors()), 2)

    def test_late_successor_cannot_adopt_after_the_deadline(self):
        (self.root / "successor-mode").write_text("hold")
        (self.root / "answer-handoff").touch()
        self.reach_due()
        path = next(self.state.glob("*.json"))
        state = json.loads(path.read_text())
        path.write_text(json.dumps({**state, "adopt_seconds": 3}))
        self.finish_worker("ENG-9-build-1")
        self.phase("awaiting")
        state = self.phase("failed")
        self.assertIn("did not take over in time", state["reason"])
        (self.root / "successor-go").touch()
        successor, = self.successors()
        refused = self.until(lambda: self.runs(successor, "adopt"), "late adoption")[0]
        self.assertIn("no longer open", refused["err"])
        self.assertEqual(self.runs(successor, "start"), [])
        self.assertEqual(self.coordination()["owner"]["terminal"], self.owner)
        self.assertEqual(self.hc("get", successor)["state"], "live")

    def test_owner_input_after_the_handoff_cancels_that_successor(self):
        (self.root / "successor-mode").write_text("hold")
        (self.root / "answer-handoff").touch()
        self.reach_due()
        self.finish_worker("ENG-9-build-1")
        self.phase("awaiting")
        self.until((self.root / "successor-waiting").exists, "successor waiting")
        (self.root / "answer-handoff").unlink()
        self.tell(self.owner, ["true"])
        self.until(lambda: self.coordination()["phase"] in {"due", "requested"}, "cancelled attempt")
        (self.root / "successor-go").touch()
        first, = self.successors()
        refused = self.until(lambda: self.runs(first, "adopt"), "cancelled adoption")[0]
        self.assertIn("no longer open", refused["err"])
        self.assertEqual(self.runs(first, "start"), [])
        self.assertEqual(self.labelled("simurgh-worker=ENG-9-review-1"), [])

    def test_restarted_watcher_and_lost_launch_receipt_keep_one_successor(self):
        lossy = self.bin_path / "lossy-hc"
        output = f"{self.root}/hc-out.$$"
        lossy.write_text(f"#!/bin/sh\n[ \"$1\" = events ] && exec {self.core} \"$@\"\n{self.core} \"$@\" > {output}; code=$?\n"
                         "case \"$*\" in *simurgh-coordinator=*\" --model \"*) exit 1;; esac\n"
                         f"cat {output}; exit $code\n")
        lossy.chmod(0o700)
        (self.root / "answer-handoff").touch()
        command = [str(lossy) if part == self.core else part for part in self.arm_command()]
        armed, = self.tell(self.owner, command)
        self.assertEqual(armed["code"], 0, armed["err"])
        self.phase("armed")
        self.tell(self.owner, self.start_command("ENG-9-build-1"))
        os.kill(self.hc("get", self.coordination()["watcher"])["pid"], signal.SIGKILL)
        self.set_tokens(60_000)
        self.tell(self.owner, command)
        self.phase("due")
        self.finish_worker("ENG-9-build-1")
        self.until(lambda: self.coordination()["generation"] == 1, "adoption after a lost receipt")
        self.assertEqual(len(self.successors()), 1)

    def test_unarmed_dispatch_succeeds_and_wrong_identity_is_refused(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "batch.json").write_text("{}")
        missing, default, explicit = self.tell(
            self.owner, self.start_command("ENG-9-build-1"),
            [*self.start_command("ENG-9-build-1"), "--parent", self.owner],
            [*self.start_command("ENG-9-build-2"), "--unarmed", "fixture reason"])
        self.assertIn("verified coordinator terminal", missing["err"])
        self.assertEqual(default["code"], 0, default["err"])
        self.assertEqual(json.loads(default["out"])["parent"], self.owner)
        self.assertEqual(json.loads(explicit["out"])["unarmed"], "fixture reason")
        (self.state / "batch.json").unlink()
        # A terminal that does not show this session never receives its check message.
        wrong, = self.tell(self.owner, self.arm_command("--terminal", self.decoy))
        self.assertEqual(wrong["code"], 0, wrong["err"])
        self.until(lambda: [e for e in self.log(self.decoy) if "handover check" in e.get("message", "")], "check message")
        held, = self.tell(self.owner, self.start_command("ENG-9-build-3"))
        self.assertIn("handover check has not reached this session", held["err"])
        self.assertEqual(self.coordination()["phase"], "binding")

    def test_names_disambiguate_only_collisions_and_shortcuts_are_tracked(self):
        self.arm()
        one, two, other = self.tell(
            self.owner, self.start_command("SYL-163-review-1"), self.start_command("SYL-163-review-2"),
            self.start_command("handover-build"))
        names = [json.loads(entry["out"])["name"] for entry in (one, two, other)]
        self.assertEqual(names, ["syl-163-reviewer", "syl-163-reviewer-2", "example-handover-build"])
        attempts = {json.loads(entry["out"])["attempt"] for entry in (one, two, other)}
        self.assertEqual(len(attempts), 3)
        again, shortcut = self.tell(
            self.owner, self.start_command("SYL-163-review-2"),
            [sys.executable, SCRIPTS / "small-dispatch.py", "screen", "--herdr-core", self.core, "--builder", "codex", "--",
             "--state", self.workers, "--key", "SYL-164-screen-1", "--worktree", self.repo,
             "--spec-file", self.root / "spec.md"])
        self.assertEqual(json.loads(again["out"])["name"], "syl-163-reviewer-2")
        self.assertEqual(json.loads(shortcut["out"])["name"], "syl-164-reviewer")
        self.assertIn("SYL-164-screen-1", [entry["key"] for entry in self.coordination()["workers"]])


class WorkerCleanupTest(FixtureTest):
    notes = True

    def run_worker(self, *args):
        return json.loads(self.run_command(
            sys.executable, SCRIPTS / "herdr-run.py", "--state", self.workers, "--hc", self.core, *args))

    def start(self, key, *extra):
        command = self.start_command(key)
        return json.loads(self.run_command(*command, "--parent", self.owner, *extra))

    def settle(self, key):
        self.finish_worker(key)
        self.until(lambda: (self.hc("get", self.record(key)["terminal_id"])["status"] or {}).get("state") == "done", f"{key} done")

    def record(self, key):
        return json.loads((self.workers / f"{key}.json").read_text())

    def terminal_exists(self, key):
        address = self.record(key)["terminal_id"]
        return address in [item["address"] for item in self.hc("ls", "--all")["terminals"]]

    def completed(self, *keys):
        for key in keys:
            self.start(key)
            self.settle(key)

    def test_fix_startup_releases_only_what_it_replaces(self):
        self.completed("ENG-9-build-1", "ENG-9-review-1", "ENG-9-review-2", "ENG-9-review-3", "ENG-10-build-1")
        self.start("ENG-9-review-4")  # Active, with no result.
        self.run_worker("keep", "ENG-9-review-2", "--reason", "rechecks the fix")
        self.hc("send", self.record("ENG-9-review-3")["terminal_id"], "Follow up")
        self.until(lambda: self.hc("get", self.record("ENG-9-review-3")["terminal_id"])["turn"] == 2, "follow-up turn")
        reports = {key: self.record(key)["result"]["report"] for key in ("ENG-9-build-1", "ENG-9-review-1")}

        fix = self.start("ENG-9-fix-1")
        outcomes = fix["superseded"]
        self.assertEqual({key for key, outcome in outcomes.items() if outcome == "released"}, set(reports))
        self.assertEqual(outcomes["ENG-9-review-2"], "kept: rechecks the fix")
        self.assertIn("follow-up", outcomes["ENG-9-review-3"])
        self.assertIn("no recorded result", outcomes["ENG-9-review-4"])
        self.assertNotIn("ENG-10-build-1", outcomes)
        for key, report in reports.items():
            self.assertFalse(self.terminal_exists(key))
            self.assertEqual(Path(report).read_text(), f"{key} report\n")
            self.assertEqual(self.run_worker("status", key)["phase"], "released")
        for key in ("ENG-9-review-2", "ENG-9-review-3", "ENG-9-review-4", "ENG-10-build-1", "ENG-9-fix-1"):
            self.assertTrue(self.terminal_exists(key), key)

        # Collecting a later completion finishes the cleanup that was still owed.
        self.settle("ENG-9-review-4")
        self.settle("ENG-9-fix-1")
        self.run_worker("collect", "ENG-9-fix-1")
        self.assertTrue(self.terminal_exists("ENG-9-review-4"), "it reported after the fix was dispatched")

        accepted = self.run_worker("accept", "ENG-9", "--worktree", self.repo)
        self.assertEqual(accepted["kept"], ["ENG-9-review-2"])
        self.run_worker("keep", "ENG-9-review-2")
        self.assertEqual(self.run_worker("accept", "ENG-9", "--worktree", self.repo)["kept"], [])
        self.assertTrue(self.terminal_exists("ENG-10-build-1"))
        self.assertFalse(any("exited" in e.get("message", "") for e in self.log(self.owner)), "cleanup woke the coordinator")

    def test_fix_that_never_starts_releases_nothing(self):
        self.completed("ENG-9-build-1", "ENG-9-review-1")
        command = self.start_command("ENG-9-fix-1")
        (self.root / "spec.md").write_text("This one never starts.\n")
        fix = json.loads(self.run_command(*command, "--parent", self.owner, timeout=90))
        self.assertIn("startup is not confirmed", fix["superseded"]["ENG-9-fix-1"])
        self.assertTrue(self.terminal_exists("ENG-9-build-1") and self.terminal_exists("ENG-9-review-1"))
        # A fresh fix worker recovers, and only then are they released.
        replacement = self.start("ENG-9-fix-2")
        self.assertEqual(replacement["superseded"]["ENG-9-build-1"], "released")
        self.assertEqual(replacement["superseded"]["ENG-9-review-1"], "released")
        self.assertTrue(self.terminal_exists("ENG-9-fix-1"))

    def test_changed_report_blocks_release(self):
        self.completed("ENG-9-build-1")
        Path(self.record("ENG-9-build-1")["result"]["report"]).unlink()
        accepted = self.run_worker("accept", "ENG-9", "--worktree", self.repo)
        self.assertIn("missing or changed", accepted["workers"]["ENG-9-build-1"])
        self.assertTrue(self.terminal_exists("ENG-9-build-1"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["fixture"]:
        command, root, *arguments = sys.argv[2:]
        {"codex": codex_fixture, "claude": claude_fixture}[command](Path(root), arguments)
    else:
        unittest.main()
