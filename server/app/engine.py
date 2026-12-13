"""The background loop, and the wiring that builds the app.

One `tick(now)` does, in order:
  1. take in new messages (Slack events; in the sim, the stub's events since the last tick. Gmail history poll);
  2. run the pipeline;
  3. send what the outbox has due (after each decision's undo window);
  4. expire open cards older than 7 days, bring Later cards back at their block time (re-framed if more arrived);
  5. purge message text older than 8 days (the context window is 7).

`build_sim` wires everything to the historical stubs, with a simulated clock and the stub model, so the whole app runs
on Chris's real week without touching Slack, Google or the API.
"""
from __future__ import annotations

import datetime as D
import threading
import time

from . import ingest
from .actions import Actions
from .connectors import Connectors
from .db import DB
from .pipeline import Pipeline, load_card
from .push import Push, RecordingSender
from .timeutil import SimClock, iso, parse

EXPIRE_D = 7
PURGE_D = 8


class Engine:
    def __init__(self, db, conn, llm, push, clock, sim: bool = False, jit: int | None = None,
                 gmail_every_s: float = 0):
        self.db, self.conn, self.llm, self.push, self.clock, self.sim = db, conn, llm, push, clock, sim
        self.gmail_every_s = gmail_every_s     # production polls Gmail every 30 s, not every tick
        self._gmail_at = 0.0
        self.inbox = None                      # production: a queue of Slack event payloads (see LiveApp)
        self.event_ok = None                   # production: is this queued event this account's? (LiveApp.sees_event)
        self.pipeline = Pipeline(db, conn, llm, push, jit=jit)
        self.actions = Actions(db, conn, llm, push, clock)
        self.lock = threading.RLock()

    def install(self):
        """First connection: backfill, unless already done."""
        with self.lock:
            if self.db.get('install_ts') is None:
                ingest.backfill(self.db, self.conn, self.clock.now())

    def tick(self, now: D.datetime | None = None) -> dict:
        with self.lock:
            now = now or self.clock.now()
            out = {'now': iso(now), 'ingested': self.ingest(now)}
            out['pipeline'] = self.pipeline.process(now)
            out['sent'] = self.actions.process_outbox()
            out['expired'] = self.expire(now)
            out['resurfaced'] = self.resurface(now)
            out['purged'] = self.purge(now)
            self.db.put('last_tick', iso(now))
            return out

    def poll_soon(self):
        """Poll Gmail on the next tick, not when the interval next runs out. Slack needs nothing: its events are pushed."""
        self._gmail_at = 0.0

    def ingest(self, now: D.datetime) -> int:
        n = 0
        if self.sim:
            after, until = self.db.get('slack_events_after'), iso(now)
            for sa in self.conn.slack.values():
                for p in sa.client.events_between(after, until):
                    if ingest.slack_event(self.db, self.conn, p):
                        n += 1
            self.db.put('slack_events_after', until)
        while self.inbox:
            p = self.inbox.popleft()
            if self.event_ok and not self.event_ok(p):
                continue
            if ingest.slack_event(self.db, self.conn, p):
                n += 1
        if not self.gmail_every_s or time.monotonic() >= self._gmail_at:
            self._gmail_at = time.monotonic() + self.gmail_every_s
            n += ingest.gmail_poll(self.db, self.conn)
        return n

    def expire(self, now: D.datetime) -> int:
        cut = iso(now - D.timedelta(days=EXPIRE_D))
        return self.db.x("UPDATE cards SET state='expired', closed_ts=?, updated_ts=? WHERE state IN ('open','queued') AND opened_ts<?",
                         (iso(now), iso(now), cut)).rowcount

    def resurface(self, now: D.datetime) -> list[str]:
        out = []
        for c in self.db.all("SELECT id, needs_reframe FROM cards WHERE state='later' AND later_start<=?", (iso(now),)):
            if self.db.one("SELECT 1 FROM decisions WHERE card_id=? AND choice='later' AND status='pending'", (c['id'],)):
                continue   # the block isn't on the calendar yet
            card = load_card(self.db, c['id'])
            self.db.x("UPDATE cards SET state='open', updated_ts=?, last_push_ts=? WHERE id=?",
                      (iso(now), iso(now), c['id']))
            if c['needs_reframe'] and self.pipeline.reframe(load_card(self.db, c['id']), iso(now)) == 'withdrawn':
                out.append(c['id']); continue
            self.push.notify(load_card(self.db, card['id']), 'resurface')
            out.append(c['id'])
        return out

    def purge(self, now: D.datetime) -> int:
        cut = iso(now - D.timedelta(days=PURGE_D))
        return self.db.x("UPDATE messages SET text='', purged=1 WHERE purged=0 AND ts<?", (cut,)).rowcount


class SimApp:
    """Everything, wired to the historical stubs."""

    def __init__(self, start: D.datetime, db_path: str = ':memory:', speed: float = 1.0, paused: bool = True,
                 llm=None, push_sender=None, install: bool = True, jit: int | None = None,
                 chris_from: D.datetime | None = None):
        from .stubs.google_stub import GoogleStub
        from .stubs.llm_stub import StubLLM
        from .stubs.slack_stub import SlackStub
        self.clock = SimClock(start, speed=speed, paused=paused)
        self.db = DB(db_path)
        # from the install on, the user is Chris: his own messages in the export after it never arrive
        self.chris_from = chris_from or start
        self.slack = {acc: SlackStub(acc, self.clock, iso(self.chris_from)) for acc in ('slack:equistamp', 'slack:maip')}
        self.google = GoogleStub(self.clock, iso(self.chris_from))
        self.conn = Connectors(self.slack, self.google)
        self.llm = llm or StubLLM()
        self.push = Push(self.db, push_sender or RecordingSender(), self.clock)
        self.engine = Engine(self.db, self.conn, self.llm, self.push, self.clock, sim=True, jit=jit)
        self.actions = self.engine.actions
        if install:
            self.engine.install()

    def run_until(self, t: D.datetime, step_s: int = 60) -> list[dict]:
        """Advance the paused clock to t in steps, ticking at each one."""
        logs = []
        while self.clock.now() < t:
            self.clock.set(min(t, self.clock.now() + D.timedelta(seconds=step_s)))
            logs.append(self.engine.tick())
        return logs

    def advance(self, seconds: float) -> dict:
        self.clock.advance(seconds)
        return self.engine.tick()


def sim_start_default() -> D.datetime:
    # 08:00 Central, Tuesday Nov 3: the most varied stretch in the data (Chris answers in ~16 conversations over the
    # next three days, none above a tenth of the traffic). Dec 10-12 has email but is thin and mostly the PR agency.
    return parse('2026-11-03T14:00:00.000Z')
