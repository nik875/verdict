#!/usr/bin/env bash
# The same checks CI runs, locally. scripts/land.sh runs this before every push to main.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

# 1. The repo is public: nothing .gitignore marks private may be tracked.
bad=$(git ls-files -ci --exclude-standard)
if [ -n "$bad" ]; then
  echo "check: tracked files that .gitignore marks private:" >&2; echo "$bad" >&2; exit 1
fi

# 2. Server tests. A fresh worktree has no venv of its own (it is ignored), so fall back to the main checkout's.
main_root=$(cd "$(git rev-parse --git-common-dir)/.." && pwd)
py=""
for v in "$PWD/server/.venv" "$main_root/server/.venv"; do
  if [ -x "$v/bin/python" ]; then py="$v/bin/python"; break; fi
done
if [ -n "$py" ]; then
  (cd server && "$py" -m pytest -q tests)
else
  echo "check: no server/.venv found; skipping server tests (CI still runs them)" >&2
fi

# 3. JS and shell syntax.
if command -v node >/dev/null; then
  for f in decision-cards/*.js; do node --check "$f"; done
fi
for f in $(git ls-files '*.sh'); do bash -n "$f"; done

echo "check: ok"
