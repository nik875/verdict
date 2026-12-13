"""Streaming replay: the real app flow from APP-SPEC.md, run over history.

The app is "installed" at the start of a stretch. Messages arrive in time order and are batched per thread for 60
seconds. Each batch is:
  - routed against this thread's cards from the last min(7 days, time since install) (router, a model step);
  - then joined to an open card (re-framed; pushed again only if a day has passed), absorbed into a decided card, made
    into a new card when a decided matter needs a new decision, or detected and framed as a new card if it's a new
    matter.
Chris's real replies decide all open cards in that thread. Dismiss and Later can't be inferred from history, so they
aren't simulated. Threads are independent (matching never crosses threads), so they run in parallel.
"""
import datetime as D, hashlib, json, os
import corpus as K, llm
from pipeline import frame

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTE_VERSION = 'route-v0'
ROUTE_SYSTEM = open(os.path.join(HERE, 'pipeline', 'route.md')).read().replace('{ROSTER}', K.ROSTER)
ROUTE_SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['match', 'needs_new_decision', 'reason'],
                'properties': {'match': {'type': 'string'}, 'needs_new_decision': {'type': 'boolean'},
                               'reason': {'type': 'string'}}}
BATCH_S, WINDOW_D = 60, 7
P = lambda s: D.datetime.fromisoformat(s.replace('Z', '+00:00'))


def _cid(tid, ts): return 'k' + hashlib.sha1(f'{tid}|{ts}'.encode()).hexdigest()[:8]


def frame_card(msgs, now_m, model, existing=None):
    """Frame a card from its messages (the newest 25). Context is the thread before the card's first message.
    `existing` is the card version already shown to Chris; a re-frame may then return a resolution (withdraw)."""
    inp = frame.build_input(msgs[-25:])
    if existing:
        inp += f"\n\nEXISTING CARD (already shown to Chris): {existing['title']} — {existing['summary']}"
    return llm.call(frame.SYSTEM, inp, frame.SCHEMA, model=model)


def route(thread_msgs_before, cands, batch, model):
    lines = ['RECENT CARDS IN THIS CONVERSATION:']
    for c in cands:
        v = c['versions'][-1]
        lines.append(f"- id={c['id']} opened={c['opened_local']} state={c['state']} title=\"{v['title']}\"")
        lines.append(f"  summary: {v['summary']}")
        if c['state'] == 'decided' and c.get('decided_by'):
            lines.append(f"  Chris replied: {K.fmt(K.BY_ID[c['decided_by']], 300)}")
    lines += ['', 'EARLIER MESSAGES (context):'] + [K.fmt(m, 400) for m in thread_msgs_before[-10:]]
    lines += ['', 'NEW MESSAGES:'] + [K.fmt(m) for m in batch]
    return llm.call(ROUTE_SYSTEM, '\n'.join(lines), ROUTE_SCHEMA, model=model)


def eligible_batch(batch, cands):
    if cands: return True
    m0 = batch[0]
    if m0['source'] == 'email' or m0['thread_type'] in ('dm', 'email'): return True
    if any(K.NAME.search(m['body']) or m.get('mentions_chris') for m in batch): return True
    return K.chris_recent_in_thread(m0['thread_id'], m0['ts'])


def run_thread(tid, start_ts, end_ts, frame_model='sonnet', route_model='haiku'):
    """Replay one thread from install time start_ts to end_ts. Returns (cards, log)."""
    msgs = [m for m in K.THREADS[tid] if m['ts'] < end_ts]
    cards, log = [], []
    t_install = P(start_ts)
    i = 0
    while i < len(msgs):
        m = msgs[i]
        if m['ts'] < start_ts: i += 1; continue
        now = P(m['ts'])
        for c in cards:  # expiry
            if c['state'] == 'open' and now - P(c['opened_ts']) > D.timedelta(days=WINDOW_D):
                c['state'] = 'expired'; c['closed_ts'] = m['ts']
        if m['direction'] == 'out':
            for c in cards:
                if c['state'] == 'open':
                    c['state'] = 'decided'; c['decided_by'] = m['id']; c['closed_ts'] = m['ts']
            i += 1; continue
        batch = [m]; j = i + 1
        while j < len(msgs) and msgs[j]['direction'] == 'in' and \
                (P(msgs[j]['ts']) - P(batch[-1]['ts'])).total_seconds() <= BATCH_S:
            batch.append(msgs[j]); j += 1
        i = j
        now_m = batch[-1]; now = P(now_m['ts'])
        window = min(D.timedelta(days=WINDOW_D), now - t_install)
        cands = [c for c in cards if now - P(c['opened_ts']) <= window and c['state'] != 'expired']
        entry = {'batch': [b['id'] for b in batch], 'ts': now_m['ts'], 'day': now_m['day'], 'thread': now_m['thread_title']}
        if not eligible_batch(batch, cands):
            log.append(dict(entry, action='prefilter')); continue
        before = [x for x in msgs if x['ts'] < batch[0]['ts']]
        r = route(before, cands, batch, route_model) if cands else {'match': 'none', 'needs_new_decision': False, 'reason': ''}
        target = next((c for c in cands if c['id'] == r['match']), None)
        entry['route'] = r
        if target and target['state'] == 'open':
            target['message_ids'] += entry['batch']
            out = frame_card([K.BY_ID[x] for x in target['message_ids']], now_m, frame_model, target['versions'][-1])
            if not out.get('is_ask') or not out.get('card'):
                target.update(state='withdrawn', closed_ts=now_m['ts'],
                              resolution=out.get('resolution') or out.get('ask_reason'))
                log.append(dict(entry, action='withdraw', card=target['id'], reason=target['resolution']))
                continue
            target['versions'].append(dict(out['card'], at=now_m['ts'], n_msgs=len(target['message_ids'])))
            if now - P(target['pushes'][-1]) >= D.timedelta(days=1): target['pushes'].append(now_m['ts'])
            log.append(dict(entry, action='join_open', card=target['id']))
            continue
        if target and target['state'] in ('decided', 'withdrawn') and not r['needs_new_decision']:
            target.setdefault('absorbed', []).extend(entry['batch'])
            log.append(dict(entry, action='absorb_decided', card=target['id']))
            continue
        out = frame_card(batch, now_m, frame_model)
        if not out.get('is_ask') or not out.get('card'):
            log.append(dict(entry, action='no_ask', reason=out.get('ask_reason'), routed_to=target['id'] if target else None))
            continue
        c = {'id': _cid(tid, batch[0]['ts']), 'thread_id': tid, 'thread_title': now_m['thread_title'],
             'source': now_m['source'], 'opened_ts': batch[0]['ts'], 'opened_local': batch[0]['ts_local'][:16],
             'day': batch[0]['day'], 'state': 'open', 'message_ids': list(entry['batch']),
             'versions': [dict(out['card'], at=now_m['ts'], n_msgs=len(entry['batch']))], 'pushes': [now_m['ts']],
             'from_decided': target['id'] if target else None}
        cards.append(c)
        log.append(dict(entry, action='new_from_decided' if target else 'new', card=c['id']))
    return cards, log


def run_stretch(start_day, end_day, frame_model='sonnet', route_model='haiku', workers=6):
    """Install at local midnight of start_day; replay through end_day inclusive."""
    # install at the first message of start_day (Central); stop after the last message of end_day
    s = min(m['ts'] for m in K.MSGS if m['day'] >= start_day)
    e = min([m['ts'] for m in K.MSGS if m['day'] > end_day] or ['9999'])
    tids = sorted({m['thread_id'] for m in K.MSGS if s <= m['ts'] < e and m['direction'] == 'in'})
    res = llm.pmap(lambda t: run_thread(t, s, e, frame_model, route_model), tids, workers)
    cards, log, errors = [], [], []
    for t, r in zip(tids, res):
        if isinstance(r, Exception): errors.append({'thread_id': t, 'error': str(r)}); continue
        cards += r[0]; log += r[1]
    return cards, log, errors
