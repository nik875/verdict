"""Label every inbound chat message with whether Chris engaged with it (revealed attention)."""
import json, collections as C, datetime as D, re, sys
DATA = sys.argv[1]
P = lambda s: D.datetime.fromisoformat(s.replace('Z', '+00:00'))
ms = [json.loads(l) for l in open(f'{DATA}/A_attention/messages.jsonl')]
byid = {m['id']: m for m in ms}
for m in ms: m['t'] = P(m['ts'])
th = C.defaultdict(list)
for m in ms: th[(m['account'], m['thread_id'])].append(m)
for v in th.values(): v.sort(key=lambda m: m['t'])

direct = set()  # inbound ids Chris explicitly replied/threaded to
for m in ms:
    if m['direction'] == 'out':
        for k in ('reply_to', 'thread_root'):
            if m.get(k): direct.add('bp:' + str(m[k]))
# burst engagement: inbound msgs in the run immediately preceding a Chris post (<=48h)
burst = {}
for v in th.values():
    run = []
    for m in v:
        if m['direction'] == 'in': run.append(m)
        else:
            for r in run:
                h = (m['t'] - r['t']).total_seconds() / 3600
                if h <= 48: burst[r['id']] = h
            run = []
NAME = re.compile(r'\bchris\b|@chris', re.I)
rows = []
for m in ms:
    if m['direction'] != 'in' or m['source'] == 'email': continue
    rows.append(dict(id=m['id'], src=m['source'], acct=m['account'], tt=m['thread_type'], thread=m['thread_title'],
                     sender=m['sender'], kind=m['kind'], body=m['body'], ts=m['ts_local'],
                     direct=m['id'] in direct, burst=m['id'] in burst, lat=burst.get(m['id']),
                     name=bool(NAME.search(m['body'])), q='?' in m['body'],
                     chris_in_thread=any(x['direction'] == 'out' for x in th[(m['account'], m['thread_id'])])))
json.dump(rows, open(sys.argv[2], 'w'))
print(len(rows), 'rows written')
