"""The A/V bench hands every run-shaping option to its measuring child, and refuses a malformed stall."""
from __future__ import annotations

import argparse
import unittest

from tools.m0 import p1_av_bench as bench


def ns(**kw):
    base = dict(checkout="/x", seconds=40.0, warmup=10.0, frame_cost_ms=0.0, heavy_every=0, heavy_ms=0.0,
                ffmpeg="", audio_pause=[])
    base.update(kw)
    return argparse.Namespace(**base)


class ChildArguments(unittest.TestCase):
    def test_ffmpeg_and_every_audio_pause_reach_the_child(self):
        out = bench.child_passthrough(ns(ffmpeg="/opt/ff7/ffmpeg", audio_pause=["15:600", "30:1500"]))
        self.assertEqual(out[out.index("--ffmpeg") + 1], "/opt/ff7/ffmpeg")
        self.assertEqual([out[i + 1] for i, a in enumerate(out) if a == "--audio-pause"], ["15:600", "30:1500"])

    def test_defaults_add_nothing(self):
        out = bench.child_passthrough(ns())
        self.assertNotIn("--ffmpeg", out)
        self.assertNotIn("--audio-pause", out)

    def test_a_malformed_pause_is_refused_before_anything_runs(self):
        for bad in ("15", "a:600", "15:"):
            with self.assertRaises(ValueError):
                bench.child_passthrough(ns(audio_pause=[bad]))


if __name__ == "__main__":
    unittest.main()
