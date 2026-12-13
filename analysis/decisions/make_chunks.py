"""Split the message stream into ~N date-contiguous chunks for decision-event coding."""
import json, collections, os, re, sys
src, n = sys.argv[1], int(sys.argv[2])
ms = [json.loads(l) for l in open(src)]
# Threads to leave out (community groups that aren't Chris's work). The names come from the data, so they live in the
# gitignored private/analysis_exclude_threads.txt: one regex per line, searched in the thread title.
_EX = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'private', 'analysis_exclude_threads.txt')
EXCLUDE = [l.strip() for l in open(_EX) if l.strip()] if os.path.exists(_EX) else []
noise = lambda m: any(re.search(x, m['thread_title'] or '') for x in EXCLUDE)
ms = [m for m in ms if not noise(m)]
day = collections.defaultdict(list)
for m in ms: day[m['ts_local'][:10]].append(m)
def line(m):
    who = 'CHRIS' if m['direction'] == 'out' else m['sender']
    body = ' '.join(m['body'].split())[:400]
    return f"[{m['id']}] {m['ts_local'][5:16]} | {m['source']}:{m['thread_title']} | {who}: {body}"
days = sorted(day); size = {d: sum(len(line(m)) for m in day[d]) for d in days}
target = sum(size.values()) / n; chunks, cur, acc = [], [], 0
for d in days:
    cur.append(d); acc += size[d]
    if acc >= target and len(chunks) < n - 1: chunks.append(cur); cur, acc = [], 0
if cur: chunks.append(cur)
for i, ds in enumerate(chunks):
    with open(f'chunk_{i:02d}.txt', 'w') as f:
        for d in ds:
            f.write(f'\n=== {d} ===\n')
            th = collections.defaultdict(list)
            for m in day[d]: th[m['thread_title']].append(m)
            for t, v in sorted(th.items(), key=lambda kv: kv[1][0]['ts']):
                f.write(f'--- thread: {t} ---\n' + '\n'.join(line(m) for m in v) + '\n')
    print(i, ds[0], ds[-1], sum(size[d] for d in ds))
