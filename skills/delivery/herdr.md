# Run delivery in Herdr Desktop

Follow the [delivery skill](SKILL.md#flow) for issue state, reviewer independence, verification and merge authority. Herdr runs the coordinator and workers in interactive terminals. An unattended batch keeps its queue, review and worker records on disk so a new coordinator can resume it.

## Start in Herdr

1. Open the target repository in a Herdr space. The desktop app uses [Herdr Core](https://herdr.dev/core/), exposed as `hc`. The Core installer usually puts `herdr-core` in `~/.local/bin`, which is the path to choose if Desktop asks for it. Switchyard's [`herdr` runner](https://github.com/nicoleman0/switchyard/blob/main/switchyard/runners/herdr.md) was for the TUI.
2. Start the coordinator with the owner's model and effort from [routing.md](routing.md). Launch Codex with `--no-daemon` so its commands run inside the Core terminal. Ask the coordinator to use the Herdr runner for the issue.
3. When identifying the host or dispatching work, check Core directly. Run `hc --version` and inspect `hc get "$HC_TERMINAL_ID"` when the variable is set. The terminal emulator name does not identify the runner. Verify the terminal is live and its foreground CLI, repository and conversation match this coordinator.
4. If the inherited ID is missing, stale or belongs to another session, inspect `hc ls --all` and `hc get ID` for live candidates. Use a uniquely verified coordinator as the explicit `herdr-run.py start --parent ID`; check the launched child's parent with `hc get CHILD`. If the match is ambiguous, ask the owner to identify the coordinator tab before dispatch.

## Pick up and dispatch

Follow the project's worktree setup if it has one. Otherwise, check the base with `git fetch origin` and create the issue's linked worktree from the agreed base. The builder, reviewer and fix worker share that issue worktree.

```sh
worktree="$(git rev-parse --show-toplevel).worktrees/eng-123"
mkdir -p "$(dirname "$worktree")"
git worktree add -b codex/eng-123 "$worktree" origin/main
```

Give the builder and reviewer their own scope, the exact worktree, the checks and a report path. Tell each worker to report using `hc send <coordinator-id> "<summary>"` and to stay available for follow-up. Include the checked revision and report path in the summary. Reviewers report findings and leave edits to the builder.

Use these shortcuts for an attended small issue. For larger issues, or any unattended issue, use the [tracked worker commands below](#run-an-unattended-batch) and select the route from [routing.md](routing.md).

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

Preserve the reports and verify the merge state using the [delivery skill](SKILL.md#flow). For a tracked worker use `herdr-run.py --state "$workers" release "$key"`. For a shortcut worker, use `hc kill ID` only if it is still running, then `hc rm ID`. After work is preserved and the merged worktree is clean, use the project's cleanup or `git worktree remove "$worktree"` from the original checkout.

## Run an unattended batch

Follow the [batch procedure](batch.md) for preflight, approvals, issue transitions, hosted checks and cleanup. The batch helpers use POSIX file locks on macOS and Linux. Choose a dedicated writable state directory outside the issue worktrees. The supervisor and workers must be able to write their assigned state and report paths under their actual CLI permissions. Check both CLIs' login and folder-trust behavior before starting the queue. Stop and surface any permission prompt that needs the owner.

From the target repository, record the authorized queue once. With `--merge-authority none`, open the PR and wait for its external merge before closing the issue and advancing. Choose `reviewed` only with merge authorization.

```sh
scripts="$HOME/.agents/skills/delivery/scripts"
state="${XDG_STATE_HOME:-$HOME/.local/state}/simurgh/owner-repo-batch"
batch="$state/batch.json"
workers="$state/workers"
"$scripts/herdr-batch.py" --state "$batch" init \
  --repo "$repo" --builder codex --base main --merge-authority reviewed ENG-123 ENG-124
"$scripts/github-delivery.sh" preflight "$repo"
"$scripts/herdr-batch.py" --state "$batch" current
```

For the current issue, fetch the recorded base and make one linked issue worktree. Use a predictable branch and path. Run `current` and check `git worktree list` before creating anything on resume. Claim the checkout before launching workers. Give each dispatch a stable key such as `ENG-123-build-1` or `ENG-123-review-1`. Pass a spec file with the scope, checks and absolute report path. Specify the CLI, model and effort from the routing table. A worker records its result and checked SHA with the `finish` command supplied in its prompt, and then reports to the parent if available. A green terminal status alone is insufficient evidence.

```sh
"$scripts/herdr-batch.py" --state "$batch" claim --issue "$issue" --worktree "$worktree" &&
  "$scripts/herdr-run.py" --state "$workers" start "$key" \
    --worktree "$worktree" --agent "$agent" --model "$model" --effort "$effort" --spec-file "$spec_file"
```

Once the launch returns a terminal, collect the durable result.

```sh
"$scripts/herdr-run.py" --state "$workers" wait "$key" --timeout 45
"$scripts/herdr-run.py" --state "$workers" status "$key"
```

Write the initial report to the assigned temporary path, such as `/tmp/ENG-123-review-1.md`. The runner copies it into durable worker state. For a Codex worker using workspace-write, pass `--codex-state-write` if the dedicated `workers` directory is outside its configured writable roots. This adds only that directory to the Codex launch. Use the worker's existing CLI approval and sandbox profile.

Keep a build worker available for fixes. For a follow-up that needs a fresh recorded completion, use a new attempt key and include the earlier work and exact revision in the spec. Verify fixes and send them to the independent reviewer under a new review key. With running children, `hc wait --children any --timeout 45` can return on a worker event. Use the durable result for decisions. If a launch receipt is uncertain, inspect the original key and Core terminal list before starting another attempt. After rotation, recover with `current` and the recorded keys and use direct waits. Preserve any unconsumed result before releasing a worker.

From the original target checkout, record the passing review. In the issue worktree, use the returned SHA with `github-delivery.sh push`. Create or recover the PR for the saved branch and verify its head. Wait for required checks. Re-run `review-gate` with `--for-merge` immediately before `gh pr merge --match-head-commit "$reviewed_sha"`, using the repository's merge method. A changed commit requires another review. Verify the hosted PR is merged before moving the Linear issue to Done. Read the issue back from Linear, then record closeout. The `close` command verifies the hosted PR and records the Linear status you observed before it advances the queue.

```sh
reviewed_sha=$("$scripts/herdr-batch.py" --state "$batch" review-gate --issue "$issue" \
  --worktree "$worktree" --run-state "$workers" --review-key "$review_key") &&
  (cd "$worktree" && "$scripts/github-delivery.sh" push "$repo" "$branch" "$reviewed_sha")
```

Once the PR is open, set `merge_method` to the repository's merge flag, such as `--squash`.

```sh
gh pr checks --repo "$repo" "$pr" --required --watch &&
  reviewed_sha=$("$scripts/herdr-batch.py" --state "$batch" review-gate --issue "$issue" \
    --worktree "$worktree" --run-state "$workers" --review-key "$review_key" --for-merge) &&
  gh pr merge --repo "$repo" "$pr" "$merge_method" --match-head-commit "$reviewed_sha"
```

After verifying Done in Linear, record closeout from the original checkout.

```sh
"$scripts/herdr-batch.py" --state "$batch" close --issue "$issue" --pr "$pr" --issue-status Done
```

### Verify the unattended path

Run the integration test with `SIMURGH_HC="$(command -v hc)" python3 skills/delivery/tests/test_herdr_e2e.py -v`. It starts a separate Core on a temporary socket. It runs two issues with real Git worktrees and a bare remote, with deterministic agent, GitHub and Linear fixtures. Live account and hosted permissions are checked separately during batch preflight.

## Optional chat view

The normal Herdr view is the agent's TUI. The third-party [Agent Chat mod](https://herdr.dev/mods/werlang/herdr-agent-chat/) adds a chat pane for the same Codex or Claude terminal. It reads agent transcripts and runs helper commands with your account's permissions. Herdr's gallery lists it as unreviewed. Review the [pinned source and setup](https://github.com/werlang/herdr-agent-chat/tree/f2e4c32595a7a4a49b4893b1be95e154b50d2875) if you choose to install it. With the agent terminal focused, open the chat with `herdr-app do pane.split --direction right --mod agent-chat`. Match a known exchange against the TUI before sending your first prompt, especially when two Codex sessions share a worktree.
