"""Whose app it is. The prompts (eval/pipeline/*.md) and the model inputs were written for Chris; an account whose
owner entered their own name at setup gets them rewritten for that name: the asks that count are the ones for *them*,
cards address them, drafts are written as them. Chris's facts (his company, his expertise, his team's roster) are
dropped. An account with no name, or named Chris, gets the prompts unchanged.

Only the app's own wording is rewritten, never the messages people sent: in the model input, only the fixed labels
the input builders write (pipeline.frame_input, card_text, route_input, actions.voice_input, ask_input).
"""
from __future__ import annotations

import re

from . import contract as C

# Chris's facts in the prompts -> what's true of anyone
FACTS = [
    ('Chris Canal, the CEO of EquiStamp', 'Chris'),
    ('Chris is the CEO of EquiStamp and an AI safety expert: never explain AI, ML or safety terms to him.',
     'Explain only what a busy professional outside the field would need explained.'),
    ('**Chris is an AI safety expert.**', '**Chris knows his own field.**'),
    ('Chris is an AI safety expert who runs an AI evaluation', 'Chris knows the field his work is in, an'),
    ('a CEO in Chris\'s position', 'someone in Chris\'s position'),
    ('his own company (EquiStamp)', 'his own company'),
]
# the input builders' labels that name Chris (pipeline.py, actions.py)
LABELS = ['Current time (Chris reviewing)', "from Chris's message history", 'already shown to Chris',
          'Chris says or types', 'PEOPLE CHRIS KNOWS WELL', 'with Chris writing too', 'Chris replied:',
          'Chris is changing', 'Chris (instruction):', '\nChris: ']


def roster(name: str) -> str:
    return (f'{name} is the person this app works for. Nothing more is known about their job or team: use only the '
            f'names and roles that appear in the messages. A message is for {name} when it is addressed to them (by '
            f'name, an @-mention, a DM or an email to them) or clearly needs their answer.')


def personal(text: str, name: str, system: bool) -> str:
    if system:
        text = text.replace(C.ROSTER, roster(name))
        for a, b in FACTS:
            text = text.replace(a, b)
        text = text.replace('CHRIS KNOWS', name.upper() + ' KNOWS')
        return re.sub(r'\bChris\b', name, text)
    for label in LABELS:
        if label in text:
            text = text.replace(label, label.replace('Chris', name).replace('CHRIS', name.upper()))
    return text


class Personal:
    """The model client, with the prompts rewritten for the account's owner (`name()`, read on every call)."""

    def __init__(self, llm, name):
        self.llm, self.name = llm, name

    def call(self, system: str, user: str, schema: dict, model: str = 'sonnet') -> dict:
        n = (self.name() or '').strip()
        if n and n.lower() != 'chris':
            system, user = personal(system, n, True), personal(user, n, False)
        return self.llm.call(system, user, schema, model=model)

    def __getattr__(self, k):   # stats, hits and the rest come from the real client
        return getattr(self.llm, k)
