"""Pipeline branches, driven through the Slack stub's event feed exactly as the app runs."""
import json

import pytest

from app.contract import FRAME_SCHEMA, FRAME_VERSION, ROUTE_SCHEMA, VOICE_SCHEMA

from conftest import IDS


def test_contract_loaded_from_eval():
    assert FRAME_VERSION.startswith('frame-')
    assert 'is_ask' in FRAME_SCHEMA['properties']
    assert 'match' in ROUTE_SCHEMA['properties']
    assert 'clarify' in VOICE_SCHEMA['properties']


def test_install_backfill_marks_old_and_answered(sim):
    db = sim.db
    assert db.get('install_ts')
    old = db.one("SELECT COUNT(*) n FROM messages WHERE handled=0 AND ts < '2026-12-10T06:00:00.000Z'")['n']
    assert old == 0
    # nothing before Chris's last message in a conversation is left for the pipeline
    for r in db.all('SELECT conv_id, MAX(ts) last FROM messages WHERE is_chris=1 GROUP BY conv_id'):
        assert not db.one('SELECT 1 FROM messages WHERE conv_id=? AND ts<=? AND handled=0', (r['conv_id'], r['last']))


def test_new_card_waits_for_batch_to_close(sim):
    ch = sim.dm()
    sim.say(ch, 'Hey Chris, can you approve the Q1 budget?')
    sim.tick(30)
    assert sim.cards(ch) == []          # batch still open
    sim.say(ch, 'It is 40k total.', after_s=10)
    sim.tick(30)
    assert sim.cards(ch) == []          # second message extended the batch
    sim.tick(61)
    cards = sim.cards(ch)
    assert len(cards) == 1
    c = cards[0]
    assert c['state'] == 'open' and len(c['content']['message_ids']) == 2
    assert c['content']['asker'] == IDS.quiet_name
    assert c['content']['source']['open_url'].startswith('https://equistamp.slack.com/archives/' + ch)
    assert [p['card_id'] for p in sim.pushes('new')][-1] == c['id']


def test_no_ask_makes_no_card(sim):
    ch = sim.dm()
    sim.say(ch, 'FYI the deploy finished.')
    sim.tick(120)
    assert sim.cards(ch) == []
    assert sim.db.one('SELECT handled FROM messages WHERE conv_id LIKE ?', (f'%{ch}',))['handled'] == 1


def test_followup_joins_open_card_and_reframes(sim):
    ch = sim.dm()
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    (c,) = sim.cards(ch)
    sim.say(ch, 'Also, could you confirm by Friday?')
    sim.tick(120)
    (c2,) = sim.cards(ch)
    assert c2['id'] == c['id'] and c2['versions'] == 2
    assert len(c2['content']['message_ids']) == 2
    # at most one push per card per day: the card was just pushed as new, so the update is silent
    assert not any(p['card_id'] == c['id'] for p in sim.pushes('update'))
    sim.say(ch, 'Can you also look at the hiring plan?', after_s=86400)
    sim.tick(86400 + 120)
    assert any(p['card_id'] == c['id'] for p in sim.pushes('update'))


def test_resolved_followup_withdraws(sim):
    ch = sim.dm()
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    sim.say(ch, 'Never mind, all sorted.')
    sim.tick(120)
    (c,) = sim.cards(ch)
    assert c['state'] == 'withdrawn' and 'handled' in c['resolution']


def test_chris_reply_outside_app_decides(sim):
    ch = sim.dm()
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    mid = sim.chris_says(ch, 'Approved.')
    sim.tick(10)
    (c,) = sim.cards(ch)
    assert c['state'] == 'decided' and c['decided_by'].endswith(mid)


def test_after_decided_question_is_new_card_and_chatter_is_absorbed(sim):
    ch = sim.dm()
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    sim.chris_says(ch, 'Approved.')
    sim.tick(10)
    sim.say(ch, 'Thanks!')
    sim.tick(120)
    assert len(sim.cards(ch)) == 1
    sim.say(ch, 'One more: can you sign the vendor contract?')
    sim.tick(120)
    cards = sim.cards(ch)
    assert len(cards) == 2 and cards[1]['state'] == 'open' and cards[1]['from_card'] == cards[0]['id']


def test_dismissed_card_absorbs_followups_silently(sim):
    ch = sim.dm()
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    (c,) = sim.cards(ch)
    sim.actions.dismiss(c['id'])
    n = len(sim.pushes())
    sim.say(ch, 'Did you see this?')
    sim.tick(120)
    assert [x['state'] for x in sim.cards(ch)] == ['dismissed']
    assert len(sim.pushes()) == n


def test_group_chatter_without_mention_is_prefiltered(sim):
    ch = IDS.quiet_channel   # Chris hasn't posted there in the last 30 days of the export
    sim.say(ch, 'Can someone review the doc?', user=IDS.ea)
    log = sim.tick(120)
    acts = [e for e in log['pipeline'] if ch in e['conv']]
    if not sim.db.one("SELECT 1 FROM messages WHERE conv_id LIKE ? AND is_chris=1", (f'%{ch}',)):
        assert acts and acts[-1]['action'] == 'prefilter'
    sim.say(ch, 'Chris, can you review the doc?', user=IDS.ea)
    sim.tick(120)
    assert sim.cards(ch)


def test_frame_input_matches_eval_shape(sim):
    ch = sim.dm()
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    frame_calls = [c for c in sim.app.llm.calls if c['kind'] == 'frame']
    u = frame_calls[-1]['user']
    assert u.startswith('Current time (Chris reviewing): ')
    assert f'\nConversation: {IDS.quiet_name} (slack dm)\n' in u and '\nBURST:\n' in u


def test_card_content_actions_are_resolved(sim):
    ch = sim.dm()
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    (c,) = sim.cards(ch)
    left, right = c['content']['options']
    assert left['actions'][0]['target'] == {'type': 'slack', 'account': 'slack:equistamp', 'channel': ch,
                                            'thread_ts': None}
    assert right['actions'][0]['target']['user'] == IDS.ea   # the assistant, by first name
    json.dumps(c['content'])


@pytest.mark.no_data
def test_email_sender_display_name():
    from app.ingest import display_name
    assert display_name('Ann Lee <ann@x.com>') == 'Ann Lee'
    assert display_name('Pat Doe <<redacted>@example.com>') == 'Pat Doe'
    assert display_name('"Lee, Ann" <ann@x.com>') == 'Lee, Ann'
    assert display_name('ann@x.com') == 'ann@x.com'
