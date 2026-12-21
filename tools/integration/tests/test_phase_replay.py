"""Clock-only mechanism experiment. No media, actual scheduling, or device claims."""
import ast
from collections import Counter
import json
from pathlib import Path
import tempfile
import time
import unittest

from tools.integration import build
from tools.integration.tests.test_clock_probe import instrument


def replay(clock, phase):
    now = 0
    writer = clock(.1, clock=lambda: now/1000)
    offsets = Counter()
    for frame in range(1, 161):
        cost = 10 + (250 if frame % 5 == 0 else 0)
        now += cost
        # First completed 50 ms chunk at phase, then exactly every 50 ms.
        audio = (1+(now-phase)//50)*50
        writer.after_frame(cost/1000, audio/1000)
        if now >= 8000:
            offsets[audio-round(writer.video_s()*1000)] += 1
        now += round(writer.sleep_s()*1000)
    return offsets


class PhaseReplay(unittest.TestCase):
    def test_quantization_without_blocking(self):
        for variant, expected in (("baseline", [200,150,150,150]), ("repeat", [100,150,150,150]),
                                  ("ticks", [100,50,50,50])):
            with tempfile.TemporaryDirectory() as tmp:
                b = build.build_stack(["r1", "r2"], "p1r", Path(tmp))
                pin = json.loads((build.HERE/"EXPECTED.json").read_text())["r1,r2"]["p1r"]
                self.assertEqual((b.commit, b.changed), (pin["commit"], pin["changed"]))
                if variant != "baseline":
                    instrument(b.worktree, variant)
                source = b.worktree/"tools/jetson/box2_stream.py"
                tree = ast.parse(source.read_text())
                tree.body = [n for n in tree.body if isinstance(n, ast.ClassDef)
                             and n.name in ("FrameClock", "AudioMasterClock")]
                env = dict(time=time, MAX_CATCHUP_S=1.0)
                exec(compile(tree, "pinned-clock", "exec"), env)
                hist = [replay(env["AudioMasterClock"], p) for p in (0,10,25,40)]
                print("G2-CLOCK", variant, [dict(h) for h in hist])
                self.assertEqual([max(h)-min(h) for h in hist], expected)
                if variant == "baseline":
                    self.assertEqual(set(hist[2]), {-100,-50,50})
