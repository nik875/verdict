"""Build the final labelled dataset from the Haiku coding (out_*.jsonl) so later analysis needs no more LLM passes.
Outputs: events_labeled.jsonl (one event per line, raw labels + derived fields), days.csv (per-day counts incl. zero days)."""
import json, glob, collections as C, datetime as D, csv
msgs = {}
for l in open('../../data/A_attention/messages.jsonl'):
    m = json.loads(l); msgs[m['id']] = m
rows = [json.loads(l) for f in sorted(glob.glob('out_*.jsonl')) + ['manual_events.jsonl'] for l in open(f) if l.strip()]
picks = {p['event_id']: p['role'] for p in json.load(open('picks.json'))['picks']}
def fix(i):  # some coders dropped the 'bp:' prefix
    i = str(i).strip().strip('[]')
    return i if i in msgs else ('bp:' + i if 'bp:' + i in msgs else ('gm:' + i if 'gm:' + i in msgs else i))
for r in rows:
    r['trigger_ids'] = [fix(i) for i in r.get('trigger_ids') or []]
    for a in r.get('actions') or []: a['evidence_ids'] = [fix(i) for i in a.get('evidence_ids') or []]
isc = lambda a: (lambda s: s in ('chris', 'ceo') or s.startswith('chris '))(str(a.get('by', '')).strip().lower())
def deleg(a):
    d = set(a.get('delegable_to') or [])
    if not d: return 'chris_only'
    if 'ea_via_message' in d and 'computer_use_agent' in d: return 'ea_or_cua'
    if 'ea_via_message' in d: return 'ea_via_message'
    if 'computer_use_agent' in d: return 'computer_use_agent'
    return 'other_staff_via_message'
out = []
for r in rows:
    acts = r.get('actions') or []
    for a in acts: a['by_chris'] = isc(a); a['delegation'] = deleg(a) if a.get('channel') != 'message' else 'n/a_message'
    ca = [a for a in acts if a['by_chris']]
    decided = r.get('decision_source') in ('message', 'inferred', 'call_or_meeting')
    if not decided: side = 'no_decision_visible'
    elif r['decision_source'] == 'call_or_meeting': side = 'decided_on_call'
    elif not ca: side = 'decision_msg_only' if r['decision_source'] == 'message' else 'no_chris_action_visible'
    elif all(a['channel'] == 'message' for a in ca): side = 'chris_actions_all_messages'
    else: side = 'chris_action_off_message'
    chris_msg_side = side in ('decision_msg_only', 'chris_actions_all_messages')
    off = [a for a in ca if a['channel'] != 'message']
    trig = [msgs[i] for i in r.get('trigger_ids') or [] if i in msgs]
    ev_ids = sorted({i for a in acts for i in a.get('evidence_ids') or []} | set(r.get('trigger_ids') or []))
    out.append(dict(r,
        weekday=D.date.fromisoformat(r['date']).strftime('%a'),
        decided=decided,
        chris_side=side,
        strict_messages_only=decided and chris_msg_side and r.get('context_in_messages') == 'full',
        loose_messages_only=decided and chris_msg_side and r.get('context_in_messages') in ('full', 'partial'),
        chris_offmsg_channels=sorted({a['channel'] for a in off}),
        chris_offmsg_delegation=sorted({a['delegation'] for a in off}),
        offmsg_needs_chris=any(a['delegation'] == 'chris_only' for a in off),
        trigger_threads=sorted({m['thread_title'] or '' for m in trig}),
        trigger_senders=sorted({('CHRIS' if m['direction'] == 'out' else m['sender']) for m in trig}),
        trigger_sources=sorted({m['source'] for m in trig}),
        trigger_ids_valid=len(trig), trigger_ids_invalid=len(r.get('trigger_ids') or []) - len(trig),
        chris_initiated=any(m['direction'] == 'out' for m in trig[:1]),
        all_evidence_ids=ev_ids,
        coder='manual' if r['event_id'].startswith('m-') else 'haiku',
        demo_pick=picks.get(r['event_id'], '')))
# possible duplicates: shared trigger ids, or same thread+category within 3 days across different chunks
by_id = C.defaultdict(list)
for e in out:
    for i in e.get('trigger_ids') or []: by_id[i].append(e['event_id'])
for e in out:
    dup = {x for i in e.get('trigger_ids') or [] for x in by_id[i] if x != e['event_id']}
    for f in out:
        if f is e or f['event_id'][:3] == e['event_id'][:3]: continue
        if set(e['trigger_threads']) & set(f['trigger_threads']) and e['category'] == f['category'] and \
           abs((D.date.fromisoformat(e['date']) - D.date.fromisoformat(f['date'])).days) <= 3: dup.add(f['event_id'])
    e['possible_duplicates'] = sorted(dup)
with open('events_labeled.jsonl', 'w') as f:
    for e in sorted(out, key=lambda e: (e['date'], e['event_id'])): f.write(json.dumps(e) + '\n')
# per-day table over the full date span
day = C.defaultdict(C.Counter)
for m in msgs.values():
    d = m['ts_local'][:10]; day[d]['msgs_in' if m['direction'] == 'in' else 'msgs_out_chris'] += 1
for e in out:
    c = day[e['date']]; c['events'] += 1; c['decided'] += e['decided']; c['strict'] += e['strict_messages_only']
    c['loose'] += e['loose_messages_only']; c['decided_by_chris_msg'] += e['decision_source'] == 'message'
    c['no_decision_visible'] += not e['decided']
cols = ['msgs_in', 'msgs_out_chris', 'events', 'decided', 'decided_by_chris_msg', 'no_decision_visible', 'loose', 'strict']
with open('days.csv', 'w', newline='') as f:
    w = csv.writer(f); w.writerow(['date', 'weekday'] + cols)
    for d in sorted(day):
        if d < '2026-10-13': continue
        w.writerow([d, D.date.fromisoformat(d).strftime('%a')] + [day[d][c] for c in cols])
print('events', len(out), '| invalid trigger ids', sum(e['trigger_ids_invalid'] for e in out),
      '| events flagged possible dup', sum(bool(e['possible_duplicates']) for e in out))
