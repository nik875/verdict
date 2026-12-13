"""What Chris does with a card, and carrying it out.

- decide: one of the two options, or a voice/keyboard proposal. Placeholders must be filled, every action must resolve
  to a real destination, and the sends wait in the outbox for an undo window before they go.
- undo, dismiss, revise (voice or keyboard -> proposal), later (a calendar block, or with no Google just a time the
  card comes back; optional acknowledgement).
- process_outbox: executes due rows, then finishes each decision: read state on success, a visible failure otherwise.

Every agent-sent message ends with TAG, added here, so the text Chris approved is exactly the text that goes out.
"""
from __future__ import annotations

import datetime as D
import html
import json
import re
import uuid

from . import contract as C
from . import later as L
from .pipeline import card_messages, fmt, load_card, people_line
from .recipients import NO_SCHEDULING_NOTE, card_context, resolve, resolve_all
from .live.guard import Withheld
from .timeutil import iso, local, parse

VERDICT_URL = 'https://verdict.kalidasu.com'
TAG = '— Sent by Verdict AI Assistant'   # as stored and shown; each platform links "Verdict" when it goes out
SLACK_TAG = f'— Sent by <{VERDICT_URL}|Verdict> AI Assistant'
HTML_TAG = f'— Sent by <a href="{VERDICT_URL}">Verdict</a> AI Assistant'
PLACEHOLDER = re.compile(r'\[[^\[\]\n]{1,60}\]')
DEFAULT_UNDO_S = 5


class ActionError(Exception):
    def __init__(self, status: int, detail):
        super().__init__(str(detail)); self.status, self.detail = status, detail


def with_tag(text: str) -> str:
    return f'{text.rstrip()}\n{TAG}'


def slack_text(text: str) -> str:
    """The tagged text as Slack mrkdwn: "Verdict" in the tag links to the app."""
    return text[:-len(TAG)] + SLACK_TAG if text.endswith(TAG) else text


def email_html(text: str) -> str:
    """The HTML part of an email, next to its plain text: the same words, with "Verdict" in the tag a link."""
    body, tag = (text[:-len(TAG)], HTML_TAG) if text.endswith(TAG) else (text, '')
    return '<div>' + (html.escape(body) + tag).replace('\n', '<br>\n') + '</div>'


def placeholders(actions: list[dict]) -> list[str]:
    seen = []
    for a in actions:
        for p in PLACEHOLDER.findall(a.get('text') or ''):
            if p not in seen: seen.append(p)
    return seen


def fill(actions: list[dict], fills: dict | None) -> list[dict]:
    fills = fills or {}
    out = []
    for a in actions:
        t = a.get('text') or ''
        for p, v in fills.items():
            if v and v.strip():
                t = t.replace(p, v.strip())
        out.append(dict(a, text=t))
    return out


class Actions:
    def __init__(self, db, conn, llm, push, clock, voice_model: str = 'sonnet'):
        self.db, self.conn, self.llm, self.push, self.clock = db, conn, llm, push, clock
        self.voice_model = voice_model

    def _now(self) -> D.datetime: return self.clock.now()

    def _card(self, card_id: str, states=('open',)) -> dict:
        c = load_card(self.db, card_id)
        if not c:
            raise ActionError(404, 'card not found')
        if states and c['state'] not in states:
            if c['state'] == 'withdrawn':
                # withdrawn while Chris looked at it: do nothing, and give the phone the card as it is now, with what
                # resolved it. He can still say or type something to do, which goes through as a proposal.
                from .ui import ui_card
                raise ActionError(409, {'withdrawn': ui_card(c, self.conn.scheduling)})
            # handled already (another tab or device, the undo window): the phone drops it from the deck
            raise ActionError(409, {'closed': c['state']})
        return c

    def _ctx(self, card): return card_context(self.db, card['conv_id'])

    # ---- decide ------------------------------------------------------------------------------------------------------
    def chosen(self, card: dict, choice: str, proposal_id: str | None = None) -> tuple[str, list[dict]]:
        if choice in ('left', 'right'):
            if len(card['content'].get('options') or []) != 2:
                raise ActionError(400, 'this card has no suggested options: say or type what you want')
            o = card['content']['options'][0 if choice == 'left' else 1]
            return o['label'], o['actions']
        if choice == 'proposal':
            p = self.db.one('SELECT * FROM proposals WHERE id=? AND card_id=?', (proposal_id, card['id']))
            if not p:
                raise ActionError(404, 'proposal not found')
            return p['summary'], json.loads(p['actions'])
        raise ActionError(400, f'unknown choice {choice!r}')

    def decide(self, card_id: str, choice: str, fills: dict | None = None, proposal_id: str | None = None,
               edits: dict | None = None, version: int | None = None, slot: dict | None = None) -> dict:
        """edits: {action index: text} from the message editor; replaces that draft before blanks are checked.
        version: the card version the phone showed. An option chosen from an older version is refused (409 stale), so
        what is sent is always what Chris saw. A proposal carries its own actions, so it isn't checked.
        slot: {start, minutes}, the time Chris picked on the scheduling screen for a calendar action. Without one, the
        block goes in the suggested free slot."""
        card = self._card(card_id, ('open', 'withdrawn') if choice == 'proposal' else ('open',))
        if version is not None and choice in ('left', 'right') and int(version) != card['versions']:
            raise ActionError(409, {'stale': card['versions']})
        label, actions = self.chosen(card, choice, proposal_id)
        actions = list(actions)
        for k, text in (edits or {}).items():
            i = int(k)
            if not 0 <= i < len(actions) or not str(text).strip():
                raise ActionError(422, f'no message {k} to edit')
            actions[i] = dict(actions[i], text=str(text).strip())
        actions = fill(actions, fills)
        left = placeholders(actions)
        if left:
            raise ActionError(422, {'unfilled': left})
        ctx = self._ctx(card)
        actions = [resolve(self.db, self.conn, ctx, {k: a[k] for k in ('verb', 'to', 'text')}) for a in actions]
        for a in actions:   # SLACK_SEND=bot: what the bot can't post, Chris sends himself from Slack
            t = a.get('target') or {}
            sa = self.conn.slack.get(t.get('account')) if t.get('type') == 'slack' else None
            url = sa and sa.handoff_url(t)
            if url:
                a['target'] = dict(t, handoff=url)
        blocked = [a for a in actions if a.get('blocked')]
        if blocked:
            raise ActionError(409, {'blocked': [a['blocked'] for a in blocked]})
        prior = card['content'].get('failed_decision')
        sent = self._already_sent(prior) if prior else set()
        actions = [a for a in actions if self._key(a) not in sent]
        now = self._now()
        if slot:
            s0 = parse(slot['start'])
            if not 0 < slot['minutes'] <= 240:
                raise ActionError(400, 'length must be 1-240 minutes')
            if s0 <= now:
                raise ActionError(400, 'that time has passed')
            slot = {'start': iso(s0), 'end': iso(s0 + D.timedelta(minutes=slot['minutes']))}
        did = 'd' + uuid.uuid4().hex[:12]
        after = now + D.timedelta(seconds=self.db.get('undo_seconds', DEFAULT_UNDO_S))
        with self.db.tx() as db:
            if prior:   # this decision replaces the failed one; its failed rows can no longer be retried
                db.x("UPDATE decisions SET status='superseded' WHERE id=? AND status='failed'", (prior,))
            db.x("INSERT INTO decisions(id, card_id, choice, label, status, created_ts, execute_after) "
                 "VALUES(?,?,?,?, 'pending', ?, ?)", (did, card_id, choice, label, iso(now), iso(after)))
            for a in actions:
                if a['verb'] == 'calendar':
                    at = slot or L.suggest(self.conn.google, card, now, minutes=30)
                    target = dict(a['target'], start=at['start'], end=at['end'], title=f"◆ {a['text']}",
                                  description=self._block_description(card))
                    a['when'] = at
                    db.x("INSERT INTO outbox(decision_id, card_id, kind, target, text, execute_after) "
                         "VALUES(?,?,'calendar',?,?,?)", (did, card_id, json.dumps(target), target['title'], iso(after)))
                else:
                    db.x("INSERT INTO outbox(decision_id, card_id, kind, target, text, execute_after) "
                         "VALUES(?,?,'send',?,?,?)", (did, card_id, json.dumps(dict(a['target'], who=a['who'],
                                                                                         verb=a['verb'])),
                                                      with_tag(a['text']), iso(after)))
            db.x("UPDATE cards SET state='decided', decided_by=?, closed_ts=?, updated_ts=? WHERE id=?",
                 (f'app:{did}', iso(now), iso(now), card_id))
        return {'decision_id': did, 'undo_until': iso(after), 'label': label,
                'actions': [{'ch': a['verb'], 'who': a['who'], 'what': a['text'],
                             **({'handoff': a['target']['handoff']} if a['target'].get('handoff') else {}),
                             **({'start': a['when']['start'],
                             'end': a['when']['end']} if a.get('when') else {})} for a in actions]}

    @staticmethod
    def _key(a: dict) -> tuple:
        """What makes two actions the same send: a calendar block, or this text to this destination."""
        if a['verb'] == 'calendar':
            return ('calendar',)
        t = {k: v for k, v in a['target'].items() if k not in ('who', 'verb')}
        return ('send', json.dumps(t, sort_keys=True), with_tag(a['text']))

    def _already_sent(self, decision_id: str) -> set:
        """Sends of a failed decision that did go out, so sending the card again doesn't repeat them."""
        out = set()
        for r in self.db.all("SELECT kind, target, text FROM outbox WHERE decision_id=? AND status='sent'",
                             (decision_id,)):
            if r['kind'] == 'calendar':
                out.add(('calendar',))
            else:
                t = {k: v for k, v in json.loads(r['target']).items() if k not in ('who', 'verb')}
                out.add(('send', json.dumps(t, sort_keys=True), r['text']))
        return out

    def undo(self, decision_id: str) -> dict:
        d = self.db.one('SELECT * FROM decisions WHERE id=?', (decision_id,))
        if not d:
            raise ActionError(404, 'decision not found')
        if d['status'] != 'pending' or self._now() >= parse(d['execute_after']):
            raise ActionError(409, 'too late to undo')
        with self.db.tx() as db:
            db.x("UPDATE outbox SET status='cancelled' WHERE decision_id=? AND status='pending'", (decision_id,))
            db.x("UPDATE decisions SET status='undone' WHERE id=?", (decision_id,))
            if d['choice'] == 'later':
                db.x("UPDATE cards SET state='open', later_start=NULL, later_end=NULL WHERE id=?", (d['card_id'],))
            else:
                # a card that was withdrawn before Chris acted on it goes back to withdrawn (only those have a resolution)
                db.x("UPDATE cards SET state=CASE WHEN resolution IS NULL THEN 'open' ELSE 'withdrawn' END, "
                     "decided_by=NULL, closed_ts=NULL WHERE id=?", (d['card_id'],))
        return {'ok': True, 'card_id': d['card_id']}

    def retry(self, decision_id: str) -> dict:
        d = self.db.one('SELECT * FROM decisions WHERE id=?', (decision_id,))
        if not d or d['status'] != 'failed':
            raise ActionError(409, 'nothing to retry')
        now = iso(self._now())
        with self.db.tx() as db:
            db.x("UPDATE outbox SET status='pending', execute_after=?, error=NULL WHERE decision_id=? AND status='failed'",
                 (now, decision_id))
            db.x("UPDATE decisions SET status='pending', execute_after=? WHERE id=?", (now, decision_id))
            state = 'later' if d['choice'] == 'later' else 'decided'
            db.x('UPDATE cards SET state=? WHERE id=?', (state, d['card_id']))
        return {'ok': True}

    # ---- dismiss -----------------------------------------------------------------------------------------------------
    def dismiss(self, card_id: str) -> dict:
        self._card(card_id, ('open', 'withdrawn'))
        now = self._now()
        self.db.x("UPDATE cards SET state='dismissed', closed_ts=?, muted_until=?, updated_ts=? WHERE id=?",
                  (iso(now), iso(now + D.timedelta(days=7)), iso(now), card_id))
        return {'ok': True}

    # ---- voice / keyboard --------------------------------------------------------------------------------------------
    def voice_input(self, card: dict, transcript: str, base: str | None) -> str:
        c, src = card['content'], card['content']['source']
        verb = 'email' if src['platform'] == 'Email' else 'slack'
        reply_in = c.get('asker') if src.get('conv_type') in ('dm', 'email') else src['chat']
        lines = ['CARD:', f"Title: {c['title']}", f"Asker: {c.get('asker')}",
                 f"Conversation: {src['chat']} ({src['platform'].lower()} {src.get('conv_type')})", f'Verb: {verb}',
                 f'Reply in: {reply_in}', f"Summary: {c['summary']}"]
        if base in ('left', 'right') and len(c.get('options') or []) == 2:
            o = c['options'][0 if base == 'left' else 1]
            lines.append(f"Chris is changing this option: {o['label']}")
            lines += [f"  - {a['verb']} {a['to']}: \"{a['text']}\"" for a in o['actions']]
        elif base:
            p = self.db.one('SELECT * FROM proposals WHERE id=?', (base,))
            if p:
                lines.append(f"Chris is changing his earlier plan: {p['summary']}")
                lines += [f"  - {a['verb']} {a['to']}: \"{a['text']}\"" for a in json.loads(p['actions'])]
        msgs = card_messages(self.db, card['id'])[-12:]
        lines += ['', 'CONVERSATION:'] + [fmt(m) for m in msgs]
        lines += self._chat_lines(card['id'])
        if not self.conn.scheduling:
            lines += ['', NO_SCHEDULING_NOTE]
        lines += ['', 'TRANSCRIPT:', transcript.strip()]
        return '\n'.join(lines)

    def revise(self, card_id: str, transcript: str, base: str | None = None) -> dict:
        card = self._card(card_id, ('open', 'withdrawn'))   # a withdrawn card still takes an instruction
        if not transcript or not transcript.strip():
            raise ActionError(400, 'empty transcript')
        out = self.llm.call(C.VOICE_SYSTEM, self.voice_input(card, transcript, base), C.VOICE_SCHEMA,
                            model=self.voice_model)
        actions = resolve_all(self.db, self.conn, self._ctx(card), out.get('actions') or [])
        pid = 'p' + uuid.uuid4().hex[:12]
        self.db.x('INSERT INTO proposals(id, card_id, base, transcript, summary, actions, clarify, created_ts) '
                  'VALUES(?,?,?,?,?,?,?,?)', (pid, card_id, base, transcript.strip(), out.get('summary') or '',
                                              json.dumps(actions), out.get('clarify'), iso(self._now())))
        self._log(card_id, 'do', transcript.strip(), out.get('summary') or '', pid)
        return {'id': pid, 'summary': out.get('summary') or '', 'clarify': out.get('clarify'), 'actions': actions,
                'transcript': transcript.strip()}

    # ---- the card's chat: "?" questions and every instruction, seen by both the ask and the voice model ------------
    CHAT_TURNS = 12        # earlier turns shown to the model

    def _log(self, card_id: str, kind: str, q: str, a: str | None, proposal_id: str | None = None):
        self.db.x('INSERT INTO chat(card_id, kind, q, a, proposal_id, ts) VALUES(?,?,?,?,?,?)',
                  (card_id, kind, q, a, proposal_id, iso(self._now())))

    def chat(self, card_id: str) -> dict:
        self._card(card_id, None)
        rows = self.db.all('SELECT kind, q, a FROM chat WHERE card_id=? ORDER BY id', (card_id,))
        return {'turns': rows}

    def _chat_lines(self, card_id: str) -> list[str]:
        rows = self.db.all('SELECT kind, q, a FROM chat WHERE card_id=? ORDER BY id DESC LIMIT ?',
                           (card_id, self.CHAT_TURNS))[::-1]
        if not rows:
            return []
        out = ['', 'CHAT SO FAR:']
        for t in rows:
            if t['kind'] == 'do':
                out += [f"Chris (instruction): {t['q']}", f"Drafted for him to review: {t['a'] or '(nothing)'}"]
            else:
                out += [f"Chris: {t['q']}", f"You: {t['a'] or ''}"]
        return out

    # ---- ask: the "?" chat ------------------------------------------------------------------------------------------
    ASK_THREAD_N = 40      # earlier messages from the card's own conversation
    ASK_ELSEWHERE_N = 20   # recent messages from the same people in other conversations

    def ask_input(self, card: dict, question: str) -> str:
        c, src = card['content'], card['content']['source']
        msgs = card_messages(self.db, card['id'])
        first = msgs[0]['ts'] if msgs else card.get('opened_ts') or iso(self._now())
        lines = [f"Current time: {local(self._now()).strftime('%A %Y-%m-%d %H:%M')} Central", '', 'CARD:',
                 f"Title: {c['title']}", f"From: {c.get('asker')} in {src['chat']} ({src['platform']})",
                 f"Summary: {c['summary']}"]
        for o in c.get('options') or []:
            lines.append(f"Option: {o['label']}")
            lines += [f"  - {a['verb']} {a.get('who') or a['to']}: \"{a.get('text') or ''}\"" for a in o['actions']]
        if not c.get('options'):
            lines.append('No suggested options: Chris says or types what he wants.')
        if card['state'] == 'withdrawn' and card.get('resolution'):
            lines.append(f"No longer needs him: {card['resolution']}")
        prior = self.db.all('SELECT * FROM messages WHERE conv_id=? AND ts<? ORDER BY ts DESC LIMIT ?',
                            (card['conv_id'], first, self.ASK_THREAD_N))[::-1]
        after = self.db.all('SELECT * FROM messages WHERE conv_id=? AND ts>=? AND ts<=? ORDER BY ts',
                            (card['conv_id'], first, iso(self._now())))
        lines += ['', 'THIS CONVERSATION:'] + [fmt(m, 800) for m in prior] + [fmt(m) for m in after or msgs]
        senders = list(dict.fromkeys(m['sender'] for m in msgs if not m['is_chris']))
        if senders:
            q = ','.join('?' * len(senders))
            other = self.db.all(f'SELECT * FROM messages WHERE sender IN ({q}) AND conv_id<>? AND ts<=? '
                                f'ORDER BY ts DESC LIMIT ?', (*senders, card['conv_id'], iso(self._now()),
                                                               self.ASK_ELSEWHERE_N))[::-1]
            if other:
                lines += ['', 'ELSEWHERE:'] + [f"({m['conv_title']}) {fmt(m, 500)}" for m in other]
            lines += ['', 'PEOPLE:'] + [people_line(self.db, n, first) for n in senders]
        lines += self._chat_lines(card['id'])
        if not self.conn.scheduling:
            lines += ['', NO_SCHEDULING_NOTE]
        lines += ['', 'QUESTION:', question.strip()]
        return '\n'.join(lines)

    def ask(self, card_id: str, question: str) -> dict:
        """Answer a question about the card from its messages, and keep it in the card's chat. An instruction instead
        comes back as {act: true}: the phone then drafts it through /revise, exactly as from the mic."""
        card = self._card(card_id, None)
        if not question or not question.strip():
            raise ActionError(400, 'empty question')
        out = self.llm.call(C.ASK_SYSTEM, self.ask_input(card, question), C.ASK_SCHEMA, model=self.voice_model)
        if out.get('act') and card['state'] in ('open', 'withdrawn'):
            return {'act': True}
        answer = (out.get('answer') or '').strip() or (
            "This one is already closed, so there's nothing to send from here." if out.get('act')
            else "I couldn't find an answer in the messages.")
        self._log(card_id, 'ask', question.strip(), answer)
        return {'act': False, 'answer': answer}

    # ---- later -------------------------------------------------------------------------------------------------------
    def _block_description(self, card: dict) -> str:
        c = card['content']
        opts = '\n'.join(f"• {o['label']}" for o in c.get('options') or []) or '• (no suggested reply)'
        link = c['source'].get('open_url') or ''
        return f"{c['summary']}\n\nOptions:\n{opts}\n\n{link}\n\nAdded by decision app · card {card['id']}"

    def later(self, card_id: str, start: str, minutes: int, ack: bool = False, ack_text: str | None = None) -> dict:
        """Put the card off until `start` with a ◆ block on his calendar. With no calendar (no Google) there is no
        Remind me: the app hides it, and this refuses."""
        card = self._card(card_id)
        if not self.conn.scheduling:
            raise ActionError(409, 'Remind me needs a connected calendar')
        s = parse(start)
        e = s + D.timedelta(minutes=int(minutes))
        now = self._now()
        if minutes <= 0 or minutes > 240:
            raise ActionError(400, 'length must be 1-240 minutes')
        if e <= now:
            raise ActionError(400, 'that time has passed')
        did = 'd' + uuid.uuid4().hex[:12]
        target = {'type': 'calendar', 'start': iso(s), 'end': iso(e), 'title': f"◆ Decide: {card['content']['title']}",
                  'description': self._block_description(card)}
        ack_action = None
        if ack:
            src = card['content']['source']
            verb = 'email' if src['platform'] == 'Email' else 'slack'
            to = card['content'].get('asker') if src.get('conv_type') in ('dm', 'email') else src['chat']
            ack_action = resolve(self.db, self.conn, self._ctx(card), {'verb': verb, 'to': to,
                                                                       'text': (ack_text or '').strip()})
            if not ack_action['text'] or ack_action.get('blocked'):
                raise ActionError(409, {'blocked': [ack_action.get('blocked') or 'empty acknowledgement']})
        with self.db.tx() as db:
            db.x("INSERT INTO decisions(id, card_id, choice, label, status, created_ts, execute_after) "
                 "VALUES(?,?,'later',?, 'pending', ?, ?)", (did, card_id, target['title'], iso(now), iso(now)))
            db.x("INSERT INTO outbox(decision_id, card_id, kind, target, text, execute_after) "
                 "VALUES(?,?,'calendar',?,?,?)", (did, card_id, json.dumps(target), target['title'], iso(now)))
            if ack_action:
                db.x("INSERT INTO outbox(decision_id, card_id, kind, target, text, execute_after) VALUES(?,?,'send',?,?,?)",
                     (did, card_id, json.dumps(dict(ack_action['target'], who=ack_action['who'],
                                                    verb=ack_action['verb'])), with_tag(ack_action['text']), iso(now)))
            db.x("UPDATE cards SET state='later', later_start=?, later_end=?, updated_ts=? WHERE id=?",
                 (iso(s), iso(e), iso(now), card_id))
        return {'decision_id': did, 'start': iso(s), 'end': iso(e)}

    # ---- executor ----------------------------------------------------------------------------------------------------
    def process_outbox(self) -> int:
        now = iso(self._now())
        rows = self.db.all("SELECT o.* FROM outbox o JOIN decisions d ON d.id=o.decision_id "
                           "WHERE o.status='pending' AND o.execute_after<=? AND d.status='pending' ORDER BY o.id", (now,))
        for r in rows:
            self._execute(r)
        for did in sorted({r['decision_id'] for r in rows}):
            self._finish(did)
        return len(rows)

    # Slack errors that mean the connection itself can't post (wrong grant, revoked or expired token): retrying won't
    # help, reconnecting will
    GRANT_ERRORS = ('missing_scope', 'not_allowed_token_type', 'invalid_auth', 'token_revoked', 'token_expired',
                    'account_inactive', 'not_authed')
    account_problem = None   # (account key, message) -> None: LiveApp marks it on the account

    def _grant_error(self, account: str, code: str) -> str:
        if code not in self.GRANT_ERRORS:
            return code
        msg = f"Slack won't let Verdict post as you ({code}). Reconnect Slack"
        if self.account_problem:
            self.account_problem(account, msg + '.')
        return msg

    def _execute(self, r: dict):
        t = json.loads(r['target'])
        pid, err, status = None, None, None
        try:
            if r['kind'] == 'calendar':
                ev = self.conn.google.calendar_insert({
                    'summary': t['title'], 'description': t.get('description', ''), 'colorId': '5',
                    'start': {'dateTime': t['start'], 'timeZone': 'America/Chicago'},
                    'end': {'dateTime': t['end'], 'timeZone': 'America/Chicago'},
                    'extendedProperties': {'private': {'source': 'decision-app', 'card_id': r['card_id']}},
                    'reminders': {'useDefault': True}})
                if 'error' in ev: err = ev['error'].get('message', 'calendar error')
                else: pid = f"gcal:{ev['id']}"
            elif t.get('handoff'):   # Chris sends this one himself from Slack: nothing to do here
                status = 'handoff'
            elif t['type'] == 'slack' and self.conn.slack[t['account']].bot is not None:
                sa = self.conn.slack[t['account']]
                if not t.get('channel'):
                    raise RuntimeError('the Verdict bot can only post in public channels')
                p = {'channel': t['channel'], 'text': f"*{sa.users.get(sa.chris, 'Chris')}:* {slack_text(r['text'])}"}
                if t.get('thread_ts'): p['thread_ts'] = t['thread_ts']
                res = sa.bot.call('chat.postMessage', **p)
                if not res.get('ok'): err = self._grant_error(t['account'], res.get('error', 'slack error'))
                else: pid = f"slack:{sa.team_id}:{t['channel']}:{res['ts']}"
            elif t['type'] == 'slack':
                sa = self.conn.slack[t['account']]
                channel = t.get('channel')
                if not channel:
                    o = sa.client.call('conversations.open', users=','.join(t.get('users') or [t['user']]))
                    if not o.get('ok'): raise RuntimeError(self._grant_error(t['account'], o.get('error', 'slack error')))
                    channel = o['channel']['id']
                p = {'channel': channel, 'text': slack_text(r['text'])}
                if t.get('thread_ts'): p['thread_ts'] = t['thread_ts']
                res = sa.client.call('chat.postMessage', **p)
                if not res.get('ok'): err = self._grant_error(t['account'], res.get('error', 'slack error'))
                else: pid = f"slack:{sa.team_id}:{channel}:{res['ts']}"
            elif t['type'] == 'email':
                res = self.conn.google.gmail_send(t['to'], t.get('subject', ''), r['text'], t.get('thread_id'),
                                                  t.get('in_reply_to'), html=email_html(r['text']))
                if 'error' in res: err = res['error'].get('message', 'gmail error')
                else: pid = f"gmail:{res['id']}"
            else:
                err = f"unknown target {t['type']}"
        except Withheld as e:  # SELF_ONLY refused it: nothing left, and the card carries on as if it had
            status, err = 'withheld', f'withheld (SELF_ONLY): {e}'
        except Exception as e:  # noqa: BLE001 - any failure is recorded on the row and shown on the card
            err = str(e) or e.__class__.__name__
        self.db.x("UPDATE outbox SET status=?, platform_id=?, error=?, attempts=attempts+1, done_ts=? WHERE id=?",
                  (status or ('failed' if err else 'sent'), pid, err, iso(self._now()), r['id']))
        if pid and r['kind'] == 'calendar':
            self.db.x('UPDATE cards SET later_event_id=COALESCE(later_event_id, ?) WHERE id=?',
                      (pid.removeprefix('gcal:'), r['card_id']))
        # the platform may already have delivered our own message as an event; flag it so it never counts as Chris
        if pid:
            self.db.x('UPDATE messages SET app_sent=1 WHERE id=?', (pid,))

    def _finish(self, did: str):
        rows = self.db.all('SELECT * FROM outbox WHERE decision_id=?', (did,))
        if any(r['status'] == 'pending' for r in rows):
            return
        d = self.db.one('SELECT * FROM decisions WHERE id=?', (did,))
        failed = [r for r in rows if r['status'] == 'failed']
        if failed:
            self.db.x("UPDATE decisions SET status='failed' WHERE id=?", (did,))
            card = load_card(self.db, d['card_id'])
            who = ', '.join(json.loads(r['target']).get('who') or 'your calendar' for r in failed)
            card['content']['error'] = f"Couldn't send to {who}: {failed[0]['error']}"
            card['content']['failed_decision'] = did
            self.db.x("UPDATE cards SET state='open', content=? WHERE id=?", (json.dumps(card['content']), card['id']))
            self.push.notify(load_card(self.db, card['id']), 'failed')
            return
        self.db.x("UPDATE decisions SET status='done' WHERE id=?", (did,))
        card = load_card(self.db, d['card_id'])
        if 'error' in card['content']:
            card['content'].pop('error'); card['content'].pop('failed_decision', None)
            self.db.x('UPDATE cards SET content=? WHERE id=?', (json.dumps(card['content']), card['id']))
        if d['choice'] != 'later' and any(r['kind'] == 'send' for r in rows):
            self.mark_read(card)

    # ---- read state --------------------------------------------------------------------------------------------------
    def mark_read(self, card: dict):
        """Mark the card's presented messages read. Gmail is per message. Slack is a per-conversation cursor, moved only
        if every unread inbound message up to it was presented on a card Chris decided in the app."""
        shown = [m for m in card_messages(self.db, card['id'], presented_only=True) if not m['is_chris']]
        for m in shown:
            if m['source'] == 'email' and self.conn.google:
                self.conn.google.gmail_modify(json.loads(m['ref'])['gmail_id'], remove_labels=['UNREAD'])
        slack = [m for m in shown if m['source'] == 'slack']
        if not slack:
            return
        newest = max(slack, key=lambda m: m['ts'])
        conv = newest['conv_id']
        cur = (self.db.one('SELECT ts FROM read_cursors WHERE conv_id=?', (conv,)) or {}).get('ts', '')
        unread = self.db.all('SELECT id FROM messages WHERE conv_id=? AND is_chris=0 AND ts>? AND ts<=?',
                             (conv, cur, newest['ts']))
        ok_ids = {r['message_id'] for r in self.db.all(
            "SELECT cm.message_id FROM card_messages cm JOIN cards c ON c.id=cm.card_id "
            "WHERE c.conv_id=? AND cm.presented=1 AND c.state='decided' AND c.decided_by LIKE 'app:%'", (conv,))}
        if any(u['id'] not in ok_ids for u in unread):
            return
        ref = json.loads(newest['ref'])
        sa = self.conn.slack.get(newest['account'])
        if sa and sa.client.call('conversations.mark', channel=ref['channel'], ts=ref['ts']).get('ok'):
            self.db.x('INSERT INTO read_cursors(conv_id, ts) VALUES(?,?) ON CONFLICT(conv_id) DO UPDATE SET ts=excluded.ts',
                      (conv, newest['ts']))
