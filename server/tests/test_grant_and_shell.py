"""A Slack grant that can't send the way SLACK_SEND says is noticed before a send (startup, `verdict check`) and when
Slack refuses one; the deck shows it. The PWA shell asks for each script and stylesheet by build, so an update is
never masked by a cached copy."""
import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.api import create_app
from app.live import check
from app.live.app import Config, LiveApp
from app.live.routes import SLACK_READ_SCOPES, SLACK_USER_SCOPES
from app.stubs.llm_stub import StubLLM

from test_slack_bot import ME, Slack, execute

pytestmark = pytest.mark.no_data
READ = ','.join(SLACK_READ_SCOPES)


class OldGrant(Slack):
    """A user token from before grants were stored, minted in bot mode: it can only read."""
    def scopes(self):
        return READ

    def call(self, method, **p):
        if method == 'chat.postMessage':
            self.sent.append((method, p))
            return {'ok': False, 'error': 'missing_scope'}
        return super().call(method, **p)


def app(tmp_path, factory=Slack, send='user'):
    return LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(), config=Config({'SLACK_SEND': send}),
                   slack_factory=factory, background=False, jit=None)


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv('TOKEN_KEY', Fernet.generate_key().decode())
    Slack.made = {}


def old_install(tmp_path):
    a = app(tmp_path, send='bot')
    a.connect_slack('T1', 'xoxp-1', ME, 'xoxb-1')          # no scope stored, like every grant made before
    assert 'scope' not in a.vault.secret('slack:T1')
    return a


def test_an_old_read_only_grant_is_flagged_at_startup(tmp_path):
    old_install(tmp_path)
    b = app(tmp_path, OldGrant)                               # verdict set SLACK_SEND=user: the restart
    acct = b.vault.list()[0]
    assert 'can only read' in acct['error'] and 'Reconnect' in acct['error']
    assert b.vault.secret('slack:T1')['scope'] == READ        # asked once, kept
    assert app(tmp_path, Slack).vault.list()[0]['error']     # still flagged on the next start, without asking


def test_a_refused_send_marks_the_account_and_the_deck_shows_it(tmp_path):
    a = app(tmp_path, OldGrant)
    a.connect_slack('T1', 'xoxp-1', ME)                       # scope unknown and not asked: only the send finds out
    r = execute(a, {'type': 'slack', 'account': 'slack:T1', 'channel': 'DANN'})
    assert r['status'] == 'failed' and 'missing_scope' in r['error'] and 'Reconnect Slack' in r['error']
    assert 'missing_scope' in a.vault.list()[0]['error']
    with TestClient(create_app(a, ticker=False), base_url='https://testserver') as c:
        problems = c.get('/api/deck').json()['problems']
    assert [p['key'] for p in problems] == ['slack:T1'] and 'Reconnect' in problems[0]['error']


def test_other_slack_errors_leave_the_account_alone(tmp_path):
    class Gone(Slack):
        def call(self, method, **p):
            return {'ok': False, 'error': 'channel_not_found'} if method == 'chat.postMessage' else super().call(method, **p)
    a = app(tmp_path, Gone)
    a.connect_slack('T1', 'xoxp-1', ME, scope=','.join(SLACK_USER_SCOPES))
    assert execute(a, {'type': 'slack', 'account': 'slack:T1', 'channel': 'DANN'})['error'] == 'channel_not_found'
    assert a.vault.list()[0]['error'] is None


def test_check_fails_a_grant_that_cannot_send(tmp_path):
    root = tmp_path / 'users' / 'chris'
    root.mkdir(parents=True)
    a = LiveApp(str(root / 'verdict.db'), str(root), StubLLM(), config=Config({'SLACK_SEND': 'bot'}),
                slack_factory=Slack, background=False, jit=None)
    a.connect_slack('T1', 'xoxp-1', ME, 'xoxb-1')
    scopes = {'xoxp-1': READ}

    def http():
        def handler(req):
            tok = req.headers['authorization'].split()[-1]
            if tok not in scopes:
                return httpx.Response(200, json={'ok': False, 'error': 'invalid_auth'})
            return httpx.Response(200, json={'ok': True}, headers={'x-oauth-scopes': scopes[tok]})
        return httpx.Client(transport=httpx.MockTransport(handler))

    def lines(send):
        out = []
        check.check_connections(str(tmp_path), send, http(), lambda s, w, d: out.append((s, w, d)))
        return out
    assert lines('bot') == [('ok', 'chris: EquiStamp', 'connected, can send')]
    (state, _, why), = lines('user')
    assert state == 'FAIL' and 'can only read' in why
    scopes['xoxp-1'] = ','.join(SLACK_USER_SCOPES)
    assert lines('user')[0][0] == 'ok'
    del scopes['xoxp-1']
    assert 'refused' in lines('user')[0][2]


def test_the_shell_asks_for_this_build(tmp_path):
    with TestClient(create_app(app(tmp_path), ticker=False), base_url='https://testserver') as c:
        build = c.get('/api/build').json()['build']
        page = c.get('/').text
        for f in ('app.js', 'setup.js', 'sim.js', 'styles.css', 'setup.css', 'fonts.css'):
            assert f'"{f}?v={build}"' in page, f
        assert 'href="manifest.webmanifest"' in page            # not a script or stylesheet: left alone
        r = c.get(f'/app.js?v={build}')
        assert r.status_code == 200 and r.headers['cache-control'] == 'no-cache'
        assert c.get('/api/build').headers['cache-control'] == 'no-store'
