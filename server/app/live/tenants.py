"""One LiveApp per sign-in account, so accounts never share data.

Each account gets its own folder, `<data>/users/<name>/` (mode 0700), holding its own SQLite database: its connected
Slack workspaces and Google account, its cards, decisions, outbox, push subscriptions and setup progress. Nothing is
shared between accounts but the model client and the push sender. A request is served by the signed-in account's app
(api.py picks it from the session); the ticker ticks every account's app.

- Accounts are the sign-in file's (`known(name)`): an account removed from it is no longer served or ticked.
- `LEGACY_DB_OWNER=<name>`: the single database the server used before accounts were separated
  (`<data>/verdict.db`) becomes that account's, once. Without it the old file is left alone and nobody sees it.
- `Single(app)` is the same interface over one ready app, for tests and `create_app(LiveApp(...))`.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import threading
from typing import Callable

# a username, or an email address (sign-up accounts are named by their address)
NAME_OK = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.+@-]{0,253}$')


class Single:
    """Every account is served by one app (tests, and a server built around a ready LiveApp)."""

    def __init__(self, app):
        self.app = app

    def get(self, user: str | None):
        return self.app

    def all(self) -> list:
        return [self.app]

    def for_team(self, team_id: str | None) -> list:
        return [self.app]


class Tenants:
    def __init__(self, data_dir: str, make: Callable[[str, str, str], object], known: Callable[[str], bool],
                 legacy_owner: str | None = None):
        """`make(user, db_path, user_dir)` builds one account's LiveApp."""
        self.root = os.path.join(data_dir, 'users')
        self.make, self.known = make, known
        self.apps: dict[str, object] = {}
        self.lock = threading.Lock()
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        self._adopt_legacy(data_dir, legacy_owner)

    def _dir(self, user: str) -> str:
        if not NAME_OK.match(user or ''):
            raise ValueError(f'not a usable account name: {user!r}')
        return os.path.join(self.root, user)

    def _adopt_legacy(self, data_dir: str, owner: str | None):
        old = os.path.join(data_dir, 'verdict.db')
        if not os.path.exists(old):
            return
        if not owner:
            print(f'tenants: {old} (from before accounts were separated) is not served; set LEGACY_DB_OWNER to give it '
                  f'to an account', file=sys.stderr, flush=True)
            return
        d = self._dir(owner)
        if os.path.exists(os.path.join(d, 'verdict.db')):
            print(f'tenants: {owner} already has a database; {old} left in place', file=sys.stderr, flush=True)
            return
        os.makedirs(d, mode=0o700, exist_ok=True)
        for suffix in ('', '-wal', '-shm'):
            if os.path.exists(old + suffix):
                shutil.move(old + suffix, os.path.join(d, 'verdict.db' + suffix))
        key = os.path.join(data_dir, 'token.key')
        if os.path.exists(key) and not os.path.exists(os.path.join(d, 'token.key')):
            shutil.copy2(key, os.path.join(d, 'token.key'))
        print(f'tenants: the old shared database is now {owner}\'s', file=sys.stderr, flush=True)

    def get(self, user: str | None):
        """The account's app, built on first use. None for a name that isn't a current account."""
        if not user or not self.known(user):
            return None
        with self.lock:
            a = self.apps.get(user)
            if a is None:
                d = self._dir(user)
                os.makedirs(d, mode=0o700, exist_ok=True)
                os.chmod(d, 0o700)
                a = self.apps[user] = self.make(user, os.path.join(d, 'verdict.db'), d)
            return a

    def load_existing(self):
        """Build the app of every current account that has a folder, so their accounts are read before they sign in."""
        for name in sorted(os.listdir(self.root)):
            if NAME_OK.match(name) and os.path.exists(os.path.join(self.root, name, 'verdict.db')):
                try:
                    self.get(name)
                except Exception as e:  # noqa: BLE001 - one broken account mustn't stop the others
                    print(f'tenants: {name} failed to start: {e!r}', file=sys.stderr, flush=True)

    def all(self) -> list:
        with self.lock:
            return [a for u, a in self.apps.items() if self.known(u)]

    def for_team(self, team_id: str | None) -> list:
        """The apps with that Slack workspace connected. Each still checks the conversation is its account's own."""
        return [a for a in self.all() if a.conn.slack_by_team(team_id)]
