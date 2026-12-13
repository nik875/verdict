#!/usr/bin/env bash
# Put a self-hosted Verdict online: a Cloudflare named tunnel to <hostname>, its DNS record, and a Cloudflare Access
# policy so only the given email addresses get through to the computer at all. Run once per install, by whoever owns
# the Cloudflare zone; safe to run again (it reuses what is already there). Prints the tunnel token for
# `verdict set TUNNEL_TOKEN=… PUBLIC_URL=https://<hostname>` on that computer.
#
#   CF_API_TOKEN=… CF_ACCOUNT_ID=… server/deploy/local/tunnel.sh <hostname> <email>[,<email>…]
#   CF_API_TOKEN=… CF_ACCOUNT_ID=… server/deploy/local/tunnel.sh --remove <hostname>
#                                  delete all of it again: the two Access apps, the DNS record and the tunnel
#
# The API token needs: Account › Cloudflare Tunnel › Edit, Account › Access: Apps and Policies › Edit,
# Account › Access: Organizations, Identity Providers, and Groups › Read, Zone › DNS › Edit (for the hostname's zone).
# The zone is the hostname's last two labels unless CF_ZONE says otherwise. Zero Trust must be set up on the account
# once (dashboard › Zero Trust: a team name and the Free plan); Access then signs people in with a one-time code by
# email.
#
# Exit status: 0 done; 1 failed; 2 waiting on a human (the token can't do something, or Zero Trust isn't set up), with
# a line starting "WAITING ON A HUMAN:" that says what to do.
#
# What Access does: every request to <hostname> must carry a Cloudflare sign-in (a one-time code sent to an allowed
# address, valid 30 days on that device), except /slack/events, which Slack calls itself and which proves itself with
# the signing secret instead. Verdict's own username and password still sit behind it.
set -euo pipefail
MODE=make; [ "${1:-}" = --remove ] && { MODE=remove; shift; }
HOST=${1:?usage: tunnel.sh <hostname> <email>[,<email>...]   or   tunnel.sh --remove <hostname>}
EMAILS=${2:-}; [ $MODE = remove ] || [ -n "$EMAILS" ] || { echo 'usage: tunnel.sh <hostname> <email>[,<email>...]' >&2; exit 1; }
: "${CF_API_TOKEN:?set CF_API_TOKEN}" "${CF_ACCOUNT_ID:?set CF_ACCOUNT_ID}"
ZONE=${CF_ZONE:-$(echo "$HOST" | awk -F. '{print $(NF-1)"."$NF}')}
PORT=${PORT:-8765}

exec python3 - "$HOST" "$EMAILS" "$ZONE" "$PORT" "$MODE" <<'PY'
import json, os, sys, urllib.error, urllib.request

host, emails, zone, port = sys.argv[1], [e.strip() for e in sys.argv[2].split(',') if e.strip()], sys.argv[3], sys.argv[4]
remove = sys.argv[5] == 'remove'
acct, tok = os.environ['CF_ACCOUNT_ID'], os.environ['CF_API_TOKEN']
name = 'verdict-' + host.replace('.', '-')


def human(msg):
    print(f'WAITING ON A HUMAN: {msg}', file=sys.stderr)
    sys.exit(2)


def cf(method, path, body=None, need=None, check=False):
    req = urllib.request.Request(os.environ.get('CF_API', 'https://api.cloudflare.com/client/v4') + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req) as r:
            out = json.load(r)
    except urllib.error.HTTPError as e:
        out = json.load(e)
    if check:
        return out.get('success'), out.get('errors')
    if not out.get('success'):
        if need:   # a refusal here means the token or the account isn't ready, not that something broke
            human(f'{need} (Cloudflare said: {out.get("errors")})')
        sys.exit(f'Cloudflare {method} {path}: {out.get("errors")}')
    return out['result']


# a user's token verifies at /user/tokens/verify, an account-owned one at /accounts/<id>/tokens/verify
ok, err = cf('GET', '/user/tokens/verify', check=True)
if not ok:
    ok, _ = cf('GET', f'/accounts/{acct}/tokens/verify', check=True)
    if not ok:
        human(f'CF_API_TOKEN is not a valid, active API token for account {acct} (Cloudflare said: {err})')
cf('GET', f'/accounts/{acct}/cfd_tunnel?per_page=1', need='the API token needs Account › Cloudflare Tunnel › Edit '
   '(or CF_ACCOUNT_ID is wrong)')
cf('GET', f'/accounts/{acct}/access/organizations', need='Cloudflare Access is not ready: set up Zero Trust on the '
   'account once (dashboard › Zero Trust: pick a team name and the Free plan), and give the API token Account › '
   'Access: Organizations, Identity Providers, and Groups › Read and Access: Apps and Policies › Edit')
zones = cf('GET', f'/zones?name={zone}', need=f'the API token needs Zone › DNS › Edit on {zone}')
if not zones:
    human(f'the API token can\'t see the zone {zone}: give it Zone › DNS › Edit on that zone (or set CF_ZONE)')
zid = zones[0]['id']

if remove:
    for a in cf('GET', f'/accounts/{acct}/access/apps', need='the API token needs Account › Access: Apps and Policies › Edit'):
        if a.get('domain') in (host, f'{host}/slack/events'):
            cf('DELETE', f'/accounts/{acct}/access/apps/{a["id"]}')
            print(f'removed  access {a["domain"]}', file=sys.stderr)
    for r in cf('GET', f'/zones/{zid}/dns_records?name={host}'):
        cf('DELETE', f'/zones/{zid}/dns_records/{r["id"]}')
        print(f'removed  dns {host}', file=sys.stderr)
    for t in cf('GET', f'/accounts/{acct}/cfd_tunnel?name={name}&is_deleted=false'):
        cf('DELETE', f'/accounts/{acct}/cfd_tunnel/{t["id"]}/connections')   # any computer still connected
        cf('DELETE', f'/accounts/{acct}/cfd_tunnel/{t["id"]}')
        print(f'removed  tunnel {name}', file=sys.stderr)
    sys.exit(0)

# the tunnel (configured on Cloudflare, so the computer needs only its token)
t = cf('GET', f'/accounts/{acct}/cfd_tunnel?name={name}&is_deleted=false')
tid = t[0]['id'] if t else cf('POST', f'/accounts/{acct}/cfd_tunnel', {'name': name, 'config_src': 'cloudflare'})['id']
cf('PUT', f'/accounts/{acct}/cfd_tunnel/{tid}/configurations', {'config': {'ingress': [
    {'hostname': host, 'service': f'http://127.0.0.1:{port}'}, {'service': 'http_status:404'}]}})
print(f'tunnel   {name} ({tid})', file=sys.stderr)

# DNS: <hostname> -> the tunnel, proxied
target = f'{tid}.cfargotunnel.com'
rec = cf('GET', f'/zones/{zid}/dns_records?name={host}')
body = {'type': 'CNAME', 'name': host, 'content': target, 'proxied': True}
if rec:
    cf('PUT', f'/zones/{zid}/dns_records/{rec[0]["id"]}', body)
else:
    cf('POST', f'/zones/{zid}/dns_records', body)
print(f'dns      {host} -> {target}', file=sys.stderr)

# Access: the allowed addresses for the site, and a bypass for Slack's webhook (more specific path wins)
apps = {a['domain']: a for a in cf('GET', f'/accounts/{acct}/access/apps',
                                     need='the API token needs Account › Access: Apps and Policies › Edit')}


def app(domain, label, decision, include):
    body = {'name': label, 'domain': domain, 'type': 'self_hosted', 'session_duration': '720h',
            'app_launcher_visible': False,
            'policies': [{'name': label, 'decision': decision, 'include': include, 'precedence': 1}]}
    a = apps.get(domain)
    cf('PUT', f'/accounts/{acct}/access/apps/{a["id"]}', body) if a else cf('POST', f'/accounts/{acct}/access/apps', body)
    print(f'access   {domain}: {decision}', file=sys.stderr)


app(host, f'Verdict ({host})', 'allow', [{'email': {'email': e}} for e in emails])
app(f'{host}/slack/events', f'Verdict Slack events ({host})', 'bypass', [{'everyone': {}}])

print(cf('GET', f'/accounts/{acct}/cfd_tunnel/{tid}/token'))
print(f'\nOn the computer:  verdict set TUNNEL_TOKEN=<the token above> PUBLIC_URL=https://{host}', file=sys.stderr)
PY
