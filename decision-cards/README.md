# Decision Deck (UI demo)

A minimal card UI for the decision assistant. It replays Mon Dec 7 with the three picked events (see
`../demo-day-2026-12-07.md`). This is UI only: options, drafted messages and the voice transcript are scripted in
`app.js` (`DECISIONS`).

## Run

```
cd decision-cards
python3 -m http.server 8787 --bind 127.0.0.1
```

Open http://localhost:8787. On a desktop browser the app shows inside a phone frame, with a few gesture notes beside it.

**On a phone over Tailscale.** Run this on the machine that's on the tailnet, alongside the server above:

```
tailscale serve --bg 8787
```

Then open the `https://<machine>.<tailnet>.ts.net` URL it prints. HTTPS also lets you install the app to the home
screen ("Add to Home Screen").

## How it works

- **One card fills the screen.** Above it is only the position in the stack (1/3).
- **Swipe left or right** to turn the card to that option. It turns in place, with no movement, and commits past halfway.
  The option shows a one-line summary and who hears from you, and how.
- **Swipe the same way again** to send. The card follows your finger and is thrown off the screen. A half-second burst
  follows, listing each action just taken with a check mark drawing in next to it. Then the next card is dealt.
- **Swipe the other way** to go back to the decision.
- **Tap any "who hears from you" row** to see the exact message that person will get, and edit it. Done saves; the row
  is marked "edited", and the edited text is what's sent. One post that tags several people is edited once for all
  of them. Drafts use Chris's real Dec 7 messages where he sent one.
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
- **Remind me** (top of the decision face only) turns the card over to a calendar-block screen. Its defaults follow the
  "Later" section of `../APP-SPEC.md`:
  - **Length:** 5 minutes for a deferred decision (20 for a call, 10 otherwise).
  - **When:** 1 day after the ask arrived, near the same time of day. A sooner hard deadline wins.
  - **Where:** the closest free slot in Central working hours (9 AM–6 PM), preferring the edges of his meetings. This
    uses his real Dec 8–11 calendar (`calendar-data.js`, generated from `data/A_attention/calendar.json`).
  - **Adjusting:** day and length chips recompute the slot. Tapping the day view moves the block.
  - **Acknowledgement:** an optional "Let them know" message, off by default (APP-SPEC open question 6).
  - One tap on "Remind me Tue 2:30 PM" adds the `◆ Decide: …` block. Back, or any swipe, returns to the decision.
- **Open thread** ("From <sender> via Slack ↗", under the top buttons) opens the platform's app on a phone. It
  changes nothing: no messages are marked read and the card stays put. The real app will open the exact message.
- When the last card is done, a check mark draws itself, followed by a summary comparing each choice with what Chris
  actually did on Dec 7.
- **Keyboard (desktop):** ← / → swipe, hold Space to talk (or tap the keyboard icon to type), X dismisses, R reminds, O opens the thread, Esc closes a proposal.

## Demo script

The demo walkthrough is kept with the private demo data (`demo-data.js`), not in the repo.

## Files

- `index.html`: the page shell.
- `styles.css`: the styles.
- `calendar-data.js`: Chris's Dec 7–12 calendar in Central time, generated from the export. Private: gitignored.
- `demo-data.js`: the demo deck (`DECISIONS`, `DRAFTS`). Private: gitignored. Copy `demo-data.example.js` to start.
- `app.js`: rendering, gestures and motion. Flips run in JavaScript, so the face that's turned away is always hidden.
- `fonts/`: self-hosted Fraunces and Inter (OFL licence).
- `sw.js`: offline cache that tries the network first.
- `manifest.webmanifest`, `icon.svg`: the PWA manifest and icon.

## If the phone shows an old build

The service worker fetches every file with `cache: 'no-cache'`, and the page reloads itself once when a new worker
takes over. An already-open tab picks up changes on its next load. Pull to refresh once, or close and reopen the tab.
