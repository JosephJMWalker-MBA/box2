# Box2 Programmable Entertainment Platform: Phase II (offline)

Status: **offline candidates** on branch `claude/platform-phase1`. Nothing is installed on the Jetson, wired into
the broadcast renderer, or served on the venue network. Production stays on `ab97b31`. The pinned qualification
candidates (show-start `c74ccbb`, hotfix `5e74895`, P1 revision `5feca6f`) and the folders `tools/jetson`,
`tools/p1_candidate`, `docs/hotfix`, `tools/deploy`, `tools/program_engine`, `tools/stage_occupancy` and
`tools/obs_friday` are unchanged.

Phase I is in `docs/design/PROGRAMMING_PLATFORM_PHASE1.md`. Phase II adds seven independently testable and
removable parts.

## 1. Dec 11 package converter (`tools/programming/convert_dec11.py`)
- Turns the Dec 11 `MANIFEST.json` format into a verified `PACKAGE.json` package, reusing the existing parser.
- Stills are copied with their hashes checked before and after; the start instants of the timed decks are kept.
- The Newsroom stills become a hand-advanced visual segment labelled as satirical illustrations, with no
  headlines. With `--stories` they attach to reported or satire stories you supply, under the newsroom rules.
- `--pick roasts=1-6` keeps chosen items (for example only Roasts 1 to 6, given the limits recorded for 7 to 15).
- Picture This stays concealed: numbers only, in the files and in every message.
- Atomic: a new folder only, mode 700/600. The Dec 11 card images and segment videos are not copied.

## 2. Evergreen ticker proposal (`tools/programming/content/ticker_proposal.json`)
Eleven proposed lines, each with the facts that adopting it confirms, and five lines deferred until they are
true (the Friday lineup, booking, writer submissions, Improv Arena, clips). Adopting is the owner's approval of
each line; nothing is on air until `ticker apply`. The Black Friday jokes are removed with the existing
`box2-stream joke remove N` command, one at a time (`docs/runbooks/PROGRAMMABLE_TICKER.md`).

## 3. Weekly content workflow (`tools/programming/weekly.py`, `docs/runbooks/WEEKLY_PROGRAMMING.md`)
`new`, `story`, `images`, `video`, `sound`, `remove`, `timing`, `clear`, `check`, `preview`, then copy to the
Jetson. `check` loads the package with every check the show runs and compares each segment's length with its
schedule slot. `preview` draws concealed items as numbered cards without decoding them; it is for the curator.

## 4. Program audio (`tools/programming/audio.py`)
An offline model that produces one program stem: intros, transitions, closings, a video's own sound, synthetic
topic announcements and optional canned laughter. Silent unless the panel is presentable; ducked under the stage
microphone (50 ms attack, 3 s hold so timing pauses don't bring it back, 1.5 s recovery); laughter only in a gap
and cancelled by speech; announcements prepared before the show (FFmpeg's Flite voice) and reported to the
spoken-command gate so Box 2 cannot trigger itself; rights checked like every other asset; a missing sound is
skipped and recorded. Mixing the stem into the broadcast is part of the gated renderer integration (Issue #22).

## 5. Performer display endpoints (`display_server.py`, `display_client.py`, `clients/tvos/Box2Stage`)
Protocol, endpoint comparison and measurement: `docs/design/PERFORMER_DISPLAY_PROTOCOL.md`.
- Each screen is a named endpoint with its own key; revoking it blacks the screen within about a second.
- `/hello` (protocol 1), `/events`, `/p/<token>.jpg`, `/ack`, and `/health` for this machine only.
- The Python reference client (also a Linux HDMI kiosk) is tested in CI against the real server.
- The tvOS app source connects the Apple TV **directly** to the Jetson, with no Mac or phone at show time.
  It has not been compiled (no Xcode here); source checks keep it in step with the protocol.

## 6. Programming console (`tools/programming/console.py`)
A password-protected page for the ticker (lines, preview, proposal, apply, restore), weekly packages (check,
load, convert a Dec 11 package from `<root>/incoming`), the schedule (blocks and times, validated and backed up),
program control (arm, start, next, previous, hold, resume, skip, hide, show, end, laughter, highlights),
exports (night summaries and the private material export) and stage-screen health.
- **Concealment:** the console is the owner's, and the owner performs. Blind segments appear by number and count
  only; concealed segments never show pictures, text, file names or hashes; there is no picture preview.
- **Security:** the Director Console's design (scrypt password file in the same format, server-side sessions,
  CSRF token plus Origin or Referer check, login token, rate limits, Host allow-list, strict CSP with no script,
  loopback by default; the network needs `--allow-lan` and TLS).

## 7. Stage-occupancy integration candidate (`tools/occupancy_integration`)
See its `README.md`. Floor calibration per camera state, body detectors (HOG; an owner-supplied DNN model) and
a 5 Hz sampler, the occupancy microphone gate (authority AND provenance AND fresh occupancy; sound never opens
it), stage events for timers, lighting and cues (a recording offer that cannot record), and replay.
- The Dec 11 model shows the caption gaps would go away **only if** the body detector keeps seeing the performer
  when the face tracker does not. That is decided by the physical stage walk, not by this model.

## 8. Measurements (this development machine, x86; Jetson NOT RUN)
| What | Result |
|---|---|
| Program audio render, per 20 ms block | under 5 ms (test bound) |
| Stage display, change to browser paint (Phase I, loopback) | median 64 ms, p95 under 90 ms |
| HOG person detector, 640×360 | median 14 ms, worst 23 ms |
| Render-loop cost of taking a detector frame (1080p resize) | median 0.6 ms, 5 times a second |

## 9. Candidates

| Candidate | Files | Dependencies | Deployable now? |
|---|---|---|---|
| **C1: Dec 11 converter** | `convert_dec11.py` | Phase I package code, `tools/program_engine/plan.py` | Offline tool; writes only a new folder. |
| **T2: evergreen proposal** | `content/ticker_proposal.json`, `ticker.py` (`proposal`, `adopt`) | as T1 | Owner adopts lines; on air only after `ticker apply` (T1's rules). |
| **W1: weekly workflow** | `weekly.py`, runbook | Phase I package code; FFmpeg for sounds | Offline tool, on the curator's computer. |
| **A1: program audio** | `audio.py` | NumPy; FFmpeg (loudnorm, flite) for preparation | Model only; plays nowhere until the renderer integration. |
| **D2: display endpoints** | `display_server.py`, `display_client.py`, `clients/tvos/Box2Stage` | OpenCV, NumPy; Xcode once for the tvOS app | Loopback prototype. The venue network needs the owner's approval. |
| **K1: programming console** | `console.py` | Python standard library plus the Phase I modules | Loopback on the Jetson; writes only `~/box2-programming` and, on Apply, `ticker.json` `messages`. |
| **O1: occupancy integration** | `tools/occupancy_integration/*` | OpenCV; the reference policy | Offline; not wired into `box2_stream.py`. Gated on P1 acceptance. |
| R1: renderer integration (panel, program audio, occupancy gate) | not built | P1 acceptance | Gated (Issue #22). |

Verify the programming files with `cd tools/programming && sha256sum -c MANIFEST.sha256`.

## 10. Acceptance criteria before production use
1. **K1 console:** owner sign-in on the Jetson over loopback (or an SSH tunnel); every page loads; a wrong
   password locks out after 5 tries; the ticker Apply and Restore behave as T1 (lines on air within 2 s,
   restored exactly); a blind and a concealed segment show numbers only.
2. **D2 tvOS screen:** compiled and installed once; with the synthetic deck, the physical measurement in the
   protocol document (stage screen p95 ≤ 1.0 s, worst ≤ 2.0 s from the command); revocation and a stopped
   server each black the screen within 3 s; withdrawing authority blacks it within 0.1 s plus its own delay,
   10 of 10 times.
3. **A1 program audio (after R1):** in a public rehearsal, speech ducks program sound within 50 ms and it stays
   down through a 2-second pause; laughter never plays over speech; ten spoken commands work while an
   announcement plays, and the announcement itself never triggers one; nothing plays in private mode.
4. **O1 occupancy (after P1 acceptance):** the scripted stage walk (`docs/design/STAGE_OCCUPANCY.md` §6) with
   strict criteria: no in-set mute while on the floor, no off-stage audio on air; the detector's cost on the
   Jetson with P1's frame-clock criteria unchanged.
5. **C1, W1:** a converted or new package passes `weekly check`, loads, and runs through a rehearsal with the
   right items at the right times.

## 11. Rollback
- **K1:** stop the console process. `~/box2-programming/console_auth.json` is its only own file; ticker changes
  are undone with Restore (or `ticker restore`).
- **D2:** stop `display_server.py`; delete `display_endpoints.json` to retire every key; remove the app from
  the Apple TV.
- **T2:** `ticker remove ID` for an adopted line, then `apply`; or `ticker restore`.
- **C1, W1, A1, O1:** delete the output folders; they change nothing else.

## 12. Not done in Phase II
- The renderer integration (R1), any production install, any network exposure.
- Compiling the tvOS app; the Apple TV's real delay.
- A DNN person model (licence and Jetson GPU path to be chosen); the detector's Jetson cost.
- Console pages for performer ticker lines (they need a consent reference; the terminal does them) and for
  editing a package's timing (the weekly tool does it before copying).
