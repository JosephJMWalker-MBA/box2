# Broadcast reliability (P1): preserve, diagnose, fix, prove

This page is for the owner. It covers the choppy audio and buffering during the Dec 7 9:46 PM set:

1. what to preserve now, in order of how soon it disappears;
2. what the evidence says so far;
3. the production acceptance criteria;
4. the five-hour endurance test;
5. how to install the P1 fix and how to undo it;
6. how to read the results.

**Install day (approved 2026-12-08):** the exact commands for preserving, installing, verifying, the
smoke test, the endurance test and rollback are in `docs/runbooks/P1_INSTALL_DAY.md`, as checkpoints CP0 to
CP9 and R. Use that page, one checkpoint at a time; sections 3 to 5 below give the reasons and the criteria.

Nothing on this page has been run on the Jetson. Each step marked **separate approval** changes production
or the physical room. Passing unit tests and an offline bench are **not** evidence that the real broadcast
works. Only section 4, run on the real system and watched from outside the venue, can show that.

Automated camera direction (performer tracking, shot changes, PTZ presets and calibration) is not changed
by anything here.

## 1. Preserve the Dec 7 evidence now

All of this is read-only. Do it before any restart or install. The sources are listed in the order they
expire.

| Source | Kept for | What it shows | How |
|---|---|---|---|
| Local broadcast ring (`clips/ring`) | **12 hours** (2880 × 15 s segments). The set has very likely been overwritten already. | exactly what the Jetson sent | `box2-stream clips` lists detected sets and saved clips. A clip saved from the set is kept in `clips/saved/`. The capture below copies anything that survived. |
| Twitch VOD (past broadcast) | 7 days by default (14 for Affiliates, 60 for Partners). The stream runs around the clock, so the past broadcast holding the set may have begun before Dec 7; if the days count from its start, it expires earlier than Dec 14. **Do not count on Dec 14.** Download it first. | exactly what viewers received | Creator Dashboard → Content → Video Producer → the Dec 7 broadcast → **Download**. Keep the file on your own computer. |
| NVR recording of the stage camera | until the NVR disk wraps (days to weeks) | the room itself, independent of the stream | Reolink app or client: Playback → Dec 7, 9:40–10:15 PM, the stage channel → download (on the venue's own network; from outside, only outside 8:30 PM–2:30 AM, since it shares the uplink with the broadcast). Alternatively use `nvr-list` and then `nvr-download` below. |
| Journal, status, integrity, audit, set and caption records | journal until rotation; the others are kept | what the Jetson logged and measured | the capture below |

On the Jetson, outside 8:30 PM–2:30 AM only. It changes nothing, but it decodes recordings, and it has no
time guard of its own: check the clock. (`P1_INSTALL_DAY.md`, "First, before the install day".)

```bash
git clone https://github.com/JosephJMWalker-MBA/box2.git ~/box2-p1 && cd ~/box2-p1 && git checkout claude/practical-gates-mq8k03
```
```bash
python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py --copy-media --copy-private
```

The defaults are `--date 2026-12-07 --from 21:30 --to 23:30 --set-start 21:46`. The capture writes
`~/box2-p1-evidence-<UTC time>/`:

- `shareable/`, packed as `.tar.gz`, is redacted and safe to send. It holds:
  - the journal;
  - `speed_probe.json`, a 60-second live speed measurement;
  - the signal-integrity records with the share of time the microphone queue was full;
  - set times, without names;
  - an analysis of every surviving local media file (audio dropouts, video timestamp gaps, decode errors);
  - system load and temperatures;
  - the delivery settings and deployed file hashes.
- `private/` (mode 700) is never packed. It holds copies of the surviving media and the caption lines of
  the window. Keep them; do not send them.

To read the NVR's list of recordings for the window (read-only: log in, search, log out):

```bash
python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py nvr-list --channel 0
```

To download those recordings into `~/box2-p1-nvr-export/` (mode 700; existing files are kept):

```bash
python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py nvr-download --channel 0
```

`--channel` is the stage camera's NVR channel (`nvr_channel` in `config.json`, shown in the capture's
`delivery_config.json`). These two NVR commands have not been run against your NVR. If either fails, use
the Reolink app; nothing else depends on them.

To analyse the downloaded Twitch VOD, on any computer with FFmpeg and a copy of this repository:

```bash
python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py analyse ~/Downloads/<the VOD file>.mp4
```

It prints audio dropouts (short runs of digital silence inside audio) and video timestamp gaps. Send the
printed JSON, not the video.

**Privacy.** The NVR, ring and VOD files show a performer and the room. Keep them private. Never put them,
the captions or the transcripts in GitHub. Any use beyond diagnosis follows the consent rules.

## 2. What the evidence says so far

The full record, with every check and its disposition, is in
`docs/audit/P1_BROADCAST_RELIABILITY_EVIDENCE_2026-12-08.md`.

- **Antigravity's buffering fix, and what came after it.**
  - On Nov 17 (`da62a33`, "resolve Twitch buffering with 10->30 FPS real-time sync") and Nov 18
    (`cb1b697`, "prevent Twitch stream drops"), Antigravity fixed buffering. At that point the renderer
    waited for each camera frame. The camera's own real-time clock therefore set the pace: after a slow
    frame, the frames buffered meanwhile were read at once and nothing was lost. The audio came from the
    same camera stream, so sound and picture stayed in step by construction. That is the last known-good
    broadcast design in the repository.
  - On Nov 26 (`3bf7146`, "marathon stream mode, auto-ducking show audio mixer"), Antigravity replaced
    both. A background reader now keeps only the latest camera frame. The renderer times itself with
    `sleep(interval − elapsed)`, and audio comes from a separate mixer that runs on the wall clock.
  - That design is unchanged in `41a3122` (recorded as deployed at takeover), in `ab97b31` (deployed; you
    verified the script hash) and on the development branch. So the regression is Antigravity's own
    Nov 26 change, made after its fix. It is not in the work since takeover.
- **Unchanged since the fix:**
  - the encoder command (x264 veryfast/zerolatency, CBR, 2-second keyframes, AAC 128k);
  - the output order (Twitch first, local ring second; only the ring may fail);
  - the 20-second watchdog.

  No committed transport fix was removed. If Antigravity changed audio or buffering on the Mac without
  committing it, it is in `~/.gemini/antigravity` there and still has to be compared (section 2a).
- **How the Nov 26 design produces both symptoms.** The renderer sleeps `interval − elapsed` after each
  frame, so every slow frame and every oversleep is lost for good. The encoder then makes less than one
  second of broadcast per second:
  - on Dec 6, at 10:20 PM, you measured **29.54 of 30 fps**, which is **0.985 of real time**, about 54 s
    lost per hour;
  - Twitch players then run out of buffer and show the loading spinner;
  - the audio mixer runs on the wall clock, so its audio backs up behind the late video in FFmpeg's queue.
    The mixer then blocks, and the 250 ms microphone queue overflows and throws speech away. That is
    choppy audio.

  A live set makes frames slower (tracking, captions, camera moves), so the loss is worst exactly then.
- **Not yet confirmed for Dec 7.** The capture in section 1 answers it:
  - `speed_probe.json` below 0.99 confirms it;
  - so does `mic_queue_full_fraction` well above 0;
  - so do the same dropouts in the local recording and in the VOD.
- **A second, separate failure class.** The 20-second "no new video" watchdog restarts you saw on Dec 6
  (16:21, 18:59 and 20:05) drop the Twitch connection. Each one is a loading screen for every viewer. The
  P1 fix does not change them. It only makes each restart name which side stalled, the renderer or
  FFmpeg's output (see section 6). Independent output recovery (M3) remains the separately reviewed task
  you scoped on Dec 6.

### 2a. Comparing with Antigravity's uncommitted work (on the Mac)

Antigravity's records are on your Mac, not in GitHub. To compare them, run this on the Mac. It is
read-only and lists only file names and dates:

```bash
grep -rlis -e "buffer" -e "choppy" -e "bufsize" -e "tee" -e "audio" ~/.gemini/antigravity 2>/dev/null | head -50
```

If it finds a changed `box2_stream.py`, keep it. M0's `m0_antigravity_preserve.py` copies it with hashes.
Then compare it with `ab97b31` using `tools/m0/drift_compare.py`.

## 3. Production acceptance criteria

All of these must pass on the real system, under a real show load, over one continuous five-hour run.

| # | Criterion | Required | Measured by |
|---|---|---|---|
| A1 | Continuous | live in every 10 s sample; one encoder run (a scheduled VOD rollover is allowed); 0 FFmpeg error lines | endurance monitor, *continuity* |
| A2 | Real time | every 60 s window ≥ 0.99 media s per wall s; ≤ 5 s behind over the whole run; 0 frame-clock schedule resets (no stall over 1 s); A/V writer offset spread ≤ 100 ms and every live sample within ±150 ms (level bound, added Dec 12: a steady −400 ms passed the spread check alone); encoded A/V sync measured separately at qualification (`P1_REVISION_QUALIFICATION.md`) | endurance monitor, *pacing* |
| A3 | Clean microphone | **during sets** (a performer framed, room audio on air): 0 discarded microphone chunks, 0 underruns, 0 microphone interruptions, each event listed with its time. Over the whole run, while room audio is on air: discarded chunks ≤ 0.1 %; underruns ≤ 0.1 %; mixer resyncs 0; 0 digital-silence holes in the recorded ring segments (analysed after the show) | endurance monitor, *audio*; `analyse-ring` |
| A4 | Repeats do not hide a slow picture | repeated frames ≤ 5 % of frames sent over the run; **every minute** ≥ 80 % new pictures; in the recording's camera area while the room is on air, no segment below 80 % new pictures and no freeze of 1 s or more (REVIEW: look at a flagged segment); 0 timestamp gaps and decode errors | endurance monitor, *picture*; `analyse-ring` for the recording |
| A5 | Watchdog (separate, unresolved) | 0 "no new video for 20 s" restarts, each listed with its cause; 0 encoder exits | endurance monitor, *watchdog* |
| A6 | Resources | every thermal zone < 85 °C; memory available ≥ 10 % throughout; service and FFmpeg memory grow ≤ 256 MB; CPU, GPU and clock recorded | endurance monitor, *resources* |
| A7 | Installed revision | `INSTALLED_FROM.txt` names `5e74895` | endurance monitor (`--expect-commit`) |
| B1 | Viewers: no buffering | phone **off the venue network**, Twitch Source quality, 5 minutes at the start, middle and end: no loading spinner; no audible gap; *Latency to broadcaster* (player settings → Advanced → Video stats) does not grow by more than 2 s between the three checks | you, watching |
| B2 | Viewers: the VOD | the five-hour Twitch VOD through `analyse`: 0 video timestamp gaps; no audio dropout during a performer's set; at most 2 per hour elsewhere, each one listened to and explained; repeated and frozen pictures in the camera area looked at | `p1_broadcast_capture.py analyse` |
| B3 | Ingest health | Twitch Inspector (inspector.twitch.tv) for the session: no disconnects; bitrate steady at the configured value | you |
| B4 | Camera direction preserved | during at least one live set, automated framing follows the performer as it did on Dec 7; presets 16, 17, 18 and the others unchanged | you, watching; `camera-probe --compare` and the Reolink app before the install and after the test |
| C1 | Smoke test before the show | the automated smoke verdict and the seven manual checks (`P1_INSTALL_DAY.md`, CP7) | `p1_endurance_monitor.py smoke` and you |

The test fails if any criterion fails. It is **incomplete** if a criterion could not be measured, or if
a REVIEW item has not been looked at. For example, the code before the P1 fix does not report the A2 to
A4 counters.

**These are the venue's criteria, not the automated tests'.** The CI bench test of the frame clock
(`tools/jetson/tests/test_p1_frame_clock.py` on the development branch) tolerates one microphone gap of up
to 60 ms, because shared cloud test machines pause processes at random. That tolerance applies to the test
only. The original bench criterion, 0 gaps and 0 discarded chunks, is kept in the evidence record (K4, K27),
and the hotfix's own copy of the test still asserts it. A3 during sets is that original standard, applied
to the real microphone on the real Jetson.

A5 is kept apart on purpose. The hotfix repairs A2 to A4 (the slow-motion broadcast and the choppy
microphone). It does not repair the 20-second watchdog stalls. It only makes each one name its cause. A
stall during the test fails continuity, but it is not evidence against the P1 repair. A night without a
stall is not evidence that the stalls are fixed.

## 4. The five-hour endurance test (separate approval: physical, live)

Run it across a real show window (9 PM–2 AM) after the fix is installed (section 5). That way it includes
the midnight crossing, show-time transitions and at least one live set.

1. **8:50 PM.** Start the monitor (`P1_INSTALL_DAY.md`, CP8). It is read-only and light. It reads
   `status.json`, the journal, the name, size and time of the newest ring segment every 5 minutes, the
   temperatures, and the CPU and memory of the stream service. It decodes nothing during the show, and it
   reports its own CPU use (`monitor_overhead`). It writes `~/box2-p1-endurance-<UTC time>/`.

   ```bash
   cd ~ && nohup sh -c 'python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py run --hours 5.3 --expect-commit 5e74895; echo "endurance exit status $?"' > ~/p1-endurance.log 2>&1 &
   ```

2. **9:05 PM, about 11:30 PM and about 1:50 AM.** Do criterion B1 on a phone off the venue network. Write
   down the three latency readings.
3. **During a set.** Do criterion B4: watch the automated framing.
4. **After 2 AM.** The monitor writes `report.md` and `report.json` and prints the verdict. The recording
   checks stay pending until step 5.
5. **From 2:30 AM, before about 8:30 AM.** Run `analyse-ring` on the folder (`P1_INSTALL_DAY.md`, CP9a). It
   decodes the recorded segments at the lowest priority with one FFmpeg thread, refuses during the show
   window, and re-writes the report with the recording checks. The ring keeps about 12 hours. Then download
   the VOD, run `analyse` on it (B2) and look at Twitch Inspector (B3).
6. Send `report.md`, the `analyse` JSON and your notes for B1, B3 and B4. Do not send media.

To judge again from the saved samples:

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py report ~/box2-p1-endurance-<UTC time>
```

**Baseline first (recommended, read-only, any show night before the install).** Run the same monitor for
one hour with the code that is deployed today:

```bash
cd ~ && nohup python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py run --hours 1 > ~/p1-baseline.log 2>&1 &
```

Its speed result (from 10-minute windows, since today's code has no counters) shows how far behind the
deployed code falls on the real Jetson. That is the before-and-after evidence the fix needs.

## 5. Installing the P1 fix and undoing it (separate approval: production change)

The fix is in `docs/hotfix/p1/`. That folder's README lists file hashes and the exact commits. It is one
file, `box2_stream.py`. It changes the frame schedule, adds delivery counters to `status.json`, and makes
the watchdog name the stalled side. It changes none of these:

- encoder settings, bitrate and the output order;
- camera direction, presets and calibration;
- privacy gates, consent and configuration.

It comes in two forms:

- `p1-hotfix.bundle` holds the P1 commit on top of the Issue #14 hotfix (`c74ccbb`). This is the
  recommended form, since that fix is also undeployed.
- `0001-p1-frame-clock.patch` applies to `ab97b31` alone or on top of `c74ccbb`.

**Use `docs/runbooks/P1_INSTALL_DAY.md`.** It has the exact commands, as checkpoints. They are run by
`tools/deploy/p1_install.py`, which fails closed: it checks every exit status, every manifest (pinned
SHA-256, exact file count) and every file, and it changes nothing when a check is missing or fails. In
brief:

- **Diagnose first.** `p1_install.py diagnose` is read-only and says whether everything is ready.
- **Install on a quiet afternoon.** A time guard refuses between 8:30 PM and 2:30 AM, New York time, and
  after each step's last safe start (install by 7:30 PM, rollback by 8:20 PM). There is no override.
- **Preserve first:**
  - the Dec 7 capture;
  - the full journal;
  - a private archive of `~/box2-stream`, with configuration, state, calibration and earlier rollback
    copies;
  - hashes of the owner files;
  - the camera preset list.
- **Confirm production is `ab97b31`.** Check it with `docs/hotfix/p1/expected-before-ab97b31.sha256`.
- **Stage.** Run `owner_stage_and_collect.py`.
- **Install without `--restart`.** The broadcast keeps the old code until the files have been checked:
  - against `docs/hotfix/p1/expected-after-5e74895.sha256`, all 35 files;
  - against `INSTALLED_FROM.txt`;
  - the owner files must be unchanged.
- **Only then restart.** Check `p1_endurance_monitor.py status`, then run the smoke test.
- **Rollback** is `p1_install.py rollback`, outside the window only. It restores the program files, the
  unit and `INSTALLED_FROM.txt` from a source it has verified first (the CP3 archive, or else the
  installer's backup), checks all 34 files, and only then reloads and restarts. It tells you whether to run
  `box2-stream auto`; it never runs it. The installer's own `ROLLBACK.sh` does not restore
  `INSTALLED_FROM.txt` and has no time guard: do not use it unless told to.

The fix writes no new state and needs no new configuration. Rolling back needs no clean-up beyond those
steps.

## 6. Reading the results

| What you see | What it means | Next step |
|---|---|---|
| `speed_60s` ≥ 0.99, `audio_health` clean, but the phone buffers or the VOD has gaps | the Jetson delivered on time; the loss is between the Jetson and viewers (venue uplink, Twitch ingest) | Twitch Inspector, upload bandwidth against the configured bitrate plus 128k audio |
| `speed_60s` < 0.99 with `frame_clock.resets` climbing | the process stalls for more than 1 s at a time (camera reconnect, disk, memory) | journal around those times |
| `frame_clock.repeated` > 5 % of frames sent, or a minute below 80 % new pictures | the renderer is slower than its frame rate; the broadcast keeps time but the picture is less smooth. The speed alone would hide this | owner decision: fewer per-frame features, or a lower render rate |
| recording segments flagged REVIEW for repeats or freezes while the speed is fine | the camera may be delivering fewer pictures than the broadcast rate, or stopped for a moment; a still, denoised stage can also read this way | look at the segment on the Jetson; camera stream settings |
| `mic_chunks_dropped` climbing while speed is fine | the mixer is starved of CPU | system load in the report |
| journal: `no new video for 20 s (encoder input blocked …)` | FFmpeg stopped reading: its Twitch output or the encoder stalled | network at that time; the M3 independent-output work |
| journal: `no new video for 20 s (renderer wrote no frame …)` | the renderer itself hung | journal lines before it |
