"""Production-only routes: the setup sequence's state (SETUP-SPEC.md screens 2-4) and the Google and Slack OAuth flows.

- `GET /api/setup`: which setup screens this account has finished, and what's connected. `POST /api/setup {step}`
  records a screen as done (welcome | tutorial | install | notifications). Progress is kept on the server per account, so every
  launch, in Safari or the installed app, resumes at the right screen.
- `POST /api/account/disconnect {key}`: the account panel's Disconnect (google | slack:<team_id>).
- `GET /auth/google/start`, `/auth/slack/start[?another=1]`: redirect to the provider's approval screen.
- `GET /auth/{google,slack}/callback`: trade the code for a token, connect the source (its backfill starts at once),
  and return to the app. The OAuth `state` is one-time, expires in 15 minutes, and records which account started it,
  so the approval lands on that account whichever browser finishes it.

All of these sit behind the sign-in gate.
"""
from __future__ import annotations

import secrets
import time
from urllib.parse import quote, urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from . import google_http
from .slack_http import oauth_access

STEPS = ('welcome', 'tutorial', 'install', 'notifications')
STATE_TTL_S = 15 * 60
SLACK_USER_SCOPES = ['channels:history', 'groups:history', 'im:history', 'mpim:history',
                     'channels:read', 'groups:read', 'im:read', 'mpim:read', 'users:read',
                     'chat:write', 'channels:write', 'groups:write', 'im:write', 'mpim:write']


class Step(BaseModel):
    step: str


class Account(BaseModel):
    key: str   # google | slack:<team_id>


def user_of(request: Request) -> str:
    """The signed-in account (or 'local' with AUTH=off)."""
    return (request.scope.get('session') or {}).get('user') or 'local'


def install_live(api: FastAPI, get_app) -> None:
    def redirect_uri(request: Request, provider: str) -> str:
        base = get_app().config.public_url or str(request.base_url).rstrip('/')
        return f'{base}/auth/{provider}/callback'

    def new_state(request: Request, provider: str) -> str:
        s = secrets.token_urlsafe(24)
        db = get_app().db
        db.put(f'oauth:{s}', {'user': user_of(request), 'provider': provider, 'exp': time.time() + STATE_TTL_S})
        return s

    def take_state(state: str | None, provider: str) -> dict | None:
        if not state:
            return None
        db = get_app().db
        rec = db.get(f'oauth:{state}')
        db.x('DELETE FROM kv WHERE key=?', (f'oauth:{state}',))
        if not rec or rec['provider'] != provider or rec['exp'] < time.time():
            return None
        return rec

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
                **a.connections()}

    @api.post('/api/setup')
    def setup_step(body: Step, request: Request):
        if body.step not in STEPS:
            raise HTTPException(400, f'unknown step {body.step}')
        user = user_of(request)
        done = progress(user)
        done[body.step] = int(time.time())
        get_app().db.put(f'setup:{user}', done)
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
        return RedirectResponse(google_http.auth_url(cfg.google_id, redirect_uri(request, 'google'),
                                                     new_state(request, 'google'), cfg.google_login_hint), 303)

    @api.get('/auth/google/callback')
    def google_callback(request: Request, code: str | None = None, state: str | None = None,
                        error: str | None = None):
        if error:
            return back('Google wasn’t connected' if error == 'access_denied' else f'Google: {error}')
        if not take_state(state, 'google') or not code:
            return back('That Google approval expired. Try again.')
        a = get_app()
        tok = google_http.exchange_code(code, a.config.google_id, a.config.google_secret,
                                        redirect_uri(request, 'google'))
        if not tok.get('refresh_token'):
            return back('Google didn’t grant offline access. Try again.')
        try:
            email = a.connect_google(tok['refresh_token'])
        except Exception as e:  # noqa: BLE001 - shown on the welcome screen
            return back(f'Google: {e}')
        return back(connected=f'google:{email}')

    # ---- Slack ------------------------------------------------------------------------------------------------------
    @api.get('/auth/slack/start')
    def slack_start(request: Request, another: int = 0):
        a = get_app()
        cfg = a.config
        if not cfg.slack_ready:
            return back('Slack isn’t set up on this server yet')
        q = {'client_id': cfg.slack_id, 'user_scope': ','.join(SLACK_USER_SCOPES),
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
        if not take_state(state, 'slack') or not code:
            return back('That Slack approval expired. Try again.')
        a = get_app()
        r = oauth_access(code, a.config.slack_id, a.config.slack_secret, redirect_uri(request, 'slack'))
        user = r.get('authed_user') or {}
        if not r.get('ok') or not user.get('access_token'):
            return back(f"Slack: {r.get('error', 'no user token')}")
        try:
            team = a.connect_slack(r['team']['id'], user['access_token'], user.get('id'))
        except Exception as e:  # noqa: BLE001 - shown on the welcome screen
            return back(f'Slack: {e}')
        return back(connected=f'slack:{team}')
