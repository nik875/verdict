# Decision Deck

The phone app for the decision assistant: a PWA served by `../server`, which builds the cards, drafts the messages and
sends them. Every card, option, proposal, send, Later block and calendar view comes from the server's `/api/*`. Nothing
is scripted in the page.

## Run

The server serves this folder. See `../server/README.md`:

```
cd server && .venv/bin/uvicorn app.api:app --port 8765
```

Open http://localhost:8765. On a desktop browser the app shows inside a phone frame. Next to it are gesture notes and
buttons that advance the simulated clock (+15m, +1h, +4h, +1d). New cards join the deck as the clock moves.
On a wide screen (1000 px and up) the simulation panel sits on the right (`sim.js`, `sim.css`): step to the next deck
change or the next day, step back, or reinstall on any evening in the data. See `../BACKEND-PLAN.md` 3b.

**On a phone over Tailscale:** run `tailscale serve --bg 8765` and open the `https://<machine>.<tailnet>.ts.net` URL it
prints. HTTPS is needed for the mic, notifications and "Add to Home Screen".

## How it works

- **Tutorial.** Once, on first signup, right after Continue on the connect screen (never again on its own), a sample
  card teaches the swipes: right to accept, left to go back, left to decline, left again to send. Nothing is sent.
  Meanwhile the server is already backfilling the new accounts and framing the first real cards. The account panel's
  **Show tutorial** runs it again, and `?tutorial` shows it in dev mode.
- **One card fills the screen.** Above it is only the position in the stack (1/3).
- **Swipe left or right** to turn the card to that option. It turns in place, with no movement, and commits past halfway.
  The option shows a one-line summary and who hears from you, and how.
- **Swipe the same way again** to send. The card follows your finger and is thrown off the screen. A half-second burst
  follows, listing each action just taken with a check mark drawing in next to it. Then the next card is dealt.
- **Swipe the other way** to go back to the decision.
- **Tap any "who hears from you" row** to see the exact message that person will get, and edit it. Done saves; the row
  is marked "edited", and the edited text is what the server sends.
- **Keyboard and mic (bottom center, on every card):** use them to give an instruction by typing or by voice.
  - **Keyboard:** tapping it moves the card's description to the top and opens a text box. Sending is handled
    exactly like a voice note.
  - **On the decision face:** say or type what you want instead.
  - **On an option face:** change that option ("Edited · …"). The edited card keeps the option's direction: swipe the
    same way to send it, or the other way to discard the edit and return to the option.
  - **On a proposal card:** edit it again. The same card turns over with the revision, and every instruction is
    quoted. Cards don't stack. One back swipe discards the whole edit; another returns to the decision.
  - ✕ on a proposal card throws it away and returns to the card underneath.
- **Dismiss** (top of the decision face only) handles it yourself. Nothing is sent, the messages stay unread, and the
  card doesn't come back.
- **Remind me** (top of the decision face only) turns the card over to a calendar-block screen (with no calendar
  connected, `/api/deck` says `scheduling: false`: the same screen picks a time and the card just comes back then). Its defaults follow the
  "Later" section of `../APP-SPEC.md`:
  - **Length:** 5 minutes for a deferred decision (20 for a call, 10 otherwise).
  - **When:** 1 day after the ask arrived, near the same time of day. A sooner hard deadline wins.
  - **Where:** the closest free slot in Central working hours (9 AM–6 PM), never in the past, preferring the edges of
    his meetings. The day view is his calendar from `/api/calendar`.
  - **Adjusting:** day and length chips recompute the slot. Tapping the day view moves the block.
  - **Acknowledgement:** an optional "Let them know" message, off by default (APP-SPEC open question 6).
  - One tap on "Remind me Tue 2:30 PM" adds the `◆ Decide: …` block. Back, or any swipe, returns to the decision.
- **Open thread** ("From <sender> via Slack", under the top buttons) opens the source message and changes nothing
  (no messages marked read, the card stays put). The server sends each card's links as `source.open_url` (web) and
  `source.app_url` (app, when there is one):
  - **Slack:** the message permalink, with `thread_ts` for a reply so it opens in its thread. Slack itself opens it in
    the app when installed (universal link on a phone, the "Open in Slack" hand-off on desktop), else in the browser.
  - **Email:** Gmail on the web (`#all/<thread>` with `authuser`, so archived threads and a second signed-in account
    work). On iPhone the deck first tries the Gmail app (`googlegmail:///cv=<thread>/accountId=1`, an undocumented
    scheme) and goes to the web link if the app hasn't taken over after 1.5 s.
  - The button is greyed out on a card with no link (the sample card).
- **Sending** goes to the server first. If a message still has a blank only Chris can fill (`[your time]`), a text
  box asks for it. If a recipient can't be reached, the card springs back with the reason. After a send, an **Undo**
  bar stays up for the server's undo window (5 s). Nothing leaves until that window closes.
- **Voice:** holding the mic (or Space) records a clip. On release, the clip goes to the server, which transcribes it
  with OpenAI and then drafts the proposal from the text. Where the browser can't record (it needs https or
  localhost), the keyboard does the same thing.
- **A failed send** reopens the card with the error on it. Swiping again retries.
- When the last card is done, a check mark draws itself, followed by a summary of what was decided and sent, and a
  "Turn on notifications" button (Web Push; iOS asks for permission only from a tap). The page checks every 10 s
  for new cards. Tapping a notification opens the deck on that card (`/?card=<id>`).
- **Keyboard (desktop):** ← / → swipe, hold Space to talk (or tap the keyboard icon to type), X dismisses, R reminds, O opens the thread, Esc closes a proposal.

## Files

- `index.html`: the page shell.
- `styles.css`: the styles.
- `app.js`: API calls, gestures and motion. Flips run in JavaScript, so the face that's turned away is always hidden.
- `fonts/`: self-hosted Fraunces and Inter (OFL licence).
- `sw.js`: pass-through worker (makes the app installable, never serves a saved copy), plus push and notification-tap handlers.
- `manifest.webmanifest`, `icon.svg`: the PWA manifest and icon.

## Not built yet

- Nothing on the list right now.

## If the phone shows an old build

The service worker fetches every file with `cache: 'no-cache'`, and the page reloads itself once when a new worker
takes over. An already-open tab picks up changes on its next load. Pull to refresh once, or close and reopen the tab.
