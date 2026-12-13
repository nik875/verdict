"""A stand-in for Chris's Gmail and Google Calendar, answered from the historical export as of the simulated time of each
call. Method names follow the REST resources (gmail users.history.list, calendar freeBusy.query, ...) and return the
same JSON shapes, so the production client is a thin wrapper with the same methods.

Gmail: a message is visible once its time is at or before now. Messages the app sends are added at the time they're
sent, with the SENT label. Every inbound message starts UNREAD (the export's read flags are a snapshot from Dec 12, not
the state at the simulated time).

Calendar: the export is a snapshot without creation times, so all its events are visible at every simulated time.
Events the app inserts are kept in memory.
"""
from __future__ import annotations

import itertools
import threading

from ..timeutil import iso, parse
from . import history as H


class GoogleStub:
    def __init__(self, clock, chris_from: str | None = None):
        self.clock = clock
        # as in SlackStub: Chris's own sent mail from the export after the install time is left out
        self._hist = [e for e in H.emails() if not (chris_from and e.outbound and e.iso >= chris_from)]
        self._lock = threading.RLock()
        self.sent: list[H.Email] = []
        self.labels: dict[str, set] = {}       # message id -> labels, once touched
        self.app_events: dict[str, dict] = {}  # events the app inserted
        self._ids = itertools.count(1)
        self.calls: list[tuple[str, dict]] = []

    def _log(self, name, **p):
        self.calls.append((name, p))

    def _now(self): return iso(self.clock.now())

    # ---- Gmail ------------------------------------------------------------------------------------------------------
    def _all(self):
        return sorted(self._hist + self.sent, key=lambda e: (e.iso, e.id))

    def _visible(self):
        now = self._now()
        return [e for e in self._all() if e.iso <= now]

    def _labels(self, e: H.Email):
        if e.id not in self.labels:
            self.labels[e.id] = {'SENT'} if e.outbound else {'INBOX', 'UNREAD'}
        return self.labels[e.id]

    def gmail_profile(self):
        with self._lock:
            self._log('gmail.users.getProfile')
            return {'emailAddress': H.CHRIS_EMAIL, 'historyId': str(len(self._visible()))}

    def gmail_history(self, start_history_id: str):
        with self._lock:
            self._log('gmail.users.history.list', startHistoryId=start_history_id)
            vis = self._visible()
            start = int(start_history_id)
            added = [{'id': str(i + 1), 'messagesAdded': [{'message': {'id': e.id, 'threadId': e.thread_id,
                                                                      'labelIds': sorted(self._labels(e))}}]}
                     for i, e in enumerate(vis) if i + 1 > start]
            return {'history': added, 'historyId': str(len(vis))}

    def gmail_list(self, after_epoch: int):
        """users.messages.list with q=after:<epoch>."""
        with self._lock:
            self._log('gmail.users.messages.list', q=f'after:{after_epoch}')
            ms = [e for e in self._visible() if parse(e.iso).timestamp() > after_epoch]
            return {'messages': [{'id': e.id, 'threadId': e.thread_id} for e in reversed(ms)]}

    def gmail_get(self, msg_id: str):
        with self._lock:
            self._log('gmail.users.messages.get', id=msg_id)
            e = next((e for e in self._visible() if e.id == msg_id), None)
            if not e: return {'error': {'code': 404, 'message': 'Requested entity was not found.'}}
            to = H.CHRIS_EMAIL if not e.outbound else e.sender
            frm = e.sender if not e.outbound else H.CHRIS_EMAIL
            return {'id': e.id, 'threadId': e.thread_id, 'labelIds': sorted(self._labels(e)), 'snippet': e.snippet,
                    'internalDate': str(int(parse(e.iso).timestamp() * 1000)),
                    'payload': {'headers': [{'name': 'From', 'value': frm}, {'name': 'To', 'value': to},
                                            {'name': 'Subject', 'value': e.subject},
                                            {'name': 'Message-ID', 'value': f'<{e.id}@mail.gmail.com>'}]}}

    def gmail_modify(self, msg_id: str, add_labels=(), remove_labels=()):
        with self._lock:
            self._log('gmail.users.messages.modify', id=msg_id, add=list(add_labels), remove=list(remove_labels))
            e = next((e for e in self._visible() if e.id == msg_id), None)
            if not e: return {'error': {'code': 404, 'message': 'Requested entity was not found.'}}
            lab = self._labels(e)
            lab |= set(add_labels); lab -= set(remove_labels)
            return {'id': e.id, 'threadId': e.thread_id, 'labelIds': sorted(lab)}

    def gmail_send(self, to: str, subject: str, body: str, thread_id: str | None = None, in_reply_to: str | None = None,
                   html: str | None = None):
        with self._lock:
            self._log('gmail.users.messages.send', to=to, subject=subject, body=body, threadId=thread_id,
                      inReplyTo=in_reply_to, html=html)
            mid = f'sent{next(self._ids):06d}'
            e = H.Email(f'sent:{mid}', mid, thread_id or mid, self._now(), H.CHRIS_EMAIL, subject, body, True, 0)
            self.sent.append(e)
            return {'id': mid, 'threadId': e.thread_id, 'labelIds': ['SENT']}

    # ---- Calendar ---------------------------------------------------------------------------------------------------
    def _events(self):
        out = []
        for ev in H.calendar_events():
            out.append({'id': ev['id'], 'summary': ev['title'], 'start': {'dateTime': ev['start']},
                        'end': {'dateTime': ev['end']}, 'allDay': ev.get('all_day', False),
                        'transparency': 'transparent' if ev.get('all_day') else 'opaque',
                        'responseStatus': ev.get('my_response')})
        return out + list(self.app_events.values())

    def calendar_list(self, time_min: str, time_max: str):
        with self._lock:
            self._log('calendar.events.list', timeMin=time_min, timeMax=time_max)
            lo, hi = parse(time_min), parse(time_max)
            items = [e for e in self._events() if parse(e['end']['dateTime']) > lo and parse(e['start']['dateTime']) < hi]
            return {'items': sorted(items, key=lambda e: parse(e['start']['dateTime']))}

    def calendar_freebusy(self, time_min: str, time_max: str):
        with self._lock:
            self._log('calendar.freebusy.query', timeMin=time_min, timeMax=time_max)
            lo, hi = parse(time_min), parse(time_max)
            busy = []
            for e in self._events():
                if e.get('transparency') == 'transparent' or e.get('responseStatus') == 'declined':
                    continue
                s, en = parse(e['start']['dateTime']), parse(e['end']['dateTime'])
                if en > lo and s < hi:
                    busy.append({'start': iso(max(s, lo)), 'end': iso(min(en, hi))})
            return {'calendars': {'primary': {'busy': sorted(busy, key=lambda b: b['start'])}}}

    def calendar_insert(self, event: dict):
        with self._lock:
            self._log('calendar.events.insert', event=event)
            eid = f'app{next(self._ids):06d}'
            ev = dict(event, id=eid, transparency='opaque')
            self.app_events[eid] = ev
            return ev

    def calendar_delete(self, event_id: str):
        with self._lock:
            self._log('calendar.events.delete', eventId=event_id)
            if event_id not in self.app_events:
                return {'error': {'code': 404, 'message': 'Not Found'}}
            del self.app_events[event_id]
            return {}
