"""Push notifications. Every notification is logged in `pushes`; delivery goes to every stored Web Push subscription.

Web Push is our own infrastructure (not Slack, Google or Anthropic), so it is real even in the simulation: an installed
PWA gets real notifications for simulated cards. Tests use `RecordingSender`.
"""
from __future__ import annotations

import base64
import json
import os
import sys

from .timeutil import iso

TAG_TITLE_MAX = 80


class RecordingSender:
    def __init__(self):
        self.sent: list[tuple[dict, dict]] = []

    def send(self, sub: dict, payload: dict) -> int:
        self.sent.append((sub, payload))
        return 201


def vapid_subject(env=os.environ) -> str:
    """Who the push services can contact. Apple's rejects a subject it can't use (a mailto at localhost gets 403
    BadJwtToken), so it is the site's https address: VAPID_SUBJECT, else PUBLIC_URL, else the production site."""
    sub = env.get('VAPID_SUBJECT') or ''
    if sub.startswith(('https://', 'mailto:')):
        return sub
    url = (env.get('PUBLIC_URL') or '').rstrip('/')
    return url if url.startswith('https://') else 'https://verdict.kalidasu.com'


class WebPushSender:
    """Real Web Push with VAPID. Keys are generated on first run and kept in `key_dir`."""

    def __init__(self, key_dir: str, subject: str | None = None):
        from py_vapid import Vapid
        from cryptography.hazmat.primitives import serialization
        os.makedirs(key_dir, exist_ok=True)
        self.key_path = os.path.join(key_dir, 'vapid_private.pem')
        if not os.path.exists(self.key_path):
            v = Vapid(); v.generate_keys(); v.save_key(self.key_path)
            os.chmod(self.key_path, 0o600)
        v = Vapid.from_file(self.key_path)
        raw = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.public_key = base64.urlsafe_b64encode(raw).rstrip(b'=').decode()
        self.subject = subject or vapid_subject()

    def send(self, sub: dict, payload: dict) -> int:
        from pywebpush import webpush, WebPushException
        try:
            r = webpush(sub, json.dumps(payload), vapid_private_key=self.key_path, vapid_claims={'sub': self.subject},
                        ttl=24 * 3600)
            return getattr(r, 'status_code', 201)
        except WebPushException as e:
            code = getattr(e.response, 'status_code', 500) if e.response is not None else 500
            why = (e.response.text if e.response is not None else str(e))[:200]
            host = str(sub.get('endpoint', '')).split('/')[2:3]
            print(f'push to {host[0] if host else "?"} failed: {code} {why}', file=sys.stderr, flush=True)
            return code


class Push:
    def __init__(self, db, sender, clock):
        self.db, self.sender, self.clock = db, sender, clock

    @property
    def public_key(self):
        return getattr(self.sender, 'public_key', None)

    @property
    def enabled(self) -> bool:
        """The account panel's Notifications switch. Off: pushes are still logged, but none is delivered."""
        return not self.db.get('push_off', False)

    @enabled.setter
    def enabled(self, on: bool):
        self.db.put('push_off', not on)

    def subscribe(self, sub: dict):
        self.db.x('INSERT INTO push_subscriptions(endpoint, sub, created_ts) VALUES(?,?,?) '
                  'ON CONFLICT(endpoint) DO UPDATE SET sub=excluded.sub', (sub['endpoint'], json.dumps(sub),
                                                                          iso(self.clock.now())))

    def notify(self, card: dict, kind: str, ts: str | None = None):
        """kind: new | update | resurface | failed"""
        c = card['content']
        title = f"{c.get('asker') or 'Someone'} · {c.get('title', '')}"[:TAG_TITLE_MAX]
        body = c.get('summary', '')
        if kind == 'failed':
            title, body = f"Couldn't send · {c.get('title', '')}", c.get('error') or 'Tap to retry.'
        payload = {'title': title, 'body': body, 'card_id': card['id'], 'kind': kind, 'url': f"/?card={card['id']}"}
        delivered = 0
        for s in (self.db.all('SELECT * FROM push_subscriptions') if self.enabled else []):
            code = self.sender.send(json.loads(s['sub']), payload)
            if code in (404, 410):
                self.db.x('DELETE FROM push_subscriptions WHERE endpoint=?', (s['endpoint'],))
            elif code < 300:
                delivered += 1
        self.db.x('INSERT INTO pushes(card_id, kind, title, body, ts, delivered) VALUES(?,?,?,?,?,?)',
                  (card['id'], kind, title, body, ts or iso(self.clock.now()), delivered))
