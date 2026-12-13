"""Evaluate the streaming app flow (stream.py) on the dev or held-out test stretches.

  python3 eval/streval.py --split dev --name s0                       # replay + judge + report
  python3 eval/streval.py --split dev --name s0 --stages report       # re-score only (free)
  python3 eval/streval.py --split test --name s0                      # held-out: report only, never tune on it

Each stretch installs the app a few days before the scored days, so routing has real card history to work against.
Only the scored days (gold/splits.json) are measured. Outputs go to runs/<name>/: cards.json, log.json,
judgments.json, absorb_judgments.json, metrics.json, report.md.
"""
import argparse, collections as C, json, os, statistics as S, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import corpus as K, gold, judge, llm, score, stream

STRETCHES = {'dev': [('2026-10-26', '2026-10-29'), ('2026-11-13', '2026-11-16'), ('2026-11-30', '2026-12-07')],
             'quick': [('2026-12-01', '2026-12-03'), ('2026-12-05', '2026-12-07')],
             'test': [('2026-10-12', '2026-10-15'), ('2026-11-01', '2026-11-04'), ('2026-11-16', '2026-11-19'),
                      ('2026-12-07', '2026-12-10')]}
ABSORB_SYSTEM = open(os.path.join(HERE, 'judges', 'absorb.md')).read().replace('{ROSTER}', K.ROSTER)
ABSORB_SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['needs_chris', 'severity', 'reason'],
                 'properties': {'needs_chris': {'type': 'boolean'}, 'severity': {'enum': ['high', 'low', 'none']},
                                'reason': {'type': 'string'}}}


def judge_absorb(entry, cards_by_id, model='sonnet'):
    b = [K.BY_ID[i] for i in entry['batch']]
    before = [m for m in K.THREADS[b[0]['thread_id']] if m['ts'] < b[0]['ts']][-10:]
    L = [f"Conversation: {entry['thread']}", 'CONTEXT:'] + [K.fmt(m, 400) for m in before]
    cid = entry.get('card') or entry.get('routed_to')
    if cid:
        c = cards_by_id[cid]; v = c['versions'][-1]
        L += ['', f"ABSORBED INTO MATTER: {v['title']} — {v['summary']} (state: {c['state']})"]
        if c.get('decided_by'): L += [f"Chris decided/replied: {K.fmt(K.BY_ID[c['decided_by']], 300)}"]
    else:
        L += ['', 'ABSORBED INTO MATTER: none (the app judged there was no ask)']
    L += ['', 'ABSORBED MESSAGES:'] + [K.fmt(m) for m in b]
    return llm.call(ABSORB_SYSTEM, '\n'.join(L), ABSORB_SCHEMA, model=model)


def card_rec(c):
    """Adapt a streamed card to the record shape judge.py expects: the last version shown to Chris, with the messages it
    was built from. For a withdrawn card that's the version before withdrawal."""
    v = c['versions'][-1]; ids = c['message_ids'][:v.get('n_msgs', len(c['message_ids']))]
    return {'message_ids': ids, 'cutoff_ts': c.get('closed_ts') if c['state'] == 'decided' else None,
            'thread_title': c['thread_title'], 'source': c['source'], 'card': v}


def pct(a, b): return None if not b else round(100 * a / b, 1)


def metrics(cards, log, days, events, mustcatch, J, A):
    m = {'days': days}
    sc = [c for c in cards if c['day'] in days]
    lg = [e for e in log if e['day'] in days]
    acts = C.Counter(e['action'] for e in lg)
    m['batches'] = len(lg); m.update({f'act_{k}': v for k, v in sorted(acts.items())})
    m['cards_opened'] = len(sc); m['cards_per_day'] = round(len(sc) / len(days), 1)
    m['cards_withdrawn'] = sum(c['state'] == 'withdrawn' for c in sc)
    pd = C.Counter()
    for c in cards:
        for p in c['pushes']:
            d = next((x['day'] for x in K.THREADS[c['thread_id']] if x['ts'] == p), None)
            if d in days: pd[d] += 1
    m['pushes_per_day'] = round(sum(pd.values()) / len(days), 1); m['pushes_max_day'] = max(pd.values() or [0])
    m['reframes_per_card'] = round(acts['join_open'] / max(1, len(sc)), 2)
    # detection: an event is caught if any trigger message landed on a shown card
    shown = {}
    for c in cards:
        for i in c['message_ids']: shown.setdefault(i, set()).add(c['id'])
    absorbed = {i for e in log if e['action'] in ('absorb_decided', 'no_ask', 'prefilter') for i in e['batch']}
    ev = [e for e in events if e['date'] in days and e.get('keep', True) and not e.get('already_decided')]
    def ev_cards(e):
        return set().union(*[shown.get(i, set()) for i in e['trigger_ids'] if i in K.BY_ID]) if e['trigger_ids'] else set()
    caught = [e for e in ev if ev_cards(e)]
    m['events_n'] = len(ev); m['events_reviewed'] = sum(e.get('reviewed', False) for e in ev)
    m['event_recall'] = pct(len(caught), len(ev))
    m['events_split_across_cards'] = sum(len(ev_cards(e)) > 1 for e in ev)
    c2e = C.defaultdict(set)
    for e in ev:
        for c in ev_cards(e): c2e[c].add(e['event_id'])
    m['cards_merging_2plus_events'] = sum(len(v) > 1 for v in c2e.values())
    # must-catch: Chris replied, so the preceding inbound messages should have been on a shown card
    mc = [x for x in mustcatch if x['day'] in days]
    def mc_inbound(x):
        vis, _ = K.segments_for_day(x['day']).get(x['burst_key'], ([], []))
        return [v['id'] for v in vis if v['direction'] == 'in']
    mc_hit = [x for x in mc if any(i in shown for i in mc_inbound(x))]
    m['mustcatch_n'] = len(mc); m['mustcatch_recall'] = pct(len(mc_hit), len(mc))
    mcd = [x for x in mc if x['is_decision']]
    m['mustcatch_decision_recall'] = pct(sum(any(i in shown for i in mc_inbound(x)) for x in mcd), len(mcd))
    # silent-miss audit
    if A:
        aj = [a for a in A.values() if isinstance(a, dict) and 'needs_chris' in a]
        m['absorbed_judged'] = len(aj); m['silent_misses'] = sum(a['needs_chris'] for a in aj)
        m['silent_misses_high'] = sum(a['severity'] == 'high' for a in aj)
        m['silent_miss_rate'] = pct(m['silent_misses'], len(aj))
    # card quality (final versions)
    checks = {c['id']: score.check_card(dict(card_rec(c), card=dict(c['versions'][-1], card_id=c['id']))) for c in sc}
    ch = list(checks.values())
    if ch:
        allc = [x for c in ch for x in c['msg_chars']]
        m['summary_two_sentences'] = pct(sum(c['summary_sentences'] == 2 for c in ch), len(ch))
        m['cards_with_unresolved_recipient'] = sum(bool(c['unresolved_recipients']) for c in ch)
        m['draft_chars_median'] = S.median(allc) if allc else None
        m['drafts_with_greeting_signoff_apology'] = sum(c['greeting'] + c['signoff'] + c['apology'] for c in ch)
        m['draft_placeholders'] = sum(c['placeholders'] for c in ch)
    Jd = [j for k, j in J.items() if isinstance(j, dict) and 'claims' in j and k in checks]
    if Jd:
        n = len(Jd); keyed = [j for j in Jd if any(o['hit'] != 'no_key' for o in j['options'])]
        good = lambda o: o['hit'] in ('same', 'partial')
        m.update({'judged': n,
                  'summary_all_claims_supported': pct(sum(all(c['verdict'] == 'supported' for c in j['claims']) for j in Jd), n),
                  'card_precision_real_ask': pct(sum(j['real_ask'] for j in Jd), n),
                  'options_distinct': pct(sum(j['distinct'] for j in Jd), n),
                  'both_options_plausible': pct(sum(all(o['plausible'] for o in j['options']) for j in Jd), n),
                  'keyed_cards': len(keyed),
                  'hit_opt1_same': pct(sum(j['options'][0]['hit'] == 'same' for j in keyed), len(keyed)),
                  'hit_either_same_or_partial': pct(sum(any(good(o) for o in j['options']) for j in keyed), len(keyed)),
                  'cards_with_critical_errors': sum(bool(j['critical_errors']) for j in Jd)})
    return m, ev, ev_cards, mc, mc_inbound, shown, absorbed


def report(name, cards, log, m, ev, ev_cards, mc, mc_inbound, shown, J, A):
    by = {c['id']: c for c in cards}
    act_of = {}
    for e in log:
        for i in e['batch']: act_of[i] = e
    L = [f'# Stream eval: {name}', '', '| metric | value |', '|---|---|'] + [f'| {k} | {v} |' for k, v in m.items()] + ['']
    L += ['## Missed events', '']
    for e in [e for e in ev if not ev_cards(e)]:
        acts = {act_of[i]['action'] + (f" ({act_of[i].get('reason') or act_of[i].get('route', {}).get('reason', '')})"[:140]) for i in e['trigger_ids'] if i in act_of}
        L += [f"- **{e['event_id']}** {e['date']} {e['title']} — what happened: {'; '.join(acts) or 'not processed'}"]
        L += [f"    > {K.fmt(K.BY_ID[i], 200)}" for i in e['trigger_ids'][:3] if i in K.BY_ID]
    L += ['', '## Missed must-catch (diagnostic: Chris replied and nothing was shown; mostly live-chat acknowledgements)', '']
    for x in [x for x in mc if not any(i in shown for i in mc_inbound(x))]:
        ids = mc_inbound(x)
        acts = {act_of[i]['action'] for i in ids if i in act_of}
        L += [f"- {x['day']} **{x['thread_title']}** decision={x['is_decision']} — {', '.join(acts) or 'not processed'}"]
        L += [f"    > {K.fmt(K.BY_ID[i], 180)}" for i in ids[-3:]] + [f"    Chris: {K.fmt(K.BY_ID[x['first_reply_id']], 160)}"]
    L += ['', '## Silent misses (judge: the absorbed messages needed Chris)', '']
    for k, a in A.items():
        if isinstance(a, dict) and a.get('needs_chris'):
            e = next(e for e in log if '|'.join(e['batch']) == k)
            L += [f"- [{a['severity']}] {e['day']} **{e['thread']}** ({e['action']}): {a['reason']}"]
            L += [f"    > {K.fmt(K.BY_ID[i], 220)}" for i in e['batch'][:3]]
            if e.get('route'): L += [f"    router: {e['route']['reason']}"]
    L += ['', '## Card problems (judge)', '']
    for cid, j in J.items():
        if not isinstance(j, dict) or 'claims' not in j or cid not in by: continue
        bad = [c for c in j['claims'] if c['verdict'] != 'supported']
        keyed = any(o['hit'] != 'no_key' for o in j['options'])
        miss = keyed and not any(o['hit'] in ('same', 'partial') for o in j['options'])
        if not (bad or j['critical_errors'] or miss or not j['real_ask']): continue
        c = by[cid]; v = c['versions'][-1]
        L += [f"### {c['day']} · {c['thread_title']} · {v['type']} · {v['title']}", f"{v['summary']}"]
        if not j['real_ask']: L += ['- judge: NOT a real ask']
        L += [f"- claim {x['verdict']}: {x['claim']} — {x['note']}" for x in bad]
        L += [f'- CRITICAL: {x}' for x in j['critical_errors']]
        for o, jo in zip(v['options'], j['options']):
            L += [f"- opt [{jo['hit']}]: {o['label']}"] + [f"    - {a['verb']} {a['to']}: \"{a['text']}\"" for a in o['actions']]
        later, _ = judge.answer_key(card_rec(c), [])
        if later: L += ['- Chris actually:'] + [f'    > {x[:220]}' for x in later[:3]]
        L += ['']
    return '\n'.join(L) + '\n'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--split', choices=['dev', 'quick', 'test'], default='dev'); ap.add_argument('--name', required=True)
    ap.add_argument('--stages', default='replay,judge,report')
    ap.add_argument('--frame-model', default='sonnet'); ap.add_argument('--route-model', default='haiku')
    ap.add_argument('--judge-model', default='sonnet'); ap.add_argument('--workers', type=int, default=6)
    ap.add_argument('--max-calls', type=int, default=1500)
    a = ap.parse_args(); llm.MAX_CALLS = a.max_calls
    sp = json.load(open(os.path.join(HERE, 'gold', 'splits.json')))
    days = ['2026-12-03', '2026-12-07'] if a.split == 'quick' else sp[a.split]
    out = os.path.join(HERE, 'runs', a.name); os.makedirs(out, exist_ok=True)
    st = a.stages.split(','); t0 = time.time()
    cp, lp = os.path.join(out, 'cards.json'), os.path.join(out, 'log.json')
    if 'replay' in st:
        cards, log, errs = [], [], []
        for s, e in STRETCHES[a.split]:
            c, l, er = stream.run_stretch(s, e, a.frame_model, a.route_model, a.workers)
            cards += c; log += l; errs += er
            print(f'stretch {s}..{e}: {len(c)} cards, {len(l)} batches, {len(er)} thread errors  {llm.STATS}', flush=True)
        json.dump(cards, open(cp, 'w'), indent=1); json.dump(log, open(lp, 'w'), indent=1)
        if errs: json.dump(errs, open(os.path.join(out, 'errors.json'), 'w'), indent=1)
    cards, log = json.load(open(cp)), json.load(open(lp))
    by = {c['id']: c for c in cards}
    events = gold.load('events.jsonl'); evmap = {e['event_id']: e for e in events}
    jp, ap_ = os.path.join(out, 'judgments.json'), os.path.join(out, 'absorb_judgments.json')
    J = json.load(open(jp)) if os.path.exists(jp) else {}
    A = json.load(open(ap_)) if os.path.exists(ap_) else {}
    if 'judge' in st:
        sc = [c for c in cards if c['day'] in days]
        trig = {}
        for e in events:
            for i in e['trigger_ids']: trig.setdefault(i, []).append(e)
        def jcard(c):
            evs = {e['event_id']: e for i in c['message_ids'] for e in trig.get(i, [])}
            return judge.judge(card_rec(c), list(evs.values()), a.judge_model)
        for c, j in zip(sc, llm.pmap(jcard, sc, a.workers)): J[c['id']] = j if not isinstance(j, Exception) else {'error': str(j)}
        ab = [e for e in log if e['day'] in days and e['action'] in ('absorb_decided', 'no_ask')]
        for e, r in zip(ab, llm.pmap(lambda e: judge_absorb(e, by, a.judge_model), ab, a.workers)):
            A['|'.join(e['batch'])] = r if not isinstance(r, Exception) else {'error': str(r)}
        json.dump(J, open(jp, 'w'), indent=1); json.dump(A, open(ap_, 'w'), indent=1)
        print(f'judged {len(sc)} cards, {len(ab)} absorbed batches  {llm.STATS}', flush=True)
    if 'report' in st:
        m, ev, ev_cards, mc, mc_inbound, shown, absorbed = metrics(cards, log, days, events, gold.load('mustcatch.jsonl'), J, A)
        m['llm'] = dict(llm.STATS); m['seconds'] = round(time.time() - t0)
        json.dump(m, open(os.path.join(out, 'metrics.json'), 'w'), indent=1)
        open(os.path.join(out, 'report.md'), 'w').write(report(a.name, cards, log, m, ev, ev_cards, mc, mc_inbound, shown, J, A))
        print(json.dumps(m, indent=1)); print('report:', os.path.join(out, 'report.md'))


if __name__ == '__main__':
    main()
