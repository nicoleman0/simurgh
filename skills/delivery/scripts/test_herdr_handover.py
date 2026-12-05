import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("herdr_handover", Path(__file__).with_name("herdr-handover.py"))
herdr_handover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(herdr_handover)
RunError = herdr_handover.RunError
THREAD = "01a23d29-e824-7863-a71d-80e676f803e4"


class SessionRecordTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        folder = self.home / "sessions" / "2026" / "01" / "01"
        folder.mkdir(parents=True)
        self.rollout = folder / f"rollout-2026-01-01T00-00-00-{THREAD}.jsonl"

    def write(self, *entries):
        self.rollout.write_text("".join(json.dumps({"type": kind, "payload": payload}) + "\n" for kind, payload in entries))

    def meta(self, **changes):
        return "session_meta", {"id": THREAD, "cwd": "/repo", "source": "cli", **changes}

    def tokens(self, used, window=100):
        return "event_msg", {"type": "token_count", "info": {
            "last_token_usage": {"total_tokens": used}, "total_token_usage": {"total_tokens": 10 ** 6},
            "model_context_window": window}}

    def turn(self, kind, name):
        return "event_msg", {"type": kind, "turn_id": name}

    def test_usage_is_the_newest_count_even_after_compaction_and_large_lines(self):
        filler = "response_item", {"type": "message", "role": "assistant", "content": [{"text": "x" * 200_000}]}
        self.write(self.meta(), self.tokens(80), self.tokens(20), filler,
                   ("event_msg", {"type": "token_count", "info": None}))
        self.assertEqual(herdr_handover.context_usage(self.rollout), 0.2)
        with self.rollout.open("a") as output:
            output.write('{"type": "event_msg", "payl')  # Codex is still writing this line.
        self.assertEqual(herdr_handover.context_usage(self.rollout), 0.2)

    def test_last_turn_reports_whether_it_ended(self):
        self.write(self.meta(), self.turn("task_started", "a"), self.turn("task_complete", "a"), self.turn("task_started", "b"))
        self.assertEqual(herdr_handover.last_turn(self.rollout), ("b", False))
        self.write(self.meta(), self.turn("task_started", "b"), self.turn("turn_aborted", "b"))
        self.assertEqual(herdr_handover.last_turn(self.rollout), ("b", True))

    def test_only_user_messages_prove_delivery(self):
        output = "response_item", {"type": "function_call_output", "output": "nonce-1"}
        self.write(self.meta(), output)
        self.assertFalse(herdr_handover.received(self.rollout, "nonce-1"))
        self.write(self.meta(), output, ("response_item", {"type": "message", "role": "user", "content": [{"text": "nonce-1"}]}))
        self.assertTrue(herdr_handover.received(self.rollout, "nonce-1"))

    def test_session_must_be_one_top_level_record(self):
        self.write(self.meta())
        self.assertEqual(herdr_handover.find_rollout(self.home, THREAD), (self.rollout, "/repo"))
        self.write(self.meta(source={"subagent": {"other": "guardian"}}))
        with self.assertRaisesRegex(RunError, "subagent"):
            herdr_handover.find_rollout(self.home, THREAD)
        with self.assertRaisesRegex(RunError, "missing or malformed"):
            herdr_handover.find_rollout(self.home, "*")

    def test_successor_permissions_copy_the_latest_settings_or_stop(self):
        def context(**changes):
            return "turn_context", {"approval_policy": "on-request", "approvals_reviewer": "user",
                                    "sandbox_policy": {"type": "read-only"}, **changes}
        self.write(self.meta(), context(approval_policy="never"), context())
        self.assertEqual(herdr_handover.permission_flags(herdr_handover.latest_context(self.rollout)),
                         ["-a", "on-request", "-s", "read-only", "-c", 'approvals_reviewer="user"'])
        self.write(self.meta(), context(approval_policy={"granular": {}}))
        with self.assertRaisesRegex(RunError, "Cannot reproduce"):
            herdr_handover.permission_flags(herdr_handover.latest_context(self.rollout))

    def test_successor_model_and_effort_come_from_the_latest_turn(self):
        self.write(self.meta(), ("turn_context", {"model": "gpt-6.2-sol", "effort": "high"}),
                   ("turn_context", {"model": "gpt-6.2-astra", "effort": "medium"}))
        self.assertEqual(herdr_handover.model_flags(herdr_handover.latest_context(self.rollout)),
                         ["--model", "gpt-6.2-astra", "-c", "model_reasoning_effort=medium"])
        with self.assertRaisesRegex(RunError, "current model and effort"):
            herdr_handover.model_flags({"model": "gpt-6.2-astra"})

    def test_handoff_needs_every_section_and_no_credentials(self):
        handover = herdr_handover.Handover(self.home, "hc", self.home, "name")
        file = self.home / "handoff.md"
        complete = "".join(f"## {name}\nNone.\n\n" for name in herdr_handover.SECTIONS)
        file.write_text(complete.replace("## Owner approvals\nNone.\n", "## Owner approvals\n"))
        with self.assertRaisesRegex(RunError, "## Owner approvals"):
            handover.handoff(file, THREAD)
        file.write_text(complete + "ghp_" + "a" * 36)
        with self.assertRaisesRegex(RunError, "credential"):
            handover.handoff(file, THREAD)


if __name__ == "__main__":
    unittest.main()
