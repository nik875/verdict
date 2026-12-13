"""Production mode: setup state, the OAuth flows, the live connectors and the dev/live split. No dataset needed: Slack
and Google are fakes at the HTTP boundary (httpx.MockTransport) or at the client boundary."""
import base64
import datetime as D
import json
import time
from email import message_from_bytes

import httpx
from cryptography.fernet import Fernet
import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.engine import SimApp
from app.live import routes
from app.live.app import Config, LiveApp
from app.live.google_http import GoogleHTTP, body_text
from app.live.slack_http import SlackHTTP
from app.stubs.llm_stub import StubLLM
from app.timeutil import local, local_midnight

pytestmark = pytest.mark.no_data
NOW = D.datetime.now(D.timezone.utc)


def ts(dt):
    return f'{dt.timestamp():.6f}'


class FakeSlack:
    """Chris (U1) in one workspace with a DM from Ann (U2): one message yesterday, one today he answered, one after."""

    def __init__(self, token):
        self.token = token
        self.hist = {'D1': [
            {'type': 'message', 'user': 'U2', 'text': 'old', 'ts': ts(NOW - D.timedelta(days=2))},
            {'type': 'message', 'user': 'U2', 'text': 'answered?', 'ts': ts(NOW - D.timedelta(minutes=30))},
            {'type': 'message', 'user': 'U1', 'text': 'yes', 'ts': ts(NOW - D.timedelta(minutes=20))},
            {'type': 'message', 'user': 'U2', 'text': 'can you approve the budget?', 'ts': ts(NOW - D.timedelta(minutes=5))},
        ]}
        self.calls = []

    def call(self, method, **p):
        self.calls.append(method)
        if method == 'auth.test':
            return {'ok': True, 'team_id': 'T1', 'team': 'EquiStamp', 'user_id': 'U1', 'url': 'https://eq.slack.com/'}
        if method == 'users.list':
            return {'ok': True, 'members': [{'id': 'U1', 'name': 'chris'}, {'id': 'U2', 'name': 'ann', 'real_name': 'Ann Lee'}]}
        if method == 'conversations.list':
            return {'ok': True, 'channels': [{'id': 'D1', 'is_im': True, 'user': 'U2', 'is_member': True},
                                             {'id': 'C9', 'name': 'random', 'is_member': False}]}
        if method == 'conversations.history':
            assert p['channel'] != 'C9', 'not a member: never read'
            return {'ok': True, 'messages': list(reversed(self.hist.get(p['channel'], [])))}
        return {'ok': False, 'error': 'unknown_method'}


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv('TOKEN_KEY', Fernet.generate_key().decode())
    cfg = Config({'GOOGLE_CLIENT_ID': 'gid', 'GOOGLE_CLIENT_SECRET': 'gsec', 'SLACK_CLIENT_ID': 'sid',
                  'SLACK_CLIENT_SECRET': 'ssec', 'SLACK_TEAMS': 'T1,T2', 'PUBLIC_URL': 'https://verdict.test'})
    a = LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(), config=cfg, slack_factory=FakeSlack,
                background=False, jit=None)
    c = TestClient(create_app(a, ticker=False, signing_secret='shh'), base_url='https://testserver',
                   follow_redirects=False)
    with c:
        yield a, c


def test_modes(live):
    a, c = live
    page = c.get('/').text
    assert 'data-mode="live" data-build=' in page and 'setup.js' in page
    assert c.get('/api/sim').status_code == 404
    assert c.post('/api/sim', json={'advance': 60}).status_code in (404, 405)
    assert c.get('/api/setup').json()['mode'] == 'live'


def test_dev_mode_has_sim_and_no_setup(tmp_path):
    from app.stubs import history as H
    import os
    if not os.path.isdir(os.path.join(H.DATA, 'A_attention')):
        pytest.skip('dev mode runs on the export')
    with TestClient(create_app(SimApp(NOW), ticker=False)) as c:
        assert 'data-mode="dev"' in c.get('/').text
        assert c.get('/api/setup').json() == {'mode': 'dev'}
        assert c.get('/api/sim').json()['sim'] is True


def test_setup_steps_are_saved_per_account(live):
    a, c = live
    st = c.get('/api/setup').json()
    assert st['steps'] == {'welcome': False, 'tutorial': False, 'install': False, 'notifications': False}
    assert st['google'] == {'configured': True, 'offered': True, 'connected': False, 'email': None, 'error': None, 'backfill': None}
    assert st['name'] is None
    assert c.post('/api/setup', json={'step': 'welcome'}).status_code == 400   # not without a name
    assert c.post('/api/setup/name', json={'name': '  '}).status_code == 400
    assert c.post('/api/setup/name', json={'name': ' Dana  Reyes '}).json()['name'] == 'Dana Reyes'
    assert c.post('/api/setup', json={'step': 'welcome'}).json()['steps']['welcome'] is True
    assert c.post('/api/setup', json={'step': 'bogus'}).status_code == 400
    assert c.get('/api/setup').json()['steps'] == {'welcome': True, 'tutorial': False, 'install': False, 'notifications': False}
    assert a.db.get('setup:local')['welcome']


def test_notifications_switch(live):
    a, c = live
    assert c.get('/api/setup').json()['notify'] is True
    assert c.post('/api/push/enabled', json={'on': False}).json() == {'on': False}
    assert c.get('/api/setup').json()['notify'] is False and a.push.enabled is False
    assert c.post('/api/push/enabled', json={'on': True}).json() == {'on': True}


def test_slack_oauth_connects_and_backfills(live, monkeypatch):
    a, c = live
    if local(NOW) - local_midnight(NOW) < D.timedelta(minutes=31):
        pytest.skip('the fake history needs 30 minutes of today (Central)')
    r = c.get('/auth/slack/start')
    assert r.status_code == 303
    url = httpx.URL(r.headers['location'])
    assert url.host == 'slack.com' and url.params['client_id'] == 'sid'
    assert 'im:history' in url.params['user_scope'] and 'chat:write' in url.params['user_scope']
    assert url.params['redirect_uri'] == 'https://verdict.test/auth/slack/callback'
    assert 'team' not in url.params            # first workspace: Chris picks it
    state = url.params['state']

    seen = {}

    def fake_access(code, cid, secret, redirect):
        seen.update(code=code, cid=cid, secret=secret, redirect=redirect)
        return {'ok': True, 'team': {'id': 'T1', 'name': 'EquiStamp'},
                'authed_user': {'id': 'U1', 'access_token': 'xoxp-1'}}
    monkeypatch.setattr(routes, 'oauth_access', fake_access)

    assert c.get('/auth/slack/callback', params={'code': 'c', 'state': 'forged'}).headers['location'].startswith('/?connect_error=')
    r = c.get('/auth/slack/callback', params={'code': 'c', 'state': state})
    assert r.headers['location'] == '/?connected=slack%3AEquiStamp'
    assert seen == {'code': 'c', 'cid': 'sid', 'secret': 'ssec', 'redirect': 'https://verdict.test/auth/slack/callback'}
    # the state is used once: sent again, it lands where the first did without asking Slack again
    seen.clear()
    assert c.get('/auth/slack/callback', params={'code': 'c2', 'state': state}).headers['location'] == r.headers['location']
    assert seen == {}

    ws = c.get('/api/setup').json()['slack']['workspaces']
    assert ws == [{'team_id': 'T1', 'name': 'EquiStamp', 'error': None, 'backfill': 'done'}]
    # the token is stored encrypted, not in clear
    row = a.db.one("SELECT secret FROM accounts WHERE key='slack:T1'")
    assert 'xoxp-1' not in row['secret'] and a.vault.secret('slack:T1')['token'] == 'xoxp-1'

    # backfill: context is stored; only today's unanswered message is left for the pipeline
    msgs = {m['text']: m for m in a.db.all('SELECT text, handled, is_chris FROM messages')}
    assert set(msgs) == {'old', 'answered?', 'yes', 'can you approve the budget?'}
    assert [t for t, m in msgs.items() if not m['handled']] == ['can you approve the budget?']

    # Connect another workspace preselects the one not connected yet
    url = httpx.URL(c.get('/auth/slack/start', params={'another': 1}).headers['location'])
    assert url.params['team'] == 'T2'


def test_slack_connection_survives_restart(live, tmp_path):
    a, c = live
    a.connect_slack('T1', 'xoxp-1', 'U1')
    b = LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(), config=a.config, slack_factory=FakeSlack,
                background=False)
    assert list(b.conn.slack) == ['slack:T1'] and b.conn.slack['slack:T1'].client.token == 'xoxp-1'


def test_google_oauth(live, monkeypatch):
    a, c = live
    url = httpx.URL(c.get('/auth/google/start').headers['location'])
    assert url.host == 'accounts.google.com' and url.params['access_type'] == 'offline'
    assert 'gmail.modify' in url.params['scope'] and 'calendar.events' in url.params['scope']
    monkeypatch.setattr(routes.google_http, 'exchange_code', lambda *a_, **k: {'access_token': 'a'})
    r = c.get('/auth/google/callback', params={'code': 'c', 'state': url.params['state']})
    assert 'offline' in r.headers['location']          # no refresh token: refused, nothing stored
    assert not a.vault.list()

    class FakeGoogle:
        def __init__(self, refresh, cid, secret): self.refresh = refresh
        def gmail_profile(self): return {'emailAddress': 'chris@x.test', 'historyId': '7'}
        def gmail_list(self, after): return {'messages': []}

    a.google_factory = FakeGoogle
    url = httpx.URL(c.get('/auth/google/start').headers['location'])
    monkeypatch.setattr(routes.google_http, 'exchange_code', lambda *a_, **k: {'refresh_token': 'r1'})
    r = c.get('/auth/google/callback', params={'code': 'c', 'state': url.params['state']})
    assert r.headers['location'] == '/?connected=google%3Achris%40x.test'
    g = c.get('/api/setup').json()['google']
    assert g['connected'] and g['email'] == 'chris@x.test' and g['backfill'] == 'done'
    assert a.conn.email_account == 'email:chris@x.test' and a.db.get('gmail_history_id') == '7'


def test_a_repeated_callback_lands_where_the_first_did(live, monkeypatch):
    """Safari gives up on a slow callback and sends it again: the repeat must not say the approval expired."""
    import threading
    a, c = live

    class FakeGoogle:
        def __init__(self, refresh, cid, secret): pass
        def gmail_profile(self): return {'emailAddress': 'chris@x.test', 'historyId': '7'}
        def gmail_list(self, after): return {'messages': []}

    a.google_factory = FakeGoogle
    slow, calls = threading.Event(), []

    def exchange(*a_, **k):
        calls.append(1)
        slow.wait(5)
        return {'refresh_token': 'r1'}

    monkeypatch.setattr(routes.google_http, 'exchange_code', exchange)
    state = httpx.URL(c.get('/auth/google/start').headers['location']).params['state']
    cb = lambda: c.get('/auth/google/callback', params={'code': 'c', 'state': state}).headers['location']   # noqa: E731
    first = []
    t = threading.Thread(target=lambda: first.append(cb()))
    t.start()
    while not calls:
        time.sleep(.01)
    threading.Timer(.3, slow.set).start()   # the repeat arrives while the first is still exchanging the code
    assert cb() == '/?connected=google%3Achris%40x.test'
    t.join()
    assert first == ['/?connected=google%3Achris%40x.test'] and len(calls) == 1
    assert cb() == '/?connected=google%3Achris%40x.test'   # and again, later
    assert 'expired' in c.get('/auth/google/callback', params={'code': 'c', 'state': 'local.nope'}).headers['location']


def test_denied_and_unconfigured(live):
    a, c = live
    assert 'connect_error' in c.get('/auth/google/callback', params={'error': 'access_denied'}).headers['location']
    a.config.slack_id = None
    assert 'set+up' in c.get('/auth/slack/start').headers['location'].replace('%20', '+')
    assert c.get('/api/setup').json()['slack']['configured'] is False


def test_slack_events_are_queued_in_live_mode(live):
    import hashlib
    import hmac
    a, c = live
    a.connect_slack('T1', 'xoxp-1', 'U1')
    body = json.dumps({'type': 'event_callback', 'team_id': 'T1', 'event': {
        'type': 'message', 'channel': 'D1', 'user': 'U2', 'text': 'new one', 'ts': ts(NOW)}}).encode()
    t = str(int(time.time()))
    sig = 'v0=' + hmac.new(b'shh', f'v0:{t}:'.encode() + body, hashlib.sha256).hexdigest()
    r = c.post('/slack/events', content=body, headers={'X-Slack-Request-Timestamp': t, 'X-Slack-Signature': sig})
    assert r.json() == {'ok': True} and len(a.engine.inbox) == 1
    a.engine.tick()
    assert not a.engine.inbox and a.db.one("SELECT 1 FROM messages WHERE text='new one'")


def test_live_slack_events_need_a_signing_secret(tmp_path, monkeypatch):
    monkeypatch.setenv('TOKEN_KEY', Fernet.generate_key().decode())
    monkeypatch.delenv('SLACK_SIGNING_SECRET', raising=False)
    a = LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(), config=Config({}), background=False)
    with TestClient(create_app(a, ticker=False)) as c:
        # creating the Slack app verifies the URL before the secret exists: only that is answered
        assert c.post('/slack/events', json={'type': 'url_verification', 'challenge': 'x'}).json() == {'challenge': 'x'}
        assert c.post('/slack/events', json={'type': 'event_callback', 'event': {}}).status_code == 503
        assert not a.engine.inbox


# ---- the HTTP clients ------------------------------------------------------------------------------------------------
def test_slack_http_paginates_maps_list_and_waits_out_429():
    calls, slept = [], []

    def handler(req):
        form = dict(httpx.QueryParams(req.content.decode()))
        calls.append((req.url.path, form))
        assert req.headers['authorization'] == 'Bearer xoxp-9'
        if req.url.path.endswith('users.conversations') and len(calls) == 1:
            return httpx.Response(429, headers={'Retry-After': '2'})
        if form.get('cursor') == 'p2':
            return httpx.Response(200, json={'ok': True, 'channels': [{'id': 'C2'}]})
        return httpx.Response(200, json={'ok': True, 'channels': [{'id': 'C1'}], 'response_metadata': {'next_cursor': 'p2'}})

    s = SlackHTTP('xoxp-9', httpx.Client(transport=httpx.MockTransport(handler)), sleep=slept.append)
    r = s.call('conversations.list', types='im')
    assert [c['id'] for c in r['channels']] == ['C1', 'C2'] and slept == [2.0]
    assert all(p.endswith('/users.conversations') for p, _ in calls)
    assert calls[-1][1]['types'] == 'im' and calls[-1][1]['exclude_archived'] == 'true'


def test_google_http_refreshes_and_matches_the_stub_shapes():
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.host == 'oauth2.googleapis.com':
            return httpx.Response(200, json={'access_token': f'at{len(seen)}', 'expires_in': 3600})
        if req.url.path.endswith('/events'):
            if req.method == 'POST':
                return httpx.Response(200, json=dict(json.loads(req.content), id='e1'))
            return httpx.Response(200, json={'items': [
                {'id': 'a', 'summary': 'Holiday', 'start': {'date': '2026-12-14'}, 'end': {'date': '2026-12-15'}},
                {'id': 'b', 'summary': 'Sync', 'start': {'dateTime': '2026-12-14T15:00:00Z'},
                 'end': {'dateTime': '2026-12-14T15:30:00Z'}, 'attendees': [{'self': True, 'responseStatus': 'declined'}]},
                {'id': 'c', 'status': 'cancelled'}]})
        if req.url.path.endswith('/messages/send'):
            return httpx.Response(200, json={'id': 'm9', 'threadId': 't1', 'labelIds': ['SENT']})
        if req.url.path.endswith('/messages/m1'):
            part = base64.urlsafe_b64encode(b'Can you sign?\n\nOn Mon, Ann wrote:\n> old').decode()
            return httpx.Response(200, json={'id': 'm1', 'threadId': 't1', 'snippet': 'Can you', 'payload': {
                'mimeType': 'multipart/alternative', 'headers': [],
                'parts': [{'mimeType': 'text/plain', 'body': {'data': part}}]}})
        if req.url.path.endswith('/profile'):
            if req.headers['authorization'] == 'Bearer at1':
                return httpx.Response(401, json={'error': {'code': 401, 'message': 'expired'}})
            return httpx.Response(200, json={'emailAddress': 'c@x.test', 'historyId': '5'})
        return httpx.Response(404, json={'error': {'code': 404, 'message': 'Not Found'}})

    g = GoogleHTTP('r', 'id', 'sec', httpx.Client(transport=httpx.MockTransport(handler)))
    assert g.gmail_profile() == {'emailAddress': 'c@x.test', 'historyId': '5'}   # 401 -> refresh -> retry
    m = g.gmail_get('m1')
    assert m['bodyText'] == 'Can you sign?' and 'parts' not in m['payload']
    items = g.calendar_list('2026-12-14T00:00:00Z', '2026-12-15T00:00:00Z')['items']
    assert [e['id'] for e in items] == ['a', 'b']
    assert items[0]['transparency'] == 'transparent' and items[0]['start']['dateTime'].startswith('2026-12-14T06:00')
    assert items[1]['responseStatus'] == 'declined'
    assert g.calendar_insert({'summary': 'x'})['id'] == 'e1'
    assert g.gmail_send('ann@x.test', 'Re: Budget', 'Yes.', 't1', '<abc@x>')['id'] == 'm9'
    sent = json.loads(seen[-1].content)
    mime = message_from_bytes(base64.urlsafe_b64decode(sent['raw'] + '=' * (-len(sent['raw']) % 4)))
    assert sent['threadId'] == 't1' and mime['To'] == 'ann@x.test' and mime['In-Reply-To'] == '<abc@x>'
    assert g.gmail_get('nope')['error']['code'] == 404


def test_body_text_falls_back_to_html():
    h = base64.urlsafe_b64encode(b'<p>Hello<br>there</p><style>x{}</style>').decode()
    assert body_text({'mimeType': 'text/html', 'body': {'data': h}}).split() == ['Hello', 'there']


# ---- python -m app.live.check ------------------------------------------------------------------------------------------
def _check_http(google_err, slack_err):
    def handler(req):
        if 'googleapis' in req.url.host:
            return httpx.Response(400, json={'error': google_err})
        return httpx.Response(200, json={'ok': False, 'error': slack_err})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_check_accepts_valid_clients_and_flags_bad_ones(tmp_path):
    from app.live import check
    users = tmp_path / 'u.htpasswd'
    users.write_text('chris:$2b$12$abc\n')
    env = {'PUBLIC_URL': 'https://v.test', 'AUTH_USERS_FILE': str(users), 'SESSION_SECRET': 's',
           'GOOGLE_CLIENT_ID': 'g', 'GOOGLE_CLIENT_SECRET': 'g', 'SLACK_CLIENT_ID': 's', 'SLACK_CLIENT_SECRET': 's',
           'SLACK_SIGNING_SECRET': 'x', 'LLM': 'stub'}
    lines = []
    assert check.run(env, _check_http('invalid_grant', 'invalid_token'), lines.append)
    assert not any(x.startswith('FAIL') for x in lines)
    lines = []
    assert not check.run(env, _check_http('invalid_client', 'bad_client_secret'), lines.append)
    assert [x.split()[1] for x in lines if x.startswith('FAIL')] == ['Google', 'Slack']
    lines = []
    assert not check.run({'LLM': 'stub'}, _check_http('invalid_grant', 'invalid_token'), lines.append)
    assert any('Not set up on this server yet' in x for x in lines)


def test_slack_manifest_matches_the_routes():
    from app.live import check
    m = check.slack_manifest('https://v.test/')
    assert m['oauth_config']['redirect_urls'] == ['https://v.test/auth/slack/callback']
    assert m['oauth_config']['scopes']['user'] == routes.SLACK_USER_SCOPES
    assert m['settings']['event_subscriptions']['request_url'] == 'https://v.test/slack/events'
    assert not m['settings']['token_rotation_enabled']
    assert 'bot' not in m['oauth_config']['scopes'] and 'features' not in m      # SLACK_SEND=user: no bot at all
    b = check.slack_manifest('https://v.test/', 'bot')
    assert b['oauth_config']['scopes'] == routes.slack_scopes('bot')               # what the OAuth URL asks for
    assert 'im:write' in b['oauth_config']['scopes']['bot'] and b['features']['bot_user']



def test_disconnect_forgets_the_account_and_revokes(live, tmp_path, monkeypatch):
    a, c = live
    revoked = []

    class RevokableSlack(FakeSlack):
        def call(self, method, **p):
            if method == 'auth.revoke':
                revoked.append((self.token, 'slack'))
                return {'ok': True, 'revoked': True}
            return super().call(method, **p)

    class FakeGoogle:
        def __init__(self, refresh, cid, secret): self.refresh = refresh
        def gmail_profile(self): return {'emailAddress': 'chris@x.test', 'historyId': '7'}
        def gmail_list(self, after): return {'messages': []}

    a.slack_factory, a.google_factory = RevokableSlack, FakeGoogle
    monkeypatch.setattr(a, 'revoke_google', lambda tok: revoked.append((tok, 'google')))
    a.connect_slack('T1', 'xoxp-1', 'U1')
    a.connect_slack('T2', 'xoxp-2', 'U2')
    a.connect_google('r1')

    st = c.post('/api/account/disconnect', json={'key': 'slack:T1'}).json()
    assert [w['team_id'] for w in st['slack']['workspaces']] == ['T2']
    assert list(a.conn.slack) == ['slack:T2'] and a.vault.secret('slack:T1') is None
    assert c.post('/api/account/disconnect', json={'key': 'slack:T1'}).status_code == 404

    g = c.post('/api/account/disconnect', json={'key': 'google'}).json()['google']
    assert g == {'configured': True, 'offered': True, 'connected': False, 'email': None, 'error': None, 'backfill': None}
    assert a.conn.google is None and a.conn.email_account is None
    assert revoked == [('xoxp-1', 'slack'), ('r1', 'google')]

    # a restart doesn't bring either back
    b = LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(), config=a.config, slack_factory=FakeSlack,
                background=False)
    assert list(b.conn.slack) == ['slack:T2'] and b.conn.google is None



def test_deck_says_working_until_new_messages_are_framed(live):
    a, c = live
    assert c.get('/api/deck').json()['working'] is False          # nothing connected: an empty deck is final
    a.vault.put('slack:T1', 'slack', 'EquiStamp', {'token': 'x'}, '2026-12-13T12:00:00.000Z')
    a.db.put('backfill:slack:T1', 'running')
    assert c.get('/api/deck').json()['working'] is True           # still reading the new workspace
    a.db.put('backfill:slack:T1', 'done')
    a.db.x("INSERT INTO messages (id, source, account, conv_id, sender, is_chris, ts, text, handled) "
           "VALUES ('m1', 'slack', 'slack:T1', 'D1', 'Ann', 0, '2026-12-13T12:00:00.000Z', 'approve?', 0)")
    assert c.get('/api/deck').json()['working'] is True           # a message waits for the pipeline
    a.db.x('UPDATE messages SET handled=1')
    assert c.get('/api/deck').json()['working'] is False


def test_deck_counts_messages_processed_since_install(live):
    a, c = live
    assert c.get('/api/deck').json()['processed'] == 0
    for i, (chris, handled) in enumerate([(0, 1), (0, 1), (1, 1), (0, 0)]):   # Chris's own and pending don't count
        a.db.x("INSERT INTO messages (id, source, account, conv_id, sender, is_chris, ts, text, handled) "
               "VALUES (?, 'slack', 'slack:T1', 'D1', 'Ann', ?, '2026-12-13T12:00:00.000Z', 'hi', ?)", (f'm{i}', chris, handled))
    assert c.get('/api/deck').json()['processed'] == 2


def test_vapid_subject_is_an_address_apple_accepts():
    from app.push import vapid_subject
    assert vapid_subject({}) == 'https://verdict.kalidasu.com'
    assert vapid_subject({'PUBLIC_URL': 'https://example.org/'}) == 'https://example.org'
    assert vapid_subject({'PUBLIC_URL': 'http://localhost:8765'}) == 'https://verdict.kalidasu.com'
    assert vapid_subject({'VAPID_SUBJECT': 'mailto:ops@example.org', 'PUBLIC_URL': 'https://x.org'}) == 'mailto:ops@example.org'


def test_deck_fresh_polls_gmail_on_the_next_tick(live):
    a, c = live
    a.engine._gmail_at = time.monotonic() + 3600                   # the 30 s interval hasn't run out
    c.get('/api/deck')
    assert a.engine._gmail_at > time.monotonic()                   # a plain read leaves the poll alone
    c.get('/api/deck?fresh=1')                                     # the logo was tapped
    assert a.engine._gmail_at <= time.monotonic()


def test_prompts_are_written_for_the_owners_name(live):
    from app import contract as C
    from app.persona import personal
    a, c = live
    seen = []
    a.llm.llm = type('Rec', (), {'call': lambda self, s, u, schema, model='sonnet': seen.append((s, u)) or {}})()
    a.llm.call(C.FRAME_SYSTEM, 'Current time (Chris reviewing): now\nBURST:\n[1] Chris from sales: hi', {})
    assert seen[-1] == (C.FRAME_SYSTEM, 'Current time (Chris reviewing): now\nBURST:\n[1] Chris from sales: hi')
    c.post('/api/setup/name', json={'name': 'Dana Reyes'})
    a.llm.call(C.FRAME_SYSTEM, 'Current time (Chris reviewing): now\nBURST:\n[1] Chris from sales: hi', {})
    s, u = seen[-1]
    assert 'Chris' not in s and 'EquiStamp' not in s and C.ROSTER not in s and 'Dana Reyes personally' in s
    assert u == 'Current time (Dana Reyes reviewing): now\nBURST:\n[1] Chris from sales: hi'   # messages untouched
    for p in (C.REVIEW_SYSTEM, C.ROUTE_SYSTEM, C.VOICE_SYSTEM, C.ASK_SYSTEM):
        out = personal(p, 'Dana', True)
        assert 'Chris' not in out and 'EquiStamp' not in out, out
