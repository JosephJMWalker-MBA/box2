# P1 hotfix install day: checkpoints

This page is for the owner, at the Jetson. Run **one checkpoint at a time**. Read its result before going on.
Each checkpoint has:

- one command (two at CP2 and CP9);
- what a PASS looks like;
- when to stop.

Each install-tool command ends by printing the next checkpoint.

**What is approved (owner, 2026-12-08).** A controlled installation of exactly the P1 hotfix `5e74895`.
That commit sits on the Issue #14 hotfix `c74ccbb`, which sits on the deployed revision `ab97b31`. It must
happen outside the 9 PM–2 AM production window. After it come a pre-show smoke test and a five-hour
endurance test across a real show.

**What has been done so far.** Nothing on this page has been run on the Jetson. The development agent has
no access to it. Each result below is yours to record, as PASS, FAIL or NOT RUN, with what you saw.

**What the hotfix repairs:**

- the slow-motion broadcast;
- the choppy microphone, which followed from it;
- the 9 PM show start (Issue #14).

**What it does not repair.** The 20-second "no new video" watchdog restarts. The hotfix only makes each one
name its cause. That class stays open (M3, independent output recovery).

**What nothing on this page touches:**

- camera direction, PTZ presets (16, 17, 18 and the others) and calibration;
- `config.json`, `ticker.json`, `jokes.json` and `state.json`;
- recordings, the cameras and the NVR settings;
- the encoder settings and the privacy gates.

## How the commands protect production

The install steps are done by one tool, `tools/deploy/p1_install.py`. It **fails closed**: when anything is
missing or uncertain, it stops before changing anything, or it puts back what it changed.

- **Exit status.** Every program it runs has its exit status checked; nothing is piped away. Output that
  should name something must name it: the installer's backup folder, its `ROLLBACK.sh`, `preflight: PASS`,
  `No FAIL.`.
- **Manifests.** A file list is used only if all of these hold:
  - its SHA-256 equals the value built into the tool;
  - every line reads correctly;
  - it lists exactly 34 different files (before the install) or 35 (after).

  A file counts as verified only if it exists, is a regular file and has the listed hash. An empty,
  shortened or altered list is a failure, never a pass.
- **Time.** Commands that change production refuse:
  - as root;
  - when the clock is not synchronized;
  - between **8:30 PM and 2:30 AM** New York;
  - later than their last safe start, which leaves time for the smoke test and a rollback before 8:30 PM.

  | Command | Last start |
  |---|---|
  | `stage` | 7:15 PM |
  | `install` | 7:30 PM |
  | `restart` | 7:40 PM |
  | smoke test (20 minutes) | 7:54 PM; it must end by 8:15 PM |
  | `rollback` | 8:20 PM |

  There is no override.
- **Order.** Each command checks that the previous checkpoint passed. Every result is appended to
  `~/box2-p1-install/checkpoints.jsonl`.
- **Install.** `install` never restarts the broadcast. If any check after the installer fails, it puts back
  the previous files and `INSTALLED_FROM.txt` from the verified archive. No restart is needed then: the
  running broadcast never loaded the new files.
- **Rollback.** `rollback` restores the program files, the unit and `INSTALLED_FROM.txt` (the installation
  record). It uses only a source it has verified first: the CP3 archive, or else the installer's own backup.
  It keeps a copy of what it replaces in `~/box2-stream/.backup/<UTC>-p1-rollback-replaced/`. It checks the
  result before it restarts anything, and it restarts only if the hotfix actually ran.

The read-only commands can be used at any time:

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py diagnose
```

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py checkpoints
```

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status
```

## First, before the install day: the Dec 7 evidence

The Dec 7 evidence is perishable; the install is not. Preserve it as soon as you can, in this order. All of
it is read-only and changes nothing on the Jetson.

1. **The Twitch VOD.** Use your own computer: Creator Dashboard → Content → Video Producer → the past
   broadcast that covers Dec 7, 9:40–10:15 PM → Download. Keep the file private.

   Twitch keeps past broadcasts 7 days by default (14 for Affiliates, 60 for Partners). Because the stream
   runs around the clock, the broadcast holding the set may have begun before Dec 7. If Twitch counts the
   days from that start, it expires earlier than Dec 14. **Do not count on Dec 14.**
2. **The NVR footage.** In the Reolink app: Playback → Dec 7, 9:40–10:15 PM, the stage channel →
   download.
   - On the venue's own Wi-Fi, the download stays on the local network.
   - From outside the venue, it goes up the venue's internet connection, which the broadcast uses. Do that
     only outside 8:30 PM–2:30 AM.
3. **On the Jetson, outside 8:30 PM–2:30 AM:**
   - CP0 below (get the tools, `diagnose`);
   - then **CP2a** only (the Dec 7 capture).

   The capture reads Dec 7's journal, which the system eventually rotates away, and keeps anything of the
   set that survived. The 12-hour local ring has almost certainly overwritten the set itself.

   **The capture has no time guard of its own: check the clock before you start it.** It decodes
   recordings, at the lowest priority.

CP3 accepts an evidence folder captured on an earlier day.

## Then the install day

Plan the install day so that CP4 to CP7 all finish by **8:15 PM**. Start them in the early afternoon. If a
deadline in the table above has passed, the tool refuses that step: pick another day. Do not compress the
steps.

The five-hour test (CP8) needs a show night. `diagnose` says whether tonight is one by the default
schedule. **Tuesday is reserved**, so a Tuesday install is tested on Wednesday night; the hotfix then runs
through a day of standby first.

On the install day:

- run CP0 again;
- then CP1;
- skip CP2a if it is already done;
- then CP2b, CP3 and the rest.

---

## CP0. Get the tools, then run the read-only diagnostic

The tools are on the development branch, in `~/box2-p1`. This writes only that folder.

If `~/box2-p1` does not exist yet:

```bash
git clone --branch claude/practical-gates-mq8k03 https://github.com/JosephJMWalker-MBA/box2.git ~/box2-p1
```

If it exists:

```bash
git -C ~/box2-p1 checkout claude/practical-gates-mq8k03 && git -C ~/box2-p1 pull --ff-only origin claude/practical-gates-mq8k03
```

**The diagnostic.** Run this first. It writes nothing and changes nothing; the tests prove it.

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py diagnose
```

It checks:

- that you are not root;
- the clock, the time left today and whether tonight is a show night;
- that the manifests and the hotfix bundle match their built-in SHA-256;
- the programs it needs;
- `~/box2-stream` against the ab97b31 list (34 files, the unit included);
- `INSTALLED_FROM.txt` and the owner files;
- the preflight of the running program **and** of the hotfix against your real settings;
- disk space;
- that the broadcast is active and live;
- whether the console is running;
- the Dec 7 evidence folder and the checkpoint state.

**PASS:** it ends with `READY.`, exit status 0.

**On the first run, before CP1,** it ends with `NOT READY.` and exactly one FAIL: `hotfix … does not exist
yet`. That one is expected, because CP1 creates the folder.

**STOP if** any other line is FAIL. Typical ones:

- `production` names a file that differs from ab97b31;
- `preflight` fails;
- `broadcast` is not live;
- `time` is too late.

Send the output. It holds no credentials or addresses.

## CP1. The hotfix folder (no production change)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py fetch-hotfix
```

It checks the bundle's SHA-256 and runs `git bundle verify`. Then it creates `~/box2-p1-hotfix` at exactly
`5e748955cfe61cf96d85abe5da11cd3367fa49af`, and checks:

- the history `5e74895 ← c74ccbb ← ab97b31`;
- a clean tree with no extra files;
- that all 35 source files match the after-install manifest;
- that the installer's file lists are the ones the rollback restores.

If the folder exists already, it only checks it.

**PASS:** `PASS.` Then run `diagnose` again: it should end with `READY.`

**STOP if** it prints FAIL. It never changes or removes an existing `~/box2-p1-hotfix`.

## CP2. The Dec 7 evidence and the camera presets (read-only)

**CP2a: the Dec 7 set.** Skip this if you already ran it (see "First, before the install day"). It is
read-only, outside 8:30 PM–2:30 AM only; check the clock, because the capture does not. It analyses at the
lowest priority, with one FFmpeg thread.

```bash
if python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py --copy-media --copy-private; then echo "CP2a PASS"; else echo "CP2a FAIL (exit $?): stop"; fi
```

It prints `Evidence folder: ~/box2-p1-evidence-<UTC>`:

- `shareable/` inside it is redacted;
- `private/` holds media and captions. Keep it on the Jetson or a private disk.

The Twitch VOD and the NVR footage of Dec 7 are kept elsewhere. They should already be downloaded (see
"First, before the install day").

**CP2b: the camera presets, before.** First **screenshot** the preset list in the Reolink app, with presets
16, 17, 18 and the others. Then record the camera's own list. This sends only read (`Get…`) commands to the
NVR and logs out; nothing moves.

```bash
if BOX2_HOME=~/box2-stream python3 ~/box2-p1/tools/jetson/box2_stream.py camera-probe --json --out ~/box2-p1-install/camera-presets-before.json; then echo "CP2b PASS"; else echo "CP2b FAIL (exit $?): the screenshot is the record"; fi
```

**PASS:** both lines say PASS. The probe has never run against your NVR. If CP2b fails, the screenshot is
the record: say so at CP3 with `--presets-screenshot`.

## CP3. Preserve production (read-only for production)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py preserve
```

If CP2b failed and you took the screenshot:

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py preserve --presets-screenshot
```

It writes, all private (mode 600) in `~/box2-p1-install/` (mode 700), never overwriting an earlier record:

- **an archive** of `~/box2-stream` and the systemd user units:
  - every program file;
  - `config.json` (presets and calibration);
  - `ticker.json`, `jokes.json`, `state.json`, `status.json` and `audit.jsonl`;
  - earlier `.backup/` folders and their `ROLLBACK.sh`.

  Recordings and media are left in place, not archived. It reopens the archive and checks that every file
  reads back with the same hash, including all 34 ab97b31 files, the owner files and `INSTALLED_FROM.txt`;
- **a separate copy of `INSTALLED_FROM.txt`**, a second source for the rollback;
- **hash lists** of the owner files and of every archived file;
- **the full journal** of both services since Nov 26. `journalctl`'s exit status must be 0, and it must
  produce lines.

It also checks that the Dec 7 evidence folder and the preset record exist.

**PASS:** `PASS.` and `Next: CP4`.

**STOP if** it prints FAIL. Everything it made is kept, and production is unchanged. If you edit
`config.json`, `ticker.json` or `jokes.json` after this, run CP3 again, then CP4: the install refuses
otherwise.

## CP4. Stage (no production change; by 7:15 PM)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py stage
```

It runs the hotfix's own `owner_stage_and_collect.py`. That script installs the hotfix into a **separate**
staging folder, runs its preflight and dry runs against your real settings, and checks that production is
unchanged. Its own log goes to `~/box2-p1-install/stage-<UTC>.log`.

**PASS** needs both:

- the script's exit status is 0, **and** it printed `No FAIL.`;
- production is still ab97b31.

**STOP if** it prints FAIL. Send the redacted `.tar.gz` it names, and the log.

## CP5. Install, without restart (production change: approved; by 7:30 PM; nobody on stage)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py install
```

Before it starts, it checks again:

- the hotfix folder;
- production = ab97b31;
- the CP3 archive's own hash and its contents;
- the owner files are unchanged since CP3;
- the broadcast is live.

Then it runs the 5e74895 installer **without** `--restart` and requires:

| Check | What it means |
|---|---|
| installer exit | 0 |
| backup named | exactly one backup folder and its `ROLLBACK.sh` |
| installer preflight | the installer printed `preflight: PASS` (the installer itself does not stop when its preflight fails) |
| no restart | the installer confirmed it left the broadcast running |
| files | all 35 files match 5e74895, the unit included |
| metadata | `INSTALLED_FROM.txt` names `5e748955cfe61cf96d85abe5da11cd3367fa49af` |
| preflight | the installed program's own preflight, against your settings: no FAIL |
| backup verified | the installer's backup holds all 34 ab97b31 files and `ROLLBACK.sh` |
| owner files | `config.json`, `ticker.json`, `jokes.json` byte-identical |
| broadcast | the same running process: not restarted |

**PASS:** every row PASS. Then go straight on to CP6. The broadcast is still running the earlier code, and
the two should not stay apart.

**If any row fails,** it undoes the install by itself: it restores the ab97b31 files and
`INSTALLED_FROM.txt` and verifies them. It prints `UNDONE …`. Send the output and the log; do not try again
until the failure is understood. If it prints `THE UNDO DID NOT VERIFY`, restart nothing and send the
output.

## CP6. Restart onto the hotfix (production restart; by 7:40 PM)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py restart
```

It checks that the installed files still match 5e74895. Then it runs `daemon-reload` and restarts the
stream, checking each exit status, and waits for all of these:

- a new process;
- `status.json` written by that process;
- the hotfix's frame clock reported;
- state `live` for 75 seconds;
- speed over the last 60 seconds between 0.99 and 1.01.

If the Director Console was running, it restarts it too and checks it is active.

**PASS:** `PASS. The broadcast runs 5e74895.` Then look at:

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status
```

```bash
box2-stream show status
```

**Expect:**

- `installed from 5e748955…`, `state live`;
- numbers, not dashes, on the `frames` and `audio` lines;
- `READY` from `show status`.

**If it prints FAIL,** it does **not** roll back by itself: the cause may be outside the program, such as a
Twitch outage. Watch the channel. If the broadcast is not right, roll back before 8:20 PM (section R).

## CP7. Pre-show smoke test (about 25 minutes; start by 7:54 PM, ends by 8:15 PM)

There are two halves:

- **Automated.** The monitor measures for 20 minutes: pacing, microphone, A/V writer offset, repeated
  pictures, watchdog, resources, and privacy in private mode. It decodes nothing while it runs.
- **Manual.** You do seven checks, written into its folder as `manual_checks.md`.

The monitor refuses to start if it would not end by 8:15 PM.

**The public rehearsal puts the room on Twitch.** Only people who agreed to be on air may be in the room
while it runs. It ends by itself after 15 minutes.

Start the monitor in the background. Its exit status is written as the last line of its log:

```bash
cd ~ && nohup sh -c 'python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py smoke --minutes 20 --expect-commit 5e74895; echo "smoke exit status $?"' > ~/p1-smoke.log 2>&1 &
```

Then, in this order, with a phone **off the venue Wi-Fi** watching the channel at Source quality:

| Minute | Do | Checks (in `manual_checks.md`) |
|---|---|---|
| 0–2 | nothing (standby, as scheduled) | — |
| 2–4 | `box2-stream private`, then `box2-stream mode`; after 2 minutes `box2-stream auto` | 6 (privacy): house programming only; also check in the Reolink app that the NVR, SD card and cloud are not recording the room |
| 4–19 | `box2-stream rehearse --public 15` | — |
|  | talk at the stage microphone for 2 minutes | 1 (microphone) |
|  | hold a clock up to the camera; watch the phone for 10 minutes | 2 (pacing) |
|  | clap three times in view, then `box2-stream clip 60s smoke-clap` (the `s` matters: a bare number means minutes) | 3 (A/V sync) |
|  | walk on stage, move, walk off | 4 (camera direction); compare the preset list with your screenshot |
|  | `box2-stream record start`, 60 s, `box2-stream record stop`, `box2-stream sessions` | 6 (recording) |
|  | `box2-stream dj ad-now` | 7 (programming) |
| 19– | the rehearsal ends by itself (or `box2-stream done`), then `box2-stream show status` | 5 (transitions): standby again, READY |

When it is done:

```bash
tail -n 1 ~/p1-smoke.log; ls -d ~/box2-p1-smoke-*
```

The last line reads one of:

- `smoke exit status 0`: PASS;
- `smoke exit status 1`: not a PASS. Read `report.md` in the folder;
- `smoke exit status 2`: refused, too late.

**The smoke test passes when both of these hold:**

- the automated verdict is PASS. INCOMPLETE is acceptable only when every REVIEW item has been looked at
  and recorded as fine. The recording checks are INFO in the smoke test: they are measured after the show
  (CP9), because decoding before it would load the broadcast;
- all seven manual checks are PASS.

| Smoke result | Do |
|---|---|
| pacing, audio or picture **FAIL** | roll back now (section R; before 8:20 PM), then send the report |
| **watchdog** FAIL only (a 20 s stall during the smoke test) | do not roll back for this alone: the old code has the same stall (Dec 6: three of them) and is slow as well. Send the report; you decide whether to run the show on the hotfix |
| a manual check FAILs | camera direction, privacy or the show start: roll back. Anything else: send what you saw before deciding |

## CP8. The five-hour endurance test (show night; start 8:50 PM)

The monitor runs 5.3 hours, until about 2:10 AM, so it covers the 9:00 PM start and the 2:00 AM end. It is
read-only and light. On the Jetson it reports its own CPU use (`monitor_overhead`). It decodes nothing
during the show.

```bash
cd ~ && nohup sh -c 'python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py run --hours 5.3 --expect-commit 5e74895; echo "endurance exit status $?"' > ~/p1-endurance.log 2>&1 &
```

During the show:

- **9:05 PM, about 11:30 PM and about 1:50 AM.** On a phone off the venue network, watch for 5 minutes: no
  spinner and no audible gap. Write down *Latency to broadcaster* (player settings → Advanced → Video
  stats). It must not grow by more than 2 s between the three checks.
- **During a set.** The automated framing follows the performer.
- **Any time,** to check the broadcast or that the monitor still runs:

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status
```

```bash
pgrep -f p1_endurance_monitor >/dev/null && echo "monitor running" || echo "monitor NOT running"
```

**During the show window nothing is installed or rolled back.** The tool refuses, and there is no override.
If the broadcast fails in front of viewers, use the ordinary controls. They change no program file.

- To take the room off air while house programming continues:

  ```bash
  box2-stream private
  ```

- If you cannot be sure the room is isolated, stop the stream:

  ```bash
  box2-stream off
  ```

Then roll back after 2:30 AM (section R) if needed.

## CP9. After the show (from 2:30 AM, before about 8:30 AM)

The monitor's report is in `~/box2-p1-endurance-<UTC>/report.md`. The last line of `~/p1-endurance.log`
gives its exit status.

**CP9a: the recording.** It refuses before 2:30 AM and stops itself at 8:30 PM. The ring keeps about 12
hours, so run it in the early morning. It runs one FFmpeg thread at the lowest priority, so the 24/7
standby broadcast is not loaded. It lists any segment the ring has already overwritten.

```bash
for d in ~/box2-p1-smoke-* ~/box2-p1-endurance-*; do if [ -d "$d" ]; then python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py analyse-ring "$d" > "$d/analyse-ring.txt" 2>&1; echo "$d: analyse-ring exit status $?"; else echo "$d: NO SUCH FOLDER"; fi; done
```

It re-writes each `report.md` with the recording checks included. For each folder, the exit status means:

- 0: the verdict is PASS;
- 1: the verdict is not PASS, or the ring folder is missing. Read `report.md` and `analyse-ring.txt`;
- 2: refused (8:30 PM to 2:30 AM).

`NO SUCH FOLDER` means that test never started.

**CP9b: the presets, after** (read-only):

```bash
if BOX2_HOME=~/box2-stream python3 ~/box2-p1/tools/jetson/box2_stream.py camera-probe --compare ~/box2-p1-install/camera-presets-before.json --out ~/box2-p1-install/camera-presets-after.md; then echo "CP9b PASS"; else echo "CP9b FAIL (exit $?)"; fi
```

If CP2b failed, compare the Reolink app's preset list with your screenshot instead.

**CP9c: the VOD.** Download the night's Twitch VOD and analyse it on your own computer:

```bash
if python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py analyse ~/Downloads/<VOD file>.mp4 > vod-analysis.json; then echo "CP9c: vod-analysis.json written"; else echo "CP9c FAIL (exit $?)"; fi
```

The exit status says only that the analysis ran. The gaps and dropouts are in the JSON.

**CP9d: Twitch Inspector** (inspector.twitch.tv): note disconnects and whether the bitrate stays steady.

### Reading the result, and physical acceptance

The report has separate sections. Keep them apart when you read it:

| Section | Problem | What it means |
|---|---|---|
| Frame pacing | slow-motion broadcast | **repaired by the hotfix**: every minute ≥ 0.99 of real time; ≤ 5 s behind over the night; no stall over 1 s; A/V writer offset steady (spread ≤ 100 ms) and within ±150 ms (level bound, added Dec 12) |
| Microphone and audio | choppy speech | **repaired by the hotfix**. **During sets** (a performer framed), the production standard: 0 discarded microphone chunks, 0 underruns, 0 microphone interruptions. Each event is listed with its time. Over the whole night: discards and underruns ≤ 0.1 %; no mixer resync; no digital-silence holes in the recording |
| Picture | repeats hiding a slow picture | repeats ≤ 5 % of frames; **every minute** ≥ 80 % new pictures; the recording's camera area checked for repeats and freezes of 1 s or more. Those are REVIEW: look at the segment, because a still, denoised stage can read as repeated |
| 20-second watchdog | `no new video for 20 s` restarts | **unresolved**. Each is listed with its cause. Zero in one night is the absence of a stall that night, not a repair |
| Continuity | — | one encoder run (a scheduled VOD rollover is allowed); live throughout; no FFmpeg errors |
| Resources | — | temperature < 85 C; memory never below 10 % available; service memory grows ≤ 256 MB; CPU, GPU, clock and the monitor's own overhead recorded |
| Privacy | — | in private mode, the device reports no room picture, sound, captions or tracking on air. Your phone and ears decide |

The microphone standard during sets is the production criterion. It is stricter than the automated CI
bench test, which tolerates one gap of up to 60 ms on shared cloud test machines. That tolerance applies to
the test only, never to the venue
(`docs/audit/P1_BROADCAST_RELIABILITY_EVIDENCE_2026-12-08.md`, K27).

**Physical acceptance needs all four of these:**

- the endurance verdict is **PASS**, after CP9a, with every REVIEW looked at and recorded;
- the three phone checks pass;
- the VOD analysis shows no gaps, and no dropout during a set;
- the smoke test passed.

Only then is Issue #11 started: authenticated terminal controls, continuous stage illumination and private
overtime enforcement.

**If pacing, audio and picture pass but a watchdog stall happened:**

- record it as the open watchdog class (M3), with its cause;
- it is **not** a failure of the P1 repair;
- the night is not accepted as continuous;
- keep the hotfix: rolling back brings the slow-motion broadcast back, and the stall exists in both
  versions;
- you decide whether to accept P1 on pacing and audio alone while M3 is scheduled.

Send these:

- `report.md` and `manual_checks.md`;
- the VOD analysis JSON;
- the three latency readings;
- `python3 ~/box2-p1/tools/deploy/p1_install.py checkpoints`;
- your notes.

Do not send media, captions or the journal file from CP3.

## R. Roll back (2:30 AM – 8:20 PM only)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py rollback
```

**What it does:**

1. It refuses as root, without a synchronized clock, between 8:20 PM and 2:30 AM, or when nothing is
   installed. When it refuses, nothing is changed, the installation record included.
2. It picks the source. That is the CP3 archive, if its SHA-256 still equals the recorded one and it holds
   all 34 ab97b31 files and the pre-install `INSTALLED_FROM.txt`. Otherwise it is the installer's backup,
   checked the same way, with the separate CP3 copy of `INSTALLED_FROM.txt`. If neither verifies, it stops:
   **nothing was touched**.
3. It restores:
   - the program files and the unit;
   - the `stage_director` folder;
   - `INSTALLED_FROM.txt`, byte-identical to before the install.

   It removes `box2_showstart.py`, which the install added. Every replaced file is kept in
   `~/box2-stream/.backup/<UTC>-p1-rollback-replaced/`. Owner files, state and recordings are not touched.
4. It verifies all 34 files, the absence of `box2_showstart.py` and `INSTALLED_FROM.txt`. If that fails, it
   restarts nothing.
5. It runs `daemon-reload`. If the hotfix ran, it restarts the stream and waits until it is live on the
   earlier code. It also restarts the console if that was running. If the hotfix never ran (rollback
   straight after CP5), no restart is needed.
6. It reads `state.json` and tells you whether to run `box2-stream auto`. A standby written by the Issue #14
   code is held by the earlier code, so the 9 PM start would not happen. It **never runs `auto` itself**:
   a private view must stay private.

**PASS:** `PASS. Production is ab97b31 again, with its metadata.` Then:

```bash
python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status
```

**Expect** the earlier revision under `installed from`, and dashes for the counters: the old code reports
none.

**Residual hazard, kept on purpose: the installer's own `ROLLBACK.sh`.** It stays in the installer's
backup folder, because the hotfix is not modified. Compared with `p1_install.py rollback`:

- it has **no time guard**;
- it does not verify its source first;
- it does not restore `INSTALLED_FROM.txt`.

**Never use it.** The only rollback is `p1_install.py rollback`.

## What stays limited after a successful test

- **The watchdog class is open.** The hotfix makes each stall name its cause. Independent output recovery
  (M3) is the fix, and it is not in this hotfix.
- **The monitor sees the device's side only.** What viewers received comes from the phone checks, the VOD
  analysis and Twitch Inspector.
- **The camera's own picture rate is not reported by the device.** A camera that delivers fewer pictures
  than the broadcast rate shows up only in the recording and VOD measurements. Those are heuristic and
  flagged as REVIEW.
- **The recording checks come after the show.** A problem visible only in the recording is found the next
  morning, not during the show.
- **The install tool was rehearsed in a sandbox, not on the Jetson.** The real ab97b31 install, hotfix bundle,
  staging script and 5e74895 installer were used, with stand-ins for systemd and the broadcast service
  (evidence record, K32). The Jetson run is the first real one.
- **The installer's own `ROLLBACK.sh` is a residual hazard.** It is unguarded and stays in the backup
  folder. Use only `p1_install.py rollback` (section R).
- **The Dec 7 capture (CP2a) has no time guard of its own.** Its time limit is in this runbook only.
- **One night is one sample.** A pass shows the repair held under that night's load.
