# Box2 Control Center: owner guide

The Control Center is one signed-in set of pages for running Box 2 from the office, without Terminal for
routine work.
- **Where it runs:** on the Jetson. You open it in a browser or a full-screen kiosk.
- **What it doesn't do:** it doesn't encode or direct anything itself; the broadcast stays exactly as installed.

Design and rules: `docs/design/CONTROL_CENTER.md`.

> **Status: candidate, not installed.** Nothing in this guide has been run on the Jetson. Install it only with
> your own go-ahead, outside 20:30–02:30, and never between CP3 and CP5 of a guarded install. It doesn't need a
> broadcast restart, and it doesn't change the broadcast's configuration.

## 1. What each page replaces

| Page | Instead of |
|---|---|
| **Overview** | `box2-stream mode` and `box2-stream status`: one live line for the stream, room, microphone, music, captions, program and stage screens |
| **Broadcast** | The Director Console: standby, private room, nightly schedule, private and public rehearsals (`box2-stream rehearse`, `finish`, `cancel`), `box2-stream restore-standby`, public recording (`box2-stream record start` / `stop`) and, in versions that have it, the show card (`box2-stream show status`) |
| **Camera** | `box2-stream select left` (who the camera follows) and `box2-stream nvr-ack`. It also shows what the camera is framing and why, and the presets, read only |
| **Sound** | `box2-stream music on` / `off` / `auto` / `next`, `music vol`, `music onstage-vol`, the music-during-sets choice, `box2-stream dj house` / `beds`, `box2-stream captions on` / `off` |
| **Show control** | `python3 -m tools.programming.runtime arm` / `start` / `next` / `prev` / `hold` / `skip` / `topic` and the rest |
| **Ticker** | `python3 -m tools.programming.ticker` (add, preview, apply, restore), `box2-stream joke remove`, `box2-stream theme classic` |
| **Media and packages** | `scp` of the package folder, then `weekly check` and `runtime load` |
| **Schedule** | Editing `program_schedule.json` by hand |
| **Recordings** | `box2-stream transcript last`, `box2-stream search`, `box2-stream export ID --zip` |
| **Material exports** | `box2-stream mark-set`, `box2-stream clip`, `box2-stream clips`, and the material export |
| **Stage screens** | `python3 -m tools.programming.display_server endpoint add` and its key handling |
| **System** | `box2-stream status`, the version check, `uptime`, and reading the audit log |

**Still in Terminal, on purpose:**
- **Installing, checking or rolling back** the broadcast: the guarded installer and its runbooks, inside their
  time limits. Never `ROLLBACK.sh`.
- **Restarting the broadcast service.**
- **Camera presets, manual moves and calibration:** these wait for Issue #11.
- **Setting the password:** `box2-stream console-password`.
- **Opening anything to the venue network:** that needs your approval first.

## 2. How to read it

**The live line** is at the top of every page and updates every 2 seconds.
- **Grey values marked "(last report, not current)":** the broadcast hasn't reported for more than 5 seconds.
- **A red line saying "No answer from the Jetson":** the page has lost the Jetson, so nothing on it is current.
  Check the tunnel or the kiosk.

**After you click a control:**
1. **"Requested. Waiting…":** the command ran.
2. **"confirmed":** the broadcast now reports the new value. Only this means it took effect.
3. **"requested, but NOT confirmed after 8 s":** the broadcast still reports something else, and the message
   says what. Treat that as not done.

**"Not available in the installed version"** means the installed broadcast doesn't have that control. It isn't
an error. The System page lists what the installed version supports.

**Picture This** and other blind segments only ever show numbers and counts. No page shows their pictures,
file names or prompts.

## 3. Setting it up (once, outside 20:30–02:30)

1. **The checkout.** The Control Center runs from the same checkout as the ticker tool. If
   `PROGRAMMABLE_TICKER.md` setup is already done, update it:

   ```bash
   git -C ~/box2-programming-src pull --ff-only
   ```

   Otherwise make it:

   ```bash
   git clone --branch claude/platform-phase1 --single-branch "$(git -C ~/box2-p1 remote get-url origin)" ~/box2-programming-src
   ```

2. **Check the files and what the installed broadcast supports.** This only reads; it changes nothing:

   ```bash
   cd ~/box2-programming-src/tools/control_center && sha256sum -c MANIFEST.sha256
   ```

   ```bash
   cd ~/box2-programming-src && python3 -m tools.control_center check
   ```

   **PASS:** every file says `OK`, and `check` prints `version:` followed by the first line of
   `~/box2-stream/INSTALLED_FROM.txt` and a list of capabilities. On `ab97b31`, `show-start` shows
   `not in this version`, which is expected.

3. **The password.** The Control Center uses the Director Console's password. If you have never set one:

   ```bash
   box2-stream console-password
   ```

4. **Try it in the foreground first.** Stop it with Ctrl-C:

   ```bash
   cd ~/box2-programming-src && python3 -m tools.control_center serve
   ```

   It prints `Box2 Control Center on http://127.0.0.1:8780/ …`. If it prints `refused: …`, the message says what
   is missing.

5. **Run it as a service** (it then starts with the Jetson). This adds one user service. The broadcast service
   is not touched:

   ```bash
   mkdir -p ~/.config/systemd/user && cp ~/box2-programming-src/tools/control_center/systemd/box2-control-center.service ~/.config/systemd/user/
   ```

   ```bash
   systemctl --user daemon-reload && systemctl --user enable --now box2-control-center.service
   ```

   ```bash
   systemctl --user status box2-control-center.service --no-pager
   ```

   **PASS:** `active (running)`. For it to keep running while you are logged out, user services need lingering,
   which only needs turning on once: `loginctl enable-linger "$USER"`.

## 4. Opening it from the office

The Control Center listens on the Jetson only. The office reaches it through SSH, so nothing is opened on the
network. You need an SSH login to the Jetson from the office computer; `jetson` below stands for your own SSH
host name or alias for it.

**In any browser.** Keep this running, then open `http://localhost:18780/`:

```bash
ssh -N -L 18780:127.0.0.1:8780 jetson
```

**As a full-screen kiosk on a Linux office computer.**

1. Copy the kiosk script once:

   ```bash
   mkdir -p ~/bin && scp jetson:box2-programming-src/tools/control_center/kiosk/box2-control-kiosk.sh ~/bin/ && chmod 755 ~/bin/box2-control-kiosk.sh
   ```

2. Start it:

   ```bash
   BOX2_JETSON=jetson ~/bin/box2-control-kiosk.sh
   ```

   - **What it does:** it opens the tunnel, waits for the Control Center, and opens Chromium (or Chrome, or
     Firefox) full screen with its own profile.
   - **If the connection drops:** it reconnects by itself.
   - **To exit:** close the browser (Alt+F4); the tunnel closes with it.
   - **In a normal window instead:** add `BOX2_WINDOWED=1`.

If it says `the SSH tunnel to jetson did not open within 10 s (check: ssh jetson true)`, run `ssh jetson true` to
see what SSH needs.

## 5. Pairing the Apple TV (stage screen)

The stage screen gets its pictures from the stage-screen server on the Jetson. For the Apple TV to reach it,
that server must listen on the venue network. **That needs your approval first**, and its acceptance tests
(`docs/design/CONTROL_CENTER.md` §10, item 6) have not been run.

Once it is approved and running:
1. **Open pairing.** In the Control Center, go to **Stage screens → Open pairing for 10 minutes**.
2. **Start pairing on the TV.** On the Apple TV, open **Box2 Stage**, enter the Jetson's address and choose
   **Pair with the Control Center**. The TV shows a six-digit code.
3. **Approve it.** In the Control Center, type the code **you read on the TV**, give the screen a name such as
   `stage-tv`, and choose the kind `tvos`.
4. **Check the TV.** It should show a green dot within a few seconds, and then the stage picture.
5. **Close pairing**, or let it close by itself after 10 minutes.

**The dot on the TV:**

| Dot | Meaning |
|---|---|
| green | connected |
| orange | the key was refused, so pair again |
| red | no connection; it keeps retrying |

**Revoke** in Stage screens refuses a screen's key at once. The TV should blank within 3 seconds; that is one of
the acceptance checks still to run on the real TV.

## 6. Turning it off (rollback)

Stop and remove the service:

```bash
systemctl --user disable --now box2-control-center.service && rm ~/.config/systemd/user/box2-control-center.service && systemctl --user daemon-reload
```

- **What stays the same:** the broadcast, its configuration and the Director Console are unchanged, so nothing
  else needs undoing.
- **Keep `~/box2-programming-src`:** the ticker tool uses it.
- **Ticker changes** made from the Control Center are undone with **Restore** on the Ticker page, or
  `python3 -m tools.programming.ticker restore` in that checkout.
- **On the office computer:** delete `~/bin/box2-control-kiosk.sh` and `~/.config/box2-control-kiosk`.

## 7. When something goes wrong

| You see | Likely cause | Do |
|---|---|---|
| `refused: no owner password` | No Director Console password yet | `box2-stream console-password` |
| `refused: … is not an installed Box2 folder` | The broadcast isn't installed in `~/box2-stream` | Point it at the installed folder with `--code` (the service file too) |
| "Too many failed sign-ins" | Wrong passwords from that address | Wait 15 minutes |
| Every value grey, "(last report, not current)" | The broadcast isn't reporting | `box2-stream status`; restarts follow the runbooks, not this page |
| Red "No answer from the Jetson" | The tunnel or the Control Center is down | Check the kiosk or SSH, then `systemctl --user status box2-control-center.service` |
| "requested, but NOT confirmed" | The broadcast didn't take the change | Read the message; check the same thing with `box2-stream status` |
| An upload is refused | The zip has unsafe paths, the wrong file types or no manifest, or the folder exists | Fix the package with the weekly tool, then upload under a new folder name |
