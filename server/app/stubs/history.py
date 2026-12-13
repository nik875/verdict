"""The historical export, reshaped into what Slack and Google would have held. Only the stubs import this module. The
app never reads the export directly; it only sees API responses, exactly as it would in production.

Scope: the two Slack workspaces, Chris's Gmail, and his calendar. Beeper networks (WhatsApp, Discord, LinkedIn, X) are
deferred and left out.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
from dataclasses import dataclass, field

from ..identity import CHRIS_EMAIL, CHRIS_NAME  # noqa: F401  (the stubs read them from here)
from ..timeutil import parse

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
# The hackathon export is gitignored (never committed). Point HACKATHON_DATA at it, or put it in <repo>/data.
DATA = os.environ.get('HACKATHON_DATA') or os.path.join(ROOT, 'data')

WORKSPACES = {
    'slack:equistamp': {'team_id': 'TEQUISTMP', 'team': 'EquiStamp', 'domain': 'equistamp', 'chris': 'UCHRISEQS'},
    'slack:maip': {'team_id': 'TMAIPSLAK', 'team': 'MAIP', 'domain': 'maip', 'chris': 'UCHRISMAP'},
}


def _h(s: str, n: int = 9) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:n].upper()


@dataclass
class SlackMsg:
    hist_id: str          # id in the export (bp:…), kept for tests and debugging only
    channel: str
    ts: str               # Slack ts, "seconds.micros"
    iso: str              # same instant, ISO UTC
    user: str
    text: str
    subtype: str | None = None


@dataclass
class SlackChannel:
    id: str
    name: str
    kind: str             # im | channel | mpim
    members: set = field(default_factory=set)
    other_user: str | None = None   # for an im


@dataclass
class SlackWorkspace:
    account: str
    team_id: str
    team: str
    domain: str
    chris: str
    users: dict           # user id -> real name
    channels: dict        # channel id -> SlackChannel
    messages: list        # SlackMsg sorted by time


def slack_ts(iso: str) -> str:
    dt = parse(iso)
    return f'{int(dt.timestamp())}.{dt.microsecond:06d}'


@functools.lru_cache(maxsize=1)
def load_messages() -> list:
    rows = [json.loads(l) for l in open(os.path.join(DATA, 'A_attention', 'messages.jsonl'))]
    rows.sort(key=lambda m: (m['ts'], m['id']))
    return rows


@functools.lru_cache(maxsize=1)
def slack_workspaces() -> dict:
    out = {}
    for account, meta in WORKSPACES.items():
        users = {meta['chris']: CHRIS_NAME}
        name_to_id = {CHRIS_NAME: meta['chris']}
        channels, msgs, seen_ts = {}, [], set()
        for m in load_messages():
            if m['account'] != account:
                continue
            sender = CHRIS_NAME if m['direction'] == 'out' else m['sender']
            uid = name_to_id.get(sender)
            if not uid:
                uid = name_to_id[sender] = 'U' + _h(account + sender, 8)
                users[uid] = sender
            kind = 'im' if m['thread_type'] == 'dm' else 'channel'
            cid = ('D' if kind == 'im' else 'C') + _h(m['thread_id'], 8)
            ch = channels.get(cid)
            if not ch:
                ch = channels[cid] = SlackChannel(cid, m['thread_title'] or cid, kind)
            ch.members.update({meta['chris'], uid})
            if kind == 'im' and uid != meta['chris']:
                ch.other_user = uid
            ts = slack_ts(m['ts'])
            while (cid, ts) in seen_ts:  # Slack ts are unique per channel
                sec, mic = ts.split('.'); ts = f'{sec}.{int(mic) + 1:06d}'
            seen_ts.add((cid, ts))
            sub = 'bot_message' if m.get('kind') == 'notice' else None
            msgs.append(SlackMsg(m['id'], cid, ts, m['ts'], uid, m['body'] or '', sub))
        out[account] = SlackWorkspace(account, meta['team_id'], meta['team'], meta['domain'], meta['chris'],
                                      users, channels, msgs)
    return out


@dataclass
class Email:
    hist_id: str
    id: str               # Gmail message id
    thread_id: str
    iso: str
    sender: str
    subject: str
    snippet: str
    outbound: bool
    history_id: int       # position in arrival order, 1-based


def is_cut_off(body: str) -> bool:
    """The export keeps only Gmail's ~200-character preview of each email. A preview that runs to the limit, or stops
    without ending a sentence, is missing the rest of the message."""
    body = (body or '').rstrip()
    return len(body) >= 180 or not body.endswith(('.', '!', '?', ')', '"', '\u201d'))


@functools.lru_cache(maxsize=1)
def emails() -> list:
    # cut-off previews are left out of the simulation: a card built from half a message misleads more than it helps
    keep_cut = os.environ.get('SIM_CUT_OFF_EMAIL') == '1'   # the tests keep them: they exercise the email path
    rows = [m for m in load_messages() if m['source'] == 'email' and (keep_cut or not is_cut_off(m['body']))]
    return [Email(m['id'], m['id'].removeprefix('gm:'), m['thread_id'], m['ts'], m['sender'], m['thread_title'] or '',
                  m['body'] or '', m['direction'] == 'out', i + 1) for i, m in enumerate(rows)]


@functools.lru_cache(maxsize=1)
def calendar_events() -> list:
    return json.load(open(os.path.join(DATA, 'A_attention', 'calendar.json')))['events']
