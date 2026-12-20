import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from tools.jetson import box2_stage_gate as G, box2_quality as Q


class QualityTests(unittest.TestCase):
    def test_repeat_and_latency(self):
        q = Q.Quality()
        snap = SimpleNamespace(last_speech_mono=4, updated_mono=5.25, is_final=True)
        frame = SimpleNamespace(shape=(360, 640, 3))
        self.assertTrue(q.see(frame, 10, True))
        self.assertFalse(q.see(frame, 10, True))
        self.assertIsNone(q.report(10, snap, True)["decode_fps"])
        self.assertTrue(q.see(frame, 32, True))
        q.crop = [360, 190]
        info = q.report(12, snap, True)
        self.assertEqual(info["input_px"], [640, 360])
        self.assertEqual(info["decode_fps"], 11)
        self.assertEqual(info["repeated_renders"], 1)
        self.assertEqual(info["caption_result_ms"], 1250)
        self.assertEqual(info["crop_px"], [360, 190])
        self.assertFalse(q.see(None, None, False))
        info = q.report(15, snap, False)
        for key in ("crop_px", "input_px", "decode_fps", "caption_result_ms", "caption_final"):
            self.assertIsNone(info[key])

    def test_shadow_never_supplies_occupancy_to_mic(self):
        g = G.StageGate.from_config(dict(stage_gate=dict(shadow=True)), start_thread=False)
        self.assertFalse(g.occupancy_on)
        g.state = Mock(return_value="occupied")
        self.assertFalse(g.onstage(False))
        g.state.return_value = "unknown"
        self.assertTrue(g.onstage(True))
        self.assertTrue(g.snapshot()["shadow"])
        g.hold_active = lambda:True
        self.assertFalse(g.onstage(True))

    def test_no_implicit_activation(self):
        for options in (dict(shadow=True,occupancy=True), dict(shadow="false"), dict(occupancy=1)):
            with self.assertRaises(ValueError):
                G.StageGate.from_config(dict(stage_gate=options), start_thread=False)

    def test_wired(self):
        path = Path(G.__file__).with_name("box2_stream.py")
        src = path.read_text()
        compile(src, str(path), "exec")
        self.assertIn("if new_image and self.authorities.face_tracking and self.authorities.room_audio:",src)
        self.assertIn("and self.stage_gate.onstage(is_performer_framed)",src)
        self.assertIn("self.stage_gate.stop()",src)
