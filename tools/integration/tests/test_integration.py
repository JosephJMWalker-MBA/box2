"""Integration candidates: the broadcast panel publisher, its bridge in the renderer (in process), the layout
both sides share, and the reproducible build on the pinned bases."""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from tools.integration import build as BD
from tools.program_engine import layout as Ly
from tools.program_engine.engine import Context
from tools.programming import engine as E
from tools.programming import package, panels, publish as PB, runtime as R, testkit, topics

TZ = ZoneInfo("America/New_York")
HERE = Path(__file__).resolve().parents[1]


def at(h, m, s=0):
    return datetime(2026, 12, 18, h, m, s, tzinfo=TZ).timestamp()


def load_gate():
    spec = importlib.util.spec_from_file_location("box2_stage_gate_r2", HERE / "r2_stage_gate" / "box2_stage_gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_bridge():
    spec = importlib.util.spec_from_file_location("box2_program_bridge",
                                                  HERE / "r1_program_panel" / "box2_program_bridge.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Rig:
    def __init__(self, tmp: Path):
        self.pkg_root = testkit.make_package(tmp / "pkg")
        self.root = tmp / "prog"
        self.root.mkdir()
        self.now = at(21, 0, 1)
        self.ctx_path = self.root / "context.json"
        self.rt = R.ProgramRuntime(self.root, R.FileContext(self.ctx_path))
        self.rt.load_package(self.pkg_root, at(20, 0))
        self.context("public_stage", "stage")
        show = self.rt.show()
        self.renderer = panels.PanelRenderer(show.package.root)
        self.pub = PB.Publisher(self.rt.state_path, self.rt.show, self.rt.context, self.renderer,
                                self.root / "broadcast", self.ctx_path, clock=lambda: self.now)

    def context(self, mode, view, w=608, h=342, t=None):
        self.ctx_path.write_text(json.dumps({"mode": mode, "view": view, "t": self.now if t is None else t,
                                             "panel": {"w": w, "h": h}}))

    def start(self, spec):
        self.rt.command("start", spec, now=self.now)

    def meta(self):
        return json.loads((self.root / "broadcast" / "panel.json").read_text())


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.r = Rig(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def test_nothing_before_a_segment(self):
        m = self.r.pub.step()
        self.assertFalse(m["visible"])
        self.assertFalse((self.r.root / "broadcast" / "panel.bgr").exists())

    def test_publishes_the_same_picture_at_the_requested_size(self):
        self.r.start({"segment": "roasts", "number": 2})
        m = self.r.pub.step()
        self.assertTrue(m["visible"])
        self.assertEqual((m["w"], m["h"]), (608, 342))
        raw = (self.r.root / "broadcast" / "panel.bgr").read_bytes()
        self.assertEqual(len(raw), 608 * 342 * 3)
        s = self.r.rt.read_state()
        p = E.resolve(s, self.r.rt.show(), self.r.now, E.PERFORMER)
        same = self.r.renderer.render(p, (608, 342))
        self.assertTrue(np.array_equal(np.frombuffer(raw, np.uint8).reshape(342, 608, 3), same))
        self.assertEqual(m["number"], 2)
        for path in ("panel.bgr", "panel.json"):
            self.assertEqual((self.r.root / "broadcast" / path).stat().st_mode & 0o777, 0o600)

    def test_meta_carries_numbers_and_hashes_only(self):
        self.r.start({"segment": "picture-this"})
        m = self.r.pub.step()
        self.assertTrue(m["visible"])
        self.assertEqual(set(m), {"v", "visible", "key", "w", "h", "seq", "segment", "number", "state_updated",
                                  "changed_at", "t"})
        blob = json.dumps(m)
        for item in self.r.rt.show().package.segments["picture-this"].items:
            values = [item.text, item.subtext] + ([item.asset.file, item.asset.sha256] if item.asset else [])
            for value in values:
                if value and len(str(value)) > 3:
                    self.assertNotIn(str(value), blob)

    def test_heartbeat_and_change(self):
        self.r.start({"segment": "roasts", "number": 1})
        k1 = self.r.pub.step()["key"]
        t1 = self.r.meta()["t"]
        self.r.now += 0.3
        self.r.context("public_stage", "stage")
        self.r.pub.step()
        self.assertEqual(self.r.meta()["t"], t1)            # no rewrite inside 0.5 s
        self.r.now += 0.3
        self.r.context("public_stage", "stage")
        self.r.pub.step()
        self.assertGreater(self.r.meta()["t"], t1)          # heartbeat
        self.r.rt.command("next", now=self.r.now)
        self.assertNotEqual(self.r.pub.step()["key"], k1)

    def test_not_presentable_or_stale_context_withdraws(self):
        self.r.start({"segment": "roasts", "number": 1})
        self.assertTrue(self.r.pub.step()["visible"])
        for mode, view, t in (("standby", "privacy", None), ("private", "private", None),
                              ("public_stage", "stage", self.r.now - 30)):
            self.r.now += 1
            self.r.context(mode, view, t=t)
            self.assertFalse(self.r.pub.step()["visible"], (mode, view, t))
            self.r.now += 1
            self.r.context("public_stage", "stage")
            self.assertTrue(self.r.pub.step()["visible"])

    def test_bad_size_request_falls_back(self):
        self.r.context("public_stage", "stage", w=99999, h=3)
        self.assertEqual(PB.requested_size(self.r.ctx_path), PB.DEFAULT_SIZE)

    def test_withdraw(self):
        self.r.start({"segment": "roasts", "number": 1})
        self.r.pub.step()
        self.r.pub.withdraw()
        self.assertFalse(self.r.meta()["visible"])

    def test_every_format_publishes(self):
        lib = topics.load_library()
        for spec in ({"segment": "newsroom", "number": 1}, {"segment": "roasts", "number": 3},
                     {"segment": "picture-this"}, {"segment": "improv", "topics": topics.draw(lib, 3, 1)}):
            self.r.rt.command("end", now=self.r.now) if self.r.rt.read_state().get("segment") else None
            self.r.now += 1
            self.r.context("public_stage", "stage")
            self.r.start(spec)
            self.assertTrue(self.r.pub.step()["visible"], spec)


class BridgeWithPublisherTests(unittest.TestCase):
    def test_the_renderer_composes_exactly_what_was_published(self):
        B = load_bridge()
        with tempfile.TemporaryDirectory() as tmp:
            r = Rig(Path(tmp))
            r.now = time.time()
            bridge = B.ProgramBridge(r.root, 1280, 720, 110, enabled=True)
            bridge.write_context("public_stage", "stage")
            r.ctx_path.write_text(json.dumps(dict(json.loads(r.ctx_path.read_text()), t=r.now)))
            r.start({"segment": "roasts", "number": 4})
            m = r.pub.step()
            self.assertEqual((m["w"], m["h"]), bridge.panel_box[2:])
            frame = np.full((720, 1280, 3), 77, np.uint8)
            out = bridge.compose(frame, public=True, stage_view=True)
            x, y, w, h = bridge.panel_box
            raw = np.frombuffer((r.root / "broadcast" / "panel.bgr").read_bytes(), np.uint8).reshape(h, w, 3)
            self.assertTrue(np.array_equal(out[y:y + h, x:x + w], raw))


class LayoutTests(unittest.TestCase):
    def test_bridge_layout_is_the_engine_layout(self):
        B = load_bridge()
        for w, h, top in ((1280, 720, 110), (1920, 1080, 165), (1280, 720, 0), (854, 480, 73)):
            lay = Ly.SideBySide.fit(w, h, top)
            cam, pan = B.side_by_side(w, h, top)
            self.assertEqual(cam, (lay.camera.x, lay.camera.y, lay.camera.w, lay.camera.h))
            self.assertEqual(pan, (lay.panel.x, lay.panel.y, lay.panel.w, lay.panel.h))
            self.assertEqual(B.caption_band_height(h), Ly.caption_band_height(h))
        self.assertEqual(PB.DEFAULT_SIZE, B.side_by_side(1280, 720, 110)[1][2:])


class HoldRoundTripTests(unittest.TestCase):
    """The real stage director with the file router; R2's gate stands in for the renderer (no renderer here)."""

    def setUp(self):
        from tools.stage_events.router import FileRouter
        from tools.stage_events.tests.test_director import Rig
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        folder = Path(self._tmp.name) / "stage"
        self.rig = Rig()
        c = self.rig.clock
        self.router = FileRouter(folder, set_id=lambda: self.rig.d.cur.set_id if self.rig.d.cur else None,
                                 wall=c.wall)
        self.rig = Rig(router=self.router, clock=c)
        G = load_gate()
        self.gate = G.StageGate(hold=True, folder=folder, mono=c.mono, wall=c.wall, start_thread=False)

    def render(self, room_frame=False, mic_gate=0.0):
        """One renderer pass as R2's hooks make it: hold -> house canvas, then the authority poll's ack."""
        self.rig.clock.t += 0.1                    # the next frame, after the pass that first saw the hold
        t = self.rig.clock.mono()
        if self.gate.hold_active() and not room_frame:
            self.gate.note_private_frame(t)
        else:
            self.gate.offer(None, t, "stage", 5, False)
        self.gate.write_ack(mic_gate)

    def overtime(self):
        exp = self.rig.set_running(1)
        self.rig.at(exp + 61)                     # past the grace minute: the cut
        self.assertEqual(self.rig.d.phase, "cut")

    def test_the_alarm_waits_for_the_renderers_verified_acknowledgement(self):
        self.overtime()
        self.gate.hold_active()                   # the renderer's pass that first sees the hold
        self.assertNotIn("room_alarm", self.rig.kinds())          # no answer yet: unconfirmed, nothing in the room
        self.assertIn("isolation_unconfirmed", self.rig.kinds())
        self.render()
        self.rig.at(self.rig.clock.t + 1.1)
        self.assertIn("isolation_verified", self.rig.kinds())
        self.assertIn("room_alarm", self.rig.kinds())

    def test_a_room_frame_or_an_open_microphone_is_never_verification(self):
        self.overtime()
        for kw in ({"room_frame": True}, {"mic_gate": 0.3}):
            self.render(**kw)
            self.rig.at(self.rig.clock.t + 1.1)
            self.assertNotIn("room_alarm", self.rig.kinds(), kw)
        self.assertNotIn("isolation_verified", self.rig.kinds())

    def test_a_silent_renderer_is_never_verification_and_the_hold_stays_fresh(self):
        self.overtime()
        for _ in range(10):
            self.rig.at(self.rig.clock.t + 1.1)
            self.router.heartbeat()
        self.assertNotIn("room_alarm", self.rig.kinds())
        self.assertTrue(self.gate.hold_active())

    def test_stage_clear_releases_the_hold(self):
        self.overtime()
        self.render()
        self.rig.at(self.rig.clock.t + 1.1)
        self.rig.leave()
        self.rig.at(self.rig.clock.t + 0.5)
        self.assertIn("enforcement_cleared", self.rig.kinds())
        self.assertFalse(self.gate.hold_active())


class BuildTests(unittest.TestCase):
    """The candidates build reproducibly on the pinned bases (no tests here; CI runs the full suites)."""

    def test_reproducible_commits_on_both_bases(self):
        expected = json.loads((HERE / "EXPECTED.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            for name, per_base in expected.items():
                for base, want in per_base.items():
                    b = BD.build_stack(name.split(","), base, Path(tmp))
                    self.assertEqual(b.base_commit, BD.BASES[base]["commit"])
                    if b.commit != want["commit"]:
                        # Say what differs, so a mismatch on another machine can be diagnosed from its log alone.
                        obj = BD._git(b.worktree, "cat-file", "-p", "HEAD")
                        modes = BD._git(b.worktree, "ls-tree", "HEAD", "--", *sorted(b.changed))
                        env = {k: BD._git(b.worktree, "config", "--get", k, check=False)
                               for k in ("core.fileMode", "core.autocrlf", "core.eol", "commit.gpgSign")}
                        self.fail(f"{name} on {base}: {b.commit} != {want['commit']}\n--- commit object\n{obj}\n"
                                  f"--- changed files\n{modes}\n--- config {env}\n--- git {BD._git(b.worktree, 'version')}")
                    self.assertEqual(b.changed, want["changed"])

    def test_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(BD.BuildError):
                BD.build("nope", "prod", Path(tmp))
            with self.assertRaises(BD.BuildError):
                BD.build("r1", "ab97b31", Path(tmp))


if __name__ == "__main__":
    unittest.main()
