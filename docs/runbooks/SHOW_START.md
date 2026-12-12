# Show start: pre-show checklist, recovery and the Issue #14 hotfix

This page is for the owner. It covers:

1. what to do before a show tonight, whether or not the fix is installed;
2. how to recover during a show;
3. how to install the fix and how to undo it;
4. how to prove a show start on the real broadcast.

Nothing on this page has been run on the Jetson. Every step that changes production needs your separate
approval. Run the evidence capture in section 3 **before** anything is restarted.

## 1. What went wrong on Dec 6 (what is known)

At 9:02 PM the broadcast still showed the wall-sign standby with "SHOWTIME / STAGE RETURNING SHORTLY".

- **Known, from the code that is deployed:** that card is drawn only while the stream is in its standby view.
  It used the same schedule as the mode decision, and that schedule shows the window was open. So the
  decision at 9:02 was **standby**, and a rule ranked above the schedule kept it there.
- **Known:** in the deployed code, every standby is permanent until someone runs `box2-stream auto`. That
  includes `standby`, `finish` (default "then standby"), `cancel`, `restore-standby`, the console's
  **Standby (wall sign)** and **End everything, standby** buttons, and the end of a private rehearsal. All
  of them silently switch off the nightly schedule. The countdown still said "SHOWTIME".
- **Not yet known:** which of these was in force on Dec 6. It could also have been the ticker privacy flag,
  or a refused or uncleared private rehearsal. Section 3 step 1 answers that from the Jetson's own audit log.

## 2. Before every show: the checklist (about 2 minutes)

Do this between 8:30 and 8:50 PM.

| # | With the fix installed | Without the fix (today's code) | Pass when |
|---|---|---|---|
| 1 | `box2-stream show status` | `box2-stream mode` | READY / the reason is `outside_nightly_window` |
| 2 | If not READY, follow the `fix:` line. Usually: `box2-stream show arm` | If the reason is `operator_standby` or `private_rehearsal_ended`: `box2-stream auto` | step 1 passes again |
| 3 | Director Console, **Show** card: "SHOW: READY" | console: mode reason `outside_nightly_window` | same |
| 4 | No private rehearsal runs past 9 PM: `box2-stream session` | same | none, or it ends before 9 |
| 5 | Phone **off the venue Wi-Fi**: twitch.tv/cantonrefinery shows the standby card | same | standby card, no stage picture |
| 6 | At 9:00–9:01, on the same phone: the stage picture | same | stage picture within about 30 s |
| 7 | If step 6 fails, go to section 2a at once | same | |

`box2-stream` is short for `python3 ~/box2-stream/box2_stream.py`.

### 2a. Recovery during a show (one command each)

| You want | Command (fix installed) | Console | Today's code |
|---|---|---|---|
| Start the show now | `box2-stream show start` | **START SHOW** (tick the box) | `box2-stream auto` (in the window) or `box2-stream stage` |
| A private rehearsal is still running | `box2-stream show start --end-rehearsal` | tick "End a running private rehearsal first" | `box2-stream finish --then auto` |
| A neutral card: no room camera or microphone, house music on | `box2-stream show hold` | **SAFE HOLD** | `box2-stream private` |
| End the show; standby until tomorrow's show | `box2-stream show end` | **END show** | `box2-stream standby`, then `auto` before the next show |
| Nothing is safe | `box2-stream off` | **Stream off** | same |

`show start` refuses, and changes nothing, in these cases:

- outside the show window (use `box2-stream stage` to open early);
- while a private rehearsal runs (unless you add `--end-rehearsal`);
- while the ticker privacy flag is on;
- while the nightly live stage is switched off in `config.json`.

It never invents consent, a session or a booking.

`show start` then waits up to 30 s. It reports **VERIFIED** only when the stream reports all of these:

- it is live;
- it is in a public mode, with the stage view;
- stage camera pictures are arriving;
- the camera confirmed the stage preset;
- frames are going out.

Otherwise it says **NOT VERIFIED** and gives the reason.

VERIFIED means this device is sending the stage. **Always confirm on Twitch from a phone that is not on the
venue network.**

## 3. Installing the fix (owner approval needed at steps 3 and 4)

> **Superseded on 2026-12-08, and again on 2026-12-12.** P1 (`5e74895`) failed CP7 on Dec 11 and was
> rolled back to `ab97b31`. The Issue #14 fix now has its own guarded install track:
> `docs/runbooks/SHOW_START_INSTALL.md` (`p1_install.py --target show-start`). That tool refuses unless
> production is `ab97b31`, so it never removes a P1 fix. The steps below are kept as the record of the
> original plan; do not use them.

The fix is one commit, "Issue #14 hotfix", on top of `ab97b31` (the revision believed to be deployed).
The branch `claude/practical-gates-mq8k03` carries it in two forms, under `docs/hotfix/issue14/`:

- `0001-issue-14-hotfix.patch` to read;
- `issue14-hotfix.bundle`, which holds the exact commit.

**1. Preserve the evidence first (read-only, any time, nothing restarts).** Do this before steps 3 and 4.

```bash
git clone https://github.com/JosephJMWalker-MBA/box2.git ~/box2-i14 && cd ~/box2-i14 && git checkout claude/practical-gates-mq8k03
```
```bash
python3 ~/box2-i14/tools/m0/i14_incident_capture.py
```

Read `summary.md` in the folder it names. It lists:

- the mode in force at 9:00 and since when;
- the owner command or service event that set it;
- whether any mode change happened after 9:00;
- what the deployed kernel decides with today's state.

Send the `.tar.gz` (it is redacted). It has no names, consent references, contacts, credentials or media.

**2. Check out the fix, confirm what is deployed, and stage it (no production change; outside 8:30 PM–2:30 AM).**

```bash
cd ~/box2-i14 && git fetch docs/hotfix/issue14/issue14-hotfix.bundle i14-hotfix-ab97b31 && git checkout --detach FETCH_HEAD && git log -2 --format='%H %s'
```

The second line printed must be `ab97b31...`, and the first line the hotfix commit named in the Issue #14
report. Then:

```bash
python3 ~/box2-i14/tools/deploy/owner_stage_and_collect.py
```

That command:

- compares production with the deployed revision (drift);
- backs up production;
- stages the fixed program in a separate folder;
- runs it read-only against your real settings.

**Stop if** the drift report shows that production is not `ab97b31` except for the files listed in
`DEPLOYMENT_M5.md`. The fix would then need to be rebased on what is really there.

**3. Install (production change: separate approval; outside 9 PM–2 AM; nobody on stage).**

```bash
cd ~/box2-i14 && ./tools/jetson/install_service.sh --restart
```

Write down the `ROLLBACK.sh` line it prints.

**4. Verify.** Do these the same evening:

- `box2-stream show status` says READY;
- `box2-stream show end`, then `box2-stream show status` still says READY: standby now ends at the show;
- run the checklist in section 2 at the next show.

The fix needs no new key in `config.json`. Optional: `"show_start": {"deadline_s": 30}`.

### Rollback

> **Do not use this line after the P1 install.** Roll back with
> `python3 ~/box2-p1/tools/deploy/p1_install.py rollback` (`P1_INSTALL_DAY.md`, section R). That command
> refuses between 8:20 PM and 2:30 AM, verifies its source first and restores `INSTALLED_FROM.txt`. The
> line below has no time guard and leaves `INSTALLED_FROM.txt` naming the removed version. It is kept as
> the record of the original plan.

```bash
bash ~/box2-stream/.backup/<UTC time>/ROLLBACK.sh && systemctl --user daemon-reload && systemctl --user restart box2-stream.service
```

The old code reads a standby written by the fix as an ordinary standby, which holds. So after a rollback,
run `box2-stream auto` before the next show.

## 4. Proving it on the real broadcast (separate approval; not done)

Issue #14 stays open until this is done. The tests only simulate the stream.

| Step | How | Evidence |
|---|---|---|
| P1 | Scheduled start: at 8:55 `show status` = READY; do nothing; watch at 9:00 | phone screen recording off the venue network, with the clock; `box2-stream audit 20` shows `show_start_verified` with its latency |
| P2 | Leftover standby: at 8:50 `box2-stream standby`, then `show status` | READY (standby ends at 9:00); the 9:00 start works as P1 |
| P3 | Owner start: at 9:05 `show end`, then `show start` | VERIFIED on the device, stage on the phone |
| P4 | SAFE HOLD: `show hold` during the window | phone: house card, no room picture or sound; `audit` shows `operator_private` |
| P5 | Not verified: unplug nothing. Read the log after P1–P4 for any `SHOW START NOT VERIFIED` | no unexplained entries |

Do not test camera, network or audio failures on the live rig without a separate plan. The tests cover them.

## 5. What the fix changes and what it does not

- **Changes:**
  - Standby (from the command, the console, `finish`, `cancel`, `restore-standby` or the end of a private
    rehearsal) now ends at the next scheduled start, and the show starts on its own.
  - A rehearsal that ends inside the window holds until tomorrow (never straight to the public stage).
  - Private (SAFE HOLD), a running private rehearsal and the ticker privacy flag still never end on a timer.
- **New:**
  - `box2-stream show status|arm|start|hold|end` and the console **Show** card;
  - the stream writes `show_start_blocked`, `show_start_verified` (with latency) or
    `show_start_not_verified` (with the reasons) to the audit log for every scheduled start.
- **Truthful screen:**
  - after the start, the countdown card says **SHOW DELAYED / PLEASE STAND BY**, never "SHOWTIME";
  - before the start it says **SCHEDULED 9:00 PM ET**;
  - Black Friday and Thanksgiving labels retire outside their season;
  - in standby, the console says the stage is not on air.
- **Not changed:**
  - the privacy kernel's order;
  - consent and private-rehearsal rules;
  - presets 16, 17 and 18, the camera and NVR settings, `config.json`;
  - the website, Twitch and the booking system.
  - The stream does not check bookings. The public stage at 9 PM rests on your standing authorization, as
    before.
- **Not covered:** room-audio health is not part of "verified". OBS is not used by BOX 2 (the Jetson sends to
  Twitch with ffmpeg).
