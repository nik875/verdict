"""The stubs answer from the historical export as of the simulated time of each call."""
import datetime as D

from app.stubs.google_stub import GoogleStub
from app.stubs.slack_stub import SlackStub
from app.timeutil import SimClock, iso, parse

from conftest import IDS, START


def test_slack_history_is_cut_at_sim_time():
    clock = SimClock(START, paused=True)
    s = SlackStub('slack:equistamp', clock)
    ch = IDS.busy   # the busiest channel
    before = s.call('conversations.history', channel=ch, limit=1000)['messages']
    assert before, 'expected history before the start'
    assert all(float(m['ts']) <= START.timestamp() for m in before)
    clock.advance(3 * 86400)
    after = s.call('conversations.history', channel=ch, limit=1000)['messages']
    assert len(after) > len(before)
    assert [float(m['ts']) for m in after] == sorted((float(m['ts']) for m in after), reverse=True)


def test_slack_auth_and_unknown_method():
    s = SlackStub('slack:maip', SimClock(START, paused=True))
    a = s.call('auth.test')
    assert a['ok'] and a['team_id'] == 'TMAIPSLAK' and a['user_id'] == 'UCHRISMAP'
    assert s.call('admin.users.remove')['error'] == 'unknown_method'


def test_slack_post_shows_in_history_and_events():
    clock = SimClock(START, paused=True)
    s = SlackStub('slack:equistamp', clock)
    r = s.call('chat.postMessage', channel=IDS.ea_dm, text='hello')
    assert r['ok']
    hist = s.call('conversations.history', channel=IDS.ea_dm, limit=5)['messages']
    assert hist[0]['ts'] == r['ts'] and hist[0]['user'] == 'UCHRISEQS'
    assert not any(e["event"]["ts"] == r["ts"] for e in s.events_between(iso(START - D.timedelta(seconds=1)), iso(START)))
    evs = s.events_between(iso(START), iso(START + D.timedelta(seconds=1)))
    assert any(e['event']['ts'] == r['ts'] for e in evs)
    assert s.call('chat.postMessage', channel='CNOPE', text='x')['error'] == 'channel_not_found'


def test_slack_events_window_has_no_overlap():
    clock = SimClock(START, paused=True)
    s = SlackStub('slack:equistamp', clock)
    a, b, c = iso(START), iso(START + D.timedelta(hours=4)), iso(START + D.timedelta(hours=8))
    e1, e2 = s.events_between(a, b), s.events_between(b, c)
    whole = s.events_between(a, c)
    assert len(e1) + len(e2) == len(whole)
    assert all(e['type'] == 'event_callback' and e['team_id'] == 'TEQUISTMP' for e in whole)


def test_conversations_open_creates_dm_once():
    s = SlackStub('slack:equistamp', SimClock(START, paused=True))
    a = s.call('conversations.open', users=IDS.quiet)['channel']['id']
    b = s.call('conversations.open', users=IDS.quiet)['channel']['id']
    assert a == b and a.startswith('D')
    assert s.call('conversations.open', users=IDS.ea)['channel']['id'] == IDS.ea_dm   # existing DM with the assistant
    assert s.call('conversations.info', channel=a)['ok']


def test_gmail_visibility_and_history():
    clock = SimClock(parse('2026-12-10T00:00:00.000Z'), paused=True)
    g = GoogleStub(clock)
    h0 = g.gmail_profile()['historyId']
    assert g.gmail_history(h0)['history'] == [] or all('messagesAdded' in x for x in g.gmail_history(h0)['history'])
    clock.advance(86400)
    hist = g.gmail_history(h0)
    added = [a['message']['id'] for h in hist['history'] for a in h['messagesAdded']]
    assert added, 'emails should arrive during Dec 10'
    m = g.gmail_get(added[0])
    assert 'UNREAD' in m['labelIds'] and m['internalDate']
    assert int(m['internalDate']) / 1000 <= clock.now().timestamp()
    g.gmail_modify(added[0], remove_labels=['UNREAD'])
    assert 'UNREAD' not in g.gmail_get(added[0])['labelIds']


def test_gmail_future_message_is_404():
    clock = SimClock(parse('2026-12-10T00:00:00.000Z'), paused=True)
    g = GoogleStub(clock)
    clock.advance(3 * 86400)
    last = g.gmail_list(0)['messages'][0]['id']
    clock.set(parse('2026-12-09T00:00:00.000Z'))
    assert 'error' in g.gmail_get(last)


def test_calendar_freebusy_and_app_events():
    clock = SimClock(START, paused=True)
    g = GoogleStub(clock)
    lo, hi = iso(START), iso(START + D.timedelta(days=7))
    busy = g.calendar_freebusy(lo, hi)['calendars']['primary']['busy']
    assert busy
    ev = g.calendar_insert({'summary': '◆ test', 'start': {'dateTime': iso(START + D.timedelta(hours=30))},
                            'end': {'dateTime': iso(START + D.timedelta(hours=31))}})
    busy2 = g.calendar_freebusy(lo, hi)['calendars']['primary']['busy']
    assert len(busy2) == len(busy) + 1
    assert g.calendar_delete(ev['id']) == {}
    assert 'error' in g.calendar_delete('not-an-app-event')


def test_conversations_open_with_two_people_opens_one_group_dm():
    s = SlackStub('slack:equistamp', SimClock(START, paused=True))
    a = s.call('conversations.open', users=f'{IDS.ea},{IDS.quiet}')['channel']['id']
    assert s.call('conversations.open', users=f'{IDS.quiet},{IDS.ea}')['channel']['id'] == a   # same people, same chat
    info = s.call('conversations.info', channel=a)['channel']
    assert info['is_mpim'] and not info['is_im']
    r = s.call('chat.postMessage', channel=a, text='Abdul, please book it.')
    ev = [e for e in s.events_between(iso(START), iso(START + D.timedelta(seconds=1))) if e['event']['ts'] == r['ts']]
    assert ev and ev[0]['event']['channel_type'] == 'mpim'


def test_chris_own_messages_after_install_never_arrive():
    """In the simulation the user is Chris: his messages in the export after the install time are left out, his
    earlier ones stay as context, and everyone else's still arrive."""
    from app.stubs import history as H
    ws = H.slack_workspaces()['slack:equistamp']
    mine = [m for m in ws.messages if m.user == ws.chris]
    cut = mine[len(mine) // 2].iso
    clock = SimClock(parse(ws.messages[-1].iso), paused=True)
    s = SlackStub('slack:equistamp', clock, cut)
    seen = s._msgs()
    assert not any(m.user == ws.chris and m.iso >= cut for m in seen)
    assert any(m.user == ws.chris and m.iso < cut for m in seen)
    assert len([m for m in seen if m.user != ws.chris]) == len([m for m in ws.messages if m.user != ws.chris])
    g = GoogleStub(clock, cut)
    assert not any(e.outbound and e.iso >= cut for e in g._all())
