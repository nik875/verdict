"""A Slack-only install (GOOGLE=off, or Google not connected): nothing offers or needs a calendar."""
import datetime as D
import json

import pytest
from cryptography.fernet import Fernet

from app.live.app import Config, LiveApp
from app.pipeline import frame_input, load_card
from app.recipients import NO_SCHEDULING, resolve
from app.stubs.llm_stub import StubLLM
from app.timeutil import iso
from app.ui import ui_card

pytestmark = pytest.mark.no_data
NOW = D.datetime.now(D.timezone.utc).replace(microsecond=0)


class Slack:
    def __init__(self, token):
        self.sent = []

    def call(self, method, **p):
        if method == 'auth.test':
            return {'ok': True, 'team_id': 'T1', 'team': 'Eq', 'url': 'https://eq.slack.com/', 'user_id': 'U1'}
        if method == 'users.list':
            return {'ok': True, 'members': [{'id': 'U1', 'name': 'chris'}, {'id': 'U2', 'name': 'ann', 'real_name': 'Ann Lee'}]}
        if method == 'conversations.list':
            return {'ok': True, 'channels': [{'id': 'D1', 'is_im': True, 'user': 'U2'}]}
        self.sent.append((method, p))
        return {'ok': True, 'ts': '9.0'}


CAL = {'short': 'Set aside time', 'label': 'Block an hour to review it.',
       'actions': [{'verb': 'calendar', 'to': 'Chris', 'text': 'Review the copy'}]}
REPLY = {'short': 'Not yet', 'label': 'Tell Ann not yet.', 'actions': [{'verb': 'slack', 'to': 'Ann Lee', 'text': 'Not yet.'}]}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('TOKEN_KEY', Fernet.generate_key().decode())
    a = LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(), config=Config({'GOOGLE': 'off'}),
                slack_factory=Slack, background=False, jit=None)
    a.connect_slack('T1', 'xoxp-1', 'U1')
    a.db.x("INSERT INTO messages(id, source, account, conv_id, conv_title, conv_type, sender, sender_id, ts, text, ref, "
           "handled) VALUES('m1','slack','slack:T1','slack:T1:D1','Ann Lee','dm','Ann Lee','U2',?,?,?,1)",
           (iso(NOW - D.timedelta(minutes=5)), 'Is the onboarding copy final?', json.dumps({'channel': 'D1', 'ts': '1.0'})))
    content = {'title': 'Onboarding copy', 'summary': 'Ann asks if the copy is final.', 'asker': 'Ann Lee',
               'source': {'platform': 'Slack', 'chat': 'Ann Lee', 'conv_type': 'dm', 'open_url': None},
               'options': [REPLY, CAL]}
    a.db.x("INSERT INTO cards(id, conv_id, state, content, opened_ts, updated_ts) VALUES('c1','slack:T1:D1','open',?,?,?)",
           (json.dumps(content), iso(NOW), iso(NOW)))
    return a


def test_scheduling_is_off_without_google(app):
    assert app.conn.scheduling is False


def test_calendar_actions_are_blocked_and_the_writer_is_told(app):
    ctx = {'source': 'slack', 'account': 'slack:T1', 'conv_title': 'Ann Lee', 'conv_type': 'dm', 'asker': 'Ann Lee',
           'ref': {'channel': 'D1'}}
    assert resolve(app.db, app.conn, ctx, CAL['actions'][0])['blocked'] == NO_SCHEDULING
    msgs = app.db.all('SELECT * FROM messages')
    assert 'SCHEDULING IS OFF' in frame_input(app.db, msgs, scheduling=False)
    assert 'SCHEDULING IS OFF' not in frame_input(app.db, msgs)
    card = {'options': [REPLY, CAL, {'short': 'Offer', 'label': 'x',
                                      'actions': [{'verb': 'slack', 'to': 'Ann Lee', 'text': 'Does [time] work?'}]}]}
    blocked = '\n'.join(app.engine.pipeline._blocked(card, ctx))
    assert 'Set aside time' in blocked and NO_SCHEDULING in blocked and '[time]' in blocked
    assert 'Not yet' not in blocked


def test_a_card_with_a_calendar_option_offers_none(app):
    card = load_card(app.db, 'c1')
    assert ui_card(card)['options'] and ui_card(card, scheduling=False)['options'] is None


def test_deck_says_scheduling_is_off_and_hides_the_option(app):
    from fastapi.testclient import TestClient
    from app.api import create_app
    with TestClient(create_app(app, ticker=False), base_url='https://testserver') as c:
        r = c.get('/api/deck').json()
    assert r['scheduling'] is False and [k['options'] for k in r['cards']] == [None]


def test_later_brings_the_card_back_with_no_calendar_event(app):
    start = NOW + D.timedelta(hours=1)
    r = app.actions.later('c1', iso(start), 10)
    assert r['calendar'] is False
    assert app.db.one("SELECT COUNT(*) n FROM outbox")['n'] == 0
    assert app.db.one("SELECT status FROM decisions WHERE id=?", (r['decision_id'],))['status'] == 'done'
    assert load_card(app.db, 'c1')['state'] == 'later'
    app.engine.resurface(start + D.timedelta(minutes=1))
    assert load_card(app.db, 'c1')['state'] == 'open'


def test_voice_and_ask_are_told(app):
    card = load_card(app.db, 'c1')
    assert 'SCHEDULING IS OFF' in app.actions.voice_input(card, 'block an hour friday', None)
    assert 'SCHEDULING IS OFF' in app.actions.ask_input(card, 'when am I free?')
