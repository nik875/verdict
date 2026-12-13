"""HTTP API for the phone app, plus the Slack Events endpoint and the static PWA.

Run the simulation (historical stubs, stub model, simulated clock):
    cd server && .venv/bin/uvicorn app.api:app --port 8787
Env: SIM_START (ISO, default Thu Dec 10 08:00 CT), SIM_SPEED (default 1), SIM_PAUSED (1 to start paused),
     SLACK_SIGNING_SECRET (verifies /slack/events; unset in the sim).

`app` (what uvicorn serves) is behind the sign-in page in app/auth.py: set AUTH_USERS_FILE and SESSION_SECRET, or every
request gets 503. create_app() without auth=True (the tests) has no sign-in.
"""
from __future__ import annotations

import datetime as D
import hashlib
import hmac
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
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

PWA_DIR = Path(__file__).resolve().parents[2] / 'decision-cards'
DATA_DIR = Path(__file__).resolve().parents[1] / 'data'
TICK_S = 1.0


class Decide(BaseModel):
    choice: str                       # left | right | proposal
    proposal_id: str | None = None
    fills: dict[str, str] | None = None
    edits: dict[int, str] | None = None   # action index -> text, from the message editor
    version: int | None = None        # the card version the phone showed; an option from an older one is refused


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


def create_app(sim: SimApp | None = None, ticker: bool = True, signing_secret: str | None = None,
               auth: bool = False) -> FastAPI:
    state = {'sim': sim, 'stop': threading.Event(), 'ctl': None}
    env_start = parse(os.environ['SIM_START']) if os.environ.get('SIM_START') else sim_start_default()

    def S() -> SimApp:
        if state['sim'] is None:
            sender = None
            if os.environ.get('PUSH', 'on') != 'off':
                from .push import WebPushSender
                sender = WebPushSender(str(DATA_DIR / 'vapid'))
            from .claude_cli import from_env
            state['sim'] = SimApp(env_start, speed=float(os.environ.get('SIM_SPEED', '1')),
                                  paused=os.environ.get('SIM_PAUSED') == '1', push_sender=sender, llm=from_env(),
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

    def loop():
        while True:
            try:
                if not (state['ctl'] and state['ctl'].busy):   # a control is stepping the clock itself
                    S().engine.tick()
            except Exception as e:   # noqa: BLE001 - keep ticking; the error is visible in the server log
                print('tick failed:', repr(e), flush=True)
            if state['stop'].wait(TICK_S):
                return

    @asynccontextmanager
    async def lifespan(_):
        S()   # build and install now; with the ticker, the first tick (and any model call) runs off the startup path
        if ticker:
            threading.Thread(target=loop, daemon=True).start()
        else:
            S().engine.tick()
        yield
        state['stop'].set()

    api = FastAPI(title='Decision Deck', lifespan=lifespan)
    api.state.sim = S   # the live SimApp (replaced when the panel reinstalls), for tests
    if auth:
        from .auth import install
        install(api)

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
    def deck():
        s = S()
        with s.engine.lock:
            rows = s.db.all("SELECT id FROM cards WHERE state='open' ORDER BY opened_ts")
            cards = [ui_card(load_card(s.db, r['id'])) for r in rows]
        return {'now': iso(s.clock.now()), 'now_local': local(s.clock.now()).isoformat(timespec='minutes'),
                'cards': cards}

    @api.get('/api/cards/{cid}')
    def card(cid: str):
        return ui_card(card_or_404(cid))

    @api.post('/api/cards/{cid}/decide')
    def decide(cid: str, body: Decide):
        return run(S().actions.decide, cid, body.choice, fills=body.fills, proposal_id=body.proposal_id,
                   edits=body.edits, version=body.version)

    @api.post('/api/cards/{cid}/dismiss')
    def dismiss(cid: str):
        return run(S().actions.dismiss, cid)

    @api.post('/api/cards/{cid}/revise')
    def revise(cid: str, body: Revise):
        p = run(S().actions.revise, cid, body.transcript, body.base)
        return ui_proposal(p)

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

    # ---- simulation --------------------------------------------------------------------------------------------------
    @api.get('/api/sim')
    def sim_state():
        s = S()
        return dict(s.clock.state(), sim=True, open=s.db.one("SELECT COUNT(*) n FROM cards WHERE state='open'")['n'])

    @api.post('/api/sim')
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

    # ---- simulation controls (the panel beside the phone) ----------------------------------------------------------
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
        s = S()
        with s.engine.lock:
            ingest.slack_event(s.db, s.conn, payload)
        return JSONResponse({'ok': True})

    # ---- the PWA -----------------------------------------------------------------------------------------------------
    @api.get('/')
    def index():
        return FileResponse(PWA_DIR / 'index.html', headers={'Cache-Control': 'no-cache'})

    api.mount('/', StaticFiles(directory=PWA_DIR), name='pwa')
    return api


app = create_app(auth=os.environ.get('AUTH', 'on') != 'off')   # AUTH=off: no sign-in, for local testing
