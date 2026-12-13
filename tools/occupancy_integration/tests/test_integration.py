"""Occupancy integration candidate: calibration file, detector adapters and sampler, the microphone gate,
stage-event consumers, and replay of synthetic and sanitized recorded evidence."""
from __future__ import annotations

import dataclasses
import json
import tempfile
import threading
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import cv2
import numpy as np

from tools.occupancy_integration import calibration as K
from tools.occupancy_integration import detector as Dt
from tools.occupancy_integration import gate as G
from tools.occupancy_integration import replay as Rp
from tools.stage_occupancy.policy import (OCCUPIED, UNKNOWN, VACANT, Authority, FloorCalibration, Observation,
                                          OccupancyPolicy, PersonBox)

TZ = ZoneInfo("America/New_York")
FLOOR = FloorCalibration("wide", ((0.05, 0.55), (0.95, 0.55), (0.95, 0.98), (0.05, 0.98)))
STANDING = PersonBox(0.45, 0.25, 0.10, 0.65, 0.9)       # footpoint (0.50, 0.90)
SITTING = PersonBox(0.44, 0.55, 0.12, 0.33, 0.8)        # footpoint (0.50, 0.88): lower box, back turned, no face
OFF_STAGE = PersonBox(0.45, 0.10, 0.10, 0.40, 0.9)      # footpoint (0.50, 0.50): above the floor's edge
PUBLIC = Authority("public_stage", True, True)
FIXTURE = Path(__file__).resolve().parents[2] / "m0" / "tests" / "fixtures" / "dec11_caption_gaps_sanitized.json"


def gate(auth=PUBLIC, bus=None):
    return G.OccupancyGate(OccupancyPolicy([FLOOR]), lambda now: auth if not callable(auth) else auth(now), bus)


def feed(g, t0, t1, persons, view="wide", hz=5.0):
    t = t0
    while t < t1 - 1e-9:
        g.observe(Observation(round(t, 3), view, tuple(persons)))
        t += 1.0 / hz
    return t


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "p" / "stage_floor.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_set_list_remove_and_mode(self):
        self.assertEqual(K.load(self.path), [])                        # missing file: no calibrated view
        K.set_view(self.path, "wide", K.parse_points("0.05,0.55 0.95,0.55 0.95,0.98 0.05,0.98"), "Owner",
                   date(2026, 12, 13))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        cals = K.load(self.path)
        self.assertEqual((cals[0].view_id, len(cals[0].polygon)), ("wide", 4))
        self.assertTrue(cals[0].contains(0.5, 0.9))
        K.set_view(self.path, "wide", K.parse_points("0.1,0.6 0.9,0.6 0.9,0.95"), "Owner")      # replaces
        self.assertEqual(len(K.load(self.path)), 1)
        self.assertTrue(K.remove_view(self.path, "wide"))
        self.assertFalse(K.remove_view(self.path, "wide"))

    def test_refusals(self):
        for bad in ("0.1,0.2 0.3,0.4", "x,y 1,1 0,0", "0.1,0.2 1.5,0.4 0.3,0.9"):
            with self.assertRaises((K.CalibrationError, ValueError)):
                K.set_view(self.path, "v", K.parse_points(bad), "Owner")
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"format": K.FORMAT, "version": 1,
                                         "views": [{"view_id": "v", "polygon": [[0, 0], [1, 0], [1, 1]]}]}))
        with self.assertRaises(K.CalibrationError):                       # who measured it, and when
            K.load(self.path)
        self.path.write_text("{")
        with self.assertRaises(K.CalibrationError):
            K.load(self.path)

    def test_overlay_is_private(self):
        still = Path(self._tmp.name) / "still.jpg"
        cv2.imwrite(str(still), np.full((180, 320, 3), 90, np.uint8))
        out = K.overlay(still, FLOOR, Path(self._tmp.name) / "check.jpg")
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        img = cv2.imread(str(out))
        self.assertGreater(int(img[150, 160, 1]), int(img[150, 160, 0]))   # the floor is shaded green
        with self.assertRaises(K.CalibrationError):
            K.overlay(Path(self._tmp.name) / "missing.jpg", FLOOR, Path(self._tmp.name) / "x.jpg")


class FakeNet:
    def __init__(self, out):
        self.out = out

    def setInput(self, blob):
        self.blob = blob

    def forward(self):
        return self.out


class DetectorTests(unittest.TestCase):
    def test_dnn_parser_keeps_people_above_threshold(self):
        out = np.array([[[[0, 1, 0.9, 0.40, 0.20, 0.60, 0.95],      # person
                          [0, 1, 0.2, 0.10, 0.10, 0.20, 0.30],      # too unsure
                          [0, 3, 0.9, 0.10, 0.10, 0.30, 0.30],      # another class
                          [0, 1, 0.7, -0.1, 0.50, 0.20, 1.20]]]],   # clipped to the picture
                       np.float32)
        det = Dt.DnnDetector(net=FakeNet(out))
        boxes = det.detect(np.zeros((360, 640, 3), np.uint8))
        self.assertEqual(len(boxes), 2)
        self.assertAlmostEqual(boxes[0].footpoint[0], 0.5, places=3)
        self.assertAlmostEqual(boxes[0].footpoint[1], 0.95, places=3)
        self.assertTrue(all(0 <= b.x and b.x + b.w <= 1 and b.y + b.h <= 1 for b in boxes))
        with self.assertRaises(ValueError):
            Dt.DnnDetector(net=FakeNet(np.zeros((1, 5), np.float32))).detect(np.zeros((10, 10, 3), np.uint8))

    def test_hog_runs_and_returns_normalised_boxes(self):
        frame = np.full((360, 640, 3), 60, np.uint8)
        cv2.rectangle(frame, (300, 80), (340, 300), (200, 200, 200), -1)
        cv2.circle(frame, (320, 60), 20, (200, 200, 200), -1)
        det = Dt.HogDetector()
        t0 = time.perf_counter()
        boxes = det.detect(frame)
        self.hog_ms = (time.perf_counter() - t0) * 1000
        for b in boxes:
            self.assertTrue(0 <= b.x <= 1 and 0 <= b.y <= 1 and 0 <= b.confidence <= 1)

    def test_sampler_rate_drop_failure_and_capture_time_view(self):
        got, lock = [], threading.Lock()
        release = threading.Event()

        class Slow:
            calls = 0

            def detect(self, frame):
                Slow.calls += 1
                if Slow.calls == 2:
                    release.wait(2)                    # the second detection is slow
                if Slow.calls == 3:
                    raise RuntimeError("detector crashed")
                return [STANDING]

        view = {"v": ("wide", False)}
        clock = {"t": 0.0}
        s = Dt.Sampler(Slow(), lambda o: (lock.acquire(), got.append(o), lock.release()), lambda: view["v"],
                       hz=5, clock=lambda: clock["t"]).start()
        try:
            frame = np.zeros((1080, 1920, 3), np.uint8)
            costs = []
            for k in range(30):                        # 1 s of a 30 fps render loop
                clock["t"] = k / 30
                c0 = time.perf_counter()
                s.offer(frame)
                costs.append(time.perf_counter() - c0)
                if k == 9:
                    view["v"] = ("other-view", True)   # changes after the second frame was taken
                time.sleep(0.002)
            release.set()
            time.sleep(0.3)
            clock["t"] = 2.0
            s.offer(frame)
            time.sleep(0.3)
        finally:
            s.stop()
        self.assertLessEqual(s.taken, 7)               # 5 Hz, never every frame
        self.assertGreater(s.dropped, 0)               # offered while busy: dropped, not queued
        self.assertEqual(s.failed, 1)
        self.assertEqual(got[1].view_id, "wide")       # the view when the frame was taken
        self.assertIsNone(got[2].view_id)              # a crash is not usable evidence, never "empty"
        self.assertLess(sorted(costs)[len(costs) // 2], 0.01)   # the render loop pays a resize, not a detection
        self.assertEqual(got[0].persons[0], STANDING)


class GateTests(unittest.TestCase):
    def test_on_stage_open_off_stage_closed(self):
        g = gate()
        self.assertEqual(g.mic_target(0.0), 0.0)                       # no evidence yet
        t = feed(g, 0.0, 1.0, [STANDING])
        self.assertEqual(g.mic_target(t), 1.0)
        t = feed(g, t, t + 60.0, [SITTING])                            # sitting, back turned, no face: still open
        self.assertEqual(g.mic_target(t), 1.0)
        t = feed(g, t, t + 1.0, [OFF_STAGE])                           # walked off the floor
        self.assertEqual(g.mic_target(t), 0.0)
        self.assertEqual(g.policy.state, VACANT)

    def test_authority_and_provenance_always_win(self):
        auth = {"a": PUBLIC}
        g = gate(lambda now: auth["a"])
        t = feed(g, 0.0, 1.0, [STANDING])
        self.assertEqual(g.mic_target(t), 1.0)
        for a in (Authority("private_rehearsal", True, True), Authority("standby", True, True),
                  Authority("public_stage", False, True), Authority("public_stage", True, False)):
            auth["a"] = a
            self.assertEqual(g.mic_target(t), 0.0, a)
            self.assertFalse(g.captions_allowed(t))

    def test_speech_never_opens_and_alarms_are_information_only(self):
        bus = G.EventBus()
        seen = []
        bus.subscribe(seen.append)
        g = gate(bus=bus)
        feed(g, 0.0, 2.0, [])                                          # an empty stage
        alarm = g.note_speech(2.0, -15.0)
        self.assertIsNotNone(alarm)
        self.assertEqual(g.mic_target(2.0), 0.0)
        self.assertIsNone(g.note_speech(3.0, -15.0))                   # rate limited
        self.assertIsNone(g.note_speech(40.0, -60.0))                  # quiet: nothing
        self.assertIn(G.SPEECH_ALARM, [getattr(e, "kind", "") for e in seen])
        priv = gate(Authority("private_rehearsal", True, True))
        self.assertIsNone(priv.note_speech(1.0, -10.0))                # closed for another reason: no alarm

    def test_stale_evidence_and_failed_detector_close(self):
        g = gate()
        t = feed(g, 0.0, 2.0, [STANDING])
        self.assertEqual(g.mic_target(t), 1.0)
        g.observe(Observation(t + 0.2, None, ()))                     # a crashed detector
        self.assertEqual(g.mic_target(t + 1.3), 0.0)
        self.assertEqual(g.policy.state, UNKNOWN)

    def test_events_are_frozen_and_failing_subscribers_are_contained(self):
        bus = G.EventBus()
        bus.subscribe(lambda e: 1 / 0)
        captured = []
        bus.subscribe(captured.append)
        g = gate(bus=bus)
        feed(g, 0.0, 1.0, [STANDING])
        self.assertGreaterEqual(bus.errors, 1)
        self.assertEqual(captured[0].kind, "stage_entered")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            captured[0].state = VACANT
        self.assertEqual(g.policy.state, OCCUPIED)

    def test_set_timer_recording_offer_and_log(self):
        with tempfile.TemporaryDirectory() as d:
            bus = G.EventBus()
            timer, offer = G.SetTimer(), G.RecordingOffer()
            base = datetime(2026, 12, 18, 21, 0, tzinfo=TZ).timestamp()
            log = G.OccupancyLog(Path(d) / "occ", wall=lambda t: base + t, tz=TZ)
            for c in (timer, offer, log):
                bus.subscribe(c)
            g = gate(bus=bus)
            t = feed(g, 0.0, 10.0, [STANDING])
            self.assertIsNotNone(offer.offered_at)
            self.assertGreater(timer.elapsed(t), 9.0)
            g.observe(Observation(t + 0.1, None, ()))
            g.decide(t + 1.5)                                           # unknown: the timer pauses
            paused = timer.elapsed(t + 5)
            self.assertAlmostEqual(paused, timer.elapsed(t + 50), places=3)
            t = feed(g, t + 2.0, t + 4.0, [STANDING])
            feed(g, t, t + 1.0, [OFF_STAGE])
            self.assertEqual(len(timer.sets), 1)
            self.assertIsNone(offer.offered_at)
            self.assertFalse([n for n in dir(offer) if "record" in n.lower() and callable(getattr(offer, n))])
            f = Path(d) / "occ" / "2026-12-18.jsonl"
            self.assertEqual(f.stat().st_mode & 0o777, 0o600)
            kinds = [json.loads(x)["event"] for x in f.read_text().splitlines()]
            self.assertEqual(kinds[0], "stage_entered")
            self.assertIn("stage_left", kinds)

    def test_detector_thread_and_mixer_thread_together(self):
        g = gate()
        errors = []
        stop = threading.Event()
        clock0 = time.monotonic()

        def detector():
            while not stop.is_set():
                try:
                    g.observe(Observation(time.monotonic() - clock0, "wide", (STANDING,)))
                except Exception as exc:
                    errors.append(exc)
                time.sleep(0.02)

        th = threading.Thread(target=detector)
        th.start()
        opened = 0
        try:
            end = time.time() + 1.0
            while time.time() < end:
                opened += g.mic_target(time.monotonic() - clock0) == 1.0
                time.sleep(0.005)
        finally:
            stop.set()
            th.join()
        self.assertEqual(errors, [])
        self.assertGreater(opened, 0)


class ReplayTests(unittest.TestCase):
    def test_synthetic_walk_on_perform_leave(self):
        rows = [{"t": 0.0, "authority": {"mode": "public_stage", "room_audio": True, "provenance": True}},
                {"t": 0.0, "present": False}, {"t": 5.0, "present": True}, {"t": 125.0, "present": False}]
        t = 0.0
        while t < 130.0:
            if t < 5.0 or t >= 125.0:
                persons = [[OFF_STAGE.x, OFF_STAGE.y, OFF_STAGE.w, OFF_STAGE.h, 0.9]] if t >= 125.0 else []
            elif 40.0 <= t < 100.0:
                persons = [[SITTING.x, SITTING.y, SITTING.w, SITTING.h, 0.8]]
            else:
                persons = [[STANDING.x, STANDING.y, STANDING.w, STANDING.h, 0.9]]
            rows.append({"t": round(t, 2), "obs": {"view": "wide", "persons": persons}})
            if 10 <= t < 120 and int(t * 5) % 25 == 0:
                rows.append({"t": round(t, 2), "speech_dbfs": -20.0})
            t += 0.2
        rep = Rp.run(rows, [FLOOR])
        self.assertLessEqual(rep.present_closed_s, 1.0)                 # the entry bound only
        self.assertEqual(rep.present_closed_episodes, 1)
        self.assertLessEqual(rep.absent_open_s, 0.8)                     # the exit bound only
        self.assertEqual(rep.sound_closed, 0)

    def test_dec11_model_depends_on_body_detection(self):
        fx = json.loads(FIXTURE.read_text())
        night = datetime(2026, 12, 11, 20, 0, tzinfo=TZ)
        presence = Rp.parse_presence("21:03-22:28", night)
        gaps = [tuple(Rp.parse_presence(g, night)[0]) for g in fx["gaps"]]
        seen = Rp.run(Rp.dec11_lines(fx, presence, "none"), [Rp.DEC11_FLOOR])
        closed = [ln for ln in Rp.gap_lines(seen, gaps)]
        self.assertTrue(all("closed for 0 of" in ln for ln in closed), closed)
        self.assertLessEqual(seen.present_closed_s, 1.0)
        worst = Rp.run(Rp.dec11_lines(fx, presence, "face"), [Rp.DEC11_FLOOR])
        self.assertGreater(worst.present_closed_s, 350.0)                # if the body is missed when the face is
        self.assertGreater(worst.alarms, 0)                              # the console would have said so

    def test_presence_parsing(self):
        night = datetime(2026, 12, 11, 20, 0, tzinfo=TZ)
        (a, b), = Rp.parse_presence("23:50-00:20", night)
        self.assertAlmostEqual(b - a, 1800.0)
        with self.assertRaises(ValueError):
            Rp.parse_presence("", night)
        with self.assertRaises(ValueError):
            Rp.parse_presence("22:00-21:00", night)


if __name__ == "__main__":
    unittest.main()
