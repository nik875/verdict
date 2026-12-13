#!/usr/bin/env bash
# Set settings in the VM's /etc/verdict/verdict.env, restart, and re-run the readiness check.
#
#   server/deploy/set-env.sh root@<ip> GOOGLE_CLIENT_ID=… GOOGLE_CLIENT_SECRET=…
#   server/deploy/set-env.sh root@<ip> -UNSET_THIS
#
# With no settings it just prints the check. Values are sent over ssh's stdin, so they don't appear in process lists.
set -euo pipefail
HOST=${1:?usage: server/deploy/set-env.sh user@host [KEY=value | -KEY]...}
shift
for kv in "$@"; do
  [[ $kv =~ ^-?[A-Z_][A-Z0-9_]*(=.*)?$ ]] || { echo "bad setting: ${kv%%=*}" >&2; exit 2; }
  [[ $kv == -* || $kv == *=* ]] || { echo "bad setting: $kv (want KEY=value or -KEY)" >&2; exit 2; }
done
printf '%s\n' "$@" | ssh "$HOST" 'set -e
  ENV=/etc/verdict/verdict.env
  changed=0
  while IFS= read -r kv; do
    [ -n "$kv" ] || continue
    if [ "${kv#-}" != "$kv" ]; then k=${kv#-}; sed -i "/^$k=/d" "$ENV"; echo "unset $k"
    else k=${kv%%=*}; grep -v "^$k=" "$ENV" > "$ENV.new" || true; printf "%s\n" "$kv" >> "$ENV.new"
      cat "$ENV.new" > "$ENV"; rm "$ENV.new"; echo "set $k"; fi
    changed=1
  done
  if [ $changed = 1 ]; then systemctl restart verdict; sleep 2; fi
  cd /opt/verdict/server
  sudo -u verdict bash -c "set -a; . $ENV; set +a; exec .venv/bin/python -m app.live.check" || true'
