# Issue #11 physical validation (owner-run)

**Status: prepared offline; nothing here has been run on the Jetson, the NVR, the cameras or the website.**
Every check below starts as `NOT RUN`. You run them yourself, at the Jetson (keyboard or SSH) or on the web
host. No development agent is needed.

This runbook covers what software tests cannot show: the real camera, the real room, the real website.
`docs/audit/ISSUE11_EVIDENCE_2026-12-06.md` lists what *was* verified offline, with dispositions.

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
| A public stage test | the room goes on air |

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

### A1. Stage the Issue #11 version beside production

Follow `DEPLOYMENT_M5.md` **Part A**, with the reviewed Issue #11 commit (the head of
`claude/practical-gates-mq8k03` that you approve). It clones into a new folder, backs up, takes the M0
evidence, stages the new code in `~/box2-staging-<UTC>/box2-stream/`, and checks the production settings
with the new code. It never writes in `~/box2-stream`, never restarts anything and never contacts the NVR.

Expected: every row `PASS`, as in `DEPLOYMENT_M5.md`. Additional `WARN` rows that are normal at this point:

- `standby-sign`: the wall sign is not calibrated yet (stage S).
- remote sources, the link and Twitch are off; the stage actuator is `fake`.

In the steps below, `STAGED` means that staged program:

```bash
STAGED=$(ls -d ~/box2-staging-*/box2-stream | tail -1)/box2_stream.py
```

### A2. M5 acceptance on the deployed version

M1, M2 and M5 are deployed. Their outstanding physical acceptance is the owner drill in `DEPLOYMENT_M5.md`
Part D, step 9 onwards (private rehearsal → save → transcript → export → standby). The report command came
after the deployed version, so run it from the staged program. It reads the session ledger read-only and
changes nothing:

```bash
BOX2_HOME=~/box2-stream python3 "$STAGED" acceptance-report --out ~/m5-acceptance.md
```

- Expected after the drill: rows A1–A7 `PASS`; A4 `NOT RUN` until the speech model is installed.
- `NOT RUN` rows name what to do first. Any `FAIL` blocks M5 acceptance; keep the file with the record.

### A3. Camera capabilities (read-only)

```bash
BOX2_HOME=~/box2-stream python3 "$STAGED" camera-probe --out ~/camera-probe.md
```

It logs in to the NVR once, sends only `Get` commands, and logs out. Nothing moves, switches or sounds. The
broadcast holds its own NVR session; if the NVR allows only one, the probe fails cleanly and the broadcast
is unaffected (record `FAIL` with the message).

Read `~/camera-probe.md` and record:

| Question | Report row | What it decides |
|---|---|---|
| Firmware and model recorded | C1 | which Reolink API notes apply |
| Preset 17 (privacy, wall sign) and preset 16 (stage) present | C2, C3 | standby framing (stage S) |
| Focus position and range reported | C4 | whether focus correction is possible at all |
| Autofocus on or off | C5 | whether focus correction is needed at all |
| White LED (spotlight) controllable | C6 | whether P5 is possible; `NOT FOUND` makes P5 `BLOCKED` |
| Audible alarm (siren) present | C7 | **informational only**: BOX2 never uses it |
| Channel abilities | C8 | background for C4 to C6 |

The report has no addresses, serial numbers, names or passwords. Skim it, then it can be shared.

### W1. The live website's schema (read-only, on the web host)

The admin live at box2.yurrmom.com is not in this repository and could not be inspected. Before the
Director link or promotion is installed there, compare its database with PR #5's.

1. Copy `web/director/tools/schema_inspect.php` to the web host, outside the web root.
2. Run it against the site's SQLite file: `box2.sqlite` inside the folder that the site's private config names
   as `storage_path`:

```bash
php schema_inspect.php /private/path/box2.sqlite > ~/box2-schema.md
```

It opens the database read-only and prints table, column and index names, applied migrations, and the PHP
and SQLite versions. It never prints a row, a count, a name or an email. It is safe while the site is live.

3. Compare `box2-schema.md` with the **appendix** below.

| Result | Meaning | Next |
|---|---|---|
| Same tables and columns as the appendix (001–003) | the live site is PR #5 | stage L can use the overlay as tested |
| Extra tables or columns | the live site has changes not in this repository | a maintainer reviews them before stage L |
| Missing tables, or no `schema_migrations` | not the PR #5 schema | stage L is `BLOCKED`; the add-on is not applied |
| Not SQLite, or no file | a different site | stage L is `BLOCKED` |

If PHP cannot run there, `sqlite3 -readonly /private/path/box2.sqlite .schema` prints the same structure
(without rows). Delete the script from the host afterwards.

---

## Stage B. Review (no production change)

1. Stage A rows: every row `PASS` or explained.
2. `camera-probe.md`: decide whether P5 (spotlight) is possible.
3. `box2-schema.md`: decide whether stage L can proceed.
4. Record who authorizes stage C, the commit and the SHA-256 of the evidence archive (as in
   `DEPLOYMENT_M5.md` Part B).

---

## Stage C. Install the Issue #11 version on the Jetson (AUTHORIZATION)

Follow `DEPLOYMENT_M5.md` **Part C** with the reviewed commit: the installer backs up every replaced file,
writes `ROLLBACK.sh`, and restarts only when asked. Everything new in Issue #11 ships **off or inert**:

| Feature | Default after install |
|---|---|
| Standby sign check | uncalibrated: the same fixed crop as before (`standby.uncalibrated: legacy`) |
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
| C2 `sign` | a state such as `uncalibrated` or `settling`, standby on air as before |
| C3 `lineup` | "No set."; cues: light off, actuator `fake` |
| C4 `gateway` | remote commands not paused; every source `off` |
| C5 `link status` | `Link: off` |
| C6 `twitch status` | `Twitch chat: off` |
| C7 the broadcast | standby looks as before: the same wall sign, ticker and countdown. Expected differences: the countdown names the real next show; a seasonal theme past its dates is gone; old "NOW ON STAGE" or "UP NEXT" ticker lines are not shown outside a set |

**Rollback:** `DEPLOYMENT_M5.md` "Roll back" (end any session, `ROLLBACK.sh`, `daemon-reload`, restart). The
files Issue #11 adds (`stage/`, `standby/`, `lineup.json`, `messages.json`, `gateway.db`,
`link_status.json`) are ignored by the previous version and can stay.

---

## Stage S. Standby wall sign (outside show hours)

The software never moves the camera here. Preset 17 is yours to set in the Reolink app.

1. **S1.** In the Reolink app, check preset 17: the sign centred, about a third of the picture, sharp. If
   you re-save it, do it now (outside show hours).
2. **S2.** Put standby on air and wait 10 seconds:

```bash
box2-stream privacy
```

3. **S3.** Preview, adjust the region until the yellow box frames the sign, then save:

```bash
box2-stream sign preview --roi 0.30,0.25,0.70,0.62
```
```bash
box2-stream sign save --roi 0.30,0.25,0.70,0.62 --note "preset 17 checked"
```

Copy `~/box2-stream/standby/preview.jpg` off the Jetson to look at it (it is mode 600 and stays private).

4. **S4.** For two minutes, `box2-stream sign` should read `verified`, and the broadcast shows the sign.
5. **S5 (doubt drill, optional).** Hold a sheet of paper in front of the sign for 10 seconds. Within a few
   seconds the broadcast shows the synthetic BOX 2 card (no room pixels), and `sign` reads `misframed` or
   `unreadable`. Take the paper away: after two good readings the sign returns.
6. **S6 (microphone isolation is not an alarm).** In standby the room microphone is off by policy.
   `box2-stream integrity` shows `"status": "MIC_ISOLATED_BY_POLICY"` under `signal_integrity`, and
   `mic_interruptions` does not grow. Record that standby raises no fault or alert for the missing
   microphone.

**Focus correction (AUTHORIZATION, optional).** Only if A3 reported a focus range, and only if the sign
drifts out of focus on its own. With `"standby": {"focus_correction": "focus_pos"}` and a restart, the
service may restore the calibrated focus position: only in standby, never in the show window, a few
spaced attempts, then a cool-down. Watch it once outside show hours; switch it back to `off` if anything
looks wrong.

**Rollback:** `box2-stream sign restore VERSION` (an earlier calibration) or `box2-stream sign clear`
(back to uncalibrated; history kept).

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

## Staged acceptance plan (summary)

| Stage | What | Authorization | Depends on | Status |
|---|---|---|---|---|
| A1 | stage the commit, M0 evidence, staged preflight | none (read-only) | — | NOT RUN |
| A2 | M5 acceptance report | none (read-only) | M5 drill | NOT RUN |
| A3 | camera capability probe | none (read-only `Get` commands) | A1 | NOT RUN |
| W1 | live website schema | none (read-only) | web host access | NOT RUN |
| B | review | — | A, W1 | NOT RUN |
| C | install Issue #11 on the Jetson | **yes** (install, restart) | B | NOT RUN |
| S | standby sign calibration | none for S1–S6; **yes** for focus correction | C | NOT RUN |
| L1–L5 | link and promotion on a copy of the site | **yes** (outbound link) | C, W1 | NOT RUN |
| L6 | the same on the live site | **yes** | L1–L5 | NOT RUN |
| T | stage manager in a real set (fake cues) | **yes** (public test) or a show night | C | NOT RUN |
| P5 | physical spotlight and chime | **yes** (each switch-on, each restart) | A3, C | NOT RUN |
| TW | Twitch chat | **yes** (token, outbound) | C | NOT RUN |

## Results (copy and fill in)

| Check | Date / time / by | Result | Evidence (file or note) |
|---|---|---|---|
| A1 | | NOT RUN | |
| A2 | | NOT RUN | |
| A3 | | NOT RUN | |
| W1 | | NOT RUN | |
| C1–C7 | | NOT RUN | |
| S1–S6 | | NOT RUN | |
| L1–L6 | | NOT RUN | |
| T1–T10 | | NOT RUN | |
| P5.1–P5.4 | | NOT RUN | |
| TW1–TW5 | | NOT RUN | |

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
