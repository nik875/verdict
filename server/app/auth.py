"""Sign-in: a username and password page in front of everything (SETUP-SPEC.md, screen 1).

Standard parts only:
- accounts live in an **htpasswd file** with bcrypt hashes (`htpasswd -nB <user>`, or `python -m app.auth <user>`);
- the session is Starlette's **SessionMiddleware**: a signed cookie (itsdangerous), HttpOnly, SameSite=Lax, 90 days.

Environment:
- `AUTH_USERS_FILE`: path to the htpasswd file. It is re-read when it changes, so adding or removing an account needs no
  restart, and removing one signs it out.
- `SESSION_SECRET`: the cookie signing key. Keep it stable across deploys or everyone is signed out on each restart.
- `AUTH_COOKIE_SECURE=0`: send the cookie over plain http too (local development only). Default: HTTPS only.

If the file or the secret is missing, the app fails closed: every request gets 503 "Sign-in isn't set up".

Email sign-up and "Forgot password" (app/signup.py) are added only when `SIGNUP=on` and SMTP is configured: the hosted
server. The self-hosted install never turns them on, so its only account is the one install.sh made.
"""
from __future__ import annotations

import hashlib
import html
import os
import secrets
import sys
import threading
from pathlib import Path
from urllib.parse import quote

import bcrypt
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.middleware.sessions import SessionMiddleware

COOKIE = 'verdict_session'
MAX_AGE = 90 * 24 * 3600
LOGIN_HTML = Path(__file__).with_name('login.html')
AUTH_CSS = Path(__file__).with_name('auth.css')

# Reachable without signing in: the sign-in page itself, what it and Add to Home Screen load, and Slack's webhook
# (which proves itself with its signing secret instead).
PUBLIC_PATHS = {'/login', '/logout', '/slack/events', '/manifest.webmanifest', '/icon.svg', '/fonts.css'}
PUBLIC_PREFIXES = ('/fonts/',)

_write_lock = threading.Lock()


def new_password() -> str:
    """A random password, about 144 bits: three groups of 8 URL-safe characters."""
    return '-'.join(secrets.token_urlsafe(6) for _ in range(3))


def normalize(name: str) -> str:
    """Email addresses are case-insensitive account names; plain usernames are kept as typed."""
    name = name.strip()
    return name.lower() if '@' in name else name


# Compared against when the username is unknown, so a wrong username takes as long as a wrong password.
_DUMMY = bcrypt.hashpw(b'not-a-password', bcrypt.gensalt())


class Users:
    """An htpasswd file of `user:bcrypt-hash` lines, reloaded when its mtime changes."""

    def __init__(self, path: str):
        self.path = path
        self._mtime: float | None = None
        self._users: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def _load(self) -> dict[str, bytes]:
        try:
            mtime = os.stat(self.path).st_mtime
        except FileNotFoundError:
            return {}
        with self._lock:
            if mtime != self._mtime:
                users = {}
                for n, line in enumerate(Path(self.path).read_text().splitlines(), 1):
                    line = line.strip()
                    if not line or line.startswith('#'):
                        continue
                    name, _, h = line.partition(':')
                    if not h.startswith(('$2y$', '$2b$', '$2a$')):
                        raise RuntimeError(f'{self.path}:{n}: not a bcrypt hash (make it with htpasswd -B)')
                    users[name] = h.encode()
                self._users, self._mtime = users, mtime
            return self._users

    def fingerprint(self, name: str) -> str:
        """A digest of the account's current hash ('' for no account). A one-time link carries it, so the link stops
        working once the password changes (the same idea as Django's password-reset tokens)."""
        h = self._load().get(name)
        return hashlib.sha256(h).hexdigest()[:32] if h else ''

    def set_password(self, name: str, password: str, expect: str) -> bool:
        """Create the account or replace its password, but only if its fingerprint is still `expect` (so a link used
        twice at once changes it once). The file is rewritten atomically, mode 0600, keeping every other line."""
        if not name or ':' in name or '\n' in name:
            raise ValueError(f'bad account name: {name!r}')
        line = f"{name}:{bcrypt.hashpw(password.encode(), bcrypt.gensalt(12)).decode()}"
        with _write_lock:
            self._mtime = None
            if self.fingerprint(name) != expect:
                return False
            try:
                old = Path(self.path).read_text().splitlines()
            except FileNotFoundError:
                old = []
            lines = [x for x in old if x.partition(':')[0].strip() != name] + [line]
            tmp = f'{self.path}.{secrets.token_hex(4)}.tmp'
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f:
                f.write('\n'.join(lines) + '\n')
            os.replace(tmp, self.path)
            self._mtime = None
            return True

    def __contains__(self, name: str) -> bool:
        return name in self._load()

    def __bool__(self) -> bool:
        return bool(self._load())

    def check(self, name: str, password: str) -> bool:
        h = self._load().get(name)
        pw = password.encode()
        if len(pw) > 72:   # bcrypt's limit; bcrypt>=5 raises instead of truncating
            return False
        ok = bcrypt.checkpw(pw, h or _DUMMY)
        return ok and h is not None


def _safe_next(n: str | None) -> str:
    """Only same-site paths: '/x' yes, '//evil.com' or 'https://…' no."""
    if not n or not n.startswith('/') or n.startswith('//') or '\\' in n:
        return '/'
    return n


def _is_public(path: str, public: set[str] = PUBLIC_PATHS) -> bool:
    return path in public or path.startswith(PUBLIC_PREFIXES)


def _page(error: str = '', next_: str = '/', username: str = '', status: int = 200, signup: bool = False
          ) -> HTMLResponse:
    links = ('<p class="links"><a href="/signup">Create an account</a> · <a href="/forgot">Forgot password?</a></p>'
             if signup else '')
    body = (LOGIN_HTML.read_text()
            .replace('{{css}}', AUTH_CSS.read_text())
            .replace('{{user_label}}', 'Email' if signup else 'Username')
            .replace('{{links}}', links)
            .replace('{{error}}', html.escape(error))
            .replace('{{error_hidden}}', '' if error else 'hidden')
            .replace('{{next}}', html.escape(next_, quote=True))
            .replace('{{username}}', html.escape(username, quote=True)))
    return HTMLResponse(body, status, headers={'Cache-Control': 'no-store'})


def install(api: FastAPI, users_file: str | None = None, secret: str | None = None, secure: bool | None = None) -> None:
    """Put the sign-in gate in front of every route of `api`. Call it before the static mount is added, so /login
    wins over the catch-all. Arguments default to the environment (see the module docstring)."""
    users_file = users_file if users_file is not None else os.environ.get('AUTH_USERS_FILE')
    secret = secret if secret is not None else os.environ.get('SESSION_SECRET')
    if secure is None:
        secure = os.environ.get('AUTH_COOKIE_SECURE', '1') != '0'

    if not users_file or not secret:
        missing = ', '.join(n for n, v in (('AUTH_USERS_FILE', users_file), ('SESSION_SECRET', secret)) if not v)
        print(f'auth: {missing} not set; every request is refused', file=sys.stderr, flush=True)

        @api.middleware('http')
        async def locked(request: Request, call_next):
            return PlainTextResponse("Sign-in isn't set up on this server.", 503)
        return

    users = Users(users_file)
    from . import signup as signup_mod
    signup = signup_mod.install(api, users, secret)
    public = PUBLIC_PATHS | (signup_mod.PATHS if signup else set())
    if not signup and not users:
        print(f'auth: no accounts in {users_file}; nobody can sign in', file=sys.stderr, flush=True)

    @api.get('/login')
    def login_page(request: Request, next: str | None = None):
        nxt = _safe_next(next)
        if request.session.get('user') in users:
            return RedirectResponse(nxt, 303)
        return _page(next_=nxt, signup=signup)

    @api.post('/login')
    def login(request: Request, username: str = Form(''), password: str = Form(''), next: str = Form('/')):
        nxt = _safe_next(next)
        username = normalize(username)
        if not users.check(username, password):
            return _page(f"That {'email' if signup else 'username'} and password don't match.", nxt, username, 401,
                         signup)
        request.session.clear()
        request.session['user'] = username
        return RedirectResponse(nxt, 303)

    @api.post('/logout')
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse('/login', 303)

    @api.middleware('http')
    async def gate(request: Request, call_next):
        path = request.url.path
        if _is_public(path, public) or request.session.get('user') in users:
            return await call_next(request)
        request.session.clear()
        if path.startswith('/api/'):
            return JSONResponse({'detail': 'signed out'}, 401)
        nxt = path + (f'?{request.url.query}' if request.url.query else '')
        return RedirectResponse('/login' + ('' if nxt == '/' else '?next=' + quote(nxt, safe='')), 303)

    # Added last, so it runs first and `gate` sees request.session.
    api.add_middleware(SessionMiddleware, secret_key=secret, session_cookie=COOKIE, max_age=MAX_AGE,
                       same_site='lax', https_only=secure)


def main(argv: list[str]) -> None:
    """python -m app.auth <username> [<username> …]: a random password per account, printed once, and the htpasswd
    lines to append to AUTH_USERS_FILE. Same format as `htpasswd -nbB`."""
    if not argv:
        sys.exit('usage: python -m app.auth <username> [<username> ...]')
    print('# Give each person their password; it is not stored anywhere.', file=sys.stderr)
    for name in argv:
        if ':' in name or not name.strip():
            sys.exit(f'bad username: {name!r}')
        pw = new_password()
        print(f'#   {name}: {pw}', file=sys.stderr)
        print(f"{name}:{bcrypt.hashpw(pw.encode(), bcrypt.gensalt(12)).decode()}")
    print(f'# SESSION_SECRET (if you need one): {secrets.token_urlsafe(32)}', file=sys.stderr)


if __name__ == '__main__':
    main(sys.argv[1:])
