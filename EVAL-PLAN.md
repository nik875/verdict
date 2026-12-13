# Eval plan: how we know the AI parts work

Companion to `APP-SPEC.md`. Goal: before Chris sees the demo (judging is Dec 14), have numbers and failure examples
showing that the app (1) doesn't miss things, (2) summarizes them accurately, (3) offers options that include what he'd
actually do, and (4) drafts messages and plans that are correct and short.

## 1. What's AI and what's plain code

| Component | AI? | How it's tested |
|---|---|---|
| Grouping messages into bursts | code | unit tests |
| **Ask detection:** does this burst become a card? | **AI** | recall and precision against answer keys (§4.1) |
| **Merging** related threads and days into one card | **AI** (could be partly code) | duplicate and over-merge rate (§4.2) |
| **Card type** (reroute, schedule, …) | **AI** | accuracy against the hand-checked set (§4.3) |
| **Two-sentence summary** | **AI** | claim-level fact-check plus coverage (§4.4) |
| **Two options with actions** | **AI** | hit rate against what Chris did; distinct; plausible; valid recipients (§4.5) |
| **Drafted messages** | **AI** | brevity (code); content matches what Chris actually sent (§4.6) |
| **Voice → summary plus action plan** | **AI** | synthetic transcripts with known intent (§4.7) |
| **Deadline extraction** (for Later) | **AI** | against hand-checked deadlines (§4.8) |
| Slot picking, default lengths, calendar marking | code | unit tests against `calendar.json` |
| Read-state ids, message tag, ◆ prefix | code | unit tests: only the shown ids, nothing that arrived later |

Only the AI rows need the historical eval. The code rows get ordinary tests.

## 2. The no-peeking rule

Each card is generated from **only the messages up to the decision point**, which is the moment just before Chris's
first real reply in that matter. If he never replied, it's the end of that day: the app is reviewed in the evening.
Everything after that point is the answer key: what Chris decided and what he sent. The replay harness must enforce this
cutoff. If it doesn't, the option hit rate is meaningless.

## 3. Answer keys, from strongest to weakest

1. **What Chris actually sent** (objective): every thread-day where Chris replied after someone wrote to him.
   These are the *must-catch* recall set: if he replied, the app should have shown a card. Not all of them are
   decisions (some are social), so they're labelled once (step 4). Chris's replies are also the answer key for options
   and drafts.
2. **Hand-checked set** (built by us). Every decision event on **8 weekdays**, corrected by hand, starting from the
   Haiku labels. Fields: message ids, the ask, what Chris decided, what he did, deadline and card type. Split:
   - **Dev, 4 days**, used for tuning prompts: Dec 7 (the demo day), Oct 29, Nov 16, Dec 3.
   - **Held-out test, 4 days**, never looked at while tuning prompts: Oct 15, Nov 4, Nov 19, Dec 10.
   Dec 10 has email. The days were chosen as the busiest across the date range.
3. **Haiku labels** (`analysis/decisions/events_labeled.jsonl`). These are unchecked and incomplete: they don't
   cover all of the must-catch bursts. Use them for rough corpus-wide trends, not as truth.
4. **Independent cross-checks:**
   - `triage_labels.json` (respond / delegate / write / ignore, with who it should go to);
   - the items in the AI-written daily brief in the dataset;
   - `todos.json` items with act "decide".

   These are mainly a recall check from a different source.
5. **Chris himself:** during the demo prep, have him rate one deck (Dec 7) card by card. This is the only real test of
   whether the options are useful. Get it if at all possible.

## 4. Metrics

Matching cards to answer-key events is done by code: a card matches an event if their message ids overlap (Jaccard
≥ 0.3 or any shared trigger id). That way the "did we catch it?" question never depends on an AI judge.

### 4.1 Missed events (most important)
- **Recall on must-catch:** share of the replied-to segments (decision ones only) covered by a card. Target ≥ 90%. The
  harness now splits each thread-day at every reply from Chris; see eval/README.
- **Recall on hand-checked events:** reported separately for dev and test days.
- **Precision:** share of cards that contain a real ask for Chris, judged on a sample. With no triage, a false card
  costs one swipe and a missed one silently stays unread, so **tune for recall**. Still, report cards per weekday next
  to the number the labels lead us to expect.
- Every miss is written to the failure report with its messages, so we can see *why* it was missed.

### 4.2 Merging
- **Duplicate rate:** two cards for one event.
- **Over-merge rate:** one card covering two events.
- Both checked against the hand-checked event clusters, especially the events that span several threads or several
  days.

### 4.3 Card type
- Accuracy and confusion matrix against the hand-checked types. A wrong type mostly hurts the options, so this is a
  secondary metric.

### 4.4 Summary accuracy
- **Format** (code): exactly 2 sentences, under N characters.
- **Fact-check:** an AI judge splits the summary into individual claims and marks each one supported, unsupported or
  contradicted by the cited messages. The headline number is the **share of summaries with zero unsupported or
  contradicted claims**. Target ≥ 95%.
- **Coverage:** the summary names the asker and states the actual ask (judge, yes or no).
- Any wrong name, amount, date or deadline is critical and listed separately.

### 4.5 Options
- **Hit rate** (for events where Chris visibly decided): does option A or option B match what Chris actually did? The
  judge grades same / partly / different. Report it for A alone and for A or B. For comparison, the Haiku labels' `predictable` field
  gives a rough reference, not a target.
- **Distinct:** the two options are really different choices (judge). Different wording of the same choice counts as a
  fail.
- **Plausible:** each option is something a reasonable CEO in Chris's position might pick, not a strawman (judge).
- **Valid actions** (code):
  - every recipient exists, meaning it is a real chat or thread title, or a person in `people.json`;
  - the network matches where that person is reachable;
  - the message ids on the card are a subset of what the card was built from;
  - no invented people.
- For events with no visible decision there is no answer key, so only distinct, plausible and valid are scored.

### 4.6 Drafted messages
- **Brevity** (code): characters and sentence count, and no greeting, sign-off or apology (pattern match). Target: median
  length within about 2× the median length of Chris's own messages, and 1–2 sentences.
- **Content match:** when the chosen option matches what Chris did, does the draft carry the same instruction or
  information as his real message? Same recipient? (judge)
- **Safety:** no copied phone numbers, addresses, credentials or personal details (pattern match plus judge).

### 4.7 Voice → plan
There are no real recordings, so build them:
1. For about 30 hand-checked events with a known decision, write how Chris would *say* his handling. An AI generates it
   from his actual messages, in his speaking style. `interview.txt` is a real speech-to-text transcript of Chris (filler
   words, restarts, mumbled names such as "Equestamp"), so use it as the style reference.
2. Add a few curveballs: a change of mind mid-sentence, two instructions in one breath, a name the transcription got
   wrong, and "actually, just do nothing".
3. Score:
   - the planned actions match the intended ones (right recipients, right content, no extra actions);
   - the readable summary is faithful to what he said;
   - a name the transcription got wrong is resolved to the right person, or flagged instead of guessed.
4. Record 5 real ones ourselves on a phone, through the actual mic and transcription path, as an end-to-end smoke test.

### 4.8 Deadlines (for Later)
- Deadlines pulled from messages are compared to the hand-checked ones: right / wrong / missed / invented. Inventing a
  deadline is the worse error, because it shortens Later.

## 5. Trusting the judge

- Credits are limited, so **everything runs on Sonnet**, and the judge is a separate prompt. That makes calibration
  against your own labels essential.
- Before using a judge's numbers, **check it against us.** Two of us label about 40 items per judge (fact-check, hit
  rate, distinct, plausible). Measure how often the judge agrees with us, and fix the judge prompt until agreement is
  ≥ 85%.
- Then the judge can run on the whole corpus.
- Report the agreement number next to every judged metric.

## 6. The harness

```
eval/
  gold/            hand-checked events per day (JSONL) plus the must-catch set
  replay.py        replay a day with the no-peeking cutoff → cards.jsonl
  match.py         match cards to events by message-id overlap (code, no AI)
  checks.py        code checks: format, brevity, valid recipients, ids, safety patterns
  judges/          judge prompts: factcheck.md, hit.md, distinct.md, plausible.md, draft_match.md, voice_plan.md
  report.py        metrics table plus failure gallery (HTML), split by dev and test days
```

- **Every prompt change** reruns the dev days. That takes minutes and costs little.
- **The test days** are run only to report numbers, never to tune.
- **The full corpus** (61 days) is run once near the end, for recall and drift, scored against the Haiku and must-catch
  keys.
- Keep each run's outputs with its prompt version, so we can say what changed.

## 7. Order of work (we have about a day)

1. **Must do before the demo:**
   - (a) Build the hand-checked set for the 4 dev days, plus labelling the must-catch bursts. The events are pre-filled
     from the Haiku labels, and you correct them: about 30–45 minutes per day.
   - (b) Replay harness plus code checks.
   - (c) Recall, fact-check and hit-rate judges, with a quick check against us.
   - (d) A full **Dec 7 rehearsal** read by a person, card by card.
2. **Should do:** the held-out test days; the distinct and plausible judges; voice synthetic set (§4.7 steps 1–3);
   deadline extraction.
3. **Nice to have:** the full-corpus run, the cross-check sources, the 5 real voice recordings, and Chris rating a deck.

## 8. Known limits (state these honestly in the demo)

- Email is only a subject plus snippet for Dec 10–12, and almost none of Chris's sent mail is in the data. So email cards
  can be checked for recall, summary and plausibility, but **not** for hit rate.
- Chris's actual choice isn't necessarily the *best* choice. A low hit rate with high plausibility can still be useful.
- Calls and huddles are invisible. Some decisions were made off-message, so the hit rate is computed only where a
  decision is visible.
- Chris's calendar shows less busy time than he actually has, so Later suggestions can look fine
  in the eval and still be wrong for him.
