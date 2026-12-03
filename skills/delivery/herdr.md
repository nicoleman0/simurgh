# Run a small issue in Herdr Desktop

Use this runner when the owner wants to try an attended small issue in Herdr Desktop. Follow the [delivery skill](SKILL.md#flow) for issue state, reviewer independence, verification and merge authority. [Unattended batches](batch.md) use Orca.

## Start in Herdr

1. Open the target repository in a Herdr space. The desktop app uses [Herdr Core](https://herdr.dev/core/), exposed as `hc`. The Core installer usually puts `herdr-core` in `~/.local/bin`, which is the path to choose if Desktop asks for it. Switchyard's [`herdr` runner](https://github.com/nicoleman0/switchyard/blob/main/switchyard/runners/herdr.md) was for the TUI.
2. Start the coordinator with the owner's model and effort from [routing.md](routing.md). Launch Codex with `--no-daemon` so its commands run inside the Core terminal. Ask the coordinator to use the Herdr runner for the issue.
3. From the coordinator's shell tool, run `hc --version` and `hc get "$HC_TERMINAL_ID"`. Use the `hc` path from the coordinator's `PATH` or the absolute path to `herdr-core`. If `HC_TERMINAL_ID` is missing from the tool environment, start the coordinator in a Core terminal before dispatching. See `hc --skill` for the installed version's command reference. The commands below were checked with Core 0.1.23.

## Pick up and dispatch

Follow the project's worktree setup if it has one. Otherwise, check the base with `git fetch origin` and create the issue's linked worktree from the agreed base. The builder, reviewer and fix worker share that issue worktree.

```sh
worktree="$(git rev-parse --show-toplevel).worktrees/eng-123"
mkdir -p "$(dirname "$worktree")"
git worktree add -b codex/eng-123 "$worktree" origin/main
```

Give the builder and reviewer their own scope, the exact worktree, the checks and a report path. Tell each worker to report using `hc send <coordinator-id> "<summary>"` and to stay available for follow-up. Include the checked revision and report path in the summary. Reviewers report findings and leave edits to the builder.

```sh
dispatch="$HOME/.agents/skills/delivery/scripts/small-dispatch.py"
"$dispatch" build --herdr-core hc --builder codex -- \
  --name build-eng-123 --worktree "$worktree" --spec "$build_spec"

# Once the build is ready for independent review, set the review spec to that revision.
"$dispatch" screen --herdr-core hc --builder codex -- \
  --name screen-eng-123 --worktree "$worktree" --spec "$review_spec"
```

Use `--builder claude` on both dispatches for a Claude build and a Codex screen. For an explicit route, such as an escalated screen or a fresh fix worker, use the appropriate row in [routing.md](routing.md) and record the reason on the issue. Start it directly with `hc run --bg --json --name NAME --cwd "$worktree" --` followed by the interactive CLI and its prompt. For Codex use `codex --no-daemon --model "$model" -c "model_reasoning_effort=$effort" -- "$spec"`. For Claude use `claude --model "$model" --effort "$effort" -- "$spec"`. Use the opposite CLI for independent review.

## Collect results

- Keep the terminal ID from each launch. Run `hc get ID` to confirm its state and `hc read --lines 40 ID` if startup is unclear. A launch receipt confirms the terminal exists. Check for a started turn or a worker report before treating the task as received. A trust or permission prompt needs the owner. If the launch receipt is uncertain, check `hc ls --all` before trying again.
- Open a worker from the Agents sidebar. `hc wait ID --timeout 45` is a bounded check-in for a specific worker. `hc wait --children any --timeout 45` also returns on a new child event or a message. On timeout the worker may still be working. For an idle, blocked or finished worker without a report, use `hc get ID` and `hc read --lines 40 ID` to see what happened. Require the report and check results before moving on.
- For a fix or recheck, send the existing worker its next task with `hc send --wait --timeout 45 ID "$followup_spec"`. If the send times out or delivery is unclear, read the terminal before resending. Keep the builder available through review.
- After interruption, look up the known IDs with `hc get ID` and inspect any missing receipt with `hc ls --all`. Use explicit IDs for follow-ups and waits when the original coordinator is gone.

## Close the issue

Preserve the reports and verify the merge state using the [delivery skill](SKILL.md#flow). After each worker is settled, end its exact terminal with `hc kill ID`, then remove the finished record with `hc rm ID`. If it already exited, use `hc rm ID` directly. After all work is preserved and the merged worktree is clean, use the project's cleanup or `git worktree remove "$worktree"` from the original checkout.
