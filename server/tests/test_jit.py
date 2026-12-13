"""Just-in-time framing: the model runs only while the deck has room, one batch per tick."""
import pytest

from app.engine import SimApp
from app.stubs.llm_stub import StubLLM

from conftest import IDS, START, Sim

BUF = 2
MODEL = {'new', 'new_from_decided', 'no_ask', 'join_open', 'withdraw', 'absorb_later', 'absorb_dismissed',
         'absorb_decided'}


class Counting(StubLLM):
    def __init__(self):
        super().__init__()
        self.n = 0

    def call(self, *a, **k):
        self.n += 1
        return super().call(*a, **k)


def n_open(s):
    return s.db.one("SELECT COUNT(*) n FROM cards WHERE state='open'")['n']


def settle(s, max_ticks=500):
    """Tick on a still clock until a tick does nothing; return every log entry."""
    out = []
    for _ in range(max_ticks):
        log = s.tick()['pipeline']
        assert sum(e.get('action') in MODEL for e in log) <= 1     # one model batch per tick
        if not log:
            return out
        out += log
    raise AssertionError('did not settle')


@pytest.fixture
def jsim():
    s = Sim(SimApp(START, llm=Counting(), jit=BUF))
    settle(s)
    for i in range(BUF):                         # make sure the deck is full, whatever the backlog held
        if n_open(s) < BUF:
            user = IDS.user([IDS.other_name, IDS.both_name][i])
            s.say(s.dm(user), f'Can you approve budget {i}?', user=user)
            s.tick(120)
            settle(s)
    return s


def test_backlog_is_framed_only_up_to_the_buffer():
    eager = Sim(SimApp(START, llm=Counting()))
    eager.tick()
    jit = Sim(SimApp(START, llm=Counting(), jit=BUF))
    settle(jit)
    assert n_open(jit) == min(BUF, n_open(eager))
    assert jit.app.llm.n <= eager.app.llm.n
    if n_open(eager) > BUF:
        assert jit.app.llm.n < eager.app.llm.n
        assert jit.db.one('SELECT COUNT(*) n FROM messages WHERE handled=0')['n'] > 0   # the rest waits


def test_new_ask_waits_while_the_deck_is_full_then_frames_when_there_is_room(jsim):
    assert n_open(jsim) >= BUF
    ch = jsim.dm()
    jsim.say(ch, 'Can you sign the vendor contract?')
    jsim.tick(120)
    calls = jsim.app.llm.n
    settle(jsim)
    assert jsim.app.llm.n == calls and not jsim.cards(ch)            # no model call, no card
    for c in jsim.cards(state='open'):
        jsim.actions.dismiss(c['id'])
    settle(jsim)
    assert 0 < n_open(jsim) <= BUF
    assert jsim.app.llm.n > calls


def test_waiting_ask_that_chris_answers_is_dropped_unframed(jsim):
    ch = jsim.dm()
    jsim.say(ch, 'Can you approve the offsite venue?')
    jsim.tick(120)
    settle(jsim)
    jsim.chris_says(ch, 'yes go ahead')
    calls = jsim.app.llm.n
    log = jsim.tick(5)['pipeline'] + settle(jsim)
    assert any(e.get('action') == 'answered_unframed' for e in log)
    assert jsim.app.llm.n == calls
    for c in jsim.cards(state='open'):
        jsim.actions.dismiss(c['id'])
    log += settle(jsim)
    assert not jsim.cards(ch)
    assert jsim.db.one('SELECT COUNT(*) n FROM messages WHERE conv_id=? AND handled=0',
                       (jsim.app.conn.slack['slack:equistamp'].conv_id(ch),))['n'] == 0
