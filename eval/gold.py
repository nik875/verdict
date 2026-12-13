"""Build the answer keys.

- mustcatch.jsonl: every burst where Chris replied after someone wrote to him. If he replied, the app should have shown a
  card. Some are social; `is_decision` is filled from the Haiku events and you can override it during review.
- events.jsonl: decision events for the 8 eval days, pre-filled from analysis/decisions/events_labeled.jsonl (Haiku plus
  hand-added). Each has `reviewed: false` until you check it with review.py.
"""
import json, os
import corpus as K

HERE = os.path.dirname(os.path.abspath(__file__))
GOLD = os.path.join(HERE, 'gold')
SPLITS = {'dev': ['2026-12-07', '2026-10-29', '2026-11-16', '2026-12-03'],
          'test': ['2026-10-15', '2026-11-04', '2026-11-19', '2026-12-10']}
EVENTS_SRC = os.path.join(K.ROOT, 'analysis', 'decisions', 'events_labeled.jsonl')


def build(overwrite=False):
    os.makedirs(GOLD, exist_ok=True)
    ev_all = [json.loads(l) for l in open(EVENTS_SRC)]
    days = sorted({m['day'] for m in K.MSGS})
    sidx = K.segment_index(days)
    ev_segs = {}
    for e in ev_all:
        for i in e['trigger_ids'] + e['all_evidence_ids']:
            if i in sidx: ev_segs.setdefault(sidx[i], set()).add(e['event_id'])
    # must-catch: every segment, on any day, that Chris replied to
    mc = []
    for d in days:
        for k, (vis, after) in K.segments_for_day(d).items():
            if after:
                mc.append({'burst_key': k, 'day': d, 'thread_title': vis[0]['thread_title'], 'source': vis[0]['source'],
                           'first_reply_id': after[0]['id'], 'haiku_events': sorted(ev_segs.get(k, [])),
                           'is_decision': bool(ev_segs.get(k)), 'reviewed': False})
    _write('mustcatch.jsonl', mc, overwrite)
    # events for the eval days
    want = set(SPLITS['dev'] + SPLITS['test'])
    keep = ['event_id', 'date', 'title', 'category', 'question', 'decision', 'decision_source', 'trigger_ids',
            'all_evidence_ids', 'context_in_messages', 'predictable', 'coder', 'demo_pick']
    ev = [dict({k: e.get(k) for k in keep}, reviewed=False, keep=True, deadline=None, card_type=None,
               chris_initiated=_chris_initiated(e))
          for e in ev_all if e['date'] in want]
    _write('events.jsonl', ev, overwrite)
    json.dump(SPLITS, open(os.path.join(GOLD, 'splits.json'), 'w'), indent=1)
    print(f'mustcatch {len(mc)} bursts ({sum(m["is_decision"] for m in mc)} with a Haiku decision event); '
          f'events {len(ev)} on {len(want)} days')


def _chris_initiated(e):
    """True if the matter starts with Chris's own message (he raised it; nobody asked him)."""
    ids = [i for i in e.get('trigger_ids') or [] if i in K.BY_ID]
    return bool(ids) and K.BY_ID[ids[0]]['direction'] == 'out'


def _write(name, rows, overwrite):
    p = os.path.join(GOLD, name)
    if os.path.exists(p) and not overwrite:
        print(f'{name} exists, not overwriting (use --overwrite; you would lose review edits)'); return
    with open(p, 'w') as f:
        for r in rows: f.write(json.dumps(r) + '\n')


def load(name):
    p = os.path.join(GOLD, name)
    return [json.loads(l) for l in open(p)] if os.path.exists(p) else []


if __name__ == '__main__':
    import sys
    build(overwrite='--overwrite' in sys.argv)
