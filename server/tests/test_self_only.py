"""SELF_ONLY=1: nothing reaches anyone but the connected accounts' owner, whatever a card's action says."""
import json

import pytest
from cryptography.fernet import Fernet

from app.live.app import Config, LiveApp
from app.live.guard import SelfOnlyGoogle, SelfOnlySlack, Withheld
from app.stubs.llm_stub import StubLLM

pytestmark = pytest.mark.no_data
ME, ANN = 'U1', 'U2'
CHANNELS = {'DSELF': {'is_im': True, 'user': ME}, 'DANN': {'is_im': True, 'user': ANN},
            'CGEN': {'is_channel': True, 'name': 'general'}, 'GMPIM': {'is_mpim': True}}


class Slack:
    def __init__(self, token='t'):
        self.sent = []

    def call(self, method, **p):
        if method == 'auth.test':
            return {'ok': True, 'team_id': 'T1', 'team': 'EquiStamp', 'user_id': ME, 'url': 'https://eq.slack.com/'}
        if method in ('users.list', 'conversations.list'):
            return {'ok': True, 'members': [], 'channels': []}
        if method == 'conversations.info':
            c = CHANNELS.get(p['channel'])
            return {'ok': True, 'channel': {'id': p['channel'], **c}} if c else {'ok': False, 'error': 'channel_not_found'}
        if method == 'conversations.open':
            users = p['users'].split(',')
            return {'ok': True, 'channel': {'id': 'DSELF' if users == [ME] else 'DANN' if users == [ANN] else 'GMPIM'}}
        self.sent.append((method, p))
        return {'ok': True, 'ts': '1.0', 'channel': p.get('channel')}


class Google:
    def __init__(self, *a):
        self.sent = []

    def gmail_profile(self):
        return {'emailAddress': 'Me@Example.com'}

    def gmail_send(self, to, subject, body, thread_id=None, in_reply_to=None, html=None):
        self.sent.append(('gmail_send', to))
        return {'id': 'm1'}

    def calendar_insert(self, event):
        self.sent.append(('calendar_insert', event.get('summary')))
        return {'id': 'e1'}

    def calendar_patch(self, *a):
        self.sent.append(('calendar_patch', a))
        return {}


# ---- the wrappers ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('channel', ['DANN', 'CGEN', 'GMPIM', 'CUNKNOWN', ''])
def test_slack_post_to_anyone_else_is_withheld(channel):
    s = SelfOnlySlack(Slack())
    with pytest.raises(Withheld):
        s.call('chat.postMessage', channel=channel, text='hi')
    assert s.inner.sent == []


@pytest.mark.parametrize('users', [ANN, f'{ME},{ANN}', f'{ANN},{ME}', '', 'U9'])
def test_slack_open_with_anyone_else_is_withheld(users):
    s = SelfOnlySlack(Slack())
    with pytest.raises(Withheld):
        s.call('conversations.open', users=users)


@pytest.mark.parametrize('method', ['chat.update', 'chat.delete', 'chat.scheduleMessage', 'chat.meMessage',
                                    'reactions.add', 'files.upload', 'conversations.invite', 'conversations.join',
                                    'chat.postEphemeral', 'made.up'])
def test_slack_unknown_or_write_methods_are_withheld(method):
    s = SelfOnlySlack(Slack())
    with pytest.raises(Withheld):
        s.call(method, channel='DSELF', text='hi')
    assert s.inner.sent == []


def test_slack_own_dm_goes_through():
    s = SelfOnlySlack(Slack())
    ch = s.call('conversations.open', users=ME)['channel']['id']
    assert s.call('chat.postMessage', channel=ch, text='a')['ok']
    s2 = SelfOnlySlack(Slack())                       # a self-DM it only learns from conversations.info
    assert s2.call('chat.postMessage', channel='DSELF', text='b')['ok']
    assert [p['channel'] for _, p in s.inner.sent + s2.inner.sent] == ['DSELF', 'DSELF']


def test_slack_without_identity_sends_nothing():
    class NoAuth(Slack):
        def call(self, method, **p):
            return {'ok': False, 'error': 'invalid_auth'} if method == 'auth.test' else super().call(method, **p)
    s = SelfOnlySlack(NoAuth())
    for args in [('conversations.open', {'users': ME}), ('chat.postMessage', {'channel': 'DSELF'})]:
        with pytest.raises(Withheld):
            s.call(args[0], **args[1])


@pytest.mark.parametrize('to', ['ann@example.com', 'me@example.com, ann@example.com', 'Me <me@example.com>, b@x.io',
                                'me@example.com.evil.io', 'notme@example.com', '', 'Me <ann@example.com>'])
def test_gmail_to_anyone_else_is_withheld(to):
    g = SelfOnlyGoogle(Google())
    with pytest.raises(Withheld):
        g.gmail_send(to, 's', 'b')
    assert g.inner.sent == []


def test_gmail_to_self_goes_through():
    g = SelfOnlyGoogle(Google())
    g.gmail_send('me@example.com', 's', 'b')
    g.gmail_send('Me Myself <ME@example.COM>', 's', 'b', html='<p>b</p>')
    assert len(g.inner.sent) == 2


def test_calendar_with_attendees_and_unknown_google_methods_are_withheld():
    g = SelfOnlyGoogle(Google())
    with pytest.raises(Withheld):
        g.calendar_insert({'summary': 'x', 'attendees': [{'email': 'ann@example.com'}]})
    with pytest.raises(Withheld):
        g.calendar_patch('e1', {'attendees': []})
    g.calendar_insert({'summary': 'block'})
    assert g.inner.sent == [('calendar_insert', 'block')]


# ---- end to end through the live app's executor ---------------------------------------------------------------------
def make(tmp_path, monkeypatch, on=True):
    monkeypatch.setenv('TOKEN_KEY', Fernet.generate_key().decode())
    a = LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(), config=Config({'SELF_ONLY': '1' if on else ''}),
                slack_factory=Slack, google_factory=Google, background=False, jit=None)
    a._attach('google', {'refresh_token': 'r'})
    a._attach('slack:T1', {'token': 't'})
    return a


def execute(a, kind, target):
    a.db.x("INSERT INTO outbox(decision_id, card_id, kind, target, text, execute_after) VALUES('d','c',?,?,?,'')",
           (kind, json.dumps(target), 'hello — Sent by Verdict AI Assistant'))
    row = a.db.one('SELECT * FROM outbox ORDER BY id DESC LIMIT 1')
    a.actions._execute(row)
    return a.db.one('SELECT status, error FROM outbox WHERE id=?', (row['id'],))


def raw(a):
    return a.conn.slack['slack:T1'].client.inner.sent, a.conn.google.inner.sent


def test_live_app_withholds_every_send_to_others(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    for kind, t in [('send', {'type': 'slack', 'account': 'slack:T1', 'channel': 'DANN'}),
                    ('send', {'type': 'slack', 'account': 'slack:T1', 'channel': 'CGEN', 'thread_ts': '1.0'}),
                    ('send', {'type': 'slack', 'account': 'slack:T1', 'user': ANN}),
                    ('send', {'type': 'slack', 'account': 'slack:T1', 'users': [ME, ANN]}),
                    ('send', {'type': 'email', 'to': 'ann@example.com', 'subject': 's'})]:
        r = execute(a, kind, t)
        assert r['status'] == 'withheld' and r['error'].startswith('withheld (SELF_ONLY)'), (t, r)
    assert raw(a) == ([], [])


def test_live_app_still_sends_to_self(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    assert execute(a, 'send', {'type': 'slack', 'account': 'slack:T1', 'user': ME})['status'] == 'sent'
    assert execute(a, 'send', {'type': 'email', 'to': 'me@example.com'})['status'] == 'sent'
    assert execute(a, 'calendar', {'title': 'Block', 'start': '2026-12-14T10:00:00-06:00',
                                   'end': '2026-12-14T10:30:00-06:00'})['status'] == 'sent'
    slack, google = raw(a)
    assert [m for m, _ in slack] == ['chat.postMessage'] and [m for m, _ in google] == ['gmail_send', 'calendar_insert']


def test_withheld_decision_finishes_like_a_sent_one(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    a.db.x("INSERT INTO decisions(id, card_id, choice, status, created_ts, execute_after) VALUES('d','c','left','pending','','')")
    execute(a, 'send', {'type': 'email', 'to': 'ann@example.com'})
    rows = a.db.all('SELECT * FROM outbox')
    assert all(r['status'] != 'failed' for r in rows)


def test_off_by_default(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch, on=False)
    assert not isinstance(a.conn.google, SelfOnlyGoogle)
    assert execute(a, 'send', {'type': 'email', 'to': 'ann@example.com'})['status'] == 'sent'


@pytest.mark.parametrize('v,on', [('1', True), ('true', True), ('ON', True), ('', False), ('0', False), ('no', False)])
def test_flag_values(v, on):
    assert Config({'SELF_ONLY': v}).self_only is on
