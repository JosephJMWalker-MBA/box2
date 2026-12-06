# Issue #11 physical validation (owner-run)

**Status: prepared offline; nothing here has been run on the Jetson, the NVR, the cameras or the website.**
Every check below starts as `NOT RUN`. You run them yourself, at the Jetson (keyboard or SSH) or on the web
host. No development agent is needed.

This runbook covers what software tests cannot show: the real camera, the real room, the real website.
`docs/audit/ISSUE11_EVIDENCE_2026-12-06.md` lists what *was* verified offline, with dispositions.

**Commissioning `a87ac5c` together with its successor `8705263`?** Use `COMMISSIONING_CHECKLIST.md`. It
orders the steps of this runbook for both candidates, with two install gates and three rollback
checkpoints, so that checks shared by both are run once.

## How to use this runbook

- **Record each check** as `PASS`, `FAIL`, `BLOCKED` (a prerequisite or an authorization is missing) or
  `NOT RUN`. Note the date, the time and who ran it. A results table is at the end.
- **Outside show hours** unless a step says otherwise: not from 20:30 to 02:30 New York time, and not on a
  night when the room is booked.
- **Steps marked AUTHORIZATION** change production or switch something physical. Each needs your separate,
  explicit go-ahead at the time, even if an earlier step was authorized.

| Needs AUTHORIZATION | Why |
|---|---|
| Installing the Issue #11 version on the Jetson, and every service restart | production change; a restart interrupts the broadcast briefly |
| Changing the live website (box2.yurrmom.com) or its database | production change |
| Turning on the website link or Twitch chat | new outbound connections |
| Switching on the spotlight or the chime, even once | physical cue in the room |
| Turning on standby focus correction | the software then moves the lens focus |
| Recalling a preset or moving the camera as a test step (S4) | physical preview |
| Changing `privacy_preset_id` to 18 (S7) | production configuration |
| Changing the monitor point, patrol or auto-tracking in the Reolink app | camera settings |
| A public stage test | the room goes on air |

**Never, at any stage:** re-saving, renaming or deleting preset 17, or any other existing preset. A camera
position, a recalled preset or the monitor point never grants the microphone, recording or the public stage.

**At any moment, these make everything safe again.** None of them needs the website or Twitch:

```bash
box2-stream cue clear
```
```bash
box2-stream privacy
```
```bash
box2-stream gateway off
```

They switch the light and chime off, put standby on air, and pause every remote source (website, Twitch,
agents) respectively. The CLI and the console keep working. If the spotlight stays lit, switch it off in
the Reolink app.

**Nothing here uses the camera's siren or alarm.** The program has no command for them.

---

## Stage A. Read-only evidence (no production change)

These commands are exact for the code revision `a87ac5c73ca6757c309904a0c25922558669bcdb` (branch `claude/practical-gates-mq8k03`). The only
things not known in advance are the date stamps the commands make themselves, and, in W1, where the website's
database is. Run stage A outside show hours (the staging command refuses from 20:30 to 02:30 New York time).

**Rehearsed offline (2026-12-06).** Every command in A1 to A3 and W1 was run as written in a scratch home.
The home had a fake production folder (`~/box2-stream`, installed from this revision) and a PR #5 database
at `~/box2/var/box2.sqlite`. The clone and the inspector download came from GitHub.

| Step | Result |
|---|---|
| A1 checkout | printed the expected line |
| A1 staging | every row `PASS`; production byte-identical; staged program at the path used below |
| A2 | report written; `NOT RUN` rows, because the fake home has no sessions |
| A3 | each of the three runs stopped with "NOT RUN: the NVR was not found" (exit 3); nothing written |
| W1 checksum | matched |
| W1 inspector | read the database without changing it, and its tables equal the appendix |

The only differences from the Jetson:

- the sandbox runs as root, so `--test-allow-root` was added;
- `--clip-dir` pointed at a sandbox folder;
- the sandbox's Python with OpenCV stood in for `/usr/bin/python3`;
- `ping` and `ip` were inert stubs, so the probe searched for no NVR.

### A1. Stage the Issue #11 version beside production

Clone into a new folder named after the revision (an existing `~/box2-deploy` from the M5 cutover is left
alone), and check that the checkout is exactly the revision:

```bash
git clone https://github.com/JosephJMWalker-MBA/box2.git ~/box2-issue11-a87ac5c
```
```bash
cd ~/box2-issue11-a87ac5c && git checkout --detach a87ac5c73ca6757c309904a0c25922558669bcdb && git log -1 --format='%H %s'
```

Expected: `a87ac5c73ca6757c309904a0c25922558669bcdb Issue #11 camera reconciliation: preset discovery, manual-move privacy, preset binding`.

Then the one staging command (`DEPLOYMENT_M5.md` Part A explains every step it takes). The two folders are
new and named, so the later commands know where they are:

```bash
python3 ~/box2-issue11-a87ac5c/tools/deploy/owner_stage_and_collect.py --staging ~/box2-staging-issue11-a87ac5c --out ~/box2-evidence-issue11-a87ac5c
```

It backs up, takes the M0 evidence, stages the new code in `~/box2-staging-issue11-a87ac5c/box2-stream/`,
and checks the production settings with the new code. It never writes in `~/box2-stream`, never restarts
anything and never contacts the NVR.

Expected: every row `PASS`, as in `DEPLOYMENT_M5.md`. Additional `WARN` rows that are normal now:

- `standby-sign`: the wall sign is not calibrated yet (stage S).
- remote sources, the link and Twitch are off; the stage actuator is `fake`.

A `FAIL standby-sign` that says a preset is "both the stage and a standby preset" means `config.json` gives
two roles the same preset number: stop and review before stage C.

The staged program used by A2 and A3:

```bash
ls -l ~/box2-staging-issue11-a87ac5c/box2-stream/box2_stream.py
```

### A2. M5 acceptance on the deployed version

M1, M2 and M5 are deployed. Their outstanding physical acceptance is the owner drill in `DEPLOYMENT_M5.md`
Part D, step 9 onwards (private rehearsal → save → transcript → export → standby). The report command came
after the deployed version, so run it from the staged program. It reads the session ledger read-only and
writes only the report file:

```bash
BOX2_HOME=~/box2-stream /usr/bin/python3 ~/box2-staging-issue11-a87ac5c/box2-stream/box2_stream.py acceptance-report --out ~/m5-acceptance-$(date -u +%Y%m%d).md
```

- Expected after the drill: rows A1–A7 `PASS`; A4 `NOT RUN` until the speech model is installed.
- `NOT RUN` rows name what to do first. Any `FAIL` blocks M5 acceptance; keep the file with the record.
- The command refuses to overwrite an existing file; nothing else is written.

### A3. Camera presets and capabilities (read-only)

Three runs of the same read-only probe. Each logs in to the NVR once, sends only `Get` commands, and logs
out. Nothing moves, switches or sounds, and no preset, monitor point or patrol is saved, renamed or deleted.
The broadcast keeps its own NVR session; if the NVR allows only one, the probe fails cleanly and the
broadcast is unaffected (record `FAIL` with the message). Each run appends one `camera-probe` line to
`~/box2-stream/audit.jsonl`; it writes nothing else in `~/box2-stream`.

1. The shareable report (no names, addresses or serial numbers):

```bash
BOX2_HOME=~/box2-stream /usr/bin/python3 ~/box2-staging-issue11-a87ac5c/box2-stream/box2_stream.py camera-probe --out ~/camera-probe-$(date -u +%Y%m%d).md
```

2. Your private copy with the preset names, to see which number is which composition:

```bash
BOX2_HOME=~/box2-stream /usr/bin/python3 ~/box2-staging-issue11-a87ac5c/box2-stream/box2_stream.py camera-probe --show-names --out ~/camera-probe-names-$(date -u +%Y%m%d).md
```

3. The preset baseline, kept for later comparison (row C17 after any change):

```bash
BOX2_HOME=~/box2-stream /usr/bin/python3 ~/box2-staging-issue11-a87ac5c/box2-stream/box2_stream.py camera-probe --json --out ~/camera-presets-baseline.json
```

Read the first report and record:

| Question | Report row | What it decides |
|---|---|---|
| Firmware and model recorded | C1 | which Reolink API notes apply |
| Preset 17 (legacy standby) and preset 16 (stage) present | C2, C3 | standby and stage framing as deployed |
| Preset 18 (preferred standby candidate) present | C9 | whether S4 and S7 can evaluate it |
| Every saved preset, with roles marked | C10 | the inventory to preserve; anything you do not recognise is kept, not removed |
| Focus position and range reported | C4 | whether focus correction is possible at all |
| Autofocus on or off | C5 | whether focus correction is needed at all |
| White LED (spotlight) controllable | C6 | whether P5 is possible; `NOT FOUND` makes P5 `BLOCKED` |
| Audible alarm (siren) present | C7 | **informational only**: BOX2 never uses it |
| Channel abilities | C8 | background for C4 to C6 |
| Monitor point saved, automatic return on or off, timeout | C11 | `ATTENTION` (return on): a stage B decision |
| Patrol routes, any running | C12 | `ATTENTION` (running): a stage B decision |
| Pan and tilt readable | C13 | whether a preset arrival could ever be observed (a suggestion only) |
| Camera auto-tracking | C14 | `ATTENTION` (on): a stage B decision |
| Who recalled a preset | C15 | expected `NOT FOUND`: a preset recalled in the app is never an instruction |
| Channel used for preset recalls | C16 | `ATTENTION`: presets are recalled on a different channel from `nvr_channel`; stop before stage C |

The first report has no addresses, serial numbers, names or passwords. Skim it, then it can be shared. Keep
the `-names` copy and the JSON baseline private.

### W1. The live website's schema (read-only, on the web host)

The admin at box2.yurrmom.com is not in this repository and could not be inspected. The hosting panel shows
the document root as `/domains/box2.yurrmom.com/public_html`; `docs/HOST_PREFLIGHT_2026-10-13.md` records that
this is a panel path, not a verified file-system path, and that the live site may still be the legacy site
rather than PR #5. So W1 first finds the database, then inspects it. Everything here only reads.

In an SSH session on the web host:

1. PHP on the command line, and its SQLite driver:

```bash
php -v && php -m | grep -i sqlite
```

2. The inspector, at the reviewed revision, outside the web root (your home folder is not served), and
   its checksum:

```bash
curl -fsSL -o ~/box2-schema-inspect.php https://raw.githubusercontent.com/JosephJMWalker-MBA/box2/a87ac5c73ca6757c309904a0c25922558669bcdb/web/director/tools/schema_inspect.php && sha256sum ~/box2-schema-inspect.php
```

   Expected checksum: `40897e769e813fc07177074520990ec0e2ea0fe803ec559a49e220c213c9829b`. Anything else: delete the file and stop.

3. Where the SQLite databases are (names only; nothing is opened):

```bash
find ~ -xdev -type f \( -name '*.sqlite' -o -name '*.sqlite3' -o -name '*.db' \) -not -path '*/mail/*' 2>/dev/null
```

4. Inspect the booking database. PR #5 keeps it as `box2.sqlite` in its private `storage_path`; its
   runbook suggests `~/box2/var`. If step 3 printed `~/box2/var/box2.sqlite` (shown with your full home path):

```bash
php ~/box2-schema-inspect.php ~/box2/var/box2.sqlite > ~/box2-schema-$(date -u +%Y%m%d).md
```

   If step 3 printed a different booking database, use that path in the same command instead. This is the
   one value that cannot be known in advance. If step 3 printed no SQLite file, record W1 as "no SQLite
   database: not the PR #5 site" (stage L `BLOCKED`).

5. Remove the inspector:

```bash
rm ~/box2-schema-inspect.php
```

The inspector opens the database read-only and prints table, column and index names, applied migrations,
and the PHP and SQLite versions. It never prints a row, a count, a name or an email, and it is safe while
the site is live. Compare the output with the **appendix** below:

| Result | Meaning | Next |
|---|---|---|
| Same tables and columns as the appendix (001–003) | the live site is PR #5 | stage L can use the overlay as tested |
| Extra tables or columns | the live site has changes not in this repository | a maintainer reviews them before stage L |
| Missing tables, or no `schema_migrations` | not the PR #5 schema | stage L is `BLOCKED`; the add-on is not applied |
| Not SQLite, or no file | a different site | stage L is `BLOCKED` |

**Without SSH:** download a copy of the database file through the hosting panel's file manager, run the
same `php … box2-schema-inspect.php` command on that copy on your Mac (or `sqlite3 -readonly COPY .schema`),
then delete the copy: it holds bookings and contact details.

---

## Stage B. Review (no production change)

1. Stage A rows: every row `PASS` or explained.
2. `camera-probe-*.md`:
   - C6: whether P5 (spotlight) is possible.
   - C9 and the names copy: whether preset 18 is the composition you meant (S4, S7).
   - C11, C12, C14 (`ATTENTION`): decide whether to switch off the monitor point's automatic return, a
     running patrol or auto-tracking in the Reolink app. A return or patrol can turn the camera away from
     the stage during a set (the Director only zooms during a set); in standby the card covers it. Changing
     them is a camera setting: AUTHORIZATION, and record the before and after values from the report.
   - C16 `ATTENTION`: stop; presets would be recalled on a different channel from the one checked.
3. `box2-schema-*.md`: decide whether stage L can proceed.
4. Record who authorizes stage C, the commit and the SHA-256 of the evidence archive (as in
   `DEPLOYMENT_M5.md` Part B).

---

## Stage C. Install the Issue #11 version on the Jetson (AUTHORIZATION)

Follow `DEPLOYMENT_M5.md` **Part C**, with the clone from A1: run the installer from
`~/box2-issue11-a87ac5c` instead of `~/box2-deploy`. The installer backs up every replaced file, writes
`ROLLBACK.sh`, and restarts only when asked. Everything new in Issue #11 ships **off or inert**:

| Feature | Default after install |
|---|---|
| Standby sign check | uncalibrated: the same fixed crop as before (`standby.uncalibrated: legacy`), but only while the camera stays where the Director placed it; otherwise the synthetic card |
| Standby preset | 17, as before (`privacy_preset_id`); 18 is only reported (`standby_candidate_preset_id`) |
| Focus correction | `off` |
| Stage manager | runs, with the `fake` actuator: no light, no sound |
| Website link | off (`link.enabled` absent) |
| Twitch chat | off (`twitch.enabled` absent) |
| Remote sources in the gateway | all off |
| Ticker messages, themes | as before; owner messages only when you add them |

Then verify (Part D of `DEPLOYMENT_M5.md`, plus):

```bash
box2-stream preflight
```
```bash
box2-stream sign
```
```bash
box2-stream lineup
```
```bash
box2-stream gateway
```
```bash
box2-stream link status
```
```bash
box2-stream twitch status
```

| Check | Expected |
|---|---|
| C1 preflight | no `FAIL`; `standby-sign` WARN until stage S |
| C2 `sign` | `uncalibrated` (the fixed crop) a few seconds after standby settles; `settling` briefly before |
| C3 `lineup` | "No set."; cues: light off, actuator `fake` |
| C4 `gateway` | remote commands not paused; every source `off` |
| C5 `link status` | `Link: off` |
| C6 `twitch status` | `Twitch chat: off` |
| C7 the broadcast | standby looks as before: the same wall sign, ticker and countdown. Expected differences: the countdown names the real next show; a seasonal theme past its dates is gone; old "NOW ON STAGE" or "UP NEXT" ticker lines are not shown outside a set; the synthetic card for a moment after each camera placement |

**Rollback:** `DEPLOYMENT_M5.md` "Roll back" (end any session, `ROLLBACK.sh`, `daemon-reload`, restart). The
files Issue #11 adds (`stage/`, `standby/`, `lineup.json`, `messages.json`, `gateway.db`,
`link_status.json`) are ignored by the previous version and can stay.

---

## Stage S. Standby wall sign, presets 17 and 18 (outside show hours)

The software never saves, renames or deletes a preset. **Never re-save preset 17**: it is the legacy standby
position, kept for recovery and comparison. A new composition goes under a new number (yours is 18).
Throughout stage S, judge the broadcast **on Twitch**, not in the Reolink app (the app plays the camera's own
microphone).

1. **S1. Calibrate on preset 17 (the current standby).** Put standby on air and wait 10 seconds:

```bash
box2-stream privacy
```

   Preview, adjust the region until the yellow box frames the sign, then save:

```bash
box2-stream sign preview --roi 0.30,0.25,0.70,0.62
```
```bash
box2-stream sign save --roi 0.30,0.25,0.70,0.62 --note "preset 17 legacy"
```

   Copy `~/box2-stream/standby/preview.jpg` off the Jetson to look at it (it is mode 600 and stays private).

2. **S2.** For two minutes, `box2-stream sign` should read `verified`, and the broadcast shows the sign.
3. **S3 (doubt drill, optional).** Hold a sheet of paper in front of the sign for 10 seconds. Within a few
   seconds the broadcast shows the synthetic BOX 2 card (no room pixels), and `sign` reads `misframed`,
   `unreadable` or `moved`. Take the paper away: after two good readings the sign returns.
4. **S4. Manual move and preset 18 preview (AUTHORIZATION: physical preview).** With the sign `verified`
   on air, recall preset 18 in the Reolink app. Expected on Twitch: the synthetic card within about a
   second, never the room; `box2-stream sign` reads `moved` or `misframed`; `box2-stream mode` is unchanged
   (standby, room audio off). Then, still with the card on air:

```bash
box2-stream sign preview --roi 0.30,0.25,0.70,0.62
```

   The preview is preset 18's composition, written only to the private file. Adjust `--roi` and preview
   again as needed (nothing is saved). Recall preset 17 in the app: the sign returns after two good
   readings. Compare the two previews.
5. **S5. Night check.** After dark, with the room lit as on a show night, repeat S2 and record the state
   and the `sharpness_ratio` shown by `box2-stream sign`. `soft_focus` is shown but recorded; `blurry` or
   `unreadable` means the night composition needs work (focus or light) before relying on it.
6. **S6 (microphone isolation is not an alarm).** In standby the room microphone is off by policy.
   `box2-stream integrity` shows `"status": "MIC_ISOLATED_BY_POLICY"` under `signal_integrity`, and
   `mic_interruptions` does not grow. Record that standby raises no fault or alert for the missing
   microphone.
7. **S7. Adopt preset 18 (AUTHORIZATION: production configuration and restart).** Only if S4 and a night
   check of preset 18 favour it. In `~/box2-stream/config.json` set `"privacy_preset_id": 18` and
   `"standby_candidate_preset_id": 17` (17 stays reported), then restart. Standby recalls 18 and shows the
   synthetic card ("saved on preset 17"), because the preset-17 calibration does not count on 18. Calibrate
   on 18 as in S1 with `--note "preset 18"`, then repeat S2, S3 and S5. Afterwards, check the presets are
   all still there:

```bash
box2-stream camera-probe --compare ~/camera-presets-baseline.json --out ~/camera-probe-after-$(date -u +%Y%m%d).md
```

   Expected: row C17 `FOUND` ("all … earlier presets still saved with the same names").

**Focus correction (AUTHORIZATION, optional).** Only if A3 reported a focus range, and only if the sign
drifts out of focus on its own. With `"standby": {"focus_correction": "focus_pos"}` and a restart, the
service may restore the calibrated focus position: only in standby, never in the show window, a few
spaced attempts, then a cool-down. Watch it once outside show hours; switch it back to `off` if anything
looks wrong.

**Rollback:** `box2-stream sign restore VERSION` (an earlier calibration, from `box2-stream sign list`) or
`box2-stream sign clear` (back to uncalibrated; history kept). After S7: set `"privacy_preset_id": 17` again,
restart, and `box2-stream sign restore` the preset-17 calibration.

---

## Stage L. Website link and performer promotion

**L0 prerequisites:** W1 says the live site is PR #5 (or a maintainer approved the differences). Do all of
stage L first on a **copy** of the booking site (a staging host or subdomain with HTTPS and its own
database). The live site changes only with AUTHORIZATION and a backup (`php bin/backup.php`).

1. **L1.** Apply the add-on to the copy (`web/director/INSTALL.md`: `overlay.py --check`, then apply). The
   migrations 004 and 005 run on the next page load. Expected: PR #5's pages work as before.
2. **L2.** On the Jetson (AUTHORIZATION: new outbound connection), create a key and point the link at the
   **copy**:

```bash
box2-stream link key new
```

   Put the key in the copy's private config, set `link` and `gateway.sources.website` in `config.json`
   (`OWNER_COMMANDS.md`, "The website link"), then:

```bash
box2-stream link once
```

   Expected: `OK`; the copy's Director page shows "In contact" and the Jetson's mode.
3. **L3.** From the Director page, queue `view.private`, then `view.standby`. Each runs within a few
   seconds and the page shows the answer. Queue an on-air command: it is refused ("owner grant").
4. **L4.** `box2-stream link key revoke k1`, then `link once`: refused. Create a new key to continue.
5. **L5 (promotion).** On the copy, book a test set **with** "Promote me" (a test name, a test Instagram
   link). Expected:
   - the receipt shows the withdrawal link;
   - `/lineup` does not list it yet;
   - on the host desk's **Performer promotions**: approve → `/lineup` lists it;
   - mark the booking checked in on the host desk; after `box2-stream link once`, `box2-stream link status`
     shows the line-up with 1 checked in and 1 promoted, and `box2-stream lineup list` lists the booking;
   - open the withdrawal link and withdraw → `/lineup` no longer lists it, and after the next `link once`
     the Jetson shows 0 promoted.
6. **L6.** Only after L1–L5 pass, and with AUTHORIZATION: the same on the live site (backup first), then
   `box2-stream link run` as a service (`OWNER_COMMANDS.md`).

**Rollback:** `box2-stream gateway off --source website` (immediate), `"link": {"enabled": false}`, and on
the site restore the files `overlay.py` changed from the backup. The new tables are ignored by the previous
code; dropping them is optional (`INSTALL.md`).

---

## Stage T. Stage manager in a real set (fake actuator; AUTHORIZATION for the public test)

The timer starts on its own only on the public stage. Use a real show night, or a public test window you
authorize. The actuator stays `fake`: nothing in the room lights or sounds.

| Check | How | Expected |
|---|---|---|
| T1 arm | `box2-stream lineup add "Test Comic" --minutes 6`, `lineup checkin w1`, `lineup start` | "armed" |
| T2 auto start | the performer walks on and speaks into the stage microphone | timer starts within about 3 s of steady presence and speech; the lower third shows the name |
| T3 no reset | they step into the crowd for 20 s and pause | the timer keeps counting |
| T4 exit | they leave the frame for 45 s | the set ends, frozen at the moment they were last seen |
| T5 resume | `box2-stream timer start` within 5 minutes | resumes without losing time |
| T6 extend | `box2-stream timer extend 2` | allotted time +2 minutes |
| T7 cues (recorded only) | let a set pass 5 minutes and its end | `box2-stream lineup` and `box2-stream audit` show the 5-minute mark, the wrap-up light and, with someone checked in and waiting, the chime, all on the `fake` actuator |
| T8 clear | `box2-stream cue clear` | cues off at once |
| T9 between sets | `lineup advance` | "BETWEEN SETS", the next performer, and the thank-you bumper for a promoted performer |
| T10 cancellation | with the website link on, cancel a checked-in booking on the host desk | it leaves the line-up; if it was on stage, the set ends and cues clear |

Record `box2-stream lineup status --json` after the test.

---

## Stage P5. Physical cues (AUTHORIZATION, outside show hours, off air)

**Prerequisites:** A3 says the white LED is controllable; stage C installed; you are in the room with the
Reolink app open (to switch the light off by hand if needed); nobody is performing.

`box2-stream cue test` exists for exactly this. It refuses on the public stage, with a set armed or
running, during show hours and the 30 minutes before them, and from the website, chat or agents. A light
test is at most 5 seconds, then off. The no-rapid-flashing rule (2 seconds), the stale-command rule and the
watchdog apply as in a show.

1. **P5.1 Spotlight.** In `config.json`, set `"stage": {"actuator": "camera_spotlight", "brightness": 30}`
   (AUTHORIZATION: restart to apply). `box2-stream lineup` then shows `actuator camera_spotlight`.
2. **P5.2.** With standby on air:

```bash
box2-stream cue test light 3 --confirm
```

   Expected: the spotlight comes on for about 3 seconds at low brightness, then goes off. Then:

```bash
box2-stream lineup
```

   Expected: `light off`, no `FAULT`. A `FAULT` (the NVR refused the command, or the parameters do not match
   this camera's firmware) is `FAIL`: set the actuator back to `fake` and keep the message.
3. **P5.3 Chime (optional).** Find the output that reaches the room (read-only):

```bash
aplay -l
```

   Set `"chime": "local", "chime_device": "<device>", "chime_volume": 20` (AUTHORIZATION: restart), then:

```bash
box2-stream cue test chime --confirm
```

   Expected: one soft two-tone chime under a second long, audible at the stage but not startling. Raise
   `chime_volume` in small steps if needed (the program caps it at 60). Never a siren.
4. **P5.4 Show conditions.** On the next authorized public test or show, with the physical actuator on,
   repeat T7 and T8 and watch the room: a 3-second pulse at each 5-minute mark, a steady wrap-up light from
   1 minute before time (at most 2 minutes), the chime only when time is up and the next performer is
   waiting, and everything off at once on `cue clear`, when the performer leaves, or when the set ends.

**Rollback:** `box2-stream cue clear`, then `"actuator": "fake"` and `"chime": "none"` with a restart.

---

## Twitch chat (AUTHORIZATION: new outbound connection, a bot token)

Set up as in `OWNER_COMMANDS.md`, "Twitch chat commands". Then, in #cantonrefinery:

| Check | Expected |
|---|---|
| TW1 `!time` from a viewer account | an answer, at most one reply every 2 seconds |
| TW2 `!comic` in standby | "No performer info is posted right now." (the same as in a private rehearsal) |
| TW3 `!comic` during a public set of a promoted performer | their name and the line-up link |
| TW4 `!b2 stage` from a moderator | refused ("owner grant"); nothing goes on air |
| TW5 `box2-stream gateway off --source twitch` | chat commands get no answer and change nothing |

**Rollback:** `box2-stream gateway off --source twitch`, then `"twitch": {"enabled": false}` and stop
`box2-twitch.service`.

---

## Stage O. Programming profiles: readings, talks and news (incremental)

This stage checks the Oration and Programming Profiles work (`PROGRAMMING_PROFILES.md`). It is separate from
the `a87ac5c` commissioning above and does not interrupt it:

- O0 runs in its own folder and its own scratch home, so it touches neither production nor the `a87ac5c`
  staged copy;
- O1 onwards needs a newer revision installed, so it starts only after Stage C of `a87ac5c` has been signed
  off (or rolled back), with its own authorization.

The revision for this stage is `87052632a08c0b17bc0a5b72d8001b5e6d0c71fd` (`8705263`; GitHub Actions run 47612476167 passed; the owner accepted
it as an offline checkpoint on 2026-12-06). Check the printed hash as in A1.

`COMMISSIONING_CHECKLIST.md` puts this stage and the `a87ac5c` stages A–C into one sequence with two install
gates and three rollback checkpoints, so that checks shared by both are run once. Follow the checklist; this
section remains the detailed reference for each O step.

**O0. Off-air previews on the Jetson (no authorization; read-only for production; any time).** This checks
that the Jetson's own OpenCV draws each profile's titles and colours. No service, camera or stream is involved.

```bash
git clone https://github.com/JosephJMWalker-MBA/box2.git ~/box2-issue11-8705263
cd ~/box2-issue11-8705263 && git checkout --detach 87052632a08c0b17bc0a5b72d8001b5e6d0c71fd && git log -1 --format='%H %s'
mkdir -p ~/box2-o0 && cd ~/box2-o0
BOX2_HOME=~/box2-o0 python3 ~/box2-issue11-8705263/tools/jetson/box2_stream.py profile select scripture
BOX2_HOME=~/box2-o0 python3 ~/box2-issue11-8705263/tools/jetson/box2_stream.py profile set book=John chapter=3 verses=16-21 translation=KJV
BOX2_HOME=~/box2-o0 python3 ~/box2-issue11-8705263/tools/jetson/box2_stream.py profile preview --png ~/box2-o0/scripture.png
```

Expected: the printed preview says `SCRIPTURE READING`, `John 3:16-21 - KJV`, `Sound: silence, no sponsor
breaks`, `Performer cues: off`, `Framing: still`. `scripture.png` shows a dark blue and gold header, ticker and
lower third. Repeat with `literary`, `book_club`, `speech_practice`, `public_address` and `news` (fields in
`PROGRAMMING_PROFILES.md`). Each looks different. Remove `~/box2-o0` and `~/box2-issue11-8705263` afterwards if you
like. Production's `~/box2-stream` is not read or written.

**O1. Install (AUTHORIZATION: install and restart, outside show hours).** Install `8705263` as in Stage C (checklist Gate 2). Then:

```bash
box2-stream preflight
box2-stream profile list
```

Expected: `INFO profiles 7 available (standup, book_club, …); default standup; camera roles: none`. Standby
on Twitch looks exactly as before, and the next show night is the comedy show as before (stand-up is the
default). **Rollback:** reinstall the previous revision as in Stage C.

**O2. Private practice in the room (no public output; outside show hours; you in the room).**

```bash
box2-stream profile select speech_practice
box2-stream profile set topic="Test talk" target_minutes=2
box2-stream profile begin private --minutes 5
```

Speak for about two minutes, reading from a printed page. Then:

```bash
box2-stream profile end
box2-stream reading last attach ~/page.txt
box2-stream reading last feedback
box2-stream reading last aligned
```

Expected:

- Twitch (watched on a phone) shows house programming the whole time, with nothing about a program or a
  rehearsal;
- the session is kept, and its transcript is present;
- the feedback gives pace, pauses, filler words and coverage of the page;
- `aligned` times the lines you read and marks lines you skipped as not heard;
- on the Director Console the session page has a **Reading practice** card;
- `box2-stream audit` shows `program_begin` and `program_end` and no text you typed.

**O3. A public program (AUTHORIZATION: a public test window or a show night you choose).**

```bash
box2-stream profile select literary
box2-stream profile set work_title="Test Reading" author="Owner" rights=own_work
box2-stream profile begin public --rehearsal-minutes 10
```

Read aloud for a few minutes. Check on Twitch:

- the `LITERARY READING` badge, the burgundy and copper colours, the work in the lower third and ticker;
- no music under the voice and no sponsor break;
- no light or chime cue, and no automatic set timer;
- one steady shot: no optical zoom and no cut to a close-up;
- captions only if captions are already authorized and on.

Then:

```bash
box2-stream restore-standby
```

Expected: within about a second the program's titles leave Twitch and standby returns. `box2-stream profile
show` says no program is live, and `box2-stream audit` shows `program_end`.

**O4. News sound level (optional; AUTHORIZATION for the configuration change and the restart).** During an
authorized public test with the `news` profile, listen to the quiet bed. If it is too loud or too quiet, change
`program_restrained_music_gain` (default `0.05`, at most `0.25`) and restart outside show hours.

**O5. Website controls (AUTHORIZATION: needs the website link, stages L1–L5).** Grant `profile.manage` to the
website admin (`PROGRAMMING_PROFILES.md`, section 8). Choose, describe, begin and end a program from the
Director page. Expected:

- the page shows the program's label only;
- private notes cannot be typed there;
- beginning a public program asks for confirmation and needs the public-stage grant;
- `box2-stream gateway revoke 'website:*'` stops it.

**O6. A camera role (optional; AUTHORIZATION: configuration, restart and a preset recall in a public
test).** Only after A3 lists a preset you have checked for a lectern or reading position:

- set `"camera_preset_roles": {"lectern": N}` (never 17 or 18; the program refuses them);
- set `"programming": {"profiles": {"scripture": {"camera": {"preset_role": "lectern"}}}}`;
- run a public scripture program and confirm the camera recalls preset `N` once, at the start;
- remove the role to go back to the stage preset.

**Rollback for every O step:** `box2-stream profile end --then standby` or `box2-stream restore-standby`
ends a program at once. Reinstalling the previous revision (Stage C) removes the feature.

---

## Staged acceptance plan (summary)

| Stage | What | Authorization | Depends on | Status |
|---|---|---|---|---|
| A1 | stage the commit, M0 evidence, staged preflight | none (read-only) | — | NOT RUN |
| A2 | M5 acceptance report | none (read-only) | M5 drill | NOT RUN |
| A3 | camera presets and capabilities (three probe runs) | none (read-only `Get` commands; one audit line each) | A1 | NOT RUN |
| W1 | live website schema | none (read-only) | web host access | NOT RUN |
| B | review; decisions on the monitor point, patrol, tracking (C11, C12, C14) | — (a camera setting change: **yes**) | A, W1 | NOT RUN |
| C | install Issue #11 on the Jetson | **yes** (install, restart) | B | NOT RUN |
| S | standby sign: calibrate 17, night check, preview 18, adopt 18 | none for S1–S3, S5, S6; **yes** for S4, S7 and focus correction | C | NOT RUN |
| L1–L5 | link and promotion on a copy of the site | **yes** (outbound link) | C, W1 | NOT RUN |
| L6 | the same on the live site | **yes** | L1–L5 | NOT RUN |
| T | stage manager in a real set (fake cues) | **yes** (public test) or a show night | C | NOT RUN |
| P5 | physical spotlight and chime | **yes** (each switch-on, each restart) | A3, C | NOT RUN |
| TW | Twitch chat | **yes** (token, outbound) | C | NOT RUN |
| O0 | programming-profile previews on the Jetson, in a scratch folder | none (read-only for production) | — | NOT RUN |
| O1 | install the programming-profiles revision | **yes** (install, restart) | C signed off, O0 | NOT RUN |
| O2 | private practice and reading feedback in the room | none beyond running a private rehearsal yourself | O1 | NOT RUN |
| O3 | a public reading on Twitch, then standby | **yes** (public test) or a show night | O1 | NOT RUN |
| O4–O6 | news bed level, website controls, camera role | **yes** (configuration, link, restart, preset recall) | O3, L1–L5, A3 | NOT RUN |

## Results (copy and fill in)

| Check | Date / time / by | Result | Evidence (file or note) |
|---|---|---|---|
| A1 | | NOT RUN | |
| A2 | | NOT RUN | |
| A3 | | NOT RUN | |
| W1 | | NOT RUN | |
| C1–C7 | | NOT RUN | |
| S1–S6 | | NOT RUN | |
| S7 (preset 18 adopted?) and C17 | | NOT RUN | |
| L1–L6 | | NOT RUN | |
| T1–T10 | | NOT RUN | |
| P5.1–P5.4 | | NOT RUN | |
| TW1–TW5 | | NOT RUN | |
| O0 (each profile previewed) | | NOT RUN | |
| O1 | | NOT RUN | |
| O2 | | NOT RUN | |
| O3 | | NOT RUN | |
| O4–O6 | | NOT RUN | |

---

## Appendix: expected schema (PR #5, migrations 001–003)

Generated from PR #5's migrations. `schema_inspect.php` prints the same format, so the two can be compared
line by line. The test `tools/jetson/tests/test_v7_validation.py` keeps this table in step with PR #5.

<!-- schema:pr5 -->
| Table | Columns |
|---|---|
| `booking_allocations` | booking_id, slot_id, active |
| `booking_tokens` | id, booking_id, token_hash, purpose, expires_at, used_at |
| `bookings` | id, slot_id, stage_name, full_name, email, phone, social_handle, performance_type, consent_level, livestream_allowed, archive_allowed, clips_allowed, adaptation_allowed, feedback_allowed, teleprompter_text, terms_version, consented_at, orientation_version, status, check_in_at, performed_at, host_note, created_at, updated_at, duration_minutes, block_count |
| `clip_candidates` | booking_id, tag, review_status |
| `editorial_candidates` | id, booking_id, week_date, source_reference, source_duration_ms, in_ms, out_ms, title, note, source_verified, layers_cleared, origin, writer_id, review_status, created_at |
| `editorial_grants` | candidate_id, role, tiktok, instagram, facebook, youtube, face_voice, credit_allowed, public_credit, public_handle, version, consented_at, revoked_at |
| `editorial_tokens` | token_hash, candidate_id, role, purpose, expires_at, used_at, version |
| `host_actions` | id, action, reference, created_at |
| `media_assets` | id, kind, disk_name, mime, size, transcript, approved, created_at |
| `rate_limits` | bucket, window_start, hits |
| `reminders` | id, booking_id, type, channel, due_at_utc, sent_at, attempt_count, status, error_message, claim_id, claimed_at, payload |
| `sanitation_checks` | id, show_night_id, location, created_at |
| `schema_migrations` | version, applied_at |
| `show_nights` | id, show_date, timezone, start_at_utc, end_at_utc, status, override_note, guest_host, recording_mode, recording_confirmed_at, created_at, broadcast_source, room_transmission, room_recording, capture_assertions, capture_session_hash, capture_verified_at, private_room_occupied |
| `slots` | id, show_night_id, start_at_utc, end_at_utc, visibility, status |
| `weekly_posts` | week_date, platform, url, recorded_at, removal_requested |
| `weekly_reels` | week_date, master_reference, review_status, created_at |
| `weekly_selections` | week_date, candidate_id, position |
| `writer_submissions` | id, text, alias, contact, credit, perform_allowed, publish_allowed, ai_allowed, music_allowed, withdrawal_hash, status, terms_version, consented_at, created_at |
<!-- /schema:pr5 -->

After the add-on (stage L), these appear as well: `director_commands`, `director_status`,
`director_nonces` (004) and `performer_promotions` (005). Nothing else changes.
