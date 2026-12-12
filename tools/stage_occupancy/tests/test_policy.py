"""Acceptance tests for the stage occupancy policy (offline; synthetic body evidence, fake monotonic clock).

"If I'm on stage, pick it up. If I'm off stage, mute it." Each test names the requirement it checks.
"""
from __future__ import annotations

import ast
import dataclasses
import inspect
import random
import unittest
from pathlib import Path

from tools.stage_occupancy import policy as P

WIDE = "preset17-wide"           # a calibrated camera state
CLOSEUP = "preset18-zoom14"      # not calibrated: no occupancy evidence from it
FLOOR = P.FloorCalibration(WIDE, ((0.10, 0.60), (0.90, 0.60), (0.95, 0.95), (0.05, 0.95)))

STANDING = P.PersonBox(0.45, 0.25, 0.10, 0.55)       # footpoint (0.50, 0.80): on the floor
SITTING = P.PersonBox(0.44, 0.45, 0.12, 0.35)        # footpoint (0.50, 0.80)
KNEELING = P.PersonBox(0.45, 0.58, 0.10, 0.22)       # footpoint (0.50, 0.80)
READING_TURNED_AWAY = P.PersonBox(0.30, 0.28, 0.11, 0.50)  # back to the camera; a body box is still a body box
OFF_SIDE = P.PersonBox(0.00, 0.40, 0.03, 0.40)       # footpoint (0.015, 0.80): beside the stage
OFF_FRONT = P.PersonBox(0.45, 0.40, 0.10, 0.58)      # box centre on the stage area, footpoint (0.50, 0.98) off it

AUTH_OK = P.Authority(mode="public_stage", room_audio_allowed=True, mic_provenance_verified=True)
DT = 0.2  # a 5 Hz body detector


def obs(t, *persons, view=WIDE, moving=False):
    return P.Observation(t=t, view_id=view, persons=tuple(persons), in_transition=moving)


class Base(unittest.TestCase):
    def setUp(self):
        self.policy = P.OccupancyPolicy([FLOOR])
        self.events = []
        self.policy.subscribe(self.events.append)
        self.t = 0.0

    def feed(self, seconds, *persons, view=WIDE, moving=False):
        """Feed observations every DT for ``seconds``; return mic eligibility at each one."""
        out = []
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.t = round(self.t + DT, 6)
            self.policy.observe(obs(self.t, *persons, view=view, moving=moving))
            out.append(P.mic_eligible_now(AUTH_OK, self.policy, self.t).eligible)
        return out

    def enter(self):
        self.feed(1.0, STANDING)
        self.assertEqual(self.policy.state, P.OCCUPIED)
        self.events.clear()


class Entry(Base):
    def test_entry_needs_the_hysteresis_time(self):
        eligible = self.feed(1.0, STANDING)
        # 0.2 s first sighting; occupied once the footpoint has been on the floor for 0.5 s (at 0.8 s).
        self.assertEqual(eligible, [False, False, False, True, True])
        self.assertEqual([e.kind for e in self.events], [P.STAGE_ENTERED])

    def test_a_brief_crossing_does_not_open_the_microphone(self):
        eligible = self.feed(0.4, STANDING) + self.feed(1.0, OFF_SIDE)
        self.assertFalse(any(eligible))
        self.assertNotIn(P.STAGE_ENTERED, [e.kind for e in self.events])

    def test_the_footpoint_decides_not_the_box_centre(self):
        self.assertTrue(FLOOR.contains(OFF_FRONT.x + OFF_FRONT.w / 2, OFF_FRONT.y + OFF_FRONT.h / 2))
        self.assertFalse(any(self.feed(3.0, OFF_FRONT)))
        self.assertEqual(self.policy.state, P.VACANT)

    def test_low_confidence_is_not_presence(self):
        faint = dataclasses.replace(STANDING, confidence=0.3)
        self.assertFalse(any(self.feed(3.0, faint)))


class StayingOnStage(Base):
    def test_turning_away_reading_sitting_and_kneeling_keep_the_microphone_open(self):
        self.enter()
        eligible = []
        for pose in (READING_TURNED_AWAY, SITTING, KNEELING, STANDING, SITTING) * 12:  # 60 s of a set
            eligible += self.feed(1.0, pose)
        self.assertTrue(all(eligible))
        self.assertEqual(self.events, [])

    def test_body_detector_misses_shorter_than_the_bound_do_not_mute(self):
        self.enter()
        eligible = self.feed(1.6, ) + self.feed(1.0, KNEELING)   # 1.6 s with no body found, then found again
        self.assertTrue(all(eligible))
        self.assertEqual(self.events, [])

    def test_faces_are_not_an_input(self):
        names = {f.name for f in dataclasses.fields(P.Observation)} | {f.name for f in dataclasses.fields(P.PersonBox)}
        self.assertFalse({n for n in names if "face" in n or "track" in n or "fram" in n}, names)

    def test_a_second_person_off_stage_does_not_change_occupancy(self):
        self.enter()
        self.assertTrue(all(self.feed(5.0, STANDING, OFF_SIDE)))


class Leaving(Base):
    def test_walking_off_the_floor_mutes_within_the_exit_bound(self):
        self.enter()
        left_at = self.t
        eligible = self.feed(2.0, OFF_SIDE)
        # From the last sighting on the floor: one detector interval to see them off it, the exit time, and
        # at most one more interval for the next result.
        muted_after = (eligible.index(False) + 1) * DT
        self.assertLessEqual(muted_after, self.policy.config.exit_outside_s + 2 * DT + 1e-9)
        self.assertFalse(any(eligible[eligible.index(False):]))
        self.assertEqual([(e.kind, e.reason) for e in self.events], [(P.STAGE_LEFT, "body left the stage floor")])
        self.assertGreater(self.events[0].t, left_at)

    def test_leaving_the_picture_mutes_within_the_empty_bound(self):
        self.enter()
        eligible = self.feed(4.0)
        muted_after = (eligible.index(False) + 1) * DT
        self.assertLessEqual(muted_after, self.policy.config.exit_empty_s + 2 * DT + 1e-9)
        self.assertFalse(any(eligible[eligible.index(False):]))
        self.assertEqual(self.policy.state, P.VACANT)

    def test_coming_back_needs_the_entry_time_again(self):
        self.enter()
        self.feed(2.0, OFF_SIDE)
        self.assertEqual(self.feed(1.0, STANDING), [False, False, False, True, True])


class FailClosed(Base):
    def test_stale_evidence_mutes_and_reports_unknown(self):
        self.enter()
        last = self.t
        self.assertTrue(P.mic_eligible_now(AUTH_OK, self.policy, last + 0.9).eligible)
        decision = P.mic_eligible_now(AUTH_OK, self.policy, last + self.policy.config.stale_s + 0.01)
        self.assertFalse(decision.eligible)
        self.assertEqual(decision.reason, "stage unknown")
        self.assertEqual([e.kind for e in self.events], [P.OCCUPANCY_UNKNOWN])

    def test_an_uncalibrated_camera_state_is_no_evidence(self):
        self.assertFalse(any(self.feed(5.0, STANDING, view=CLOSEUP)))
        self.assertEqual(self.policy.state, P.UNKNOWN)
        self.assertFalse(any(self.feed(5.0, STANDING, view=None)))

    def test_an_undeclared_switch_to_an_uncalibrated_view_goes_unknown_after_the_freshness_bound(self):
        self.enter()
        eligible = self.feed(3.0, STANDING, view=CLOSEUP)
        self.assertTrue(all(eligible[:4]))           # up to 0.8 s: the last calibrated evidence is still fresh
        self.assertFalse(any(eligible[5:]))          # past 1.0 s: unknown
        self.assertEqual(self.policy.state, P.UNKNOWN)

    def test_a_declared_camera_move_holds_only_within_its_bound(self):
        self.enter()
        self.assertTrue(all(self.feed(2.4, moving=True, view=None)))   # a 2.4 s move, then back on the floor
        self.assertTrue(all(self.feed(1.0, STANDING)))
        self.assertEqual(self.events, [])
        eligible = self.feed(6.0, moving=True, view=None)                # a move that never ends
        hold = self.policy.config.transition_hold_s
        self.assertTrue(all(eligible[:int(hold / DT) - 1]))
        self.assertFalse(any(eligible[int(hold / DT) + 1:]))
        self.assertEqual([e.reason for e in self.events], ["camera move outlasted the hold"])

    def test_a_camera_move_cannot_create_occupancy(self):
        self.feed(1.0, OFF_SIDE)
        self.assertFalse(any(self.feed(5.0, STANDING, moving=True)))
        self.assertNotEqual(self.policy.state, P.OCCUPIED)

    def test_private_mode_unauthorized_audio_and_unverified_microphone_always_mute(self):
        self.enter()
        for auth, reason in ((P.Authority("private", True, True), "private mode"),
                             (P.Authority("private_rehearsal", True, True), "private mode"),
                             (P.Authority("standby", True, True), "not a public stage mode (standby)"),
                             (P.Authority("off", True, True), "not a public stage mode (off)"),
                             (P.Authority("public_stage", False, True), "room audio not authorized in this mode"),
                             (P.Authority("public_rehearsal", True, False), "microphone provenance not verified")):
            decision = P.mic_eligible_now(auth, self.policy, self.t)
            self.assertEqual((decision.eligible, decision.reason), (False, reason))
        self.assertEqual(self.policy.state, P.OCCUPIED)

    def test_observations_and_polls_must_each_be_in_time_order(self):
        self.policy.observe(obs(5.0, STANDING))
        with self.assertRaises(ValueError):
            self.policy.observe(obs(4.0, STANDING))
        self.policy.poll(6.0)
        with self.assertRaises(ValueError):
            self.policy.poll(5.5)


class SpeechNeverAuthorizes(unittest.TestCase):
    AUDIO_WORDS = ("speech", "audio_level", "voice", "rms", "dbfs", "vad", "loud", "sound")

    def test_no_public_input_accepts_sound(self):
        params = set()
        for fn in (P.OccupancyPolicy.__init__, P.OccupancyPolicy.observe, P.OccupancyPolicy.poll,
                   P.OccupancyPolicy.occupied, P.mic_eligible, P.mic_eligible_now):
            params |= set(inspect.signature(fn).parameters)
        for cls in (P.Observation, P.PersonBox, P.FloorCalibration, P.Authority, P.OccupancyConfig):
            params |= {f.name for f in dataclasses.fields(cls)}
        self.assertFalse({p for p in params for w in self.AUDIO_WORDS if w in p.lower()}, params)

    def test_speaking_on_an_empty_stage_never_opens_the_microphone(self):
        policy = P.OccupancyPolicy([FLOOR])
        t = 0.0
        for _ in range(300):  # a minute of someone talking off stage: the only evidence is bodies off the floor
            t += DT
            policy.observe(obs(t, OFF_SIDE))
            self.assertFalse(P.mic_eligible_now(AUTH_OK, policy, t).eligible)


class AuthorityIsNeverWidened(unittest.TestCase):
    def test_random_sequences(self):
        choices = [(), (STANDING,), (SITTING,), (OFF_SIDE,), (OFF_FRONT,), (STANDING, OFF_SIDE),
                   (dataclasses.replace(STANDING, confidence=0.2),)]
        eligible_seen = 0
        for seed in range(150):
            rng = random.Random(seed)
            policy = P.OccupancyPolicy([FLOOR])
            t = 0.0
            hold_from = None
            for _ in range(250):
                t = round(t + rng.choice((0.1, 0.2, 0.2, 0.5, 1.5)), 6)
                view = rng.choice((WIDE, WIDE, WIDE, CLOSEUP, None))
                moving = rng.random() < 0.1
                policy.observe(obs(t, *rng.choice(choices), view=view, moving=moving))
                auth = P.Authority(rng.choice(("public_stage", "public_rehearsal", "standby", "private",
                                               "private_rehearsal", "off")), rng.random() < 0.8, rng.random() < 0.9)
                decision = P.mic_eligible_now(auth, policy, t)
                if moving and policy.state == P.OCCUPIED and hold_from is None:
                    hold_from = t
                if view == WIDE and not moving:
                    hold_from = None
                if decision.eligible:
                    eligible_seen += 1
                    self.assertIn(auth.mode, P.PUBLIC_STAGE_MODES)
                    self.assertTrue(auth.room_audio_allowed and auth.mic_provenance_verified)
                    self.assertEqual(policy.state, P.OCCUPIED)
                    fresh = t - policy.last_usable_t <= policy.config.stale_s
                    held = hold_from is not None and t - hold_from <= policy.config.transition_hold_s
                    self.assertTrue(fresh or held, (seed, t, policy.last_usable_t))
        self.assertGreater(eligible_seen, 100)  # the property was exercised, not vacuous


class EventsGrantNothing(Base):
    FORBIDDEN = ("consent", "record", "authority", "mode", "public", "private", "livestream", "archive",
                 "capture", "session", "mic", "audio")

    def test_events_carry_no_authority_consent_or_recording_state(self):
        names = [f.name for f in dataclasses.fields(P.OccupancyEvent)]
        self.assertEqual(names, ["kind", "t", "state", "previous", "reason"])
        self.enter()
        self.feed(2.0, OFF_SIDE)
        self.policy.poll(self.t + 5.0)
        for e in self.events:
            self.assertFalse([w for w in self.FORBIDDEN if w in e.reason.lower()], e)

    def test_a_failing_or_meddling_subscriber_cannot_change_or_stop_the_policy(self):
        def boom(event):
            raise RuntimeError("lighting controller offline")

        def meddle(event):
            event.state = P.OCCUPIED  # frozen: raises, and the policy is unaffected

        self.policy.subscribe(boom)
        self.policy.subscribe(meddle)
        self.feed(1.0, STANDING)
        self.feed(2.0, OFF_SIDE)
        self.assertEqual(self.policy.state, P.VACANT)
        self.assertEqual([e.kind for e in self.events], [P.STAGE_ENTERED, P.STAGE_LEFT])
        self.assertEqual(self.policy.subscriber_errors, 4)

    def test_the_module_imports_nothing_that_could_act(self):
        tree = ast.parse(Path(P.__file__).read_text())
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(mods, {"__future__", "dataclasses", "typing"})


class Configuration(unittest.TestCase):
    def test_invalid_settings_are_refused(self):
        with self.assertRaises(ValueError):
            P.OccupancyConfig(enter_s=0)
        with self.assertRaises(ValueError):
            P.OccupancyConfig(min_confidence=0)
        with self.assertRaises(ValueError):
            P.FloorCalibration("", FLOOR.polygon)
        with self.assertRaises(ValueError):
            P.FloorCalibration(WIDE, ((0, 0), (1, 1)))
        with self.assertRaises(ValueError):
            P.FloorCalibration(WIDE, ((0, 0), (1.5, 0), (0, 1)))
        with self.assertRaises(ValueError):
            P.OccupancyPolicy([FLOOR, FLOOR])


if __name__ == "__main__":
    unittest.main()
