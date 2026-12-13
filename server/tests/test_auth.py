"""The sign-in gate (app/auth.py). No dataset needed."""
import io
import os
import time
from contextlib import redirect_stderr, redirect_stdout

import bcrypt
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from app import auth
from app.api import PWA_DIR, create_app

pytestmark = pytest.mark.no_data
PW = 'correct-horse-battery'


def htline(user, pw, prefix='$2b$'):
    return f"{user}:{prefix}{bcrypt.hashpw(pw.encode(), bcrypt.gensalt(4)).decode()[4:]}\n"


@pytest.fixture
def users_file(tmp_path):
    f = tmp_path / 'users.htpasswd'
    f.write_text('# accounts\n' + htline('chris', PW) + htline('builder', 'other-pass-1', '$2y$'))
    return f


def make(users_file, secret='s3cret'):
    api = FastAPI()
    auth.install(api, users_file=str(users_file), secret=secret, secure=True)

    @api.get('/api/deck')
    def deck():
        return {'cards': []}

    @api.post('/slack/events')
    def slack():
        return {'ok': True}

    api.mount('/', StaticFiles(directory=PWA_DIR, html=True), name='pwa')
    return TestClient(api, base_url='https://testserver', follow_redirects=False)


def sign_in(c, user='chris', pw=PW, next='/'):
    return c.post('/login', data={'username': user, 'password': pw, 'next': next})


def test_signed_out_pages_redirect_and_api_is_401(users_file):
    c = make(users_file)
    r = c.get('/')
    assert r.status_code == 303 and r.headers['location'] == '/login'
    r = c.get('/app.js', params={'v': '2'})
    assert r.status_code == 303 and r.headers['location'] == '/login?next=%2Fapp.js%3Fv%3D2'
    assert c.get('/api/deck').status_code == 401
    assert c.post('/api/deck').status_code == 401


def test_public_paths(users_file):
    c = make(users_file)
    r = c.get('/login')
    assert r.status_code == 200 and 'autocomplete="current-password"' in r.text and 'hidden>' in r.text
    for p in ('/manifest.webmanifest', '/icon.svg', '/fonts.css'):
        assert c.get(p).status_code == 200, p
    assert c.post('/slack/events').status_code == 200


def test_sign_in_and_out(users_file):
    c = make(users_file)
    r = sign_in(c, next='/?card=abc')
    assert r.status_code == 303 and r.headers['location'] == '/?card=abc'
    cookie = r.headers['set-cookie'].lower()
    assert 'httponly' in cookie and 'secure' in cookie and 'samesite=lax' in cookie
    assert c.get('/api/deck').json() == {'cards': []}
    assert c.get('/').status_code == 200
    assert c.get('/login').headers['location'] == '/'      # already signed in
    assert c.post('/logout').status_code == 303
    assert c.get('/api/deck').status_code == 401


def test_htpasswd_2y_hash_signs_in(users_file):
    c = make(users_file)
    assert sign_in(c, 'builder', 'other-pass-1').status_code == 303


@pytest.mark.parametrize('user,pw', [('chris', 'wrong'), ('nobody', PW), ('', ''), ('chris', 'x' * 100)])
def test_wrong_credentials(users_file, user, pw):
    c = make(users_file)
    r = sign_in(c, user, pw)
    assert r.status_code == 401 and 'password don&#x27;t match' in r.text and 'set-cookie' not in r.headers
    assert c.get('/api/deck').status_code == 401


@pytest.mark.parametrize('bad', ['//evil.com', 'https://evil.com', '/\\evil.com', 'evil'])
def test_no_open_redirect(users_file, bad):
    assert sign_in(make(users_file), next=bad).headers['location'] == '/'


def test_username_is_escaped_on_retry(users_file):
    r = sign_in(make(users_file), '"><script>x</script>', 'nope')
    assert '<script>x' not in r.text


def test_removing_an_account_signs_it_out(users_file):
    c = make(users_file)
    sign_in(c)
    users_file.write_text(htline('builder', 'other-pass-1'))
    os.utime(users_file, (time.time() + 5, time.time() + 5))
    assert c.get('/api/deck').status_code == 401


def test_cookie_from_another_secret_is_rejected(users_file):
    a, b = make(users_file, 'one'), make(users_file, 'two')
    sign_in(a)
    b.cookies = a.cookies
    assert b.get('/api/deck').status_code == 401


def test_fails_closed_without_config(monkeypatch):
    monkeypatch.delenv('AUTH_USERS_FILE', raising=False)
    monkeypatch.delenv('SESSION_SECRET', raising=False)
    c = TestClient(create_app(ticker=False, auth=True), base_url='https://testserver')
    for p in ('/', '/login', '/api/deck', '/manifest.webmanifest'):
        assert c.get(p).status_code == 503, p


def test_cli_lines_verify(tmp_path):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        auth.main(['chris'])
    pw = next(l.split(': ', 1)[1] for l in err.getvalue().splitlines() if l.startswith('#   chris: '))
    f = tmp_path / 'u'
    f.write_text(out.getvalue())
    assert auth.Users(str(f)).check('chris', pw)
