"""P1 broadcast reliability tools: the owner-run capture and the five-hour endurance judge.

The capture is read-only and redacted; the endurance judge applies fixed acceptance criteria. Neither is
evidence that a physical broadcast works: they are the instruments the owner runs on the Jetson.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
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

    def test_ring_speed_uses_the_deployed_segment_length_and_keyframe_rounding_averages_out(self):
        # Dec 12 regression: ab97b31 writes 15 s segments that end on the first 2 s keyframe after each
        # boundary (16, 14, 16, 14 ... s). Read as 10 s segments that is 0.665; at 15 s it is real time.
        times, t = [], 1000.0
        for i in range(40):
            t += 16.0 if i % 2 == 0 else 14.0
            times.append({"mtime": t})
        self.assertAlmostEqual(cap.ring_speed(times, 10.0), 0.667, delta=0.002)   # the wrong length
        self.assertAlmostEqual(cap.ring_speed(times, cap.DEPLOYED_SEGMENT_S), 1.0, delta=0.002)

    def test_integrity_status_is_split_by_the_authority_mode_in_effect(self):
        changes = [(100.0, "standby"), (200.0, "public_stage")]
        integ = [{"timestamp_epoch": 150.0, "status_code": "STAGE_MIC_INTERRUPTED"},
                 {"timestamp_epoch": 200.0, "status_code": "STAGE_MIC_INTERRUPTED"},  # at the change: public
                 {"timestamp_epoch": 250.0, "status_code": "HEALTHY"}]
        self.assertEqual(cap.status_by_mode(integ, changes),
                         {"standby": {"STAGE_MIC_INTERRUPTED": 1},
                          "public_stage": {"STAGE_MIC_INTERRUPTED": 1, "HEALTHY": 1}})
        self.assertEqual(cap.mode_at(changes, 50.0), "unknown")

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
        # A viewer sees the last picture held through the 1 s hole: it counts as a freeze as well.
        self.assertEqual(res["picture"]["freezes"], 1, res["picture"])

    def test_repeated_and_frozen_pictures_behind_perfect_timestamps(self):
        tmp = Path(tempfile.mkdtemp(prefix="box2-p1pic-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        # Sensor noise strong enough to survive encoding (an encoder that smooths a still scene's noise away
        # makes it read as repeated: why the monitor asks for a look rather than failing on these).
        enc = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p", "-f", "mpegts"]
        cam = "color=c=0x404040:s=320x180:r={r}:d=6,noise=alls=12:allf=t"
        # Live camera: every frame a new picture.
        live = tmp / "live.ts"
        ffmpeg("-f", "lavfi", "-i", cam.format(r=15), *enc, str(live))
        # The camera delivers 7.5 pictures a second into a 15 fps broadcast: every picture is sent twice.
        half = tmp / "half.ts"
        ffmpeg("-f", "lavfi", "-i", cam.format(r=7.5) + ",fps=15", *enc, str(half))
        # The picture stops for 2 s while frames keep coming at the full rate (what a stalled camera leaves).
        frozen = tmp / "frozen.ts"
        ffmpeg("-f", "lavfi", "-i", cam.format(r=15) + ",select='not(between(t\\,2\\,4))',fps=15", *enc, str(frozen))
        p = cap.picture_changes(live)
        self.assertLess(p["repeat_fraction"], 0.05, p)
        self.assertEqual(p["freezes"], 0)
        p = cap.picture_changes(half)
        self.assertAlmostEqual(p["repeat_fraction"], 0.5, delta=0.05)
        self.assertLess(p["worst_window"]["picture_fraction"], 0.6)
        res = cap.analyse_file(frozen)
        self.assertEqual(res["video"]["timestamp_gaps"], 0, res["video"])  # timestamps alone see nothing
        self.assertEqual(res["picture"]["freezes"], 1, res["picture"])
        self.assertAlmostEqual(res["picture"]["longest_freeze_s"], 2.0, delta=0.3)
        self.assertAlmostEqual(res["picture"]["first_freezes"][0]["at_s"], 2.0, delta=0.3)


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
        # The deployed integrity log (IntegritySnapshot.to_dict at ab97b31) stamps records with
        # ``timestamp_epoch``; an earlier fixture used "epoch", which hid that the capture read none of them.
        integrity = [{"timestamp_epoch": et_epoch(21, 50), "status_code": "HEALTHY", "av_drift_ms": 150,
                      "camera_source_id": "rtsp://admin:pw@192.168.1.20/x"},
                     {"timestamp_epoch": et_epoch(21, 51), "status_code": "HEALTHY", "av_drift_ms": 0},
                     {"timestamp_epoch": et_epoch(20, 0), "status_code": "HEALTHY", "av_drift_ms": 150}]  # outside
        (self.clips / "integrity.jsonl").write_text("".join(json.dumps(e) + "\n" for e in integrity))
        (self.home / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in (
            {"ts_utc": "2026-12-07T20:38:00+00:00", "event": "service_start", "mode": "standby"},
            {"ts_utc": "2026-12-08T02:50:30+00:00", "event": "mode_change", "previous": "standby",
             "mode": "public_stage", "reason": "nightly_live_window"},
            {"ts_utc": "2026-12-08T02:46:00+00:00", "event": "set_started", "subject": "Jane Performer",
             "email": "jane@example.org"})))
        (self.clips / "sets.jsonl").write_text(json.dumps({
            "type": "set", "start_epoch": et_epoch(21, 46), "end_epoch": et_epoch(21, 56), "duration_s": 600,
            "performer": "Jane Performer"}) + "\n")
        (self.clips / "captions.jsonl").write_text("".join(json.dumps(c) + "\n" for c in (
            {"start_epoch": et_epoch(21, 47), "end_epoch": et_epoch(21, 47, 3), "text": CAPTION_TEXT},
            {"start_epoch": et_epoch(21, 48), "end_epoch": et_epoch(21, 48, 2), "text": CAPTION_TEXT})))
        # A set that started before the window and overlaps it, and the session ledger (WAL, like production).
        with (self.clips / "sets.jsonl").open("a") as fh:
            fh.write(json.dumps({"type": "auto_set", "start_epoch": et_epoch(21, 20), "end_epoch": et_epoch(21, 35),
                                 "duration_s": 900}) + "\n")
        self.sessions_dir = self.tmp / "box2-sessions"
        self.sessions_dir.mkdir()
        con = sqlite3.connect(self.sessions_dir / "sessions.db")
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE sessions (id TEXT, kind TEXT, state TEXT, privacy TEXT, title TEXT, notes TEXT, "
                    "subject TEXT, consent_ref TEXT, authorized_by TEXT, origin TEXT, created_epoch REAL, "
                    "started_epoch REAL, ended_epoch REAL, planned_end_epoch REAL, end_reason TEXT, "
                    "interrupted INTEGER, transcript_state TEXT)")
        con.execute("INSERT INTO sessions VALUES ('prv-1', 'private_rehearsal', 'finished', 'private', "
                    "'Jane Performer title', 'notes about jane@example.org', 'Jane Performer', 'consent-77', "
                    "'Jane Performer', 'cli', ?, ?, ?, NULL, 'time up', 0, 'done')",
                    (et_epoch(15, 10), et_epoch(15, 10), et_epoch(15, 25)))
        con.commit()
        con.close()
        seg = self.clips / "ring" / "seg_000100.ts"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10:duration=2", "-f", "lavfi",
               "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
               "-f", "mpegts", str(seg))
        os.utime(seg, (et_epoch(21, 52), et_epoch(21, 52)))
        self.before = (tree_digest(self.home), tree_digest(self.clips), tree_digest(self.sessions_dir))

    def run_capture(self, **kw):
        args = argparse.Namespace(date="2026-12-07", from_="21:30", to="23:30", set_start="21:46",
                                  box2_home=str(self.home), clips="", out=str(self.tmp / "evidence"),
                                  speed_probe_s=0.0, copy_media=False, copy_private=False, analyse_media=True,
                                  max_media=10, gap=[])
        for k, v in kw.items():
            setattr(args, k, v)
        return cap.Capture(args).run()

    def test_read_only_redacted_and_measures_the_window(self):
        archive = self.run_capture(copy_media=True, copy_private=True)
        self.assertEqual((tree_digest(self.home), tree_digest(self.clips), tree_digest(self.sessions_dir)),
                         self.before)  # nothing changed, the session ledger included
        with tarfile.open(archive) as tar:
            names = tar.getnames()
            blob = "\n".join(tar.extractfile(m).read().decode(errors="replace") for m in tar.getmembers()
                             if m.isfile())
        for secret in (SECRET_KEY, NVR_PASS, "192.168.1.20", "Jane Performer", "jane@example.org", CAPTION_TEXT,
                       "rtsp://admin", "consent-77", "notes about"):
            self.assertNotIn(secret, blob)
        self.assertFalse(any("private" in n for n in names), names)  # private material is never packed
        share = self.tmp / "evidence" / "shareable"
        for name in ("status.json", "facts.json", "media_in_window.json", "sets_window.json"):
            json.loads((share / name).read_text())  # still valid JSON after redaction
        facts = json.loads((share / "facts.json").read_text())
        self.assertEqual(facts["integrity"]["records"], 2)
        self.assertEqual(facts["integrity"]["mic_queue_full_fraction"], 0.5)
        self.assertEqual(facts["integrity"]["status_codes_by_authority_mode"],
                         {"standby": {"HEALTHY": 1}, "public_stage": {"HEALTHY": 1}})
        self.assertEqual(facts["integrity"]["mic_interrupted_while_room_audio_on"], 0)
        self.assertEqual(facts["ring_segment_seconds"], {"value": 10.0, "source": "config"})
        self.assertTrue(facts["ring_coverage"]["window_start_still_in_ring"] is False)  # one segment at 21:52
        self.assertTrue(facts["ring_coverage"]["window_end_still_in_ring"])
        self.assertEqual((facts["media_files_written_in_window"], facts["media_files_written_after_window"]),
                         (1, 0))
        self.assertEqual(facts["caption_lines_in_window"], 2)
        timing = [json.loads(x) for x in (share / "caption_timing_window.jsonl").read_text().splitlines()]
        self.assertEqual([t["words"] for t in timing], [9, 9])  # word counts, never the words
        self.assertEqual(facts["caption_gaps_over_20s"], [{"from": "21:47:03", "to": "21:48:00", "s": 57.0}])
        sets = json.loads((share / "sets_window.json").read_text())
        self.assertEqual(len(sets), 2)  # the set that began before the window and overlaps it is kept
        ledger = json.loads((share / "sessions_recent.json").read_text())
        self.assertEqual([s["id"] for s in ledger["sessions"]], ["prv-1"])
        self.assertNotIn("title", ledger["sessions"][0])
        self.assertEqual(facts["sessions"], {"created_since_48h_before_window": 1, "public_in_window": 0})
        self.assertEqual(list((self.tmp / "evidence" / "private").glob(".ledger-copy*")), [])  # copy removed
        media = json.loads((share / "media_in_window.json").read_text())
        self.assertEqual([m["name"] for m in media], ["seg_000100.ts"])
        self.assertEqual(media[0]["audio"]["dropouts"], 0)
        private = self.tmp / "evidence" / "private"
        self.assertEqual(oct(private.stat().st_mode & 0o777), "0o700")
        self.assertIn(CAPTION_TEXT, (private / "captions_window.jsonl").read_text())
        self.assertTrue((private / "media" / "ring" / "seg_000100.ts").exists())

    def test_gap_correlation_from_the_capture(self):
        journal = "\n".join([
            "2026-12-07T21:44:00-0500 jetson python3[9]: Stage Director state: tracking, action: track_face, candidates: 1",
            "2026-12-07T21:47:10-0500 jetson python3[9]: Stage Director state: lost, action: hold_wide, candidates: 0",
        ])
        with mock.patch.object(cap, "run_readonly", side_effect=lambda cmd, **kw:
                               journal if cmd[0] == "journalctl" and "box2-stream.service" in cmd else ""):
            self.run_capture(gap=["21:47:03-21:48:00"])
        share = self.tmp / "evidence" / "shareable"
        self.assertIn("Stage Director state: lost", (share / "journal_events.txt").read_text())
        gaps = json.loads((share / "gaps.json").read_text())
        self.assertEqual(gaps[0]["tracker"]["states_seen"], ["lost", "tracking"])
        # "HH:MM:SS-HH:MM:SS" looks like a MAC address to the redactor, so the report writes "to"
        self.assertIn("## 21:47:03 to 21:48:00", (share / "gaps.md").read_text())

    def test_private_material_is_copied_only_on_request(self):
        self.run_capture()
        private = self.tmp / "evidence" / "private"
        self.assertEqual(list(private.rglob("*")), [])

    def test_refuses_to_reuse_an_existing_folder(self):
        (self.tmp / "evidence").mkdir()
        with self.assertRaises(FileExistsError):
            self.run_capture()


ON_AIR = {"room_video": True, "room_audio": True, "asr": False, "face_tracking": True, "local_recording": True}
PRIVATE = {"room_video": False, "room_audio": False, "asr": False, "face_tracking": False, "local_recording": True}
RENDER = {"fps": 15.0, "size": "1920x1080", "high_res_ingest": True}


def fixed_samples(hours=5.0, every=10.0, speed=0.99995, drops_per_hour=0, since="2026-12-08 21:00:00",
                  repeats_per_s=0.15, spike=None, restart_at_s=None, private_s=0.0, private_flags=None,
                  room_audio=True, drop_at_s=None, underrun_at_s=None, interruption_at_s=None):
    """Status samples as the fixed program writes them: 15 frames a second sent, a few of them repeats. On a
    fixed clock media keeps pace with the wall exactly, so 0.99995 (about 1 s over five hours) stands for
    measurement noise. ``spike`` = (from_s, to_s, repeats_per_s) is a stretch where rendering falls behind
    and the clock fills with repeats; ``restart_at_s`` starts a new encoder run (counters from zero);
    the first ``private_s`` seconds are in private mode. A performer is framed for 10 minutes in every 30;
    ``drop_at_s``, ``underrun_at_s`` and ``interruption_at_s`` add one microphone event at that time."""
    out = []
    n = int(hours * 3600 / every) + 1
    for i in range(n):
        t = i * every
        base, run_since, restarts = 0.0, since, 0
        if restart_at_s is not None and t >= restart_at_s:
            base, run_since, restarts = restart_at_s, "2026-12-09 00:30:00", 1
        rt = t - base
        media = rt * speed
        reps = rt * repeats_per_s
        if spike:
            a, b, r = spike
            reps += max(0.0, min(rt, b - base) - max(0.0, a - base)) * (r - repeats_per_s) if rt > a - base else 0.0
        private = t < private_s
        flags = (private_flags or PRIVATE) if private else (ON_AIR if room_audio else dict(ON_AIR, room_audio=False))
        out.append({"t": 1.8e9 + t, "mono": 100.0 + t, "state": "live", "since": run_since, "restarts": restarts,
                    "mode": "private" if private else "public_stage", "view": "private" if private else "auto",
                    "out_time": f"{int(media // 3600):02d}:{int(media % 3600 // 60):02d}:{media % 60:09.6f}",
                    "speed_60s": speed, "framed": (t // 600) % 3 == 1, "render": RENDER, "authorities": flags,
                    "signal": {"mic_verified": bool(flags["room_audio"]), "av_drift_ms": 50.0,
                               "mic_interruptions": int(interruption_at_s is not None and t >= interruption_at_s)},
                    "bitrate": "4480.1kbits/s",
                    "frame_clock": {"rendered": int(rt * 15 - reps), "repeated": int(reps), "resets": 0,
                                    "overruns": int(rt * 0.1), "worst_render_ms": 140.0},
                    "audio_health": {"samples_written": int(rt * 48000),
                                     "mic_chunks_dropped": int(rt / 3600 * drops_per_hour)
                                     + int(drop_at_s is not None and t >= drop_at_s),
                                     "mic_underruns": int(underrun_at_s is not None and t >= underrun_at_s), "mixer_resyncs": 0, "write_stalls": 0, "write_stall_s": 0.0,
                                     "av_writer_offset_ms": 20 + i % 5}})
    return out


def strip_counters(samples):
    return [{k: v for k, v in s.items() if k not in ("frame_clock", "audio_health", "speed_60s")} for s in samples]


def fixed_system(hours=5.0, every=60.0, rss_growth_mb=0.0, hottest=61.0):
    n = int(hours * 3600 / every) + 1
    return [{"t": 1.8e9 + i * every, "mono": 100.0 + i * every, "temps": {"cpu": hottest, "gpu": 58.5},
             "mem_available_mb": 3100.0, "mem_total_mb": 7620.0, "cpu_pct": 55.0, "box2_cpu_pct": 180.0,
             "ffmpeg_cpu_pct": 120.0, "gpu_pct": 30.0, "cpu_clock_ratio": 1.0,
             "box2_rss_mb": 900.0 + rss_growth_mb * i / max(1, n - 1), "ffmpeg_rss_mb": 310.0}
            for i in range(n)]


def ring_entry(name="seg_1.ts", room_video=True, repeat_fraction=0.004, freezes=0, dropouts=0):
    return {"file": name, "room_video": room_video, "audio": {"dropouts": dropouts},
            "video": {"timestamp_gaps": 0}, "decode": {"decode_error_lines": 0},
            "picture": {"frames": 225, "pictures": round(225 * (1 - repeat_fraction)),
                        "repeat_fraction": repeat_fraction, "freezes": freezes,
                        "longest_freeze_s": 2.5 if freezes else 0.0}}


SYSTEM = fixed_system()
RING = [ring_entry(f"seg_{i}.ts") for i in range(30)]
WATCHDOG_LINE = ("2026-12-08T23:10:04-0500 jetson box2-stream[812]: problem: no new video for 20 s (encoder input "
                 "blocked 23 s: FFmpeg is not reading (its output or the encoder stalled)); restarting (retrying in 6 s)")


class EnduranceJudgeTests(unittest.TestCase):
    def test_a_clean_five_hours_with_the_fix_passes(self):
        res = mon.judge(fixed_samples(), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["verdict"], "PASS", json.dumps(res["criteria"], indent=1))
        for key in ("pacing", "audio", "picture", "watchdog", "continuity", "resources"):
            self.assertEqual(res["sections"][key]["verdict"], "PASS", key)
        self.assertEqual(res["criteria"]["private_mode_isolated"]["result"], "INFO")  # not exercised; smoke does
        self.assertEqual(res["criteria"]["worst_minute_pictures"]["value"]["nominal_fps"], 15.0)

    def test_a_startup_resync_and_a_fixed_offset_are_reported_apart_from_the_strict_criteria(self):
        # Dec 12 regression: the CP7 counters covered only the monitored interval. A resync before monitoring
        # is in every sample's absolute value (so its delta is 0); it is shown, and the strict criteria hold.
        samples = fixed_samples(hours=0.5)
        for i, x in enumerate(samples):
            x["audio_health"]["mixer_resyncs"] = 1
            x["audio_health"]["av_writer_offset_ms"] = -500 + (350 if i % 2 else 0)   # 350 ms spread, no trend
        res = mon.judge(samples, [], RING, fixed_system(hours=0.5), 0.5)
        crit = res["criteria"]
        self.assertEqual(crit["mixer_resyncs"]["result"], "PASS")          # none during monitoring
        self.assertIn("during monitoring", crit["mixer_resyncs"]["required"])
        before = crit["audio_counters_before_monitoring"]
        self.assertEqual(before["result"], "INFO")
        self.assertEqual(before["value"][0]["mixer_resyncs"], 1.0)
        drift = crit["av_offset_drift"]
        self.assertEqual(drift["result"], "FAIL")                          # still strict: 350 > 100 ms
        run = drift["value"]["runs"][0]
        self.assertEqual((run["first_ms"], run["spread_ms"]), (-500.0, 350.0))
        self.assertLess(abs(run["trend_ms_per_min"]), 1.0)                 # a spread, not a drift

    def test_a_constant_lead_fails_the_level_bound_although_its_spread_passes(self):
        # Dec 11: the writer offset sat at -400 ms for 20 minutes with almost no spread. The spread criterion
        # alone passes that; the +/-150 ms level bound (approved Dec 12) does not.
        samples = fixed_samples(hours=0.5)
        for i, x in enumerate(samples):
            x["audio_health"]["av_writer_offset_ms"] = -400 + (10 if i % 2 else 0)
        crit = mon.judge(samples, [], RING, fixed_system(hours=0.5), 0.5)["criteria"]
        self.assertEqual(crit["av_offset_drift"]["result"], "PASS")
        self.assertEqual(crit["av_offset_level"]["result"], "FAIL")
        self.assertEqual(crit["av_offset_level"]["value"]["worst_ms"], -400)
        self.assertIn("av_sync_probe", crit["av_offset_level"]["required"])

    def test_one_sample_past_the_level_bound_fails(self):
        samples = fixed_samples(hours=0.5)
        samples[40]["audio_health"]["av_writer_offset_ms"] = 151
        crit = mon.judge(samples, [], RING, fixed_system(hours=0.5), 0.5)["criteria"]
        self.assertEqual(crit["av_offset_level"]["result"], "FAIL")
        self.assertEqual(crit["av_offset_level"]["value"]["samples_outside"], 1)
        samples[40]["audio_health"]["av_writer_offset_ms"] = 150
        crit = mon.judge(samples, [], RING, fixed_system(hours=0.5), 0.5)["criteria"]
        self.assertEqual(crit["av_offset_level"]["result"], "PASS")

    def test_the_revision_timing_shows_a_stall_before_monitoring_beside_the_interval(self):
        samples = fixed_samples(hours=0.25)
        stall_event = {"t": 1.9, "kind": "audio_write_stall", "waited_s": 0.606}
        for i, x in enumerate(samples):
            x["p1"] = {"paths": {"audio_write": [1000 + 20 * i, 1, 1, 606.0], "render": [500 + 10 * i, 0, 0, 90.0]},
                       "counters": {}, "startup": {"stream_init": 0.0, "mixer_first_write_done": 0.05,
                                                   "encoder_spawned": 0.21, "first_video_write_done": 0.9},
                       "events_total": 1, "since_s": 300.0 + 10 * i, "instrumentation_errors": 0}
            if i == 0:
                x["p1"]["events"] = [stall_event]
        res = mon.judge(samples, [], RING, fixed_system(hours=0.25), 0.25)
        t = res["criteria"]["p1_timing"]
        self.assertEqual(t["result"], "INFO")
        run = t["value"][0]
        self.assertEqual(run["lifetime_paths"]["audio_write"]["over_250ms"], 1)
        self.assertEqual(run["monitored_paths"]["audio_write"]["over_250ms"], 0)
        self.assertEqual(run["events"], [stall_event])
        self.assertEqual(run["startup_s"]["encoder_spawned"], 0.21)
        self.assertEqual(res["sections"]["timing"]["verdict"], "INFO")

    def test_compact_timing_carries_events_only_when_new_ones_arrive(self):
        mon._P1_EVENTS_SEEN["total"] = 0
        full = {"paths": {"audio_write": {"n": 5, "total_s": 0.1, "worst_ms": 30.0,
                                          "over_ms": {"50": 0, "100": 0, "250": 0, "1000": 0}}},
                "events_total": 2, "events": [{"t": 0.1, "kind": "a"}, {"t": 0.2, "kind": "b"}], "startup": {}}
        first = mon.p1_compact(full)
        self.assertEqual(first["paths"]["audio_write"], [5, 0, 0, 30.0])
        self.assertEqual(len(first["events"]), 2)
        self.assertNotIn("events", mon.p1_compact(full))
        self.assertIsNone(mon.p1_compact(None))

    def test_the_december_speed_fails(self):
        # 0.985 of real time: about 270 s behind after five hours.
        res = mon.judge(strip_counters(fixed_samples(speed=0.985)), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["verdict"], "FAIL")
        self.assertEqual(res["sections"]["pacing"]["verdict"], "FAIL")
        self.assertEqual(res["criteria"]["speed_every_window"]["value"]["window_s"], 600)
        self.assertEqual(res["criteria"]["media_deficit"]["result"], "FAIL")
        self.assertGreater(res["criteria"]["media_deficit"]["value"], 250)

    def test_a_good_run_without_the_counters_is_incomplete_not_pass(self):
        res = mon.judge(strip_counters(fixed_samples()), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["verdict"], "INCOMPLETE")
        self.assertEqual(res["criteria"]["mic_drops"]["result"], "NOT MEASURED")
        self.assertEqual(res["criteria"]["repeat_fraction"]["result"], "NOT MEASURED")

    def test_a_slow_drift_with_the_fix_still_fails(self):
        # 0.9995 looks like real time in any one minute, yet loses 9 s over five hours.
        res = mon.judge(fixed_samples(speed=0.9995), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["speed_every_window"]["result"], "PASS")
        self.assertEqual(res["criteria"]["media_deficit"]["result"], "FAIL")

    def test_repeats_cannot_hide_a_slow_picture(self):
        # Real time is held (speed 1.0), but for two minutes a third of the frames sent are repeats: only
        # 10 new pictures a second. Over five hours repeats stay near 1 %, so only the per-minute check sees it.
        res = mon.judge(fixed_samples(spike=(3600, 3720, 5.0)), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["sections"]["pacing"]["verdict"], "PASS")
        self.assertEqual(res["criteria"]["repeat_fraction"]["result"], "PASS")
        worst = res["criteria"]["worst_minute_pictures"]
        self.assertEqual(worst["result"], "FAIL", worst)
        self.assertAlmostEqual(worst["value"]["pictures_per_s"], 10.0, delta=0.6)
        self.assertEqual(res["sections"]["picture"]["verdict"], "FAIL")
        # Sustained: 2 repeats a second all night fails the run-wide limit too.
        res = mon.judge(fixed_samples(repeats_per_s=2.0), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["repeat_fraction"]["result"], "FAIL")

    def test_the_recording_flags_a_slow_or_frozen_camera_for_review(self):
        ring = RING[:-2] + [ring_entry("seg_slow.ts", repeat_fraction=0.5), ring_entry("seg_frz.ts", freezes=1)]
        res = mon.judge(fixed_samples(), [], ring, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["ring_picture_repeats"]["result"], "REVIEW")
        self.assertEqual(res["criteria"]["ring_picture_repeats"]["value"]["lowest_segment"], "seg_slow.ts")
        self.assertEqual(res["criteria"]["ring_freezes"]["result"], "REVIEW")
        self.assertEqual(res["verdict"], "INCOMPLETE")  # a person must look before it can pass
        # The same segments while house programming is on air (a still slide) are not judged.
        quiet = RING + [ring_entry("seg_slide.ts", room_video=False, repeat_fraction=0.97, freezes=1)]
        self.assertEqual(mon.judge(fixed_samples(), [], quiet, SYSTEM, 5.0)["verdict"], "PASS")

    def test_watchdog_stalls_are_judged_apart_from_the_repaired_pacing(self):
        s = fixed_samples(restart_at_s=7800)
        res = mon.judge(s, [WATCHDOG_LINE], RING, SYSTEM, 5.0)
        self.assertEqual(res["sections"]["pacing"]["verdict"], "PASS")
        self.assertEqual(res["sections"]["audio"]["verdict"], "PASS")  # counters restart with the encoder
        self.assertEqual(res["sections"]["watchdog"]["verdict"], "FAIL")
        wd = res["criteria"]["watchdog_stalls"]["value"]
        self.assertEqual(wd["count"], 1)
        self.assertIn("encoder input blocked", list(wd["by_cause"])[0])
        self.assertNotIn("jetson", json.dumps(wd))
        self.assertEqual(res["criteria"]["no_restarts"]["result"], "FAIL")
        self.assertIn("not a repair", res["criteria"]["watchdog_stalls"]["required"])

    def test_a_scheduled_vod_rollover_is_not_a_restart(self):
        s = fixed_samples()
        for x in s[900:]:
            x["since"] = "2026-12-09 00:00:07"
        line = "2026-12-09T00:00:00-0500 jetson box2-stream[812]: Scheduled 3-hour VOD rollover at 12:00 AM"
        res = mon.judge(s, [line], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["no_restarts"]["result"], "PASS")
        self.assertEqual(res["criteria"]["watchdog_stalls"]["result"], "PASS")

    def test_short_runs_restarts_drops_and_ring_holes_fail(self):
        res = mon.judge(fixed_samples(hours=4.0), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["duration"]["result"], "FAIL")
        s = fixed_samples()
        for x in s[900:]:
            x["since"] = "2026-12-09 01:30:00"
        self.assertEqual(mon.judge(s, [], RING, SYSTEM, 5.0)["criteria"]["no_restarts"]["result"], "FAIL")
        res = mon.judge(fixed_samples(drops_per_hour=200), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["mic_drops"]["result"], "FAIL")
        self.assertEqual(res["sections"]["audio"]["verdict"], "FAIL")
        res = mon.judge(fixed_samples(), [], [ring_entry(dropouts=3)], SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["ring_audio_clean"]["result"], "FAIL")

    def test_microphone_is_judged_only_while_room_audio_is_on_air(self):
        res = mon.judge(fixed_samples(room_audio=False), [], RING, SYSTEM, 5.0)
        self.assertEqual(res["criteria"]["mic_drops"]["result"], "NOT MEASURED")
        self.assertIn("never on air", res["criteria"]["mic_drops"]["value"])

    def test_resources(self):
        res = mon.judge(fixed_samples(), [], RING, fixed_system(rss_growth_mb=600, hottest=86.0), 5.0)
        self.assertEqual(res["criteria"]["memory_growth"]["result"], "FAIL")
        self.assertEqual(res["criteria"]["temperature"]["result"], "FAIL")
        self.assertEqual(res["criteria"]["cpu"]["result"], "INFO")
        low = fixed_system()
        low[100]["mem_available_mb"] = 300.0
        self.assertEqual(mon.judge(fixed_samples(), [], RING, low, 5.0)["criteria"]["memory_headroom"]["result"], "FAIL")

    def test_smoke_private_mode_isolation(self):
        ok = mon.judge(fixed_samples(hours=0.25, private_s=180), [], RING[:3], fixed_system(0.25, 10), 0.25,
                       kind="smoke", expect_commit="5e74895", commit="5e748955cfe61cf96d85abe5da11cd3367fa49af")
        self.assertEqual(ok["verdict"], "PASS", json.dumps(ok["criteria"], indent=1))
        self.assertEqual(ok["criteria"]["memory_growth"]["result"], "INFO")
        leak = fixed_samples(hours=0.25, private_s=180, private_flags=dict(PRIVATE, room_audio=True))
        res = mon.judge(leak, [], RING[:3], fixed_system(0.25, 10), 0.25, kind="smoke")
        self.assertEqual(res["criteria"]["private_mode_isolated"]["result"], "FAIL")
        none = mon.judge(fixed_samples(hours=0.25), [], RING[:3], fixed_system(0.25, 10), 0.25, kind="smoke")
        self.assertEqual(none["criteria"]["private_mode_isolated"]["result"], "NOT MEASURED")
        wrong = mon.judge(fixed_samples(hours=0.25, private_s=180), [], RING[:3], fixed_system(0.25, 10), 0.25,
                          kind="smoke", expect_commit="5e74895", commit="ab97b31aaaa")
        self.assertEqual(wrong["criteria"]["installed_revision"]["result"], "FAIL")

    def test_journal_classification(self):
        lines = [WATCHDOG_LINE,
                 "2026-12-08T23:40:00-0500 h box2-stream[1]: problem: no new video for 20 s (renderer wrote no "
                 "frame for 21 s); restarting (retrying in 6 s)",
                 "2026-12-08T23:50:00-0500 h box2-stream[1]: problem: no new video for 20 s; restarting",
                 "2026-12-08T23:55:00-0500 h box2-stream[1]: problem: ffmpeg exited: Conversion failed! (retrying)",
                 "2026-12-08T23:56:00-0500 h box2-stream[1]: problem: NVR not found at 192.168.1.20"]
        j = mon.classify_journal(lines)
        self.assertEqual(len(j["watchdog"]), 3)
        self.assertEqual(sorted(j["watchdog_classes"].values()), [1, 1, 1])
        self.assertEqual(len(j["encoder_exits"]), 1)
        self.assertNotIn("192.168.1.20", json.dumps(j))

    def test_report_from_a_saved_folder(self):
        tmp = Path(tempfile.mkdtemp(prefix="box2-p1end-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "samples.jsonl").write_text("".join(json.dumps(s) + "\n" for s in fixed_samples()))
        (tmp / "ring.jsonl").write_text("".join(json.dumps(r) + "\n" for r in RING))
        (tmp / "system.jsonl").write_text("".join(json.dumps(r) + "\n" for r in SYSTEM))
        self.assertEqual(mon.report(tmp, 5.0), 0)
        md = (tmp / "report.md").read_text()
        self.assertTrue(md.startswith("# P1 endurance: PASS"))
        self.assertIn("## 20-second watchdog stalls (UNRESOLVED", md)
        self.assertLess(md.index("## Frame pacing"), md.index("## 20-second watchdog"))

    def test_system_sampler_reads_the_service_and_its_children(self):
        sampler = mon.SystemSampler(pid_getter=os.getpid)
        child = subprocess.Popen(["sleep", "5"])
        self.addCleanup(child.kill)
        first = sampler()
        sum(i * i for i in range(300000))
        second = sampler()
        self.assertGreater(first["box2_rss_mb"], 1.0)
        self.assertIn("box2_cpu_pct", second)
        self.assertIn("cpu_pct", second)
        self.assertEqual(second["ffmpeg_procs"], 0)  # only FFmpeg children count, and no command line is read

    def test_monitor_run_is_read_only_and_redacts_samples(self):
        tmp = Path(tempfile.mkdtemp(prefix="box2-p1run-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        home = tmp / "home"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({"clip_dir": str(tmp / "clips"), "twitch_key": SECRET_KEY}))
        (home / "status.json").write_text(json.dumps({"state": "live", "since": "s", "out_time": "00:00:01.000000",
                                                      "ptz": {"ip": "192.168.1.30", "preset": 3},
                                                      "nvr_ip": "192.168.1.30"}))
        (home / "INSTALLED_FROM.txt").write_text("# Installed 20261209T150000Z from 5e748955cfe61cf96d85abe5da11cd3367fa49af\n")
        before = tree_digest(home)
        args = argparse.Namespace(box2_home=str(home), out=str(tmp / "out"), hours=0.0006, every_s=0.5,
                                  ring_every_s=600.0, expect_commit="5e74895",
                                  system_sampler=mon.SystemSampler(pid_getter=lambda: None))
        self.assertEqual(mon.run(args), 1)  # far too short: never a PASS
        self.assertEqual(tree_digest(home), before)
        samples = (tmp / "out" / "samples.jsonl").read_text()
        self.assertNotIn("192.168.1.30", samples)
        self.assertIn('"preset": 3', samples)
        report = json.loads((tmp / "out" / "report.json").read_text())
        self.assertEqual(report["criteria"]["installed_revision"]["result"], "PASS")
        self.assertEqual(oct((tmp / "out").stat().st_mode & 0o777), "0o700")

    def test_smoke_and_status_commands(self):
        tmp = Path(tempfile.mkdtemp(prefix="box2-p1smoke-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        home = tmp / "home"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({"clip_dir": str(tmp / "clips"), "nvr_password": NVR_PASS}))
        (home / "status.json").write_text(json.dumps({
            "state": "live", "since": "s", "out_time": "00:00:01.000000", "nvr_ip": "192.168.1.30",
            "operating_mode": "standby", "frame_clock": {"rendered": 10, "repeated": 1},
            "last_error": f"rtmp://live.twitch.tv/app/{SECRET_KEY}"}))
        before = tree_digest(home)
        args = argparse.Namespace(box2_home=str(home), out=str(tmp / "smoke"), minutes=0.02, every_s=0.5,
                                  system_sampler=mon.SystemSampler(pid_getter=lambda: None), expect_commit="")
        self.assertEqual(mon.smoke(args), 1)
        self.assertIn("Audio/video sync", (tmp / "smoke" / "manual_checks.md").read_text())
        self.assertTrue((tmp / "smoke" / "report.md").read_text().startswith("# P1 smoke test (automated part)"))
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(mon.main(["status", "--box2-home", str(home), "--json"]), 0)
        rec = json.loads(buf.getvalue())
        self.assertEqual(rec["status"]["mode"], "standby")
        for secret in (SECRET_KEY, "192.168.1.30", NVR_PASS):
            self.assertNotIn(secret, buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            mon.main(["status", "--box2-home", str(home)])
        self.assertIn("repeated 1 (9.09 %)", buf.getvalue())
        self.assertEqual(tree_digest(home), before)


def ny(day: str, hhmm: str):
    from datetime import timezone
    return datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M").replace(
        tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)


class ProductionStandardAndOverheadTests(unittest.TestCase):
    """Production acceptance is stricter than the CI bench, and the measurement must not load the broadcast."""

    def test_no_microphone_event_is_accepted_during_a_set(self):
        clean = mon.judge(fixed_samples(), [], RING, SYSTEM, 5.0)
        self.assertEqual(clean["criteria"]["mic_in_sets"]["result"], "PASS")
        self.assertGreater(clean["criteria"]["mic_in_sets"]["value"]["set_minutes"], 90)
        # One 50 ms gap during a set (minute 12): far under 0.1 %, so the old criteria pass, the production one fails.
        gap = mon.judge(fixed_samples(underrun_at_s=720), [], RING, SYSTEM, 5.0)
        self.assertEqual(gap["criteria"]["mic_underruns"]["result"], "PASS")
        self.assertEqual(gap["criteria"]["mic_in_sets"]["result"], "FAIL")
        self.assertEqual(gap["criteria"]["mic_in_sets"]["value"]["events"][0]["underruns"], 1)
        self.assertEqual(gap["verdict"], "FAIL")
        for kw in ({"drop_at_s": 1000}, {"interruption_at_s": 650}):
            with self.subTest(**kw):
                self.assertEqual(mon.judge(fixed_samples(**kw), [], RING, SYSTEM, 5.0)["criteria"]["mic_in_sets"]
                                 ["result"], "FAIL")
        # The same gap between sets (minute 25) is listed with its time but is not a set failure.
        between = mon.judge(fixed_samples(underrun_at_s=1500), [], RING, SYSTEM, 5.0)
        self.assertEqual(between["criteria"]["mic_in_sets"]["result"], "PASS")
        self.assertEqual(between["criteria"]["mic_events"]["value"]["count"], 1)
        self.assertFalse(between["criteria"]["mic_events"]["value"]["first"][0]["in_set"])
        # No set at all: not measured on the night; the smoke test leaves it to the night.
        none = fixed_samples()
        for x in none:
            x["framed"] = False
        self.assertEqual(mon.judge(none, [], RING, SYSTEM, 5.0)["criteria"]["mic_in_sets"]["result"], "NOT MEASURED")
        smoke = mon.judge(none[:100], [], [], fixed_system(0.25, 10), 0.25, kind="smoke")
        self.assertEqual(smoke["criteria"]["mic_in_sets"]["result"], "INFO")

    def test_sampler_asks_systemd_rarely_and_measures_itself(self):
        calls = []
        sampler = mon.SystemSampler(pid_getter=lambda: calls.append(1) or os.getpid())
        for _ in range(4):
            rec = sampler()
        self.assertEqual(len(calls), 1, "the service PID is cached while the process lives")
        self.assertIn("monitor_cpu_pct", rec)
        self.assertGreaterEqual(rec["monitor_cpu_pct"], 0.0)
        res = mon.judge(fixed_samples(hours=0.25), [], [], [dict(r, monitor_cpu_pct=0.4) for r in fixed_system(0.25, 10)],
                        0.25, kind="smoke")
        self.assertEqual(res["criteria"]["monitor_overhead"]["value"]["pct_of_one_core"]["median"], 0.4)

    def test_smoke_refuses_when_it_would_leave_no_time_to_roll_back(self):
        with mock.patch.object(mon, "smoke", return_value=0) as started:
            for day, hhmm, code in (("2026-12-09", "19:54", 0), ("2026-12-09", "19:55", 2),
                                    ("2026-12-09", "20:40", 2), ("2026-12-10", "01:00", 2),
                                    ("2026-12-10", "02:30", 0)):
                with self.subTest(at=hhmm), mock.patch.object(mon, "_now", lambda d=day, h=hhmm: ny(d, h)), \
                        contextlib.redirect_stdout(io.StringIO()), mock.patch.object(mon.os, "nice"):
                    self.assertEqual(mon.main(["smoke", "--minutes", "20"]), code)
            self.assertEqual(started.call_count, 2)

    def test_the_live_run_decodes_nothing_and_analyse_ring_runs_after_the_show(self):
        tmp = Path(tempfile.mkdtemp(prefix="box2-p1ring-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(setattr, cap, "FFMPEG_THREADS", None)
        home, ring = tmp / "home", tmp / "clips" / "ring"
        home.mkdir()
        ring.mkdir(parents=True)
        for i in range(3):
            ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15,noise=alls=12:allf=t", "-f", "lavfi",
                   "-i", "sine=frequency=300:sample_rate=48000", "-t", "2", "-c:v", "libx264", "-preset",
                   "ultrafast", "-c:a", "aac", "-f", "mpegts", str(ring / f"seg_000{i}.ts"))
            os.utime(ring / f"seg_000{i}.ts", (1.8e9 + i * 15, 1.8e9 + i * 15))
        (home / "config.json").write_text(json.dumps({"clip_dir": str(tmp / "clips")}))
        (home / "status.json").write_text(json.dumps({"state": "live", "since": "s", "out_time": "00:00:01.000000",
                                                      "operating_mode": "public_stage",
                                                      "authority": {"authorities": {"room_video": True}}}))
        args = argparse.Namespace(box2_home=str(home), out=str(tmp / "out"), hours=0.0004, every_s=0.3,
                                  ring_every_s=0.1, expect_commit="",
                                  system_sampler=mon.SystemSampler(pid_getter=lambda: None))
        with mock.patch.object(cap, "analyse_file", side_effect=AssertionError("decoded during the broadcast")):
            mon.run(args)
        listed = mon.load_jsonl(tmp / "out" / "ring.jsonl")
        self.assertTrue(listed)
        self.assertEqual({r["file"] for r in listed}, {"seg_0001.ts"})  # the newest closed segment, by time
        self.assertTrue(all("mtime" in r and "picture" not in r for r in listed))
        rep = json.loads((tmp / "out" / "report.json").read_text())
        self.assertIn("not analysed yet", json.dumps(rep["criteria"]["ring_audio_clean"]["value"]))
        out = io.StringIO()
        with mock.patch.object(mon, "_now", lambda: ny("2026-12-09", "21:00")), contextlib.redirect_stdout(out):
            self.assertEqual(mon.main(["analyse-ring", str(tmp / "out")]), 2)
        self.assertIn("REFUSED", out.getvalue())
        self.assertFalse((tmp / "out" / "ring-analysis.jsonl").exists())
        with mock.patch.object(mon, "_now", lambda: ny("2026-12-10", "03:00")), mock.patch.object(cap.os, "nice"), \
                contextlib.redirect_stdout(io.StringIO()):
            mon.main(["analyse-ring", str(tmp / "out")])
        self.assertEqual(cap.FFMPEG_THREADS, 1)
        done = mon.load_jsonl(tmp / "out" / "ring-analysis.jsonl")
        self.assertEqual(len(done), len(listed))
        self.assertTrue(all(r["picture"]["frames"] > 0 for r in done))
        rep = json.loads((tmp / "out" / "report.json").read_text())
        self.assertEqual(rep["criteria"]["ring_audio_clean"]["result"], "PASS")
        # A segment the ring rewrote before analysis is reported, not analysed.
        (tmp / "out" / "ring-analysis.jsonl").unlink()
        os.utime(ring / "seg_0001.ts", (1.8e9 + 999, 1.8e9 + 999))
        with mock.patch.object(mon, "_now", lambda: ny("2026-12-10", "03:00")), mock.patch.object(cap.os, "nice"), \
                contextlib.redirect_stdout(io.StringIO()):
            mon.main(["analyse-ring", str(tmp / "out")])
        rep = json.loads((tmp / "out" / "report.json").read_text())
        self.assertEqual(rep["criteria"]["ring_overwritten"]["value"], len(listed))

    def test_one_ffmpeg_thread_when_low_impact(self):
        self.addCleanup(setattr, cap, "FFMPEG_THREADS", None)
        self.assertEqual(cap._limit(), [])
        with mock.patch.object(cap.os, "nice", return_value=0) as nice:
            cap.low_impact()
        self.assertEqual(cap._limit(), ["-threads", "1", "-filter_threads", "1"])
        nice.assert_called()


if __name__ == "__main__":
    unittest.main()
