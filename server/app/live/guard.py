"""Self-only sends: a hidden safety setting (`SELF_ONLY=1`) for a deployment whose owner is trying the app on their own
accounts. Every connector client is wrapped at the transport layer, so no code path can reach another person:

- Slack: read methods pass; `conversations.open` passes only for the owner alone; `chat.postMessage` passes only into
  the owner's own DM. Every other method (any write, any method we don't know) is refused.
- Gmail: reads and label changes pass; `gmail_send` passes only when every recipient is the owner's own address.
- Calendar: reads, deletes and new events on the owner's own calendar pass; an event with attendees is refused.

A refused call raises `Withheld`. The executor records it on the outbox row and treats the decision as done, so the
card flow looks normal but nothing leaves. Anything else that hits a refusal gets an exception: it fails closed.
"""
from __future__ import annotations

import sys
from email.utils import getaddresses

SLACK_READ = frozenset({
    'auth.test', 'auth.revoke', 'users.list', 'users.info', 'users.conversations', 'users.profile.get', 'team.info',
    'conversations.list', 'conversations.info', 'conversations.history', 'conversations.replies',
    'conversations.members', 'conversations.mark', 'bots.info'})
GOOGLE_READ = frozenset({'gmail_profile', 'gmail_history', 'gmail_list', 'gmail_get', 'gmail_modify',
                         'calendar_list', 'calendar_freebusy', 'calendar_delete'})


class Withheld(Exception):
    """A send to someone other than the owner, refused by SELF_ONLY."""


def _withhold(why: str):
    print(f'SELF_ONLY withheld: {why}', file=sys.stderr, flush=True)
    raise Withheld(why)


class SelfOnlySlack:
    def __init__(self, client):
        self.inner = client
        a = client.call('auth.test')
        self.me = a.get('user_id') if a.get('ok') else None
        self.own_dms: set[str] = set()

    def _own_dm(self, channel: str) -> bool:
        if channel in self.own_dms:
            return True
        info = self.inner.call('conversations.info', channel=channel)
        c = info.get('channel') or {}
        if self.me and info.get('ok') and c.get('is_im') and c.get('user') == self.me:
            self.own_dms.add(channel)
            return True
        return False

    def call(self, method: str, **params) -> dict:
        if method in SLACK_READ:
            return self.inner.call(method, **params)
        if method == 'conversations.open':
            users = [u.strip() for u in str(params.get('users', '')).split(',') if u.strip()]
            if not self.me or users != [self.me]:
                _withhold(f'slack conversations.open users={users}')
            r = self.inner.call(method, **params)
            if r.get('ok'):
                self.own_dms.add(r['channel']['id'])
            return r
        if method == 'chat.postMessage':
            ch = str(params.get('channel', ''))
            if not self._own_dm(ch):
                _withhold(f'slack chat.postMessage channel={ch}')
            return self.inner.call(method, **params)
        _withhold(f'slack {method}')


class SelfOnlyGoogle:
    def __init__(self, client):
        self.inner = client
        self.me = (client.gmail_profile().get('emailAddress') or '').lower() or None

    def __getattr__(self, name):
        if name in GOOGLE_READ:
            return getattr(self.inner, name)
        if name.startswith('_'):
            raise AttributeError(name)
        return lambda *a, **k: _withhold(f'google {name}')

    def gmail_send(self, to: str, *args, **kwargs):
        addrs = [a.lower() for _, a in getaddresses([to or ''])]
        if not self.me or not addrs or any(a != self.me for a in addrs):
            _withhold(f'gmail_send to={to}')
        return self.inner.gmail_send(to, *args, **kwargs)

    def calendar_insert(self, event: dict):
        if event.get('attendees'):
            _withhold('calendar_insert with attendees')
        return self.inner.calendar_insert(event)
