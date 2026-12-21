"""One independent repeat of the failed pinned R1+R2/P1R synthetic load, with compact evidence."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.integration import build


class TimingReceipt(unittest.TestCase):
    def test_pinned_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = build.build_stack(["r1", "r2"], "p1r", Path(tmp))
            pins = json.loads((build.HERE/"EXPECTED.json").read_text())["r1,r2"]["p1r"]
            self.assertEqual((b.commit, b.changed), (pins["commit"], pins["changed"]))
            cmd = [sys.executable, "tools/m0/p1_av_bench.py", "--checkout", str(b.worktree),
                   "--seconds", "28", "--warmup", "8", "--heavy-every", "5",
                   "--heavy-ms", "250", "--label", "ci"]
            result = subprocess.run(cmd, cwd=b.worktree, text=True, capture_output=True, timeout=600)
            self.assertEqual(result.returncode, 0)
            r = json.loads(result.stdout[result.stdout.index("{"):])
        out, clock = r["output"], r["frame_clock"]
        offsets = r["writer_offset_sampled"]
        print("G2-P1R", dict(speed=r["speed"], repeats=clock.get("repeated"), resets=clock.get("resets"),
                             gaps=out["gap_runs"], windows=out["gap_windows_10ms"],
                             drops=r["mic_chunks_dropped"], underruns=r["audio_health"].get("mic_underruns"),
                             lifetime_underruns=r["audio_health_whole_run"].get("mic_underruns"),
                             spread=offsets["spread_ms"], outside=offsets["outside_150"],
                             worst_pipe_ms=r["stdin_writes"]["worst_ms_whole_run"]))
        # Retain the exact pinned bench criteria. Device gates remain separate.
        self.assertGreater(r["speed"], 0.97)
        self.assertGreater(clock.get("repeated", 0), 0)
        self.assertEqual(clock.get("resets", 0), 0)
        self.assertEqual(out["gap_runs"], 0)
