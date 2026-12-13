"""The card pipeline (APP-SPEC "Pipeline"), incremental and persistent. It is `eval/stream.py`'s `run_thread` run one
batch at a time over the message store, with the same model inputs.

For each conversation with unhandled messages, in time order:
- Chris's own message (sent outside the app) decides the conversation's open cards. The app's own sends don't.
- Inbound messages are cut into batches: a gap over 60 seconds, or a message from Chris, ends a batch. A batch is
  processed only once it has closed (60 seconds after its last message), so a burst is never split.
- A batch is routed against the conversation's cards from the last min(7 days, time since install), then joins an open
  card (re-framed, or withdrawn if nothing is left for Chris), is absorbed by a Later, dismissed, decided or withdrawn
  card, or is framed as a new card.

Deck cap (`jit=N`, what the server runs): every closed batch is routed and framed as soon as it closes, newest first,
with up to PARALLEL conversations' model calls in flight at once (one conversation's batches run in order, newest
first). New cards start `queued`, hidden from the deck. After each tick the newest queued cards are promoted to `open`
while the deck has room: cards from before install fill it only to N-1, so the backlog leaves room for what arrives
next, and later cards fill it to N. Promotion is free, so clearing a card brings in the next one at once. Chris's own
reply decides open and queued cards alike. A batch older than 7 days is dropped as stale. `jit=None` opens every card
as soon as it is framed (the eval's behaviour, and what most tests use).

Times inside the pipeline are message times, not the wall clock, so a simulation that jumps ahead by hours produces
the same cards as one that plays in real time.
"""
from __future__ import annotations

import datetime as D
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from . import contract as C
from .recipients import NO_SCHEDULING_NOTE, card_context, resolve_all
from .timeutil import iso, local, local_midnight, parse

BATCH_S = 60
WINDOW_D = 7
CONTEXT_N = 12
PEOPLE_REGULAR_N = 5
FRAME_MAX = 25
PARALLEL = 8          # conversations whose model calls run at once
MUTED = ('later', 'dismissed')
LIVE = ('open', 'queued')   # a card still waiting on Chris, shown or not
SOURCE_LABEL = {'slack': 'Slack', 'email': 'Email'}


# ---- model inputs (same text as eval/pipeline/frame.py and eval/stream.py) -----------------------------------------
def gmail_links(thread_id: str, account: str | None) -> tuple[str, str]:
    """Where "Open thread" takes an email: (web, app). The web link uses #all/, so an archived thread still opens,
    and authuser picks Chris's account when the browser is signed in to several. The app link is the Gmail iOS app's
    URL scheme (undocumented by Google); the deck tries it on iPhone and falls back to the web link."""
    web = 'https://mail.google.com/mail/' + (f'?authuser={quote(account)}' if account else 'u/0/') + f'#all/{thread_id}'
    return web, f'googlegmail:///cv={thread_id}/accountId=1'


def fmt(m: dict, limit: int = 1500) -> str:
    who = 'CHRIS' if m['is_chris'] else m['sender']
    body = ' '.join((m['text'] or '').split())[:limit]
    return f"[{m['id']}] {local(parse(m['ts'])).strftime('%Y-%m-%d %H:%M')} {who}: {body}"


def frame_input(db, msgs: list[dict], existing: dict | None = None, scheduling: bool = True) -> str:
    m0, last = msgs[0], msgs[-1]
    src = 'email' if m0['source'] == 'email' else f"{m0['source']} {m0['conv_type']}"
    parts = [f"Current time (Chris reviewing): {local(parse(last['ts'])).strftime('%Y-%m-%d %H:%M')} Central",
             f"Conversation: {m0['conv_title']} ({src})"]
    prior = db.all('SELECT * FROM messages WHERE conv_id=? AND ts<? ORDER BY ts DESC LIMIT ?',
                   (m0['conv_id'], m0['ts'], CONTEXT_N))[::-1]
    if prior:
        parts += ['', 'PRIOR MESSAGES IN THIS THREAD (context only):'] + [fmt(m, 500) for m in prior]
    parts += ['', 'BURST:'] + [fmt(m) for m in msgs]
    people = [people_line(db, name, m0['ts']) for name in dict.fromkeys(m['sender'] for m in msgs if not m['is_chris'])]
    if people:
        parts += ['', 'PEOPLE IN THE BURST (from Chris\'s message history, for how to refer to them):'] + people
    if not scheduling:
        parts += ['', NO_SCHEDULING_NOTE]
    s = '\n'.join(parts)
    if existing:
        s += f"\n\nEXISTING CARD (already shown to Chris): {existing['title']} — {existing['summary']}"
    return s


BLANK = re.compile(r'\[[^\[\]\n]{1,60}\]')   # same rule as actions.PLACEHOLDER
FIX_TRIES = 2   # times a card breaking a hard rule (summary length, a send that can't go) goes back to the writer


def card_text(card: dict, known: list[str] = ()) -> str:
    """The card as Chris reads it, for the second reader: summary and options, never the messages. `known`: the
    senders Chris corresponds with regularly, whom the card names without an introduction."""
    lines = [f"SUMMARY: {card['summary']}"]
    if not card.get('options'):
        lines.append('OPTIONS: none (Chris says or types his own answer)')
    for i, o in enumerate(card.get('options') or [], 1):
        lines.append(f"OPTION {i} ({'left' if i == 1 else 'right'}): [{o['short']}] {o['label']}")
        lines += [f"  sends by {a['verb']} to {a['to']}: \"{a['text']}\"" for a in o['actions']]
    if known:
        lines.append(f"PEOPLE CHRIS KNOWS WELL (no introduction needed): {', '.join(known)}")
    return '\n'.join(lines)


def first_name(name: str) -> str:
    return (name or '').split()[0].lower() if (name or '').split() else ''


def people_line(db, name: str, before_ts: str) -> str:
    """How well Chris knows a sender, from the message store alone: `new` (nothing earlier on record), `regular` (they
    have written before in conversations Chris also writes in, PEOPLE_REGULAR_N times or more) or `occasional`. Also
    names everyone else on record with the same first name, so the card never says just "Dana" when there are two."""
    r = db.one('SELECT COUNT(*) n, MIN(ts) first, COUNT(DISTINCT conv_id) convs FROM messages WHERE sender=? AND ts<?',
               (name, before_ts))
    shared = db.one('SELECT COUNT(DISTINCT m.conv_id) n FROM messages m WHERE m.sender=? AND m.ts<? AND EXISTS '
                    '(SELECT 1 FROM messages c WHERE c.conv_id=m.conv_id AND c.is_chris=1)', (name, before_ts))['n']
    if not r['n']:
        line = f'- {name}: new. No earlier messages from them on record.'
    else:
        kind = 'regular' if shared and r['n'] >= PEOPLE_REGULAR_N else 'occasional'
        line = (f"- {name}: {kind}. {r['n']} earlier messages since {local(parse(r['first'])).strftime('%b %-d')}, in "
                f"{r['convs']} conversation(s), {shared} of them with Chris writing too.")
    fn = first_name(name)
    if fn and fn != 'chris':
        same = [x['sender'] for x in db.all('SELECT DISTINCT sender FROM messages WHERE sender<>? AND is_chris=0 '
                                             'AND sender LIKE ?', (name, fn + '%'))
                if first_name(x['sender']) == fn]
        if same:
            line += f" Others with the same first name: {', '.join(sorted(same)[:5])}."
    return line


def route_input(db, cands: list[dict], before: list[dict], batch: list[dict]) -> str:
    lines = ['RECENT CARDS IN THIS CONVERSATION:']
    for c in cands:
        v = c['content']
        state = 'open' if c['state'] in MUTED + LIVE else c['state']   # the router knows open / decided / withdrawn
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
    def __init__(self, db, conn, llm, push, frame_model: str | None = None, route_model: str = 'haiku',
                 jit: int | None = None, review_model: str | None = None):
        self.db, self.conn, self.llm, self.push = db, conn, llm, push
        # the card text is the product: the strongest model writes it, a second one reads it back cold
        self.frame_model = frame_model or os.environ.get('FRAME_MODEL', 'opus')
        self.review_model = review_model or os.environ.get('REVIEW_MODEL', 'sonnet')
        self.route_model = route_model
        self.jit = jit

    # ---- framing -----------------------------------------------------------------------------------------------------
    def _colleagues(self, card: dict) -> list[str]:
        """People the card names who are on Chris's own Slack: his team, whom he never needs introduced."""
        text = json.dumps(card, ensure_ascii=False)
        out = []
        for sa in (self.conn.slack.values() if self.conn else ()):
            for uid, name in getattr(sa, 'users', {}).items():
                if uid == sa.chris or not name:
                    continue
                for n in dict.fromkeys([name, name.split()[0]]):
                    if len(n) > 2 and re.search(rf'\b{re.escape(n)}\b', text) and n not in out:
                        out.append(n)
        return out

    def _frame(self, msgs, existing=None, user: str | None = None) -> dict:
        """Write the card, have a second model read it without the messages, and revise once on what it couldn't follow.
        `user`: the frame input, when the caller built it already (the simulation's look-ahead)."""
        user = user or frame_input(self.db, msgs[-FRAME_MAX:], existing, scheduling=self._scheduling())
        out = self.llm.call(C.FRAME_SYSTEM, user, C.FRAME_SCHEMA, model=self.frame_model)
        convo = user   # every follow-up appends to this, so the cached prefix holds
        card = out.get('card') if out.get('is_ask') else None
        problems = []
        if card and self.review_model != 'off':
            try:
                known = [n for n in dict.fromkeys(m['sender'] for m in msgs[-FRAME_MAX:] if not m['is_chris'])
                         if ': regular.' in people_line(self.db, n, msgs[0]['ts'])] + self._colleagues(card)
                problems = self.llm.call(C.REVIEW_SYSTEM, card_text(card, known), C.REVIEW_SCHEMA,
                                         model=self.review_model).get('problems') or []
            except Exception as e:  # noqa: BLE001 - a failed review never holds a card back
                print(f'review failed: {e!r}', flush=True)
        if problems:
            convo += C.REVISE_NOTE.format(draft=json.dumps(card, indent=1, ensure_ascii=False), problems='\n'.join(
                f"- {p['where']}: {p['issue']} ({p['ask']})" for p in problems))
            out = self._again(convo, out)
            out['card'].setdefault('review', problems)
        # Hard rules, checked here rather than trusted: a summary too long for a glance (never cut), and a suggestion
        # that sends to someone or somewhere the app can't reach. Either goes back to the writer with the reason.
        ctx = card_context(self.db, msgs[-1]['conv_id'])
        for _ in range(FIX_TRIES):
            card = out.get('card') if out.get('is_ask') else None
            if not card:
                break
            notes, blocked = [], self._blocked(card, ctx)
            if len(card.get('summary') or '') > C.SUMMARY_MAX:
                notes.append(C.SHORTEN_NOTE.format(n=len(card['summary']), max=C.SUMMARY_MAX))
            if blocked:
                notes.append(C.BLOCKED_NOTE.format(problems='\n'.join(blocked)))
            if not notes:
                break
            convo += C.FIX_NOTE.format(draft=json.dumps(card, indent=1, ensure_ascii=False), notes=' '.join(notes))
            prev = out
            out = self._again(convo, out)
            if out is prev:
                break
            if problems:
                out['card'].setdefault('review', problems)
        card = out.get('card') if out.get('is_ask') else None
        if card and card.get('options') and self._blocked(card, ctx):
            # still sends somewhere it can't: no suggestion beats an invalid one (Chris says or types what he wants)
            print(f"options dropped, still blocked: {self._blocked(card, ctx)}", flush=True)
            card['options'] = []
        return out

    def _scheduling(self) -> bool:
        return self.conn is None or self.conn.scheduling

    def _blocked(self, card: dict, ctx: dict) -> list[str]:
        """Why any of the card's suggested sends can't go: an unknown person or chat, a service not connected, or a blank
        left for Chris to fill in (only `[time]` is allowed, and only with a calendar: the app's time picker fills it)."""
        out = []
        ok = {'[time]'} if self._scheduling() else set()
        for o in card.get('options') or []:
            name = o.get('short') or o.get('label')
            for a in resolve_all(self.db, self.conn, ctx, o.get('actions') or []):
                if a.get('blocked'):
                    out.append(f"- \"{name}\": {a['verb']} to \"{a.get('to')}\": {a['blocked']}")
                blanks = [b for b in BLANK.findall(a.get('text') or '') if b.lower() not in ok]
                if blanks:
                    out.append(f"- \"{name}\": {a['verb']} to \"{a.get('to')}\" leaves {', '.join(blanks)} for Chris to "
                               "fill in; the app never asks him to fill anything in")
        return out

    def _again(self, convo: str, out: dict) -> dict:
        """The writer's next card for the conversation so far, or `out` if the call fails or drops the card: the
        follow-ups are about wording, not whether to ask."""
        try:
            again = self.llm.call(C.FRAME_SYSTEM, convo, C.FRAME_SCHEMA, model=self.frame_model)
        except Exception as e:  # noqa: BLE001 - keep what we have
            print(f'revision failed: {e!r}', flush=True)
            return out
        return again if again.get('is_ask') and again.get('card') else out

    def build_content(self, card_id: str, conv_id: str, framed: dict, msgs: list[dict], prev: dict | None = None):
        ctx = card_context(self.db, conv_id)
        inbound = [m for m in msgs if not m['is_chris']] or msgs
        newest = inbound[-1]
        ref = json.loads(newest['ref'])
        if newest['source'] == 'slack':
            sa = self.conn.slack.get(newest['account'])
            open_url = sa.permalink(ref['channel'], ref['ts'], ref.get('thread_ts')) if sa else None
            app_url = None
        else:
            open_url, app_url = gmail_links(ref['thread_id'], self.conn.chris_email)
        content = dict(framed)
        content['options'] = [dict(o, actions=resolve_all(self.db, self.conn, ctx, o['actions']))
                              for o in framed['options']]
        content.update(card_id=card_id, message_ids=[m['id'] for m in msgs], prompt_version=C.FRAME_VERSION,
                       source={'platform': SOURCE_LABEL.get(newest['source'], newest['source']),
                               'network': newest['account'], 'chat': newest['conv_title'],
                               'conv_type': newest['conv_type'], 'open_url': open_url, 'app_url': app_url},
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
                                  "WHERE conv_id=? AND state IN ('open','queued')", (m['id'], m['ts'], m['ts'], conv_id)).rowcount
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
                                  "WHERE conv_id=? AND state IN ('open','queued')", (m['id'], m['ts'], m['ts'], conv_id)).rowcount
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
        log, work = [], []
        stale = iso(now - D.timedelta(days=WINDOW_D))
        for conv_id in [r['conv_id'] for r in self.db.all('SELECT DISTINCT conv_id FROM messages WHERE handled=0')]:
            fresh = []
            for b in self._closed_batches(conv_id, now, log):
                if b[-1]['ts'] < stale:
                    self._mark(b)
                    log.append({'conv': conv_id, 'batch': [x['id'] for x in b], 'ts': b[-1]['ts'], 'action': 'stale'})
                else:
                    fresh.append(b)
            if fresh:
                work.append((fresh[-1][-1]['ts'], conv_id, fresh[::-1]))   # newest batch first
        work.sort(key=lambda w: (w[0], w[1]), reverse=True)                 # newest conversation first

        def run(w):
            out = []
            for b in w[2]:
                out.append(self.handle_batch(w[1], b))
                self._mark(b)
            return out
        if len(work) > 1:
            with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
                for out in ex.map(run, work):
                    log += out
        else:
            for w in work:
                log += run(w)
        return log + self.promote()

    def promote(self) -> list[dict]:
        """Open the newest queued cards while the deck has room; cards from before install stop one short."""
        install = self.db.get('install_ts')
        n_open = self.db.one("SELECT COUNT(*) n FROM cards WHERE state='open'")['n']
        log = []
        for c in self.db.all("SELECT id, updated_ts FROM cards WHERE state='queued' ORDER BY updated_ts DESC, id"):
            backlog = install is not None and parse(c['updated_ts']) < parse(install)
            if n_open >= (max(1, self.jit - 1) if backlog else self.jit):
                continue
            self.db.x("UPDATE cards SET state='open' WHERE id=?", (c['id'],))
            self.push.notify(load_card(self.db, c['id']), 'new')
            n_open += 1
            log.append({'action': 'promote', 'card': c['id'], 'backlog': backlog})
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
        if target and target['state'] in LIVE:
            self._link(target['id'], batch, 0)
            res = self.reframe(target, at)
            if res == 'withdrawn':
                return dict(entry, action='withdraw', card=target['id'])
            card = load_card(db, target['id'])
            if card['state'] == 'open' and (card['last_push_ts'] is None
                                            or at_dt - parse(card['last_push_ts']) >= D.timedelta(days=1)):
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
             "VALUES(?,?,?,?,?,?,?,?)",
             (cid, conv_id, 'queued' if self.jit else 'open', json.dumps(content), batch[0]['ts'], at, at,
              target['id'] if target else None))
        self._link(cid, batch, 1)
        if not self.jit:
            self.push.notify(load_card(db, cid), 'new')   # a queued card is announced when it is promoted
        return dict(entry, action='new_from_decided' if target else 'new', card=cid)
