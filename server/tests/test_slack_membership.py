"""Channel membership with a user token: conversations.list leaves is_member null, conversations.info says true."""
import pytest

from app.connectors import SlackAccount
from app.live import routes

pytestmark = pytest.mark.no_data


class ListSaysNull:
    def __init__(self):
        self.info = []

    def call(self, method, **p):
        if method == 'auth.test':
            return {'ok': True, 'team_id': 'T1', 'team': 'Eq', 'user_id': 'U1', 'url': 'https://eq.slack.com/'}
        if method == 'users.list':
            return {'ok': True, 'members': []}
        if method == 'conversations.list':
            return {'ok': True, 'channels': [{'id': 'C1', 'name': 'social', 'is_member': None},
                                             {'id': 'C2', 'name': 'random', 'is_member': False},
                                             {'id': 'D1', 'is_im': True, 'user': 'U2'}]}
        if method == 'conversations.info':
            self.info.append(p['channel'])
            return {'ok': True, 'channel': {'id': p['channel'], 'name': 'social', 'is_member': p['channel'] == 'C1'}}
        return {'ok': False}


def test_a_null_is_member_is_asked_not_taken_as_no():
    c = ListSaysNull()
    sa = SlackAccount('slack:T1', c)
    assert sa.member_of('C1') is True              # unknown from the list: conversations.info answers
    assert sa.member_of('C1') is True and c.info == ['C1']   # and the definite yes is cached
    assert sa.member_of('C2') is False and sa.member_of('D1') is True
    assert c.info == ['C1']                        # a definite no and a DM need no lookup


def test_the_bot_can_open_dms():
    assert 'im:write' in routes.slack_scopes('bot')['bot']
