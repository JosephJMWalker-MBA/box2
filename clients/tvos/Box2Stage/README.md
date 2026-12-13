# Box2 Stage (tvOS)

A full-screen stage display for the performer, for an Apple TV. It connects **directly to the Jetson** (no Mac
or phone at show time), shows the picture the program engine sends, and goes black whenever it should.

Status: **the app has not been built or run on an Apple TV**: that needs Xcode, which the development
environment does not have. What *is* compiled and tested:

- **`../Box2StageCore`**, the app's protocol code (event parsing, which pictures to fetch, reconnection
  delays, server addresses, pairing). Foundation only. CI's `swift-core` job builds it and runs its tests,
  then runs it against the real stage-screen server (`tools/programming/stage_probe_interop.py`): pairing,
  showing and acknowledging a picture, blanking on authority loss, refusal after revocation.
- **`../AppModelCheck`** type-checks this app's model code (`StageModel.swift`, `PairingModel.swift`) against
  that package, with small stand-ins for the Apple-only APIs. It caught a missing `import Combine` that would
  have stopped the first Xcode build.
- `tools/programming/tests/test_tvos_source.py` checks the fixed protocol rules in this source on every push.

The views (`Box2StageApp.swift`, `SetupView.swift`) need SwiftUI and are checked only for syntax.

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

1. Install XcodeGen (`brew install xcodegen`), then in this folder run `xcodegen generate`. The project
   uses the local package `../Box2StageCore`, so keep the `clients/tvos` folder together.
2. Open `Box2Stage.xcodeproj`. In the target's Signing settings choose your team, and change the bundle
   identifier from `org.example.box2stage` to one of yours.
3. Pair the Apple TV with Xcode (Apple TV: Settings → Remotes and Devices → Remote App and Devices; Xcode:
   Window → Devices and Simulators).
4. Choose the Apple TV as the run destination and Run.

Signing: with a free Apple account the app stops opening after **7 days** and must be installed again. A paid
developer account lasts a year, or the app can be distributed through TestFlight. Xcode may ask for an app icon
set; any image will do for a private install.

## Set up the screen (pairing: no key to type)
1. In the Control Center, open **Stage screens** and press **Open pairing for 10 minutes**.
2. On the Apple TV, open Box2 Stage, enter the server address (`http://ADDRESS:PORT`, the stage-screen
   server, port 8766 by default) and choose **Pair with the Control Center**. The screen shows a six-digit
   code in large type.
3. In the Control Center, type that code, name the screen (for example `stage-tv`), choose **tvos** and press
   **Pair this screen**. The Apple TV collects its key by itself (within 2 minutes) and keeps it in its
   Keychain, on this device only.
   - The code is never listed in the Control Center, so only a code read off the screen can be approved.
   - A key issued by hand (Control Center, **Add a screen by hand**) can still be typed: **Enter a key instead**.
4. To retire or replace the Apple TV, press **Revoke** next to it in the Control Center; the screen goes black
   within about a second and its dot turns orange. "Forget this screen" in setup removes the key from the
   Apple TV itself.

The dot in the corner: green connected, red no connection, orange key refused (pair again).

Serving the stage display on the venue network (rather than on the Jetson only) needs the owner's approval
(`--bind` with `--allow-lan`).

## Network
Use a wired Ethernet connection for the Apple TV if you can. Over Wi-Fi a picture can take longer to arrive;
the console's endpoint health shows each screen's delay.

## Acceptance (physical, not yet run)
The software acknowledgement is not proof the picture was on the glass. A screen is accepted by the physical
measurement in `docs/design/PERFORMER_DISPLAY_PROTOCOL.md`.
