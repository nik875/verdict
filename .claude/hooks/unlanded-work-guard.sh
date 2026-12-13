#!/usr/bin/env bash
# Stop hook: a session working in a worktree may not end with work that is not on origin/main.
# Blocks once per stop (exit 2 sends the message back to Claude); if Claude stops again right after,
# it is let through, so a genuinely blocked session can report instead of looping.
input=$(cat)
field() { printf '%s' "$input" | python3 -c "import sys,json; print(json.load(sys.stdin).get('$1') or '')"; }
[ "$(field stop_hook_active)" = "True" ] && exit 0
cwd=$(field cwd); [ -n "$cwd" ] && cd "$cwd" 2>/dev/null || exit 0
root=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
case "$root" in */.claude/worktrees/*) ;; *) exit 0 ;; esac
cd "$root"

git fetch -q origin main 2>/dev/null
dirty=$(git status --porcelain | head -20)
ahead=$(git rev-list --count origin/main..HEAD 2>/dev/null || echo "?")
[ -z "$dirty" ] && [ "$ahead" = 0 ] && exit 0

{
  echo "Repo protocol (CLAUDE.md): work must not be left unlanded in a worktree."
  [ -n "$dirty" ] && { echo "Uncommitted changes in $root:"; echo "$dirty"; }
  [ "$ahead" != 0 ] && echo "$ahead commit(s) on $(git branch --show-current) are not on origin/main."
  echo "If the work is ready: commit it and run scripts/land.sh. If it is not ready, finish it."
  echo "Only if landing is truly blocked (a conflict or a decision only the user can make), say exactly why in your reply with 'needs input:'."
} >&2
exit 2
