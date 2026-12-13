"""R2 integration candidate (stage gate): occupancy decides the stage microphone, the stage director's hold.

Unit rules, the hooks' place in the render loop and the mixer, the real mixer loop on a synthetic tone, and the
real renderer's dry run with a hold (local files only, synthetic sources, never the network or a device)."""
from __future__ import annotations

import ast
import inspect
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from tools.jetson import box2_occupancy_policy as OP
from tools.jetson import box2_stage_gate as G

REPO = Path(__file__).resolve().parents[3]
STREAM = REPO / "tools" / "jetson" / "box2_stream.py"
VIEW = "stage@5"
CAL = {"views": [{"view_id": VIEW, "polygon": [[0.1, 0.5], [0.9, 0.5], [0.9, 0.98], [0.1, 0.98]],
                  "measured_by": "synthetic", "measured_on": "test"}]}
ON_FLOOR = OP.PersonBox(0.4, 0.3, 0.2, 0.5, 0.9)       # footpoint (0.5, 0.8): on the floor
OFF_FLOOR = OP.PersonBox(0.4, 0.0, 0.2, 0.3, 0.9)      # footpoint (0.5, 0.3): beside the stage


class FixedDetector:
    def __init__(self, boxes):
        self.boxes = list(boxes)
        self.calls = 0

    def detect(self, frame):
        self.calls += 1
        return list(self.boxes)


class FailingDetector:
    def detect(self, frame):
        raise RuntimeError("detector failed")


def write_hold(folder: Path, hold=True, set_id="s1", t=None):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "stage_hold.json").write_text(json.dumps({"v": 1, "hold": hold, "set": set_id,
                                                         "t": time.time() if t is None else t}))


class OffTests(unittest.TestCase):
    def test_both_switches_off_is_todays_behaviour_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "stage"
            write_hold(folder)
            g = G.StageGate.from_config({"stage_gate": {"folder": str(folder)}})
            self.assertFalse(g.occupancy_on or g.hold_on)
            self.assertTrue(g.onstage(True))
            self.assertFalse(g.onstage(False))
            self.assertFalse(g.hold_active())                 # the hold file is not even read
            g.write_ack(0.0)
            self.assertFalse((folder / "stage_hold_ack.json").exists())
            g.offer(np.zeros((360, 640, 3), np.uint8), 1.0, "stage", 5, False)   # no detector, no error
            self.assertEqual(g.snapshot(), {"occupancy": False, "hold_switch": False, "errors": 0})

    def test_empty_or_odd_config_is_off(self):
        for cfg in ({}, {"stage_gate": None}, {"stage_gate": "on"}, []):
            g = G.StageGate.from_config(cfg)
            self.assertFalse(g.occupancy_on or g.hold_on, cfg)


class OccupancyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.cal = self.dir / "stage_floor.json"
        self.cal.write_text(json.dumps(CAL))
        self.t = [100.0]
        self.g = G.StageGate(occupancy=True, calibration=self.cal, folder=self.dir / "stage",
                             detector=FixedDetector([]), mono=lambda: self.t[0], start_thread=False)

    def see(self, boxes, seconds, view=VIEW, step=0.2):
        end = self.t[0] + seconds
        while self.t[0] < end - 1e-9:
            self.g._observe(OP.Observation(self.t[0], view, tuple(boxes)))
            self.t[0] += step

    def test_no_calibration_keeps_the_microphone_closed_even_when_a_face_is_framed(self):
        g = G.StageGate(occupancy=True, calibration=None, detector=FixedDetector([]), start_thread=False)
        self.assertIn("no stage floor calibration", g.reason)
        self.assertFalse(g.onstage(True))

    def test_occupied_without_a_face(self):
        self.see([ON_FLOOR], 1.0)
        self.assertEqual(self.g.state(), OP.OCCUPIED)
        self.assertTrue(self.g.onstage(False))           # turned away, reading, kneeling: still on stage

    def test_leaving_the_floor_closes_even_with_a_face_framed(self):
        self.see([ON_FLOOR], 1.0)
        self.see([OFF_FLOOR], 1.0)
        self.assertEqual(self.g.state(), OP.VACANT)
        self.assertFalse(self.g.onstage(True))

    def test_an_uncalibrated_camera_state_is_not_evidence(self):
        self.see([ON_FLOOR], 2.0, view="stage@10")       # the tracker zoomed in: no calibration for it
        self.assertEqual(self.g.state(), OP.UNKNOWN)
        self.assertFalse(self.g.onstage(True))

    def test_stale_evidence_closes(self):
        self.see([ON_FLOOR], 1.0)
        self.t[0] += 1.5                                  # the detector stopped answering
        self.assertEqual(self.g.state(), OP.UNKNOWN)
        self.assertFalse(self.g.onstage(True))

    def test_speech_is_not_an_input(self):
        self.assertEqual(list(inspect.signature(G.StageGate.onstage).parameters), ["self", "framed"])
        src = Path(G.__file__).read_text().lower()
        for word in ("caption", "utterance", "transcript", "asr", "speech_"):
            self.assertNotIn(word, src.split('"""', 2)[2], word)

    def test_missing_helpers_fail_closed(self):
        with mock.patch.object(G, "OP", None):
            g = G.StageGate(occupancy=True, calibration=self.cal, start_thread=False)
        self.assertIn("occupancy unavailable", g.reason)
        self.assertFalse(g.onstage(True))

    def test_a_bad_calibration_fails_closed(self):
        self.cal.write_text('{"views": [{"view_id": "stage@5", "polygon": [[0, 0], [2, 2]]}]}')
        g = G.StageGate(occupancy=True, calibration=self.cal, start_thread=False)
        self.assertIn("occupancy unavailable", g.reason)
        self.assertFalse(g.onstage(True))

    def test_the_real_sampler_thread_with_a_body_on_the_floor(self):
        g = G.StageGate(occupancy=True, calibration=self.cal, detector=FixedDetector([ON_FLOOR]), hz=10)
        self.addCleanup(g.stop)
        frame = np.zeros((360, 640, 3), np.uint8)
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            g.offer(frame, time.monotonic(), "stage", 5, False)
            time.sleep(0.05)
        self.assertEqual(g.state(), OP.OCCUPIED)
        self.assertGreater(g.snapshot()["detector"]["taken"], 5)

    def test_a_failing_detector_is_never_evidence(self):
        g = G.StageGate(occupancy=True, calibration=self.cal, detector=FailingDetector(), hz=10)
        self.addCleanup(g.stop)
        frame = np.zeros((360, 640, 3), np.uint8)
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            g.offer(frame, time.monotonic(), "stage", 5, False)
            time.sleep(0.05)
        self.assertEqual(g.state(), OP.UNKNOWN)
        self.assertFalse(g.onstage(True))
        self.assertGreater(g.snapshot()["detector"]["failed"], 0)

    def test_a_moving_camera_is_not_evidence(self):
        g = G.StageGate(occupancy=True, calibration=self.cal, detector=FixedDetector([ON_FLOOR]), hz=10)
        self.addCleanup(g.stop)
        frame = np.zeros((360, 640, 3), np.uint8)
        end = time.monotonic() + 1.0
        while time.monotonic() < end:
            g.offer(frame, time.monotonic(), "stage", 5, True)
            time.sleep(0.05)
        self.assertNotEqual(g.state(), OP.OCCUPIED)


class HoldTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "stage"
        self.m, self.w = [10.0], [1_000_000.0]
        self.g = G.StageGate(hold=True, folder=self.folder, mono=lambda: self.m[0], wall=lambda: self.w[0],
                             start_thread=False)

    def later(self, s):
        self.m[0] += s
        self.w[0] += s

    def ack(self):
        return json.loads((self.folder / "stage_hold_ack.json").read_text())

    def test_a_fresh_hold_is_active_and_takes_the_stage_microphone_off(self):
        write_hold(self.folder, t=self.w[0])
        self.assertTrue(self.g.hold_active())
        self.assertFalse(self.g.onstage(True))

    def test_a_hold_the_director_stops_refreshing_lapses(self):
        write_hold(self.folder, t=self.w[0])
        self.assertTrue(self.g.hold_active())
        self.later(G.HOLD_STALE_S + 1)
        self.assertFalse(self.g.hold_active())
        self.assertTrue(self.g.onstage(True))            # back to what the broadcast allows; the hold never grants

    def test_a_released_or_malformed_hold_is_not_a_hold(self):
        write_hold(self.folder, hold=False, t=self.w[0])
        self.assertFalse(self.g.hold_active())
        self.later(1)
        (self.folder / "stage_hold.json").write_text('{"v": 1, "hold": true, "t": "noon"}')
        self.assertFalse(self.g.hold_active())
        self.assertGreaterEqual(self.g.errors, 1)
        self.later(1)
        (self.folder / "stage_hold.json").write_text('{"v": 2, "hold": true, "t": %f}' % self.w[0])
        self.assertFalse(self.g.hold_active())

    def test_the_acknowledgement_reports_what_was_drawn(self):
        write_hold(self.folder, t=self.w[0])
        self.assertTrue(self.g.hold_active())
        self.later(0.1)
        self.g.note_private_frame(self.m[0])
        self.g.write_ack(0.0)
        a = self.ack()
        self.assertEqual((a["set"], a["room_frames_since_hold"], a["house_frame_since_hold"], a["mic_gate"]),
                         ("s1", False, True, 0.0))
        self.assertEqual(os.stat(self.folder / "stage_hold_ack.json").st_mode & 0o777, 0o600)
        self.later(0.1)
        self.g.offer(np.zeros((360, 640, 3), np.uint8), self.m[0], "stage", 5, False)   # a room frame drawn
        self.g.write_ack(0.0)
        self.assertTrue(self.ack()["room_frames_since_hold"])

    def test_no_acknowledgement_without_a_hold(self):
        self.g.write_ack(0.0)
        self.assertFalse((self.folder / "stage_hold_ack.json").exists())


def _run_worker_src() -> str:
    tree = ast.parse(STREAM.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "run_worker":
            return ast.get_source_segment(STREAM.read_text(), node)
    raise AssertionError("run_worker not found")


class HookPlacementTests(unittest.TestCase):
    def test_render_loop(self):
        src = _run_worker_src()
        first = src.index("stage_hold = self.stage_gate.hold_active()")
        branch = src.index("or not room_frame or stage_hold:")
        held = src.index("and self._held_canvas is not None and room_frame and not stage_hold:")
        private = src.index("self.stage_gate.note_private_frame(cur_mono)")
        offer = src.index("self.stage_gate.offer(frame, cur_mono")
        faces = src.index("if is_fresh and self.authorities.face_tracking:")
        self.assertTrue(first < branch < held < private < offer < faces)

    def test_mixer(self):
        s = STREAM.read_text()
        self.assertIn("onstage_getter=(lambda: self.stage_gate.onstage(self._is_performer_framed)),", s)
        chain = s.index("isolating = bool(isolate is not None and isolate())")
        self.assertLess(chain, s.index('elif cur_view == "privacy":\n                    target_mic_gate'))
        self.assertIn("if not self.mic_verdict.authorized or isolating:\n                    target_mic_gate = 0.0", s)
        self.assertIn("(0.08 if isolating else 0.65)", s)
        self.assertIn("self.audio_mixer.isolate_getter = self.stage_gate.hold_active", s)
        self.assertIn("self.audio_mixer._gate_mic_offstage, self.audio_mixer._offstage_mic_scale = True, 0.0", s)


class MixerLoopTests(unittest.TestCase):
    """The real mixer thread on a synthetic 440 Hz tone as the stage microphone (a local file)."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls._tmp.name)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=60",
                        "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=10:d=60", "-c:v", "libx264", "-c:a", "aac",
                        "-shortest", str(cls.home / "mic.flv")], check=True, timeout=120)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def make(self, **cfg):
        from tools.jetson import box2_stream as bs
        self.st = {"on": True, "iso": False}
        base = {"radio_control_enabled": False, "stage_mic_enabled": True, "gate_mic_offstage": True,
                "nvr_mac": "02:00:00:00:00:01", "nvr_channel": 0, "music_dir": str(self.home / "m"),
                "ads_dir": str(self.home / "a"), "stage_beds_dir": str(self.home / "b")}
        base.update(cfg)
        auth = SimpleNamespace(room_audio=True, asr=False, captions=False)
        m = bs.BroadcastAudioMixer(cfg=base, authority_getter=lambda: auth, view_getter=lambda: "stage",
                                   onstage_getter=lambda: self.st["on"], ip=None,
                                   cam0_url_getter=lambda: str(self.home / "mic.flv"))
        m.isolate_getter = lambda: self.st["iso"]
        self.addCleanup(m.stop)
        rfd = os.dup(m.read_fd)
        m.close_fd("read_fd")

        def drain():
            try:
                while os.read(rfd, 65536):
                    pass
            except OSError:
                pass
        threading.Thread(target=drain, daemon=True).start()

        def close():
            try:
                os.close(rfd)
            except OSError:
                pass
        self.addCleanup(close)
        return m

    def wait(self, m, ok, limit):
        t0 = time.monotonic()
        while time.monotonic() - t0 < limit:
            if ok(m._mic_stage_gate):
                return time.monotonic() - t0
            time.sleep(0.02)
        self.fail(f"gate {m._mic_stage_gate} after {limit} s")

    def test_a_hold_closes_the_stage_microphone_quickly_and_release_restores_it(self):
        m = self.make()
        self.wait(m, lambda g: g >= 0.99, 8.0)
        self.st["iso"] = True
        took = self.wait(m, lambda g: g == 0.0, 2.0)
        self.assertLess(took, 1.0)                        # 80 ms time constant, snapped to 0 below 0.0005
        self.st["iso"] = False
        self.wait(m, lambda g: g >= 0.99, 2.0)

    def test_occupancy_forces_off_stage_to_mute_even_where_the_config_leaves_it_open(self):
        m = self.make(gate_mic_offstage=False)
        self.st["on"] = False
        self.wait(m, lambda g: g >= 0.99, 8.0)            # today's behaviour with gate_mic_offstage false
        m._gate_mic_offstage, m._offstage_mic_scale = True, 0.0   # what the R2 hook does with occupancy on
        self.wait(m, lambda g: g == 0.0, 8.0)


class DryRunTests(unittest.TestCase):
    """The real renderer on a synthetic source into a local file: never the network, never a device."""

    def run_dry(self, home: Path, view: str, gate: dict, hold_writer: bool, seconds: int = 10):
        folder = home / "stage"
        cfg = json.loads((REPO / "tools" / "jetson" / "config.json.example").read_text())
        cfg["stage_gate"] = dict(gate, folder=str(folder))
        (home / "config.json").write_text(json.dumps(cfg))
        stop = threading.Event()

        def writer():
            while not stop.is_set():
                write_hold(folder, set_id="dry")
                stop.wait(0.5)
        th = threading.Thread(target=writer, daemon=True)
        if hold_writer:
            th.start()
        env = dict(os.environ, BOX2_HOME=str(home))
        try:
            res = subprocess.run([sys.executable, str(STREAM), "dry-run", "--seconds", str(seconds), "--view", view,
                                  "--keep"], env=env, capture_output=True, text=True, timeout=300)
        finally:
            stop.set()
        report = json.loads(res.stdout[res.stdout.index("{"):])
        self.assertEqual(report.get("result"), "PASS", report)
        work = Path(os.path.expanduser(report["work_dir"]))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(work)]))
        return report, work, folder

    def frame_at(self, flv: Path, t: float) -> np.ndarray:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(flv), "-frames:v", "1",
                              "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True, timeout=60).stdout
        return np.frombuffer(raw, dtype=np.uint8).reshape(720, 1280, 3).astype(int)

    def test_a_hold_draws_the_house_canvas_and_acknowledges_it(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b, \
                tempfile.TemporaryDirectory() as c:
            rep, work, folder = self.run_dry(Path(a), "stage", {"hold": True}, hold_writer=True)
            self.assertEqual(rep["operating_mode"], "public_stage")
            ack = json.loads((folder / "stage_hold_ack.json").read_text())
            self.assertEqual((ack["set"], ack["room_frames_since_hold"], ack["house_frame_since_hold"]),
                             ("dry", False, True))
            held = self.frame_at(work / "dry_run_output.flv", 6.0)
            _, swork, _ = self.run_dry(Path(b), "stage", {"hold": True}, hold_writer=False)
            stage = self.frame_at(swork / "dry_run_output.flv", 6.0)
            _, pwork, _ = self.run_dry(Path(c), "private", {}, hold_writer=False)
            house = self.frame_at(pwork / "dry_run_output.flv", 6.0)
            body = slice(120, 620)                        # below the ticker, above the lower captions
            to_house = np.abs(held[body] - house[body]).mean()
            to_stage = np.abs(held[body] - stage[body]).mean()
            self.assertLess(to_house * 3, to_stage, (to_house, to_stage))

    def test_occupancy_on_runs_with_the_real_body_detector(self):
        with tempfile.TemporaryDirectory() as a:
            rep, work, folder = self.run_dry(Path(a), "stage", {"occupancy": True}, hold_writer=False, seconds=8)
            self.assertEqual(rep["operating_mode"], "public_stage")
            self.assertFalse((folder / "stage_hold_ack.json").exists())


if __name__ == "__main__":
    unittest.main()
