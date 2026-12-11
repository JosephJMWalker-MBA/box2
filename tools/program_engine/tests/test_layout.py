"""Side-by-side composition: performer and program picture, ticker and captions kept clear."""
from __future__ import annotations

import sys
import time
import types
import unittest
from pathlib import Path

import cv2
import numpy as np

from tools.program_engine.layout import Rect, SideBySide, compose, prepare_panel, stage_frame

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools" / "jetson"))
import box2_captions  # noqa: E402  (the production caption overlay, unchanged)


def caption_sprite_height(out_w: int, out_h: int, font_px=None) -> int:
    """Render the real overlay's tallest case: two full lines with ascenders and descenders."""
    ov = box2_captions.LiveCaptionOverlay(types.SimpleNamespace(enabled=True), config_path="/nonexistent",
                                          state_path="/nonexistent", base_w=out_w, base_h=out_h)
    if font_px:
        ov.font_size = font_px
    words = "Jumpy quirky gadgets flipping".split()
    sprite = ov._render_sprite_bgra([[(w, i == 0) for i, w in enumerate(words)]] * 2)
    return sprite.shape[0] + ov.bottom_margin


class LayoutTests(unittest.TestCase):
    SIZES = ((1280, 720), (1920, 1080))

    def test_geometry(self):
        for w, h in self.SIZES:
            lay = SideBySide.fit(w, h)
            cam, pan = lay.camera, lay.panel
            self.assertEqual((cam.w, cam.h), (pan.w, pan.h))
            self.assertAlmostEqual(cam.w / cam.h, 16 / 9, delta=0.02)
            self.assertFalse(cam.overlaps(pan))
            self.assertGreaterEqual(min(cam.x, cam.y), 0)
            self.assertLessEqual(pan.x + pan.w, w)
            self.assertGreaterEqual(cam.y, lay.top_matte_h)                  # below the ticker
            self.assertLessEqual(cam.y + cam.h, h - lay.caption_h)           # above the captions
            self.assertGreaterEqual(cam.w, int(0.45 * w))                    # the performer stays large
        self.assertEqual((SideBySide.fit(1280, 720).camera.w, SideBySide.fit(1280, 720).camera.h), (608, 342))

    def test_captions_fit_their_band(self):
        for w, h in self.SIZES:
            self.assertLessEqual(caption_sprite_height(w, h), SideBySide.fit(w, h).caption_h)
        big = SideBySide.fit(1280, 720, caption_font_px=68)                  # the largest ticker.json allows
        self.assertLessEqual(caption_sprite_height(1280, 720, 68), big.caption_h)
        self.assertLessEqual(big.camera.y + big.camera.h, 720 - big.caption_h)
        self.assertAlmostEqual(big.camera.w / big.camera.h, 16 / 9, delta=0.02)

    def test_compose_touches_only_the_two_boxes(self):
        for w, h in self.SIZES:
            lay = SideBySide.fit(w, h)
            bg = lay.background()
            crop = np.random.default_rng(1).integers(0, 255, (h, w, 3), dtype=np.uint8)
            panel = np.full((lay.panel.h, lay.panel.w, 3), 200, dtype=np.uint8)
            out = compose(lay, bg, crop, panel)
            self.assertEqual(out.shape, (h, w, 3))
            self.assertTrue(np.array_equal(out[:lay.top_matte_h], bg[:lay.top_matte_h]))     # ticker area
            self.assertTrue(np.array_equal(out[h - lay.caption_h:], bg[h - lay.caption_h:]))  # caption area
            ys, xs = lay.panel.slices()
            self.assertTrue(np.array_equal(out[ys, xs], panel))
            ys, xs = lay.camera.slices()
            expect = cv2.resize(crop, (lay.camera.w, lay.camera.h), interpolation=cv2.INTER_LINEAR)
            self.assertTrue(np.array_equal(out[ys, xs], expect))
            again = compose(lay, bg, crop, panel, out=np.empty_like(bg))              # reusable buffer
            self.assertTrue(np.array_equal(again, out))

    def test_panel_is_letterboxed_and_labelled_readably(self):
        box = Rect(0, 0, 608, 342)
        tall = np.full((1000, 500, 3), 255, dtype=np.uint8)
        plain = prepare_panel(tall, box)
        self.assertEqual(plain.shape, (342, 608, 3))
        self.assertEqual(int(plain[:, :100].max()), 0)                       # letterbox: nothing cropped
        labelled = prepare_panel(tall, box, "YURRMOM ROASTS · 03 · fictional · AI-generated".replace("·", "-"))
        diff = np.any(labelled != plain, axis=2)
        rows = np.where(diff.any(axis=1))[0]
        self.assertGreaterEqual(rows.min(), 342 - 60)                        # only the bottom strip
        self.assertGreaterEqual(rows.max() - rows.min(), 18)                 # a readable size
        long = prepare_panel(tall, box, "X" * 200)                           # never overflows
        self.assertEqual(long.shape, (342, 608, 3))

    def test_label_characters_and_fallback(self):
        from unittest import mock
        from tools.program_engine import layout
        box = Rect(0, 0, 608, 342)
        img = np.full((342, 608, 3), 120, dtype=np.uint8)
        dot = prepare_panel(img, box, "PICTURE THIS \u00b7 07")
        qmark = prepare_panel(img, box, "PICTURE THIS ? 07")
        self.assertFalse(np.array_equal(dot, qmark))                       # the separator is really drawn
        with mock.patch.object(layout, "_font", return_value=None):         # no Pillow or no font
            ascii_ = prepare_panel(img, box, "PICTURE THIS \u00b7 07")
        self.assertEqual(ascii_.shape, (342, 608, 3))
        self.assertTrue(np.any(ascii_ != prepare_panel(img, box)))

    def test_stage_display_frame(self):
        self.assertEqual(int(stage_frame((1920, 1080), None).max()), 0)
        img = np.full((720, 1280, 3), 90, dtype=np.uint8)
        self.assertEqual(stage_frame((1920, 1080), img).shape, (1080, 1920, 3))

    def test_per_frame_cost_compared_with_todays_resize(self):
        """Informational here (CI is not the Jetson); the Jetson figure comes from the P1 frame clock."""
        w, h = 1280, 720
        lay = SideBySide.fit(w, h)
        bg, out = lay.background(), np.empty((h, w, 3), dtype=np.uint8)
        crop = np.random.default_rng(2).integers(0, 255, (900, 1600, 3), dtype=np.uint8)
        panel = np.zeros((lay.panel.h, lay.panel.w, 3), dtype=np.uint8)

        def bench(fn, n=60):
            fn()
            t = time.perf_counter()
            for _ in range(n):
                fn()
            return (time.perf_counter() - t) / n * 1000

        today = bench(lambda: cv2.resize(crop, (w, h), interpolation=cv2.INTER_LINEAR))
        side = bench(lambda: compose(lay, bg, crop, panel, out=out))
        print(f"\n  today's full-frame resize {today:.2f} ms; side-by-side compose {side:.2f} ms (this machine)")
        self.assertLess(side, 50.0)


if __name__ == "__main__":
    unittest.main()
