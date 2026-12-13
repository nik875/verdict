# Decision app server

The backend from `../BACKEND-PLAN.md`: ingest, the card pipeline, sends with an undo window, Later blocks, push, and
the API the phone app (`../decision-cards`) talks to.

**Nothing from the dataset is committed.** The stubs read the export from `$HACKATHON_DATA` (default `<repo>/data`).
Names come from `private/roster.md` in `$HACKATHON_PRIVATE` (default `<repo>/private`), the same file the eval prompts
use; `CHRIS_NAME` and `CHRIS_EMAIL` are environment variables. All of these are gitignored or unset by default, and the
app falls back to generic placeholders. The tests pick the people and channels they need from the export by role at run
time. Without the export and roster, only the tests marked `no_data` run, and the rest skip.

**Two modes.**

- **Dev** (`python -m app --dev`, or `DEV=1`): the simulation. Slack and Google calls go to `app/stubs/`, which answer
  from the historical export as of the simulated time of the call. Messages Chris "sends" show up in later history and
  events, as they would for real. The model is the deterministic stub unless `LLM=claude`. The page shows the phone
  frame and the simulation controls on a desktop browser. There is **no sign-in and no setup**, so never run dev mode
  on a server others can reach: it shows the export to anyone.
- **Live** (the default; production): real Slack and Google (`app/live/`), connected by Chris on the setup screens
  through each provider's OAuth approval, the real clock, a SQLite file (`data/verdict.db`), and the real model
  (`claude -p`). Sign-in is required, and the first sign-in runs the setup sequence (`../SETUP-SPEC.md`). The page is the
  plain full-screen PWA: no phone frame, no simulation controls, no `/api/sim`.

## Run

```
cd server
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export HACKATHON_DATA=/path/to/data           # the unzipped export
export HACKATHON_PRIVATE=/path/to/private     # holds roster.md
.venv/bin/python -m pytest -q tests          # all on stubs, about 2 s

# dev mode: the simulation, no sign-in
.venv/bin/python -m app --dev --port 8765    # then open http://localhost:8765

# live mode: sign-in (without these every request gets 503), then setup and real connectors
.venv/bin/python -m app.auth me >> users.htpasswd   # prints a random password, once
export AUTH_USERS_FILE=$PWD/users.htpasswd SESSION_SECRET=$(openssl rand -base64 32) AUTH_COOKIE_SECURE=0
.venv/bin/python -m app --port 8765          # or: uvicorn app.api:app
```

Live mode, sign-up (hosted server only; `app/signup.py`): with `SIGNUP=on`, `PUBLIC_URL` and `SMTP_HOST`,
`SMTP_USER`, `SMTP_PASSWORD`, `SIGNUP_NOTIFY`, `SIGNUP_ADMINS` (optional `SMTP_PORT`, default 587, `SMTP_FROM`,
`SIGNUP_ALLOW`), the sign-in page offers "Create an account" and "Forgot password?". A sign-up emails `SIGNUP_NOTIFY` an
Approve link that only a signed-in `SIGNUP_ADMINS` account can use; nothing is created until then. Approval and
"Forgot password" email a one-time link; it shows a random password once and activates
the account (or replaces its password). Accounts are added to `AUTH_USERS_FILE`, named by their email address. The
self-hosted install never sets `SIGNUP`, so its only account is the one `install.sh` makes.

Live mode, connectors (`app/live/`; the one-time Slack and Google app setup is in `../BACKEND-PLAN.md` section 2):

- `PUBLIC_URL`: the site's https origin, for the OAuth redirect URLs (`<PUBLIC_URL>/auth/google/callback`,
  `<PUBLIC_URL>/auth/slack/callback`) and the Slack Events URL (`<PUBLIC_URL>/slack/events`).
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`: the Google OAuth client (Internal). `GOOGLE_LOGIN_HINT`: the address to
  preselect on Google's screen.
- `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`, `SLACK_SIGNING_SECRET`: the Slack app. Without the signing secret,
  `/slack/events` refuses everything. `SLACK_TEAMS=<EquiStamp team id>,<MAIP team id>`: on "Connect another
  workspace", the one not connected yet is preselected.
- `TOKEN_KEY`: Fernet key the OAuth tokens are encrypted with in SQLite. Without it, one is generated into
  `data/token.key` on first run. Keep it out of database backups.
- Accounts are separate: every sign-in account gets its own folder, `data/users/<name>/` (mode 0700), with its own
  database (connected Slack and Google, cards, decisions, outbox, push subscriptions, setup progress). A request only
  reaches the signed-in account's data. When two accounts connect the same Slack workspace, an event is stored only by
  the accounts whose own token is in that conversation. An account removed from `AUTH_USERS_FILE` is no longer served
  or read (its folder stays until deleted by hand). `app/live/tenants.py`.
- `LEGACY_DB_OWNER=<name>`: the single `data/verdict.db` from before accounts were separated becomes that account's on
  the next start. Without it the old file is left unused. `LLM=stub` runs live mode on the stub model (default there
  is `claude`).

A connector that's not configured shows as "Not set up on this server yet" on the welcome screen. `python -m app.live.check` says which settings are missing and checks that Google and Slack accept the keys. `python -m app.live.check slack-manifest <PUBLIC_URL>` prints the Slack app to paste into api.slack.com. Deploying: `deploy/README.md`. Gmail is polled
every 30 seconds; Slack arrives through the Events API. Connecting a source backfills the last 7 days in the
background (DMs first), and only today's unanswered messages become cards.

Environment variables:

- `AUTH_USERS_FILE`, `SESSION_SECRET`: the sign-in page (`app/auth.py`, spec in `../SETUP-SPEC.md`). Required.
  `AUTH_COOKIE_SECURE=0` lets the cookie work over plain http on localhost. `AUTH=off` turns the sign-in off in live
  mode, for local testing only. Dev mode never has a sign-in.

Dev mode (the simulation):

- `SIM_START`: ISO start time of the simulated clock. Defaults to Tue Nov 3 2026, 08:00 Central (Slack only; email exists only from Dec 10).
  The clock is always paused: it moves only when the simulation panel steps it (`/api/sim/*`), so the model runs only
  for what you step into.
  After every change the server works out the next event in the background (a copy of the state, stepped ahead), so
  Next event finds its model calls already answered. Model answers are cached by exact input
  (`app/llm_cache.py`); with `LLM=claude` the cache is kept in `data/llm-cache.jsonl`, so a restart doesn't pay again.
- `JIT_BUFFER` (default 3): the deck cap. Every batch is framed as soon as it closes, newest first, with up to 8
  conversations' model calls at once. New cards wait hidden (`queued`); the newest are shown while the deck has room.
  The backlog from before install fills it only to one short of the cap, so new arrivals have room. `0`: no cap.
- `SELF_ONLY=<name>[,<name>…]` (or `1` for every account): hidden safety switch for trying the app on your own accounts,
  per sign-in account. Slack and Gmail clients are wrapped
  (`app/live/guard.py`) so only sends to the connected owner go out: Slack only into the owner's own DM, email only to
  the owner's address, calendar events only without attendees, any other write refused. Refused sends are recorded
  on the outbox row as `withheld` and the card finishes normally. The server logs `SELF_ONLY is on for <name>` when that account's app starts.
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
| `GET/POST /api/sim` | dev only: read the simulated clock, or advance or set it |
| `GET /api/sim/state` | the simulation panel: clock, next wake-up, deck-change log, open cards, outbox, pushes |
| `POST /api/sim/next-event` / `next-day` | step to the next deck change, or 24 h (each change on the way is a step) |
| `POST /api/sim/back-event` / `back-day` | restore the snapshot before the last step, or from 24 h earlier |
| `POST /api/sim/install` / `reset` | `{day}`: start over at 6 PM Central that day; reset returns to `SIM_START` |
| `GET/POST /api/setup` | live: setup progress for this account and what's connected; `{step}` marks a screen done. Dev: `{mode: dev}` |
| `GET /auth/{google,slack}/start`, `/callback` | live: the OAuth connect flows (`?another=1` for a second Slack workspace) |
| `POST /slack/events` | Slack Events API (signature check, URL verification) |

## Next, once the code is right

Not built yet: the catch-up of Slack messages missed while the server was down (Slack retries an event only 3
times), disconnecting a source from the app, and Gmail push (polling is enough for a 60 s batch window).
