# Box2 program engine (Issue #18, Step 1: standalone, offline)

The Friday programming for the Jetson: a weekly package of stills, a shared program clock, a schedule,
manual controls and the side-by-side layout. **It is not wired into the renderer or deployed.** That
integration is gated on P1 physical acceptance and needs a separate approval. Nothing here touches
production, the network, the NVR or the cameras.

The Friday OBS kit (`tools/obs_friday/`) is the reference implementation of the same rules and stays
as an emergency alternative.

## Files

| File | What it does |
|---|---|
| `plan.py` | Loads, verifies and installs the weekly package (the Dec 11 `MANIFEST.json` format). It is fail-closed, and only stills are copied: no videos. |
| `engine.py` | The pure state machine: commands, schedule, `resolve` (what shows now) and revocation. It has no files, network, display or clock of its own. |
| `layout.py` | The side-by-side composition (performer left, program picture right) placed between the ticker and the caption band; panel preparation with labels; the stage-display frame |
| `display.py` | The interface for stage-display endpoints, plus a driver that follows the same clock and gate. No device adapter yet. |
| `testcards.py` | Synthetic packages (numbered neutral cards and test patterns) for the tests and previews |
| `cli.py` | Offline commands: `install`, `timeline`, `preview` |

## The shared clock: intended state, not proof of presentation

- **One writer:** the command layer changes the state with `apply` (host commands) and `tick` (the
  schedule).
- **One state:** the state is a small JSON block holding `seq`, `segment`, `timeline` (position and
  anchor time), `news`, `hidden` and the arming. In a timed deck, position = `position_s + (now − anchor_epoch)`.
- **One intended picture:** each surface calls `resolve(state, plan, now)` and gets the same *intended*
  item and phase. There is no second video clock.
- **Delay is not covered by the clock.** Every surface adds its own transport and display delay:
  - the broadcast: the encoder, then Twitch;
  - a stage display: the network, the receiver and the panel.
- **What counts as proof:** only the physical Issue #18 criteria, each measured separately:
  - stage-display sync: command to picture on the stage screen, 1.0 s at p95 and 2.0 s worst;
  - encoder composition sync: command to the first broadcast frame, 0.5 s at p95 and 1.0 s worst;
  - Twitch delivery latency: measured, not a gate.
- **What is logged:**
  - `timeline_changes` gives the exact intended time of each change.
  - A stage display logs `stage_requested`: when it asked its adapter to change the picture, not when
    the picture appeared.
  - The renderer's later acknowledgement will record the first frame actually composed.
- **If a stage display is consistently late,** start timed segments a fixed delay ahead
  (`anchor_epoch` in the future). That is not built; it needs measurement first.
- **Stale states are ignored:** surfaces take only newer states (`Follower`: generation plus `seq`).

## Rules (carried over from the OBS kit, plus Issue #18)

- **Arming:**
  - Nothing is scheduled until the host arms the show: `arm`, for 1 to 240 minutes.
  - Arming is allowed only in standby or a public mode, and only on the package's show date.
  - A move from standby to public keeps the show armed. Any other mode disarms it.
- **The schedule:**
  - The Newsroom starts at 21:00 and the Roasts at 21:15, each with a 120 s window.
  - A step happens only from the segment expected before it, and only while the stage is public and on
    air. So a manual change is never undone.
- **The end of a deck:**
  - When armed: Roasts → Picture This → normal programming.
  - When not armed: the panel clears and nothing follows.
- **Leaving the public stage view** (privacy, private, safe hold, off):
  - The panel disappears that frame (`PresentationGate`, in the renderer).
  - The engine then holds the deck, hides it and disarms the show.
  - Nothing comes back by itself: `resume` (or a new command) is needed, and the deck resumes where it
    was.
- **Host controls:**
  - `start newsroom|roasts|picture-this`, `hold`, `resume`.
  - `next` and `prev`: `prev` restarts the current prompt if it is more than 5 s in; otherwise it goes
    back one.
  - `skip` goes to the next segment.
  - `hide`.
  - `news N|clear`: only during the Newsroom, and never an empty slot.
  - `end` returns to normal programming.
- **Concealment:**
  - Picture This ids and file names must be numbers only.
  - Records, status and errors carry numbers and times, never file names or descriptions.
  - `resolve` never returns a later item: there are no previews.
  - Notes, prompts, punchlines and captions are refused in any deck.

## Commands (offline)

```bash
python3 -m tools.program_engine.cli install <delivered package> <programs folder>
python3 -m tools.program_engine.cli timeline <programs folder>/current --items
python3 -m tools.program_engine.cli preview <output folder>
```

`preview` renders layout stills from synthetic test cards only.

## Not done here (gated)

- **Renderer integration (about 40 lines):**
  - check the state with a `stat` 4 times a second;
  - prepare the current and next panels off the frame thread;
  - in the stage branch, resize the crop into the camera box instead of the full frame, then copy the
    panel;
  - captions and the ticker are drawn afterwards, unchanged;
  - acknowledgements go into `prompts.jsonl`.
- **Commands:** `box2-stream prompt …` commands and Director Console buttons.
- **Stage display:** an adapter for a real stage-display device.
- **Voice cues** (Issue #18 Phase 3).

Each needs its own approval. Renderer integration comes after P1 acceptance, and is measured with the
P1 frame clock on the Jetson.

## Stage-display endpoints: desk research (Dec 11, nothing tested on a device)

| Option | What is known | What is needed first |
|---|---|---|
| **Direct image push to the Apple TV** (AirPlay `PUT /photo`, JPEG) | Described in the unofficial AirPlay specification and used by old senders (`airimg`, the Ruby `airplay` gem). Current Apple TVs (4 and later) require AirPlay pairing; one current sender describes a one-time PIN pairing whose saved identity is reused. Whether `/photo` still works on current tvOS is not confirmed by any source found. `pyatv` lists video streaming, mirroring and image sharing as parts of the protocol, but offers no image push. | A bench test from a laptop on the venue network, **outside show hours**: pair once, push a numbered test card, then measure the delay with a 60 fps phone. No Jetson change. |
| **iPad (or iPhone) client** in Guided Access, showing a read-only stage page served by the Jetson | Mirroring adds noticeable delay (screen capture, re-encoding, buffering). Apple recommends Ethernet for the Apple TV and onscreen codes for a public Apple TV. | The Director Console's network mode with TLS and a read-only stage permission: a **production configuration change, with its own approval**. |
| **A plain screen on HDMI** | No AirPlay at all, and the smallest delay. | A spare input or screen at the stage. The adapter would sit in `display.py`. |
| **Native tvOS client** (longer term) | A small Apple TV app that preloads and checks the week's stills, follows the state and paints locally. It is the only Apple TV option that could report the time it actually displayed a picture. | An Apple developer account and a way to install the app (TestFlight or the App Store); the same console network access and approval as the iPad client; its own build and maintenance. |

- **The Apple TV is a replaceable display peripheral.** The engine depends on none of these.
- **One adapter each:** every option would be one adapter behind `StageDisplay` (`show` and `clear`,
  with no transport named), driven by `StageDisplayDriver` from the same state, clock and gate as the
  broadcast.
