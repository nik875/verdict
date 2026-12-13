"""Re-cut the decision events from Chris's point of view: only actions Chris himself did (by == chris) count as his execution.
Actions by others happen downstream of his message."""
import json, collections as C
rows = json.load(open('all_events.json'))
isc = lambda a: (lambda s: s in ('chris', 'ceo') or s.startswith('chris '))(str(a.get('by', '')).strip().lower())
dec = [r for r in rows if r.get('decision_source') in ('message', 'inferred', 'call_or_meeting')]
print(f'total events {len(rows)}; with a visible decision {len(dec)}; no decision visible {len(rows)-len(dec)}')
def cls(r):
    ca = [a for a in r.get('actions', []) if isc(a)]
    if r.get('decision_source') == 'call_or_meeting': return 'decided on call'
    if not ca: return 'chris: decision msg only (others execute)' if r.get('decision_source') == 'message' else 'chris: no own action visible'
    if all(a.get('channel') == 'message' for a in ca): return 'chris: all own actions are messages'
    return 'chris: some own action off-message'
K = C.Counter(cls(r) for r in dec)
for k, v in K.most_common(): print(f'  {k:45s} {v:4d} {v/len(dec):5.1%}')
msgonly = lambda r: cls(r) in ('chris: all own actions are messages', 'chris: decision msg only (others execute)')
print('\nmessages-only from Chris side x context:')
print('  ', dict(C.Counter(r['context_in_messages'] for r in dec if msgonly(r))))
full = [r for r in dec if msgonly(r) and r['context_in_messages'] == 'full']
print(f'  STRICT (context full + Chris side all messages): {len(full)} of {len(rows)} events ({len(full)/len(rows):.0%}); of decided {len(full)/len(dec):.0%}')
print('   predictable among strict:', dict(C.Counter(r['predictable'] for r in full)))
loose = [r for r in dec if msgonly(r) and r['context_in_messages'] in ('full', 'partial')]
print(f'  LOOSE (context full|partial + Chris side all messages): {len(loose)} ({len(loose)/len(dec):.0%} of decided)')

off = [(r, a) for r in dec for a in r.get('actions', []) if isc(a) and a.get('channel') != 'message']
print(f'\nChris own off-message actions: {len(off)}  in {len({r["event_id"] for r,_ in off})} events')
print('  channel', dict(C.Counter(a['channel'] for _, a in off)))
def b(a):
    d = set(a.get('delegable_to') or [])
    if not d: return 'needs Chris himself'
    if 'ea_via_message' in d and 'computer_use_agent' in d: return 'EA by message OR computer-use agent'
    if 'ea_via_message' in d: return 'EA by message'
    if 'computer_use_agent' in d: return 'computer-use agent'
    return 'other staff by message'
B = C.Counter(b(a) for _, a in off)
for k, v in B.most_common(): print(f'  {k:38s} {v:4d} {v/len(off):5.1%}')
print('  needs_chris_personally flag true:', sum(bool(a.get('needs_chris_personally')) for _, a in off))
print('\nexamples per bucket:')
for k in B:
    print(' ##', k)
    for r, a in [x for x in off if b(x[1]) == k][:6]: print(f"   - [{r['event_id']}] {a['channel']}: {a['action'][:90]}")
print('\nevent-level for events with Chris off-msg actions:')
ev = C.defaultdict(list)
for r, a in off: ev[r['event_id']].append(b(a))
E = C.Counter('needs Chris himself' if 'needs Chris himself' in v else 'fully delegable' for v in ev.values())
print(' ', dict(E))
json.dump([r['event_id'] for r in full], open('strict_ids.json', 'w'))
print('\nSTRICT events by day:'); print(' ', sorted(C.Counter(r['date'] for r in full).items(), key=lambda kv: -kv[1])[:10])
for r in full: print(f"  {r['date']} {r['event_id']} [{r['predictable']}] {r['title']}")
