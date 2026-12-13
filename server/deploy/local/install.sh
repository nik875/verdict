#!/usr/bin/env bash
# Install (or update) Verdict on this computer, so the messages, cards and Slack tokens stay on it. Made for a Mac
# (launchd); it also runs on Linux (systemd user services), which is how it is tested in a VM. Run it from a copy of
# the repo, as the computer's user (no sudo), with the settings file you were sent saved as verdict.env next to
# CLAUDE.md:
#
#   git clone https://github.com/nik875/verdict && cd verdict
#   server/deploy/local/install.sh                     # reads ./verdict.env
#   server/deploy/local/install.sh ~/Downloads/x.env   # or the settings file at another path
#
# It installs the code of that copy (its committed files), not a download. Without the settings file, and nothing
# installed yet, it stops before changing anything and says where the file must be. Run it again to update (after
# `git pull`) or to change a setting; the settings file is needed only the first time, or to change its values.
#
# Everything is in one folder ($VERDICT_HOME):
#   app/            the code (replaced on update, the previous one kept as app.prev)
#   venv/ bin/      Python, cloudflared and the `verdict` command
#   models/         the on-device speech model (TRANSCRIBE=local)
#   data/           the accounts' databases, the token key, push keys      (never leaves this computer)
#   verdict.env     the installed settings and secrets (0600): the file's values plus what the installer generates
#   users.htpasswd  the sign-in accounts
#   logs/
# Nothing outside it is touched except the service definitions (~/Library/LaunchAgents/com.verdict.*.plist, or
# ~/.config/systemd/user/verdict-*.service) and Claude Code's own install, if it isn't there yet.
#
# The settings file: KEY=value lines, TUNNEL_TOKEN, PUBLIC_URL, SLACK_CLIENT_ID, SLACK_CLIENT_SECRET and
# SLACK_SIGNING_SECRET, from whoever set up the Cloudflare address and Slack app. It may also set:
#   TUNNEL=quick              instead of TUNNEL_TOKEN and PUBLIC_URL: a throwaway https://<random>.trycloudflare.com
#                             address (testing only: it changes on every restart)
#   LLM=stub                  placeholder cards instead of Claude (no Claude sign-in needed)
#   TRANSCRIBE=local|openai   the mic's speech to text: on this computer (faster-whisper; the default, and the model,
#                             ~0.5 GB, is downloaded into models/) or OpenAI. Unset: openai if OPENAI_API_KEY is set
#   WHISPER_MODEL=small.en    which on-device model (default small.en: English only, fast, ~0.5 GB on disk, ~1.3 GB RAM
#                             while in use; `small` or `large-v3-turbo` for other languages / more accuracy)
#   SLACK_SEND=bot|user       who posts replies (default bot); the operator sets user for a user-mode Slack app
#   GOOGLE=off                (the default) Slack only, no Gmail or Calendar
#   SELF_ONLY, SLACK_TEAMS, OPENAI_API_KEY, CLAUDE_CODE_OAUTH_TOKEN, ...
# Environment variables: VERDICT_USER=<name> makes that sign-in account (its password is printed once);
# VERDICT_SRC=<dir> installs another folder's code; VERDICT_REF=<ref> downloads that release of the public repo
# instead (what `verdict update` does). A value in the settings file wins over the same environment variable.
set -euo pipefail

REPO=nik875/verdict
HERE=$(cd "$(dirname "${BASH_SOURCE[0]:-.}")" 2>/dev/null && pwd || true)
[ -f "$HERE/settings.sh" ] || { echo "Run install.sh from a copy of the repo (git clone https://github.com/$REPO)," \
  "not through a pipe: see server/deploy/local/README.md" >&2; exit 1; }
. "$HERE/settings.sh"
CHECKOUT=$(cd "$HERE/../../.." && pwd)
[ -e "$CHECKOUT/.git" ] || CHECKOUT=   # run from an install's own copy (verdict update), not from a checkout
REF=${VERDICT_REF:-main}
[ -n "${VERDICT_SRC:-}${VERDICT_REF:-}" ] || [ -z "$CHECKOUT" ] || VERDICT_SRC=$CHECKOUT   # the code you have
OS=$(uname -s)
case "$OS" in
  Darwin) VH_DEFAULT="$HOME/Library/Application Support/Verdict" ;;
  Linux)  VH_DEFAULT="${XDG_DATA_HOME:-$HOME/.local/share}/verdict" ;;
  *) echo "Verdict runs on macOS (or Linux); not on $OS" >&2; exit 1 ;;
esac
VH=${VERDICT_HOME:-$VH_DEFAULT}
PORT=${PORT:-8765}
ENV="$VH/verdict.env"
setting() { [ -f "$ENV" ] && (set -a; . "$ENV" 2>/dev/null; eval "printf '%s' \"\${$1-}\"") || true; }
q() { printf "'%s'" "${1//\'/\'\\\'\'}"; }   # a value quoted for verdict.env (sourced by sh: macOS paths have spaces)
die() { printf '\n\033[1;31mVERDICT ISN'"'"'T INSTALLED: %s\033[0m\n\n' "$*" >&2; exit 1; }

# ---- 0. the settings file, before anything is changed ------------------------------------------------------------------
VALUES=${1:-}
if [ -n "$VALUES" ]; then
  [ -f "$VALUES" ] || die "no settings file at $VALUES. Nothing was changed."
elif [ -n "$CHECKOUT" ] && [ -f "$CHECKOUT/verdict.env" ]; then
  VALUES="$CHECKOUT/verdict.env"
fi
if [ -n "$VALUES" ]; then   # read it, don't run it: only KEY=value lines, only known settings
  n=0
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}; n=$((n + 1))
    [[ -z "${line//[[:space:]]/}" || "$line" == \#* ]] && continue
    [[ "$line" =~ ^(export[[:space:]]+)?([A-Z_][A-Z0-9_]*)=(.*)$ ]] || die "line $n of $VALUES isn't KEY=value. Nothing was changed."
    k=${BASH_REMATCH[2]}; v=${BASH_REMATCH[3]}
    if [[ "$v" =~ ^\'(.*)\'$ || "$v" =~ ^\"(.*)\"$ ]]; then v=${BASH_REMATCH[1]}; fi
    [[ " $VERDICT_GIVEN $VERDICT_OPTIONAL " == *" $k "* ]] || die "$VALUES sets $k, which isn't a Verdict setting. Nothing was changed."
    printf -v "$k" '%s' "$v"; export "${k?}"
  done < "$VALUES"
fi
missing=
for k in $VERDICT_GIVEN; do   # each must come from the file, or be installed already (an update)
  if [ "${TUNNEL:-$(setting TUNNEL)}" = quick ]; then case $k in TUNNEL_TOKEN|PUBLIC_URL) continue ;; esac; fi
  [ -n "${!k:-}" ] || [ -n "$(setting "$k")" ] || missing+=" $k"
done
if [ -n "$missing" ]; then
  [ -n "$VALUES" ] && die "$VALUES doesn't set${missing}. Ask whoever sent it for a complete one. Nothing was changed."
  die "no settings file.
  Expected: ${CHECKOUT:-<your copy of the repo>}/verdict.env   (or give its path: install.sh /path/to/verdict.env)
  It is KEY=value lines, five required ($VERDICT_GIVEN) and maybe some optional
  settings, and comes from whoever set up your Verdict address and Slack app.
  Don't make the values up. Nothing was changed."
fi
LLM=${LLM:-$(setting LLM)}   # an update keeps the install's choices
TRANSCRIBE=${TRANSCRIBE:-$(setting TRANSCRIBE)}
WHISPER_MODEL=${WHISPER_MODEL:-$(setting WHISPER_MODEL)}
if [ -z "$TRANSCRIBE" ]; then   # not chosen yet: on-device, unless an OpenAI key was given for the mic
  if [ -n "${OPENAI_API_KEY:-$(setting OPENAI_API_KEY)}" ]; then TRANSCRIBE=openai; else TRANSCRIBE=local; fi
fi
case "$TRANSCRIBE" in local|openai) ;; *) echo "TRANSCRIBE must be local or openai, not $TRANSCRIBE" >&2; exit 1 ;; esac
say() { printf '\033[1m==> %s\033[0m\n' "$*"; }

mkdir -p "$VH"/{bin,data,logs,private}
chmod 700 "$VH" "$VH/data"
export PATH="$VH/bin:$HOME/.local/bin:$PATH"

# ---- 1. the code -----------------------------------------------------------------------------------------------------
say "Getting Verdict ($([ -n "${VERDICT_SRC:-}" ] && echo "$VERDICT_SRC" || echo "$REPO@$REF"))"
rm -rf "$VH/app.new"; mkdir -p "$VH/app.new"
if [ -n "${VERDICT_SRC:-}" ]; then
  if git -C "$VERDICT_SRC" rev-parse --git-dir >/dev/null 2>&1; then   # only committed files: nothing private
    git -C "$VERDICT_SRC" archive HEAD | tar -x -C "$VH/app.new"
    git -C "$VERDICT_SRC" rev-parse HEAD > "$VH/app.new/VERSION"
  else
    (cd "$VERDICT_SRC" && tar -c --exclude=.venv --exclude=data --exclude=__pycache__ server decision-cards eval/llm.py \
      $( [ -f VERSION ] && echo VERSION )) | tar -x -C "$VH/app.new"
  fi
else
  curl -fsSL "https://codeload.github.com/$REPO/tar.gz/$REF" | tar -xz -C "$VH/app.new" --strip-components 1
  echo "$REF" > "$VH/app.new/VERSION"
fi
[ -f "$VH/app.new/server/app/api.py" ] || { echo "that download isn't Verdict" >&2; exit 1; }
# Only what this install runs. Not the developer's scripts (serve-main.sh: an open, sign-in-free dev server), nor the
# hosted server's deploy kit (its every-30-seconds auto-update timer): nothing here updates itself or listens publicly
find "$VH/app.new/server/deploy" -mindepth 1 -maxdepth 1 ! -name local -exec rm -rf {} +
rm -rf "$VH/app.new/scripts" "$VH/app.new/.github" "$VH/app.new/.claude"

# ---- 2. Python (uv brings its own, so no Xcode or Homebrew is needed) ------------------------------------------------
if ! command -v uv >/dev/null; then
  say "Installing uv (Python)"
  curl -fsSL https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$VH/bin" UV_NO_MODIFY_PATH=1 INSTALLER_NO_MODIFY_PATH=1 sh >/dev/null
fi
[ -x "$VH/venv/bin/python" ] || uv venv -q --python 3.12 "$VH/venv"
say "Installing Python packages"
uv pip install -q --python "$VH/venv/bin/python" -r "$VH/app.new/server/requirements.txt"

if [ "$TRANSCRIBE" = local ]; then   # the mic's on-device speech to text: the package, then the model (once)
  say "Installing on-device speech to text"
  uv pip install -q --python "$VH/venv/bin/python" -r "$VH/app.new/server/requirements-local.txt"
  export WHISPER_DIR="$VH/models" HF_HOME="$VH/models/.hf" WHISPER_MODEL
  mkdir -p "$WHISPER_DIR"
  (cd "$VH/app.new/server" && "$VH/venv/bin/python" -c "
from app import transcribe_local as L
if L.model_present(): print('speech model', L.model_name(), 'already here')
else:
    print('Downloading the speech model', L.model_name(), '(about 0.5 GB for the default)')
    L.download()
") || echo "couldn't download the speech model now; the first use of the mic will try again" >&2
fi

# ---- 3. cloudflared --------------------------------------------------------------------------------------------------
if [ ! -x "$VH/bin/cloudflared" ]; then
  say "Installing cloudflared"
  arch=$(uname -m); case "$arch" in x86_64) arch=amd64 ;; aarch64|arm64) arch=arm64 ;; esac
  base=https://github.com/cloudflare/cloudflared/releases/latest/download
  if [ "$OS" = Darwin ]; then
    curl -fsSL "$base/cloudflared-darwin-$arch.tgz" | tar -xz -C "$VH/bin" cloudflared
  else
    curl -fsSLo "$VH/bin/cloudflared" "$base/cloudflared-linux-$arch"
  fi
  chmod 755 "$VH/bin/cloudflared"
fi

# ---- 4. Claude Code (writes the cards with the computer owner's own sign-in; usually already installed) --------------
find_claude() {   # the login shell's PATH isn't always this script's (curl | bash), so look where installers put it
  local c
  for c in "$(command -v claude 2>/dev/null)" "$HOME/.local/bin/claude" "$HOME/.claude/local/claude" \
           /opt/homebrew/bin/claude /usr/local/bin/claude "$HOME/.npm-global/bin/claude"; do
    [ -n "$c" ] && [ -x "$c" ] && { echo "$c"; return; }
  done
  [ "$OS" = Darwin ] && c=$(zsh -lic 'command -v claude' 2>/dev/null | tail -1) && [ -x "$c" ] && echo "$c"
  true
}
CLAUDE=$(find_claude)
if [ "${LLM:-}" != stub ] && [ -z "$CLAUDE" ]; then
  say "Installing Claude Code"
  curl -fsSL https://claude.ai/install.sh | bash >/dev/null
  CLAUDE=$(find_claude)
fi

# ---- 5. settings -----------------------------------------------------------------------------------------------------
PY="$VH/venv/bin/python"
if [ ! -f "$ENV" ]; then
  say "Writing $ENV"
  ( umask 077; cat > "$ENV" <<EOF
# Verdict's settings. Change them with \`verdict set KEY=value\` (it restarts the server). Never share this file.
PUBLIC_URL=
PORT=$PORT
AUTH_USERS_FILE=$(q "$VH/users.htpasswd")
SESSION_SECRET=$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')
TOKEN_KEY=$("$PY" -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
VERDICT_DATA=$(q "$VH/data")
HACKATHON_PRIVATE=$(q "$VH/private")
GOOGLE=off
SLACK_SEND=bot
LLM=claude
TUNNEL_TOKEN=
TUNNEL=
EOF
  )
fi
touch "$VH/users.htpasswd"; chmod 600 "$VH/users.htpasswd" "$ENV"
# installs before values were quoted: quote any bare value (a path with a space broke the server)
tmp=$(mktemp "$VH/.env.XXXXXX")
while IFS= read -r line || [ -n "$line" ]; do
  if [[ "$line" =~ ^([A-Z_][A-Z0-9_]*)=(.+)$ && "${BASH_REMATCH[2]}" != [\"\']* ]]; then
    printf '%s=%s\n' "${BASH_REMATCH[1]}" "$(q "${BASH_REMATCH[2]}")"
  else printf '%s\n' "$line"; fi
done < "$ENV" > "$tmp"
chmod 600 "$tmp"; mv "$tmp" "$ENV"

setkey() {   # setkey KEY VALUE: replace or append one line of verdict.env
  local k=$1 v=$2 tmp
  tmp=$(mktemp "$VH/.env.XXXXXX")
  grep -v "^$k=" "$ENV" > "$tmp" || true
  printf '%s=%s\n' "$k" "$(q "$v")" >> "$tmp"
  chmod 600 "$tmp"; mv "$tmp" "$ENV"
}
for k in $VERDICT_GIVEN $VERDICT_OPTIONAL; do
  [ -n "${!k+x}" ] && [ -n "${!k}" ] && setkey "$k" "${!k}"
done
setkey TRANSCRIBE "$TRANSCRIBE"
[ "$TRANSCRIBE" != local ] || { setkey WHISPER_DIR "$VH/models"; setkey HF_HOME "$VH/models/.hf"; }
[ -n "$CLAUDE" ] && setkey CLAUDE_BIN "$CLAUDE"

# ---- 6. swap the code in, keep the previous release ------------------------------------------------------------------
rm -rf "$VH/app.prev"
[ -d "$VH/app" ] && mv "$VH/app" "$VH/app.prev"
mv "$VH/app.new" "$VH/app"
install -m 755 "$VH/app/server/deploy/local/verdict" "$VH/bin/verdict"
install -m 755 "$VH/app/server/deploy/local/run-server" "$VH/bin/verdict-server"
cmp -s "$VH/app/server/deploy/local/run-tunnel" "$VH/bin/verdict-tunnel" && TUNNEL_CHANGED=0 || TUNNEL_CHANGED=1
install -m 755 "$VH/app/server/deploy/local/run-tunnel" "$VH/bin/verdict-tunnel"
# a restarted quick tunnel gets a new address, and a named one drops connections for a moment: only when it changed
for k in TUNNEL_TOKEN TUNNEL; do [ -n "${!k:-}" ] && TUNNEL_CHANGED=1; done

if [ -n "${VERDICT_USER:-}" ] && ! grep -q "^${VERDICT_USER}:" "$VH/users.htpasswd"; then
  say "Making the sign-in account $VERDICT_USER"
  (cd "$VH/app/server" && "$PY" -m app.auth "$VERDICT_USER" 2>&1 >> "$VH/users.htpasswd" | grep -v SESSION_SECRET)
fi

# ---- 7. services: the server, the tunnel, and (Mac) staying awake on power -------------------------------------------
say "Starting the services"
if [ "$OS" = Darwin ]; then
  LA="$HOME/Library/LaunchAgents"; mkdir -p "$LA"
  agent() {   # agent NAME PROGRAM...: a login item that restarts when it stops. Returns 1 if it was already loaded as is.
    local name=$1; shift
    local args=""; for a in "$@"; do args+="<string>$a</string>"; done
    local plist="$LA/com.verdict.$name.plist"
    cat > "$plist.new" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.verdict.$name</string>
  <key>ProgramArguments</key><array>$args</array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>StandardOutPath</key><string>$VH/logs/$name.log</string>
  <key>StandardErrorPath</key><string>$VH/logs/$name.log</string>
</dict></plist>
EOF
    if cmp -s "$plist.new" "$plist" && launchctl print "gui/$(id -u)/com.verdict.$name" >/dev/null 2>&1; then
      rm "$plist.new"; return 1
    fi
    mv "$plist.new" "$plist"
    launchctl bootout "gui/$(id -u)/com.verdict.$name" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$plist"
  }
  kick() { launchctl kickstart -k "gui/$(id -u)/com.verdict.$1"; }
  agent server "$VH/bin/verdict-server" || kick server
  agent tunnel "$VH/bin/verdict-tunnel" || { [ "$TUNNEL_CHANGED" = 1 ] && kick tunnel; } || true
  agent awake /usr/bin/caffeinate -s || true   # no sleep while plugged in (a closed lid on battery still sleeps)
else
  SU="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"; mkdir -p "$SU"
  unit() {
    cat > "$SU/verdict-$1.service" <<EOF
[Unit]
Description=Verdict $1
[Service]
ExecStart=$2
Restart=always
RestartSec=3
StandardOutput=append:$VH/logs/$1.log
StandardError=append:$VH/logs/$1.log
[Install]
WantedBy=default.target
EOF
  }
  unit server "$VH/bin/verdict-server"
  unit tunnel "$VH/bin/verdict-tunnel"
  loginctl enable-linger "$(id -un)" 2>/dev/null || true   # keep running without a login session
  systemctl --user daemon-reload
  systemctl --user enable -q verdict-server verdict-tunnel
  systemctl --user restart verdict-server
  if [ "$TUNNEL_CHANGED" = 1 ] || ! systemctl --user -q is-active verdict-tunnel; then systemctl --user restart verdict-tunnel; fi
fi

# ---- 8. is it up? ----------------------------------------------------------------------------------------------------
for _ in $(seq 60); do
  curl -fs -o /dev/null "http://127.0.0.1:$PORT/login" && break
  sleep 1
done
if curl -fs -o /dev/null "http://127.0.0.1:$PORT/login"; then
  say "Verdict is running on this computer ($VH)"
else
  echo "Verdict didn't start: see $VH/logs/server.log" >&2; exit 1
fi
"$VH/bin/verdict" check || true
cat <<EOF

Next:
  - The \`verdict\` command is $VH/bin/verdict (status, logs, set, check, add-user, update, uninstall).
EOF
[ -z "$CLAUDE" ] || [ "$(setting LLM)" = stub ] || echo "  - Sign Claude Code in once, if it isn't: run \`claude\` and follow /login."
[ -z "$VALUES" ] || echo "  - The settings from $VALUES are installed; Verdict doesn't need that file any more. Delete it: it holds secrets."
