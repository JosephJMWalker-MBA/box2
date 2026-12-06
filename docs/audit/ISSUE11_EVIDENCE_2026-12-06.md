# Issue #11 evidence: booking-aware stage management and performer promotion (V0–V7)

Branch `claude/practical-gates-mq8k03`, commits `589eebe` (V0) to the V7 commit that adds this file.
The owner's camera comments of 2026-12-05 are reconciled in `ISSUE11_CAMERA_RECONCILIATION_2026-12-06.md`
(commit `a87ac5c`). That work supersedes this file's A3 row list (now C1–C17) and its Stage S (presets 17
and 18).
Nothing was merged, deployed, installed or restarted. Nothing was changed on the Jetson, the NVR, the
cameras, box2.yurrmom.com, its database or Twitch. No light, chime or alarm was switched.

**Where the checks ran:**

- a cloud sandbox: Python 3.13.18, PHP 8.3.6, SQLite 3.45.1;
- GitHub Actions: Python 3.12, PHP 8.3.

The checks used fake Jetson homes, a fake NVR, a fake cue actuator and synthetic booking databases built
from the PR #5 migrations.

Every check that needs the Jetson, the room or the live website is:

- **NOT RUN** when it is read-only and needs only access this session does not have;
- **BLOCKED** when it needs an action that requires separate owner authorization.

The owner-run procedure for all of them is `docs/runbooks/ISSUE11_PHYSICAL_VALIDATION.md`.

## Deployed state (reconciled)

- **What is on the Jetson.** The owner reports that M1–M2–M5 is deployed on the physical Jetson.
  - The last commit before Issue #11 is `ab97b31` (the M5 handoff).
  - The exact deployed commit is confirmed by runbook step A1: M0 evidence plus drift compare. It is not
    assumed here.
- **What is not deployed.** None of the Issue #11 code (V0–V7) is deployed.
  - `acceptance-report` (V0) and `camera-probe` (V1) did not exist when M5 was deployed.
  - The runbook therefore runs them from a staged copy beside production (A1–A3). Staging changes
    nothing that is running.
- **Outstanding M5 physical acceptance.** This is still open. Two things must happen:
  - the owner's M5 drill (DEPLOYMENT_M5 Part D);
  - then `acceptance-report` (runbook A2), whose rows A1–A8 say PASS, FAIL or NOT RUN with the next step.
- **What ships off.** Issue #11 ships every new external or physical function **off or inert**:
  - the website link is off;
  - Twitch chat is off;
  - cue actuators are `fake`;
  - the chime is `none`;
  - standby focus correction is off.
- **The broadcast.** Standby is meant to look as before (runbook C7), with these differences:
  - the countdown names the real next show;
  - seasonal themes retire on their own dates;
  - legacy "NOW ON STAGE" and "UP NEXT" ticker lines are not shown outside a set;
  - the standby picture is checked against the wall-sign calibration once one is saved (until then, the
    deployed fixed crop stays).

## What Issue #11 adds

| Stage | Requirement (Issue #11) | Implementation | Owner entry points |
|---|---|---|---|
| V0 | M5 physical acceptance from real saved sessions | Read-only acceptance report: ledger, segment hashes, exports, drill commands; no titles, notes or transcript text | `acceptance-report` |
| V1 | Standby camera focus and positioning | Wall-sign validation against an owner calibration, synthetic card on any doubt, bounded focus correction (off by default), mic isolation reported as policy rather than a fault, read-only camera capability probe | `sign …`, `camera-probe` |
| V2 | One command gateway for console, website, Twitch, moderators and future agents | Principals, capability registry, sensitive capabilities only by named owner grants, kill switches, signed envelopes with TTL, nonce and revocation, chat grammar and cooldowns, audit | `gateway …` |
| V3 | Website-linked Director controls | Outbound-only signed link (the Jetson polls; no open port); PHP add-on to the PR #5 site, applied by `overlay.py` | `link …` |
| V4 | Mode-aware presentation | One planner for badge, ticker, countdown and lower third; house programming identical in standby, private, private rehearsal and off; DST-safe countdown; owner messages with expiry | `message …` |
| V5 | Booking-aware stage manager, automatic timing, performer cues | Line-up, presence-and-speech timer start (no identification), 5-minute pulses, wrap-up light, conditional chime; CueWorker safety rules; fake actuator by default | `lineup …`, `timer …`, `cue clear` |
| V6 | Promotional integration with the existing booking form | Opt-in "Promote me" on the existing form, separate from recording consent; host approval; withdrawal link; public `/lineup`; signed line-up to the Jetson; post-set bumper with no third-party links on air; Twitch IRC adapter (off by default) | `/admin/promotions`, `twitch …` |
| V7 | Owner-executable physical validation | This file; `ISSUE11_PHYSICAL_VALIDATION.md`; bounded `cue test`; read-only website schema inspector | `cue test …`, `php tools/schema_inspect.php` |

**Existing bookings and interfaces.** The booking form, the booking table and the PR #5 routes are
reused, not replaced. Migration 005 adds one table (`performer_promotions`). The PR #5 suites pass
unchanged on the patched site (E3), and `promotion.php` checks that existing booking rows are
byte-identical after the migration.

**What V7 adds:**

- `box2-stream cue test light|chime [SECONDS] --confirm` (`box2_stage.op_cue_test`, gateway `cue.test`):
  - one light pulse of 1–5 s, or one chime;
  - local principals only (CLI, console);
  - refused on the public stage, with a set armed or running, during show hours and in the 30 minutes
    before them;
  - ended by going public, a set, `cue clear` or a fault.
- `web/director/tools/schema_inspect.php`:
  - CLI only; opens the database read-only (`SQLITE_OPEN_READONLY` plus `query_only`);
  - prints table, column and index names and the applied migrations, never a row.
- `docs/runbooks/ISSUE11_PHYSICAL_VALIDATION.md`:
  - stages A (read-only), W1, B (review), C (install), S (standby), L (website), T (stage manager),
    P5 (physical cues) and TW (Twitch);
  - an authorization table, safe-state commands, rollback per stage and a results table;
  - an appendix with the expected PR #5 schema, kept honest by a test.

## Validation claims

### Offline (this session)

| ID | Claim | Command or method | Evidence | Disposition |
|---|---|---|---|---|
| E1 | Full Python suite, no skips | `python tools/ci/run_tests.py` | `Ran 415 tests in 225.840s`, `OK`; `ran=415 failures=0 errors=0 skipped=0 disallowed_skips=0` | **PASS** |
| E2 | CI on the last pushed commit before V7 | GitHub Actions "BOX2 Python tests", run 47585325675, commit `82ad803` | `completed success` | **PASS** |
| E3 | PR #5 suites unchanged on the patched site; add-on suites | `git archive origin/codex/private-room-top5`, `overlay.py`, then `php tests/<suite>.php` | run.php 78, http.php 67, migrations.php 65, blocks.php 64, p1.php 67, ops.php PASS, p1-upgrade.php PASS, director.php 42, promotion.php 68; all exit 0 | **PASS** |
| E4 | PHP lint | `php -l` on every PHP file in `web/director` (also in `test_v3_link`) | 10 files, no errors | **PASS** |
| E5 | Python compiles; shell scripts parse | `python -m compileall -q tools`; `bash -n` on tracked `*.sh` | no output; 2 scripts | **PASS** |
| E6 | Owner command reference is executable | `tests/test_owner_commands_doc.py` (runs every `verify:` block in an installed sandbox) | 4 tests OK, including the new `cue test` syntax block | **PASS** |
| E7 | Per-stage test modules | `unittest` loader counts | V0 6, V1 7+13+4, V2 17, V3 10, V4 22, V5 23, V6 30, V7 8 | **PASS** (inside E1) |
| E8 | Cue test pulse bounded | `test_light_pulse_is_bounded_then_off`: request 30 s | answered "on for 5 s"; one switch-on; everything cleared within 5.2 s; at least 1 s | **PASS** |
| E9 | Cue test refused on air or with a set; ended by going public | `test_refused_on_air_or_with_a_set_and_ended_by_going_public` | refusals "public stage", "armed or running", "already running"; light off on the first public tick | **PASS** |
| E10 | `cue clear` and a fault end a test | `test_cue_clear_and_fault_end_the_test` | light off; `_test_until` cleared on fault | **PASS** |
| E11 | One chime per request | `test_one_chime` | 1 chime event for 2 requests | **PASS** |
| E12 | Only local, never in show hours | `test_only_local_and_outside_show_hours` | refused for the website (even with `stage.manage` granted) and for a Twitch moderator or broadcaster; for the CLI, refused at 2026-12-11 21:30 EST (1797042600) and 20:35 EST (1797039300), and reaches the stage op at 2026-12-08 15:00 EST (1796760000) | **PASS** |
| E13 | Not in public modes | `test_not_in_public_or_rehearsal_modes` | `reason=mode` | **PASS** |
| E14 | CLI needs `--confirm` | `test_cli_needs_confirm` | 4 malformed forms refused | **PASS** |
| E15 | Schema inspector is read-only and prints no rows | `test_read_only_names_only_and_matches_the_runbook`, on a PR #5-migrated database with a marker booking | sha256 unchanged; no `-wal` or `-journal` file; marker stage name, legal name, email and date absent; missing file exits 2 | **PASS** |
| E16 | Runbook schema appendix equals PR #5 | the same test compares the inspector's table rows with the appendix | identical | **PASS** |
| E17 | Existing bookings preserved by migration 005 | `promotion.php`: "migration 005 leaves existing bookings byte-identical" | passes (E3) | **PASS** |
| E18 | An upgraded V3 site equals a fresh install; overlay idempotent | `test_overlay_upgrades_a_v3_site_to_the_same_result_and_is_idempotent` (V3 commit `eeda4ed`) | file-by-file identical; a hand-changed file aborts with "Nothing was changed" | **PASS** |
| E19 | Book, approve, check in, line-up link and withdraw, end to end | `test_book_approve_check_in_link_and_withdraw` (real PHP server, real link, real gateway) | passes | **PASS** |
| E20 | Runbook commands, config keys and quoted outputs match the code | Read against `box2_stage.py` settings, `box2_stage_cli.status_text`, gateway refusal text, `LocalChime` tones, `box2_twitch` config, CLI dispatch | matched; two corrections made (F2, F3) | **PASS** |

### Physical and production (owner-run)

| ID | Check (runbook step) | Why not run here | Disposition |
|---|---|---|---|
| P1 | A1 staged copy, M0 evidence, staged preflight | read-only, but needs the Jetson | **NOT RUN** |
| P2 | A2 M5 acceptance report | needs the Jetson and the owner's M5 drill | **NOT RUN** |
| P3 | A3 camera capability probe (rows C1–C8) | needs the NVR (read-only `Get` commands) | **NOT RUN** |
| P4 | W1 live website schema (`schema_inspect.php`) | the live box2.yurrmom.com code and database are not reachable from this session | **NOT RUN** |
| P5 | C Install Issue #11 on the Jetson | installation and restart need authorization | **BLOCKED** |
| P6 | S1–S6 standby calibration | needs C; focus correction also needs authorization | **BLOCKED** |
| P7 | L1–L5 website add-on on a copy of the site | needs web host access and a copy of the site | **NOT RUN** |
| P8 | L6 live website change and the link service | production change; new outbound connection | **BLOCKED** |
| P9 | T1–T10 stage manager in a real set | needs C and a public test or a show night | **BLOCKED** |
| P10 | P5.1–P5.4 spotlight and chime | switching a physical cue needs authorization | **BLOCKED** |
| P11 | TW1–TW5 Twitch chat | bot token and new outbound connection need authorization | **BLOCKED** |

## Findings fixed during V6 and V7

1. **Overlay upgrade doubled lines.**
   - The legacy anchors were fragments of the V3 replacements, so re-running on a V3 site inserted
     some lines twice.
   - Legacy anchors are now complete earlier replacements.
   - E18 proves that an upgraded site equals a fresh install.
2. **The bumper vanished on `lineup advance`.** The next performer is armed at once, which replaced the
   bumper. It is now kept for 10 minutes by reference and looked up live, so a withdrawal removes it at
   once. A cancelled set has none.
3. **A withdrawal could wait a poll.**
   - The website stamps whole seconds, so a second line-up within the same second was refused as "not
     newer".
   - The same second is now accepted when the content differs. An identical replay is still refused.
4. **Ticket link hidden.** On `/lineup` a checked ticket link was hidden when the next-show line was
   empty. Fixed.
5. **Stale chat commands reached the hooks.** Twitch lines that the gateway dropped as stale were passed on
   to the non-command hooks. Command-shaped lines now never reach the hooks.
6. **F2: Runbook S6 named the wrong field.** It now quotes `signal_integrity.status` =
   `MIC_ISOLATED_BY_POLICY` and `mic_interruptions`.
7. **F3: Runbook A3 table did not name the report rows.** It now cites rows C1–C8 of the probe report.
8. **V5 fault test.**
   - `test_tick_fault_clears_cues` meant its first tick to be normal, but the stub already lacked the
     microphone level, so both ticks faulted.
   - It also printed a stray "Stage manager fault" line in every CI log.
   - The first tick is now genuinely clean, and the test asserts that it is not a fault.
9. **Doc accuracy.** The first draft of the `cue test` entry said that a show never clears a cue fault.
   That was wrong: arming the next set clears it (V5 design). The text was corrected before commit.

## Blockers and open items

- **Camera spotlight.**
  - The `SetWhiteLed` parameters are unverified on this camera and firmware.
  - A3 row C6 decides whether P5 is possible. A `NOT FOUND` makes P5 **BLOCKED**, and the cues stay on
    the fake actuator.
- **Chime.** Whether the Jetson's audio output reaches the room is unknown. Runbook P5.3 finds out with
  `aplay -l` (read-only).
- **Website schema.** The live box2.yurrmom.com code and database could not be inspected.
  - The add-on targets PR #5 (`origin/codex/private-room-top5`).
  - W1 compares the live schema with the appendix before anything is applied there.
  - If it differs, stop at stage B.
- **Withdrawal link.** It is shown on the booking receipt only, not emailed. Emailing it needs the
  pluggable email transport (AGENTS.md).
- **Issue #10 audience features** (`!nuts`, voting, overlays) are not implemented. The Twitch adapter only
  passes non-command lines to hooks.
- **Twitch.** It needs a bot account and an OAuth token (file mode 600), set up by the owner.
- **M5 drill.** The owner's M5 drill and the A2 report are still outstanding.

## Staged acceptance plan and rollback

The order is:

1. A1 → A2 → A3 → W1 (all read-only).
2. B (review).
3. C (install, authorized).
4. S, then L1–L5 on a copy, then L6 (authorized).
5. T.
6. P5 (authorized, off air, outside show hours).
7. TW (authorized).

Each step's prerequisites are in the runbook's summary table.

**Making everything safe at any moment.** None of these needs the website or Twitch:

- `box2-stream cue clear` switches the light and chime off;
- `box2-stream privacy` puts standby on air;
- `box2-stream gateway off` pauses every remote source.

**Rollback, by stage:**

- **Jetson (C).**
  - Run `DEPLOYMENT_M5.md` "Roll back" (`ROLLBACK.sh`, `daemon-reload`, restart).
  - Files added by Issue #11 (`stage/`, `standby/`, `lineup.json`, `messages.json`, `gateway.db`,
    `link_status.json`) are ignored by the previous version.
- **Standby (S).** `sign restore VERSION` or `sign clear`.
- **Website (L).**
  - Run `gateway off --source website` and set `"link": {"enabled": false}`.
  - Restore the files `overlay.py` changed from the backup.
  - Tables 004 and 005 are ignored by the previous code; dropping them is optional (`INSTALL.md`).
- **Cues (P5).** `cue clear`, then `"actuator": "fake"` and `"chime": "none"` with a restart.
- **Twitch (TW).** `gateway off --source twitch`, set `"twitch": {"enabled": false}`, and stop
  `box2-twitch.service`.
