"""The historical corpus: messages, bursts, the no-peeking cutoff, and the context shown to the pipeline.

A burst is one thread's messages on one local (Central time) day. In replay it is cut at the decision point: just
before Chris's first message that follows an inbound one. Everything after that point is the answer key.
"""
import json, os, re, collections as C, datetime as D

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')

MSGS = [json.loads(l) for l in open(os.path.join(DATA, 'A_attention', 'messages.jsonl'))]
for _m in MSGS: _m['day'] = _m['ts_local'][:10]
BY_ID = {m['id']: m for m in MSGS}
THREADS = C.defaultdict(list)
for _m in MSGS: THREADS[_m['thread_id']].append(_m)
for _v in THREADS.values(): _v.sort(key=lambda m: m['ts'])

NAME = re.compile(r'\bchris\b|@chris', re.I)


def burst_key(m): return f"{m['thread_id']}|{m['day']}"


def bursts_for_day(day: str):
    """All bursts on a day, each a list of messages sorted by time."""
    b = C.defaultdict(list)
    for m in MSGS:
        if m['day'] == day: b[burst_key(m)].append(m)
    return {k: sorted(v, key=lambda m: m['ts']) for k, v in b.items()}


def segments_for_day(day: str):
    """Split each thread-day at every reply from Chris. Each segment is what the app would show just before Chris acted:
    `visible` runs from the end of his previous reply (which is included as context) up to just before his next reply.
    `after` is everything from that reply on. A segment that ends without a reply from Chris is cut at the end of the day.
    Returns {segment_key: (visible, after)}. Only segments with at least one inbound message are kept."""
    out = {}
    for k, b in bursts_for_day(day).items():
        n, cur, seen_in = 0, [], False
        for i, m in enumerate(b):
            if m['direction'] == 'out' and seen_in:
                out[f'{k}|{n}'] = (cur, b[i:]); n += 1; cur, seen_in = [], False
            cur.append(m); seen_in = seen_in or m['direction'] == 'in'
        if seen_in: out[f'{k}|{n}'] = (cur, [])
    return out


def segment_index(days):
    """message id -> segment key, for the visible messages of every segment on these days."""
    idx = {}
    for d in days:
        for k, (vis, _) in segments_for_day(d).items():
            for m in vis: idx.setdefault(m['id'], k)
    return idx


def cutoff(burst):
    """Split a burst at the decision point. Returns (visible, after): after starts at Chris's first reply to an inbound."""
    seen_in = False
    for i, m in enumerate(burst):
        if m['direction'] == 'in': seen_in = True
        elif seen_in: return burst[:i], burst[i:]
    return burst, []


def chris_recent_in_thread(thread_id, before_ts, days=30):
    t0 = (D.datetime.fromisoformat(before_ts.replace('Z', '+00:00')) - D.timedelta(days=days)).isoformat()
    return any(m['direction'] == 'out' and t0 <= m['ts'] < before_ts for m in THREADS[thread_id])


def eligible(visible):
    """Cost prefilter, not importance triage. Skip bursts where an ask *to Chris* is impossible: no inbound message, or
    a group thread where Chris hasn't posted in 30 days and isn't named. DMs and email always pass. Its effect on recall
    is measured in the eval (prefilter_dropped)."""
    inb = [m for m in visible if m['direction'] == 'in']
    if not inb: return False
    m0 = visible[0]
    if any(m['direction'] == 'out' for m in visible): return True  # someone is replying to Chris
    if m0['thread_type'] in ('dm', 'email') or m0['source'] == 'email': return True
    if any(NAME.search(m['body']) or m.get('mentions_chris') for m in inb): return True
    return chris_recent_in_thread(m0['thread_id'], m0['ts'])


def fmt(m, limit=1500):
    who = 'CHRIS' if m['direction'] == 'out' else m['sender']
    body = ' '.join(m['body'].split())[:limit]
    return f"[{m['id']}] {m['ts_local'][:16].replace('T', ' ')} {who}: {body}"


def prior_context(thread_id, before_ts, n=12):
    prev = [m for m in THREADS[thread_id] if m['ts'] < before_ts][-n:]
    return [fmt(m, 500) for m in prev]


def after_messages(thread_id, from_ts, days=3):
    """Chris's own messages in the thread after the cutoff, within `days`. Answer key for options and drafts."""
    t1 = (D.datetime.fromisoformat(from_ts.replace('Z', '+00:00')) + D.timedelta(days=days)).isoformat()
    return [m for m in THREADS[thread_id] if m['direction'] == 'out' and from_ts <= m['ts'] <= t1]


# Known chat names and people, for checking that recipients exist (no invented people)
CHAT_TITLES = sorted({m['thread_title'] for m in MSGS if m['thread_title'] and m['source'] != 'email'})
_people = json.load(open(os.path.join(DATA, 'C_agents_people', 'people.json')))
PEOPLE = sorted({p['name'] for p in _people['people']} | {p['name'] for p in _people['control_room_people']}
                | {m['sender'] for m in MSGS if m['direction'] == 'in' and m['source'] != 'email'})

# Who's who for the prompts. The real roster comes from the dataset, so it lives in the gitignored private/roster.md;
# without it the prompts get a generic placeholder and still run.
ROSTER_FILE = os.path.join(ROOT, 'private', 'roster.md')
ROSTER = (open(ROSTER_FILE).read().rstrip('\n') if os.path.exists(ROSTER_FILE) else
          """Chris is CEO of EquiStamp (an AI evaluation company) and of MAIP (a nonprofit).
Key people: no roster loaded (put it in private/roster.md). Use only the names that appear in the messages.""")
