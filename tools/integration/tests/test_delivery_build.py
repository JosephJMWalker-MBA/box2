"""Offline: exercise both pinned Directors and the real FFmpeg muxers. No camera or Twitch keys."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from tools.integration import build as B
from tools.jetson.box2_destination import remux_args


class DeliveryIntegration(unittest.TestCase):
    def test_both_directors(self):
        with tempfile.TemporaryDirectory() as tmp:
            for base in ("prod", "p1r"):
                built = B.build("d1", base, Path(tmp), tests="candidate")
                self.assertTrue(built.tests_ok, built.tests_tail)

    def test_real_ring_and_two_independent_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def run(args, data=b""):
                proc = subprocess.run(args, input=data, capture_output=True, timeout=25, cwd=tmp)
                self.assertEqual(proc.returncode, 0, proc.stderr[-600:])
                return proc.stdout

            stream = run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                          "testsrc2=size=320x180:rate=10", "-f", "lavfi", "-i",
                          "sine=frequency=440:sample_rate=48000", "-t", "12", "-map", "0:v", "-map", "1:a",
                          "-r", "30", "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
                          "-threads", "1", "-g", "60", "-keyint_min", "60", "-sc_threshold", "0",
                          "-c:a", "aac", "-ac", "2", "-flags", "+global_header", "-f", "tee",
                          "[f=mpegts:bsfs/v=dump_extra]pipe:1|[f=segment:segment_time=4:reset_timestamps=1:"
                          "bsfs/v=dump_extra]ring_%02d.ts"])
            ring = sorted(root.glob("ring_*.ts"))
            self.assertEqual(len(ring), 3)
            # Join in the middle of the TS, including a deliberately unaligned byte offset.
            for name, data in (("first.flv",stream[:len(stream)//2]), ("second.flv",stream[len(stream)//2+57:])):
                run(remux_args("ffmpeg")+[name], data)
            for f in ring + [root/"first.flv", root/"second.flv"]:
                js = run(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                          "stream=codec_name,nb_read_frames", "-of", "json", str(f)])
                counts = {x["codec_name"]:int(x["nb_read_frames"]) for x in json.loads(js)["streams"]}
                self.assertGreater(counts["aac"], 80)
                self.assertGreater(counts["h264"], 60)
