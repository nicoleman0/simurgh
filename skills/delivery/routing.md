# Routing

Model and effort per role and issue size. Values started from Switchyard's routing table; edit them here.

| Role | CLI | Size | Model | Effort |
|---|---|---|---|---|
| Planner / architect | claude | small | sonnet | medium |
| Planner / architect | claude | medium, large | opus | high |
| Planner / architect | codex | small | gpt-6.2-sol | medium |
| Planner / architect | codex | medium, large | gpt-6.2-sol | high |
| Builder | codex | small | gpt-6-luna | medium |
| Builder | codex | medium | gpt-6.2-sol | medium |
| Builder | codex | large | gpt-6.2-sol | high |
| Review fix | codex | small | gpt-6-luna | medium |
| Review fix | codex | medium | gpt-6.1-terra | medium |
| Review fix (escalation) | codex | unresolved technical decision | gpt-6.2-sol | medium |
| Builder | claude | small | sonnet | low |
| Builder | claude | medium | sonnet | medium |
| Builder | claude | large | opus | high |
| Reviewer | claude | small | sonnet | medium |
| Reviewer | claude | medium, large | opus | high |
| Reviewer | codex | small | gpt-6.2-sol | medium |
| Reviewer | codex | medium, large | gpt-6.2-sol | high |
| Review screen | opencode | small | opencode-go/glm-5.3-flash | n/a |
| Reviewer (fallback) | opencode | medium, large | opencode-go/qwen4-max | n/a |
| Builder (fallback) | opencode | small, medium | opencode-go/qwen4-max | n/a |
| Side task | opencode | any | opencode-go/glm-5.3 | n/a |

OpenCode runs on the OpenCode Go subscription, a separate quota from Claude and Codex. Orca can't set its effort; pass `--model` only. Go's paid models share one allowance; Qwen4 Max costs about 14 times as much per request as GLM-5.3 Flash, so keep it for the fallback rows.

- **Size**: Size by the consequence of failure and the evidence needed. A bounded change with an obvious check is `small`, including copy, labels and presentation across several components. Verify affected screens, keyboard behavior and accessible names. Use `large` for consequential changes to persisted data, permissions, recovery or release credentials, or designs with comparable risk. Use `medium` for the rest.
- Size follow-up tasks (review fixes, re-reviews, evidence) by the task, not the issue, and cap them at `medium`. A list of findings is bounded work even on a `large` issue.
- For a Codex review fix, use the review-fix rows. A specified correction with a direct check is small. A bounded correction that requires interpreting sources or reconciling behavior across cases is medium. Use the escalation row when the worker identifies a technical decision it cannot resolve. Include that decision in the handoff.
- In `bmad-code-review` for a `large` issue, only the lead reviewer uses the routing row; its parallel reviewers run on sonnet (medium).
- The owner picks the coordinator's model: Opus on Claude; `gpt-6.2-astra` or `gpt-6.2-sol` on Codex. Never Luna. If a coordinator finds itself on Luna (Codex can switch to save usage), it says so to the owner before dispatching.
- Escalate one row when a worker fails the same check twice or reports work it didn't do. For Codex review fixes the sequence is Luna, Terra, then Sol.
- Fallback order when a CLI is out of usage. Builder: Codex, then Claude, then OpenCode (`small` and `medium` only; a `large` build waits for the owner). Reviewer: whichever of Codex and Claude did not build, then OpenCode. Builder and reviewer are never the same CLI.
- Side tasks that need a worker (evidence gathering, summarizing reports, docs checks) use the OpenCode side-task row. Quick searches stay with the coordinator's own subagents on the cheapest suitable model.
