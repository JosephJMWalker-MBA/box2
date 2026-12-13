"""The stage hub with the real occupancy policy and gate, the real voice gate and fake stage devices."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tools.occupancy_integration.gate import OccupancyGate
from tools.program_engine.engine import Context
from tools.programming.voice import Utterance, VoiceGate
from tools.stage_events import actuators as A
from tools.stage_events import director as D
from tools.stage_events.hub import StageHub
from tools.stage_occupancy.policy import (OCCUPIED, VACANT, Authority, FloorCalibration, Observation,
                                          OccupancyPolicy, PersonBox)

FLOOR = FloorCalibration("wide", ((0.05, 0.55), (0.95, 0.55), (0.95, 0.98), (0.05, 0.98)))
STANDING = PersonBox(0.45, 0.25, 0.10, 0.65, 0.9)       # footpoint on the floor
SITTING_BACK_TURNED = PersonBox(0.44, 0.55, 0.12, 0.33, 0.8)
OFF_STAGE = PersonBox(0.45, 0.10, 0.10, 0.40, 0.9)
PUBLIC = Authority("public_stage", True, True)
PRIVATE = Authority("private", False, True)
WALL0 = 1_800_000_000.0
LIVE = Context("public_stage", "stage")


class Venue:
    def __init__(self, log_path=None, verifies=True):
        self.t = 0.0
        self.auth = PUBLIC
        self.rec = A.Recorder(lambda: self.t)
        self.gate = OccupancyGate(OccupancyPolicy([FLOOR]), lambda now: self.auth)
        self.router = A.FakeRouter(self.rec, verifies=verifies)
        self.d = D.StageDirector(light=A.FakeLight(self.rec), alarm=A.FakeAlarm(self.rec),
                                 presets=A.FakePresets(self.rec, standby=17, stage=16), router=self.router,
                                 authority=lambda now: self.auth, mono=lambda: self.t, wall=lambda: WALL0 + self.t)
        self.voice = VoiceGate()
        self.hub = StageHub(self.gate, self.d, voice=self.voice, log_path=log_path)
        self.seq = 0

    def run(self, until, persons=(), hz=5.0):
        """Feed the detector at ``hz`` and tick the hub until ``until`` (monotonic seconds)."""
        while self.t < until - 1e-9:
            self.t = round(self.t + 1.0 / hz, 4)
            self.gate.observe(Observation(self.t, "wide", tuple(persons)))
            self.hub.tick(self.t)

    def silence(self, until, hz=5.0):
        """No detector results at all (the detector stopped): evidence goes stale."""
        while self.t < until - 1e-9:
            self.t = round(self.t + 1.0 / hz, 4)
            self.hub.tick(self.t)

    def cmd(self, op, principal="host", **args):
        self.seq += 1
        return self.d.command(op, principal=principal, seq=self.seq, issued_at=WALL0 + self.t, **args)

    def say(self, text):
        u = Utterance(WALL0 + self.t - 1.0, WALL0 + self.t - 0.2, text, "stage_mic", self.auth, OCCUPIED)
        return self.hub.voice_decide(u, WALL0 + self.t, LIVE)


class MicrophoneTests(unittest.TestCase):
    def test_occupancy_opens_and_leaving_closes(self):
        v = Venue()
        v.run(2, [])
        self.assertEqual(v.hub.mic_target(v.t), 0.0)
        v.run(4, [STANDING])
        self.assertEqual(v.hub.mic_target(v.t), 1.0)
        self.assertTrue(v.hub.captions_allowed(v.t))
        v.run(6, [OFF_STAGE])
        self.assertEqual(v.hub.mic_target(v.t), 0.0)

    def test_sitting_or_turned_away_stays_open(self):
        v = Venue()
        v.run(3, [STANDING])
        v.run(20, [SITTING_BACK_TURNED])
        self.assertEqual(v.hub.mic_target(v.t), 1.0)

    def test_stale_evidence_closes(self):
        v = Venue()
        v.run(3, [STANDING])
        v.silence(5)
        self.assertEqual(v.hub.mic_target(v.t), 0.0)
        self.assertIn("unknown", v.hub.mic(v.t).reason)

    def test_private_closes_whatever_occupancy_says(self):
        v = Venue()
        v.run(3, [STANDING])
        v.auth = PRIVATE
        self.assertEqual(v.hub.mic_target(v.t), 0.0)

    def test_the_overtime_cut_isolates_an_occupied_stage(self):
        v = Venue()
        v.run(1, [])
        self.assertTrue(v.cmd("authorize", minutes=1).ok)
        v.run(3, [STANDING])
        self.assertEqual(v.d.phase, D.PERFORMING)
        v.run(3 + 60 + 61, [STANDING])
        self.assertEqual(v.d.phase, D.CUT)
        self.assertEqual(v.hub.mic_target(v.t), 0.0)
        self.assertEqual(v.hub.mic(v.t).reason, "stage isolated after the overtime cut")
        self.assertEqual(v.hub.composition(v.t).target, "house")
        v.run(v.t + 3, [OFF_STAGE])
        self.assertEqual(v.d.phase, D.IDLE)
        v.run(v.t + 3, [STANDING])                        # a new person: occupancy rules again
        self.assertEqual(v.hub.mic_target(v.t), 1.0)


class SetFromBodyEvidenceTests(unittest.TestCase):
    def test_a_whole_set_from_detector_results(self):
        v = Venue()
        v.run(1, [])
        v.cmd("authorize", minutes=2, ref="bk-7")
        v.run(5, [STANDING])
        self.assertEqual(v.d.phase, D.PERFORMING)
        self.assertEqual(v.hub.composition(v.t).target, "performer")
        self.assertEqual(v.hub.status(v.t)["display"]["cue"], "timer")
        v.run(v.t + 120, [STANDING])
        self.assertEqual(v.d.phase, D.GRACE)
        self.assertEqual(v.hub.status(v.t)["display"]["cue"], "wrap")
        v.run(v.t + 20, [OFF_STAGE])                       # leaves during the grace
        self.assertEqual(v.d.phase, D.IDLE)
        self.assertNotIn("alarm", v.rec.names())
        self.assertEqual(v.hub.status(v.t)["display"]["cue"], "clear")

    def test_a_detector_outage_during_the_grace_never_alarms(self):
        v = Venue()
        v.run(1, [])
        v.cmd("authorize", minutes=1)
        v.run(3, [STANDING])
        v.run(v.t + 60, [STANDING])
        self.assertEqual(v.d.phase, D.GRACE)
        v.silence(v.t + 70)                                # unknown occupancy through the deadline
        self.assertEqual(v.d.phase, D.CUT)
        self.assertNotIn("alarm", v.rec.names())


class VoiceTests(unittest.TestCase):
    def test_voice_uses_the_hubs_occupancy_not_the_utterances(self):
        v = Venue()
        v.run(2, [])                                      # stage empty, the utterance claims "occupied"
        d = v.say("box two next")
        self.assertFalse(d.accepted)
        self.assertIn("stage", d.reason)
        v.run(4, [STANDING])
        self.assertTrue(v.say("box two next").accepted)

    def test_voice_is_refused_while_isolated(self):
        v = Venue()
        v.run(1, [])
        v.cmd("authorize", minutes=1)
        v.run(3 + 60 + 61, [STANDING])
        d = v.say("box two next")
        self.assertFalse(d.accepted)
        self.assertEqual(d.reason, "stage isolated after the overtime cut")

    def test_voice_has_no_stage_commands(self):
        for text in ("box two extend", "box two more time", "box two stop the alarm", "box two start the timer",
                     "box two silence", "box two authorize"):
            self.assertIsNone(VoiceGate.parse(text), text)

    def test_box_twos_own_announcement_cannot_command(self):
        v = Venue()
        v.run(3, [STANDING])
        v.voice.note_synthetic(WALL0 + v.t - 1.5, WALL0 + v.t, "box two next")
        self.assertFalse(v.say("box two next").accepted)


class AudienceTests(unittest.TestCase):
    def test_an_extension_request_is_only_queued(self):
        v = Venue()
        v.run(1, [])
        v.cmd("authorize", minutes=5)
        v.run(3, [STANDING])
        before = v.d.cur.expires_at
        self.assertEqual(v.hub.audience("extension_request", v.t, minutes=10), "queued for the host")
        self.assertEqual(v.d.cur.expires_at, before)
        reqs = v.hub.take_requests()
        self.assertEqual((len(reqs), reqs[0].minutes), (1, 5.0))  # capped at 5 minutes
        self.assertFalse(v.cmd("extend", principal="audience", minutes=1).ok)
        self.assertTrue(v.cmd("extend", principal="host", minutes=reqs[0].minutes).ok)

    def test_audience_signals_change_nothing_else(self):
        v = Venue()
        v.run(3, [STANDING])
        before = v.hub.status(v.t)
        for kind in ("reaction", "topic", "vote", "bogus"):
            v.hub.audience(kind, v.t)
        after = v.hub.status(v.t)
        for key in ("microphone", "occupancy", "set", "composition"):
            self.assertEqual(before[key], after[key])
        self.assertEqual(v.hub.audience("extension_request", v.t), "ignored: no set is running")


class LogTests(unittest.TestCase):
    def test_private_log_without_words_or_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stage" / "events.jsonl"
            v = Venue(log_path=path)
            v.run(1, [])
            v.cmd("authorize", minutes=1, ref="bk-9")
            v.run(4, [STANDING])
            v.say("box two next")
            v.run(4 + 60 + 61, [STANDING])
            v.run(v.t + 2, [OFF_STAGE])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            rows = [json.loads(x) for x in path.read_text().splitlines()]
            events = [r["event"] for r in rows]
            for needed in ("stage_entered", "set_authorized", "set_started", "set_expired", "program_cut",
                           "isolation_verified", "room_alarm", "preset_standby", "stage_left", "enforcement_cleared"):
                self.assertIn(needed, events)
            self.assertNotIn("display", events)
            text = path.read_text()
            self.assertNotIn("box two", text)
            self.assertNotIn("next", text.replace("\"next", ""))


if __name__ == "__main__":
    unittest.main()
