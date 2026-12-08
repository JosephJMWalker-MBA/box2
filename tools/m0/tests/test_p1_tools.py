"""P1 broadcast reliability tools: the owner-run capture and the five-hour endurance judge.

The capture is read-only and redacted; the endurance judge applies fixed acceptance criteria. Neither is
evidence that a physical broadcast works: they are the instruments the owner runs on the Jetson.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

M0_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M0_DIR))

import p1_broadcast_capture as cap  # noqa: E402
import p1_endurance_monitor as mon  # noqa: E402

SECRET_KEY = "live_123456789_AbCdEfGhIjKlMnOp"
NVR_PASS = "Sup3rSecretNvrPass"
CAPTION_TEXT = "a private joke that must never leave the device"
ET = ZoneInfo("America/New_York")


def et_epoch(h, m, s=0, day=7):
    return datetime(2026, 12, day, h, m, s, tzinfo=ET).timestamp()


def tree_digest(root: Path) -> dict:
    return {str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True,
                   stdin=subprocess.DEVNULL, timeout=120)


class HelperTests(unittest.TestCase):
    def test_out_time_and_speed_between_the_same_encoder_run(self):
        self.assertEqual(cap.out_time_s("01:02:03.500000"), 3723.5)
        self.assertIsNone(cap.out_time_s("N/A"))
        a = {"since": "x", "out_time": "00:10:00.000000"}
        b = {"since": "x", "out_time": "00:10:59.100000"}
        self.assertEqual(cap.speed_between(a, b, 60.0), 0.985)
        self.assertIsNone(cap.speed_between(a, dict(b, since="restarted"), 60.0))  # a restart is not a speed

    def test_ring_speed_from_segment_spacing(self):
        # 10 s segments closing every 10.15 s: the encoder makes 0.985 s of media per second.
        segs = [{"mtime": 1000.0 + i * 10.152} for i in range(30)]
        self.assertAlmostEqual(cap.ring_speed(segs, 10.0), 0.985, delta=0.001)
        self.assertIsNone(cap.ring_speed(segs[:3], 10.0))

    def test_dropouts_are_holes_inside_audio_not_pauses(self):
        talk, quiet_room, hole = -20.0, -60.0, -120.0
        levels = [talk] * 100 + [hole] * 5 + [talk] * 100          # a 50 ms hole in speech: counted
        levels += [quiet_room] * 300 + [talk] * 50                    # a 3 s pause with a noise floor: not counted
        levels += [hole] * 150 + [talk] * 50                          # 1.5 s of digital silence: off-air, not choppy
        res = cap.dropouts_from_levels(levels, 0.01)
        self.assertEqual(res["dropouts"], 1, res)
        self.assertEqual(res["first_dropouts"][0], {"at_s": 1.0, "length_s": 0.05})

    def test_video_timestamp_gaps(self):
        pts = [i / 30 for i in range(300)] + [11.0 + i / 30 for i in range(300)]  # a second of missing pictures
        res = cap.timing_from_pts(pts)
        self.assertEqual(res["video_fps"], 30.0)
        self.assertEqual(res["timestamp_gaps"], 1)
        self.assertAlmostEqual(res["longest_gap_s"], 1.033, delta=0.001)
        self.assertEqual(cap.timing_from_pts([i / 30 for i in range(600)])["timestamp_gaps"], 0)

    def test_ffprobe_timestamp_lines_with_and_without_commas(self):
        self.assertEqual(cap.parse_pts("1.421333,\n1.454667,\nN/A,\n"), [1.421333, 1.454667])
        self.assertEqual(cap.parse_pts("0.100000\n0.000000\n"), [0.0, 0.1])

    def test_redaction_of_structured_records(self):
        rec = {"last_error": f"rtmp://live.twitch.tv/app/{SECRET_KEY}", "nvr_ip": "192.168.1.20",
               "nested": [{"twitch_key": SECRET_KEY, "note": "cam at 192.168.1.21", "subject": "Jane Performer"}],
               "speed_60s": 0.999, "mic_underruns": 3}
        out = cap.redact(rec)
        text = json.dumps(out)
        for secret in (SECRET_KEY, "192.168.1.20", "192.168.1.21", "Jane Performer"):
            self.assertNotIn(secret, text)
        self.assertEqual((out["speed_60s"], out["mic_underruns"]), (0.999, 3))  # measurements are kept

    def test_nvr_search_body_uses_venue_local_time(self):
        start = datetime(2026, 12, 7, 21, 30)
        body = cap.search_body(0, "main", start, datetime(2026, 12, 7, 23, 30))
        p = body[0]["param"]["Search"]
        self.assertEqual((p["channel"], p["streamType"], p["StartTime"]["hour"], p["EndTime"]["hour"]),
                         (0, "main", 21, 23))


class MediaAnalysisTests(unittest.TestCase):
    """The real FFmpeg path: a recording with a 100 ms hole and a frozen second is caught."""

    def test_a_recording_with_a_hole_and_a_freeze(self):
        tmp = Path(tempfile.mkdtemp(prefix="box2-p1media-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        clip = tmp / "seg_000001.ts"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=6",
               "-f", "lavfi", "-i", "aevalsrc=if(between(t\\,2.0\\,2.1)\\,0\\,0.3*sin(2*PI*440*t)):s=48000:d=6",
               "-vf", "select='not(between(t\\,3\\,4))'", "-c:v", "libx264", "-preset", "ultrafast",
               "-c:a", "aac", "-f", "mpegts", str(clip))
        res = cap.analyse_file(clip)
        self.assertEqual(res["audio"]["dropouts"], 1, res["audio"])
        self.assertAlmostEqual(res["audio"]["first_dropouts"][0]["at_s"], 2.0, delta=0.1)
        self.assertEqual(res["video"]["timestamp_gaps"], 1, res["video"])
        self.assertAlmostEqual(res["video"]["longest_gap_s"], 1.0, delta=0.1)
        self.assertEqual(res["decode"]["decode_error_lines"], 0)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="box2-p1cap-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "box2-stream"
        self.clips = self.tmp / "clips"
        (self.clips / "ring").mkdir(parents=True)
        self.home.mkdir()
        (self.home / "box2_stream.py").write_text("# deployed\n")
        (self.home / "config.json").write_text(json.dumps({
            "twitch_key": SECRET_KEY, "nvr_password": NVR_PASS, "nvr_user": "admin", "clip_dir": str(self.clips),
            "bitrate": "4500k", "output_fps": 30, "clip_segment_seconds": 10}))
        (self.home / "status.json").write_text(json.dumps({
            "state": "live", "since": "2026-12-07 20:59:58", "fps": 29.5, "out_time": "00:47:00.000000",
            "nvr_ip": "192.168.1.20", "last_error": f"rtmp://live.twitch.tv/app/{SECRET_KEY} timed out"}))
        integrity = [{"epoch": et_epoch(21, 50), "status_code": "AUTHORIZED", "av_drift_ms": 150,
                      "source": "rtsp://admin:pw@192.168.1.20/x"},
                     {"epoch": et_epoch(21, 51), "status_code": "AUTHORIZED", "av_drift_ms": 0},
                     {"epoch": et_epoch(20, 0), "status_code": "AUTHORIZED", "av_drift_ms": 150}]  # outside
        (self.clips / "integrity.jsonl").write_text("".join(json.dumps(e) + "\n" for e in integrity))
        (self.home / "audit.jsonl").write_text(json.dumps({
            "ts_utc": "2026-12-08T02:46:00+00:00", "event": "set_started", "subject": "Jane Performer",
            "email": "jane@example.org"}) + "\n")
        (self.clips / "sets.jsonl").write_text(json.dumps({
            "type": "set", "start_epoch": et_epoch(21, 46), "end_epoch": et_epoch(21, 56), "duration_s": 600,
            "performer": "Jane Performer"}) + "\n")
        (self.clips / "captions.jsonl").write_text(json.dumps({
            "start_epoch": et_epoch(21, 47), "end_epoch": et_epoch(21, 47, 3), "text": CAPTION_TEXT}) + "\n")
        seg = self.clips / "ring" / "seg_000100.ts"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10:duration=2", "-f", "lavfi",
               "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
               "-f", "mpegts", str(seg))
        os.utime(seg, (et_epoch(21, 52), et_epoch(21, 52)))
        self.before = (tree_digest(self.home), tree_digest(self.clips))

    def run_capture(self, **kw):
        args = argparse.Namespace(date="2026-12-07", from_="21:30", to="23:30", set_start="21:46",
                                  box2_home=str(self.home), clips="", out=str(self.tmp / "evidence"),
                                  speed_probe_s=0.0, copy_media=False, copy_private=False, analyse_media=True,
                                  max_media=10)
        for k, v in kw.items():
            setattr(args, k, v)
        return cap.Capture(args).run()

    def test_read_only_redacted_and_measures_the_window(self):
        archive = self.run_capture(copy_media=True, copy_private=True)
        self.assertEqual((tree_digest(self.home), tree_digest(self.clips)), self.before)  # nothing changed
        with tarfile.open(archive) as tar:
            names = tar.getnames()
            blob = "\n".join(tar.extractfile(m).read().decode(errors="replace") for m in tar.getmembers()
                             if m.isfile())
        for secret in (SECRET_KEY, NVR_PASS, "192.168.1.20", "Jane Performer", "jane@example.org", CAPTION_TEXT,
                       "rtsp://admin"):
            self.assertNotIn(secret, blob)
        self.assertFalse(any("private" in n for n in names), names)  # private material is never packed
        share = self.tmp / "evidence" / "shareable"
        for name in ("status.json", "facts.json", "media_in_window.json", "sets_window.json"):
            json.loads((share / name).read_text())  # still valid JSON after redaction
        facts = json.loads((share / "facts.json").read_text())
        self.assertEqual(facts["integrity"]["records"], 2)
        self.assertEqual(facts["integrity"]["mic_queue_full_fraction"], 0.5)
        self.assertEqual(facts["caption_lines_in_window"], 1)
        media = json.loads((share / "media_in_window.json").read_text())
        self.assertEqual([m["name"] for m in media], ["seg_000100.ts"])
        self.assertEqual(media[0]["audio"]["dropouts"], 0)
        private = self.tmp / "evidence" / "private"
        self.assertEqual(oct(private.stat().st_mode & 0o777), "0o700")
        self.assertIn(CAPTION_TEXT, (private / "captions_window.jsonl").read_text())
        self.assertTrue((private / "media" / "ring" / "seg_000100.ts").exists())

    def test_private_material_is_copied_only_on_request(self):
        self.run_capture()
        private = self.tmp / "evidence" / "private"
        self.assertEqual(list(private.rglob("*")), [])

    def test_refuses_to_reuse_an_existing_folder(self):
        (self.tmp / "evidence").mkdir()
        with self.assertRaises(FileExistsError):
            self.run_capture()


def fixed_samples(hours=5.0, every=10.0, speed=0.99995, drops_per_hour=0, since="2026-12-08 21:00:00"):
    """Status samples as the fixed program writes them. On a fixed clock media keeps pace with the wall
    exactly, so 0.99995 (about 1 s over five hours) stands for measurement noise."""
    out, media = [], 0.0
    n = int(hours * 3600 / every) + 1
    for i in range(n):
        t = i * every
        media = t * speed
        out.append({"t": 1.8e9 + t, "mono": 100.0 + t, "state": "live", "since": since, "restarts": 0,
                    "out_time": f"{int(media // 3600):02d}:{int(media % 3600 // 60):02d}:{media % 60:09.6f}",
                    "speed_60s": speed, "framed": i % 7 == 0,
                    "frame_clock": {"rendered": int(t * 15), "repeated": int(t * 0.15), "resets": 0,
                                    "overruns": int(t * 0.1), "worst_render_ms": 140.0},
                    "audio_health": {"samples_written": int(t * 48000), "mic_chunks_dropped": int(t / 3600 * drops_per_hour),
                                     "mic_underruns": 0, "mixer_resyncs": 0, "av_writer_offset_ms": 20 + i % 5}})
    return out


def strip_counters(samples):
    return [{k: v for k, v in s.items() if k not in ("frame_clock", "audio_health", "speed_60s")} for s in samples]


SYSTEM = [{"temps": {"cpu": 61.0, "gpu": 58.5}}]
RING = [{"file": "seg_1.ts", "audio": {"dropouts": 0}}]


class EnduranceJudgeTests(unittest.TestCase):
    def test_a_clean_five_hours_with_the_fix_passes(self):
        res = mon.judge(fixed_samples(), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["verdict"], "PASS", json.dumps(res["criteria"], indent=1))

    def test_the_december_speed_fails(self):
        # 0.985 of real time: about 270 s behind after five hours.
        res = mon.judge(strip_counters(fixed_samples(speed=0.985)), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["verdict"], "FAIL")
        self.assertEqual(res["criteria"]["speed_every_window"]["result"], "FAIL")
        self.assertEqual(res["criteria"]["speed_every_window"]["value"]["window_s"], 600)
        self.assertEqual(res["criteria"]["media_deficit"]["result"], "FAIL")
        self.assertGreater(res["criteria"]["media_deficit"]["value"], 250)

    def test_a_good_run_without_the_counters_is_incomplete_not_pass(self):
        res = mon.judge(strip_counters(fixed_samples()), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["verdict"], "INCOMPLETE")
        self.assertEqual(res["criteria"]["mic_drops"]["result"], "NOT MEASURED")

    def test_a_slow_drift_with_the_fix_still_fails(self):
        # 0.9995 looks like real time in any one minute, yet loses 9 s over five hours.
        res = mon.judge(fixed_samples(speed=0.9995), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["speed_every_window"]["result"], "PASS")
        self.assertEqual(res["criteria"]["media_deficit"]["result"], "FAIL")

    def test_short_runs_restarts_drops_and_watchdog_fail(self):
        res = mon.judge(fixed_samples(hours=4.0), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["duration"]["result"], "FAIL")
        s = fixed_samples()
        for x in s[900:]:
            x["since"] = "2026-12-09 01:30:00"
        self.assertEqual(mon.judge(s, [], RING, SYSTEM, 5.0)["criteria"]["no_restarts"]["result"], "FAIL")
        res = mon.judge(fixed_samples(drops_per_hour=200), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["mic_drops"]["result"], "FAIL")
        res = mon.judge(fixed_samples(), ["... no new video for 20s; restarting"], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["no_watchdog"]["result"], "FAIL")
        res = mon.judge(fixed_samples(), [], [{"audio": {"dropouts": 3}}], SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["ring_audio_clean"]["result"], "FAIL")

    def test_report_from_a_saved_folder(self):
        tmp = Path(tempfile.mkdtemp(prefix="box2-p1end-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "samples.jsonl").write_text("".join(json.dumps(s) + "\n" for s in fixed_samples()))
        (tmp / "ring.jsonl").write_text(json.dumps(RING[0]) + "\n")
        (tmp / "system.jsonl").write_text(json.dumps(SYSTEM[0]) + "\n")
        self.assertEqual(mon.report(tmp, 5.0), 0)
        self.assertTrue((tmp / "report.md").read_text().startswith("# P1 endurance: PASS"))

    def test_monitor_run_is_read_only_and_redacts_samples(self):
        tmp = Path(tempfile.mkdtemp(prefix="box2-p1run-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        home = tmp / "home"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({"clip_dir": str(tmp / "clips"), "twitch_key": SECRET_KEY}))
        (home / "status.json").write_text(json.dumps({"state": "live", "since": "s", "out_time": "00:00:01.000000",
                                                      "ptz": {"ip": "192.168.1.30", "preset": 3}}))
        before = tree_digest(home)
        args = argparse.Namespace(box2_home=str(home), out=str(tmp / "out"), hours=0.0006, every_s=0.5,
                                  ring_every_s=600.0)
        self.assertEqual(mon.run(args), 1)  # far too short: never a PASS
        self.assertEqual(tree_digest(home), before)
        samples = (tmp / "out" / "samples.jsonl").read_text()
        self.assertNotIn("192.168.1.30", samples)
        self.assertIn('"preset": 3', samples)


if __name__ == "__main__":
    unittest.main()
