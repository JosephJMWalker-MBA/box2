# BOX 2 operating modes (M2)

The stream service always runs in exactly **one** operating mode. The mode decides, separately,
what the service may acquire and put on air. Anything a mode does not grant is not opened at all;
it is not opened and then hidden.

Commands run on the Jetson: `~/box2-stream/box2_stream.py <command>` (shown below as
`box2-stream <command>`). Each takes effect within half a second, without dropping the stream,
and is recorded in `~/box2-stream/audit.jsonl`.

## The five modes

| Mode | When | On air | Room camera | Room microphone | Face tracking | Captions (speech recognition) | Parking-lot camera |
|---|---|---|---|---|---|---|---|
| **PUBLIC STAGE** | nightly window (owner's standing authorization), or `stage` / `showtime` | stage camera, stage mic, overlays | yes | yes | yes | if enabled in config | yes |
| **PUBLIC REHEARSAL** | `rehearse [minutes]`, until it expires | same as public stage, music quiet | yes | yes | yes | if enabled | yes |
| **STANDBY** | outside the nightly window, or `standby` / `privacy` / `brb` | wall sign (preset 17), music, ticker, countdown | yes (framed on the wall sign) | **no** (unless `mute_mic_in_privacy` is `false`) | no | no | yes |
| **PRIVATE** | `private` (never ends on a timer) | synthetic BOX 2 card, music, ticker, countdown | **no** | **no** | no | no | yes (owner decision; `exterior_camera.in_private` can turn it off) |
| **OFF** | `off` | nothing (stream stopped) | no | no | no | no | no |

The SSD ring buffer records the broadcast picture (what is on air) in every mode except OFF, so in
PRIVATE it holds no room picture or sound.

## Commands

```bash
box2-stream auto
```
Follow the schedule: public stage inside the nightly window, standby otherwise.

```bash
box2-stream private
```
Stop acquiring the room camera and microphone now. Music, ticker, countdown and the parking-lot
picture stay on air. **The service does not control the NVR**: if the NVR, a camera's SD card or a
cloud plan records the room by itself, it keeps doing so. Check that, then record it:
```bash
box2-stream nvr-ack
```

```bash
box2-stream standby
```
House programming; the room camera stays on, pointed at the wall sign.

```bash
box2-stream stage
```
Public stage now, until `auto`. `showtime` does the same and turns music on.

```bash
box2-stream rehearse 30
```
**Public** rehearsal for 30 minutes: the stage camera and microphone are on air to Twitch.
(A private rehearsal that records a set and produces a transcript without going on air is milestone
M5.)

```bash
box2-stream mode
```
Shows the current mode, what is allowed, the next live window and whether the NVR check was
acknowledged.

```bash
box2-stream audit 20
```
The last 20 audit entries (mode and authority changes, operator commands, director arm/disarm).

### Two people on stage

When two or more people are framed, the Stage Director holds a wide shot and the status shows
`operator_action`. It no longer picks the largest face by itself. Choose:
```bash
box2-stream select left
```
`largest`, `left`, `right` or `center`. A choice applies once, to the next ambiguous moment within two
minutes. (Setting `"operator_confirmation_required": false` restores automatic largest-face picking; it
is then listed as a privacy-weakening setting.)

## Schedule

`config.json`:
```json
"show_schedule": {
  "timezone": "America/New_York",
  "start": "21:00",
  "end": "02:00",
  "weekdays": ["sun", "mon", "tue", "wed", "thu", "fri", "sat"],
  "exceptions": {"2026-12-16": "off", "2026-12-18": "off"}
},
"nightly_live_stage": {"enabled": true}
```
- Times are New York wall-clock times. A window that starts on a date belongs to that date's
  weekday and exception, also after midnight.
- Daylight-saving changes are handled: on the spring-forward night the window is 5 real hours
  (ends 02:00 EDT), on the fall-back night 6 real hours (ends at the first 02:00).
- `weekdays` lists the nights the window starts. Production runs every night (owner decision
  2026-12-05). Remove `tue` to keep Tuesdays for outside performances. Date `exceptions` switch
  single nights `"off"` (or `"on"`): the example frees Wednesday 16 and Friday 18 December 2026 for
  outside gigs.
- `"nightly_live_stage": {"enabled": false}` withdraws the standing authorization: the stage then
  goes public only by `stage`, `showtime` or `rehearse`.

Schedule and privacy settings are read when the service starts (`systemctl --user restart
box2-stream.service`, which needs the owner's authorization on production). They are **no longer**
changed by editing `ticker.json`; `preflight` warns if `ticker.json` still contains the old keys.

## Privacy-weakening settings

Each of these relaxes a default protection. `preflight` lists them, and the service records them in the
audit log at every start:

| Setting | Effect |
|---|---|
| `"mute_mic_in_privacy": false` | room microphone acquired in standby |
| `"gate_mic_offstage": false` | room microphone on air during the live stage even with nobody framed |
| `"offstage_mic_scale": > 0` | room microphone partly on air with nobody framed |
| `"operator_confirmation_required": false` | largest face auto-selected when two people are framed |

## What changed from the previous behaviour

- The Stage Director is armed only for the authorized interval (the nightly window or an operator
  command), not with a perpetual seven-day synthetic consent.
- Standby no longer opens the room microphone by default (it used to open it and mute it).
- `private` is new. It is stricter than standby: the room camera is not opened at all.
- `private` is stored in `state.json` as `"view": "privacy"` plus `"private": true`. If the service is ever
  rolled back to the previous version, that version reads it as standby, never as the live stage.
- `ticker.json` can no longer change microphone privacy while running.
- `live_captions_enabled: false` in `config.json` now really turns speech recognition off.
- The raw passthrough mode (`"stream_mode": "passthrough"`), which bypasses every privacy control,
  runs only in a public mode.
- Every mode change, authority change and operator command is written to `audit.jsonl`.
