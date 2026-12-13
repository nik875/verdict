"""Slack markup in stored message text: the model reads names, not IDs."""
from types import SimpleNamespace

import pytest

from app.identity import CHRIS_NAME
from app.ingest import slack_row, slack_text

pytestmark = pytest.mark.no_data


def fake_sa():
    users = {'U1': 'Dana Reyes'}
    return SimpleNamespace(
        team_id='T1', account='slack:T1', chris='UOWNER',
        user_name=lambda uid: users.get(uid, uid),
        channel=lambda cid: {'C9': {'id': 'C9', 'name': 'general'}}.get(cid, {'id': cid, 'name': 'social'}),
        conv_id=lambda cid: f'slack:T1:{cid}')


def test_mentions_and_links_read_as_names():
    sa = fake_sa()
    assert slack_text(sa, '<@UOWNER> quick one') == f'@{CHRIS_NAME} quick one'
    assert slack_text(sa, 'ask <@U1> in <#C9> or <#C2|random>') == 'ask @Dana Reyes in #general or #random'
    assert slack_text(sa, '<!here> and <!subteam^S1|@eng>') == '@here and @eng'
    assert slack_text(sa, 'see <https://x.y|x.y>') == 'see <https://x.y|x.y>'


def test_a_mention_of_the_owner_is_flagged_and_named():
    row = slack_row(fake_sa(), 'C1', {'user': 'U1', 'ts': '1797189427.200669',
                                      'text': '<@UOWNER> is the onboarding copy final?'})
    assert row['mentions_chris'] == 1
    assert row['text'] == f'@{CHRIS_NAME} is the onboarding copy final?'
