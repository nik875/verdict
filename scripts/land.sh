#!/usr/bin/env bash
# Land the current branch on main: rebase onto origin/main, run the checks, fast-forward push.
# Retries when another agent lands first. Never force-pushes.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

if [ -n "$(git status --porcelain)" ]; then
  echo "land: uncommitted changes. Commit them (or drop them) first." >&2; exit 1
fi
git fetch -q origin main
if ! git merge-base HEAD origin/main >/dev/null; then
  echo "land: this branch shares no history with main. It predates the scrub and may carry private data:" >&2
  echo "      do not push it; cherry-pick or re-apply its changes on a branch cut from origin/main." >&2
  exit 1
fi

for attempt in 1 2 3 4 5; do
  git fetch -q origin main
  if [ "$(git rev-list --count origin/main..HEAD)" = 0 ]; then
    echo "land: nothing to land; HEAD is already on origin/main."; exit 0
  fi
  if ! git merge-base --is-ancestor origin/main HEAD; then
    if ! git rebase -q origin/main; then
      echo "land: rebase onto origin/main hit conflicts. Resolve them, 'git rebase --continue', then rerun scripts/land.sh." >&2
      exit 1
    fi
  fi
  scripts/check.sh
  if git push -q origin HEAD:main; then
    echo "land: landed $(git rev-parse --short HEAD) on main."; exit 0
  fi
  echo "land: main moved while checking (attempt $attempt); rebasing and retrying." >&2
done
echo "land: gave up after 5 attempts; main is moving too fast. Rerun." >&2
exit 1
