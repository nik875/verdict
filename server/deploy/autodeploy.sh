#!/usr/bin/env bash
# Runs on the VM, as root, every 30 seconds (verdict-update.timer): keep the site on the latest origin/main.
#
# /var/lib/verdict/repo is a clone of the (private) repo, fetched over SSH with a read-only deploy key that provision.sh
# set up (/root/.ssh/verdict_deploy). When origin/main moves, its server/, decision-cards/ and eval/ are
# copied into /opt/verdict (the database in server/data, the venv, the roster and the Claude sign-in are left alone),
# requirements are installed if they changed, and the app restarts. If the new build doesn't answer within 30 seconds,
# the previous one is put back. The same as scripts/serve-main.sh on the dev box, but in live mode.
#
#   journalctl -u verdict-update -f      what it did
#   systemctl stop verdict-update.timer  pause it (deploy.sh still works by hand)
set -euo pipefail
REPO=/var/lib/verdict/repo   # root's, outside /opt/verdict (which belongs to the verdict user)
URL=${VERDICT_REPO:-git@github.com:nik875/verdict.git}
STATE=/opt/verdict/deployed.sha

mkdir -p "$(dirname $REPO)"
[ -d $REPO/.git ] || git clone -q --no-checkout "$URL" $REPO
[ "$(git -C $REPO remote get-url origin)" = "$URL" ] || git -C $REPO remote set-url origin "$URL"   # e.g. an old https clone
git -C $REPO fetch -q origin main
want=$(git -C $REPO rev-parse FETCH_HEAD)
have=$(cat $STATE 2>/dev/null || true)
[ "$want" != "$have" ] || exit 0

deploy() {   # $1 = commit
  git -C $REPO checkout -q --detach -f "$1"
  for d in server decision-cards eval; do
    rsync -a --delete --exclude '/data/' --exclude '/.venv/' "$REPO/$d/" "/opt/verdict/$d/"
  done
  git -C $REPO rev-parse --short "$1" > /opt/verdict/server/REVISION
  cd /opt/verdict/server
  [ -d .venv ] || python3 -m venv .venv
  req=$(sha256sum requirements.txt | cut -d' ' -f1)
  if [ "$req" != "$(cat .venv/.requirements.sha 2>/dev/null || true)" ]; then
    .venv/bin/pip install -q -r requirements.txt && echo "$req" > .venv/.requirements.sha
  fi
  chown -R verdict:verdict /opt/verdict
  systemctl restart verdict
  for _ in $(seq 60); do curl -sf -o /dev/null http://127.0.0.1:8765/login && return 0; sleep 0.5; done
  return 1
}

echo "origin/main is ${want:0:7} (was ${have:0:7}); deploying"
if deploy "$want"; then
  echo "$want" > $STATE
  echo "serving ${want:0:7}"
  install -m 755 /opt/verdict/server/deploy/autodeploy.sh /usr/local/sbin/verdict-autodeploy   # this script, too
elif [ -n "$have" ]; then
  echo "${want:0:7} didn't come up; going back to ${have:0:7}" >&2
  journalctl -u verdict -n 30 --no-pager >&2 || true
  deploy "$have" || echo "rollback failed too" >&2
  echo "$want" > $STATE   # don't retry the broken commit every 30 s; the next commit to main is tried as usual
  exit 1
else
  echo "${want:0:7} didn't come up" >&2; exit 1
fi
