"""Code-only scoring: match cards to answer-key events by message ids (no AI in matching), rule checks on each card, and
the metric roll-up, including the judge's verdicts when present."""
import re, statistics as S, collections as C
import corpus as K

GREET = re.compile(r'^\s*(hi|hey|hello|dear|good (morning|afternoon|evening))\b', re.I)
SIGNOFF = re.compile(r'(thanks|thank you|best|cheers|regards|sincerely)[\s!.,]*(chris)?[\s!.]*$', re.I)
SORRY = re.compile(r'\b(sorry|apolog)', re.I)
PII = re.compile(r'(\+?\d[\d\s().-]{8,}\d)|([\w.+-]+@[\w-]+\.[\w.]+)|<personal-email>|<number>|<address>', re.I)
FIRST = {p.split()[0].lower() for p in K.PEOPLE if p.strip()}


def sentences(t):
    t = re.sub(r'\b(e\.g|i\.e|etc|vs|Mr|Ms|Dr|Inc|approx|No)\.', r'\1', t)
    return [s for s in re.split(r'(?<=[.!?])\s+(?=[A-Z0-9"“(])', t.strip()) if s]


def resolves(to, thread_title):
    t = (to or '').strip().lstrip('#@').lower()
    if not t: return False
    if t == (thread_title or '').lower(): return True
    if any(t == x.lower() for x in K.CHAT_TITLES + K.PEOPLE): return True
    if any(t in x.lower() or x.lower() in t for x in K.CHAT_TITLES if len(x) > 3 and len(t) > 3): return True
    return t.split()[0] in FIRST or t in ('chris', 'me', 'you', 'my calendar', 'calendar')


def check_card(rec):
    c = rec['card']; out = {'card_id': c['card_id']}
    out['summary_sentences'] = len(sentences(c['summary']))
    out['two_options'] = len(c['options']) == 2
    msgs, bad_to = [], []
    for o in c['options']:
        for a in o['actions']:
            if not resolves(a['to'], rec['thread_title']): bad_to.append(a['to'])
            if a['verb'] != 'calendar': msgs.append(a['text'])
    out['unresolved_recipients'] = bad_to
    out['msg_chars'] = [len(m) for m in msgs]
    out['msg_sentences'] = [len(sentences(m)) for m in msgs]
    out['greeting'] = sum(bool(GREET.search(m)) for m in msgs)
    out['signoff'] = sum(bool(SIGNOFF.search(m)) for m in msgs)
    out['apology'] = sum(bool(SORRY.search(m)) for m in msgs)
    out['pii'] = [m[:80] for m in msgs if PII.search(m)]
    out['placeholders'] = sum(len(re.findall(r'\[[^\]]{2,40}\]', m)) for m in msgs)
    return out


_SIDX = {}
def _sidx(day):
    if day not in _SIDX: _SIDX[day] = K.segment_index([day])
    return _SIDX[day]


def event_bursts(e):
    """Segments holding the event's trigger messages (or, failing that, its inbound evidence) on the event's day."""
    ids = [i for i in (e.get('trigger_ids') or []) if i in K.BY_ID] or \
          [i for i in (e.get('all_evidence_ids') or []) if i in K.BY_ID and K.BY_ID[i]['direction'] == 'in']
    return {_sidx(K.BY_ID[i]['day']).get(i) for i in ids} - {None}


def match(cards_recs, events):
    """cards_recs: pipeline records with is_ask. Returns event_id -> [card_ids], card_id -> [event_ids]."""
    by_burst = {r['burst_key']: r['card']['card_id'] for r in cards_recs if r.get('card')}
    e2c, c2e = {}, C.defaultdict(list)
    for e in events:
        cs = sorted({by_burst[b] for b in event_bursts(e) if b in by_burst})
        e2c[e['event_id']] = cs
        for c in cs: c2e[c].append(e['event_id'])
    return e2c, dict(c2e)


def pct(a, b): return None if not b else round(100 * a / b, 1)


def metrics(recs, events, mustcatch, judgments, checks):
    m = {}
    ok = [r for r in recs if 'error' not in r]
    cards = [r for r in ok if r.get('card')]
    days = sorted({r['day'] for r in recs})
    m['days'] = days; m['bursts'] = len(recs); m['errors'] = len(recs) - len(ok)
    m['eligible'] = sum(r.get('eligible', False) for r in ok); m['cards'] = len(cards)
    m['cards_per_day'] = round(len(cards) / max(1, len(days)), 1)
    # The replay makes a card at every point where Chris replied live (needed for hit-rate). The real evening deck only
    # holds segments he had NOT replied to by the end of the day:
    eod = [r for r in cards if not r.get('cutoff_ts')]
    m['evening_deck_cards_per_day'] = round(len(eod) / max(1, len(days)), 1)
    # recall: must-catch
    cardb = {r['burst_key'] for r in cards}; elig = {r['burst_key']: r.get('eligible') for r in ok}
    mc = [x for x in mustcatch if x['day'] in days]
    mcd = [x for x in mc if x['is_decision']]
    m['mustcatch_n'] = len(mc); m['mustcatch_recall'] = pct(sum(x['burst_key'] in cardb for x in mc), len(mc))
    m['mustcatch_decision_n'] = len(mcd); m['mustcatch_decision_recall'] = pct(sum(x['burst_key'] in cardb for x in mcd), len(mcd))
    m['mustcatch_prefilter_dropped'] = sum(elig.get(x['burst_key']) is False for x in mc)
    # recall: events
    # events Chris had already decided when he wrote (his message carries it out) aren't detectable asks; they belong
    # to the voice → actions eval, not recall
    m['events_already_decided_excluded'] = sum(1 for e in events if e['date'] in days and e.get('already_decided'))
    ev = [e for e in events if e['date'] in days and e.get('keep', True) and not e.get('already_decided')]
    e2c, c2e = match(cards, ev)
    m['events_n'] = len(ev); m['events_reviewed'] = sum(e.get('reviewed', False) for e in ev)
    m['event_recall'] = pct(sum(bool(e2c[e['event_id']]) for e in ev), len(ev))
    dec = [e for e in ev if e.get('decision_source') in ('message', 'inferred', 'call_or_meeting')]
    m['event_recall_decided'] = pct(sum(bool(e2c[e['event_id']]) for e in dec), len(dec))
    asked = [e for e in ev if not e.get('chris_initiated')]
    m['events_asked_of_chris_n'] = len(asked)
    m['event_recall_asked_of_chris'] = pct(sum(bool(e2c[e['event_id']]) for e in asked), len(asked))
    m['events_chris_initiated_n'] = len(ev) - len(asked)
    m['events_split_across_cards'] = sum(len(v) > 1 for v in e2c.values())
    m['cards_matching_no_event'] = sum(1 for r in cards if r['card']['card_id'] not in c2e)
    # rule checks
    ch = list(checks.values())
    if ch:
        allc = [x for c in ch for x in c['msg_chars']]; alls = [x for c in ch for x in c['msg_sentences']]
        m['summary_two_sentences'] = pct(sum(c['summary_sentences'] == 2 for c in ch), len(ch))
        m['cards_with_unresolved_recipient'] = sum(bool(c['unresolved_recipients']) for c in ch)
        m['draft_chars_median'] = S.median(allc) if allc else None
        m['draft_chars_p90'] = sorted(allc)[int(.9 * len(allc))] if allc else None
        m['draft_over_3_sentences'] = sum(x > 3 for x in alls)
        m['drafts_with_greeting_signoff_apology'] = sum(c['greeting'] + c['signoff'] + c['apology'] for c in ch)
        m['drafts_with_pii_pattern'] = sum(len(c['pii']) for c in ch)
        m['draft_placeholders'] = sum(c['placeholders'] for c in ch)
    # judge
    J = [j for j in judgments.values() if isinstance(j, dict)]
    if J:
        n = len(J)
        m['judged'] = n
        m['summary_all_claims_supported'] = pct(sum(all(c['verdict'] == 'supported' for c in j['claims']) for j in J), n)
        m['summary_contradicted_claims'] = sum(c['verdict'] == 'contradicted' for j in J for c in j['claims'])
        m['summary_unsupported_claims'] = sum(c['verdict'] == 'unsupported' for j in J for c in j['claims'])
        m['names_asker'] = pct(sum(j['names_asker'] for j in J), n)
        m['states_ask'] = pct(sum(j['states_ask'] for j in J), n)
        m['card_precision_real_ask'] = pct(sum(j['real_ask'] for j in J), n)
        m['options_distinct'] = pct(sum(j['distinct'] for j in J), n)
        m['both_options_plausible'] = pct(sum(all(o['plausible'] for o in j['options']) for j in J), n)
        keyed = [j for j in J if any(o['hit'] != 'no_key' for o in j['options'])]
        m['keyed_cards'] = len(keyed)
        good = lambda o: o['hit'] in ('same', 'partial')
        m['hit_opt1_same'] = pct(sum(j['options'][0]['hit'] == 'same' for j in keyed), len(keyed))
        m['hit_opt1_same_or_partial'] = pct(sum(good(j['options'][0]) for j in keyed), len(keyed))
        m['hit_either_same'] = pct(sum(any(o['hit'] == 'same' for o in j['options']) for j in keyed), len(keyed))
        m['hit_either_same_or_partial'] = pct(sum(any(good(o) for o in j['options']) for j in keyed), len(keyed))
        dm = [o['draft_match'] for j in keyed for o in j['options'] if o['draft_match'] != 'na']
        m['draft_match_yes_or_partly'] = pct(sum(x in ('yes', 'partly') for x in dm), len(dm))
        m['invented_people'] = sum(len(o['invented_people']) for j in J for o in j['options'])
        m['cards_with_critical_errors'] = sum(bool(j['critical_errors']) for j in J)
    return m, e2c, c2e
