"""Turning source events into message rows.

- Slack: `slack_event` takes an Events API payload (event_callback) exactly as Slack POSTs it to /slack/events.
- Gmail: `gmail_poll` reads users.history.list from the stored historyId.
- First install: `backfill` loads the last 7 days of each conversation as context, and leaves only today's messages
  that Chris hasn't answered for the pipeline (APP-SPEC "First install").

Every message is stored with a stable id built from its platform coordinates. The app's own sends are recognised by
that id (the outbox records it), so they never count as Chris replying himself.
"""
from __future__ import annotations

import datetime as D
import json
import re
from email.utils import parseaddr

from .identity import CHRIS_NAME
from .timeutil import iso, local_midnight, parse

NAME = re.compile(r'\bchris\b|@chris', re.I)
SKIP_SUBTYPES = {'message_changed', 'message_deleted', 'channel_join', 'channel_leave', 'channel_topic',
                 'channel_purpose', 'channel_name'}


def allowed(db, account: str, conv_id: str) -> bool:
    if account in db.get('excluded_accounts', []):
        return False
    return conv_id not in db.get('excluded_convs', [])


def _app_sent(db, msg_id: str) -> bool:
    return db.one('SELECT 1 FROM outbox WHERE platform_id=?', (msg_id,)) is not None


def _insert(db, row: dict) -> bool:
    cols = ', '.join(row)
    q = ', '.join('?' * len(row))
    cur = db.x(f'INSERT OR IGNORE INTO messages ({cols}) VALUES ({q})', tuple(row.values()))
    return cur.rowcount == 1


def slack_row(sa, channel: str, ev: dict) -> dict:
    ch = sa.channel(channel)
    is_im = bool(ch.get('is_im')) or channel.startswith('D')
    uid = ev.get('user') or ev.get('bot_id') or ''
    sender = sa.user_name(uid) if ev.get('user') else (ev.get('username') or 'bot')
    title = sa.user_name(ch['user']) if is_im and ch.get('user') else ch.get('name', channel)
    text = ev.get('text') or ''
    return {
        'id': f'slack:{sa.team_id}:{channel}:{ev["ts"]}', 'source': 'slack', 'account': sa.account,
        'conv_id': sa.conv_id(channel), 'conv_title': title, 'conv_type': 'dm' if is_im else 'group',
        'sender': sender, 'sender_id': uid, 'is_chris': int(uid == sa.chris),
        'ts': iso(D.datetime.fromtimestamp(float(ev['ts']), D.timezone.utc)), 'text': text,
        'ref': json.dumps({'channel': channel, 'ts': ev['ts'], 'thread_ts': ev.get('thread_ts')}),
        'mentions_chris': int(f'<@{sa.chris}>' in text or bool(NAME.search(text))),
    }


def slack_event(db, conn, payload: dict) -> str | None:
    """Store one Events API message event. Returns the message id, or None if it was skipped."""
    if payload.get('type') != 'event_callback':
        return None
    ev = payload.get('event') or {}
    if ev.get('type') != 'message' or ev.get('subtype') in SKIP_SUBTYPES or 'ts' not in ev:
        return None
    sa = conn.slack_by_team(payload.get('team_id'))
    if not sa:
        return None
    row = slack_row(sa, ev['channel'], ev)
    if not allowed(db, sa.account, row['conv_id']):
        return None
    row['app_sent'] = int(_app_sent(db, row['id']))
    return row['id'] if _insert(db, row) else None


def _header(msg: dict, name: str) -> str:
    return next((h['value'] for h in msg.get('payload', {}).get('headers', []) if h['name'].lower() == name.lower()), '')


def display_name(frm: str) -> str:
    """'Ann Lee <ann@x.com>' -> 'Ann Lee'. Tolerates the export's redacted '<<redacted>@x.com>' addresses."""
    name, addr = parseaddr(frm)
    if not name and '<' in frm:
        name = frm[:frm.index('<')].strip().strip('"\'')
    return name or addr or frm


def gmail_row(conn, msg: dict) -> dict:
    outbound = 'SENT' in msg.get('labelIds', [])
    frm = _header(msg, 'From')
    text = msg.get('snippet') or ''
    return {
        'id': f'gmail:{msg["id"]}', 'source': 'email', 'account': conn.email_account,
        'conv_id': f'gmail:{msg["threadId"]}', 'conv_title': _header(msg, 'Subject'), 'conv_type': 'email',
        'sender': CHRIS_NAME if outbound else display_name(frm), 'sender_id': frm, 'is_chris': int(outbound),
        'ts': iso(D.datetime.fromtimestamp(int(msg['internalDate']) / 1000, D.timezone.utc)), 'text': text,
        'ref': json.dumps({'gmail_id': msg['id'], 'thread_id': msg['threadId'], 'from': frm,
                           'subject': _header(msg, 'Subject'), 'message_id': _header(msg, 'Message-ID')}),
        'mentions_chris': 1,
    }


def gmail_store(db, conn, msg: dict) -> str | None:
    row = gmail_row(conn, msg)
    if not allowed(db, conn.email_account, row['conv_id']):
        return None
    row['app_sent'] = int(_app_sent(db, row['id']))
    return row['id'] if _insert(db, row) else None


def gmail_poll(db, conn) -> int:
    if not conn.google:
        return 0
    start = db.get('gmail_history_id')
    if start is None:
        db.put('gmail_history_id', conn.google.gmail_profile()['historyId'])
        return 0
    r = conn.google.gmail_history(start)
    n = 0
    for h in r.get('history', []):
        for a in h.get('messagesAdded', []):
            msg = conn.google.gmail_get(a['message']['id'])
            if 'error' not in msg and gmail_store(db, conn, msg):
                n += 1
    db.put('gmail_history_id', r['historyId'])
    return n


def backfill(db, conn, now: D.datetime, context_days: int = 7):
    """First install. Load each conversation's recent history; only today's unanswered inbound stays for the pipeline."""
    since = now - D.timedelta(days=context_days)
    today = local_midnight(now)
    for sa in conn.slack.values():
        for cid in list(sa.channels):
            r = sa.client.call('conversations.history', channel=cid, oldest=f'{since.timestamp():.6f}', limit=200)
            for ev in reversed(r.get('messages', [])):
                if ev.get('subtype') in SKIP_SUBTYPES:
                    continue
                row = slack_row(sa, cid, ev)
                if allowed(db, sa.account, row['conv_id']):
                    _insert(db, row)
    if conn.google:
        prof = conn.google.gmail_profile()
        for ref in conn.google.gmail_list(int(since.timestamp())).get('messages', []):
            msg = conn.google.gmail_get(ref['id'])
            if 'error' not in msg:
                gmail_store(db, conn, msg)
        db.put('gmail_history_id', prof['historyId'])
    # everything before today is context; today's inbound before Chris's last reply in that conversation is answered
    db.x('UPDATE messages SET handled=1 WHERE ts < ?', (iso(today),))
    for r in db.all('SELECT conv_id, MAX(ts) AS last FROM messages WHERE is_chris=1 GROUP BY conv_id'):
        db.x('UPDATE messages SET handled=1 WHERE conv_id=? AND ts <= ?', (r['conv_id'], r['last']))
    db.put('install_ts', iso(now))
    db.put('slack_events_after', iso(now))
