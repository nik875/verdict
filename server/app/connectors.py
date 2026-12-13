"""The set of connected accounts. Each Slack workspace has a client with `call(method, **params)`, the Web API
signature; Google has one client with Gmail and Calendar methods. In the simulation these are the stubs; in production
they are HTTP clients with the same methods.

Also keeps small caches the pipeline needs: workspace identity (auth.test), user names, conversation names.
"""
from __future__ import annotations

import re
import time

from .identity import CHRIS_EMAIL

MEMBER_TTL_S = 300


class SlackAccount:
    def __init__(self, account: str, client):
        self.account = account
        self.client = client
        self.bot = None   # SLACK_SEND=bot: the Verdict bot's client, which posts instead of Chris (handoff_url)
        a = client.call('auth.test')
        if not a.get('ok'):
            raise RuntimeError(f'slack auth.test failed for {account}: {a}')
        self.team_id = a['team_id']
        self.team = a['team']
        self.chris = a['user_id']
        self.domain = re.sub(r'^https://([^.]+)\.slack\.com/?$', r'\1', a['url'])
        self.users: dict[str, str] = {}
        self.channels: dict[str, dict] = {}
        self.members: dict[str, tuple[bool, float]] = {}
        self.refresh()

    def refresh(self):
        r = self.client.call('users.list')
        self.users = {u['id']: u.get('real_name') or u['name'] for u in r.get('members', []) if not u.get('deleted')}
        r = self.client.call('conversations.list', types='im,mpim,public_channel,private_channel')
        self.channels = {c['id']: c for c in r.get('channels', [])}
        now = time.monotonic()
        self.members = {cid: (yes, now) for cid, c in self.channels.items()
                        if (yes := self._is_member(c)) is not None}

    @staticmethod
    def _is_member(c: dict) -> bool | None:
        """A DM or group DM is listed (or found) only for its participants; a channel says whether we're in it. None
        when it doesn't say: conversations.list gives `is_member: null` for a user token, while conversations.info
        on the same channel gives true, so a missing answer is unknown, never no."""
        if c.get('is_im') or c.get('is_mpim'):
            return True
        m = c.get('is_member')
        return None if m is None else bool(m)

    def member_of(self, cid: str) -> bool:
        """Is this account in the conversation? From conversations.list, then conversations.info; only a definite
        answer is kept (5 minutes), so an unknown is asked again rather than served as a cached no."""
        hit = self.members.get(cid)
        if hit and time.monotonic() - hit[1] < MEMBER_TTL_S:
            return hit[0]
        r = self.client.call('conversations.info', channel=cid)
        yes = self._is_member(r['channel']) if r.get('ok') else None
        if r.get('ok'):
            self.channels[cid] = r['channel']
        if yes is not None:
            self.members[cid] = (yes, time.monotonic())
        return bool(yes)

    def user_name(self, uid: str) -> str:
        if uid not in self.users:
            r = self.client.call('users.info', user=uid)
            if r.get('ok'):
                self.users[uid] = r['user'].get('real_name') or uid
        return self.users.get(uid, uid)

    def channel(self, cid: str) -> dict:
        if cid not in self.channels:
            r = self.client.call('conversations.info', channel=cid)
            self.channels[cid] = r['channel'] if r.get('ok') else {'id': cid, 'name': cid}
        return self.channels[cid]

    def handoff_url(self, target: dict) -> str | None:
        """With a bot (SLACK_SEND=bot): None if the bot can post this reply (a public channel, or a thread in one),
        else the link that opens the conversation in Slack so Chris sends it himself (DMs, group DMs, private
        channels: a bot isn't in those). The one DM it is in, its own with Chris, it posts into. Without a bot, None:
        everything is sent as Chris."""
        if self.bot is None:
            return None
        ch = target.get('channel')
        if ch:
            c = self.channel(ch)
            if not (ch.startswith('D') or c.get('is_im') or c.get('is_mpim') or c.get('is_private')):
                return None
            if (ch.startswith('D') or c.get('is_im')) and c.get('user') and c['user'] == self.bot_user:
                return None   # the bot's own DM with Chris (im:write): it posts there like anywhere public
            base = f'https://{self.domain}.slack.com/archives/{ch}'
            t = target.get('thread_ts')
            return f"{base}/p{t.replace('.', '')}?thread_ts={t}&cid={ch}" if t else base
        if target.get('user'):
            return f"slack://user?team={self.team_id}&id={target['user']}"
        return f'slack://open?team={self.team_id}'

    @property
    def bot_user(self) -> str | None:
        """The Verdict bot's own user id (auth.test on its token), or None without a bot or if Slack can't say (then a
        DM is handed off, the safe side). Kept once known."""
        if self.bot is None:
            return None
        if getattr(self, '_bot_user', None) is None:
            try:
                r = self.bot.call('auth.test')
            except Exception:  # noqa: BLE001 - unknown: hand off rather than post where it may not reach
                return None
            self._bot_user = r.get('user_id') if r.get('ok') else None
        return self._bot_user

    def conv_id(self, channel: str) -> str:
        return f'slack:{self.team_id}:{channel}'

    def permalink(self, channel: str, ts: str, thread_ts: str | None = None) -> str:
        """The message's web permalink, in the form chat.getPermalink returns. Slack opens it in its app when the app
        is installed (a universal link on phones, the "Open in Slack" hand-off on desktop) and in the browser if not.
        A reply in a thread carries the parent's ts, so it opens in its thread."""
        url = f"https://{self.domain}.slack.com/archives/{channel}/p{ts.replace('.', '')}"
        if thread_ts and thread_ts != ts:
            url += f'?thread_ts={thread_ts}&cid={channel}'
        return url


class Connectors:
    def __init__(self, slack_clients: dict | None = None, google=None, email_account: str = f'email:{CHRIS_EMAIL}'):
        self.slack: dict[str, SlackAccount] = {acc: SlackAccount(acc, c) for acc, c in (slack_clients or {}).items()}
        self.google = google
        self.email_account = email_account if google else None
        self.chris_email = email_account.split(':', 1)[1] if google else None

    def add_slack(self, account: str, client) -> SlackAccount:
        """Connect a workspace while running (production: the Slack install's callback). Raises if auth.test fails."""
        sa = SlackAccount(account, client)
        self.slack = {**self.slack, account: sa}   # a new dict, so a loop over the old one isn't disturbed
        return sa

    def remove_slack(self, account: str):
        self.slack = {k: v for k, v in self.slack.items() if k != account}

    def clear_google(self):
        self.google = None
        self.email_account = None
        self.chris_email = None

    def set_google(self, client, email: str):
        self.google = client
        self.email_account = f'email:{email}'
        self.chris_email = email

    @property
    def scheduling(self) -> bool:
        """Can Verdict put anything on Chris's calendar? Only with Google connected (GOOGLE=off never connects it):
        without it there are no calendar actions, no time picker for a reply, and Later only brings a card back."""
        return self.google is not None

    def slack_by_team(self, team_id: str) -> SlackAccount | None:
        return next((s for s in self.slack.values() if s.team_id == team_id), None)
