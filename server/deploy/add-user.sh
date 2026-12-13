#!/usr/bin/env bash
# Make a sign-in account on the VM and print its password once (it isn't stored anywhere in plain text).
#
#   server/deploy/add-user.sh root@<ip> chris
#
# Running it again for the same name issues a new password; the old one stops working at once (no restart needed).
set -euo pipefail
HOST=${1:?usage: server/deploy/add-user.sh user@host username}
NAME=${2:?usage: server/deploy/add-user.sh user@host username}
[[ $NAME =~ ^[A-Za-z0-9._-]+$ ]] || { echo "bad username: $NAME" >&2; exit 2; }
ssh "$HOST" NAME="$NAME" bash -s <<'REMOTE'
set -e
  F=/etc/verdict/users.htpasswd
  cd /opt/verdict/server
  t=$(mktemp); trap "rm -f $t" EXIT
  line=$(.venv/bin/python -m app.auth "$NAME" 2> "$t")
  pw=$(sed -n "s/^#   $NAME: //p" "$t")
  { grep -v "^$NAME:" "$F" || true; echo "$line"; } > "$F.new"; cat "$F.new" > "$F"; rm "$F.new"
  echo "username: $NAME"; echo "password: $pw"
REMOTE
