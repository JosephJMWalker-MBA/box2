# Friday Night at Box2: temporary Mac OBS production

A separate, temporary way to produce the Friday show from the Mac mini with OBS, while the Jetson's
reliability work (P1, Issue #10) continues. It is **not** the permanent Jetson programming engine
(Issue #18), and it changes nothing on the Jetson, the NVR or the cameras. The only Jetson commands
it uses are the existing `box2-stream off` and `box2-stream on`, and only at the handoff and handback.
**Those need the owner's authorization each time.**

The kit lives in `tools/obs_friday/` and is tested offline in a real OBS (section "Evidence").

> **Status (owner decision, 2026-12-11).**
> - **The Jetson stays the sole Twitch encoder and production director.** Twitch does not move to the
>   Mac, and the Mac stays free for other work.
> - **This kit is kept as a reference implementation** of the Friday programming (schedule, manifests,
>   cue rules, weekly asset swap, manual overrides), and as an **emergency production alternative**.
> - **Using it on air needs a new, explicit owner authorization each time.** The Dec 11 conditional
>   approval was withdrawn before any setup or handoff took place.
> - **The permanent engine** is being built for the Jetson under Issue #18 (`tools/program_engine/`).

## What the kit gives you

| Scene | What is on air | Camera and stage mic | Music |
|---|---|---|---|
| 0 PRIVACY | "We'll be right back" card (Control+Option+P, instant cut) | no | no |
| 1 Standby | Standby card | no | yes |
| 2 Opening | Opening card with a countdown to 9:00 | no | yes |
| 3 Newsroom | Stage camera, full frame; one cued graphic, upper right | yes | no |
| 4 Yurrmom Roasts | Performer (left) and the Roasts video (right) | yes | no |
| 5 Picture This | Performer (left) and the Picture This video (right) | yes | no |
| 6 After Hours | Stage camera, full frame | yes | no |
| 7 Intermission, 8 Closing | Cards | no | yes |

- **One playback source for both destinations.** Each segment video and each Newsroom graphic is a single
  OBS source. The program scene (Twitch) and the scene `APPLE TV · Stage Display` (the performer's screen)
  show that same source, so both run from one decoder clock. AirPlay adds delay to the Apple TV, but it does
  not add a second clock.
- **The Apple TV shows black** except the current prompt or graphic. It never shows the camera, the ticker,
  notes, the next prompt or the operator status.
- **Segment videos play only while their scene is on air.** Before 9:45 nothing from Picture This can show
  anywhere, including the Apple TV and OBS's own previews (tested: "T2").
- **Schedule (armed only):** 8:50 Standby → Opening, 9:00 Opening → Newsroom, 9:15 Newsroom → Roasts; when
  the Roasts video ends → Picture This; when that ends → After Hours. A scheduled change happens only from
  the scene expected before it, inside a 2-minute window, so it never undoes something you did by hand.
- **The script never starts or stops streaming or recording.** You do that yourself in OBS.

## Hotkeys (Control+Option+key)

| Key | Action |
|---|---|
| A / D | arm / disarm the schedule |
| **P** | **PRIVACY**: instant cut to the privacy card, and disarm |
| 1–8 | show Newsroom graphic 1–8 (only while 3 Newsroom is on air; an unused slot is refused) |
| 0 | clear the Newsroom graphic |
| → / ← | next / previous prompt in the segment video on air |
| H | hold / resume the segment video on air |

Clicking a scene in OBS always works too.

---

## Checkpoints

Do them in order. Each has a PASS condition; if it isn't met, stop at that checkpoint. Until F7, nothing
leaves the Mac and the Jetson keeps broadcasting as usual.

### F0. Facts from the Jetson (read-only, any time)

On the Jetson, print the NVR's address and the stage camera's channel. The password is not printed:

```bash
python3 -c "import json,pathlib; h=pathlib.Path.home()/'box2-stream'; c=json.loads((h/'config.json').read_text()); s=json.loads((h/'status.json').read_text()); print('NVR', s.get('nvr_ip'), 'stage channel', '%02d' % (int(c.get('nvr_channel', 0)) + 1))"
```

**PASS:** an address and a two-digit channel number, for example `NVR 192.168.x.y stage channel 01`.
Use only this channel in OBS. Any other channel could carry room media, which must never be broadcast.

### F1. OBS and its own profile (Mac)

1. Install or update OBS Studio (30 or later) from obsproject.com. Help → About shows the version.
2. Profile → New → `Box2 Friday` (skip the auto-configuration wizard). Your existing profiles are not changed.
3. Settings, in the new profile:
   - **Stream:** Service Twitch; connect the account or paste the stream key from the Twitch dashboard.
     Never paste the key anywhere else.
   - **Output (Simple):** video bitrate 3500 Kbps; encoder Hardware (Apple, H.264); audio bitrate 160.
     Don't record. Archival recording is a separate consent decision, and the NVR records independently.
   - **Audio:** 48 kHz; set **Desktop Audio, Desktop Audio 2 and every Mic/Auxiliary Audio to Disabled.**
     The only sound on air is the stage camera's audio (stage scenes) and the music file (card scenes).
   - **Video:** base and output 1280×720, 30 fps.
   - **Advanced → Hotkeys:** "Never disable hotkeys".
   - **General → Projectors:** tick "Hide cursor over projectors", "Make projectors always on top" and
     "Save projectors on exit".

**PASS:** Profile shows `Box2 Friday`, and the audio mixer shows no Desktop Audio or Mic/Aux.

### F2. Kit and scene collection

1. Unzip the kit to `~/Box2Friday`. Don't look inside `current/` in Finder's icon or gallery view, and
   never open `picture_this.blind`.
2. Terminal:
   ```bash
   ~/Box2Friday/install.sh
   ```
   **PASS:** the last line is `PASS: wrote …/obs/Box2_Friday.json`. A `FAIL:` line means nothing was written;
   fix what it names.
3. OBS: Scene Collection → Import → choose `~/Box2Friday/obs/Box2_Friday.json` → Import. Then Scene
   Collection → `Box2 Friday`. Your other collections are not changed.
4. Tools → Scripts → `box2_friday.lua` → Script Log.

**PASS:** no "Missing Files" window; the Script Log shows `Box2: control script loaded (disarmed)`; the
script's settings show 20:50:00, 21:00:00 and 21:15:00. If OBS reports missing files, remove the
collection (Scene Collection → Remove), run `install.sh --force`, and import again.

### F3. Stage camera and stage microphone

1. In scene `6 After Hours`, double-click `Stage Camera` and set Input to
   `rtsp://USER:PASSWORD@NVR_ADDRESS:554/h264Preview_CH_main`, using the address and channel from F0 and the
   NVR login. If there's no picture after 10 s, try `h265Preview_CH_main`; as a last resort,
   `h264Preview_CH_sub` (lower resolution).
2. Watch the picture and the `Stage Camera` meter in the audio mixer while someone speaks at the stage.

**PASS:** the picture is the stage, and the meter moves with speech at the stage.

- The microphone on air is the stage camera's own audio, which is the same authorized stage channel the
  Jetson falls back to. The USB stage-mic receiver stays on the Jetson. Moving it to the Mac is a
  physical change, and it would have to be moved back before `box2-stream on`.
- A limiter on the camera audio stops sudden peaks from clipping.
- This only reads the stream: it doesn't move, configure or record the camera.
- **The NVR password is now stored in OBS's settings** (in `~/Library/Application Support/obs-studio`).
  If the camera can't be reached, OBS can print the address, password included, into its log. Never upload
  or share OBS logs (Help → Log Files → Upload) or an exported collection. A view-only NVR user would be
  safer, but adding one changes the NVR, so that is your decision.

### F4. The Apple TV as the performer's display

1. Control Center → Screen Mirroring → the stage Apple TV, used as a **separate (extended) display**, not
   mirrored.
2. OBS: right-click the scene `APPLE TV · Stage Display` → Fullscreen Projector (Scene) → the Apple TV
   display.
3. Turn on Do Not Disturb. Keep the Mac awake during the show (System Settings → Energy / Lock Screen, or
   run `caffeinate -dims` in a Terminal window and leave it open).

**PASS:** the Apple TV is black.

### F5. Hotkeys

1. System Settings → Privacy & Security → **Input Monitoring** and **Accessibility**: OBS on. If it's
   already on and keys still don't work, remove OBS from both lists, add it again and restart OBS. People
   report that the list entry can be stale, or that the Intel build of OBS gets launched instead of the
   Apple one.
2. Settings → Hotkeys, search "Flag": the show-item bindings should be Control+Option combinations;
   `0 PRIVACY`'s "Switch to scene" should be Control+Option+P.

**PASS:** with OBS in front, Control+Option+A puts `ARMED` in the OPERATOR scene and Control+Option+D
removes it.

- **During the show, keep OBS the front app.** Don't type into a browser on that Mac: people report that
  OBS hotkeys stop after a browser password field takes focus.

### F6. Offline rehearsal (no streaming; the Jetson stays on air)

Picture This is **not** rehearsed by the performer, because playing it would reveal it. It was verified
offline by numbers only (T8), and someone other than the performer can check it here.

1. In the script settings, set the three times to 3, 5 and 7 minutes from now (format HH:MM:SS).
2. Click `1 Standby`, then press Control+Option+A.
3. Watch for each of these:
   - At the first time: Opening, with the countdown.
   - At the second time: Newsroom.
     - Control+Option+1 … 6 show each graphic on air and on the Apple TV.
     - Control+Option+0 clears the graphic.
     - Control+Option+7 is refused, because Dec 11 has 6 graphics.
   - At the third time: Roasts starts at card 1, the same on the OBS program and the Apple TV.
     - → goes to card 2, ← goes back, and H holds then resumes.
     - Control+Option+P cuts to the privacy card.
     - Clicking `4 Yurrmom Roasts` again resumes the video, at most 10 s early.
   - Measure the Apple TV delay: film the OBS window and the Apple TV together while pressing →. The
     Issue #18 target for the stage display is ≤ 1.0 s typical and ≤ 2.0 s worst.
4. Click `6 After Hours`. **Never click `5 Picture This` before the show.**
5. Press Control+Option+D, and set the times back to 20:50:00, 21:00:00 and 21:15:00.

**PASS:** every item in step 3 happened as described, and the Script Log has no `WARNING` lines except the
expected refusal. Write down the delay you measured.

### F7. Handoff Jetson → OBS (needs owner authorization)

Go/no-go at **8:30 PM**: F1–F6 passed today, OBS is on `1 Standby`, disarmed, not streaming, and the
Apple TV is black. If anything isn't ready, don't hand off; the Jetson's normal night continues.

| Time | Where | Do | Check |
|---|---|---|---|
| 8:38 | Jetson | `box2-stream off` | `box2-stream status` shows `"state": "off"` (it only reads the status file) |
| 8:39 | Phone, **mobile data** | Open twitch.tv/cantonrefinery | Offline (wait up to a minute) |
| 8:40 | OBS | Start Streaming | Twitch live with the Standby card, within a minute |
| 8:45 | OBS | Control+Option+A | Status: `ARMED … next 20:50:00 1 Standby -> 2 Opening` |

- Don't start OBS streaming until Twitch shows offline. Two encoders on one stream key fight each other.
- `box2-stream off` survives a Jetson reboot, so the Jetson stays off until F9.
- If Opening hasn't come up by 8:52, click `2 Opening`. The 9:00 step then follows from there.

### F8. During the show

| If | Do |
|---|---|
| Something private on camera or mic | **Control+Option+P.** The privacy card has no camera and no mic. Return by clicking the scene, then re-arm with A if you want the automation back. |
| A segment needs more time | H holds the video. The schedule never overrides a scene you chose. |
| A prompt shouldn't stay on air | → skips to the next one. For anything serious, use P. |
| Camera picture lost | It reconnects by itself (tested with a 6 s outage). If it's gone longer than 30 s, click `7 Intermission`. |
| OBS freezes or crashes, or the Mac fails | Quit or force-quit OBS (or unplug the Mac's network), then on the Jetson `box2-stream on`. Before 2 AM that opens the Jetson's usual stage window. |
| Twitch drops | OBS reconnects automatically (Settings → Advanced → Automatically reconnect, on by default). |

### F9. Handback OBS → Jetson (same authorization)

1. OBS: Stop Streaming, then Control+Option+D. Phone (mobile data): Twitch offline.
2. If the USB stage-mic receiver was moved, put it back on the Jetson first.
3. Jetson: `box2-stream on`, then `box2-stream status` until it shows `"state": "live"`.
4. Phone: Twitch live again. Before 2 AM that's the Jetson's stage view; after 2 AM, its standby.
5. Close the Apple TV projector and stop AirPlay.
6. Note the handoff and handback times and any problems, for the tracking issue. Never include OBS logs.

**PASS:** the Jetson is broadcasting again, as on any other night. **Don't leave the Jetson `off`.**

---

## Each week

1. The media must follow these rules:
   - **Videos:** 1280×720 H.264 MP4, 30 minutes, one card every 120 s.
   - **Keyframes:** one at every card start and at least every 10 s. Next, previous and resume land on keyframes.
   - **Audio:** no audio track. Any audio in the video would go on air.
   - **Newsroom:** up to 8 JPEGs, in name order.
2. Quit OBS, then:
   ```bash
   ~/Box2Friday/week.sh --roasts ROASTS.mp4 --picture-this PICTURE_THIS.mp4 --news NEWS_FOLDER --label "Dec 18"
   ```
   **PASS:** `PASS: current/ holds this week's media …`. Last week's copy goes to `previous/`. On a `FAIL:`
   line, `current/` is unchanged.
3. The Picture This file is copied without being opened, as `current/picture_this.blind`. Ideally someone
   other than the performer runs this step. If the performer runs it, they should type the path in Terminal
   and never open the folder it came from in Finder.
4. Open OBS. The collection needs no re-import, because the paths stay the same. Repeat F6 if anything
   about the Mac changed.

## Limits of this temporary production

| Limit | Effect |
|---|---|
| No live captions | The Jetson's captions don't run while it's off. |
| No spatial microphone gating or automatic mic priority | The stage audio is live in every stage scene. The scene structure is the gate: no camera or mic in card or privacy scenes, and no music in stage scenes. |
| No automated camera direction | The camera stays where it is. Choosing a preset (Reolink app) is your call before the show. |
| Microphone source | The stage camera's own audio, not the USB receiver, unless you move the receiver. |
| Resume after privacy | Up to 10 s early (keyframe spacing). |
| Apple TV delay | AirPlay delay is not yet measured (F6). |
| Schedule | Runs only while OBS is open and the Mac is awake. |
| Twitch output | First tested live at the handoff. Before that the Jetson holds the stream key. |
| Credentials | The NVR password is stored in OBS's settings and can appear in OBS logs. |

## Design notes

- **Why a small script, not Advanced Scene Switcher:**
  - The script is tested in a real OBS.
  - It ships inside the kit, where it can be reviewed and tested.
  - It needs no third-party plugin.
  - Forum users have reported Advanced Scene Switcher date conditions misbehaving across time conversions.

  Advanced Scene Switcher can do the same job (time and media-ended conditions). If you switch to it, never
  run both: disarm the script.
- **The script reacts to nothing from OBS's interface.** It runs only a 4-per-second timer. An earlier design
  froze OBS offline: the timer waited for the interface while the interface waited for the script. Operator
  keys are OBS's native "show item" hotkeys on request flags, which the timer reads and clears. Unit tests
  keep this rule.
- **Voice cues later:** obs-websocket, built into OBS, can set the same request flags, so the script stays
  the only place cues are acted on. It stays off until that work is approved under Issue #18. It would then
  need a password and the local network only.

## Evidence

The offline test is `tools/obs_friday/offline_obs_test.py`. It uses OBS 30.0.2 on a virtual display, with
the Dec 11 media and a stand-in RTSP camera with a tone.
- It never streams.
- It compares Picture This frames as numbers only; no frame is written or shown.
- It deletes its recording after the audio check.

The unit tests are `tools/obs_friday/tests/` and run in CI. Results are recorded on the tracking issue.
