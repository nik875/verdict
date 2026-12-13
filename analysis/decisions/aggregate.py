"""Aggregate decision-event coding (out_*.jsonl) into the headline numbers.

Tiers:
  A  messages-only: context full AND every execution action is a message (and something was executed)
  B  context full, decided, but some execution is off-message
  C  context partial/none (decision depended on calls, meetings, private knowledge)
  D  nothing decided / no execution visible
For off-message actions: needs Chris personally vs delegable (EA via message, computer-use agent, other staff).
"""
import json, glob, collections as C, sys

rows, bad = [], 0
for f in sorted(glob.glob('out_*.jsonl')):
    for l in open(f):
        l = l.strip()
        if not l: continue
        try: rows.append(json.loads(l))
        except Exception: bad += 1
print(f'events: {len(rows)}  (unparseable lines: {bad})')

def decided(r): return r.get('decision_source') in ('message', 'inferred', 'call_or_meeting') and r.get('actions')
def tier(r):
    if not decided(r): return 'D_no_decision_or_execution'
    if r.get('context_in_messages') == 'full':
        return 'A_messages_only' if r.get('all_execution_in_messages') is True else 'B_context_ok_exec_offmsg'
    return 'C_context_gap'
T = C.Counter(tier(r) for r in rows)
print('\nTIERS'); [print(f'  {k:30s} {v:4d}  {v/len(rows):5.1%}') for k, v in sorted(T.items())]

print('\ncontext_in_messages', dict(C.Counter(r.get('context_in_messages') for r in rows)))
print('decision_source    ', dict(C.Counter(r.get('decision_source') for r in rows)))
print('predictable        ', dict(C.Counter(r.get('predictable') for r in rows)))
print('context_gap kinds  ', C.Counter(k for r in rows for k in ['call', 'meeting', 'email', 'document', 'in-person', 'private']
                                       if k in (r.get('context_gap') or '').lower()).most_common())

acts = [(r, a) for r in rows if decided(r) for a in r['actions']]
print(f'\nexecution actions (decided events): {len(acts)}')
print('  by channel', dict(C.Counter(a.get('channel') for _, a in acts)))
off = [(r, a) for r, a in acts if a.get('channel') != 'message']
print(f'off-message actions: {len(off)}')
def bucket(a):
    d = set(a.get('delegable_to') or [])
    if a.get('needs_chris_personally') and not d: return '1 chris only'
    if a.get('needs_chris_personally'): return '2 chris (but partly delegable)'
    if 'ea_via_message' in d and 'computer_use_agent' in d: return '3 EA msg OR computer agent'
    if 'ea_via_message' in d: return '4 EA via message only'
    if 'computer_use_agent' in d: return '5 computer-use agent only'
    if 'other_staff' in d: return '6 other staff'
    return '7 unclassified'
B = C.Counter(bucket(a) for _, a in off)
[print(f'  {k:32s} {v:4d}  {v/len(off):5.1%}') for k, v in sorted(B.items())]
print('  off-msg by channel x bucket')
for ch in ['call_or_meeting', 'computer', 'in_person', 'unknown']:
    print(f'    {ch:16s}', dict(C.Counter(bucket(a) for _, a in off if a.get('channel') == ch)))

# event-level: could the event become messages-only if off-message actions were delegated by message / agent?
def event_rescue(r):
    o = [a for a in r['actions'] if a.get('channel') != 'message']
    if not o: return 'already all-message'
    if any(a.get('needs_chris_personally') and not a.get('delegable_to') for a in o): return 'needs Chris for some step'
    if all('ea_via_message' in (a.get('delegable_to') or []) for a in o): return 'rescued by EA message'
    if all(set(a.get('delegable_to') or []) & {'ea_via_message', 'computer_use_agent'} for a in o): return 'rescued by EA msg and/or computer agent'
    return 'needs other staff / unclear'
dec = [r for r in rows if decided(r)]
print(f'\nEVENT-LEVEL execution rescue ({len(dec)} decided events)')
R = C.Counter(event_rescue(r) for r in dec)
[print(f'  {k:40s} {v:4d}  {v/len(dec):5.1%}') for k, v in R.most_common()]
print('  same, context=full only:', dict(C.Counter(event_rescue(r) for r in dec if r.get('context_in_messages') == 'full')))

print('\nby category (tier A share)')
cat = C.defaultdict(C.Counter)
for r in rows: cat[r.get('category')][tier(r)] += 1
for c, v in sorted(cat.items(), key=lambda kv: -sum(kv[1].values())):
    n = sum(v.values()); print(f'  {str(c):24s} n={n:3d}  A={v["A_messages_only"]:3d} ({v["A_messages_only"]/n:4.0%})  B={v["B_context_ok_exec_offmsg"]:3d} C={v["C_context_gap"]:3d} D={v["D_no_decision_or_execution"]:3d}')

print('\nper day: events / tier A / tier A & predictable=yes')
day = C.defaultdict(lambda: [0, 0, 0])
for r in rows:
    d = day[r.get('date')]; d[0] += 1
    if tier(r) == 'A_messages_only': d[1] += 1; d[2] += r.get('predictable') == 'yes'
for d in sorted(day, key=lambda k: -day[k][2])[:12]: print(f'  {d} {day[d]}')
json.dump(rows, open('all_events.json', 'w'), indent=1)
