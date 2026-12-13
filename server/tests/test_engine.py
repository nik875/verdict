"""Recipients, Later slots, expiry, purge, push and a whole simulated day."""
import collections
import datetime as D

from app import later as L
from app.push import Push, RecordingSender
from app.recipients import card_context, resolve
from app.timeutil import iso, local, parse

from conftest import EQ, IDS, first


def _ctx(sim):
    ch = sim.dm()
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    return ch, card_context(sim.db, sim.app.conn.slack[EQ].conv_id(ch))


def test_resolve_order(sim):
    ch, ctx = _ctx(sim)
    conn = sim.app.conn
    r = resolve(sim.db, conn, ctx, {'verb': 'slack', 'to': IDS.quiet_name, 'text': 'x'})
    assert r['target']['channel'] == ch                           # the card's own DM
    r = resolve(sim.db, conn, ctx, {'verb': 'slack', 'to': IDS.quiet_channel_name, 'text': 'x'})
    assert r['target']['channel'] == IDS.quiet_channel and r['who'] == IDS.quiet_channel_name
    r = resolve(sim.db, conn, ctx, {'verb': 'slack', 'to': first(IDS.other_name), 'text': 'x'})
    assert r['who'] == IDS.other_name
    r = resolve(sim.db, conn, ctx, {'verb': 'slack', 'to': IDS.both_name, 'text': 'x'})
    assert r['target']['account'] == EQ                           # card's workspace first
    r = resolve(sim.db, conn, ctx, {'verb': 'slack', 'to': 'Nobody McNoone', 'text': 'x'})
    assert 'blocked' in r
    r = resolve(sim.db, conn, ctx, {'verb': 'email', 'to': 'stranger@example.com', 'text': 'x'})
    assert 'blocked' in r
    r = resolve(sim.db, conn, ctx, {'verb': 'email', 'to': 'Nobody McNoone', 'text': 'x'})
    assert 'blocked' in r
    # a colleague named in an email draft always gets a Slack DM: internal hand-offs never go by email
    r = resolve(sim.db, conn, ctx, {'verb': 'email', 'to': IDS.quiet_name, 'text': 'x'})
    assert r['verb'] == 'slack' and r['who'] == IDS.quiet_name and r['target']['type'] == 'slack'
    # an email correspondent's name resolves to their address
    row = next((x for x in sim.db.all("SELECT sender, sender_id FROM messages WHERE source='email' AND is_chris=0 "
                                      "AND sender_id LIKE '%@%'") if x['sender'] and ' ' in x['sender']), None)
    if row:
        from app.recipients import _slack_person, email_addr
        hits = {email_addr(x['sender_id']) for x in sim.db.all(
            "SELECT sender_id FROM messages WHERE source='email' AND is_chris=0 AND sender=?", (row['sender'],))}
        if len(hits) == 1 and not _slack_person(conn, EQ, row['sender']):
            r = resolve(sim.db, conn, ctx, {'verb': 'email', 'to': row['sender'], 'text': 'x'})
            assert r['target'] == {'type': 'email', 'to': hits.pop(), 'subject': ctx.get('conv_title') or ''}
    # "A & B" is one message to a new group chat with both of them
    r = resolve(sim.db, conn, ctx, {'verb': 'slack', 'to': f'{first(IDS.ea_name)} & {IDS.other_name}', 'text': 'x'})
    assert r['target'] == {'type': 'slack', 'account': EQ, 'users': [IDS.ea, IDS.user(IDS.other_name)]}
    assert r['who'] == f'{IDS.ea_name} & {IDS.other_name}'
    r = resolve(sim.db, conn, ctx, {'verb': 'slack', 'to': f'{IDS.ea_name} & Nobody McNoone', 'text': 'x'})
    assert r['blocked'] == "Can't find Nobody McNoone on Slack"
    r = resolve(sim.db, conn, ctx, {'verb': 'discord', 'to': 'x', 'text': 'x'})
    assert r['blocked'] == "Discord isn't connected yet"


def test_suggest_avoids_busy_and_off_hours(sim):
    g = sim.app.google
    now = parse('2026-12-11T22:30:00.000Z')   # Fri 16:30 Central
    s = L.suggest(g, None, now, 60)
    st, en = parse(s['start']), parse(s['end'])
    assert en - st == D.timedelta(minutes=60)
    lt = local(st)
    assert lt.weekday() < 5 and 9 <= lt.hour and local(en).hour <= 18
    busy = L.busy(g, st, en)
    assert busy == []


def test_expire_and_purge(sim):
    ch = sim.dm()
    sim.say(ch, 'Can you approve the Q1 budget?')
    sim.tick(120)
    (c,) = sim.cards(ch)
    out = sim.engine.tick(sim.now + D.timedelta(days=7, minutes=5))
    assert out['expired'] >= 1 and sim.card(c['id'])['state'] == 'expired'
    sim.engine.purge(sim.now + D.timedelta(days=9))
    assert sim.db.one("SELECT text FROM messages WHERE conv_id LIKE ?", (f'%{ch}',))['text'] == ''


def test_push_drops_gone_subscriptions(sim):
    class Gone(RecordingSender):
        def send(self, sub, payload):
            super().send(sub, payload)
            return 410 if 'gone' in sub['endpoint'] else 201
    sender = Gone()
    p = Push(sim.db, sender, sim.app.clock)
    p.subscribe({'endpoint': 'https://push.example/ok', 'keys': {}})
    p.subscribe({'endpoint': 'https://push.example/gone', 'keys': {}})
    card = {'id': 'cX', 'content': {'asker': 'Pat', 'title': 'Budget', 'summary': 'Approve it?'}}
    p.notify(card, 'new')
    assert [s['endpoint'] for s in sim.db.all('SELECT endpoint FROM push_subscriptions')] == ['https://push.example/ok']
    assert sender.sent[0][1]['title'] == 'Pat · Budget'
    assert sim.db.one('SELECT delivered FROM pushes ORDER BY id DESC')['delivered'] == 1


def test_push_switched_off_delivers_nothing(sim):
    sender = RecordingSender()
    p = Push(sim.db, sender, sim.app.clock)
    p.subscribe({'endpoint': 'https://push.example/ok', 'keys': {}})
    card = {'id': 'cX', 'content': {'asker': 'Pat', 'title': 'Budget', 'summary': 'Approve it?'}}
    p.enabled = False
    p.notify(card, 'new')
    assert sender.sent == [] and sim.db.one('SELECT delivered FROM pushes ORDER BY id DESC')['delivered'] == 0
    p.enabled = True
    p.notify(card, 'new')
    assert len(sender.sent) == 1


def test_full_day_runs_clean(sim):
    """Thursday Dec 10 08:00 to Friday 08:00 Central, ticking every 5 minutes, deciding every new card."""
    end = sim.now + D.timedelta(days=1)
    decided = 0
    while sim.now < end:
        sim.tick(300)
        for c in sim.cards(state='open'):
            try:
                sim.actions.decide(c['id'], 'left', fills={'[time]': 'Tuesday 2pm'})
                decided += 1
            except Exception as e:   # blocked, unresolvable or option-less cards stay open
                assert getattr(e, 'status', None) in (400, 409, 422), e
    sim.tick(10)
    states = collections.Counter(r['state'] for r in sim.db.all('SELECT state FROM cards'))
    assert decided > 0 and states['decided'] >= decided - states['open']
    assert not sim.db.one("SELECT 1 FROM outbox WHERE status='pending'")
    assert not sim.db.one("SELECT 1 FROM outbox WHERE status='failed'")


def test_cut_off_email_previews_are_detected():
    from app.stubs.history import is_cut_off
    assert is_cut_off('Hi Chris, I wanted to reach out about booking an intro call. Here is the link')
    assert is_cut_off('x' * 195 + '.')
    assert not is_cut_off('Newly announced events addressing existential risk from AI.')
