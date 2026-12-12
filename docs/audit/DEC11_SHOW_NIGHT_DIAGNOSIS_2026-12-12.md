# Friday Dec 11 show night on `ab97b31`: diagnosis from code, and the evidence that decides it (2026-12-12)

**Status: diagnosis from the deployed code only.**
- **Not confirmed from the Jetson.** No production evidence has been read: this environment cannot reach the Jetson, and no machine was attached.
- **Nothing changed in production.** Nothing was deployed, restarted or reconfigured, and no camera, NVR, Twitch or BOX 2 setting was touched.
- **Unchanged:** hotfix `5e74895` and all earlier evidence. The standalone program engine (`tools/program_engine/`) is not touched.

**Later on Dec 12:** the owner's captures arrived. They are read in `DEC11_EVIDENCE_RECONCILIATION_2026-12-12.md`, which is later than this record where the two differ. In particular:
- **Show start:** the 9 PM authority transition was **on time**. Viewer-side availability is unmeasured.
- **Caption gaps:** they are explained by the framed flag, not by recorded occupancy.

Every finding below is read from `ab97b31`, the revision production was rolled back to on Dec 11 at 3:39 PM. Line numbers refer to that revision.

## 1. Evidence that is about to be lost

| Evidence | Retention in the deployed code | Last night's data is lost | Action |
|---|---|---|---|
| `captions.jsonl` (live captions) | Entries older than 24 h are pruned whenever a new caption is written: about 1 write in 64 triggers it (`box2_captions.append_caption_log`, lines 232–262). Captions are written only while the stage is live | **From about 9 PM tonight (Dec 12)**, as soon as tonight's show writes captions | Capture with `--copy-private` **before 8:30 PM today** |
| Local broadcast ring | `clip_segment_wrap` 2880 segments, about 12 h (`box2_stream.py` line 3361) | Already, about 10:30 AM today, unless `config.json` changes the wrap | The capture's inventory confirms it |
| Stream journal | systemd retention, size-limited | Unknown | The capture copies the window |
| `sets.jsonl`, `integrity.jsonl`, `audit.jsonl` | Appended, never pruned by BOX 2 | Not at risk | Captured |
| Twitch VOD, Dec 11 | Twitch retention (about 7 days) | About Dec 18 | Download from your own computer |
| Twitch VOD, Dec 7 (hazard H3) | Same | **About Dec 14** | Download if not done |
| NVR recording | The NVR's disk | Unknown | Export 20:50–22:40, stage channel, in the Reolink app |

## 2. Prioritized diagnosis

| # | Symptom | What the deployed code establishes | Cause last night | Decided by |
|---|---|---|---|---|
| 1 | **Caption gaps while performing** (21:10:24–21:17:02, 21:48:19–21:49:25, 22:19:32–22:20:16) | Captions **and the broadcast stage microphone** are both gated on one visual flag, `_is_performer_framed` (§4). When that flag is false, a speaking performer is silent on Twitch and gets no captions | **Not established.** Five causes are possible in the code (§4.2) | `gaps.md` from the capture, plus the VOD and NVR audio at those times |
| 2 | **No 9 PM automatic start** | The Issue #14 standby trap is back in production. The rollback removed the Issue #14 fix, because it was bundled with the P1 frame clock in `5e74895` (§3) | **Not established.** The CP7 sequence itself ends in `auto` or an expired rehearsal, which `ab97b31` starts on schedule. So a later standby, the ticker privacy flag or a stopped stream is more likely than a leftover from the hotfix | The Issue #14 capture for Dec 11 (names the rule and the action that set it) |
| 3 | **No public session registered** | `sessions.public_capture: true` only **permits** recording. A public session exists only after `box2-stream record start` (or the console's "Record this public performance" button) is used in a public mode, and it ends when the mode leaves public. Nothing starts one automatically (§5) | **Very likely: no `record start` was issued.** The alternative is a start refused outside a public mode | `audit_window.jsonl` / `timeline.jsonl` (`record_start` events) and `sessions_recent.json` |
| 4 | **P1 render throughput** (CP7: ~5 passes/s, 49.8 % repeats, 350 ms A/V spread) | As recorded in the P1 evidence record, §13 | Open | `p1_rate_breakdown.py` on the Dec 11 smoke folder |

**Possible link between #4 and #1 (unverified).** Face detection runs once per render pass on a fresh camera frame. After a loss, the tracker needs 4 matching detections within 1.2 s to lock on again (`acquisition_confirm_frames` 4, `acquisition_window_seconds` 1.2; lines 3538–3539).
- At about 5 passes per second that is 4 detections out of about 6 chances.
- A slow renderer therefore makes it harder to regain a performer who turns away or is half lit.
- Last night's render rate on `ab97b31` is not known. The capture's `speed_probe.json` and the journal give today's figure.

## 3. Show start (item 2)

**Facts from the code:**
- **The trap:**
  - At `ab97b31`, a standby view outranks the nightly window and has no end (`box2_authority.resolve_mode`, lines 397–451; Issue #14 evidence F4).
  - Writers include `standby`/`privacy`/`brb`, the console's Standby buttons, `finish`, `cancel`, `restore-standby`, and the capture service when a private rehearsal's time is up.
  - Other states that hold standby: the ticker privacy flag (`ticker_privacy_mode`), and `private` (SAFE HOLD).
- **The fix was rolled back with P1:** the Issue #14 fix is commit `c74ccbb` on top of `ab97b31`. `5e74895` adds the P1 frame clock on top of it. The guarded rollback restored `ab97b31`, so the fix left with the frame clock.
- **CP7 ends in a state that starts on schedule:**
  - The CP7 sequence ends in `box2-stream done` (`done` = `auto` in both revisions) or in a public rehearsal whose `view_until` has passed.
  - `ab97b31` resolves both to the nightly window.
  - So a clean CP7 does not leave a standby. The rollback's own `schedule` line (`standby_advice`) printed which case applied.

**What decides it:** `i14_incident_capture.py` for Dec 11 lists:
- every mode change and owner command in the 36 h before 9 PM;
- the first failed transition;
- the journal's authority and view lines.

Production has no `show_start_blocked` record: that audit event came with the fix.

## 4. Tracking, microphone gating and captions (item 3)

### 4.1 What the deployed code does

| # | Fact | Where (`ab97b31`) |
|---|---|---|
| T1 | The mixer feeds the caption engine only when `is_onstage` is true, the microphone verdict is authorized and ASR is authorized. `is_onstage` is `_is_performer_framed`, and only in the stage view | `box2_stream.py` 1527, 1562–1565, 3559 |
| T2 | The same flag gates the **broadcast** stage microphone. Not framed means the gate goes to `offstage_mic_scale`, 0.0 by default (release about 0.65 s). Framed means 1.0 (attack about 80 ms) | 1530–1547, 910–911 |
| T3 | `_is_performer_framed` is true when the tracker is `tracking` or `holding`, when digital zoom is above 1.15, or when optical zoom is past wide. It is false in the privacy view, in private modes, and when there is no room frame | 3928, 3995, 4006, 4212–4217 |
| T4 | The tracker uses Haar face detection (frontal and profile) on fresh frames, inside a stage polygon, with an exclusion box. It holds a lost face for 14 s (`loss_hold_seconds`), and a "torso hold" keeps the lock for up to 90 s while the body stays in place | 3482–3489, 3506–3507, 3531, 4010–4115 |
| T5 | With more than one face on stage when (re)acquiring, the tracker goes to `ambiguous`. The deployed code never chooses between them: it waits for `box2-stream select largest\|left\|right\|center` or for a single face | `stage_director/tracking.py` 292–356; `box2_stream.py` 4119–4126 |
| T6 | The microphone fails closed (no audio to broadcast or ASR) when the provenance check fails or the audio stops arriving | 1511–1524 |
| T7 | Evidence the code writes: a journal line at each tracker change (`Stage Director state: …, candidates: n`); `sets.jsonl` framed intervals (25 s grace, 15 s minimum); `integrity.jsonl` every 15 s, faster on faults, with the microphone verdict, the **pre-gate** speech level against the noise floor, ASR lag and stall counters | 4183, 3761–3778, 3307–3308, 3574–3576, 4243–4265 |

### 4.2 Causes the code allows, and what tells them apart

| Cause | Tracker / sets | `integrity.jsonl` | Journal | Twitch VOD |
|---|---|---|---|---|
| Tracking lost: face not detected for longer than the holds, then slow reacquisition | `lost` (or wide), not framed | microphone verified, **speech above the floor** | tracker lines | stage microphone silent |
| Ambiguous: two or more faces (an audience member, a poster, a screen showing faces) | `ambiguous`, candidates ≥ 2 | as above | tracker lines; console `operator_action` | silent |
| Microphone check failing closed | any | `mic_verified` false, `STAGE_MIC_INTERRUPTED` | `FAIL-CLOSED`, reader warnings | silent |
| Mode or view change | view not `stage` | — | `view transition`, `Authority:` | depends on the view |
| Caption engine | framed | verified, speech, **ASR lag high** | — | **microphone audible**, captions missing |
| Pauses | framed or not | no speech above the floor | — | quiet |

`tools/m0/gap_correlate.py` applies this table to the records around each gap and states what they are *consistent with*. The VOD and the NVR stay the reference, because the integrity log is sampled and the journal logs tracker changes, not every frame.

The P1 render rate links to the tracking rows; see §2.

## 5. Session capture (item 4)

- **`public_capture` is a permission:**
  - The setting is `AuthorityPolicy.public_session_capture` (`box2_authority.py` 210, 235).
  - It lets `record_start` proceed (`box2_control.py` 451–476).
  - The capture controller records only while `state.json` holds a `public_recording` request, and only in a public mode (`box2_capture.py` 291–313).
- **Nothing writes that request except `record start` and the console button** (`box2_console.py` 633).
- **The wording may have misled:** `box2-stream preflight` reports "public capture on" (`box2_stream.py` 4546–4549). That reads like automatic recording, and it is not.
- **Captions are kept separately:** `captions.jsonl` is written by the live caption engine whatever the session state, which is why it kept much of the performance.
- **The session's own media wouldn't have helped.** At `ab97b31` it is the stage camera's own picture and sound. The USB stage microphone is not in it (Issue #19 finding).

## 6. Remediation sequence (each step needs its own approval; offline build and tests first)

0. **Today, before 8:30 PM: preserve.** Run the read-only commands in §7; download the VODs; export the NVR footage.
1. **Tonight (Dec 12) on `ab97b31`, using existing controls only (owner's choice):**
   - **Before 8:30 PM, check the mode:** run `box2-stream mode`, which is read-only.
     - If it shows standby (`operator_standby` or `private_rehearsal_ended`) and you didn't mean that, run `box2-stream auto`.
     - Never run it over `private`.
   - **Recording:** to keep a session, run `box2-stream record start` once the stage is live, and `box2-stream record stop` at the end.
   - **During sets, watch the console for "two or more people framed".** Until the capture rules it out, keep any screen showing faces out of the stage camera's view.
2. **Analysis (developer):** run `gap_correlate` on the uploaded capture, then read the Issue #14 capture and the rate breakdown. Write up the confirmed causes before changing any code.
3. **Show start:** install the Issue #14 fix `c74ccbb` **alone**, separate from the P1 frame clock that failed CP7.
   - **Offline work first:** the guarded installer (`p1_install.py`) pins `5e74895`, so it needs a `c74ccbb` target and its own manifests.
   - **Physical proof:** the Issue #14 scheduled 9 PM start.
4. **Evidence retention**, bundled with step 3:
   - keep `captions.jsonl` for at least 14 days instead of 24 h;
   - state the ring's 12 h limit in the runbooks.
5. **Microphone and caption gate: WITHDRAWN (Dec 12, later the same day).** This step proposed that speech hold the gate open. The owner's requirement now rules that out: speech alone never establishes stage occupancy or authorizes broadcasting. The replacement is stage occupancy as the microphone boundary, with faces used only for composition: `docs/design/STAGE_OCCUPANCY.md` and `docs/audit/P1_AND_OCCUPANCY_REMEDIATION_DESIGN_2026-12-12.md`. Speech may still raise an operator alert ("speech while the stage is vacant or unknown"), but it never opens the microphone.
6. **Tracking robustness, according to the evidence:** an exclusion zone for any stage display, and reacquisition that fits the actual detection rate.
7. **Session capture:**
   - **Wording:** "public capture allowed; nothing records until `record start`".
   - **Optional auto-start:** at a verified show start, for owner house sessions only. Archival recording stays a separate consent from the livestream (AGENTS.md rule 4).
8. **P1 renderer:** after the rate breakdown.

Then **one combined physical validation night** covering steps 3–7 with the P1 monitor running, instead of separate tests.

## 7. Read-only commands for the owner (outside 8:30 PM–2:30 AM; today before 8:30 PM)

1. **Update the tools:**
   ```bash
   git -C ~/box2-p1 pull --ff-only origin claude/practical-gates-mq8k03
   ```
2. **Preserve and line up last night.** The private copy of the captions stays on the Jetson.
   ```bash
   python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py --date 2026-12-11 --from 20:30 --to 23:30 --set-start 21:00 --copy-private --no-analyse-media --gap 21:10:24-21:17:02 --gap 21:48:19-21:49:25 --gap 22:19:32-22:20:16
   ```
3. **The show start:**
   ```bash
   python3 ~/box2-p1/tools/m0/i14_incident_capture.py --date 2026-12-11 --from 15:30 --to 22:30 --incident ''
   ```
4. **P1:**
   ```bash
   python3 ~/box2-p1/tools/m0/p1_rate_breakdown.py ~/box2-p1-smoke-20261211T200701Z > ~/p1-rate-breakdown-dec11.txt; tail -n 40 ~/p1-rate-breakdown-dec11.txt
   ```

**Upload** the two `.tar.gz` archives and `p1-rate-breakdown-dec11.txt`. Never upload the `private/` folders.

## 8. Tool changes in this checkpoint (read-only tools only; no production code)

- **`p1_broadcast_capture.py`:**
  - **Bug fixed:** it read no integrity records at all. The deployed log stamps records with `timestamp_epoch`, and the old test used a made-up `epoch` field, which hid the bug. Any earlier capture (the Dec 7 CP2a, if it was run) reported 0 integrity records for that reason. The log itself is intact.
  - **New:**
    - tracker lines in `journal_events.txt`;
    - caption timing (start, end and word count, never the words);
    - caption gaps of 20 s or more;
    - sets that began before the window;
    - the session ledger (ids, kinds, states and times only, read from a private copy that is then removed);
    - `--gap` → `gaps.md` / `gaps.json`.
  - **A redaction false positive:** "HH:MM:SS-HH:MM:SS" matches the MAC-address pattern, so the reports write "21:10:24 to 21:17:02".
- **`gap_correlate.py`:** new. It applies §4.2 to a capture's shareable folder.

## 9. Checks

| Claim | Method | Disposition |
|---|---|---|
| Captions and the broadcast microphone share the framing gate | read `ab97b31` `box2_stream.py` 1527–1565, 4212–4217 | PASS (code) |
| The caption log loses entries older than 24 h | read `box2_captions.py` 232–262 | PASS (code) |
| Public capture needs `record start` | read `box2_capture.py` 291–313, `box2_control.py` 451–476, `box2_console.py` 633 | PASS (code) |
| CP7 ends in a state `ab97b31` starts on schedule | read `5e74895` `box2_control.set_view` (`done` = `auto`), `ab97b31` `resolve_mode` | PASS (code) |
| Capture is read-only, redacted, reads the real integrity schema, copies the ledger privately and removes the copy | `tools/m0/tests/test_p1_tools.py` `CaptureTests` (4); the session ledger directory is in the before/after digest | PASS |
| Correlation tells the six causes apart and never uses caption text | `tools/m0/tests/test_gap_correlate.py` (9) | PASS |
| M0 tools suite | `python3 -m unittest discover -s tests -t .` in `tools/m0` | PASS (59 tests) |
| Cause of each caption gap | — | NOT RUN (needs the capture from the Jetson) |
| Cause of the 9 PM failure | — | NOT RUN (needs the Issue #14 capture) |
| No `record start` on Dec 11 | — | NOT RUN (needs the audit and the ledger) |
| P1 rate breakdown | — | NOT RUN (needs the Dec 11 smoke folder on the Jetson) |
| Any production change | — | NOT RUN (not authorized) |
