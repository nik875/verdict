"""The simulation panel's controls: step to the next deck change or day, step back exactly, reinstall on a day."""
import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.engine import SimApp
from app.simctl import install_time
from app.timeutil import local, parse

from conftest import EQ, START, Sim


@pytest.fixture
def env():
    app = SimApp(START)
    with TestClient(create_app(app, ticker=False)) as client:
        client.post('/api/sim/install', json={'day': local(START).date().isoformat()})
        yield client


def live(client) -> Sim:
    return Sim(client.app.state.sim())


def state(client):
    return client.get('/api/sim/state').json()


def deck_ids(client):
    return sorted(c['id'] for c in client.get('/api/deck').json()['cards'])


def test_install_is_the_evening_of_the_day(env):
    st = state(env)
    assert st['installed_day'] == local(START).date().isoformat()
    assert local(install_time(st['installed_day'])).hour == 18
    assert st['now'].startswith(st['installed_at'][:16]) and st['steps'] == 0 and not st['can_back']


def test_install_outside_the_data_is_refused(env):
    assert env.post('/api/sim/install', json={'day': '2020-01-01'}).status_code == 400


def test_next_event_stops_at_a_deck_change(env):
    before = deck_ids(env)
    r = env.post('/api/sim/next-event').json()
    assert not r['done'] and r['deltas']
    after = deck_ids(env)
    for d in r['deltas']:
        assert (d['id'] in after) == (d['kind'] == 'add')
    assert after != before and state(env)['steps'] == 1


def test_back_event_restores_deck_clock_and_log(env):
    st0, deck0 = state(env), deck_ids(env)
    env.post('/api/sim/next-event'); env.post('/api/sim/next-event')
    env.post('/api/sim/back-event'); r = env.post('/api/sim/back-event').json()
    st = state(env)
    assert not r['done'] and st['now'] == st0['now'] and deck_ids(env) == deck0 and st['log'] == []
    assert env.post('/api/sim/back-event').json()['done']


def test_next_day_steps_each_change_and_back_day_undoes_it(env):
    st0, deck0 = state(env), deck_ids(env)
    r = env.post('/api/sim/next-day').json()
    st = state(env)
    assert st['steps'] == len({d['at'] for d in r['deltas']})    # one step per tick that changed the deck
    assert st['now'] >= r['until']
    env.post('/api/sim/back-day')
    assert state(env)['now'] == st0['now'] and deck_ids(env) == deck0


def _ask(client, text='Can you approve the Q1 budget?'):
    sim = live(client)
    sim.say(sim.dm(), text, after_s=30)
    r = client.post('/api/sim/next-event').json()
    return sim, next(d for d in r['deltas'] if d['kind'] == 'add')


def test_injected_message_becomes_a_card_on_next_event(env):
    """The stepper finds messages that aren't in the export (a test injection here) and waits for the batch to close."""
    sim, d = _ask(env)
    assert d['id'] in deck_ids(env)
    assert (sim.now - parse(sim.app.slack[EQ].injected[-1].iso)).total_seconds() >= 60   # the batch had closed


def test_back_undoes_a_send_in_the_stubs(env):
    """A decision sent while stepping is rolled back with the step: the card is open again and the stub forgets it."""
    sim, d = _ask(env)
    card = next(c for c in env.get('/api/deck').json()['cards'] if c['id'] == d['id'])
    assert env.post(f"/api/cards/{d['id']}/decide", json={'choice': 'left', 'version': card.get('version')}).status_code == 200
    r = env.post('/api/sim/next-event').json()           # the undo window passes on the way: the send goes out
    stub = live(env).app.slack[EQ]
    assert stub.posted and any(o['status'] == 'sent' for o in state(env)['outbox'])
    if not r['deltas']:
        pytest.skip('no later deck change in the data to step to')
    env.post('/api/sim/back-event')                      # back to before that step (the send went out inside it)
    assert not live(env).app.slack[EQ].posted
    assert not any(o['status'] == 'sent' for o in state(env)['outbox'])
