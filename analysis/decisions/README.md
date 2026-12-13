# Decision events: Oct 12 – Dec 12, 2026

This is every decision event in Chris's message stream, labelled so that further analysis can run on the labels alone,
with no more LLM passes. The coding was done by 9 parallel Haiku agents, one per date chunk, using `prompt.md`. One event
was added by hand (`manual_events.jsonl`).

## Files

| File | What it is |
|---|---|
| `events_labeled.jsonl` | **The dataset.** One decision event per line, with the raw labels plus derived fields. Use this. |
| `days.csv` | Per-day counts for every day: messages in, Chris's messages out, events, decided, strict and loose. Days with no events are included. |
| `picks.json` | The demo picks with trigger message ids and Chris's carry-out message ids, plus the rejected days. |
| `out_*.jsonl` | Raw Haiku output per chunk. Its message ids are not normalized. |
| `manual_events.jsonl` | Events added by hand (`m-*`). |
| `chunk_*.txt`, `prompt.md`, `make_chunks.py`, `lookup.py` | The coding inputs, kept so the run can be reproduced. |
| `build_labels.py` | Rebuilds `events_labeled.jsonl` and `days.csv` from `out_*` plus `manual_events`. |
| `aggregate.py`, `chris_view.py` | Earlier summary scripts. `build_labels.py` replaces them. |

A few community group chats unrelated to Chris's work were left out (the list is in the gitignored
`private/analysis_exclude_threads.txt`). Email exists only for Dec 10–12.

## Fields in `events_labeled.jsonl`

**Raw labels from the coder:**
- `event_id`: `cNN-MM`, or `m-NN` for hand-coded events.
- `date`: date of the trigger.
- `title`
- `category`
- `trigger_ids`
- `question`
- `decision`
- `decision_source`: `message`, `inferred`, `call_or_meeting` or `none`.
- `context_in_messages`: `full`, `partial` or `none`.
- `context_gap`: what was missing, if context wasn't full.
- `predictable`: `yes`, `partly` or `no`.
- `actions`: a list of steps, each with:
  - `action`
  - `by`
  - `channel`: `message`, `call_or_meeting`, `computer`, `in_person` or `unknown`.
  - `evidence_ids`
  - `needs_chris_personally`
  - `delegable_to`
  - derived per action: `by_chris` and `delegation` (`chris_only`, `ea_via_message`, `computer_use_agent`, `ea_or_cua`,
    `other_staff_via_message`, or `n/a_message`).
- `all_execution_in_messages`: this flag covers every action, including ones done by other people.
- `notes`

**Derived fields:**
- `weekday`
- `decided`: the decision is visible, as a message, an inference from later messages, or a call.
- `chris_side`: one of
  - `chris_actions_all_messages`: Chris did several steps and all are messages.
  - `decision_msg_only`: Chris's only act was stating the decision in a message, and others carried it out.
  - `chris_action_off_message`: at least one of Chris's own steps was a call, computer action, in-person or not
    visible.
  - `no_chris_action_visible`
  - `decided_on_call`
  - `no_decision_visible`
- `strict_messages_only`: decided, Chris's side is all messages, and `context_in_messages == full`. **This is the
  criterion for the demo.**
- `loose_messages_only`: the same, but `partial` context is also allowed.
- `chris_offmsg_channels`, `chris_offmsg_delegation` and `offmsg_needs_chris`: what blocks events that aren't
  messages-only.
- `trigger_threads`, `trigger_senders`, `trigger_sources` and `chris_initiated`: looked up from the message ids. Join
  them to `data/A_attention/messages.jsonl` by id.
- `all_evidence_ids`: every message id cited by the event.
- `possible_duplicates`: events from another chunk that share a trigger id, or that have the same thread and category
  within 3 days.
- `coder`: `haiku` or `manual`.
- `demo_pick`: `main`, `backup` or empty.

## Results

The headline numbers come from the private dataset, so they are kept out of the repo (locally in
`private/decisions-findings.md`). They can be recomputed from `events_labeled.jsonl` and `days.csv`.

## Caveats

- **Recall is imperfect.** The coders missed some events (missed ones were added by hand as `m-NN`), and some busy
  thread-days have no event. Read the counts as lower bounds.
- **Precision:** a few events are counted twice at chunk boundaries; they are flagged in `possible_duplicates`.
- **Context labels lean toward `partial`,** partly because message bodies were cut to 400 characters for coding.
- **The coders disagree about whether attending a call or meeting is an "execution" step.** In the investor events,
  holding the call is counted as a step that needs Chris, which makes those events fail the strict criterion.
- **The labels come from Haiku and haven't been checked by a person,** apart from the demo picks.
