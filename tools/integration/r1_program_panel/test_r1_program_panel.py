"""R1 integration candidate (program panel): the bridge's rules, the hooks' place in the render loop, and the
real renderer's dry run with and without a published panel (local files only, synthetic source)."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np

from tools.jetson import box2_program_bridge as B

REPO = Path(__file__).resolve().parents[3]
STREAM = REPO / "tools" / "jetson" / "box2_stream.py"
MAGENTA = (255, 0, 255)


def publish(folder: Path, w: int, h: int, key: str = "k1", visible: bool = True, t: float = None,
            color=MAGENTA, seq: int = 1, segment: str = "roasts", number: int = 3) -> None:
    d = folder / "broadcast"
    d.mkdir(parents=True, exist_ok=True)
    if visible:
        img = np.zeros((h, w, 3), dtype=np.uint8)
        img[:] = color
        (d / "panel.bgr").write_bytes(img.tobytes())
    meta = {"v": 1, "visible": visible, "key": key, "w": w, "h": h, "seq": seq, "segment": segment,
            "number": number, "state_updated": 1.0, "changed_at": time.time(), "t": time.time() if t is None else t}
    (d / "panel.json").write_text(json.dumps(meta))


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "prog"
        self.mono = [100.0]
        self.b = B.ProgramBridge(self.root, 1280, 720, 110, enabled=True, mono=lambda: self.mono[0])
        self.frame = np.full((720, 1280, 3), 90, dtype=np.uint8)

    def tearDown(self):
        self._tmp.cleanup()

    def tick(self):
        self.mono[0] += 1.0

    def test_off_changes_nothing_and_writes_nothing(self):
        b = B.ProgramBridge.from_config({}, 1280, 720, 110)
        self.assertFalse(b.enabled)
        out = b.compose(self.frame, public=True, stage_view=True)
        self.assertIs(out, self.frame)
        b.write_context("public_stage", "stage")
        b2 = B.ProgramBridge.from_config({"program_panel": {"enabled": False, "folder": str(self.root)}}, 1280, 720, 110)
        b2.write_context("public_stage", "stage")
        self.assertFalse(self.root.exists())

    def test_composes_only_on_public_stage(self):
        _, _, pw, ph = self.b.panel_box
        publish(self.root, pw, ph)
        for public, stage in ((False, True), (True, False), (False, False)):
            self.tick()
            self.assertIs(self.b.compose(self.frame, public=public, stage_view=stage), self.frame)
        self.tick()
        out = self.b.compose(self.frame, public=True, stage_view=True)
        self.assertIsNot(out, self.frame)
        x, y, w, h = self.b.panel_box
        self.assertTrue((out[y:y + h, x:x + w] == np.array(MAGENTA, dtype=np.uint8)).all())
        cx, cy, cw, ch = self.b.camera
        self.assertTrue((out[cy:cy + ch, cx:cx + cw] == 90).all())
        self.assertEqual(out.shape, self.frame.shape)
        # revocation: the very next frame is the plain stage picture
        self.assertIs(self.b.compose(self.frame, public=False, stage_view=True), self.frame)
        rows = [json.loads(x) for x in (self.root / "program_panel.jsonl").read_text().splitlines()]
        self.assertEqual([r["event"] for r in rows], ["panel_shown", "panel_hidden"])
        self.assertEqual(rows[0]["number"], 3)
        self.assertEqual((self.root / "program_panel.jsonl").stat().st_mode & 0o777, 0o600)

    def test_stale_heartbeat_hides(self):
        _, _, pw, ph = self.b.panel_box
        publish(self.root, pw, ph, t=time.time() - 3)
        self.tick()
        self.assertIs(self.b.compose(self.frame, public=True, stage_view=True), self.frame)
        self.assertEqual(self.b.last_reason, "publisher heartbeat stale")

    def test_wrong_size_or_garbage_hides_and_never_raises(self):
        _, _, pw, ph = self.b.panel_box
        publish(self.root, pw, ph)
        (self.root / "broadcast" / "panel.bgr").write_bytes(b"short")
        self.tick()
        self.assertIs(self.b.compose(self.frame, public=True, stage_view=True), self.frame)
        self.assertEqual(self.b.counters["errors"], 1)
        (self.root / "broadcast" / "panel.json").write_text("{not json")
        self.tick()
        self.assertIs(self.b.compose(self.frame, public=True, stage_view=True), self.frame)
        publish(self.root, pw, ph, key="k2")
        self.tick()
        small = np.zeros((10, 10, 3), np.uint8)
        self.assertIs(self.b.compose(small, public=True, stage_view=True), small)
        self.assertEqual(self.b.last_reason, "unexpected frame size")

    def test_other_size_is_resized_and_blank_hides(self):
        publish(self.root, 320, 180)
        self.tick()
        out = self.b.compose(self.frame, public=True, stage_view=True)
        x, y, w, h = self.b.panel_box
        self.assertTrue((out[y + 5:y + h - 5, x + 5:x + w - 5] == np.array(MAGENTA, dtype=np.uint8)).all())
        publish(self.root, 0, 0, key="blank", visible=False)
        self.tick()
        self.assertIs(self.b.compose(self.frame, public=True, stage_view=True), self.frame)

    def test_files_are_polled_at_most_four_times_a_second(self):
        _, _, pw, ph = self.b.panel_box
        publish(self.root, pw, ph)
        calls = []
        orig = B.ProgramBridge._poll

        def counted(self_, now):
            calls.append(now)
            return orig(self_, now)
        B.ProgramBridge._poll = counted
        try:
            for k in range(40):                      # 40 frames in one second
                self.b.compose(self.frame, public=True, stage_view=True, now_mono=200.0 + k * 0.025)
        finally:
            B.ProgramBridge._poll = orig
        self.assertEqual(self.b.counters["pictures_loaded"], 1)
        self.assertEqual(self.b.counters["frames_composed"], 40)

    def test_context_file(self):
        self.b.write_context("public_stage", "stage")
        p = self.root / "context.json"
        d = json.loads(p.read_text())
        self.assertEqual((d["mode"], d["view"]), ("public_stage", "stage"))
        self.assertEqual((d["panel"]["w"], d["panel"]["h"]), self.b.panel_box[2:])
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_layout_leaves_the_ticker_and_caption_bands_clear(self):
        for (w, h, top) in ((1280, 720, 110), (1920, 1080, 165)):
            cam, pan = B.side_by_side(w, h, top)
            for (x, y, bw, bh) in (cam, pan):
                self.assertGreaterEqual(y, top)
                self.assertLessEqual(y + bh, h - B.caption_band_height(h))
                self.assertLessEqual(x + bw, w)
            self.assertLess(cam[0] + cam[2], pan[0])


class HookPlacementTests(unittest.TestCase):
    """The compose call sits in the stage branch after the wall overlay and before the captions."""

    def test_order_in_the_render_loop(self):
        src = STREAM.read_text()
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "run_worker")
        body = ast.get_source_segment(src, fn)
        i_wall = body.index("self.wall_overlay.draw(")
        i_panel = body.index("self.program_bridge.compose(")
        i_caps = body.index("self.caption_overlay.draw(")
        i_ticker = body.index("self.ticker.draw(")
        self.assertLess(i_wall, i_panel)
        self.assertLess(i_panel, i_caps)
        self.assertLess(i_panel, i_ticker)
        self.assertIn("box2_authority.PUBLIC_MODES", body[i_panel:i_caps])
        self.assertEqual(src.count("self.program_bridge.compose("), 1)


class DryRunTests(unittest.TestCase):
    """The real renderer on a synthetic source into a local file: never the network, never a device."""

    def run_dry(self, home: Path, view: str, publisher: bool, seconds: int = 10):
        prog = home / "prog"
        cfg = json.loads((REPO / "tools" / "jetson" / "config.json.example").read_text())
        cfg["program_panel"] = {"enabled": True, "folder": str(prog)}
        (home / "config.json").write_text(json.dumps(cfg))
        stop = threading.Event()

        def publisher_loop():
            while not stop.is_set():
                try:
                    ctx = json.loads((prog / "context.json").read_text())
                    publish(prog, ctx["panel"]["w"], ctx["panel"]["h"], key="card-7", number=7)
                except (OSError, ValueError, KeyError):
                    pass
                stop.wait(0.25)
        th = threading.Thread(target=publisher_loop, daemon=True)
        if publisher:
            th.start()
        env = dict(os.environ, BOX2_HOME=str(home))
        try:
            res = subprocess.run([sys.executable, str(STREAM), "dry-run", "--seconds", str(seconds), "--view", view,
                                  "--keep"], env=env, capture_output=True, text=True, timeout=300)
        finally:
            stop.set()
        report = json.loads(res.stdout[res.stdout.index("{"):])
        self.assertEqual(report.get("result"), "PASS", report)
        work = Path(os.path.expanduser(report["work_dir"]))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(work)]))
        return report, work, prog

    def frame_at(self, flv: Path, t: float) -> np.ndarray:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(flv), "-frames:v", "1",
                              "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True, timeout=60).stdout
        return np.frombuffer(raw, dtype=np.uint8).reshape(720, 1280, 3)

    def test_panel_on_the_stage_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, work, prog = self.run_dry(Path(tmp), "stage", publisher=True)
            self.assertEqual(report["operating_mode"], "public_stage")
            img = self.frame_at(work / "dry_run_output.flv", 7.0)
            x, y, w, h = B.side_by_side(1280, 720, 110)[1]
            panel = img[y + 10:y + h - 10, x + 10:x + w - 10].reshape(-1, 3).mean(axis=0)
            self.assertTrue(np.allclose(panel, MAGENTA, atol=40), panel)
            cx, cy, cw, ch = B.side_by_side(1280, 720, 110)[0]
            cam = img[cy + 10:cy + ch - 10, cx + 10:cx + cw - 10].reshape(-1, 3).mean(axis=0)
            self.assertFalse(np.allclose(cam, MAGENTA, atol=60), cam)
            rows = [json.loads(x) for x in (prog / "program_panel.jsonl").read_text().splitlines()]
            shown = [r for r in rows if r["event"] == "panel_shown"]
            self.assertTrue(shown and shown[0]["number"] == 7)
            self.assertGreaterEqual(shown[0]["first_frame"], shown[0]["changed_at"])
            ctx = json.loads((prog / "context.json").read_text())
            self.assertEqual((ctx["mode"], ctx["view"]), ("public_stage", "stage"))

    def test_no_panel_without_a_publisher(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, work, prog = self.run_dry(Path(tmp), "stage", publisher=False, seconds=8)
            img = self.frame_at(work / "dry_run_output.flv", 5.0)
            x, y, w, h = B.side_by_side(1280, 720, 110)[1]
            panel = img[y + 10:y + h - 10, x + 10:x + w - 10].reshape(-1, 3).mean(axis=0)
            self.assertFalse(np.allclose(panel, MAGENTA, atol=60), panel)
            self.assertFalse((prog / "program_panel.jsonl").exists())

    def test_no_panel_on_the_standby_view_even_with_a_publisher(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, work, prog = self.run_dry(Path(tmp), "privacy", publisher=True, seconds=8)
            self.assertNotEqual(report["operating_mode"], "public_stage")
            img = self.frame_at(work / "dry_run_output.flv", 5.0)
            magenta = np.all(np.abs(img.astype(int) - np.array(MAGENTA)) < 40, axis=2).mean()
            self.assertLess(magenta, 0.01)
            self.assertFalse((prog / "program_panel.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
