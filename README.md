# Simurgh

Agent skills for taking an issue from the project's tracker to a merged pull request with several coding CLIs working together. Claude Code and Codex share one process: a thin coordinator sizes the issue, dispatches builders and reviewers as separate workers, and merges only after independent review and passing checks.

The name comes from the Persian mythical bird. In Attar's *Conference of the Birds*, thirty birds (*si murgh*) make the journey and find that together they are the Simurgh.

## How it works

- **The builder never reviews its own work.** Codex-built changes get a Claude reviewer, and the reverse.
- **Review scales with issue size.** Small issues get a cheap screen first. Medium issues get one reviewer. Large issues get a parallel multi-reviewer pass.
- **Reviewers report, builders fix.** After a fix, the coordinator checks each finding against the fixed revision before merging.
- **Every worker gets an explicit model and effort.** [`routing.md`](skills/delivery/routing.md) maps role and size to a model, so cheap models do cheap work.
- **The coordinator stays thin.** Workers read code, build and test. They write full reports to disk and send a short summary back, which keeps the coordinator's context small.
- **Context management.** Codex coordinators use automatic compaction. [Handover](skills/delivery/herdr.md#automatic-handover) is available for runs that need a fresh coordinator.
- **Unattended batches.** [`batch.md`](skills/delivery/batch.md) runs a queue of issues, issue-specific worktrees, with a preflight check and a verified merge gate between them.

## Contents

| Path | What it does |
|---|---|
| [`skills/delivery`](skills/delivery/SKILL.md) | Issue selection, delivery, review and closeout using the project's tracker. |
| [`skills/delivery/routing.md`](skills/delivery/routing.md) | Model and effort per role, CLI and issue size. Fallback order. |
| [`skills/delivery/herdr.md`](skills/delivery/herdr.md) | Run issues and resumable batches in Herdr Desktop. |
| [`skills/delivery/batch.md`](skills/delivery/batch.md) | Unattended multi-issue runs. |
| [`skills/delivery/wrap-up.md`](skills/delivery/wrap-up.md) | Closing a session: handoff, worktree cleanup, reporting the real end state. |
| [`skills/delivery/scripts/github-delivery.sh`](skills/delivery/scripts/github-delivery.sh) | Preflight and pinned-SHA push for a feature branch. |
| [`skills/delivery/scripts/usage.py`](skills/delivery/scripts/usage.py) | Token use per issue across Codex and Claude, read from local transcripts. |
| [`skills/progress-update`](skills/progress-update/SKILL.md) | A one-sentence summary plus a status table. |
| [`rules/sync.sh`](rules/sync.sh) | Builds the Codex `AGENTS.md` file from `~/.claude/CLAUDE.md`, so both CLIs follow the same rules. |

## Requirements

- [Claude Code](https://docs.claude.com/en/docs/claude-code) and [Codex CLI](https://github.com/openai/codex). Cross-review needs two.
- [Orca](https://github.com/stablyai/orca) with orchestration enabled (Settings, Experimental), or [Herdr Desktop and Herdr Core](https://herdr.dev/core/). Either runner can use the [batch procedure](skills/delivery/batch.md).
- Access to the project's issue tracker. The supplied PR automation uses the GitHub CLI (`gh`) and requires a GitHub remote.
- Optional, referenced by the skills: [BMAD Method](https://github.com/bmad-code-org/BMAD-METHOD) roles, pstack review skills, and [Engram](https://github.com/Gentleman-Programming/engram) memory. Without them, swap in your own review and planning skills.
- Python 3.9+ and Bash.

## Install

The skills refer to themselves at `~/.agents/skills/...`. Clone anywhere, then link:

```bash
git clone https://github.com/nicoleman0/simurgh.git ~/dev/simurgh
mkdir -p ~/.agents/skills ~/.claude/skills
ln -s ~/dev/simurgh/rules ~/.agents/rules
ln -s ~/dev/simurgh/skills/delivery ~/.agents/skills/delivery
ln -s ~/dev/simurgh/skills/progress-update ~/.agents/skills/progress-update
ln -s ~/.agents/skills/delivery ~/.claude/skills/delivery
ln -s ~/.agents/skills/progress-update ~/.claude/skills/progress-update
```

To share rules across CLIs, add a `<!-- tool-specific -->` line to `~/.claude/CLAUDE.md`. Everything above it is copied to Codex. Then run:

```bash
~/.agents/rules/sync.sh
```

## Adapting it

- **Herdr.** Open the target repository in Herdr Desktop, start a coordinator and ask it to use Simurgh's Herdr runner. Start Codex with `--no-daemon`. The [Herdr guide](skills/delivery/herdr.md) covers state setup for batches and an optional chat pane.
- **Models.** [`routing.md`](skills/delivery/routing.md) names the models I use. Replace them with what your subscriptions offer.
- **Project details.** Name the tracker and its repository or team in the project's `AGENTS.md`. Include any selection, closeout and reporting rules. Linear, GitHub Issues and Forgejo Issues can each be the project's tracker.
- **Usage.** `usage.py ABC-123` attributes sessions to an issue by the issue ID in the worktree path or the first messages, so use a project-qualified worktree name such as `simurgh-42` for a numbered issue.

## License

[MIT](LICENSE)
