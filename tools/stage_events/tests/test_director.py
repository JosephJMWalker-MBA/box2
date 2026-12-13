"""The stage director against the owner's Dec 7 direction, with fake devices and a fake clock.

Nothing here touches a light, an alarm, a camera or the broadcast."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tools.stage_events import actuators as A
from tools.stage_events import director as D
from tools.stage_occupancy.policy import (OCCUPANCY_UNKNOWN, OCCUPIED, STAGE_ENTERED, STAGE_LEFT, UNKNOWN, VACANT,
                                          Authority, OccupancyEvent)

PUBLIC = Authority("public_stage", True, True)
PRIVATE = Authority("private", False, True)
STANDBY = Authority("standby", False, True)
WALL0 = 1_800_000_000.0


class Clock:
    def __init__(self):
        self.t = 100.0

    def mono(self):
        return self.t

    def wall(self):
        return WALL0 + self.t


class Rig:
    """A director with fake devices, a fake clock and a switchable authority."""

    def __init__(self, *, verifies=True, standby=17, stage=16, state_path=None, light=None, alarm=None,
                 presets=None, router=None, config=None, call_timeout_s=2.0, clock=None):
        self.clock = clock or Clock()
        self.rec = A.Recorder(self.clock.mono)
        self.auth = PUBLIC
        self.light = light or A.FakeLight(self.rec)
        self.alarm = alarm or A.FakeAlarm(self.rec)
        self.presets = presets or A.FakePresets(self.rec, standby=standby, stage=stage)
        self.router = router or A.FakeRouter(self.rec, verifies=verifies)
        self.seq = 0
        self.d = D.StageDirector(light=self.light, alarm=self.alarm, presets=self.presets, router=self.router,
                                 authority=lambda now: self.auth, mono=self.clock.mono, wall=self.clock.wall,
                                 state_path=state_path, config=config, call_timeout_s=call_timeout_s)

    # inputs ------------------------------------------------------------------------------------------
    def at(self, t):
        self.clock.t = t
        self.d.step(t)

    def occ(self, kind, state, previous=None):
        prev = previous if previous is not None else self.d.occupancy
        self.d.on_occupancy(OccupancyEvent(kind, self.clock.t, state, prev, "test"))

    def enter(self):
        self.occ(STAGE_ENTERED, OCCUPIED)

    def leave(self):
        self.occ(STAGE_LEFT, VACANT)

    def unknown(self):
        self.occ(OCCUPANCY_UNKNOWN, UNKNOWN)

    def cmd(self, op, principal="host", age=0.0, seq=None, **args):
        if seq is None:
            self.seq += 1
            seq = self.seq
        return self.d.command(op, principal=principal, seq=seq, issued_at=self.clock.wall() - age, **args)

    def kinds(self):
        return [e.kind for e in self.d.history]

    def names(self):
        return self.rec.names()

    def set_running(self, minutes=5.0):
        self.d.on_occupancy(OccupancyEvent(STAGE_LEFT, self.clock.t, VACANT, UNKNOWN, "start clear"))
        r = self.cmd("authorize", minutes=minutes, ref="bk-1")
        assert r.ok, r.message
        self.enter()
        assert self.d.phase == D.PERFORMING
        return self.d.cur.expires_at


class LifecycleTests(unittest.TestCase):
    def test_entry_starts_the_timer_and_the_spotlight(self):
        r = Rig()
        exp = r.set_running(5)
        self.assertEqual(exp, 100.0 + 300)
        self.assertEqual(r.names(), ["light_on"])
        self.assertIn("set_started", r.kinds())
        self.assertEqual(r.d.status()["remaining_s"], 300.0)

    def test_someone_already_on_stage_waits_for_the_host(self):
        r = Rig()
        r.enter()
        self.assertTrue(r.cmd("authorize", minutes=5).ok)
        self.assertEqual(r.d.phase, D.AUTHORIZED)
        self.assertIn("waiting_for_entry", r.kinds())
        self.assertTrue(r.cmd("start").ok)
        self.assertEqual(r.d.phase, D.PERFORMING)

    def test_exact_expiry_starts_the_grace_and_turns_the_light_off(self):
        r = Rig()
        exp = r.set_running(5)
        r.at(exp - 0.001)
        self.assertEqual(r.d.phase, D.PERFORMING)
        r.at(exp)
        self.assertEqual(r.d.phase, D.GRACE)
        self.assertEqual(r.names(), ["light_on", "light_off"])
        self.assertNotIn("alarm", r.names())
        self.assertEqual(r.d.status()["grace_left_s"], 60.0)

    def test_cut_comes_at_sixty_seconds_not_fifty_nine(self):
        r = Rig()
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 59.9)
        self.assertEqual(r.d.phase, D.GRACE)
        self.assertNotIn("program_cut_to_house", r.names())
        r.at(exp + 60.0)
        self.assertEqual(r.d.phase, D.CUT)

    def test_order_is_cut_isolate_verify_then_alarm_then_preset(self):
        r = Rig()
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        self.assertEqual(r.names(), ["light_on", "light_off", "program_cut_to_house", "stage_audio_isolated",
                                     "isolation_verified", "alarm", "preset_standby"])
        self.assertEqual(r.rec.events[-1][2], 17)
        self.assertTrue(r.d.isolating)

    def test_grace_is_sixty_seconds_whatever_the_booking_length(self):
        for minutes in (1, 10, 25, 60):
            r = Rig()
            exp = r.set_running(minutes)
            self.assertEqual(exp, 100.0 + minutes * 60)
            r.at(exp)
            r.at(exp + 59.99)
            self.assertEqual(r.d.phase, D.GRACE, minutes)
            r.at(exp + 60)
            self.assertEqual(r.d.phase, D.CUT, minutes)

    def test_leaving_during_the_grace_is_not_punished(self):
        r = Rig()
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 30)
        r.leave()
        self.assertEqual(r.d.phase, D.IDLE)
        self.assertNotIn("alarm", r.names())
        self.assertNotIn("program_cut_to_house", r.names())
        self.assertFalse(r.d.must_clear)
        r.at(exp + 120)
        self.assertNotIn("program_cut_to_house", r.names())

    def test_exit_that_arrives_just_before_the_cut_step_wins(self):
        r = Rig()
        exp = r.set_running(5)
        r.at(exp)
        r.clock.t = exp + 60          # the exit arrives at the deadline, before the step runs
        r.leave()
        r.at(exp + 60)
        self.assertEqual(r.d.phase, D.IDLE)
        self.assertNotIn("alarm", r.names())

    def test_exit_just_after_the_cut_stops_everything_and_releases(self):
        r = Rig()
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        r.clock.t = exp + 61
        r.leave()
        self.assertEqual(r.d.phase, D.IDLE)
        self.assertEqual(r.names()[-2:], ["alarm_stop", "stage_audio_released"])
        self.assertFalse(r.d.must_clear)
        self.assertFalse(r.d.isolating)

    def test_a_short_step_off_stage_keeps_the_set(self):
        r = Rig()
        r.set_running(5)
        r.at(130)
        r.leave()
        r.at(150)
        r.enter()
        r.at(200)
        self.assertEqual(r.d.phase, D.PERFORMING)

    def test_leaving_for_the_exit_time_ends_the_set(self):
        r = Rig(config={"exit_s": 45})
        r.set_running(5)
        r.at(160)
        r.leave()
        r.at(204.9)
        self.assertEqual(r.d.phase, D.PERFORMING)
        r.at(205)
        self.assertEqual(r.d.phase, D.IDLE)
        ended = [e for e in r.d.history if e.kind == "set_ended"][-1]
        self.assertEqual(ended.get("played_s"), 60.0)          # counted to when they left
        self.assertNotIn("alarm", r.names())

    def test_nobody_takes_the_stage(self):
        r = Rig(config={"start_by_s": 120})
        r.leave()
        r.cmd("authorize", minutes=5)
        r.at(219)
        self.assertEqual(r.d.phase, D.AUTHORIZED)
        r.at(221)
        self.assertEqual(r.d.phase, D.IDLE)
        self.assertIn("lapsed", [e for e in r.d.history if e.kind == "set_ended"][-1].get("reason"))
        self.assertEqual(r.names(), [])


class OccupancyEvidenceTests(unittest.TestCase):
    def test_unknown_occupancy_never_justifies_an_alarm_or_preset(self):
        r = Rig()
        exp = r.set_running(5)
        r.at(exp)
        r.unknown()
        r.at(exp + 60)
        r.at(exp + 90)
        self.assertEqual(r.d.phase, D.CUT)
        self.assertIn("isolation_verified", r.names())
        self.assertNotIn("alarm", r.names())
        self.assertNotIn("preset_standby", r.names())
        r.enter()                      # fresh confirmed occupancy
        self.assertEqual(r.names()[-2:], ["alarm", "preset_standby"])

    def test_unknown_occupancy_does_not_start_a_timer(self):
        r = Rig()
        r.leave()
        r.cmd("authorize", minutes=5)
        r.unknown()
        r.at(300)
        self.assertEqual(r.d.phase, D.AUTHORIZED)
        self.assertIsNone(r.d.cur.started_at)

    def test_speech_is_not_an_input(self):
        self.assertFalse(any(name.startswith("on_speech") or "speech" in name for name in dir(D.StageDirector)))


class IsolationTests(unittest.TestCase):
    def test_unconfirmed_isolation_gives_neutral_output_and_no_alarm(self):
        r = Rig(verifies=False)
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        r.at(exp + 65)
        self.assertEqual(r.d.phase, D.CUT)
        self.assertIn("neutral_output", r.names())
        self.assertNotIn("alarm", r.names())
        self.assertNotIn("preset_standby", r.names())
        self.assertEqual(r.names().count("neutral_output"), 1)
        self.assertEqual(r.d.status()["isolation"], "unconfirmed")
        # the broadcast confirms later: only then the alarm and the preset
        r.router.verifies = True
        r.at(exp + 66)
        tail = r.names()[-3:]
        self.assertEqual(tail, ["isolation_verified", "alarm", "preset_standby"])

    def test_a_failing_cut_request_is_unconfirmed(self):
        rec = A.Recorder()

        class Broken(A.FakeRouter):
            def cut_to_house(self):
                raise OSError("broadcast not answering")

        r = Rig(router=Broken(rec))
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        self.assertIn("isolation_request_failed", r.kinds())
        self.assertNotIn("alarm", r.rec.names())
        self.assertEqual(r.d.status()["isolation"], "unconfirmed")

    def test_verify_is_retried_no_faster_than_once_a_second(self):
        r = Rig(verifies=False)
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        for k in range(10):
            r.at(exp + 60 + 0.05 * k)
        self.assertEqual(r.names().count("isolation_unconfirmed"), 1)


class CommandTests(unittest.TestCase):
    def test_extension_in_performance_and_in_grace(self):
        r = Rig()
        exp = r.set_running(5)
        self.assertTrue(r.cmd("extend", minutes=2).ok)
        self.assertEqual(r.d.cur.expires_at, exp + 120)
        r.at(exp + 120)
        self.assertEqual(r.d.phase, D.GRACE)
        r.at(exp + 140)
        self.assertTrue(r.cmd("extend", minutes=1).ok)
        self.assertEqual(r.d.phase, D.PERFORMING)
        self.assertEqual(r.names()[-1], "light_on")
        self.assertEqual(r.d.cur.expires_at, exp + 200)

    def test_no_extension_after_the_cut_and_bounds(self):
        r = Rig()
        exp = r.set_running(5)
        self.assertFalse(r.cmd("extend", minutes=0.2).ok)
        self.assertFalse(r.cmd("extend", minutes=31).ok)
        r.at(exp)
        r.at(exp + 60)
        self.assertFalse(r.cmd("extend", minutes=5).ok)

    def test_one_hour_limit(self):
        r = Rig()
        r.set_running(55)
        self.assertTrue(r.cmd("extend", minutes=30).ok)
        self.assertEqual(r.d.cur.expires_at, 100.0 + 3600)

    def test_only_the_host_or_owner_commands_the_stage(self):
        r = Rig()
        r.leave()
        for who in ("audience", "chat", "voice", "program", "performer", ""):
            res = r.cmd("authorize", principal=who, minutes=5)
            self.assertFalse(res.ok, who)
        self.assertEqual(r.d.phase, D.IDLE)
        self.assertTrue(r.cmd("authorize", principal="owner", minutes=5).ok)

    def test_stale_future_and_repeated_commands_are_refused(self):
        r = Rig()
        r.leave()
        self.assertFalse(r.cmd("authorize", minutes=5, age=21).ok)
        self.assertFalse(r.cmd("authorize", minutes=5, age=-6).ok)
        self.assertTrue(r.cmd("authorize", minutes=5, seq=10).ok)
        self.assertFalse(r.cmd("cancel", seq=10).ok)
        self.assertFalse(r.cmd("cancel", seq=9).ok)
        self.assertEqual(r.d.phase, D.AUTHORIZED)
        self.assertTrue(r.cmd("cancel", seq=11).ok)

    def test_not_public_cannot_authorize(self):
        for auth in (PRIVATE, STANDBY, Authority("off", False, False)):
            r = Rig()
            r.auth = auth
            self.assertFalse(r.cmd("authorize", minutes=5).ok)

    def test_host_stop_and_next_set_gating(self):
        r = Rig()
        r.set_running(5)
        self.assertTrue(r.cmd("stop").ok)
        self.assertEqual(r.d.phase, D.IDLE)
        self.assertEqual(r.names()[-1], "light_off")
        self.assertTrue(r.d.must_clear)                       # still on stage
        self.assertFalse(r.cmd("authorize", minutes=5).ok)
        r.leave()
        self.assertTrue(r.cmd("authorize", minutes=5).ok)

    def test_stop_during_the_cut_silences_but_keeps_isolation(self):
        r = Rig(config={"alarm_s": 5})
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        r.at(exp + 61)
        self.assertTrue(r.cmd("stop").ok)
        self.assertEqual(r.names()[-1], "alarm_stop")
        self.assertEqual(r.d.phase, D.CUT)
        self.assertTrue(r.d.isolating)
        self.assertFalse(r.cmd("authorize", minutes=5).ok)
        r.leave()
        self.assertEqual(r.names()[-1], "stage_audio_released")
        self.assertTrue(r.cmd("authorize", minutes=5).ok)
        self.assertEqual(r.names()[-1], "preset_stage")      # back to the stage position before the next set

    def test_silence_before_the_cut_means_no_alarm_but_the_preset_still_moves(self):
        r = Rig()
        exp = r.set_running(5)
        r.at(exp)
        self.assertTrue(r.cmd("silence").ok)
        r.at(exp + 60)
        self.assertNotIn("alarm", r.names())
        self.assertIn("preset_standby", r.names())

    def test_unknown_and_device_reset_commands(self):
        r = Rig()
        self.assertFalse(r.cmd("explode").ok)
        self.assertFalse(r.cmd("reset-device", device="toaster").ok)
        self.assertTrue(r.cmd("reset-device", device="alarm").ok)


class RevocationTests(unittest.TestCase):
    def test_revocation_clears_light_and_display(self):
        r = Rig()
        r.set_running(5)
        r.auth = PRIVATE
        r.at(130)
        self.assertEqual(r.d.phase, D.IDLE)
        self.assertEqual(r.names()[-1], "light_off")
        cues = [e.get("cue") for e in r.d.history if e.kind == "display"]
        self.assertEqual(cues[-1], "clear")

    def test_revocation_during_the_cut_stops_the_alarm(self):
        r = Rig(config={"alarm_s": 5})
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        r.auth = PRIVATE
        r.at(exp + 61)
        self.assertEqual(r.names()[-1], "alarm_stop")
        self.assertTrue(r.d.isolating)


class BoundTests(unittest.TestCase):
    def test_alarm_is_bounded(self):
        r = Rig(config={"alarm_s": 99})
        self.assertEqual(r.d.s["alarm_s"], A.ALARM_MAX_S)
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        r.at(exp + 60 + A.ALARM_MAX_S)
        self.assertEqual(r.names()[-1], "alarm_stop")
        r.at(exp + 120)
        self.assertEqual(r.names().count("alarm"), 1)

    def test_watchdog_switches_off_when_steps_stop(self):
        r = Rig()
        r.set_running(5)
        self.assertTrue(r.d.watchdog(102.9))
        self.assertFalse(r.d.watchdog(103.1))
        self.assertEqual(r.names()[-1], "light_off")
        self.assertIn("watchdog_safe_off", r.kinds())
        n = len(r.kinds())
        r.d.watchdog(104)                       # nothing left to switch off: quiet
        self.assertEqual(len(r.kinds()), n)

    def test_settings_are_clamped(self):
        s = D.settings({"exit_s": 1, "brightness": 400, "alarm_s": "x", "unknown": 3})
        self.assertEqual((s["exit_s"], s["brightness"], s["alarm_s"]), (10.0, 100.0, 3.0))
        self.assertNotIn("unknown", s)


class FaultTests(unittest.TestCase):
    def test_hung_alarm_is_a_fault_not_a_hang(self):
        clock = Clock()
        rec = A.Recorder(clock.mono)
        r = Rig(alarm=A.FakeAlarm(rec, hang_s=0.5), call_timeout_s=0.05, clock=clock)
        r.rec = rec
        r.light.rec = rec
        r.presets.rec = rec
        r.router.rec = rec
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        self.assertIn("device_fault", r.kinds())
        self.assertIn("no answer", r.d.status()["devices"]["alarm"])
        self.assertIn("preset_standby", rec.names())          # the camera still goes to standby
        r.at(exp + 70)
        self.assertEqual(sum(1 for e in r.d.history if e.kind == "device_fault"), 1)

    def test_failing_light_is_left_off_and_can_be_reset(self):
        clock = Clock()
        rec = A.Recorder(clock.mono)
        light = A.FakeLight(rec, fail=True)
        r = Rig(light=light, clock=clock)
        r.set_running(5)
        self.assertFalse(r.d.light_on)
        self.assertIn("OSError", r.d.status()["devices"]["light"])
        r.at(120)
        light.fail = False
        self.assertTrue(r.cmd("reset-device", device="light").ok)
        self.assertTrue(r.cmd("extend", minutes=1).ok)        # an extension does not switch a light on
        self.assertFalse(r.d.light_on)

    def test_missing_preset_is_suppressed_not_a_fault(self):
        r = Rig(standby=None)
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        self.assertIn("preset_suppressed", r.kinds())
        self.assertEqual(r.d.status()["devices"]["presets"], "ok")
        self.assertIn("alarm", r.names())


class RestartTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "stage" / "director.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_state_file_is_private(self):
        r = Rig(state_path=self.path)
        r.set_running(5)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        data = json.loads(self.path.read_text())
        self.assertEqual(data["phase"], D.PERFORMING)

    def test_restart_after_the_alarm_never_repeats_it(self):
        r = Rig(state_path=self.path)
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        self.assertEqual(r.names().count("alarm"), 1)
        clock = Clock()
        clock.t = exp + 65
        r2 = Rig(state_path=self.path, clock=clock)
        self.assertEqual(r2.d.phase, D.CUT)
        self.assertEqual(r2.d.occupancy, UNKNOWN)
        self.assertEqual(r2.names()[:3], ["program_cut_to_house", "stage_audio_isolated", "isolation_verified"])
        r2.enter()
        r2.at(exp + 70)
        self.assertNotIn("alarm", r2.names())
        self.assertNotIn("preset_standby", r2.names())
        self.assertIn("restored", r2.kinds())
        # sequence numbers survive the restart
        self.assertFalse(r2.cmd("stop", seq=1).ok)

    def test_restart_during_a_set_keeps_its_deadline(self):
        r = Rig(state_path=self.path)
        exp = r.set_running(5)
        clock = Clock()
        clock.t = 200.0
        r2 = Rig(state_path=self.path, clock=clock)
        self.assertEqual(r2.d.phase, D.PERFORMING)
        self.assertAlmostEqual(r2.d.cur.expires_at, exp, places=2)
        self.assertEqual(r2.names(), ["light_on"])
        r2.at(exp)
        self.assertEqual(r2.d.phase, D.GRACE)

    def test_restart_with_an_unreadable_file_starts_idle(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json")
        r = Rig(state_path=self.path)
        self.assertEqual(r.d.phase, D.IDLE)

    def test_moved_away_survives_a_restart(self):
        r = Rig(state_path=self.path)
        exp = r.set_running(5)
        r.at(exp)
        r.at(exp + 60)
        r.leave()
        clock = Clock()
        clock.t = exp + 80
        r2 = Rig(state_path=self.path, clock=clock)
        r2.leave()
        self.assertTrue(r2.cmd("authorize", minutes=5, seq=100).ok)
        self.assertEqual(r2.names()[-1], "preset_stage")


class PrivacyTests(unittest.TestCase):
    def test_no_event_starts_a_recording_or_carries_a_name(self):
        r = Rig()
        r.leave()
        r.cmd("authorize", minutes=5, ref="Jane Doe <jane@example.com>")
        self.assertEqual(r.d.cur.ref, "JaneDoejaneexamplecom")
        r.enter()
        r.at(500)
        r.at(560)
        for e in r.d.history:
            self.assertNotIn("record", e.kind)
            self.assertNotIn("@", json.dumps(dict(e.detail), default=str))


class PhysicalAdapterTests(unittest.TestCase):
    def test_presets_refuse_protected_and_out_of_range(self):
        call = lambda cmd, p: None
        with self.assertRaises(A.ActuatorError):
            A.ReolinkPresets(call, stage=17)
        with self.assertRaises(A.ActuatorError):
            A.ReolinkPresets(call, standby=18)
        with self.assertRaises(A.ActuatorError):
            A.ReolinkPresets(call, standby=65)
        A.ReolinkPresets(call, standby=17, stage=16, allow_protected_standby=True)

    def test_presets_only_recall(self):
        sent = []
        p = A.ReolinkPresets(lambda cmd, param: sent.append((cmd, param)), channel=0, standby=17, stage=16,
                             allow_protected_standby=True)
        p.go("standby")
        p.go("stage")
        with self.assertRaises(A.ActuatorError):
            p.go("patrol")
        self.assertEqual([s[0] for s in sent], ["PtzCtrl", "PtzCtrl"])
        self.assertEqual({s[1]["op"] for s in sent}, {"ToPos"})
        self.assertEqual([s[1]["id"] for s in sent], [17, 16])

    def test_siren_is_one_bounded_play(self):
        sent = []
        s = A.ReolinkSiren(lambda cmd, param: sent.append((cmd, param)))
        s.sound(3)
        s.stop()
        self.assertTrue(all(p["manual_switch"] == 0 for _, p in sent))
        self.assertEqual(sent[0][1]["times"], 1)

    def test_spotlight_brightness_is_bounded(self):
        sent = []
        L = A.ReolinkSpotlight(lambda cmd, param: sent.append(param))
        L.set(True, 400)
        L.set(False, 0)
        self.assertEqual(sent[0]["WhiteLed"]["bright"], 100)
        self.assertEqual(sent[1]["WhiteLed"]["state"], 0)

    def test_local_tone_is_short_and_moderate(self):
        import wave
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            tone = A.LocalTone(Path(tmp), volume=100, runner=lambda cmd, **kw: calls.append(cmd))
            self.assertEqual(tone.volume, 60)
            tone.sound(30)
            path = Path(calls[0][-1])
            with wave.open(str(path)) as w:
                self.assertLessEqual(w.getnframes() / w.getframerate(), A.ALARM_MAX_S)
            self.assertEqual(calls[0][:2], ["aplay", "-q"])

    def test_guarded_times_out_and_remembers(self):
        import time
        g = A.Guarded("x", 0.05)
        with self.assertRaises(A.ActuatorTimeout):
            g.call(time.sleep, 0.5)
        self.assertFalse(g.ok)
        with self.assertRaises(A.ActuatorError):
            g.call(lambda: 1)
        g.reset()
        self.assertEqual(g.call(lambda: 1), 1)


if __name__ == "__main__":
    unittest.main()


class SimulateTests(unittest.TestCase):
    def test_scenarios_keep_the_owner_rules(self):
        from tools.stage_events.__main__ import SCENARIOS, simulate
        for scenario in SCENARIOS:
            lines = simulate(scenario, 2)
            text = "\n".join(lines)
            devices = [line.split("device  ")[1].split(" (")[0] for line in lines if "  device  " in line]
            if scenario == "leaves":
                self.assertNotIn("alarm", devices, scenario)
                self.assertNotIn("program_cut_to_house", devices, scenario)
                continue
            self.assertIn("alarm", devices, scenario)
            first_alarm = devices.index("alarm")
            self.assertIn("isolation_verified", devices[:first_alarm], scenario)
            self.assertLess(devices.index("program_cut_to_house"), devices.index("stage_audio_isolated"))
            self.assertEqual(devices.count("alarm"), 1, scenario)
            self.assertIn("set_ended", text)
