"""Email sign-up and "Forgot password" (app/signup.py). No dataset, no network: mail is captured."""
import re
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from itsdangerous import URLSafeTimedSerializer

from app import auth, signup
from app.live.tenants import NAME_OK

pytestmark = pytest.mark.no_data
ENV = {'SIGNUP': 'on', 'PUBLIC_URL': 'https://verdict.test', 'SMTP_HOST': 'smtp.test', 'SMTP_USER': 'noreply@test',
       'SMTP_PASSWORD': 'x', 'SIGNUP_NOTIFY': 'admin@test', 'SIGNUP_ADMINS': 'chris'}
REAL_INSTALL = signup.install


class Outbox(signup.Mailer):
    def __init__(self, env):
        super().__init__(env)
        self.sent = []

    def send_later(self, to, subject, body):
        self.sent.append((to, subject, body))

    def link(self, i=-1):
        return re.search(r'https://verdict\.test(/account/(?:link|approve)\?t=\S+)', self.sent[i][2]).group(1)


def approve(c, box):
    """The admin (chris) opens the request email's link, signs in, presses Approve, and signs out."""
    to, subject, _ = box.sent[-1]
    assert to == 'admin@test' and 'sign-up request' in subject
    path = box.link()
    r = c.get(path)
    assert r.status_code == 303 and r.headers['location'].startswith('/login?next=')   # sign in first
    c.post('/login', data={'username': 'chris', 'password': 'chris-pw'})
    assert 'Approve' in c.get(path).text
    r = c.post('/account/approve', data={'t': path.split('t=', 1)[1]})
    assert r.status_code == 200 and 'Approved' in r.text
    c.post('/logout')
    return path


@pytest.fixture
def site(tmp_path, monkeypatch):
    def make(env=ENV, users='chris:' + auth.bcrypt.hashpw(b'chris-pw', auth.bcrypt.gensalt(4)).decode() + '\n'):
        f = tmp_path / 'users.htpasswd'
        f.write_text(users)
        box = Outbox(env) if signup.enabled(env)[0] else None
        monkeypatch.setattr(signup, 'install', lambda api, u, s: REAL_INSTALL(api, u, s, env=env, mailer=box))

        api = FastAPI()
        auth.install(api, users_file=str(f), secret='s3cret', secure=True)

        @api.get('/api/deck')
        def deck():
            return {'cards': []}
        c = TestClient(api, base_url='https://testserver', follow_redirects=False)
        return c, box, f
    return make


def reveal(c, path):
    """Open the emailed link, press "Show my password", and read it off the page."""
    t = path.split('t=', 1)[1]
    assert c.get(path).status_code == 200
    r = c.post('/account/link', data={'t': t})
    m = re.search(r'id="password"[^>]*value="([^"]+)"', r.text)
    return r, (m.group(1) if m else None)


def test_off_without_settings(site):
    c, _, _ = site(env={})
    assert 'Create an account' not in c.get('/login').text
    assert c.get('/signup').status_code == 303          # not a route: the gate sends it to sign-in
    c, _, _ = site(env={**ENV, 'SMTP_PASSWORD': ''})    # SIGNUP=on but SMTP incomplete: still off
    assert c.get('/signup').status_code == 303


def test_sign_up_activate_and_sign_in(site):
    c, box, f = site()
    assert 'Create an account' in c.get('/login').text
    r = c.post('/signup', data={'email': '  Ada@Example.COM '})
    assert r.status_code == 200 and 'Check your email' in r.text
    assert len(box.sent) == 1 and 'ada@example.com' in box.sent[0][1]   # only the admin hears of it
    approve(c, box)
    to, subject, _ = box.sent[-1]
    assert to == 'ada@example.com' and 'Activate' in subject
    assert 'ada@example.com' not in f.read_text()        # nothing until the link is used

    path = box.link()
    page = c.get(path)
    assert 'Show my password' in page.text and 'id="password"' not in page.text
    assert 'ada@example.com' not in f.read_text()        # opening the link (a mail scanner) changes nothing

    r, pw = reveal(c, path)
    assert pw and len(pw) >= 24 and r.headers['cache-control'] == 'no-store'
    assert 'ada@example.com:$2b$' in f.read_text() and 'chris:' in f.read_text()
    # shown once: the same link is dead now
    assert c.get(path).status_code == 410
    assert c.post('/account/link', data={'t': path.split('t=')[1]}).status_code == 410

    r = c.post('/login', data={'username': 'ADA@example.com', 'password': pw, 'next': '/'})
    assert r.status_code == 303 and c.get('/api/deck').status_code == 200


def test_forgot_password_replaces_it(site, monkeypatch):
    monkeypatch.setattr(signup, 'COOLDOWN_S', 0)
    c, box, _ = site()
    c.post('/signup', data={'email': 'ada@example.com'})
    approve(c, box)
    _, old = reveal(c, box.link())
    assert c.post('/forgot', data={'email': 'ada@example.com'}).status_code == 200
    assert 'new Verdict password' in box.sent[-1][1]
    _, new = reveal(c, box.link())
    assert new and new != old
    assert c.post('/login', data={'username': 'ada@example.com', 'password': old}).status_code == 401
    assert c.post('/login', data={'username': 'ada@example.com', 'password': new}).status_code == 303


def test_older_link_dies_when_a_newer_one_is_used(site, monkeypatch):
    c, box, _ = site()
    c.post('/signup', data={'email': 'ada@example.com'})
    approve(c, box)
    reveal(c, box.link())
    monkeypatch.setattr(signup, 'COOLDOWN_S', 0)
    c.post('/forgot', data={'email': 'ada@example.com'})
    c.post('/forgot', data={'email': 'ada@example.com'})
    first, second = box.link(-2), box.link(-1)
    assert reveal(c, second)[1]
    assert c.get(first).status_code == 410


def test_no_account_enumeration(site):
    c, box, _ = site()
    a = c.post('/forgot', data={'email': 'nobody@example.com'})
    b = c.post('/forgot', data={'email': 'chris@example.com'})
    assert a.status_code == b.status_code == 200 and box.sent == []
    # signing up with an existing account's address emails a password link, and the page is the same
    c2, box2, _ = site(users='ada@example.com:' + auth.bcrypt.hashpw(b'x', auth.bcrypt.gensalt(4)).decode() + '\n')
    r = c2.post('/signup', data={'email': 'ada@example.com'})
    assert 'Check your email' in r.text and 'new Verdict password' in box2.sent[0][1]


def test_bad_forged_and_expired_links(site, monkeypatch):
    c, box, _ = site()
    assert c.get('/account/link?t=garbage').status_code == 410
    forged = URLSafeTimedSerializer('other', salt='verdict-account-link').dumps({'e': 'x@y.z', 'h': '', 'k': 'activate'})
    assert c.post('/account/link', data={'t': forged}).status_code == 410
    c.post('/forgot', data={'email': 'chris'})           # not an address
    c.post('/signup', data={'email': 'ada@example.com'})
    approve(c, box)
    path = box.link()
    real = time.time
    monkeypatch.setattr(time, 'time', lambda: real() + 25 * 3600)
    assert c.get(path).status_code == 410


def test_reset_link_expires_after_an_hour(site, monkeypatch):
    c, box, _ = site(users='ada@example.com:' + auth.bcrypt.hashpw(b'x', auth.bcrypt.gensalt(4)).decode() + '\n')
    c.post('/forgot', data={'email': 'ada@example.com'})
    real = time.time
    monkeypatch.setattr(time, 'time', lambda: real() + 2 * 3600)
    assert c.get(box.link()).status_code == 410


def test_invalid_address_and_allowlist(site):
    c, box, _ = site(env={**ENV, 'SIGNUP_ALLOW': '@kalidasu.com, friend@gmail.com'})
    assert c.post('/signup', data={'email': 'not an email'}).status_code == 400
    assert c.post('/signup', data={'email': 'a@evil.com'}).status_code == 403
    assert c.post('/signup', data={'email': 'a@kalidasu.com'}).status_code == 200
    assert c.post('/signup', data={'email': 'friend@gmail.com'}).status_code == 200
    assert ['a@kalidasu.com' in box.sent[0][1], 'friend@gmail.com' in box.sent[1][1]] == [True, True]


def test_one_email_per_address_per_minute(site):
    c, box, _ = site()
    for _ in range(3):
        c.post('/signup', data={'email': 'ada@example.com'})
    assert len(box.sent) == 1


def test_page_escapes_input(site):
    c, _, _ = site()
    r = c.post('/signup', data={'email': '"><script>x</script>'})
    assert '<script>x' not in r.text


def test_set_password_is_compare_and_set(tmp_path):
    f = tmp_path / 'u'
    u = auth.Users(str(f))
    assert u.set_password('a@b.co', 'one', expect='')
    fp = u.fingerprint('a@b.co')
    assert not u.set_password('a@b.co', 'two', expect='')     # stale expectation
    assert u.set_password('a@b.co', 'two', expect=fp)
    assert not u.set_password('a@b.co', 'three', expect=fp)   # the same link twice
    assert u.check('a@b.co', 'two') and oct(f.stat().st_mode & 0o777) == '0o600'


def test_email_accounts_get_their_own_folder():
    assert NAME_OK.match('ada.lovelace+verdict@example.co.uk') and not NAME_OK.match('../x') and not NAME_OK.match('.x')


def test_approval_needs_a_signed_in_admin(site):
    users = ''.join(f"{u}:{auth.bcrypt.hashpw(p.encode(), auth.bcrypt.gensalt(4)).decode()}\n"
                    for u, p in (('chris', 'chris-pw'), ('builder', 'builder-pw')))
    c, box, f = site(users=users)
    c.post('/signup', data={'email': 'ada@example.com'})
    path = box.link()
    t = path.split('t=', 1)[1]
    assert c.post('/account/approve', data={'t': t}).status_code == 303            # signed out: to sign-in
    c.post('/login', data={'username': 'builder', 'password': 'builder-pw'})       # an account, not an admin
    assert c.get(path).status_code == 403
    assert c.post('/account/approve', data={'t': t}).status_code == 403
    assert len(box.sent) == 1 and 'ada@example.com' not in f.read_text()


def test_approve_token_cannot_activate_directly(site):
    c, box, f = site()
    c.post('/signup', data={'email': 'ada@example.com'})
    t = box.link().split('t=', 1)[1]
    assert c.post('/account/link', data={'t': t}).status_code == 410
    assert 'ada@example.com' not in f.read_text()


def test_off_without_an_approver(site):
    c, _, _ = site(env={k: v for k, v in ENV.items() if k != 'SIGNUP_ADMINS'})
    assert c.get('/signup').status_code == 303
