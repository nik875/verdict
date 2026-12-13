"""Aggregate data for the two figures (inbound messages per day by platform, channel/person, category)."""
import json, collections as C, datetime as D, re, glob, os, sys
P = lambda s: D.datetime.fromisoformat(s.replace('Z', '+00:00'))
NAME = re.compile(r'\bchris\b|@chris', re.I)
ms = [json.loads(l) for l in open('data/A_attention/messages.jsonl')]
# rebuild episodes exactly as episodes.py did, keeping member ids
th = C.defaultdict(list)
for m in ms:
    if m['source'] != 'email': th[(m['account'], m['thread_id'])].append(m)
eps = []
for v in th.values():
    v.sort(key=lambda m: m['ts']); cur = [v[0]]
    for a, b in zip(v, v[1:]):
        if (P(b['ts']) - P(a['ts'])).total_seconds() > 6 * 3600: eps.append(cur); cur = []
        cur.append(b)
    eps.append(cur)
keep = [e for e in eps if any(m['direction'] == 'out' for m in e) or e[0]['thread_type'] == 'dm'
        or any(NAME.search(m['body']) for m in e if m['direction'] == 'in')]
cl = {r['ep']: r for r in json.load(open('analysis/clustered.json'))}
assert len(keep) == len(cl)
msg_cat = {}
for i, e in enumerate(keep):
    r = cl[f'e{i:04d}']; assert r['thread'] == e[0]['thread_title'] and r['start'] == e[0]['ts_local'][:16]
    for m in e: msg_cat[m['id']] = r['cluster']
eng = {r['id']: (r['direct'] or r['burst']) for r in json.load(open('analysis/engagement.json'))}
inb = [m for m in ms if m['direction'] == 'in']
chat = [m for m in inb if m['source'] != 'email']; email = [m for m in inb if m['source'] == 'email']
days = sorted({m['ts_local'][:10] for m in ms}); nd = len(days)
plat = ['slack', 'whatsapp', 'discord', 'email', 'linkedin', 'twitter']
daily = [{'d': d, **{p: 0 for p in plat}, 'out': 0} for d in days]; ix = {d: i for i, d in enumerate(days)}
for m in ms:
    k = 'out' if m['direction'] == 'out' else m['source']; daily[ix[m['ts_local'][:10]]][k] += 1
label = lambda m: (m['thread_title'] if m['thread_type'] == 'dm' else '#' + m['thread_title'])
ch = C.defaultdict(lambda: [0, 0, ''])
for m in chat:
    x = ch[label(m)]; x[0] += 1; x[1] += eng.get(m['id'], False); x[2] = m['source']
top = sorted(ch.items(), key=lambda kv: -kv[1][0])
by_channel = [{'k': k, 'src': v[2], 'n': v[0], 'perday': round(v[0] / nd, 1), 'eng': round(100 * v[1] / v[0])} for k, v in top[:14]]
rest = top[14:]; rn = sum(v[0] for _, v in rest); re_ = sum(v[1] for _, v in rest)
by_channel.append({'k': f'{len(rest)} other chats and channels', 'src': 'mixed', 'n': rn, 'perday': round(rn / nd, 1), 'eng': round(100 * re_ / rn)})
cat = C.defaultdict(lambda: [0, 0])
for m in chat:
    x = cat[msg_cat.get(m['id'], 'uninvolved_group')]; x[0] += 1; x[1] += eng.get(m['id'], False)
by_cat = sorted(({'k': k, 'n': v[0], 'perday': round(v[0] / nd, 1), 'eng': round(100 * v[1] / v[0])} for k, v in cat.items()), key=lambda x: -x['n'])
pc = C.Counter(m['source'] for m in chat)
by_plat = [{'k': p, 'n': pc[p], 'perday': round(pc[p] / nd, 1), 'eng': round(100 * sum(eng.get(m['id'], False) for m in chat if m['source'] == p) / max(pc[p], 1))} for p in plat if p != 'email']
eday = C.Counter(m['ts_local'][:10] for m in email)
# Automated senders. The vendor-specific list comes from the data, so it lives in the gitignored private/auto_senders.txt
# (one regex alternation); without it only generic no-reply patterns count.
_AUTO = 'private/auto_senders.txt'
auto = re.compile(open(_AUTO).read().strip() if os.path.exists(_AUTO) else r'noreply|no-reply|notifications|calendar', re.I)
out = dict(days=nd, first=days[0], last=days[-1], chat_in=len(chat), chat_perday=round(len(chat) / nd, 1),
           engaged_perday=round(sum(eng.values()) / nd, 1), out_perday=round(sum(1 for m in ms if m['direction'] == 'out') / nd, 1),
           email_days=dict(sorted(eday.items())), email_auto_pct=round(100 * sum(bool(auto.search(m['sender'])) for m in email) / len(email)),
           daily=daily, by_plat=by_plat, by_channel=by_channel, by_cat=by_cat)
json.dump(out, open('analysis/figdata.json', 'w'), ensure_ascii=False, indent=0)
print({k: v for k, v in out.items() if k not in ('daily',)})
