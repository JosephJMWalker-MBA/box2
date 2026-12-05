# BOX 2 Disaster Recovery & Rebuild Runbook

This runbook rebuilds the BOX 2 Stage Director broadcast system on a new or freshly wiped
NVIDIA Jetson Orin Nano. On the **production** Jetson, installing or restarting is a deployment and
needs the owner's separate authorization (see `docs/runbooks/M0_EVIDENCE_CAPTURE.md` first).

---

## 1. GitHub repository and branch

- **Repository**: [`https://github.com/JosephJMWalker-MBA/box2`](https://github.com/JosephJMWalker-MBA/box2)
- **Branch**: the branch or tag the owner last authorized for production. Until a newer one is
  authorized that is `feature/stage-director-antigravity-kickoff`. On a running Jetson the exact
  commit is recorded in `~/box2-stream/INSTALLED_FROM.txt` (written by the installer).

---

## 2. System architecture and prerequisites

### Hardware
- **Edge computer**: NVIDIA Jetson Orin Nano (Ubuntu 22.04 / 24.04, JetPack 5.x/6.x)
- **NVR**: Reolink NVR on the same LAN / Wi-Fi subnet. The service finds it by its hardware (MAC)
  address, so its IP address may change. The MAC address is kept only in
  `~/box2-stream/config.json` (`nvr_mac`); it is not written in this repository.
  - **Channel 0**: stage PTZ camera (`RLC-823A`)
  - **Channel 1**: parking-lot camera (`RLC-811A`)

### Software
- Python 3.10+ with NumPy, Pillow and OpenCV 4.x (`tools/jetson/requirements.txt`)
- FFmpeg with x264, AAC, `tee`, `segment` and `flv` support
- Optional: `faster-whisper` (live captions), `python-chess` + Stockfish (ChessHeat card)
  (`tools/jetson/requirements-optional.txt`)

---

## 3. Fresh rebuild

### Step 1: Clone the repository
```bash
git clone https://github.com/JosephJMWalker-MBA/box2.git
```
```bash
cd box2 && git checkout feature/stage-director-antigravity-kickoff
```

### Step 2: Run the installer
```bash
./tools/jetson/install_service.sh --install-system-deps
```
The installer:
1. Checks Python, NumPy, Pillow, OpenCV 4.x and FFmpeg. With `--install-system-deps` it installs
   missing ones with `apt-get`; without it, it stops and names what is missing.
2. Backs up every program file it replaces to `~/box2-stream/.backup/<UTC time>/` and writes
   `ROLLBACK.sh` there, which restores exactly those files.
3. Installs `box2_stream.py`, every module it imports, and the `stage_director` package into
   `~/box2-stream/` (one folder; `~/stage-director` is no longer needed at runtime).
4. Creates `config.json` (mode 600), `ticker.json` and `jokes.json` from templates **only when they
   are absent**. It never overwrites them.
5. Writes `INSTALLED_FROM.txt` (commit and SHA-256 of every installed file).
6. Installs and enables the systemd user unit and turns on lingering so the stream survives logout.
7. Runs the read-only `preflight` check.

It does **not** start or restart the stream unless `--restart` is given. Other options:
`--dry-run` (print what would happen, change nothing), `--no-systemd`, `--prefix DIR`.

### Step 3: Enter credentials in `config.json`
```bash
nano ~/box2-stream/config.json
```
Replace the placeholders (keep the file at mode 600; never commit it):
```json
{
  "nvr_mac": "<NVR hardware address, e.g. from the NVR's network settings>",
  "nvr_user": "<NVR user>",
  "nvr_password": "<NVR password>",
  "nvr_channel": 0,
  "nvr_stream": "sub",
  "twitch_server": "rtmp://live.twitch.tv/app",
  "twitch_key": "<Twitch stream key>"
}
```

### Step 4: Check, rehearse locally, then start
```bash
~/box2-stream/box2_stream.py preflight
```
Every line should read `PASS` (or `WARN`/`INFO` for optional parts). `preflight` reads files only:
it never contacts the NVR, the cameras, Twitch or Spotify and never prints a credential.

```bash
~/box2-stream/box2_stream.py dry-run --seconds 20
```
`dry-run` runs the whole video and audio pipeline on a synthetic test pattern into a temporary
local file and reports `"result": "PASS"` when the output has video and audio. It never opens a
camera or microphone, never contacts the NVR, Twitch, Spotify or the network, does not control the
Spotify speaker or the PipeWire DJ bus, and removes its files afterwards (`--keep` to inspect them).
It uses roughly one CPU core while it runs.

On a **new** Jetson, start the service:
```bash
systemctl --user start box2-stream.service
```

---

## 4. Rolling back an installation

Each upgrade that replaced files leaves a backup folder and prints its rollback command:
```bash
bash ~/box2-stream/.backup/<UTC time>/ROLLBACK.sh
```
Then, when authorized, restart the service:
```bash
systemctl --user restart box2-stream.service
```
`ROLLBACK.sh` restores program files only; `config.json`, `state.json`, `ticker.json`,
`jokes.json` and recordings are never touched by the installer or the rollback.

---

## 5. Verification and daily operations

### Live status
```bash
~/box2-stream/box2_stream.py status
```
Example (values vary; the NVR address is detected at start-up):
```json
{
  "state": "live",
  "since": "2026-11-18 00:56:32",
  "restarts": 0,
  "nvr_ip": "<detected>",
  "fps": 30.0,
  "bitrate": "2650.0kbits/s",
  "mode": "director",
  "next_scheduled_refresh": "marathon (uninterrupted)"
}
```

### Logs
```bash
journalctl --user -u box2-stream.service -f
```

### Ticker and sponsor messages
Edit `~/box2-stream/ticker.json`. Messages, sponsors and scroll speed hot-reload within about two
seconds without restarting the stream.

### Test suite (on a development machine or the Jetson checkout)
```bash
python3 -m pip install -r tools/jetson/requirements-ci.txt
```
```bash
python3 tools/ci/run_tests.py
```
All suites run (`stage_director`, `tools/jetson`, `tools/m0`); any failure **or skip** fails the run.
