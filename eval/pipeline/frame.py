"""Pipeline v0: one Sonnet call per eligible burst. It decides whether there's an ask and, if so, builds the card.

The output card follows APP-SPEC.md. Code, not the model, attaches message_ids (exactly the messages shown) and the
cutoff, so read-state handling and eval matching never depend on the model.
"""
import os, json, hashlib
import corpus as K
import llm

HERE = os.path.dirname(os.path.abspath(__file__))
PROMPT_VERSION = 'frame-v12'
SYSTEM = open(os.path.join(HERE, 'frame.md')).read().replace('{ROSTER}', K.ROSTER)

VERBS = ['slack', 'discord', 'whatsapp', 'linkedin', 'x', 'email', 'calendar']
TYPES = ['reroute', 'schedule', 'press', 'access', 'money', 'outreach', 'intro', 'general']
ACTION = {'type': 'object', 'additionalProperties': False, 'required': ['verb', 'to', 'text'],
          'properties': {'verb': {'enum': VERBS}, 'to': {'type': 'string'}, 'text': {'type': 'string'}}}
OPTION = {'type': 'object', 'additionalProperties': False, 'required': ['short', 'label', 'actions'],
          'properties': {'short': {'type': 'string'}, 'label': {'type': 'string'},
                         'actions': {'type': 'array', 'items': ACTION, 'minItems': 1}}}
CARD = {'type': 'object', 'additionalProperties': False,
        'required': ['type', 'title', 'summary', 'asker', 'deadline', 'deadline_quote', 'options', 'slot_start',
                     'slot_minutes'],
        'properties': {'type': {'enum': TYPES}, 'title': {'type': 'string'}, 'summary': {'type': 'string'},
                       'asker': {'type': 'string'}, 'deadline': {'type': ['string', 'null']},
                       'deadline_quote': {'type': ['string', 'null']},
                       'options': {'type': 'array', 'items': OPTION, 'minItems': 0, 'maxItems': 2},
                       'slot_start': {'type': ['string', 'null']}, 'slot_minutes': {'type': ['integer', 'null']}}}
# The second reader: a model that sees only the card (never the messages) and lists what Chris couldn't follow.
REVIEW_SYSTEM = open(os.path.join(HERE, 'review.md')).read()
REVIEW_SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['problems'],
                 'properties': {'problems': {'type': 'array', 'items': {
                     'type': 'object', 'additionalProperties': False, 'required': ['where', 'issue', 'ask'],
                     'properties': {'where': {'type': 'string'}, 'issue': {'type': 'string'},
                                    'ask': {'type': 'string'}}}}}}
# After the review the framer gets its own input again, with its draft and the review appended (so the prompt cache
# still covers everything before them), and writes the final card.
REVISE_NOTE = ("\n\nYOUR DRAFT CARD:\n{draft}\n\nREVIEW: a reader who saw only this card (as Chris will) couldn't follow:\n"
               "{problems}\n\nWrite the card again. Fix each point in a few words (say who or what it is), or drop the "
               "reference if the decision doesn't need it. The card rules still hold: the summary stays two short "
               "sentences, facts come only from the messages, and the options stay as they were unless a point is "
               "about them. Don't add detail the review didn't ask for. The reader hasn't seen the messages and can be "
               "wrong: skip a point the card rules say to leave alone (AI terms Chris knows, his own team, a placeholder "
               "he fills in), and never invent a fact, a name or a title to answer one; if the messages don't say, leave "
               "it as it is.")
# The summary must fit at a glance: at most a tweet. A longer one goes back to the writer with this note (appended, like
# the review, so the cached prefix holds) until it fits or the tries run out; it is never cut.
SUMMARY_MAX = 280
FIX_NOTE = ("\n\nYOUR CARD:\n{draft}\n\nThis card can't be shown yet. {notes} Write the card again with that fixed; "
            "everything else stays as it was.")
SHORTEN_NOTE = ("The summary is {n} characters; the limit is {max}. Cut it to at most {max}: drop background and process "
                "first, keep who wants what and the fact he needs to decide. Never cut a sentence off.")
# A suggested send the app can't deliver (a person or chat it can't find, a service not connected) makes the option
# invalid: it goes back with the reason. Still invalid after the tries, the card shows no options.
BLOCKED_NOTE = ("These suggested sends can't go:\n{problems}\nUse the exact name of a person or chat from the "
                "conversation or the roster, or another connected way to reach them. Write every send complete: the "
                "only blank allowed is [time]. If no option can work without one, give no options.")

SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['is_ask', 'ask_reason', 'resolution', 'card'],
          'properties': {'is_ask': {'type': 'boolean'}, 'ask_reason': {'type': 'string'},
                         'resolution': {'type': ['string', 'null']},
                         'card': {'anyOf': [CARD, {'type': 'null'}]}}}


def build_input(visible):
    m0, last = visible[0], visible[-1]
    src = 'email' if m0['source'] == 'email' else f"{m0['source']} {m0['thread_type']}"
    parts = [f"Current time (Chris reviewing): {last['ts_local'][:16].replace('T', ' ')} Central",
             f"Conversation: {m0['thread_title']} ({src})"]
    prior = K.prior_context(m0['thread_id'], m0['ts'])
    if prior: parts += ['', 'PRIOR MESSAGES IN THIS THREAD (context only):'] + prior
    parts += ['', 'BURST:'] + [K.fmt(m) for m in visible]
    return '\n'.join(parts)


def frame_burst(key, seg, model='sonnet'):
    visible, after = seg
    m0 = visible[0]
    rec = {'burst_key': key, 'day': m0['day'], 'thread_title': m0['thread_title'], 'source': m0['source'],
           'thread_type': m0['thread_type'], 'message_ids': [m['id'] for m in visible],
           'cutoff_ts': after[0]['ts'] if after else None, 'prompt_version': PROMPT_VERSION, 'model': model}
    if not K.eligible(visible):
        return dict(rec, eligible=False, is_ask=False, card=None)
    out = llm.call(SYSTEM, build_input(visible), SCHEMA, model=model)
    card = out.get('card') if out.get('is_ask') else None
    if card:
        card['card_id'] = f"{m0['day']}-{hashlib.sha1(key.encode()).hexdigest()[:6]}"
        card['message_ids'] = rec['message_ids']
        card['source_ui'] = {'ch': m0['source'], 'label': m0['thread_title'],
                             'from': card.get('asker'), 'time': visible[-1]['ts_local'][11:16]}
    return dict(rec, eligible=True, is_ask=bool(out.get('is_ask')), ask_reason=out.get('ask_reason'), card=card)


def run_day(day, model='sonnet', workers=6):
    segs = K.segments_for_day(day)
    keys = sorted(segs)
    res = llm.pmap(lambda k: frame_burst(k, segs[k], model), keys, workers)
    out = []
    for k, r in zip(keys, res):
        out.append(r if not isinstance(r, Exception) else {'burst_key': k, 'day': day, 'error': str(r)})
    return out
