# Verdict: setup and onboarding spec

Status: draft, 2026-12-13. This is part of the app spec (`APP-SPEC.md`), and it replaces `BACKEND-PLAN.md` §9. The
connectors are **Slack (EquiStamp, MAIP) and Google**. The Beeper companion is deferred and not part of setup.

Chris gets **a link and credentials** for an account we created. The app guides everything else.

Setup runs only in live mode (the default). Dev mode (`python -m app --dev`) is the simulation: no sign-in, no setup.
Screens 2-4 are built in `decision-cards/setup.js`, with their state and the OAuth flows in `server/app/live/routes.py`.

## Screens

1. **Sign in.** Username and password for the pre-made account. **Built** (see "Sign-in" below). Until he signs in,
   nothing else on the server can be reached.
2. **Welcome.**
   - Title: "Welcome to Verdict".
   - One line below it: "Connect your Equistamp, MAIP, and Gmail workspaces".
   - The connectors sit at the top of the screen. Each connected account shows a green **Connected** bubble.
   - **Connect Google:** opens Google's approval screen and returns here, then shows ✓.
   - **Connect Slack:** opens Slack's approval screen. Once a workspace is connected, the button changes to **Connect
     another workspace**, and the connected workspaces are listed with ✓.
   - **Continue** at the bottom.
3. **Add to Home Screen.** A single screen of instructions for adding the app from Safari, plus **Continue**.
4. **Notifications.** Shown when the app is opened from the Home Screen, or after Continue. One button triggers the
   iOS permission prompt.
5. **Today's cards.** The cards so far today. With no cards: **"Looks like you're caught up!"**

## Sign-in

Built in `server/app/auth.py` and `server/app/login.html`, from standard parts only:

- **Accounts:** an htpasswd file with bcrypt hashes (`AUTH_USERS_FILE`). We make them right before deployment:
  `cd server && .venv/bin/python -m app.auth chris builder >> users.htpasswd` prints a random password for each, once.
  `htpasswd -nB <user>` from Apache's tools makes the same lines. The file is re-read when it changes, so adding or
  removing an account needs no restart, and removing one signs it out at once.
- **Session:** Starlette's `SessionMiddleware`, a signed cookie (`SESSION_SECRET`), HttpOnly, Secure, SameSite=Lax,
  90 days. Keep `SESSION_SECRET` the same across deploys, or every deploy signs him out.
- **The gate:** every path needs a session except `/login`, `/logout`, `/slack/events` (checked with Slack's signing
  secret instead), and what the sign-in page and Add to Home Screen load (`/manifest.webmanifest`, `/icon.svg`,
  `/fonts.css`, `/fonts/*`). A page redirects to `/login?next=…`, and he lands back where he was. `/api/*` answers 401,
  and the deck then goes to the sign-in page.
- **Fails closed:** with no `AUTH_USERS_FILE` or `SESSION_SECRET`, every request gets 503 "Sign-in isn't set up".
- **Wrong password:** "That username and password don't match.", and the username is kept. There is no rate limit;
  the generated passwords are long enough not to need one.
- **Not built yet:** a sign-out button, password change and reset. We re-issue a password if one is lost.
- **OAuth callbacks** (Google, Slack) are behind the gate too. The callback ties the approval to the signed-in account
  through the OAuth `state`, so whichever browser finished it, the connector lands on his account.

## Notes

- **Cards are ready before he gets there.** Connecting a source starts the backfill on the server right away, so cards
  for today's asks are generated and stored while he is still on screens 2–4.
- **The installed app needs its own sign-in.** iOS doesn't share Safari's storage with home-screen apps. Mark the
  screen 1 fields `autocomplete="username"` / `current-password` so iOS saves the password, and the installed app's
  sign-in becomes one Face ID tap. It then skips straight to screen 4.
- **Notifications need the installed app.** If he taps Continue on screen 3 without installing, the app is still in
  Safari, where iOS has no web push. Skip screen 4 and go to the cards.
- **Progress is saved on the server** (which connectors are done, whether notifications were asked), so every launch
  resumes at the right screen.
- **Approvals are tied to his account on the server**, not to a browser cookie. A Google or Slack approval completes
  correctly whichever browser finished it, and the welcome screen polls to show the ✓.
- **Slack:** he picks the workspace with the switcher on Slack's approval screen. On "Connect another workspace", pass
  `team=<team_id>` for whichever of EquiStamp or MAIP isn't connected yet, so it's preselected. **Google:** pass
  `login_hint=chris@equistamp.com`.
