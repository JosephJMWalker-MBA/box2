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
| The Overview has no preview picture | The broadcast's clip ring is off, or it hasn't written for 2 minutes | The note under the picture says which. Nothing to fix in the Control Center |
| `doctor` shows FAIL | The line under it says what to run | Run that one command, then `doctor` again |
| The service restarts by itself | Its own health page stopped answering for 60 s, so systemd restarted it | `journalctl --user -u box2-control-center.service -n 50`; after 5 restarts in 5 minutes it stays stopped |

## 8. Phase III additions (branch `claude/studio-phase3`; candidate, not installed)

These come with the next update of the checkout. Until you switch the checkout to this branch, the version you
are testing stays as it is.

| Where | What it does |
|---|---|
| **Overview: Broadcast preview** | A still of what Twitch received, about 15 to 30 seconds ago, refreshed every 5 seconds while the page is visible; open "Play the last finished 15 seconds" for sound. It reuses the broadcast's own clip ring: no second encoder. If the broadcast stopped writing, it says so instead of showing an old picture |
| **Overview: Requested and confirmed** | Every change asked for from the Control Center, with its outcome: *waiting*, *confirmed* (the broadcast's own status shows it), *not confirmed* (and what the broadcast reports instead) or *not reported* (this version cannot report it back). It survives a page reload and shows the same in every browser |
| **Overview: Quick controls** | You choose which one-press buttons appear, and their order, on **Quick controls** (link under the buttons). Only existing controls are offered; nothing that puts the stage on air |
| **Every page: "What on this page acts on the broadcast"** | A fold-out list: each part is *Live*, *Saved, not on air*, *Awaiting integration*, *Read only* or *Not available*, always in words |
| **Venue: What's connected** | All of those in one place, each with the reason (for example the issue it waits for) |
| **Venue: Performance** | The Jetson's CPU, memory, temperature, load, free disk, the broadcast's frame rate and the Control Center's own memory over the last 1, 6 or 24 hours, as charts with a written summary |
| **Performance: Download the diagnostic report** | A zip for troubleshooting. No passwords, keys, addresses, captions, recordings or media; this Jetson's name and folders are replaced. Made when you press it, not kept |

**Two new commands, both from `~/box2-programming-src`:**

```bash
python3 -m tools.control_center doctor
```

Read only. It checks the installed folder, the password, the Control Center's files against `MANIFEST.sha256`,
the user service (installed, the same as the checkout's, enabled, running), lingering and whether it answers.
Each FAIL line is followed by the one command that fixes it.

```bash
python3 -m tools.control_center service-install
```

It prints the five steps that install or update the Control Center's own user service, then runs them only if
you type `yes`. It never touches `box2-stream`.

**Install and acceptance on the Jetson, step by step:** `docs/runbooks/CONTROL_CENTER_PHASE3_ACCEPTANCE.md` (broadcast checked before and after, evidence preserved first).

**Updating to this branch (outside 20:30–02:30):** the new service file and the new code go together, because the
service now tells systemd when it is ready. Update the checkout, then run `service-install`; its last step
restarts only the Control Center:

```bash
git -C ~/box2-programming-src remote set-branches --add origin claude/studio-phase3 && git -C ~/box2-programming-src fetch origin && git -C ~/box2-programming-src checkout claude/studio-phase3 && git -C ~/box2-programming-src pull --ff-only
```

The checkout was cloned with `--single-branch`, so the first part adds this branch to what it fetches; without it `checkout` cannot find the branch and nothing changes. Later updates need only `git -C ~/box2-programming-src pull --ff-only`.

```bash
cd ~/box2-programming-src && python3 -m tools.control_center service-install
```

```bash
cd ~/box2-programming-src && python3 -m tools.control_center doctor
```

**PASS:** every line `PASS`. **Back to the tested version:** check out `claude/platform-phase1` again and run
`service-install` once more.

**Keeping itself running.** systemd restarts the Control Center if it crashes, or if its own health page stops
answering for 60 seconds. After 5 restarts in 5 minutes it stays stopped until you restart it, so a fault cannot
loop. Only the Control Center is affected; the broadcast service is never restarted by it.

## 9. Production workspace (Programming → Production workspace; candidate, not installed)

Prepare next week's show from the office. Nothing here goes on air: a finished draft is **sent** to Media and
packages, where you check and load it as before.

1. **New draft:** a name such as `friday-2026-12-18`, the show night, and either the Friday format or one of your
   saved templates.
2. **Newsroom:** open *Add a story*. A **reported** story keeps the source's own headline, word for word, with the
   source, its https link, the date it was published and who checked it. A **satire** story has no source and is
   always labelled SATIRE on air. A picture is optional; give its rights.
3. **Roasts and breaks:** *Add pictures or videos* takes several files at once. *Add a break after this segment*
   makes a *Fictional commercials* or *Sponsor break* segment; its items carry that label on air.
4. **Picture This:** have the **curator** upload it. The page then shows only how many there are and their
   numbers. It never shows or rehearses them, and file names are never sent to the Jetson.
5. **Rehearse:** the *Rehearse* link beside an item shows it exactly as the broadcast panel and the stage screen
   would draw it, privately. Previous and Next step through the segment; for a video, pick the second.
6. **Timing and sounds:** under each segment. A sound is saved with the draft but is not played on air yet.
7. **Rights**, then **Check**. When the check says *Ready*, press **Send to Media and packages**, then check and
   load it there outside 20:30–02:30.
8. **Save as a template** keeps the structure and timing, never the media or stories, so next week starts
   from it.

Deleting a draft removes only the workspace copy. Uploads go one file at a time; if one is refused, the page says
why and stops there.


## 10. Material review (After the show → Material review; candidate, not installed)

After a show, go through the night's material and keep the best moments. Nothing here changes the broadcast, the
captions or the material export, publishes anything or deletes anything.

1. On **Material exports**, open the night and make the export for the set. Give the performer's archival consent
   reference if you want the words; without it, the export holds times only.
2. On **Material review**, open the export. Each card is one suggested moment:
   - the time, the segment and number, and what Box 2 showed (Picture This and other blind segments by number
     only);
   - why it was suggested: your highlight marker, a Roasts score, a pause after a line, or audience reactions.
     "Pause only" moments are the weakest: a pause can just be a breath;
   - the automatic caption words, exactly as recorded.
3. Choose **Approved**, **Set aside** or **Not decided**, add a note or tags, and type your own version of the
   words if the captions misheard. Your version is kept beside the automatic words and never replaces them.
4. To add a moment the rules missed, give its start and end times under **Add a moment yourself**.
5. **Download the Big Joke export** saves the approved moments as a file (format in
   `docs/design/BIG_JOKE_EXPORT.md`). It is a download only; nothing is sent anywhere.

From the terminal, the same rules:

```bash
python3 -m tools.programming.review candidates ~/box2-programming/exports/NIGHT-SESSION-words.json
```

```bash
python3 -m tools.programming.review bigjoke ~/box2-programming/exports/NIGHT-SESSION-words.json --out ~/bigjoke.json
```

Decisions are stored in `~/box2-programming/review/` (mode 600). Rollback: revert the Control Center to the
previous commit; keep or delete the review folder. The export and the captions are never changed.

## 11. Audience (Programming → Audience; offline prototype, not installed)

Reactions, topic suggestions, votes, time-extension requests and King of the Heckle. **Nothing is connected to
any chat yet**, so on a show night this page stays empty; the page is marked *Awaiting integration*. Audience
input can never change the mode, the recording, the microphone, the camera or the set's time. Rules and
acceptance: `docs/design/AUDIENCE_PARTICIPATION.md`.

1. **Participation tonight** switches it on for the night and chooses which features are on. It is off by default, and
   input is dropped while the broadcast is in standby or private even when it is on.
2. **Topic suggestions:** approve or reject each suggestion. Only approved topics reach Improv Arena, marked
   as the audience's.
3. **Audience vote:** a question with 2 to 4 options for 20 to 300 seconds. Closing it shows the result as advice; nothing
   changes until you act.
4. **King of the Heckle:** open a round with the performer's name and their opt-in reference. Approve heckles,
   then choose **Show the performer** for each one you want on the performer's screen (recorded now; the screen itself waits
   for integration). Closing the round counts the crowns sent in the 20 seconds after each heckle.
5. **Tonight's reactions** shows real counts only. There is no laugh-track button yet: a laugh track may play only
   with the broadcast's LAUGH TRACK label on screen, which waits for the renderer integration.

To rehearse the queues without any chat, feed a file of chat lines to the simulator (see
`tools/audience/README.md`). Files: `~/box2-programming/audience/` (mode 600). Rollback: switch participation off,
or revert the Control Center to the previous commit; the folder can be kept or deleted.

## 12. Maintenance (Venue → Maintenance; candidate, not installed)

Closing Box 2 for repairs or a break. Design, acceptance and rollback: `docs/design/MAINTENANCE_AND_HAZARDS.md`.

1. **Plan maintenance:** the start, the end and a private reason. The page lists the show nights it closes. No
   program is announced, armed or run on them. **Until you begin it, the nightly schedule still goes live at its
   time.**
2. **Close the same nights on the booking site:** use **Download the closed nights for the booking site**, then
   close each night with the site's own night override. Nothing is sent automatically. The site won't close a
   night that still has bookings, so cancel and tell those performers first.
3. **Begin maintenance: safe hold** when the work starts. This is production's own `show-hold`: the private house
   card, no room camera or microphone. The overview reminds you from 12 hours before the start.
4. **Return to the schedule** when the work is done. Tick the three room checks. During show hours the page also
   asks you to confirm going public now. It never returns by itself: past the plan's end, the overview keeps
   reminding you.
5. **Cancel** a plan you no longer need. Cancelling a plan that is holding keeps the safe hold.

Read-only check from a terminal:

```bash
cd ~/box2-programming-src && python3 -m tools.maintenance status
```

Files: `~/box2-programming/maintenance/` (mode 600). Rollback: revert the Control Center to the previous commit; a
safe hold that is still on is production's PRIVATE mode, and **Auto** leaves it as before.

Two hazard remedies are prepared for the same afternoon slot (H1 and H2/H4); see `tools/hazards/README.md`. They
change nothing until you run them, and H1–H4 stay unresolved until you do.
