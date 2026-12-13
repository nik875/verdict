"""SQLite store. One file, one process, one user. JSON columns hold the card content and action lists."""
from __future__ import annotations

import json
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);

-- every message the app has ingested, from any source
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,            -- slack:<team>:<channel>:<ts> or gmail:<id>
  source TEXT NOT NULL,           -- slack | email
  account TEXT NOT NULL,          -- slack:equistamp | slack:maip | email:<address>
  conv_id TEXT NOT NULL,          -- slack:<team>:<channel> or gmail:<threadId>
  conv_title TEXT, conv_type TEXT,-- dm | group | email
  sender TEXT, sender_id TEXT,
  is_chris INTEGER NOT NULL DEFAULT 0,
  app_sent INTEGER NOT NULL DEFAULT 0,   -- sent by this app (never counts as Chris replying himself)
  ts TEXT NOT NULL,               -- ISO UTC
  text TEXT,
  ref TEXT,                       -- JSON: platform coordinates (channel+ts, or gmail id + Message-ID)
  mentions_chris INTEGER NOT NULL DEFAULT 0,
  handled INTEGER NOT NULL DEFAULT 0,    -- consumed by the pipeline
  purged INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_conv ON messages(conv_id, ts);
CREATE INDEX IF NOT EXISTS messages_pending ON messages(handled, conv_id, ts);
CREATE INDEX IF NOT EXISTS messages_sender ON messages(sender, ts);

CREATE TABLE IF NOT EXISTS cards (
  id TEXT PRIMARY KEY,
  conv_id TEXT NOT NULL,
  state TEXT NOT NULL,            -- open | later | dismissed | decided | withdrawn | expired
  content TEXT NOT NULL,          -- JSON: the latest framed card (APP-SPEC schema + resolved actions)
  versions INTEGER NOT NULL DEFAULT 1,
  opened_ts TEXT NOT NULL,        -- arrival of the ask (first message)
  updated_ts TEXT NOT NULL,
  last_push_ts TEXT,
  closed_ts TEXT,
  decided_by TEXT,                -- 'app:<decision id>' or the id of Chris's own reply
  resolution TEXT,
  muted_until TEXT,
  later_start TEXT, later_end TEXT, later_event_id TEXT,
  needs_reframe INTEGER NOT NULL DEFAULT 0,
  from_card TEXT
);
CREATE INDEX IF NOT EXISTS cards_conv ON cards(conv_id, opened_ts);
CREATE INDEX IF NOT EXISTS cards_state ON cards(state, opened_ts);

CREATE TABLE IF NOT EXISTS card_messages (
  card_id TEXT NOT NULL, message_id TEXT NOT NULL,
  presented INTEGER NOT NULL DEFAULT 0,   -- shown to Chris on the card; only these may be marked read
  PRIMARY KEY (card_id, message_id)
);

CREATE TABLE IF NOT EXISTS proposals (
  id TEXT PRIMARY KEY, card_id TEXT NOT NULL, base TEXT, transcript TEXT NOT NULL,
  summary TEXT, actions TEXT NOT NULL, clarify TEXT, created_ts TEXT NOT NULL
);

-- the card's chat: questions from the "?" chat (ask) and instructions from the mic, keyboard or chat (do)
CREATE TABLE IF NOT EXISTS chat (
  id INTEGER PRIMARY KEY AUTOINCREMENT, card_id TEXT NOT NULL,
  kind TEXT NOT NULL,             -- ask | do
  q TEXT NOT NULL, a TEXT, proposal_id TEXT, ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_card ON chat(card_id, id);

CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY, card_id TEXT NOT NULL, choice TEXT NOT NULL, label TEXT,
  status TEXT NOT NULL,           -- pending | done | failed | undone
  created_ts TEXT NOT NULL, execute_after TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  decision_id TEXT, card_id TEXT,
  kind TEXT NOT NULL,             -- send | calendar
  target TEXT NOT NULL,           -- JSON: resolved destination
  text TEXT,                      -- final text, tag included
  execute_after TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',  -- pending | sent | failed | cancelled | withheld (SELF_ONLY) | handoff (Chris sends it himself, SLACK_SEND=bot)
  platform_id TEXT, attempts INTEGER NOT NULL DEFAULT 0, error TEXT, done_ts TEXT
);

CREATE TABLE IF NOT EXISTS push_subscriptions (endpoint TEXT PRIMARY KEY, sub TEXT NOT NULL, created_ts TEXT);
CREATE TABLE IF NOT EXISTS pushes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, card_id TEXT, kind TEXT, title TEXT, body TEXT, ts TEXT, delivered INTEGER
);
CREATE TABLE IF NOT EXISTS read_cursors (conv_id TEXT PRIMARY KEY, ts TEXT NOT NULL);
"""


class DB:
    def __init__(self, path: str = ':memory:'):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            if path != ':memory:':
                self.conn.execute('PRAGMA journal_mode=WAL')
            self.conn.executescript(SCHEMA)

    def x(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args)

    def all(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args=()) -> dict | None:
        with self.lock:
            r = self.conn.execute(sql, args).fetchone()
            return dict(r) if r else None

    def tx(self):
        """Use as `with db.tx():` for an atomic group of writes."""
        return _Tx(self)

    def get(self, key: str, default=None):
        r = self.one('SELECT value FROM kv WHERE key=?', (key,))
        return json.loads(r['value']) if r else default

    def put(self, key: str, value):
        self.x('INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
               (key, json.dumps(value)))


class _Tx:
    def __init__(self, db: DB): self.db = db

    def __enter__(self):
        self.db.lock.acquire(); self.db.conn.execute('BEGIN')
        return self.db

    def __exit__(self, et, ev, tb):
        try:
            self.db.conn.execute('ROLLBACK' if et else 'COMMIT')
        finally:
            self.db.lock.release()
