"""Split the message stream into conversation episodes that involve Chris, for LLM coding.
Episode = consecutive messages in one thread with no gap > 6h. Kept if Chris posted in it,
it is a DM, or a message in it names Chris. Email is excluded (no replies in data)."""
import json, collections as C, datetime as D, re, sys, os
data, outdir, nshards = sys.argv[1], sys.argv[2], int(sys.argv[3])
P = lambda s: D.datetime.fromisoformat(s.replace('Z', '+00:00'))
NAME = re.compile(r'\bchris\b|@chris', re.I)
ms = [json.loads(l) for l in open(f'{data}/A_attention/messages.jsonl')]
th = C.defaultdict(list)
for m in ms:
    if m['source'] != 'email': th[(m['account'], m['thread_id'])].append(m)
eps = []
for (acct, tid), v in th.items():
    v.sort(key=lambda m: m['ts']); cur = [v[0]]
    for a, b in zip(v, v[1:]):
        if (P(b['ts']) - P(a['ts'])).total_seconds() > 6 * 3600: eps.append(cur); cur = []
        cur.append(b)
    eps.append(cur)
keep = []
for e in eps:
    out = any(m['direction'] == 'out' for m in e)
    if not (out or e[0]['thread_type'] == 'dm' or any(NAME.search(m['body']) for m in e if m['direction'] == 'in')): continue
    first_out = next((i for i, m in enumerate(e) if m['direction'] == 'out'), None)
    keep.append(dict(
        ep=f"e{len(keep):04d}", source=e[0]['source'], account=e[0]['account'], thread=e[0]['thread_title'],
        type=e[0]['thread_type'], start=e[0]['ts_local'][:16], n_in=sum(m['direction'] == 'in' for m in e),
        n_out=sum(m['direction'] == 'out' for m in e), started_by='chris' if e[0]['direction'] == 'out' else 'other',
        chris_replied=out,
        msgs=[f"[{m['ts_local'][11:16]}] {'CHRIS' if m['direction']=='out' else m['sender'][:30]}: {m['body'][:400]}"
              for m in e[:25]] + ([f"... {len(e)-25} more messages"] if len(e) > 25 else [])))
os.makedirs(outdir, exist_ok=True)
for i in range(nshards):
    with open(f'{outdir}/shard_{i:02d}.jsonl', 'w') as f:
        for x in keep[i::nshards]: f.write(json.dumps(x, ensure_ascii=False) + '\n')
c = C.Counter((x['type'], x['started_by'], x['chris_replied']) for x in keep)
print(len(eps), 'episodes total;', len(keep), 'kept'); print(c)
print('chars per shard ~', sum(len(json.dumps(x)) for x in keep) // nshards)
