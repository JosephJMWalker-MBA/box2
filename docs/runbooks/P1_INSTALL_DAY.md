# P1 hotfix install day: preserve, install, verify, smoke test, endurance test, roll back

This page is for the owner, at the Jetson. Every command on it is meant to be copied exactly.

**What is approved (owner, 2026-12-08).** A controlled installation of exactly the P1 hotfix `5e74895`.
That commit sits on the Issue #14 hotfix `c74ccbb`, which sits on the deployed revision `ab97b31`. The
installation must happen outside the 9 PM–2 AM production window. It is followed by a pre-show smoke test
and a five-hour endurance test across a real show.

**What has been done so far.** Nothing on this page has been run. The development agent has no access to
the Jetson. Each result below is yours to record, as PASS, FAIL or NOT RUN, with what you saw.

**What the hotfix repairs:**

- the slow-motion broadcast: the encoder got less than one second of video per second, viewers saw the
  loading spinner, and the delay grew;
- the choppy microphone, which followed from the slow broadcast;
- the 9 PM show start (Issue #14).

**What it does not repair.** It does not fix the 20-second "no new video" watchdog restarts. It only makes
each restart name its cause. A test night without one is not a fix. That class stays open (M3, independent
output recovery).

**What it does not touch:**

- camera direction, PTZ presets (16, 17, 18 and the others) and calibration;
- `config.json`, `ticker.json`, `jokes.json` and `state.json`;
- the encoder settings and the privacy gates.

The installer never overwrites the owner files. Section 4 proves it with their hashes.

Plan the day so that installing, verifying and the smoke test all finish by **8:30 PM**. Start in the early
afternoon, so that a rollback (section 9) is still possible before the show. If any step's result differs
from what the page says to expect, stop. If the program is already installed, roll back (section 9). Then
send the output.

---

## 0. Once per terminal

Open one terminal on the Jetson (keyboard or SSH) and use it for the whole procedure. These two lines set
the folder for this install's records and a guard that refuses to go on during the show window. Run them
again whenever you open a new terminal:

```bash
P=~/box2-p1-install; mkdir -p "$P" && chmod 700 "$P" && echo "records in $P"
```

```bash
box2_window_ok() { h=$(TZ=America/New_York date +%H%M); if [ "$h" -ge 0230 ] && [ "$h" -lt 2030 ]; then echo "OK: $h in New York, outside the show window"; else echo "STOP: $h in New York is within 8:30 PM-2:30 AM. Do not install now."; return 1; fi; }
```

```bash
alias box2-stream='python3 ~/box2-stream/box2_stream.py'; box2_window_ok
```

The guard keeps 30 minutes clear on each side of the show window. Every production step below begins with
`box2_window_ok &&`, so that step does nothing during that time.

## 1. Get the tools and the exact hotfix (no production change)

The tools live on the development branch in `~/box2-p1`. The hotfix goes into its own folder,
`~/box2-p1-hotfix`.

If `~/box2-p1` does not exist yet:

```bash
git clone --branch claude/practical-gates-mq8k03 https://github.com/JosephJMWalker-MBA/box2.git ~/box2-p1
```

If it exists, bring it up to date:

```bash
git -C ~/box2-p1 checkout claude/practical-gates-mq8k03 && git -C ~/box2-p1 pull --ff-only origin claude/practical-gates-mq8k03
```

Check the hotfix file:

```bash
sha256sum ~/box2-p1/docs/hotfix/p1/p1-hotfix.bundle
```

**Expect** `200b10de99d95b082e85759f054d858ae44911662faff072b1ff20d7a7c69c4a`. If it differs, stop.

Then create the hotfix folder. If `~/box2-p1-hotfix` already exists from an earlier attempt, first check
that `git -C ~/box2-p1-hotfix rev-parse HEAD` prints `5e748955cfe61cf96d85abe5da11cd3367fa49af` and skip
this command.

```bash
cd ~/box2-p1 && git fetch docs/hotfix/p1/p1-hotfix.bundle p1-hotfix && git worktree add --detach ~/box2-p1-hotfix FETCH_HEAD && git -C ~/box2-p1-hotfix log -3 --format='%H %s'
```

**Expect** exactly these three lines, in this order:

```
5e748955cfe61cf96d85abe5da11cd3367fa49af P1 hotfix: keep the broadcast on the wall clock; delivery counters
c74ccbb9f8e02ee087bfe5c71c14305d806ac9c5 Issue #14 hotfix: reliable scheduled show start, owner show controls, truthful output
ab97b31448896e100c8026aa7f90961a50d60d55 M5 evidence: CI runs after the intermittent-test fixes
```

## 2. Preserve everything first (read-only)

Do all of section 2 before section 4. Nothing here changes production, and nothing here restarts.

**2.1 The Dec 7 set evidence** (it changes nothing; any time of day):

```bash
python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py --copy-media --copy-private
```

Write down the folder it prints, `~/box2-p1-evidence-<UTC>/`. `shareable/` is redacted. `private/` holds
media and captions: keep it on the Jetson or a private disk.

Two more sources are kept elsewhere:

- **The Twitch VOD of Dec 7.** Download it on your own computer: Creator Dashboard → Content → Video
  Producer → Dec 7 → Download. Twitch keeps it until about **Dec 14**.
- **The NVR footage of the set.** Use the Reolink app (Playback → Dec 7, 9:40–10:15 PM → download), or
  this command, outside show hours:

```bash
python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py nvr-download --channel 0
```

**2.2 The production logs, in full** (private, never shared):

```bash
journalctl --user -u box2-stream.service -u box2-console.service --since 2026-11-26 --no-pager -o short-iso > "$P/journal-since-2026-11-26.txt"; chmod 600 "$P/journal-since-2026-11-26.txt"; wc -l "$P/journal-since-2026-11-26.txt"
```

**2.3 Installed files, configuration, state, calibration and earlier rollback copies** (one private
archive; recordings are left in place):

```bash
tar -C ~ --exclude='box2-stream/clips' --exclude='box2-stream/sessions' --exclude='box2-stream/music' --exclude='box2-stream/ads' --exclude='box2-stream/stage-beds' --exclude='__pycache__' -czf "$P/box2-stream-before.tar.gz" box2-stream .config/systemd/user && chmod 600 "$P/box2-stream-before.tar.gz" && tar -tzf "$P/box2-stream-before.tar.gz" | wc -l
```

That archive holds:

- every program file;
- `config.json`, including the preset numbers;
- `ticker.json`, `jokes.json`, `state.json`, `status.json` and `audit.jsonl`;
- the `.backup/` folders of earlier installs, with their `ROLLBACK.sh`;
- the systemd units.

Record the hashes:

```bash
cd ~/box2-stream && sha256sum config.json ticker.json jokes.json > "$P/owner-files.sha256" && find . \( -path ./clips -o -path ./sessions -o -path ./music -o -path ./ads -o -path ./stage-beds -o -name __pycache__ \) -prune -o -type f -print0 | sort -z | xargs -0 sha256sum > "$P/all-files-before.sha256" && wc -l "$P/all-files-before.sha256"
```

**2.4 Confirm production is what the hotfix was built on:**

```bash
cd ~/box2-stream && sha256sum -c ~/box2-p1/docs/hotfix/p1/expected-before-ab97b31.sha256 > "$P/before-check.txt" 2>&1; grep -v ': OK$' "$P/before-check.txt" || echo "ALL OK"
```

**Expect** `ALL OK`. Any other line names a file that differs from `ab97b31`. Then stop and send
`$P/before-check.txt`. It holds file names only, so it is safe to send. The hotfix would first have to be
checked against what is really installed.

**2.5 Camera presets, before** (read-only):

- **Screenshot** the preset list in the Reolink app, with presets 16, 17, 18 and the others.
- Then record the camera's own list. This sends only read (`Get…`) commands to the NVR, then logs out.
  Nothing moves.

```bash
BOX2_HOME=~/box2-stream python3 ~/box2-p1/tools/jetson/box2_stream.py camera-probe --json --out "$P/camera-presets-before.json"
```

If it prints `NOT RUN` or fails, write that down. The screenshot is then the record.

**2.6 The broadcast before the fix** (optional, read-only, about 16 minutes; gives the before figure):

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status > "$P/status-before.txt"; cat "$P/status-before.txt"
```

The deployed code reports no speed or counters ("not reported"). That is expected.

## 3. Stage (no production change)

This runs the hotfix against your real settings without installing it:

- it checks for drift;
- it makes its own private backup;
- it stages the program in a separate folder;
- it does a short dry run.

```bash
box2_window_ok && python3 ~/box2-p1-hotfix/tools/deploy/owner_stage_and_collect.py 2>&1 | tee "$P/stage.log"
```

**Expect** `No FAIL.` near the end. Keep the private folder it names. If it prints `FAIL:`, stop and send
the redacted `.tar.gz` it names.

## 4. Install (production change: approved; outside 9 PM–2 AM; nobody on stage)

The install copies the program files and makes a backup with a `ROLLBACK.sh`. It is run **without**
`--restart`: the broadcast keeps running the old code until section 5, so a problem found here never
reaches viewers.

```bash
box2_window_ok && cd ~/box2-p1-hotfix && ./tools/jetson/install_service.sh 2>&1 | tee "$P/install.log"; grep -n "backup:\|Roll back\|preflight reported problems\|FAIL" "$P/install.log"
```

**Expect:**

- a `backup:` line and a `Roll back the program files with: bash …/ROLLBACK.sh` line;
- no `preflight reported problems` line;
- no `FAIL`.

If the preflight reported problems, roll back (section 9; no restart is needed) and send `$P/install.log`.

**Verify the deployed files:**

```bash
cd ~/box2-stream && sha256sum -c ~/box2-p1/docs/hotfix/p1/expected-after-5e74895.sha256 > "$P/after-check.txt" 2>&1; grep -v ': OK$' "$P/after-check.txt" || echo "ALL 35 FILES OK"; head -1 ~/box2-stream/INSTALLED_FROM.txt; sha256sum -c "$P/owner-files.sha256"
```

**Expect:**

- `ALL 35 FILES OK`;
- a line ending in `from 5e748955cfe61cf96d85abe5da11cd3367fa49af`;
- `config.json: OK`, `ticker.json: OK` and `jokes.json: OK`, which shows the owner files are untouched.

## 5. Start the broadcast on the new code (production restart)

```bash
box2_window_ok && systemctl --user daemon-reload && systemctl --user restart box2-stream.service && sleep 90 && systemctl --user is-active box2-stream.service
```

**Expect** `active`. If you use the Director Console, restart it as well, so it runs the same version.
Check whether it is running first:

```bash
systemctl --user is-active box2-console.service
```

Only if that prints `active`:

```bash
box2_window_ok && systemctl --user restart box2-console.service
```

**Status check** (read-only; use it any time from now on):

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status | tee "$P/status-after.txt"
```

**Expect:**

- `installed from 5e748955…`;
- `state live`;
- `speed (60 s)` between 0.99 and 1.01;
- a `frames` line and an `audio` line with numbers, not dashes. If they show dashes, the old code is
  still running;
- the hottest temperature well under 85 C.

The `last 12 h` line also counts restarts from before the install.

Then:

```bash
box2-stream show status
```

```bash
box2-stream preflight
```

**Expect** `READY` from `show status` (outside the show window), and no `FAIL` from `preflight`.

## 6. Pre-show smoke test (about 25 minutes; finish before 8:30 PM)

The smoke test has two halves:

- **Automated.** The monitor measures for 20 minutes: pacing, microphone, A/V writer offset, repeated
  pictures, watchdog, resources, and privacy in private mode.
- **Manual.** You do the seven checks. The monitor writes them into its folder as `manual_checks.md`.

**The public rehearsal puts the room on Twitch.** Only people who agreed to be on air may be in the room
while it runs. It ends on its own after 15 minutes.

Start the monitor:

```bash
cd ~ && nohup python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py smoke --minutes 20 --expect-commit 5e74895 > ~/p1-smoke.log 2>&1 &
```

Then, in this order, with a phone **off the venue Wi-Fi** watching the channel at Source quality:

| Minute | Do | Checks (in `manual_checks.md`) |
|---|---|---|
| 0–2 | nothing (standby, as scheduled) | — |
| 2–4 | `box2-stream private`, then `box2-stream mode`; after 2 minutes `box2-stream auto` | 6 (privacy): house programming only; also check in the Reolink app that the NVR, SD card and cloud are not recording the room |
| 4–19 | `box2-stream rehearse --public 15` | — |
|  | talk at the stage microphone for 2 minutes | 1 (microphone) |
|  | hold a clock up to the camera; watch the phone for 10 minutes | 2 (pacing) |
|  | clap three times in view, then `box2-stream clip 60 smoke-clap` | 3 (A/V sync) |
|  | walk on stage, move, walk off | 4 (camera direction); compare the preset list with your screenshot |
|  | `box2-stream record start`, 60 s, `box2-stream record stop`, `box2-stream sessions` | 6 (recording) |
|  | `box2-stream dj ad-now` | 7 (programming) |
| 19– | the rehearsal ends by itself (or `box2-stream done`), then `box2-stream show status` | 5 (transitions): standby again, READY |

When the monitor is done (`tail -n 3 ~/p1-smoke.log` shows the verdict), read the report and fill in the
manual checks:

```bash
cat ~/p1-smoke.log; ls -d ~/box2-p1-smoke-*
```

**The smoke test passes when both of these hold:**

- the automated verdict is PASS. INCOMPLETE is acceptable only when every REVIEW item has been looked at
  on the Jetson and recorded as fine;
- all seven manual checks are PASS.

| Smoke result | Do |
|---|---|
| pacing, audio or picture **FAIL** | roll back now (section 9), then send the report |
| **watchdog** FAIL only (a 20 s stall during the smoke test) | do not roll back for this alone: the old code has the same stall (Dec 6: three of them) and is slow as well. Send the report; you decide whether to run the show on the hotfix |
| a manual check FAILs | camera direction, privacy or the show start: roll back. Anything else: send what you saw before deciding |

## 7. The five-hour endurance test (the show night)

Start the monitor at **8:50 PM**. It runs 5.3 hours, until about 2:10 AM, so it covers the 9:00 PM start
and the 2:00 AM end. It is read-only. It runs with low priority, so it gives way to the broadcast.

```bash
cd ~ && nohup python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py run --hours 5.3 --expect-commit 5e74895 > ~/p1-endurance.log 2>&1 &
```

During the show:

- **9:05 PM, about 11:30 PM and about 1:50 AM.** On a phone off the venue network, watch for 5 minutes:
  no spinner and no audible gap. Write down *Latency to broadcaster* (player settings → Advanced → Video
  stats). It must not grow by more than 2 s between the three checks.
- **During a set.** The automated framing follows the performer.
- **Any time,** to check the status or that the monitor is still running:

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status
```

```bash
pgrep -af p1_endurance_monitor >/dev/null && echo "monitor running" || echo "monitor NOT running"
```

After 2:10 AM the report is in `~/p1-endurance.log` and in `~/box2-p1-endurance-<UTC>/report.md`. Then
do these:

1. **Presets, after:**

   ```bash
   BOX2_HOME=~/box2-stream python3 ~/box2-p1/tools/jetson/box2_stream.py camera-probe --compare ~/box2-p1-install/camera-presets-before.json --out ~/box2-p1-install/camera-presets-after.md
   ```

2. **The VOD.** Download the night's Twitch VOD and analyse it on your computer. It prints audio dropouts,
   video timestamp gaps, decode errors, and repeated and frozen pictures in the camera area:

   ```bash
   python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py analyse ~/Downloads/<VOD file>.mp4 > vod-analysis.json
   ```

3. **Twitch Inspector** (inspector.twitch.tv): note disconnects and whether the bitrate stays steady.

To judge the saved samples again:

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py report ~/box2-p1-endurance-<UTC>
```

## 8. Reading the result, and what counts as physical acceptance

The report has separate sections. Keep them apart when you read it:

| Section | Problem | What it means |
|---|---|---|
| Frame pacing | slow-motion broadcast | **repaired by the hotfix**: every minute ≥ 0.99 of real time; ≤ 5 s behind over the night; no stall over 1 s; A/V writer offset steady |
| Microphone and audio | choppy speech | **repaired by the hotfix**: discarded microphone chunks and underruns ≤ 0.1 %; no mixer resync; no digital-silence holes in the sampled recording |
| Picture | repeats hiding a slow picture | the hotfix repeats the last frame to hold real time. So: repeats ≤ 5 % of frames over the night, and **every minute** ≥ 80 % new pictures. The recording's camera area is checked for repeats and freezes of 1 s or more. Those flags are REVIEW: look at the segment, because a still, denoised stage can read as repeated |
| 20-second watchdog | `no new video for 20 s` restarts | **unresolved**. Each one is listed with its cause: `encoder input blocked` (FFmpeg stopped reading: the Twitch output or the encoder stalled) or `renderer wrote no frame`. Zero in one night is the absence of a stall that night, not a repair |
| Continuity | — | one encoder run (a scheduled VOD rollover is allowed), live throughout, no FFmpeg errors |
| Resources | — | temperature < 85 C; memory never below 10 % available; service memory grows ≤ 256 MB over the night; CPU, GPU and clock are recorded |
| Privacy | — | in private mode, the device reports no room picture, sound, captions or tracking on air. Your phone and ears decide |

**Physical acceptance** needs all four of these:

- the endurance verdict is **PASS**, with every REVIEW looked at and recorded;
- the three phone checks pass;
- the VOD analysis shows no gaps, and no dropout during a set;
- the smoke test passed.

Only then is the next work started: Issue #11, beginning with authenticated terminal controls, continuous
stage illumination and private overtime enforcement.

**If pacing, audio and picture pass but a watchdog stall happened:**

- record it as the open watchdog class (M3), with its cause;
- it is **not** a failure of the P1 repair;
- the night is not accepted as continuous;
- keep the hotfix: rolling back brings the slow-motion broadcast back, and the stall exists in both
  versions;
- you decide whether to accept P1 on pacing and audio alone while M3 is scheduled.

Send these:

- `report.md`;
- `manual_checks.md`;
- the VOD analysis JSON;
- the three latency readings;
- your notes.

Do not send media, captions or the journal file from 2.2.

## 9. Roll back (exact)

The installer's backup folder is named in `$P/install.log`. This restores the previous program files and
unit and removes the file the install added (`box2_showstart.py`). It leaves the owner files alone.

```bash
RB=$(grep -o '/[^ ]*/ROLLBACK.sh' ~/box2-p1-install/install.log | tail -1); echo "$RB"; box2_window_ok && bash "$RB" && systemctl --user daemon-reload && systemctl --user restart box2-stream.service
```

During the show window `box2_window_ok` refuses. If the broadcast is failing in front of viewers, run the
same line without `box2_window_ok &&`: restoring the known previous version is the safer choice.

`ROLLBACK.sh` does not restore the install record `INSTALLED_FROM.txt`, so it would still name
`5e74895`. Put back the record from before the install, from the archive made in 2.3:

```bash
tar -xzf ~/box2-p1-install/box2-stream-before.tar.gz -C ~ box2-stream/INSTALLED_FROM.txt 2>/dev/null || mv ~/box2-stream/INSTALLED_FROM.txt ~/box2-p1-install/INSTALLED_FROM.rolled-back.txt; head -1 ~/box2-stream/INSTALLED_FROM.txt
```

Then verify that production matches the revision before the install:

```bash
cd ~/box2-stream && sha256sum -c ~/box2-p1/docs/hotfix/p1/expected-before-ab97b31.sha256 2>&1 | grep -v ': OK$' || echo "ROLLED BACK: ALL OK"; sha256sum -c ~/box2-p1-install/owner-files.sha256
```

Finally, run these two:

```bash
box2-stream auto
```

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status
```

`auto` is needed because a standby written by the Issue #14 code is treated by the old code as a standby
that holds. `status` should name the earlier revision under `installed from` and show dashes for the
counters, which means the old code is running.

If you also restarted the console in section 5:

```bash
systemctl --user restart box2-console.service
```

## 10. What stays limited after a successful test

- **The watchdog class is open.** The hotfix makes each stall name its cause. Independent output recovery
  (M3) is the fix, and it is not in this hotfix.
- **The monitor sees the device's side only.** What viewers received is shown by:
  - the phone checks;
  - the VOD analysis;
  - Twitch Inspector.
- **The camera's own picture rate is not reported by the device.** A camera that delivers fewer pictures
  than the broadcast rate shows up only in the recording and VOD measurements, which are heuristic and
  flagged as REVIEW.
- **One night is one sample.** A pass shows the repair held under that night's load.
