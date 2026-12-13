"""The model cache, and the look-ahead that answers the next event's model calls before Chris clicks it."""
import threading
import time

from fastapi.testclient import TestClient

from app.api import create_app
from app.engine import SimApp
from app.llm_cache import CachedLLM
from app.stubs.llm_stub import StubLLM
from app.timeutil import local

from conftest import START


class Counting(StubLLM):
    def __init__(self, delay=0.0):
        super().__init__()
        self.n, self.delay, self.lock = 0, delay, threading.Lock()

    def call(self, *a, **k):
        with self.lock:
            self.n += 1
        time.sleep(self.delay)
        return super().call(*a, **k)


SCHEMA = {'type': 'object', 'properties': {}}


class Fake:
    """A model that answers anything, slowly, and counts its calls."""
    def __init__(self, delay=0.0, fail_first=False):
        self.n, self.delay, self.fail_first, self.lock = 0, delay, fail_first, threading.Lock()

    def call(self, system, user, schema, model='sonnet'):
        with self.lock:
            self.n += 1
            n = self.n
        time.sleep(self.delay)
        if self.fail_first and n == 1:
            raise RuntimeError('boom')
        return {'echo': user}


def test_cache_answers_a_repeat_call_and_shares_a_running_one(tmp_path):
    inner = Fake(delay=0.2)
    llm = CachedLLM(inner, tmp_path / 'cache.jsonl')
    outs = []
    ts = [threading.Thread(target=lambda: outs.append(llm.call('sys', 'same input', SCHEMA))) for _ in range(4)]
    for t in ts: t.start()
    for t in ts: t.join()
    assert inner.n == 1 and llm.hits == 3 and all(o == outs[0] for o in outs)
    llm.call('sys', 'other input', SCHEMA)
    assert inner.n == 2
    again = CachedLLM(Fake(), tmp_path / 'cache.jsonl')      # a restart reads the file back
    assert again.call('sys', 'same input', SCHEMA) == outs[0] and again.inner.n == 0


def test_cache_does_not_keep_a_failed_call():
    llm = CachedLLM(Fake(fail_first=True))
    try:
        llm.call('s', 'u', SCHEMA)
    except RuntimeError:
        pass
    assert llm.call('s', 'u', SCHEMA) == {'echo': 'u'} and llm.inner.n == 2


def test_next_event_after_a_lookahead_makes_no_model_calls():
    inner = Counting()
    app = SimApp(START, llm=CachedLLM(inner), jit=3)
    with TestClient(create_app(app, ticker=False)) as client:
        client.post('/api/sim/install', json={'day': local(START).date().isoformat()})
        sim = client.app.state.sim()
        ctl = client.app.state.ctl()
        with sim.engine.lock:
            ctl.lookahead(background=False)
        assert ctl.ahead['state'] == 'ready'
        calls, at = inner.n, ctl.ahead['at']
        r = client.post('/api/sim/next-event').json()
        assert inner.n == calls                                   # every call was answered ahead
        assert r['deltas'] and client.app.state.sim().clock.now().isoformat()[:19] == \
            sim.clock.now().isoformat()[:19]
        from app.timeutil import iso
        assert iso(client.app.state.sim().clock.now()) == at      # and it landed where the look-ahead said


def test_a_newer_state_cancels_a_running_lookahead():
    app = SimApp(START, llm=CachedLLM(Counting(delay=0.05)), jit=3)
    with TestClient(create_app(app, ticker=False)) as client:
        client.post('/api/sim/install', json={'day': local(START).date().isoformat()})
        sim, ctl = client.app.state.sim(), client.app.state.ctl()
        with sim.engine.lock:
            ctl.lookahead()
            first = ctl.gen
            ctl.lookahead()
        assert ctl.gen == first + 1
        for _ in range(400):
            if ctl.ahead['state'] != 'running':
                break
            time.sleep(0.05)
        assert ctl.ahead['state'] == 'ready'


def test_lookahead_frames_upcoming_batches_in_parallel():
    class Overlap(Counting):
        def __init__(self):
            super().__init__(delay=0.05)
            self.now = self.peak = 0

        def call(self, *a, **k):
            with self.lock:
                self.now += 1
                self.peak = max(self.peak, self.now)
            try:
                return super().call(*a, **k)
            finally:
                with self.lock:
                    self.now -= 1
    inner = Overlap()
    app = SimApp(START, llm=CachedLLM(inner), jit=3)
    with TestClient(create_app(app, ticker=False)) as client:
        client.post('/api/sim/install', json={'day': local(START).date().isoformat()})
        sim, ctl = client.app.state.sim(), client.app.state.ctl()
        inner.peak = 0
        with sim.engine.lock:
            ctl.lookahead(background=False)
        assert ctl.ahead['state'] == 'ready'
        assert inner.peak > 1
        calls = inner.n
        client.post('/api/sim/next-event')
        assert inner.n == calls
