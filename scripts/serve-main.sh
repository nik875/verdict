#!/usr/bin/env bash
# The one server the user evaluates: origin/main, always, on :8787.
#
#   scripts/serve-main.sh start    detach a supervisor (safe to re-run; one instance only)
#   scripts/serve-main.sh stop     stop the supervisor and its server
#   scripts/serve-main.sh restart  stop, then start (picks up a new DEV= setting)
#   scripts/serve-main.sh status   what is running, at which commit
#   scripts/serve-main.sh logs     follow the log
#
# The supervisor keeps its own detached checkout of origin/main in $SERVE_HOME (outside the repo, so no agent mistakes
# it for work in progress), fetches every $POLL seconds, and restarts the server whenever origin/main moves. Nothing
# from a working tree or a branch is ever served: to show the user a change, land it on main.
#
# Data and secrets come from the main checkout (data/, private/, OPENAI_API_KEY.txt), the same paths every session uses.
set -uo pipefail

SERVE_HOME=${SERVE_HOME:-$HOME/.local/share/verdict-serve-main}
PORT=${PORT:-8787}
HOST=${HOST:-0.0.0.0}
POLL=${POLL:-15}
DEV=${DEV:-1}    # dev mode (sim panel, no sign-in) until the user says otherwise; DEV=0 scripts/serve-main.sh restart for live
REPO=${REPO:-$(cd "$(git -C "$(dirname "$0")" rev-parse --git-common-dir)/.." && pwd)}

CHECKOUT=$SERVE_HOME/checkout
VENV=$SERVE_HOME/venv
LOG=$SERVE_HOME/serve-main.log
PIDFILE=$SERVE_HOME/supervisor.pid
LOCK=$SERVE_HOME/supervisor.lock
SELF=$SERVE_HOME/serve-main.sh     # the supervisor runs from this copy, so checkouts can't rewrite it mid-run

log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

supervisor_pid() {
  local p; p=$(cat "$PIDFILE" 2>/dev/null) || return 1
  kill -0 "$p" 2>/dev/null && echo "$p"
}

cmd_start() {
  mkdir -p "$SERVE_HOME"
  if p=$(supervisor_pid); then echo "serve-main: already running (pid $p)"; return 0; fi
  cp "$0" "$SELF"
  REPO=$REPO DEV=$DEV setsid nohup bash "$SELF" _run >> "$LOG" 2>&1 < /dev/null &
  sleep 1
  echo "serve-main: started; origin/main on http://localhost:$PORT  (log: $LOG)"
}

cmd_stop() {
  local p
  if p=$(supervisor_pid); then
    kill -TERM -- "-$p" 2>/dev/null || kill -TERM "$p"
    echo "serve-main: stopped (pid $p)"
  else
    echo "serve-main: not running"
  fi
}

cmd_status() {
  if p=$(supervisor_pid); then
    echo "supervisor: pid $p"
    echo "serving:    $(cat "$SERVE_HOME/serving.sha" 2>/dev/null || echo '?')  on :$PORT  ($(cat "$SERVE_HOME/serving.mode" 2>/dev/null))"
    echo "origin/main: $(git -C "$REPO" rev-parse --short origin/main)"
  else
    echo "serve-main: not running"
  fi
}

# --- the supervisor ---------------------------------------------------------------------------------------------------

SERVER_PID=""

stop_server() {
  [ -n "$SERVER_PID" ] || return 0
  kill -TERM "$SERVER_PID" 2>/dev/null
  for _ in $(seq 50); do kill -0 "$SERVER_PID" 2>/dev/null || break; sleep 0.2; done
  kill -KILL "$SERVER_PID" 2>/dev/null
  wait "$SERVER_PID" 2>/dev/null
  SERVER_PID=""
}

ensure_venv() {
  local want have
  want=$(sha256sum "$CHECKOUT/server/requirements.txt" | cut -d' ' -f1)
  have=$(cat "$VENV/.requirements.sha" 2>/dev/null)
  if [ ! -x "$VENV/bin/python" ]; then python3 -m venv "$VENV" || return 1; fi
  if [ "$want" != "$have" ]; then
    log "installing server requirements"
    "$VENV/bin/pip" install -q -r "$CHECKOUT/server/requirements.txt" >> "$LOG" 2>&1 || return 1
    echo "$want" > "$VENV/.requirements.sha"
  fi
}

port_holder() {
  # pids listening on $PORT (via /proc, since ss/lsof may be missing)
  local hex inode
  hex=$(printf '%04X' "$PORT")
  for inode in $(awk -v h=":$hex" '$2 ~ h"$" && $4 == "0A" {print $10}' /proc/net/tcp /proc/net/tcp6 2>/dev/null); do
    find /proc/[0-9]*/fd -lname "socket:\[$inode\]" 2>/dev/null | cut -d/ -f3
  done | sort -u
}

start_server() {
  local sha=$1 key=""
  ensure_venv || { log "venv setup failed; will retry"; return 1; }
  for p in $(port_holder); do
    [ "$p" = "$SERVER_PID" ] && continue
    log "port $PORT held by pid $p ($(tr '\0' ' ' < /proc/$p/cmdline 2>/dev/null | cut -c1-120)); stopping it: only origin/main is served here"
    kill -TERM "$p" 2>/dev/null
  done
  sleep 1
  [ -f "$REPO/OPENAI_API_KEY.txt" ] && key=$(tr -d '[:space:]' < "$REPO/OPENAI_API_KEY.txt")
  (
    cd "$CHECKOUT/server" || exit 1
    export AUTH=off PUSH=off LLM=claude DEV=$DEV
    export HACKATHON_DATA=$REPO/data HACKATHON_PRIVATE=$REPO/private
    [ -n "$key" ] && export OPENAI_API_KEY=$key
    exec "$VENV/bin/python" -m uvicorn app.api:app --host "$HOST" --port "$PORT"
  ) >> "$LOG" 2>&1 &
  SERVER_PID=$!
  echo "$sha" > "$SERVE_HOME/serving.sha"
  echo "DEV=$DEV" > "$SERVE_HOME/serving.mode"
  log "serving origin/main $sha (server pid $SERVER_PID)"
}

run() {
  exec 9> "$LOCK"
  flock -n 9 || { log "another supervisor holds the lock; exiting"; exit 0; }
  echo $$ > "$PIDFILE"
  trap 'stop_server; rm -f "$PIDFILE"; log "supervisor stopped"; exit 0' TERM INT
  log "supervisor up (pid $$), repo $REPO"

  if [ ! -e "$CHECKOUT/.git" ]; then
    git clone -q --no-checkout "$REPO" "$CHECKOUT" || { log "clone failed"; exit 1; }
  fi
  local url current="" target
  url=$(git -C "$REPO" remote get-url origin)
  git -C "$CHECKOUT" remote set-url origin "$url"

  while true; do
    if git -C "$CHECKOUT" fetch -q origin main 2>> "$LOG"; then
      target=$(git -C "$CHECKOUT" rev-parse --short FETCH_HEAD)
      if [ "$target" != "$current" ]; then
        log "origin/main is now $target (was ${current:-nothing}); restarting"
        stop_server
        git -C "$CHECKOUT" checkout -q --detach -f FETCH_HEAD && git -C "$CHECKOUT" clean -qfd
        if [ -f "$CHECKOUT/scripts/serve-main.sh" ] &&
           [ "$(sha256sum < "$CHECKOUT/scripts/serve-main.sh")" != "$(sha256sum < "$SELF")" ]; then
          log "serve-main.sh changed on main; re-executing the new supervisor"
          cp "$CHECKOUT/scripts/serve-main.sh" "$SELF"
          exec bash "$SELF" _run
        fi
        start_server "$target" && current=$target
      fi
    else
      log "fetch failed; keeping $current"
    fi
    # bring the server back if it died, at the same commit
    if [ -n "$current" ] && [ -n "$SERVER_PID" ] && ! kill -0 "$SERVER_PID" 2>/dev/null; then
      wait "$SERVER_PID" 2>/dev/null; log "server exited ($?); restarting $current"; SERVER_PID=""
      sleep 2; start_server "$current"
    fi
    sleep "$POLL" & wait $!
  done
}

case "${1:-}" in
  start) cmd_start ;;
  stop) cmd_stop ;;
  restart) cmd_stop; sleep 2; cmd_start ;;
  status) cmd_status ;;
  logs) exec tail -n 50 -f "$LOG" ;;
  _run) run ;;
  *) sed -n '2,9p' "$0"; exit 2 ;;
esac
