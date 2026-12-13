"""Turning source events into message rows.

- Slack: `slack_event` takes an Events API payload (event_callback) exactly as Slack POSTs it to /slack/events.
- Gmail: `gmail_poll` reads users.history.list from the stored historyId.
- First install: `backfill` loads the last 60 days of each conversation as context (enough to tell a regular
  correspondent from a stranger), and leaves only today's messages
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
SLACK_REF = re.compile(r'<([@#!])([^>|]+)(?:\|([^>]*))?>')


def slack_text(sa, text: str) -> str:
    """Slack's markup as a person reads it: `<@U123>` becomes @Name (the owner is @Chris, the name every prompt
    uses for him, so the model knows the message is addressed to him), `<#C123|general>` #general, `<!here>` @here.
    Left raw, a mention is an opaque ID and the model can't tell the message is for him."""
    def sub(m):
        kind, ref, label = m[1], m[2], m[3]
        if kind == '@':
            return '@' + (CHRIS_NAME if ref == sa.chris else label or sa.user_name(ref))
        if kind == '#':
            return '#' + (label or sa.channel(ref).get('name', ref))
        return '@' + (label or ref.split('^')[0]).lstrip('@')
    return SLACK_REF.sub(sub, text)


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
    raw = ev.get('text') or ''
    text = slack_text(sa, raw)
    return {
        'id': f'slack:{sa.team_id}:{channel}:{ev["ts"]}', 'source': 'slack', 'account': sa.account,
        'conv_id': sa.conv_id(channel), 'conv_title': title, 'conv_type': 'dm' if is_im else 'group',
        'sender': sender, 'sender_id': uid, 'is_chris': int(uid == sa.chris),
        'ts': iso(D.datetime.fromtimestamp(float(ev['ts']), D.timezone.utc)), 'text': text,
        'ref': json.dumps({'channel': channel, 'ts': ev['ts'], 'thread_ts': ev.get('thread_ts')}),
        'mentions_chris': int(f'<@{sa.chris}' in raw or bool(NAME.search(raw))),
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
    text = msg.get('bodyText') or msg.get('snippet') or ''   # bodyText: the live client's plain-text body
    return {
        'id': f'gmail:{msg["id"]}', 'source': 'email', 'account': conn.email_account,
        'conv_id': f'gmail:{msg["threadId"]}', 'conv_title': _header(msg, 'Subject'), 'conv_type': 'email',
        'sender': CHRIS_NAME if outbound else display_name(frm), 'sender_id': frm, 'is_chris': int(outbound),
        'ts': iso(D.datetime.fromtimestamp(int(msg['internalDate']) / 1000, D.timezone.utc)), 'text': text,
        'ref': json.dumps({'gmail_id': msg['id'], 'thread_id': msg['threadId'], 'from': frm,
                           'subject': _header(msg, 'Subject'), 'message_id': _header(msg, 'Message-ID')}),
        'mentions_chris': 1,
    }


SKIP_LABELS = {'SPAM', 'TRASH', 'DRAFT', 'CATEGORY_PROMOTIONS', 'CATEGORY_SOCIAL'}


def gmail_store(db, conn, msg: dict) -> str | None:
    if SKIP_LABELS & set(msg.get('labelIds', [])):
        return None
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
        prof = conn.google.gmail_profile()
        if 'historyId' in prof:
            db.put('gmail_history_id', prof['historyId'])
        return 0
    r = conn.google.gmail_history(start)
    if 'error' in r:   # e.g. 404: the stored historyId is too old; start again from now
        if r['error'].get('code') == 404:
            db.put('gmail_history_id', None)
        return 0
    n = 0
    for h in r.get('history', []):
        for a in h.get('messagesAdded', []):
            msg = conn.google.gmail_get(a['message']['id'])
            if 'error' not in msg and gmail_store(db, conn, msg):
                n += 1
    db.put('gmail_history_id', r['historyId'])
    return n


def backfill(db, conn, now: D.datetime, context_days: int = 60, accounts: list[str] | None = None) -> int:
    """First connection of a source. Load each conversation's recent history; only today's unanswered inbound stays
    for the pipeline. `accounts` limits it to the sources just connected (default: all of them, the first install).

    Rows go in already handled, and only today's unanswered ones are released at the end, so a pipeline running
    meanwhile (production backfills in the background) never frames a message that turns out to be answered."""
    since = now - D.timedelta(days=context_days)
    today = local_midnight(now)
    added: list[str] = []

    def keep(row):
        if allowed(db, row['account'], row['conv_id']) and _insert(db, dict(row, handled=1)):
            added.append(row['id'])

    for sa in list(conn.slack.values()):
        if accounts is not None and sa.account not in accounts:
            continue
        chans = sorted(sa.channels.values(), key=lambda c: (not c.get('is_im'), not c.get('is_mpim')))  # DMs first
        for ch in chans:
            if ch.get('is_member') is False or ch.get('is_archived'):
                continue
            r = sa.client.call('conversations.history', channel=ch['id'], oldest=f'{since.timestamp():.6f}', limit=200)
            for ev in reversed(r.get('messages', [])):
                if ev.get('subtype') in SKIP_SUBTYPES or 'ts' not in ev:
                    continue
                keep(slack_row(sa, ch['id'], ev))
    if conn.google and (accounts is None or conn.email_account in accounts):
        prof = conn.google.gmail_profile()
        for ref in conn.google.gmail_list(int(since.timestamp())).get('messages', []):
            msg = conn.google.gmail_get(ref['id'])
            if 'error' not in msg and not SKIP_LABELS & set(msg.get('labelIds', [])):
                keep(gmail_row(conn, msg))
        if 'historyId' in prof:
            db.put('gmail_history_id', prof['historyId'])
    # everything before today is context; today's inbound before Chris's last reply in that conversation is answered
    last = {r['conv_id']: r['last'] for r in
            db.all('SELECT conv_id, MAX(ts) AS last FROM messages WHERE is_chris=1 GROUP BY conv_id')}
    cut = iso(today)
    for k in range(0, len(added), 500):
        chunk = added[k:k + 500]
        rows = db.all(f"SELECT id, conv_id, ts FROM messages WHERE is_chris=0 AND ts>=? "
                      f"AND id IN ({','.join('?' * len(chunk))})", (cut, *chunk))
        release = [r['id'] for r in rows if r['ts'] > last.get(r['conv_id'], '')]
        if release:
            db.x(f"UPDATE messages SET handled=0 WHERE id IN ({','.join('?' * len(release))})", tuple(release))
    if db.get('install_ts') is None:
        db.put('install_ts', iso(now))
    if db.get('slack_events_after') is None:
        db.put('slack_events_after', iso(now))
    return len(added)
