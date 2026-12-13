# Stage events: occupancy, microphone, timer, spotlight, overtime, camera, voice, display, audience

Status: **offline candidate** on branch `claude/studio-phase3`. Nothing here is installed, wired into the
broadcast or connected to a light, a siren or a camera. Production is unchanged.

Code: `tools/stage_events/` (`actuators.py`, `director.py`, `hub.py`, `__main__.py`), tests in
`tools/stage_events/tests/`.

## 1. What it implements

Two owner decisions, unchanged:

- **Dec 7 (Issue #11):** "The room operates like a comedy club; the stream operates like a television station.
  Enforcement stays in the room; entertainment continues on the stream."
- **Dec 12, stage occupancy:** "If I'm on stage, pick it up. If I'm off stage, mute it." Occupancy decides
  microphone eligibility within the existing authority; face tracking decides framing only; speech never
  establishes occupancy; stale evidence fails closed.

| Part | Where | Rule |
|---|---|---|
| Physical occupancy | `OccupancyGate` (existing candidate, `tools/occupancy_integration`) | body evidence on the calibrated floor is the only presence input |
| Microphone eligibility | `StageHub.mic` | the gate's decision (kernel authority, provenance, occupancy), and closed while the director holds the stage isolated after an overtime cut; it can only narrow |
| Performance timer | `StageDirector` | starts on a confirmed entry after the host authorizes a set, or by the host's start; unknown occupancy never starts it |
| Stage spotlight | `StageDirector` | on for the whole authorized set, off at expiry; never on longer than the allotted time plus 5 minutes; switched off by the watchdog if the director stops stepping for 3 s |
| Overtime | `StageDirector` | 60 s grace after expiry whatever the booking length; then cut, isolate, verify; only then one bounded alarm and the standby preset |
| Camera composition | `StageHub.composition` | a hint from the set's phase (`performer`, `stage_wide`, `house`); the existing tracker still frames, and framing never touches the microphone |
| Spoken commands | `StageHub.voice_decide` | the existing `VoiceGate`, fed the hub's own occupancy (the utterance's claim is ignored) and refused during the isolation; voice has no stage commands at all |
| Performer display | director `display` events | `timer`, `wrap`, `clear` cues for the stage screen, never on the broadcast |
| Audience | `StageHub.audience` | signals only; an extension request is queued for the host and changes nothing |

## 2. One set

```
IDLE --host authorizes--> AUTHORIZED --confirmed entry (or host start)--> PERFORMING
PERFORMING --allotted time ends--> GRACE: spotlight off, "wrap" cue, 60 s
GRACE --performer leaves--> IDLE: no alarm, back to house programming
GRACE --60 s pass--> CUT: 1. cut the program to house programming
                          2. isolate the stage microphone
                          3. verify both
                          4. only if verified, the stage is public and occupancy is confirmed:
                             one bounded alarm (0.5-5 s, default 3 s), then the calibrated standby preset
CUT --stage confirmed clear--> IDLE: alarm stopped, isolation released
```

- **Isolation not confirmed:** the director asks for a neutral output (public delivery stopped) once, retries the
  check at most once a second, and holds the alarm and the preset move until isolation is confirmed.
- **Unknown occupancy:** never an alarm, a preset move or a timer start. A fresh confirmed entry is needed.
- **Leaving during the set:** a step off the stage shorter than `exit_s` (default 45 s) keeps the set; longer
  ends it, counted to the moment they left.
- **Host and owner win:** only they authorize, start, extend (0.5 to 30 minutes, one-hour limit per set), stop,
  cancel, silence or reset a device. No automatic extension; a waiting comedian changes nothing. Audience,
  chat, voice, performers and program cues are refused.
- **Stop during the cut** silences the alarm; the program stays on house programming and the microphone stays
  isolated until the stage is clear.
- **Silence** prevents the alarm for that set; the camera still goes to standby.
- **Revocation** (the kernel leaves the public stage) ends a set at once: light off, display cleared, alarm
  stopped.
- **Next set:** after a set that ended with someone still on stage, a new set needs a confirmed clear stage. The
  camera returns to the stage preset when the next set is authorized.
- **Restart:** state is saved (mode 600, atomic, wall-clock deadlines). An issued alarm is never issued again;
  stale (over 20 s), future (over 5 s), repeated or out-of-order commands are refused; occupancy restarts as
  unknown; a restored cut asks for the cut and isolation again and verifies before anything else.
- **Faults:** a device that raises or does not answer within 2 s becomes unavailable until the owner resets it
  (light off, alarm and preset suppressed). A missing preset is reported, not treated as a fault. The program cut
  is not an actuator and always happens.
- **Privacy:** no event starts a recording or carries a name; the booking reference is an opaque, sanitized
  string; the hub's log (mode 600) has event names and reasons, never utterance text.

`python3 -m tools.stage_events simulate --scenario overtime|leaves|unconfirmed|unknown|extended` prints the
ordered decisions and device calls for a scripted set with fake devices.

## 3. Relationship to existing code

- **Supersedes** the timer start of the branch-only V5 stage manager (`tools/jetson/box2_stage.py`, never
  deployed), which started a set on tracked presence *and* speech. Occupancy now decides; speech is not an
  input. V5 is left unchanged (pinned folder).
- **Reuses** the occupancy policy (`tools/stage_occupancy`, unchanged), the occupancy gate and its event bus
  (`tools/occupancy_integration`, unchanged) and the voice gate (`tools/programming/voice.py`, unchanged).
- **The program router** is how the director asks the broadcast to cut and isolate and learns whether it
  happened. Its broadcast-side implementation belongs to the renderer integration (S3, gated on P1).

## 4. Hardware interfaces, without new purchases

| Interface | What exists | Evidence | Status |
|---|---|---|---|
| Preset recall (`PtzCtrl` `ToPos`) | the deployed broadcast already recalls presets this way | `box2_stream.py` at `c74ccbb`; presets 1–19 present (Dec 6 probe) | in production use; the director's standby and stage presets are owner-named, 17 and 18 refused unless named as the calibrated standby, never written |
| Camera spotlight (`SetWhiteLed`) | the stage camera's white LED | `GetWhiteLed` answered (Dec 6 probe) | write **unverified**; no light was switched |
| Camera siren (`AudioAlarmPlay`, `times` = 1) | the camera's audio alarm, if fitted | alarm settings readable (Dec 6 probe) | play **unverified**; whether this camera has a speaker is unknown |
| Jetson audio output (`aplay`) | a short two-tone, at most 5 s and 60 % of full scale | none | whether it reaches the room is unknown (`aplay -l`, read-only) |
| Jetson GPIO header | present on the board | none | needs a relay or driver to switch a light: a purchase, so **not assumed** |
| Stage screen (Apple TV app or browser) | the existing stage-screen server | offline tests | the `timer`, `wrap` and `clear` cues reach it through the existing display path |
| Twitch chat | the existing chat adapters (V6, branch-only) | offline tests | audience signals only |

## 5. Acceptance

| Item | Method | Disposition |
|---|---|---|
| Lifecycle, exact expiry, +59.9 s and +60 s, booking lengths 1–60 min | `test_director` (fake clock) | PASS (offline) |
| Order cut → isolate → verify → alarm → preset | `test_director`, `simulate` | PASS (offline) |
| Unconfirmed isolation → neutral, no alarm, retry | `test_director` | PASS (offline) |
| Unknown occupancy never alarms or starts a timer | `test_director`, `test_hub` (detector outage) | PASS (offline) |
| Exit races, extensions, host override, next-set gating | `test_director` | PASS (offline) |
| Restart: no repeated alarm, stale and repeated commands refused | `test_director` | PASS (offline) |
| Actuator fault and time-out, watchdog, bounded alarm and light | `test_director` | PASS (offline) |
| Microphone from body evidence; sitting or turned away stays open; leaving closes; isolation closes | `test_hub` with the real policy and gate | PASS (offline) |
| Voice uses the hub's occupancy, refused during isolation, no stage commands, own sound ignored | `test_hub` with the real voice gate | PASS (offline) |
| Audience extension request only queued | `test_hub` | PASS (offline) |
| Spotlight, siren and tone on the venue's hardware | physical procedure, owner present, outside the protected window | NOT RUN (needs separate authorization) |
| Broadcast confirms cut and isolation (router) | renderer integration (S3) | NOT RUN (gated on P1) |
| Occupancy on the real stage | stage walk with the calibrated floor | NOT RUN (gated) |

## 6. Rollback

Nothing is installed. To remove the candidate, delete `tools/stage_events/`; nothing else imports it.
