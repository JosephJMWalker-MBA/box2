"""The encoded A/V sync probe: recordings with a known offset, made from its own card, are judged correctly.

Synthetic files only (FFmpeg lavfi). They show the probe measures what it claims; they prove nothing about the
Jetson, the camera, the microphone or Twitch.
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools" / "m0"))
import av_sync_probe as probe  # noqa: E402

FFMPEG = shutil.which("ffmpeg")


def record(card: Path, out: Path, offset_ms: int):
    """The card as a 10 fps broadcast whose sound is offset_ms after (positive) or before its picture."""
    if offset_ms >= 0:
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(card),
               "-af", f"adelay={offset_ms}|{offset_ms}"]
    else:
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-itsoffset", f"{-offset_ms / 1000.0:.3f}",
               "-i", str(card), "-i", str(card), "-map", "0:v", "-map", "1:a"]
    cmd += ["-vf", "fps=10", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(out)]
    subprocess.run(cmd, check=True, timeout=300)


@unittest.skipIf(FFMPEG is None, "ffmpeg is required (CI installs it; a skip fails CI)")
class ProbeOnRecordingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp(prefix="box2-syncprobe-"))
        cls.card = probe.make_card(cls.dir / "card.mp4", duration_s=28.0, size="320x180")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def judge(self, offset_ms):
        out = self.dir / f"rec_{offset_ms}.flv"
        record(self.card, out, offset_ms)
        return probe.analyse(out)

    def test_in_sync_passes_and_the_range_holds_the_truth(self):
        r = self.judge(0)
        self.assertEqual(r["verdict"], "PASS", r)
        lo, hi = r["estimate_range_ms"]
        self.assertLessEqual(lo, 0.0)
        self.assertGreaterEqual(hi, 0.0)
        self.assertGreaterEqual(r["marks"], 10)

    def test_sound_late_within_the_window_passes(self):
        r = self.judge(100)
        self.assertEqual(r["verdict"], "PASS", r)
        lo, hi = r["estimate_range_ms"]
        self.assertTrue(lo <= 100 <= hi)

    def test_sound_far_too_late_fails(self):
        r = self.judge(320)
        self.assertEqual(r["verdict"], "FAIL", r)

    def test_sound_far_too_early_fails(self):
        r = self.judge(-250)
        self.assertEqual(r["verdict"], "FAIL", r)
        lo, hi = r["estimate_range_ms"]
        self.assertTrue(lo <= -250 <= hi)

    def test_near_the_edge_is_never_a_pass(self):
        r = self.judge(190)
        self.assertIn(r["verdict"], ("INCONCLUSIVE", "FAIL"), r)

    def test_auto_finds_a_small_card_in_a_busy_picture(self):
        # The card shrunk to a phone-sized patch in a moving picture, sound 60 ms late: --roi auto finds the patch.
        # "-t 28" bounds the recording: with FFmpeg 8 and 9, "-shortest" alone after this overlay and fps chain
        # sometimes failed to end it (3 of 16 runs wrote about 14,326 s of video after 28 s of audio). That
        # recording held the card's last frame for 99.8 % of its length, so no flash could be found. It was a
        # fault of this test's recording command, not of the probe: make_card gave the same file 12 of 12 times.
        out = self.dir / "rec_small.flv"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=28",
                        "-i", str(self.card),
                        "-filter_complex", "[1:v]scale=40:24[c];[0:v][c]overlay=x=470:y=250,fps=10[v];"
                                           "[1:a]adelay=60|60[a]",
                        "-map", "[v]", "-map", "[a]", "-t", "28", "-shortest", "-c:v", "libx264",
                        "-preset", "ultrafast", "-c:a", "aac", str(out)], check=True, timeout=300)
        r = probe.analyse(out, roi="auto")
        self.assertIn("located", r, r)
        self.assertEqual(r["verdict"], "PASS", r)
        self.assertIsInstance(r["roi"], list, r)
        x, y, w, h = r["roi"]                       # the chosen cell overlaps the 40 x 24 patch at (470, 250)
        self.assertTrue(x * 640 < 510 and (x + w) * 640 > 470 and y * 360 < 274 and (y + h) * 360 > 250, r)
        lo, hi = r["estimate_range_ms"]
        self.assertTrue(lo <= 60 <= hi, r)

    def test_auto_without_a_card_is_inconclusive(self):
        out = self.dir / "rec_nocard.flv"
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=20",
                        "-f", "lavfi", "-i", "sine=f=440:d=20", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", str(out)], check=True, timeout=300)
        r = probe.analyse(out, roi="auto")
        self.assertEqual(r["verdict"], "INCONCLUSIVE", r)
        self.assertIn("not found", r["why"])

    def test_nothing_paired_is_inconclusive(self):
        self.assertEqual(probe.verdict_for([], 100.0)["verdict"], "INCONCLUSIVE")


class VerdictTests(unittest.TestCase):
    def test_too_few_marks_is_inconclusive(self):
        self.assertEqual(probe.verdict_for([-40.0, -10.0, -60.0], 100.0)["verdict"], "INCONCLUSIVE")

    def test_a_single_certain_outlier_fails(self):
        offs = [-40.0] * 15 + [400.0]
        self.assertEqual(probe.verdict_for(offs, 100.0)["verdict"], "FAIL")

    def test_drift_during_the_measurement_is_not_a_pass(self):
        offs = [-80.0 + 12.0 * i for i in range(16)]          # moves 180 ms: wider than one frame
        r = probe.verdict_for(offs, 100.0)
        self.assertNotEqual(r["verdict"], "PASS")

    def test_onsets_need_a_real_rise(self):
        flat = [(i * 0.1, 10.0) for i in range(100)]
        self.assertEqual(probe.onsets(flat, 40.0, 1.0), [])
        steps = [(i * 0.1, 200.0 if i % 20 == 5 else 10.0) for i in range(100)]
        self.assertEqual([round(t, 1) for t in probe.onsets(steps, 40.0, 1.0)], [0.5, 2.5, 4.5, 6.5, 8.5])


if __name__ == "__main__":
    unittest.main()
