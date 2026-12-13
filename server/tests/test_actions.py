"""Deciding, undo, sends, the read rule, voice proposals, Later, failures."""
import datetime as D

import pytest

from app.actions import SLACK_TAG, TAG, ActionError
from app.timeutil import iso, parse

from conftest import EQ, IDS, first


def _ask(sim, text='Can you approve the Q1 budget?'):
    ch = sim.dm()
    sim.say(ch, text)
    sim.tick(120)
    (c,) = sim.cards(ch)
    return ch, c


def _posted(sim, account=EQ):
    return sim.app.slack[account].posted


def test_decide_waits_for_undo_window_then_sends_with_tag(sim):
    ch, c = _ask(sim)
    r = sim.actions.decide(c['id'], 'left')
    assert sim.card(c['id'])['state'] == 'decided'
    sim.tick(2)
    assert _posted(sim) == []
    sim.tick(4)
    (m,) = _posted(sim)
    assert m.channel == ch and m.text == f'Yes, go ahead.\n{SLACK_TAG}'
    assert sim.db.one('SELECT status FROM decisions WHERE id=?', (r['decision_id'],))['status'] == 'done'


def test_undo_cancels_and_reopens(sim):
    ch, c = _ask(sim)
    r = sim.actions.decide(c['id'], 'left')
    sim.actions.undo(r['decision_id'])
    assert sim.card(c['id'])['state'] == 'open'
    sim.tick(30)
    assert _posted(sim) == []
    with pytest.raises(ActionError):
        sim.actions.undo(r['decision_id'])


def test_undo_too_late(sim):
    ch, c = _ask(sim)
    r = sim.actions.decide(c['id'], 'left')
    sim.tick(10)
    with pytest.raises(ActionError) as e:
        sim.actions.undo(r['decision_id'])
    assert e.value.status == 409


def test_decide_twice_is_conflict(sim):
    ch, c = _ask(sim)
    sim.actions.decide(c['id'], 'left')
    with pytest.raises(ActionError) as e:
        sim.actions.decide(c['id'], 'right')
    assert e.value.status == 409


def test_app_send_is_not_chris_replying_himself(sim):
    """The app's own message comes back through the event feed; it must be flagged and not decide a newer card."""
    ch, c = _ask(sim)
    sim.actions.decide(c['id'], 'left')
    sim.tick(6)
    sim.say(ch, 'Great. And can you sign the contract?', after_s=1)
    sim.tick(120)
    cards = sim.cards(ch)
    assert len(cards) == 2 and cards[1]['state'] == 'open'
    own = sim.db.one('SELECT * FROM messages WHERE conv_id LIKE ? AND is_chris=1', (f'%{ch}',))
    assert own['app_sent'] == 1


def test_handoff_sends_two_messages(sim):
    ch, c = _ask(sim)
    sim.actions.decide(c['id'], 'right')
    sim.tick(6)
    posted = _posted(sim)
    assert {m.channel for m in posted} == {IDS.ea_dm, ch}   # the assistant's DM and the asker
    assert all(m.text.endswith(SLACK_TAG) for m in posted)


def test_read_cursor_marks_after_send(sim):
    ch, c = _ask(sim)
    sim.actions.decide(c['id'], 'left')
    sim.tick(6)
    s = sim.app.slack[EQ]
    newest = sim.db.one('SELECT ref FROM messages WHERE conv_id LIKE ? AND is_chris=0 ORDER BY ts DESC', (f'%{ch}',))
    import json
    assert s.last_read.get(ch) == json.loads(newest['ref'])['ts']


def test_read_cursor_not_moved_past_unpresented_message(sim):
    """Slack's cursor marks everything before it read. An FYI Chris never saw on a card sits under the cursor, so the
    cursor must not move; Gmail-style per-message marking doesn't apply to Slack."""
    ch = sim.dm()
    sim.say(ch, 'FYI the deploy finished.')
    sim.tick(120)
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    (c,) = sim.cards(ch)
    sim.actions.decide(c['id'], 'left')
    sim.tick(6)
    assert len(_posted(sim)) == 1
    assert sim.app.slack[EQ].last_read.get(ch) is None
    assert not sim.db.one('SELECT 1 FROM read_cursors WHERE conv_id LIKE ?', (f'%{ch}',))


def test_placeholder_must_be_filled(sim):
    ch, c = _ask(sim, 'When can you meet next week?')
    with pytest.raises(ActionError) as e:
        sim.actions.decide(c['id'], 'left')
    assert e.value.status == 422 and e.value.detail['unfilled'] == ['[time]']
    sim.actions.decide(c['id'], 'left', fills={'[time]': 'Tuesday 2pm'})
    sim.tick(6)
    assert _posted(sim)[0].text.startswith('Yes, Tuesday 2pm works.')


def test_blocked_action_refused(sim):
    ch, c = _ask(sim)
    content = c['content']
    content['options'][0]['actions'] = [{'verb': 'whatsapp', 'to': first(IDS.quiet_name), 'text': 'hi'}]
    import json
    sim.db.x('UPDATE cards SET content=? WHERE id=?', (json.dumps(content), c['id']))
    with pytest.raises(ActionError) as e:
        sim.actions.decide(c['id'], 'left')
    assert e.value.status == 409 and "isn't connected" in e.value.detail['blocked'][0]
    assert sim.card(c['id'])['state'] == 'open'


def test_dismiss_mutes_for_a_week(sim):
    ch, c = _ask(sim)
    sim.actions.dismiss(c['id'])
    c2 = sim.card(c['id'])
    assert c2['state'] == 'dismissed'
    assert parse(c2['muted_until']) - sim.now == D.timedelta(days=7)


def test_voice_revise_then_decide_proposal(sim):
    ch, c = _ask(sim)
    q = first(IDS.quiet_name)
    p = sim.actions.revise(c['id'], f'um tell {IDS.ea_name} to send {q} the budget sheet')
    assert p['actions'][0]['who'] == IDS.ea_name and p['actions'][0]['target']['user'] == IDS.ea
    voice = [x for x in sim.app.llm.calls if x['kind'] == 'voice'][-1]['user']
    assert f'Asker: {IDS.quiet_name}' in voice and 'TRANSCRIPT:' in voice and 'CONVERSATION:' in voice
    sim.actions.decide(c['id'], 'proposal', proposal_id=p['id'])
    sim.tick(6)
    (m,) = _posted(sim)
    assert m.channel == IDS.ea_dm and m.text.startswith(f'To send {q} the budget sheet')


def test_voice_reply_goes_to_asker(sim):
    ch, c = _ask(sim)
    p = sim.actions.revise(c['id'], 'sounds good, ship it', base='left')
    assert p['actions'][0]['target']['channel'] == ch
    voice = [x for x in sim.app.llm.calls if x['kind'] == 'voice'][-1]['user']
    assert 'Chris is changing this option' in voice


def test_voice_do_nothing_has_no_actions(sim):
    ch, c = _ask(sim)
    p = sim.actions.revise(c['id'], "I'll handle it")
    assert p['actions'] == []
    sim.actions.decide(c['id'], 'proposal', proposal_id=p['id'])
    sim.tick(6)
    assert _posted(sim) == [] and sim.card(c['id'])['state'] == 'decided'


def test_later_blocks_calendar_and_resurfaces(sim):
    ch, c = _ask(sim)
    start = sim.now + D.timedelta(hours=2)
    sim.actions.later(c['id'], iso(start), 30, ack=True, ack_text='Will look at this this afternoon.')
    sim.tick(1)
    g = sim.app.google
    (ev,) = g.app_events.values()
    assert ev['summary'].startswith('◆ Decide: ')
    assert ev['extendedProperties']['private'] == {'source': 'decision-app', 'card_id': c['id']}
    assert f"card {c['id']}" in ev['description']
    assert sim.card(c['id'])['later_event_id'] == ev['id']
    (m,) = _posted(sim)
    assert m.text.startswith('Will look at this')
    assert sim.app.slack[EQ].last_read.get(ch) is None   # Later leaves messages unread
    # a follow-up meanwhile is absorbed and flags a re-frame
    sim.say(ch, 'Also need the vendor contract signed?', after_s=60)
    sim.tick(200)
    assert sim.card(c['id'])['state'] == 'later' and sim.card(c['id'])['needs_reframe'] == 1
    sim.app.clock.set(start)
    sim.tick(1)
    c2 = sim.card(c['id'])
    assert c2['state'] == 'open' and c2['versions'] == 2 and c2['needs_reframe'] == 0
    assert sim.pushes('resurface')[-1]['card_id'] == c['id']


def test_later_rejects_past(sim):
    ch, c = _ask(sim)
    with pytest.raises(ActionError):
        sim.actions.later(c['id'], iso(sim.now - D.timedelta(hours=1)), 30)


def test_failed_send_reopens_card_and_retry_works(sim):
    ch, c = _ask(sim)
    s = sim.app.slack[EQ]
    real = s._chat_postMessage
    s._chat_postMessage = lambda **p: {'ok': False, 'error': 'ratelimited'}
    r = sim.actions.decide(c['id'], 'left')
    sim.tick(6)
    c2 = sim.card(c['id'])
    assert c2['state'] == 'open' and 'ratelimited' in c2['content']['error']
    assert sim.pushes('failed')[-1]['card_id'] == c['id']
    s._chat_postMessage = real
    sim.actions.retry(r['decision_id'])
    sim.tick(1)
    assert sim.card(c['id'])['state'] == 'decided' and 'error' not in sim.card(c['id'])['content']
    assert len(_posted(sim)) == 1


def test_email_card_reply_and_read(sim):
    """Run to an email ask in the real data, decide it, and check Gmail got a threaded reply and UNREAD was removed."""
    app = sim.app
    for _ in range(48):
        sim.tick(1800)
        cards = [x for x in sim.cards(state='open') if x['content']['source']['platform'] == 'Email']
        if cards:
            break
    assert cards, 'expected an email card within a day'
    c = cards[0]
    sim.actions.decide(c['id'], 'left')
    sim.tick(6)
    (sent,) = app.google.sent
    assert sent.thread_id == c['conv_id'].split(':', 1)[1] and sent.snippet.endswith(TAG)
    gid = c['content']['message_ids'][-1].split(':', 1)[1]
    assert 'UNREAD' not in app.google.gmail_get(gid)['labelIds']


def test_schedule_option_books_the_picked_slot(sim):
    """An option with a calendar action goes in the slot Chris picked on the scheduling screen; [time] comes filled."""
    import json
    ch, c = _ask(sim, 'Can we get on a call this week?')
    content = sim.card(c['id'])['content']
    who = content['asker']
    content['options'][1]['actions'] = [{'verb': 'calendar', 'to': 'Chris', 'text': f'Call with {who}'},
                                        {'verb': 'slack', 'to': who, 'text': 'Happy to talk. Does [time] work?'}]
    sim.db.x('UPDATE cards SET content=? WHERE id=?', (json.dumps(content), c['id']))
    start = sim.now + D.timedelta(days=1)
    with pytest.raises(ActionError):   # the time is a blank until the screen fills it
        sim.actions.decide(c['id'], 'right')
    with pytest.raises(ActionError):
        sim.actions.decide(c['id'], 'right', fills={'[time]': 'then'},
                           slot={'start': iso(sim.now - D.timedelta(hours=1)), 'minutes': 30})
    r = sim.actions.decide(c['id'], 'right', fills={'[time]': 'Friday at 11:30 AM CT'},
                           slot={'start': iso(start), 'minutes': 30})
    assert r['actions'][0]['start'] == iso(start)
    sim.tick(6)
    (ev,) = sim.app.google.app_events.values()
    assert ev['summary'] == f'◆ Call with {who}'
    assert parse(ev['start']['dateTime']) == parse(iso(start))
    assert parse(ev['end']['dateTime']) - parse(ev['start']['dateTime']) == D.timedelta(minutes=30)
    (m,) = _posted(sim)
    assert m.text.startswith('Happy to talk. Does Friday at 11:30 AM CT work?')


def test_tag_links_verdict_on_each_platform():
    from app.actions import email_html, slack_text, with_tag
    t = with_tag('Fine by me <3')
    assert t == 'Fine by me <3\n— Sent by Verdict AI Assistant'
    assert slack_text(t) == 'Fine by me <3\n— Sent by <https://verdict.kalidasu.com|Verdict> AI Assistant'
    assert email_html(t) == ('<div>Fine by me &lt;3<br>\n— Sent by <a href="https://verdict.kalidasu.com">Verdict</a>'
                             ' AI Assistant</div>')
    assert slack_text('untagged') == 'untagged'


def test_bot_mode_hands_dm_replies_to_chris(sim):
    """SLACK_SEND=bot: a reply in a DM can't come from the bot, so the decision hands it back with a link to the
    conversation and nothing is posted."""
    ch, c = _ask(sim)
    sa = sim.engine.conn.slack[EQ]
    class Bot:   # it says who it is, and nothing may be sent through it
        def call(self, method, **p):
            assert method == 'auth.test', f'the bot was asked to {method}'
            return {'ok': True, 'user_id': 'UVERDICTBOT'}
    sa.bot = Bot()
    r = sim.actions.decide(c['id'], 'left')
    (a,) = r['actions']
    assert a['handoff'] == f'https://{sa.domain}.slack.com/archives/{ch}' and a['what'] == 'Yes, go ahead.'
    sim.tick(10)
    assert _posted(sim) == []
    assert sim.db.one('SELECT status FROM outbox WHERE decision_id=?', (r['decision_id'],))['status'] == 'handoff'
    assert sim.db.one('SELECT status FROM decisions WHERE id=?', (r['decision_id'],))['status'] == 'done'
