# Decision app server

The backend from `../BACKEND-PLAN.md`: ingest, the card pipeline, sends with an undo window, Later blocks, push, and
the API the phone app (`../decision-cards`) talks to.

**Nothing from the dataset is committed.** The stubs read the export from `$HACKATHON_DATA` (default `<repo>/data`).
Names come from `private/roster.md` in `$HACKATHON_PRIVATE` (default `<repo>/private`), the same file the eval prompts
use; `CHRIS_NAME` and `CHRIS_EMAIL` are environment variables. All of these are gitignored or unset by default, and the
app falls back to generic placeholders. The tests pick the people and channels they need from the export by role at run
time. Without the export and roster, only the tests marked `no_data` run, and the rest skip.

**Right now everything outside this process is a stub.** Slack and Google calls go to `app/stubs/`, which answer from
the historical export as of the simulated time of the call. Messages Chris "sends" show up in later history and
events, as they would for real. The model calls (frame, route, voice) go to `app/stubs/llm_stub.py`, which returns
deterministic, schema-valid output. No network calls, and no model calls.

## Run

```
cd server
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export HACKATHON_DATA=/path/to/data           # the unzipped export
export HACKATHON_PRIVATE=/path/to/private     # holds roster.md
.venv/bin/python -m pytest -q tests          # all on stubs, about 2 s

# sign-in: without these every request gets 503
.venv/bin/python -m app.auth me >> users.htpasswd   # prints a random password, once
export AUTH_USERS_FILE=$PWD/users.htpasswd SESSION_SECRET=$(openssl rand -base64 32) AUTH_COOKIE_SECURE=0
.venv/bin/uvicorn app.api:app --port 8765    # then open http://localhost:8765
```

Environment variables:

- `AUTH_USERS_FILE`, `SESSION_SECRET`: the sign-in page (`app/auth.py`, spec in `../SETUP-SPEC.md`). Required.
  `AUTH_COOKIE_SECURE=0` lets the cookie work over plain http on localhost. `AUTH=off` turns the sign-in off entirely,
  for local testing only.

- `SIM_START`: ISO start time of the simulated clock. Defaults to Thu Dec 10 2026, 08:00 Central.
- `SIM_SPEED`: how fast the clock runs (1 = real time).
- `SIM_PAUSED=1`: the clock moves only through `POST /api/sim`.
- `JIT_BUFFER` (default 3): cards are framed just in time. The model runs only while fewer than this many cards are
  open, oldest batch first, one batch per tick; the rest wait unframed. `0` frames every batch as it closes.
- `PUSH=off`: no Web Push. Otherwise VAPID keys are created in `data/vapid`.
- `SLACK_SIGNING_SECRET`: checks signatures on `/slack/events`.
- `LLM=claude`: frame, route and voice go to the real model through `claude -p` (`app/claude_cli.py`), the same call
  `eval/llm.py` makes, using whatever Claude Code account the server user is signed in to. Install Claude Code and
  sign in once first (`claude`, then `/login`; or `claude setup-token` and export `CLAUDE_CODE_OAUTH_TOKEN`).
  `CLAUDE_BIN` overrides the binary path. Default is the stub.
- `OPENAI_API_KEY`: the mic. Voice clips are transcribed by OpenAI (`app/transcribe.py`). Without the variable, the
  key is read from `OPENAI_API_KEY.txt` at the repo root (gitignored). `OPENAI_TRANSCRIBE_MODEL` defaults to
  `gpt-4o-transcribe`.

The database is in memory, and a restart replays from `SIM_START`.

## Layout

- `app/engine.py`: `Engine.tick()` runs ingest, the pipeline, the outbox, expiry, Later resurfacing and the purge.
  `SimApp` wires it all to the stubs and the simulated clock.
- `app/pipeline.py`: batches messages, frames cards, absorbs follow-ups, re-frames and withdraws.
- `app/actions.py`: decide, undo, retry, dismiss, voice revise, Later, the outbox executor, and the read rule.
- `app/recipients.py`, `app/later.py`, `app/push.py`, `app/ingest.py`, `app/db.py`, `app/timeutil.py`.
- `app/contract.py`: the prompt and schema contract, loaded from the eval source, so the app and the eval can't drift
  apart.
- `app/simctl.py`: the simulation panel's controls (step, back by snapshot, reinstall). See `../BACKEND-PLAN.md` 3b.
- `app/ui.py`, `app/api.py`: the API shapes the deck draws, and the FastAPI app (which also serves `../decision-cards`).

## API

| | |
|---|---|
| `GET /api/deck` | open cards, oldest first, plus `now_local` |
| `POST /api/cards/{id}/decide` | `{choice: left\|right\|proposal, proposal_id?, fills?}` → `{decision_id, undo_until, actions}`; 409 if a recipient is blocked, 422 if a `[blank]` is unfilled |
| `POST /api/decisions/{id}/undo` / `retry` | inside the undo window / after a failed send |
| `POST /api/cards/{id}/transcribe` | raw audio body (content-type = its MIME type) → `{text}`, via OpenAI |
| `POST /api/cards/{id}/revise` | `{transcript, base}`: a voice or typed note becomes a proposal |
| `POST /api/cards/{id}/later` | `{day, m, minutes, ack, ack_text}`: a `◆ Decide:` calendar block |
| `POST /api/cards/{id}/dismiss` | Chris handles it; muted for 7 days |
| `GET /api/calendar?start&days` | busy blocks for the Later day view |
| `GET /api/push/key`, `POST /api/push/subscribe` | Web Push |
| `GET/POST /api/sim` | read the simulated clock, or advance or set it |
| `GET /api/sim/state` | the simulation panel: clock, next wake-up, deck-change log, open cards, outbox, pushes |
| `POST /api/sim/next-event` / `next-day` | step to the next deck change, or 24 h (each change on the way is a step) |
| `POST /api/sim/back-event` / `back-day` | restore the snapshot before the last step, or from 24 h earlier |
| `POST /api/sim/install` / `reset` | `{day}`: start over at 6 PM Central that day; reset returns to `SIM_START` |
| `POST /slack/events` | Slack Events API (signature check, URL verification) |

## Next, once the code is right

The model is done (`LLM=claude`). Next, real Slack and Google clients behind `Connectors`.
