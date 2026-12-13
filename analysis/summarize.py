import json, glob, collections as C, sys
rows = {r['ep']: r for r in json.load(open('coded_all.json'))}
for f in glob.glob('assign/out_*.jsonl'):
    for l in open(f):
        if l.strip():
            x = json.loads(l); rows[x['ep']]['cluster'] = x['cluster']; rows[x['ep']]['note'] = x.get('note', '')
R = list(rows.values())
miss = [r['ep'] for r in R if 'cluster' not in r]
print('unassigned', len(miss))
json.dump(R, open('clustered.json', 'w'), ensure_ascii=False)
g = C.defaultdict(list)
for r in R: g[r.get('cluster', '?')].append(r)
pct = lambda xs, f: round(100 * sum(map(f, xs)) / len(xs))
print(f"{'cluster':22} {'n':>4} {'chris_init%':>11} {'replied%':>8} {'needs_yes%':>10} {'needs_no%':>9} {'agent_yes%':>10} {'high/med':>8}")
for k, v in sorted(g.items(), key=lambda kv: -len(kv[1])):
    print(f"{k:22} {len(v):4} {pct(v, lambda r: r['started_by']=='chris'):11} {pct(v, lambda r: r['chris_replied']):8} "
          f"{pct(v, lambda r: r['needs_chris']=='yes'):10} {pct(v, lambda r: r['needs_chris']=='no'):9} {pct(v, lambda r: r['agent_could']=='yes'):10} "
          f"{sum(r['stakes']=='high' for r in v):3}/{sum(r['stakes']=='medium' for r in v):<3}")
if '-v' in sys.argv:
    for k, v in sorted(g.items(), key=lambda kv: -len(kv[1])):
        print(f"\n## {k} ({len(v)})  who:", C.Counter(r['relation'] for r in v).most_common(6))
        print('   who_else:', C.Counter(r['who_else'] for r in v if r['who_else']).most_common(5))
        for r in v[:6]: print(f"   - {r['started_by'][:5]} rep={str(r['chris_replied'])[0]} need={r['needs_chris']} | {r['topic'][:55]} | did: {r['chris_did'][:40]}")
    print('\nother notes:', [r['note'] for r in R if r.get('cluster') == 'other'])
