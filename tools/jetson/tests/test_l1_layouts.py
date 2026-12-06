"""L1 (Issue #11): composition profiles. Each composition is distinct, legible, bounded in cost and safe.

* Stage first is the identity: a live set or reading is untouched.
* House compositions are visibly different from one another.
* Legibility: board squares and the smallest text at 1080p and 720p, and what they become on a phone viewing a
  360-line stream.
* Transitions: a crossfade only between frames of the same privacy class; any class change is a cut (no
  room-camera pixel is faded into a private frame).
* A failure returns the base canvas, which is already safe.
* Cost: boards and panels are drawn once per content change; the per-frame work is bounded.
"""
import json
import shutil
import statistics
import time
import unittest
from pathlib import Path

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_chessfeed as cf  # noqa: E402
import box2_layouts as L  # noqa: E402

import numpy as np  # noqa: E402

FX = Path(__file__).parent / "fixtures" / "chessheat"
RES = ((1920, 1080), (1280, 720))
PHONE_LINES = 360


def top_h(h):
    return int(round(110 * h / 720))


def feed_state(home, synthetic=False):
    d = Path(home) / "chessheat"
    (d / "library").mkdir(parents=True, exist_ok=True)
    shutil.copy(FX / ("synthetic_recurrence.json" if synthetic else "real_attribution_startpos.json"),
                d / "current.json")
    shutil.copy(FX / "real_paired_e2e4.json", d / "library" / "e2e4.json")
    shutil.copy(FX / "synthetic_studies.json", d / "studies.json")
    return cf.ChessFeed(home).poll(force=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.home = sup.tmpdir(self)
        self.feed = feed_state(self.home)
        self.s = L.settings({"layouts": {"enabled": True}})
        self.now = 1_800_000_000.0

    def content(self, sid, since=None):
        return L.segment_content(sid, self.s, self.feed, self.now, self.now - 100 if since is None else since)


class GeometryTests(unittest.TestCase):
    def test_boards_and_text_are_legible(self):
        for (w, h), comp in [(r, c) for r in RES for c in (L.CHESS_FIRST, L.SPLIT_SCREEN)]:
            with self.subTest(res=(w, h), comp=comp):
                g = L.geometry(comp, w, h, top_h(h), comp == L.CHESS_FIRST, False, True)
                square = (g.board[2] - 2 * max(10, g.board[2] // 22)) // 8
                self.assertGreaterEqual(square, h / 12, "board squares at least 1/12 of the frame height")
                self.assertGreaterEqual(square * PHONE_LINES / h, 28, "28+ px squares on a 360-line phone stream")
        for (w, h) in RES:
            sizes = L.text_sizes(h)
            self.assertGreaterEqual(min(sizes.values()) * PHONE_LINES / h, 8.9,
                                    "the smallest text is ~9 px tall on a 360-line stream")
            self.assertGreaterEqual(sizes["big"] * PHONE_LINES / h, 17, "side to move reads at a glance")

    def test_everything_inside_the_picture_and_below_the_ticker(self):
        for (w, h) in RES:
            for comp in (L.CHESS_FIRST, L.SPLIT_SCREEN, L.BETWEEN_SETS, L.HOUSE_SIGN):
                for inset, ext in ((True, True), (True, False), (False, True), (False, False)):
                    g = L.geometry(comp, w, h, top_h(h), inset, ext, True)
                    rects = []
                    if g.board:
                        rects.append((g.board[0], g.board[1], g.board[2], g.board[2]))
                    rects += [r for r in (g.panel, g.inset, g.exterior) if r]
                    for x, y, rw, rh in rects:
                        with self.subTest(res=(w, h), comp=comp, inset=inset, ext=ext, rect=(x, y, rw, rh)):
                            self.assertGreaterEqual(x, 0)
                            self.assertGreaterEqual(y, top_h(h), "nothing under the ticker matte")
                            self.assertLessEqual(x + rw, w)
                            self.assertLessEqual(y + rh, h)
                    for i, a in enumerate(rects):
                        for b in rects[i + 1:]:
                            overlap = not (a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or
                                           a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1])
                            self.assertFalse(overlap, f"{comp} {a} overlaps {b}")


class RenderTests(Base):
    def test_stage_first_is_untouched(self):
        comp = L.Composer(1280, 720, top_h(720))
        base = L.synthetic_canvas("stage", 1280, 720, top_h(720))
        c = L.Content("x", L.STAGE_FIRST, True)
        self.assertIs(comp.compose(base, c, 0.0, "room"), base)
        self.assertIs(comp.compose(base, None, 0.0, "room"), base)
        unavailable = self.content("chessheat_live")
        unavailable.available = False
        self.assertIs(comp.compose(base, unavailable, 0.0, "room"), base)

    def test_house_compositions_are_visually_distinct(self):
        w, h = 1280, 720
        base = L.synthetic_canvas("sign", w, h, top_h(h))
        frames = {}
        for comp in (L.HOUSE_SIGN, L.CHESS_FIRST, L.SPLIT_SCREEN):
            c = self.content("chessheat_live")
            c.composition = comp
            c.board_card = comp == L.HOUSE_SIGN
            frames[comp] = L.Composer(w, h, top_h(h)).render(base, c).astype(np.int16)
        names = list(frames)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                diff = float(np.mean(np.abs(frames[a] - frames[b])))
                self.assertGreater(diff, 12.0, f"{a} and {b} look alike (mean difference {diff:.1f})")

    def test_panels_fit_with_required_rows(self):
        for (w, h) in RES:
            for sid in ("chessheat_live", "chess_chill", "position_study"):
                for synthetic in (False, True):
                    with self.subTest(res=(w, h), segment=sid, synthetic=synthetic):
                        feed = feed_state(sup.tmpdir(self), synthetic)
                        c = L.segment_content(sid, self.s, feed, self.now, self.now - 100)
                        comp = L.Composer(w, h, top_h(h))
                        comp.render(L.synthetic_canvas("private", w, h, top_h(h)), c,
                                    [("extra", "NEXT LIVE SHOW: TONIGHT 9:00 PM EST")])
                        self.assertFalse(comp.last_panel.overflow, comp.last_panel.drawn)
                        drawn = json.dumps(comp.last_panel.drawn)
                        if c.board.heat:
                            self.assertIn(cf.CAVEAT, drawn, "the colour always comes with ChessHeat's caveat")
                            self.assertIn("[legend:", drawn)

    def test_synthetic_boards_are_watermarked_and_real_ones_are_not(self):
        real = self.content("chessheat_live")
        img = L.render_board(real.board, 400)
        red = (img[:, :, 2] > 160) & (img[:, :, 1] < 40) & (img[:, :, 0] < 40)
        self.assertLess(red.mean(), 0.001)
        syn_feed = feed_state(sup.tmpdir(self), synthetic=True)
        syn = L.segment_content("chessheat_live", self.s, syn_feed, self.now, self.now)
        img = L.render_board(syn.board, 400)
        red = (img[:, :, 2] > 160) & (img[:, :, 1] < 40) & (img[:, :, 0] < 40)
        self.assertGreater(red.mean(), 0.03, "a red SYNTHETIC band across the board")

    def test_heat_colours_follow_the_chessheat_viewer(self):
        self.assertEqual(L.heat_rgba(0, "regret"), (229, 62, 62, 0.0))
        self.assertAlmostEqual(L.heat_rgba(500, "regret")[3], 0.8)
        self.assertEqual(L.heat_rgba(150, "outcome")[:3], (49, 130, 206))
        self.assertEqual(L.heat_rgba(-150, "outcome")[:3], (229, 62, 62))
        self.assertIsNone(L.heat_rgba(0, "mate"))
        self.assertIsNone(L.heat_rgba(0.5, "unknown"))
        board = self.content("chessheat_live").board
        img = L.render_board(board, 480)
        # g4 has the record's highest mean regret (130 cp); e5 has no evidence and keeps its plain colour
        sq = (480 - 2 * max(10, 480 // 22)) // 8
        off = (480 - sq * 8) // 2

        def centre(name):
            col, row = "abcdefgh".index(name[0]), 8 - int(name[1])
            return img[off + row * sq + sq // 8, off + col * sq + sq // 8].astype(int)

        self.assertEqual(max(self.feed.live.layer("mean_cp_regret").items(), key=lambda kv: kv[1])[0], "g4")
        plain_light = np.array(L.LIGHT_SQ[::-1])
        self.assertTrue(np.allclose(centre("e4"), plain_light, atol=2), "no evidence: no tint")
        self.assertGreater(centre("g4")[2] - centre("g4")[1], 60, "strong red on the highest regret")


class TransitionTests(Base):
    def frames(self):
        w, h = 640, 360
        comp = L.Composer(w, h, top_h(h), "crossfade", 1.0)
        a = self.content("chessheat_live")
        b = self.content("chess_chill")
        return comp, a, b, L.synthetic_canvas("sign", w, h, top_h(h)), L.synthetic_canvas("private", w, h, top_h(h))

    def test_crossfade_within_a_class(self):
        comp, a, b, sign, _ = self.frames()
        fa = comp.compose(sign, a, 0.0, "room")
        target = comp.render(sign, b, ())
        start = comp.compose(sign, b, 0.5, "room")    # the fade starts when the change is first seen
        self.assertTrue(np.array_equal(start, fa))
        mid = comp.compose(sign, b, 1.0, "room")
        self.assertFalse(np.array_equal(mid, target))
        self.assertTrue(np.allclose(mid.astype(int), (fa.astype(int) + target.astype(int)) / 2, atol=2))
        self.assertTrue(np.array_equal(comp.compose(sign, b, 1.51, "room"), target))
        self.assertEqual(comp.stats["transitions"], 1)

    def test_a_privacy_class_change_is_a_cut(self):
        comp, a, b, sign, private = self.frames()
        comp.compose(sign, a, 0.0, "room")            # standby: the wall sign (room pixels)
        out = comp.compose(private, b, 0.2, "none")   # private: the house card
        self.assertTrue(np.array_equal(out, comp.render(private, b, ())), "no room pixel faded into private")
        self.assertEqual(comp.stats["cuts"], 1)
        # mid-fade class change: the fade is dropped at once
        comp2, a, b, sign, private = self.frames()
        comp2.compose(sign, a, 0.0, "room")
        comp2.compose(sign, b, 0.1, "room")           # fading a -> b
        out = comp2.compose(private, b, 0.2, "none")
        self.assertTrue(np.array_equal(out, comp2.render(private, b, ())))

    def test_leaving_house_programming_resets(self):
        comp, a, b, sign, _ = self.frames()
        comp.compose(sign, a, 0.0, "room")
        stage = L.synthetic_canvas("stage", 640, 360, top_h(360))
        self.assertIs(comp.compose(stage, None, 0.1, "room"), stage)
        out = comp.compose(sign, b, 0.2, "room")
        self.assertTrue(np.array_equal(out, comp.render(sign, b, ())), "no fade from before the live segment")

    def test_cut_setting(self):
        comp = L.Composer(640, 360, top_h(360), "cut", 1.0)
        sign = L.synthetic_canvas("sign", 640, 360, top_h(360))
        comp.compose(sign, self.content("chessheat_live"), 0.0, "room")
        b = self.content("chess_chill")
        self.assertTrue(np.array_equal(comp.compose(sign, b, 0.1, "room"), comp.render(sign, b, ())))


class RuntimeTests(unittest.TestCase):
    def test_failure_returns_the_safe_base(self):
        home = sup.tmpdir(self)
        feed_state(home)
        rt = L.LayoutRuntime(home, {"layouts": {"enabled": True}}, 640, 360, top_h(360))
        rt.update(1_800_000_000.0, None, None)
        base = L.synthetic_canvas("private", 640, 360, top_h(360))

        def boom(*a, **k):
            raise RuntimeError("font missing")
        rt.composer.compose = boom
        self.assertIs(rt.compose(base, 0.0, "none"), base)
        self.assertEqual(rt.errors, 1)
        self.assertIn("font missing", rt.last_error)

    def test_disabled_runtime_does_nothing(self):
        rt = L.LayoutRuntime(sup.tmpdir(self), {}, 640, 360, top_h(360))
        self.assertIsNone(rt.update(1_800_000_000.0, None, None))
        base = L.synthetic_canvas("private", 640, 360, top_h(360))
        self.assertIs(rt.compose(base, 0.0, "none"), base)
        self.assertEqual(rt.status(), {"enabled": False})

    def test_settings_validation(self):
        s = L.settings({"layouts": {"enabled": "yes", "transition": "wipe", "transition_s": 99,
                                    "rotation": [["nope", 10]],
                                    "segments": {"chess_chill": {"composition": "stage_first", "exterior": "inset",
                                                                 "badge": "<b>x</b>"}}}})
        self.assertFalse(s["enabled"], "only true enables layouts")
        self.assertEqual(s["transition"], "crossfade")
        self.assertEqual(s["transition_s"], 1.0)
        self.assertEqual([tuple(r) for r in s["rotation"]], list(L.DEFAULT_ROTATION))
        spec = L.segment_spec(s, "chess_chill")
        self.assertEqual(spec["composition"], L.SPLIT_SCREEN, "a house segment cannot take the stage composition")
        self.assertEqual(spec["exterior"], "inset")


class CostTests(Base):
    def test_per_frame_cost_is_bounded(self):
        w, h = 1920, 1080
        comp = L.Composer(w, h, top_h(h))
        base = L.synthetic_canvas("sign", w, h, top_h(h))
        c = self.content("chessheat_live")
        extra = [("extra", "NEXT LIVE SHOW: TONIGHT 9:00 PM EST")]
        comp.compose(base, c, 0.0, "room", extra)       # first frame draws the board and panel
        times = []
        for i in range(40):
            t0 = time.perf_counter()
            comp.compose(base, c, 0.04 * (i + 1), "room", extra)
            times.append(time.perf_counter() - t0)
        self.assertEqual(comp.stats["board_renders"], 1, "the board is drawn once, not per frame")
        self.assertEqual(comp.stats["panel_renders"], 1)
        med = statistics.median(times)
        print(f"\n[L1 cost] chess_first 1920x1080 compose: median {med * 1000:.1f} ms, "
              f"max {max(times) * 1000:.1f} ms over {len(times)} frames (this machine)")
        self.assertLess(med, 0.040, "per-frame compose under 40 ms at 1080p on the CI machine")


if __name__ == "__main__":
    unittest.main()
