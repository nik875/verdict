"""Look up messages outside your chunk. Usage:
  python3 -I lookup.py --grep WORD [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--limit 40]
  python3 -I lookup.py --thread "Thread title" [--from ..] [--to ..]"""
import json, os, sys, argparse
p = argparse.ArgumentParser(); p.add_argument('--grep'); p.add_argument('--thread')
p.add_argument('--from', dest='f', default=''); p.add_argument('--to', default='9999'); p.add_argument('--limit', type=int, default=40)
a = p.parse_args(); n = 0
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for l in open(os.path.join(ROOT, 'data', 'A_attention', 'messages.jsonl')):
    m = json.loads(l)
    if not (a.f <= m['ts_local'][:10] <= a.to): continue
    if a.thread and m['thread_title'] != a.thread: continue
    if a.grep and a.grep.lower() not in m['body'].lower() and a.grep.lower() not in (m['thread_title'] or '').lower(): continue
    who = 'CHRIS' if m['direction'] == 'out' else m['sender']
    print(f"[{m['id']}] {m['ts_local'][:16]} | {m['thread_title']} | {who}: {' '.join(m['body'].split())[:300]}")
    n += 1
    if n >= a.limit: break
