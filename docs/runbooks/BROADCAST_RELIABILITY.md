# Broadcast reliability (P1): preserve, diagnose, fix, prove

This page is for the owner. It covers the choppy audio and buffering during the Dec 7 9:46 PM set:

1. what to preserve now, in order of how soon it disappears;
2. what the evidence says so far;
3. the production acceptance criteria;
4. the five-hour endurance test;
5. how to install the P1 fix and how to undo it;
6. how to read the results.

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
| Twitch VOD (past broadcast) | 7 days by default, so until about **Dec 14**. Longer for Affiliates and Partners. | exactly what viewers received | Creator Dashboard → Content → Video Producer → the Dec 7 broadcast → **Download**. Keep the file on your own computer. |
| NVR recording of the stage camera | until the NVR disk wraps (days to weeks) | the room itself, independent of the stream | Reolink app or client: Playback → Dec 7, 9:40–10:15 PM, the stage channel → download. Alternatively use `nvr-list` and then `nvr-download` below. |
| Journal, status, integrity, audit, set and caption records | journal until rotation; the others are kept | what the Jetson logged and measured | the capture below |

On the Jetson, outside show hours or during one (it changes nothing):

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
| A1 | Continuous | live in every 10 s sample; one encoder run; 0 watchdog restarts; 0 FFmpeg error lines | endurance monitor |
| A2 | Real time | every 60 s window ≥ 0.99 media s per wall s; ≤ 5 s behind over the whole run | endurance monitor (`speed_60s`, `out_time`) |
| A3 | Clean audio at the source | microphone chunks discarded ≤ 0.1 %; underruns ≤ 0.1 %; mixer resyncs 0; A/V writer offset spread ≤ 100 ms | endurance monitor (`audio_health`) |
| A4 | Renderer keeps up | 0 schedule resets (no stall over 1 s); repeated frames ≤ 5 % of rendered | endurance monitor (`frame_clock`) |
| A5 | Clean local recording | 0 audio dropouts in the ring segments sampled every 10 minutes | endurance monitor |
| A6 | Thermal | every zone < 85 °C | endurance monitor |
| B1 | Viewers: no buffering | phone **off the venue network**, Twitch Source quality, 5 minutes at the start, middle and end: no loading spinner; no audible gap; *Latency to broadcaster* (player settings → Advanced → Video stats) does not grow by more than 2 s between the three checks | you, watching |
| B2 | Viewers: the VOD | the five-hour Twitch VOD through `analyse`: 0 video timestamp gaps; no audio dropout during a performer's set; at most 2 per hour elsewhere, each one listened to and explained | `p1_broadcast_capture.py analyse` |
| B3 | Ingest health | Twitch Inspector (inspector.twitch.tv) for the session: no disconnects; bitrate steady at the configured value | you |
| B4 | Camera direction preserved | during at least one live set, automated framing follows the performer as it did on Dec 7; presets 17 and 18 and the others unchanged | you, watching; the preset list in the Reolink app before the install and after the test (the fix does not touch camera code) |

The test fails if any criterion fails. It is **incomplete** if a criterion could not be measured. For
example, the code before the P1 fix does not report the A3 and A4 counters.

## 4. The five-hour endurance test (separate approval: physical, live)

Run it across a real show window (9 PM–2 AM) after the fix is installed (section 5). That way it includes
the midnight crossing, show-time transitions and at least one live set.

1. **8:45 PM.** Start the monitor. It is read-only: it reads `status.json`, the journal, the newest ring
   segment and the temperatures, and writes `~/box2-p1-endurance-<UTC time>/`.

   ```bash
   nohup python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py --hours 5 > ~/p1-endurance.log 2>&1 &
   ```

2. **9:05 PM, about 11:30 PM and about 1:50 AM.** Do criterion B1 on a phone off the venue network. Write
   down the three latency readings.
3. **During a set.** Do criterion B4: watch the automated framing.
4. **After 2 AM.** The monitor writes `report.md` and `report.json` and prints the verdict. Then download the
   VOD, run `analyse` on it (B2) and look at Twitch Inspector (B3).
5. Send `report.md`, the `analyse` JSON and your notes for B1, B3 and B4. Do not send media.

To judge again from the saved samples:

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py report ~/box2-p1-endurance-<UTC time>
```

**Baseline first (recommended, read-only, any show night before the install).** Run the same monitor for
one hour with the code that is deployed today:

```bash
nohup python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py --hours 1 > ~/p1-baseline.log 2>&1 &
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

The procedure is the same as for Issue #14 (`SHOW_START.md` §3), outside 9 PM–2 AM, with nobody on stage:

The hotfix goes in its own folder, `~/box2-p1-hotfix`. `~/box2-p1` stays on the development branch,
because the capture and the endurance monitor live there, not in the hotfix.

```bash
cd ~/box2-p1 && git fetch docs/hotfix/p1/p1-hotfix.bundle p1-hotfix && git worktree add --detach ~/box2-p1-hotfix FETCH_HEAD && git -C ~/box2-p1-hotfix log -3 --format='%H %s'
```

Check the three lines printed:

- the first must be the P1 commit named in the README;
- the second must start with `c74ccbb`;
- the third must start with `ab97b31`.

Then stage it. This is not a production change: it runs a drift check, a backup and a staged dry run.

```bash
python3 ~/box2-p1-hotfix/tools/deploy/owner_stage_and_collect.py
```

Install it (production change):

```bash
cd ~/box2-p1-hotfix && ./tools/jetson/install_service.sh --restart
```

Write down the `ROLLBACK.sh` line it prints. Then verify that the new counters appear:

```bash
python3 -c "import json,os;d=json.load(open(os.path.expanduser('~/box2-stream/status.json')));print(d.get('speed_60s'),d.get('frame_clock'),d.get('audio_health'))"
```

After a minute this prints a speed near 1.0 and two sets of counters. If it prints `None None None`, the old
code is still running.

### Rollback

```bash
bash ~/box2-stream/.backup/<UTC time>/ROLLBACK.sh && systemctl --user daemon-reload && systemctl --user restart box2-stream.service
```

The fix writes no new state and needs no new configuration, so rolling back needs no clean-up.

## 6. Reading the results

| What you see | What it means | Next step |
|---|---|---|
| `speed_60s` ≥ 0.99, `audio_health` clean, but the phone buffers or the VOD has gaps | the Jetson delivered on time; the loss is between the Jetson and viewers (venue uplink, Twitch ingest) | Twitch Inspector, upload bandwidth against the configured bitrate plus 128k audio |
| `speed_60s` < 0.99 with `frame_clock.resets` climbing | the process stalls for more than 1 s at a time (camera reconnect, disk, memory) | journal around those times |
| `frame_clock.repeated` > 5 % of `rendered` | the renderer is slower than its frame rate; the picture is less smooth but the broadcast keeps time | owner decision: fewer per-frame features, or a lower render rate |
| `mic_chunks_dropped` climbing while speed is fine | the mixer is starved of CPU | system load in the report |
| journal: `no new video for 20 s (encoder input blocked …)` | FFmpeg stopped reading: its Twitch output or the encoder stalled | network at that time; the M3 independent-output work |
| journal: `no new video for 20 s (renderer wrote no frame …)` | the renderer itself hung | journal lines before it |
