# Setting up a self-hosted Verdict: runbook for an agent

You are bringing up Verdict on someone's Mac so it serves their phone at `https://<SITE>`, with their Slack connected.
Everything is driven by one script, `server/deploy/local/setup.sh`, run from a checkout of this repo on the operator's
computer (or on the Mac itself). Read this file, write the settings file, run the script, and do what its last line
says. Don't improvise steps the script already does.

## What the script does

| Step | What | Done by |
|---|---|---|
| 1 | Finds the Mac and the user logged in at its screen; checks Claude Code is installed | ssh |
| 2 | Cloudflare: a tunnel, the DNS name `SITE`, and an Access policy letting only `ALLOW_EMAILS` through (`/slack/events` bypasses it) | `tunnel.sh`, Cloudflare API |
| 3 | Installs or updates Verdict on the Mac as that user, with the tunnel token; makes the sign-in account | `install.sh` over ssh |
| 4 | Waits until `https://SITE/slack/events` answers from the internet | curl |
| 5 | Makes the Slack app from the manifest and saves its keys on the Mac (only the first time) | Slack API |
| 6 | Readiness check on the Mac, including one real Claude call; checks Access is in front and the webhook refuses unsigned events | `verdict check --claude --json` |

Run it again after any fix: it keeps what exists. The install is updated to `VERDICT_REF`, and the Slack app and the
account are not made twice.

**Exit status:** `0` means done, and the script prints what the user does next. `2` means **waiting on a human**: the
line starting `WAITING ON A HUMAN:` says exactly what to ask for. Ask for it, put the answer in the settings file, run
again. `1` means failed: the output and `<settings>.log` say why.

## Preconditions

- **The operator's computer:** this repo, `bash`, `python3`, `curl` (7.62+), `ssh`.
- **The Mac:** macOS on Apple silicon or Intel, online. The user is **logged in at the Mac's screen**: the services are
  their login items, so they stop at log out and start again at log in. Claude Code is installed and signed in as
  that user. The install also downloads the on-device speech model (~0.5 GB, into the Verdict folder), so the Mac
  needs the disk space and access to huggingface.co at install time; no OpenAI key is needed for the mic.
- **ssh to the Mac with a key.** If ssh logs in as the Mac's user, no sudo is needed anywhere. If it logs in as
  another account (an admin or agent account), that account needs passwordless `sudo`. The script uses it only to
  run things as the Mac's user, inside their login session: `sudo launchctl asuser <uid> sudo -u <user>`. That gives
  access to their login items and their keychain (Claude Code's sign-in). **Nothing is installed as root.**
- **A Cloudflare API token** for the account that holds `SITE`'s zone, with:
  - Account › Cloudflare Tunnel › Edit
  - Account › Access: Apps and Policies › Edit
  - Account › Access: Organizations, Identity Providers, and Groups › Read
  - Zone › DNS › Edit (that zone)

  Zero Trust must be set up on the account once, in the dashboard (Zero Trust: a team name and the Free plan).
- **A Slack app configuration token** for the user's workspace: at https://api.slack.com/apps, under "Your App
  Configuration Tokens", choose Generate Token. Use its **Refresh Token**: the script rotates it on each run and
  writes the new one back into the settings file, so it keeps working.
  Or, if a Slack app was already made for this address (its request URL and redirect URL use `SITE`), put its keys in
  the settings file instead and no token is needed; the app must be installable in the user's workspace.

The two tokens and the Zero Trust setup are one-time human steps per operator, not per install. Every other step is
the script's.

## The settings file

Shell `KEY='value'` lines, mode 600, **outside the repo** (it holds tokens; `*.env` is gitignored as a backstop).
The script reads settings only from this file, never from your shell's environment.

```sh
SITE='verdict.example.com'              # the address; its zone is on the Cloudflare account
ALLOW_EMAILS='user@example.com'         # who Cloudflare Access lets through (comma-separated)
VERDICT_USER='alex'                     # the Verdict sign-in account to make
MAC='admin@mac.example'                 # ssh target; leave empty to install on this computer
SSH_OPTS='-i ~/.ssh/mac_key'            # optional extra ssh options
MAC_USER=''                             # optional; default: whoever is logged in at the Mac's screen
CF_API_TOKEN='…'
CF_ACCOUNT_ID='…'
CF_ZONE=''                              # optional; default: SITE's last two labels
SLACK_CONFIG_REFRESH_TOKEN='xoxe-1-…'   # rewritten by the script on every run
# or, instead of the config token, an app already made for SITE (its Basic Information page; App ID is for --remove):
# SLACK_APP_ID='A0…' SLACK_CLIENT_ID='…' SLACK_CLIENT_SECRET='…' SLACK_SIGNING_SECRET='…'
# optional
SELF_ONLY='1'                           # for a trial: Verdict only ever sends to the user themself
SLACK_TEAMS=''                          # workspace ids for "Connect another workspace"
OPENAI_API_KEY=''                       # optional: the mic transcribes on the Mac by default (no key needed)
TRANSCRIBE=''                           # local (default, unless OPENAI_API_KEY is set) or openai
WHISPER_MODEL=''                        # on-device model; default small.en (~0.5 GB download, English only)
CLAUDE_CODE_OAUTH_TOKEN=''              # only if Claude's keychain sign-in doesn't work for the service (see below)
VERDICT_REF='main'                      # the release to install
```

Run:

```
server/deploy/local/setup.sh ~/verdict-setup/<name>.env
```

It writes `<name>.log` (the install's output) and, the first time, `<name>.password` (mode 600) next to the settings
file. **Give the password to the user privately.** Never paste it into a chat, an issue or a log.

## When it waits on a human

| The line says | Ask the human to |
|---|---|
| nobody is logged in at the Mac's screen | log in to the user's account on the Mac itself |
| Claude Code isn't installed | install it on the Mac and sign in (`claude`, then `/login`) |
| set CF_API_TOKEN / the token needs … / Access is not ready | create or widen the Cloudflare token, or set up Zero Trust (the line names what's missing) |
| Slack needs an app configuration token / refused it | generate a configuration token and give you its Refresh Token |
| Claude Code isn't signed in for … | run `claude setup-token` in Terminal on the Mac as that user, and give you the token for `CLAUDE_CODE_OAUTH_TOKEN` |

## After it's done: the user

The script prints these steps. The user does them on their phone, and you can't do them for them:

1. Open `https://SITE`. Cloudflare sends a code to their email; the sign-in lasts 30 days on that device.
2. Sign in to Verdict with the account name and password.
3. Connect Slack. Allow read-only access for their account, plus the Verdict bot, which can only post. If the
   workspace requires admin approval for apps, an admin approves it there.
4. Add to Home Screen, open it from there, and allow notifications.

## Looking after it (on the Mac, as the user)

`~/Library/Application Support/Verdict/bin/verdict` has these commands:
- `status`
- `logs`
- `check [--claude] [--json]` (includes a `Mic` line: on-device model present, or the OpenAI key set)
- `set KEY=value` (or `set -` to read settings from stdin)
- `update [ref]` and `rollback`
- `add-user NAME`
- `uninstall [--data]`

Nothing updates itself: there's no timer and no pulling. To update, run setup.sh again or `verdict update`.

- **Pause it:** for each of `server`, `tunnel` and `awake`, run `launchctl bootout gui/$(id -u)/com.verdict.<name>`.
  Rename each `~/Library/LaunchAgents/com.verdict.<name>.plist` to `….plist.disabled`, so they don't come back at
  log in.
- **Resume it:** rename the plists back and run `launchctl bootstrap gui/$(id -u) <plist>` for each, or run
  `verdict update` (it reinstalls and loads them).
- **Remove it completely:** `setup.sh --remove <settings file>`. It revokes every Slack token, deletes the install,
  its data and its login items (paused ones too), checks that nothing is left on the Mac, then deletes the Slack app
  and the Cloudflare tunnel, DNS name and Access policy. Without the tokens it says which of those a human must
  delete by hand (exit 2). The README's "Removing it completely" section has the manual steps.

## Don't

- Don't write the user's hostname, email, tokens, password, the Mac's name or anything else about their setup into
  this repo, its issues or its commits. The repo is public.
- Don't use `TUNNEL=quick` for a real user. It's a test mode with a throwaway address and no Access.
- Don't open ports on the Mac or bind the server to anything but `127.0.0.1`. The tunnel connects outward.
- Don't run `scripts/serve-main.sh` on the Mac. It's the developers' sign-in-free dev server, and the install leaves
  it out.
