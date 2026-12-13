"""Production-only routes: the setup sequence's state (SETUP-SPEC.md screens 2-4) and the Google and Slack OAuth flows.

- `GET /api/setup`: which setup screens this account has finished, and what's connected. `POST /api/setup {step}`
  records a screen as done (welcome | tutorial | install | notifications). Progress is kept on the server per account, so every
  launch, in Safari or the installed app, resumes at the right screen.
- `POST /api/account/disconnect {key}`: the account panel's Disconnect (google | slack:<team_id>).
- `GET /auth/google/start`, `/auth/slack/start[?another=1]`: redirect to the provider's approval screen.
- `GET /auth/{google,slack}/callback`: trade the code for a token, connect the source (its backfill starts at once),
  and return to the app. The OAuth `state` is used once (a browser that sends the same callback again, as Safari does
  when the first is slow, gets the first one's result), expires in 15 minutes, and names the account that started it
  (`<account>.<random>`, kept in that account's database), so the approval lands on that account's app whichever
  browser finishes it, and never on another account's.

All of these sit behind the sign-in gate.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from urllib.parse import quote, urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from . import google_http
from .slack_http import oauth_access

STEPS = ('welcome', 'tutorial', 'install', 'notifications')
STATE_TTL_S = 15 * 60
REPEAT_WAIT_S = 30
SLACK_READ_SCOPES = ['channels:history', 'groups:history', 'im:history', 'mpim:history',
                     'channels:read', 'groups:read', 'im:read', 'mpim:read', 'users:read']
SLACK_USER_SCOPES = SLACK_READ_SCOPES + ['chat:write', 'channels:write', 'groups:write', 'im:write', 'mpim:write']
# SLACK_SEND=bot: Chris's own token only reads; a Verdict bot posts replies in public channels (chat:write.public lets
# it post without joining), and anything it can't reach (DMs, group DMs, private channels) he sends himself from Slack.
# im:write lets the bot open its own DM with someone (conversations.open): the one channel every install can rely on
SLACK_BOT_SCOPES = ['chat:write', 'chat:write.public', 'im:write']


def slack_scopes(send: str) -> dict:
    """The OAuth scopes for a SLACK_SEND mode: {'user': [...], 'bot': [...]}."""
    if send == 'bot':
        return {'user': SLACK_READ_SCOPES, 'bot': SLACK_BOT_SCOPES}
    return {'user': SLACK_USER_SCOPES, 'bot': []}


class Step(BaseModel):
    step: str


class Name(BaseModel):
    name: str


class Account(BaseModel):
    key: str   # google | slack:<team_id>


def user_of(request: Request) -> str:
    """The signed-in account (or 'local' with AUTH=off)."""
    return (request.scope.get('session') or {}).get('user') or 'local'


def install_live(api: FastAPI, get_app, app_for=None) -> None:
    """`get_app()`: the signed-in account's app. `app_for(user)`: any account's app, or None (default: get_app's)."""
    app_for = app_for or (lambda user: get_app())

    def redirect_uri(request: Request, provider: str) -> str:
        base = get_app().config.public_url or str(request.base_url).rstrip('/')
        return f'{base}/auth/{provider}/callback'

    def new_state(request: Request, provider: str) -> str:
        user = user_of(request)
        s = f'{user}.{secrets.token_urlsafe(24)}'
        db = get_app().db
        for r in db.all("SELECT key, value FROM kv WHERE key LIKE 'oauth:%'"):   # spent and abandoned approvals
            if json.loads(r['value']).get('exp', 0) < time.time():
                db.x('DELETE FROM kv WHERE key=?', (r['key'],))
        db.put(f'oauth:{s}', {'user': user, 'provider': provider, 'exp': time.time() + STATE_TTL_S})
        return s

    claims = threading.Lock()

    def once(state: str | None, provider: str, code: str | None, work):
        """Run an approval's callback once. The `state` names the account that started it (only that account's app
        is used) and lives 15 minutes. A browser that gives up on a slow callback sends it again: the repeat waits for
        the first one and lands where it did (otherwise it would say "expired" for an approval that just worked)."""
        expired = lambda: back(f'That {provider.title()} approval expired. Try again.')   # noqa: E731
        a = app_for(state.rsplit('.', 1)[0]) if state and '.' in state else None
        if a is None:
            return expired()
        key = f'oauth:{state}'
        with claims:
            rec = a.db.get(key)
            if not rec or rec['provider'] != provider or rec['exp'] < time.time():
                return expired()
            first = not rec.get('claimed')
            if first:
                rec['claimed'] = True
                a.db.put(key, rec)
        if not first:
            end = time.time() + REPEAT_WAIT_S
            while time.time() < end:
                done = (a.db.get(key) or {}).get('result')
                if done:
                    return RedirectResponse(done, 303)
                time.sleep(.2)
            return expired()
        try:
            r = work(a) if code else expired()
        except Exception as e:  # noqa: BLE001 - shown on the welcome screen
            r = back(f'{provider.title()}: {e}')
        rec['result'] = r.headers['location']
        a.db.put(key, rec)
        return r

    def back(error: str | None = None, connected: str | None = None) -> RedirectResponse:
        if error:
            return RedirectResponse('/?connect_error=' + quote(error), 303)
        return RedirectResponse('/?connected=' + quote(connected or ''), 303)

    def progress(user: str) -> dict:
        return get_app().db.get(f'setup:{user}', {}) or {}

    # ---- setup state ------------------------------------------------------------------------------------------------
    @api.get('/api/setup')
    def setup_state(request: Request):
        a, user = get_app(), user_of(request)
        done = progress(user)
        return {'mode': 'live', 'user': user, 'steps': {k: bool(done.get(k)) for k in STEPS},
                'notify': a.push.enabled, **a.connections()}

    @api.post('/api/setup')
    def setup_step(body: Step, request: Request):
        if body.step not in STEPS:
            raise HTTPException(400, f'unknown step {body.step}')
        if body.step == 'welcome' and not get_app().owner_name():
            raise HTTPException(400, 'enter your name first')
        user = user_of(request)
        done = progress(user)
        done[body.step] = int(time.time())
        get_app().db.put(f'setup:{user}', done)
        return setup_state(request)

    @api.post('/api/setup/name')
    def setup_name(body: Name, request: Request):
        """The owner's name, entered on the welcome screen: the prompts are written for it (persona.py)."""
        if not body.name.strip():
            raise HTTPException(400, 'empty name')
        get_app().set_owner_name(body.name)
        return setup_state(request)

    @api.post('/api/account/disconnect')
    def disconnect(body: Account, request: Request):
        if not get_app().disconnect(body.key):
            raise HTTPException(404, 'not connected')
        return setup_state(request)

    # ---- Google -----------------------------------------------------------------------------------------------------
    @api.get('/auth/google/start')
    def google_start(request: Request):
        cfg = get_app().config
        if not cfg.google_ready:
            return back('Google isn’t set up on this server yet')
        # GOOGLE_LOGIN_HINT is one person's address: offered only to the account of the same name (chris@… to chris)
        hint = cfg.google_login_hint
        hint = hint if hint and hint.split('@')[0].lower() == (user_of(request) or '').lower() else None
        return RedirectResponse(google_http.auth_url(cfg.google_id, redirect_uri(request, 'google'),
                                                     new_state(request, 'google'), hint), 303)

    @api.get('/auth/google/callback')
    def google_callback(request: Request, code: str | None = None, state: str | None = None,
                        error: str | None = None):
        if error:
            return back('Google wasn’t connected' if error == 'access_denied' else f'Google: {error}')
        return once(state, 'google', code, lambda a: google_connect(a, request, code))

    def google_connect(a, request: Request, code: str):
        tok = google_http.exchange_code(code, a.config.google_id, a.config.google_secret,
                                        redirect_uri(request, 'google'))
        if not tok.get('refresh_token'):
            return back('Google didn’t grant offline access. Try again.')
        return back(connected=f"google:{a.connect_google(tok['refresh_token'])}")

    # ---- Slack ------------------------------------------------------------------------------------------------------
    @api.get('/auth/slack/start')
    def slack_start(request: Request, another: int = 0):
        a = get_app()
        cfg = a.config
        if not cfg.slack_ready:
            return back('Slack isn’t set up on this server yet')
        scopes = slack_scopes(cfg.slack_send)
        q = {'client_id': cfg.slack_id, 'user_scope': ','.join(scopes['user']),
             **({'scope': ','.join(scopes['bot'])} if scopes['bot'] else {}),
             'redirect_uri': redirect_uri(request, 'slack'), 'state': new_state(request, 'slack')}
        have = {w['team_id'] for w in a.connections()['slack']['workspaces']}
        todo = [t for t in cfg.slack_teams if t not in have]
        if todo and (another or have):
            q['team'] = todo[0]
        return RedirectResponse('https://slack.com/oauth/v2/authorize?' + urlencode(q), 303)

    @api.get('/auth/slack/callback')
    def slack_callback(request: Request, code: str | None = None, state: str | None = None,
                       error: str | None = None):
        if error:
            return back('Slack wasn’t connected' if error == 'access_denied' else f'Slack: {error}')
        return once(state, 'slack', code, lambda a: slack_connect(a, request, code))

    def slack_connect(a, request: Request, code: str):
        r = oauth_access(code, a.config.slack_id, a.config.slack_secret, redirect_uri(request, 'slack'))
        user = r.get('authed_user') or {}
        if not r.get('ok') or not user.get('access_token'):
            return back(f"Slack: {r.get('error', 'no user token')}")
        bot = r.get('access_token') if r.get('token_type') == 'bot' else None
        if a.config.slack_send == 'bot' and not bot:
            return back('Slack: the Verdict bot wasn’t added. Try again.')
        return back(connected=f"slack:{a.connect_slack(r['team']['id'], user['access_token'], user.get('id'), bot, user.get('scope'))}")
