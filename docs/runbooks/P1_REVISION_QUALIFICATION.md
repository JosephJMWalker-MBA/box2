# P1 revision: install checkpoints and physical qualification

> **Not authorized yet.** Built and tested offline only (Dec 12 approval). Installing it, restarting onto it
> and every physical check below need the owner's separate approval. Nothing here has run on the Jetson.

## What this installs

- **The commit:** `5feca6f` (`5feca6fdc24ee82201aac515e7783862063078f2`), one commit on `5e74895`. In the installed program it changes
  only `box2_stream.py`. The other 34 installed files are byte-identical to `c74ccbb` and to `5e74895`
  (`docs/hotfix/p1r/expected-after-p1r.sha256`).
- **What it changes:**
  - **The audio sets the video's pace.** A new picture is due when the audio written reaches its time. When
    the video is behind, a pass repeats at most 4 pictures; when ahead, it waits, by at most 1 s.
  - **Short stalls are caught up.** After a mixer stall under 1 s, the missed audio is written instead of
    being dropped. Over 1 s it resynchronizes, as before, and the video follows the audio.
  - **When the audio stops, the video does not.** If no audio has been written for 1 s, the video falls back
    to the wall clock (as in `5e74895`) and returns to the audio clock when it resumes.
  - **Microphone authorization is checked per chunk.** Each chunk carries the authorization it was read
    under. A chunk read before a revocation, from another source or under another on-air view is never mixed,
    including during a catch-up.
  - **Timing records.** `status.json` gains a `p1_timing` block: the start-up timeline, the timing of every
    media write (pictures, repeated pictures, audio), scheduling delays, resyncs, catch-ups and clock
    changes. Counters cover the whole process lifetime; the monitor works out the changes within its window.
- **What it does not include:** the stage-occupancy policy and the Friday program engine. Both stay
  standalone. It does not change the watchdog (hazard M3), the camera direction or any setting.

## Order: the show-start fix first

The revision installs **on top of the show-start fix** (`c74ccbb`), never on `ab97b31`:

1. **The show-start fix**, with its own approval (`SHOW_START_INSTALL.md`). Production is then `c74ccbb`.
   Installing it on an earlier day keeps each result attributable, and lets one show night prove the automatic
   start before the timing changes.
2. **This revision**, with its own approval, on a later afternoon.

Undoing them:

- **`rollback --target p1r`** restores `c74ccbb` (all 35 files and `INSTALLED_FROM.txt`). **The show-start fix
  stays.**
- **`rollback --target show-start`** is refused while the revision is installed on top. Undo the revision
  first. Then it restores `ab97b31`, as before.

## How the commands protect production

The same guarded tool as P1 and show-start, with `--target p1r`:

- **Its own records:** `~/box2-p1r-install/`. The P1 and show-start records are never written.
- **Its own worktree:** `~/box2-p1r-hotfix`, from the pinned bundle `docs/hotfix/p1r/p1r-revision.bundle`.
  The history must be exactly `P1R <- 5e74895 <- c74ccbb <- ab97b31`.
- **The same refusals:**
  - nothing from 8:30 PM to 2:30 AM;
  - deadlines: stage by 7:15 PM, install by 7:30 PM, restart by 7:40 PM, rollback by 8:20 PM;
  - never as root; the clock must be synchronized;
  - only one track at a time.
- **Production must be `c74ccbb` first:** all 35 files, and `INSTALLED_FROM.txt` naming `c74ccbb`. On
  `ab97b31` the diagnostic says so and names the show-start fix as the first step.
- **Running-code check after restart:** `status.json` must carry both `frame_clock` and `p1_timing`
  (`c74ccbb` writes neither; `5e74895` writes only `frame_clock`), and `speed_60s` must be about real time.

## CP0. Read-only diagnostic (any time)

```bash
git -C ~/box2-p1 fetch origin claude/practical-gates-mq8k03 && git -C ~/box2-p1 checkout claude/practical-gates-mq8k03 && git -C ~/box2-p1 pull --ff-only origin claude/practical-gates-mq8k03
```

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py diagnose --target p1r
```

Before CP1 the only expected FAIL is `~/box2-p1r-hotfix does not exist yet`. A FAIL on `production` that names
`ab97b31` means the show-start fix is not installed: stop here.

## CP1 to CP6

The same steps as `SHOW_START_INSTALL.md`, with `--target p1r`:

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py fetch-hotfix --target p1r
```

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py preserve --target p1r
```

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py stage --target p1r
```

CP5 changes production files (approval needed; by 7:30 PM; nobody on stage):

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py install --target p1r
```

CP6 restarts the broadcast (approval needed; by 7:40 PM):

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py restart --target p1r
```

The camera-preset record kept for P1 (`~/box2-p1-install/camera-presets-before.json`) is accepted at CP3.

## Before the install day: the sync card

The card is a 2-minute video: every 2.033 s the screen turns white and a 1 kHz beep sounds, together. Make it
on the Jetson outside 8:30 PM–2:30 AM (it takes about a minute and is not part of the broadcast):

```bash
nice -n 19 python3 ~/box2-p1/tools/m0/av_sync_probe.py make-card ~/sync-card.mp4
```

Copy `~/sync-card.mp4` to a phone. Play it full screen at full brightness, with the **built-in speaker**
(Bluetooth off) and the ringer on.

## CP7. Qualification smoke test (about 25 minutes; start by 7:54 PM, ends by 8:15 PM)

The same procedure as `P1_INSTALL_DAY.md` CP7, with two changes.

**1. The monitor expects the revision:**

```bash
cd ~ && nohup sh -c 'python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py smoke --minutes 20 --expect-commit 5feca6f; echo "smoke exit status $?"' > ~/p1-smoke.log 2>&1 &
```

**2. One more step in the public rehearsal (minutes 4–19), after the clap:**

- Stand where a performer would, so the camera frames you and the stage microphone is live. Hold the phone
  with its screen toward the stage camera, about 30 cm from the stage microphone (the wireless microphone if
  it is in use), and play the card for its full 2 minutes.
- Right after it ends:

```bash
box2-stream clip 150s sync-card
```

The `s` matters: a bare number means minutes. Write down the `path` it prints.

### The automated criteria (strict; unchanged except one added)

| Criterion | Limit |
|---|---|
| A/V writer offset, spread | at most 100 ms (unchanged) |
| A/V writer offset, level (**added**) | every live sample within ±150 ms. A steady offset passed the spread check alone; Dec 11's −400 ms would now fail |
| Repeated frames | at most 5 % (unchanged) |
| Microphone discards | at most 0.1 % of chunks over the run; during sets 0 discards, 0 underruns, 0 interruptions (unchanged) |
| Pacing | every minute at least 0.99 of real time (unchanged) |

The CI bench's audio tolerance (one gap up to 60 ms on shared cloud test machines) applies to the CI test
only. It is never a production criterion.

**Expect the revision's writer offset to read −100 or −50 ms, not 0.** The value includes the picture just
written (100 ms), and the revision writes each picture when the audio reaches the previous one. That leaves 50
ms to the −150 ms bound. A failure on the bound is still a failure (roll back); the report's `timing` section
then shows whether a late mixer tick caused it. After slow renders the value moves the other way for a frame or
two (up to +100 or +150 ms in the bench), so if the Jetson's renders often take over 100 ms the spread criterion
can fail, and the repeat criterion with it. The `timing` section's render counts (over 50/100/250 ms) show how
often that happened.

**The report's new `timing` section** shows, per encoder run: the start-up timeline, the write paths over the
process lifetime and within the window, and every stall, resync, catch-up and clock change with its time. A
stall before monitoring began is listed there, not hidden by the window's zero.

**Microphone discards are listed with a cause** (`audio/mic_discard_causes`, INFO): within 2 s of the reader
opening, while the mixer was late, or steady. The cause does not excuse a discard: the 0.1 % limit stands.

### Smoke result

| Result | Do |
|---|---|
| pacing, audio or picture **FAIL** (the level bound included) | roll back now (section R; before 8:20 PM), then send the report |
| **watchdog** FAIL only | as in `P1_INSTALL_DAY.md`: the old code has the same stall. Send the report; you decide |
| a manual check FAILs | camera direction, privacy or the show start: roll back. Anything else: send what you saw first |

## CP8. Endurance (show night)

As `P1_INSTALL_DAY.md` CP8, with `--expect-commit 5feca6f`:

```bash
cd ~ && nohup sh -c 'python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py run --hours 5.3 --expect-commit 5feca6f; echo "endurance exit status $?"' > ~/p1-endurance.log 2>&1 &
```

## CP9. After the show (from 2:30 AM)

**CP9a–CP9d** as in `P1_INSTALL_DAY.md`.

**CP9e: encoded A/V sync, as broadcast.** The writer offset compares what the program wrote into the two
encoder pipes. It leaves out the camera's and microphone's own latency, the encoder and Twitch. This measures
sound minus picture in the output itself. On the Jetson, at the lowest priority:

```bash
nice -n 19 python3 ~/box2-p1/tools/m0/av_sync_probe.py analyse <path from CP7> --roi auto --frame-interval-ms 100 --json ~/box2-p1r-install/sync-local.json; echo "local sync exit status $?"
```

**CP9f: the same 2 minutes in the Twitch VOD.** On your own computer, from the downloaded VOD, give the
minutes of the card's 2 minutes:

```bash
python3 av_sync_probe.py analyse <VOD file>.mp4 --roi auto --frame-interval-ms 100 --start <seconds> --end <seconds> --json sync-vod.json; echo "VOD sync exit status $?"
```

Exit status: 0 PASS, 1 FAIL, 3 INCONCLUSIVE. INCONCLUSIVE is never acceptance: repeat the card at the next
qualification. The card must be on screen for most of what is analysed: the probe sets its brightness and
loudness thresholds from the whole span, so a long stretch without the card hides the flashes and gives
INCONCLUSIVE, not a false PASS. Keep the CP7 clip to the card's 2 minutes plus a few seconds, and in CP9f give
`--start` and `--end` around those 2 minutes. The window is ITU-R BT.1359's acceptability threshold: sound no more than 90 ms before the
picture and no more than 185 ms after it. The probe judges a range that accounts for the 10 pictures per second.

The phone's own screen and speaker are not perfectly simultaneous (typically a few tens of milliseconds).
The measurement includes that, as a viewer would receive it.

## Physical acceptance

All of these:

- the smoke test passed, with the level bound;
- the endurance verdict is PASS after CP9a, with every REVIEW looked at and recorded;
- the three phone checks pass;
- the VOD analysis shows no gaps, and no dropout during a set;
- **CP9e and CP9f both PASS.** A writer offset inside ±150 ms alone does not establish what viewers
  experience.

Only then is Issue #11 started.

## R. Roll back (2:30 AM – 8:20 PM only)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py rollback --target p1r
```

It verifies its source first, restores all 35 `c74ccbb` files and `INSTALLED_FROM.txt`, keeps
`box2_showstart.py`, restarts, and checks that the running code reports `show` and no `frame_clock`.

Never use the `ROLLBACK.sh` that the installer leaves in `~/box2-stream/.backup/` (hazard H1: no time guard,
no source check, and `INSTALLED_FROM.txt` left naming the removed version).

## What stays limited

- **Not the confirmed cause.** The Dec 11 counters show one 0.606 s audio stall and one resync before
  monitoring and a constant −400 ms offset after. A stall reproduced offline produces the same counters. That
  is consistent, not proof: the stall's own cause was not recorded. The revision records it next time.
- **The 57 Dec 11 discards are a separate problem.** Apart from a resync over 1 s (which now also drops the
  microphone audio queued during the dropped time, counted as discards), the revision does not change how many
  chunks are discarded; it records why. If CP7 fails on discards, the timing section says when.
- **Render cost is not addressed.** If the Jetson's renders often take over 100 ms, repeats exceed 5 % in either
  version and the revision's writer offset spread can exceed 100 ms. That needs its own fix.
- **The watchdog stalls (M3)** are unchanged.
- **Offline evidence only.** The bench runs on an x86 development machine with FFmpeg 9.0.2, not on the
  Jetson (FFmpeg 8.0.1), the camera, the network or Twitch.
