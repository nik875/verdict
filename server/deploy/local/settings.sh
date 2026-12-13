# Which settings Verdict can't run without, and what to do when they're missing. Sourced (not run) by install.sh,
# the `verdict` command and the two services, so they all agree.

# The five values the operator sends, in one file (verdict.env next to the checkout's CLAUDE.md, or a path given to
# install.sh). TUNNEL=quick (testing) stands in for TUNNEL_TOKEN and PUBLIC_URL.
VERDICT_GIVEN="TUNNEL_TOKEN PUBLIC_URL SLACK_CLIENT_ID SLACK_CLIENT_SECRET SLACK_SIGNING_SECRET"
# What that file may also hold (testing and options); anything else in it is refused
VERDICT_OPTIONAL="TUNNEL LLM SLACK_TEAMS SLACK_SEND GOOGLE SELF_ONLY OPENAI_API_KEY TRANSCRIBE WHISPER_MODEL \
CLAUDE_CODE_OAUTH_TOKEN"
# What install.sh generates itself
VERDICT_MADE="SESSION_SECRET TOKEN_KEY AUTH_USERS_FILE VERDICT_DATA"

# env_value FILE KEY: one setting of an installed verdict.env (our own file, so it may be sourced)
env_value() { (set -a; . "$1" 2>/dev/null; eval "printf '%s' \"\${$2-}\""); }

# missing_settings FILE server|tunnel|all: the settings FILE lacks for that service, space separated; nothing if none
missing_settings() {
  local f=$1 keys k out=
  [ -f "$f" ] || { echo "$f (the whole settings file)"; return; }
  case $2 in
    server) keys="$VERDICT_MADE PUBLIC_URL SLACK_CLIENT_ID SLACK_CLIENT_SECRET SLACK_SIGNING_SECRET" ;;
    tunnel) keys="TUNNEL_TOKEN" ;;
    *) keys="$VERDICT_MADE $VERDICT_GIVEN" ;;
  esac
  for k in $keys; do
    if [ "$(env_value "$f" TUNNEL)" = quick ]; then case $k in TUNNEL_TOKEN|PUBLIC_URL) continue ;; esac; fi
    [ -n "$(env_value "$f" "$k")" ] || out+=" $k"
  done
  echo "${out# }"
}

# what_to_do: the one line that says how to fix it
what_to_do() {
  echo "Put the verdict.env you were sent next to CLAUDE.md in your copy of the Verdict repo and run" \
       "server/deploy/local/install.sh again (see server/deploy/local/README.md)."
}

# wait_for_settings VH server|tunnel: if the settings are incomplete, say so loudly once (log line and, on a Mac, a
# notification), then wait; once they're complete again (the installer was re-run) carry on starting
wait_for_settings() {
  local miss told=
  while miss=$(missing_settings "$1/verdict.env" "$2"); [ -n "$miss" ]; do
    if [ -z "$told" ]; then
      echo "$(date '+%Y-%m-%d %H:%M:%S') VERDICT CANNOT START ($2): MISSING $miss. $(what_to_do)"
      if [ "$(uname -s)" = Darwin ]; then
        osascript -e "display notification \"Missing settings: $miss. See ~/Library/Application Support/Verdict/logs/$2.log\" with title \"Verdict can't start\"" \
          >/dev/null 2>&1 || true
      elif command -v notify-send >/dev/null; then
        notify-send "Verdict can't start" "Missing settings: $miss" 2>/dev/null || true
      fi
      told=1
    fi
    sleep 30
  done
  [ -z "$told" ] || echo "$(date '+%Y-%m-%d %H:%M:%S') settings complete again: starting"
}
