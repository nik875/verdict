"""Is this server ready for Chris? `python -m app.live.check` reads the same environment the server does and says, line by
line, what works and what to fix. It hands Google a made-up code and Slack a made-up token with our client credentials:
each answers "bad code/token" for a valid client and "bad client" otherwise, so the keys are checked without anyone
signing in.

    python -m app.live.check [--claude] [--json]   check the environment; exit 1 if anything required is missing.
                                                   --claude also makes one real `claude -p` call, the way the server
                                                   does (proves the sign-in works for this user); --json prints
                                                   {"ready": bool, "checks": [{"state", "what", "detail"}]}
    python -m app.live.check slack-manifest URL [user|bot]
                                                   the Slack app manifest for the site at URL (paste it into
                                                   api.slack.com/apps -> Create New App -> From a manifest); bot is
                                                   for SLACK_SEND=bot (default: $SLACK_SEND, else user)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import httpx

from . import google_http
from .routes import slack_scopes
from .slack_http import API as SLACK_API

SLACK_USER_EVENTS = ['message.channels', 'message.groups', 'message.im', 'message.mpim']


def slack_manifest(public_url: str, send: str = 'user') -> dict:
    """One app, events on Chris's behalf, no token rotation. SLACK_SEND=user: user scopes only (it reads and sends as
    Chris). SLACK_SEND=bot: it reads as Chris (read scopes only) and a Verdict bot user posts."""
    url = public_url.rstrip('/')
    scopes = slack_scopes(send)
    m = {
        '_metadata': {'major_version': 1, 'minor_version': 1},
        'display_information': {'name': 'Verdict', 'description': 'Turns the messages waiting on you into decisions.',
                                'background_color': '#0d0f13'},
        'oauth_config': {'redirect_urls': [f'{url}/auth/slack/callback'], 'scopes': {k: v for k, v in scopes.items() if v}},
        'settings': {'event_subscriptions': {'request_url': f'{url}/slack/events', 'user_events': SLACK_USER_EVENTS},
                     'org_deploy_enabled': False, 'socket_mode_enabled': False, 'token_rotation_enabled': False},
    }
    if scopes['bot']:
        # the Messages tab, writable: the bot's own DM with Chris is a conversation he can type into
        m['features'] = {'bot_user': {'display_name': 'Verdict', 'always_online': False},
                         'app_home': {'home_tab_enabled': False, 'messages_tab_enabled': True,
                                      'messages_tab_read_only_enabled': False}}
    return m


def check_google(cid: str, secret: str, redirect: str, http: httpx.Client) -> tuple[bool, str]:
    r = http.post(google_http.TOKEN_URL, data={'code': 'verdict-check', 'client_id': cid, 'client_secret': secret,
                                               'redirect_uri': redirect, 'grant_type': 'authorization_code'}).json()
    err = r.get('error')
    if err == 'invalid_grant':
        return True, 'client ID and secret accepted'
    if err in ('invalid_client', 'unauthorized_client', 'invalid_request'):
        return False, f'Google rejected the client ID or secret ({err})'
    return False, f'unexpected answer from Google: {r}'


def check_slack(cid: str, secret: str, redirect: str, http: httpx.Client) -> tuple[bool, str]:
    """oauth.v2.access checks the code before the client, so this asks oauth.v2.exchange, which checks the client
    first. It can't confirm the secret as surely as Google's check: a wrong secret is caught if Slack reports it."""
    r = http.post(SLACK_API + 'oauth.v2.exchange', data={'client_id': cid, 'client_secret': secret,
                                                         'token': 'verdict-check'}).json()
    err = r.get('error')
    if err in ('invalid_client_id', 'bad_client_secret', 'invalid_client'):
        return False, f'Slack rejected the client ID or secret ({err})'
    if r.get('ok') is False and err:
        return True, f'client ID recognised ({err} for the test token, as expected)'
    return False, f'unexpected answer from Slack: {r}'


def check_claude_call(binary: str) -> tuple[bool, str]:
    """One tiny structured call through the server's own client (same flags, same lockdown)."""
    from ..claude_cli import ClaudeCLI
    try:
        out = ClaudeCLI(binary, timeout=120, retries=1).call(
            'Answer the question.', 'Is 2 + 2 equal to 4?',
            {'type': 'object', 'properties': {'yes': {'type': 'boolean'}}, 'required': ['yes']}, model='haiku')
    except Exception as e:  # noqa: BLE001 - any failure is the answer
        return False, f'a test call failed: {str(e)[:200]} (sign Claude Code in as this user, or set CLAUDE_CODE_OAUTH_TOKEN)'
    return (True, 'a test call answered') if out.get('yes') is True else (False, f'odd answer to a test call: {out}')


def mic_check(env, line):
    """The mic's speech-to-text: whichever engine is selected (TRANSCRIBE, else OpenAI if it has a key, else on-device)."""
    from .. import transcribe as T, transcribe_local as local
    try:
        eng = T.engine(env)
    except RuntimeError as e:
        return line('warn', 'Mic', str(e))
    if eng == 'openai':
        if env.get('OPENAI_API_KEY') or T.has_key():
            return line('ok', 'Mic', 'OpenAI transcription (OPENAI_API_KEY set): clips are sent to OpenAI')
        return line('warn', 'Mic', 'TRANSCRIBE=openai but OPENAI_API_KEY is not set: the mic can\'t transcribe')
    if not local.available():
        return line('warn', 'Mic', 'TRANSCRIBE=local but faster-whisper is not installed: re-run the installer')
    name = env.get('WHISPER_MODEL') or local.DEFAULT_MODEL
    have = local.model_present(name, (env.get('WHISPER_DIR') or '').strip() or None)
    if have: line('ok', 'Mic', f'on-device (faster-whisper, model {name}): audio stays on this computer')
    else: line('warn', 'Mic', f'on-device, but the {name} model is not downloaded: re-run the installer (it downloads it)')


def check_connections(data_dir: str, send: str, http: httpx.Client, line):
    """Each account's saved connections, as the server will use them: a Slack grant that can't send the way
    SLACK_SEND says, a dead token, or an error the server has marked fails here, before a send is tried."""
    from ..db import DB
    from .slack_http import SlackHTTP
    from .vault import Vault, load_key
    root = os.path.join(data_dir, 'users')
    for user in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        path = os.path.join(root, user, 'verdict.db')
        if not os.path.exists(path):
            continue
        try:
            vault = Vault(DB(path), load_key(os.path.join(root, user)))
            accounts = vault.list()
        except Exception as e:  # noqa: BLE001 - one unreadable account mustn't hide the others
            line('FAIL', f'{user}', f'could not read its connections: {e!r}')
            continue
        for a in accounts:
            what = f"{user}: {a['label'] or a['key']}"[:22]
            problem = a['error']
            if a['provider'] == 'slack' and not problem:
                secret = vault.secret(a['key']) or {}
                scope = SlackHTTP(secret.get('token', ''), http).scopes()
                if scope is None:
                    problem = 'Slack refused the saved token. Reconnect Slack.'
                elif send == 'bot' and not secret.get('bot_token'):
                    problem = 'Sending is set to the Verdict bot, but this connection has no bot. Reconnect Slack.'
                elif send != 'bot' and 'chat:write' not in scope.split(','):
                    problem = 'Sending is set to post as you, but this connection can only read. Reconnect Slack.'
            line('FAIL' if problem else 'ok', what, problem or ('connected, can send' if a['provider'] == 'slack'
                                                                  else 'connected'))


def run(env=os.environ, http: httpx.Client | None = None, out=print, claude_call: bool = False) -> bool:
    http = http or httpx.Client(timeout=20)
    ok = True

    def line(state: str, what: str, detail: str):
        nonlocal ok
        if state == 'FAIL':
            ok = False
        out(f'{state:5} {what:22} {detail}')

    url = (env.get('PUBLIC_URL') or '').rstrip('/')
    if url.startswith('https://'):
        line('ok', 'PUBLIC_URL', url)
    elif url:
        line('warn', 'PUBLIC_URL', f'{url}: Slack needs https; Google allows http only for localhost')
    else:
        line('FAIL', 'PUBLIC_URL', 'not set: the OAuth redirect URLs are built from it')
        url = 'http://localhost'

    users = env.get('AUTH_USERS_FILE')
    if env.get('DEV', '').lower() in ('1', 'true', 'yes', 'on'):
        line('FAIL', 'DEV', 'dev mode is on: no sign-in, the simulation instead of real accounts')
    if not users or not env.get('SESSION_SECRET'):
        line('FAIL', 'sign-in', 'AUTH_USERS_FILE and SESSION_SECRET must both be set')
    elif not os.path.exists(users):
        line('FAIL', 'sign-in', f'{users} does not exist')
    else:
        n = sum(1 for x in open(users) if x.strip() and not x.startswith('#'))
        line('ok' if n else 'FAIL', 'sign-in', f'{n} account(s) in {users}')

    def oauth(name: str, cid_var: str, secret_var: str, fn, provider: str):
        cid, sec = env.get(cid_var), env.get(secret_var)
        if not (cid and sec):
            line('FAIL', name, f'{cid_var} / {secret_var} not set: shows "Not set up on this server yet"')
            return
        try:
            good, why = fn(cid, sec, f'{url}/auth/{provider}/callback', http)
        except httpx.HTTPError as e:
            good, why = False, f'could not reach {name}: {e}'
        line('ok' if good else 'FAIL', name, why)

    if env.get('GOOGLE') == 'off':
        line('ok', 'Google', 'off (GOOGLE=off): Slack only, no email')
        line('ok', 'Scheduling', 'off (no Google Calendar): cards offer no calendar actions or "Set aside time", '
             'and there is no Remind me')
    else:
        oauth('Google', 'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET', check_google, 'google')
        if not env.get('GOOGLE_LOGIN_HINT'):
            line('warn', 'GOOGLE_LOGIN_HINT', "not set: Google's screen won't preselect Chris's address")
        line('ok', 'Scheduling', 'on for an account once it connects Google; off (no calendar actions, no Remind me) '
             'until then')
    oauth('Slack', 'SLACK_CLIENT_ID', 'SLACK_CLIENT_SECRET', check_slack, 'slack')
    line('ok' if env.get('SLACK_SIGNING_SECRET') else 'FAIL', 'SLACK_SIGNING_SECRET',
         'set' if env.get('SLACK_SIGNING_SECRET') else 'not set: /slack/events refuses every event (no live Slack)')
    send = env.get('SLACK_SEND') or 'user'
    if send not in ('user', 'bot'):
        line('FAIL', 'SLACK_SEND', f'{send!r}: must be user or bot')
    else:
        line('ok', 'SLACK_SEND', 'bot: reads as Chris, a Verdict bot posts in public channels, he sends the rest himself'
             if send == 'bot' else 'user: reads and sends as Chris')
    if env.get('VERDICT_DATA'):
        check_connections(env['VERDICT_DATA'], send, http, line)
    teams = [t for t in (env.get('SLACK_TEAMS') or '').split(',') if t.strip()]
    if len(teams) < 2:
        line('warn', 'SLACK_TEAMS', '"Connect another workspace" won\'t preselect MAIP (set <EquiStamp id>,<MAIP id>)')

    line('ok' if env.get('TOKEN_KEY') else 'warn', 'TOKEN_KEY',
         'set' if env.get('TOKEN_KEY') else 'not set: a key is generated into each account\'s data/users/<name>/token.key')
    so = (env.get('SELF_ONLY') or '').strip()
    if so and so.lower() not in ('0', 'false', 'no', 'off'):
        line('warn', 'SELF_ONLY', 'every account sends only to itself' if so.lower() in ('1', 'true', 'yes', 'on')
             else f'{so}: these accounts send only to themselves; every other account sends for real')

    if env.get('LLM', 'claude') == 'stub':
        line('warn', 'LLM', 'stub model: cards are placeholders, not written by Claude')
    else:
        claude = env.get('CLAUDE_BIN') or shutil.which('claude')
        if not claude:
            line('FAIL', 'Claude Code', 'the claude CLI is not installed (npm install -g @anthropic-ai/claude-code)')
        else:
            v = subprocess.run([claude, '--version'], capture_output=True, text=True, timeout=30).stdout.strip()
            line('ok', 'Claude Code', f'{claude} {v}')
            if claude_call:
                good, why = check_claude_call(claude)
                line('ok' if good else 'FAIL', 'Claude sign-in', why)
            elif not env.get('CLAUDE_CODE_OAUTH_TOKEN') and not env.get('ANTHROPIC_API_KEY'):
                line('warn', 'Claude sign-in', 'no CLAUDE_CODE_OAUTH_TOKEN: works only if this user ran `claude` '
                     'and signed in')
    mic_check(env, line)
    return ok


def main(argv: list[str]) -> int:
    if argv[:1] == ['slack-manifest']:
        if len(argv) not in (2, 3) or argv[2:] not in ([], ['user'], ['bot']):
            sys.exit('usage: python -m app.live.check slack-manifest https://your.site [user|bot]')
        send = argv[2] if len(argv) == 3 else (os.environ.get('SLACK_SEND') or 'user')
        print(json.dumps(slack_manifest(argv[1], send), indent=2))
        return 0
    if set(argv) - {'--claude', '--json'}:
        sys.exit(__doc__)
    as_json, rows = '--json' in argv, []

    def collect(text: str):
        rows.append({'state': text[:5].strip(), 'what': text[6:28].strip(), 'detail': text[29:]})
    # the server's data folder: VERDICT_DATA, or server/data as the server itself defaults (the hosted droplet)
    env = {'VERDICT_DATA': str(Path(__file__).resolve().parents[2] / 'data'), **os.environ}
    good = run(env, out=collect if as_json else print, claude_call='--claude' in argv)
    if as_json:
        print(json.dumps({'ready': good, 'checks': rows}, indent=1))
    else:
        print('ready' if good else 'not ready: fix the FAIL lines above')
    return 0 if good else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
