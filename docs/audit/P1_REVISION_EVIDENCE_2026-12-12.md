# P1 revision candidate: build and offline validation (Dec 12)

**Status.** Built and tested offline only, under the owner's Dec 12 approval. It is not installed. Production
is `ab97b31` (after the guarded rollback of Dec 11). Hotfix `5e74895` and its manifests are unchanged. Issue #11
stays blocked; hazards H1–H4 stay unresolved. Installing it, restarting onto it and every physical check need
separate approval (`docs/runbooks/P1_REVISION_QUALIFICATION.md`).

**The candidate:** commit `5feca6fdc24ee82201aac515e7783862063078f2` (`5feca6f`, branch `p1r-revision`), one
commit on `5e74895`, carried in `docs/hotfix/p1r/`.

## 1. What is known, what is reproduced, what is not established

### 1.1 Confirmed observations (measured on the Jetson, Dec 11 smoke run and Dec 12 captures)

| Observation | Source |
|---|---|
| FFmpeg n8.0.1, ARM64, NVIDIA-enabled build with libx264 | owner, `ffmpeg -version` |
| 5.02 completed render passes per second, 10.00 frames sent per second, 49.8 % repeats, FFmpeg speed 1.000, 0 frame-clock resets | rate breakdown of the smoke run |
| In the monitored 19.9 minutes: 0 mixer resyncs, 0 audio write stalls | rate breakdown (changes between samples) |
| Over the process lifetime: **1** mixer resync and **1** audio write stall of 0.606 s, both before monitoring began (15:07:01) | owner print of the first and last monitored sample |
| Writer offset −400 ms at the first and the last sample (no net drift); between samples −500 to −150 ms | the same print; rate breakdown |
| 47.9 % repeats already by the first sample | the same print |
| 57 microphone discards and 21 underruns during monitoring, 0 discards during sets | the same print; CP7 report |
| At 21:00 on Dec 11 the authority moved to `public_stage`. That is an authority transition, not proof that the room was on air | `DEC11_EVIDENCE_RECONCILIATION_2026-12-12.md` §2 |

### 1.2 Reproduced mechanisms (offline: x86 development machine, FFmpeg 9.0.2; not the Jetson)

- **One mixer stall locks `5e74895`.** A single stall of 0.5–0.7 s (at start-up or later) gives 56–68 % repeats,
  a constant negative writer offset, speed about 1.0, zero resyncs in the measured window and one in the whole
  run. That is the Jetson's signature. The encoded output then has the sound early (§4.3).
- **The same stall under the revision** is caught up: no lock, no repeats, the offset stays within ±150 ms and
  the encoded sync passes (§4.3).
- **A late encoder start alone** gives the same counters with the opposite sign (sound late), and no lock.

### 1.3 Not established (unconfirmed causal explanations)

- **That the Dec 11 stall caused the Jetson's lock.** The counters are consistent with it; agreement between
  counters is not proof.
- **Why the stall happened.** The hotfix's counter times the pipe write and the moment the mixer thread resumes,
  so it cannot separate the encoder not taking audio from the mixer thread not being scheduled. The revision
  records both (write paths and a separate scheduling probe).
- **Whether FFmpeg 8.0.1 on ARM64 schedules its inputs as 9.0.2 does here.** Only the Jetson can show it.
- **The cause of the 57 discards** (§5).

## 2. What the revision changes

Only `tools/jetson/box2_stream.py` among the installed files.

| Part | What it does | Constant |
|---|---|---|
| `AudioMasterClock` | The video is paced by the audio written. Behind: repeat the last picture, at most 4 per pass. Ahead: wait, never longer than the lead cap. If the audio has not advanced for the fallback time, fall back to the hotfix's wall-clock schedule (step for step) and return when it advances | 4 repeats; lead cap 1 s; fallback after 1 s |
| `mixer_step` | One stall bound for audio and video. Below it, write every missed chunk (catch-up); above it, resynchronize as before | `MAX_CATCHUP_S = 1.0` (the hotfix resynced at 0.25 s) |
| Resync drops the stalled microphone backlog | On a resync, the microphone chunks queued during the dropped time are dropped too (the newest is kept), counted as discards caused by the late mixer. **Found by the bench:** without it, the queue stays full after a stall over 1 s and the sound is mixed about 180 ms late for the rest of the run, while the writer offset reads normal | one chunk interval (50 ms) |
| Microphone authorization tags | Each chunk carries the room-audio authorization generation, the source and the on-air view it was read under. The authority poll, the reader and the mixer each bump the generation on a revocation. A chunk from an earlier generation, another source or another view is withheld (counted, never mixed). During a catch-up a chunk captured more than 0.30 s after its tick waits for its own tick | `MIC_ALIGN_SLACK_S = 0.30` |
| `P1Timing` (`status.json` → `p1_timing`) | Start-up timeline (stream init, mixer, encoder spawned, first frame, first progress); per write path (rendered picture, repeated picture, audio) counts and counts over 50/100/250/1000 ms; resyncs, catch-ups, clock mode changes, microphone discards with a cause; the first 40 and latest 40 events. Lifetime totals; only numbers and short labels | — |
| `SchedulingProbe` | A thread that sleeps 20 ms at a time and records how late it wakes, apart from any pipe | event at 150 ms |
| Instrumentation guard | Each timing call catches its own errors and counts them (`instrumentation_errors`): instrumentation never interrupts a media path | — |

**Not changed:** the watchdog (M3), camera direction, captions, the privacy kernel's decisions, settings, the
stage-occupancy policy and the program engine (both standalone, not integrated).

**A trade-off kept visible.** When audio is lost for more than 1 s, it cannot be caught up. The picture then
follows the sound: real time minus media time grows by the lost seconds, as it does in `5e74895`. The
difference is that `5e74895` then keeps the picture ahead of the sound for the rest of the run. The existing
criterion (at most 5 s behind real time over a run) still applies.

## 3. Acceptance criteria (strict)

| Criterion | Limit | Change |
|---|---|---|
| Writer offset spread | ≤ 100 ms | retained |
| Writer offset level | every live sample within ±150 ms | **added** (`pacing/av_offset_level`). Dec 11's constant −400 ms passed the spread check and fails this |
| Encoded A/V sync | `av_sync_probe.py` PASS on the local recording and on the Twitch VOD: the whole estimated range within ITU-R BT.1359's acceptability window (−90 ms to +185 ms, sound after picture positive) | **added** to physical acceptance. Writer offsets alone do not establish what viewers experience |
| Repeated frames | ≤ 5 % | retained |
| Microphone discards | ≤ 0.1 % over the run; during sets 0 discards, 0 underruns, 0 interruptions | retained |
| Real time | every minute ≥ 0.99; ≤ 5 s behind over the run | retained |

**Withheld chunks cannot hide a gap.** A chunk withheld for privacy (revoked, another source, another view) is
counted apart from discards. But the mixer then has no chunk for that tick, and while the microphone is live
that counts as an underrun, so the strict in-set criterion (0 underruns) still catches any gap in a set.

**What the writer offset reads under the revision (found while benching; the bound is unchanged).** The
status value is taken right after each picture is written, so it includes that picture (100 ms at 10 fps), and
the audio moves in 50 ms chunks, so every value is a multiple of 50 ms. The revision writes the next picture
when the audio written reaches the end of the previous one, so its sampled offset sits at −100 or −50 ms by
construction; `5e74895`'s sat at 0 in steady state (bench, sampled every 0.1 s over the steady and 600 s runs: the revision −100 ms in 81 % and −50 ms in 19 % of 6,540 samples; `5e74895` 0 ms in 99.7 % and −50 ms in 0.3 % of 6,543). This is not a
worse alignment: in the same runs the encoded output had the sound closer to its picture under the revision
(§4.3). But the margin to the −150 ms bound is 50 ms instead of 150 ms. A mixer tick about 50 ms later than the
render loop expects, at the moment of a sample, reads −150 ms (passes); about 100 ms later reads −200 ms
(fails). On this machine no sample went beyond −100 ms (§4.3). If CP7 or CP8 fails on the level bound, the
`timing` section's mixer lateness (`mixer_tick_late`, counted over 50/100/250 ms) at that time shows whether
it was a late mixer tick or a real lead. Measuring the bound differently (for example, before the picture is
written) would change the criterion, so it is the owner's decision and is not made here.

**Spread under slow renders (found while benching; the criterion is unchanged).** With renders of 60 ms and a
250 ms one every 20th, the revision's sampled offset ranged from −50 to +150 ms (−50: 50 %, 0: 43 %, +50: 4.5 %,
+100: 2.5 %, +150: 0.2 % of 649 samples); `5e74895`'s from +100 to +150. After a slow render the revision
repeats the picture only for whole frames it is behind, so for a frame or two the picture can trail the sound
by up to 100 ms (a simulation of the clock with the same load shows the same). At the monitor's 5 s sampling a
2.6 % tail at +100 ms or more would almost certainly put the 20-minute spread over 100 ms: **under that load
the revision would fail the spread criterion, although its encoded sync passed and `5e74895`'s did not.** The
same load also fails the 5 % repeat criterion in both versions. Rounding the repeats to the nearest frame keeps
the spread within 100 ms in the simulation but raises the repeats (7.5 % to 10.1 % under the same load), so it
trades one strict criterion for another and is not made here. What the Jetson's renders actually cost is not
known: `5e74895` timed each pass together with its blocked writes. The revision times the render alone
(`p1_timing`, render path, counted over 50/100/250 ms), so the first qualification will show it.

The CI bench's audio tolerance (one gap of up to 60 ms on shared test machines) stays a CI tolerance only
(`P1_BROADCAST_RELIABILITY_EVIDENCE_2026-12-08.md`, K27).

**The sync probe, checked on synthetic recordings with known offsets:** its estimated range contained the true
offset in every case (0, 60, 100, 120, −60, −100, 150, 200, −250, 300 ms). Offsets well inside the window
passed (0, 60, 100, 120, −60); those within about a frame of an edge were inconclusive (−100, 150, 200); those
far outside failed (−250, 300, and 320 in the unit tests). Nothing outside the window passed. `--roi auto`
found a phone-sized card (40 × 24 pixels) in a moving 640 × 360 picture, and reported "not found" for a
recording without a card.

## 4. Tests

### 4.1 The candidate's own suite (in the candidate tree, at the candidate commit)

| Check | Result |
|---|---|
| `python3 tools/ci/run_tests.py` | 348 tests, 0 failures, 0 errors, 0 skips (223 s): PASS |
| `tools/jetson/tests/test_p1_revision.py` | 31 tests: PASS |

What the revision's tests cover:
- **Clock:** steady state; slow renders; a runtime stall (hotfix keeps a lead below −400 ms, revision within
  150 ms); a start-up stall; a stall over the bound (resync, the video follows); audio loss (wall fallback and
  recovery); the lead cap; bounded repeats; a counter reset; the wall path equal to `5e74895`'s step for step
  over 5,000 random steps.
- **Sustained:** a simulated 5.3-hour night with variable render costs (up to 350 ms), a short stall about every
  20 minutes, two over the bound and one 3 s audio loss. Outside 5 s after each event the offset stays within
  ±150 ms; the first and last hour's mean offset differ by under 20 ms; repeats stay under 5 %.
- **No replay of unauthorized audio:** with the real mixer thread and a stall, chunks queued before a
  revocation, during the denial and from another source or view are never mixed; the authorized chunks before
  and after are. A reader opened before a revocation cannot queue after a re-grant.
- **Timing:** start-up marks, events, write paths and the scheduling probe.

### 4.2 Development branch

| Check | Result |
|---|---|
| Full suite (`tools/ci/run_tests.py`) | 940 tests, 0 failures, 0 errors, 0 skips (381 s): PASS |
| `p1_install.py --target p1r` on a synthetic history (A ← show-start ← hotfix ← revision): install from `c74ccbb`, restart check, rollback to `c74ccbb` keeping `box2_showstart.py` and `INSTALLED_FROM.txt` byte for byte; refusal on `ab97b31` with the order named; refusal without `p1_timing`; the window, metadata included; the show-start rollback refused while the revision is on top (and on unreadable records); read-only diagnose | 6 tests PASS |
| Real pins: bundle and manifest SHA-256, history `P1R ← 5e74895 ← c74ccbb ← ab97b31`, only `box2_stream.py` differs from `5e74895` and from `c74ccbb` among the 35 installed files; outside `tools/jetson/tests/` and `tools/m0/`, the commit changes only `box2_stream.py` | 3 tests PASS |
| `0001-p1-revision.patch` applied with `git am` to `5e74895` gives exactly the tree of `5feca6f` (`git diff --quiet`); `git bundle verify` exit 0 | PASS (by hand, once) |
| The P1 and show-start tracks unchanged | 23 tests PASS |
| Monitor: level bound (−400 ms passes the spread check and fails the level check; 150 passes, 151 fails), timing section, events | PASS |
| Sync probe | 12 tests PASS; 8 of 8 module runs under FFmpeg 9.0.2 and 1 under 6.1.1 |
| First CI run of the package (`8e8d2a0`, run 49040602293, FFmpeg 8.0.1 on x86) | FAIL: one sync-probe test. Its own recording command (overlay, then fps, ended by `-shortest`) sometimes did not end: 3 of 16 runs under FFmpeg 9 wrote about 14,326 s of video after 28 s of audio, so the card's last frame filled 99.8 % of the file and no flash could be found. Fixed in the test with `-t 28` (0 of 32 runs ran on); the test now asserts the verdict before reading the region. The probe and the candidate are unchanged: `make-card` gave the same 120.000 s file 12 of 12 times under FFmpeg 9. The live encoder does not use `-shortest`. |
| CI also runs the candidate's own suite from the bundle | the run for this commit is linked in the Issue #10 comment of Dec 12 |

### 4.3 Offline bench: `5e74895` against the revision, the real stream code and the real encoder

Same machine (x86, 4 CPUs), one run at a time, FFmpeg 9.0.2, 75 s measured after 10 s of warm-up (600 s for
the steady 600 s run), a 640 × 360 source at 10 fps. The encoded output is analysed by `av_sync_probe.py` (a flash
and a beep injected into the synthetic camera and microphone every 2.033 s; 100 ms frame interval). Renders cost
almost nothing here except in the slow-render scenario.

| Scenario | Code | Speed | Repeats | Resyncs | Catch-ups | Writer offset, sampled every 0.1 s (ms) | Mic discards | Underruns | Withheld | Encoded sync (range, ms) |
|---|---|---|---|---|---|---|---|---|---|---|
| steady state | `5e74895` | 1.008 | 0.0 % | 0 | – | -50 to 0 | 0 | 0 | – | PASS [76, 157] |
| steady state | revision | 1.001 | 0.0 % | 0 | 0 | -100 to -50 | 0 | 0 | 0 | PASS [16, 97] |
| steady, tone only (no card) | `5e74895` | 1.008 | 0.0 % | 0 | – | 0 to 0 | 0 | 1 | – | no card |
| steady, tone only (no card) | revision | 1.000 | 0.0 % | 0 | 0 | -100 to -50 | 0 | 0 | 0 | no card |
| encoder starts 0.8 s late | `5e74895` | 1.002 | 0.0 % | 0 | – | **300 to 300 (649 of 649 outside ±150)** | 0 | 0 | – | **FAIL [570, 651]** |
| encoder starts 0.8 s late | revision | 1.000 | 0.0 % | 0 | 0 | -100 to -50 | 0 | 0 | 0 | PASS [21, 102] |
| mixer stalls 0.7 s at start-up | `5e74895` | 1.004 | **69.5 %** | 0 | – | **-650 to -150 (599 of 649 outside ±150)** | 0 | 0 | – | **FAIL [-221, -123]** |
| mixer stalls 0.7 s at start-up | revision | 1.000 | 0.0 % | 0 | 0 | -100 to -50 | 0 | 0 | 0 | PASS [19, 100] |
| mixer stalls 0.6 s at 15 s | `5e74895` | 1.003 | **55.6 %** | 1 | – | **-550 to -50 (536 of 650 outside ±150)** | 9 | 0 | – | **INCONCLUSIVE** |
| mixer stalls 0.6 s at 15 s | revision | 1.001 | 0.6 % | 0 | 1 | -100 to -50 | 9 | 9 | 0 | PASS [12, 93] |
| mixer stalls 1.5 s at 15 s | `5e74895` | 0.986 | 0.0 % | 1 | – | **-200 to 0 (533 of 650 outside ±150)** | 26 | 0 | – | PASS [8, 89] |
| mixer stalls 1.5 s at 15 s | revision | 0.977 | 0.0 % | 1 | 0 | -100 to -50 | 31 | 2 | 0 | PASS [24, 106] |
| mixer stalls 3 s at 15 s (audio lost) | `5e74895` | 0.963 | 0.0 % | 1 | – | **-200 to 0 (528 of 650 outside ±150)** | 56 | 0 | – | PASS [-9, 72] |
| mixer stalls 3 s at 15 s (audio lost) | revision | 0.962 | 0.0 % | 1 | 0 | -100 to -50 | 61 | 2 | 0 | PASS [18, 100] |
| microphone silent 2 s at 20 s | `5e74895` | 1.008 | 0.0 % | 0 | – | -50 to 0 | 0 | 19 | – | PASS [71, 151] |
| microphone silent 2 s at 20 s | revision | 1.001 | 0.0 % | 0 | 0 | -100 to -50 | 0 | 19 | 0 | PASS [12, 94] |
| standby 25–40 s, then stage | `5e74895` | 1.008 | 0.0 % | 0 | – | -50 to 0 | 0 | 19 | – | PASS [41, 124] |
| standby 25–40 s, then stage | revision | 1.000 | 0.0 % | 0 | 0 | -100 to -50 | 0 | 20 | 1 | PASS [12, 96] |
| private 25–40 s, then stage | `5e74895` | 1.008 | 0.0 % | 0 | – | -50 to 0 | 0 | 20 | – | PASS [70, 153] |
| private 25–40 s, then stage | revision | 1.006 | 0.0 % | 0 | 0 | -100 to -50 | 0 | 20 | 1 | PASS [3, 87] |
| 600 s steady | `5e74895` | 1.000 | 0.0 % | 0 | – | 0 to 0 | 0 | 1 | – | PASS [76, 143] |
| 600 s steady | revision | 1.000 | 0.0 % | 0 | 0 | -100 to -50 | 0 | 0 | 0 | PASS [30, 97] |
| renders 60 ms, every 20th 250 ms | `5e74895` | 0.998 | **9.2 %** | 0 | – | 100 to 150 | 0 | 0 | – | **INCONCLUSIVE [145, 226]** |
| renders 60 ms, every 20th 250 ms | revision | 1.000 | **7.8 %** | 0 | 0 | -50 to 150 | 0 | 0 | 0 | PASS [30, 114] |

Bold: outside a criterion (repeats over 5 %, a sampled writer offset outside ±150 ms) or a sync verdict other
than PASS. Discards, underruns and withheld chunks are counts over the measured time.

- **`5e74895` locks; the revision does not.** A 0.6–0.7 s mixer stall leaves `5e74895` at 56–70 % repeats with
  the writer offset down to −650 ms; after the start-up stall the sound is early in the output (FAIL). A late
  encoder start puts its sound 0.6 s late (FAIL). The revision passes all three.
- **Stalls over 1 s (1.5 s, and 3 s of lost audio):** both resync. `5e74895`'s writer offset then sits at
  −200 ms (outside the new bound) while its encoded sync passes. That is consistent with its picture lead being
  offset by the full microphone queue; it was not measured separately. The revision drops that backlog and
  stays at −100/−50 ms. **Before the backlog fix** the revision FAILed the 1.5 s stall ([164, 245] ms, sound
  late) and was INCONCLUSIVE after the 3 s loss ([150, 231] ms); both pass now. Speed below 1 in these runs is
  the dropped audio time (the broadcast falls behind real time by it, in both versions).
- **What a catch-up costs:** after the 0.6 s stall the revision counts 9 discards and 9 underruns (the queue
  holds 250 ms, the stall was 600 ms). Nothing is mixed out of place.
- **Mode changes:** one microphone chunk withheld at each standby or private change (captured under the
  previous view), never mixed. The ~20 underruns at each microphone gap and each standby/private change occur
  in both versions: the counter also counts the first second after room audio is revoked (unchanged; see §7).
- **Slow renders (60 ms each, 250 ms more every 20th):** both versions exceed 5 % repeats. A render over
  100 ms needs a repeat whatever the clock, so this load fails the repeat criterion in both. The revision's
  encoded sync passes ([30, 114] ms) where `5e74895`'s is INCONCLUSIVE ([145, 226] ms). But the revision's
  sampled writer offset spreads from −50 to +150 ms (§3, "spread under slow renders").
- **`5e74895`, 0.6 s stall: INCONCLUSIVE** because the probe found no flash in its output. An earlier run of
  the same scenario (before bench correction 1 below, which does not touch the picture or the sound) found 16
  flashes and FAILed at [−171, −82] ms.
- **Bench corrections made during this work** (every run above is after all three): (1) the old-code path now
  counts discards and feeds the underrun clock as `5e74895`'s own reader does; (2) the writer offset is
  sampled every 0.1 s; (3) the flash is drawn as the camera saw it when the picture was taken, before the
  simulated render cost. Correction 3 changes only runs with a render cost, so only the slow-render runs were
  repeated after it.

Not proven by the bench: anything about the Jetson's CPU, its FFmpeg 8.0.1, the camera, the network or Twitch.

## 5. The 57 microphone discards (investigated separately)

**What a discard is.** The microphone queue holds 5 chunks of 50 ms. A discard happens when a sixth arrives
before the mixer takes one: the oldest is dropped. So either the reader delivered faster than real time for a
while (a burst), or the mixer was late by about 250 ms or more without reaching its resync threshold.

**What the Dec 11 evidence shows:**
- All 57 came during monitoring, when there was no stall and no resync. 21 underruns came in the same time.
- None came during sets (14.1 minutes framed).
- The room microphone is not open at all outside public stage time (the privacy kernel closes it), so they
  came while the room audio was allowed but no performer was framed: about the first minute of the public
  rehearsal, or around its transitions.

**A matching number that proves nothing.** The bench's 3 s mixer stall also produced 57 discards in
`5e74895` (60 chunks arrive during the stall; the queue keeps 5). Dec 11's 57 cannot have come that way: a
stall that long resyncs the mixer, and there was no resync during monitoring.

**Hypothesis, not established:** a burst when the microphone reader opens (the NVR stream or the USB receiver
delivering its buffered audio at once). 57 chunks is about 2.9 s of audio. It is consistent with the timing
and with zero discards during steady framed sets. It is not measured.

**A consequence to check, found while testing the revision.** When the queue fills, it can stay full: the
reader adds one chunk and the mixer takes one every 50 ms. Every later chunk is then mixed up to 250 ms late,
and nothing in the writer offset shows it. The bench showed exactly this after a long stall (fixed for the
resync case, §2). If a reader-open burst is what happened on Dec 11, the microphone may have run up to 200 ms
late after it in `5e74895` as well. The encoded sync check at qualification would show such a delay.

**What the revision does:** apart from a resync, it does not change how many chunks are discarded. It records each discard's cause
(within 2 s of the reader opening, the mixer late by 150 ms or more, or neither), the queue's high-water mark,
the reader's opens and the worst arrival gap and burst. The monitor lists them (INFO `audio/mic_discard_causes`)
and the rate breakdown places each discard against the view and the room-audio grants.

**What it would take to know:** the per-sample series of the Dec 11 smoke run, read on the Jetson with the
updated rate breakdown (read-only, optional), or the revision's records at the next qualification. **The 0.1 %
limit is unchanged.** If CP7 fails on discards, that is a finding to fix, not a tolerance to add.

## 6. Changed files

**Candidate commit `5feca6fdc24ee82201aac515e7783862063078f2`** (one commit on `5e74895`; `git diff --name-status 5e74895 5feca6f`):

| Status | File | SHA-256 at the candidate commit |
|---|---|---|
| M | `tools/jetson/box2_stream.py` | `99a821b7c8ff48c1f75af2508615771c90df7fb81f60e5feff2a020f38918273` |
| A | `tools/jetson/tests/test_p1_revision.py` | `6a127ad256b14e6cd560000363aaf6d945fec437e2c9922678c862cf396d440b` |
| A | `tools/m0/av_sync_probe.py` | `dde6880a95918486117bea9697447810ca7f9b5f452c1aeab2f79628c9a9b768` |
| M | `tools/m0/p1_av_bench.py` | `4476770d63de32b6abec056623731079a284b09f84e77077c111ebb026e0f50e` |

**Development branch** (`claude/practical-gates-mq8k03`, this commit, against `bb8eda2`):

| Status | File | SHA-256 |
|---|---|---|
| M | `.github/workflows/stage-director-tests.yml` | `d0d1a2fe1e06ae97d088e45387769ce6fd8d438ead1d42f9d9b720e4343801dc` |
| A | `docs/audit/P1_REVISION_EVIDENCE_2026-12-12.md` | (this record; its hash is in the commit) |
| A | `docs/hotfix/p1r/0001-p1-revision.patch` | `2d8805f355b326219a438476a74c0a316255b69faf7f838d4615eb68b6724d6c` |
| A | `docs/hotfix/p1r/README.md` | `bbb9beeca3995ae0933116b68cdaa72df0f62c301f64b0a1f750211e98079484` |
| A | `docs/hotfix/p1r/expected-after-p1r.sha256` | `a061def5c793ab42471832cfc16b6dfe3666d632f11fa0486aafd46ad30e552e` |
| A | `docs/hotfix/p1r/p1r-revision.bundle` | `92b678889ce28529c934546ce222c22d72b9df3f989d1f16cb16dc4f1494be5b` |
| M | `docs/runbooks/BROADCAST_RELIABILITY.md` | `3de5dd4284dbe81f4497fe207b4c89a2dadc2fad5e44962b43bfae8c84f4d05f` |
| M | `docs/runbooks/P1_INSTALL_DAY.md` | `bb42b2e6e86c7a6d74bd8dcec056321e4a52f9c731a456ef666f29444fdd6d13` |
| A | `docs/runbooks/P1_REVISION_QUALIFICATION.md` | `10207422c850cec73e9ff300a601c313eb1a8b91189b0ae4c8f2aa345679befb` |
| M | `tools/deploy/p1_install.py` | `2a9d981f7c6db29244cd04178ed24d34ad9d37c878dd14a73be28d16c7830c5e` |
| A | `tools/deploy/tests/test_p1r_install.py` | `c5d5ce07507d52bc91a8f0523158502a800be4e1446da454fc526b5aed65ae28` |
| A | `tools/m0/av_sync_probe.py` | `dde6880a95918486117bea9697447810ca7f9b5f452c1aeab2f79628c9a9b768` |
| M | `tools/m0/p1_av_bench.py` | `4476770d63de32b6abec056623731079a284b09f84e77077c111ebb026e0f50e` |
| M | `tools/m0/p1_endurance_monitor.py` | `3ec4aa8aaa53e31fdf200b0fd49db62587cf39736bc1547285b1b9fe6ba11f6c` |
| M | `tools/m0/p1_rate_breakdown.py` | `bd979a23540d78a27e856fbc3a9ec3f2bdf70d5a8b06bc0f1b1bd0f11e11e723` |
| M | `tools/m0/tests/test_av_bench_args.py` | `5138ea3c5aa20960150418aabd59fbf818c17f50519c489c39c31f841de4bea5` |
| A | `tools/m0/tests/test_av_sync_probe.py` | `c9ef3ac121153730164680eb32fefc7f937373c235cc077e61c7f0736e009445` |
| M | `tools/m0/tests/test_p1_rate_breakdown.py` | `7a62536354100f026604f6c75b41f35665b060024b651615a6e21fa8efc045d1` |
| M | `tools/m0/tests/test_p1_tools.py` | `e5969d65fc819a6a57bec58338eec5b8dd450255e8a2ed62b0cafe071147af11` |

To check a file: `git show <commit>:<path> | sha256sum`. Installed on the Jetson by the revision: `tools/jetson/box2_stream.py` only (as `~/box2-stream/box2_stream.py`, listed in `docs/hotfix/p1r/expected-after-p1r.sha256`).

## 7. Remaining uncertainties

- **The Jetson's root cause.** The revision removes the reproduced mechanism and records the next stall's time
  and kind. Whether that mechanism is what happened on Dec 11 is not established.
- **FFmpeg 8.0.1 on ARM64** may queue inputs differently from 9.0.2 on x86.
- **CPU cost.** The timing adds a few counters per write and one 20 ms sleeper thread; the bench measured no
  speed change on x86. On the Jetson, the monitor's resource section will show it.
- **After an audio loss over 1 s** the picture holds for about as long as the loss to re-align, and the
  broadcast falls behind real time by the lost audio.
- **The 57 discards** are not explained, and the revision does not reduce them.
- **A full microphone queue adds delay.** After a burst from the reader (not a resync), the queue can stay
  deeper than usual and the microphone runs up to 200 ms late. The revision records the queue's high-water
  mark; only the encoded sync check shows the delay.
- **A narrower margin to the level bound.** The revision's sampled writer offset sits at −100/−50 ms by
  construction (§3), 50 ms from the −150 ms bound. A late mixer tick on the Jetson at a sampling moment could
  fail the bound although the encoded sync is fine. The bound is kept as the owner set it; a failure is to be
  read against the timing section, not explained away.
- **Slow renders.** If the Jetson's renders often take longer than 100 ms, the repeat criterion fails in either
  version, and the revision's writer offset spread can exceed 100 ms (§3). The timing repair does not make
  rendering faster; that would be separate work.
- **Underruns after a revocation.** The underrun counter (unchanged since `5e74895`) also counts the first
  second after room audio is revoked, about 20 per change. If a revocation falls inside a monitored set, the
  in-set check counts them. Whether Dec 11's one in-set underrun was of this kind is not known.
- **The encoded sync** depends on the phone's own screen-to-speaker timing (typically a few tens of
  milliseconds) and is measured once per qualification. The probe's `--roi auto` has been exercised only on
  synthetic x86 recordings; on a real camera picture it may not find the card, which gives INCONCLUSIVE,
  never a PASS. It also needs the card on screen for most of the analysed span.
- **Unchanged and still open:** the watchdog stalls (M3); H1, the installer's unguarded `ROLLBACK.sh`; H2–H4.

## 8. Physical qualification (proposed; not authorized)

`docs/runbooks/P1_REVISION_QUALIFICATION.md`:

1. The show-start fix first, with its own approval (`--target show-start`), so production is `c74ccbb`.
2. CP0–CP6 with `--target p1r`, inside the same time guards.
3. CP7: the smoke test with the level bound, plus the sync card during the public rehearsal and a 150 s clip.
4. CP8–CP9 as for P1, then the encoded sync analysed on the local clip and on the Twitch VOD.
5. Acceptance needs all of: the smoke test, the endurance verdict after the recording checks, the three phone
   checks, the VOD analysis, and the encoded sync PASS on both recordings. INCONCLUSIVE is not acceptance.
6. Rollback only with `p1_install.py rollback --target p1r` (back to `c74ccbb`, the show-start fix kept).
