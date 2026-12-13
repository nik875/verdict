"""Email sign-up and "Forgot password", for the hosted server only.

Nobody picks a password. Signing up or asking for a reset emails a one-time link. Opening it shows a "Show my
password" button. Pressing that activates the account, or replaces its password, with a new random one, shown once in
a text field. The password is never stored in plain text or sent by email.

Standard parts only:
- addresses are checked and normalized with `email-validator` (the library behind pydantic's EmailStr);
- links are signed and time-limited with `itsdangerous` (the signer under the session cookie). Each link carries a
  digest of the account's password hash at the time it was sent, so it works only until the password changes: once
  used, or once a newer link is used, it is dead. Django's password-reset tokens work the same way;
- passwords come from `secrets` and are stored as bcrypt hashes in the htpasswd file (app/auth.py);
- mail goes out with the standard library's `smtplib`, always over TLS (implicit TLS on port 465, otherwise STARTTLS),
  with certificate checks from `ssl.create_default_context()`.

The link opens a page with a button instead of acting on the GET itself, because mail scanners (Outlook Safe Links,
Gmail's) open links before the person does: a GET that used the link up would show the password to the scanner.

Responses never say whether an address has an account: sign-up and "Forgot password" both answer "Check your email".
Sign-up for an address that already has an account emails a password link instead of an activation link.

Environment (all required for sign-up to exist; without them the routes are not added and the login page doesn't
offer them):
- `SIGNUP=on`
- `PUBLIC_URL`: the site's origin, for the link
- `SMTP_HOST`, `SMTP_PORT` (default 587), `SMTP_USER`, `SMTP_PASSWORD`; `SMTP_FROM` (default `SMTP_USER`)
- `SIGNUP_ALLOW` (optional): comma-separated addresses or `@domain`s allowed to sign up. Empty: anyone.
"""
from __future__ import annotations

import html
import os
import smtplib
import ssl
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .auth import AUTH_CSS, new_password

PATHS = {'/signup', '/forgot', '/account/link'}
PAGE_HTML = Path(__file__).with_name('account.html')
MAX_AGE = {'activate': 24 * 3600, 'reset': 3600}
COOLDOWN_S = 60          # one email per address per minute
HOURLY_CAP = 200         # all addresses together, to protect the sending account


def enabled(env=os.environ) -> tuple[bool, str]:
    if (env.get('SIGNUP') or '').lower() not in ('1', 'on', 'true', 'yes'):
        return False, 'off'
    missing = [k for k in ('PUBLIC_URL', 'SMTP_HOST', 'SMTP_USER', 'SMTP_PASSWORD') if not env.get(k)]
    if missing:
        return False, f'SIGNUP=on but {", ".join(missing)} not set'
    return True, 'on'


class Mailer:
    def __init__(self, env=os.environ):
        self.host, self.port = env['SMTP_HOST'], int(env.get('SMTP_PORT') or 587)
        self.user, self.password = env['SMTP_USER'], env['SMTP_PASSWORD']
        self.sender = env.get('SMTP_FROM') or self.user
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='mail')

    def send(self, to: str, subject: str, body: str) -> None:
        msg = EmailMessage()
        msg['From'] = formataddr(('Verdict', self.sender))
        msg['To'] = to
        msg['Subject'] = subject
        msg['Message-ID'] = make_msgid(domain=self.sender.rpartition('@')[2] or None)
        msg.set_content(body)
        ctx = ssl.create_default_context()
        if self.port == 465:
            with smtplib.SMTP_SSL(self.host, self.port, context=ctx, timeout=20) as s:
                s.login(self.user, self.password)
                s.send_message(msg)
        else:
            with smtplib.SMTP(self.host, self.port, timeout=20) as s:
                s.starttls(context=ctx)
                s.login(self.user, self.password)
                s.send_message(msg)

    def send_later(self, to: str, subject: str, body: str) -> None:
        """In the background, so the response takes as long whether or not an email went out."""
        def run():
            try:
                self.send(to, subject, body)
            except Exception as e:   # noqa: BLE001 - logged; the person can ask again
                print(f'signup: sending to {to} failed: {e!r}', file=sys.stderr, flush=True)
        self.pool.submit(run)


class Throttle:
    def __init__(self):
        self.last: dict[str, float] = {}
        self.recent: deque[float] = deque()
        self.lock = threading.Lock()

    def allow(self, addr: str) -> bool:
        now = time.monotonic()
        with self.lock:
            while self.recent and now - self.recent[0] > 3600:
                self.recent.popleft()
            if now - self.last.get(addr, -1e9) < COOLDOWN_S or len(self.recent) >= HOURLY_CAP:
                return False
            self.last[addr] = now
            self.recent.append(now)
            return True


def check_address(raw: str) -> str | None:
    """The normalized, lower-cased address, or None if it isn't a valid one."""
    from email_validator import EmailNotValidError, validate_email
    try:
        e = validate_email(raw.strip(), check_deliverability=False)
    except EmailNotValidError:
        return None
    addr = e.normalized.lower()
    return addr if len(addr) <= 254 and ':' not in addr else None


def allowed(addr: str, allow: str) -> bool:
    rules = [r.strip().lower() for r in allow.split(',') if r.strip()]
    return not rules or any(addr == r or (r.startswith('@') and addr.endswith(r)) for r in rules)


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    out = (PAGE_HTML.read_text().replace('{{css}}', AUTH_CSS.read_text())
           .replace('{{title}}', html.escape(title)).replace('{{body}}', body))
    return HTMLResponse(out, status, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


def email_form(action: str, heading: str, note: str, button: str, error: str = '', value: str = '',
               status: int = 200) -> HTMLResponse:
    err = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ''
    return page(heading, f'''<form method="post" action="{action}">
  <h1>{html.escape(heading)}</h1>
  <p class="note">{note}</p>
  {err}
  <label>Email
    <input name="email" type="email" value="{html.escape(value, quote=True)}" autocomplete="email" autocapitalize="none"
           autocorrect="off" spellcheck="false" required autofocus>
  </label>
  <button type="submit">{html.escape(button)}</button>
  <p class="links"><a href="/login">Back to sign in</a></p>
</form>''', status)


def sent_page(addr: str) -> HTMLResponse:
    return page('Check your email', f'''<div class="stack">
  <h1>Check your email</h1>
  <p class="note">If <b>{html.escape(addr)}</b> can use Verdict, a link is on its way to it. Open it on this device to
  get your password. Nothing there? Check spam, or try again in a minute.</p>
  <p class="links"><a href="/login">Back to sign in</a></p>
</div>''')


def dead_link() -> HTMLResponse:
    return page('Link expired', '''<div class="stack">
  <h1>This link has expired</h1>
  <p class="note">Each link works once, and only for a limited time. Ask for a new one and use the newest email.</p>
  <p class="links"><a href="/forgot">Get a new link</a> · <a href="/login">Sign in</a></p>
</div>''', 410)


def install(api: FastAPI, users, secret: str, env=os.environ, mailer: Mailer | None = None) -> bool:
    """Add the sign-up routes to `api` if sign-up is configured. Returns whether it is."""
    on, why = enabled(env)
    if not on:
        if why != 'off':
            print(f'signup: {why}; sign-up is off', file=sys.stderr, flush=True)
        return False
    mailer = mailer or Mailer(env)
    signer = URLSafeTimedSerializer(secret, salt='verdict-account-link')
    base = env['PUBLIC_URL'].rstrip('/')
    allow = env.get('SIGNUP_ALLOW') or ''
    throttle = Throttle()

    def link(addr: str, kind: str) -> str:
        return f"{base}/account/link?t={signer.dumps({'e': addr, 'h': users.fingerprint(addr), 'k': kind})}"

    def mail(addr: str, kind: str):
        if not throttle.allow(addr):
            return
        if kind == 'activate':
            subject = 'Activate your Verdict account'
            lead = 'Open this link to activate your Verdict account and see your password:'
            ttl = 'It works once and expires in 24 hours.'
        else:
            subject = 'Your new Verdict password'
            lead = 'Open this link to get a new Verdict password. Your current password stops working when you do:'
            ttl = 'It works once and expires in 1 hour.'
        mailer.send_later(addr, subject, f"{lead}\n\n{link(addr, kind)}\n\n{ttl} Verdict shows the password one time "
                                         f"only, so have a password manager ready.\n\nIf you didn't ask for this, "
                                         f"ignore this email; nothing changes.\n")

    def read(token: str) -> dict | None:
        """The link's contents if it is genuine, unexpired and unused."""
        try:
            data = signer.loads(token, max_age=max(MAX_AGE.values()))
            signer.loads(token, max_age=MAX_AGE.get(data.get('k'), 0))
        except (BadSignature, SignatureExpired):
            return None
        if users.fingerprint(data.get('e', '')) != data.get('h'):
            return None
        return data

    @api.get('/signup')
    def signup_page():
        return email_form('/signup', 'Create an account',
                          "We'll email you a link. It shows your password, which Verdict makes for you.", 'Send link')

    @api.post('/signup')
    def signup(email: str = Form('')):
        addr = check_address(email)
        if not addr:
            return email_form('/signup', 'Create an account', "We'll email you a link. It shows your password, which "
                              "Verdict makes for you.", 'Send link', "That isn't an email address.", email, 400)
        if not allowed(addr, allow):
            return email_form('/signup', 'Create an account', "We'll email you a link. It shows your password, which "
                              "Verdict makes for you.", 'Send link', "Sign-up isn't open to that address.", email, 403)
        mail(addr, 'reset' if addr in users else 'activate')
        return sent_page(addr)

    @api.get('/forgot')
    def forgot_page():
        return email_form('/forgot', 'Forgot password', "We'll email you a link to a new password.", 'Send link')

    @api.post('/forgot')
    def forgot(email: str = Form('')):
        addr = check_address(email)
        if not addr:
            return email_form('/forgot', 'Forgot password', "We'll email you a link to a new password.", 'Send link',
                              "That isn't an email address.", email, 400)
        if addr in users:
            mail(addr, 'reset')
        return sent_page(addr)

    @api.get('/account/link')
    def link_page(t: str = ''):
        data = read(t)
        if not data:
            return dead_link()
        new = data['k'] == 'activate'
        return page('Your password', f'''<form method="post" action="/account/link">
  <h1>{'Activate your account' if new else 'New password'}</h1>
  <p class="note">{html.escape(data['e'])}</p>
  <p class="note">Verdict will show your password <b>once</b>. Have a password manager ready to save it.
  {'' if new else 'Your current password stops working.'}</p>
  <input type="hidden" name="t" value="{html.escape(t, quote=True)}">
  <button type="submit">Show my password</button>
</form>''')

    @api.post('/account/link')
    def use_link(t: str = Form('')):
        data = read(t)
        if not data:
            return dead_link()
        addr, pw = data['e'], new_password()
        if not users.set_password(addr, pw, expect=data['h']):
            return dead_link()      # used at the same moment by another request
        print(f"signup: {addr} {'activated' if data['k'] == 'activate' else 'got a new password'}",
              file=sys.stderr, flush=True)
        # A sign-in form, already filled: the browser offers to save the password, and Continue signs in.
        return page('Your password', f'''<form method="post" action="/login">
  <h1>Your password</h1>
  <p class="note">Save it now. It won't be shown again; if you lose it, use "Forgot password" for a new one.</p>
  <input type="hidden" name="next" value="/">
  <label>Email
    <input name="username" value="{html.escape(addr, quote=True)}" autocomplete="username" readonly>
  </label>
  <label>Password
    <input id="password" class="secret" name="password" type="text" value="{html.escape(pw, quote=True)}"
           autocomplete="new-password" readonly>
  </label>
  <button type="button" class="ghost" id="copy">Copy password</button>
  <button type="submit">I've saved it. Continue</button>
</form>
<script>
  const pw = document.getElementById('password'), copy = document.getElementById('copy');
  pw.addEventListener('focus', () => pw.select());
  copy.addEventListener('click', async () => {{
    try {{ await navigator.clipboard.writeText(pw.value); copy.textContent = 'Copied'; }}
    catch {{ pw.focus(); pw.select(); copy.textContent = 'Select and copy it'; }}
  }});
</script>''')

    print(f"signup: on (mail from {mailer.sender} via {mailer.host}:{mailer.port}"
          f"{', only ' + allow if allow else ''})", file=sys.stderr, flush=True)
    return True
