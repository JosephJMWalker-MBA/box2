# Deploying M1 + M2 to the Jetson (awaiting owner authorization)

> **M5 update (2026-12-05):** M1, M2 and M5 now go to production together. Follow
> `DEPLOYMENT_M5.md`: one command (`tools/deploy/owner_stage_and_collect.py`) replaces stages 0 and 1
> below. Stages 3–6 here still apply, with the M5 additions listed there.

**Status: not authorized and not run.** This runbook describes the steps once the owner authorizes a
production deployment. Nothing in it has been run on the Jetson. No development agent is needed: the
owner runs each step at the Jetson (keyboard or SSH).

- **What changes:** the program files in `~/box2-stream/`, the new `~/box2-stream/stage_director/`
  package, and the systemd user unit. `config.json`, `state.json`, `ticker.json`, `jokes.json`,
  recordings and the SSD ring are not touched.
- **When:** outside 9 PM–2 AM, with nobody on stage. The broadcast stops only while the service restarts
  (stage 3). That duration has not been measured on the Jetson.
- **Steps 0–1 change nothing in production.** Step 3 is the production change and needs the owner's
  explicit authorization (step 2).

`~/box2-stream/box2_stream.py` is written `box2-stream` below.

---

## 0. Before anything (no production change)

1. **Back up and capture evidence:** `docs/runbooks/M0_EVIDENCE_CAPTURE.md` §1 and §2. Keep the backup
   private: it contains `config.json`.
2. **Write down the current state:**
   ```bash
   python3 ~/box2-stream/box2_stream.py status
   ```
   ```bash
   cat ~/box2-stream/state.json
   ```
3. **Check the stream mode** in the M0 file `config_shape.json`. `stream_mode` must be absent or
   `"director"`.
   - **Stop if it is `"passthrough"`.** M2 refuses the raw passthrough stream outside the live stage,
     because it bypasses every privacy control. Standby would go off air.
4. **Check the systemd unit** in the M0 file `services.txt` (`systemctl --user cat` output). Compare it
   with `tools/jetson/box2-stream.service`.
   - The installer replaces the unit, backs it up and restores it on rollback.
   - **Stop and record any production-only line** (for example `Environment=` or a different
     `ExecStart`) before going on.

## 1. Stage the new version beside production (no production change)

Get the reviewed commit into a **new** folder. An existing checkout is not touched.

```bash
git clone https://github.com/JosephJMWalker-MBA/box2.git ~/box2-deploy
```
```bash
cd ~/box2-deploy && git checkout <reviewed commit> && git log -1 --format='%H %s'
```

Write the commit hash down. Then install into a separate staging folder:

```bash
./tools/jetson/install_service.sh --prefix ~/box2-staging --no-systemd
```

This writes only `~/box2-staging/box2-stream/`. Its own preflight reports `FAIL config-keys`, because
the staging folder has template placeholders. That is expected.

**Preflight the new code against the production folder.** This is read-only: it writes no file there and
never prints a password, key or address.

```bash
BOX2_HOME=~/box2-stream python3 ~/box2-staging/box2-stream/box2_stream.py preflight
```

| Line | Expected |
|---|---|
| `stage_director` | `PASS package at …/box2-staging/box2-stream` |
| `config-keys`, `config.json-permissions` | `PASS` (`600`) |
| `ffmpeg-features` | `PASS tee, flv, segment, libx264, aac` |
| `show-schedule` | `PASS 21:00-02:00 America/New_York, every night` (also when `config.json` still uses the old `show_start_hour`/`show_end_hour` keys) |
| `operating-mode` | `INFO standby …` outside the window, `public_stage …` inside |
| `ticker-privacy-keys` | `WARN` if `ticker.json` still has microphone privacy keys under `audio_mixer`. M2 ignores them. Each one would weaken privacy, so move one into `config.json` only on purpose (`docs/runbooks/OPERATING_MODES.md`). |
| `privacy-setting` | one `WARN` per privacy-weakening setting in `config.json` |
| last line | `preflight: PASS` |

The sandbox run of this step against a production-style folder with the old hour keys showed: every
line above as expected, production files unchanged (hash comparison), no credential in the output.

**Dry run** (synthetic picture; no camera, microphone, NVR, Twitch, Spotify or network). It uses about one
CPU core while it runs. Run it outside show hours and watch the live stream on a phone meanwhile.

```bash
BOX2_HOME=~/box2-stream python3 ~/box2-staging/box2-stream/box2_stream.py dry-run --seconds 20 --view private
```
```bash
BOX2_HOME=~/box2-stream python3 ~/box2-staging/box2-stream/box2_stream.py dry-run --seconds 20 --view privacy
```
```bash
BOX2_HOME=~/box2-stream python3 ~/box2-staging/box2-stream/box2_stream.py dry-run --seconds 20 --view stage
```

Each run must report `"result": "PASS"`. The private run must report `"room_camera_opens": 0` and
`"room_microphone_opens": 0`. If the live stream stutters during a dry run, note it: dry-run CPU next to
the live stream is still unmeasured on the Jetson (M1 evidence row 16).

## 2. Authorization checkpoint

Stop here unless the owner authorizes the production change. Record:

- the commit hash;
- the date and time;
- who authorized it;
- the preflight and dry-run results.

## 3. Cut over (production change, only with authorization)

First put the service on a setting both versions understand:

```bash
python3 ~/box2-stream/box2_stream.py auto
```

Then install and restart **in one command**. Installing without restarting would leave the old service
running while the new commands (`private`, `select`, …) write settings it does not know.

```bash
cd ~/box2-deploy && ./tools/jetson/install_service.sh --restart
```

The installer prints its backup folder and the line
`Roll back the program files with: bash ~/box2-stream/.backup/<UTC time>/ROLLBACK.sh`.
**Write that line down.**

## 4. Verify (first 5 minutes, then at 9 PM and 2 AM)

1. Service running, no restart loop:
   ```bash
   systemctl --user status box2-stream.service --no-pager
   ```
   `active (running)`. Run it again after a minute: the main PID is unchanged.
2. Mode and permissions:
   ```bash
   box2-stream mode
   ```
   Outside 9 PM–2 AM: `standby`, room video yes, room audio no, parking lot yes, next window tonight 21:00.
3. Start-up audit:
   ```bash
   box2-stream audit 5
   ```
   A `service_start` entry with the mode, permissions, schedule and any privacy-weakening settings.
4. Stream state:
   ```bash
   box2-stream status
   ```
   `live`.
5. From a phone **off** the venue Wi-Fi, Twitch `cantonrefinery`:
   - live, with the wall sign;
   - music audible;
   - parking-lot inset, ticker and countdown present.
6. Logs:
   ```bash
   journalctl --user -u box2-stream.service --since "-10 min" --no-pager | grep -E "Traceback|problem:|Bad file descriptor|blocked"
   ```
   No new lines.
7. Optional private drill:
   1. Run `box2-stream private`.
   2. On the phone, within about a second, the picture is the BOX 2 card, with the parking-lot inset and
      music still on.
   3. `box2-stream mode` shows room video and room audio off.
   4. Check the NVR, camera SD card and any cloud plan in the Reolink app, then run `box2-stream nvr-ack`.
   5. Return with `box2-stream auto`.
8. At 9 PM:
   - `box2-stream mode` shows `public_stage`;
   - `box2-stream audit 5` shows `director_armed` with `owner_standing_authorization`;
   - the phone shows the stage.

   At 2 AM: `standby` and `director_disarmed`.

### Behaviour that changes with this deployment

Full list: `docs/runbooks/OPERATING_MODES.md`, "What changed". The ones the owner will notice:

- **Standby no longer opens the room microphone.** Music in standby is no longer ducked by room speech.
- **Two people framed:** the camera holds a wide shot until `box2-stream select left|right|center|largest`.
- **`ticker.json` no longer changes microphone privacy.**
- **New commands:** `private`, `nvr-ack`, `select`, `mode`, `audit`.
- **`rehearse` needs `--public` (on air) or `--private` (M5: recorded on this device, never broadcast).**
  A bare `rehearse` is refused.
- **Starting in PRIVATE:** if the service starts in PRIVATE, the stage uses the sub stream until the next
  restart outside PRIVATE.

## 5. Roll back

**Roll back if:**

- the stream is not live within 2 minutes;
- the service restarts in a loop;
- the standby picture or music is missing;
- any room picture or sound appears in PRIVATE;
- the owner wants the previous behaviour.

```bash
python3 ~/box2-stream/box2_stream.py standby
```
```bash
bash ~/box2-stream/.backup/<UTC time>/ROLLBACK.sh
```
```bash
systemctl --user daemon-reload
```
```bash
systemctl --user restart box2-stream.service
```

- `ROLLBACK.sh` restores the replaced program files and the systemd unit, and removes the files this
  install added (`box2_authority.py`, the new `stage_director` folder). The previous version then uses
  `~/stage-director` again, as before.
- `daemon-reload` makes systemd read the restored unit.

**Settings after a rollback:**

- The previous version reads `private` as its own standby. M2 stores `private` as
  `{"view": "privacy", "private": true}` precisely so that a rollback can never turn private into the
  live stage (test `RollbackCompatibilityTests`).
- The previous version has no mode without the room camera. If no room picture may be acquired, use
  `python3 ~/box2-stream/box2_stream.py off`, which stops the stream.
- `audit.jsonl` and the new keys in `state.json` (`private`, `subject_select`, `nvr_ack_epoch`) stay. The
  previous version does not read them.

Then repeat checks 1, 4 and 5 of stage 4.

## 6. Record

Keep a short record with the backup archive:

- the commit;
- the time of the cutover;
- the `ROLLBACK.sh` path;
- each check in stage 4 as PASS or FAIL;
- anything unexpected.

The audit log has every mode change and command from the cutover on.

## Not covered by this runbook

- The restart's broadcast gap and the dry run's CPU load on the Jetson are unmeasured.
- The NVR, camera SD cards and cloud plans record independently of this service. The service cannot
  stop them (`nvr-ack` records the owner's check).
- Merging the branch, and any change to DNS, the website, Twitch settings or the cameras, are separate
  decisions.
