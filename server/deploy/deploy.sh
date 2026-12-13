#!/usr/bin/env bash
# Push the current working tree to the VM and restart. Run from the repo root:  server/deploy/deploy.sh root@<vm-ip>
# Code goes over rsync, not git, so the dataset never touches the public repo. HACKATHON_DATA (default ./data, or the
# main checkout's data/) is copied to /opt/verdict/data. Restarting replays the simulation from SIM_START; sign-ins
# survive because SESSION_SECRET doesn't change.
set -euo pipefail
HOST=${1:?usage: server/deploy/deploy.sh user@host}
DATA=${HACKATHON_DATA:-data}
cd "$(git rev-parse --show-toplevel)"

rsync -az --delete \
  --exclude .venv --exclude __pycache__ --exclude .pytest_cache --exclude 'server/data' --exclude '*.htpasswd' \
  --exclude 'eval/runs' --exclude 'eval/gold' --exclude 'eval/cache' --exclude 'eval/.scratch' \
  server decision-cards eval "$HOST:/opt/verdict/"
if [ -d "$DATA" ]; then rsync -az --delete "$DATA/" "$HOST:/opt/verdict/data/"; else echo "no $DATA: skipping data"; fi

ssh "$HOST" 'set -e
  cd /opt/verdict/server
  [ -d .venv ] || python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
  chown -R verdict:verdict /opt/verdict
  systemctl restart verdict
  sleep 2; systemctl is-active verdict
  curl -s -o /dev/null -w "local /login: %{http_code}\n" http://127.0.0.1:8765/login'
