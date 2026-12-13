# Performer display: protocol and endpoints

Status: **offline candidate** (branch `claude/platform-phase1`). Nothing here is installed on the Jetson or
served on the venue network. Serving the display beyond the Jetson itself needs the owner's approval.

## Purpose
The performer sees the same picture as the broadcast panel without turning round. The Jetson stays the only
production director and encoder; the stage screen is a **replaceable peripheral**. The Apple TV is today's
screen, not a dependency: the server knows only "endpoints" that speak this protocol.

## Architecture
```
program runtime (single writer, state.json) ──► StageFeed (display_server.py, on the Jetson)
                                                   │  resolves the PERFORMER surface on each change
                                                   │  renders one JPEG (same panel as the broadcast)
                                                   ▼
                       HTTP: /hello  /events (server-sent)  /p/<token>.jpg  /ack  /health (local)
                                                   │
             ┌─────────────────────────┬──────────┴─────────────┬───────────────────────────┐
        tvOS app (Box2 Stage)    Linux HDMI kiosk          browser page (/)          future endpoints
        clients/tvos/Box2Stage   display_client.py         stage/index.html
```
The program clock says what **should** be on screen. Only the acknowledgement says a screen took the picture,
and only the physical measurement below says it was visible, and when.

## Protocol, version 1
All requests carry the endpoint's key in the `X-Display-Key` header. (The browser page uses `?k=` because an
`EventSource` cannot set headers; native clients never put the key in a URL.) Every response is `no-store`.

| Request | Answer |
|---|---|
| `GET /hello` | `{"protocol": 1, "endpoint": NAME, "heartbeat_s": 1.0, "blank_after_s": 3.0, "size": [W, H]}` |
| `GET /events` | server-sent events. `view`: `{"v", "visible", "src", "seq", "state_updated", "published"}`; `beat` every second when nothing changed |
| `GET /p/<token>.jpg` | the current picture. The token changes with every picture; an old or guessed one is 404 |
| `POST /ack` `{"v": N}` | 204. Records that this endpoint has the picture of version N on screen |
| `GET /health` | per-endpoint status for the console. **This machine only** (403 from the network) |

A client must:
1. call `/hello` first and show nothing if `protocol` is not 1;
2. show only the picture it was sent: no titles, notes, next item or status text (a small connection dot is
   allowed);
3. go **black** when a view says not visible, when nothing arrives for `blank_after_s`, when the stream ends or
   fails, when a picture cannot be fetched or decoded, and when its key is refused (403);
4. ignore a view older than the one on screen, and reset that counter on each new connection (a restarted
   server counts from 1);
5. acknowledge only after the picture is handed to the display;
6. reconnect after 0.5, 1, 2, 4, then every 5 seconds; a refused key waits 5 seconds and stays black.

The reference client `tools/programming/display_client.py` implements exactly this, and CI runs it against the
real server: show and acknowledge, authority loss, revocation mid-stream, server stop and restart, wrong
protocol, a quiet stream, two screens at once (`tests/test_display_client.py`). The tvOS source is checked for
the fixed rules by `tests/test_tvos_source.py`; it has not been compiled.

## Endpoints and keys
Each screen is a named endpoint with its own key in `display_endpoints.json` (mode 600, in the programming root).
The Phase I `display.key` still works as the endpoint `default`.

```bash
python3 -m tools.programming.display_server endpoint add stage-tv --kind tvos      # prints the key once
python3 -m tools.programming.display_server endpoint list                          # names and kinds only
python3 -m tools.programming.display_server endpoint revoke stage-tv               # refused from now on
```
Revocation takes effect without a restart: new requests get 403 and an open event stream ends within about
one second (the screen then goes black).

## Choice of screen
| Option | Mac or phone at show time | Delay (expected) | Blanking | Cost and effort | Recommendation |
|---|---|---|---|---|---|
| **Native tvOS app** on the existing Apple TV, direct to the Jetson | none | network plus one frame; to be measured | the app enforces the rules above | Xcode once; free signing lasts 7 days, a paid account a year | **Recommended** for the Apple TV |
| **Linux HDMI kiosk** (any small Linux computer, `display_client.py`) | none | as above | the client enforces the rules | a spare small computer and an HDMI cable | Most dependable; no app signing |
| Browser page on a smart TV or tablet | the device itself | browser-dependent | the page enforces the rules | none | Fallback and tests |
| AirPlay picture push from the Jetson (pyatv) | none | several seconds reported for mirroring; photo push unmeasured | **no guarantee**: the Apple TV keeps the last picture if the Jetson stops | pairing; Apple can change the protocol | Not recommended |
| AirPlay mirroring from a Mac or iPad | needed | about 1 s or more reported | depends on the sender | ties up a device | Not recommended (the Mac stays free) |

## Measurement and acceptance (physical; not yet run)
Software figures: the server records, per endpoint, the time from the program's state change to the screen's
acknowledgement (`/health`, `feed.latency(endpoint=...)`). On loopback in CI the browser path measured a
median of 64 ms. These are not acceptance.

Physical procedure (with the synthetic test deck only, outside the protected window, owner-run):
1. Load the synthetic package (large card numbers) and connect the stage screen.
2. Film the stage screen and a monitor showing the Jetson's local program output **in the same shot** with a
   phone at 120 or 240 frames per second.
3. Step through 30 cards with the console. For each, count frames from the program change on the monitor to the
   change on the stage screen.
4. Separately, compare the broadcast recording with the stage screen as already defined in Issue #18.

Targets (Issue #18, unchanged): stage display p95 ≤ 1.0 s, worst ≤ 2.0 s from the command; encoder composition
p95 ≤ 0.5 s, worst ≤ 1.0 s; Twitch delivery is measured, not gated. Blanking (Phase I criterion, unchanged):
after authority is withdrawn the server publishes black within 0.1 s, and the screen is black after its own
measured delay, in 10 of 10 trials. A revoked key and a stopped server each leave the screen black within
`blank_after_s` (3 s) at most.

## Rollback
Stop `display_server.py`; delete `display_endpoints.json` to retire every key; remove the app from the Apple TV
(or "Forget this screen"). Nothing else on the Jetson changes.
