"""Issue #11 / V5: stage manager, performance timer and performer cues (fake actuators only).

The timer (debounced automatic start on presence and speech, monotonic, no reset on pauses, exit and resume),
the line-up (check-in, arm, advance, no-show, cancellation), the cues (5-minute spotlight marks, bounded
wrap-up light, moderate chime only with the next performer waiting; clear on exit, revocation, cancellation,
host clear and fault), the cue worker (stale switch-ons dropped, no rapid flashing, max-on bound, heartbeat
watchdog), persistence across a restart, the service inbox (stale ops never run), the gateway commands and
the presentation view. No physical light or sound is ever switched.
"""
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_authority as ba  # noqa: E402
import box2_control  # noqa: E402
import box2_gateway as gw  # noqa: E402
import box2_presentation as pr  # noqa: E402
import box2_stage as st  # noqa: E402

LOUD, QUIET = -20.0, -70.0


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Rig:
    """A stage manager on a fake clock with a fake actuator; ``run`` advances time like the render loop."""

    def __init__(self, path=None, **cfg):
        self.mono, self.wall = Clock(1000.0), Clock(1_800_000_000.0)
        self.s = st.settings({"stage": cfg})
        self.act = st.FakeActuator(self.mono)
        self.worker = st.CueWorker(self.act, self.mono, brightness=self.s["brightness"], volume=self.s["chime_volume"])
        self.events = []
        self.m = st.StageManager(self.s, self.worker, path=path, mono=self.mono, wall=self.wall,
                                 audit=lambda ev, **kw: self.events.append((ev, kw)))

    def run(self, seconds, public=True, present=True, dbfs=LOUD, mic_ok=True, step=0.1):
        n = int(round(seconds / step))
        for _ in range(n):
            self.mono.t += step
            self.wall.t += step
            self.m.tick(self.mono.t, public, present, dbfs, mic_ok)
            self.worker.step(self.mono.t)

    def op(self, _op, **args):
        return self.m.apply(_op, args)

    def lineup(self, *names, minutes=None):
        for i, n in enumerate(names):
            self.op("add", name=n, minutes=minutes)
            self.op("checkin", booking=f"w{i + 1}")

    def toggles(self):
        return [e for e in self.act.events if e[1] == "light"]

    def chimes(self):
        return [e for e in self.act.events if e[1] == "chime"]


class TimerTests(unittest.TestCase):
    def test_armed_timer_starts_on_stable_presence_and_speech_only(self):
        r = Rig()
        r.lineup("Jo Q")
        self.assertIn("armed", r.op("start"))
        r.run(10, present=True, dbfs=QUIET)
        self.assertEqual(r.m.timer, "armed", "presence alone does not start it")
        r.run(10, present=False, dbfs=LOUD)
        self.assertEqual(r.m.timer, "armed", "speech alone does not start it (crowd noise, the host)")
        r.run(10, present=True, dbfs=LOUD, mic_ok=False)
        self.assertEqual(r.m.timer, "armed", "no authorized mic: the host starts it")
        r.run(10, present=True, dbfs=LOUD, public=False)
        self.assertEqual(r.m.timer, "armed", "never outside the public stage")
        r.run(2.9, present=False)
        r.run(2.9, present=True, dbfs=LOUD)
        self.assertEqual(r.m.timer, "armed", "presence must be stable for 3 s")
        r.run(0.5, present=True, dbfs=LOUD)
        self.assertEqual(r.m.timer, "running")
        self.assertTrue(any(ev == "stage_timer_started" and kw["how"] == "auto" for ev, kw in r.events))

    def test_flickering_detection_is_debounced(self):
        r = Rig()
        r.lineup("Jo Q")
        r.op("start")
        for _ in range(30):
            r.run(1.0, present=True)
            r.run(0.2, present=False)
        self.assertEqual(r.m.timer, "armed")

    def test_monotonic_and_no_reset_on_pauses(self):
        r = Rig()
        r.lineup("Jo Q")
        r.op("start")
        r.op("timer_start")
        r.run(60)
        r.wall.t -= 3600  # the wall clock jumps back an hour (NTP): the set timer does not care
        r.run(20, present=False, dbfs=QUIET)  # into the crowd, silent, for 20 s
        r.run(40)
        self.assertAlmostEqual(r.m.elapsed(), 120.0, places=3)
        self.assertEqual(r.m.timer, "running")
        r.run(60, present=None)  # no stage picture at all (camera reconnecting): never ends a set
        self.assertEqual(r.m.timer, "running")

    def test_leaving_the_stage_ends_the_set_at_the_last_sighting_and_resume_keeps_time(self):
        r = Rig()
        r.lineup("Jo Q", "Sam R")
        r.op("start")
        r.run(5)
        self.assertEqual(r.m.timer, "running")
        start_e = r.m.elapsed()
        r.run(100)
        r.run(44.5, present=False)
        self.assertEqual(r.m.timer, "running", "44 s out of frame is still the set")
        r.run(1.0, present=False)
        self.assertEqual((r.m.timer, r.m.ended_reason), ("stopped", "left_stage"))
        self.assertAlmostEqual(r.m.elapsed(), start_e + 100, delta=0.15, msg="frozen at the last sighting")
        frozen = r.m.elapsed()
        self.assertIn("no reset", r.op("timer_start"))
        r.run(10)
        self.assertAlmostEqual(r.m.elapsed(), frozen + 10, delta=0.15)
        r.op("timer_stop")
        r.run(301, present=False, public=True)
        with self.assertRaises(st.StageError):
            r.op("timer_start")  # past the resume window

    def test_extend_and_bounds(self):
        r = Rig()
        r.lineup("Jo Q")
        r.op("start")
        self.assertIn("allotted 15:00", r.op("timer_extend", minutes=5))
        with self.assertRaises(st.StageError):
            r.op("timer_extend", minutes=11)
        for _ in range(9):
            r.op("timer_extend", minutes=5)
        with self.assertRaises(st.StageError):
            r.op("timer_extend", minutes=1)  # at most an hour
        self.assertEqual(r.m.allotted_s, 3600)


class LineupTests(unittest.TestCase):
    def test_checkin_arm_noshow_advance_remove(self):
        r = Rig()
        r.op("add", name="Jo Q")
        r.op("add", name="Sam R", minutes=5)
        r.op("add")  # a walk-up who did not opt in to their name on air
        with self.assertRaises(st.StageError):
            r.op("start")  # nobody checked in
        with self.assertRaises(st.StageError):
            r.op("checkin", booking="nope")
        for ref in ("w1", "w2", "w3"):
            r.op("checkin", booking=ref)
        with self.assertRaises(st.StageError):
            r.op("checkin", booking="w1")
        r.op("start")
        self.assertEqual(r.m.current, "w1")
        self.assertIn("w1 moved to the back", r.op("advance"))  # armed, not started: back of the line
        self.assertEqual((r.m.current, r.m.allotted_s), ("w2", 300))
        self.assertIn("w2 marked no-show", r.op("noshow"))
        self.assertEqual(r.m.current, "w3")
        r.op("timer_start")
        with self.assertRaises(st.StageError):
            r.op("noshow")  # on stage: advance instead
        r.run(30)
        msg = r.op("advance")
        self.assertIn("Set ended at 0:30", msg)
        self.assertEqual(r.m.current, "w1")
        self.assertEqual([e.state for e in r.m.queue], ["noshow", "done", "checked_in"])
        r.op("timer_start")
        r.run(5)
        self.assertIn("removed", r.op("remove", booking="w1"))
        self.assertEqual((r.m.timer, r.m.current), ("idle", None))
        self.assertIn("Nobody else is checked in.", r.op("advance"))
        with self.assertRaises(st.StageError):
            r.op("add", name="visit evil.example.com")
        with self.assertRaises(st.StageError):
            r.op("bogus")

    def test_persistence_across_a_restart(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        r = Rig(path=d / "stage.json")
        r.lineup("Jo Q", "Sam R")
        r.op("start")
        r.op("timer_start")
        r.run(90)
        r.m._save()
        self.assertEqual(stat.S_IMODE(os.stat(d / "stage.json").st_mode), 0o600)
        r2 = st.StageManager(r.s, st.CueWorker(st.FakeActuator(r.mono), r.mono), path=d / "stage.json",
                             mono=Clock(5.0), wall=Clock(r.wall.t + 20))  # new process, 20 s later
        self.assertEqual((r2.timer, r2.current, r2.restored), ("running", "w1", True))
        self.assertAlmostEqual(r2.elapsed(), 110.0, delta=0.5)
        self.assertEqual([e.state for e in r2.queue], ["on_stage", "checked_in"])
        r3 = st.StageManager(r.s, path=d / "stage.json", mono=Clock(5.0), wall=Clock(r.wall.t + 13 * 3600))
        self.assertEqual((r3.timer, r3.queue), ("idle", []), "yesterday's line-up is not restored")


class CueTests(unittest.TestCase):
    def full_set(self, waiting=True, **cfg):
        r = Rig(**cfg)
        r.lineup("Jo Q", "Sam R", minutes=15) if waiting else r.lineup("Jo Q", minutes=15)
        r.op("start")
        r.op("timer_start")
        return r

    def light_spans(self, r):
        spans, on_at = [], None
        for t, kind, val in r.act.events:
            if kind == "light" and val[0] and on_at is None:
                on_at = t
            elif kind in ("light", "clear") and (kind == "clear" or not val[0]) and on_at is not None:
                spans.append((round(on_at - 1000, 1), round(t - on_at, 1)))
                on_at = None
        return spans

    def test_marks_wrap_up_and_chime_with_the_next_performer_waiting(self):
        r = self.full_set()
        r.run(1100)
        spans = self.light_spans(r)
        starts = [s for s, _ in spans]
        self.assertEqual(len(spans), 3, spans)
        self.assertAlmostEqual(starts[0], 300, delta=0.3)
        self.assertAlmostEqual(starts[1], 600, delta=0.3)
        self.assertAlmostEqual(starts[2], 840, delta=0.3)  # wrap-up from 60 s before time
        self.assertTrue(all(2.8 <= d <= 3.3 for _, d in spans[:2]), "short pulses")
        self.assertAlmostEqual(spans[2][1], 120, delta=0.3, msg="wrap-up light bounded to 2 minutes")
        chimes = r.chimes()
        self.assertEqual(len(chimes), 3, "at most three chimes")
        self.assertEqual([round(c[0] - 1000) for c in chimes], [900, 960, 1020])
        self.assertTrue(all(c[2] <= 60 for c in chimes), "moderate volume")
        self.assertLessEqual(len(r.toggles()), 6, "no flashing")

    def test_no_chime_when_nobody_is_waiting_and_settings_are_bounded(self):
        r = self.full_set(waiting=False)
        r.run(1000)
        self.assertEqual(r.chimes(), [])
        s = st.settings({"stage": {"chime_volume": 100, "spot_pulse_s": 30, "chime_max": 10, "wrap_max_s": 999,
                                   "brightness": 1, "chime_repeat_s": 1, "actuator": "fake"}})
        self.assertEqual((s["chime_volume"], s["spot_pulse_s"], s["chime_max"], s["wrap_max_s"], s["brightness"],
                          s["chime_repeat_s"]), (60, 5, 3, 180, 10, 30))
        self.assertEqual(st.settings({})["actuator"], "fake")

    def test_cues_clear_at_once_on_exit_revocation_host_clear_and_cancellation(self):
        r = self.full_set()
        r.run(845)
        self.assertTrue(r.act.light_on, "wrap-up light on")
        r.run(3.1, present=False)
        self.assertFalse(r.act.light_on, "out of frame: off within the clear delay")
        r.run(2.5)
        self.assertTrue(r.act.light_on, "back on stage (no sooner than 2 s after it went off)")
        r.run(0.2, public=False)
        self.assertFalse(r.act.light_on, "mode left the public stage: off at once")
        r.run(2.5)
        self.assertTrue(r.act.light_on)
        r.op("cue_clear")
        r.run(0.2)
        self.assertFalse(r.act.light_on)
        r.run(100)
        self.assertEqual(r.chimes(), [], "a host clear also silences this set's chimes")
        self.assertFalse(r.act.light_on, "and the wrap-up light stays off")
        r2 = self.full_set()
        r2.run(842)
        r2.op("remove", booking="w1")
        r2.run(0.2)
        self.assertFalse(r2.act.light_on, "cancellation")
        r3 = self.full_set()
        r3.run(842)
        r3.op("advance")
        r3.run(0.2)
        self.assertFalse(r3.act.light_on, "advance")

    def test_a_fault_clears_everything_and_nothing_switches_on_again(self):
        r = self.full_set()
        r.run(299)
        r.act.fail = True
        r.run(5)
        self.assertTrue(r.worker.fault)
        self.assertEqual(r.act.events[-1][1], "clear")
        r.act.fail = False
        r.run(600)
        self.assertFalse(any(kind == "light" and val[0] for _, kind, val in r.act.events), r.act.events)
        self.assertEqual(r.m.snapshot()["cue"]["reason"], "actuator fault")


class WorkerTests(unittest.TestCase):
    def test_stale_switch_ons_are_dropped_and_offs_always_run(self):
        c = Clock(0.0)
        a = st.FakeActuator(c)
        w = st.CueWorker(a, c)
        w.want(True, now=0.0)
        c.t = 2.0
        w.heartbeat(2.0)
        w.step(2.0)
        self.assertFalse(a.light_on)
        self.assertEqual(w.stale_dropped, 1)
        w.request_chime(now=0.0)
        w.step(2.0)
        self.assertEqual([e for e in a.events if e[1] == "chime"], [], "a late chime never sounds")
        w.want(True, now=2.0)
        w.step(2.0)
        self.assertTrue(a.light_on)
        c.t = 10.0
        w.want(False, now=0.0)  # an off is never stale
        w.heartbeat(10.0)
        w.step(10.0)
        self.assertFalse(a.light_on)

    def test_no_rapid_toggling_max_on_and_heartbeat_watchdog(self):
        c = Clock(0.0)
        a = st.FakeActuator(c)
        w = st.CueWorker(a, c, max_on_s=185.0)
        for i in range(100):  # someone asks for 10 Hz flashing
            c.t = i * 0.1
            w.heartbeat(c.t)
            w.want(i % 2 == 0, now=c.t)
            w.step(c.t)
        on_switches = [e for e in a.events if e[1] == "light" and e[2][0]]
        self.assertLessEqual(len(on_switches), 5, "at most one switch-on every 2 s (0.5 Hz)")
        w.want(True, now=c.t)
        for i in range(2000):
            c.t += 0.1
            w.heartbeat(c.t)
            w.want(True, now=c.t)
            w.step(c.t)
        self.assertGreaterEqual(w.watchdog_offs, 1, "never on longer than the bound")
        c.t += 1
        w.want(True, now=c.t)
        w.heartbeat(c.t)
        w.step(c.t)
        self.assertTrue(a.light_on)
        c.t += 3.5  # the stage manager stopped ticking
        w.step(c.t)
        self.assertFalse(a.light_on)

    def test_thread_mode_stops_with_everything_off(self):
        a = st.FakeActuator()
        w = st.CueWorker(a).start(period=0.01)
        w.want(True)
        time.sleep(0.15)
        self.assertTrue(a.light_on)
        w.stop()
        self.assertFalse(a.light_on)


class PhysicalAdapterTests(unittest.TestCase):
    """The adapters' requests, against fakes. Nothing physical is switched."""

    def test_camera_spotlight_sends_only_bounded_setwhiteled(self):
        calls = []
        cam = st.CameraSpotlight(lambda cmd, p: calls.append((cmd, p)), channel=1)
        cam.light(True, 500)
        cam.clear()
        self.assertEqual(calls, [("SetWhiteLed", {"WhiteLed": {"channel": 1, "state": 1, "bright": 100}}),
                                 ("SetWhiteLed", {"WhiteLed": {"channel": 1, "state": 0, "bright": 10}})])

        def boom(cmd, p):
            raise ConnectionError("down")
        with self.assertRaises(st.ActuatorError):
            st.CameraSpotlight(boom).light(True, 50)

    def test_local_chime_is_short_soft_and_never_a_siren(self):
        import wave
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        cmds = []
        ch = st.LocalChime("plughw:1", d, runner=lambda cmd, **kw: cmds.append(cmd))
        ch.chime(100)
        self.assertEqual(cmds[0][:4], ["aplay", "-q", "-D", "plughw:1"])
        with wave.open(cmds[0][-1]) as w:
            frames = w.readframes(w.getnframes())
            self.assertAlmostEqual(w.getnframes() / w.getframerate(), 0.9, delta=0.01)
        import array
        peak = max(abs(x) for x in array.array("h", frames))
        self.assertLessEqual(peak, int(32767 * 0.6 * 0.6) + 1, "volume capped at 60")
        self.assertIsInstance(st.make_actuator(st.settings({})), st.FakeActuator)
        self.assertIsInstance(st.make_actuator(st.settings({"stage": {"actuator": "camera_spotlight"}})),
                              st.FakeActuator, "no camera connection: still fake")


class PresentationTests(unittest.TestCase):
    def test_views_follow_the_set(self):
        r = Rig()
        r.lineup("Jo Q", "Sam R")
        r.m.queue[0].promos = ["Jo Q: next show Dec 12 at box2.yurrmom.com"]
        r.op("start")
        v = r.m.presentation_view()
        self.assertEqual((v.state, v.next_performer), ("between", "Jo Q"))
        r.op("timer_start")
        r.run(60)
        v = r.m.presentation_view()
        self.assertEqual((v.state, v.performer, v.next_performer), ("performing", "Jo Q", "Sam R"))
        r.run(500)
        self.assertEqual(r.m.presentation_view().state, "wrapup")
        r.op("timer_stop")
        v = r.m.presentation_view()
        self.assertEqual((v.state, v.promos, v.next_performer),
                         ("between", ["Jo Q: next show Dec 12 at box2.yurrmom.com"], "Sam R"), "post-set bumper")
        snap = r.m.snapshot()
        self.assertEqual((snap["state"], snap["timer"], snap["next"]), ("stopped", "stopped", "w2"))
        self.assertNotIn("email", json.dumps(snap))

    def test_unnamed_performer_runs_the_timer_without_a_name(self):
        r = Rig()
        r.op("add")
        r.op("checkin", booking="w1")
        r.op("start")
        r.op("timer_start")
        r.run(10)
        p = pr.plan(time.time(), ba.OperatingMode.PUBLIC_STAGE, r.m.presentation_view(), {}, {}, [], None)
        self.assertEqual((p.phase, p.lower_third["name"]), (pr.LIVE, ""))


def start_service(testcase, home, rig):
    """A stand-in for the stream service: status.json (atomic, with the stage snapshot) and the inbox drained."""
    stop, seq = threading.Event(), [0]

    def loop():
        while not stop.is_set():
            tmp = home.paths.status.with_suffix(".tmp")
            tmp.write_text(json.dumps({"state": "running", "stage_manager": rig.m.snapshot()}))
            tmp.replace(home.paths.status)
            seq[0] = st.drain(rig.m, home.paths.home, home.state(), seq[0])
            time.sleep(0.05)
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    testcase.addCleanup(lambda: (stop.set(), t.join(2)))
    time.sleep(0.15)


class CliAndConsoleTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")
        self.c = box2_control.Control(self.home.paths, origin="cli")

    def cli(self, command, *argv):
        import contextlib
        import io
        import box2_stage_cli
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = box2_stage_cli.main(command, list(argv), self.c)
        return rc, buf.getvalue()

    def test_cli(self):
        import box2_stage_cli
        self.assertIn("not running", self.cli("lineup")[1])
        rig = Rig()
        start_service(self, self.home, rig)
        self.assertIn("Added w1 (Jo Q), 5 min", self.cli("lineup", "add", "Jo Q", "--minutes", "5")[1])
        self.assertIn("Added w2, 10 min", self.cli("lineup", "add")[1])
        self.cli("lineup", "checkin", "w1")
        self.assertIn("armed", self.cli("lineup", "start")[1])
        self.assertIn("Timer started", self.cli("timer", "start")[1])
        self.assertIn("allotted 7:00", self.cli("timer", "extend", "2")[1])
        self.assertIn("Cues cleared", self.cli("cue", "clear")[1])
        time.sleep(0.15)
        out = self.cli("lineup", "status")[1]
        self.assertIn("Set running 0:00 of 7:00", out)
        self.assertIn("actuator fake", out)
        self.assertIn("w2 (name not shown on air) [waiting; 10 min]", self.cli("lineup", "list")[1])
        for bad in (("timer", "extend", "x"), ("timer", "jump"), ("cue", "on"), ("lineup", "bogus"),
                    ("lineup", "checkin")):
            with self.assertRaises(box2_control.CommandError, msg=bad):
                self.cli(*bad)
        with self.assertRaisesRegex(box2_control.CommandError, "not in tonight's line-up"):
            self.cli("lineup", "checkin", "w9")
        self.assertTrue(box2_stage_cli.status_text(self.c).startswith("Set running"))

    def test_console_stage_card_and_actions(self):
        try:
            from tools.jetson.tests.test_m5_console import ConsoleTestBase
        except ImportError:  # pragma: no cover
            from tests.test_m5_console import ConsoleTestBase  # type: ignore
        base = ConsoleTestBase("setUp")
        base.setUp()
        self.addCleanup(base.doCleanups)
        base.login()
        rig = Rig()
        start_service(self, base.home, rig)
        resp, body = base.post("/action/stage-add", {"name": "Jo <Q>", "minutes": "8"}, accept_json=True)
        self.assertEqual(resp.status, 200, body)
        self.assertIn("Added w1 (Jo <Q>)", json.loads(body)["message"])
        for action, fields in (("stage-checkin", {"booking": "w1"}), ("stage-start", {}), ("timer-start", {})):
            resp, body = base.post(f"/action/{action}", fields, accept_json=True)
            self.assertEqual(resp.status, 200, (action, body))
        resp, body = base.post("/action/timer-extend", {"minutes": "lots"}, accept_json=True)
        self.assertEqual(resp.status, 409)
        time.sleep(0.15)
        _, page = base.request("GET", "/")
        self.assertIn(b"Set running: 0:00 of 8:00 \xc2\xb7 Jo &lt;Q&gt;", page)
        self.assertIn(b"Cue light off (fake)", page)
        self.assertNotIn(b"Jo <Q>", page)
        resp, body = base.post("/action/cue-clear", accept_json=True)
        self.assertEqual(json.loads(body)["message"], "Cues cleared.")


class InboxAndGatewayTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")
        self.rig = Rig()
        self.stop = threading.Event()
        self.seq = 0

    def service(self):
        """A stand-in for the stream service: a fresh status.json and the inbox drained every 50 ms."""
        def loop():
            while not self.stop.is_set():
                tmp = self.home.paths.status.with_suffix(".tmp")  # atomic, as the service writes it
                tmp.write_text(json.dumps({"state": "running"}))
                tmp.replace(self.home.paths.status)
                self.seq = st.drain(self.rig.m, self.home.paths.home, self.home.state(), self.seq)
                time.sleep(0.05)
        t = threading.Thread(target=loop, daemon=True)
        t.start()
        self.addCleanup(lambda: (self.stop.set(), t.join(2)))
        time.sleep(0.1)

    def test_no_service_no_op_and_stale_ops_never_run(self):
        with self.assertRaisesRegex(box2_control.CommandError, "not running"):
            st.request(self.home.paths, "add", {"name": "Jo"})
        g = gw.Gateway(self.home.paths)
        r = g.execute(gw.Principal.owner("cli", "owner"), "cue.clear", {})
        self.assertFalse(r.ok)
        self.assertIn("switch it off in the camera app", r.message)
        # an op queued 25 s ago (the service was busy or restarting) is answered "expired", never executed
        box2_control.mutate_state(self.home.paths, lambda s: s.update(
            stage_seq=1, stage_ops=[{"seq": 1, "op": "add", "args": {"name": "Jo"}, "epoch": time.time() - 25}]))
        self.seq = st.drain(self.rig.m, self.home.paths.home, self.home.state(), 0)
        self.assertEqual(self.rig.m.queue, [])
        resp = json.loads((self.home.paths.home / "stage" / "responses.json").read_text())["1"]
        self.assertFalse(resp["ok"])
        self.assertIn("not executed", resp["message"])
        self.assertEqual(st.drain(self.rig.m, self.home.paths.home, self.home.state(), self.seq), 1, "never twice")

    def test_gateway_ops_through_the_inbox_with_grants(self):
        self.service()
        owner = gw.Principal.owner("console", "host")
        g = gw.Gateway(self.home.paths)
        self.assertIn("Added w1 (Jo Q)", g.execute(owner, "stage.add", {"name": "Jo Q", "minutes": 8}).message)
        self.assertTrue(g.execute(owner, "stage.add", {"name": "Sam R"}).ok)
        self.assertIn("checked in", g.execute(owner, "stage.checkin", {"booking": "w1"}).message)
        r = g.execute(owner, "stage.checkin", {"booking": "w9"})
        self.assertEqual((r.ok, r.reason), (False, "refused_by_command"))
        self.assertIn("armed", g.execute(owner, "stage.start", {}).message)
        self.assertIn("w1 Jo Q [checked in; 8 min] <- current", g.execute(owner, "stage.list", {}).message)
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["gateway"] = {"sources": {"website": {"enabled": True}, "twitch": {"enabled": True}}}
        self.home.paths.config.write_text(json.dumps(cfg))
        web = gw.Principal("website", "website:host")
        mod = gw.Principal("twitch", "twitch:77", frozenset({"moderator"}))
        self.assertEqual(g.execute(web, "timer.start", {}).reason, "capability")
        self.assertEqual(g.execute(mod, "stage.advance", {}).reason, "capability")
        g.ledger.grant("website:host", "timer.control", "owner", time.time(), time.time() + 3600)
        self.assertIn("Timer started", g.execute(web, "timer.start", {}).message)
        self.assertEqual(self.rig.m.timer, "running")
        r = g.execute(mod, "cue.clear", {})
        self.assertEqual((r.ok, r.message), (True, "Done."), "a moderator may clear cues; chat hears only Done.")
        g.ledger.grant("twitch:77", "stage.manage", "owner", time.time(), time.time() + 3600)
        r = g.execute(mod, "stage.list", {})
        self.assertFalse(r.ok)
        self.assertIn("not posted in chat", r.message)
        cid, args = gw.parse_chat("!b2 extend 5")
        self.assertEqual((cid, args["minutes"]), ("timer.extend", "5"))
        self.assertIn("allotted 13:00", g.execute(web, cid, {"minutes": args["minutes"]}).message)
        self.assertFalse(g.execute(web, "timer.extend", {"minutes": 60}).ok)
        log = self.home.paths.audit.read_text()
        self.assertNotIn("Jo Q", log, "names are never in the gateway audit")


class ServiceHookTests(unittest.TestCase):
    def test_tick_fault_clears_cues(self):
        import box2_stream
        r = Rig()
        r.lineup("Jo Q")
        r.op("start")
        r.op("timer_start")
        fake = SimpleNamespace(current_mode=ba.OperatingMode.PUBLIC_STAGE, current_view_mode="stage",
                               _stage_presence=True, authorities=SimpleNamespace(room_audio=True),
                               audio_mixer=SimpleNamespace(stage_mic_enabled=True, _raw_pre_mix_dbfs=-30.0),
                               stage_manager=r.m, _stage_error_logged=False)
        box2_stream.DirectorStream._tick_stage(fake, r.mono.t + 0.1)
        self.assertEqual(r.m.timer, "running")
        self.assertFalse(fake._stage_error_logged, "a normal tick is not a fault")
        del fake.audio_mixer._raw_pre_mix_dbfs
        cleared = []
        r.worker.clear = lambda: cleared.append(1)
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            box2_stream.DirectorStream._tick_stage(fake, r.mono.t + 0.2)  # no _raw_pre_mix_dbfs: a fault
        self.assertTrue(cleared)
        self.assertTrue(fake._stage_error_logged)
        with self.assertRaises(ValueError):
            box2_stream.DirectorStream._camera_set(SimpleNamespace(), "AudioAlarmPlay", {})


if __name__ == "__main__":
    unittest.main()
