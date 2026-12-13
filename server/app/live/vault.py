"""Connected accounts and their OAuth tokens, stored in SQLite encrypted with a Fernet key, so a copied database file
alone leaks nothing (BACKEND-PLAN.md "Secrets").

The key is `TOKEN_KEY` (from `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`),
or, without it, a key generated once into `<data>/token.key` (0600). Keep it outside the database's backups.
"""
from __future__ import annotations

import json
import os

from cryptography.fernet import Fernet, InvalidToken

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  key TEXT PRIMARY KEY,        -- google | slack:<team_id>
  provider TEXT NOT NULL,      -- google | slack
  label TEXT,                  -- the address or workspace name, shown on the welcome screen
  secret TEXT NOT NULL,        -- Fernet(JSON) of the tokens
  created_ts TEXT NOT NULL,
  error TEXT                   -- set when the token stopped working
);
"""


def load_key(data_dir: str) -> bytes:
    if os.environ.get('TOKEN_KEY'):
        return os.environ['TOKEN_KEY'].encode()
    path = os.path.join(data_dir, 'token.key')
    if not os.path.exists(path):
        os.makedirs(data_dir, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(Fernet.generate_key())
    return open(path, 'rb').read().strip()


class Vault:
    def __init__(self, db, key: bytes):
        self.db = db
        self.f = Fernet(key)
        db.conn.executescript(SCHEMA)

    def put(self, key: str, provider: str, label: str, secret: dict, now: str):
        token = self.f.encrypt(json.dumps(secret).encode()).decode()
        self.db.x('INSERT INTO accounts(key, provider, label, secret, created_ts) VALUES(?,?,?,?,?) '
                  'ON CONFLICT(key) DO UPDATE SET label=excluded.label, secret=excluded.secret, error=NULL',
                  (key, provider, label, token, now))

    def update_secret(self, key: str, secret: dict):
        self.db.x('UPDATE accounts SET secret=? WHERE key=?', (self.f.encrypt(json.dumps(secret).encode()).decode(), key))

    def secret(self, key: str) -> dict | None:
        r = self.db.one('SELECT secret FROM accounts WHERE key=?', (key,))
        if not r:
            return None
        try:
            return json.loads(self.f.decrypt(r['secret'].encode()))
        except InvalidToken:
            return None

    def mark_error(self, key: str, error: str | None):
        self.db.x('UPDATE accounts SET error=? WHERE key=?', (error, key))

    def list(self) -> list[dict]:
        return self.db.all('SELECT key, provider, label, created_ts, error FROM accounts ORDER BY created_ts')

    def delete(self, key: str):
        self.db.x('DELETE FROM accounts WHERE key=?', (key,))
