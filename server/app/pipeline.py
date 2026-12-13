"""The card pipeline (APP-SPEC "Pipeline"), incremental and persistent. It is `eval/stream.py`'s `run_thread` run one
batch at a time over the message store, with the same model inputs.

For each conversation with unhandled messages, in time order:
- Chris's own message (sent outside the app) decides the conversation's open cards. The app's own sends don't.
- Inbound messages are cut into batches: a gap over 60 seconds, or a message from Chris, ends a batch. A batch is
  processed only once it has closed (60 seconds after its last message), so a burst is never split.
- A batch is routed against the conversation's cards from the last min(7 days, time since install), then joins an open
  card (re-framed, or withdrawn if nothing is left for Chris), is absorbed by a Later, dismissed, decided or withdrawn
  card, or is framed as a new card.

Just in time (`jit=N`, what the server runs): batching, Chris's own replies and the free prefilter happen every tick,
but the model (route and frame) is called only while fewer than N cards are open, oldest closed batch first, at most
one batch per tick so the engine lock is released between calls. Batches wait, unframed, until the deck needs them.
A waiting batch that Chris answers himself is dropped without a model call, and one older than 7 days is dropped as
stale. `jit=None` frames every batch as soon as it closes (the eval's behaviour, and what the tests use).

Times inside the pipeline are message times, not the wall clock, so a simulation that jumps ahead by hours produces
the same cards as one that plays in real time.
"""
from __future__ import annotations

import datetime as D
import hashlib
import json

from . import contract as C
from .recipients import card_context, resolve_all
from .timeutil import iso, local, local_midnight, parse

BATCH_S = 60
WINDOW_D = 7
CONTEXT_N = 12
FRAME_MAX = 25
MUTED = ('later', 'dismissed')
SOURCE_LABEL = {'slack': 'Slack', 'email': 'Email'}


# ---- model inputs (same text as eval/pipeline/frame.py and eval/stream.py) -----------------------------------------
def fmt(m: dict, limit: int = 1500) -> str:
    who = 'CHRIS' if m['is_chris'] else m['sender']
    body = ' '.join((m['text'] or '').split())[:limit]
    return f"[{m['id']}] {local(parse(m['ts'])).strftime('%Y-%m-%d %H:%M')} {who}: {body}"


def frame_input(db, msgs: list[dict], existing: dict | None = None) -> str:
    m0, last = msgs[0], msgs[-1]
    src = 'email' if m0['source'] == 'email' else f"{m0['source']} {m0['conv_type']}"
    parts = [f"Current time (Chris reviewing): {local(parse(last['ts'])).strftime('%Y-%m-%d %H:%M')} Central",
             f"Conversation: {m0['conv_title']} ({src})"]
    prior = db.all('SELECT * FROM messages WHERE conv_id=? AND ts<? ORDER BY ts DESC LIMIT ?',
                   (m0['conv_id'], m0['ts'], CONTEXT_N))[::-1]
    if prior:
        parts += ['', 'PRIOR MESSAGES IN THIS THREAD (context only):'] + [fmt(m, 500) for m in prior]
    parts += ['', 'BURST:'] + [fmt(m) for m in msgs]
    s = '\n'.join(parts)
    if existing:
        s += f"\n\nEXISTING CARD (already shown to Chris): {existing['title']} — {existing['summary']}"
    return s


def route_input(db, cands: list[dict], before: list[dict], batch: list[dict]) -> str:
    lines = ['RECENT CARDS IN THIS CONVERSATION:']
    for c in cands:
        v = c['content']
        state = 'open' if c['state'] in MUTED else c['state']   # the router knows open / decided / withdrawn
        lines.append(f"- id={c['id']} opened={local(parse(c['opened_ts'])).strftime('%Y-%m-%dT%H:%M')} state={state} "
                     f"title=\"{v['title']}\"")
        lines.append(f"  summary: {v['summary']}")
        if c['state'] == 'decided' and c.get('decided_by'):
            if c['decided_by'].startswith('app:'):
                sent = db.all("SELECT text FROM outbox WHERE decision_id=? AND kind='send' AND status='sent'",
                              (c['decided_by'][4:],))
                if sent:
                    lines.append(f"  Chris replied: {' / '.join(' '.join(s['text'].split())[:300] for s in sent)}")
            else:
                m = db.one('SELECT * FROM messages WHERE id=?', (c['decided_by'],))
                if m:
                    lines.append(f"  Chris replied: {fmt(m, 300)}")
    lines += ['', 'EARLIER MESSAGES (context):'] + [fmt(m, 400) for m in before[-10:]]
    lines += ['', 'NEW MESSAGES:'] + [fmt(m) for m in batch]
    return '\n'.join(lines)


# ---- helpers ---------------------------------------------------------------------------------------------------------
def load_card(db, card_id: str) -> dict | None:
    c = db.one('SELECT * FROM cards WHERE id=?', (card_id,))
    if c:
        c['content'] = json.loads(c['content'])
    return c


def card_messages(db, card_id: str, presented_only: bool = False) -> list[dict]:
    q = ('SELECT m.*, cm.presented FROM card_messages cm JOIN messages m ON m.id=cm.message_id WHERE cm.card_id=?'
         + (' AND cm.presented=1' if presented_only else '') + ' ORDER BY m.ts')
    return db.all(q, (card_id,))


def chris_recent(db, conv_id: str, before_ts: str, days: int = 30) -> bool:
    t0 = iso(parse(before_ts) - D.timedelta(days=days))
    return db.one('SELECT 1 FROM messages WHERE conv_id=? AND is_chris=1 AND ts>=? AND ts<?',
                  (conv_id, t0, before_ts)) is not None


def eligible(db, batch: list[dict], cands: list[dict]) -> bool:
    """Cost prefilter from eval/stream.py, not importance triage."""
    if cands:
        return True
    m0 = batch[0]
    if m0['source'] == 'email' or m0['conv_type'] in ('dm', 'email'):
        return True
    if any(m['mentions_chris'] for m in batch):
        return True
    return chris_recent(db, m0['conv_id'], m0['ts'])


class Pipeline:
    def __init__(self, db, conn, llm, push, frame_model: str = 'sonnet', route_model: str = 'haiku',
                 jit: int | None = None):
        self.db, self.conn, self.llm, self.push = db, conn, llm, push
        self.frame_model, self.route_model = frame_model, route_model
        self.jit = jit

    # ---- framing -----------------------------------------------------------------------------------------------------
    def _frame(self, msgs, existing=None) -> dict:
        return self.llm.call(C.FRAME_SYSTEM, frame_input(self.db, msgs[-FRAME_MAX:], existing), C.FRAME_SCHEMA,
                             model=self.frame_model)

    def build_content(self, card_id: str, conv_id: str, framed: dict, msgs: list[dict], prev: dict | None = None):
        ctx = card_context(self.db, conv_id)
        inbound = [m for m in msgs if not m['is_chris']] or msgs
        newest = inbound[-1]
        ref = json.loads(newest['ref'])
        if newest['source'] == 'slack':
            sa = self.conn.slack.get(newest['account'])
            open_url = sa.permalink(ref['channel'], ref['ts']) if sa else None
        else:
            open_url = f"https://mail.google.com/mail/u/0/#inbox/{ref['thread_id']}"
        content = dict(framed)
        content['options'] = [dict(o, actions=resolve_all(self.db, self.conn, ctx, o['actions']))
                              for o in framed['options']]
        content.update(card_id=card_id, message_ids=[m['id'] for m in msgs], prompt_version=C.FRAME_VERSION,
                       source={'platform': SOURCE_LABEL.get(newest['source'], newest['source']),
                               'network': newest['account'], 'chat': newest['conv_title'],
                               'conv_type': newest['conv_type'], 'open_url': open_url},
                       ask_ts=msgs[0]['ts'])
        return content

    def _link(self, card_id: str, msgs: list[dict], presented: int):
        for m in msgs:
            self.db.x('INSERT INTO card_messages(card_id, message_id, presented) VALUES(?,?,?) '
                      'ON CONFLICT(card_id, message_id) DO UPDATE SET presented=MAX(presented, excluded.presented)',
                      (card_id, m['id'], presented))

    def reframe(self, card: dict, at_ts: str) -> str:
        """Re-frame a card from all its messages. Returns 'withdrawn' or 'updated'."""
        msgs = card_messages(self.db, card['id'])
        out = self._frame(msgs, card['content'])
        if not out.get('is_ask') or not out.get('card'):
            self.db.x("UPDATE cards SET state='withdrawn', closed_ts=?, resolution=?, needs_reframe=0, updated_ts=? "
                      "WHERE id=?", (at_ts, out.get('resolution') or out.get('ask_reason'), at_ts, card['id']))
            return 'withdrawn'
        content = self.build_content(card['id'], card['conv_id'], out['card'], msgs, card['content'])
        self.db.x('UPDATE cards SET content=?, versions=versions+1, needs_reframe=0, updated_ts=? WHERE id=?',
                  (json.dumps(content), at_ts, card['id']))
        self._link(card['id'], msgs, 1)
        return 'updated'

    # ---- per conversation --------------------------------------------------------------------------------------------
    def process(self, now: D.datetime) -> list[dict]:
        """Process every conversation with unhandled messages. Returns a log of what happened."""
        if self.jit:
            return self.process_jit(now)
        log = []
        convs = [r['conv_id'] for r in self.db.all('SELECT DISTINCT conv_id FROM messages WHERE handled=0')]
        for conv_id in convs:
            log += self.process_conv(conv_id, now)
        return log

    def process_conv(self, conv_id: str, now: D.datetime) -> list[dict]:
        log = []
        pending = self.db.all('SELECT * FROM messages WHERE conv_id=? AND handled=0 ORDER BY ts, id', (conv_id,))
        i = 0
        while i < len(pending):
            m = pending[i]
            if m['is_chris']:
                if not m['app_sent']:
                    n = self.db.x("UPDATE cards SET state='decided', decided_by=?, closed_ts=?, updated_ts=? "
                                  "WHERE conv_id=? AND state='open'", (m['id'], m['ts'], m['ts'], conv_id)).rowcount
                    if n:
                        log.append({'action': 'decided_outside', 'conv': conv_id, 'by': m['id'], 'n': n})
                self.db.x('UPDATE messages SET handled=1 WHERE id=?', (m['id'],))
                i += 1
                continue
            batch, j = [m], i + 1
            while j < len(pending) and not pending[j]['is_chris'] and \
                    (parse(pending[j]['ts']) - parse(batch[-1]['ts'])).total_seconds() <= BATCH_S:
                batch.append(pending[j]); j += 1
            if j == len(pending) and (now - parse(batch[-1]['ts'])).total_seconds() < BATCH_S:
                break  # the batch may still grow
            entry = self.handle_batch(conv_id, batch)
            for b in batch:
                self.db.x('UPDATE messages SET handled=1 WHERE id=?', (b['id'],))
            log.append(entry)
            i = j
        return log

    # ---- just in time ------------------------------------------------------------------------------------------------
    def _mark(self, batch: list[dict]):
        for b in batch:
            self.db.x('UPDATE messages SET handled=1 WHERE id=?', (b['id'],))

    def _closed_batches(self, conv_id: str, now: D.datetime, log: list) -> list[list[dict]]:
        """Walk a conversation's unhandled messages; return its closed inbound batches, oldest first. Chris's own
        replies are handled here: they decide open cards, and drop the waiting batches before them unframed."""
        pending = self.db.all('SELECT * FROM messages WHERE conv_id=? AND handled=0 ORDER BY ts, id', (conv_id,))
        out, i = [], 0
        while i < len(pending):
            m = pending[i]
            if m['is_chris']:
                if not m['app_sent']:
                    for b in out:
                        self._mark(b)
                        log.append({'conv': conv_id, 'batch': [x['id'] for x in b], 'ts': b[-1]['ts'],
                                    'action': 'answered_unframed', 'by': m['id']})
                    out = []
                    n = self.db.x("UPDATE cards SET state='decided', decided_by=?, closed_ts=?, updated_ts=? "
                                  "WHERE conv_id=? AND state='open'", (m['id'], m['ts'], m['ts'], conv_id)).rowcount
                    if n:
                        log.append({'action': 'decided_outside', 'conv': conv_id, 'by': m['id'], 'n': n})
                self._mark([m])
                i += 1
                continue
            batch, j = [m], i + 1
            while j < len(pending) and not pending[j]['is_chris'] and \
                    (parse(pending[j]['ts']) - parse(batch[-1]['ts'])).total_seconds() <= BATCH_S:
                batch.append(pending[j]); j += 1
            if j == len(pending) and (now - parse(batch[-1]['ts'])).total_seconds() < BATCH_S:
                break  # the batch may still grow
            out.append(batch)
            i = j
        return out

    def process_jit(self, now: D.datetime) -> list[dict]:
        log, ready = [], []
        for conv_id in [r['conv_id'] for r in self.db.all('SELECT DISTINCT conv_id FROM messages WHERE handled=0')]:
            ready += [(b[-1]['ts'], conv_id, b) for b in self._closed_batches(conv_id, now, log)]
        ready.sort(key=lambda x: (x[0], x[1]))
        stale = iso(now - D.timedelta(days=WINDOW_D))
        waiting = set()   # conversations with an earlier batch still waiting: keep their order
        used = False
        for at, conv_id, batch in ready:
            if conv_id in waiting:
                continue
            if at < stale:
                self._mark(batch)
                log.append({'conv': conv_id, 'batch': [b['id'] for b in batch], 'ts': at, 'action': 'stale'})
                continue
            if eligible(self.db, batch, self._cands(conv_id, at)):   # needs the model
                n_open = self.db.one("SELECT COUNT(*) n FROM cards WHERE state='open'")['n']
                if used or n_open >= self.jit:
                    waiting.add(conv_id)
                    continue
                used = True
            log.append(self.handle_batch(conv_id, batch))
            self._mark(batch)
        return log

    def _cands(self, conv_id: str, at: str) -> list[dict]:
        """The conversation's cards from the last min(7 days, time since install); install day starts at local
        midnight, since first install frames today's backlog (APP-SPEC "First install")."""
        install_day = local_midnight(parse(self.db.get('install_ts', at)))
        lower = max(parse(at) - D.timedelta(days=WINDOW_D), install_day)
        return [dict(c, content=json.loads(c['content'])) for c in self.db.all(
            "SELECT * FROM cards WHERE conv_id=? AND opened_ts>=? AND state!='expired' ORDER BY opened_ts",
            (conv_id, iso(lower)))]

    def handle_batch(self, conv_id: str, batch: list[dict]) -> dict:
        db = self.db
        at = batch[-1]['ts']
        at_dt = parse(at)
        entry = {'conv': conv_id, 'batch': [b['id'] for b in batch], 'ts': at}
        cands = self._cands(conv_id, at)
        if not eligible(db, batch, cands):
            return dict(entry, action='prefilter')
        before = db.all('SELECT * FROM messages WHERE conv_id=? AND ts<? ORDER BY ts', (conv_id, batch[0]['ts']))
        r = (self.llm.call(C.ROUTE_SYSTEM, route_input(db, cands, before, batch), C.ROUTE_SCHEMA, model=self.route_model)
             if cands else {'match': 'none', 'needs_new_decision': False, 'reason': ''})
        target = next((c for c in cands if c['id'] == r.get('match')), None)
        entry['route'] = r
        if target and target['state'] == 'open':
            self._link(target['id'], batch, 0)
            res = self.reframe(target, at)
            if res == 'withdrawn':
                return dict(entry, action='withdraw', card=target['id'])
            card = load_card(db, target['id'])
            if card['last_push_ts'] is None or at_dt - parse(card['last_push_ts']) >= D.timedelta(days=1):
                db.x('UPDATE cards SET last_push_ts=? WHERE id=?', (at, card['id']))
                self.push.notify(card, 'update')
            return dict(entry, action='join_open', card=target['id'])
        if target and target['state'] in MUTED:
            self._link(target['id'], batch, 0)
            if target['state'] == 'later':
                db.x('UPDATE cards SET needs_reframe=1 WHERE id=?', (target['id'],))
            return dict(entry, action=f"absorb_{target['state']}", card=target['id'])
        if target and target['state'] in ('decided', 'withdrawn') and not r.get('needs_new_decision'):
            self._link(target['id'], batch, 0)
            return dict(entry, action='absorb_decided', card=target['id'])
        out = self._frame(batch)
        if not out.get('is_ask') or not out.get('card'):
            return dict(entry, action='no_ask', reason=out.get('ask_reason'))
        cid = 'c' + hashlib.sha1(f"{conv_id}|{batch[0]['id']}".encode()).hexdigest()[:10]
        content = self.build_content(cid, conv_id, out['card'], batch)
        db.x('INSERT INTO cards(id, conv_id, state, content, opened_ts, updated_ts, last_push_ts, from_card) '
             "VALUES(?,?,'open',?,?,?,?,?)",
             (cid, conv_id, json.dumps(content), batch[0]['ts'], at, at, target['id'] if target else None))
        self._link(cid, batch, 1)
        self.push.notify(load_card(db, cid), 'new')
        return dict(entry, action='new_from_decided' if target else 'new', card=cid)
