#!/usr/bin/env bash
# Run from the issue worktree. Pass the GitHub repository named in the batch.
set -euo pipefail

die() { echo "$*" >&2; exit 1; }
[[ $# -ge 2 ]] || die "Usage: github-delivery.sh preflight OWNER/REPO | push OWNER/REPO BRANCH REVIEWED_SHA"
action=$1
repo=$2
[[ $repo =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "Expected a GitHub OWNER/REPO."
case "$action:$#" in preflight:2|push:4) ;; *) die "Expected preflight OWNER/REPO or push OWNER/REPO BRANCH REVIEWED_SHA." ;; esac

# Multiple push URLs or a different push destination need an explicit decision.
target=$(git remote get-url --push --all origin)
case "${target%.git}" in
  "https://github.com/$repo"|"git@github.com:$repo"|"ssh://git@github.com/$repo") ;;
  *) die "The origin push destination differs from the authorized GitHub repository." ;;
esac
export GIT_TERMINAL_PROMPT=0 GH_PROMPT_DISABLED=1 GIT_SSH_COMMAND='ssh -o BatchMode=yes'
default_branch=$(gh api "repos/$repo" --jq 'select(.permissions.push == true) | .default_branch')
[[ -n $default_branch ]] || die "The gh credential lacks push access to $repo."
git ls-remote --exit-code "$target" "refs/heads/$default_branch" >/dev/null

if [[ $action == preflight ]]; then
  git push --dry-run origin "HEAD:refs/heads/delivery-preflight-$$"
  exit
fi
branch=$3
sha=$4
[[ $(git symbolic-ref --short HEAD) == "$branch" && $branch != "$default_branch" ]] || die "Check out the reviewed feature branch before pushing."
[[ $(git rev-parse HEAD) == "$sha" ]] || die "The current HEAD differs from the reviewed SHA."
git push origin "$sha:refs/heads/$branch"
remote_head=$(git ls-remote --exit-code "$target" "refs/heads/$branch" | cut -f1)
[[ $remote_head == "$sha" ]] || die "Remote head differs from the reviewed SHA. Inspect before continuing."
echo "Verified $repo $branch at $sha"
