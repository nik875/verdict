#!/usr/bin/env bash
# Ship the committed code to the VM, restart, and run the readiness check there. From the repo root:
#
#   server/deploy/deploy.sh root@<ip>
#
# Only committed files go (git archive of HEAD), so nothing gitignored can leak: not the hackathon export, transcripts,
# eval data or keys. The one private file sent on purpose is private/roster.md (who's who, for the model), if present.
# The VM keeps its database, token key and Claude sign-in across deploys (server/data and /opt/verdict are not wiped).
set -euo pipefail
HOST=${1:?usage: server/deploy/deploy.sh user@host}
cd "$(git rev-parse --show-toplevel)"
[ -z "$(git status --porcelain -- server decision-cards eval)" ] || echo "note: uncommitted changes are not deployed"

STAGE=$(mktemp -d); trap 'rm -rf "$STAGE"' EXIT
git archive HEAD server decision-cards eval | tar -x -C "$STAGE"
git rev-parse --short HEAD > "$STAGE/server/REVISION"
for d in server decision-cards eval; do   # per directory: /opt/verdict also holds the Claude sign-in and the roster
  rsync -az --delete --exclude '/data/' --exclude '/.venv/' "$STAGE/$d/" "$HOST:/opt/verdict/$d/"
done
ROSTER=${HACKATHON_PRIVATE:-private}/roster.md
[ -f "$ROSTER" ] && rsync -az "$ROSTER" "$HOST:/opt/verdict/private/roster.md"

ssh "$HOST" 'set -e
  cd /opt/verdict/server
  [ -d .venv ] || python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
  chown -R verdict:verdict /opt/verdict
  systemctl restart verdict
  for _ in $(seq 20); do curl -sf -o /dev/null http://127.0.0.1:8765/login && break; sleep 0.5; done
  echo "deployed $(cat REVISION): $(systemctl is-active verdict), /login $(curl -s -o /dev/null -w %{http_code} http://127.0.0.1:8765/login)"
  sudo -u verdict bash -c "set -a; . /etc/verdict/verdict.env; set +a; exec .venv/bin/python -m app.live.check" || true'
