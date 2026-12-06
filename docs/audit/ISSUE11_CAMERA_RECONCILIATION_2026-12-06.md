# Issue #11: reconciliation with the owner's camera comments (2026-12-05)

The owner conditionally accepted the offline checkpoint `49d3987`. Before physical commissioning, the
implementation was reconciled with the three Issue #11 comments that followed it:

- [7447600522](https://github.com/JosephJMWalker-MBA/box2/issues/11#issuecomment-7447600522), physical
  calibration;
- [7447663329](https://github.com/JosephJMWalker-MBA/box2/issues/11#issuecomment-7447663329), the suspected
  P0, manual Reolink control and preset-triggered workflows;
- [7447675838](https://github.com/JosephJMWalker-MBA/box2/issues/11#issuecomment-7447675838), the
  correction.

Nothing was deployed, restarted, moved or switched. No preset, monitor point, patrol or camera setting was
read or written from here. The camera facts in this document come from the code and from Reolink's
documented HTTP API. Every hardware fact is confirmed only by the owner's read-only probe (runbook A3).

## The suspected P0 (withdrawn)

- **The report.** The owner heard their own cough while standby should have muted the room audio.
- **The correction (7447675838).** The cough came from the open Reolink monitoring app, not from Twitch.
  There is no confirmed broadcast audio leak.
- **What this work does about it.**
  - No incident-specific remediation is done.
  - What stays in force:
    - the normal privacy regression checks (M2/M5 suites in CI);
    - independent monitoring of the public output;
    - the rule that manual camera movement never grants microphone or capture authority.
  - The correction is not proof of complete audio isolation. The deployment checks that listen to the
    Twitch output stay in force: `DEPLOYMENT_M5.md` Part D, and runbook S6.
- **Procedural lesson, now in the runbook and `OWNER_COMMANDS.md`.** To check what viewers hear, listen to
  Twitch, not the Reolink app. The app plays the camera's own microphone.

## How the Director and the camera interact today

This section is read from the code. The deployed version (M1–M2–M5) and this branch behave the same
unless a point says otherwise.

| When | What the Director sends to the camera | Code |
|---|---|---|
| Service start | `PtzCtrl ToPos` to the standby (17) or stage (16) preset; for the stage, also the stage optics below | `box2_stream.py` start-up (`_init_cam_hw`) |
| Mode change between the sign and the stage | `ToPos` 16, or `ToPos` 17 twice (a settle re-send after 3.2 s) | `_move_ptz` |
| Entering the stage | `SetAiCfg aiTrack=0` (camera auto-tracking off), `SetIsp` (anti-flicker, backlight, DRC) | `nvr_configure_stage_optics` |
| During a public set | optical zoom (`StartZoomFocus ZoomPos`) for framing; no pan or tilt | the shot director |
| Standby, only if the owner enables it | focus position (`StartZoomFocus FocusPos`), bounded, outside show hours | `FocusCorrector` (off by default) |
| Never | saving, renaming or deleting a preset; setting the monitor point or patrol; any pan or tilt other than recalling a preset | `test_no_module_saves_renames_or_deletes_presets_guard_or_patrol` |

**What this means for fine-tuning in the Reolink app.**

- **The Director does not move the camera again until something changes.** It moves the camera only at
  start-up and when the room switches between the sign and the stage. It never re-asserts a position on a
  timer, so an adjustment made in the app stays until the next such change or restart.
- **Then the Director recalls the configured preset.** It never re-saves it, so a new composition must be
  saved under a new preset number.
- **Standby and private aim the same way.** Going from standby to private, or back, does not move the
  camera.
- **During a set** the Director changes only the zoom. A pan made in the app stays, but the framing logic
  keeps setting its zoom.

**Privacy while the camera is moved by hand in standby.**

- **The deployed version has no protection.** With no wall-sign calibration it shows a fixed crop of the
  camera picture, and the crop follows the camera wherever the app moves it.
- **Until this branch is installed and the sign calibrated, adjust like this:**
  1. Run `box2-stream private`: the room camera leaves the broadcast.
  2. Adjust in the app, and save under a new preset number (never over 17).
  3. Recall preset 17 in the app.
  4. Run `box2-stream privacy`.
- **This branch (R1) shows the synthetic card instead:**
  - when the picture moves off a calibrated sign, checked on every frame;
  - without a calibration, when the picture leaves where the Director placed the camera;
  - when a calibration was saved on a different preset.

**Conflicts with the camera's own automation.** These are discovered read-only by A3 and decided in review.

- **The monitor point's automatic return (C11).** If it is on, the camera returns to the monitor point
  after its timeout whenever no PTZ command arrives. Mid-set, that can turn it away from the stage. In
  standby the card covers it, now that a return counts as a move.
- **Patrol (C12).** A running patrol moves the camera continuously.
- **Auto-tracking (C14).** The Director switches tracking off only when the stage goes on air.
- **The owner decides in stage B** whether to change these in the Reolink app. Changing them is a camera
  setting, so it needs authorization. No code changes them.

## Can a preset recalled in the Reolink app be an instruction?

**Assessment: not authoritatively.** Reolink's HTTP API has no event for a preset recall, and nothing in
it says who moved the camera. Probe row C15 records this, and A3 confirms it on this camera.

- **Position may be readable.** If the camera supports `GetPtzCurPos` (row C13), the Director could notice
  that the camera is near a preset's position.
- **Position is not provenance.** It cannot tell any of these apart:
  - the owner's recall in the app;
  - its own recall;
  - the monitor point's automatic return;
  - a patrol;
  - a reconnect;
  - a manual move that ends near a preset.
- **Positions are not stored.** Reolink does not report a preset's stored position, so "near a preset" has
  to be learned from observation.

**Recommended interface, matching comment 7447663329.**

1. **Primary: authenticated Director Console shortcuts.** These are attributable, and they go through the
   V2 gateway with its grants, confirmations, expiry and audit.
   - Rehearsal, standby and the schedule exist today (`rehearse --private`, `privacy`, `auto` and the
     console buttons).
   - Ad break and piano are new programming modes and need the owner's definition (below).
2. **Optional: a preset arrival as a non-authoritative suggestion.**
   - If C13 shows a readable position, a stable arrival at a preset registered for an intent may at most
     show "Camera at preset 21 (piano). Switch to the piano scene?" in the console.
   - The owner then confirms through the console as usual.
   - It is never a mode change, a microphone, a recording or a public broadcast by itself.
   - It is ignored while the Director's own move is settling, which prevents feedback loops.
   - It is debounced, de-duplicated and expires.
   - It fails closed when the NVR is disconnected or the position unknown.
3. **Never:** an implicit public broadcast, recording, microphone or privacy downgrade from a position or a
   preset. This holds today: the authority kernel has no camera input (`test_camera_position_is_never_an_input_to_authority`).

**The preset-to-intent registry (design, deferred).**

- **What it holds.** A config list kept separate from the shot registry (standby, stage). Each entry has:
  - an intent: `rehearsal`, `auto`, `ad_break`, `piano` or an owner-defined name;
  - the preset id, verified by A3;
  - an owner label, stored by BOX2 and never written to the camera;
  - the gateway command that the intent may *suggest*.
- **Ad break** may never end or pause a set without an authorized override. The existing audio-ad
  scheduler already waits until no performer is on stage.
- **The piano scene** needs an explicit source and audio permission of its own, through the existing
  consent and capture grants.

## Requirement status

Each requirement has one status:

- **Implemented**: the code is on the branch and has a test.
- **Partial**: some of it is on the branch.
- **Blocked (hardware)**: it depends on what this camera and NVR can do. A3 decides, or the API does not
  offer it.
- **Deferred**: it is designed but not built.

"NOT RUN" means the physical check has not happened.

| # | Requirement (source) | Status | Evidence / what remains |
|---|---|---|---|
| 1 | Preserve preset 17 as the legacy standby, recovery and comparison reference (600522, owner) | **Implemented** | `privacy_preset_id` default stays 17. No module can save, rename or delete a preset (structural test). The runbook and `OWNER_COMMANDS` no longer tell the owner to re-save 17. Physical check: A3 C2 and C10, **NOT RUN** |
| 2 | Recognize preset 18 as the preferred standby candidate, pending hardware verification (600522, owner) | **Partial** | `standby_candidate_preset_id` (default 18) is reported, never used: probe C9 and C10. A calibration counts only on its own preset, so adopting 18 shows the card until 18 is calibrated (`test_a_calibration_counts_only_on_its_own_preset`). The adoption procedure is runbook S7 (**AUTHORIZATION**). Verification **NOT RUN** |
| 3 | Verify device ids, names and monitor-point semantics read-only before assigning (600522) | **Implemented (tooling)**; result **NOT RUN** | Probe C10 (every preset), C11 (monitor point), C12 to C16; `--show-names` for the owner's copy |
| 4 | Discover and preserve all existing presets (600522, 663329, owner) | **Implemented (tooling)**; result **NOT RUN** | C10 inventory. `--json` baseline plus a later `--compare` gives C17: removed, renamed or added (`test_a_later_probe_shows_a_removed_or_renamed_preset`) |
| 5 | Nighttime sharpness and exposure validation (600522) | **Partial** | The validator measures sharpness and brightness. Runbook S5 is a night check. **NOT RUN** |
| 6 | No overwrite or delete of calibration, and no automatic rewrite (600522, 663329) | **Implemented** | Calibrations change only by `sign save`, `restore` or `clear`, and history is kept. A preset mismatch leaves the calibration file byte-identical. `FocusCorrector` moves focus only and never saves |
| 7 | Camera preset registry: roles mapped to verified ids; owner preview, select, label and assign in the console and website; mode-specific allowlists (600522) | **Partial**; the rest **Deferred** | Roles exist as configuration: stage 16, standby 17, candidate 18; preflight refuses a collision. A private preview exists (`sign preview`). Safe settling, the privacy checks, bounded focus and the synthetic fallback exist. Deferred until A3 lists the real presets: the console and website registry UI, labels stored by BOX2, and per-mode allowlists |
| 8 | Reconcile the monitor point's automatic return and patrol with Director control (600522) | **Partial**; **Blocked (hardware)** until A3 | Discovered by C11, C12 and C14. In standby an unexpected return or tracking move is shown as the card (motion guard). The mid-set conflict and the camera-setting decision are in stage B and stage T |
| 9 | No raw hardware controls in chat (600522) | **Implemented** | The gateway registry and chat grammar have no PTZ, preset, zoom or focus command (`test_chat_and_remote_sources_have_no_camera_control`) |
| 10 | Live fine-tuning in the Reolink app without fighting the Director (663329) | **Partial** | Assessed above. The Director moves the camera only on start-up and transitions, never periodically. No lease yet: see 12 |
| 11 | Discover event and status APIs and whether app-originated recalls can be told apart (663329) | **Blocked (hardware / API)**; confirmation **NOT RUN** | C15: no read-only command reports who moved the camera or that a recall happened. C13 gives position only, if supported |
| 12 | Explicit manual override lease: hold, pause automatic framing, resume and timeout, explicit save calibration (663329) | **Partial**; lease **Deferred** | Explicit save is implemented (`sign save`, `sign preview`). Deferred: a `camera.hold` lease through the gateway, from the console or CLI only, with a timeout. It pauses `ToPos` recalls and zoom framing; standby shows the card throughout; on resume or expiry the Director re-places the camera. The lease depends on A3 (C11 return timer, C13 position) to be useful |
| 13 | Standby manual movement must not expose the room (663329) | **Implemented** in this branch; **not** in the deployed version | Motion guard and per-frame calibrated re-check (`ManualMovementTests`). Deployed version: use the procedure above |
| 14 | Preset-to-intent registry separate from the shot registry; requests only through the gateway (663329) | **Deferred** (designed above) | Needs A3 (C10, C13) and the owner's definition of the ad-break and piano scenes |
| 15 | No implicit broadcast, recording, microphone or privacy downgrade from PTZ coordinates or preset arrival (663329, 675838, owner) | **Implemented** (invariant) | `test_camera_position_is_never_an_input_to_authority`. A standby verdict only chooses between the sign and the card |
| 16 | Use console shortcuts, or treat a preset as a suggestion only, without trustworthy provenance (663329) | **Partial** | Console shortcuts exist for rehearsal, standby and the schedule. Suggestions are deferred, with 14 |
| 17 | Prevent feedback loops from Director moves; debounce, de-duplicate, expire, audit, fail closed (663329) | **Deferred** with 14 | Applies once suggestions exist. Gateway commands already expire, de-duplicate and are audited (V2) |
| 18 | Ad break never interrupts an active set without an authorized override; piano scene has explicit source and audio permissions (663329) | **Deferred** | Neither programming mode exists. Today's audio ads already wait for no performer on stage |
| 19 | Tests: manual override, competing PTZ, preset collision, auto-return, repeated events, spoofed or stale commands, privacy invariance, no unintended mode change (663329) | **Partial** | Done:<br>• competing automation in standby (the motion guard catches a return or tracking);<br>• preset collision (preflight FAIL);<br>• privacy invariance and no camera input to authority;<br>• spoofed and stale commands (V2 gateway tests).<br>Deferred with 12 and 14: lease, repeated preset events |
| 20 | P0 withdrawn; keep privacy regression checks and independent public-output monitoring (675838) | **Implemented** (procedural) | No incident work. CI privacy suites unchanged. Runbook: listen to Twitch, not the Reolink app |
| 21 | Preset recalls on the configured channel | **Finding**, not changed | Preset recalls always use channel 0, but zoom, focus and the probe use `nvr_channel`. Probe C16 says ATTENTION if they differ. Not changed, to keep production behaviour; decide after A3 |

## Changes made in this reconciliation

- **`box2_camera_probe.py`** adds four read-only commands:
  - `GetPtzGuard`, `GetPtzPatrol`, `GetPtzCurPos` and `GetAiCfg`;
  - new rows C9 to C17;
  - `--show-names` and `--compare`;
  - a preset inventory in `--json`, with name fingerprints, never names.
- **`box2_standby.py`:**
  - a calibration is bound to its preset;
  - uncalibrated standby has a motion guard (a still reference after each placement; a departure shows
    the card; the reference refreshes slowly to follow the light);
  - a calibrated sign is re-checked on every frame;
  - new state `moved`.
- **`box2_stream.py`:**
  - the validator knows the standby preset;
  - the held pictures use the unverified crop only when it is allowed and was last confirmed;
  - preflight reports a calibration saved on another preset, and a preset collision;
  - `standby_candidate_preset_id` is read;
  - the probe receives the recall channel.
- **Tests:** `test_r1_camera_presets.py` (17 tests), plus three updated V1 tests.
- **Documents:** `OWNER_COMMANDS.md` sections 11 and 12, and `ISSUE11_PHYSICAL_VALIDATION.md`:
  - exact A1 to A3 and W1 commands;
  - Stage S rewritten for presets 17 and 18;
  - review decisions about the monitor point and patrol.

## Authorization gates (unchanged and separate)

None of the following is authorized by this work or by the comments.

**Each needs its own explicit go-ahead:**

- installing this branch on the Jetson (stage C) and every restart;
- changing `privacy_preset_id` to 18 (S7);
- recalling presets or moving the camera as a test step (S4);
- changing the monitor point, patrol or tracking in the Reolink app;
- focus correction;
- any spotlight or chime;
- any live website change;
- Twitch.

**Read-only stages that need no authorization:** A1, A2, A3 and W1. A3 appends one line to the
production audit log and changes nothing else.
