# Stage occupancy: the stage as the microphone boundary (design; not deployed)

> "If I'm on stage, pick it up. If I'm off stage, mute it. That makes the stage more than just a plank on the ground." (owner, Dec 12, 2026)

Status: design and offline reference policy only (`tools/stage_occupancy/`, 25 acceptance tests). Nothing here is wired into the broadcast. Integration waits for P1 physical acceptance and needs separate approval. Production stays on `ab97b31`.

## 1. Rules

| # | Rule | Where it is enforced in the reference |
|---|---|---|
| O1 | Stage occupancy decides whether the stage microphone may be heard, but only inside what the existing authority kernel already allows: a public stage mode (`public_stage`, `public_rehearsal`), room audio authorized, microphone provenance verified. | `mic_eligible`: every condition must hold, so occupancy narrows and never widens |
| O2 | Faces and tracking decide camera composition only. They are not inputs to occupancy. | `Observation` holds body boxes only (no face, track or framing field; tested) |
| O3 | Turning away, reading, sitting, kneeling or a lost face does not mute a performer whose body is still on the stage floor. | the footpoint (bottom centre of the body box) decides; a short detector miss (under 2 s) is tolerated |
| O4 | Leaving the stage mutes the microphone. | footpoint off the floor for 0.5 s, or no body at all for 2 s → `vacant` |
| O5 | Speech never establishes occupancy and never authorizes broadcasting. | no public input accepts sound (tested by signature); a minute of off-stage talk never opens the microphone (tested) |
| O6 | Stale or missing evidence, an uncalibrated camera state, private mode and a provenance failure all fail closed. | `unknown` after 1 s without usable evidence; an uncalibrated view is no evidence; mode and provenance are checked first |
| O7 | Occupancy is an event source (lighting, timers, session controls, program cues) that grants nothing: no authority, consent or recording state. | `OccupancyEvent` has five fields: kind, t, state, previous, reason. Subscribers cannot change the policy, and a failing subscriber cannot stop it (tested) |

## 2. What the deployed code (`ab97b31`) has, evaluated against these rules

- **The microphone gate follows framing, not the stage.**
  - The gate target is `is_onstage = _is_performer_framed`: the tracker is tracking or holding, or the shot is zoomed.
  - Losing the face therefore closes the gate after the holds: `loss_hold_seconds` is 14 s, and the torso hold lasts up to 90 s.
  - Reacquiring needs 4 face hits within 1.2 s.
  - This is the opposite of O2/O3. During the Dec 11 caption gaps, the code allows exactly this cause; `gaps.md` in the uploaded capture decides whether it happened.
- **The "stage polygon" is not the stage.**
  - It is a rectangle in image coordinates (x 12–515, y 20–315 at 640×360), nearly the whole picture, tested against the face box centre.
  - It moves with the camera. With optical zoom past position 8, the right-wall exclusion is switched off, and anything in the close-up counts as on stage.
  - `floor_cutoff_y` rejects detections low in the picture (floor objects, pets). It doesn't mark the stage floor's edge.
- **The body evidence depends on a face.**
  - The torso hold compares a box under the last face anchor with an empty-stage reference, and only while locked.
  - The reference keeps learning (2 % per frame) whenever no face candidate is present and the tracker is not locked. A performer seated with no detected face can fade into the background.
- **No calibrated floor geometry exists.** Calibration today means PTZ presets (17 standby, 18 stage; preserved, never rewritten).

**Conclusion:** none of the existing pieces can serve as occupancy evidence as they are. The geometry and the learning rule need changing; the hardware does not, yet.

## 3. Evidence for occupancy, in order (no new hardware first)

1. **A floor polygon measured in a fixed camera state.**
   - **How it's calibrated:** the stage floor's edge is marked once, as four or more points on a still from that camera state. The still is private, analysed offline and never committed.
   - **Requirement:** occupancy evidence must come from a camera state whose geometry does not move. Choose one, by evidence:
     - **a. Calibrated wide view, digital composition.** The stage camera stays at a calibrated wide state during sets, and shots are composed by cropping (`enable_live_optical_shot_moves: false`).
       - **Needs:** the NVR main stream's resolution. At 4K, a medium-shot crop is still sharp; at 1080p or below it is soft. The capture's config section shows it.
       - **Cost:** it gives up optical close-ups during sets.
     - **b. One calibration per preset used during sets.** Optical moves are allowed only between calibrated presets. Each move is a *declared* transition: occupancy holds at most 3 s, then fails closed. Continuous zoom between presets is not allowed during sets.
     - **c. An existing second NVR channel** with a fixed view of the stage.
       - **Use:** in-memory analysis only, under the same authority as stage-camera analysis. It is never broadcast or recorded (AGENTS.md rule 4).
       - **Needs:** first, whether such a channel exists and what else it sees.
2. **A body detector, so faces are never needed.**
   - **Background model:** cheap, but it must learn only after a confirmed vacancy. It freezes while occupied or unknown, unlike today's model.
   - **HOG person detector:** CPU only, weak for sitting and kneeling.
   - **A DNN person detector on the Orin GPU:** best for sitting, kneeling and backs. It needs a model with a suitable licence, a verified GPU path in the installed OpenCV, and its cost measured *after* P1 is fixed.
   - Run at 5 Hz, it is enough for the entry and exit bounds below.
3. **Additional hardware, only if 1–2 fail measured acceptance:** a fixed wide camera, a presence sensor (mmWave) or a pressure mat at the stage edge.

## 4. The policy (reference: `tools/stage_occupancy/policy.py`)

States: `occupied`, `vacant`, `unknown` (the start state). Only a fresh `occupied` lets the microphone be heard.

| Timing | Proposal | Meaning |
|---|---|---|
| `enter_s` | 0.5 s | a footpoint must be on the floor this long before the stage counts as occupied (a crossing does not open the microphone) |
| `exit_outside_s` | 0.5 s | a body seen only off the floor this long: the performer left |
| `exit_empty_s` | 2.0 s | no body seen at all this long: the stage is empty (tolerates short detector misses while kneeling or behind a stool) |
| `stale_s` | 1.0 s | no usable evidence this long: `unknown`, which fails closed |
| `transition_hold_s` | 3.0 s | a camera move the director *declared* may hold `occupied` this long, no longer; a move never creates occupancy |

Leaving the stage mutes within `exit_outside_s` plus two detector intervals (0.9 s at 5 Hz), plus the mixer's existing release (0.65 s). Today a lost face keeps the microphone open for up to 14 s, so this is far stricter. All five timings are proposals to be measured on the stage.

**A second person on the stage floor keeps it occupied.** The stage is the boundary, so anyone standing on it is picked up. Composition can still choose whom to frame; that stays an operator decision (`box2-stream select`).

**Microphone eligibility.** Every one of these must hold:
- mode is `public_stage` or `public_rehearsal`;
- the kernel allows room audio;
- microphone provenance is verified;
- occupancy is a fresh `occupied`.

Private modes always mute. Standby and off never become eligible through occupancy. The existing legacy standby setting is unaffected.

**Captions** follow microphone eligibility, as they follow the gate today.

## 5. Events for other parts of the venue

`stage_entered`, `stage_left` and `occupancy_unknown`, each with time, state, previous state and a plain reason.

Each consumer decides only its own effect:
- **Lighting:** the stage wash on entry.
- **Set timer:** starts on entry, pauses on `unknown`.
- **Program cues:** for example, an engine segment arming on entry.
- **Session controls:** may *offer* to record. An event never starts a recording, because archival recording stays a separate consent (AGENTS.md rule 4).

A consumer that fails or misbehaves cannot change or stop the policy.

## 6. Acceptance

**Offline (done; `python3 -m unittest tools.stage_occupancy.tests.test_policy`, 25 tests):**
- entry hysteresis; a brief crossing doesn't open;
- the footpoint, not the box centre, decides; low confidence is not presence;
- a minute of turning away, reading, sitting and kneeling stays open with no events;
- a 1.6 s detector miss stays open;
- walking off the floor and leaving the picture each mute within their bound;
- re-entry needs the entry time;
- stale evidence → `unknown`; an uncalibrated view is no evidence, and an undeclared switch to one goes `unknown` after 1 s;
- a declared move holds at most 3 s and cannot create occupancy;
- private, private-rehearsal, standby, off, unauthorized audio and unverified provenance all mute;
- the API takes no sound input; off-stage talk never opens the microphone;
- 150 random sequences: eligibility never exceeds authority, and never comes without fresh or held evidence;
- events grant nothing; a subscriber fails or meddles without effect;
- the module imports nothing that could act.

**Physical (later, after P1 acceptance, owner-approved, outside the show window):** a scripted stage walk with the NVR recording as the reference:
- entry and exit latency at each edge of the stage;
- 5 minutes each of sitting, kneeling, reading and back turned, with no mute;
- off-stage talk at three distances, never audible on the broadcast;
- a declared camera move;
- a camera-feed stall, which must fail closed.

Strict criteria: no in-set mute while on the floor, and no off-stage audio on air.

## 7. Integration (gated, later)

- **What the policy replaces:** it becomes the input to the existing mixer gate (`target_mic_gate`) and to the caption gate, replacing framing.
- **What stays:** the mixer's attack and release, the authority kernel and the provenance check are unchanged.
- **Console and status:** show the occupancy state and its reason. An alarm "speech while the stage is vacant or unknown" is information only.
- **Install:** the same guarded checkpoint procedure as P1, as its own track.
