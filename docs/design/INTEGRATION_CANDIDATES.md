# Integration candidates (Phase III, S3)

Status: **offline candidates only**. Nothing here is installed on the Jetson, and nothing here changes the
production checkout. Deployment stays gated by P1 physical acceptance and the owner's separate approval.

Each candidate is a folder in `tools/integration/` that turns one pinned broadcast revision into a new, reviewable
commit: new files, vendored copies of offline modules pinned by SHA-256, and small patches to `box2_stream.py`
and `install_service.sh`. `tools/integration/build.py` builds it in a throw-away repository, with a fixed author
and date so that the commit id is reproducible, and runs its tests or the base's whole suite.

| Base | Commit | Where it comes from |
|---|---|---|
| `prod` | `c74ccbb` (show-start fix on `ab97b31`), running in production since Dec 13 | `docs/hotfix/issue14/issue14-hotfix.bundle` |
| `p1r` | `5feca6f` (P1 revision candidate), pending physical qualification | `docs/hotfix/p1r/p1r-revision.bundle` |

Neither base is modified. The bundles are only read.

## Candidates

| Id | What it adds | Switch in `config.json` (default) | Changes to `box2_stream.py` |
|---|---|---|---|
| R1 | The program panel beside the stage picture (Newsroom, Roasts, Picture This, Improv Arena), from the program engine's published picture | `program_panel.enabled` (false) | 4 hooks, +17 lines |
| R2 | Stage occupancy decides the stage microphone; the stage director's hold (overtime cut) | `stage_gate.occupancy`, `stage_gate.hold` (both false) | 8 hunks, +27/-5 lines |
| R3 | Program audio (introductions, video audio, transitions, announcements, disclosed laughter) | — | **Not built**: design below |
| R4 | The performer display (Apple TV stage screen) | — | None: the stage-screen server is separate (design below) |

R1 and R2 apply alone or together, in either order, on both bases. All six builds are pinned in
`tools/integration/EXPECTED.json` (`r1`, `r2`, `r1,r2` on `prod` and `p1r`).

### R1: program panel

* **Files:** `box2_program_bridge.py`, its tests, one line in `install_service.sh`.
* **Off:** the bridge writes nothing and returns the rendered frame untouched.
* **On:** the renderer tells the engine what is on air (`context.json`: mode and view only), and the engine's
  publisher (`python3 -m tools.programming.publish --root ~/box2-programming`) writes the panel picture. The
  bridge composes it beside the stage picture **only** in a public mode on the stage view, from a picture whose
  heartbeat is under 2 s old and whose size matches. Captions and the ticker are drawn on top, as before. Any
  error hides the panel and is logged to `program_panel.jsonl` (mode 600). The panel never changes the mode,
  the view, the camera or any authority.
* **Picture This:** the publisher's metadata carries only numbers and hashes, never item text or file names.

### R2: stage gate

* **Files:** `box2_stage_gate.py`, its tests, vendored `box2_occupancy_policy.py` (unchanged copy of
  `tools/stage_occupancy/policy.py`) and `box2_occupancy_detector.py` (`tools/occupancy_integration/detector.py`
  with its one import adjusted), three lines in `install_service.sh`.
* **Occupancy on:** the mixer's "performer on stage" input becomes physical occupancy of the calibrated stage
  floor (body detection in a worker thread, 5 times a second), not face framing. Turning away, reading, sitting
  or kneeling on the floor keeps the microphone eligible; leaving the floor closes it. Unknown occupancy (no
  calibration for the camera's current state, a moving camera, stale or failed detection, a missing helper)
  closes it. Speech is not an input. The mixer's own checks still come first: microphone provenance, the
  authority kernel, the privacy view. With occupancy on, the mixer's off-stage gate is forced on at 0, whatever
  `gate_mic_offstage` and `offstage_mic_scale` say.
* **Hold on:** while the director's `stage_hold.json` is fresh, the renderer draws the synthetic house canvas
  (the private-mode branch: no room pixels, including during a camera move), the stage microphone closes with an
  80 ms time constant and captions stop. The renderer acknowledges what it actually did in
  `stage_hold_ack.json`: room frame drawn since the hold or not, house frame drawn or not, the gate's level.
  The director (`tools/stage_events/router.py`, `FileRouter`) calls isolation verified only for a fresh
  acknowledgement of the same set with no room frame, a house frame and a gate of exactly 0; until then it
  suppresses the alarm and the preset move.
* **The hold restricts and never grants.** If the director stops refreshing it (5 s), the broadcast returns to
  what the authority kernel allows, and the director, no longer verified, does nothing in the room.

### R3: program audio (design, not built)

Why not built yet: the performer has to hear introductions and topic announcements, which means room playback,
and the Jetson's audio output to the room is unverified (see `docs/design/STAGE_EVENTS.md`, hardware table).
A broadcast-only version would leave the performer unable to hear the cue they are meant to answer.

Proposed shape, for review:

1. A bridge (`box2_program_audio.py`) reads cue files written by the program engine's audio model
   (`tools/programming/audio.py`): a file inside the programming folder's `audio/` directory, its SHA-256 and
   rights record checked, decoded by FFmpeg to the mixer's 48 kHz stereo chunks in a worker thread.
2. One hook in the mixer's source selection: a queued program chunk takes the music slot ahead of music and
   ads, and is ducked under the stage microphone by the existing envelope. Program audio never raises the music
   or opens the microphone gate.
3. Plays only in a public mode on the stage view (the same context as R1). Private, standby, a hold or an
   authority revocation drop the queue at once.
4. Self-trigger prevention: while program audio plays (and for 1.5 s after), the voice gate
   (`tools/programming/voice.py`) ignores spoken commands. Synthetic voices and laughter are labelled in the
   program-event ledger and disclosed on screen.
5. Room playback: only after the owner names the output device and a physical test shows the stage microphone
   does not trigger commands from it.

### R4: performer display (no renderer change)

The stage screen is served by `tools/programming/display_server.py` (Phase II) from the same program state as the
broadcast panel, and the tvOS app shows it (`clients/tvos`). No change to `box2_stream.py` is needed. Its
deployment changes the venue network (the server must listen on the venue LAN for the Apple TV), which needs the
owner's separate approval. Pairing, the build procedure and the physical acceptance tests are in
`docs/runbooks/APPLE_TV_STAGE_SCREEN.md` (S6).

## How to build and test (offline)

```
python3 -m tools.integration.build r1 --base prod --tests candidate
python3 -m tools.integration.build r1,r2 --base p1r --tests full --out /tmp/r1r2-p1r
```

`--out` writes the candidate as a patch, a git bundle and `expected-after.sha256` (every changed file), the
same form as the pinned hotfixes.

## Evidence (offline)

| Claim | Method | Result |
|---|---|---|
| R1, R2 and R1+R2 (both orders) apply on `prod` and `p1r` | `build.py`, 8 builds | PASS |
| Reproducible commit ids | `tools/integration/tests` (`EXPECTED.json`) | PASS |
| R1 panel rules and the real renderer's dry run (panel on the stage view only) | 12 candidate tests on both bases | PASS |
| R2 gate rules, hold, acknowledgement, hook placement | 25 candidate tests on both bases | PASS |
| R2 in the real mixer loop: a hold closes the microphone in under 1 s, release restores it; occupancy forces off-stage muting | the base's own `BroadcastAudioMixer` on a synthetic 440 Hz tone | PASS |
| R2 in the real renderer: the hold draws the house canvas and acknowledges no room frame | `box2_stream.py dry-run` on a synthetic source | PASS |
| The stage director alarms only after a verified acknowledgement | `HoldRoundTripTests` (real director, file router, R2 gate) | PASS |
| Each base's whole suite with R1+R2 | CI job `integration-candidates` | see the commit's CI run |
| On the Jetson: render cost, occupancy on the real stage, hold on air, panel sync | — | NOT RUN (gated) |

## Before any deployment (gates)

1. **P1 physical acceptance** of the base the candidate goes on (#10, #18).
2. **R2 occupancy:** a stage-floor calibration measured on the real stage for each camera state used during sets.
   Today the tracker's optical zoom changes the camera state, and every uncalibrated state is unknown, so the
   microphone would close whenever the camera zooms. This needs a camera-position decision (a fixed set view,
   or calibrations for each zoom step) before occupancy can be switched on.
3. **R2 hold:** the stage director's room devices stay fakes until the owner authorizes the light, alarm and
   preset moves separately.
4. **An installer target.** The guarded installer (`tools/deploy/p1_install.py`) knows only the pinned hotfix
   targets. Installing a candidate needs a new target with its manifests, which changes a pinned folder: the
   owner's decision at deployment time.

## Rollback

* **Level 1, behaviour:** set the switches back to false (`program_panel.enabled`, `stage_gate.occupancy`,
  `stage_gate.hold`) and restart the service inside the allowed window. The switches are read at start-up.
* **Level 2, code:** the guarded rollback to the base revision (`p1_install.py rollback --target ...`). Never
  `ROLLBACK.sh`.
* The candidates add files and never rewrite configuration, calibration, presets or recordings.

## Limits

* The acknowledgement is produced by the same patched code it reports on. Physical acceptance must also check
  the broadcast itself (a phone off the venue network) during a rehearsal hold.
* R2's body detector is OpenCV's HOG person detector: on x86, about 14 ms median per detection. Its cost on the
  Jetson, and its accuracy on the real stage, are unmeasured.
* The switches are read at start-up; a change needs a restart.
