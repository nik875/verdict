"""Each sign-in account has its own app and database (app/live/tenants.py): nothing one account connects, reads or
decides is visible to another, even when both connect the same Slack workspace. No dataset needed."""
import datetime as D
import hashlib
import hmac
import json
import os
import time

import bcrypt
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import api as api_mod
from app.api import create_app
from app.live import routes
from app.live.app import Config
from app.live.guard import SelfOnlySlack

pytestmark = pytest.mark.no_data
NOW = D.datetime.now(D.timezone.utc)
PW = {'chris': 'pw-chris-123', 'builder': 'pw-builder-123'}


def ts(dt):
    return f'{dt.timestamp():.6f}'


def fake_slack(me: str, dms: dict):
    """A Slack workspace T1 seen through `me`'s token; `dms` maps the DMs `me` is in to the other person."""
    class FakeSlack:
        def __init__(self, token):
            self.token = token

        def call(self, method, **p):
            if method == 'auth.test':
                return {'ok': True, 'team_id': 'T1', 'team': 'EquiStamp', 'user_id': me, 'url': 'https://eq.slack.com/'}
            if method == 'users.list':
                return {'ok': True, 'members': [{'id': u, 'name': u.lower()} for u in ('U1', 'U2', 'U3')]}
            if method == 'conversations.list':
                return {'ok': True, 'channels': [{'id': d, 'is_im': True, 'user': u} for d, u in dms.items()]
                        + [{'id': 'C1', 'name': 'general', 'is_member': True}]}
            if method == 'conversations.info':
                if p['channel'] in dms:
                    return {'ok': True, 'channel': {'id': p['channel'], 'is_im': True, 'user': dms[p['channel']]}}
                return {'ok': False, 'error': 'channel_not_found'}
            if method == 'conversations.history':
                return {'ok': True, 'messages': []}
            return {'ok': False, 'error': 'unknown_method'}
    return FakeSlack


@pytest.fixture
def server(tmp_path, monkeypatch):
    users = tmp_path / 'users.htpasswd'
    users.write_text(''.join(f"{u}:{bcrypt.hashpw(p.encode(), bcrypt.gensalt(4)).decode()}\n" for u, p in PW.items()))
    for k, v in {'AUTH_USERS_FILE': str(users), 'SESSION_SECRET': 's3cret', 'TOKEN_KEY': Fernet.generate_key().decode(),
                 'LLM': 'stub', 'PUSH': 'off', 'SELF_ONLY': 'builder', 'SLACK_CLIENT_ID': 'sid',
                 'SLACK_CLIENT_SECRET': 'ssec', 'PUBLIC_URL': 'https://verdict.test'}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(api_mod, 'DATA_DIR', tmp_path / 'data')
    app = create_app(ticker=False, auth=True, signing_secret='shh')
    clients = {}
    with TestClient(app, base_url='https://testserver', follow_redirects=False) as first:
        for u in PW:
            c = first if not clients else TestClient(app, base_url='https://testserver', follow_redirects=False)
            assert c.post('/login', data={'username': u, 'password': PW[u], 'next': '/'}).status_code == 303
            clients[u] = c
        yield app, clients, users


def connect(app, user, factory):
    a = app.state.tenants().get(user)
    a.slack_factory = factory
    a.background = False
    a.connect_slack('T1', f'xoxp-{user}')
    return a


def event(c, channel, user, text):
    body = json.dumps({'type': 'event_callback', 'team_id': 'T1', 'event': {
        'type': 'message', 'channel': channel, 'user': user, 'text': text, 'ts': ts(NOW)}}).encode()
    t = str(int(time.time()))
    sig = 'v0=' + hmac.new(b'shh', f'v0:{t}:'.encode() + body, hashlib.sha256).hexdigest()
    return c.post('/slack/events', content=body, headers={'X-Slack-Request-Timestamp': t, 'X-Slack-Signature': sig})


def test_each_account_has_its_own_app_and_database(server, tmp_path):
    app, c, _ = server
    chris, builder = (app.state.tenants().get(u) for u in ('chris', 'builder'))
    assert chris is not builder and chris.db is not builder.db
    for u in PW:
        d = tmp_path / 'data' / 'users' / u
        assert (d / 'verdict.db').exists() and oct(d.stat().st_mode & 0o777) == '0o700'
    connect(app, 'chris', fake_slack('U1', {'D1': 'U2'}))
    assert c['chris'].get('/api/setup').json()['slack']['workspaces'][0]['team_id'] == 'T1'
    assert c['builder'].get('/api/setup').json()['slack']['workspaces'] == []
    assert c['chris'].get('/api/setup').json()['user'] == 'chris'
    assert c['builder'].get('/api/setup').json()['user'] == 'builder'


def test_a_shared_workspace_event_reaches_only_the_accounts_in_that_conversation(server):
    app, c, _ = server
    chris = connect(app, 'chris', fake_slack('U1', {'D1': 'U2'}))
    builder = connect(app, 'builder', fake_slack('U3', {'D9': 'U2'}))
    assert event(c['chris'], 'D1', 'U2', 'private to chris').json() == {'ok': True}
    assert event(c['chris'], 'C1', 'U2', 'in #general').json() == {'ok': True}
    for a in (chris, builder):
        a.engine.tick()
    texts = lambda a: {r['text'] for r in a.db.all('SELECT text FROM messages')}  # noqa: E731
    assert texts(chris) == {'private to chris', 'in #general'}
    assert texts(builder) == {'in #general'}


def test_self_only_applies_to_the_accounts_named(server):
    app, _, _ = server
    chris = connect(app, 'chris', fake_slack('U1', {'D1': 'U2'}))
    builder = connect(app, 'builder', fake_slack('U3', {}))
    assert builder.self_only and isinstance(builder.conn.slack['slack:T1'].client, SelfOnlySlack)
    assert not chris.self_only and not isinstance(chris.conn.slack['slack:T1'].client, SelfOnlySlack)


@pytest.mark.parametrize('v,users,everyone', [('1', {'x'}, True), ('nikhil', {'nikhil'}, False),
                                              ('a, b', {'a', 'b'}, False), ('', set(), False), ('off', set(), False)])
def test_self_only_values(v, users, everyone):
    cfg = Config({'SELF_ONLY': v})
    assert cfg.self_only is everyone
    for u in users:
        assert cfg.self_only_for(u)
    assert cfg.self_only_for('someone-else') is everyone


def test_oauth_lands_on_the_account_that_started_it(server, monkeypatch):
    app, c, _ = server
    loc = c['builder'].get('/auth/slack/start').headers['location']
    state = dict(p.split('=', 1) for p in loc.split('?', 1)[1].split('&'))['state']
    assert state.startswith('builder.')
    monkeypatch.setattr(routes, 'oauth_access', lambda *a: {
        'ok': True, 'team': {'id': 'T1'}, 'authed_user': {'id': 'U3', 'access_token': 'xoxp-b'}})
    builder = app.state.tenants().get('builder')
    builder.slack_factory, builder.background = fake_slack('U3', {}), False
    # a state naming another account is no state at all there
    forged = 'chris.' + state.split('.', 1)[1]
    assert 'expired' in c['chris'].get(f'/auth/slack/callback?code=x&state={forged}').headers['location']
    assert c['builder'].get(f'/auth/slack/callback?code=x&state={state}').headers['location'].startswith('/?connected=')
    assert [w['team_id'] for w in c['builder'].get('/api/setup').json()['slack']['workspaces']] == ['T1']
    assert c['chris'].get('/api/setup').json()['slack']['workspaces'] == []


def test_a_removed_account_is_no_longer_served_or_ticked(server):
    app, c, users = server
    app.state.tenants().get('builder'), app.state.tenants().get('chris')
    users.write_text(''.join(l for l in users.read_text().splitlines(True) if not l.startswith('builder:')))
    os.utime(users, (time.time() + 5, time.time() + 5))
    assert c['builder'].get('/api/deck').status_code == 401
    assert [a.user for a in app.state.tenants().all()] == ['chris']


def test_the_old_shared_database_goes_to_the_named_owner_only(tmp_path):
    from app.live.tenants import Tenants
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'verdict.db').write_text('old')
    made = []
    t = Tenants(str(data), lambda u, db, d: made.append((u, open(db).read())) or u, lambda u: True)
    assert (data / 'verdict.db').exists()                       # no owner named: left alone, nobody gets it
    t = Tenants(str(data), lambda u, db, d: made.append((u, open(db).read())) or u, lambda u: True,
                legacy_owner='nikhil')
    assert not (data / 'verdict.db').exists()
    t.load_existing()
    assert made == [('nikhil', 'old')]
    with pytest.raises(ValueError):
        t.get('../etc')
