---
name: delivery
description: How tracked work moves from a Linear issue to a merged PR, with BMAD roles, Herdr or Orca workers, cross-CLI review and Engram memory. Use when starting, building, reviewing or shipping tracked work, coordinating its workers, or wrapping up its session and worktree to start fresh. Skip for quick questions and one-off edits.
---

# Delivery

The project's `AGENTS.md` holds what is specific to it: Linear team and templates, product docs, verify skills, where to start. This skill holds the process. If they disagree, the project file wins.

For multi-issue runs, use the [unattended batch procedure](batch.md).

## Runner selection

Use Linear directly to browse the backlog or recommend an issue. When work needs a worktree or worker, use the owner's explicit choice for this task, then their configured default. If neither is set, ask which runner to use.

For Herdr Desktop, follow the [Herdr guide](herdr.md). For Orca, follow the Orca instructions below. Load only the selected runner's skills. Both runners use the same issue, review and merge gates.

## Sources of truth

- **Linear**: scope, priority and work state. Codex uses its Linear plugin. In an Orca run, agents can also use `orca linear` with the `orca-linear` skill.
- **BMAD artifacts** (`_bmad-output/`): PRDs, architecture, epics and stories, when the project uses BMAD.
- **Engram**: durable decisions and findings that are costly to rediscover. Save conclusions, not events.

## Linear structure

- Use finite outcome Projects with a clear completion boundary. Don't create a Project for each small fix.
- Use labels for enduring areas and the team backlog for unselected ideas.
- Use milestones for usable increments. Give each a completion criterion and contributing issues; dates are optional. Don't impose a research/backend/frontend/test waterfall.
- Every issue states its user outcome and exclusions, source context and real prerequisites, ownership boundary, and acceptance criteria/checks.
- Add blockers only for concrete technical prerequisites. Don't invent cross-Project blockers.
- Use the project's Linear templates when its `AGENTS.md` names them.

## Statuses

- **Backlog**: captured, not picked up.
- **Todo**: ready, authorized, bounded and unblocked.
- **In Progress**: claimed.
- **In Review**: reviewable results and checks exist (a PR for code).
- **Done**: acceptance criteria met, implementation merged.

## Flow

1. **Pick up.** Take a Todo issue that meets the issue rules above; if not, refine it first (`bmad-agent-pm` or `bmad-spec`). Size it `small`, `medium` or `large` and say which. Move it to In Progress and record the chat and worktree on the issue. A Codex coordinator in Herdr arms [automatic handover](herdr.md#automatic-handover) now, before its first dispatch. Unless the owner already said, ask which CLIs (Codex and Claude) have usage headroom.
2. **Design**, only when interfaces or ownership are unclear: `bmad-agent-architect`, `pstack-architect`. Skip for small fixes.
3. **Build** in the issue's own worktree, using a worker from the selected runner. For Orca, create it with `orca worktree create --linear-issue <ID>`. Use `bmad-agent-dev` / `bmad-build` to build the smallest useful end-to-end slice. Use `pstack-tdd` only when asked or when there is an obvious cheap test target.
4. **Review** with the other CLI. Codex-built work gets a Claude reviewer, and the reverse. If the independent reviewer is unavailable, hold the review until capacity returns. Start a reviewer in the selected runner. For Orca, use the `orchestration` skill. The reviewer reports findings and the builder fixes them.
   - `small`: a screen first, using the other CLI’s small reviewer row. It reads the diff against the acceptance criteria and reports findings or "clean". Start the full `medium` review only when it reports findings or doubts.
   - `medium`: one reviewer, no subagents. It uses `pstack-interrogate` and checks the diff against the issue's acceptance criteria, plus `pstack-blast-radius` for risky diffs.
   - `large`: the full `bmad-code-review`. Its parallel reviewers run on sonnet; only the lead uses the routing model.
   - Before handing back a review fix, the fix worker runs the project lint checks that apply to the changed code and exercises each failure path the fix adds or changes. Report the commands, revision and results, including any path that could not be tested and why.
   - After a fix, the coordinator checks each finding against the fixed revision using the original reproduction or another direct check. A passing regression test, a wording check against its source, or a clean lint run usually closes the corresponding finding.
   - For an issue of any size, bring back an independent reviewer when the fix changes a consequential mechanism (for example, which records a deletion query selects) or the available evidence leaves the outcome uncertain. Route this as a focused `medium` review. Give the reviewer the findings, the diff since review, the check results and the remaining question. Required CI must pass before merge.
5. **Verify** with the project's verify skills. Report what ran, what passed, and what was not verified.
6. **Ship.** After review and checks: commit with the owner's Git identity, push a feature branch, open a PR, move the issue to In Review. Use ordinary Git and gh access first. The delivery request covers the feature-branch push and PR. Explicit merge authority given at pickup carries through independent review and passing checks.
7. **Close out.** Run `~/.agents/skills/delivery/scripts/usage.py <ISSUE-ID>` and add its totals to the issue in one comment. Save durable decisions to Engram. After work ships (merged, published or deployed), post one Linear project update: outcomes, evidence, limits, next steps, links. Batch related work; no per-commit or pre-merge updates.

### Small-issue evaluation

For the next ten completed small issues across projects, use the existing closeout reports to evaluate this route. Record size and any escalation reason, session count, fresh input and output by provider, pickup-to-merge time, review findings, later regressions and owner interventions. Count shared supervisor usage once. Compare with recent small issues of similar scope. Keep issue-level usage and private project details in the local evaluation log.

## Session wrap-up

When the user asks to wrap up, clean up the issue worktree, or start fresh, follow [wrap-up.md](wrap-up.md). This can finish the local session while a PR is still awaiting auto-merge. Keep that distinction explicit.

## Roles

| Role | Default CLI | Skills |
|---|---|---|
| Coordinator | the one talking to the owner | this skill, plus `orchestration` for Orca |
| PM / spec | either | `bmad-agent-pm`, `bmad-spec`, `bmad-create-epics-and-stories` |
| Architect | either | `bmad-agent-architect`, `pstack-architect` |
| Builder | Codex or Claude | `bmad-agent-dev`, `bmad-build`, `pstack-tdd` |
| Reviewer | the CLI that did not build | `pstack-interrogate`, `pstack-blast-radius`; `bmad-code-review` for `large` |

## Coordinator

- Keep the coordinator thin. It sizes, dispatches, integrates and reports. Workers read the code, build and test.
- Builders, reviewers and fix workers run in the selected runner. The coordinator's own subagents are only for read-only side tasks: searching and summarizing.
- Don't read full diffs, review files or evidence, and don't run analysis in the coordinator. Give that to a worker and read its summary.
- Write every task spec with: objective; inputs (branch, issue, files, prior findings); boundaries (what not to touch, no subagents unless told); checks to run; output. Short specs lead workers to redo each other's work.
- Every worker writes its full report to the assigned path and sends at most 10 lines with its outcome, checked revision, findings by severity, check results and report path. Use Orca's `worker_done` or record the result with `herdr-run.py finish` before sending the summary to the Herdr parent. The coordinator reads the summary and opens the report only for a finding it must decide on.
- Pass the exact verification command, revision, inputs and a short result to the reviewer. Link the full report for targeted checks. Keep repeated transcripts and CI logs outside prompts. Batch independent reads and run repeated measurements or historical replays in one command that returns a compact summary. Load full output on discrepancies.
- For a small issue, the current chat coordinates the builder and independent screen directly in the issue worktree. Delegate coordination when sustained supervision, concurrent batch progress or another execution environment warrants it. Give each delegated coordinator one issue.
- On every runner, confirm dispatch once, then end the coordinator turn. Resume on the worker's completion or blocker message, an owner request, or recovery after interruption. Never poll a working builder or reviewer for progress, including through shell loops, timed waits, session polls or repeated screen reads. On wake, collect the recorded result. See [Herdr recovery](herdr.md#collect-results) for missing receipts.
- When a message or a refused dispatch says handover is due, follow its instructions and end the turn. After a handover, the original coordinator does not dispatch, merge, release or send follow-ups.
- Confirm every dispatch started. If Orca reports `start_unknown`, read the worker's terminal, then resend once or start a fresh worker. Never end the turn on an unconfirmed dispatch.
- Keep the builder available through review. For a bounded fix on the same change, use the runner's follow-up command and pass the finding, revision and failing check. Start a fresh worker when context is lost, the same check fails twice, the scope changes or the dispatch cannot resume. In Herdr, the runner [closes settled panes](herdr.md#automatic-pane-cleanup); mark a worker `keep` before dispatching a fix if it has a follow-up. In Orca, release settled workers once their follow-ups are resolved.

## Models and effort

Every worker or subagent gets a model and effort from [routing.md](routing.md), chosen by role and size: the issue's size for the build, the task's own size for follow-ups. Never start one on the CLI's default. The owner can override any row in the session.

### Dispatching a small issue in Orca

Use `scripts/small-dispatch.py` for small-issue builder, screen and coordinator starts, including in batches. Pass the Orca executable resolved by the installed Orca skill. The helper reads the default model and effort from the routing table. For example:

```sh
~/.agents/skills/delivery/scripts/small-dispatch.py build --orca "$orca_cli" -- --run "$run_id" --worktree "$worktree" --spec "$build_spec"
~/.agents/skills/delivery/scripts/small-dispatch.py screen --orca "$orca_cli" -- --run "$run_id" --worktree "$worktree" --spec "$review_spec"
```

Select a Claude builder with `--builder claude`. For a full review, delegated coordinator, fallback or owner-selected override, record a one-line reason in the issue and pass it with `--reason`, followed by the explicit Orca route after `--`. The existing CLI selection and independent review rules apply.

## Cross-CLI review with Orca

Orca's usage view warns at 80%. Enable orchestration in Orca under Settings, Experimental. `--effort` requires `--model`.

```bash
orca orchestration run-create --objective "<ISSUE-ID>: review"
orca orchestration task-create --spec "Review branch <branch> for <ISSUE-ID> against these acceptance criteria: <criteria>. Use pstack-interrogate. Do not start subagents. Report findings only."
# large: "... Use bmad-code-review. Start its parallel reviewers with model sonnet, effort medium. Report findings only." --task-title "<ISSUE-ID> review"
orca orchestration worker-start --task <taskId> --worktree current --agent claude --model <routing model> --effort <routing effort>
```

End the turn after starting the worker. On wake, run `orca orchestration check --run <runId>` and handle every message.

## Limits

- Keep few issues in Todo and normally 1 or 2 In Progress.
- Priorities are guidance. Features need not wait for feedback or rollout.
