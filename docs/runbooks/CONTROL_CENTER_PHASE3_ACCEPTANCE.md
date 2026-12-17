# Control Center Phase III: install and acceptance on the Jetson (owner-run)

**Scope.** Only the Control Center (`claude/studio-phase3`, at `f03c706` or later) is installed. The broadcast stays
`c74ccbb`: it is not restarted, reconfigured or reinstalled.

**Not part of this:**

* R1 or R2 into production, P1R, physical lights or alarms, Twitch chat, and network or firewall permissions;
* any mode command (`auto`, `standby`, `private`, `show …`) and the Maintenance page's **Begin**.

The last point keeps tonight's automatic show start free of operator commands.

**Time.** Finish every step before 8:00 PM New York, and never run any of it between 8:30 PM and 2:30 AM.
CP1 must run **before 9 PM**, because production trims the caption log to its last 24 hours while captions are
written (see CP1).

**Recording results.** In the table at the end, record what you **observed on the Jetson**. Keep it separate from the
offline evidence, which is already in `docs/design/CONTROL_CENTER.md` and §8–§12 of `CONTROL_CENTER.md`. A check you
didn't do is NOT RUN.

## CP0: the broadcast before (read-only)

```bash
{ TZ=America/New_York date '+time %F %T %Z'; echo "clock synced: $(timedatectl show -p NTPSynchronized --value)"; systemctl --user show box2-stream.service -p ActiveState -p SubState -p MainPID -p NRestarts -p ActiveEnterTimestamp | sed 's/^/stream /'; echo "installed: $(head -1 ~/box2-stream/INSTALLED_FROM.txt)"; (cd ~/box2-stream && sha256sum -c --quiet ~/box2-p1/docs/hotfix/issue14/expected-after-c74ccbb.sha256 && echo "c74ccbb files: ALL OK" || echo "c74ccbb files: MISMATCH (stop)"); box2-stream show status; echo "cc checkout: $(git -C ~/box2-programming-src rev-parse --abbrev-ref HEAD) $(git -C ~/box2-programming-src rev-parse --short HEAD)"; systemctl --user show box2-control-center.service -p ActiveState -p MainPID | sed 's/^/cc /'; } 2>&1 | tee ~/cc-phase3-before.txt
```

**PASS:**

* `clock synced: yes`;
* `stream ActiveState=active` and `SubState=running`;
* `installed:` names `c74ccbb`;
* `c74ccbb files: ALL OK`;
* `SHOW: READY` (or `NO SHOW SCHEDULED` if your `config.json` leaves Tuesday out).

Stop on any MISMATCH or BLOCKER.

## CP1: preserve the Dec 13 evidence (read-only; before 9 PM)

Production's caption log keeps only the last 24 hours. It is trimmed on about one caption write in 64, and captions
are written only while the stage is captioned. So whatever survives of Dec 13 may already be gone after Monday's
show, and will be gone early in tonight's. This copies what is left, without decoding any recording:

```bash
nice -n 19 ionice -c3 python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py --date 2026-12-13 --from 20:30 --to 02:30 --set-start 21:00 --no-analyse-media --copy-media --copy-private
```

It writes `~/box2-p1-evidence-<UTC>/`:

* **`shareable/`:** journal, audit, caption *timing* (no words), set timings and settings. It is also packed as
  `.tar.gz`.
* **`private/`:** mode 700, never packed. It holds the caption lines and any saved clips or session media from that
  night.

**PASS:** the command ends without an error, and `summary.md` reports the window. Read the caption count with
`grep -h "Caption lines in the window" ~/box2-p1-evidence-*/shareable/summary.md` (in `facts.json` it is
`caption_lines_in_window`). Zero means the captions were already trimmed, which is a finding, not a failure.

**Off the Jetson, today:**

* **Twitch:** in the Creator Dashboard, make a **Highlight** of the Dec 13 set from the past broadcast. Highlights
  don't expire; past broadcasts do. Also download the past broadcast and keep it private.
* **NVR footage:** export the same minutes in the Reolink app, on the venue network.

## CP2: switch the checkout and install the Control Center service

The service runs straight from the checkout, so run the three commands one right after the other. Only the
Control Center restarts; reload any open Control Center page afterwards.

```bash
git -C ~/box2-programming-src remote set-branches --add origin claude/studio-phase3 && git -C ~/box2-programming-src fetch origin && git -C ~/box2-programming-src checkout claude/studio-phase3 && git -C ~/box2-programming-src pull --ff-only
```

```bash
cd ~/box2-programming-src && python3 -m tools.control_center service-install
```

```bash
cd ~/box2-programming-src && python3 -m tools.control_center doctor
```

**PASS:** `git -C ~/box2-programming-src rev-parse --short HEAD` is `f03c706` or later, and every `doctor` line is
PASS.

## CP3: the broadcast after (read-only)

Run CP0's command again, writing `~/cc-phase3-after.txt`:

```bash
{ TZ=America/New_York date '+time %F %T %Z'; echo "clock synced: $(timedatectl show -p NTPSynchronized --value)"; systemctl --user show box2-stream.service -p ActiveState -p SubState -p MainPID -p NRestarts -p ActiveEnterTimestamp | sed 's/^/stream /'; echo "installed: $(head -1 ~/box2-stream/INSTALLED_FROM.txt)"; (cd ~/box2-stream && sha256sum -c --quiet ~/box2-p1/docs/hotfix/issue14/expected-after-c74ccbb.sha256 && echo "c74ccbb files: ALL OK" || echo "c74ccbb files: MISMATCH (stop)"); box2-stream show status; echo "cc checkout: $(git -C ~/box2-programming-src rev-parse --abbrev-ref HEAD) $(git -C ~/box2-programming-src rev-parse --short HEAD)"; systemctl --user show box2-control-center.service -p ActiveState -p MainPID | sed 's/^/cc /'; } 2>&1 | tee ~/cc-phase3-after.txt
```

Then compare what must not change. The show window and verdict are left out because they change with the date
and the time of day:

```bash
diff <(grep -E '^(stream |installed|c74ccbb files)' ~/cc-phase3-before.txt) <(grep -E '^(stream |installed|c74ccbb files)' ~/cc-phase3-after.txt) && echo "BROADCAST UNCHANGED"
```

**PASS:** `BROADCAST UNCHANGED`, which means the same process, the same restart count, the same start time and
the same files. Separately, `SHOW: READY`, or `SHOW: LIVE` during a show.

If CP3 runs later than the same afternoon, a difference may come from something else (for example the
watchdog). Then check when the process started: `systemctl --user show box2-stream.service -p
ActiveEnterTimestamp` against the Control Center install time. Send both files before drawing a conclusion.

## CP4: acceptance in the office browser (observed)

Don't press any control that changes the broadcast. That includes mode buttons, quick controls, **Apply to the broadcast ticker**, Maintenance **Begin** and **Return**, and Audience participation.

| # | Check | How | PASS when |
|---|---|---|---|
| U1 | Sign-in and navigation | Open the Control Center from the office, at desktop width and on a phone | Every menu item opens; nothing is cut off at phone width |
| U2 | Live status | Overview banner against `box2-stream mode` | Same mode, in words |
| U3 | Feature states | **What's connected** | Every part says Live, Saved, Awaiting integration, Read only or Not available, with a reason |
| P1 | Broadcast preview | Overview → Broadcast preview, beside Twitch on a phone off the venue network | Same picture, about 15–30 s behind; the age shown matches |
| P2 | Preview clip | "Play the last finished 15 seconds" | Plays with sound |
| P3 | Preview cost | The history starts with Phase III (a sample every 10 s). After CP2, keep the Overview closed for 10 minutes, then open it for 10 minutes; then **Venue → Performance**, last hour: CPU, temperature and frame rate for each half | No visible rise in CPU, and the frame rate unchanged (write down the numbers). This frame rate is what the encoder sends; it can't show render throughput (P1) |
| P4 | Stale ring | — | NOT RUN (it would need the broadcast stopped) |
| W1 | Draft | Programming → Production workspace → new draft "Acceptance test" | Saved, listed |
| W2 | Reported story | Add one with a real source link, date and your name as verifier | Saved; satire, if any, labelled |
| W3 | Media | Upload one small picture you own, with rights confirmed | Accepted; a file without rights is refused |
| W4 | Break | Add a fictional-commercial break after a segment | Labelled as a break |
| W5 | Rehearse | Rehearse one item | A still of the panel appears; the draft on disk is unchanged |
| W6 | Template | Save as template | Structure and timing only; no media or stories |
| W7 | Picture This | Open a Picture This segment | Count and positions only; no preview or rehearsal |
| R1 | Material review | After the show → Material review | Lists the exports in `~/box2-programming/exports/`, or says there are none (the program ledger isn't connected to the broadcast yet, so "none" is expected) |
| D1 | Diagnostic report | Venue → Performance → Download the diagnostic report; open the zip | No password, key, address, caption, recording or media; this Jetson's name replaced |
| D2 | Doctor | CP2's `doctor` | All PASS |
| C1 | Requested vs confirmed | — | NOT RUN today (it needs a broadcast change; keeps tonight's start free of commands) |

When you're done, run CP3 again. Before 8:30 PM, **close the Overview tab** (the preview runs only while it's
visible) until P3 has numbers from a show night too.

## Rollback (only the Control Center)

```bash
git -C ~/box2-programming-src checkout claude/platform-phase1 && git -C ~/box2-programming-src pull --ff-only
```

```bash
cd ~/box2-programming-src && python3 -m tools.control_center service-install
```

Phase III only adds new files under `~/box2-programming/`, and the earlier version ignores them.

## Results

Observed by the owner on the Jetson and pasted into the session. CP3 ran about 29 hours after CP2, not the same
afternoon; the broadcast's process id and start time are the same, so it didn't restart at any point in between.

| Check | Observed on the Jetson | Result |
|---|---|---|
| CP0 baseline | Tue Dec 15, 3:14 PM: clock synced; broadcast active and running, 0 restarts, running since Sun Dec 13 11:44 AM (the show-start install); installed from `c74ccbb`; files ALL OK; `SHOW: READY`. The Control Center wasn't running as a service | PASS |
| CP1 Dec 13 capture (caption entries found) | Tue Dec 15, 3:15 PM: `~/box2-p1-evidence-20261215T201518Z/` and its `.tar.gz` written; 361 caption lines in the window, 5,681 words (text only in `private/`). Nothing trimmed: the first caption (Dec 13, 9:17:40 PM) starts with the first set, and the last ends at 1:35:28 AM in the last set | PASS (complete) |
| CP2 install, doctor | Checkout `claude/studio-phase3` at `1fea955` (`8a36c0f` after it changes only this runbook); service installed, enabled and active since Tue Dec 15 3:20:42 PM. `doctor` on Wed Dec 16, 8:32 PM: all 8 lines PASS | PASS |
| CP3 broadcast unchanged | Wed Dec 16, 8:32 PM: `BROADCAST UNCHANGED` (same process, 0 restarts, same start time, `c74ccbb`, files ALL OK); `SHOW: READY`. Automatic starts verified at 9:00 PM on Dec 13, 14 and 15 (latency 0.0 s); Dec 15 was the first show after the install. The Control Center has 0 restarts since its install | PASS |
| U1–U3 | | |
| P1–P3 | | |
| W1–W7 | | |
| R1 | | |
| D1–D2 | | |
| C1, P4 | — | NOT RUN |
