"""Production wiring: the engine on the real clock, a SQLite file, and the accounts Chris connected (Slack workspaces
and Google), each built from its stored token. The same attributes as SimApp, so the API serves either one.

Connecting a source (the OAuth callbacks in routes.py) adds its client to the running connectors and starts its
backfill in a background thread, so today's cards are being framed while Chris is still on the setup screens.
"""
from __future__ import annotations

import collections
import os
import sys
import threading

from .. import ingest
from ..connectors import Connectors
from ..db import DB
from ..engine import Engine
from ..persona import Personal
from ..push import Push, RecordingSender
from ..timeutil import RealClock, iso
from . import google_http
from .google_http import GoogleHTTP
from .guard import SelfOnlyGoogle, SelfOnlySlack
from .slack_http import SlackHTTP
from .vault import Vault, load_key


class Config:
    """OAuth apps and where the server is reachable, from the environment (server/README.md lists them)."""

    def __init__(self, env=os.environ):
        self.public_url = (env.get('PUBLIC_URL') or '').rstrip('/')
        self.google_id, self.google_secret = env.get('GOOGLE_CLIENT_ID'), env.get('GOOGLE_CLIENT_SECRET')
        self.slack_id, self.slack_secret = env.get('SLACK_CLIENT_ID'), env.get('SLACK_CLIENT_SECRET')
        self.slack_signing_secret = env.get('SLACK_SIGNING_SECRET')
        # the workspaces Chris should connect, in order (EquiStamp, MAIP); preselected on "Connect another workspace"
        self.slack_teams = [t.strip() for t in (env.get('SLACK_TEAMS') or '').split(',') if t.strip()]
        self.google_login_hint = env.get('GOOGLE_LOGIN_HINT') or None
        # GOOGLE=off: a Slack-only deployment; setup doesn't offer Google at all
        self.google_off = (env.get('GOOGLE') or '').lower() == 'off'
        # SLACK_SEND=bot: Chris's token only reads, a Verdict bot posts (routes.slack_scopes); default user
        self.slack_send = 'bot' if (env.get('SLACK_SEND') or '').lower() == 'bot' else 'user'
        # hidden safety switch: nothing is sent to anyone but the connected accounts' owner (live/guard.py).
        # 1/true/yes/on: every sign-in account; otherwise a comma-separated list of the accounts it applies to.
        v = (env.get('SELF_ONLY') or '').strip()
        self.self_only = v.lower() in ('1', 'true', 'yes', 'on')
        self.self_only_users = set() if self.self_only or v.lower() in ('', '0', 'false', 'no', 'off') else \
            {u.strip() for u in v.split(',') if u.strip()}

    def self_only_for(self, user: str | None) -> bool:
        return self.self_only or (user is not None and user in self.self_only_users)

    @property
    def google_ready(self) -> bool:
        return bool(self.google_id and self.google_secret) and not self.google_off

    @property
    def slack_ready(self) -> bool:
        return bool(self.slack_id and self.slack_secret)


class LiveApp:
    def __init__(self, db_path: str, data_dir: str, llm, push_sender=None, jit: int | None = 3,
                 config: Config | None = None, slack_factory=SlackHTTP, google_factory=GoogleHTTP,
                 background: bool = True, user: str | None = None):
        self.config = config or Config()
        self.user = user
        self.self_only = self.config.self_only_for(user)
        self.clock = RealClock()
        self.db = DB(db_path)
        self.vault = Vault(self.db, load_key(data_dir))
        self.conn = Connectors()
        self.llm = Personal(llm, self.owner_name)   # the prompts, rewritten for the name entered at setup
        self.push = Push(self.db, push_sender or RecordingSender(), self.clock)
        self.engine = Engine(self.db, self.conn, self.llm, self.push, self.clock, jit=jit, gmail_every_s=30)
        self.engine.inbox = collections.deque()
        self.engine.event_ok = self.sees_event
        self.actions = self.engine.actions
        self.actions.account_problem = self.vault.mark_error   # a send Slack refused for the grant: setup shows it
        self.slack_factory, self.google_factory = slack_factory, google_factory
        self.background = background
        if self.self_only:
            print(f"SELF_ONLY is on{' for ' + user if user else ''}: sends to anyone but the owner are withheld",
                  file=sys.stderr, flush=True)
        for a in self.vault.list():
            try:
                self._attach(a['key'], self.vault.secret(a['key']) or {})
            except Exception as e:  # noqa: BLE001 - a revoked token shouldn't stop the server; setup shows it
                print(f'connector {a["key"]} failed to start: {e}', file=sys.stderr, flush=True)
                self.vault.mark_error(a['key'], str(e))

    def owner_name(self) -> str | None:
        return self.db.get('owner_name')

    def set_owner_name(self, name: str):
        self.db.put('owner_name', ' '.join(name.split())[:60])

    @property
    def google(self):
        return self.conn.google

    def sees_event(self, payload: dict) -> bool:
        """A Slack event is this account's only if its own token is in that conversation: when two accounts connect the
        same workspace, Slack delivers each event once, and it is offered to both."""
        if payload.get('type') != 'event_callback':
            return True
        sa = self.conn.slack_by_team(payload.get('team_id'))
        ch = (payload.get('event') or {}).get('channel')
        return bool(sa and ch and sa.member_of(ch))

    # ---- connecting -------------------------------------------------------------------------------------------------
    def _attach(self, key: str, secret: dict):
        if key == 'google':
            g = self.google_factory(secret['refresh_token'], self.config.google_id, self.config.google_secret)
            prof = g.gmail_profile()
            if 'emailAddress' not in prof:
                raise RuntimeError(prof.get('error', {}).get('message', 'Gmail profile unavailable'))
            if self.self_only:
                g = SelfOnlyGoogle(g)
            with self.engine.lock:
                self.conn.set_google(g, prof['emailAddress'])
            return 'email:' + prof['emailAddress'], prof['emailAddress']
        client = self.slack_factory(secret['token'])
        # SLACK_SEND decides who posts, not which tokens happen to be stored: a bot token kept from an earlier bot-mode
        # connection is never attached in user mode, so everything goes out as Chris (no prefix, no hand-off)
        bot_mode = self.config.slack_send == 'bot'
        bot = self.slack_factory(secret['bot_token']) if bot_mode and secret.get('bot_token') else None
        if self.self_only:
            client = SelfOnlySlack(client)
            bot = SelfOnlySlack(bot) if bot else None
        with self.engine.lock:
            sa = self.conn.add_slack(key, client)
            sa.bot = bot
        if not bot_mode and 'scope' not in secret and hasattr(client, 'scopes'):
            # connected before the grant's scopes were stored: ask Slack once, and keep the answer
            scope = client.scopes()
            if scope is not None:
                secret = {**secret, 'scope': scope}
                self.vault.update_secret(key, secret)
        self.vault.mark_error(key, self.mode_mismatch(secret))
        return key, sa.team

    def mode_mismatch(self, secret: dict) -> str | None:
        """Why this Slack connection can't send the way SLACK_SEND says, or None. Shown on the account in setup, where
        Reconnect fixes it: the mode was changed after the connection was made, and its grant is the old mode's."""
        if self.config.slack_send == 'bot':
            if not secret.get('bot_token'):
                return 'Sending is set to the Verdict bot, but this connection has no bot. Reconnect Slack.'
            return None
        scope = secret.get('scope')   # the user token's granted scopes (connections made before this aren't known)
        if scope is not None and 'chat:write' not in scope.split(','):
            return 'Sending is set to post as you, but this connection can only read. Reconnect Slack.'
        return None

    def connect_google(self, refresh_token: str) -> str:
        """Store the token, attach the client, start the backfill. Returns the Gmail address."""
        account, email = self._attach('google', {'refresh_token': refresh_token})
        self.vault.put('google', 'google', email, {'refresh_token': refresh_token}, iso(self.clock.now()))
        self.start_backfill('google', account)
        return email

    def connect_slack(self, team_id: str, token: str, user_id: str | None = None, bot_token: str | None = None,
                      scope: str | None = None) -> str:
        """scope: the user token's granted scopes (authed_user.scope), kept so a later SLACK_SEND change can tell
        whether this grant can still send."""
        key = f'slack:{team_id}'
        secret = {'token': token, 'user_id': user_id, **({'bot_token': bot_token} if bot_token else {}),
                  **({'scope': scope} if scope is not None else {})}
        _, team = self._attach(key, secret)
        self.vault.put(key, 'slack', team, secret, iso(self.clock.now()))
        self.vault.mark_error(key, self.mode_mismatch(secret))   # put clears the error; a mismatch still shows
        self.start_backfill(key, key)
        return team

    def disconnect(self, key: str) -> bool:
        """Stop reading an account and forget its token (the account panel's Disconnect). The token is also handed
        back to the provider, best effort. Cards already framed from it stay. Returns False if it wasn't connected."""
        secret = self.vault.secret(key)
        if not any(a['key'] == key for a in self.vault.list()):
            return False
        with self.engine.lock:
            if key == 'google':
                self.conn.clear_google()
            else:
                self.conn.remove_slack(key)
        self.vault.delete(key)
        self.db.put(f'backfill:{key}', None)
        if key == 'google':
            self.db.put('gmail_history_id', None)
        try:
            if key == 'google' and secret:
                self.revoke_google(secret['refresh_token'])
            elif secret:
                self.slack_factory(secret['token']).call('auth.revoke')
                if secret.get('bot_token'):
                    self.slack_factory(secret['bot_token']).call('auth.revoke')
        except Exception as e:  # noqa: BLE001 - the token is gone from here either way
            print(f'revoking {key} failed: {e!r}', file=sys.stderr, flush=True)
        return True

    @staticmethod
    def revoke_google(token: str):
        google_http.revoke(token)

    def start_backfill(self, key: str, account: str):
        self.db.put(f'backfill:{key}', 'running')

        def run():
            try:
                n = ingest.backfill(self.db, self.conn, self.clock.now(), accounts=[account])
                self.db.put(f'backfill:{key}', 'done')
                print(f'backfill {key}: {n} messages', flush=True)
            except Exception as e:  # noqa: BLE001 - recorded for the setup screen and the log
                self.db.put(f'backfill:{key}', f'error: {e}')
                print(f'backfill {key} failed: {e!r}', file=sys.stderr, flush=True)

        if self.background:
            threading.Thread(target=run, daemon=True, name=f'backfill-{key}').start()
        else:
            run()

    def connections(self) -> dict:
        rows = {a['key']: a for a in self.vault.list()}
        g = rows.get('google')
        return {
            'name': self.owner_name(),
            'google': {'configured': self.config.google_ready, 'offered': not self.config.google_off, 'connected': bool(g and not g['error']),
                       'email': g['label'] if g else None, 'error': g['error'] if g else None,
                       'backfill': self.db.get('backfill:google')},
            'slack': {'configured': self.config.slack_ready,
                      'workspaces': [{'team_id': k.split(':', 1)[1], 'name': a['label'], 'error': a['error'],
                                      'backfill': self.db.get(f'backfill:{k}')}
                                     for k, a in rows.items() if a['provider'] == 'slack']},
        }
