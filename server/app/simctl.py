"""Simulation controls: step the paused clock to the next deck change or the next day, step back, or reinstall on a day.

  next_event()   advance to the next deck change (a card appears, or one leaves without Chris acting in the app)
  next_day()     advance 24 h; every deck change on the way is its own step, so Back event undoes them one at a time
  back_event()   restore the state before the most recent step
  back_day()     restore the newest state at least 24 h of simulated time earlier (or the install state)
  install(day)   start over, installed at 6 PM Central that day;  reset() reinstalls at the configured start

Stepping doesn't tick every minute: between ticks it jumps straight to the next moment something can happen (a message
arrives, a batch closes, a send's undo window ends, a Later block starts, a card expires). The pipeline works on message
times, so the cards are the same as in real time.

A snapshot is taken before every step: the database (SQLite backup), the stubs' writes (what the app sent, read marks,
calendar blocks), the clock and the panel log. Restoring one is exact. The model isn't rolled back: with the real model,
replaying a step calls it again (unless the model is cached, see below).

Look-ahead (`lookahead()`): whenever the state changes, a background thread copies the state into a shadow SimApp and
runs the next step there, assuming Chris will click Next event, while he is still reading the current card. Next to it a
prefetcher takes the upcoming messages into a second copy, cuts them into batches the way the pipeline does, and frames
them, earliest first, PARALLEL at a time, until the step has found the event. Framing a card is several model calls in
a row (write, read back, revise), so the step alone would find the event one card-chain at a time; with the prefetcher
it mostly waits on chains already running. With the model behind `llm_cache.CachedLLM`, the real step then finds its
calls answered (or waits on the ones still running). A newer state change cancels a look-ahead in progress.
"""
from __future__ import annotations

import bisect
import copy
import datetime as D
import itertools
import json
import sqlite3
import threading
import traceback

from concurrent.futures import ThreadPoolExecutor

from .engine import EXPIRE_D, PURGE_D, SimApp
from .pipeline import BATCH_S, FRAME_MAX, PARALLEL, eligible, frame_input, load_card
from .stubs import history as H
from .timeutil import CENTRAL, iso, local, parse

INSTALL_HOUR = 18           # "installed that evening"
EVENT_CAP_D = 7             # Next event gives up after a week of simulated time with no deck change
_SLACK_STATE = ('posted', 'last_read', 'extra_channels', 'injected')
_GOOGLE_STATE = ('sent', 'labels', 'app_events')
_REASON = {'decided': 'You decided it', 'withdrawn': 'Nothing left for Chris', 'expired': 'Open 7 days',
           'later': 'Later', 'dismissed': 'Dismissed'}


def install_time(day: str) -> D.datetime:
    return D.datetime.fromisoformat(day).replace(hour=INSTALL_HOUR, tzinfo=CENTRAL)


class SimControls:
    def __init__(self, get_app, set_app, make_app, start: D.datetime):
        """get_app/set_app read and replace the server's SimApp; make_app(start) builds a new one (same model, push)."""
        self.get_app, self.set_app, self.make_app = get_app, set_app, make_app
        self.start = start                     # Reset returns here
        self.lock = threading.Lock()           # one control at a time
        self.busy: str | None = None
        self.stack: list[dict] = []            # snapshots, oldest first
        self.log: list[dict] = []              # deck changes, for the panel
        # Chris's own messages never arrive during the simulation (the user is Chris), so they aren't events
        times = sorted({m.iso for ws in H.slack_workspaces().values() for m in ws.messages if m.user != ws.chris}
                       | {e.iso for e in H.emails() if not e.outbound})
        self.arrivals = times                  # every historical message time, for jumping ahead
        self.range = (local(parse(times[0])).date().isoformat(), local(parse(times[-1])).date().isoformat())
        self.gen = 0                           # look-ahead generation; a newer one cancels the older
        self.ahead: dict = {'state': 'idle'}
        self.cancelled = lambda: False         # set on a shadow copy of the controls

    # ---- look-ahead -------------------------------------------------------------------------------------------------
    def lookahead(self, background: bool = True):
        """Start working out the next event from the current state. Call with the engine lock held, so the snapshot is
        consistent."""
        self.gen += 1
        gen, snap, a = self.gen, self._snap('lookahead'), self.app
        self.ahead = {'state': 'running', 'from': iso(snap['now'])}
        if not background:
            return self._lookahead(gen, snap, a)
        threading.Thread(target=self._lookahead, args=(gen, snap, a), daemon=True).start()

    def _shadow(self, a: SimApp, snap: dict) -> 'SimControls':
        shadow = SimApp(snap['now'], paused=True, llm=a.llm, install=False, jit=a.engine.pipeline.jit,
                        chris_from=a.chris_from)
        ctl = copy.copy(self)
        ctl.get_app, ctl.log, ctl.stack = (lambda: shadow), [], []
        ctl._restore(snap)
        return ctl

    def _lookahead(self, gen: int, snap: dict, a: SimApp):
        ctls, found, pf = [], threading.Event(), None
        stale = lambda: self.gen != gen   # noqa: E731
        try:
            pre = self._shadow(a, snap); ctls.append(pre)
            ctl = self._shadow(a, snap); ctls.append(ctl)
            ctl.cancelled = stale
            pf = threading.Thread(target=self._prefetch, args=(pre, snap['now'], lambda: stale() or found.is_set()),
                                  daemon=True)
            pf.start()
            try:
                deltas, _, done = ctl._step()
            finally:
                found.set()
            if not stale():
                self.ahead = {'state': 'ready', 'from': iso(snap['now']), 'at': iso(ctl.app.clock.now()),
                              'changes': len(deltas), 'done': done}
        except _Cancelled:
            pass
        except Exception as e:   # noqa: BLE001 - a failed look-ahead only means the real step does the work
            traceback.print_exc()
            if not stale():
                self.ahead = {'state': 'failed', 'from': iso(snap['now']), 'error': repr(e)[:200]}
        finally:
            found.set()
            if pf:
                pf.join()   # its calls still run on the shadow database: close it only after
            snap['db'].close()
            for c in ctls:
                c.app.db.conn.close()

    def _prefetch(self, pre: 'SimControls', now: D.datetime, stop):
        """Frame the batches after `now`, earliest first, PARALLEL at a time, until stop(). Only the model calls count:
        the shadow they run on is thrown away. A batch's input is built as the step will build it (after the purge
        as of its close), in time order, and only its model calls run in parallel."""
        a = pre.app
        p = a.engine.pipeline
        try:
            end = now + D.timedelta(days=EVENT_CAP_D)
            a.clock.set(end)
            a.engine.ingest(end)
            work = []
            for conv in [r['conv_id'] for r in a.db.all('SELECT DISTINCT conv_id FROM messages WHERE handled=0')]:
                batch = []
                for m in a.db.all('SELECT * FROM messages WHERE conv_id=? AND handled=0 ORDER BY ts, id', (conv,)):
                    if batch and (m['is_chris'] or (parse(m['ts']) - parse(batch[-1]['ts'])).total_seconds() > BATCH_S):
                        work.append((batch[-1]['ts'], conv, batch)); batch = []
                    if not m['is_chris']:
                        batch.append(m)
                if batch and (end - parse(batch[-1]['ts'])).total_seconds() >= BATCH_S:
                    work.append((batch[-1]['ts'], conv, batch))
            work.sort(key=lambda w: (w[0], w[1]))
            slots, n = threading.BoundedSemaphore(PARALLEL), 0
            with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
                for at, conv, b in work:
                    if stop():
                        break
                    if not eligible(a.db, b, p._cands(conv, at)):
                        continue
                    close = parse(at) + D.timedelta(seconds=BATCH_S)
                    a.db.x("UPDATE messages SET text='', purged=1 WHERE purged=0 AND ts<?",
                           (iso(close - D.timedelta(days=PURGE_D)),))
                    user = frame_input(a.db, b[-FRAME_MAX:], scheduling=a.conn.scheduling)
                    slots.acquire()
                    if stop():
                        slots.release()
                        break
                    f = ex.submit(p._frame, b, None, user)
                    f.add_done_callback(lambda _f: slots.release())
                    n += 1
            return n
        except Exception:   # noqa: BLE001 - the prefetcher only saves time; the step does the work either way
            traceback.print_exc()
            return 0

    # ---- state ------------------------------------------------------------------------------------------------------
    @property
    def app(self) -> SimApp:
        return self.get_app()

    def open_cards(self) -> dict[str, dict]:
        return {r['id']: r for r in self.app.db.all("SELECT id, state FROM cards WHERE state='open'")}

    def _snap(self, label: str) -> dict:
        a = self.app
        mem = sqlite3.connect(':memory:', check_same_thread=False)
        with a.db.lock:
            a.db.conn.backup(mem)
        return {'db': mem, 'now': a.clock.now(), 'label': label, 'log': len(self.log),
                'slack': {k: {f: copy.deepcopy(getattr(s, f)) for f in _SLACK_STATE} for k, s in a.slack.items()},
                'google': {f: copy.deepcopy(getattr(a.google, f)) for f in _GOOGLE_STATE}, 'ids': self._ids()}

    def _ids(self) -> int:
        """The Google stub's id counter, read without losing the value it would hand out next."""
        g = self.app.google
        n = next(g._ids)
        g._ids = itertools.count(n)
        return n

    def _restore(self, s: dict):
        a = self.app
        with a.db.lock:
            s['db'].backup(a.db.conn)
        for k, fields in s['slack'].items():
            for f, v in fields.items(): setattr(a.slack[k], f, copy.deepcopy(v))
        for f, v in s['google'].items(): setattr(a.google, f, copy.deepcopy(v))
        a.google._ids = itertools.count(s['ids'])
        a.clock.set(s['now'])
        del self.log[s['log']:]

    # ---- stepping ---------------------------------------------------------------------------------------------------
    def _next_wake(self, now: D.datetime) -> D.datetime | None:
        """The next moment a tick can change anything, or None when nothing is left."""
        a, n = self.app, iso(now)
        cands = []
        i = bisect.bisect_right(self.arrivals, n)
        if i < len(self.arrivals): cands.append(self.arrivals[i])
        for s in a.slack.values():
            cands += [m.iso for m in s.injected + s.posted if m.iso > n]
        cands += [e.iso for e in a.google.sent if e.iso > n]
        db = a.db
        pend = db.one('SELECT MAX(ts) t FROM messages WHERE handled=0')['t']
        if pend:
            close = iso(parse(pend) + D.timedelta(seconds=BATCH_S + 1))
            if close > n: cands.append(close)
            else:
                cands.append(iso(now + D.timedelta(seconds=1)))   # closed batches waiting
        for q in ("SELECT MIN(execute_after) t FROM outbox WHERE status='pending'",
                  "SELECT MIN(execute_after) t FROM decisions WHERE status='pending'",
                  "SELECT MIN(later_start) t FROM cards WHERE state='later'"):
            t = db.one(q)['t']
            if t: cands.append(max(t, iso(now + D.timedelta(seconds=1))))
        oldest = db.one("SELECT MIN(opened_ts) t FROM cards WHERE state='open'")['t']
        if oldest: cands.append(iso(parse(oldest) + D.timedelta(days=EXPIRE_D, seconds=1)))
        cands = [c for c in cands if c > n]
        if not cands: return None
        # a message stamped exactly at a tick arrives on the next one (events are half-open), so land just after it
        return parse(min(cands)) + D.timedelta(milliseconds=1)

    def _open_n(self) -> int:
        return self.app.db.one("SELECT COUNT(*) n FROM cards WHERE state='open'")['n']

    def _deltas(self, before: dict, now: D.datetime) -> list[dict]:
        after = self.open_cards()
        out = []
        for cid in after.keys() - before.keys():
            c = load_card(self.app.db, cid)
            out.append({'kind': 'add', 'id': cid, 'title': c['content'].get('title', ''), 'at': iso(now),
                        'chat': c['content'].get('source', {}).get('chat', ''),
                        'reason': 'Back from Later' if c['later_start'] else c['content'].get('summary', '')})
        for cid in before.keys() - after.keys():
            c = load_card(self.app.db, cid)
            out.append({'kind': 'remove', 'id': cid, 'title': c['content'].get('title', ''), 'at': iso(now),
                        'chat': c['content'].get('source', {}).get('chat', ''),
                        'reason': c.get('resolution') or _REASON.get(c['state'], c['state'])})
        return out

    def _step(self, until: D.datetime | None = None) -> tuple[list[dict], int, bool]:
        """Tick from wake to wake until the deck changes, `until` passes, or the data ends.
        Returns (deltas, ticks, done)."""
        a = self.app
        cap = until or a.clock.now() + D.timedelta(days=EVENT_CAP_D)
        before, ticks = self.open_cards(), 0
        while True:
            if self.cancelled():
                raise _Cancelled
            t = self._next_wake(a.clock.now())
            if t is None or t > cap:
                if until and a.clock.now() < until:
                    a.clock.set(until); a.engine.tick(); ticks += 1
                    d = self._deltas(before, until)
                    self.log += d
                    return d, ticks, False
                return [], ticks, t is None
            a.clock.set(t)
            a.engine.tick(); ticks += 1
            d = self._deltas(before, t)
            if d:
                self.log += d
                return d, ticks, False

    def _run(self, name: str, fn):
        if not self.lock.acquire(blocking=False):
            raise RuntimeError('busy: another control is still running')
        try:
            self.busy = name
            with self.app.engine.lock:
                self.app.clock.pause()
                return fn()
        finally:
            self.busy = None
            self.lock.release()

    # ---- controls ---------------------------------------------------------------------------------------------------
    def next_event(self) -> dict:
        def go():
            snap = self._snap('next event')
            deltas, ticks, done = self._step()
            if deltas: self.stack.append(snap)
            else: snap['db'].close()   # nothing visible changed: what ran (sends, quiet batches) joins the current step
            return {'action': 'next_event', 'done': done, 'deltas': deltas, 'ticks': ticks}
        return self._run('next event', go)

    def next_day(self) -> dict:
        def go():
            target = self.app.clock.now() + D.timedelta(days=1)
            deltas, ticks = [], 0
            while self.app.clock.now() < target:
                snap = self._snap('next day')
                d, n, done = self._step(until=target)
                ticks += n
                if d:
                    self.stack.append(snap); deltas += d
                else:
                    snap['db'].close()
                if done: break
            return {'action': 'next_day', 'done': False, 'deltas': deltas, 'ticks': ticks, 'until': iso(target)}
        return self._run('next day', go)

    def _back(self, pick) -> dict:
        if not self.stack:
            return {'action': 'back', 'done': True}
        s = pick()
        self._restore(s)
        s['db'].close()
        return {'action': 'back', 'done': False, 'now': iso(self.app.clock.now()), 'was': s['label']}

    def back_event(self) -> dict:
        return self._run('back event', lambda: self._back(self.stack.pop))

    def back_day(self) -> dict:
        def pick():
            target = self.app.clock.now() - D.timedelta(days=1)
            s = self.stack.pop()
            while s['now'] > target and self.stack:
                s['db'].close()
                s = self.stack.pop()
            return s
        return self._run('back day', lambda: self._back(pick))

    def install(self, day: str | None = None) -> dict:
        start = install_time(day) if day else self.start
        d = local(start).date().isoformat()
        if not (self.range[0] <= d <= self.range[1]):
            raise ValueError(f'{d} is outside the data ({self.range[0]} to {self.range[1]})')

        def go():
            for s in self.stack: s['db'].close()
            self.stack, self.log = [], []
            self.set_app(self.make_app(start))
            self.app.clock.pause()
            self.app.engine.tick()
            return {'action': 'install', 'day': d, 'deltas': [], 'open': self._open_n()}
        if not self.lock.acquire(blocking=False):
            raise RuntimeError('busy: another control is still running')
        try:
            self.busy = 'install'
            return go()
        finally:
            self.busy = None
            self.lock.release()

    def reset(self) -> dict:
        return self.install(None)

    # ---- the panel --------------------------------------------------------------------------------------------------
    def _describe(self, t: D.datetime) -> str:
        a, n = self.app, iso(t - D.timedelta(milliseconds=1))
        for s in a.slack.values():
            for m in s.ws.messages + s.injected:
                if m.iso == n:
                    ch = s._channels().get(m.channel)
                    who = s.ws.users.get(m.user, '')
                    return f"{who} in {ch.name if ch and ch.kind != 'im' else 'a DM'}" if who else 'Slack message'
        for e in H.emails():
            if e.iso == n: return f'Email: {e.subject}' if e.subject else 'Email'
        return 'Pipeline work (a batch closes, a send goes out, or a card comes due)'

    def state(self) -> dict:
        a = self.app
        llm = getattr(a.llm, 'stats', None)
        model = {'name': 'Claude' if llm else 'Stub model', 'calls': (llm or {}).get('calls', 0),
                 'cost_usd': round((llm or {}).get('cost_usd', 0.0), 3)}
        model['cached'] = getattr(a.llm, 'hits', 0)
        base = {'busy': self.busy, 'range': list(self.range), 'start_day': local(self.start).date().isoformat(),
                'model': model, 'ahead': self.ahead}
        if self.busy:
            return base
        with a.engine.lock:
            now = a.clock.now()
            inst = a.db.get('install_ts')
            wake = self._next_wake(now)
            cards = [load_card(a.db, r['id']) for r in a.db.all("SELECT id FROM cards WHERE state='open' ORDER BY opened_ts")]
            counts = {r['state']: r['n'] for r in a.db.all('SELECT state, COUNT(*) n FROM cards GROUP BY state')}
            outbox = a.db.all('SELECT kind, target, text, status, execute_after, done_ts, error FROM outbox '
                              'ORDER BY id DESC LIMIT 30')
            pushes = a.db.all('SELECT kind, title, body, ts FROM pushes ORDER BY id DESC LIMIT 30')
        installed = parse(inst) if inst else now
        end = D.date.fromisoformat(self.range[1])
        return dict(base, now=iso(now), now_local=local(now).strftime('%a %b %-d, %-I:%M %p'),
                    installed_at=iso(installed), installed_day=local(installed).date().isoformat(),
                    day_n=(local(now).date() - local(installed).date()).days + 1,
                    days_available=(end - local(installed).date()).days + 1,
                    next={'at': iso(wake), 'what': self._describe(wake)} if wake else None,
                    can_back=bool(self.stack), steps=len(self.stack), paused=a.clock.paused,
                    cards=[{'id': c['id'], 'title': c['content'].get('title', ''),
                            'chat': c['content'].get('source', {}).get('chat', ''), 'opened': c['opened_ts'],
                            'versions': c['versions']} for c in cards],
                    counts=counts, log=self.log[-80:],
                    outbox=[dict(o, target=_target(o['target'])) for o in outbox], pushes=pushes)


class _Cancelled(Exception):
    pass


def _target(raw: str) -> str:
    try: t = json.loads(raw)
    except (TypeError, ValueError): return str(raw)
    if not isinstance(t, dict): return str(t)
    return 'your calendar' if t.get('type') == 'calendar' else (t.get('who') or t.get('type') or '')
