# Eval harness

This replays Chris's history through the decision-app pipeline and measures it. The plan is in `../EVAL-PLAN.md`, and
the card format is in `../APP-SPEC.md`.

The pipeline uses **Claude Sonnet** and the judge also uses **Sonnet** (credits are limited). Both are called through the `claude` command line
(`claude -p`), so they use the Claude plan's credits. No API key is needed. Every call is cached in `cache/`, so
re-running unchanged prompts is free.

## Spending

Credits are limited. The harness runs only through `claude -p`, only on **Sonnet or Haiku** (`llm.ALLOWED_MODELS`), and every run is capped at `--max-calls`
new model calls (default 80); the run stops when the cap is reached. Cached calls are free. A rough guide is about
$0.03 list price per call. A full dev run (4 days) is about 120 new calls if the prompt changed; a Dec 7-only run is
about 30. Run stages separately (`--stages frame,report` first, then `judge`) and judge only after a prompt looks
right.

## Two harnesses

- **`streval.py`: the real app flow. Use this one.**
  - Messages stream in time order, batched for 60 seconds.
  - A **router** (Haiku, `pipeline/route.md`) matches each batch to this thread's cards from the last 7 days.
  - The **framer** (Sonnet, `pipeline/frame.md`) builds new cards and re-frames open ones.
  - Chris's real replies mark cards decided.
  - Each stretch "installs" the app a few days before the scored days.
  - It measures:
    - event recall;
    - card splits and merges;
    - **silent misses** (a judge audits every absorbed batch);
    - card quality;
    - pushes per day.
- `run.py`: the earlier segment replay (one card per thread-day segment). Kept for reference, and as the source of
  voice test cases.
- **`voiceval.py`: voice to plan.**
  - Haiku turns Chris's real replies into rough speech-to-text voice notes, a third of them with curveballs.
  - The voice step (Sonnet, `pipeline/voice.md`) turns each note into actions.
  - A judge compares the actions with what Chris actually sent.

```
python3 eval/streval.py --split dev --name s2            # replay + judge + report (~700 claude -p calls)
python3 eval/streval.py --split dev --name s2 --stages report
python3 eval/voiceval.py --from-run v1 --name voice2
```

`mustcatch_recall` in the stream report is diagnostic only. Most of its "misses" are Chris chatting live ("yup" →
"[link]"), which the app correctly absorbs. Read event recall and the silent-miss audit instead.

## Run

From the project root:

```
python3 eval/gold.py                                  # once: build the answer keys (won't overwrite your review edits)
python3 eval/run.py --split dev --name v1             # pipeline + judge + report on the 4 dev days
python3 eval/run.py --days 2026-12-07 --name v1 --stages frame,report     # quick: no judge
python3 eval/run.py --split test --name v1            # held-out days: only to report numbers, never to tune
python3 eval/review.py --run v1                       # http://127.0.0.1:8790 — review events / label the judge
python3 eval/calibrate.py                             # how often you agree with the judge
```

The output is in `runs/<name>/`:
- `report.md`: metrics, then every miss and failure with its messages;
- `metrics.json`;
- `records.jsonl`: one pipeline record per burst, with the card if there is one;
- `judgments.json`.

## Loop

1. Change `pipeline/frame.md` (the prompt) or `pipeline/frame.py`, and bump `PROMPT_VERSION`.
2. Run on the dev days under a new `--name`, then compare `metrics.json` with the previous run.
3. Read the failure sections of `report.md`. That's where the real information is.
4. Run the held-out test days only to report numbers.

## Pieces

| File | Role |
|---|---|
| `corpus.py` | Loads messages and splits them into **segments**: a thread-day split at each reply from Chris, so a segment is what the app shows just before he acts (the **no-peeking cutoff**). Also context and roster. |
| `pipeline/frame.md`, `frame.py` | **The system under test.** One Sonnet call per eligible burst → is there an ask → card (APP-SPEC format). Code attaches `message_ids`. |
| `gold.py` | Answer keys: `gold/mustcatch.jsonl` (every segment Chris replied to) and `gold/events.jsonl` (the events on the 8 eval days, pre-filled from Haiku, `reviewed: false`) |
| `score.py` | Code-only matching of cards to events by message id, rule checks (2 sentences, valid recipients, brevity, greeting, PII patterns), metrics |
| `judge.py`, `judges/card.md` | Sonnet judge: claim-by-claim fact-check, real ask, distinct and plausible options, hit against what Chris actually did, draft match, critical errors |
| `review.py` | Local web tool for your review: fix the events, add missed ones, agree or disagree with the judge |
| `calibrate.py` | Your agreement with the judge per verdict. Trust a judged metric only when it's at least 85% on at least 20 labels. |

## Known gaps in v0

- **No cross-thread or cross-day merging.** There's one card per burst, and the duplicate rate is reported.
- **The prefilter is for cost only:** a group thread where Chris hasn't posted in 30 days and isn't named is skipped.
  Its effect on recall is reported as `mustcatch_prefilter_dropped`.
- **Voice and deadlines aren't evaluated yet.** See EVAL-PLAN §4.7–4.8.
- **The answer keys are unreviewed Haiku labels** until you review them in `review.py`. The report shows how many are
  reviewed.

## Final result (t4, held-out test split, frame-v4 / route-v0)
Precision (real ask) 100% · event recall 82.8% · summaries supported 92.7% · options plausible 100% · either option
matches Chris 71% · silent misses 7.1% · 7/41 cards with a judge-flagged critical error · ~10 pushes/day. Rescored after
fixing a few answer-key events (dropped admin and cold emails with no evidence Chris acts on them; corrected one bad
trigger id). Details and examples are in the local run report, not in the repo.
Known issues, deliberately not tuned (no more runs): the prefilter drops small group threads where Chris hasn't posted in
30 days; reroute drafts can promise what the other person will do; summaries sometimes assume gender; the router absorbs
some time-sensitive follow-ups (such as an event invite).
