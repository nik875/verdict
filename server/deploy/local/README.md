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
computer; their tokens never go to the Mac. The operator then sends the user four values privately: the tunnel token
and the Slack app's Client ID, Client Secret and Signing Secret. Step 3 is the user's, on their Mac.

1. **The tunnel** (on any machine, with a Cloudflare API token for the zone; scopes listed in `tunnel.sh`):

   ```
   CF_API_TOKEN=… CF_ACCOUNT_ID=… server/deploy/local/tunnel.sh verdict-chris.example.com chris@example.com
   ```

   It prints the tunnel token. `/slack/events` bypasses Access (Slack proves itself with the signing secret).

   Without an API token that can manage tunnels and Access, a tunnel can be made with `cloudflared tunnel login`
   (browser), `cloudflared tunnel create <name>`, `cloudflared tunnel route dns <name> <hostname>` and
   `cloudflared tunnel token <name>`; install with that token and `TUNNEL=local`. (Or write a cloudflared config to
   `cloudflared.yml` in the install folder: tunnel id, `credentials-file`, ingress to `http://127.0.0.1:8765`; when
   it exists the tunnel service runs it, and `verdict restart` picks it up.) It has **no Access policy**:
   only Verdict's own sign-in protects the site, so use it for testing, not for someone else's data.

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
   post (`chat:write`, `chat:write.public`). Copy the Client ID, Client Secret and Signing Secret. A workspace that
   requires admin approval for apps needs that approval before the user can connect it.

3. **The install** (on the Mac, in Terminal, as the user, logged in at its screen):

   ```
   curl -fsSL https://raw.githubusercontent.com/nik875/verdict/main/server/deploy/local/install.sh | VERDICT_USER=chris bash
   ```

   It prints the sign-in password once. Then the four values and the address. If the operator sent them as a file of
   `KEY=value` lines, `verdict set - < that-file`, then delete the file. Or paste them (finish with Ctrl-D), rather
   than typing them into the command, so they don't end up in the shell's history:

   ```
   ~/Library/Application\ Support/Verdict/bin/verdict set -
   TUNNEL_TOKEN=…
   PUBLIC_URL=https://verdict-chris.example.com
   SLACK_CLIENT_ID=…
   SLACK_CLIENT_SECRET=…
   SLACK_SIGNING_SECRET=…
   ```

4. If Claude Code isn't signed in yet, run `claude` once and sign in. `verdict check --claude` makes one real call to
   Claude; if the login items can't use that sign-in, run `claude setup-token` and `verdict set
   CLAUDE_CODE_OAUTH_TOKEN=…`.

5. `verdict status` shows `online http 200` once the tunnel is up (a request from outside first passes Access, so
   expect Cloudflare's sign-in page at the address in a browser).

Then the user opens the address on their phone: the Cloudflare email code, then Verdict's sign-in, Connect Slack, Add
to Home Screen, notifications.

## How sending works here (`SLACK_SEND=bot`)

- A reply in a **public channel** (or a thread in one) is posted by the Verdict bot, as "*Name:* text".
- A reply in a **DM, group DM or private channel** can't come from a bot: after the swipe the app shows "Send this in
  Slack", and one tap copies the text and opens that conversation in Slack.
- Google is off (`GOOGLE=off`): no Gmail or Calendar.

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

Nothing updates on its own: no timer, no pulling. `verdict update` installs the latest `main` (or `verdict update <tag>`), keeping the data
and settings; `verdict rollback` puts the previous release back.

## Testing without Cloudflare or Claude

`TUNNEL=quick LLM=stub` gives a throwaway `https://<random>.trycloudflare.com` address (it changes when the tunnel
restarts; `verdict url` shows the current one, then `verdict set PUBLIC_URL=…`) and placeholder cards. This is how the
installer is tested in a Linux VM.
