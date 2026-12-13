import datetime as D
import functools
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('SIM_CUT_OFF_EMAIL', '1')   # the email tests need the export's (cut-off) emails

from app.engine import SimApp  # noqa: E402
from app.identity import assistant, roster  # noqa: E402
from app.stubs import history as H  # noqa: E402
from app.pipeline import load_card  # noqa: E402
from app.timeutil import iso, parse  # noqa: E402

START = parse('2026-12-10T14:00:00.000Z')   # Thu Dec 10, 08:00 Central
EQ, MAIP = 'slack:equistamp', 'slack:maip'
# The export and private/roster.md are gitignored. The tests need both: the people they use are picked from them by
# role at run time, so no name or id from the dataset is committed.
HAVE_DATA = os.path.isdir(os.path.join(H.DATA, 'A_attention')) and assistant() is not None


def pytest_collection_modifyitems(config, items):
    """Without the export and roster, only tests marked no_data run."""
    if HAVE_DATA:
        return
    skip = pytest.mark.skip(reason='hackathon export or private/roster.md not found: set HACKATHON_DATA and '
                                   'HACKATHON_PRIVATE, or put them in <repo>/data and <repo>/private')
    for item in items:
        if 'no_data' not in item.keywords:
            item.add_marker(skip)


def pytest_configure(config):
    config.addinivalue_line('markers', 'no_data: runs without the hackathon export')


def first(name: str) -> str:
    return name.split()[0]


class _Ids:
    """People, channels and Slack ids, picked from the export by role at test time so none are committed."""

    @functools.cached_property
    def ws(self): return H.slack_workspaces()[EQ]

    @functools.cached_property
    def maip_ws(self): return H.slack_workspaces()[MAIP]

    def user(self, name: str) -> str:
        return next(u for u, n in self.ws.users.items() if n == name or n.split()[0] == name)

    def dm(self, name: str) -> str:
        uid = self.user(name)
        return next(c.id for c in self.ws.channels.values() if c.kind == 'im' and c.other_user == uid)

    def channel(self, name: str) -> str:
        return next(c.id for c in self.ws.channels.values() if c.kind != 'im' and c.name.lstrip('#') == name)

    @functools.cached_property
    def _plain(self) -> list[str]:
        """Full names (two or more words) whose first name is unique across both workspaces and not on the roster."""
        from collections import Counter
        names = {n for ws in (self.ws, self.maip_ws) for u, n in ws.users.items() if u != ws.chris}
        firsts = Counter(first(n) for n in names)
        return sorted(n for n in names if ' ' in n and firsts[first(n)] == 1 and first(n) not in roster())

    @functools.cached_property
    def quiet_name(self) -> str:
        """Someone in EquiStamp with no DM with Chris in the export, so a fresh DM with them is quiet."""
        dm_with = {c.other_user for c in self.ws.channels.values() if c.kind == 'im'}
        return next(n for n in self._plain if n in self.ws.users.values() and self.user(n) not in dm_with)

    @functools.cached_property
    def quiet(self): return self.user(self.quiet_name)

    @functools.cached_property
    def other_name(self) -> str:
        """Another EquiStamp full name, for resolving by first name."""
        return next(n for n in self._plain if n in self.ws.users.values() and n != self.quiet_name)

    @functools.cached_property
    def both_name(self) -> str:
        """A first name that is in both workspaces."""
        eq = {first(n) for u, n in self.ws.users.items() if u != self.ws.chris}
        return sorted(eq & {first(n) for u, n in self.maip_ws.users.items() if u != self.maip_ws.chris})[0]

    @property
    def ea_name(self) -> str: return assistant()

    @functools.cached_property
    def ea(self): return self.user(self.ea_name)

    @functools.cached_property
    def ea_dm(self): return self.dm(self.ea_name)

    @functools.cached_property
    def quiet_channel(self):
        """A named EquiStamp channel Chris hasn't posted in during the 30 days before START."""
        since = iso(START - D.timedelta(days=30))
        posted = {m.channel for m in self.ws.messages if m.user == self.ws.chris and m.iso >= since}
        return next(c.id for c in sorted(self.ws.channels.values(), key=lambda c: c.name)
                    if c.kind != 'im' and c.name and c.id not in posted)

    @property
    def quiet_channel_name(self): return '#' + self.ws.channels[self.quiet_channel].name.lstrip('#')

    @functools.cached_property
    def busy(self):                                          # the channel with the most messages
        from collections import Counter
        n = Counter(m.channel for m in self.ws.messages if self.ws.channels[m.channel].kind != 'im')
        return n.most_common(1)[0][0]


IDS = _Ids()


class Sim:
    """Test helpers around a SimApp on a paused clock."""

    def __init__(self, app: SimApp):
        self.app = app
        self.db, self.actions, self.engine = app.db, app.actions, app.engine

    @property
    def now(self): return self.app.clock.now()

    def dm(self, user=None, account=EQ) -> str:
        return self.app.slack[account].call('conversations.open', users=user or IDS.quiet)['channel']['id']

    def say(self, channel, text, user=None, account=EQ, after_s=1) -> str:
        """A message from someone else, `after_s` seconds from now (clock not moved)."""
        user = user or IDS.quiet
        return self.app.slack[account].inject(channel, user, text, iso(self.now + D.timedelta(seconds=after_s)))

    def chris_says(self, channel, text, account=EQ, after_s=1) -> str:
        ws = self.app.slack[account].ws
        return self.app.slack[account].inject(channel, ws.chris, text, iso(self.now + D.timedelta(seconds=after_s)))

    def tick(self, seconds=0):
        if seconds:
            self.app.clock.advance(seconds)
        return self.engine.tick()

    def cards(self, conv_channel=None, account=EQ, state=None):
        q, a = 'SELECT id FROM cards WHERE 1=1', []
        if conv_channel:
            q += ' AND conv_id=?'; a.append(self.app.conn.slack[account].conv_id(conv_channel))
        if state:
            q += ' AND state=?'; a.append(state)
        return [load_card(self.db, r['id']) for r in self.db.all(q + ' ORDER BY opened_ts', a)]

    def card(self, cid): return load_card(self.db, cid)

    def pushes(self, kind=None):
        rows = self.db.all('SELECT * FROM pushes ORDER BY id')
        return [r for r in rows if kind is None or r['kind'] == kind]


@pytest.fixture
def sim():
    s = Sim(SimApp(START))
    s.tick()   # take in the backlog first, so tests start from a settled state
    return s
