"""The second reader: a card is read back without its messages and revised once on what Chris couldn't follow."""
import copy

import pytest

from app import contract as C
from app.actions import ActionError
from app.pipeline import Pipeline, card_text
from app.ui import ui_card

CARD = {'type': 'general', 'title': 'Grant meeting', 'summary': 'She will meet both of them about a smaller grant.',
        'asker': 'Someone', 'deadline': None, 'deadline_quote': None,
        'options': [{'short': 'No', 'label': 'Say no.', 'actions': [{'verb': 'calendar', 'to': 'me', 'text': 'No.'}]},
                    {'short': 'Yes', 'label': 'Say yes.', 'actions': [{'verb': 'calendar', 'to': 'me', 'text': 'Yes.'}]}]}


class Fake:
    def __init__(self, problems, revised):
        self.problems, self.revised, self.calls = problems, revised, []

    def call(self, system, user, schema, model='sonnet'):
        self.calls.append((system, user, model))
        if system == C.REVIEW_SYSTEM:
            return {'problems': self.problems}
        card = CARD if len(self.calls) == 1 else self.revised
        return {'is_ask': True, 'ask_reason': '', 'resolution': None, 'card': copy.deepcopy(card)}


def _msgs(sim):
    return sim.db.all('SELECT * FROM messages ORDER BY ts LIMIT 3')


def test_clear_card_is_not_revised(sim):
    llm = Fake([], None)
    out = Pipeline(sim.db, sim.app.conn, llm, None)._frame(_msgs(sim))
    assert out['card']['summary'] == CARD['summary']
    assert [m for _, _, m in llm.calls] == ['opus', 'sonnet']
    # the reader gets the card only: its text, never the conversation
    assert llm.calls[1][1] == card_text(CARD) and 'both of them' in llm.calls[1][1]


def test_unclear_card_is_revised_once_with_the_review_appended(sim):
    revised = dict(CARD, summary='Your grants lead will meet the two funders about a smaller grant.')
    llm = Fake([{'where': 'summary', 'issue': '"both of them" is never said', 'ask': 'Who are both of them?'}], revised)
    out = Pipeline(sim.db, sim.app.conn, llm, None)._frame(_msgs(sim))
    assert out['card']['summary'] == revised['summary'] and out['card']['review'][0]['ask'] == 'Who are both of them?'
    assert [m for _, _, m in llm.calls] == ['opus', 'sonnet', 'opus']
    first, again = llm.calls[0][1], llm.calls[2][1]
    assert again.startswith(first) and 'Who are both of them?' in again   # appended: the cached prefix is unchanged


def test_card_without_options(sim):
    card = next(c for c in sim.cards(state='open'))
    card['content']['options'] = []
    sim.db.x('UPDATE cards SET content=? WHERE id=?', (__import__('json').dumps(card['content']), card['id']))
    assert ui_card(sim.card(card['id']))['options'] is None
    with pytest.raises(ActionError) as e:
        sim.actions.decide(card['id'], 'right')
    assert e.value.status == 400


def test_card_withdrawn_while_open(sim):
    """An option on a card withdrawn meanwhile sends nothing and returns the card as it is now; voice still works."""
    card = next(c for c in sim.cards(state='open'))
    sim.db.x("UPDATE cards SET state='withdrawn', resolution='Abdul already booked it.' WHERE id=?", (card['id'],))
    for act in (lambda: sim.actions.decide(card['id'], 'right'),
                lambda: sim.actions.later(card['id'], '2026-12-31T15:00:00.000Z', 30)):
        with pytest.raises(ActionError) as e:
            act()
        assert e.value.status == 409
        d = e.value.detail['withdrawn']
        assert d['resolution'] == 'Abdul already booked it.' and d['options'] is None
    assert not sim.db.all("SELECT * FROM outbox WHERE decision_id IN (SELECT id FROM decisions WHERE card_id=?)",
                          (card['id'],))
    p = sim.actions.revise(card['id'], 'tell Abdul thanks')
    res = sim.actions.decide(card['id'], 'proposal', proposal_id=p['id'])
    assert sim.card(card['id'])['state'] == 'decided'
    sim.actions.undo(res['decision_id'])
    assert sim.card(card['id'])['state'] == 'withdrawn'   # back to how it was, not reopened


def test_model_slot():
    from app.ui import model_slot
    assert model_slot({'slot_start': '2026-12-10 12:00', 'slot_minutes': 30}) == {'day': '2026-12-10', 'm': 720, 'minutes': 30}
    assert model_slot({'slot_start': None, 'slot_minutes': None}) is None
    assert model_slot({'slot_start': 'noon', 'slot_minutes': 30}) is None
    assert model_slot({'slot_start': '2026-12-10 25:00', 'slot_minutes': 30}) is None


class Seq:
    """Answers the writer with each card in turn; the reviewer finds nothing."""
    def __init__(self, cards):
        self.cards, self.calls = list(cards), []

    def call(self, system, user, schema, model='sonnet'):
        self.calls.append((system, user, model))
        if system == C.REVIEW_SYSTEM:
            return {'problems': []}
        return {'is_ask': True, 'ask_reason': '', 'resolution': None, 'card': copy.deepcopy(self.cards.pop(0))}


def test_long_summary_is_sent_back_until_it_fits(sim):
    long = dict(CARD, summary='x' * (C.SUMMARY_MAX + 1))
    short = dict(CARD, summary='Short enough.')
    llm = Seq([long, long, short])
    out = Pipeline(sim.db, sim.app.conn, llm, None)._frame(_msgs(sim))
    assert out['card']['summary'] == 'Short enough.'
    writes = [u for s, u, _ in llm.calls if s == C.FRAME_SYSTEM]
    assert len(writes) == 3 and writes[1].startswith(writes[0]) and writes[2].startswith(writes[1])
    assert f'{C.SUMMARY_MAX + 1} characters' in writes[1]


def test_summary_still_long_after_the_tries_is_kept_whole(sim):
    long = dict(CARD, summary='y' * (C.SUMMARY_MAX + 5))
    llm = Seq([long] * 5)
    out = Pipeline(sim.db, sim.app.conn, llm, None)._frame(_msgs(sim))
    assert out['card']['summary'] == long['summary']   # never cut
    assert sum(s == C.FRAME_SYSTEM for s, _, _ in llm.calls) == 3


def test_ask_answers_from_the_card_messages(sim):
    """The "?" chat: a question about a card goes to the model with the card, its messages and the chat so far."""
    from app.stubs.llm_stub import StubLLM
    cid = next(c for c in sim.cards(state='open'))['id']
    llm = sim.actions.llm = StubLLM()
    sim.actions.ask(cid, 'What is this about?')
    out = sim.actions.ask(cid, 'Who is she?')
    assert out['answer'].startswith('stub:') and out['act'] is False
    user = llm.calls[-1]['user']
    assert 'CARD:' in user and 'THIS CONVERSATION:' in user and 'QUESTION:\nWho is she?' in user
    assert "Chris: What is this about?\nYou: stub: the messages don't say (What is this about?)" in user


def test_send_to_someone_unknown_is_sent_back_with_the_reason(sim):
    """A suggestion that would show "Can't find X" is invalid: back to the writer with why; still bad, no options."""
    bad = copy.deepcopy(CARD)
    bad['options'][0]['actions'] = [{'verb': 'slack', 'to': 'Nobody Atall', 'text': 'Hi.'}]
    llm = Seq([bad, CARD])
    out = Pipeline(sim.db, sim.app.conn, llm, None)._frame(_msgs(sim))
    assert out['card']['options'] == CARD['options']
    writes = [u for s, u, _ in llm.calls if s == C.FRAME_SYSTEM]
    assert "Can't find Nobody Atall on Slack" in writes[1]

    llm = Seq([bad] * 5)
    out = Pipeline(sim.db, sim.app.conn, llm, None)._frame(_msgs(sim))
    assert out['card']['options'] == []


def test_blank_for_chris_to_fill_is_sent_back(sim):
    """Only [time] (filled by the time picker) may be left blank; anything else goes back to the writer."""
    bad = copy.deepcopy(CARD)
    bad['options'][1]['actions'] = [{'verb': 'calendar', 'to': 'me', 'text': 'Here it is: [attach utility bill]'}]
    ok = copy.deepcopy(CARD)
    ok['options'][1]['actions'] = [{'verb': 'calendar', 'to': 'me', 'text': 'Will send it [time].'}]
    llm = Seq([bad, ok])
    out = Pipeline(sim.db, sim.app.conn, llm, None)._frame(_msgs(sim))
    assert out['card']['options'] == ok['options']
    writes = [u for s, u, _ in llm.calls if s == C.FRAME_SYSTEM]
    assert len(writes) == 2 and '[attach utility bill] for Chris to fill in' in writes[1]
