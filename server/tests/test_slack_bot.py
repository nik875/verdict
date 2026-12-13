"""SLACK_SEND=bot: Chris's token only reads; a Verdict bot posts in public channels; the rest he sends himself."""
import json

import pytest
from cryptography.fernet import Fernet

from app.live.app import Config, LiveApp
from app.live.check import slack_manifest
from app.live.routes import SLACK_BOT_SCOPES, SLACK_READ_SCOPES, SLACK_USER_SCOPES, slack_scopes
from app.stubs.llm_stub import StubLLM

pytestmark = pytest.mark.no_data
ME = 'U1'
CHANNELS = {'DANN': {'is_im': True, 'user': 'U2'}, 'DBOT': {'is_im': True, 'user': 'UBOT'}, 'CGEN': {'is_channel': True, 'name': 'general'},
            'CSECRET': {'is_channel': True, 'is_private': True, 'name': 'secret'}, 'GMPIM': {'is_mpim': True}}


class Slack:
    """A Slack client: the user token (xoxp-) or the bot's (xoxb-), told apart by the token."""
    made: dict = {}

    def __init__(self, token='xoxp'):
        self.token, self.sent = token, []
        Slack.made[token] = self

    def call(self, method, **p):
        if method == 'auth.test':
            return {'ok': True, 'team_id': 'T1', 'team': 'EquiStamp', 'url': 'https://eq.slack.com/',
                    'user_id': 'UBOT' if self.token.startswith('xoxb') else ME}
        if method == 'users.list':
            return {'ok': True, 'members': [{'id': ME, 'name': 'chris', 'real_name': 'Chris'}]}
        if method == 'conversations.list':
            return {'ok': True, 'channels': []}
        if method == 'conversations.info':
            c = CHANNELS.get(p['channel'])
            return {'ok': True, 'channel': {'id': p['channel'], **c}} if c else {'ok': False, 'error': 'channel_not_found'}
        self.sent.append((method, p))
        return {'ok': True, 'ts': '2.0', 'channel': p.get('channel')}


def make(tmp_path, monkeypatch, bot=True, env=None):
    monkeypatch.setenv('TOKEN_KEY', Fernet.generate_key().decode())
    Slack.made = {}
    a = LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(),
                config=Config({'SLACK_SEND': 'bot' if bot else '', **(env or {})}),
                slack_factory=Slack, background=False, jit=None)
    a.connect_slack('T1', 'xoxp-1', ME, 'xoxb-1' if bot else None)
    return a


def execute(a, target):
    a.db.x("INSERT INTO outbox(decision_id, card_id, kind, target, text, execute_after) VALUES('d','c','send',?,?,'')",
           (json.dumps(target), 'Friday works.'))
    row = a.db.one('SELECT * FROM outbox ORDER BY id DESC LIMIT 1')
    a.actions._execute(row)
    return a.db.one('SELECT status, error, platform_id FROM outbox WHERE id=?', (row['id'],))


def test_bot_mode_asks_only_to_read_as_chris():
    s = slack_scopes('bot')
    assert s['user'] == SLACK_READ_SCOPES and not any('write' in x for x in s['user'])
    assert s['bot'] == SLACK_BOT_SCOPES
    assert slack_scopes('user') == {'user': SLACK_USER_SCOPES, 'bot': []}


def test_manifest_adds_the_bot_user_only_in_bot_mode():
    m = slack_manifest('https://x.example', 'bot')
    assert m['oauth_config']['scopes'] == {'user': SLACK_READ_SCOPES, 'bot': SLACK_BOT_SCOPES}
    assert m['features']['bot_user']['display_name'] == 'Verdict'
    m = slack_manifest('https://x.example')
    assert m['oauth_config']['scopes'] == {'user': SLACK_USER_SCOPES} and 'features' not in m


def test_handoff_only_where_the_bot_cannot_post(tmp_path, monkeypatch):
    sa = make(tmp_path, monkeypatch).conn.slack['slack:T1']
    assert sa.handoff_url({'channel': 'CGEN'}) is None
    assert sa.handoff_url({'channel': 'CGEN', 'thread_ts': '1.5'}) is None
    assert sa.handoff_url({'channel': 'DANN'}) == 'https://eq.slack.com/archives/DANN'   # the bot isn't in it
    assert sa.handoff_url({'channel': 'DBOT'}) is None                                    # its own DM: it posts
    assert sa.handoff_url({'channel': 'CSECRET', 'thread_ts': '1.5'}) == \
        'https://eq.slack.com/archives/CSECRET/p15?thread_ts=1.5&cid=CSECRET'
    assert sa.handoff_url({'channel': 'GMPIM'}).startswith('https://eq.slack.com/archives/GMPIM')
    assert sa.handoff_url({'user': 'U2'}) == 'slack://user?team=T1&id=U2'
    assert sa.handoff_url({'users': ['U2', 'U3']}) == 'slack://open?team=T1'


def test_without_a_bot_nothing_is_handed_off(tmp_path, monkeypatch):
    sa = make(tmp_path, monkeypatch, bot=False).conn.slack['slack:T1']
    assert sa.bot is None and sa.handoff_url({'channel': 'DANN'}) is None


def test_bot_posts_public_replies_never_the_user_token(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    r = execute(a, {'type': 'slack', 'account': 'slack:T1', 'channel': 'CGEN', 'thread_ts': '1.5'})
    assert r['status'] == 'sent' and r['platform_id'] == 'slack:T1:CGEN:2.0'
    (method, p), = Slack.made['xoxb-1'].sent
    assert method == 'chat.postMessage' and p['channel'] == 'CGEN' and p['thread_ts'] == '1.5'
    assert p['text'].startswith('*Chris:* Friday works.')
    assert Slack.made['xoxp-1'].sent == []


def test_bot_posts_into_its_own_dm(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    r = execute(a, {'type': 'slack', 'account': 'slack:T1', 'channel': 'DBOT'})
    assert r['status'] == 'sent' and r['platform_id'] == 'slack:T1:DBOT:2.0'
    assert [m for m, _ in Slack.made['xoxb-1'].sent] == ['chat.postMessage'] and Slack.made['xoxp-1'].sent == []


def test_handed_off_sends_nothing_and_finishes(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    a.db.x("INSERT INTO decisions(id, card_id, choice, status, created_ts, execute_after) "
           "VALUES('d','c','left','pending','','')")
    r = execute(a, {'type': 'slack', 'account': 'slack:T1', 'channel': 'DANN', 'handoff': 'https://x'})
    assert r['status'] == 'handoff' and r['error'] is None
    assert Slack.made['xoxb-1'].sent == [] and Slack.made['xoxp-1'].sent == []


def test_bot_never_opens_a_dm(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    r = execute(a, {'type': 'slack', 'account': 'slack:T1', 'user': 'U2'})
    assert r['status'] == 'failed' and Slack.made['xoxb-1'].sent == [] and Slack.made['xoxp-1'].sent == []


def test_bot_token_is_kept_and_reattached(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    assert a.vault.secret('slack:T1')['bot_token'] == 'xoxb-1'
    b = LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(), config=Config({'SLACK_SEND': 'bot'}),
                slack_factory=Slack, background=False, jit=None)
    assert b.conn.slack['slack:T1'].bot.token == 'xoxb-1'


def reopen(tmp_path, send):
    """The same install restarted with another SLACK_SEND (what `verdict set SLACK_SEND=...` does)."""
    return LiveApp(str(tmp_path / 'v.db'), str(tmp_path), StubLLM(), config=Config({'SLACK_SEND': send}),
                   slack_factory=Slack, background=False, jit=None)


@pytest.mark.parametrize('send', ['user', ''])
def test_user_mode_never_uses_a_stored_bot(tmp_path, monkeypatch, send):
    """The (mode, token) pair: an install connected in bot mode keeps its bot token, and switching to user mode must
    still send as Chris: no bot, no *Name:* prefix, no hand-off."""
    make(tmp_path, monkeypatch)
    b = reopen(tmp_path, send)
    sa = b.conn.slack['slack:T1']
    assert sa.bot is None and sa.handoff_url({'channel': 'DANN'}) is None and sa.handoff_url({'channel': 'CSECRET'}) is None
    r = execute(b, {'type': 'slack', 'account': 'slack:T1', 'channel': 'DANN'})
    assert r['status'] == 'sent' and Slack.made['xoxb-1'].sent == []
    (method, p), = Slack.made['xoxp-1'].sent
    assert method == 'chat.postMessage' and p['channel'] == 'DANN' and p['text'].startswith('Friday works.')
    reopen(tmp_path, 'bot')   # and back: the kept bot token is attached again, no reconnect needed
    assert Slack.made['xoxb-1'] and reopen(tmp_path, 'bot').conn.slack['slack:T1'].bot.token == 'xoxb-1'


def test_a_grant_from_the_other_mode_asks_for_a_reconnect(tmp_path, monkeypatch):
    monkeypatch.setenv('TOKEN_KEY', Fernet.generate_key().decode())
    a = reopen(tmp_path, 'bot')
    a.connect_slack('T1', 'xoxp-1', ME, 'xoxb-1', scope=','.join(SLACK_READ_SCOPES))
    assert a.vault.list()[0]['error'] is None                      # bot mode, bot present: fine
    err = reopen(tmp_path, 'user').vault.list()[0]['error']        # user mode on a read-only grant
    assert err and 'can only read' in err and 'Reconnect' in err
    b = reopen(tmp_path, 'user')
    b.connect_slack('T1', 'xoxp-2', ME, None, scope=','.join(SLACK_USER_SCOPES))
    assert b.vault.list()[0]['error'] is None                      # reconnected in user mode: fine
    err = reopen(tmp_path, 'bot').vault.list()[0]['error']         # bot mode with no bot token
    assert err and 'no bot' in err


def test_self_only_wraps_the_bot_too(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch, env={'SELF_ONLY': '1'})
    r = execute(a, {'type': 'slack', 'account': 'slack:T1', 'channel': 'CGEN'})
    assert r['status'] == 'withheld' and Slack.made['xoxb-1'].sent == []


def test_disconnect_revokes_both_tokens(tmp_path, monkeypatch):
    a = make(tmp_path, monkeypatch)
    assert a.disconnect('slack:T1')
    assert ('auth.revoke', {}) in Slack.made['xoxb-1'].sent


def test_google_off(tmp_path, monkeypatch):
    c = Config({'GOOGLE': 'off', 'GOOGLE_CLIENT_ID': 'i', 'GOOGLE_CLIENT_SECRET': 's'})
    assert not c.google_ready and c.google_off
    a = make(tmp_path, monkeypatch, env={'GOOGLE': 'off'})
    assert a.connections()['google']['offered'] is False


@pytest.mark.parametrize('mode', ['user', 'bot'])
def test_each_mode_can_post_where_it_says(mode):
    """The (mode, scope) pairs that sending depends on, so they can't drift: whichever token posts holds chat:write,
    and the one that opens or posts in DMs holds im:write. The user token is read-only in bot mode."""
    s = slack_scopes(mode)
    m = slack_manifest('https://x.example', mode)
    assert m['oauth_config']['scopes'] == {k: v for k, v in s.items() if v}
    if mode == 'user':
        assert {'chat:write', 'im:write', 'mpim:write', 'channels:write', 'groups:write'} <= set(s['user'])
        assert s['bot'] == [] and 'features' not in m
    else:
        assert not any(x.endswith(':write') for x in s['user'])
        assert {'chat:write', 'chat:write.public', 'im:write'} <= set(s['bot'])
        home = m['features']['app_home']
        assert home['messages_tab_enabled'] and not home['messages_tab_read_only_enabled']
