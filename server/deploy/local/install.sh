#!/usr/bin/env bash
# Install (or update) Verdict on this computer, so the messages, cards and Slack tokens stay on it. Made for a Mac
# (launchd); it also runs on Linux (systemd user services), which is how it is tested in a VM.
#
#   curl -fsSL https://raw.githubusercontent.com/nik875/verdict/main/server/deploy/local/install.sh | bash
#
# Run it again to update, or to change a setting. Everything is in one folder ($VERDICT_HOME):
#   app/            the code (a release of the public repo; replaced on update, the previous one kept as app.prev)
#   venv/ bin/      Python, cloudflared and the `verdict` command
#   models/         the on-device speech model (TRANSCRIBE=local)
#   data/           the accounts' databases, the token key, push keys      (never leaves this computer)
#   verdict.env     the settings and secrets (0600)
#   users.htpasswd  the sign-in accounts
#   logs/
# Nothing outside it is touched except the service definitions (~/Library/LaunchAgents/com.verdict.*.plist, or
# ~/.config/systemd/user/verdict-*.service) and Claude Code's own install, if it isn't there yet.
#
# Settings, all optional, as environment variables:
#   VERDICT_REF=main          the release to install (a branch, tag or commit of github.com/nik875/verdict)
#   VERDICT_SRC=<dir>         install from this folder (a checkout) instead of downloading
#   VERDICT_USER=<name>       make this sign-in account (its password is printed once)
#   TUNNEL_TOKEN=<token>      the Cloudflare tunnel's token (server/deploy/local/tunnel.sh prints it), and
#   PUBLIC_URL=https://<host> the address it serves; together they put the site on the internet
#   TUNNEL=quick              instead: a throwaway https://<random>.trycloudflare.com address (testing only: it changes
#                             on every restart, so Slack and the installed app can't keep it)
#   LLM=stub                  placeholder cards instead of Claude (no Claude sign-in needed)
#   TRANSCRIBE=local|openai   the mic's speech to text: on this computer (faster-whisper; the default, and the model, ~0.5 GB,
#                             is downloaded here, into models/) or OpenAI. Unset: openai if OPENAI_API_KEY is set, else local
#   WHISPER_MODEL=small.en    which on-device model (default small.en: English only, fast, ~0.5 GB on disk, ~1.3 GB RAM
#                             while in use; `small` or `large-v3-turbo` for other languages / more accuracy)
#   Any other KEY=value from verdict.env (SLACK_CLIENT_ID, SLACK_CLIENT_SECRET, SLACK_SIGNING_SECRET, SLACK_TEAMS, ...)
#   can be set afterwards with `verdict set KEY=value`.
set -euo pipefail

REPO=nik875/verdict
REF=${VERDICT_REF:-main}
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
for k in PUBLIC_URL TUNNEL_TOKEN TUNNEL LLM SLACK_CLIENT_ID SLACK_CLIENT_SECRET SLACK_SIGNING_SECRET SLACK_TEAMS \
         SLACK_SEND GOOGLE SELF_ONLY OPENAI_API_KEY WHISPER_MODEL; do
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
[ -n "$(setting TUNNEL_TOKEN)" ] || [ "$(setting TUNNEL)" = quick ] || [ -f "$VH/cloudflared.yml" ] || \
  echo "  - Put it online: \`verdict set TUNNEL_TOKEN=… PUBLIC_URL=https://…\` (from server/deploy/local/tunnel.sh)."
