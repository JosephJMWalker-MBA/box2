# Stage occupancy: integration candidate (offline, not wired in)

"If I'm on stage, pick it up. If I'm off stage, mute it." This folder turns the reference policy in
`tools/stage_occupancy/policy.py` (unchanged) into the pieces the broadcast would need, without touching the
broadcast. Nothing here is installed or imported by `box2_stream.py`.

| File | What it does |
|---|---|
| `calibration.py` | The stage floor per camera state (`stage_floor.json`, mode 600): `set`, `list`, `remove`, and `overlay` to draw a calibration on a private still for checking. |
| `detector.py` | Body evidence: OpenCV's HOG person detector (CPU, no model file), an adapter for an owner-supplied SSD-style DNN model (none shipped), and a 5 Hz `Sampler` that takes frames from the render loop without blocking it. A detector failure is "no evidence", never "empty". |
| `gate.py` | `OccupancyGate`: authority AND provenance AND fresh occupancy gives `mic_target` (1.0 or 0.0, for the mixer's existing gate and release) and `captions_allowed`. Sound only raises an information alarm. Stage events go to an `EventBus` with `SetTimer`, `RecordingOffer` (offers, never records) and `OccupancyLog`. |
| `replay.py` | Replays evidence through the gate: a JSON-lines file, or a model of Dec 11 built from the sanitized records and a presence timeline you supply from the NVR review. |

Faces and framing are not inputs anywhere. Speech never opens the microphone.

## Commands
```bash
python3 -m unittest tools.occupancy_integration.tests.test_integration
python3 -m tools.occupancy_integration.calibration set stage-wide --points "0.06,0.58 0.94,0.58 0.96,0.97 0.04,0.97" --by Owner
python3 -m tools.occupancy_integration.calibration overlay stage-wide --still STILL.jpg --out CHECK.jpg
python3 -m tools.occupancy_integration.replay dec11 --presence "21:03-22:28" --miss face
```

## What the Dec 11 model shows (a model, not a measurement)
Box 2 recorded neither physical presence nor body detections that night. With presence 21:03 to 22:28 assumed
and the sanitized tracker and microphone records:

| Detector misses assumed | Closed while on stage | Gap 21:10:24 (398 s) | Gap 21:48:19 (66 s) | Gap 22:19:32 (44 s) |
|---|---|---|---|---|
| never | 0.6 s (the entry bound) | 0 s | 0 s | 0 s |
| whenever the face tracker had lost the face | 454 s in 5 episodes | 389 s | 58 s | 5 s |
| also while the tracker was holding | 581 s in 23 episodes | 394 s | 66 s | 21 s |

So the occupancy gate removes those gaps **only if the body detector keeps seeing the performer when the face
tracker does not**. That is a physical question: it depends on a calibrated camera state that keeps the stage
floor in view (design §3) and on the detector's reliability for sitting, kneeling and backs. The acceptance
below decides it.

## Cost (this development machine, x86, 4 cores; Jetson NOT RUN)
- HOG at 640×360: median 14 ms, worst 23 ms per detection. At 5 Hz that is under 10 % of one core here.
- The render loop pays only the resize when a frame is taken (1080p to 640 wide: median 0.6 ms), 5 times a second.
- The Jetson's figures, with P1 fixed first, decide between HOG and a GPU DNN detector.

## Acceptance (physical, later; owner-approved, outside the show window)
The scripted stage walk in `docs/design/STAGE_OCCUPANCY.md` §6, with the NVR recording as the reference:
entry and exit at each edge; 5 minutes each of sitting, kneeling, reading and back turned with no mute;
off-stage talk at three distances never on air; a declared camera move; a camera-feed stall failing closed.
Plus: the detector's cost on the Jetson with P1's frame-clock criteria unchanged.

## Integration plan (gated)
`box2_stream.py` is not changed here. When approved, as its own install track after P1 acceptance:
1. the render loop calls `Sampler.offer(frame)`;
2. the mixer's `target_mic_gate` takes `OccupancyGate.mic_target(now)` instead of the framing test, and the
   caption feed takes `captions_allowed(now)`; the mixer's attack and release stay;
3. the console shows `OccupancyGate.status(now)` and the speech alarms.

Rollback: the same guarded checkpoint procedure as P1; until then, deleting this folder changes nothing.
