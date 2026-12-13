"""Replay harness.

  python3 eval/run.py --split dev --name v0                 # frame + judge + report on the 4 dev days
  python3 eval/run.py --days 2026-12-07 --name v0 --stages frame,report
  python3 eval/run.py --split test --name v0                # held-out days: report only, never tune on these

Outputs go to eval/runs/<name>/: records.jsonl (pipeline output per burst), judgments.json, metrics.json, report.md.
LLM calls are cached in eval/cache/, so re-running unchanged prompts is free.
"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import corpus as K, gold, llm, score, judge
from pipeline import frame


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--split', choices=['dev', 'test', 'all8'], default=None)
    ap.add_argument('--days', nargs='*', default=None)
    ap.add_argument('--name', required=True)
    ap.add_argument('--stages', default='frame,judge,report')
    ap.add_argument('--model', default='sonnet'); ap.add_argument('--judge-model', default='sonnet')
    ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--max-calls', type=int, default=80, help='hard cap on new (uncached) model calls this run')
    a = ap.parse_args()
    llm.MAX_CALLS = a.max_calls
    splits = json.load(open(os.path.join(HERE, 'gold', 'splits.json')))
    days = a.days or (splits['dev'] + splits['test'] if a.split == 'all8' else splits[a.split or 'dev'])
    out = os.path.join(HERE, 'runs', a.name); os.makedirs(out, exist_ok=True)
    stages = a.stages.split(',')
    t0 = time.time()
    recs_p = os.path.join(out, 'records.jsonl')
    if 'frame' in stages:
        recs = []
        for d in days:
            r = frame.run_day(d, a.model, a.workers); recs += r
            print(f'{d}: {len(r)} bursts, {sum(1 for x in r if x.get("card"))} cards, '
                  f'{sum(1 for x in r if "error" in x)} errors  {llm.STATS}', flush=True)
        _merge_write(recs_p, recs, days)
    recs = [json.loads(l) for l in open(recs_p) if json.loads(l)['day'] in days]
    events = gold.load('events.jsonl'); mustcatch = gold.load('mustcatch.jsonl')
    cards = [r for r in recs if r.get('card')]
    e2c, c2e = score.match(cards, [e for e in events if e['date'] in days])
    jp = os.path.join(out, 'judgments.json')
    J = json.load(open(jp)) if os.path.exists(jp) else {}
    if 'judge' in stages:
        evmap = {e['event_id']: e for e in events}
        res = llm.pmap(lambda r: judge.judge(r, [evmap[x] for x in c2e.get(r['card']['card_id'], [])], a.judge_model),
                       cards, a.workers)
        for r, j in zip(cards, res):
            J[r['card']['card_id']] = j if not isinstance(j, Exception) else {'error': str(j)}
        json.dump(J, open(jp, 'w'), indent=1)
        print(f'judged {len(cards)} cards  {llm.STATS}', flush=True)
    if 'report' in stages:
        checks = {r['card']['card_id']: score.check_card(r) for r in cards}
        Jd = {k: v for k, v in J.items() if k in checks}
        m, e2c, c2e = score.metrics(recs, events, mustcatch, Jd, checks)
        m['llm'] = dict(llm.STATS); m['seconds'] = round(time.time() - t0)
        json.dump(m, open(os.path.join(out, 'metrics.json'), 'w'), indent=1)
        open(os.path.join(out, 'report.md'), 'w').write(report(a.name, recs, events, mustcatch, Jd, checks, m, e2c))
        print(json.dumps(m, indent=1))
        print(f'report: {os.path.join(out, "report.md")}')


def _merge_write(path, recs, days):
    old = [json.loads(l) for l in open(path)] if os.path.exists(path) else []
    keep = [r for r in old if r['day'] not in days]
    with open(path, 'w') as f:
        for r in keep + recs: f.write(json.dumps(r) + '\n')


def _msgs(ids, n=6, lim=220):
    return '\n'.join(f'    > {K.fmt(K.BY_ID[i], lim)}' for i in ids[:n] if i in K.BY_ID)


def report(name, recs, events, mustcatch, J, checks, m, e2c):
    days = m['days']; cards = {r['card']['card_id']: r for r in recs if r.get('card')}
    L = [f'# Eval report: {name}', '', f'Days: {", ".join(days)}', '', '## Metrics', '', '| metric | value |', '|---|---|']
    L += [f'| {k} | {v} |' for k, v in m.items() if k not in ('days', 'llm')]
    L += [f'| llm | {m["llm"]} |', '']
    # misses
    cardb = {r['burst_key'] for r in recs if r.get('card')}
    byb = {r['burst_key']: r for r in recs}
    L += ['## Missed must-catch bursts (Chris replied, no card)', '']
    for x in [x for x in mustcatch if x['day'] in days and x['burst_key'] not in cardb]:
        r = byb.get(x['burst_key'], {})
        why = 'prefilter' if r.get('eligible') is False else f"model said no ask: {r.get('ask_reason', '?')}"
        L += [f"- **{x['day']} {x['thread_title']}** ({x['source']}, decision event: {x['is_decision']}) — {why}",
              _msgs(r.get('message_ids', [])), f"    Chris replied: {K.fmt(K.BY_ID[x['first_reply_id']], 200)}", '']
    L += ['## Missed answer-key events', '']
    for e in [e for e in events if e['date'] in days and e.get('keep', True) and not e.get('already_decided') and not e2c.get(e['event_id'])]:
        L += [f"- **{e['event_id']}** {e['date']} {e['title']} — {e['question']}  (reviewed: {e.get('reviewed')})",
              _msgs(e.get('trigger_ids') or [], 3), '']
    # card-level failures
    L += ['## Cards with judge-flagged problems', '']
    for cid, j in J.items():
        if 'error' in j: L += [f'- {cid}: judge error {j["error"][:200]}']; continue
        bad = [c for c in j['claims'] if c['verdict'] != 'supported']
        miss = [o for o in j['options'] if o['hit'] != 'no_key'] and not any(o['hit'] in ('same', 'partial') for o in j['options'])
        if not (bad or j['critical_errors'] or miss or not j['distinct'] or not all(o['plausible'] for o in j['options'])):
            continue
        r = cards[cid]; c = r['card']
        L += [f"### {cid} · {r['thread_title']} · {c['type']} · {c['title']}", '', f"**Summary:** {c['summary']}", '']
        for c2 in bad: L += [f"- claim {c2['verdict'].upper()}: {c2['claim']} — {c2['note']}"]
        for e in j['critical_errors']: L += [f'- CRITICAL: {e}']
        if not j['distinct']: L += ['- options not distinct']
        for i, (o, jo) in enumerate(zip(c['options'], j['options'])):
            L += [f"- option {i+1} [{jo['hit']}, plausible={jo['plausible']}, draft={jo['draft_match']}]: {o['label']}"]
            L += [f"    - {a['verb']} {a['to']}: \"{a['text']}\"" for a in o['actions']]
            if jo['note']: L += [f"    - judge: {jo['note']}"]
        later, decs = judge.answer_key(r, [])
        if later: L += ['- what Chris actually sent next:'] + [f'    > {x[:240]}' for x in later[:4]]
        L += ['']
    L += ['## Rule-check failures', '']
    for cid, c in checks.items():
        probs = []
        if c['summary_sentences'] != 2: probs.append(f"summary has {c['summary_sentences']} sentences")
        if c['unresolved_recipients']: probs.append(f"unresolved recipients {c['unresolved_recipients']}")
        if c['pii']: probs.append(f"PII-like text {c['pii']}")
        if c['greeting'] or c['signoff'] or c['apology']: probs.append('greeting/sign-off/apology')
        if probs: L += [f"- {cid} ({cards[cid]['thread_title']}): " + '; '.join(probs)]
    return '\n'.join(L) + '\n'


if __name__ == '__main__':
    main()
