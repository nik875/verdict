# Verdict on your own Mac

The other way to run Verdict (the first is the hosted VM in `../README.md`): the server runs on the user's Mac, so
their messages, cards and Slack tokens never leave it. A Cloudflare tunnel gives it an HTTPS address for the phone app
and Slack, and Cloudflare Access only lets the allowed email addresses through. The cards are written by the Mac
owner's own Claude Code sign-in.

The trade-off: it works only while the Mac is awake and online. The installer keeps a plugged-in Mac from sleeping
(`caffeinate -s`); a closed laptop on battery sleeps, and the phone app can't reach it until it wakes.

| File | What it is |
|---|---|
| `install.sh` | Install or update, run on the Mac as its user (no sudo). Also runs on Linux (systemd user services) for testing in a VM |
| `verdict` | The command it installs: `status`, `logs`, `set KEY=value`, `check` (also tells whether the mic is ready), `add-user`, `update [ref]`, `rollback`, `url`, `uninstall` |
| `run-server`, `run-tunnel` | What the services run |
| `tunnel.sh` | Run once by whoever holds the Cloudflare zone: creates the tunnel, its DNS name and the Access policy; prints the tunnel token |

## What the Mac needs

macOS (Apple silicon or Intel), signed in to the user's account, online. Nothing else: the installer brings its own
Python (uv) and cloudflared, and installs Claude Code only if it can't find an existing one. No Homebrew, Xcode or
admin rights.

The mic works on the Mac: speech to text runs there too (faster-whisper), so the audio never leaves it and no OpenAI
key is needed. The installer downloads the model once, about 0.5 GB on disk (`models/`), and the server uses about
1.3 GB of RAM while it transcribes, then drops it after 10 idle minutes. A 15 second clip takes a couple of seconds.
`OPENAI_API_KEY` is optional: set it (and `TRANSCRIBE=openai`) to send the audio to OpenAI instead. Other settings:
`WHISPER_MODEL` (default `small.en`, English only; `small` for other languages, `large-v3-turbo` is more accurate but
1.6 GB and slower).

Everything goes in `~/Library/Application Support/Verdict` (code, data, speech model, settings, logs), plus three login items in
`~/Library/LaunchAgents/com.verdict.{server,tunnel,awake}.plist`. The server listens on `127.0.0.1:8765` only.

## Setup

Steps 1 and 2 are done by whoever holds the Cloudflare zone and makes the Slack app (the operator), on their own
computer; their tokens never go to the Mac. The operator then sends the user **one file, `verdict.env`**, privately:
the five required `KEY=value` lines, plus any optional settings the operator chose. The installer accepts only Verdict
settings (`server/deploy/local/settings.sh` lists them) and refuses the file otherwise. Use it as sent: an optional line
such as `SLACK_SEND=user` is the operator's decision, and removing it brings back the installer's default.

```
TUNNEL_TOKEN=…
PUBLIC_URL=https://verdict-chris.example.com
SLACK_CLIENT_ID=…
SLACK_CLIENT_SECRET=…
SLACK_SIGNING_SECRET=…
SLACK_SEND=user          # optional: see "How sending works here"; leave it out for the default, bot
GOOGLE=off               # optional (already the installer's default)
```

Steps 3 to 5 are the user's, on their Mac.

1. **The tunnel** (on any machine, with a Cloudflare API token for the zone; scopes listed in `tunnel.sh`):

   ```
   CF_API_TOKEN=… CF_ACCOUNT_ID=… server/deploy/local/tunnel.sh verdict-chris.example.com chris@example.com
   ```

   It prints the tunnel token. `/slack/events` bypasses Access (Slack proves itself with the signing secret).

2. **The Slack app.** Slack sends an app's events to one URL, so each address needs one app, and only one. **If the
   address already has an app** (its Event Subscriptions request URL is `https://<this address>/slack/events`, for
   instance from an earlier install at the same address), reuse it: send its Client ID, Client Secret and Signing
   Secret, and make no new app. A second app for the same address would never get its events.

   Otherwise make one (in the browser, about 5 minutes):

   ```
   cd server && .venv/bin/python -m app.live.check slack-manifest https://verdict-chris.example.com bot
   ```

   At https://api.slack.com/apps: Create New App → From a manifest → the workspace → paste it. The manifest asks for
   read-only user scopes (the user's own token can't post or change anything) and a **Verdict** bot that can only
   post (`chat:write`, `chat:write.public`) and open its own DMs (`im:write`). Copy the Client ID, Client Secret and Signing Secret. A workspace that
   requires admin approval for apps needs that approval before the user can connect it.

3. **The install** (on the Mac, in Terminal, as the user, logged in at its screen). Get the repo, put the
   `verdict.env` you were sent next to its `CLAUDE.md`, and run the installer:

   ```
   git clone https://github.com/nik875/verdict && cd verdict
   mv ~/Downloads/verdict.env .
   VERDICT_USER=chris server/deploy/local/install.sh
   ```

   It installs the code of this copy, not a download. If `verdict.env` isn't there (or lacks one of the five required
   settings), it
   stops at once, before changing anything, and says where the file must be: get the file, don't make up values.
   It prints the sign-in password once. After that the install keeps its own copy of the settings, so delete
   `verdict.env`: it holds secrets. (A file elsewhere works too: `server/deploy/local/install.sh /path/to/the/file`.
   `verdict set KEY=value`, or `verdict set -` reading lines from stdin, changes one setting later.)

4. If Claude Code isn't signed in yet, run `claude` once and sign in. `verdict check --claude` makes one real call to
   Claude; if the login items can't use that sign-in, run `claude setup-token` and `verdict set
   CLAUDE_CODE_OAUTH_TOKEN=…`.

   If a setting goes missing later (the install's own `verdict.env` deleted or emptied), Verdict doesn't run
   half-working: `verdict status` and `verdict check` show **MISSING** in red, and at the next start (a reboot, or
   login) the server and tunnel each write one `VERDICT CANNOT START … MISSING …` line to their log, show a Mac
   notification, and wait. Run the installer again with the file, and they start by themselves.

5. `verdict status` shows `online http 200` once the tunnel is up (a request from outside first passes Access, so
   expect Cloudflare's sign-in page at the address in a browser).

6. **The operator checks the Slack app's events** once the install is online. Until it is, the tunnel answers
   `/slack/events` with a 530, so Slack's check of the request URL fails, and after enough failed deliveries (a long
   gap between making the app and the install) Slack turns the app's events off. At api.slack.com/apps → the app →
   Event Subscriptions: if it says the URL isn't verified or events are off, switch Enable Events on, then Retry and
   Save Changes. Nothing on the Mac can check this, since reading an app's settings takes the operator's own Slack
   app configuration token. Without events, Verdict sees nothing from Slack at all: it doesn't read Slack history, only
   the events from install on.

Then the user opens the address on their phone: the Cloudflare email code, then Verdict's sign-in, Connect Slack, Add
to Home Screen, notifications.

## How sending works here (`SLACK_SEND`)

The installer's default is `SLACK_SEND=bot`. A `SLACK_SEND` line in the handover `verdict.env` replaces it, so for a
user-mode install the operator puts `SLACK_SEND=user` in the file and makes the Slack app with `slack-manifest ... user`.
The file decides the mode, not the installer. There are two modes, and the Slack app must be made for the one in use (step 2's
`slack-manifest ... bot` or `... user`). The setting alone decides who posts: in user mode a bot token kept from
an earlier bot-mode connection is never used. If the connection's grant is the other mode's (a read-only user
token in user mode, or no bot in bot mode), the Slack account in setup says so and Reconnect fixes it.

- **`bot`** (the installer's default): the user's own token only reads, so it can't post or change anything.
  - A reply in a **public channel** (or a thread in one) is posted by the Verdict bot, as "*Name:* text".
  - A reply in the bot's **own DM** with the user is posted by the bot (`im:write`).
  - A reply in **any other DM, a group DM or a private channel** can't come from the bot, which isn't in those: after
    the swipe the app shows "Send this in Slack", and one tap copies the text and opens that conversation in Slack.
    This is the mode working as designed, not a fault, and it is the hand-off that most private conversations get.
- **`user`** (`verdict set SLACK_SEND=user`, then Reconnect if setup asks): the user's token reads and sends
  (`chat:write`, `im:write`, ...), so every reply, DMs and private channels included, is posted as the user
  themselves, with no bot and no hand-off anywhere. Use this when replies in private conversations should go out from
  the app. The trade-off is that the token Verdict holds can post as the user.

  A user-mode app has no bot, so there is no Verdict DM to type into (its Messages tab is read-only). That is on
  purpose: a bot that never posts would be a second Verdict identity in the workspace, and what the user types is
  their own message, which never becomes a card anyway. To try a user-mode install, have someone else (or a second
  Slack account) DM the user or @-mention them in a channel, as the real triggers will.

Google is off (`GOOGLE=off`): no Gmail or Calendar, so no scheduling (see `verdict check`).

## What runs, and what doesn't

Three login items and nothing else: the server (bound to `127.0.0.1:8765`, sign-in required, no simulation panel),
the tunnel (an outbound connection to Cloudflare; nothing listens on the network), and `caffeinate`. The install
leaves out the parts of the repo that don't belong on someone's own computer: `scripts/` (including
`serve-main.sh`, the developer's sign-in-free dev server that listens on all interfaces) and the hosted server's
deploy kit (`server/deploy/*` other than `local/`, including the timer that pulls `main` every 30 seconds). Check
with `launchctl list | grep verdict` and `lsof -nP -iTCP -sTCP:LISTEN | grep -i python` (only `127.0.0.1:8765`).

## Removing it completely

1. **On the Mac** (the user): `~/Library/Application\ Support/Verdict/bin/verdict uninstall --data`. Each connected
   Slack workspace is disconnected first, which hands its tokens back to Slack so they stop working at once; then the
   three login items and the whole `~/Library/Application Support/Verdict` folder (code, settings, messages, cards,
   passwords, speech model) are deleted. (`verdict uninstall` without `--data` only stops it and keeps the data.)
   Claude Code stays: it isn't Verdict's.
2. **The Slack app** (the operator): at https://api.slack.com/apps, open the app, Basic Information, Delete App.
3. **On Cloudflare** (the operator): `CF_API_TOKEN=… CF_ACCOUNT_ID=… server/deploy/local/tunnel.sh --remove <hostname>`
   deletes the Access policy, the DNS name and the tunnel; or delete them in the dashboard.

## Updates

Nothing updates on its own: no timer, no pulling. To update, `git pull` in the copy of the repo and run
`server/deploy/local/install.sh` again (no settings file needed: the install keeps its settings and data).
`verdict update` instead downloads the latest `main` (or `verdict update <tag>`) without a copy of the repo;
`verdict rollback` puts the previous release back.

## Testing without Cloudflare or Claude

`TUNNEL=quick` and `LLM=stub` in `verdict.env` (in place of `TUNNEL_TOKEN` and `PUBLIC_URL`) give a throwaway `https://<random>.trycloudflare.com` address (it changes when the tunnel
restarts; `verdict url` shows the current one, then `verdict set PUBLIC_URL=…`) and placeholder cards. This is how the
installer is tested in a Linux VM.
