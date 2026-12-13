"""How often does the human reviewer agree with the judge? Run after labelling in review.py's Judge tab.

  python3 eval/calibrate.py            # agreement per verdict type, across all labelled runs

Trust a judged metric only when its agreement is ≥ 85% on ≥ 20 labels. Otherwise fix eval/judges/card.md and re-judge.
"""
import json, os, sys, collections as C
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import gold

rows = gold.load('judge_labels.jsonl')
agg = C.defaultdict(lambda: [0, 0])
for r in rows:
    for k, v in r.items():
        if k in ('run', 'card_id'): continue
        group = k.rstrip('12')
        agg[group][0] += bool(v); agg[group][1] += 1
print(f'{len(rows)} labelled cards')
print(f'{"verdict":14s} {"agree":>6s} {"n":>4s}  status')
for k, (a, n) in sorted(agg.items()):
    pct = 100 * a / n
    status = 'ok' if n >= 20 and pct >= 85 else ('too few labels' if n < 20 else 'FIX JUDGE PROMPT')
    print(f'{k:14s} {pct:5.0f}% {n:4d}  {status}')
