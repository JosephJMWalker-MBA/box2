# Dec 11 evidence reconciliation (Dec 12, 2026)

Production: `ab97b31` (rolled back Dec 11 at 3:39 PM). Nothing was deployed, restarted or reconfigured. Hotfix `5e74895` is preserved. Issue #11 stays blocked; hazards H1–H4 stay unresolved.

This record reads the three owner captures against the deployed code. It corrects summaries that the earlier tools printed. It does not replace `DEC11_SHOW_NIGHT_DIAGNOSIS_2026-12-12.md` or `P1_AND_OCCUPANCY_REMEDIATION_DESIGN_2026-12-12.md`; where they differ, this record is later.

## 0. Sources

| File (owner upload) | SHA-256 | Used for |
|---|---|---|
| `p1-rate-breakdown-dec11.txt` | `97d5594d…f5c168` | §1 |
| `box2-p1-evidence-20261212T171329Z.tar.gz` (shareable part) | `19882680…6664ca` | §3, §4 |
| `box2-i14-evidence-20261212T171548Z.tar.gz` | `b1b8c859…afe98` | §2 |
| `ffmpeg -version` and two summary lines, pasted | — | §1 |

- **Not uploaded and not needed:** the `private/` folders.
- **Not in any upload:** the smoke run's `samples.jsonl`. It stays on the Jetson in `~/box2-p1-smoke-20261211T200701Z/`.
- **Kept out of git:** none of these files is committed. The regression tests use a sanitized extract, `tools/m0/tests/fixtures/dec11_caption_gaps_sanitized.json`, which has:
  - no caption text;
  - no addresses or host names;
  - no source or room identifiers.

## 1. P1: the A/V offset and the counters

### 1.1 What the zero counters cover

- **The finding:** "mixer resyncs 0" and "audio write stalls 0" in the rate breakdown are **changes between monitored samples**, not totals since the process started. The same applies to the endurance monitor's `mixer_resyncs` criterion.
- **The coverage gap:**
  - The hotfix service started at 15:02:56 (audit `service_start`). CP7's monitor run began at 15:07:01 (its folder name), about 4 minutes later.
  - Anything that happened in those minutes is invisible to both tools.
- **Already locked when monitoring began:** the first monitored minute (privacy view) already shows 5.17 passes/s. The ~5 passes/s lock does not start inside the monitored interval in any view.
- **What this rules out:** a resync **during** monitoring as the trigger.
- **What it leaves open:** a resync, or a late audio start, **before** monitoring.

**Corrected tools (this checkpoint):**
- **`p1_rate_breakdown.py`:**
  - labels its counters "during monitoring";
  - prints each renderer run's absolute counters at the first and last monitored sample, and the media written before the first sample;
  - adds an A/V column to the by-minute table.
- **`p1_endurance_monitor.py`:**
  - adds an INFO line, `audio_counters_before_monitoring`;
  - reports the offset's first and last values, spread and trend per run.

  The strict criterion is unchanged: spread ≤ 100 ms.
- **`p1_av_bench.py`:** now also reports `audio_health_whole_run`, the counters since the mixer started. Before this, the bench had the same blind spot as the monitor (see §1.3).

### 1.2 The negative offset

- **Recorded:** writer A/V offset −500 to −150 ms. The writer offset is audio written minus video written, including frames still queued in FFmpeg. So negative means the **video timeline is ahead of the audio**.
- **What it is consistent with:** H1's prediction (§1.2 of the design record): an offset settling at about −200 ms or lower while locked.
- **What it is not:** proof. The first-sample value and the trend are not in the uploaded text. The old tool printed only the minimum and maximum.
- **Where it came from:** see §1.5. The owner's read of the first and last monitored sample (later on Dec 12) settles the counters. It does not settle the stall's cause.

### 1.3 Offline: one start-up stall reproduces the signature, with zero resyncs during measurement

These runs are on an x86 development machine, not the Jetson:
- FFmpeg 9.0.2;
- real `DirectorStream`, mixer and encoder command;
- synthetic camera and tone;
- 10 s warm-up, 30 s measured;
- a mixer pause 0.5 s after the mixer starts, inside the warm-up.

| Run | passes/s (rendered ÷ 30 s) | repeats in measured | resyncs, measured | resyncs, whole run | resets, whole run | writer offset ms (start, end) | speed |
|---|---|---|---|---|---|---|---|
| 5e74895, 700 ms pause (first run) | 5.33 | 141 of 301 written | 0 | not reported then | 0 | −350, −300 | 0.996 |
| 5e74895, 700 ms pause (rerun) | 3.50 | 195 of 300 | 0 | **1** | — | −250, −300 | 1.006 |
| 5e74895, 1.5 s pause | 10.00 | 0 | 0 | not reported then | **1** | −200, −200 | 1.002 |
| candidate R3 + R1, 700 ms pause (first run) | 10.00 | 0 | 0 | not reported then | 0 | −100, −100 | 1.000 |
| candidate R3 + R1, 700 ms pause (rerun) | 10.00 | 0 | 0 | **0** (caught up) | — | −100, −100 | 1.000 |

**Reading the table:**
- **A single stall in the warm-up locks the hotfix for the rest of the run.** It gives about 3.5–5.3 passes/s with speed about 1.0, and:
  - **zero resyncs during measurement**, which is the Jetson's reported pattern;
  - **one resync in the whole run**, which only the new whole-run counter shows.
- **A 1.5 s stall** resets the frame clock and clears the lock, as in the mid-run bench.
- **The candidate** catches the stall up. It shows no lock, a −100 ms offset (sampled just after a frame write; under one frame) and zero resyncs.
- **One cost of the catch-up:** the candidate's rerun counted 11 microphone underruns in the whole run, against 1 for the hotfix. During the catch-up the mixer drains the microphone queue faster than it refills.
  - Under the strict in-set criteria this would still be a FAIL during a set.
  - It is recorded as a known trade-off, not hidden by a tolerance.
- **What this shows:** the zero counters reported on the Jetson **do not rule out** a start-up stall.
- **What it does not show:** that one happened there. The reproduced mechanism is **not the confirmed Jetson root cause**.

**Added later the same day: FFmpeg starting late (no mixer pause).** These runs use a wrapper that delays FFmpeg's start by 0.8 s. Same machine and settings, whole-run counters:

| Run | passes/s | repeats | resyncs, whole run | write stalls, whole run | writer offset ms | lock |
|---|---|---|---|---|---|---|
| 5e74895, FFmpeg on time | 10.00 | 0 | 0 | 0 | 0, 0 | no |
| 5e74895, FFmpeg 0.8 s late | 10.00 | 0 | **1** | **1 (0.519 s)** | **+300, +300** | **no** |
| candidate, FFmpeg 0.8 s late | 10.00 | 0 | 0 (caught up) | 1 (0.515 s) | −100, −50 | no |

- **What matches the Jetson:** a late encoder start gives **the same counters** (one write stall, one resync).
- **What does not match:**
  - **the opposite sign:** audio ahead of video by 0.3 s;
  - **no lock.**
- **Why:** the frame clock starts timing only after the first frame is accepted (`FrameClock.next_due` starts unset). So a wait before that costs the video time as well. Meanwhile the mixer, which starts writing before FFmpeg is launched, has about 0.34 s of audio already queued in the pipe.
- **So counters agreeing is not enough:** a late encoder start alone does not explain the Jetson's state. See §1.5.

### 1.4 Other facts in the rate breakdown (no conclusion drawn)

- **FFmpeg:** n8.0.1 (owner's `ffmpeg -version`), an NVIDIA-enabled build with libx264. That meets H1's "FFmpeg 7 or later" prediction.
- **CPU clock:** `cpu_clock_ratio` has a median of 0.78 and a minimum of 0.42. In privacy it was 0.44–0.58.
  - The CPU ran below its maximum clock for the whole run.
  - Throughput did not change with it, or with Box2 CPU (about 58 % in privacy, about 285 % in stage).
- **Encoder:** FFmpeg speed 1.000 and 0 resets.

### 1.5 The first and last monitored sample (owner read, Dec 12)

This is a read-only print from `~/box2-p1-smoke-20261211T200701Z/samples.jsonl`: 238 live samples, one renderer run, since 15:03:02.

| | first sample (15:07) | last sample | change during monitoring |
|---|---|---|---|
| mixer resyncs | **1** | 1 | 0 |
| audio write stalls | **1, 0.606 s** | 1, 0.606 s | 0 |
| microphone underruns | 9 | 30 | +21 |
| microphone chunks discarded | 0 | 57 | **+57** |
| audio written | 237.4 s | 1,433.1 s | — |
| video written (rendered + repeated) ÷ 10 | 237.8 s | 1,433.5 s | — |
| writer offset | **−400 ms** | **−400 ms** | 0 |
| rendered / repeated | 1,240 / 1,138 (47.9 % repeats) | 7,240 / 7,095 | 6,000 / 5,957 (49.8 %) |
| frame-clock resets | 0 | 0 | 0 |
| worst pass | 388.5 ms | 388.5 ms | — |

**What this establishes:**
- **One event, before monitoring:** exactly one audio write stall (0.606 s) and exactly one mixer resync, both before 15:07:01. There were **none in the 19.9 monitored minutes.**
- **The frame clock never reset,** and its longest pass was 388.5 ms. The video timeline kept its time while the audio dropped it.
- **A constant 0.4 s lead:** the video timeline was 0.4 s ahead of the audio at the first sample and still 0.4 s ahead at the last. There was **no net drift over 19.9 minutes.**
  - CP7's "A/V offset drift 350 ms" is the spread between samples around that constant lead, not a growing drift.
  - The spread comes from sampling a writer that alternately waits.
- **The lock was present from (about) the start:** 47.9 % of the frames written by 15:07 were repeats.
  - If the lock ran at its later rate of 49.8 %, it covered about 228 of the first 238 seconds. That places its onset within roughly the first 10 seconds.
  - This is an estimate, not a timestamp.

**What it supports:** H1's mechanism, at start-up. The two writers recovered from one stall differently:
- the mixer dropped the stall;
- the frame clock repaid its own waits with repeats.

The video therefore stayed ahead. That is consistent with the encoder holding every video write, about one frame each, which gives the ~5 passes/s lock.

**What it does not establish:**
- **When the stall happened:** only that it was before 15:07:01.
- **Why it happened.** The counter times the pipe write, including the moment the mixer thread resumes after the write. So it cannot separate two cases:
  - the encoder not taking audio;
  - the mixer thread not getting to run (CPU or interpreter contention).
- **Not a late encoder start alone:** the offline late-start run (§1.3) gives the same counters with the opposite sign. So the stall most likely came after the first frame was accepted.

**Status:** this is the best-supported explanation, but it is **still not a confirmed root cause.**

**Separate finding: the microphone discards are not explained by this.**
- **When:** all 57 discards and 21 of the underruns came **during** monitoring, with no resync or write stall in that time.
- **Where:** CP7 counted 0 discards during sets.
- **How a discard happens:** the microphone queue holds 5 chunks of 50 ms (250 ms). A discard happens when more than that arrives before the mixer takes it. Two possible causes:
  - the microphone reader delivers in bursts;
  - the mixer runs late by up to about 250 ms, below its resync threshold.

  Neither is measured.
- **The candidate does not address this.** The strict 0.1 % criterion stays. Locating the discards by minute and view would need the per-sample series (`samples.jsonl`), which the owner can read when convenient.

**A gap in the acceptance criteria (proposal, owner decision):** CP7 bounds the offset's **spread** (≤ 100 ms), not its **level**.
- **Why it matters:** a steady 400 ms lead with less variation would pass, yet it can put sound ahead of the picture for viewers, unless other path delays offset it. That is not measured.
- **The proposal:** add a level bound alongside the spread bound, for example a median writer offset within ±150 ms (one video frame plus one audio chunk). This tightens the criteria and relaxes nothing.
- **Not implemented:** it changes production acceptance, so it is yours to decide.

## 2. Issue #14: the authority transition at 9 PM on Dec 11

### 2.1 What the raw records show

| Time (ET) | Record | Event |
|---|---|---|
| 15:38:46 | audit `service_start` | the rollback restart (CP rollback at 3:39 PM) |
| 15:38:53 | status `since` | the stream live from here, 0 restarts |
| **21:00:00** | audit `mode_change` | **standby → public_stage**, reason `nightly_live_window` |
| 21:00:00 | audit and journal | `authority_change`, `director_armed`; view privacy → stage |
| 21:02:17 | audit `operator_command on` (cli) | no mode change followed |
| 21:02:19 | audit `operator_command auto` (cli) | no mode change followed |

- **The authority transition was on time.** `public_stage` took effect at 21:00:00 with no manual command. The owner's `on` and `auto` came 2 minutes later and changed nothing.
- **Broadcast availability is a separate question,** and the Jetson records cannot answer it:
  - **What they do show:** the stream process was live across 21:00 with no restart, and the view switched to stage.
  - **What they cannot show:** whether viewers saw the stage at 21:00 (Twitch delivery, the player, the VOD).
- **Where the answer is:** the Twitch VOD for Dec 11, which is kept for a limited time.
- **Next show-start step: no change.** The show-start track's physical proof remains an automatic 9 PM start on a show night with no manual command, checked on the VOD (`SHOW_START.md` §4).

### 2.2 The misleading generated summary (corrected)

- **What the capture's `summary.md` printed:**
  - a heading, "The first failed transition";
  - "No mode change was recorded in the 10 minutes after the start. The authority did not request the public stage".
- **Why it was wrong:** two faults in the tool.
  - It looked only for changes **after** the start, so a change **at** 21:00:00 was missed.
  - It had no wording for success.
- **The corrected tool:**
  - treats a change at the start as in effect;
  - reports **ON TIME**, **LATE** (with the delay) or **NOT PUBLIC**;
  - prints broadcast availability as its own section, with what it cannot measure.
- **Regression tests:** use sanitized Dec 11 audit and journal records (`Dec11RegressionTests` in `tools/m0/tests/test_i14_capture.py`).

## 3. The three caption gaps

### 3.1 What the deployed code does

In `ab97b31`, one **framed** flag decides three things:
- whether captions are fed;
- whether the broadcast microphone is at full level (`gate_mic_offstage`, default on, with an offstage level of 0.0);
- whether a set is running in `sets.jsonl`.

"Framed" means any of these:
- the tracker is tracking or holding;
- the digital zoom is above 1.15;
- the optical zoom is beyond wide.

It is not stage occupancy. The integrity records carry it indirectly: `asr_lag_ms` is exactly 0 when the flag is off. That reading is valid after the night's first caption, at 21:03:03.

### 3.2 Correlation (corrected `gap_correlate.py`, on the shareable capture)

| Gap (ET) | Framed flag at samples | Sound at the camera microphone (pre-gate) | Tracker lost or acquiring | Sets record | Verdict |
|---|---|---|---|---|---|
| 21:10:24–21:17:02 (398 s) | off 25, on 2 (only at the edges) | above the floor in 21 of 27; max −19.4 dBFS | 390 s; at most 1 face candidate | the set closed at 21:10:30; the next began 21:16:57 | **not framed, with sound** |
| 21:48:19–21:49:25 (66 s) | off 4, on 1 | 5 of 5; max −17.2 dBFS | 60 s | the set closed at 21:48:29; a new one started at 21:49:25 | **not framed, with sound** |
| 22:19:32–22:20:16 (44 s) | off 2, on 3 | 5 of 5; max −10.8 dBFS | 6 s (22:19:36–42) | inside one set throughout | **framing intermittent;** while framed, caption text unchanged ≥ 2.5 s in 3 of 3 samples, so **the caption engine also produced no text** |

**What the records support:**
- **Gaps 1 and 2:** the deployed framed test was off while sound reached the camera microphone. By the code:
  - captions were not fed;
  - the broadcast microphone was at its offstage level;
  - the set was split in two.

  This is consistent with the owner's report of performing during these gaps.
- **Gap 1, the adaptive floor:** during the gap, the camera microphone's noise floor rose from about −68 to about −54 dBFS. The floor follows sustained sound only when the code considers no one on stage, so it agrees with the flag.
- **Gap 3, two causes:**
  - **Framing dropped briefly:** between 22:19:29 and 22:19:42 the face region's brightness fell from about 19 to 1.6–4.7, and its sharpness from about 90 to 4–28. This is consistent with camera motion, or the face region leaving the performer, but neither is determined.
  - **Caption text also stopped while framed:** a second cause.
- **Microphone provenance:** verified in every sample of all three gaps. There was no fail-closed audio event and no microphone interruption.

**What the records do not contain:**
- **Physical stage occupancy:** no record says who stood on the stage.
- **The gate's actual level:** inferred from the code and default configuration.
- **Whether the sound was the performer speaking:** the level is sound at the camera microphone.
- **What reached Twitch.**

The NVR recording settles occupancy, and the Twitch VOD settles what was audible.

**Relation to the occupancy requirement:** this is the failure the physical-stage occupancy requirement addresses. Framing and face loss decide the microphone today. Under the requirement:
- verified occupancy decides microphone eligibility;
- framing decides composition only.

The requirement and its acceptance tests (`docs/design/STAGE_OCCUPANCY.md`, `tools/stage_occupancy/`) are unchanged.

## 4. Other corrected summaries

| Summary | Was | Corrected | Why |
|---|---|---|---|
| Local ring speed | 0.665 | **0.998** | The tool assumed 10 s segments. The deployed ring writes 15 s segments by default, and the tool now reads the configured length and names its source. |
| Integrity status counts | one table for the night | **split by authority mode**: standby {STAGE_MIC_INTERRUPTED 898}; public_stage {STAGE_MIC_INTERRUPTED 4, HEALTHY 548, DEGRADED_QUALITY 183} | In standby the room microphone is off by design. Counting those 898 samples as interruptions alongside the show was misleading. |
| Show media in the local ring | listed files without saying when | **0 files from the show window.** The ring held 400 files, 00:14–01:54 on Dec 12, at capture time. | The tool now reports ring coverage and whether the window is still in it. The show survives only in the NVR's independent recording and the Twitch VOD. |
| Show-start summary | "first failed transition" | **ON TIME** (§2.2) | — |
| Caption-gap verdicts | "the tracking gate: speech reached the microphone…", decided from the set record and tracker | **framed flag off (or intermittent) with sound; occupancy not recorded** (§3), decided from the flag at each sample | The old verdict named speech, which the level does not identify. It also ignored a zoomed shot, which counts as framed. |

## 5. Checks

| Claim | Method | Result |
|---|---|---|
| Resync and stall counters cover only the monitored interval | code read: `p1_rate_breakdown.py` and `p1_endurance_monitor.py` take differences between samples; the bench's `audio_health_delta` likewise | PASS |
| The lock predates monitoring | rate breakdown, first monitored minute 5.17 passes/s (privacy) | PASS |
| A start-up stall can lock the hotfix with zero measured resyncs | bench rerun with whole-run counters: measured 0, whole run 1 | PASS (offline x86; not the Jetson) |
| The candidate removes it | the same bench | PASS (offline; candidate not integrated) |
| One stall and one resync before monitoring, none during | owner's read-only print of the first and last sample | PASS |
| The 0.4 s lead is constant (no net drift) | the same: −400 ms at both ends, 19.9 min apart | PASS |
| A late encoder start alone reproduces the Jetson's state | bench, FFmpeg delayed 0.8 s | FAIL: same counters, opposite sign (+300 ms), no lock |
| The stall's time and cause | — | NOT RUN (not recorded; needs per-phase timing) |
| Microphone discards explained by the stall | the same print: all 57 during monitoring, with no stall | FAIL: a separate cause, not measured |
| The authority transition at 21:00 was on time | raw audit and journal records in the capture | PASS |
| Viewers saw the stage at 21:00 | Twitch VOD | NOT RUN |
| Gap verdicts from records | `gap_correlate.py` on the shareable capture; 17 tests including 4 on the sanitized fixture | PASS (records only) |
| Physical occupancy during the gaps | NVR recording | NOT RUN |
| Corrected summaries | regression tests in `test_i14_capture.py`, `test_p1_tools.py`, `test_p1_rate_breakdown.py`, `test_gap_correlate.py` | PASS |
| Production code, hotfix manifests, program engine untouched | `git diff --quiet HEAD -- tools/jetson stage_director docs/hotfix/p1 tools/program_engine` | PASS |
