"""Panel pictures, video items as stills, and the performer display server (no previews, fail-safe blanking)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from tools.program_engine import layout as Ly
from tools.program_engine.engine import Context
from tools.programming import display_server as D
from tools.programming import engine as E
from tools.programming import media, package, panels, runtime as R, testkit, topics

TZ = ZoneInfo("America/New_York")
PUB = Context("public_stage", "stage")
PRIV = Context("private_rehearsal", "private")


def at(h, m, s=0):
    return datetime(2026, 12, 18, h, m, s, tzinfo=TZ).timestamp()


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.pkg = package.load(testkit.make_package(Path(cls._tmp.name) / "pkg"))
        cls.show = E.Show(cls.pkg, topics.load_library())

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def resolve(self, cmd_arg, t, surface=E.BROADCAST):
        s, _ = E.apply(E.initial_state("x"), self.show, "start", at(21, 0), PUB, arg=cmd_arg)
        return E.resolve(s, self.show, t, surface)

    def test_every_kind_renders_at_the_requested_size(self):
        r = panels.PanelRenderer(self.pkg.root)
        cases = [{"segment": "newsroom"}, {"segment": "newsroom", "number": 1}, {"segment": "newsroom", "number": 2},
                 {"segment": "roasts", "number": 2}, {"segment": "picture-this"},
                 {"segment": "improv", "topics": topics.draw(self.show.library, 3, 1)}]
        for spec in cases:
            p = self.resolve(spec, at(21, 0, 1))
            img = r.render(p, (608, 342))
            self.assertIsNotNone(img, spec)
            self.assertEqual(img.shape, (342, 608, 3))

    def test_same_picture_for_both_surfaces_and_cached(self):
        r = panels.PanelRenderer(self.pkg.root)
        b = self.resolve({"segment": "roasts", "number": 3}, at(21, 0, 1), E.BROADCAST)
        p = self.resolve({"segment": "roasts", "number": 3}, at(21, 0, 1), E.PERFORMER)
        self.assertTrue(np.array_equal(r.render(b, (640, 360)), r.render(p, (640, 360))))
        self.assertEqual(r.renders, 1)

    def test_concealed_card_shows_number_only_and_hidden_draws_nothing(self):
        seen = []
        r = panels.PanelRenderer(self.pkg.root, load_still=lambda p: seen.append(p.name) or np.zeros((9, 16, 3), np.uint8))
        p = self.resolve({"segment": "picture-this"}, at(21, 0, 1))
        self.assertEqual(p.phase, "card")
        self.assertIsNotNone(r.render(p, (640, 360)))
        self.assertEqual(seen, [])                                    # the card never opens the picture
        self.assertIsNone(r.render(E.Presentation(visible=False, seq=1), (640, 360)))

    def test_unreadable_file_or_missing_frames_hide_the_panel(self):
        r = panels.PanelRenderer(self.pkg.root, load_still=lambda p: None)
        self.assertIsNone(r.render(self.resolve({"segment": "roasts"}, at(21, 0, 1)), (640, 360)))

    def test_composition_keeps_ticker_and_caption_areas_clear(self):
        lay = Ly.SideBySide.fit(1280, 720)
        self.assertGreaterEqual(lay.panel.y, lay.top_matte_h)
        self.assertLessEqual(lay.panel.y + lay.panel.h, 720 - lay.caption_h)
        self.assertFalse(lay.camera.overlaps(lay.panel))


class MediaTests(unittest.TestCase):
    def test_video_frames_follow_the_program_clock(self):
        with tempfile.TemporaryDirectory() as d:
            mp4 = Path(d) / "clip.mp4"
            sha = testkit.write_video(mp4, seconds=2.0, real=True)
            with self.assertRaises(media.MediaError):
                media.prepare(mp4, Path(d) / "cache", expected_sha256="0" * 64)
            folder = media.prepare(mp4, Path(d) / "cache", fps=10, height=180, expected_sha256=sha)
            self.assertEqual(media.prepare(mp4, Path(d) / "cache", fps=10, height=180), folder)   # idempotent
            seq = media.FrameSequence(folder)
            self.assertGreaterEqual(seq.count, 19)
            self.assertEqual((seq.index_at(0), seq.index_at(0.55), seq.index_at(99)), (0, 5, seq.count - 1))
            self.assertEqual(seq.frame_at(0.5).shape[0], 180)
            src = media.frame_source(Path(d), Path(d) / "cache", {"clip.mp4": sha})
            self.assertIsNotNone(src(mp4, 1.0))
            self.assertIsNone(src(Path(d) / "other.mp4", 1.0))


class DisplayServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.ctx = PUB
        self.rt = R.ProgramRuntime(base / "prog", lambda now: self.ctx)
        self.rt.load_package(testkit.make_package(base / "pkg"), at(20, 0))
        self.renderer = panels.PanelRenderer(self.rt.show().package.root)
        self.now = at(21, 15)
        self.feed = D.StageFeed(self.rt.state_path, self.rt.show, lambda now: self.ctx, self.renderer,
                                size=(320, 180), clock=lambda: self.now)

    def tearDown(self):
        self.feed.stop()
        self._tmp.cleanup()

    def test_private_card_never_in_shared_view_and_revocation(self):
        self.rt.command("start","roasts",now=self.now)
        self.feed.step()
        self.feed.cue_endpoint = "monitor"
        state = json.loads(self.rt.state_path.read_text())
        p = E.resolve(state,self.rt.show(),self.now,E.PERFORMER)
        path = self.rt.state_path.with_name("performer-cues.json")
        path.write_text(json.dumps(dict(version=1,package=self.rt.show().fingerprint,
                       starts=self.now-1,expires=self.now+60,
                       cards=[dict(segment=p.segment,item=p.item,recall="PRIVATE-MARKER")])))
        path.chmod(0o600)
        get = lambda name,ip="127.0.0.1": self.feed.cue(name,self.feed.current,ip)
        self.assertIn("PRIVATE-MARKER",str(get("monitor")))
        self.assertNotIn("PRIVATE-MARKER",str(self.feed.current))
        self.assertNotIn(b"PRIVATE-MARKER",self.feed.jpeg)
        self.assertIsNone(get("default"))
        self.assertIsNone(get("monitor","192.0.2.5"))
        self.assertIsNone(get("second"))
        self.ctx = PRIV
        self.assertIsNone(get("monitor"))

    def test_cues_require_loopback_named_browser_and_physical_check(self):
        for args in [[],["--screen-out-of-shot","--bind","0.0.0.0","--allow-lan"],
                     ["--screen-out-of-shot","--notes"]]:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(D.main(["--cue-endpoint","monitor"]+args),2)

    def test_feed_publishes_changes_and_blanks_on_revocation(self):
        self.assertTrue(self.feed.step())
        self.assertFalse(self.feed.current["visible"])
        self.rt.command("start", "roasts", now=self.now)
        self.assertTrue(self.feed.step())
        cur = dict(self.feed.current)
        self.assertTrue(cur["visible"])
        self.assertTrue(cur["src"].startswith("/p/"))
        self.assertNotIn("roasts", cur["src"])
        self.assertFalse(self.feed.step())                      # nothing changed: nothing published
        self.ctx = PRIV                                         # authority revoked before any tick
        self.assertTrue(self.feed.step())
        self.assertFalse(self.feed.current["visible"])
        self.assertIsNone(self.feed.jpeg)

    def test_concealed_card_then_reveal_without_a_state_write(self):
        self.rt.command("start", "picture-this", now=self.now)
        self.feed.step()
        card_src = self.feed.current["src"]
        self.now += 3.5                                          # the card ends on the clock alone
        self.assertTrue(self.feed.step())
        self.assertNotEqual(self.feed.current["src"], card_src)

    def test_http_key_no_previews_and_ack(self):
        key = "test-key-123"
        srv = D.serve(self.feed, "127.0.0.1", 0, key)
        port = srv.server_address[1]
        base = f"http://127.0.0.1:{port}"
        try:
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(base + "/")
            self.assertEqual(cm.exception.code, 403)
            page = urllib.request.urlopen(base + f"/?k={key}").read().decode()
            self.assertIn("EventSource", page)
            self.rt.command("start", "roasts", now=self.now)
            deadline = time.time() + 3
            while not self.feed.current.get("visible") and time.time() < deadline:
                time.sleep(0.02)
            src = self.feed.current["src"]
            r = urllib.request.urlopen(base + src + f"?k={key}")
            self.assertEqual(r.headers["Content-Type"], "image/jpeg")
            self.assertEqual(r.headers["Cache-Control"], "no-store")
            self.assertEqual(r.read()[:3], b"\xff\xd8\xff")
            with self.assertRaises(urllib.error.HTTPError) as cm:       # a guessed name is never served
                urllib.request.urlopen(base + f"/p/xxxx.jpg?k={key}")
            self.assertEqual(cm.exception.code, 404)
            self.rt.command("next", now=self.now + 1)
            self.now += 1
            deadline = time.time() + 3
            while self.feed.current["src"] == src and time.time() < deadline:
                time.sleep(0.02)
            with self.assertRaises(urllib.error.HTTPError):                # the old picture is gone
                urllib.request.urlopen(base + src + f"?k={key}")
            req = urllib.request.Request(base + f"/ack?k={key}", data=json.dumps({"v": self.feed.current["v"]}).encode(),
                                         method="POST")
            self.assertEqual(urllib.request.urlopen(req).status, 204)
            self.assertEqual(self.feed.latency()["n"], 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_lan_bind_refused_without_flag(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(D.main(["--bind", "0.0.0.0", "--root", self._tmp.name]), 2)
        self.assertIn("--allow-lan", err.getvalue())


if __name__ == "__main__":
    unittest.main()
