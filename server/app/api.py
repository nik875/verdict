"""HTTP API for the phone app, plus the Slack Events endpoint and the static PWA. Two modes:

- **dev** (`python -m app --dev`, or `DEV=1`): the simulation. Historical stubs, the stub model (or LLM=claude), a
  simulated clock, the simulation controls, and the phone frame on a desktop browser. No sign-in and no setup screens.
  Env: SIM_START (ISO, default Tue Nov 3 08:00 CT). The clock is paused: only the simulation panel moves it.
- **live** (the default; production): real Slack and Google through the accounts Chris connects, the real clock, a
  SQLite file, the sign-in page (app/auth.py: AUTH_USERS_FILE and SESSION_SECRET, or every request gets 503) and the
  setup sequence on first sign-in (app/live/routes.py). The page is the plain full-screen PWA; there is no /api/sim.
  Every sign-in account has its own app and database (app/live/tenants.py): a request only ever reaches its own.

create_app(sim) (the tests) is dev mode on that SimApp, without sign-in.
"""
from __future__ import annotations

import datetime as D
import hashlib
import hmac
import contextvars
import json
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ingest
from .actions import ActionError
from .engine import SimApp, sim_start_default
from .later import suggest
from .pipeline import load_card
from .simctl import SimControls
from .timeutil import CENTRAL, iso, local, parse
from .ui import ui_calendar, ui_card, ui_proposal

MODES = ('dev', 'live')


def dev_mode() -> bool:
    return os.environ.get('DEV', '').lower() in ('1', 'true', 'yes', 'on')

PWA_DIR = Path(__file__).resolve().parents[2] / 'decision-cards'
# VERDICT_DATA: keep the data outside the code (a self-hosted install swaps the code folder on each update)
DATA_DIR = Path(os.environ.get('VERDICT_DATA') or Path(__file__).resolve().parents[1] / 'data')
TICK_S = 1.0
# the signed-in account of the request being served (set by `WhoMiddleware`), which picks its app in live mode
CURRENT_USER: contextvars.ContextVar[str | None] = contextvars.ContextVar('verdict_user', default=None)


class WhoMiddleware:
    """Records the session's account for the request. Sits inside the session and sign-in middleware."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        user = (scope.get('session') or {}).get('user') if 'session' in scope else None
        token = CURRENT_USER.set(user or 'local')
        try:
            await self.app(scope, receive, send)
        finally:
            CURRENT_USER.reset(token)


class PushEnabled(BaseModel):
    on: bool


class Decide(BaseModel):
    choice: str                       # left | right | proposal
    proposal_id: str | None = None
    fills: dict[str, str] | None = None
    edits: dict[int, str] | None = None   # action index -> text, from the message editor
    version: int | None = None        # the card version the phone showed; an option from an older one is refused
    slot: dict | None = None          # {day, m, minutes}: the time Chris picked for the option's calendar action


class Ask(BaseModel):
    question: str
    history: list[dict] = []          # ignored: the chat is kept on the server (older phones still send it)


class Revise(BaseModel):
    transcript: str
    base: str | None = None           # left | right | a proposal id | None (the decision itself)


class Later(BaseModel):
    day: str | None = None            # local day + minutes from midnight (what the phone's day view uses)
    m: int | None = None
    start: str | None = None          # or an ISO time
    minutes: int = 10
    ack: bool = False
    ack_text: str | None = None


class Install(BaseModel):
    day: str                          # YYYY-MM-DD: installed at 6 PM Central that day


class SimCtl(BaseModel):
    advance: float | None = None      # seconds
    set: str | None = None            # ISO
    speed: float | None = None
    paused: bool | None = None


def create_app(sim=None, ticker: bool = True, signing_secret: str | None = None, auth: bool = False,
               mode: str | None = None) -> FastAPI:
    """`sim` is a ready SimApp (dev) or LiveApp (live); without one it's built on first use from the environment."""
    from .live.app import LiveApp
    mode = mode or ('live' if isinstance(sim, LiveApp) else 'dev' if sim is not None or dev_mode() else 'live')
    assert mode in MODES, mode
    dev = mode == 'dev'
    state = {'sim': sim, 'stop': threading.Event(), 'ctl': None, 'tenants': None}
    env_start = parse(os.environ['SIM_START']) if os.environ.get('SIM_START') else sim_start_default()

    def T():
        """Live mode: every sign-in account's app (app/live/tenants.py)."""
        if state['tenants'] is None:
            from .live.tenants import Single, Tenants
            if sim is not None:
                state['tenants'] = Single(sim)
            else:
                sender = None
                if os.environ.get('PUSH', 'on') != 'off':
                    from .push import WebPushSender
                    sender = WebPushSender(str(DATA_DIR / 'vapid'))
                from .claude_cli import ClaudeCLI
                from .stubs.llm_stub import StubLLM
                from .live.app import Config
                llm = StubLLM() if os.environ.get('LLM', 'claude') == 'stub' else ClaudeCLI()
                config = Config()
                jit = int(os.environ.get('JIT_BUFFER', '3')) or None
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                if auth and os.environ.get('AUTH_USERS_FILE'):
                    from .auth import Users
                    known = Users(os.environ['AUTH_USERS_FILE']).__contains__
                else:
                    known = lambda u: u == 'local'   # AUTH=off: one local account   # noqa: E731
                state['tenants'] = Tenants(
                    str(DATA_DIR), lambda user, db, d: LiveApp(db, d, llm, push_sender=sender, jit=jit, config=config,
                                                               user=user),
                    known, legacy_owner=os.environ.get('LEGACY_DB_OWNER') or None)
                state['tenants'].load_existing()
        return state['tenants']

    def S() -> SimApp:
        if not dev:
            a = T().get(CURRENT_USER.get())
            if a is None:
                raise HTTPException(401, 'signed out')
            return a
        if state['sim'] is None:
            sender = None
            if os.environ.get('PUSH', 'on') != 'off':
                from .push import WebPushSender
                sender = WebPushSender(str(DATA_DIR / 'vapid'))
            from .claude_cli import from_env
            # paused: the simulation panel is the only thing that moves the clock (and so the only cause of model calls)
            from .llm_cache import CachedLLM
            from .stubs.llm_stub import StubLLM
            cache = DATA_DIR / 'llm-cache.jsonl' if os.environ.get('LLM') == 'claude' else None
            state['sim'] = SimApp(env_start, paused=True, push_sender=sender, llm=CachedLLM(from_env() or StubLLM(), cache),
                                  jit=int(os.environ.get('JIT_BUFFER', '3')) or None)
        return state['sim']

    def remake(start: D.datetime) -> SimApp:
        """A fresh install at `start`, keeping the current model, push sender and JIT buffer."""
        old = S()
        return SimApp(start, paused=True, llm=old.llm, push_sender=old.push.sender, jit=old.engine.pipeline.jit)

    def C() -> SimControls:
        if state['ctl'] is None:
            state['ctl'] = SimControls(S, lambda a: state.__setitem__('sim', a), remake,
                                       start=sim.clock.now() if sim else env_start)
        return state['ctl']

    def fingerprint(a) -> str:
        """Changes whenever a step, a Back, a reinstall or anything Chris does on the deck changes the state."""
        rows = a.db.all('SELECT id, state, versions FROM cards ORDER BY id')
        extra = a.db.one("SELECT (SELECT COUNT(*) FROM decisions) d, (SELECT COUNT(*) FROM outbox WHERE status='done') o")
        return f"{id(a)}|{iso(a.clock.now())}|{json.dumps(rows)}|{extra['d']}|{extra['o']}"

    def tick_all():
        for a in T().all():
            try:
                with a.engine.lock:
                    a.engine.tick()
            except Exception as e:   # noqa: BLE001 - one account's failure mustn't stop the others
                print(f"tick failed ({getattr(a, 'user', None)}):", repr(e), flush=True)

    def loop():
        from .llm_cache import CachedLLM
        last = None
        while True:
            try:
                if not dev:
                    tick_all()
                elif not (state['ctl'] and state['ctl'].busy):   # a control is stepping the clock itself
                    a = S()
                    with a.engine.lock:
                        a.engine.tick()
                        # look ahead to the next event, so clicking it finds its model calls answered
                        if dev and isinstance(a.llm, CachedLLM) and a.engine.sim:
                            fp = fingerprint(a)
                            if fp != last:
                                last = fp
                                C().lookahead()
            except Exception as e:   # noqa: BLE001 - keep ticking; the error is visible in the server log
                print('tick failed:', repr(e), flush=True)
            if state['stop'].wait(TICK_S):
                return

    @asynccontextmanager
    async def lifespan(_):
        # build and install now; with the ticker, the first tick (and any model call) runs off the startup path
        T() if not dev else S()
        if ticker:
            threading.Thread(target=loop, daemon=True).start()
        elif not dev:
            tick_all()
        else:
            S().engine.tick()
        yield
        state['stop'].set()

    api = FastAPI(title='Decision Deck', lifespan=lifespan)
    api.state.sim = S   # the live SimApp (replaced when the panel reinstalls), for tests
    api.state.ctl = C   # the simulation controls, for tests
    api.state.mode = mode
    api.state.tenants = T
    if not dev:
        api.add_middleware(WhoMiddleware)   # added first, so it runs inside the session and sign-in middleware
    if auth:
        from .auth import install
        install(api)
    if not dev:
        from .live.routes import install_live
        install_live(api, S, lambda user: T().get(user))
    else:
        @api.get('/api/setup')
        def setup_dev():
            return {'mode': 'dev'}   # no setup sequence in dev mode

    def run(fn, *a, **k):
        s = S()
        with s.engine.lock:
            try:
                return fn(*a, **k)
            except ActionError as e:
                raise HTTPException(e.status, e.detail)

    def card_or_404(cid):
        c = load_card(S().db, cid)
        if not c:
            raise HTTPException(404, 'card not found')
        return c

    # ---- deck --------------------------------------------------------------------------------------------------------
    @api.get('/api/deck')
    def deck(fresh: bool = False):
        s = S()
        if fresh:   # the logo was tapped: check for new mail on the next tick instead of waiting out the poll interval
            s.engine.poll_soon()
        with s.engine.lock:
            rows = s.db.all("SELECT id FROM cards WHERE state='open' ORDER BY opened_ts")
            cards = [ui_card(load_card(s.db, r['id']), s.conn.scheduling) for r in rows]
            # live: still reading a new account, or messages are waiting for the pipeline, so "caught up" would be early
            working = s.engine.inbox is not None and (
                s.db.one('SELECT 1 FROM messages WHERE handled=0 LIMIT 1') is not None
                or any(s.db.get(f"backfill:{a['key']}") == 'running' for a in s.vault.list()))
            # every message to Chris the app has read since it was installed (the end screen's "messages processed")
            processed = s.db.one('SELECT COUNT(*) AS n FROM messages WHERE is_chris=0 AND handled=1')['n']
            # a connection that needs a reconnect (live only): the deck shows it until it is fixed
            problems = [{'key': a['key'], 'label': a['label'], 'error': a['error']}
                        for a in (s.vault.list() if getattr(s, 'vault', None) else []) if a['error']]
        return {'now': iso(s.clock.now()), 'now_local': local(s.clock.now()).isoformat(timespec='minutes'),
                'cards': cards, 'working': working, 'processed': processed,
                'scheduling': s.conn.scheduling,
                'problems': problems}   # scheduling false (no calendar): no Schedule screen, no Remind me

    @api.get('/api/cards/{cid}')
    def card(cid: str):
        return ui_card(card_or_404(cid), S().conn.scheduling)

    @api.post('/api/cards/{cid}/decide')
    def decide(cid: str, body: Decide):
        slot = None
        if body.slot:
            try:
                start = D.datetime.fromisoformat(body.slot['day']).replace(tzinfo=CENTRAL) + \
                    D.timedelta(minutes=int(body.slot['m']))
                slot = {'start': iso(start), 'minutes': int(body.slot.get('minutes') or 30)}
            except (KeyError, TypeError, ValueError):
                raise HTTPException(400, 'slot needs day, m and minutes')
        return run(S().actions.decide, cid, body.choice, fills=body.fills, proposal_id=body.proposal_id,
                   edits=body.edits, version=body.version, slot=slot)

    @api.post('/api/cards/{cid}/dismiss')
    def dismiss(cid: str):
        return run(S().actions.dismiss, cid)

    @api.post('/api/cards/{cid}/revise')
    def revise(cid: str, body: Revise):
        p = run(S().actions.revise, cid, body.transcript, body.base)
        return ui_proposal(p)

    @api.post('/api/cards/{cid}/ask')
    def ask(cid: str, body: Ask):
        return run(S().actions.ask, cid, body.question)

    @api.get('/api/cards/{cid}/chat')
    def chat(cid: str):
        return run(S().actions.chat, cid)

    @api.post('/api/cards/{cid}/transcribe')
    async def transcribe(cid: str, request: Request):
        """The mic: the recorded clip is the raw body (its MIME type in content-type). Returns {text} for /revise."""
        from fastapi.concurrency import run_in_threadpool
        from .transcribe import transcribe as stt
        c = card_or_404(cid)
        audio = await request.body()
        if len(audio) < 200:
            raise HTTPException(400, 'empty recording')
        if len(audio) > 20_000_000:
            raise HTTPException(413, 'recording too long')
        u = ui_card(c)
        hint = f"About: {u['title']}. People: Chris, {u['source']['from']}."
        try:
            text = await run_in_threadpool(stt, audio, request.headers.get('content-type', ''), hint)
        except RuntimeError as e:
            raise HTTPException(502, str(e))
        return {'text': text}

    @api.post('/api/cards/{cid}/later')
    def later(cid: str, body: Later):
        if body.start:
            start = body.start
        elif body.day is not None and body.m is not None:
            d = D.datetime.fromisoformat(body.day).replace(tzinfo=CENTRAL) + D.timedelta(minutes=body.m)
            start = iso(d)
        else:
            raise HTTPException(400, 'give day+m or start')
        return run(S().actions.later, cid, start, body.minutes, ack=body.ack, ack_text=body.ack_text)

    @api.get('/api/cards/{cid}/later/suggest')
    def later_suggest(cid: str, minutes: int = 10):
        s = S()
        return suggest(s.google, card_or_404(cid), s.clock.now(), minutes)

    @api.post('/api/decisions/{did}/undo')
    def undo(did: str):
        return run(S().actions.undo, did)

    @api.post('/api/decisions/{did}/retry')
    def retry(did: str):
        return run(S().actions.retry, did)

    @api.get('/api/calendar')
    def calendar(start: str | None = None, days: int = 5):
        s = S()
        day = start or local(s.clock.now()).strftime('%Y-%m-%d')
        return ui_calendar(s.google, day, max(1, min(days, 14)))

    # ---- push --------------------------------------------------------------------------------------------------------
    @api.get('/api/push/key')
    def push_key():
        return {'key': S().push.public_key}

    @api.post('/api/push/subscribe')
    async def push_subscribe(req: Request):
        sub = await req.json()
        if not isinstance(sub, dict) or not str(sub.get('endpoint', '')).startswith('https://'):
            raise HTTPException(400, 'bad subscription')
        S().push.subscribe(sub)
        return {'ok': True}

    @api.post('/api/push/enabled')
    def push_enabled(body: PushEnabled):
        S().push.enabled = body.on
        return {'on': S().push.enabled}

    # ---- simulation (dev mode only) ----------------------------------------------------------------------------------
    def sim_state():
        s = S()
        return dict(s.clock.state(), sim=True, open=s.db.one("SELECT COUNT(*) n FROM cards WHERE state='open'")['n'])

    def sim_ctl(body: SimCtl):
        s = S()
        with s.engine.lock:
            if body.speed is not None: s.clock.set_speed(body.speed)
            if body.paused is True: s.clock.pause()
            if body.paused is False: s.clock.resume()
            if body.set: s.clock.set(parse(body.set))
            if body.advance:
                # step so batches close and undo windows pass in order, as they would in real time
                end = s.clock.now() + D.timedelta(seconds=body.advance)
                s.run_until(end, step_s=max(60, int(body.advance // 200)))
            s.engine.tick()
        return sim_state()

    if dev:
        api.get('/api/sim')(sim_state)
        api.post('/api/sim')(sim_ctl)

        # ---- simulation controls (the panel beside the phone; dev only) ------------------------------------------
        def control(fn, *a):
            try:
                return fn(*a)
            except RuntimeError as e:
                if str(e).startswith('busy'):
                    raise HTTPException(409, str(e))
                raise
            except ValueError as e:
                raise HTTPException(400, str(e))

        @api.get('/api/sim/state')
        def sim_panel():
            return C().state()

        @api.post('/api/sim/next-event')
        def sim_next_event(): return control(C().next_event)

        @api.post('/api/sim/next-day')
        def sim_next_day(): return control(C().next_day)

        @api.post('/api/sim/back-event')
        def sim_back_event(): return control(C().back_event)

        @api.post('/api/sim/back-day')
        def sim_back_day(): return control(C().back_day)

        @api.post('/api/sim/reset')
        def sim_reset(): return control(C().reset)

        @api.post('/api/sim/install')
        def sim_install(body: Install): return control(C().install, body.day)

    # ---- Slack Events API --------------------------------------------------------------------------------------------
    secret = signing_secret if signing_secret is not None else os.environ.get('SLACK_SIGNING_SECRET')

    @api.post('/slack/events')
    async def slack_events(req: Request):
        raw = await req.body()
        if not secret and not dev:
            # Creating the Slack app checks this URL before its signing secret can be known: echo the challenge (it
            # reveals nothing), refuse everything else.
            try:
                p = json.loads(raw or b'{}')
            except ValueError:
                p = {}
            if isinstance(p, dict) and p.get('type') == 'url_verification' and isinstance(p.get('challenge'), str):
                return {'challenge': p['challenge'][:200]}
            raise HTTPException(503, 'SLACK_SIGNING_SECRET is not set')
        if secret:
            ts = req.headers.get('X-Slack-Request-Timestamp', '0')
            sig = req.headers.get('X-Slack-Signature', '')
            if not ts.isdigit() or abs(time.time() - int(ts)) > 300:
                raise HTTPException(401, 'stale request')
            want = 'v0=' + hmac.new(secret.encode(), f'v0:{ts}:'.encode() + raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(want, sig):
                raise HTTPException(401, 'bad signature')
        payload = json.loads(raw or b'{}')
        if payload.get('type') == 'url_verification':
            return {'challenge': payload.get('challenge')}
        if not dev:
            # answer Slack within its 3 seconds; each account with this workspace connected checks on its next tick
            # that the conversation is its own before storing anything
            for a in T().for_team(payload.get('team_id')):
                a.engine.inbox.append(payload)
            return JSONResponse({'ok': True})
        s = S()
        with s.engine.lock:
            ingest.slack_event(s.db, s.conn, payload)
        return JSONResponse({'ok': True})

    # ---- the PWA -----------------------------------------------------------------------------------------------------
    # a fingerprint of the PWA's files: an open page that sees it change reloads, so it never runs an old build
    build = hashlib.sha256(b''.join(f.read_bytes() for f in sorted(PWA_DIR.rglob('*'))
                                    if f.is_file() and f.suffix in ('.js', '.css', '.html'))).hexdigest()[:12]

    @api.get('/api/build')
    def get_build():
        return JSONResponse({'build': build}, headers={'Cache-Control': 'no-store'})

    @api.get('/')
    @api.get('/index.html')
    def index():
        # the page learns its mode from <html data-mode>: dev draws the phone frame and the simulation controls
        page = (PWA_DIR / 'index.html').read_text().replace(
            '<html lang="en">', f'<html lang="en" data-mode="{mode}" data-build="{build}">', 1)
        # each script and stylesheet is asked for as name?v=<build>: a page loaded after an update can't get last
        # build's copy from any cache, because the address itself changed
        page = re.sub(r'((?:src|href)=")([\w./-]+\.(?:js|css))"', rf'\1\2?v={build}"', page)
        return HTMLResponse(page, headers={'Cache-Control': 'no-cache'})

    @api.middleware('http')
    async def revalidate_pwa(request, call_next):
        # the PWA's own files: always check with the server (cheap: an ETag answer), never a heuristic fresh copy
        r = await call_next(request)
        if not request.url.path.startswith(('/api/', '/auth/', '/slack/')) and 'cache-control' not in r.headers:
            r.headers['Cache-Control'] = 'no-cache'
        return r

    api.mount('/', StaticFiles(directory=PWA_DIR), name='pwa')
    return api


# dev: no sign-in. live: sign-in unless AUTH=off (local testing of the live mode only)
app = create_app(mode='dev' if dev_mode() else 'live',
                 auth=not dev_mode() and os.environ.get('AUTH', 'on') != 'off')
