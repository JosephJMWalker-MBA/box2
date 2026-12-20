"""Synthetic #27 counterexample. Run with python3 -m tools.stage_events.tests.framing_replay.

Real tracker, crop and shot decisions. Models only the c74ccbb renderer glue,
not Haar, physical optics, the sound card or the production service. No files.
"""
import json
from math import exp

from stage_director.cinematography import ShotDirector, ShotVocabularyConfig
from stage_director.framing import FramingConfig, FramingEngine
from stage_director.geometry import BoundingBox, StagePolygon
from stage_director.tracking import PerformerTracker


def replay(*, optical=True, background=32, shirt=96, profile=False):
    # c74ccbb box2_stream.py:3503-3575, on the detector's 640 x 360 canvas.
    tracker = PerformerTracker(
        StagePolygon([(12, 20), (515, 20), (515, 315), (12, 315)]),
        loss_hold_seconds=14, acquisition_confirm_frames=4, base_match_radius_px=95,
        max_performer_speed_px_s=260, max_performer_y=315,
        require_confirmation_after_loss=False, allow_proximity_reacquisition=True)
    tracker.enable()
    crop = FramingEngine(FramingConfig(
        canvas_width=640, canvas_height=360, max_zoom=2.25, target_face_fraction=.25,
        headroom_fraction=.55, deadzone_x_px=18, deadzone_y_px=15, deadzone_zoom_px=58,
        smoothing_tau=.85, max_pan_speed_px_s=140, max_tilt_speed_px_s=95,
        max_zoom_speed_px_s=55, face_size_smoothing_tau=5, pacing_pullback_factor=0))
    shots = ShotDirector(ShotVocabularyConfig(enable_live_optical_shot_moves=optical), canvas_width=640)
    anchor = None
    reference = None
    last_seen = last_framed = None
    gain = 0.
    # 20 Hz detections and 50 ms mixer ticks, zero modeled frame age.
    # A separate body remains on the floor. No identity or media in this fixture.
    for tick in range(400, 1621):
        t = tick / 20
        frontal = 23.85 <= t <= 37.45
        locked = tracker.state.value in ("tracking", "holding")
        side = not frontal and locked and profile
        size = 48 if t <= 30.5 else 62
        candidates = [BoundingBox(300 - size/2, 86, size, size)] if frontal else []
        if side:
            candidates.append(anchor)

        # Lines 4178-4206. Uniform torso and reference rectangles make
        # mean(abs(gray - empty_gray)) exactly abs(shirt - background).
        diff = None
        if not locked and not candidates:
            reference = background if t < 23.85 else shirt
        elif locked and not candidates and reference is not None:
            diff = abs(shirt - reference)
            if diff >= 18:  # fixture duration < 90 s hold limit
                candidates.append(anchor)

        track = tracker.update(candidates, t)
        state = track.state.value
        if state == "tracking":
            last_seen = t
            anchor = track.active_subject
        window = crop.update(track.active_subject, t)
        speaking = t >= 24 and not 49 <= t < 51
        shot = shots.step(monotonic_seconds=t, tracking_state=state, face_box=anchor,
                          is_speaking=speaking)
        crop.set_shot_framing(shot.target_face_fraction, shot.target_headroom_fraction)
        if shot.request_optical_move:  # lines 4252-55, even before lens arrival
            reference = None
        zoom = round(window.zoom_factor(640), 3)
        framed = (state in ("tracking", "holding") or zoom > 1.15
                  or shot.desired_optical_zoom_pos > 5)  # lines 4300-07

        # Stage view, verified source, audio and captions authorized throughout.
        # Renderer's default offstage scale is zero. Duck input is immediately
        # bypassed offstage, even while mixed gain is still fading (1540-88).
        target = int(framed)
        gain += (1 - exp(-.05 / (.08 if target > gain else .65))) * (target - gain)
        if gain < .0005 and not target:
            gain = 0.
        if framed:
            last_framed = t
        yield dict(t=t, frame_age_ms=0, floor="occupied" if t >= 23.85 else "vacant",
                   stage_authorized=True, verified=True, speaking=speaking,
                   frontal=int(frontal), profile=int(side), candidates=len(candidates),
                   reference=reference is not None, torso_delta=diff, tracking=state,
                   since_match=None if last_seen is None else round(t - last_seen, 2),
                   shot=shot.shot.value, reason=shot.reason, command=shot.desired_optical_zoom_pos,
                   observed_lens=None, zoom=zoom, target=target, gain=round(gain, 6),
                   gated=gain < .05, asr=framed and gain > .0005, duck_input=framed,
                   set_active=last_framed is not None and t - last_framed < 25)


if __name__ == "__main__":
    previous = None
    for row in replay():
        key = tuple(row[k] for k in ("tracking", "command", "target", "gated", "set_active"))
        if key != previous:
            print(json.dumps(row, sort_keys=True))
        previous = key
