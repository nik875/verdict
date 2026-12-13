"""The second reader: a card is read back without its messages and revised once on what Chris couldn't follow."""
import copy

import pytest

from app import contract as C
from app.actions import ActionError
from app.pipeline import Pipeline, card_text
from app.ui import ui_card

CARD = {'type': 'general', 'title': 'Grant meeting', 'summary': 'She will meet both of them about a smaller grant.',
        'asker': 'Someone', 'deadline': None, 'deadline_quote': None,
        'options': [{'short': 'No', 'label': 'Say no.', 'actions': [{'verb': 'slack', 'to': 'x', 'text': 'No.'}]},
                    {'short': 'Yes', 'label': 'Say yes.', 'actions': [{'verb': 'slack', 'to': 'x', 'text': 'Yes.'}]}]}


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
