# Audience participation (offline prototype)

Branch `claude/studio-phase3`. Not installed, not connected to any chat, website or Facebook page. Code:
`tools/audience/participation.py` (rules), `tools/audience/__main__.py` (offline simulator),
`tools/control_center/audience_pages.py` (the owner's switch and the host's moderation, page `/audience`).

## 1. The rule everything follows

**Audience input is input, never authority.** Nothing an audience member sends can change the mode (public,
private, standby), the recording or its consent, the microphone, the camera, the program or the set's time.
Every accepted message ends up as exactly one of:

| What arrives | What it becomes | Who acts on it |
|---|---|---|
| A reaction (`😂`, `🔥`, `👏`, `😮`, `👑` or `!lol`, `!fire`, `!clap`, `!wow`, `!crown`) | a count, and a line `{"t","kind"}` in the night's reaction log | nobody; counts are shown only while there are some |
| `!topic …` | an item in the host's topic queue | the host approves or rejects it; approved topics go to Improv Arena marked "audience" |
| `!1` … `!4` or `!vote N` | a vote in the open poll | the host reads the result as advice and acts on it, or not |
| `!more` | interest in a time extension | after 5 different viewers in 60 s, one request is queued for the host on the stage hub |
| `!heckle …` | an item in the heckle queue, only during a King of the Heckle round | the host approves it, then chooses when to show it |
| A control word (`!private`, `!record`, `!mic`, `!stop`, `!next` …) | refused and counted | nobody |
| Anything else | ignored | nobody |

It listens only while the owner has switched participation on **and** the broadcast is public. In standby or the
private room, input is dropped without being stored. When the context is unknown or fails, it is treated as not
public.

## 2. Each feature

- **Reactions:** one per viewer per 3 s. A message of only one kind's emoji counts once (`😂😂😂` is one laugh).
  Counts are real inputs only, never padded or seeded; the overlay shows nothing while there are none.
- **Topic suggestions:** up to 60 characters, no links, `@names`, e-mail addresses or phone numbers (the same text
  rules as the ticker). One per viewer per minute, a queue of 50, duplicates refused. Nothing reaches the stage
  screen or the broadcast until the host approves it.
- **Audience votes:** 2 to 4 options, 20 to 300 s. One vote per viewer; a later vote replaces the earlier one.
  Closing the poll gives the leaders and the total, marked "advice for the host; nothing changes until the host
  acts". A tie is the host's call.
- **Time extensions:** only while a set is running. The stage hub caps any request at 5 minutes and queues it;
  the set's end time changes only when the host extends it (the hub's existing rule, tested again here with the
  real hub).
- **King of the Heckle:** a round needs the performer's own opt-in, given as a consent reference. Every heckle is
  approved before it can be shown, and the host chooses which to show. Crowns (`👑`) in the 20 s after a heckle is
  shown count for that comeback; the round's result and tonight's table use real counts only.
- **Synthetic laughter:** only the host or the performer can ask for it, never the audience. It plays only when
  the broadcast can show the label **LAUGH TRACK**, which stays on for the sound plus 1 s. At most one every 15 s,
  up to 6 s long, and only while public. Box 2's own laughter is never written to the reaction log, so the
  material review never counts it as audience response.

## 3. Privacy

- Viewer names are never written. Rate limits use a keyed hash whose key is made at start-up and kept in memory.
- One vote per viewer: an open poll keeps hashes under its own random key; closing the poll deletes the key and
  the hashes, so votes cannot be linked to anyone afterwards.
- Files: `<root>/audience/state.json` (switch, queues, poll, rounds) and `<root>/audience/<night>.jsonl`
  (reaction times and kinds), all mode 600 in a mode 700 folder. A lock file lets the chat adapter and the
  Control Center write without losing each other's changes.
- The Control Center's audit records who changed what, never the texts.

## 4. What waits for integration (all NOT RUN)

| Piece | Status | Gate |
|---|---|---|
| A chat adapter (Twitch chat or the website) | not built | owner decision; Reddit stays link-only; no Facebook automation |
| Showing counts, polls and the LAUGH TRACK label on the broadcast | not built | renderer integration, after P1 acceptance |
| Showing an approved heckle or topic on the stage screen | not built | program engine and stage screen integration |
| Laugh-track sound | not built | program audio integration; the Control Center page refuses it today |
| The real "public" and "set running" context | not connected | renderer integration; the page always uses "not public" |

Until then the Control Center page is marked **Awaiting integration** and the simulator is the only input.

## 5. Acceptance before any live use (owner-run; all NOT RUN)

1. With participation off, a public broadcast with chat input stores nothing.
2. In standby and the private room, chat input stores nothing.
3. `!private`, `!record`, `!mic` and `!stop` change nothing and are counted as refused.
4. A topic appears on the stage screen only after the host approves it.
5. A poll result changes nothing until the host acts.
6. Five viewers sending `!more` queue one request; the set's end time is unchanged until the host extends it.
7. A King of the Heckle round cannot open without the performer's consent reference.
8. A laugh track never plays without the LAUGH TRACK label visible on the broadcast, and never in private.
9. `state.json` and the reaction logs contain no viewer names.

## 6. Rollback

Switch participation off on the page (or delete `<root>/audience/state.json`). To remove the feature, revert the
Control Center to the commit before it; `<root>/audience` can be kept or deleted. Nothing else uses these files
except the material review, which simply finds no reactions.

## 7. Validation

| Claim | Method | Result |
|---|---|---|
| Rules, privacy, moderation, polls, extensions, heckle rounds, laugh-track disclosure | `python3 -m unittest discover -s tools/audience/tests -t .` (16 tests, synthetic chat) | PASS |
| Requests reach the real stage hub only as host requests | the same suite, real `StageHub` with fake devices | PASS |
| Page: off by default, moderation, votes, rounds, no texts in the audit | `tools/control_center/tests/test_audience_pages.py` (4 tests) | PASS |
| Any chat platform, the broadcast overlay, the stage screen, laugh-track sound | — | NOT RUN (not built) |
