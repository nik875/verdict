"""A stand-in for one Slack workspace's Web API, answered from the historical export as of the simulated time of each
call. Same method names, parameters and response shapes as Slack, so the production client is a thin HTTP wrapper with
the same `call(method, **params)` signature.

Reads only see messages whose time is at or before the clock's now. Writes (chat.postMessage, conversations.mark,
conversations.open) are kept in memory and show up in later reads, as they would in Slack.

`events_between` is the sim's replacement for Slack's Events API: it returns the event_callback payloads Slack would
have POSTed to /slack/events for messages that arrived in [after, until). Half-open, so a message stamped at
the instant of a tick (such as the app's own send) arrives on the next one.
"""
from __future__ import annotations

import threading

from ..timeutil import iso, parse
from . import history as H


class SlackStub:
    def __init__(self, account: str, clock, chris_from: str | None = None):
        """`chris_from`: the simulation's install time. Chris's own messages from the export after it are left out: in
        the simulation the person using the app is Chris, so only what he does through the app happens."""
        self.ws: H.SlackWorkspace = H.slack_workspaces()[account]
        self.clock = clock
        hist = self.ws.messages
        self._hist = [m for m in hist if not (chris_from and m.user == self.ws.chris and m.iso >= chris_from)]
        self._lock = threading.RLock()
        self.posted: list[H.SlackMsg] = []         # messages the app sent
        self.last_read: dict[str, str] = {}        # channel -> ts
        self.extra_channels: dict[str, H.SlackChannel] = {}
        self.calls: list[tuple[str, dict]] = []    # every call, for tests
        self.injected: list[H.SlackMsg] = []       # sim-only messages added by tests or the demo script

    def _msgs(self):
        return self._hist + self.injected + self.posted

    # ---- plumbing ---------------------------------------------------------------------------------------------------
    @property
    def account(self): return self.ws.account

    def _now(self): return iso(self.clock.now())

    def _channels(self):
        return {**self.ws.channels, **self.extra_channels}

    def _visible(self, channel=None):
        now = self._now()
        msgs = [m for m in self._msgs() if m.iso <= now and (channel is None or m.channel == channel)]
        return sorted(msgs, key=lambda m: m.ts)

    def _msg_json(self, m: H.SlackMsg):
        d = {'type': 'message', 'user': m.user, 'text': m.text, 'ts': m.ts}
        if m.subtype: d['subtype'] = m.subtype
        return d

    def call(self, method: str, **p) -> dict:
        with self._lock:
            self.calls.append((method, p))
            fn = getattr(self, '_' + method.replace('.', '_'), None)
            if not fn:
                return {'ok': False, 'error': 'unknown_method'}
            return fn(**p)

    # ---- methods ----------------------------------------------------------------------------------------------------
    def _auth_test(self):
        return {'ok': True, 'team_id': self.ws.team_id, 'team': self.ws.team, 'user_id': self.ws.chris,
                'user': 'chris', 'url': f'https://{self.ws.domain}.slack.com/'}

    def _users_list(self, **_):
        return {'ok': True, 'members': [{'id': u, 'name': n.lower().replace(' ', '.'), 'real_name': n, 'deleted': False,
                                         'is_bot': False, 'profile': {'real_name': n, 'display_name': n.split()[0]}}
                                        for u, n in sorted(self.ws.users.items())]}

    def _users_info(self, user):
        n = self.ws.users.get(user)
        if not n: return {'ok': False, 'error': 'user_not_found'}
        return {'ok': True, 'user': {'id': user, 'real_name': n, 'profile': {'real_name': n}}}

    def _conv_json(self, c: H.SlackChannel):
        d = {'id': c.id, 'name': c.name, 'is_im': c.kind == 'im', 'is_channel': c.kind == 'channel',
             'is_mpim': c.kind == 'mpim',
             'is_member': True, 'last_read': self.last_read.get(c.id, '0000000000.000000')}
        if c.kind == 'im': d['user'] = c.other_user
        return d

    def _conversations_list(self, types=None, **_):
        started = {m.channel for m in self._visible()}
        return {'ok': True, 'channels': [self._conv_json(c) for c in self._channels().values()
                                         if c.id in started or c.id in self.extra_channels],
                'response_metadata': {'next_cursor': ''}}

    def _conversations_info(self, channel):
        c = self._channels().get(channel)
        if not c: return {'ok': False, 'error': 'channel_not_found'}
        return {'ok': True, 'channel': self._conv_json(c)}

    def _conversations_history(self, channel, oldest=None, latest=None, limit=100, inclusive=False, **_):
        if channel not in self._channels(): return {'ok': False, 'error': 'channel_not_found'}
        msgs = self._visible(channel)
        if oldest: msgs = [m for m in msgs if (m.ts >= oldest if inclusive else m.ts > oldest)]
        if latest: msgs = [m for m in msgs if (m.ts <= latest if inclusive else m.ts < latest)]
        msgs = msgs[::-1][:int(limit)]  # newest first, like Slack
        return {'ok': True, 'messages': [self._msg_json(m) for m in msgs], 'has_more': False}

    def _conversations_open(self, users):
        uids = [u for u in users.split(',') if u != self.ws.chris]
        if any(u not in self.ws.users for u in uids) or not uids: return {'ok': False, 'error': 'user_not_found'}
        if len(uids) > 1:   # a group DM: the same people always get the same one, as in Slack
            members = {self.ws.chris, *uids}
            for c in self._channels().values():
                if c.kind == 'mpim' and c.members == members:
                    return {'ok': True, 'channel': {'id': c.id}}
            cid = 'G' + H._h(self.account + ','.join(sorted(uids)), 8)
            name = 'mpdm-' + '--'.join(self.ws.users[u].split()[0].lower() for u in [self.ws.chris, *uids]) + '-1'
            self.extra_channels[cid] = H.SlackChannel(cid, name, 'mpim', members)
            return {'ok': True, 'channel': {'id': cid}}
        uid = uids[0]
        for c in self._channels().values():
            if c.kind == 'im' and c.other_user == uid:
                return {'ok': True, 'channel': {'id': c.id}}
        cid = 'D' + H._h(self.account + uid, 8)
        self.extra_channels[cid] = H.SlackChannel(cid, self.ws.users[uid], 'im', {self.ws.chris, uid}, uid)
        return {'ok': True, 'channel': {'id': cid}}

    def _chat_postMessage(self, channel, text, thread_ts=None, **_):
        if channel not in self._channels(): return {'ok': False, 'error': 'channel_not_found'}
        now = self.clock.now()
        ts = H.slack_ts(iso(now))
        taken = {m.ts for m in self._msgs() if m.channel == channel}
        while ts in taken:
            sec, mic = ts.split('.'); ts = f'{sec}.{int(mic) + 1:06d}'
        m = H.SlackMsg(f'posted:{len(self.posted) + 1}', channel, ts, iso(now), self.ws.chris, text)
        self.posted.append(m)
        return {'ok': True, 'channel': channel, 'ts': ts, 'message': self._msg_json(m)}

    def _conversations_mark(self, channel, ts):
        if channel not in self._channels(): return {'ok': False, 'error': 'channel_not_found'}
        self.last_read[channel] = ts
        return {'ok': True}

    def _chat_getPermalink(self, channel, message_ts):
        return {'ok': True, 'channel': channel,
                'permalink': f"https://{self.ws.domain}.slack.com/archives/{channel}/p{message_ts.replace('.', '')}"}

    # ---- sim-only: the Events API feed ------------------------------------------------------------------------------
    def events_between(self, after_iso: str | None, until_iso: str) -> list[dict]:
        with self._lock:
            out = []
            for m in sorted(self._msgs(), key=lambda m: (m.iso, m.ts)):
                if m.iso >= until_iso or (after_iso and m.iso < after_iso):
                    continue
                ch = self._channels()[m.channel]
                ev = {'type': 'message', 'channel': m.channel, 'user': m.user, 'text': m.text, 'ts': m.ts,
                      'event_ts': m.ts, 'channel_type': ch.kind if ch.kind in ('im', 'mpim') else 'channel'}
                if m.subtype: ev['subtype'] = m.subtype
                out.append({'type': 'event_callback', 'team_id': self.ws.team_id, 'api_app_id': 'ASIMDECKS',
                            'event_id': 'Ev' + H._h(m.channel + m.ts, 10), 'event_time': int(parse(m.iso).timestamp()),
                            'authorizations': [{'team_id': self.ws.team_id, 'user_id': self.ws.chris, 'is_bot': False}],
                            'event': ev})
            return out

    def inject(self, channel: str, user: str, text: str, at_iso: str) -> str:
        """Sim-only: a message from someone else, arriving at `at_iso`. Returns its ts."""
        with self._lock:
            ts = H.slack_ts(at_iso)
            taken = {m.ts for m in self._msgs() if m.channel == channel}
            while ts in taken:
                sec, mic = ts.split('.'); ts = f'{sec}.{int(mic) + 1:06d}'
            self.injected.append(H.SlackMsg(f'injected:{len(self.injected) + 1}', channel, ts, at_iso, user, text))
            return ts

    def hist_id(self, channel: str, ts: str) -> str | None:
        """Export id of a message (tests and debugging only)."""
        for m in self._msgs():
            if m.channel == channel and m.ts == ts: return m.hist_id
        return None
