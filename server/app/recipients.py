"""Turning a drafted action's `to` (a name) into a concrete destination. Code does this, never the model, and anything
it can't resolve is blocked with a reason the card shows, so a draft can never go to a guessed address.

Resolution order for `slack`:
  1. the card's own conversation (its title, or the asker in a DM);
  2. a channel name in any connected workspace;
  3. a person, by full name or a unique first name, in the card's workspace first, then the others (sent as a DM).
For `email`: the asker or the thread's sender means a reply in the thread. Anyone else who is on Slack (by name, or by
the name their address uses in email) is a colleague and gets a Slack DM instead: internal hand-offs never go by email.
Otherwise an address must be a known correspondent, and a name must match exactly one correspondent's name (full, or a
unique first name). `calendar` is Chris's own calendar. Every other network (Beeper) isn't connected yet.
"""
from __future__ import annotations

import json
import re

NO_SCHEDULING = "Scheduling is off: no Google Calendar is connected"
NO_SCHEDULING_NOTE = ("SCHEDULING IS OFF: Chris has no calendar connected (no Google). Never use the `calendar` verb, never "
                      "suggest blocking or setting aside time, and never use the `[time]` placeholder: there is no "
                      "time picker. For a request for his time, reply with a message only (for example, ask them to "
                      "propose times, or offer a day in words).")
CONNECTED_VERBS = {'slack', 'email', 'calendar'}
VERB_LABEL = {'slack': 'Slack', 'email': 'Email', 'calendar': 'Calendar', 'discord': 'Discord',
              'whatsapp': 'WhatsApp', 'linkedin': 'LinkedIn', 'x': 'X'}


def norm(s: str) -> str:
    return re.sub(r'[\s_\-]+', ' ', (s or '').strip().lstrip('#@').lower()).strip()


def email_addr(s: str) -> str:
    m = re.search(r'<([^>]+@[^>]+)>', s or '')
    return (m.group(1) if m else (s or '').strip()).lower()


def card_context(db, conv_id: str) -> dict:
    """What recipient resolution needs to know about a card's conversation, from its newest inbound message."""
    m = db.one('SELECT * FROM messages WHERE conv_id=? AND is_chris=0 ORDER BY ts DESC LIMIT 1', (conv_id,)) \
        or db.one('SELECT * FROM messages WHERE conv_id=? ORDER BY ts DESC LIMIT 1', (conv_id,))
    ref = json.loads(m['ref'])
    return {'source': m['source'], 'account': m['account'], 'conv_id': conv_id, 'conv_title': m['conv_title'],
            'conv_type': m['conv_type'], 'asker': m['sender'], 'ref': ref}


def _slack_person(conn, account: str, name: str):
    order = [account] + [a for a in conn.slack if a != account] if account in conn.slack else list(conn.slack)
    n = norm(name)
    for acc in order:
        sa = conn.slack[acc]
        full = [(u, nm) for u, nm in sa.users.items() if norm(nm) == n and u != sa.chris]
        if len(full) == 1:
            return acc, full[0]
        first = [(u, nm) for u, nm in sa.users.items() if norm(nm).split(' ')[0] == n and u != sa.chris]
        if len(first) == 1:
            return acc, first[0]
    return None


def _slack_channel(conn, account: str, name: str):
    n = norm(name)
    order = [account] + [a for a in conn.slack if a != account] if account in conn.slack else list(conn.slack)
    for acc in order:
        for cid, c in conn.slack[acc].channels.items():
            if not c.get('is_im') and norm(c.get('name', '')) == n:
                return acc, cid, c.get('name')
    return None


def resolve(db, conn, ctx: dict, action: dict) -> dict:
    """Returns the action with `target` (a JSON-able destination) and `who` (display name), or with `blocked`."""
    verb, to = action.get('verb'), action.get('to') or ''
    out = dict(action, who=to)
    if verb not in CONNECTED_VERBS:
        return dict(out, blocked=f"{VERB_LABEL.get(verb, verb)} isn't connected yet")
    if verb == 'calendar':
        if not conn.google:
            return dict(out, who='You', blocked=NO_SCHEDULING)
        return dict(out, who='You', target={'type': 'calendar'})
    n = norm(to)
    if verb == 'slack':
        if ctx['source'] == 'slack':
            mine = {norm(ctx['conv_title'])} | ({norm(ctx['asker'])} if ctx['conv_type'] == 'dm' else set())
            if n in mine or n in ('reply', 'this chat', 'this thread'):
                sa = conn.slack.get(ctx['account'])
                if sa:
                    return dict(out, who=ctx['conv_title'], target={
                        'type': 'slack', 'account': ctx['account'], 'channel': ctx['ref']['channel'],
                        'thread_ts': ctx['ref'].get('thread_ts')})
        if ' & ' in to:   # one message to a new group chat with several people
            people = [_slack_person(conn, ctx['account'], nm) for nm in to.split(' & ')]
            if not all(people):
                missing = [nm for nm, p in zip(to.split(' & '), people) if not p]
                return dict(out, blocked=f"Can't find {', '.join(missing)} on Slack")
            accs = {acc for acc, _ in people}
            if len(accs) > 1:
                return dict(out, blocked=f"{to} aren't on the same Slack")
            return dict(out, who=' & '.join(nm for _, (_, nm) in people), target={
                'type': 'slack', 'account': accs.pop(), 'users': [uid for _, (uid, _) in people]})
        ch = _slack_channel(conn, ctx['account'], to)
        if ch:
            return dict(out, who='#' + ch[2].lstrip('#'), target={'type': 'slack', 'account': ch[0], 'channel': ch[1]})
        p = _slack_person(conn, ctx['account'], to)
        if p:
            acc, (uid, name) = p
            return dict(out, who=name, target={'type': 'slack', 'account': acc, 'user': uid})
        return dict(out, blocked=f"Can't find {to} on Slack")
    # email
    if not conn.google:
        return dict(out, blocked="Email isn't connected yet")
    if ctx['source'] == 'email':
        sender = ctx['ref'].get('from', '')
        if n in (norm(ctx['asker']), norm(email_addr(sender)), 'reply') or \
                (n and n in norm(sender)):
            subj = ctx['ref'].get('subject', '')
            return dict(out, who=ctx['asker'], target={
                'type': 'email', 'to': email_addr(sender), 'subject': subj if subj.lower().startswith('re:') else f'Re: {subj}',
                'thread_id': ctx['ref'].get('thread_id'), 'in_reply_to': ctx['ref'].get('message_id')})
    # anyone on Slack is a colleague: internal hand-offs always go to them as a Slack DM, never by email
    addr = email_addr(to)
    names = [to] if '@' not in addr else [r['sender'] for r in db.all(
        "SELECT DISTINCT sender FROM messages WHERE source='email' AND lower(sender_id) LIKE ?", (f'%{addr}%',))]
    for nm in names:
        p = _slack_person(conn, ctx['account'], nm)
        if p:
            acc, (uid, name) = p
            return dict(out, verb='slack', who=name, target={'type': 'slack', 'account': acc, 'user': uid})
    if '@' in addr:
        if names:
            return dict(out, who=addr, target={'type': 'email', 'to': addr, 'subject': ctx.get('conv_title') or ''})
    else:
        hit = _email_person(db, to)
        if hit:
            return dict(out, who=hit[0], target={'type': 'email', 'to': hit[1], 'subject': ctx.get('conv_title') or ''})
    return dict(out, blocked=f"Can't email {to}: not a known correspondent")


def _email_person(db, name: str):
    """(display name, address) of the one email correspondent with this full or first name, else None."""
    n = norm(name)
    pairs = [(r['sender'], email_addr(r['sender_id'])) for r in db.all(
        "SELECT DISTINCT sender, sender_id FROM messages WHERE source='email' AND is_chris=0")]
    pairs = [(nm, a) for nm, a in pairs if nm and '@' in a]
    for match in (lambda nm: norm(nm) == n, lambda nm: norm(nm).split(' ')[0] == n):
        hits = {a: nm for nm, a in pairs if match(nm)}
        if len(hits) == 1:   # one address, however many spellings of the name
            a, nm = hits.popitem()
            return nm, a
    return None


def resolve_all(db, conn, ctx: dict, actions: list[dict]) -> list[dict]:
    return [resolve(db, conn, ctx, a) for a in actions]
