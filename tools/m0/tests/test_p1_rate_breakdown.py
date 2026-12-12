"""p1_rate_breakdown.py: per-view rate, encoder pacing and pass timing from a monitor run folder (read-only)."""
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


def hms(seconds: float) -> str:
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:09.6f}"


def write_run(folder: Path, views, speed=1.0, overrun_share=1.0, resets_at=()):
    """views: list of (view, framed, pictures per second, seconds); one sample every 5 s at 10 fps."""
    rend = rep = over = resets = 0
    mono, media, n = 1000.0, 0.0, 0
    samples, system = [], []
    for view, framed, rate, secs in views:
        for _ in range(int(secs // 5)):
            n += 1
            mono += 5.0
            media += 5.0 * speed
            rend += int(rate * 5)
            rep += int((10 - rate) * 5)
            over += int(rate * 5 * overrun_share)
            resets += 1 if n in resets_at else 0
            samples.append({"state": "live", "since": "run1", "mono": mono, "mode": "public", "view": view,
                            "framed": framed, "out_time": hms(media),
                            "render": {"fps": 10.0, "size": "1280x720", "high_res_ingest": False},
                            "frame_clock": {"rendered": rend, "repeated": rep, "overruns": over, "resets": resets},
                            "audio_health": {"write_stalls": 0, "mixer_resyncs": 0,
                                             "av_writer_offset_ms": 40 + (n % 3) * 10}})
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

    def test_discards_are_listed_with_the_room_audio_grant_they_follow(self):
        # Dec 11 smoke: 57 discards during monitoring, none during sets. The timeline shows where they fell;
        # a burst right after room audio is granted (the reader opens) is told apart from steady losses.
        samples = []
        for i in range(12):
            granted = i >= 4
            samples.append({"state": "live", "since": "run1", "mono": 1000.0 + 5 * i, "t": 1.8e9 + 5 * i,
                            "mode": "public_rehearsal" if granted else "standby",
                            "view": "stage" if granted else "privacy", "framed": i >= 8,
                            "authorities": {"room_audio": granted},
                            "frame_clock": {"rendered": 25 * i, "repeated": 25 * i, "overruns": 0, "resets": 0},
                            "audio_health": {"mic_chunks_dropped": 0 if i < 5 else 57, "mic_underruns": 0,
                                             "write_stalls": 0, "mixer_resyncs": 0, "av_writer_offset_ms": 0}})
        (self.dir / "samples.jsonl").write_text("\n".join(json.dumps(x) for x in samples) + "\n")
        (self.dir / "system.jsonl").write_text("")
        text, code = rb.report(self.dir)
        self.assertEqual(code, 0)
        self.assertIn("discards 57, of which 57 within 30 s after room audio was granted", text)
        self.assertIn("public_rehearsal/stage -> public_rehearsal/stage  framed no", text)
        events, grants = rb.mic_timeline(samples)
        self.assertEqual(len(grants), 1)
        self.assertEqual(events[0]["mic_chunks_dropped"], 57)
        self.assertFalse(events[0]["framed"])

    def snapshot(self):
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.dir.iterdir()}

    def line(self, text, needle):
        return next(line for line in text.splitlines() if needle in line)

    def test_views_are_separated(self):
        write_run(self.dir, [("standby", False, 10.0, 300), ("stage", True, 5.0, 600)])
        text, code = rb.report(self.dir)
        self.assertEqual(code, 0)
        stage, standby = self.line(text, "public / stage / set"), self.line(text, "public / standby ")
        self.assertIn(" 5.00 ", stage)
        self.assertIn(" 10.00 ", standby)
        self.assertIn("50.0", stage)          # repeats %
        self.assertIn("high_res_ingest", text)
        self.assertIn("cpu_clock_ratio  median 0.50", text)

    def test_rates_are_measured_against_the_monitor_clock(self):
        """Frames sent per second, FFmpeg speed and resets come from measurements, not from the nominal rate."""
        write_run(self.dir, [("stage", True, 5.0, 600)], speed=0.9, overrun_share=0.4, resets_at=(10, 50))
        text, _ = rb.report(self.dir)
        whole = self.line(text, "Whole run:")
        self.assertIn("frames sent/s 10.00", whole)
        self.assertIn("FFmpeg speed 0.900", whole)
        self.assertIn("passes over a slot 40.0 %", whole)
        self.assertIn("resets 2", whole)
        self.assertIn("Live time measured by the monitor: 9.9 min", text)
        self.assertIn("spread 20 ms", text)

    def test_restart_and_counter_reset_are_not_counted(self):
        write_run(self.dir, [("stage", False, 5.0, 100)])
        rows = [json.loads(x) for x in (self.dir / "samples.jsonl").read_text().splitlines()]
        base = dict(rows[10]["frame_clock"])
        for r in rows[10:]:                   # the renderer restarted: its counters start again
            r["since"] = "run2"
            r["frame_clock"] = {k: r["frame_clock"][k] - base[k] for k in base}
        (self.dir / "samples.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        t = rb.by_view(rb.load(self.dir / "samples.jsonl"))["public / stage"]
        self.assertAlmostEqual(t.rate("rendered"), 5.0, places=2)

    def test_counters_are_labelled_as_monitored_and_the_first_sample_shows_what_came_before(self):
        # Dec 12 regression: "mixer resyncs 0" covered only the monitored interval. A resync during
        # start-up is in the first sample's absolute value and must be reported as before monitoring.
        write_run(self.dir, [("stage", True, 5.0, 300)])
        rows = [json.loads(x) for x in (self.dir / "samples.jsonl").read_text().splitlines()]
        for r in rows:
            r["audio_health"].update(mixer_resyncs=1, write_stalls=2, write_stall_s=0.61,
                                     samples_written=48000 * 30)
            r["audio_health"]["av_writer_offset_ms"] = -500
        (self.dir / "samples.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        text, code = rb.report(self.dir)
        self.assertEqual(code, 0)
        self.assertIn("mixer resyncs during monitoring 0", self.line(text, "Whole run:"))
        self.assertIn("cover the monitored time only", text)
        first = self.line(text, "at the first sample:")
        self.assertIn("mixer_resyncs 1", first)
        self.assertIn("write_stalls 2", first)
        self.assertIn('"audio_s": 30.0', first)
        self.assertIn("first -500 ms, last -500 ms", self.line(text, "writer offset: first"))
        self.assertIn("trend 0.00 ms/min", self.line(text, "writer offset: first"))

    def test_offset_trend_tells_a_drift_from_a_fixed_offset(self):
        write_run(self.dir, [("stage", True, 5.0, 600)])
        rows = [json.loads(x) for x in (self.dir / "samples.jsonl").read_text().splitlines()]
        for i, r in enumerate(rows):
            r["audio_health"]["av_writer_offset_ms"] = -150 - 5 * i      # -5 ms every 5 s sample: -60 ms per minute
        (self.dir / "samples.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        run = rb.lifetime(rb.load(self.dir / "samples.jsonl"))[0]
        self.assertAlmostEqual(run["offset_trend_ms_per_min"], -60.0, places=1)
        self.assertEqual((run["offset_first_ms"], run["offset_max_ms"]), (-150, -150))
        text, _ = rb.report(self.dir)
        self.assertIn("A/V ms", text)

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
