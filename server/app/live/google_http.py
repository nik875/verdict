"""Gmail and Google Calendar over REST, with the same methods and return shapes as app/stubs/google_stub.py, so the
engine can't tell them apart. Acts as Chris through one OAuth refresh token (BACKEND-PLAN.md "Gmail and Calendar").

Differences from the raw API, all to match the stub:
- errors come back as Google's own `{'error': {'code', 'message'}}` body instead of raising;
- gmail_get adds `bodyText`, the plain-text body with quoted history cut, which the pipeline reads instead of the
  200-character snippet;
- calendar_list flattens what the engine reads: every event gets `start.dateTime`/`end.dateTime` (all-day events span
  local midnight to midnight and are marked transparent), and `responseStatus` is Chris's own attendee response.
"""
from __future__ import annotations

import base64
import datetime as D
import re
import threading
import time
from email.message import EmailMessage
from urllib.parse import urlencode

import httpx

from ..timeutil import CENTRAL, iso

TOKEN_URL = 'https://oauth2.googleapis.com/token'
AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
GMAIL = 'https://gmail.googleapis.com/gmail/v1/users/me/'
CAL = 'https://www.googleapis.com/calendar/v3/'
SCOPES = ['openid', 'email',
          'https://www.googleapis.com/auth/gmail.modify', 'https://www.googleapis.com/auth/gmail.send',
          'https://www.googleapis.com/auth/calendar.events', 'https://www.googleapis.com/auth/calendar.freebusy']
LIST_MAX = 500
QUOTE = re.compile(r'^\s*(On .{0,200}wrote:|-{2,}\s*Original Message\s*-{2,}|From: .+)$', re.M)


def auth_url(client_id: str, redirect_uri: str, state: str, login_hint: str | None = None) -> str:
    q = {'client_id': client_id, 'redirect_uri': redirect_uri, 'response_type': 'code', 'scope': ' '.join(SCOPES),
         'access_type': 'offline', 'prompt': 'consent', 'include_granted_scopes': 'true', 'state': state}
    if login_hint:
        q['login_hint'] = login_hint
    return f'{AUTH_URL}?{urlencode(q)}'


def exchange_code(code: str, client_id: str, client_secret: str, redirect_uri: str,
                  client: httpx.Client | None = None) -> dict:
    """The consent screen's code -> {access_token, refresh_token, expires_in, ...} (or Google's error body)."""
    http = client or httpx.Client(timeout=30)
    r = http.post(TOKEN_URL, data={'code': code, 'client_id': client_id, 'client_secret': client_secret,
                                   'redirect_uri': redirect_uri, 'grant_type': 'authorization_code'})
    return r.json()


def revoke(token: str, client: httpx.Client | None = None) -> None:
    """Give a refresh token back to Google, so it stops working (Disconnect in the account panel)."""
    (client or httpx.Client(timeout=30)).post('https://oauth2.googleapis.com/revoke', data={'token': token})


def _b64d(s: str) -> str:
    return base64.urlsafe_b64decode(s + '=' * (-len(s) % 4)).decode('utf-8', 'replace')


def _strip_html(h: str) -> str:
    h = re.sub(r'(?is)<(script|style).*?</\1>', ' ', h)
    h = re.sub(r'(?i)<br\s*/?>|</p>|</div>', '\n', h)
    h = re.sub(r'<[^>]+>', ' ', h)
    return re.sub(r'&nbsp;', ' ', h)


def body_text(payload: dict, limit: int = 6000) -> str:
    """The message's text/plain part (or its HTML, stripped), without the quoted reply history."""
    plain, html = [], []

    def walk(p):
        mt = p.get('mimeType', '')
        data = (p.get('body') or {}).get('data')
        if data and mt == 'text/plain':
            plain.append(_b64d(data))
        elif data and mt == 'text/html':
            html.append(_strip_html(_b64d(data)))
        for c in p.get('parts') or []:
            walk(c)

    walk(payload or {})
    text = '\n'.join(plain) or '\n'.join(html)
    m = QUOTE.search(text)
    if m:
        text = text[:m.start()]
    text = '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('>'))
    return re.sub(r'\n{3,}', '\n\n', text).strip()[:limit]


class GoogleHTTP:
    def __init__(self, refresh_token: str, client_id: str, client_secret: str, client: httpx.Client | None = None):
        self.refresh_token, self.client_id, self.client_secret = refresh_token, client_id, client_secret
        self.http = client or httpx.Client(timeout=30)
        self._token, self._exp = None, 0.0
        self._lock = threading.Lock()

    # ---- plumbing ---------------------------------------------------------------------------------------------------
    def _access(self, force: bool = False) -> str | None:
        with self._lock:
            if force or not self._token or time.time() > self._exp - 60:
                r = self.http.post(TOKEN_URL, data={'refresh_token': self.refresh_token, 'client_id': self.client_id,
                                                    'client_secret': self.client_secret,
                                                    'grant_type': 'refresh_token'}).json()
                if 'access_token' not in r:
                    self._token = None
                    return None
                self._token, self._exp = r['access_token'], time.time() + float(r.get('expires_in', 3600))
            return self._token

    def _req(self, method: str, url: str, params: dict | None = None, json: dict | None = None) -> dict:
        for attempt in range(3):
            try:
                tok = self._access(force=attempt > 0)
                if not tok:
                    return {'error': {'code': 401, 'message': 'Google sign-in expired; connect Google again'}}
                r = self.http.request(method, url, params=params, json=json, headers={'Authorization': f'Bearer {tok}'})
            except httpx.HTTPError as e:
                if attempt == 2:
                    return {'error': {'code': 0, 'message': f'network: {e}'}}
                time.sleep(1 + attempt)
                continue
            if r.status_code == 401 and attempt == 0:
                continue   # stale access token: refresh and retry once
            if r.status_code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            if r.status_code == 204 or not r.content:
                return {}
            try:
                body = r.json()
            except ValueError:
                body = {}
            if r.status_code >= 400 and 'error' not in body:
                body = {'error': {'code': r.status_code, 'message': r.text[:200]}}
            elif r.status_code >= 400 and isinstance(body.get('error'), str):   # the token endpoint's shape
                body = {'error': {'code': r.status_code, 'message': body.get('error_description') or body['error']}}
            return body
        return {'error': {'code': 0, 'message': 'request failed'}}

    # ---- Gmail ------------------------------------------------------------------------------------------------------
    def gmail_profile(self):
        return self._req('GET', GMAIL + 'profile')

    def gmail_history(self, start_history_id: str):
        out = {'history': []}
        token = None
        for _ in range(20):
            r = self._req('GET', GMAIL + 'history', {'startHistoryId': start_history_id, 'historyTypes': 'messageAdded',
                                                     'maxResults': 500, 'pageToken': token})
            if 'error' in r:
                return r
            out['history'] += r.get('history', [])
            out['historyId'] = r.get('historyId', start_history_id)
            token = r.get('nextPageToken')
            if not token:
                break
        return out

    def gmail_list(self, after_epoch: int):
        """users.messages.list with q=after:<epoch>, newest first, up to LIST_MAX (no spam, promotions or social)."""
        q = f'after:{after_epoch} -in:spam -in:trash -in:drafts -category:promotions -category:social'
        msgs, token = [], None
        while len(msgs) < LIST_MAX:
            r = self._req('GET', GMAIL + 'messages', {'q': q, 'maxResults': 100, 'pageToken': token})
            if 'error' in r:
                return r if not msgs else {'messages': msgs}
            msgs += r.get('messages', [])
            token = r.get('nextPageToken')
            if not token:
                break
        return {'messages': msgs[:LIST_MAX]}

    def gmail_get(self, msg_id: str):
        m = self._req('GET', GMAIL + f'messages/{msg_id}', {'format': 'full'})
        if 'error' not in m:
            m['bodyText'] = body_text(m.get('payload', {}))
            for p in ('parts', 'body'):   # the raw parts aren't needed past this point
                m.get('payload', {}).pop(p, None)
        return m

    def gmail_modify(self, msg_id: str, add_labels=(), remove_labels=()):
        return self._req('POST', GMAIL + f'messages/{msg_id}/modify',
                         json={'addLabelIds': list(add_labels), 'removeLabelIds': list(remove_labels)})

    def gmail_send(self, to: str, subject: str, body: str, thread_id: str | None = None, in_reply_to: str | None = None,
                   html: str | None = None):
        msg = EmailMessage()
        msg['To'] = to
        msg['Subject'] = subject
        if in_reply_to:
            msg['In-Reply-To'] = in_reply_to
            msg['References'] = in_reply_to
        msg.set_content(body)
        if html:
            msg.add_alternative(html, subtype='html')
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode().rstrip('=')
        payload = {'raw': raw}
        if thread_id:
            payload['threadId'] = thread_id
        return self._req('POST', GMAIL + 'messages/send', json=payload)

    # ---- Calendar ---------------------------------------------------------------------------------------------------
    @staticmethod
    def _flatten(e: dict) -> dict:
        e = dict(e)
        if 'date' in e.get('start', {}):
            d0 = D.datetime.fromisoformat(e['start']['date']).replace(tzinfo=CENTRAL)
            d1 = D.datetime.fromisoformat(e['end']['date']).replace(tzinfo=CENTRAL)
            e['start'], e['end'] = {'dateTime': iso(d0)}, {'dateTime': iso(d1)}
            e['allDay'], e['transparency'] = True, 'transparent'
        me = next((a for a in e.get('attendees', []) if a.get('self')), None)
        if me:
            e['responseStatus'] = me.get('responseStatus')
        return e

    def calendar_list(self, time_min: str, time_max: str):
        items, token = [], None
        for _ in range(10):
            r = self._req('GET', CAL + 'calendars/primary/events',
                          {'timeMin': time_min, 'timeMax': time_max, 'singleEvents': 'true', 'orderBy': 'startTime',
                           'maxResults': 250, 'pageToken': token})
            if 'error' in r:
                return {'items': items, 'error': r['error']}
            items += [self._flatten(e) for e in r.get('items', []) if e.get('status') != 'cancelled']
            token = r.get('nextPageToken')
            if not token:
                break
        return {'items': items}

    def calendar_freebusy(self, time_min: str, time_max: str):
        r = self._req('POST', CAL + 'freeBusy', json={'timeMin': time_min, 'timeMax': time_max, 'items': [{'id': 'primary'}]})
        if 'error' in r:
            return {'calendars': {'primary': {'busy': []}}, 'error': r['error']}
        cals = r.get('calendars', {})
        primary = cals.get('primary') or next(iter(cals.values()), {'busy': []})
        return {'calendars': {'primary': {'busy': primary.get('busy', [])}}}

    def calendar_insert(self, event: dict):
        return self._req('POST', CAL + 'calendars/primary/events', json=event)

    def calendar_delete(self, event_id: str):
        return self._req('DELETE', CAL + f'calendars/primary/events/{event_id}')
