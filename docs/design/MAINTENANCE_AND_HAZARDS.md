# Maintenance state, hazards H1–H4 and the Issue #11 blocker register

Branch `claude/studio-phase3`. **Offline only:** nothing here was installed on the Jetson, and nothing was
restarted or reconfigured. Production stays `c74ccbb` (the show-start repair). The pinned candidates (`5e74895`,
`c74ccbb`, `5feca6f`) and the pinned folders (`tools/jetson`, `tools/p1_candidate`, `docs/hotfix`, `tools/deploy`,
`tools/program_engine`, `tools/stage_occupancy`, `tools/obs_friday`) are unchanged.

## 1. Maintenance state

### What already existed (audited first)

| Need | Already in production (`c74ccbb`) | Gap |
|---|---|---|
| Safe suspension | `show-hold` puts the broadcast in PRIVATE: the house card, no room camera or microphone. PRIVATE outranks the nightly window and never expires by itself. It is audited as `operator_command` / `show_hold`. | Nothing says *why* the venue is held or *when* it should come back. |
| Return to normal scheduling | `auto`: the nightly schedule decides again. | No checks before it; nothing reminds the owner. |
| Night-by-night closures | `config.json` `show_schedule.exceptions` (date → off). | The running stream reads `config.json` only at start-up, so a new exception needs a guarded restart. |
| Booking exclusions | The booking site (PR #5) closes a night with its admin night override (`override_night`, status `closed`). It refuses while bookings are pending. | Nothing tells the site which nights maintenance covers. |
| Program schedule | `tools/programming/schedule.py` can cancel a night. | Maintenance did not cancel Friday programs. |

### What was added

* **`tools/maintenance/plans.py`**: a small file store (`~/box2-programming/maintenance/`, mode 600 in a 0700 folder,
  `flock` for every change).
  * A **plan** has a start, an end and a private reason (at most 200 characters, never published, never audited).
    It lasts at most 14 days, starts within a year and can't overlap another plan.
  * The plan's **closed nights** are the show-night windows it overlaps, worked out from production's own
    `ShowSchedule` (Tuesday off, date exceptions, crossing midnight, DST-safe).
  * States: `planned` → `holding` (begun) → `restored`, or `cancelled` from either open state.
  * The audit file records each change, the plan id and who made it. It never records the reason.
* **The program schedule** (`schedule.py`) treats closed nights as cancelled. A damaged closed-nights file stops the
  schedule from loading (fails closed), rather than being ignored.
* **The Control Center's Maintenance page** (`/maintenance`, under Venue):
  * **Plan**: saves the plan and shows its closed nights.
  * **Begin maintenance: safe hold**: checks the plan can begin, then asks production for `show-hold` through the
    existing Director Console bridge, then records the result. If production refuses, or the installed console has
    no `show-hold` (`ab97b31`), the plan stays `planned` and the page says so.
  * **Return to the schedule**: needs the three room checks ticked (nobody outside the show in view; cameras not
    moved, or the change checked; NVR, SD cards and cloud still not recording the room). If a show window is open
    now, or the time can't be worked out, it also needs an explicit "go public now" confirmation. Then it asks
    production for `auto`.
  * **Cancel**: a cancelled plan that was holding **keeps the safe hold**; returning is still a separate decision.
  * **The overview** shows a reminder when a plan starts within 12 hours and isn't begun, when it is holding, and
    when it is past its end but still holding.
  * **Closed nights download** (`box2-closed-nights.json`): dates, times and "Closed for maintenance" only. Nothing
    is sent to the booking site; the owner closes each night with the site's own override.
* **CLI, read-only:** `python3 -m tools.maintenance status` and `closed-nights`.

### What it never does

* It never begins or ends maintenance by itself. A plan's start and end times only drive reminders.
* It never makes the broadcast public automatically. It never grants a camera, the microphone or recording.
* It never edits `config.json`, never restarts the service and never touches the booking site's database.
* **Until a plan is begun, the nightly schedule still goes live at its time.** The page says this.

### Acceptance

| Check | Method | Result |
|---|---|---|
| Night calculation: Tuesday off, crossing midnight, DST spring (5 h) and fall (6 h), date exceptions | 13 unit tests in `tools/maintenance/tests` | PASS |
| Lifecycle, refusals, one plan holding at a time, bounds, reminders, two writers, damaged file left alone, modes | the same tests | PASS |
| Begin uses production's own safe hold (`c74ccbb` console), audited as `show_hold`; restore needs the room checks; cancel keeps the hold; begin fails closed on `ab97b31` | 6 Control Center tests against the real pinned console | PASS |
| The program schedule cancels closed nights; an untrusted file stops it | unit tests | PASS |
| Begin and return on the Jetson, from the office, with the console's real state | owner, outside 20:30–02:30, during a quiet afternoon | NOT RUN (physical) |
| The booking site closes the downloaded nights | owner, in the site's admin | NOT RUN (website) |

### Rollback

Stop using the page. To remove it, revert the commit: the Control Center loses the page, and the program schedule
stops reading closed nights. The plans folder can be deleted. A plan that is holding is just production's PRIVATE
mode; `box2-stream auto` (or the Control Center's Auto) leaves it, as before.

## 2. Hazards H1–H4

The four hazards come from §11 of `docs/audit/P1_BROADCAST_RELIABILITY_EVIDENCE_2026-12-08.md`. The remedies are
**prepared, not applied**: every hazard stays **unresolved** until the owner runs its remedy and checks it.

| | Hazard | Remedy prepared | Status |
|---|---|---|---|
| H1 | The `5e74895` installer leaves an unguarded `ROLLBACK.sh` in every backup folder (`~/box2-stream/.backup/<UTC>/`): no time guard, no source check, no `INSTALLED_FROM.txt` restore. The installer is pinned and isn't changed. | `tools/hazards/legacy_rollback.py`: `scan` (read-only); `quarantine --yes` keeps each original byte for byte as `ROLLBACK.sh.unguarded` (mode 0400) and puts a script in its place that refuses (exit 64) and names the guarded command; `restore --yes` undoes it after checking both files. All or nothing. Outside 20:30–02:30 on a synchronized clock only. | UNRESOLVED: remedy NOT RUN on the Jetson. Must be re-run after each accepted install, because the installer writes a new script every time. |
| H2 | The Dec 7 capture (`p1_broadcast_capture.py`, CP2a) has no time guard of its own. | `tools/hazards/offpeak.py run -- COMMAND`: refuses inside the window, on an unsynchronized clock, past its deadline (default 20:15), or when the estimate runs past it. Runs at `nice 19` and `ionice -c3`; stops the job at the deadline and exits 75, reported INCOMPLETE. The pinned capture tool isn't changed. | UNRESOLVED: remedy NOT RUN on the Jetson. |
| H3 | The Dec 7 Twitch VOD expires (7 days by default, 14 for Affiliates, 60 for Partners). | Nothing software can recover. Procedure below for the next incident. | Dec 7 VOD: **probably expired** (today is Dec 15) unless the owner downloaded it; UNKNOWN here. |
| H4 | A remote NVR download goes up the venue's internet connection, which the broadcast shares. | `offpeak.py` keeps it out of the show window. It sets **no** bandwidth limit, so the download should still be done on the venue's own network. | UNRESOLVED (procedure only). |

### H1: why the quarantine is safe for the guarded rollback

* The guarded rollback (`p1_install.py rollback --target …`) never runs `ROLLBACK.sh`.
* Its backup source reads only the program files, the unit file and `stage_director/` from a backup folder, and
  verifies them against the manifest. The extra files are ignored.
* `verify_backup` (right after CP5) only needs `ROLLBACK.sh` to be a file. Quarantine is not run between CP0 and
  CP9.
* No other tool lists or prunes the backup folders (checked by search).
* Tested against **two real runs of the pinned installer**: the stub refuses and changes no program file; `restore`
  brings back the original bytes and mode, and the restored script still works; a tampered saved copy stops
  `restore`; a failure part-way undoes every folder; links are left alone.

### H3: preserving broadcast evidence next time

1. **Within 24 hours of an incident**, in the Twitch Creator Dashboard, make a **Highlight** of the part that
   matters. Highlights don't expire, but highlights and uploads share a 100-hour storage cap per channel (from
   April 19, 2025), so keep them short.
2. **Download the past broadcast** (Video Producer → the broadcast → Download) to the owner's own computer. Keep it
   private: it may contain room audio from the set.
3. **Export the NVR footage** for the same minutes in the Reolink app, on the venue network, or remotely only with
   `offpeak.py` outside the window.
4. Record the file names and SHA-256 hashes in the incident's evidence record. Never upload recordings to GitHub.

## 3. Issue #11 blocker register

Issue #11 ("Venue Director — website controls, stage timing, standby calibration and performer promotion") stays
**BLOCKED**. Its offline work exists, but none of it is installed. It can't be, until two things hold:

1. **P1 physical acceptance.** Most Issue #11 items change the renderer, the mixer or the console. The P1R
   qualification (`docs/runbooks/P1_REVISION_QUALIFICATION.md`, CP0–CP9 with the ±150 ms writer-offset limit and
   the encoded sync checks) must pass first.
2. **A port onto the accepted base.** The Issue #11 code is 27 commits on `claude/practical-gates-mq8k03`, branched
   from `ab97b31`. The hotfix line (`5e74895` → `c74ccbb` → `5feca6f`) also branches from `ab97b31`. They overlap in
   five files: `tools/jetson/box2_stream.py`, `box2_console.py`, `box2_control.py`, `install_service.sh` and
   `stage_director/tests/test_stream_resilience.py`. So each item must be ported onto the accepted base, not
   cherry-picked. The Phase III integration candidates (`docs/design/INTEGRATION_CANDIDATES.md`) show the pattern:
   small hooks, off by default, built on both `prod` and `p1r`.

| Issue #11 item | Offline work | Blocked by | Next owner step (when allowed) |
|---|---|---|---|
| Standby cinematography (presets 17 and 18, sign sharpness, focus) | V1 sign validation and the read-only `camera-probe`; camera reconciliation (`a87ac5c`) | P1 acceptance (renderer); port; focus correction is off by default. Presets 17 and 18 must not change. | The read-only camera rows of `docs/runbooks/ISSUE11_PHYSICAL_VALIDATION.md`, outside show hours |
| Website-linked administration and the shared command gateway | V2 gateway; V3 outbound-only link and the PHP add-on (`web/director`) | Website change needs owner approval and an HTTPS check; port. The Control Center now covers local control from the office without the website. | Owner decision: is the website link still wanted alongside the Control Center? |
| Twitch moderator and chat commands | V6 chat adapters (off) | Twitch chat is off; needs a bot account, its token through the environment's credential form, and named owner grants | — |
| Mode-aware presentation (ticker, countdown, lower thirds, expiring themes) | V4 planner; the programmable ticker (Phase I, Issue #21); layouts L1–L6 (`3472f67`, off by default) | P1 acceptance (renderer); port | The ticker part is usable today through the existing ticker file (`docs/runbooks/PROGRAMMABLE_TICKER.md`) |
| Stage manager, timer and cues, including the Dec 7 lighting and overtime direction | V5 (fake actuators); the stage-event hub (`tools/stage_events`, Phase III) with the Dec 7 grace and overtime rules; R2 occupancy gate candidate | P1 acceptance; the floor calibration; spotlight write and siren play are **unverified** on this camera; any light or alarm test needs separate owner authorization | Read-only capability probe, then an authorized actuator test outside show hours with the owner present |
| Booking-aware performer promotion | V6 promotion and `web/director/migrations/005_performer_promotion.sql` | The live site's schema was never inspected; a migration needs owner approval and a backup | `web/director/tools/schema_inspect.php`, read-only, on the site |
| Oration profiles | `8705263` (owner accepted the offline checkpoint) | Physical part (2) NOT RUN; port | — |
| Adaptive layouts and ChessHeat | L1–L6 (`3472f67`), off by default | P1 acceptance; no validated ChessHeat study yet | — |

**No Issue #11 feature work was done in this phase.** This register only records where each item stands.

## 4. Validation

| Claim | Method | Result |
|---|---|---|
| Maintenance store and schedule | 13 tests in `tools/maintenance/tests` | PASS |
| Maintenance page against the pinned consoles | 6 tests in `tools/control_center/tests/test_maintenance_pages.py` | PASS |
| H1 tool against the real pinned installer | 6 tests in `tools/hazards/tests` (two real installs) | PASS |
| H2/H4 runner: refusals, exit status, priority, deadline stop | 3 tests | PASS |
| Window edges, DST nights | 1 test | PASS |
| Manifests | `MANIFEST.sha256` tests in each folder | PASS |
| Any remedy on the Jetson | — | NOT RUN (owner, outside the window) |
| H1–H4 resolved | — | NOT RUN: all four stay unresolved |
| Issue #11 | — | BLOCKED |
