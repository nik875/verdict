#!/usr/bin/env bash
# Turn a fresh Ubuntu 24.04 VM into a Verdict host. Run once from the repo root; safe to run again.
#
#   server/deploy/provision.sh root@<ip> <domain>
#
# Installs Python, Caddy (HTTPS for <domain>, certificate fetched and renewed automatically), Node and Claude Code (the
# model runs as `claude -p`), opens the firewall for SSH and the web, creates the `verdict` user and the systemd unit,
# writes /etc/verdict/verdict.env with fresh SESSION_SECRET and TOKEN_KEY (an existing one is kept: only PUBLIC_URL is
# brought in line with <domain>), and starts verdict-update.timer, which deploys origin/main and follows it from then on
# (autodeploy.sh). The repo is private: the VM gets its own read-only deploy key (/root/.ssh/verdict_deploy), which is
# added to GitHub with `gh repo deploy-key add` (or printed, to add by hand). The private key never leaves the VM.
set -euo pipefail
HOST=${1:?usage: server/deploy/provision.sh user@host domain}
DOMAIN=${2:?usage: server/deploy/provision.sh user@host domain}
cd "$(dirname "$0")"

scp -q verdict.service verdict-update.service verdict-update.timer autodeploy.sh "$HOST:/tmp/"
ssh "$HOST" DOMAIN="$DOMAIN" bash -s <<'REMOTE'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=600 update -q
apt-get -o DPkg::Lock::Timeout=600 install -y -q python3-venv rsync curl git caddy nodejs npm ufw
command -v claude >/dev/null || npm install -g -q @anthropic-ai/claude-code
ufw allow OpenSSH >/dev/null && ufw allow 80 >/dev/null && ufw allow 443 >/dev/null && ufw --force enable >/dev/null

id verdict >/dev/null 2>&1 || useradd --system --home /opt/verdict --shell /usr/sbin/nologin verdict
mkdir -p /opt/verdict/server/data /opt/verdict/private /etc/verdict

ENV=/etc/verdict/verdict.env
if [ ! -f "$ENV" ]; then
  py() { python3 -c "import base64, os, secrets; print($1)"; }
  cat > "$ENV" <<EOF
# Verdict's settings (systemd EnvironmentFile). Change them with server/deploy/set-env.sh; never commit this file.
PUBLIC_URL=https://$DOMAIN
AUTH_USERS_FILE=/etc/verdict/users.htpasswd
SESSION_SECRET=$(py 'secrets.token_urlsafe(32)')
TOKEN_KEY=$(py 'base64.urlsafe_b64encode(os.urandom(32)).decode()')
HACKATHON_PRIVATE=/opt/verdict/private
HOME=/opt/verdict
EOF
  echo "wrote $ENV"
else
  sed -i "s|^PUBLIC_URL=.*|PUBLIC_URL=https://$DOMAIN|" "$ENV"
fi
touch /etc/verdict/users.htpasswd
chown root:verdict /etc/verdict /etc/verdict/*; chmod 750 /etc/verdict; chmod 640 /etc/verdict/*

cat > /etc/caddy/Caddyfile <<EOF
$DOMAIN {
	encode gzip
	reverse_proxy 127.0.0.1:8765
}
EOF
systemctl reload caddy || systemctl restart caddy

# GitHub over SSH with the VM's own deploy key; host keys pinned to the fingerprints GitHub publishes (api.github.com/meta)
mkdir -p -m 700 /root/.ssh
[ -f /root/.ssh/verdict_deploy ] || ssh-keygen -q -t ed25519 -N "" -C "verdict droplet autodeploy" -f /root/.ssh/verdict_deploy
grep -q '^Host github.com' /root/.ssh/config 2>/dev/null ||
  printf 'Host github.com\n  User git\n  IdentityFile /root/.ssh/verdict_deploy\n  IdentitiesOnly yes\n' >> /root/.ssh/config
if ! grep -q '^github.com ' /root/.ssh/known_hosts 2>/dev/null; then
  ssh-keyscan -t ed25519,ecdsa,rsa github.com 2>/dev/null > /tmp/github.keys
  got=$(ssh-keygen -lf /tmp/github.keys | awk '{print $2}' | sort | tr '\n' ' ')
  want="SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU SHA256:p2QAMXNIC1TJYWeIOttrVc98/R1BUFWu3/LiyKgUfQM SHA256:uNiVztksCsDhcc0u9e8BujQXVUpKZIDTMczCvj3tD2s "
  [ "$got" = "$(echo $want | tr ' ' '\n' | sort | tr '\n' ' ')" ] || { echo "github.com host keys don't match GitHub's published ones" >&2; exit 1; }
  cat /tmp/github.keys >> /root/.ssh/known_hosts && rm /tmp/github.keys
fi
chmod 600 /root/.ssh/config /root/.ssh/known_hosts

mv /tmp/verdict.service /tmp/verdict-update.service /tmp/verdict-update.timer /etc/systemd/system/
install -m 755 /tmp/autodeploy.sh /usr/local/sbin/verdict-autodeploy && rm /tmp/autodeploy.sh
systemctl daemon-reload
systemctl enable verdict >/dev/null 2>&1
chown -R verdict:verdict /opt/verdict
# keep the site on the latest origin/main from now on (the first run deploys it)
systemctl enable --now verdict-update.timer >/dev/null 2>&1
echo "provisioned for https://$DOMAIN; following origin/main (journalctl -u verdict-update -f)"
REMOTE

# the VM's deploy key, read-only, on the repo (until it is there, the timer's fetch fails and retries every 30 s)
REPO=nik875/verdict
PUB=$(ssh "$HOST" cat /root/.ssh/verdict_deploy.pub)
if command -v gh >/dev/null && gh repo deploy-key list --repo $REPO | grep -qF "$(echo "$PUB" | cut -d' ' -f2)"; then
  echo "deploy key already on $REPO"
elif command -v gh >/dev/null && gh repo deploy-key add <(echo "$PUB") --repo $REPO --title "verdict $DOMAIN autodeploy"; then
  echo "added the VM's read-only deploy key to $REPO"
else
  echo "Add this as a read-only deploy key (https://github.com/$REPO/settings/keys, \"Allow write access\" off):"
  echo "  $PUB"
fi
