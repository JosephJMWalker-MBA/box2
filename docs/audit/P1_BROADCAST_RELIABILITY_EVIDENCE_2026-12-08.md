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
git log -S'sleep_needed' -S'class PrimaryCameraReader'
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
| fixed-heavy | `ab97b31` + P1 | same | FIXED_HEAVY_SPEED | FIXED_HEAVY_FPS | FIXED_HEAVY_BEHIND | FIXED_HEAVY_DROPS | FIXED_HEAVY_GAPS | FIXED_HEAVY_FC |

**Reading.**

- Without extra load, the deployed program keeps time on this machine. Its sleep overshoot here is under
  0.1 ms; the Jetson's measured 29.54 fps implies about 1 ms.
- With slow frames, the deployed program falls behind real time and throws microphone audio away. That
  reproduces both reported symptoms from one cause.
- The fixed program keeps time under the same load, repeating the last picture after a slow frame.

**Command:**

```bash
bash run_bench.sh
```

It runs `p1_av_bench.py --checkout <worktree> --seconds 240|300 --warmup 15 [--heavy-every 10 --heavy-ms 150] --json <file>`.

## 5. The fix

There is one file, `tools/jetson/box2_stream.py`, the same in the hotfix and on the branch.

**What it changes:**

1. **`FrameClock`.** Each frame has an absolute deadline `t0 + n × interval`. After a slow frame it writes
   the last picture again, at most 4 times per frame, so the encoder stays on the wall clock. If it is
   more than 1 s behind, it restarts its schedule rather than burst; the audio mixer skips such a stall
   too.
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

TESTS_TABLE

## 7. Production evidence: not run (owner-run, read-only)

| # | What | Answers | Disposition |
|---|---|---|---|
| P1 | `p1_broadcast_capture.py --copy-media --copy-private` | Dec 7 journal: watchdog restarts and the 4K probe line during the set; integrity records (`mic_queue_full_fraction`); live speed now; surviving local media | **NOT RUN** (no device access) |
| P2 | Twitch VOD of Dec 7, downloaded, then `p1_broadcast_capture.py analyse` | dropouts and timestamp gaps as viewers received them; resolution (high-res ingest) | **NOT RUN** (owner; expires about Dec 14) |
| P3 | NVR recording 9:40–10:15 PM (`nvr-list`/`nvr-download` or the Reolink app) | preservation of the set; the room's own audio for comparison | **NOT RUN** (owner; the NVR commands are untested against this NVR) |
| P4 | Local ring for Dec 7 | — | **BLOCKED**: the ring holds 12 h (2880 × 15 s); the set has very likely been overwritten. Only clips saved from it survive (`box2-stream clips`). |
| P5 | Baseline: `p1_endurance_monitor.py --hours 1` on today's code | the deployed program's real speed on the Jetson | **NOT RUN** (owner, read-only) |
| P6 | Fix install (`docs/hotfix/p1/`) | — | **BLOCKED**: production change; separate approval |
| P7 | Five-hour endurance test, all criteria A1–A6 and B1–B4 | production acceptance | **BLOCKED**: physical, live; separate approval |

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
