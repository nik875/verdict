# Verdict: setup and onboarding spec

Status: draft, 2026-12-13. This is part of the app spec (`APP-SPEC.md`), and it replaces `BACKEND-PLAN.md` §9. The
connectors are **Slack (EquiStamp, MAIP) and Google**. The Beeper companion is deferred and not part of setup.

Chris gets **a link and credentials** for an account we created. The app guides everything else.

## Screens

1. **Sign in.** Username and password for the pre-made account.
2. **Welcome.**
   - Title: "Welcome to Verdict".
   - One line below it: "Connect your Equistamp, MAIP, and Gmail workspaces".
   - **Connect Google:** opens Google's approval screen and returns here, then shows ✓.
   - **Connect Slack:** opens Slack's approval screen. Once a workspace is connected, the button changes to **Connect
     another workspace**, and the connected workspaces are listed with ✓.
   - **Continue** at the bottom.
3. **Add to Home Screen.** A single screen of instructions for adding the app from Safari, plus **Continue**.
4. **Notifications.** Shown when the app is opened from the Home Screen, or after Continue. One button triggers the
   iOS permission prompt.
5. **Today's cards.** The cards so far today. With no cards: **"Looks like you're caught up!"**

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
