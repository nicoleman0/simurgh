# Run delivery in Herdr Desktop

Use the startup and worker commands here when Herdr is the selected runner. When the owner or project also selects Simurgh, follow its [delivery and review process](SKILL.md#flow). Herdr runs the coordinator and workers in interactive terminals. An unattended batch keeps its queue, review and worker records on disk so a new coordinator can resume it.

## Start in Herdr

1. Open the target repository in a Herdr space. The desktop app uses [Herdr Core](https://herdr.dev/core/), exposed as `hc`. The Core installer usually puts `herdr-core` in `~/.local/bin`, which is the path to choose if Desktop asks for it. Switchyard's [`herdr` runner](https://github.com/nicoleman0/switchyard/blob/main/switchyard/runners/herdr.md) was for the TUI.
2. Start the coordinator with the owner's model and effort from [routing.md](routing.md). Launch Codex with `--no-daemon` so its commands run inside the Core terminal.
3. When identifying the host or dispatching work, check Core directly. Run `hc --version` and inspect `hc get "$HC_TERMINAL_ID"` when the variable is set. The terminal emulator name does not identify the runner. Verify the terminal is live and its foreground CLI, repository and conversation match this coordinator. A terminal can start in another folder. Use its foreground working directory and conversation title or screen to identify the current chat before setting the worker’s parent.
4. If the inherited ID is missing, stale or belongs to another session, inspect `hc ls --all` and `hc get ID` for live candidates. Use a uniquely verified coordinator as the explicit `herdr-run.py start --parent ID`; check the launched child's parent with `hc get CHILD`. If the match is ambiguous, ask the owner to identify the coordinator tab before dispatch. An armed Codex coordinator skips this step because its terminal is already verified.

## Pick up and dispatch

Follow the project's worktree setup if it has one. Otherwise, check the base with `git fetch origin` and create the issue's linked worktree from the agreed base. The builder, reviewer and fix worker share that issue worktree.

```sh
worktree="$(git rev-parse --show-toplevel).worktrees/eng-123"
mkdir -p "$(dirname "$worktree")"
git worktree add -b codex/eng-123 "$worktree" origin/main
```

Pass the verified coordinator terminal with `--parent ID` on each dispatch in the default compaction workflow. Give the builder and reviewer their own scope, the exact worktree, the checks and a report path. The prompt gives each worker the commands that record its result and notify the current coordinator. Tell it to stay available for follow-up. Reviewers report findings and leave edits to the builder.

The launcher disables Codex hooks for worker processes and waits for the first working status, turn or recorded result. Workers report completion through the finish and notify commands in their prompt. If startup times out, inspect the terminal named in the error and recover the same attempt.

Use these shortcuts for an attended small issue. They start tracked workers with the default route. For larger issues, or any unattended issue, use the [tracked worker commands below](#run-an-unattended-batch) and select the route from [routing.md](routing.md).

```sh
dispatch="$HOME/.agents/skills/delivery/scripts/small-dispatch.py"
"$dispatch" build --herdr-core hc --builder codex -- \
  --parent "$parent" --state "$workers" --key ENG-123-build-1 --worktree "$worktree" --spec-file "$build_spec"

# Once the build is ready for independent review, set the review spec to that revision.
"$dispatch" screen --herdr-core hc --builder codex -- \
  --parent "$parent" --state "$workers" --key ENG-123-screen-1 --worktree "$worktree" --spec-file "$review_spec"
```

Use `--builder claude` on both dispatches for a Claude build and a Codex screen. For an explicit route, such as an escalated screen or a fresh fix worker, use the appropriate row in [routing.md](routing.md) and record the reason on the issue. Start it with `herdr-run.py start`. Use the opposite CLI for independent review.

The sidebar shows a worker's issue and role, such as `eng-123-builder` or `eng-123-reviewer`. Other keys show the repository and task, such as `simurgh-handover-build`. A number is added only when a live terminal already has the name. The key and attempt label remain the worker's identity.

## Automatic handover

Codex normally compacts in the same terminal and workers keep reporting there. To opt into a fresh coordinator when context is half full, arm handover at pickup.

```sh
"$scripts/herdr-handover.py" arm
```

- **Identity.** Arming finds the one working Codex terminal in this session's folder. It ignores the inherited terminal ID. A one-time check message must then arrive in this session's own record before dispatch opens. If several terminals match, ask the owner and pass `--terminal ID`.
- **Trigger.** A local process follows Core events and reads this session's token counts. It uses no model. Dispatch is held once context reaches the threshold (`--threshold`, default 0.5).
- **Boundary.** Nothing moves until every tracked worker has a recorded result and has ended its turn. A running child terminal that is not tracked also holds the handover. Then the coordinator is asked for a handoff with its owner approvals and next action.
- **Transfer.** The successor starts with the model, effort, approval and sandbox settings recorded in the original's latest Codex turn. It takes over once with a one-time token. It is already armed. Worker messages follow the current coordinator.
- **Cleanup.** After adoption is recorded, the runner closes the original terminal if it is still idle at the handoff and its live children can outlive it. The original conversation can still be resumed from Codex history.
- **Failure.** The original stays in charge and dispatch reopens if the successor exits, misses ten minutes or cannot start. After fixing the cause, run `arm --retry`. New owner input after the handoff cancels that attempt, and one more follows with a new handoff.

State is in `~/.local/state/simurgh/handover`, or `SIMURGH_HANDOVER_STATE`. A sandboxed coordinator needs write access to it. `herdr-handover.py status` shows the phase and what it is waiting for. `--unarmed REASON` on `herdr-run.py start` dispatches without handover when arming cannot work.

To enable a coordinator that is already running, have that session run `arm` with `--workers DIR` for each existing worker state directory.

## Collect results

- Keep the terminal ID from each launch. Run `hc get ID` to confirm its state and `hc read --lines 40 ID` if startup is unclear. A launch receipt confirms the terminal exists. Check for a started turn or a worker report before treating the task as received. A trust or permission prompt needs the owner. If the launch receipt is uncertain, check `hc ls --all` before trying again.
- Follow the [coordinator idle rule](SKILL.md#coordinator). Workers notify the verified parent with `hc send`. If a blocker arrives or a finished worker has no report, inspect its state and a bounded terminal excerpt to recover the result.
- For a fix or recheck, send the existing worker its next task with `hc send --wait --timeout 45 ID "$followup_spec"`. If the send times out or delivery is unclear, read the terminal before resending. Keep the builder available through review.
- After interruption, look up the known IDs with `hc get ID` and inspect any missing receipt with `hc ls --all`. Use explicit IDs for follow-ups and recovery when the original coordinator is gone.

## Automatic pane cleanup

The runner closes worker panes it no longer needs. It reads the issue and role from the key, such as `ENG-123-fix-1`, and only touches tracked workers of the same issue, worktree and state directory.

- **When a fix starts.** Once a fix worker has visibly started, the runner releases that issue's earlier builders, reviewers and fixers.
- **What stays.** A worker stays if it is active, has no recorded result, reported `blocked`, finished after the fix was dispatched, had a follow-up after its result, has a changed or missing report, or is marked `keep`. If the fix never visibly starts, everything stays.
- **At acceptance.** `herdr-batch.py close` releases the issue's settled workers. For an issue outside a batch, run `accept` once after the merge is verified.
- **Before a follow-up.** Run `keep KEY --reason WHY` to hold a worker through a fix dispatch. Run `keep KEY` with no reason to let it go.

Recorded reports stay in the state directory. Cleanup sends no message to the coordinator.

```sh
"$scripts/herdr-run.py" --state "$workers" keep ENG-123-review-1 --reason "rechecks the fix"
"$scripts/herdr-run.py" --state "$workers" accept ENG-123 --worktree "$worktree"
```

## Close the issue

Preserve the reports and verify the merge state using the [delivery skill](SKILL.md#flow). Run `accept` and resolve anything it lists as kept. Use `herdr-run.py --state "$workers" release "$key"` only for a worker that cleanup kept and nobody needs. For one started before shortcuts were tracked, use `hc kill ID` only if it is still running, then `hc rm ID`. After work is preserved and the merged worktree is clean, use the project's cleanup or `git worktree remove "$worktree"` from the original checkout.

## Run an unattended batch

Follow the [batch procedure](batch.md) for preflight, approvals, issue transitions, hosted checks and cleanup. The batch helpers use POSIX file locks on macOS and Linux. Choose a dedicated writable state directory outside the issue worktrees. The supervisor and workers must be able to write their assigned state and report paths under their actual CLI permissions. Check both CLIs' login and folder-trust behavior before starting the queue. Stop and surface any permission prompt that needs the owner.

The batch helper verifies PRs on GitHub. Record the authorized queue in the target repository. Use the tracker's issue key or a repository issue number such as `42` for `#42`. Set `completed_status` to the exact value the project checks when reading a completed issue, such as `CLOSED` or `Done`. For numbered issues use a project-qualified worktree name such as `simurgh-42` for usage reporting. With `--merge-authority none`, open the PR and wait for its external merge before closing the issue and advancing. Choose `reviewed` only with merge authorization.

```sh
scripts="$HOME/.agents/skills/delivery/scripts"
state="${XDG_STATE_HOME:-$HOME/.local/state}/simurgh/owner-repo-batch"
batch="$state/batch.json"
workers="$state/workers"
"$scripts/herdr-batch.py" --state "$batch" init \
  --repo "$repo" --builder codex --base main --merge-authority reviewed --completed-status "$completed_status" 42 43
"$scripts/github-delivery.sh" preflight "$repo"
"$scripts/herdr-batch.py" --state "$batch" current
```

For the current issue, fetch the recorded base and make one linked issue worktree. Use a predictable branch and path. Run `current` and check `git worktree list` before creating anything on resume. Claim the checkout before launching workers. Give each dispatch a stable key such as `ENG-123-build-1` or `ENG-123-review-1`. Pass a spec file with the scope, checks and absolute report path. Specify the CLI, model and effort from the routing table. A worker records its result and checked SHA with the `finish` command supplied in its prompt, and then reports to the parent if available. A green terminal status alone is insufficient evidence.

```sh
"$scripts/herdr-batch.py" --state "$batch" claim --issue "$issue" --worktree "$worktree" &&
  "$scripts/herdr-run.py" --state "$workers" start "$key" \
    --parent "$parent" --worktree "$worktree" --agent "$agent" --model "$model" --effort "$effort" --spec-file "$spec_file"
```

After the worker sends its completion message, collect the durable result.

```sh
"$scripts/herdr-run.py" --state "$workers" collect "$key"
```

Write the initial report to the assigned temporary path, such as `/tmp/ENG-123-review-1.md`. The runner copies it into durable worker state. For a Codex worker using workspace-write, pass `--codex-state-write` if the dedicated `workers` directory is outside its configured writable roots. This adds only that directory to the Codex launch. Use the worker's existing CLI approval and sandbox profile.

Keep a build worker available for fixes. For a follow-up that needs a fresh recorded completion, use a new attempt key and include the earlier work and exact revision in the spec. Verify fixes and send them to the independent reviewer under a new review key. Use the durable result for decisions. If a launch receipt is uncertain, inspect the original key and Core terminal list before starting another attempt. After rotation, recover with `current` and the recorded keys and inspect the recorded result. Preserve any unconsumed result before releasing a worker.

From the original target checkout, record the passing review. In the issue worktree, use the returned SHA with `github-delivery.sh push`. Create or recover the PR for the saved branch and verify its head. Wait for required checks. Re-run `review-gate` with `--for-merge` immediately before `gh pr merge --match-head-commit "$reviewed_sha"`, using the repository's merge method. A changed commit requires another review. Verify the hosted merge. Check the project's acceptance criteria and close the issue according to its tracker rules. Read the issue back from the tracker. The `close` command verifies the hosted PR and compares the observed issue status with the completion status recorded at batch setup.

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

Set `observed_status` from that tracker readback, then record closeout from the original checkout.

```sh
"$scripts/herdr-batch.py" --state "$batch" close --issue "$issue" --pr "$pr" --issue-status "$observed_status"
```

### Verify the unattended path

Run the integration test with `SIMURGH_HC="$(command -v hc)" python3 skills/delivery/tests/test_herdr_e2e.py -v`. It starts a separate Core on a temporary socket. It runs two issues with real Git worktrees and a bare remote, with deterministic agent, GitHub PR and issue-tracker fixtures. Live account and hosted permissions are checked separately during batch preflight. `test_herdr_handover_e2e.py` in the same folder checks handover the same way.

## Optional chat view

The normal Herdr view is the agent's TUI. The third-party [Agent Chat mod](https://herdr.dev/mods/werlang/herdr-agent-chat/) adds a chat pane for the same Codex or Claude terminal. It reads agent transcripts and runs helper commands with your account's permissions. Herdr's gallery lists it as unreviewed. Review the [pinned source and setup](https://github.com/werlang/herdr-agent-chat/tree/f2e4c32595a7a4a49b4893b1be95e154b50d2875) if you choose to install it. With the agent terminal focused, open the chat with `herdr-app do pane.split --direction right --mod agent-chat`. Match a known exchange against the TUI before sending your first prompt, especially when two Codex sessions share a worktree.
