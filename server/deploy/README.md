# Deploying Verdict

One small VM (Ubuntu 24.04, 2 GB; a DigitalOcean droplet is fine), Caddy for HTTPS, uvicorn under systemd. The site
runs live mode: sign-in, the setup screens, and Chris's real Slack and Google. Never set `DEV=1` here: dev mode has no
sign-in. All commands run from the repo root on your laptop.

| Script | What it does |
|---|---|
| `provision.sh root@<ip> <domain>` | Once per VM: packages, Caddy, Claude Code, firewall, user, systemd units, `/etc/verdict/verdict.env` with fresh secrets, and the auto-update timer |
| `deploy.sh root@<ip>` | By hand: ship your local `HEAD` instead (the timer puts origin/main back on its next change) |
| `set-env.sh root@<ip> KEY=value …` | Change settings, restart, run the check (no arguments: just the check) |
| `add-user.sh root@<ip> <name>` | Make a sign-in account; prints its password once |

The readiness check (`python -m app.live.check`, run by the last three) lists every setting as `ok`, `warn` or `FAIL`.
It also confirms the Google and Slack keys are accepted, without anyone signing in.

## 1. The VM and the domain (5 minutes)

1. Create the VM (Ubuntu 24.04, your SSH key). Note its IP.
2. DNS: an `A` record `<domain> → <IP>`. If the domain is on Cloudflare, turn the proxy off so Caddy can get its
   certificate.
3. `server/deploy/provision.sh root@<IP> <domain>`. The repo is private, so the VM pulls it over SSH with its own
   **read-only deploy key** (`/root/.ssh/verdict_deploy`, made on the VM; GitHub's host keys are checked against
   their published fingerprints). With `gh` signed in, provision.sh adds the key to the repo itself; otherwise it
   prints the public key: add it at github.com/nik875/verdict → Settings → Deploy keys, "Allow write access" off.
   Never copy the private key off the VM.
4. Wait about a minute: the VM deploys origin/main on its own (`ssh root@<IP> journalctl -u verdict-update -f`).
   `server/deploy/set-env.sh root@<IP>` runs the check, which shows `FAIL` for Google and Slack until steps 2 and 3.
5. `server/deploy/add-user.sh root@<IP> chris`. This is the username and password Chris gets.

`https://<domain>` now shows the sign-in page.

## 2. Google (Gmail and Calendar; 10 minutes, in the browser)

Done once, signed in as an admin of the equistamp.com Google Workspace, at https://console.cloud.google.com:

1. **Project:** create one (for example "Verdict") inside the equistamp.com organization.
2. **APIs:** APIs & Services → Library → enable **Gmail API** and **Google Calendar API**.
3. **Consent screen:** Google Auth Platform → Get started. App name "Verdict", support email yours, **Audience:
   Internal**. Internal means Google doesn't review the app and the sign-in never expires after 7 days, unlike a
   "Testing" app.
4. **Scopes** (Data access → Add or remove scopes): `openid`, `email`, `gmail.modify`, `gmail.send`,
   `calendar.events`, `calendar.freebusy`.
5. **Client:** Clients → Create client → **Web application**. Authorized redirect URI:
   `https://<domain>/auth/google/callback`. To also try it on a laptop server, add
   `http://localhost:8789/auth/google/callback`. Create it, then copy the client ID and secret.
6. `server/deploy/set-env.sh root@<IP> GOOGLE_CLIENT_ID=… GOOGLE_CLIENT_SECRET=… GOOGLE_LOGIN_HINT=chris@equistamp.com`

## 3. Slack (both workspaces; 5 minutes, in the browser)

1. Print the app's manifest: `cd server && .venv/bin/python -m app.live.check slack-manifest https://<domain>`
2. https://api.slack.com/apps → **Create New App → From a manifest** → pick the **EquiStamp** workspace → paste it
   (JSON tab) → Create. The site must already be deployed (step 1), because Slack checks the events URL right away.
   The manifest sets user scopes only (no bot), the redirect URL, events on Chris's behalf, and no token rotation.
3. **Manage Distribution** → Activate Public Distribution. This lets the same app be installed in MAIP too. It isn't
   a Marketplace listing and needs no review.
4. From **Basic Information**, copy the Client ID, Client Secret and Signing Secret.
5. `server/deploy/set-env.sh root@<IP> SLACK_CLIENT_ID=… SLACK_CLIENT_SECRET=… SLACK_SIGNING_SECRET=… SLACK_TEAMS=<EquiStamp team id>,<MAIP team id>`

   Team ids start with `T`. Each is in its workspace's URL at https://app.slack.com (`/client/T…/`).

In MAIP, a distributed app gets Slack's lowest history limit (one call a minute). Live messages aren't affected; only
MAIP's first backfill is slow. See `../../BACKEND-PLAN.md` §2.

## 4. The model and the mic

- **Claude** (writes the cards): on your laptop run `claude setup-token`, then
  `set-env.sh root@<IP> CLAUDE_CODE_OAUTH_TOKEN=…`. To try the site without it, `LLM=stub` writes placeholder cards.
- **Mic** (voice notes are transcribed by OpenAI): `set-env.sh root@<IP> OPENAI_API_KEY=…`.

When `set-env.sh root@<IP>` prints `ready`, send Chris the link and his credentials. The app takes him through
connecting Google and both Slacks, Add to Home Screen, and notifications.

## Every update

Nothing to do: land on main. `verdict-update.timer` checks origin/main every 30 seconds. When main moves, it copies the
new code in, installs requirements if they changed, and restarts. If the new build doesn't answer within 30 seconds,
the timer puts the previous build back (`server/deploy/autodeploy.sh`). It deploys only committed files, so nothing gitignored (the export, transcripts, eval data, keys) can reach
the VM. `private/roster.md`, which tells the model who's who, is copied by hand once with `deploy.sh` or `scp`. The database, token key and Claude
sign-in are kept across deploys, and nobody is signed out.

Logs: `ssh root@<IP> journalctl -u verdict -f`. To remove an account, delete its line from
`/etc/verdict/users.htpasswd`. The change applies without a restart.

When the demo is over, destroy the VM: a powered-off droplet still bills.
