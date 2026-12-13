"""The model contract (prompts, JSON schemas, version tags), loaded from the eval's own source files so what the eval
measures is exactly what the app ships.

The eval modules can't simply be imported: `eval/corpus.py` loads the whole historical export at import time, and the
production server won't have it. So this parses those files and evaluates only their top-level constant assignments
(the roster file's path, prompt text, schemas), in a namespace where `K.ROSTER` is the roster. Nothing else from them runs.
"""
from __future__ import annotations

import ast
import os
import types

EVAL = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'eval')


def _constants(path: str, names: set[str], ns: dict) -> dict:
    tree = ast.parse(open(path).read(), path)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets):
            exec(compile(ast.Module([node], []), path, 'exec'), ns)
    missing = names - ns.keys()
    if missing:
        raise RuntimeError(f'contract: {sorted(missing)} not found in {path}')
    return ns


def _load():
    # The roster comes from the gitignored private/roster.md (generic placeholder without it), as in the eval.
    co_path = os.path.join(EVAL, 'corpus.py')
    corpus = _constants(co_path, {'ROOT', 'ROSTER_FILE', 'ROSTER'}, {'os': os, '__file__': co_path})
    if os.environ.get('HACKATHON_PRIVATE'):
        tree = ast.parse(open(co_path).read(), co_path)
        node = next(n for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == 'ROSTER')
        corpus['ROSTER_FILE'] = os.path.join(os.environ['HACKATHON_PRIVATE'], 'roster.md')
        exec(compile(ast.Module([node], []), co_path, 'exec'), corpus)
    K = types.SimpleNamespace(ROSTER=corpus['ROSTER'])
    fr_path = os.path.join(EVAL, 'pipeline', 'frame.py')
    frame = _constants(fr_path, {'HERE', 'PROMPT_VERSION', 'SYSTEM', 'VERBS', 'TYPES', 'ACTION', 'OPTION', 'CARD',
                                 'SCHEMA', 'REVIEW_SYSTEM', 'REVIEW_SCHEMA', 'REVISE_NOTE',
                                 'SUMMARY_MAX', 'SHORTEN_NOTE', 'FIX_NOTE', 'BLOCKED_NOTE'},
                       {'os': os, 'K': K, '__file__': fr_path})
    st_path = os.path.join(EVAL, 'stream.py')
    stream = _constants(st_path, {'HERE', 'ROUTE_VERSION', 'ROUTE_SYSTEM', 'ROUTE_SCHEMA'},
                        {'os': os, 'K': K, '__file__': st_path})
    vo_path = os.path.join(EVAL, 'voiceval.py')
    voice = _constants(vo_path, {'HERE', 'VOICE_SYSTEM', 'ACTION', 'VOICE_SCHEMA'},
                       {'os': os, 'K': K, '__file__': vo_path})
    return corpus, frame, stream, voice


_corpus, _frame, _stream, _voice = _load()
ROSTER = _corpus['ROSTER']
FRAME_VERSION, FRAME_SYSTEM, FRAME_SCHEMA = _frame['PROMPT_VERSION'], _frame['SYSTEM'], _frame['SCHEMA']
REVIEW_SYSTEM, REVIEW_SCHEMA, REVISE_NOTE = _frame['REVIEW_SYSTEM'], _frame['REVIEW_SCHEMA'], _frame['REVISE_NOTE']
SUMMARY_MAX, SHORTEN_NOTE, FIX_NOTE, BLOCKED_NOTE = (_frame[k] for k in ('SUMMARY_MAX', 'SHORTEN_NOTE', 'FIX_NOTE', 'BLOCKED_NOTE'))
ROUTE_VERSION, ROUTE_SYSTEM, ROUTE_SCHEMA = _stream['ROUTE_VERSION'], _stream['ROUTE_SYSTEM'], _stream['ROUTE_SCHEMA']
VOICE_SYSTEM, VOICE_SCHEMA = _voice['VOICE_SYSTEM'], _voice['VOICE_SCHEMA']
# the "?" chat: questions about a card, answered from its messages
ASK_SYSTEM = open(os.path.join(EVAL, 'pipeline', 'ask.md')).read().replace('{ROSTER}', ROSTER)
# act: his message is an instruction, drafted exactly as if he'd said it on the card's mic (answer is then empty)
ASK_SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['act', 'answer'],
              'properties': {'act': {'type': 'boolean'}, 'answer': {'type': 'string'}}}
