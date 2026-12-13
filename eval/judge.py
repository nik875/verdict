"""Judge each card (Sonnet only, to save credits): summary fact-check, real ask, distinct and plausible options,
and hit rate against what Chris actually did. Check the judge against human labels (review.py) before trusting it.
"""
import os, json
import corpus as K
import llm

HERE = os.path.dirname(os.path.abspath(__file__))
JUDGE_VERSION = 'card-judge-v1'
SYSTEM = open(os.path.join(HERE, 'judges', 'card.md')).read().replace('{ROSTER}', K.ROSTER)
OPT = {'type': 'object', 'additionalProperties': False,
       'required': ['plausible', 'hit', 'draft_match', 'invented_people', 'note'],
       'properties': {'plausible': {'type': 'boolean'}, 'hit': {'enum': ['same', 'partial', 'different', 'no_key']},
                      'draft_match': {'enum': ['yes', 'partly', 'no', 'na']},
                      'invented_people': {'type': 'array', 'items': {'type': 'string'}}, 'note': {'type': 'string'}}}
SCHEMA = {'type': 'object', 'additionalProperties': False,
          'required': ['claims', 'names_asker', 'states_ask', 'real_ask', 'distinct', 'options', 'critical_errors'],
          'properties': {
              'claims': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                                                    'required': ['claim', 'verdict', 'note'],
                                                    'properties': {'claim': {'type': 'string'},
                                                                   'verdict': {'enum': ['supported', 'unsupported', 'contradicted']},
                                                                   'note': {'type': 'string'}}}},
              'names_asker': {'type': 'boolean'}, 'states_ask': {'type': 'boolean'}, 'real_ask': {'type': 'boolean'},
              'distinct': {'type': 'boolean'},
              'options': {'type': 'array', 'items': OPT, 'minItems': 2, 'maxItems': 2},
              'critical_errors': {'type': 'array', 'items': {'type': 'string'}}}}


def answer_key(rec, events):
    """Chris's messages in the thread after the cutoff (up to 3 days), plus decisions recorded on matched gold events."""
    tid = K.BY_ID[rec['message_ids'][0]]['thread_id']
    start = rec['cutoff_ts'] or K.BY_ID[rec['message_ids'][-1]]['ts']
    later = [K.fmt(m, 600) for m in K.after_messages(tid, start) if m['id'] not in rec['message_ids']]
    decs = [f"- {e['event_id']}: {e['question']} → DECIDED: {e['decision']} (source: {e['decision_source']})" for e in events]
    return later, decs


def build_input(rec, events):
    vis = [K.BY_ID[i] for i in rec['message_ids']]
    later, decs = answer_key(rec, events)
    card = {k: rec['card'][k] for k in ('type', 'title', 'summary', 'asker', 'deadline', 'options')}
    parts = [f"Conversation: {rec['thread_title']} ({rec['source']})", 'PRIOR CONTEXT:']
    parts += K.prior_context(vis[0]['thread_id'], vis[0]['ts']) or ['(none)']
    parts += ['', 'BURST (what the card was built from):'] + [K.fmt(m) for m in vis]
    parts += ['', 'CARD:', json.dumps(card, indent=1), '', 'ANSWER KEY: Chris\'s later messages in this thread (≤3 days):']
    parts += later or ['(none)']
    parts += ['', 'ANSWER KEY: recorded decisions (machine-labelled, may be imperfect):'] + (decs or ['(none)'])
    return '\n'.join(parts)


def judge(rec, events, model='sonnet'):
    return llm.call(SYSTEM, build_input(rec, events), SCHEMA, model=model)
