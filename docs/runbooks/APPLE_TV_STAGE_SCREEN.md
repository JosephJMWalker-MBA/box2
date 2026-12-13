# Apple TV stage screen: build, install, network, pairing and physical acceptance

Status: **candidate, not built or installed.** The app's protocol code is compiled and tested in CI (Linux,
`swift-core` job), and its model code is type-checked there. The app itself has never been compiled with Xcode
or run on an Apple TV: that needs your Mac. Every step below is yours to run, outside 8:30 PM to 2:30 AM.

The Apple TV is the wireless stage display. The Jetson stays the director and encoder: the app only shows the
picture the Jetson's stage-screen server sends, and goes black whenever it should. The Mac is needed once, to
install the app, and not afterwards.

| Part | What it needs | Changes |
|---|---|---|
| A. Build on the Mac | Xcode, XcodeGen, this repository | nothing outside `clients/tvos/Box2Stage` |
| B. Install on the Apple TV | your Apple ID in Xcode, the Apple TV paired with Xcode | adds one app to the Apple TV |
| C. Network | **your approval**: the stage-screen server listens on the venue network | the Jetson accepts connections on one port |
| D. Pairing | the Control Center | one key in the Apple TV's Keychain and in `display_endpoints.json` |
| E. Acceptance | the synthetic test deck, a phone camera at 120 or 240 fps | nothing (measurement only) |

## A. Build on the Mac (reproducible)

What you need:
- macOS with **Xcode 15 or later** (Xcode 16 recommended), opened once so it finishes its setup.
- The **tvOS platform** in Xcode (Xcode → Settings → Components → tvOS), or `xcodebuild -downloadPlatform tvOS`.
- **XcodeGen**: `brew install xcodegen`. It turns `project.yml` into the Xcode project, so the project is never
  edited by hand and two Macs build the same thing.
- Your **Apple team ID** (Xcode → Settings → Accounts → your account → Team; a free Apple ID works, see B5) and a
  **bundle identifier** of your own, for example `com.yourname.box2stage`.

A1. Get the code on the Mac (any folder; the branch with the tvOS app):

```bash
git clone --branch claude/studio-phase3 https://github.com/JosephJMWalker-MBA/box2.git box2-tvos
```

```bash
cd box2-tvos/clients/tvos/Box2Stage
```

A2. Run the whole build. Replace the team ID and bundle identifier with yours:

```bash
./mac_build.sh all ABCDE12345 com.yourname.box2stage
```

It runs three steps and stops at the first failure with the reason:
1. `check`: Xcode version, the tvOS SDK, XcodeGen, then the protocol package's tests (`swift test`, the same
   tests CI runs on Linux).
2. `project`: writes `Box2Stage/Local.xcconfig` (your team and bundle identifier; git ignores it) and generates
   `Box2Stage.xcodeproj`.
3. `build`: compiles the app for the tvOS simulator, unsigned. This proves the app compiles before anything
   touches the Apple TV. The log is `build/xcodebuild.log`.

**PASS:** the last line is `PASS: ready to install from Xcode (runbook step B4)`. Record the `source revision`
line it prints. **FAIL:** send me the lines the script printed and `build/xcodebuild.log`. Never send
`Local.xcconfig`'s team ID in a public place.

## B. Install on the Apple TV

B1. On the Apple TV: **Settings → Remotes and Devices → Remote App and Devices**. Leave that screen open.

B2. On the Mac, in Xcode: **Window → Devices and Simulators**. The Apple TV appears under "Discovered"; choose
**Pair** and type the code the TV shows. The Mac and the Apple TV must be on the same network for this step only.
If the Apple TV asks to turn on Developer Mode, follow its prompt.

B3. Open the project:

```bash
open Box2Stage.xcodeproj
```

B4. In Xcode, choose the scheme **Box2Stage** and the Apple TV as the run destination, then **Product → Run**
(⌘R). The first time, Xcode registers the Apple TV with your team and may ask you to confirm signing. The app
opens on the TV with a setup screen.

B5. Signing lifetime: with a **free Apple ID** the app stops opening after **7 days** and must be installed again
(repeat B3 and B4). A **paid Apple Developer account** lasts a year, or the app can be distributed to the TV
through TestFlight. Xcode may warn that there is no app icon; for a private install that is fine.

## C. Network (needs your approval before anything changes)

The Apple TV connects to the Jetson's stage-screen server (`tools/programming/display_server.py`, port 8766).
Today that server listens only on the Jetson itself (127.0.0.1), so the Apple TV cannot reach it. Making it
reachable changes the venue network, which this runbook does **not** do by itself. Decide first:

| Requirement | Why |
|---|---|
| Apple TV and Jetson on the **same network segment**, no client or AP isolation between them | the app connects straight to the Jetson's address |
| **Wired Ethernet** for the Apple TV if possible | Wi-Fi adds delay and drop-outs; the console shows each screen's delay |
| **Fixed addresses** (DHCP reservations) for the Jetson and the Apple TV | the app stores the server address; a firewall rule names the Apple TV |
| Only **TCP 8766** from the **Apple TV's address** to the Jetson | nothing else needs to reach the stage-screen server |
| Plain HTTP on the local network | the app allows local-network HTTP only (`NSAllowsLocalNetworking`); the key travels in a request header |

What the key can do: view the current stage picture and acknowledge it. It cannot change the show, the broadcast
or anything else. Because it travels unencrypted on the local network, keep the Apple TV on a wired, private
segment, and revoke the key (D4) if the TV is lost or replaced.

Once you approve, on the Jetson, outside 8:30 PM to 2:30 AM. The addresses below are examples: use the
Jetson's own LAN address.

```bash
python3 -m tools.programming.display_server --bind 192.168.1.20 --allow-lan
```

If the Jetson runs `ufw`, allow only the Apple TV (replace both addresses):

```bash
sudo ufw allow from 192.168.1.30 to 192.168.1.20 port 8766 proto tcp
```

To undo C: stop the server (Ctrl-C), and remove the rule with `sudo ufw delete allow from 192.168.1.30 to
192.168.1.20 port 8766 proto tcp`. The broadcast does not depend on the stage screen: stopping it only blanks the
TV.

## D. Pairing (no key to type)

D1. In the Control Center, **Stage screens → Open pairing for 10 minutes**.

D2. On the Apple TV, in Box2 Stage, enter the server address (`http://192.168.1.20:8766`, the Jetson's address)
and choose **Pair with the Control Center**. The TV shows a six-digit code in large type. If the Apple TV asks to
allow local network access, allow it.

D3. In the Control Center, type the code, name the screen (for example `stage-tv`), choose **tvos** and press
**Pair this screen**. The TV collects its key by itself within 2 minutes and keeps it in its Keychain, on this
device only. The code is never listed in the Control Center, so only a code read off the TV can be approved.

D4. To retire or replace the TV, press **Revoke** next to it. The TV goes black and its corner dot turns orange.
"Forget this screen" in the app's setup removes the key from the TV itself.

Setup on the TV opens only with **two presses of Play/Pause within 2 seconds**; one press does nothing. The
corner dot is green when connected, red with no connection and orange when the key is refused.

## E. Physical acceptance (owner-run; all NOT RUN today)

Use the **synthetic test deck** only (large card numbers, no show content), outside 8:30 PM to 2:30 AM, with the
broadcast in standby or private rehearsal. Record each result as PASS or FAIL with the date and the app's
`source revision` from A2.

| # | Test | How | PASS when |
|---|---|---|---|
| E1 | Build | A2 | the script ends with `PASS` |
| E2 | Install and launch | B4 | the app opens full screen on black with the setup screen |
| E3 | Pairing | D1–D3 | the TV shows a code; after approval the dot turns green within 2 minutes |
| E4 | Picture | arm the synthetic deck and show card 1 | the TV shows card 1, scaled to fit, on black, with no titles, notes or text added |
| E5 | Delay | film the TV and a monitor showing the Jetson's program output **in one shot** at 120 or 240 fps; step through 30 cards; count frames from the monitor's change to the TV's | p95 ≤ 1.0 s and worst ≤ 2.0 s (Issue #18; the Control Center's software figure is not acceptance) |
| E6 | Hide | hide the picture from the console, 10 times | the TV is black after each hide, 10 of 10 |
| E7 | Authority lost | switch to private, 10 times | the TV is black within its measured delay, 10 of 10 |
| E8 | Server stopped | stop the stage-screen server | black within 3 s; the dot turns red |
| E9 | Network lost | unplug the Apple TV's network cable (or turn off its Wi-Fi) | black within 3 s; when restored, it reconnects by itself and shows the current picture |
| E10 | Revoked | D4 | black within 3 s; the dot turns orange; the key is refused after a restart of the app |
| E11 | Restart | unplug the Apple TV's power, plug it back, open the app | it reconnects with its stored key without setup |
| E12 | Setup guard | press Play/Pause once, then twice within 2 seconds | once: nothing; twice: setup opens |
| E13 | Concealment | arm a deck with a blind segment and do not start it | the TV stays black; nothing from that segment appears before it is shown |
| E14 | Not on air | look at the broadcast during E4–E13 | the TV's pictures and the setup screen never appear on the broadcast except where the TV is in the stage camera's shot (keep it out of shot, or treat that as on air) |

The Apple TV is accepted only when E1–E14 pass. E5 and E7 also count toward Issue #18's stage-display target.

## F. Removal

Remove the app from the Apple TV (highlight it, press and hold the touch surface or Select, choose Delete), revoke
its key (D4), and undo C. Nothing else on the Jetson changes, and the broadcast never depends on the screen.

## G. When something goes wrong

| Symptom | Check |
|---|---|
| `mac_build.sh` says the tvOS platform is missing | Xcode → Settings → Components → tvOS |
| Xcode cannot find the Apple TV | both on the same network; B1 screen open on the TV; restart Xcode |
| "Untrusted developer" or the app stops opening after a week | free Apple ID signing expired: repeat B3–B4 |
| Dot red | server not reachable: C, the address typed in D2, a firewall |
| Dot orange | key refused: pair again (D1–D3) |
| Picture late or freezing | use Ethernet; check the screen's delay on Stage screens |
