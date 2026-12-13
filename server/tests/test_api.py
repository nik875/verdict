"""The HTTP API over a paused simulation: the phone's whole flow, end to end."""
import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.actions import SLACK_TAG
from app.api import create_app
from app.engine import SimApp

from conftest import EQ, IDS, START, Sim, first


@pytest.fixture
def env():
    app = SimApp(START)
    sim = Sim(app)
    with TestClient(create_app(app, ticker=False, signing_secret='shh')) as client:
        yield sim, client


def _ask(sim, client, text='Can you approve the Q1 budget?'):
    ch = sim.dm()
    sim.say(ch, text)
    client.post('/api/sim', json={'advance': 120})
    deck = client.get('/api/deck').json()['cards']
    return ch, next(c for c in deck if c['source']['from'] == IDS.quiet_name)


def test_static_pwa_served(env):
    sim, client = env
    r = client.get('/')
    assert r.status_code == 200 and 'Decision Deck' in r.text
    assert client.get('/app.js').status_code == 200


def test_deck_ui_shape(env):
    sim, client = env
    ch, c = _ask(sim, client)
    assert c['source'] == {'ch': 'slack', 'label': 'Slack DM', 'from': IDS.quiet_name, 'time': c['source']['time'],
                           'open_url': c['source']['open_url'], 'app_url': None}
    left = c['options']['left']
    assert left['short'] and left['title'] and left['actions'][0] == {'ch': 'slack', 'who': IDS.quiet_name,
                                                                     'what': 'Yes, go ahead.'}
    assert c['later']['arrived']['day'] == '2026-12-10' and c['later']['ack'] == {'ch': 'slack', 'who': IDS.quiet_name}


def test_decide_undo_redecide_send(env):
    sim, client = env
    ch, c = _ask(sim, client)
    r = client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'left'}).json()
    assert c['id'] not in [x['id'] for x in client.get('/api/deck').json()['cards']]
    assert client.post(f"/api/decisions/{r['decision_id']}/undo").json()['ok']
    assert c['id'] in [x['id'] for x in client.get('/api/deck').json()['cards']]
    r = client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'right'}).json()
    assert [a['who'] for a in r['actions']] == [IDS.ea_name, IDS.quiet_name]
    client.post('/api/sim', json={'advance': 6})
    assert len(sim.app.slack[EQ].posted) == 2
    assert client.post(f"/api/decisions/{r['decision_id']}/undo").status_code == 409


def test_fill_placeholder_over_http(env):
    sim, client = env
    ch, c = _ask(sim, client, 'When can you meet next week?')
    assert c['options']['left']['placeholders'] == ['[time]']
    r = client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'left'})
    assert r.status_code == 422 and r.json()['detail']['unfilled'] == ['[time]']
    r = client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'left', 'fills': {'[time]': 'Tue 2pm'}})
    assert r.status_code == 200



def test_message_editor_edit_is_what_sends(env):
    sim, client = env
    ch, c = _ask(sim, client, 'When can you meet next week?')
    # editing the draft can remove the blank, and the edit is what goes out
    r = client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'left', 'edits': {'0': 'Thursday at 3 works'}})
    assert r.status_code == 200 and r.json()['actions'][0]['what'] == 'Thursday at 3 works'
    client.post('/api/sim', json={'advance': 6})
    assert sim.app.slack[EQ].posted[-1].text == f'Thursday at 3 works\n{SLACK_TAG}'
    ch, c = _ask(sim, client, 'When can you meet the week after?')
    assert client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'left', 'edits': {'5': 'x'}}).status_code == 422

def test_revise_and_send_proposal(env):
    sim, client = env
    ch, c = _ask(sim, client)
    p = client.post(f"/api/cards/{c['id']}/revise", json={'transcript': f'tell {IDS.ea_name} to call {first(IDS.quiet_name)} today'}).json()
    assert p['actions'] == [{'ch': 'slack', 'who': IDS.ea_name, 'what': f'To call {first(IDS.quiet_name)} today'}]
    p2 = client.post(f"/api/cards/{c['id']}/revise", json={'transcript': 'actually just say thanks', 'base': p['id']}).json()
    assert p2['actions'][0]['who'] == IDS.quiet_name
    client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'proposal', 'proposal_id': p2['id']})
    client.post('/api/sim', json={'advance': 6})
    (m,) = sim.app.slack[EQ].posted
    assert m.text == f'Actually just say thanks\n{SLACK_TAG}'


def test_dismiss(env):
    sim, client = env
    ch, c = _ask(sim, client)
    assert client.post(f"/api/cards/{c['id']}/dismiss").json()['ok']
    assert client.post(f"/api/cards/{c['id']}/dismiss").status_code == 409
    assert client.post('/api/cards/nope/dismiss').status_code == 404


def test_later_by_day_and_minute(env):
    sim, client = env
    ch, c = _ask(sim, client)
    r = client.post(f"/api/cards/{c['id']}/later", json={'day': '2026-12-11', 'm': 14 * 60 + 30, 'minutes': 10})
    assert r.status_code == 200 and r.json()['start'] == '2026-12-11T20:30:00.000Z'
    client.post('/api/sim', json={'advance': 2})
    cal = client.get('/api/calendar', params={'start': '2026-12-11', 'days': 1}).json()
    assert {'s': 870, 'e': 880, 't': f"◆ Decide: {c['title']}"} in cal['2026-12-11']


def test_calendar_shape(env):
    sim, client = env
    cal = client.get('/api/calendar', params={'start': '2026-12-10', 'days': 3}).json()
    assert list(cal) == ['2026-12-10', '2026-12-11', '2026-12-12']
    assert all(0 <= b['s'] < b['e'] <= 1440 for d in cal.values() for b in d)


def test_failed_send_shows_on_card(env):
    sim, client = env
    ch, c = _ask(sim, client)
    s = sim.app.slack[EQ]
    real = s._chat_postMessage
    s._chat_postMessage = lambda **p: {'ok': False, 'error': 'not_in_channel'}
    client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'left'})
    client.post('/api/sim', json={'advance': 6})
    again = client.get(f"/api/cards/{c['id']}").json()
    assert again['state'] == 'open' and 'not_in_channel' in again['error'] and again['failed_decision']
    s._chat_postMessage = real
    client.post(f"/api/decisions/{again['failed_decision']}/retry")
    client.post('/api/sim', json={'advance': 2})
    assert client.get(f"/api/cards/{c['id']}").json()['state'] == 'decided'


def test_resend_after_partial_failure_skips_what_went_out(env):
    sim, client = env
    ch, c = _ask(sim, client)
    s = sim.app.slack[EQ]
    real, calls = s._chat_postMessage, []

    def second_fails(**p):
        calls.append(p)
        return {'ok': False, 'error': 'not_in_channel'} if len(calls) == 2 else real(**p)
    s._chat_postMessage = second_fails
    r = client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'right'}).json()
    assert len(r['actions']) == 2
    client.post('/api/sim', json={'advance': 6})
    again = client.get(f"/api/cards/{c['id']}").json()
    assert again['state'] == 'open' and again['failed_decision'] == r['decision_id']
    s._chat_postMessage = real
    # swiping the same option again sends only the message that failed
    r2 = client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'right', 'version': again['version']}).json()
    assert len(r2['actions']) == 1
    assert client.post(f"/api/decisions/{r['decision_id']}/retry").status_code == 409
    client.post('/api/sim', json={'advance': 6})
    done = client.get(f"/api/cards/{c['id']}").json()
    assert done['state'] == 'decided' and not done['error']


def test_decide_on_stale_version_is_refused(env):
    sim, client = env
    ch, c = _ask(sim, client)
    r = client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'left', 'version': c['version'] - 1})
    assert r.status_code == 409 and r.json()['detail'] == {'stale': c['version']}
    assert client.get(f"/api/cards/{c['id']}").json()['state'] == 'open'
    r = client.post(f"/api/cards/{c['id']}/decide", json={'choice': 'left', 'version': c['version']})
    assert r.status_code == 200


def test_push_subscribe_validation(env):
    sim, client = env
    assert client.post('/api/push/subscribe', json={'endpoint': 'http://x'}).status_code == 400
    assert client.post('/api/push/subscribe', json={'endpoint': 'https://push.example/1', 'keys': {}}).json()['ok']


def _signed(body: bytes, secret='shh', ts=None):
    ts = str(int(ts or time.time()))
    sig = 'v0=' + hmac.new(secret.encode(), f'v0:{ts}:'.encode() + body, hashlib.sha256).hexdigest()
    return {'X-Slack-Request-Timestamp': ts, 'X-Slack-Signature': sig, 'Content-Type': 'application/json'}


def test_slack_events_signature_and_ingest(env):
    sim, client = env
    body = json.dumps({'type': 'url_verification', 'challenge': 'abc'}).encode()
    assert client.post('/slack/events', content=body, headers=_signed(body)).json() == {'challenge': 'abc'}
    assert client.post('/slack/events', content=body, headers=_signed(body, secret='wrong')).status_code == 401
    assert client.post('/slack/events', content=body, headers=_signed(body, ts=time.time() - 1000)).status_code == 401
    ch = sim.dm()
    ev = {'type': 'event_callback', 'team_id': 'TEQUISTMP',
          'event': {'type': 'message', 'channel': ch, 'user': IDS.quiet, 'text': 'Can you sign this?',
                    'ts': f'{sim.now.timestamp() + 1:.6f}'}}
    body = json.dumps(ev).encode()
    assert client.post('/slack/events', content=body, headers=_signed(body)).json()['ok']
    assert sim.db.one('SELECT text FROM messages WHERE conv_id LIKE ?', (f'%{ch}',))['text'] == 'Can you sign this?'


def test_sim_controls(env):
    sim, client = env
    st = client.get('/api/sim').json()
    assert st['sim'] and st['paused'] and st['now'] == '2026-12-10T14:00:00.000Z'
    st = client.post('/api/sim', json={'advance': 3600}).json()
    assert st['now'] == '2026-12-10T15:00:00.000Z'


def test_transcribe_sends_clip_with_card_hint(env, monkeypatch):
    from app import transcribe as T
    sim, client = env
    ch, c = _ask(sim, client)
    seen = {}

    def fake(audio, mime, hint):
        seen.update(audio=audio, mime=mime, hint=hint)
        return 'yes, approve it'
    monkeypatch.setattr(T, 'transcribe', fake)
    clip = b'\x1aE\xdf\xa3' + b'\0' * 400
    r = client.post(f"/api/cards/{c['id']}/transcribe", content=clip, headers={'content-type': 'audio/webm;codecs=opus'})
    assert r.status_code == 200 and r.json() == {'text': 'yes, approve it'}
    assert seen['audio'] == clip and seen['mime'].startswith('audio/webm') and IDS.quiet_name in seen['hint']
    assert client.post(f"/api/cards/{c['id']}/transcribe", content=b'x', headers={'content-type': 'audio/webm'}).status_code == 400
    assert client.post('/api/cards/nope/transcribe', content=clip, headers={'content-type': 'audio/webm'}).status_code == 404


def test_transcribe_reports_provider_failure(env, monkeypatch):
    from app import transcribe as T
    sim, client = env
    ch, c = _ask(sim, client)

    def broken(*a):
        raise RuntimeError('transcription failed (401): bad key')
    monkeypatch.setattr(T, 'transcribe', broken)
    r = client.post(f"/api/cards/{c['id']}/transcribe", content=b'\0' * 400, headers={'content-type': 'audio/webm'})
    assert r.status_code == 502 and 'bad key' in r.json()['detail']


def test_ask_chat_is_kept_acts_like_the_mic_and_feeds_the_mic(env):
    sim, client = env
    ch, c = _ask(sim, client)
    cid = c['id']
    assert client.get(f'/api/cards/{cid}/chat').json() == {'turns': []}
    r = client.post(f'/api/cards/{cid}/ask', json={'question': 'Who is this?'}).json()
    assert r['act'] is False and r['answer']
    # an instruction isn't answered: the phone drafts it through /revise, as from the mic, and it isn't logged twice
    assert client.post(f'/api/cards/{cid}/ask', json={'question': 'tell them yes'}).json() == {'act': True}
    assert [t['kind'] for t in client.get(f'/api/cards/{cid}/chat').json()['turns']] == ['ask']
    client.post(f'/api/cards/{cid}/revise', json={'transcript': 'tell them yes'})
    ask, do = client.get(f'/api/cards/{cid}/chat').json()['turns']
    assert ask == {'kind': 'ask', 'q': 'Who is this?', 'a': r['answer']}
    assert do['kind'] == 'do' and do['q'] == 'tell them yes' and do['a']
    # the chat so far is in what the mic (and the next question) sees
    client.post(f'/api/cards/{cid}/revise', json={'transcript': 'actually say no'})
    voice = [x for x in sim.app.llm.calls if x['kind'] == 'voice'][-1]['user']
    assert 'CHAT SO FAR:' in voice and 'Chris: Who is this?' in voice and 'Chris (instruction): tell them yes' in voice
    assert voice.index('CHAT SO FAR:') < voice.index('TRANSCRIPT:') and 'actually say no' not in voice.split('TRANSCRIPT:')[0]
    client.post(f'/api/cards/{cid}/ask', json={'question': 'What did I say?'})
    ask = [x for x in sim.app.llm.calls if x['kind'] == 'ask'][-1]['user']
    assert 'Chris (instruction): actually say no' in ask
