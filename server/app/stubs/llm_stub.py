"""A deterministic stand-in for the model calls (route, frame, voice). It returns outputs that match each step's JSON
schema, built from simple rules over the same prompt text the real model would get, so the whole app can be tested
end to end without spending anything. It is not meant to be good, only predictable:

- frame: an inbound line with a question mark or a request phrase is an ask. "never mind" / "all sorted" /
  "handled" in the newest line, on a re-frame, withdraws the card. A "when" question gets a [time]
  placeholder.
- route: new messages join the newest open card in the conversation; otherwise the newest card of any state (a
  question on a decided card needs a new decision); otherwise none.
- ask (the "?" chat): a message starting with an instruction verb ("tell", "send", "reply", ...) is an act; anything
  else gets a canned answer.
- voice: "tell/ask <Name> ..." messages that person on Slack; anything else replies to the asker. "do nothing" or
  "I'll handle it" gives no actions.
"""
from __future__ import annotations

import re

from ..identity import assistant, roster

ASK = re.compile(r'\?|\b(can you|could you|please|approve|need you|let me know|thoughts|okay to|ok to)\b', re.I)
RESOLVED = re.compile(r'\b(never ?mind|all sorted|handled it|it\'?s handled|no longer needed|resolved)\b', re.I)
LINE = re.compile(r'^\[(?P<id>[^\]]+)\] (?P<when>\S+ \S+) (?P<who>[^:]+): (?P<body>.*)$')
DO = re.compile(r'(tell|ask|send|reply|say|go with|decline|accept|schedule|block|do nothing|i\'?ll handle it)\b', re.I)
FILLER = re.compile(r'\b(um+|uh+|like|yeah so|you know)\b[,]?\s*', re.I)


def _hand_off(asker: str, chat: str, verb: str, reply_to: str) -> dict:
    """The second option: hand it to the assistant on the roster, or ask for details when there's no roster."""
    ea = assistant()
    if not ea:
        return {'short': 'Ask for details', 'label': f'Ask {_first(asker)} for more detail first.',
                'actions': [{'verb': verb, 'to': reply_to, 'text': 'Can you send me a bit more detail?'}]}
    return {'short': f'Hand to {ea}', 'label': f'Ask {ea} to handle it and tell {_first(asker)}.',
            'actions': [{'verb': 'slack', 'to': ea, 'text': f"Can you handle {_first(asker)}'s request in {chat}?"},
                        {'verb': verb, 'to': reply_to, 'text': f'{ea} will take this.'}]}


def _section(text: str, header: str) -> list[str]:
    out, on = [], False
    for l in text.splitlines():
        if l.strip().endswith(':') and l.isupper() or l.startswith(('BURST:', 'NEW MESSAGES:', 'EARLIER MESSAGES',
                                                                         'PRIOR MESSAGES', 'RECENT CARDS', 'TRANSCRIPT:',
                                                                         'CONVERSATION:', 'CARD:', 'EXISTING CARD')):
            on = l.startswith(header)
            continue
        if on and l.strip():
            out.append(l)
    return out


def _lines(text: str, header: str):
    out = []
    for l in _section(text, header):
        m = LINE.match(l)
        if m: out.append(m.groupdict())
    return out


def _field(text: str, name: str) -> str | None:
    m = re.search(rf'^{name}: (.*)$', text, re.M)
    return m.group(1).strip() if m else None


def _first(name: str) -> str:
    return name.split()[0] if name else name


class StubLLM:
    def __init__(self):
        self.calls: list[dict] = []

    def call(self, system: str, user: str, schema: dict, model: str = 'sonnet') -> dict:
        props = schema.get('properties', {})
        kind = ('route' if 'match' in props else 'frame' if 'is_ask' in props else 'voice' if 'clarify' in props
                else 'review' if 'problems' in props else 'ask' if 'answer' in props else '?')
        self.calls.append({'kind': kind, 'model': model, 'user': user})
        if kind == 'route': return self._route(user)
        if kind == 'frame': return self._frame(user)
        if kind == 'voice': return self._voice(user)
        if kind == 'review': return {'problems': []}   # the stub's cards pass the second reader
        if kind == 'ask':
            q = user.rsplit('QUESTION:', 1)[-1].strip()
            if DO.match(q):
                return {'act': True, 'answer': ''}
            return {'act': False, 'answer': f'stub: the messages don\'t say ({q[:60]})'}
        raise ValueError('StubLLM: unknown schema')

    # ---- route ------------------------------------------------------------------------------------------------------
    def _route(self, user: str) -> dict:
        cards = re.findall(r'^- id=(\S+) opened=\S+ state=(\w+)', user, re.M)
        new = _lines(user, 'NEW MESSAGES')
        asks = any(ASK.search(m['body']) for m in new)
        opens = [c for c, s in cards if s == 'open']
        if opens:
            return {'match': opens[-1], 'needs_new_decision': False, 'reason': 'stub: newest open card'}
        if cards:
            return {'match': cards[-1][0], 'needs_new_decision': asks, 'reason': 'stub: newest card'}
        return {'match': 'none', 'needs_new_decision': False, 'reason': 'stub: no cards'}

    # ---- frame ------------------------------------------------------------------------------------------------------
    def _frame(self, user: str) -> dict:
        burst = _lines(user, 'BURST')
        inbound = [m for m in burst if m['who'] != 'CHRIS']
        conv = re.search(r'^Conversation: (.*) \((\S+)(?: (\S+))?\)$', user, re.M)
        chat, src, ttype = (conv.group(1), conv.group(2), conv.group(3)) if conv else ('the chat', 'slack', 'dm')
        existing = 'EXISTING CARD' in user
        if existing and burst and RESOLVED.search(burst[-1]['body']):
            who = burst[-1]['who']
            return {'is_ask': False, 'ask_reason': 'stub: resolved', 'card': None,
                    'resolution': f'{who} said it was handled: "{burst[-1]["body"][:80]}".'}
        asks = [m for m in inbound if ASK.search(m['body'])]
        if not asks:
            return {'is_ask': False, 'ask_reason': 'stub: no question or request', 'resolution': None, 'card': None}
        ask = asks[-1]
        asker = ask['who']
        verb = 'email' if src == 'email' else 'slack'
        reply_to = asker if (ttype == 'dm' or src == 'email') else chat
        where = 'directly' if ttype == 'dm' or src == 'email' else f'in {chat}'
        title = f'{_first(asker)} needs your answer'
        yes = 'Yes, [time] works.' if re.search(r'\bwhen\b', ask['body'], re.I) else 'Yes, go ahead.'
        card = {
            'type': 'general', 'title': title, 'asker': asker, 'deadline': None, 'deadline_quote': None,
            'summary': f'{asker} messaged you {where} and needs your answer. Decide whether to reply yourself or hand it off.',
            'options': [
                {'short': 'Say yes', 'label': f'Tell {_first(asker)} yes.',
                 'actions': [{'verb': verb, 'to': reply_to, 'text': yes}]},
                _hand_off(asker, chat, verb, reply_to),
            ]}
        return {'is_ask': True, 'ask_reason': 'stub: question or request', 'resolution': None, 'card': card}

    # ---- voice ------------------------------------------------------------------------------------------------------
    def _voice(self, user: str) -> dict:
        tr = ' '.join(_section(user, 'TRANSCRIPT')).strip()
        asker = _field(user, 'Asker') or 'the asker'
        verb = _field(user, 'Verb') or 'slack'
        chat = _field(user, 'Reply in') or asker
        clean = FILLER.sub('', tr).strip()
        if re.search(r"\b(do nothing|i'?ll handle it)\b", clean, re.I):
            return {'summary': 'Handle it yourself.', 'actions': [], 'clarify': None}
        m = re.search(r'\b(?:tell|ask) (\w+)\b,? ?(.*)', clean, re.I)
        if m and m.group(1).capitalize() in roster():
            name, rest = m.group(1).capitalize(), m.group(2).strip() or clean
            text = rest[0].upper() + rest[1:]
            return {'summary': f'Message {name}.', 'actions': [{'verb': 'slack', 'to': name, 'text': text}],
                    'clarify': None}
        text = clean[0].upper() + clean[1:] if clean else ''
        return {'summary': f'Reply to {_first(asker)}: {text[:60]}',
                'actions': [{'verb': verb, 'to': chat, 'text': text}] if text else [], 'clarify': None}
