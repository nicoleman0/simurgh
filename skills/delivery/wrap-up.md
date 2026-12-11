# Wrap up a delivery session

Use this when the user asks to finish the session, clean up its worktree, or start fresh. A cleanup request authorizes removing the identified issue worktree once its work is preserved. It does not authorize merging, discarding unpublished changes, or stopping unrelated work.

## Establish current state

- Read the PR's live head, checks, merge state and auto-merge setting. Compare the worktree HEAD with the pushed branch; inspect tracked, untracked and ignored task artifacts.
- For an Orca issue, inspect its Run and workers. Use the installed `orca-cli` and `orchestration` guides for the current command syntax and recovery rules.
- For a Herdr issue, inspect the recorded worker keys with `herdr-run.py status` and use the [Herdr cleanup steps](herdr.md#close-the-issue) for terminal and worktree cleanup. Record the batch and worker state paths, the keys and the worktree path in the handoff. Never close a coordinator's terminal while `herdr-handover.py status` shows its handover in progress.
- If work is still active, determine whether it should continue or the user requested cancellation. Never infer that an idle or unobservable worker has stopped. Resolve ownership before removing its workspace.

## Preserve the handoff

Before deleting a worktree or clearing a chat, save a concise handoff outside that worktree. Prefer the main checkout's local `.codex/handoffs/<issue>/` directory, leaving it untracked; use another durable user-owned location if that checkout is also being removed.

Record the issue and PR links, branch and full commit IDs, approvals and exclusions, review verdict and deferred issue IDs, exact verification results and limits, and remaining actions. Include Run/Dispatch IDs when coordination remains relevant. Copy useful ignored specs, review reports and evidence out of the worktree; temporary paths alone are not a durable handoff. Save a session summary to Engram when available, but keep the file handoff usable without memory access.

Do not promise that a cleared chat will reconnect to Orca. State what a fresh session must read and how to check or recover the existing Run using the current orchestration guide.

## Close local resources

- Release completed task workers. In Herdr, `herdr-run.py accept` does this for an issue. For cancellation explicitly requested by the user, stop the exact dispatch and confirm the result before release. Follow receipts; preserve unresolved or user-owned sessions.
- Remove the identified clean, fully pushed worktree through the selected runner's cleanup steps. If unpublished or unrelated files remain, preserve them or ask about those specific files. Do not force removal to bypass uncertainty.
- Keep the remote branch while the PR is open. Delete local branches only through safe merged-branch handling; squash merges may require retaining them. Do not reset or erase orchestration history.
- Fetch and fast-forward the main checkout when safe. Preserve unrelated changes and untracked files; do not stash, reset or resolve unrelated conflicts just to make it look clean.

## Report the actual endpoint

- **Merged:** verify the merge commit and relevant checks, check the project's completion criteria, reconcile the issue in its tracker, and post a delivery update if the project calls for one. Publication and deployment remain separate.
- **Open or auto-merge pending:** keep the issue open for review according to the project's rules. Preserve the branch and auto-merge setting. Record outstanding checks and the post-merge bookkeeping in the handoff. Do not wait indefinitely or claim an autonomous monitor exists unless one was actually established.
- **Blocked or unfinished:** preserve resumable work, report the specific blocker, and identify the next action. Do not call the issue complete.

End with the PR state, what was removed or retained, the handoff location, and anything still needed. Avoid repeating the implementation history.
