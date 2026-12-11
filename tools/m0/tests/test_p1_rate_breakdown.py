"""p1_rate_breakdown.py: per-view picture rate from a monitor run folder (read-only)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

M0_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M0_DIR))

import p1_rate_breakdown as rb  # noqa: E402


def write_run(folder: Path, views):
    """views: list of (view, framed, pictures per second, seconds); one sample every 5 s at 10 fps."""
    rend = rep = 0
    mono = 1000.0
    samples, system = [], []
    for view, framed, rate, secs in views:
        for _ in range(int(secs // 5)):
            mono += 5.0
            rend += int(rate * 5)
            rep += int((10 - rate) * 5)
            samples.append({"state": "live", "since": "run1", "mono": mono, "mode": "public", "view": view,
                            "framed": framed, "render": {"fps": 10.0, "size": "1280x720", "high_res_ingest": False},
                            "frame_clock": {"rendered": rend, "repeated": rep},
                            "audio_health": {"write_stalls": 0}})
            system.append({"mono": mono, "cpu_pct": 60.0, "box2_cpu_pct": 98.0 if view == "stage" else 40.0,
                           "ffmpeg_cpu_pct": 150.0, "monitor_cpu_pct": 0.4, "gpu_pct": 5, "cpu_clock_ratio": 0.5})
    (folder / "samples.jsonl").write_text("\n".join(json.dumps(s) for s in samples) + "\n")
    (folder / "system.jsonl").write_text("\n".join(json.dumps(s) for s in system) + "\n")


class RateBreakdownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def snapshot(self):
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.dir.iterdir()}

    def test_views_are_separated(self):
        write_run(self.dir, [("standby", False, 10.0, 300), ("stage", True, 5.0, 600)])
        text, code = rb.report(self.dir)
        self.assertEqual(code, 0)
        stage = next(line for line in text.splitlines() if "public / stage / set" in line)
        standby = next(line for line in text.splitlines() if "public / standby " in line)
        self.assertIn(" 5.00 ", stage)
        self.assertIn(" 10.00 ", standby)
        self.assertIn("50.0", stage)          # repeats %
        self.assertIn("high_res_ingest", text)
        self.assertIn("cpu_clock_ratio  median 0.50", text)

    def test_restart_and_counter_reset_are_not_counted(self):
        write_run(self.dir, [("stage", False, 5.0, 100)])
        rows = [json.loads(x) for x in (self.dir / "samples.jsonl").read_text().splitlines()]
        base_r, base_q = rows[10]["frame_clock"]["rendered"], rows[10]["frame_clock"]["repeated"]
        for r in rows[10:]:                   # the renderer restarted: its counters start again
            r["since"] = "run2"
            r["frame_clock"] = {"rendered": r["frame_clock"]["rendered"] - base_r,
                                "repeated": r["frame_clock"]["repeated"] - base_q}
        (self.dir / "samples.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        views = rb.by_view(rb.load(self.dir / "samples.jsonl"))
        wall, rend, _rep = views["public / stage"]
        self.assertAlmostEqual(rend / wall, 5.0, places=2)

    def test_reads_only(self):
        write_run(self.dir, [("stage", True, 5.0, 120)])
        before = self.snapshot()
        out = os.dup(1)
        try:
            with open(os.devnull, "w") as null:
                os.dup2(null.fileno(), 1)
                code = rb.main(["x", str(self.dir)])
        finally:
            os.dup2(out, 1)
            os.close(out)
        self.assertEqual(code, 0)
        self.assertEqual(self.snapshot(), before)

    def test_missing_or_empty_folder_fails(self):
        self.assertEqual(rb.main(["x", str(self.dir)]), 2)
        (self.dir / "samples.jsonl").write_text("not json\n")
        self.assertEqual(rb.report(self.dir)[1], 2)


if __name__ == "__main__":
    unittest.main()
