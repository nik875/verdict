"""The shape the phone renders (decision-cards/app.js): cards, options and proposals as the deck draws them. Kept on the
server so the conversion is tested with everything else."""
from __future__ import annotations

import datetime as D

from .actions import placeholders
from .timeutil import CENTRAL, iso, local, parse

UI_CH = {'slack': 'slack', 'email': 'email', 'calendar': 'calendar', 'discord': 'discord', 'linkedin': 'linkedin'}
LATER_KIND = {'schedule': 'call'}


def _clock(dt: D.datetime) -> str:
    return local(dt).strftime('%-I:%M %p')


def _daym(dt: D.datetime) -> dict:
    lt = local(dt)
    return {'day': lt.strftime('%Y-%m-%d'), 'm': lt.hour * 60 + lt.minute}


def _deadline(s: str | None) -> dict | None:
    if not s:
        return None
    try:
        dt = D.datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is None:   # a bare date means end of that working day, Central
        dt = dt.replace(hour=dt.hour or 17, tzinfo=CENTRAL)
    return _daym(dt)


def ui_action(a: dict) -> dict:
    out = {'ch': UI_CH.get(a['verb'], 'slack'), 'who': a.get('who') or a.get('to'), 'what': a.get('text', '')}
    if a.get('blocked'):
        out['blocked'] = a['blocked']
    return out


def ui_option(o: dict) -> dict:
    acts = o['actions']
    return {'short': o['short'], 'title': o['label'], 'summary': '', 'actions': [ui_action(a) for a in acts],
            'placeholders': placeholders(acts), 'blocked': [a['blocked'] for a in acts if a.get('blocked')]}


def ui_proposal(p: dict) -> dict:
    acts = p['actions']
    return {'id': p['id'], 'title': p['summary'] or 'Your version', 'summary': p.get('clarify') or '',
            'transcript': p['transcript'], 'actions': [ui_action(a) for a in acts], 'placeholders': placeholders(acts),
            'blocked': [a['blocked'] for a in acts if a.get('blocked')], 'clarify': p.get('clarify')}


def ui_card(card: dict, scheduling: bool = True) -> dict:
    """scheduling=False (no calendar connected): a card framed with a calendar action offers no options, since one of
    them can't be carried out; Chris says or types what he wants instead."""
    c = card['content']
    src = c['source']
    ch = 'email' if src['platform'] == 'Email' else 'slack'
    label = 'Email' if ch == 'email' else ('Slack DM' if src.get('conv_type') == 'dm' else f"Slack · {src['chat']}")
    ask = parse(c.get('ask_ts') or card['opened_ts'])
    # none: Chris says or types his own answer; a withdrawn card suggests nothing, as nothing is left to answer
    opts = c['options'] if len(c.get('options') or []) == 2 and card['state'] != 'withdrawn' else None
    if opts and not scheduling and any(a.get('verb') == 'calendar' for o in opts for a in o['actions']):
        opts = None
    reply_to = c.get('asker') if src.get('conv_type') in ('dm', 'email') else src['chat']
    return {
        'id': card['id'], 'state': card['state'], 'version': card['versions'],
        'source': {'ch': ch, 'label': label, 'from': c.get('asker') or src['chat'], 'time': _clock(ask),
                   'open_url': src.get('open_url'), 'app_url': src.get('app_url')},
        'title': c['title'], 'summary': c['summary'], 'deadline_quote': c.get('deadline_quote'),
        'options': opts and {'left': ui_option(opts[0]), 'right': ui_option(opts[1])},
        'later': {'arrived': _daym(ask), 'kind': LATER_KIND.get(c.get('type'), 'decision'),
                  'deadline': _deadline(c.get('deadline')), 'ack': {'ch': ch, 'who': reply_to or 'them'}},
        'error': c.get('error'), 'failed_decision': c.get('failed_decision'),
        'resolution': card.get('resolution') if card['state'] == 'withdrawn' else None,
        'slot': model_slot(c),
    }


def model_slot(c: dict) -> dict | None:
    """The slot the framer chose for a request for Chris's time: {day, m, minutes}, local Central, or None."""
    try:
        day, hm = (c.get('slot_start') or '').strip()[:16].split(' ')
        h, m = map(int, hm.split(':'))
        D.date.fromisoformat(day)
        minutes = int(c.get('slot_minutes') or 30)
    except (ValueError, TypeError):
        return None
    return {'day': day, 'm': h * 60 + m, 'minutes': max(5, min(minutes, 240))} if 0 <= h < 24 and 0 <= m < 60 else None


def ui_calendar(google, start_day: str, days: int) -> dict:
    """Busy blocks per local day, in minutes from local midnight: {day: [{s, e, t}]}. Titles from events.list."""
    out = {}
    first = local(parse(start_day + 'T12:00:00.000Z')).replace(hour=0, minute=0, second=0, microsecond=0)
    for k in range(days):
        d0 = first + D.timedelta(days=k)
        d1 = d0 + D.timedelta(days=1)
        day = d0.strftime('%Y-%m-%d')
        out[day] = []
        if not google:
            continue
        items = google.calendar_list(iso(d0), iso(d1))['items']
        for e in items:
            if e.get('transparency') == 'transparent' or e.get('responseStatus') == 'declined':
                continue
            s, en = max(parse(e['start']['dateTime']), d0), min(parse(e['end']['dateTime']), d1)
            sm = int((local(s) - d0).total_seconds() // 60)
            em = int((local(en) - d0).total_seconds() // 60)
            out[day].append({'s': sm, 'e': em, 't': e.get('summary') or 'Busy'})
        out[day].sort(key=lambda b: b['s'])
    return out

