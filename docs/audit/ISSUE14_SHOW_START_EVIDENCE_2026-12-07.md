# Issue #14: the 9 PM show start on Dec 6, 2026 (diagnosis, fix and evidence)

**Status: not closed.** The fix is tested offline only. The cause is narrowed down from the deployed code, but
it is **not confirmed from the Jetson**: no production evidence has been read. Nothing was deployed or
restarted. No camera, light, alarm or setting was touched.

## 1. What was reported

At 9:02:38 PM ET on Sun Dec 6 (02:02:38 UTC Dec 7), the broadcast still showed:

- the standby wall shot and the chess card;
- the badge "BLACK FRIDAY | STANDBY";
- the countdown card "SHOWTIME! / STAGE RETURNING SHORTLY".

3 viewers were watching. The owner was on stage.

## 2. What the deployed code proves, and what it does not

All of this was read at `ab97b31`, the last commit before the Issue #11 work. The owner reported M1, M2 and M5
as deployed. The exact deployed revision is **unconfirmed**; step 1 in section 6 confirms it.

| # | Finding | Method | Disposition |
|---|---|---|---|
| F1 | The countdown card is drawn only while the stream is in its standby view (`current_view_mode == "privacy"`). It prints "SHOWTIME!" and "STAGE RETURNING SHORTLY" when the time to the next window is 0. So at 9:02 the stream was in a standby view **and** its schedule said the window was open. | read `ShowtimeCountdownOverlay.draw/_build_card`, `run_worker` | PASS (code) |
| F2 | The countdown and the mode decision use the **same** schedule object, refreshed every 0.5 s in `_poll_authority`, in the same loop that drew the card. So the decision at 9:02 was STANDBY with the window open. That rules out a wrong schedule or time zone, and a frozen loop. | read `_poll_authority`, `seconds_until_showtime` | PASS (code) |
| F3 | The picture was the wall shot (room camera on), not the synthetic private card. That rules out PRIVATE and OFF. | owner report + `run_worker` render branches | PASS (code + report) |
| F4 | Every standby the deployed code writes is permanent until `box2-stream auto`. In `resolve_mode`, a standby view outranks the nightly window. The writers are: `standby`/`privacy`/`brb`, `finish` (default `--then standby`), `cancel`, `restore-standby`, the console's **Standby (wall sign)** and **End everything, standby**, the console's default "Afterwards: Standby", and the capture service when a private rehearsal's time is up. None of them sets an end. | read `box2_control.set_view/finish/cancel/restore_standby`, `box2_capture._clear_request`, `box2_authority.resolve_mode` | PASS (code) |
| F5 | With `view=privacy` at 21:02:38 the deployed kernel returns `standby (operator_standby)`. The other states that give the same picture are: an uncleared ended rehearsal (`private_rehearsal_ended`) and the ticker privacy flag (`ticker_privacy_mode`). `auto` gives `public_stage (nightly_live_window)`. | `scratchpad repro.py` against `ab97b31`'s kernel; now `test_the_deployed_standby_trap_and_the_fix` | PASS (reproduced) |
| F6 | The deployed console shows "ON AIR: stage camera and microphone (PUBLIC)" whenever the room camera is authorized, **including standby**. So the console could have claimed the stage was public while the wall sign was on air. | read `ConsoleApp.status_payload` at `ab97b31` | PASS (code) |
| F7 | Black Friday never retires in the deployed code. The theme defaults to `black_friday` and has no date window. | read `normalize_seasonal_theme` and its callers | PASS (code) |
| F8 | Bookings and performer consent cannot have blocked the start. The deployed stream does not read bookings, and the public stage at 9 PM rests on the owner's standing authorization (`nightly_live_stage`). | read `resolve_mode`, `current_decision` | PASS (code) |
| F9 | OBS is not part of BOX 2. The Jetson sends to Twitch with ffmpeg. | `grep` | PASS (code) |
| F10 | **Which** standby rule was in force on Dec 6, who or what set it, and when | needs `audit.jsonl`, `state.json`, `status.json` and the journal from the Jetson | **NOT RUN** (no device access; the owner runs section 6 step 1) |

**Most likely cause (not asserted).** A standby left in force before 9 PM made the deployed kernel keep
STANDBY, and the countdown then claimed SHOWTIME. It could have been set by:

- an owner command or console button;
- `finish`'s default;
- the end of a private rehearsal.

The capture names the exact rule and the event that set it. The alternatives are listed in F5.

**Why nothing said so.** The deployed code has no check that compares the requested mode with what is on
air, and no alert at a blocked start. The only on-screen word was the misleading SHOWTIME, and the console
could say PUBLIC (F6).

![deployed card vs fix](issue14-countdown-before-after.png)

*Left: the card the deployed code draws (rendered offline from `ab97b31`), matching the report. Middle and
right: the fix.*

## 3. The fix

The fix is one commit on top of `ab97b31`. It is carried on this branch and is also kept as a patch and
a bundle (section 5).

| Part | What it does | Where |
|---|---|---|
| Automated start | A standby written by any path now carries `view_until` = the next scheduled start. At that instant the schedule decides again. A standby without a readable end holds (fail closed). Private (SAFE HOLD), a running private rehearsal and the ticker privacy flag never end on it. A rehearsal that ends inside the window holds until tomorrow (never straight to public). | `box2_authority.standby_released`, `box2_control`, `box2_capture`, `box2_showstart.standby_bound` |
| Preflight | `box2-stream show status` (console **Show** card) reports READY / BLOCKED / DELAYED / LIVE / NOT VERIFIED, each blocker with its fix. It simulates what the services will do by the start. It is read-only and invents nothing: with no stream status it is never READY. | `box2_showstart.preflight` |
| Owner controls | `show arm` (clears only a leftover standby, or turns a stopped stream on in standby). `show start` (window only; refuses, changing nothing, during a private rehearsal, with the ticker privacy flag on, or with the nightly stage off). `show hold` (private house card, house audio). `show end` (standby until the next show). They work from the CLI and the console. On the branch they go through the shared gateway, venue only: the website, Twitch and agents are refused even with every grant. | `box2_control.show_*`, `box2_console`, `box2_gateway` (branch) |
| Verified output | `show start` waits up to 30 s (`show_start.deadline_s`) for **the stream's own report**: live, a public mode, the stage view, camera pictures, the stage preset confirmed by the camera, and frames advancing. The requested mode alone is never reported as on air. | `box2_control.verify_on_air`, `box2_showstart.verify_output` |
| Owner alert and evidence | For each scheduled start the stream writes one audit record, with timestamps and reason codes, and a log line: `show_start_blocked` (mode and reason), `show_start_verified` (latency) or `show_start_not_verified` (the problems, after the deadline). It only reports and never changes the mode. | `DirectorStream._watch_show_start` |
| Truthful screen | After the start, while the stage is not on air, the card says **SHOW DELAYED / PLEASE STAND BY** (never SHOWTIME). Before the start it says **SCHEDULED 9:00 PM ET**. Black Friday and Thanksgiving labels, the greeting and a hand-set badge retire outside their season. In standby the console says "The stage is NOT on air". | `box2_showstart.countdown_words`, `effective_seasonal_theme`, `box2_stream`, `box2_console` |
| Incident capture | `tools/m0/i14_incident_capture.py`: read-only, redacted. It gives the first failed transition, requested, permitted and on-air states, the deciding owner actions, the journal, the services, the clock and the deployed hashes. | `tools/m0` |

Not changed:

- the kernel's priority order;
- consent and private-rehearsal rules;
- presets 16, 17 and 18, the camera and NVR;
- `config.json`, the website, Twitch and bookings.

## 4. Tests (offline)

`tools/jetson/tests/test_i14_show_start.py` (29 tests) and `tools/m0/tests/test_i14_capture.py` (3) map to
the acceptance list in Issue #14:

| Acceptance item | Test | Disposition |
|---|---|---|
| scheduled start | `test_scheduled_start_is_ready_only_with_a_live_stream`, `test_the_deployed_standby_trap_and_the_fix` | PASS |
| owner start | `test_owner_start_from_the_incident_state_is_verified_on_this_device`, console and gateway tests | PASS |
| no consent / no permission | `test_start_refuses_without_permission_and_changes_nothing`, `test_a_refused_rehearsal_grant_never_opens_the_room`, `test_show_controls_are_venue_only` | PASS |
| private rehearsal conflict | `test_private_rehearsal_conflict`, `test_capture_expiry_writes_a_bounded_standby` | PASS |
| revocation mid-transition | `test_revocation_mid_transition_is_never_reported_live` | PASS |
| PTZ / audio / encoder failure | `test_component_failures_are_named`, `test_late_readiness_then_verified_and_camera_failure` | PASS. Room audio health is **not** checked: there is no signal for it. OBS: not used. |
| network outage | `test_duplicate_start_is_idempotent_and_retry_verifies_later` (stale status), `verify_output` "recovering" | PASS |
| restart around showtime | `test_restart_around_showtime_resolves_from_state_and_time_alone` | PASS |
| stale state | `test_stale_or_malformed_state_fails_closed` | PASS |
| duplicate start, retry | `test_duplicate_start_is_idempotent_and_retry_verifies_later` | PASS |
| late readiness | `test_late_readiness_then_verified_and_camera_failure` | PASS |
| midnight / DST / Tuesday / exceptions | `test_midnight_and_dst_bounds_are_real_instants`, `test_tuesday_style_schedules_and_exceptions_are_respected` | PASS |
| truthful words, seasonal retirement | `WordingTests` | PASS |
| runbook commands exist | `test_every_command_in_the_owner_runbook_exists` | PASS |
| capture is read-only and redacted | `test_i14_capture.py` (hashes and mtimes of every BOX 2 file unchanged; no bytecode; names, consent, contact and keys removed) | PASS |

Full suites are listed in section 7.

## 5. Deployment and rollback (owner approval required)

The steps are in `docs/runbooks/SHOW_START.md` §3:

1. capture first;
2. check out the exact commit from `docs/hotfix/issue14/issue14-hotfix.bundle`;
3. `owner_stage_and_collect.py` (drift, backup, staged dry runs);
4. `install_service.sh --restart` outside show hours;
5. verify.

Rollback is the printed `ROLLBACK.sh`. The old code reads the fix's standby as an ordinary standby that
holds (fail closed), so run `auto` before the next show after a rollback.

The fix does **not** need the Issue #11 work. Deploying this branch instead would also install all of Issue
#11, which is not wanted for the incident.

## 6. Physical verification (separate approval; not done)

`SHOW_START.md` §4 has these steps:

- **P1** scheduled start, watched on a phone off the venue network, plus `show_start_verified` in the audit;
- **P2** a standby left at 8:50;
- **P3** owner start;
- **P4** SAFE HOLD;
- **P5** the log review.

| Check | Disposition |
|---|---|
| Section 6 step 1: incident capture on the Jetson | NOT RUN (no device access) |
| Deployed revision equals `ab97b31` (drift compare) | NOT RUN |
| Install of the fix | BLOCKED (needs owner approval and a restart) |
| P1–P5 on the real broadcast | BLOCKED (needs owner approval) |

## 7. Commands run and results

| Check | Command | Result |
|---|---|---|
| Deployed suite + fix (`ab97b31` + hotfix `c74ccbb`) | `python3 tools/ci/run_tests.py` in a worktree of `c74ccbb` | PASS: ran=307 failures=0 errors=0 skipped=0. `GatewayShowTests` has nothing to check there (no gateway at `ab97b31`) and passes without assertions; it runs for real on the branch. |
| Branch suite + fix (`4d169a8` tree) | `python3 tools/ci/run_tests.py` | PASS: ran=703 failures=0 errors=0 skipped=0 |
| CI (ubuntu, Python 3.12, PHP 8.3, ffmpeg) on `4d169a8` | GitHub Actions run 47738676610 | PASS: ran=703 failures=0 errors=0 skipped=0 disallowed_skips=0 |
| Compile and shell syntax | `python3 -m compileall -q tools stage_director`, `bash -n` on every `*.sh` | PASS |
| Countdown card fits (1280x720 card 382x142) | offline render (image above) | PASS |
