# Box2 Stage (tvOS)

A full-screen stage display for the performer, for an Apple TV. It connects **directly to the Jetson** (no Mac
or phone at show time), shows the picture the program engine sends, and goes black whenever it should.

Status: **source only. It has not been compiled or run**: there is no Xcode in the development environment.
The protocol it implements is tested in CI through the Python reference client
(`tools/programming/display_client.py`, tests in `tools/programming/tests/test_display_client.py`), and
`tools/programming/tests/test_tvos_source.py` checks this source for the protocol's fixed rules.

## What it does
- Shows only the picture it was sent, scaled to fit, on black. No titles, no next item, no notes, no text.
- Goes black when the program hides the picture or authority is lost, when nothing arrives for 3 seconds,
  when the connection drops, when a picture can't be fetched or decoded, and when its key is revoked.
- Acknowledges each picture after handing it to the display, so the console can show whether this screen is
  showing the current picture and the delay from the program change.
- Sends its key only in a request header, keeps it in this Apple TV's Keychain (this device only), and uses no
  proxy and no cache.
- A small dot in the bottom-right corner is green while connected and red otherwise.
- Pressing Play/Pause **twice within 2 seconds** opens setup. One press does nothing.

## Build and install (once, on a Mac)
This needs a Mac with Xcode only to install the app. The Mac is not needed afterwards.

1. Install XcodeGen (`brew install xcodegen`), then in this folder run `xcodegen generate`.
2. Open `Box2Stage.xcodeproj`. In the target's Signing settings choose your team, and change the bundle
   identifier from `org.example.box2stage` to one of yours.
3. Pair the Apple TV with Xcode (Apple TV: Settings → Remotes and Devices → Remote App and Devices; Xcode:
   Window → Devices and Simulators).
4. Choose the Apple TV as the run destination and Run.

Signing: with a free Apple account the app stops opening after **7 days** and must be installed again. A paid
developer account lasts a year, or the app can be distributed through TestFlight. Xcode may ask for an app icon
set; any image will do for a private install.

## Set up the screen
1. On the Jetson, issue a key for this screen (shown once):
   ```bash
   python3 -m tools.programming.display_server endpoint add stage-tv --kind tvos
   ```
2. On the Apple TV, open Box2 Stage, enter the server address (`http://ADDRESS:PORT`) and the key. A nearby
   iPhone offers its keyboard for the key.
3. To retire or replace the Apple TV, revoke its key on the Jetson; the screen goes black within about a second:
   ```bash
   python3 -m tools.programming.display_server endpoint revoke stage-tv
   ```
   "Forget this screen" in setup removes the key from the Apple TV itself.

Serving the stage display on the venue network (rather than on the Jetson only) needs the owner's approval
(`--bind` with `--allow-lan`).

## Network
Use a wired Ethernet connection for the Apple TV if you can. Over Wi-Fi a picture can take longer to arrive;
the console's endpoint health shows each screen's delay.

## Acceptance (physical, not yet run)
The software acknowledgement is not proof the picture was on the glass. A screen is accepted by the physical
measurement in `docs/design/PERFORMER_DISPLAY_PROTOCOL.md`.
