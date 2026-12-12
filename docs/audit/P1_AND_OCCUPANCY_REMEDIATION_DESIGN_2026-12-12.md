# P1 render rate, independent show start, and stage occupancy: remediation design (Dec 12, 2026)

Production: `ab97b31` (rolled back Dec 11 at 3:39 PM). Nothing here was deployed, restarted or reconfigured. No production code changed: `tools/jetson`, `stage_director`, `docs/hotfix/p1` and `tools/program_engine` are untouched. Hotfix `5e74895` is preserved. Issue #11 stays blocked; hazards H1–H4 stay unresolved.

## 0. Evidence status

- **What the owner reports:** the three Dec 12 captures succeeded on the Jetson.
  - `box2-p1-evidence-20261212T171329Z.tar.gz`
  - `box2-i14-evidence-20261212T171548Z.tar.gz`
  - `p1-rate-breakdown-dec11.txt`
- **What reached this session:** none of the three. **Not yet read:**
  - the caption-gap correlation (`gaps.md`);
  - the Issue #14 show-start capture;
  - the mixer-resync and A/V-offset lines of the rate breakdown.
- **What this document uses:** the owner's summary of the rate breakdown, and code at `ab97b31` and `5e74895`. The summary reports about 5 render passes/s in every view, about 10 frames/s sent, FFmpeg speed near 1.0, zero resets, and Box2 CPU changing between stage and privacy with no change in throughput.
- **Later the same day:** all three files arrived. They are read in `DEC11_EVIDENCE_RECONCILIATION_2026-12-12.md`, and §6 below updates this design from them.

## 1. P1: where the time outside the render instrumentation goes

### 1.1 What the counters can and cannot see

In `5e74895`, each render pass does these steps in order:
1. render;
2. `tobytes()`;
3. the first pipe write, then `after_frame(time since loop start)`. So `render_s` and "worst render" include the first write's wait;
4. the repeat writes, which are not timed;
5. a sleep, only when ahead of schedule.

A pass that waits on the encoder therefore shows up as render time plus untimed repeats, and nothing in production times a write.

### 1.2 Hypothesis H1 (supported offline; unproven on the Jetson)

FFmpeg 7 and later schedule their inputs together: an input whose stream runs more than about 100 ms ahead of the other is held, so the video pipe write waits for the audio. Before FFmpeg 7, inputs were read independently. The Jetson runs FFmpeg 8.0.1, according to the Phase 0 record; this is not re-verified.

In `5e74895`, the two writers recover from a stall differently:
- **The audio mixer** drops any stall over 0.25 s. It jumps its schedule forward, so that audio time is gone for good.
- **The frame clock** catches up any stall under 1 s with repeated frames. Its docstring assumes the mixer "skips such a stall as well", which holds only for stalls over 1 s.

So a mixer stall between about 0.25 and 1 s leaves the video timeline permanently ahead of the audio. With FFmpeg 7 or later this sets off a loop:
1. Each video write waits about one frame for the audio.
2. The wall-clock frame clock then finds itself a slot behind on every pass, and writes a repeat.
3. The repeat waits too.

Result: about 5 passes/s, about 10 frames/s sent, speed about 1.0, no resets (the lag stays under 1 s), independent of view and CPU load.

**Offline bench** (`tools/m0/p1_av_bench.py`, real `DirectorStream`, mixer and encoder command; synthetic camera and tone; x86 4-core, 1280×720 out at 10 frames/s, 30 s measured after a 10 s warm-up; **not the Jetson**):

| Run (5e74895 unless named) | passes/s | frames sent/s | repeats per pass | resets | mean write ms | writes held ≥ 90 ms | speed | writer A/V offset ms (start → end) | mixer resyncs |
|---|---|---|---|---|---|---|---|---|---|
| FFmpeg 6.1, no stall | 10.00 | 10.00 | 0.00 | 0 | 2.3 | 0/300 | 0.993 | 0 → 0 | 0 |
| FFmpeg 7.0.2, no stall | 10.00 | 10.00 | 0.00 | 0 | 2.4 | 0/300 | 1.001 | −50 → −50 | 0 |
| FFmpeg 9.0.2, no stall | 10.00 | 10.00 | 0.00 | 0 | 2.4 | 0/300 | 1.002 | 0 → 0 | 0 |
| FFmpeg 6.1, audio starts 400 ms late | 10.00 | 10.00 | 0.00 | 0 | 2.3 | 0/300 | 1.010 | −350 → −350 | 0 |
| FFmpeg 7, audio starts 400 ms late | 8.33 | 10.03 | 0.20 | 0 | 75.7 | 133/301 | 1.001 | −300 → −300 | 0 |
| FFmpeg 7, audio starts 700 ms late | 3.10 | 10.07 | 2.25 | 0 | 95.2 | 100/300 | 1.001 | −550 → −200 | 0 |
| FFmpeg 7, audio starts 1.2 s late | 10.00 | 10.00 | 0.00 | 0 | 2.3 | 0/300 | 1.001 | −100 → −100 | 0 |
| FFmpeg 6.1, **600 ms mixer stall** at 15 s | 10.00 | 10.00 | 0.00 | 0 | 2.4 | 0/300 | 0.976 | 0 → **−550** | 1 |
| FFmpeg 7, **600 ms mixer stall** | **5.00** | **9.90** | **0.98** | **0** | 75.7 | 78/297 | 0.981 | −50 → **−400** | 1 |
| FFmpeg 9, **600 ms mixer stall** | **4.83** | **9.80** | **1.03** | **0** | 77.9 | 89/296 | 0.993 | 0 → **−450** | 1 |
| FFmpeg 9, 600 ms stall + 60 ms render cost | 5.23 | 9.90 | 0.89 | 0 | 57.9 | 82/297 | 0.986 | 100 → −150 | 1 |
| FFmpeg 9, 1.5 s mixer stall | 9.57 | 9.57 | 0.00 | 1 | 13.1 | 1/287 | 0.956 | 0 → −200 | 1 |
| FFmpeg 9, 130 ms render cost, no stall | 6.80 | 9.97 | 0.47 | 0 | 2.3 | 0/299 | 1.006 | 200 → 300 | 0 |

The "mixer resyncs" column counts only the 30 s measured interval, as the endurance monitor does. In the "audio starts … late" rows, the pause fell in the warm-up, so a resync there would not show. The bench now also reports whole-run counters (§6).

**Reading the table:**
- **The Jetson's signature appears in one case.** One mixer stall of 600 ms, under FFmpeg 7 or 9, reproduces it: about 5 passes/s, about 1 repeat per pass, about 10 frames/s sent, no resets, speed about 1.
- **FFmpeg 6 under the same stall:** no lock, but a permanent A/V offset of −550 ms. This is the "A/V offset drift" failure on its own.
- **Stalls outside the window:** a stall over 1 s resets the frame clock and clears the lock.
- **Render cost alone** gives repeats but no held writes.

**What this does not prove.** The Jetson's numbers agree with the bench, and agreement between counters is not proof of the cause. On the Jetson, H1 predicts:

| Prediction | Where it is already recorded (no new test needed) | Refuted if |
|---|---|---|
| FFmpeg major version ≥ 7 | `ffmpeg -version`, or the P1 capture's system section | version 6 or older |
| at least one mixer resync at or before the onset of 5 passes/s, or an audio start well after the video | rate breakdown line "mixer resyncs N"; per-minute table for the onset | no resync, and an offset near 0 throughout the 5 Hz period |
| writer A/V offset settles at about −200 ms or lower (video ahead of audio) while locked | rate breakdown line "A/V writer offset: min … max …" | an offset near 0 or positive while locked |
| about one repeat per rendered pass while locked | CP7: 5,957 repeated of 11,957 (0.99 per pass), consistent | — |

**Still open** until a write is timed on the Jetson:
- a GIL convoy (the mixer, camera reader and render thread contending);
- a fixed per-pass cost (4K copy, resize, `tobytes`, memory bandwidth);
- another blocking call.

The design below adds that timing.

### 1.3 Remediation design (offline prototypes; not committed as production code)

Three candidates were prototyped in scratch copies of `5e74895` and benched under the same conditions:

| Candidate | Change | 600 ms stall, FFmpeg 9 | 1.5 s stall, FFmpeg 9 | Other |
|---|---|---|---|---|
| R1 | the mixer catches up stalls ≤ 1 s (drains the microphone queue) instead of dropping them | 9.90 passes/s, offset 0 → 0 | lock gone, offset −50 → −200 | — |
| R2 | the video waits whenever it leads the audio written | 9.77, offset 0 → 0 | 9.53, offset 0 → −50 | — |
| R1 + R2 | both | — | — | **fails:** after a 600 ms stall on FFmpeg 6 the audio ends **450 ms ahead** (offset 0 → +450). R2 reacts to the stall while it is happening, then R1 catches the audio up. Two references fight. |
| **R3** (proposed) | one master clock. **The audio actually written** paces the video in both directions: a video behind it repeats, a video ahead of it waits. Falls back to the wall clock if the audio stops advancing for 1 s. Includes R1's catch-up. | **9.87 passes/s, 0.01 repeats per pass, offset −100 → −50** | **9.50, no lock, offset −100 → −100** | stall-free: 10.00 and 0 repeats. FFmpeg 6 with a 600 ms stall: 9.93 passes/s, offset −100 → −100. 130 ms render cost: 6.80 passes/s, repeats fill to 10.03 sent/s, offset +100 → +100 (the unchanged hotfix drifted +200 → +300). |

The steady −50 to −100 ms offset under R3 is when it is sampled, right after a frame is written. It is under one frame and does not grow.

**Proposed P1 revision**, one file (`tools/jetson/box2_stream.py`) on top of `5e74895`:
1. **The master clock:** R3. `FrameClock` takes the audio written as its reference, with the wall-clock fallback, and counts `audio_paced` and `wall_fallbacks`.
2. **The mixer:** R1's catch-up up to 1 s. Beyond that, a discontinuity that the video then follows, never a one-sided drop.
3. **Per-phase timing, cheap counters:**
   - render, `tobytes`, the first write and the repeat writes, each with total and worst;
   - sleep;
   - the FFmpeg version in status.
   The rate breakdown and endurance monitor then show where every pass's time went, without inferring it.
4. **No other behaviour changes.** Camera direction, captions, gating, authority and configuration stay unchanged.

**Acceptance for the P1 revision:**
- **Unit tests (fake clock):**
  - the video follows the reference in both directions;
  - bounded repeats;
  - the wall fallback when the audio stops;
  - no reset storm.
- **Offline bench against FFmpeg 6 and ≥ 7**, using `--audio-pause S:MS` (new, this checkpoint) and `--ffmpeg`. Every scenario in the table above must show:
  - passes/s ≥ 9.5 when render cost < 100 ms;
  - writes held ≥ 90 ms ≤ 1 %;
  - A/V offset spread ≤ 100 ms after the warm-up;
  - no reset except for a stall > 1 s.

  CI has no FFmpeg ≥ 7, so this bench is a recorded developer run, not a CI test. No skip is added.
- **The Jetson's own FFmpeg:** with approval, the bench run on the Jetson outside the show window. It is offline (local files, no camera or Twitch), but it is the production host.
- **Physical:** the strict CP7 criteria, unchanged:
  - A/V offset drift ≤ 100 ms;
  - microphone discards ≤ 0.1 %;
  - repeated frames ≤ 5 %;
  - the per-minute new-picture rate.

  The CI audio tolerance does not transfer.

## 2. Show start: an install track of its own

- **The commit:** `c74ccbb` is `ab97b31` plus the Issue #14 fix only. Its bundle is already pinned: `docs/hotfix/issue14/issue14-hotfix.bundle`, SHA-256 `24793e8a…78ff`, head `c74ccbb9`.
- **Its installed files:**
  - 35 entries, the same as the hotfix's;
  - **identical to `5e74895` in 34 of them**:
    - 33 program files, each hashed from git objects at both commits;
    - the unit, which `install_service.sh` writes and `5e74895` does not change;
  - **different only in `box2_stream.py`**.
- **New this checkpoint:** `docs/hotfix/issue14/expected-after-c74ccbb.sha256`. It is the hotfix manifest with `box2_stream.py` replaced by its `c74ccbb` hash, `fb2f6225…647f`. The file's SHA-256 is `d08019ef…1a3b`.
- **Installer target (built offline Dec 12, later the same day; not installed):** `p1_install.py --target show-start`. The runbook is `docs/runbooks/SHOW_START_INSTALL.md`.
  - **What it checks:** the history `c74ccbb ← ab97b31`, the ab97b31 manifest before, the c74ccbb manifest after, and the bundle above.
  - **What it reuses:** the same checkpoints and the same refusals (window, root, clock, deadlines). Rollback goes to `ab97b31` with its metadata.
  - **Its own records folder,** `~/box2-showstart-install`, so the P1 track's records are never mixed in.
  - **After restart:** it requires the `show` status block and refuses if the P1 frame clock is reported (the wrong code).
  - **Tests:** 8 in `tools/deploy/tests/test_showstart_install.py`, against a synthetic install and the real pins. The P1 track's tests are unchanged and pass.
- **Physical proof:** an automatic 9 PM start on a show night with no manual command (Issue #14).
- **Why it stays independent of P1:** after the show start is accepted, the P1 revision changes only `box2_stream.py`. Its rollback restores `c74ccbb`, not `ab97b31`, so the show-start fix survives a P1 rollback.

## 3. Stage occupancy

The design and the evaluation of the deployed camera geometry are in `docs/design/STAGE_OCCUPANCY.md`. The reference policy and 25 acceptance tests are in `tools/stage_occupancy/`.

It replaces the withdrawn proposal to let speech hold the gate open (`DEC11_SHOW_NIGHT_DIAGNOSIS_2026-12-12.md` §6 step 5).

## 4. Sequence (each step needs its own approval; offline first)

0. **Owner, no physical test:** upload the captures. **Done** Dec 12. Remaining: the one read-only command for the smoke run's first and last sample (§6).
1. **Developer:** read the files and write up the result before changing code. **Done:** `DEC11_EVIDENCE_RECONCILIATION_2026-12-12.md`. H1 is neither confirmed nor refuted (§6).
2. **Show-start track (§2):**
   - installer target and tests, offline: **done**;
   - owner-approved install outside 8:30 PM–2:30 AM;
   - proof on a show night, checked on the VOD.
3. **P1 revision (§1.3), if H1 holds:**
   - implement and test offline, with the bench;
   - optional on-device bench, with approval;
   - checkpoint install;
   - strict CP7.

   If H1 is refuted, add the per-phase timing alone first and measure.
4. **Stage occupancy:**
   - **Geometry decision from evidence:** stream resolution, the presets used during sets, any fixed second channel.
   - **Calibration** from a private still.
   - **Detector selection,** with its cost measured after P1.
   - **Integration** behind P1 acceptance.
   - **The physical stage walk.**
5. **Then, unchanged from the Dec 12 diagnosis:**
   - caption retention;
   - session wording;
   - tracking robustness for composition only.

## 5. Checks in this checkpoint

| Claim | Method | Result |
|---|---|---|
| A mixer stall plus FFmpeg ≥ 7 reproduces the Jetson's signature | bench, 5e74895, FFmpeg 7.0.2 and 9.0.2, 600 ms stall (table §1.2) | PASS (offline, x86; not the Jetson) |
| FFmpeg 6 does not lock under the same stall, but keeps the offset | the same, FFmpeg 6.1.1 | PASS (offline) |
| R3 removes the lock without new drift in every scenario run | bench on a scratch prototype (table §1.3) | PASS (offline; prototype, not committed) |
| R1 + R2 combined is unsafe | bench: audio ends 450 ms ahead | FAIL as expected, so rejected |
| H1 holds on the Jetson | the rate breakdown's resync and offset lines, FFmpeg version (later the same day, §6) | NOT RUN: FFmpeg 8.0.1 and the negative offset are consistent; the zero resyncs cover only monitoring; the first sample's absolute counters are not uploaded |
| Show-start manifest is derived correctly | 33 program entries hashed from git objects at `c74ccbb` and `5e74895`, one differs (`box2_stream.py`); the unit comes from an unchanged `install_service.sh` | PASS |
| Show-start installer target | 8 tests in `tools/deploy/tests/test_showstart_install.py`, the full deploy suite 29/29 (later the same day) | PASS (offline; not installed) |
| Occupancy policy meets O1–O7 | `python3 -m unittest tools.stage_occupancy.tests.test_policy`: 25 tests | PASS (offline, synthetic) |
| Occupancy on the real stage | — | NOT RUN (gated: P1, geometry, calibration) |
| Production code, hotfix manifests and program engine untouched | `git diff --quiet HEAD -- tools/jetson stage_director docs/hotfix/p1 tools/program_engine` | PASS |

## 6. Update after the evidence arrived (Dec 12, later)

The full reading is in `DEC11_EVIDENCE_RECONCILIATION_2026-12-12.md`. For this design:

### 6.1 H1 on the Jetson: neither confirmed nor refuted

| H1 prediction | Evidence | Status |
|---|---|---|
| FFmpeg 7 or later | n8.0.1 | consistent |
| Writer offset about −200 ms or lower while locked | −500 to −150 ms | consistent |
| About 1 repeat per pass while locked | 49.8 % repeats | consistent |
| A resync, or a late audio start, at or before the onset | "mixer resyncs 0" covers **only the monitored interval**. The first sample's absolute counters (§6.5) show **1 resync and 1 write stall of 0.606 s before monitoring**, none during it, and frame-clock resets 0 | **supported** (§6.5) |

- **What is ruled out:** a resync **during** monitoring as the trigger.
- **What is still open:**
  - a resync or late audio start **before** monitoring;
  - another uninstrumented path.
- **Counters agreeing is not proof.** The reproduced mechanism is **not the confirmed Jetson root cause**.

### 6.2 New offline evidence

- **Whole-run counters:** the bench now reports `audio_health_whole_run`.
- **What it showed:** one 700 ms mixer stall in the warm-up locks `5e74895` for the rest of the run, at 3.5–5.3 passes/s with speed about 1.0, with:
  - **zero resyncs in the measured interval;**
  - **one in the whole run.**
- **So:** the Jetson's zero counters do not rule out a start-up stall. The candidate catches the same stall up and does not lock.
- **Scope:** x86 with FFmpeg 9.0.2, not the Jetson.

### 6.3 Candidate module (offline only)

- **What it is:** R3 and R1's decision logic as a pure module, `tools/p1_candidate/av_clock.py`.
- **Tests:** 11 virtual-clock tests, now in CI. They include parity with the hotfix's wall-clock algorithm over 5,000 random steps.
- **Not integrated or installed:** integration points and acceptance are in `tools/p1_candidate/README.md`.
- **A known trade-off:** catching up a stall drains the microphone queue. The bench counted 11 microphone underruns against 1 for the hotfix.
  - A stall during a set still fails the strict in-set audio criteria.
  - No tolerance is added.

### 6.4 What decides the next step

- **The read-only command** for the smoke run's first and last monitored sample. No physical test.
  - **If the first sample shows `mixer_resyncs` ≥ 1 with frame-clock resets 0:** the start-up variant of H1 is supported. Integrate the candidate plus per-phase timing, behind its own approval.
  - **If `mixer_resyncs` is 0 and the audio written matches the video written at the first sample:** H1's resync path is refuted for this run. Add only the per-phase timing and measure, as §4 step 3 already says.
  - **If `mixer_resyncs` is 0 but the audio is short of the video:** a late audio start. The candidate covers it as well, but the start-up order is reviewed first.
- **The show-start track stays independent of all three outcomes.**

### 6.5 Result: the start-up variant is supported (owner read, Dec 12)

The owner printed the smoke run's first and last monitored sample. The details are in the reconciliation record, §1.5.
- **One stall, early:** one audio write stall (0.606 s) and one mixer resync, both before monitoring. None during the 19.9 monitored minutes. The frame clock never reset, and its worst pass was 388.5 ms.
- **A constant lead:** the video timeline was 0.4 s ahead of the audio at both the first and last sample, with no net drift. CP7's 350 ms "drift" is the spread between samples around that lead.
- **The lock from about the start:** 47.9 % repeats by the first sample, so the onset was within roughly the first 10 s (an estimate).
- **A late encoder start alone does not reproduce it:** offline, it gives the same counters but the audio ahead and no lock.

**Decision per §6.4:** the start-up variant of H1 is supported, but it is **not confirmed as the root cause.** The stall's time and cause are not recorded. The next step stays as written:
- build the P1 revision offline: the candidate clock, the mixer catch-up and per-phase timing;
- for timing, add two things:
  - a start-up timeline: when the mixer, encoder and first frame begin, and when each stall occurs;
  - the microphone queue's high-water mark per mode.
- its own approval before any code in `tools/jetson/` changes.

**Not addressed by the revision:** the 57 microphone discards. They came during monitoring with no stall, so they have a separate, unmeasured cause.

**Proposed for the owner:** a level bound on the A/V offset, added alongside the existing spread bound (reconciliation §1.5).
