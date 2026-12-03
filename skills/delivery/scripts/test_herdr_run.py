import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("herdr_run", Path(__file__).with_name("herdr-run.py"))
herdr_run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(herdr_run)


class FakeCore:
    def __init__(self):
        self.operations = []
        self.worker = None
        self.lose_receipt = False
        self.create_worker = True

    def __call__(self, binary, command, *args, **kwargs):
        self.operations.append((command, args))
        if command == "run":
            if self.create_worker:
                labels = dict(args[index + 1].split("=", 1) for index, flag in enumerate(args) if flag == "--label")
                self.worker = {
                    "address": "t1", "name": args[args.index("--name") + 1],
                    "cwd": args[args.index("--cwd") + 1], "labels": labels, "state": "live",
                    "status": "done", "argv": args[args.index("--") + 1:],
                }
            if self.lose_receipt:
                raise herdr_run.CoreError("run", "unknown", "no valid JSON receipt")
            return self.summary()
        if command == "ls":
            return {"terminals": [self.summary()] if self.worker else []}
        if command == "get" and self.worker and args == ("t1",):
            return self.worker.copy()
        if command == "wait" and args == ("--timeout", "3", "t1"):
            return {"terminal": "t1", "reason": "status", "status": "done"}
        if command == "kill" and args == ("t1",):
            self.worker["state"] = "finished"
            return self.worker.copy()
        if command == "rm" and args == ("t1",) and self.worker["state"] == "finished":
            self.worker = None
            return {"removed": "t1"}
        raise herdr_run.CoreError(command, "not_found", "terminal missing")

    def summary(self):
        return {key: self.worker[key] for key in ("address", "name", "cwd", "state", "status")}


class TestWorkerRun(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name).resolve()
        self.worktree = folder / "worktree"
        self.worktree.mkdir()
        self.git("init", "--quiet")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "--quiet", "--allow-empty", "-m", "init")
        self.revision = self.git("rev-parse", "HEAD")
        spec_file = folder / "spec.md"
        spec_file.write_text("Review the commit.\n", encoding="utf-8")
        self.args = SimpleNamespace(worktree=self.worktree, agent="codex", model="test-model", effort="medium",
                                    spec_file=spec_file, parent=None, codex_state_write=False)
        self.report = folder / "input report.md"
        self.report.write_text("Reviewed the changes.\n", encoding="utf-8")
        self.core = FakeCore()
        self.runner = herdr_run.WorkerRun(folder / "workers", "ENG-1-review-1", "/fake/hc")
        for mock in (patch.object(herdr_run, "hc", self.core),
                     patch.object(herdr_run, "executable", return_value="/fake/codex"),
                     patch.dict(os.environ, {"HC_TERMINAL_ID": ""})):
            mock.start()
            self.addCleanup(mock.stop)

    def git(self, *args):
        call = subprocess.run(["git", "-C", str(self.worktree), *args], check=True, capture_output=True, text=True)
        return call.stdout.strip()

    def finish_args(self, **changes):
        record = json.loads(self.runner.path.read_text(encoding="utf-8"))
        args = {"outcome": "passed", "revision": self.revision, "report": self.report, "token": record["token"]}
        return SimpleNamespace(**{**args, **changes})

    def test_resolves_lost_receipt_using_core_labels_and_keeps_attempt(self):
        self.core.lose_receipt = True
        first = self.runner.start(self.args)
        again = self.runner.start(self.args)
        self.assertEqual(first, again)
        self.assertEqual(first["terminal_id"], "t1")
        self.assertEqual(first["phase"], "active")
        self.assertEqual(sum(command == "run" for command, _ in self.core.operations), 1)
        self.assertNotIn("token", first)
        self.assertNotIn("argv", first["terminal"])
        self.assertIn("--no-daemon", self.core.worker["argv"])
        self.args.model = "different-model"
        with self.assertRaisesRegex(herdr_run.RunError, "already has different inputs"):
            self.runner.start(self.args)

    def test_uncertain_launch_with_no_match_cannot_be_restarted_or_released(self):
        self.core.lose_receipt = True
        self.core.create_worker = False
        first = self.runner.start(self.args)
        again = self.runner.start(self.args)
        self.assertEqual(first, again)
        self.assertEqual(again["phase"], "starting")
        self.assertIsNone(again["terminal_id"])
        self.assertIn("no valid JSON receipt", again["launch_error"])
        self.assertEqual(sum(command == "run" for command, _ in self.core.operations), 1)
        with self.assertRaisesRegex(herdr_run.RunError, "Cannot confirm worker"):
            self.runner.release()

    def test_wait_does_not_infer_a_result(self):
        self.runner.start(self.args)
        waited = self.runner.wait(3)
        self.assertEqual(waited["wait"]["status"], "done")
        self.assertEqual(waited["phase"], "active")
        self.assertIsNone(waited["result"])

    def test_finish_only_accepts_the_launched_terminal_and_same_result(self):
        self.runner.start(self.args)
        with patch.dict(os.environ, {"HC_TERMINAL_ID": "t2"}):
            with self.assertRaisesRegex(herdr_run.RunError, "Only the live terminal"):
                self.runner.finish(self.finish_args())
        with patch.dict(os.environ, {"HC_TERMINAL_ID": "t1"}):
            with self.assertRaisesRegex(herdr_run.RunError, "token does not match"):
                self.runner.finish(self.finish_args(token="0" * 64))
            with self.assertRaisesRegex(herdr_run.RunError, "full Git SHA"):
                self.runner.finish(self.finish_args(revision=self.revision[:9]))
            recorded = self.runner.finish(self.finish_args())
            self.assertEqual(recorded, self.runner.finish(self.finish_args()))
            with self.assertRaisesRegex(herdr_run.RunError, "already recorded a different result"):
                self.runner.finish(self.finish_args(outcome="findings"))
        digest = hashlib.sha256(self.report.read_bytes()).hexdigest()
        self.report.write_text("Replaced source.\n", encoding="utf-8")
        released = self.runner.release()
        self.assertEqual(released, self.runner.release())
        self.assertEqual(released["phase"], "released")
        result = released["result"]
        self.assertEqual(result["revision"], self.revision)
        self.assertEqual(result["report_sha256"], digest)
        self.assertEqual(hashlib.sha256(Path(result["report"]).read_bytes()).hexdigest(), digest)
        self.assertEqual(self.runner.status(), released)
        Path(result["report"]).write_text("Modified snapshot.\n", encoding="utf-8")
        with self.assertRaisesRegex(herdr_run.RunError, "Recorded report is missing or changed"):
            self.runner.status()
        self.assertIsNone(self.core.worker)

    def test_release_checks_labels_even_for_a_known_address(self):
        self.runner.start(self.args)
        self.core.worker["labels"]["simurgh-attempt"] = "someone-elses-worker"
        with self.assertRaisesRegex(herdr_run.RunError, "Terminal identity does not match"):
            self.runner.release()
        self.assertFalse(any(command in {"kill", "rm"} for command, _ in self.core.operations))

    def test_codex_state_write_requires_explicit_dedicated_directory(self):
        self.args.codex_state_write = True
        self.runner.state_dir.mkdir()
        unrelated = self.runner.state_dir / "credentials.json"
        unrelated.touch()
        with self.assertRaisesRegex(herdr_run.RunError, "unexpected entry credentials.json"):
            self.runner.start(self.args)
        unrelated.unlink()
        self.runner.start(self.args)
        command = self.core.worker["argv"]
        self.assertEqual(command[command.index("--add-dir") + 1], str(self.runner.state_dir))
        self.args.codex_state_write = False
        with self.assertRaisesRegex(herdr_run.RunError, "already has different inputs"):
            self.runner.start(self.args)


if __name__ == "__main__":
    unittest.main()
