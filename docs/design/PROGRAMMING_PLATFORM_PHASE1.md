# Box2 Programmable Entertainment Platform: Phase I (offline)

Status, 2026-12-13: **offline candidates only.** Nothing here is installed on the Jetson, wired into the
broadcast renderer, or part of the pinned qualification candidates (show-start `c74ccbb`, P1 revision
`5feca6f`). Production is still `ab97b31`. Renderer integration and every production change stay gated on
P1 physical acceptance and the owner's separate approval (Issue #18).

Branch: `claude/platform-phase1`. Code: `tools/programming/`. Tests: `tools/programming/tests/` (in CI).

## 1. What was audited and reused

| Existing piece | Reused as | Changed? |
|---|---|---|
| Step-1 engine (`tools/program_engine/engine.py`): `Context`, `PresentationGate`, `Follower`, arming rules, `CommandRefused` | imported unchanged by the generic engine | no |
| Step-1 layout (`tools/program_engine/layout.py`): side-by-side boxes between the ticker matte and the caption band, `prepare_panel`, `compose` | the broadcast composition and the stage picture | no |
| Stage occupancy (`tools/stage_occupancy/policy.py`): `Authority`, `mic_eligible` | the authorization rule for spoken commands | no |
| `box2_presentation.MessageStore`, `safe_text`, `LIVE_CLAIM` (dev branch) | the ticker store and every on-air text rule | no |
| `box2_promo` contact pattern and social platforms | refusing emails and phone numbers; performer handles | no |
| `box2_authority.ShowSchedule` | show nights, overrides for outside gigs, window ends | no |
| `box2_captions` `captions.jsonl` (`start_epoch`, `end_epoch`, `text`; deployed and dev) | transcript references in the ledger export | no |
| Friday OBS kit (`tools/obs_friday`) | the Friday rundown, cue rules and weekly asset swap, as the reference | no (kept as the emergency alternative) |

## 2. Architecture

* **One program clock.** `engine.py` holds the program state (segment, item, a clock that plays or holds,
  arming, scores). Every surface calls `resolve(state, show, now, surface)` on the same state and the same
  time, so the broadcast panel and the performer display get the same *intended* item. That is not proof of
  simultaneous presentation: each surface adds its own delay, measured separately (section 9).
* **One writer.** `runtime.py` applies host commands, authorized spoken commands and the clock's tick under
  an exclusive lock, writes `state.json` atomically (mode 600) and appends the records to the night's
  ledger. Readers never write.
* **Authority is untouched.** The engine and the schedule choose only what the program panel shows. The
  kernel alone decides public/private, the room camera, the microphone, captions and recording. Unknown or
  stale context (more than 5 s old) counts as "not presentable".
* **The Jetson stays the only encoder and director.** No Mac, no OBS, no second video decoder (section 7).

```
packages (weekly) ─► package.load (verify) ─┐
program_schedule.json ─► schedule ──────────┤
                                             ▼
host CLI / console ─┐               runtime (lock, state.json, ledger)
stage captions ─► voice (gated) ────►        │
clock tick ─────────┘                        ▼
                         engine.resolve(state, now, surface)
                          │                                │
              broadcast panel (layout.compose,     performer display (same PanelRenderer
              gated on P1; not wired)              picture as JPEG; display_server)
```

## 3. Formats (one engine, different packages)

A weekly package is a folder with `PACKAGE.json` and its files (`package.py`). Loading is fail-closed.

| Format | Package segment | Behaviour |
|---|---|---|
| Yurrmom Newsroom | `format: newsroom`, stories `reported` or `satire`, optional intro and closing cards | A reported story shows the source's **own** headline (`headline_source: verbatim`), "Source: NAME, date", and needs an https link, a publication date and who verified it when. Satire carries no source and always the label "SATIRE - NOT A NEWS REPORT". Facts and commentary go only to the performer surface in prepared mode, never on air. Blind mode drops them. |
| Yurrmom Roasts | `format: visual`, images or videos, optional scoring (`off`, `hidden`, `shown`) | Numbered characters, configurable time per character (`advance.dwell_s`) or manual, hold/next/previous/skip/hide, scores. Generated assets carry "FICTIONAL - AI-GENERATED". Any fictional character works, not only mothers. |
| Picture This | `format: visual`, `concealed: true`, `mode: blind` | Ids and file names are numbers only; prompts, notes and punchlines are refused in any visual deck; a numbered card shows before each reveal; status, records and errors carry numbers only; `resolve` never returns a later item. |
| Improv Arena | `format: improv`, `topics` (default 10, at most 50), optional `tags` | Topics are drawn (seeded, recorded) from the curated library (`content/improv_topics.json`, 90 topics, 14 tags), leaving out recent ones. No advancement timer: a topic holds indefinitely. "Deeper" shows the topic's next narrower angle (never a joke). |
| Later segments (bubble car wash, fictional Yurrmom.com commercials) | `format: visual` with `video` or `text` items | Same engine and rules; videos play as timestamped stills (section 7). |

## 4. Scheduling

`schedule.py`: recurring blocks by weekday, intermissions, sponsor breaks, After Hours, ad hoc sets on one
date, and cancelled nights. Wall-clock times become real instants per night (a night starts at noon, so
00:30 belongs to the night before; DST-safe). Blocks that need the public stage appear only on nights the
kernel's `ShowSchedule` counts as show nights, so an override for an outside gig removes them.

The Friday defaults (`FRIDAY_DEFAULT`; configurable, not hard-coded): 20:50 Opening, 21:00 Newsroom,
21:15 Roasts, 21:45 Picture This, 22:15 After Hours.

Engine steps (`schedule_steps`): a segment block starts its segment; an intermission or sponsor break clears
the panel; After Hours (or any block after the segments) ends the program, so the night returns to normal
autonomous programming by itself. Every step fires only when the host has armed the show, inside a 2-minute
window, and only from the segment expected before it: a manual change is never undone by the schedule.
A segment that finishes early clears the panel and waits for the next slot.

## 5. Ticker

`ticker.py` extends `MessageStore` with kinds: `evergreen` (no expiry; the fallback), `announcement` and
`promo` (must expire, at most 90 days; two promos per 10-minute cycle), `sponsor` (inserted every N lines),
and `performer` (name, handles, next appearance; needs a consent reference; must expire). Lines can be
scoped to program segments. "NOW: ..." comes only from the engine's real state; the schedule gives only
upcoming lines ("TONIGHT: 9:15 PM YURRMOM ROASTS"). Rows written by the existing console or
`box2-stream message` (no kind) keep working: evergreen without an expiry, announcement with one.

**Production today (`ab97b31`)** reads `ticker.json` `messages` within 2 s. `ticker apply` compiles the
house-safe lines into that key only: it keeps every other key and the file mode, writes atomically, keeps a
mode-600 backup of each version it replaces, refuses a missing or damaged file, writes nothing when
unchanged, and refuses while a guarded install holds the owner files (preserve to install). `ticker restore`
puts back the previous messages. Runbook: `docs/runbooks/PROGRAMMABLE_TICKER.md`.

## 6. Ledger and material export

`ledger.py`: one append-only JSON-lines file per night (`~/box2-programming/ledger/<night>.jsonl`, folder
700, file 600), each record with the session id and the package. The export (`box2-material-export`
version 1) gives each panel interval (segment, item, number, start, end), the commands and highlight
markers inside it, and the captions whose midpoint falls inside it:

* `prompt`: what Box 2 displayed, with its origin (`reported` with its source, `satire`, `generated`,
  `curated`, `library`, `card`);
* `transcript_refs`: caption times only, by default;
* `performer_words`: the caption text, **only** with a consent reference (archival consent is separate from
  the livestream), marked as unedited automatic speech recognition, never merged with the prompt.

The export carries the notice that times do not establish authorship, a first performance or copyright.

## 7. Performer display and video

* **Same picture, one renderer.** `panels.PanelRenderer` draws every item kind (still, headline over its
  illustration, satire card, numbered card, topic in large type, video frame). The broadcast would place it
  with `layout.compose`; the stage display shows the same picture full screen.
* **Vendor-neutral endpoint.** `display_server.py` publishes one JPEG per change and a small page that any
  browser shows full screen (an iPad on HDMI or mirrored to the Apple TV, a TV browser, a kiosk). A direct
  image endpoint (AirPlay photo) or a native tvOS app can take the same JPEGs later; the program never
  depends on the display.
* **Rules.** Only the current picture exists, under a random name that changes every time (no previews, no
  file names, `no-store`); the page blanks when the program hides, when the context stops being presentable
  (checked every 50 ms, before the next tick), and after 3 s without a heartbeat; notes are off unless
  `--notes` (the screen may be in a camera's shot); it binds to 127.0.0.1 and needs the display key.
  Serving it on the venue network needs the owner's approval (`--allow-lan`).
* **Video without a second decoder.** `media.prepare` turns a clip into numbered JPEG frames (10 per second)
  before the show; on air the frame is chosen by the program clock. Phase I shows a video's picture only:
  its sound is not mixed (the stage microphone keeps absolute priority; program audio is Issue #19).

## 8. Spoken commands

`voice.py` acts on a caption utterance only when **all** hold: it came from the stage microphone; the
microphone was eligible (`mic_eligible`: public stage mode, room audio authorized, provenance verified, stage
occupied; occupancy narrows, speech never establishes it); the panel is presentable; it starts with "Box Two"
within its first two words and has at most 7 words ("Shout out a topic" is the one phrase without it); it
does not overlap Box 2's own sound plus 1.5 s or repeat words Box 2 announced in the last 30 s; it is at most
5 s old; the same command was not given in the last 2 s; at most 8 a minute. Voice can move within the
program, mark highlights and draw Improv Arena topics. It cannot arm, end, load or start a scheduled segment.
The utterance text is never stored. The optional synthetic topic announcement is text only in Phase I;
whoever plays it must register its window (`note_synthetic`).

## 9. Measurements (this machine: 4-core Xeon 2.3 GHz container, not the Jetson)

`python3 -m tools.programming.bench --browser` (synthetic package):

| What | p50 | p95 | Note |
|---|---|---|---|
| Panel render on a change, 608x342 (image / headline / satire / card / topic) | 6.3 / 12.6 / 5.6 / 6.5 / 4.8 ms | 6.6 / 13.5 / 5.8 / 6.8 / 5.1 ms | off the frame thread, once per change |
| Stage picture render, 1280x720 (text cards) | 23 to 31 ms | 24 to 33 ms | display server only |
| Per frame: today's full-frame resize | 0.46 ms | 0.52 ms | baseline |
| Per frame: side-by-side compose (background, camera box, panel) | 0.57 ms | 0.61 ms | +0.1 ms a frame |
| Renderer memory (16 cached panels) | 9.5 MB current, 13.6 MB peak | | process RSS 78 MB |
| Stage display: state write to browser paint, loopback, headless Chromium, 60 changes | 64 ms | 90 ms | max 100 ms; software path only |

Not measured (need the hardware): the Jetson's cost; AirPlay or HDMI and the TV's delay; the encoder
composition delay; Twitch delivery. The Issue #18 targets (stage display p95 1.0 s, encoder composition
p95 0.5 s; Twitch delay measured, not gated) still apply and are measured separately.

## 10. Safeguards

| Requirement | Mechanism | Test |
|---|---|---|
| Occupancy, microphone authority and privacy stay independent | the engine and schedule only read context; voice uses `mic_eligible` unchanged | `test_runtime.VoiceTests.test_authorization_is_required` |
| Scheduling never grants room audio or camera | steps act only on the panel; unknown context is not presentable | `test_engine.ScheduleTests.test_scheduled_start_needs_the_public_stage`, `test_runtime.RuntimeTests.test_unknown_or_stale_context_is_not_presentable` |
| Broadcasting never implies archival consent | words exported only with a consent reference | `test_runtime.LedgerTests.test_export_words_only_with_consent_and_kept_apart` |
| Manifests, integrity and publication rights | hashes, magic bytes, links, sizes, rights per asset and per package | `test_package.*` |
| No self-triggering | synthetic windows, echo check, freshness, repeat and rate limits | `test_runtime.VoiceTests.test_self_trigger_protection_and_rate` |
| Hide immediately on revocation | engine hides and disarms; the display re-checks context every loop | `test_engine.RevocationTests.*`, `test_display.DisplayServerTests.test_feed_publishes_changes_and_blanks_on_revocation` |
| Fail safe on missing media or display | unreadable file or missing frames: no panel; display loss: blank page | `test_display.PanelTests.test_unreadable_file_or_missing_frames_hide_the_panel` |
| No fabricated news | verbatim source headline, link, date, verifier; satire labelled, no source | `test_package.PackageTests.test_reported_story_rules`, `test_satire_never_carries_a_source` |
| Picture This concealed | numbers only, no previews, no names in status, records, errors or URLs | `test_engine.ConcealmentTests.*`, `test_package...test_concealed_text_never_echoed_in_errors` |
| Synthetic assets only | `testkit.py` neutral numbered cards; example.org stories | all tests |

## 11. Candidates

Verify the files with `cd tools/programming && sha256sum -c MANIFEST.sha256`.

| Candidate | Contents | Dependencies | Deployable now? |
|---|---|---|---|
| **T1: programmable ticker** | `ticker.py`, `text.py`, `schedule.py` (guide lines) | Python 3.10+, the repository's `tools/jetson/box2_presentation.py`, `box2_promo.py`, `box2_authority.py` (read only) | Owner-run, from a separate checkout; writes only `ticker.json` `messages` (hot reload, no restart). Needs the owner's go-ahead like any production configuration change. |
| **E1: program engine and runtime** | `engine.py`, `package.py`, `schedule.py`, `topics.py`, `runtime.py`, `ledger.py`, `voice.py`, `content/` | plus `tools/program_engine`, `tools/stage_occupancy` | Offline only. Runs beside production without touching it, but nothing shows on air until the renderer integration. |
| **D1: performer display** | `display_server.py`, `panels.py`, `media.py`, `stage/index.html` | OpenCV, NumPy (on the Jetson), Pillow optional, FFmpeg for video items | Offline prototype; loopback only. The venue network needs the owner's approval. |
| R1: renderer integration | not built | P1 acceptance | Gated. |

**Acceptance criteria before any production use**

1. T1: `ticker preview --legacy` shows the intended lines; `ticker apply --dry-run` then `apply` outside a
   guarded install (never between CP3 and CP5); the broadcast shows the lines within 2 s; `restore` returns
   the previous lines.
2. E1/R1 (after P1 acceptance): one rehearsal with a synthetic package: scheduled starts at their slots;
   revocation hides the panel in the same frame (per-frame gate) and on the stage display within 0.1 s plus
   its own delay; the P1 frame-clock criteria unchanged with the panel up for 30 minutes; the Issue #18
   timing targets met (stage display p95 1.0 s, encoder composition p95 0.5 s).
3. Voice: in a public rehearsal, ten "Box Two next" commands from the stage microphone act, and the same
   phrase from the room, from a played recording and in private mode does not.

**Rollback**

* T1: `python3 -m tools.programming.ticker restore` (puts back the messages from before the last apply), or
  copy a backup from `~/box2-programming/ticker-backups/`. No service change is involved.
* E1, D1: stop the process and delete the checkout; `~/box2-programming/` holds only their own state,
  ledger and display key. Nothing else on the Jetson is changed by them.

## 12. Not done in Phase I

* Renderer integration (R1), any production install, any LAN exposure of the display.
* The console: the existing "Ticker lines" page keeps working on the same file, but choosing a kind
  (promo, sponsor, performer) there is not built; the terminal does it.
* Playing a video's sound or the synthetic topic announcement (audio path, Issue #19).
* A direct AirPlay photo adapter and a tvOS client (the JPEG feed is ready for them).
* A converter from the Dec 11 `MANIFEST.json` format to `PACKAGE.json`.
* Jetson measurements and every physical acceptance test.
