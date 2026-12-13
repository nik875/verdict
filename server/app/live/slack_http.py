"""Slack's Web API as a client with the stub's signature: `call(method, **params) -> dict`, acting as Chris with his
user token (xoxp-). Same responses as Slack, with three conveniences the stub doesn't need:

- list methods (users.list, conversations.list) follow `response_metadata.next_cursor` and return every page merged;
- conversations.list is answered by users.conversations, so only conversations Chris is in come back;
- a 429 is retried after Slack's Retry-After (the MAIP install is limited to one history call a minute).

Network failures come back as `{'ok': False, 'error': ...}`, like any Slack error, so callers handle one shape.
"""
from __future__ import annotations

import time

import httpx

API = 'https://slack.com/api/'
PAGED = {'users.list': 'members', 'conversations.list': 'channels', 'users.conversations': 'channels'}
MAX_PAGES = 50


class SlackHTTP:
    def __init__(self, token: str, client: httpx.Client | None = None, max_wait_s: float = 65, sleep=time.sleep):
        self.token = token
        self.http = client or httpx.Client(timeout=30)
        self.max_wait_s = max_wait_s
        self.sleep = sleep

    def _post(self, method: str, params: dict) -> dict:
        data = {k: v for k, v in params.items() if v is not None}
        for attempt in range(4):
            try:
                r = self.http.post(API + method, data=data, headers={'Authorization': f'Bearer {self.token}'})
            except httpx.HTTPError as e:
                if attempt == 3:
                    return {'ok': False, 'error': f'network: {e}'}
                self.sleep(2 * (attempt + 1))
                continue
            if r.status_code == 429:
                wait = float(r.headers.get('Retry-After', '5'))
                if wait > self.max_wait_s or attempt == 3:
                    return {'ok': False, 'error': 'ratelimited'}
                self.sleep(wait)
                continue
            try:
                return r.json()
            except ValueError:
                return {'ok': False, 'error': f'http {r.status_code}'}
        return {'ok': False, 'error': 'ratelimited'}

    def scopes(self) -> str | None:
        """The scopes this token was granted, comma-separated (Slack's X-OAuth-Scopes header on auth.test), or None if
        Slack couldn't be asked or the token is dead."""
        try:
            r = self.http.post(API + 'auth.test', headers={'Authorization': f'Bearer {self.token}'})
            if not r.json().get('ok'):
                return None
        except (httpx.HTTPError, ValueError):
            return None
        return r.headers.get('x-oauth-scopes')

    def call(self, method: str, **params) -> dict:
        if method == 'conversations.list':
            method = 'users.conversations'
            params.setdefault('exclude_archived', 'true')
        key = PAGED.get(method)
        if not key:
            return self._post(method, params)
        params.setdefault('limit', 200)
        out, cursor = None, None
        for _ in range(MAX_PAGES):
            r = self._post(method, dict(params, cursor=cursor))
            if not r.get('ok'):
                return r if out is None else out
            if out is None:
                out = r
            else:
                out[key].extend(r.get(key, []))
            cursor = (r.get('response_metadata') or {}).get('next_cursor')
            if not cursor:
                break
        return out


def oauth_access(code: str, client_id: str, client_secret: str, redirect_uri: str,
                 client: httpx.Client | None = None) -> dict:
    """oauth.v2.access: trade the install's code for Chris's user token. Returns Slack's JSON."""
    http = client or httpx.Client(timeout=30)
    r = http.post(API + 'oauth.v2.access', data={'code': code, 'redirect_uri': redirect_uri},
                  auth=(client_id, client_secret))
    return r.json()
