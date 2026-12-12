# P1: broadcast reliability after the Dec 7 9:46 PM set (diagnosis, fix and evidence)

**Status: not closed.** The cause is found in the repository history and reproduced offline with the real
stream program. It is **not yet confirmed from the Jetson for Dec 7**: no production evidence has been read
(no device access from this environment). Nothing was deployed or restarted. No camera, preset,
calibration, light, alarm or setting was touched. Passing tests and an offline bench do not show that the
physical broadcast works; only the endurance test in `docs/runbooks/BROADCAST_RELIABILITY.md` §4 can.

## 1. What was reported

- **Dec 7, from 9:46 PM ET, during a live set:** choppy audio and buffering on Twitch. The automated
  camera movement was interesting and is to be kept.
- **Dec 6 (owner's read-only observations, Issue #10):**
  - 29.54 reported FPS at 10:20 PM;
  - three 20-second "no new video" watchdog recoveries, at 16:21, 18:59 and 20:05;
  - tee slave #0 EOF lines after two of them;
  - 46–48 % CPU idle, about 4.6 GiB RAM free, no swap traffic.
- **Owner on Dec 6:** the installed `box2_stream.py` matches `ab97b31`
  (`d60f75064bd469dd49b92440bf2a2993808673e9cce6d91b861875f2af99cab1`).
- **Owner, this request:** these audio and buffering problems had been addressed during Antigravity's
  development.

## 2. Antigravity's last known-good broadcast configuration

Antigravity's working records (`~/.gemini/antigravity` on the owner's Mac) are not reachable from here;
`BROADCAST_RELIABILITY.md` §2a says how to compare them. The repository history is reachable, and it is
enough to date the change.

| Revision | Date | What it did to delivery | Render pacing | Audio path |
|---|---|---|---|---|
| `da62a33` | Nov 17 | "resolve Twitch buffering with 10->30 FPS real-time sync": input declared at the camera's real 10 fps, output `-r 30` | blocking `cap.read()`: one rendered frame per camera frame | from the camera stream (`-map 0:a:0?`) |
| `cb1b697` | Nov 18 | "prevent Twitch stream drops": last-frame holding buffer, camera reconnect, NVR keep-alive, FFmpeg reconnect flags | blocking `cap.read()`, then `sleep(interval − elapsed)`. The read waits for the camera, so the sleep is about 0 and the **camera's clock** sets the pace | from the camera stream |
| `3bf7146` | Nov 26 | "marathon stream mode, auto-ducking show audio mixer…" (+1425 lines) | non-blocking `cam_reader.get_frame()` (latest frame only) plus `sleep(interval − elapsed)`: the loop **times itself** | separate `BroadcastAudioMixer`: s16le 48 kHz pipe on a wall-clock schedule, 5-chunk (250 ms) microphone queue |
| `41a3122` | Nov 28 | last Antigravity commit; recorded as deployed at takeover | as `3bf7146` | as `3bf7146` |
| `ab97b31` | Dec 5 | M1 + M2 + M5; deployed (script hash verified by the owner) | as `3bf7146` | as `3bf7146` |

**Method:**

```bash
git log --all -i --grep='buffer\|choppy\|audio\|drift\|pacing\|real-time'
git log -S'sleep_needed' -- tools/jetson/box2_stream.py
git log -S'class PrimaryCameraReader' -- tools/jetson/box2_stream.py
git show <rev>:tools/jetson/box2_stream.py
```

The last command greps each revision for `self.cap.read()`, `cam_reader.get_frame()`,
`sleep_needed = frame_interval - elapsed`, `class BroadcastAudioMixer`, `'-map', '0:a:0?'` and the
encoder arguments.

**Finding.** The last known-good design is `cb1b697`:

- it was paced by the camera;
- it took its audio from the camera stream;
- after a slow frame, the frames the camera had buffered meanwhile were read at once, so no time was lost;
- sound and picture shared one clock.

`3bf7146` replaced both properties. That design is what has been deployed since; the regression is
Antigravity's own, made after its fix.

## 3. Comparison: known-good, deployed and development branch

| # | Item | `cb1b697` | `41a3122` | `ab97b31` (deployed) | branch | Disposition |
|---|---|---|---|---|---|---|
| C1 | encoder: x264 `veryfast`/`zerolatency`, output `-r 30`, AAC 128k | yes | yes | yes | yes | no regression |
| C2 | CBR (`-b:v`/`-maxrate`/`-bufsize`); keyframe interval `-g 60` | CBR yes; `-g` absent | yes | yes | yes | `-g 60` added by Antigravity on Nov 26 (2-second keyframes, which Twitch asks for); not a regression |
| C3 | outputs: tee, Twitch FLV first, ring second, only the ring `onfail=ignore` | single FLV | yes | yes | yes | unchanged since Antigravity added the ring |
| C4 | watchdog | 15 s | 20 s | 20 s | 20 s | unchanged since takeover |
| C5 | render pacing | camera-paced | self-timed, relative sleep | same | same | **regression (Nov 26)** |
| C6 | audio | camera stream | wall-clock mixer pipe | same | same | **regression (Nov 26)** |
| C7 | high-res ingest (4K decode, 1080p at 15 fps) | no | on by default | on only if room video is authorized when the stream starts | same as deployed | heavier render path in all three; whether it was active on Dec 7 is in the journal (`Authority: … 4K source probe skipped`) and in the VOD's resolution |
| C8 | other x264 encoders | none | none | only `run_dry_run` (offline) | same | the session recorder stream-copies (`box2_capture.py`: `-c:v copy`) |
| C9 | camera direction (`ShotDirector`, PTZ presets, calibration) | | | | not touched by this fix | preserved |

## 4. Mechanism, reproduced

**R1. Simulation.** `tools/jetson/tests/test_p1_frame_clock.py` uses a fake clock, so the results are
exact:

| Load | Deployed loop | Frame clock |
|---|---|---|
| a 1 ms oversleep per frame at 15 fps | **0.985** of real time: Dec 6's 29.54 of 30 fps | — |
| every tenth frame at 2.5 slots | **below 0.9** | stays within 2 frames of the wall clock over 3000 frames |
| a long stall | — | restarts its schedule; never a burst |

**R2. Offline bench of the real stream program.**

- **Tool:** `tools/m0/p1_av_bench.py`. It runs the real `box2_stream.py` from a given checkout in dry-run
  mode, writing to a local FLV instead of Twitch, with:
  - a synthetic 640×360 camera;
  - a synthetic real-time 1 kHz microphone tone at −12 dBFS;
  - optionally, a sleep added to some frames to stand in for a heavy frame (tracking, captions, a camera
    move).
- **Measures:** encoder speed from FFmpeg's own `out_time`, microphone chunks discarded, and gaps in the
  output audio (10 ms windows below −45 dBFS inside the tone).
- **Machine:** a 4-core x86 cloud sandbox with Python 3.13.18 and FFmpeg 6.1.1. Not the Jetson.

| Run | Checkout | Load | Speed | Output fps | Behind after the run | Mic chunks discarded | Output audio gaps | Frame clock |
|---|---|---|---|---|---|---|---|---|
| deployed-base | `ab97b31` | none, 225 s | 0.9992 | 29.98 | 0.18 s | 0 | 0 | — |
| fixed-base | `ab97b31` + P1 | none, 225 s | 0.9988 | 29.96 | 0.27 s | 0 | 0 | 2400 rendered, 0 repeated, 0 resets |
| deployed-heavy | `ab97b31` | +150 ms every 10th frame, 285 s | **0.9379** | 28.14 | **17.7 s** | **181** | **31** | — |
| fixed-heavy | `ab97b31` + P1 | same | **0.9997** | 29.99 | **0.09 s** | **0** | **0** | 2999 rendered, 299 overruns (worst 190 ms), 0 repeated, 0 resets |
| fixed-heavy-final | hotfix `5e74895` (with the watchdog and render diagnostics) | +150 ms every 10th frame, 285 s | 0.9994 (`speed_60s` reported 1.0038) | 29.98 | 0.18 s | 0 | 0 | 299 overruns, 0 repeated, 0 resets; `audio_health` all 0, A/V offset 0 → 0 ms |
| deployed-repeat | `ab97b31` | +250 ms every 5th frame, 110 s | **0.7533** | 22.6 | **27.2 s** | **377** | **11** | — |
| fixed-repeat | hotfix `5e74895` | same | **0.9997** | 29.99 | **0.03 s** | **0** | **0** | 999 rendered, 199 repeated, 0 resets; `audio_health` all 0 |

**Reading.**

- Without extra load, the deployed program keeps time on this machine. Its sleep overshoot here is under
  0.1 ms; the Jetson's measured 29.54 fps implies about 1 ms.
- With slow frames, the deployed program falls behind real time and throws microphone audio away. That
  reproduces both reported symptoms from one cause.
- The fixed program keeps time under the same load, with no microphone audio lost.
  - Here every slow frame overran by less than one slot, so the clock caught up by rendering the next
    frames without sleeping, and no picture had to be repeated.
  - Repeats start only when a frame overruns by a whole slot or more. The CI bench test
    (`BenchToolTests`, +250 ms every 5th frame) checks that path.
- The deployed run's 31 gaps add up to 1.39 s of silence in about 4.7 minutes of audio
  (`gap_windows_10ms` 139).
- **The new counters.** They stay at 0 when delivery is healthy (microphone discards, underruns, mixer
  resyncs, write stalls, A/V offset), so criterion A3 does not fail without cause.
- **`speed_60s` accuracy.** It is within about 0.5 % of the measured speed (1.0038 against 0.9994). That is
  enough to tell real time from Dec 6's 0.985. Use the whole-run deficit (criterion A2) for anything finer.
- **Heavy load.** At +250 ms every 5th frame, 20 % of the pictures are repeats. The broadcast keeps time,
  but motion is less smooth, and criterion A4 (≤ 5 %) would flag it.

**Command:**

```bash
bash run_bench.sh
```

It runs `p1_av_bench.py --checkout <worktree> --seconds 240|300 --warmup 15 [--heavy-every 10 --heavy-ms 150] --json <file>`.

## 5. The fix

There is one file, `tools/jetson/box2_stream.py`, the same in the hotfix and on the branch.

**What it changes:**

1. **`FrameClock`.** Each frame has an absolute deadline `t0 + n × interval`, so the encoder stays on the
   wall clock:
   - after a slow frame, the next frames are rendered without waiting until the schedule is met;
   - if a whole slot or more is owed, the last picture is written again, at most 4 times per frame;
   - more than 1 s behind, it restarts its schedule rather than burst, because the audio mixer skips such
     a stall too.
2. **Delivery counters in `status.json`:**
   - `frame_clock`: rendered, repeated, resets, overruns, worst render time;
   - `audio_health`: microphone chunks discarded, underruns, mixer resyncs, write stalls, samples
     written, and the A/V writer offset;
   - `speed_60s`: media seconds per wall second over the last 60 s, from every FFmpeg progress line;
   - `render`: fps, output size, high-res ingest.
3. **The watchdog's journal line** now names the side that stopped:
   - `encoder input blocked N s: FFmpeg is not reading` points to the output or the encoder;
   - `renderer wrote no frame for N s` means the renderer hung.

**What it does not change:**

- the encoder command, bitrate or output order;
- the reader thread and its reconnect resilience;
- the mixer's design;
- camera direction, presets and calibration;
- privacy gates, consent, configuration and stored state.

**Not addressed:** the 20-second watchdog restarts (Dec 6) are a separate failure class. One write that
blocks on FFmpeg's output stalls both outputs. Independent output recovery is M3, separately reviewed. The
new journal line is the evidence that work needs.

## 6. Checks

| # | Claim | Method | Evidence | Disposition |
|---|---|---|---|---|
| K1 | The regression is Antigravity's Nov 26 change (`3bf7146`); the deployed and branch code share it | `git log -S`, `git show <rev>:tools/jetson/box2_stream.py` (section 2) | table in section 2 | PASS (history) |
| K2 | Encoder command, output order and watchdog are unchanged since the fix | grep of each revision (section 3) | C1–C4 | PASS (code) |
| K3 | The deployed loop loses time under per-frame load and throws microphone audio away | `p1_av_bench.py`, deployed-heavy and deployed-repeat | 0.9379, 181 chunks, 31 gaps; 0.7533, 377 chunks, 11 gaps | PASS (reproduced offline) |
| K4 | The fix keeps real time and the audio intact under the same load | `p1_av_bench.py`, fixed-heavy, fixed-heavy-final and fixed-repeat | 0.9997, 0.9994, 0.9997; 0 chunks and 0 gaps in all three | PASS (offline) |
| K5 | The fix changes nothing without load | deployed-base vs fixed-base | 0.9992 vs 0.9988, both within measurement error | PASS (offline) |
| K6 | Frame-clock rules: no repeats on time, bounded repeats, reset after 1 s, the 0.985 case | `test_p1_frame_clock.py` (fake clock) | in the suite results below | PASS |
| K7 | The mixer counts discarded microphone chunks | `MixerCounterTests` (12 chunks into a 5-chunk queue → 7) | in the suite results below | PASS |
| K8 | The watchdog names the stalled side | `test_watchdog_names_the_stalled_side` | in the suite results below | PASS (unit); the real stall is NOT RUN |
| K9 | Capture: read-only, redacted, valid JSON, private material never packed | `test_p1_tools.py` `CaptureTests` (file hashes before and after; secrets, address, names, caption text searched in the archive) | in the suite results below | PASS |
| K10 | Media analysis finds a 100 ms hole and a 1 s freeze in a real recording | `MediaAnalysisTests` (FFmpeg-made file) | in the suite results below | PASS |
| K11 | Endurance judge: PASS, FAIL and INCOMPLETE as specified; a slow 0.9995 drift fails | `EnduranceJudgeTests` | in the suite results below | PASS |
| K12 | Hotfix and branch carry the same change; the bundle installs as the runbook says | `diff` of the changed lines of both diffs; `git bundle verify`; the runbook's fetch and `worktree add` on a fresh clone | identical; `log -3` prints `5e74895`, `c74ccbb`, `ab97b31` | PASS |
| K13 | Full suites | `python3 tools/ci/run_tests.py` on the branch and on the hotfix commit `5e74895` | branch: 731 tests, 0 failures, 0 errors, 0 skips (6 min 3 s); hotfix: 317 tests, 0 failures, 0 errors, 0 skips (3 min 36 s); the 10 P1 tests also run by name on the hotfix. GitHub Actions "BOX2 Python tests" on `8fd52c2`: run 48152328749, 731 tests, 0 failures, 0 skips. (The checkpoint `2f39775`, run 48147529586, failed on the two test errors fixed in `8fd52c2`.) | PASS |
| K14 | Camera direction unchanged | the diff touches no `ShotDirector`, PTZ, preset or calibration code | `git diff --stat`: only the render loop, mixer counters and status fields | PASS (code); on the real camera NOT RUN |
| K15 | Physical broadcast reliability | five-hour endurance test | — | **BLOCKED** (separate approval) |

**Bug found and fixed while testing.** The capture's video-gap analysis dropped every timestamp, because
FFmpeg 6's ffprobe ends each csv line with a comma. On the Jetson it would have reported nothing.
`parse_pts` now accepts both forms, and a test covers it.

## 7. Production evidence: not run (owner-run, read-only)

| # | What | Answers | Disposition |
|---|---|---|---|
| P1 | `p1_broadcast_capture.py --copy-media --copy-private` | Dec 7 journal: watchdog restarts and the 4K probe line during the set; integrity records (`mic_queue_full_fraction`); live speed now; surviving local media | **NOT RUN** (no device access) |
| P2 | Twitch VOD of Dec 7, downloaded, then `p1_broadcast_capture.py analyse` | dropouts and timestamp gaps as viewers received them; resolution (high-res ingest) | **NOT RUN** (owner; expires about Dec 14) |
| P3 | NVR recording 9:40–10:15 PM (`nvr-list`/`nvr-download` or the Reolink app) | preservation of the set; the room's own audio for comparison | **NOT RUN** (owner; the NVR commands are untested against this NVR) |
| P4 | Local ring for Dec 7 | — | **BLOCKED**: the ring holds 12 h (2880 × 15 s); the set has very likely been overwritten. Only clips saved from it survive (`box2-stream clips`). |
| P5 | Baseline: `p1_endurance_monitor.py --hours 1` on today's code | the deployed program's real speed on the Jetson | **NOT RUN** (owner, read-only) |
| P6 | Fix install (`docs/hotfix/p1/`) | — | **NOT RUN**: approved by the owner on 2026-12-08 (exactly `5e74895`, outside 9 PM–2 AM); owner-run with `docs/runbooks/P1_INSTALL_DAY.md`; no device access here |
| P7 | Five-hour endurance test, all criteria (`BROADCAST_RELIABILITY.md` §3) | production acceptance | **NOT RUN**: owner-run after the install and the smoke test (section 9) |

**What would refute the diagnosis for Dec 7:** a speed of 0.99 or more during the set with no microphone
queue overflow. Then look downstream: dropouts in the VOD but not in local media point to the uplink or
Twitch ingest, and Twitch Inspector shows it.

## 8. Limits

- The bench runs on x86, not the Jetson. The added frame cost stands in for tracking, captions and camera
  moves; it is not a measured Jetson frame time. The Jetson's real per-frame cost comes from `frame_clock`
  after install, or from the baseline monitor before it.
- `av_drift_ms` in the deployed integrity records is not a drift: it is `(queue length − 2) × 50`. 150
  means the 5-chunk microphone queue was full.
- Repeated frames make motion less smooth when the renderer is slow. The fix keeps the broadcast on time
  and the audio intact. It does not make the Jetson faster. If repeats exceed 5 % on the Jetson, lowering
  the per-frame load is an owner decision.

## 9. Install-day preparation (owner approval of 2026-12-08)

The owner approved installing exactly `5e74895`, which carries the Issue #14 fix, outside the 9 PM–2 AM
window. The approval comes with these requirements:

- preserve the evidence first;
- verify the deployed hashes;
- run a pre-show smoke test, then the five-hour endurance test;
- track repeated frames as well as the other measures;
- keep the repaired pacing apart from the unresolved watchdog stalls.

No computer folder is attached to this session (`list_computer_folders` returned none), so nothing here ran
on the Jetson. The hotfix itself is unchanged: same bundle, same commit, same file hashes.

What was added on the branch, all owner-run and read-only:

- `docs/runbooks/P1_INSTALL_DAY.md`: exact commands for these steps:
  - the time guard;
  - preservation;
  - staging;
  - install without `--restart`;
  - verifying the files;
  - the restart;
  - status;
  - the smoke test;
  - the endurance test;
  - acceptance;
  - rollback.
- `docs/hotfix/p1/expected-before-ab97b31.sha256` (34 files) and `expected-after-5e74895.sha256` (35
  files, `box2_showstart.py` added).
- `p1_endurance_monitor.py`:
  - `status` and `smoke` commands;
  - per-minute new-picture fraction;
  - repeated and frozen pictures in the recording's camera area;
  - CPU, memory, GPU and clock of the service and its FFmpeg children;
  - watchdog stalls classified by cause, in their own section;
  - counters followed across encoder restarts;
  - scheduled VOD rollovers allowed;
  - device-reported private-mode isolation;
  - an installed-revision check.
- `p1_broadcast_capture.py`: `picture_changes()` (centre-half crop, `mpdecimate` with strict thresholds,
  `freezedetect` 1 s), also in `analyse`, which the owner runs on the VOD.

| # | Check | Command or method | Evidence | Disposition |
|---|---|---|---|---|
| K16 | The manifests describe real installs | sandbox home: `install_service.sh` from `ab97b31`, then from `5e74895` (systemctl and loginctl stubbed, `USER=owner`), `sha256sum -c` each manifest | before: 34/34 OK on the `ab97b31` install; after: 35/35 OK; `INSTALLED_FROM.txt` line 1 names `5e748955…` | PASS (sandbox) |
| K17 | The runbook's commands work as written | the section 0, 2.3, 4 and 9 lines run verbatim in the sandbox (the restart goes to the stub) | guard: `OK: 1736` (17:36 New York) and 9 boundary values (0229 STOP, 0230 OK, 2029 OK, 2030 STOP …); archive of 48 entries; `config.json`, `ticker.json` and `jokes.json` OK after the install (owner edits kept); rollback: "ROLLED BACK: ALL OK", `box2_showstart.py` removed | PASS (sandbox); on the Jetson NOT RUN |
| K18 | Rollback restores the install record | the sandbox after `ROLLBACK.sh` | **Finding:** `ROLLBACK.sh` leaves `INSTALLED_FROM.txt` naming `5e74895`. The runbook now restores it from the 2.3 archive, and the sandbox then prints `ab97b31…`. The installer is unchanged: the hotfix is not modified | PASS (with the added step) |
| K19 | No other page undoes the fix | review of the runbooks | **Finding:** `SHOW_START.md` §3 installs `c74ccbb` on its own with `--restart`. Run after this install, it would remove the P1 fix. It is marked superseded | PASS |
| K20 | The preset record before and after is read-only | `BOX2_HOME=<sandbox> python3 tools/jetson/box2_stream.py camera-probe --json --out …`, with the production folder's file list, sizes and times compared before and after | unchanged; the probe then stopped because this container has no `ip` command (the Jetson does) | PASS (read-only); against the real NVR NOT RUN |
| K21 | The picture measurement on real FFmpeg files | `MediaAnalysisTests` and a 1080p bench in the scratch area | noisy live camera: 0.4 % repeats; camera at half the broadcast rate: 50 % repeats; a 2 s stop with perfect timestamps: 1 freeze of 2 s found while the timestamp check sees 0 gaps; a 1 s timestamp hole also counts as a 1 s freeze | PASS |
| K22 | **Limit found:** a still scene the encoder smooths reads as repeated | faint noise (`noise=alls=3`) at 320×180, x264 `ultrafast` at its default quality | 94 % "repeats" in a clip that had none | recorded: the recording-based checks are REVIEW, never FAIL, and the device counters decide |
| K23 | The judge keeps the problems apart | `EnduranceJudgeTests` (17 tests) | repeats at 10 pictures/s for 2 minutes: pacing PASS, repeats over the run PASS, worst minute **FAIL**; a watchdog restart: pacing and audio PASS, watchdog **FAIL** ("encoder input blocked"), continuity FAIL; a VOD rollover is not a restart; the microphone is judged only with room audio on air; memory growth, temperature and memory floor; the smoke test's private-mode isolation; a wrong revision fails | PASS (unit) |
| K24 | `status` and `smoke` are read-only and redacted | `test_smoke_and_status_commands`, `test_monitor_run_is_read_only_and_redacts_samples` | file hashes of the fake production folder unchanged; stream key, address and NVR password absent from the output; folder mode 700 | PASS (unit) |
| K25 | Full suite | `python3 tools/ci/run_tests.py` on the branch at `3d7b11a` | 742 tests, 0 failures, 0 errors, 0 skips (6 min 5 s). GitHub Actions "BOX2 Python tests" on `beea828`: run 48177740868, success; on `a63a17f`: run 48179725988, 742 tests, 0 failures, 0 skips | PASS |
| K26 | **Finding: intermittent bench test on the shared CI runner** | GitHub Actions runs 48153948574 (`ed0c179`, docs only) and 48178629951 (`3d7b11a`, before the change) | `test_real_stream_keeps_real_time_with_slow_frames` asserted 0 output gaps; both times the runner produced the same signature: one microphone underrun (the synthetic microphone thread late by one chunk) leaving one short gap, with speed 0.99, 0 resets and **0 microphone chunks discarded**. The P1 failure is discarding: the deployed loop discarded 181–377 chunks and left 11–31 gaps. The branch's test now asserts 0 discarded chunks and at most one gap of at most 60 ms. The hotfix's own copy of the test keeps the stricter form; tests are not installed | PASS after the change (10 P1 tests by name) |
| P8 | Install of `5e74895`, files verified | `P1_INSTALL_DAY.md` §1–5 | — | **NOT RUN** (owner; approved) |
| P9 | Pre-show smoke test (automated and seven manual checks) | `P1_INSTALL_DAY.md` §6 | — | **NOT RUN** (owner) |
| P10 | Five-hour endurance test | `P1_INSTALL_DAY.md` §7–8 | — | **NOT RUN** (owner) |
| P11 | Issue #11 next work (terminal controls, continuous stage light, private overtime) | — | — | **BLOCKED**: it starts only after physical acceptance |

**Limits that remain:**

- **The 20-second watchdog class is unresolved.** The hotfix names the stalled side (renderer or FFmpeg
  input). Independent output recovery (M3) is the fix, and it is not in the hotfix.
- **The device does not report the camera's own picture rate.** A camera that delivers fewer pictures than
  the broadcast rate shows only in the recording and VOD measurements, which are heuristic (K22).
- **The monitor is the device's view.** Viewer experience needs the phone checks, the VOD analysis and Twitch
  Inspector.
- **The NVR export commands and `camera-probe` have not run against this NVR.** The Reolink app is the
  fallback for both.
- **Passing tests and sandbox rehearsals are not evidence of physical broadcast operation.**


## 10. Deployment-assurance review before the physical install (2026-12-09)

The owner asked for one more review before the install:

- every install, verification and rollback command must fail closed;
- CI test tolerances must be kept apart from the venue's acceptance criteria, with the original stricter
  criteria kept here;
- the cost of the endurance instrumentation on the Jetson must be measured, with light monitoring kept
  apart from expensive recording analysis;
- every rollback must respect the operational window, the installation record included;
- there must be a read-only diagnostic to run first;
- the install must be a sequence of checkpoints.

**What is unchanged:**

- the hotfix: commit `5e748955…`, bundle SHA-256 `200b10de…`, and both manifests;
- camera direction, presets and calibration;
- production configuration;
- the authorization boundaries.

No computer folder is attached, so nothing here ran on the Jetson. Section 9's shell lines (K17, K18) are
replaced by `tools/deploy/p1_install.py` and the checkpoint runbook. Its rows stay as the record of what
was checked then.

### 10a. The original strict criteria, kept

These are the criteria the fix was first held to. Nothing below relaxes them for the venue:

- **The original bench criterion (K4, 2026-12-08).** Under the per-frame load that broke the deployed loop,
  the fix keeps speed ≥ 0.999 with **0 discarded microphone chunks and 0 output gaps**, in all three runs.
  The hotfix's own copy of the bench test still asserts `gap_runs == 0`
  (`git show 5e74895:tools/jetson/tests/test_p1_frame_clock.py`, line 226).
- **The CI tolerance (branch only, `a63a17f`; K26).** The branch's copy of that test allows one gap run of
  at most 6 × 10 ms windows, and still 0 discarded chunks. It exists because the shared GitHub runner
  delays the *synthetic* microphone thread by one chunk at random. It is a test allowance and is not a
  venue criterion.
- **The production criterion (`BROADCAST_RELIABILITY.md` §3, A3; `p1_endurance_monitor.py`
  `mic_in_sets`).** During sets (a performer framed, room audio on air), the device must report:
  - 0 discarded microphone chunks;
  - 0 underruns;
  - 0 microphone interruptions.

  Every event is listed with its UTC time. Over the whole night the 0.1 % limits apply. In the VOD (B2)
  there may be no dropout during a set. When no set was sampled, the check reads NOT MEASURED, never PASS.

### 10b. Checks

| # | Check | Command or method | Evidence | Disposition |
|---|---|---|---|---|
| K27 | CI tolerance and production criteria are separate, and the strict ones are kept | the branch test (lines 231–233) against the `5e74895` copy (line 226); `BROADCAST_RELIABILITY.md` §3; `ProductionStandardAndOverheadTests.test_no_microphone_event_is_accepted_during_a_set` | **Branch test:** at most 1 gap, at most 60 ms, and 0 discarded chunks. **Hotfix copy:** 0 gaps. **Venue standard:** 0 discarded chunks, 0 underruns and 0 interruptions during sets. **Unit test:** one dropped chunk, one underrun or one interruption during a set each gives FAIL. Outside sets the same events stay within 0.1 %; with no set sampled the night reads NOT MEASURED | PASS (documents and unit); on the venue microphone NOT RUN |
| K28 | **Findings: the earlier runbook's shell lines could pass when they should fail** | the section 9 lines re-run on scratch files (`sha256sum`, `tee`, `tar`) | See the list below this table (F1–F7) | FOUND; closed by K29–K32 |
| K29 | The install tool fails closed | `tools/deploy/tests/test_p1_install.py`, 15 tests. Each test uses a real git repository, a real bundle and a real installer, built from the branch's `install_service.sh` with the file lists replaced. systemd, the clock and the broadcast are stand-ins | **Manifest:** a wrong hash, a malformed line, an empty file, a duplicate or a short list each gives FAIL. **Stage:** exit 1 or 2, or no `No FAIL.`, gives FAIL. **Install:** a preflight failure undoes the install, restores the metadata and restarts nothing. **Order and settings:** steps out of order are refused, and so is a step after the settings changed since preserve. **Restart:** a failed restart is reported, not rolled back. **Rollback:** it uses only a verified source; without one it touches nothing. **Constants:** they equal the real manifests and the 5e74895 installer's file lists | PASS (unit) |
| K30 | The read-only diagnostic writes nothing | `test_diagnose_is_read_only_and_reports_readiness`: type, mode, modification time and hash of every path under the fake home, the tools clone and the product repository, before and after. `status.json` is left out, since the stand-in broadcast writes it | **Files:** unchanged. **Checkpoint record:** not created. **Results:** READY gives exit 0; NOT READY gives exit 1 and names its FAIL lines. It runs both preflights with `PYTHONDONTWRITEBYTECODE` | PASS (unit); on the Jetson NOT RUN |
| K31 | Every rollback respects the window, the install record included | **Unit:** `test_rollback_respects_the_window_including_metadata`, with the clock at 20:21, 21:00, 01:59, 02:29 and 02:30 New York. **Code:** the argument parser. **Docs:** a search of the runbooks for rollback lines | **Refused times:** 20:21 through 02:29, each with exit 2, the files and `INSTALLED_FROM.txt` unchanged, and nothing restarted. **02:30:** rollback PASS, production `ab97b31` again. `test_full_procedure_then_rollback_restores_files_and_metadata` checks that `INSTALLED_FROM.txt` is then byte-identical to the pre-install copy. **Override:** none exists; the only options are `--json` and `--presets-screenshot`. **Docs:** the earlier runbook's "run it without the guard" is gone; during the window the controls are `box2-stream private` or `off`. `SHOW_START.md`'s superseded `ROLLBACK.sh` line now points to the tool. **Not covered:** the installer's own `ROLLBACK.sh` stays in its backup folder without a guard, because the hotfix is not modified. The runbook says not to use it | PASS (unit, documents) |
| K32 | Install-day rehearsal with the real code (sandbox) | user `reh` (not root) in this container. **Real:** the `ab97b31` install, the hotfix bundle, `owner_stage_and_collect.py` and the `5e74895` installer. **Stand-ins:** systemctl, the broadcast and the clock (14:00 New York). **Dummy settings:** a sandbox-only `config.json` | **Setup:** diagnose READY (34/34; both preflights PASS); fetch-hotfix PASS (35/35, installer lists equal). **Preserve:** PASS, 45 files archived and read back. **Stage:** "No FAIL.", about 1 min 37 s. **Install:** every row of the table PASS: backup 34/34; installer preflight PASS (27 checks); owner files identical; not restarted. **Restart:** PASS, speed 1.000. **Rollback at 21:00:** refused, with files and `INSTALLED_FROM.txt` still `5e74895`. **Rollback at 14:00:** PASS: 34/34 OK; `box2_showstart.py` absent; `INSTALLED_FROM.txt` equal to the pre-install copy (`cmp`); replaced files kept. **Problems seen and their outcome, all correct:** the staging script refused to run as root; the leak scan FAILed on a dummy credential that matched an unrelated system word (dummy values changed); preserve FAILed without a preset record, and stage was then refused | PASS (sandbox); on the Jetson NOT RUN |
| K33 | Cost of the instrumentation, and where the expensive part runs | `ProductionStandardAndOverheadTests` and timings on this container (x86, 4 cores). The Jetson's cost is reported by the monitor itself (`monitor_overhead`) | See 10c | PASS (measured here); on the Jetson NOT RUN |
| K34 | Full suite | `python3 tools/ci/run_tests.py` on the branch with these changes | 762 tests, 0 failures, 0 errors, 0 skips (6 min 4 s); the GitHub Actions run for the commit is reported on Issue #10 | PASS |

**K28 findings in the section 9 shell lines.** These were the lines of the earlier runbook. None was run
on the Jetson.

- **F1.** The pattern ``sha256sum -c LIST | grep -v ': OK$' || echo "ALL OK"`` printed `ALL OK` for a
  **shortened** list: a list of 1 of 2 files passed. The list's own hash was never checked.
- **F2.** `owner_stage_and_collect.py … | tee stage.log` and `install_service.sh … | tee install.log` give
  `tee`'s exit status, 0, whatever the script returned. A refusal (exit 2) or a FAIL (exit 1) was visible
  only to a reader.
- **F3.** At `5e74895` the installer runs its preflight as `preflight || echo "preflight reported
  problems"` (`install_service.sh` line 221), so it exits 0 when its own preflight fails.
- **F4.** After the install line, `; grep …` ran even when the time guard had refused. It then read a log
  that this run had not written.
- **F5.** The metadata step had **no time guard**. It also had a fallback,
  `tar -xzf ARCHIVE … 2>/dev/null || mv INSTALLED_FROM.txt …`, which hid errors. With the archive missing,
  this left production **without** `INSTALLED_FROM.txt`, and nothing was reported.
- **F6.** The earlier runbook said to run the rollback line *without* the guard if the broadcast failed
  during the show.
- **F7.** The restart check was `sleep 90 && is-active`. That proves the unit is active, not that it is
  live, on the new code, and in real time.

### 10c. Instrumentation cost (item 3)

**Before this review, the monitor decoded during the broadcast.** It decoded the newest 15-second ring
segment every 60 s in the smoke test and every 5 minutes in the endurance test. It used FFmpeg's default
threads, competing with the renderer and the encoder.

**What each part costs here (x86, 4 cores):**

| Work | Cost here | When it runs now |
|---|---|---|
| decoding one 15 s 1080p segment, FFmpeg default threads | 5.0 CPU-s in 2.3 s, about 2.1 cores busy | never during the show |
| the same with one thread (`-threads 1 -filter_threads 1`, `nice 19`) | 4.5 CPU-s in 4.5 s, about 1 core; same results | `analyse-ring`, from 2:30 AM; refused 8:30 PM–2:30 AM, and stops by itself when that window opens. Also the CP2a capture (`--low-impact` is the capture default) |
| one `status.json` sample | 0.021 ms | every 10 s |
| one system sample (`/proc`, thermal zones, the service's process tree) | about 3.4 ms | every 10 s; the systemd query for the service PID only every 5 minutes |
| ring listing (name, size, time of the newest closed segment; `scandir`, 2,880 files) | included in the line below | every 5 minutes |
| the whole live monitor, sampling 10 to 50 times denser than its defaults | 0.154 CPU-s in 60 s, about 0.26 % of one core | — (stress case) |

**Light monitoring and the expensive part are now separate:**

- **During the show (`run`, `smoke`):**
  - the device's own counters;
  - the journal;
  - `/proc`;
  - the ring listing.

  No decoding.
- **After the show (`analyse-ring`):** decoding of the recorded segments, at the lowest priority with one
  thread, while only the standby broadcast is running. It resumes where it stopped. It lists any segment
  the 12-hour ring has already overwritten as not analysed, never as passed.

**Limits of these figures:**

- They were measured on x86. The Orin Nano's cores are slower, so each figure will be larger there.
- The monitor reports its own CPU use on the Jetson as `monitor_overhead`. That is the figure to read.
- The recording checks are delayed until the morning, so a problem visible only in the recording is found
  after the show, not during it.

### 10d. Production evidence: still not run

| # | Step | Disposition |
|---|---|---|
| P12 | CP0 `p1_install.py diagnose` on the Jetson | **NOT RUN** (owner; read-only) |
| P13 | CP1 `fetch-hotfix` | **NOT RUN** (owner; no production change) |
| P14 | CP2 Dec 7 capture and the camera preset record | **NOT RUN** (owner; read-only; the VOD expires about Dec 14) |
| P15 | CP3 `preserve` | **NOT RUN** (owner; read-only for production) |
| P16 | CP4 `stage` | **NOT RUN** (owner; no production change) |
| P17 | CP5 `install` and CP6 `restart` | **NOT RUN** (owner; approved 2026-12-08, exactly `5e74895`, outside the window) |
| P18 | CP7 smoke test | **NOT RUN** (owner) |
| P19 | CP8 five-hour endurance test, with `monitor_overhead` on the Jetson | **NOT RUN** (owner; show night) |
| P20 | CP9 `analyse-ring`, presets after, VOD, Twitch Inspector | **NOT RUN** (owner) |
| P21 | Issue #11 | **BLOCKED**: it starts only after the owner reports physical acceptance |

P12–P20 replace P8–P10 (section 9), which pointed at the earlier runbook's sections.

## 11. Owner decision of 2026-12-09, and the state before physical validation

**The decision.** The owner accepted commit `9aee1cd` as the completed *software* deployment-assurance
checkpoint, on the validation evidence reported in section 10. That acceptance covers the software and
the procedure only. It is not physical acceptance: no row of section 10d has run.

**What the decision keeps:**

- **The hotfix.** `5e74895`, its bundle and its manifests are preserved unchanged, and so is all earlier
  evidence.
- **The schedule.** The Dec 8 deadlines (install by 7:30 PM New York) had passed when the decision was
  made, at about 8:10 PM. No install on Dec 8. The checkpoint schedule is not compressed, and no safeguard
  is bypassed.
- **What comes next.** Preparation for owner-executed CP0–CP9 in the next suitable operational window,
  which the owner chooses.
- **Priority one** is preserving the Dec 7 broadcast evidence before it expires or is overwritten.
- **The criteria stay strict.**
  - Physical acceptance uses the production criteria (`BROADCAST_RELIABILITY.md` §3; section 10a here).
  - The CI test's allowance of one microphone gap of 60 ms or less **does not transfer** to production
    acceptance.
- **Rollback.** Only the guarded `p1_install.py rollback` is used.
- **Issue #11** stays blocked. No new features and no broad refactoring.

**Residual hazards, kept and documented:**

| # | Hazard | Why it stays | Control |
|---|---|---|---|
| H1 | The 5e74895 installer's own `ROLLBACK.sh` in its backup folder has no time guard, does not verify its source and does not restore `INSTALLED_FROM.txt` | removing or changing it would modify the approved hotfix | `P1_INSTALL_DAY.md` R and "What stays limited": never use it; `SHOW_START.md`'s legacy line points to the guarded tool |
| H2 | The Dec 7 capture (`p1_broadcast_capture.py`, CP2a) has no time guard of its own; it decodes recordings at the lowest priority with one thread | no new features; it changes nothing in production | the runbooks limit it to outside 8:30 PM–2:30 AM and tell the owner to check the clock |
| H3 | The Twitch VOD of Dec 7 may expire before Dec 14: Twitch keeps past broadcasts 7 days by default (14 for Affiliates, 60 for Partners). The stream runs around the clock, so the past broadcast holding the set may have begun before Dec 7. Public descriptions of the policy do not say whether the days count from its start | outside this system | download it first (`P1_INSTALL_DAY.md`, "First, before the install day") |
| H4 | A remote NVR download goes up the venue's internet connection, which the broadcast shares | — | download on the venue's own network, or remotely only outside 8:30 PM–2:30 AM |

**The order of the next evidence.** Every item comes from the real Jetson, NVR and broadcast. Until then,
each stays **NOT RUN**.

1. Dec 7 Twitch VOD downloaded, privately: P2.
2. Dec 7 NVR footage downloaded: P3.
3. CP0 `diagnose` and CP2a capture on the Jetson, outside the window: P12, P14 and P1.
4. On a chosen install day: CP1, CP2b, CP3 and CP4 to CP7, then CP8 on a show night and CP9 the morning
   after: P13 and P15 to P20.
5. Physical acceptance reported by the owner. Only then is Issue #11 (P21) unblocked.

## 12. Physical validation on the Jetson, 2026-12-11 (owner-reported)

Every number in this section is the owner's report from the Jetson. The run folder
(`~/box2-p1-smoke-20261211T200701Z/`) stays on the Jetson and is not copied into the repository.

| Checkpoint | Result |
|---|---|
| CP0–CP6 | PASS. Hotfix `5e748955cfe61cf96d85abe5da11cd3367fa49af` installed and activated |
| CP7 automated smoke test | **FAIL** (see below) |
| Guarded rollback (`p1_install.py rollback`) | PASS at 3:39 PM EST: all 34 original files and their metadata verified. Production is again `ab97b31448896e100c8026aa7f90961a50d60d55` |
| CP8 (show night), CP9 (morning after) | NOT RUN (stopped at CP7, as the runbook requires) |
| Issue #14 automatic show-start proof | NOT RUN (still outstanding) |
| Manual checks of CP7 | incomplete |

**CP7, against the strict production criteria (no CI allowance):**

| Measure | Result | Limit | Disposition |
|---|---|---|---|
| A/V offset drift | 350 ms | 100 ms | FAIL |
| Microphone chunks discarded | 57 of 17,850 (0.319 %) | 0.1 % | FAIL |
| During sets (14.1 min) | 0 discarded, 1 underrun, 0 interruptions | 0 under the strict in-set rule | FAIL (the underrun) |
| Repeated frames | 5,957 of 11,957 (49.82 %) | 5 % | FAIL |
| New pictures, worst minute | 47.68 % (4.76 per second at a nominal 10) | — | FAIL (follows from the repeats) |
| New pictures, median | 4.99 per second | — | — |
| Worst render time | 388.5 ms | — | — |
| Watchdog, continuity, resources, device-side privacy | as reported | — | PASS |

**What the hotfix did and did not do.** The renderer finished only about half of its passes in time, and
the frame clock filled the rest with repeats. The hotfix was meant to keep the timing, not to make the
renderer faster. *(Corrected in §13: an earlier version said "11,957 frames in about 19.9 minutes is the
nominal 10 per second". The 19.9 minutes was worked out from the nominal rate, so the statement was
circular. Whether the broadcast stayed on the wall clock is not established from the reported numbers.)*

**The ~5 per second rate: what the code and the reported numbers settle** (read from `5e74895` and
`ab97b31` with `git show`; nothing was run on the Jetson):

| Candidate | Finding | Status |
|---|---|---|
| The measurement | "New pictures" is the renderer's own count of completed render-loop passes (`frame_clock.rendered`); repeats are `frame_clock.repeated`. The monitor divides the change in this counter by its own clock between samples, so ~5 per second is a measured rate of passes. The counter does not count distinct camera images, so it can only overstate novelty. *(Corrected in §13: the earlier remark that 6,000 + 5,957 "agree" with 10 per second rested on an inferred run length, and agreement between counters says nothing about the cause.)* | **Not the cause.** The rate of passes is measured |
| Scheduling (the frame clock) | It sleeps only when the loop is ahead, and writes repeats only when a whole slot is owed. It cannot lower the rate on its own. It does put each repeat's full-frame pipe write (2.7 MB at 720p) inside the same pass, and that write time is not measured separately | **Not excluded** as a contributor |
| Camera ingress | `get_frame()` returns the latest picture without waiting. A slow camera gives stale pictures in each pass, not fewer passes. Indirect cost is possible: the decoding thread shares the process and the CPU. The camera's own rate is not published (`frame_seq` is not in `status.json`) | **Not the direct cause; indirect effect not measured** |
| Renderer throughput | The loop averaged about 200 ms per pass (worst 388.5 ms) against a 100 ms slot. This is the immediate cause of the counter. Why the pass takes 200 ms is not established | **Immediate cause; underlying reason open** |

- **Comparison.** On Dec 6 at 10:20 PM, `ab97b31` on the same Jetson ran its loop at 98.5 % of its nominal
  rate: FFmpeg reported 29.54 of 30 fps. CP7 ran at about 50 %.
- **What the hotfix added to each pass:** the frame clock's arithmetic, the repeat writes when late, a
  copy of the audio counters, and the Issue #14 show-start check every 0.5 s. That check is a dictionary
  update and a time-zone lookup, with no file or network access. None of these adds drawing work.
- **What this suggests:** the difference is more likely in the conditions (render path, view, concurrent
  work, CPU clock) than in new per-pass work. **This is not established.**
- **The rate barely varied:** an average of 5.03, a median of 4.99 and a worst minute of 4.76. That argues
  against work done only during sets, but only if the minutes outside sets showed a different view; the
  report does not say.
- **The audio failures (A/V drift, discards outside sets) may share the cause.** This is not established.

**Hypotheses, and what separates them** (all from the existing run folder; no new physical test):

| Hypothesis | Predicts |
|---|---|
| Work done only in the stage view (face detection on fresh pictures, shot director, crop, overlays) | stage passes per second well below standby or privacy passes per second |
| A shared cost or contention (lower CPU clock, the Python interpreter lock shared with the decoding, mixer and caption threads, the monitor, the capture, the 60-minute clip) | a similar rate in every view; `box2_cpu_pct` near 100 (one core), or a low `cpu_clock_ratio`; dips in the minutes when other work ran |
| Encoder back-pressure (frame writes waiting on FFmpeg) | `ffmpeg_cpu_pct` high; `box2_cpu_pct` well below 100 while the loop is slow |
| A different render path from Dec 6 | `render` (fps, size, `high_res_ingest`) differs from the Dec 6 settings |

- **The tool:** `tools/m0/p1_rate_breakdown.py` prints the rate per mode and view, the machine's medians
  and a minute-by-minute line from the run folder. It writes nothing, and its tests check that.
- **Next evidence:** the owner runs it on the Jetson at a convenient time, read-only, outside
  8:30 PM–2:30 AM. Not required on Dec 11.

**Correction to the CP7 instructions.**
- **The problem:** `box2-stream clip 60 smoke-clap` extracted about 60 minutes, not 60 seconds. A bare
  number means minutes (`parse_duration_seconds` in production: "bare number defaults to minutes").
- **The fix:** `P1_INSTALL_DAY.md` and the monitor's manual checklist now say `clip 60s smoke-clap`.
- **Production is unchanged.** The clip is a stream copy (`-c copy`) of the ring buffer, so it was disk
  work, not encoding.

**State after Dec 11:** production `ab97b31`; hotfix `5e74895` unchanged in the repository; residual
hazards H1–H4 unresolved; Issue #11 blocked. Renderer integration of any new work stays gated on P1
acceptance.

## 13. Review of 2026-12-12: feedback-loop question, correction, remaining work

**Owner decisions (Dec 12):**
- **Engine checkpoint accepted** (`486d649`, `51d6f36`, on the offline evidence). `ede0cbe` is preserved.
- **The shared program clock gives the intended picture,** not proof of simultaneous presentation. The
  physical Issue #18 sync criteria stay, and transport and display delay must be accounted for.
- **The Apple TV is a replaceable display peripheral.** The adapter interface stays independent of
  AirPlay. A native tvOS client is a longer-term option alongside direct image delivery and an iPad
  client.
- **P1 diagnosis comes first,** from the existing Dec 11 smoke-test evidence.
- **The engine stays independent of P1 remediation.**
- **Not authorized:** renderer integration, installation, network changes, restarts, and owner-run
  physical tests on Dec 12.

### 13a. Correction to §12 and the Issue #10 comment of Dec 11

**The run length was inferred.** "11,957 frames in about 19.9 minutes" divided the frame count by the
nominal 10 per second, so it could not show that the broadcast kept the nominal rate.

**The microphone total can't be used as a clock either:**
- 17,850 chunks of 50 ms is 14.9 minutes, but the monitor counts chunks only while room audio is on air.
- The frame total covers every live minute.
- So the two totals don't fix the run's length.

**Counter agreement is not evidence of the cause.** When the loop is late, the frame clock adds repeats
until the schedule is met. A total near the nominal rate is therefore partly built in.

**What stands:** about 5 completed passes per second, measured by the monitor against its own clock.

**Fix:** `p1_rate_breakdown.py` now prints the live time measured by the monitor, the frames actually
sent per second, and FFmpeg's speed from its own output clock (`out_time`), which is an independent
source.

### 13b. Do repeat writes and encoder back-pressure feed each other?

**What each pass does** (from the `5e74895` code; nothing run on the Jetson):
1. render;
2. `tobytes()`;
3. one pipe write;
4. `after_frame(render_s)` decides the repeats;
5. the repeats are written straight away;
6. sleep, only if ahead.

**Write time is mostly invisible:**
- `render_s` ends after the first write.
- So `overruns` and `worst_render_ms` never include time spent in repeat writes.
- No per-write time is recorded anywhere.

**A simple model.** Say each write takes *W* seconds and each render takes *R*. While behind, the loop
sends the nominal *N* frames per second, so it completes r = (1 − N·W) / R passes per second.
- **What this means:** repeat writes take time away from rendering. *W* = 3 ms costs about 3 % of
  passes, and *W* = 30 ms about 30 %.
- **When it stays bounded:** each repeat moves the schedule one slot (100 ms). If a write takes less
  than a slot, a repeat reduces lateness.
- **When it becomes a loop:** only if *W* grows as repeats grow. If a write takes a slot or more, the
  clock cannot catch up and resets after 1 s.

**When would writes wait for the encoder?**
- Production starts FFmpeg with two inputs and `-thread_queue_size 256` on the video pipe.
- A separate input thread then queues up to 256 frames, about 25 s at 10 per second.
- So a write waits only for its copy through the pipe, unless the encoder is about 25 s behind.
- Back-pressure would therefore show first as FFmpeg's speed below 1.0 and a growing media deficit.
  Blocked writes and frame-clock resets would come much later.
- **Not verified:** this follows FFmpeg's documented option. The Jetson's FFmpeg version is not in the
  P1 run folder (`m0_capture.py` records it).

**What FFmpeg is asked to do:**
- While the loop is behind, FFmpeg receives the nominal number of frames, repeats included. That is
  the same load as a healthy run.
- On Dec 6, FFmpeg's own report shows `ab97b31` delivering 98.5 % of its nominal rate, so FFmpeg was
  then also receiving about its nominal number of frames per second.
- So repeats don't give FFmpeg more input than a healthy run at the same nominal rate, and FFmpeg's
  input load alone doesn't explain the difference between Dec 6 and Dec 11. Whether the nominal rate or
  the frame size differed between the two nights is open (§12). Contention for the CPU is still possible.

**What the existing evidence can settle** (`p1_rate_breakdown.py`, read-only):

| Question | Read | Supports back-pressure / a loop | Against |
|---|---|---|---|
| Did the encoder keep up? | FFmpeg speed (whole run, per view, per minute), resets | speed below 1.0, or resets | speed ≈ 1.0 and 0 resets |
| Were frames delivered on schedule? | frames sent per second (monitor clock) | below nominal | ≈ nominal |
| Is the time lost inside the timed part of the pass? | passes over a slot, as a % of passes | — | near 100 %: the render (or the first write) itself is slow |
| Shared or view-specific cost? | rate per view | — | — |
| CPU contention with FFmpeg? | FFmpeg CPU against the rate, per minute | they rise and fall together (correlation only) | no relation |

**What these numbers cannot settle:**
- **The split inside a pass.** If the passes over a slot are well below 100 % while passes average
  about 200 ms, the time is going either into repeat writes or into a few very slow passes, and the
  counters can't tell which.
- **Ways to decide it** (each needs its own decision):
  - **An offline bench:** replays the same write path against FFmpeg with the production options. On
    x86 it shows whether the mechanism exists, not how big it is on the Jetson.
  - **A diagnostic build:** times each render and each write. That is a production change: separate
    approval, installed outside the show window.

**The A/V offset (350 ms):**
- `av_writer_offset_ms` compares the audio the mixer wrote with the frames the renderer wrote. Both are
  writer-side counts, not what FFmpeg encoded.
- A 350 ms spread can come from:
  - frame-clock resets;
  - mixer resyncs (each skips 250 ms or more);
  - the mixer falling behind.
- The tool prints resyncs, resets and the offset range. **Not established.**

### 13c. Remaining work

| # | Work | Who | Gate | Status |
|---|---|---|---|---|
| 1 | Run `p1_rate_breakdown.py` on `~/box2-p1-smoke-20261211T200701Z` and post the output to Issue #10 | owner, read-only | outside 8:30 PM–2:30 AM; not on Dec 12 | NOT RUN |
| 2 | Read the Dec 11 `report.md` pacing lines (speed, media deficit, frame-clock resets, mixer resyncs) | owner, read-only | with #1 | NOT RUN |
| 3 | Decide on the cause from #1–#2. If unsettled, choose the offline write-path bench or a diagnostic build | developer, then owner decision | after #1–#2 | NOT RUN |
| 4 | A revised P1 fix, then CP0–CP9 again (CP8 on a show night, CP9 the morning after) | owner-run | owner approval; checkpoint procedure | NOT RUN |
| 5 | Issue #14 automatic 9 PM show-start proof | owner-run, in CP8 | after #4 | NOT RUN |
| 6 | Dec 7 Twitch VOD (H3: may expire around Dec 14), if not yet downloaded | owner | as soon as possible | UNKNOWN |
| 7 | Engine: renderer integration (side-by-side, acknowledgements), commands and console buttons | developer | P1 acceptance, then separate approval | BLOCKED |
| 8 | Stage display: choose an endpoint (direct image push bench test, iPad client, HDMI screen, native tvOS client in the longer term) | owner decision, then developer | network or console changes need approval | NOT RUN |
| 9 | Physical sync criteria: stage-display sync, encoder composition sync, Twitch latency | owner-run rehearsal with test cards | after #7 and #8 | NOT RUN |
| 10 | Voice cues (Issue #18 Phase 3) | developer | separate approval | NOT STARTED |
| 11 | Issue #11 | — | P1 physical acceptance | BLOCKED |

**Hazards H1–H4** remain unresolved, as in §11.
