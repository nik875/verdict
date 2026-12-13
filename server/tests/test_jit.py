"""Deck cap: every batch is framed as soon as it closes (in parallel, newest first); the deck shows the newest cards,
the backlog filling it only to one short of the cap."""
import threading

import pytest

from app.engine import SimApp
from app.stubs.llm_stub import StubLLM

from conftest import IDS, START, Sim

BUF = 3


class Counting(StubLLM):
    def __init__(self):
        super().__init__()
        self.n = 0
        self.lock = threading.Lock()

    def call(self, *a, **k):
        with self.lock:
            self.n += 1
        return super().call(*a, **k)


def n_open(s):
    return s.db.one("SELECT COUNT(*) n FROM cards WHERE state='open'")['n']


def n_live(s):
    return s.db.one("SELECT COUNT(*) n FROM cards WHERE state IN ('open','queued')")['n']


@pytest.fixture
def jsim():
    s = Sim(SimApp(START, llm=Counting(), jit=BUF))
    s.tick()
    return s


def test_backlog_is_framed_in_one_tick_and_shown_newest_first_one_short_of_the_cap():
    eager = Sim(SimApp(START, llm=Counting()))
    eager.tick()
    s = Sim(SimApp(START, llm=Counting(), jit=BUF))
    s.tick()
    assert s.app.llm.n > 0                                      # all of the backlog is framed in the first tick:
    assert s.db.one('SELECT COUNT(*) n FROM messages WHERE handled=0 AND ts<?', (s.db.get('install_ts'),))['n'] == 0
    assert abs(n_live(s) - n_open(eager)) <= 1                  # about the same cards (newest-first routes a little
                                                                #  differently from oldest-first)
    assert n_open(s) == min(BUF - 1, n_live(s))                 # the backlog leaves room for what comes next
    if n_live(s) > n_open(s):
        newest_hidden = s.db.one("SELECT MAX(updated_ts) t FROM cards WHERE state='queued'")['t']
        oldest_shown = s.db.one("SELECT MIN(updated_ts) t FROM cards WHERE state='open'")['t']
        assert oldest_shown >= newest_hidden


def test_a_new_ask_after_install_takes_the_last_slot(jsim):
    if n_live(jsim) < BUF - 1:
        pytest.skip('the backlog does not fill the deck')
    ch = jsim.dm()
    jsim.say(ch, 'Can you sign the vendor contract?')
    jsim.tick(120)
    assert n_open(jsim) == BUF
    assert [c['state'] for c in jsim.cards(ch)] == ['open']


def test_a_new_ask_on_a_full_deck_is_framed_at_once_and_shown_when_there_is_room(jsim):
    for i in range(BUF):                                        # fill the deck with fresh asks
        user = IDS.user([IDS.other_name, IDS.both_name, IDS.quiet_name][i])
        jsim.say(jsim.dm(user), f'Can you approve budget {i}?', user=user)
        jsim.tick(120)
    assert n_open(jsim) == BUF
    ch = jsim.dm()
    jsim.say(ch, 'Can you sign the vendor contract?')
    calls = jsim.app.llm.n
    jsim.tick(120)
    assert jsim.app.llm.n > calls                               # framed now, not when the deck has room
    assert [c['state'] for c in jsim.cards(ch)] == ['queued']
    calls = jsim.app.llm.n
    newest = jsim.db.one("SELECT id FROM cards WHERE state='open' ORDER BY updated_ts DESC")['id']
    jsim.actions.dismiss(newest)
    jsim.tick()
    assert jsim.app.llm.n == calls                              # promotion is free
    assert [c['state'] for c in jsim.cards(ch)] == ['open']
    assert any(p['kind'] == 'new' and p['card_id'] == jsim.cards(ch)[0]['id'] for p in jsim.pushes())


def test_chris_answering_decides_a_queued_card(jsim):
    for i in range(BUF):
        user = IDS.user([IDS.other_name, IDS.both_name, IDS.quiet_name][i])
        jsim.say(jsim.dm(user), f'Can you approve budget {i}?', user=user)
        jsim.tick(120)
    ch = jsim.dm()
    jsim.say(ch, 'Can you approve the offsite venue?')
    jsim.tick(120)
    assert [c['state'] for c in jsim.cards(ch)] == ['queued']
    jsim.chris_says(ch, 'yes go ahead')
    jsim.tick(5)
    assert [c['state'] for c in jsim.cards(ch)] == ['decided']
