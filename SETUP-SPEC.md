# Decision app: setup and onboarding spec

Status: draft, 2026-12-13. This is part of the app spec (`APP-SPEC.md`), and it replaces `BACKEND-PLAN.md` §9 and the
"Auth" paragraph in §4. The scope is the core connectors only: **Slack (EquiStamp, MAIP) and Google (Calendar and
Gmail)**. The Beeper Mac companion is deferred and has **no place in this sequence** (see the end of this doc).

## The rule

Chris gets **one link and one set of credentials**, for an account we created in advance. Nothing else: no install
document and no instructions in a message. From there, **the app guides every step itself**. Every step must look like a
normal consumer product: Add to Home Screen, a sign-in form, the official Google and Slack approval screens, and the iOS
notification prompt. No tokens, terminals or remote desktops.

Target: **under 4 minutes**, done on his iPhone, with a laptop path if he opens the link there.

## What we prepare before sending the link

Everything that can be decided without Chris is decided in advance, so onboarding only asks him for things that need
his hands:

- **His account:** username `chris`, plus a temporary password. Expected identities: Google `chris@equistamp.com`,
  plus his Slack user in each workspace (matched after connect).
- **Pre-filled config**, shown to him for confirmation rather than asked for:
  - delegates: Abdul (EA, EquiStamp) and Hide (EA, MAIP), with their Slack handles;
  - the allowlist: both Slacks (DMs, group DMs, @-mentions, threads he's in) and chris@equistamp.com. Signal, the METR
    Slack and Teams don't exist in this app at all;
  - defaults: undo window, Later lengths, the acknowledgement default.
- **Infrastructure live and tested** with our own accounts: domain, Slack app, Google OAuth client (Internal), VAPID
  keys, a backfill that works.
- **The link:** `https://decide.<domain>/start`. It carries no secret. The credentials go in a **separate message**
  from the link (he cares about leaks; the two together are the key).

## The sequence

The app keeps a **server-side setup checklist** on the account, not in the browser:

```
installed · signed_in · google · slack_equistamp · slack_maip · notifications · tour_done
```

Every screen reads it and shows the next unfinished step, so he can stop halfway, switch devices, or reopen later and
pick up where he left off. A small progress line ("Step 3 of 6") sits on every screen.

### Why this order

Two iPhone facts decide the order:
1. **A home-screen app doesn't share storage with Safari.** A sign-in done in Safari doesn't carry into the installed
   app.
2. **Google and Slack approval screens are most reliable in plain Safari,** where he's probably already signed in to
   both. Inside an installed web app, leaving for another site opens a browser sheet. It may not have his existing
   Google or Slack sessions, so he might have to type passwords and two-factor codes, and returning to the app is less
   reliable.

So the **connections happen in Safari, before install**. The installed app then needs only a second sign-in, which
iCloud Keychain fills with Face ID because Safari offered to save the password the first time. Approvals are tied to
the **account on the server**, not to a browser cookie, so it doesn't matter which browser finished them.

> **Test tonight on a real iPhone** and keep whichever order works best. Option B is all inside the installed app: one
> sign-in, but approvals happen in the browser sheet. If the sheet keeps his Google and Slack sessions and returns
> cleanly, B is shorter. The checklist and server-bound approvals support both orders with no other changes.

### Step 0: open the link

- **On iPhone Safari:** go to step 1.
- **On a laptop or desktop:** "Decision Deck lives on your phone." Show a **QR code** of the same link, plus "or set
  up your connections here first". If he chooses that, steps 1–3 run on the laptop (often easier for typing passwords),
  and the phone later skips straight to install. The checklist makes this free.
- **Already installed** (opened from the Home Screen): skip to the next unfinished step.
- **Another iPhone browser** (Chrome and others): say "Open this in Safari to install", with a copy-link button.

### Step 1: sign in

- **Screen:** the app name, one sentence ("Your messages become decisions you can make in a swipe"), and username and
  password fields.
- Use the right `autocomplete` attributes (`username`, `current-password`) so iOS offers **Save Password**. That makes
  the later sign-in a single Face ID tap.
- **Don't force a password change.** The temporary password expires automatically 48 hours after first sign-in, or
  once the app is installed and signed in, whichever comes first. After that the 90-day session in the installed app
  is what counts.
- **Errors:** a wrong password gives a plain message. After 5 failures, lock for 15 minutes and tell him to contact
  us. No email reset flow: we're the support.

### Step 2: welcome and confirm (one screen)

- **What it does:** "When someone asks you for something on Slack or email, it becomes a card. Swipe to choose what to
  do; the app sends the replies for you. Anything it doesn't handle stays unread where it always was."
- **The privacy promise, three lines:**
  - Reads only what you allow (shown: both Slacks, chris@equistamp.com).
  - Nothing is sent without your swipe.
  - Disconnect anything at any time.
- **Pre-filled delegates:** "We'll hand things to Abdul (EquiStamp) and Hide (MAIP)", with an Edit link. One button:
  **Looks right**.

### Step 3: connect Google

- **Screen:** "Connect your calendar and email" and why: "free times for meetings, blocks for Later, and replies to
  email". One button, **Continue with Google**.
- **Request:** the Internal OAuth client, with `login_hint=chris@equistamp.com` and `hd=equistamp.com` so the right
  account is preselected. Scopes as in BACKEND-PLAN §2 (Calendar plus Gmail), in **one consent screen**.
- **On return:** "✓ Calendar connected · ✓ Gmail connected", then go to the next step automatically after a second.
- **Edge cases:**

  | What happens | What the app shows |
  |---|---|
  | **Wrong account** (a personal Gmail) | "That's `x@gmail.com`. Decision Deck uses chris@equistamp.com." **Try again**, with `prompt=select_account`. |
  | **Some boxes unticked** (Google lets people untick scopes) | Proceed with what was granted: "Calendar ✓ · Email not connected: email asks won't become cards." Offer **Add email** once; don't block. |
  | **Cancelled** | Stay on the step: "No problem, this is needed for scheduling and Later." **Try again** / **Skip for now**. Skipping hides calendar features and puts a reconnect card at the top of his deck. |
  | **Admin blocks the app** (Workspace API controls) | "Your Google Workspace blocked this app. We'll sort it out." Notify us. We test this tonight with our own equistamp.com account, so it shouldn't happen. |

### Step 4: connect Slack

- **Screen:** "Connect Slack", listing **EquiStamp** and **MAIP** as two rows, each with a **Connect** button. EquiStamp
  goes first.
- **Each Connect** opens Slack's own approval screen ("Decision Deck is requesting permission to access EquiStamp").
  The `team` parameter preselects the right workspace, so he doesn't need to find Slack's workspace switcher.
- **On return:** the row turns to "✓ EquiStamp: connected as Chris Canal", and the app moves its focus to the MAIP row.
- **Edge cases:**

  | What happens | What the app shows |
  |---|---|
  | **Not signed in to that workspace in this browser** | Slack shows its own sign-in. Nothing for us to do; mention it in the button subtitle: "You may need to sign in to Slack." |
  | **Wrong workspace approved** (team id doesn't match the row) | Keep the token if it's one of the two. Otherwise discard it: "That was *Other Workspace*. Tap Connect on MAIP and choose MAIP." |
  | **Workspace needs admin approval** | Slack shows "Request to install". The row shows "Waiting for approval", and the app pushes or updates when it's approved. Chris is likely the approver himself, so check before tomorrow. |
  | **Skip MAIP** | **Skip for now** is allowed. Settings → Connections offers it later. |
  | **Cancelled** | The row stays "Not connected" with **Connect**. |

- **Continue** is enabled once at least one workspace is connected.

### Step 5: add to Home Screen

This is the only step we can't do for him, so it's a picture, not a paragraph:
- An illustration of Safari's **Share** button with an arrow pointing to where it is on *his* screen. Bottom bar on
  iPhone; it moves on iOS 26-style layouts, so detect and adapt if possible. Then **Add to Home Screen**.
- One line: "Then open Decision Deck from your Home Screen to finish."
- The page detects the install. When it's opened standalone (`navigator.standalone` / `display-mode: standalone`), the
  installed app takes over and Safari shows "✓ Installed: open it from your Home Screen".
- **If he doesn't want to install:** a small "Use it in Safari instead" link. Everything works except notifications;
  say so in one line.

### Step 6: sign in again, inside the installed app

- The same form. **iCloud Keychain offers the saved password**, so it's one Face ID tap.
- Optional enhancement to test: a one-time **handoff token** in the web manifest's `start_url`, generated for this
  setup session and valid for 10 minutes, so the installed app signs in automatically. Use it only if iOS respects
  `start_url` reliably on the test phone. Otherwise keep the Keychain path.

### Step 7: notifications

- **Ask first, prompt second.** Screen: "Get a notification when something needs you." Show an example banner
  rendered in our UI ("Henri Lemoine · Intro to Connor?"), plus "About 6 a day on a weekday." Then one button, **Turn
  on notifications**, which triggers the iOS prompt. iOS only allows the prompt after a tap.
- **Allowed:** subscribe, then send a **real test push** within a few seconds ("You're all set: this is what a new
  decision looks like"). He sees it work.
- **Denied:** "Notifications are off. To turn them on: Settings → Notifications → Decision Deck." Include a
  screenshot, and continue anyway. The deck still works, and the checklist keeps `notifications` open, so a small
  banner offers it again later.
- **Not supported** (iOS older than 16.4, or not installed): skip silently and note it on the Connections screen.
- **Optional hint:** "Using a Focus mode? Add Decision Deck to its allowed apps so you don't miss decisions." Collapsed
  by default.

### Step 8: first cards

- **Backfill with visible progress:** "Reading today's messages…", with live counts per source ("Slack EquiStamp · 142
  messages", "Gmail · 61"). Per APP-SPEC "First install", cards come only from today's unanswered asks. The MAIP backfill
  is slow (Slack's 1-request-per-minute limit for distributed apps), so EquiStamp and Gmail show first and MAIP fills
  in behind.
- **Practice card first.** A gold tutorial card with the deck's real gestures: "Swipe right to flip → swipe right
  again to play." It executes nothing. One card, about 15 seconds, then it's gone forever.
- **Then the real deck:** "Found 6 things from today." If nothing was found: "All clear. We'll notify you when someone
  needs you."
- `tour_done`: setup is over. From now on, opening the app goes straight to the deck.

## After setup

- **Settings → Connections:**
  - Google, Slack EquiStamp, Slack MAIP, each with a status, **Reconnect** and **Disconnect**;
  - notifications status;
  - the allowlist, read-only, with "ask us to change".
- **A connection that breaks later** (revoked token, admin removed the app, Google consent withdrawn) becomes a
  **card at the top of his deck**, not an email: "Slack MAIP disconnected: Reconnect", one tap back into the same
  approval screen. It uses the deck he already knows, with no new surface.
- **Unfinished optional steps** (MAIP skipped, notifications denied) appear as one dismissible line above the deck,
  at most once a day.

## The Beeper companion (deferred)

Not in the sequence and **not mentioned** during onboarding. No "coming soon" rows: a teaser for something that doesn't
exist makes the app feel unfinished. The design reserves a place for it:
- When it's built, it appears in **Settings → Connections → More sources** ("Discord, WhatsApp, LinkedIn and X, via a
  small Mac helper").
- It can be **offered once as a card**, after he has used the app for a while: "Want Discord and WhatsApp asks here
  too?"
- Because the checklist is server-side and steps are independent, adding a `beeper` step later needs no change to
  steps 0–8.

## Backend implications

These replace BACKEND-PLAN §4 "Auth" and refine §9:
- **Login:** a username and password for a pre-made account (argon2 hash), plus the temporary-password expiry above.
  Google is a **connector**, not the login. Sessions: an HttpOnly, Secure, SameSite=Lax cookie, 90 days, per browser
  context (Safari and the installed app each get one).
- **OAuth `state` is bound to the account on the server** (a random id in a `oauth_states` table: account,
  provider, expected team, created_at, used), not to the cookie. Callbacks store tokens for that account whichever
  browser finished the flow, and **the app polls `GET /api/setup`** so the screen that started it advances by itself.
- **New endpoints:**
  - `GET /api/setup`: the checklist, plus per-connection detail (granted scopes, team names);
  - `POST /api/setup/:step/skip`;
  - `POST /api/push/test`;
  - `GET /api/backfill/status`.
- **Slack:** pass `team=<team_id>` on the authorize URL for each row, and check `team.id` in the callback against the
  row's expected team.
- **Google:** pass `login_hint`, `hd`, and `include_granted_scopes=true`. Record the granted scopes from the token
  response, and show partial grants.
- **Data model:** `accounts(username, password_hash, temp_password_expires_at)`, `setup_steps(step, status,
  completed_at, detail_json)`, `oauth_states(...)`.

## Dry run tonight (with our own accounts, on a real iPhone)

1. Open the link on a laptop: QR code shown; connections can be completed there.
2. Open the link on the iPhone: sign in, Save Password offered; Google with a wrong account, then the right one; a
   partial-scope grant handled.
3. Slack: both rows, a wrong-workspace pick handled, a cancel handled.
4. Add to Home Screen, sign in again with Face ID autofill. Also try the option B order (approvals inside the
   installed app) and pick the smoother one.
5. Notifications: allow, receive the test push with the phone locked; also deny once and check the recovery screen.
6. Backfill progress, then the practice card, then real cards.
7. Revoke the Slack token from Slack's side: the reconnect card appears in the deck.
8. Time the whole run. The target is under 4 minutes.

## Open questions

1. **Order:** Safari-first (the recommendation) or install-first (option B). Settle it with the iPhone test.
2. **Is Chris an admin of both Slack workspaces?** If not, MAIP may need approval from someone else; ask today.
3. **Credentials delivery:** link and password in two separate messages (the recommendation), and which channel.
4. **Delegates screen:** confirm-only (the recommendation) or editable during setup.
