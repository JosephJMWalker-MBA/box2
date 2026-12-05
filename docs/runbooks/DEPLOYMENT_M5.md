# Deploying M1, M2 and M5 to the Jetson (awaiting owner authorization)

**Status: not authorized and not run.** Nothing in this runbook has been run on the Jetson. You need no
development agent for it: you run each step at the Jetson, by keyboard or SSH.

Production still runs the version from before M1. M1 (reproducible install), M2 (operating modes and
permissions) and M5 (private rehearsal, sessions, transcripts, the Director Console) therefore go to
production together, in one cutover.

This runbook replaces stages 0 and 1 of `DEPLOYMENT_M1_M2.md` with one command, and adds the M5 checks
to the cutover. Stages 3 to 6 there still apply, extended below.

The four parts, in order:

- **Part A** collects evidence and stages the new version. It changes nothing in production, and you can
  run it whenever you choose (outside show hours).
- **Part B** is the review of that evidence.
- **Part C** is the production change. It needs your separate, explicit authorization **after** the review.
- **Part D** is the verification after the change.

---

## Part A. Collect the evidence and stage the new version (no production change)

**When:** outside show hours. The command refuses to run from 20:30 to 02:30 New York time.

**Takes:** about 5 minutes. During the dry runs it uses about one CPU core.

**1. Get the reviewed commit into a new folder.** An existing checkout is not touched.

```bash
git clone https://github.com/JosephJMWalker-MBA/box2.git ~/box2-deploy
```
```bash
cd ~/box2-deploy && git checkout <reviewed commit> && git log -1 --format='%H %s'
```

If the Jetson cannot reach GitHub, clone on the Mac and copy the folder with
`scp -r box2 jetson:~/box2-deploy`.

**2. Run the one command:**

```bash
python3 ~/box2-deploy/tools/deploy/owner_stage_and_collect.py
```

Add `--asr` to also check that the speech model loads from disk. That takes up to a minute of CPU more.

The command runs these steps in order and prints each step's result as it goes:

| Step | What it does | What it writes |
|---|---|---|
| 1 guards | refuses as root, during show hours, or if a folder would overlap production | nothing |
| 2 snapshot | SHA-256 of every file in `~/box2-stream` and `~/stage-director`, the unit file, and `systemctl --user show box2-stream.service` | nothing |
| 3 backup | `.tar.gz` of `~/box2-stream`, `~/stage-director`, the unit and the go-librespot settings. Recordings and media are excluded and left in place. | `~/box2-stage-evidence-<UTC>/private/` (mode 700; the archive is mode 600) |
| 4 m0 | the M0 read-only evidence capture (`docs/runbooks/M0_EVIDENCE_CAPTURE.md`) | inside the evidence folder |
| 5 stage | `install_service.sh --prefix ~/box2-staging-<UTC> --no-systemd` | `~/box2-staging-<UTC>/box2-stream/` only |
| 6 preflight | the **new** code checks the **production** settings (read-only) | nothing in production |
| 7 mode | the mode the new code would run in now | nothing |
| 8 dry-run | views `private`, `private-rehearsal`, `privacy` and `stage`, on a synthetic picture | a temporary folder, deleted |
| 9 selftest | the session recorder on a synthetic camera | a temporary folder, deleted |
| 10 unchanged | the SHA-256 snapshot again; the service's process, restart count and start time | nothing |
| 11 leak-scan | searches every shareable file for every credential value in `config.json` | `~/box2-stage-evidence-<UTC>.tar.gz` (mode 600) |

**What the command never does:**

- It never starts, stops, restarts, enables or reloads a service. An allow-list refuses any command
  other than `systemctl --user show`.
- It never writes in `~/box2-stream` or `~/stage-director`.
- It never contacts the NVR, the cameras or Twitch.
- It never reads, moves or deletes recordings.

Test `tools/deploy/tests/test_owner_stage_and_collect.py` runs it against a fake Jetson home. It checks
that every protected file is byte-for-byte unchanged, and that `systemctl` was only asked to show state.

**3. Read the result.** The last lines name three things:

- the **results** table, `…/shareable/results.md`;
- the **shareable** archive. It is redacted, but skim it before sharing;
- the **private** backup. Copy it to a private disk; it contains `config.json`.

| Row | Expected | If not |
|---|---|---|
| guards | `PASS` | The message says what to change. Nothing was written. |
| snapshot | `PASS`, service `active/running` | If the service is not running, stop here: production has a problem of its own. |
| backup | `PASS`, a few MB | `FAIL`: free disk space, or run with `--skip-backup` if you already have a current backup. |
| m0-evidence | `PASS` | `FAIL`: the error is in the row. The other steps still ran. |
| stage | `PASS` | `FAIL`: `shareable/install.txt` says why, usually a missing Python module. Steps 6–9 are then `BLOCKED`. |
| preflight | `PASS`; read every `WARN` | `FAIL config-keys`/`config.json-permissions`: fix `config.json` first. Each `privacy-setting` WARN is a setting that weakens privacy. Keep it only on purpose. |
| mode | `standby` outside the nightly window | Anything else outside 21:00–02:00: stop and review `mode.json`. |
| dry-run private / private-rehearsal | `PASS`, room camera opens `0`, microphone opens `0`; the private rehearsal reports a finished session | Any room opening is a privacy failure. **Do not deploy.** |
| dry-run privacy / stage | `PASS` | `FAIL`: `shareable/dry-run-<view>.json`. |
| capture-selftest | `PASS` | `FAIL`: `shareable/capture-selftest.txt` |
| production unchanged | `PASS identical` | `FAIL`: the row lists the files. This command never writes there, so check whether someone edited them while it ran. |
| service untouched | `PASS` | `FAIL`: the service restarted by itself during the run. Read the M0 journal excerpt. |
| leak-scan | `PASS` | `FAIL`: no archive was made. **Do not share** the folder; report the file names. |

## Part B. Review (no production change)

The reviewer, or you, checks the following in the shareable archive.

1. **Every row** is `PASS`, or explained.
2. **The stream mode.** In `m0-evidence.tar.gz` → `config_shape.json`, `stream_mode` must be absent or
   `"director"`. With `"passthrough"`, M2 takes standby off the air (see `DEPLOYMENT_M1_M2.md`, stage 0).
3. **The unit.** `m0 services.txt` → `systemctl --user cat` must match `tools/jetson/box2-stream.service`.
   Write down any production-only line.
4. **Load.** The dry-run rows show the load average before and after. A large rise means the dry run
   competed with the live stream.
5. **Sessions storage.** Preflight row `session-storage` must show at least 4 GB free on `/mnt/ssd`.
6. **The speech model.** Preflight row `session-asr`, `found` or `NOT found`:
   - Without the model, sessions are still recorded, and transcripts read `unavailable` until it is
     installed.
   - Installing it needs a download. That is a separate, small decision; see Part D, step 11.

Then record the authorization: the commit, the date and time, who authorized it, and the SHA-256 of the
evidence archive.

```bash
sha256sum ~/box2-stage-evidence-*.tar.gz
```

## Part C. Cut over (production change, only with separate authorization)

**When:** outside 9 PM–2 AM, with nobody on stage. The broadcast stops while the service restarts.
That gap has not been measured on the Jetson.

1. Put the service on a setting both versions understand:

   ```bash
   python3 ~/box2-stream/box2_stream.py auto
   ```

2. Install and restart **in one command**:

   ```bash
   cd ~/box2-deploy && ./tools/jetson/install_service.sh --restart
   ```

   **Write down** the `Roll back the program files with: bash ~/box2-stream/.backup/<UTC time>/ROLLBACK.sh`
   line.

This installs the new program files: the M2 and M5 modules, `stage_director/`, `console/` and
`box2-console.service`. The installer copies `box2-console.service` into `~/box2-stream/` only; it does not
enable it.

The installer does not touch:

- `config.json`, `state.json`, `ticker.json` and `jokes.json`;
- the recordings, and the SSD ring.

M5 needs no new key in `config.json`. Its defaults are listed in `OWNER_COMMANDS.md` §14.

## Part D. Verify

First do checks 1–8 of `DEPLOYMENT_M1_M2.md`, stage 4: the service is running, the mode, the start-up
audit, the stream status, the phone off the venue Wi-Fi, the logs, the private drill and the 9 PM / 2 AM
transitions. Then the M5 checks below. The command reference is `OWNER_COMMANDS.md`.

9. **Preflight on the live installation.** `session-storage` must be `PASS`.

   ```bash
   python3 ~/box2-stream/box2_stream.py preflight
   ```

10. **Private rehearsal drill** (3 minutes, outside show hours):
    1. Run `box2-stream rehearse --private 3 --title "drill"`.
    2. On the phone, off the venue Wi-Fi, within about a second:
       - Twitch shows the **BOX 2 card** with music;
       - there is **no room picture or sound**.
    3. Within about 15 seconds, `box2-stream session` shows `RECORDING`.
    4. Say a test sentence on stage.
    5. After a minute, run `box2-stream finish`.
       - Standby (the wall sign) returns on the phone.
       - The command prints the minutes recorded.
    6. Run `box2-stream sessions show last`. It shows at least one segment, and no `capture_gap`.
    7. Run `box2-stream transcript last`. It shows the sentence, or `unavailable` if the model is missing.
    8. Run `box2-stream export last --no-media`, then `box2-stream verify-export <the printed folder>`.
       It prints `OK`.
    9. Run `box2-stream save last --title "drill"`, then
       `box2-stream acceptance-report --out ~/m5-acceptance.md`. Rows A1–A7 should read `PASS`. A4 reads
       `NOT RUN` until the speech model is installed (step 11). The file holds no titles or transcript
       text; attach it to the acceptance record.
    10. Run `box2-stream sessions delete <ID> --confirm <ID>` if you do not want to keep the drill. Do
        this only after the report.

    **Stop and roll back** if any room picture or sound reaches Twitch during step 2.

11. **Speech model** (only if preflight says `NOT found`, and only with your OK, because it downloads
    about 150 MB). Do it once, outside show hours:

    ```bash
    python3 -c "from faster_whisper import WhisperModel; WhisperModel('base.en', device='cpu', compute_type='int8', download_root='/mnt/ssd/models/box2-asr')"
    ```

    Then transcribe the drill with `box2-stream transcribe last`. The service never downloads by itself
    (`sessions.asr_allow_download` is `false`).

12. **Director Console** (optional):
    1. Run `box2-stream console-password`.
    2. Run `box2-stream console`.
    3. On a laptop, run `ssh -L 8765:127.0.0.1:8765 jetson` and open `http://localhost:8765/`.
    4. Sign in. The page shows the mode, the session and the archive.

    Reaching it from a phone is in `OWNER_COMMANDS.md` §10.

## Roll back

Roll back on any of these:

- any condition in `DEPLOYMENT_M1_M2.md` stage 5;
- any room picture or sound on air during a private rehearsal;
- if the owner wants the previous version.

1. End any session, so that no recording is left half-finished:

   ```bash
   python3 ~/box2-stream/box2_stream.py restore-standby
   ```

2. Restore the program files:

   ```bash
   bash ~/box2-stream/.backup/<UTC time>/ROLLBACK.sh
   ```

3. Make systemd read the restored unit:

   ```bash
   systemctl --user daemon-reload
   ```

4. Restart the service:

   ```bash
   systemctl --user restart box2-stream.service
   ```

**What a rollback does:**

- **It restores** every replaced program file and the unit.
- **It removes** every file this install added: the M2/M5 modules, `stage_director/` and the console
  files.
- **The sessions stay:** `/mnt/ssd/box2-sessions` is kept. The previous version does not read it. A later
  re-install finds every session again.
- **Saved settings stay safe.** A private rehearsal is saved as `"view": "privacy"` and `"private": true`.
  The previous version reads that as its standby, never as the stage (test `RollbackCompatibilityTests`).
  After step 1 no rehearsal is active anyway.

## Record

Keep these with the private backup:

- the commit;
- the evidence archive and its SHA-256;
- who authorized the cutover, and when;
- the `ROLLBACK.sh` path;
- each Part D check as `PASS` or `FAIL`;
- anything unexpected.

## Not covered (needs the Jetson, the NVR or a person)

- The restart's broadcast gap. The CPU cost of a private rehearsal recording and its transcription next to
  the live encoder. Transcription speed with `base.en` on the Jetson CPU.
- The NVR stream as the session source: its audio channel, its interruptions, and a second NVR login while
  the broadcast holds one.
- Reaching the console from a phone on the venue network.
- The NVR, camera SD cards and cloud plans record independently of this service. Check them yourself,
  then run `box2-stream nvr-ack`.
