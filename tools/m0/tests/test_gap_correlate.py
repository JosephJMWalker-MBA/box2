"""Caption-gap correlation: each cause the deployed code allows is told apart only by its own records.

The fixtures use the deployed (ab97b31) record shapes: journal lines in ``journalctl -o short-iso`` form,
``IntegritySnapshot.to_dict()`` fields, ``record_set_event`` entries and the capture's caption timing.
Passing tests are not evidence of what happened on Dec 11: that needs the capture from the Jetson.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

M0_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(M0_DIR))

import gap_correlate as gc  # noqa: E402

ET = ZoneInfo("America/New_York")
GAP = "21:10:24-21:17:02"


def t(h, m, s=0, day=11):
    return datetime(2026, 12, day, h, m, s, tzinfo=ET).timestamp()


def jline(h, m, s, msg, day=11, fmt="-0500"):
    return f"2026-12-{day:02d}T{h:02d}:{m:02d}:{s:02d}{fmt} jetson python3[812]: {msg}"


def sample(h, m, s, level=-32.0, floor=-62.0, verified=True, code="HEALTHY", asr=0.0, stalls=0, mic_int=0):
    return {"timestamp_epoch": t(h, m, s), "room_id": "box2", "status_code": code, "camera_verified": True,
            "camera_source_id": "nvr://<IP>/ch0 (1920x1080)", "mic_verified": verified,
            "mic_fail_closed_active": not verified, "mic_source_id": "nvr_ch0", "pre_mix_speech_isolated": True,
            "focus_sharpness": 120.0, "is_sharp": True, "face_luma": 110.0, "jukebox_luma": 90.0,
            "exposure_balanced": True, "underexposed_face": False, "speech_rms_dbfs": level,
            "noise_floor_dbfs": floor, "speech_snr_db": level - floor, "av_drift_ms": 0.0, "asr_lag_ms": asr,
            "sync_ok": True, "mic_interruption_count": mic_int, "video_stall_count": stalls}


def every_15s(h0, m0, s0, h1, m1, s1, **kw):
    out, cur, end = [], t(h0, m0, s0), t(h1, m1, s1)
    while cur <= end:
        d = datetime.fromtimestamp(cur, ET)
        out.append(sample(d.hour, d.minute, d.second, **kw))
        cur += 15
    return out


def digest(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


class GapCorrelationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="box2-gaps-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.share = self.tmp / "shareable"
        self.share.mkdir()
        # Captions before and after the gap only; a set (framed) that ends when tracking was lost.
        self.captions = [{"start_epoch": t(21, 9, 50), "end_epoch": t(21, 10, 24), "words": 30},
                         {"start_epoch": t(21, 17, 2), "end_epoch": t(21, 17, 9), "words": 9}]
        self.sets = [{"type": "auto_set", "start_epoch": t(21, 1, 0), "end_epoch": t(21, 10, 20), "duration_s": 560},
                     {"type": "auto_set", "start_epoch": t(21, 17, 0), "end_epoch": t(21, 40, 0), "duration_s": 1380}]
        self.journal = [jline(21, 1, 0, "Stage Director state: tracking, action: track_face, candidates: 1"),
                        jline(21, 10, 6, "Stage Director state: lost, action: hold_wide, candidates: 0"),
                        jline(21, 16, 58, "Stage Director state: tracking, action: track_face, candidates: 1")]
        self.integrity = every_15s(21, 9, 0, 21, 18, 0)
        self.audit = []

    def write(self):
        (self.share / "journal.txt").write_text("===== box2-stream.service\n" + "\n".join(self.journal) + "\n")
        (self.share / "integrity_window.jsonl").write_text("".join(json.dumps(x) + "\n" for x in self.integrity))
        (self.share / "sets_window.json").write_text(json.dumps(self.sets))
        (self.share / "audit_window.jsonl").write_text("".join(json.dumps(x) + "\n" for x in self.audit))
        (self.share / "caption_timing_window.jsonl").write_text("".join(json.dumps(x) + "\n" for x in self.captions))

    def run_gap(self, gap=GAP):
        self.write()
        data = gc.load_folder(self.share)
        return gc.correlate(data, *gc.parse_gap(gap, datetime(2026, 12, 11).date()))

    def test_speech_while_not_framed_points_at_the_tracking_gate(self):
        r = self.run_gap()
        self.assertIn("tracking gate", r["verdict"])
        self.assertEqual(r["tracker"]["at_start"]["state"], "lost")
        self.assertEqual(r["captions"], {"inside": 0, "last_before": "21:10:24", "first_after": "21:17:02"})
        self.assertLess(r["framed_s"], 60)
        self.assertGreater(r["integrity"]["speech_samples"], 20)

    def test_two_faces_are_reported_as_the_ambiguous_wait(self):
        self.journal[1] = jline(21, 10, 6, "Stage Director state: ambiguous, action: hold_wide, candidates: 2")
        r = self.run_gap()
        self.assertIn("tracking gate", r["verdict"])
        self.assertTrue(any("AMBIGUOUS" in s for s in r["supports"]))
        self.assertEqual(r["tracker"]["max_candidates"], 2)

    def test_microphone_check_failing_closed_is_told_apart(self):
        self.integrity = every_15s(21, 9, 0, 21, 10, 15) + every_15s(
            21, 10, 30, 21, 17, 0, verified=False, level=-90.0, code="STAGE_MIC_INTERRUPTED")
        r = self.run_gap()
        self.assertIn("microphone check", r["verdict"])
        self.assertGreater(r["integrity"]["mic_not_verified"], 20)
        self.assertEqual(r["integrity"]["speech_samples"], 0)  # a muted reading is not silence on stage

    def test_a_view_change_comes_first(self):
        self.journal.insert(1, jline(21, 9, 40, "Stage Director view transition: stage -> privacy"))
        r = self.run_gap()
        self.assertIn("view", r["verdict"])
        self.assertEqual(r["context"][0]["kind"], "view")

    def test_framed_with_speech_but_no_captions_points_at_the_caption_engine(self):
        self.sets = [{"type": "auto_set", "start_epoch": t(21, 1), "end_epoch": t(21, 40), "duration_s": 2340}]
        self.journal = [jline(21, 1, 0, "Stage Director state: tracking, action: track_face, candidates: 1")]
        self.integrity = every_15s(21, 9, 0, 21, 18, 0, asr=2500.0)
        r = self.run_gap()
        self.assertIn("caption engine", r["verdict"])
        self.assertEqual(r["integrity"]["asr_lag_ms_max"], 2500.0)
        self.assertTrue(any("framed" in s for s in r["weakens"]))

    def test_framed_and_quiet_is_silence(self):
        self.sets = [{"type": "auto_set", "start_epoch": t(21, 1), "end_epoch": t(21, 40), "duration_s": 2340}]
        self.integrity = every_15s(21, 9, 0, 21, 18, 0, level=-60.0)
        r = self.run_gap("21:10:24-21:11:00")
        self.assertIn("silence", r["verdict"])

    def test_no_samples_is_insufficient_not_a_cause(self):
        self.integrity = []
        r = self.run_gap()
        self.assertIn("insufficient evidence", r["verdict"])

    def test_times_after_midnight_and_journal_offsets(self):
        start, end = gc.parse_gap("23:59:30-00:00:40", datetime(2026, 12, 11).date())
        self.assertEqual(end - start, 70)
        start, _ = gc.parse_gap("00:10:00-00:11:00", datetime(2026, 12, 11).date())
        self.assertEqual(datetime.fromtimestamp(start, ET).day, 12)  # an early-morning gap is the next day
        for fmt in ("-0500", "-05:00"):
            self.assertEqual(gc.parse_journal_ts(jline(21, 10, 6, "x", fmt=fmt)), t(21, 10, 6))
        self.assertEqual(gc.parse_journal_ts("2026-12-12T02:10:06Z host p[1]: x"), t(21, 10, 6))

    def test_reads_only_and_never_uses_caption_text(self):
        self.captions[0]["text"] = "a private line that must not appear"
        self.write()
        before = digest(self.tmp)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = gc.main([str(self.tmp), "--date", "2026-12-11", "--gap", GAP, "--gap", "21:48:19-21:49:25"])
        self.assertEqual(rc, 0)
        self.assertEqual(digest(self.tmp), before)
        self.assertNotIn("private line", out.getvalue())
        self.assertIn("## 21:10:24 to 21:17:02", out.getvalue())
        self.assertIn("## 21:48:19 to 21:49:25", out.getvalue())


if __name__ == "__main__":
    unittest.main()
