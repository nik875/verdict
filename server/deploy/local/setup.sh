#!/usr/bin/env bash
# Bring up a self-hosted Verdict from start to finish, from the operator's computer (or on the Mac itself): the
# Cloudflare tunnel, DNS name and Access policy; the install on the Mac; the Slack app; the checks. Safe to run again:
# whatever already exists is kept (the install is updated to VERDICT_REF, the Slack app is not made twice).
#
#   server/deploy/local/setup.sh SETTINGS_FILE
#   server/deploy/local/setup.sh --remove SETTINGS_FILE    take all of it away again: on the Mac, every Slack token
#       is revoked and the install, its data and its login items are deleted; then the Slack app, the Access policy,
#       the DNS name and the tunnel. The settings file itself is left for you to delete (it holds your tokens).
#
# SETTINGS_FILE is shell KEY='value' lines, kept outside the repo (it holds tokens; setup.sh may write a rotated Slack
# token back into it). See AGENTS.md next to this script for every setting and for what each step needs. In short:
#   SITE=verdict.example.com           the address (its zone must be on the Cloudflare account)
#   ALLOW_EMAILS=you@example.com       who Cloudflare Access lets through (comma-separated)
#   VERDICT_USER=alex                  the sign-in account to make
#   MAC=admin@mac.local                ssh target for the Mac (key login); empty: install on this computer
#   SSH_OPTS='-i ~/.ssh/key'           extra ssh options (optional)
#   CF_API_TOKEN=…  CF_ACCOUNT_ID=…    for tunnel.sh
#   SLACK_CONFIG_REFRESH_TOKEN=xoxe-…  a Slack app configuration refresh token (or SLACK_CONFIG_TOKEN=xoxe.xoxp-…)
#
# Testing (never for a real user): TUNNEL=quick skips Cloudflare (a throwaway trycloudflare.com address, no Access) and
# SITE is then ignored; SLACK_API=<url> sends the Slack calls somewhere else.
#
# Exit status: 0 done (the user can sign in); 1 something failed; 2 waiting on a human, with a line starting
# "WAITING ON A HUMAN:" that says exactly what to do. Run it again afterwards.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
MODE=setup; [ "${1:-}" = --remove ] && { MODE=remove; shift; }
SETTINGS=${1:?usage: setup.sh [--remove] SETTINGS_FILE (see AGENTS.md)}
[ -f "$SETTINGS" ] || { echo "no such settings file: $SETTINGS" >&2; exit 1; }
SETTINGS=$(cd "$(dirname "$SETTINGS")" && pwd)/$(basename "$SETTINGS")
# every setting comes from the file, never from this shell's environment (the operator's own keys stay theirs)
unset SITE ALLOW_EMAILS VERDICT_USER MAC MAC_USER SSH_OPTS CF_API_TOKEN CF_ACCOUNT_ID CF_ZONE SLACK_CONFIG_TOKEN \
  SLACK_CONFIG_REFRESH_TOKEN SLACK_API TUNNEL LLM VERDICT_REF SELF_ONLY OPENAI_API_KEY TRANSCRIBE WHISPER_MODEL SLACK_TEAMS CLAUDE_CODE_OAUTH_TOKEN \
  SLACK_APP_ID SLACK_CLIENT_ID SLACK_CLIENT_SECRET SLACK_SIGNING_SECRET
set -a; . "$SETTINGS"; set +a
: "${SITE:?set SITE in $SETTINGS}"
[ $MODE = remove ] || : "${ALLOW_EMAILS:?set ALLOW_EMAILS in $SETTINGS}" "${VERDICT_USER:?set VERDICT_USER in $SETTINGS}"
MAC=${MAC:-}; LLM=${LLM:-claude}; VERDICT_REF=${VERDICT_REF:-main}; QUICK=; [ "${TUNNEL:-}" = quick ] && QUICK=1
URL="https://$SITE"
OUT="${SETTINGS%.*}"                                                   # <settings>.log, <settings>.password
q() { printf "'%s'" "${1//\'/\'\\\'\'}"; }
step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
human() { echo "WAITING ON A HUMAN: $*" >&2; exit 2; }
fail() { echo "FAILED: $*" >&2; exit 1; }
command -v python3 >/dev/null || fail "python3 is needed on this computer"
slack_api() {   # slack_api METHOD key=value...: one Slack API call with the app configuration token; prints its JSON
  [ -n "${SLACK_CONFIG_REFRESH_TOKEN:-}${SLACK_CONFIG_TOKEN:-}" ] || human "Slack needs an app configuration token:" \
    "at https://api.slack.com/apps, under \"Your App Configuration Tokens\", Generate Token for the workspace, and put" \
    "its Refresh Token in $SETTINGS as SLACK_CONFIG_REFRESH_TOKEN"
  python3 - "$SETTINGS" "$@" <<'PY'
import json, os, re, sys, urllib.parse, urllib.request

def slack(method, **params):
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(urllib.request.Request(os.environ.get('SLACK_API', 'https://slack.com/api/') + method,
                                                       data=data)) as r:
        return json.load(r)

def human(msg):
    print(f'WAITING ON A HUMAN: {msg}', file=sys.stderr); sys.exit(2)

settings, method, params = sys.argv[1], sys.argv[2], dict(a.split('=', 1) for a in sys.argv[3:])
token, refresh = os.environ.get('SLACK_CONFIG_TOKEN'), os.environ.get('SLACK_CONFIG_REFRESH_TOKEN')
if refresh:   # a refresh token works once: store its replacement before anything else can fail
    r = slack('tooling.tokens.rotate', refresh_token=refresh)
    if not r.get('ok'):
        human(f'Slack refused SLACK_CONFIG_REFRESH_TOKEN ({r.get("error")}): generate a new configuration token at '
              'https://api.slack.com/apps and put its Refresh Token in the settings file')
    token = r['token']
    text = re.sub(r"(?m)^SLACK_CONFIG_REFRESH_TOKEN=.*$", lambda _: "SLACK_CONFIG_REFRESH_TOKEN='%s'" % r['refresh_token'],
                  open(settings).read())
    with open(settings, 'w') as f:   # same file, same permissions
        f.write(text)
r = slack(method, token=token, **params)
if not r.get('ok'):
    if r.get('error') in ('invalid_auth', 'token_expired', 'not_authed', 'token_revoked'):
        human(f'Slack refused the configuration token ({r["error"]}): generate a new one at https://api.slack.com/apps '
              'and put its Refresh Token in the settings file as SLACK_CONFIG_REFRESH_TOKEN')
    sys.exit(f'Slack {method} failed: {r.get("error")} {r.get("errors") or ""}')
print(json.dumps(r))
PY
}

# ---- where the Mac is, and how to run things there as the person who is logged in at its screen -------------------
step "1/6 The Mac"
read -ra sshopts <<<"${SSH_OPTS:-}"                                     # e.g. SSH_OPTS='-p 2222 -i ~/.ssh/mac'
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15 "${sshopts[@]}")
WRAP=
if [ -n "$MAC" ]; then
  "${SSH[@]}" "$MAC" true 2>/dev/null || fail "can't ssh to $MAC with a key (BatchMode): set up key login first"
  R_OS=$("${SSH[@]}" "$MAC" uname -s); LOGIN=$("${SSH[@]}" "$MAC" id -un)
else
  R_OS=$(uname -s); LOGIN=$(id -un)
fi
CONSOLE=
if [ "$R_OS" = Darwin ]; then
  CONSOLE=$(if [ -n "$MAC" ]; then "${SSH[@]}" "$MAC" stat -f %Su /dev/console; else stat -f %Su /dev/console; fi)
  [ "$CONSOLE" != root ] || human "nobody is logged in at the Mac's screen. Verdict runs as login items of the" \
    "person who uses the Mac: log in to their account on the Mac itself (and keep it logged in), then run this again"
fi
MAC_USER=${MAC_USER:-${CONSOLE:-$LOGIN}}
if [ -n "$MAC" ]; then
  if [ "$R_OS" = Darwin ] && "${SSH[@]}" "$MAC" sudo -n true 2>/dev/null; then
    # inside the user's login session: launchctl reaches their login items and `claude` their keychain sign-in
    WRAP="sudo -n launchctl asuser $("${SSH[@]}" "$MAC" id -u "$MAC_USER") sudo -n -u $MAC_USER -H"
  elif [ "$MAC_USER" != "$LOGIN" ]; then
    fail "ssh logs in as $LOGIN but the Mac's user is $MAC_USER, and $LOGIN has no passwordless sudo." \
      "ssh in as $MAC_USER, or give $LOGIN passwordless sudo"
  fi
fi
on_mac() {   # run a bash script, read from stdin, as MAC_USER on the Mac
  if [ -n "$MAC" ]; then "${SSH[@]}" "$MAC" "$WRAP bash -s"
  else env -i HOME="$HOME" PATH="$PATH" USER="$(id -un)" LOGNAME="$(id -un)" LANG="${LANG:-en_US.UTF-8}" bash -s; fi
}
VPRE='VH="$HOME/Library/Application Support/Verdict"; [ "$(uname)" = Darwin ] || VH="${XDG_DATA_HOME:-$HOME/.local/share}/verdict"; V="$VH/bin/verdict"'
how="on this computer"; [ -n "$MAC" ] && how="over ssh as $LOGIN"; [ -n "$WRAP" ] && how="$how, inside the login session"
echo "$R_OS, user $MAC_USER ($how)"

if [ $MODE = remove ]; then
  step "Removing Verdict from the Mac"
  app_id=$(on_mac <<<"$VPRE; [ -x \"\$V\" ] && \"\$V\" get SLACK_APP_ID" || true)
  on_mac <<<"$VPRE; if [ -x \"\$V\" ]; then \"\$V\" uninstall --data; else echo 'not installed'; fi" || fail "the uninstall failed"
  on_mac <<'EOF' || fail "something of Verdict is still on the Mac (listed above)"
left=$(ls -d "$HOME/Library/Application Support/Verdict" "$HOME/Library/LaunchAgents"/com.verdict.* \
  "${XDG_DATA_HOME:-$HOME/.local/share}/verdict" "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"/verdict-* 2>/dev/null)
[ -z "$left" ] && echo "checked: nothing of Verdict is left on it" || { echo "$left"; exit 1; }
EOF
  step "Removing the Slack app"
  if [ -z "$app_id" ]; then echo "no Slack app recorded on the Mac: nothing to remove (check https://api.slack.com/apps)"
  elif [ -z "${SLACK_CONFIG_REFRESH_TOKEN:-}${SLACK_CONFIG_TOKEN:-}" ]; then
    gone_slack="delete the Slack app $app_id at https://api.slack.com/apps (Basic Information › Delete App)"
  else slack_api apps.manifest.delete app_id="$app_id" > /dev/null && echo "deleted the Slack app $app_id"; fi
  step "Removing the Cloudflare tunnel, DNS name and Access policy"
  if [ -n "$QUICK" ]; then echo "TUNNEL=quick: nothing on Cloudflare"
  elif [ -z "${CF_API_TOKEN:-}" ] || [ -z "${CF_ACCOUNT_ID:-}" ]; then
    gone_cf="in Cloudflare, delete the tunnel verdict-${SITE//./-}, the DNS record $SITE and the two Access apps for $SITE"
  else CF_API_TOKEN=$CF_API_TOKEN CF_ACCOUNT_ID=$CF_ACCOUNT_ID CF_ZONE=${CF_ZONE:-} "$HERE/tunnel.sh" --remove "$SITE"; fi
  rm -f "$OUT.password" "$OUT.log"
  [ -z "${gone_slack:-}${gone_cf:-}" ] || human "${gone_slack:-}${gone_slack:+; }${gone_cf:-}"
  echo
  echo "REMOVED: Verdict is gone from the Mac, Slack and Cloudflare. Claude Code is left as it was. Delete $SETTINGS"
  echo "when you no longer need its tokens."
  exit 0
fi
if [ "$LLM" != stub ]; then
  on_mac <<'EOF' || human "Claude Code isn't installed for $MAC_USER on the Mac: install it and sign in (run \`claude\`, then /login), then run this again"
for c in "$(command -v claude 2>/dev/null)" "$HOME/.local/bin/claude" "$HOME/.claude/local/claude" /opt/homebrew/bin/claude /usr/local/bin/claude; do
  [ -n "$c" ] && [ -x "$c" ] && exit 0
done
[ "$(uname)" = Darwin ] && c=$(zsh -lic 'command -v claude' 2>/dev/null | tail -1) && [ -x "$c" ] && exit 0
exit 1
EOF
fi

# ---- the tunnel, its DNS name and the Access policy (tunnel.sh; reuses what exists) --------------------------------
step "2/6 Cloudflare: tunnel, DNS name, Access policy for $ALLOW_EMAILS"
if [ -n "$QUICK" ]; then echo "TUNNEL=quick: skipped (a throwaway address with no Access: testing only)"; else
[ -n "${CF_API_TOKEN:-}" ] && [ -n "${CF_ACCOUNT_ID:-}" ] || human "set CF_API_TOKEN and CF_ACCOUNT_ID in $SETTINGS" \
  "(a Cloudflare API token with the permissions listed at the top of server/deploy/local/tunnel.sh)"
set +e; TUNNEL_TOKEN=$(CF_API_TOKEN=$CF_API_TOKEN CF_ACCOUNT_ID=$CF_ACCOUNT_ID CF_ZONE=${CF_ZONE:-} \
  "$HERE/tunnel.sh" "$SITE" "$ALLOW_EMAILS"); rc=$?; set -e
[ $rc = 0 ] || exit $rc
[ -n "$TUNNEL_TOKEN" ] || fail "tunnel.sh printed no token"
fi

# ---- the install (install.sh from this checkout, which downloads the release VERDICT_REF) ---------------------------
step "3/6 Installing Verdict ($VERDICT_REF) on the Mac (log: $OUT.log)"
{
  for k in VERDICT_USER LLM VERDICT_REF; do printf 'export %s=%s\n' "$k" "$(q "${!k}")"; done
  if [ -n "$QUICK" ]; then echo 'export TUNNEL=quick'
  else printf 'export PUBLIC_URL=%s TUNNEL_TOKEN=%s\n' "$(q "$URL")" "$(q "$TUNNEL_TOKEN")"; fi
  cat "$HERE/install.sh"
} | (umask 077; : > "$OUT.log"; chmod 600 "$OUT.log"; on_mac > "$OUT.log" 2>&1) || { tail -20 "$OUT.log" >&2; fail "the install failed (whole log: $OUT.log)"; }
pw=$(sed -n "s/^#   $VERDICT_USER: //p" "$OUT.log" | tail -1)
if [ -n "$pw" ]; then
  (umask 077; printf '%s\n' "$pw" > "$OUT.password"); sed -i.bak "s/^#   $VERDICT_USER: .*/#   $VERDICT_USER: (saved)/" "$OUT.log"
  rm -f "$OUT.log.bak"; echo "made the account $VERDICT_USER; its password is in $OUT.password"
else
  echo "the account $VERDICT_USER already existed (its password is unchanged)"
fi
grep -a '==>' "$OUT.log" | sed $'s/\033\\[[0-9;]*m//g; s/^/   /' || true

# ---- online? -------------------------------------------------------------------------------------------------------
step "4/6 Waiting for the site to answer"
probe() {   # probe [curl args] URL: the HTTP status, asking Cloudflare's DNS (this computer's may lag behind a new name)
  curl -s -o /dev/null --max-time 15 --doh-url https://cloudflare-dns.com/dns-query -w '%{http_code}' "$@" 2>/dev/null || true
}
events() { probe -X POST -H 'Content-Type: application/json' -d '{"type":"url_verification","challenge":"verdict-setup"}' "$URL/slack/events"; }
c=
for _ in $(seq 36); do
  [ -z "$QUICK" ] || URL=$(on_mac <<<"$VPRE; \"\$V\" url" || true)   # a quick tunnel's address is new on each restart
  [ -n "$URL" ] && c=$(events) && case $c in 200|401) break ;; esac
  sleep 5
done
case $c in
  200|401) echo "online at $URL: Slack's webhook answers ($c)" ;;
  302|403) fail "Access is blocking /slack/events (http $c): the bypass app tunnel.sh makes is missing" ;;
  *) on_mac <<<"$VPRE; \"\$V\" status" >&2 || true; fail "$URL isn't answering (last: http ${c:-none})" ;;
esac
[ -z "$QUICK" ] || on_mac <<<"$VPRE; \"\$V\" set PUBLIC_URL=$(q "$URL") > /dev/null" || true

# ---- the Slack app (once; made through Slack's manifest API with an app configuration token) -----------------------
step "5/6 The Slack app"
extra=()
for k in SELF_ONLY OPENAI_API_KEY TRANSCRIBE WHISPER_MODEL SLACK_TEAMS CLAUDE_CODE_OAUTH_TOKEN; do [ -n "${!k:-}" ] && extra+=("$k=${!k}"); done
if on_mac <<<"$VPRE; \"\$V\" has SLACK_CLIENT_ID && \"\$V\" has SLACK_SIGNING_SECRET"; then
  echo "already set up (SLACK_CLIENT_ID is set on the Mac): kept"
elif [ -n "${SLACK_CLIENT_ID:-}" ]; then    # an app made earlier for this address: its keys are in the settings file
  : "${SLACK_CLIENT_SECRET:?set SLACK_CLIENT_SECRET in $SETTINGS}" "${SLACK_SIGNING_SECRET:?set SLACK_SIGNING_SECRET in $SETTINGS}"
  creds=$(printf '%s\n' "SLACK_CLIENT_ID=$SLACK_CLIENT_ID" "SLACK_CLIENT_SECRET=$SLACK_CLIENT_SECRET" \
    "SLACK_SIGNING_SECRET=$SLACK_SIGNING_SECRET" ${SLACK_APP_ID:+"SLACK_APP_ID=$SLACK_APP_ID"})
  { echo "$VPRE"; echo '"$V" set - > /dev/null <<'"'"'SETTINGS'"'"''; printf '%s\n' "$creds" "${extra[@]}"; echo SETTINGS; } | on_mac \
    || fail "couldn't save the Slack app's keys on the Mac"
  echo "using the existing Slack app ${SLACK_APP_ID:-from the settings file}"
  extra=()
else
  manifest=$(on_mac <<<"$VPRE; cd \"\$VH/app/server\" && \"\$VH/venv/bin/python\" -m app.live.check slack-manifest $(q "$URL") bot") || fail "couldn't make the Slack manifest on the Mac"
  r=$(slack_api apps.manifest.create manifest="$manifest") || exit $?
  creds=$(R=$r python3 -c '
import json, os
r = json.loads(os.environ["R"]); c = r["credentials"]
for k, v in (("APP_ID", r["app_id"]), ("CLIENT_ID", c["client_id"]), ("CLIENT_SECRET", c["client_secret"]),
             ("SIGNING_SECRET", c["signing_secret"])):
    print("SLACK_%s=%s" % (k, v))')
  echo "made the Slack app $(sed -n 's/^SLACK_APP_ID=//p' <<<"$creds")"
  { echo "$VPRE"; echo '"$V" set - > /dev/null <<'"'"'SETTINGS'"'"''; printf '%s\n' "$creds" "${extra[@]}"; echo SETTINGS; } | on_mac \
    || fail "couldn't save the Slack app's keys on the Mac"
  extra=()
fi
if [ ${#extra[@]} -gt 0 ]; then
  { echo "$VPRE"; echo '"$V" set - > /dev/null <<'"'"'SETTINGS'"'"''; printf '%s\n' "${extra[@]}"; echo SETTINGS; } | on_mac \
    || fail "couldn't save ${extra[*]%%=*} on the Mac"
fi

# ---- the checks ----------------------------------------------------------------------------------------------------
step "6/6 Checking"
flag=--claude; [ "$LLM" = stub ] && flag=
report=$(on_mac <<<"$VPRE; \"\$V\" check $flag --json" || true)
set +e
REPORT=$report python3 - <<'PY'
import json, os, sys
try:
    r = json.loads(os.environ['REPORT'])
except ValueError:
    print(os.environ['REPORT']); sys.exit(1)
for c in r['checks']:
    print(f"   {c['state']:5} {c['what']:22} {c['detail']}")
fails = {c['what'] for c in r['checks'] if c['state'] == 'FAIL'}
sys.exit(0 if r['ready'] else 3 if fails == {'Claude sign-in'} else 1)
PY
rc=$?; set -e
ev=$(events)
loc=$(curl -s -o /dev/null --max-time 15 --doh-url https://cloudflare-dns.com/dns-query -w '%{redirect_url}' "$URL/" 2>/dev/null || true)
if [ "$ev" = 401 ]; then echo "   ok    Slack webhook          refuses an unsigned event (401)"
else echo "   FAIL  Slack webhook          http $ev for an unsigned event (want 401)"; rc=1; fi
if [ -n "$QUICK" ]; then echo "   warn  Access                 none (TUNNEL=quick): testing only"
elif [[ "$loc" == *cloudflareaccess.com* ]]; then echo "   ok    Access                 $URL asks for the Cloudflare sign-in first"
else echo "   FAIL  Access                 $URL answered http $(probe "$URL/") without the Cloudflare sign-in"; rc=1; fi
[ $rc = 3 ] && human "Claude Code isn't signed in for $MAC_USER (a test call failed). On the Mac, in Terminal, as" \
  "$MAC_USER: run \`claude setup-token\`, put the token it prints in $SETTINGS as CLAUDE_CODE_OAUTH_TOKEN, and run" \
  "this again (or run \`claude\` there and /login)"
[ $rc = 0 ] || fail "see the FAIL lines above"

cat <<EOF

DONE: $URL is up on the Mac.
For the user ($ALLOW_EMAILS), on their phone:
  1. Open $URL. Cloudflare asks for their email and sends a code (good for 30 days on that device).
  2. Sign in to Verdict as $VERDICT_USER with the password in $OUT.password (give it to them privately).
  3. Connect Slack, and Allow (read-only for their account, plus the Verdict bot that posts).
  4. Add to Home Screen, then open it from there and allow notifications.
EOF
