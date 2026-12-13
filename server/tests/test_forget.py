"""verdict uninstall --data first hands every token back (app.live.forget)."""
import pytest
from cryptography.fernet import Fernet

from app.live.app import Config, LiveApp
from app.live.forget import forget_all
from tests.test_slack_bot import ME, Slack

from app.stubs.llm_stub import StubLLM

pytestmark = pytest.mark.no_data


def test_uninstall_revokes_every_token_of_every_account(tmp_path, monkeypatch):
    monkeypatch.setenv('TOKEN_KEY', Fernet.generate_key().decode())
    revoked = []

    class Revoking(Slack):
        def call(self, method, **p):
            if method == 'auth.revoke':
                revoked.append(self.token)
                return {'ok': True, 'revoked': True}
            return super().call(method, **p)

    def make(db, d, llm, **kw):
        kw['config'] = Config({'SLACK_SEND': 'bot'})
        return LiveApp(db, d, StubLLM(), slack_factory=Revoking, **kw)

    for user, tok in (('alex', 'xoxp-a'), ('sam', 'xoxp-s')):
        d = tmp_path / 'users' / user
        d.mkdir(parents=True)
        a = make(str(d / 'verdict.db'), str(d), None, background=False, jit=None, user=user)
        a.connect_slack('T1', tok, ME, 'xoxb-' + user)
    (tmp_path / 'users' / 'empty').mkdir()

    lines = []
    assert forget_all(str(tmp_path), make=make, out=lines.append) == 2
    assert sorted(revoked) == ['xoxb-alex', 'xoxb-sam', 'xoxp-a', 'xoxp-s']
    assert make(str(tmp_path / 'users' / 'alex' / 'verdict.db'), str(tmp_path / 'users' / 'alex'), None,
                background=False, jit=None).vault.list() == []
    assert len(lines) == 2
