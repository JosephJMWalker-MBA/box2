"""Panel pictures for every program item: one source for the broadcast panel and the stage display.

``PanelRenderer.render(presentation, box)`` turns what the engine resolved into a BGR picture of the box's
size: a still (letterboxed, labelled), a headline card (headline, source line, label), a topic card in large
type, a numbered card before a reveal, or a video frame chosen by the program clock. The broadcast uses the
Step-1 side-by-side layout (``tools.program_engine.layout``: the camera left, the panel right, between the
ticker's matte and the caption band, so captions and the ticker are drawn over neither); the stage display
uses the same picture full screen. Both come from the same presentation at the same clock time, so they can
differ only by each surface's own delay.

Rendering happens off the frame thread, once per change (cached by the presentation's identity). The frame
thread only copies the prepared panel (``layout.compose``). Offline reference code: not wired into the
renderer (gated on P1 acceptance).
"""
from __future__ import annotations

import textwrap
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Optional, Tuple

import cv2
import numpy as np

from tools.program_engine import layout as Ly

from .engine import Presentation

CARD_BG = (40, 28, 24)
TEXT_FG = (240, 240, 240)
ACCENT = (60, 170, 240)
CACHE = 16


def _text_block(img: np.ndarray, lines, top: int, px: int, color=TEXT_FG, center: bool = True) -> int:
    """Draw lines with Pillow when present (any character), else OpenCV. Returns the y after the block."""
    h, w = img.shape[:2]
    font = Ly._font(px)
    if font is not None:
        from PIL import Image, ImageDraw
        pil = Image.fromarray(np.ascontiguousarray(img[:, :, ::-1]))
        d = ImageDraw.Draw(pil)
        y = top
        for ln in lines:
            bbox = font.getbbox(ln)
            tw = bbox[2] - bbox[0]
            x = (w - tw) // 2 if center else int(w * 0.06)
            d.text((x, y - bbox[1]), ln, font=font, fill=color[::-1])
            y += int(px * 1.25)
        img[:] = np.asarray(pil)[:, :, ::-1]
        return y
    face = cv2.FONT_HERSHEY_DUPLEX
    fs = cv2.getFontScaleFromHeight(face, px, 2)
    y = top + px
    for ln in lines:
        (tw, _), _ = cv2.getTextSize(ln, face, fs, 2)
        x = (w - tw) // 2 if center else int(w * 0.06)
        cv2.putText(img, ln, (x, y), face, fs, color, 2, cv2.LINE_AA)
        y += int(px * 1.25)
    return y - px


def _wrap(text: str, w: int, px: int, max_lines: int) -> list:
    chars = max(8, int(w / (px * 0.55)))
    lines = textwrap.wrap(text, chars) or [""]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][: max(0, chars - 3)].rstrip() + "..."
    return lines


def text_card(size: Tuple[int, int], title: str, text: str = "", subtext: str = "", label: str = "",
              big: bool = False) -> np.ndarray:
    """A readable card: a small title, the main text (large for topics), an optional source/caption line,
    and the label strip (SATIRE, FICTIONAL ...) along the bottom."""
    w, h = size
    img = np.full((h, w, 3), CARD_BG, dtype=np.uint8)
    t_px = max(12, h // 22)
    y = _text_block(img, [title.upper()], int(h * 0.06), t_px, ACCENT) if title else int(h * 0.06)
    main_px = max(14, h // (8 if big else 12))
    lines = _wrap(text, w * 0.88, main_px, 4 if big else 5)
    block_h = len(lines) * int(main_px * 1.25)
    y = max(y + t_px, (h - block_h) // 2 - (h // 20 if subtext else 0))
    y = _text_block(img, lines, y, main_px)
    if subtext:
        sub_px = max(11, h // 24)
        _text_block(img, _wrap(subtext, w * 0.9, sub_px, 2), y + sub_px, sub_px, (200, 200, 200))
    if label:
        Ly._draw_label(img, label)
    return img


def numbered_card(size: Tuple[int, int], title: str, number: Optional[int], count: Optional[int]) -> np.ndarray:
    """Before a reveal: the segment and the number only."""
    w, h = size
    img = np.full((h, w, 3), CARD_BG, dtype=np.uint8)
    _text_block(img, [title.upper()], int(h * 0.12), max(12, h // 18), ACCENT)
    num = f"#{number}" if number is not None else ""
    _text_block(img, [num], int(h * 0.38), max(20, h // 4))
    if number is not None and count:
        _text_block(img, [f"{number} of {count}"], int(h * 0.78), max(11, h // 22), (180, 180, 180))
    return img


class PanelRenderer:
    """Renders presentations for one package. ``load_still(path)`` and ``video_frame(path, t)`` are injected
    so the tests and the bench can count work; the defaults decode with OpenCV."""

    def __init__(self, root: Path, load_still: Optional[Callable[[Path], Optional[np.ndarray]]] = None,
                 video_frame: Optional[Callable[[Path, float], Optional[np.ndarray]]] = None):
        self.root = Path(root)
        self.load_still = load_still or (lambda p: cv2.imread(str(p), cv2.IMREAD_COLOR))
        self.video_frame = video_frame
        self._cache: "OrderedDict[tuple, np.ndarray]" = OrderedDict()
        self.renders = 0

    def key(self, p: Presentation, size: Tuple[int, int], video_t: Optional[float] = None) -> tuple:
        return (size, p.seq, p.segment, p.item, p.phase, p.kind, p.asset_sha256, p.text, p.subtext, p.label,
                p.score, None if video_t is None else round(video_t, 1))

    def render(self, p: Presentation, size: Tuple[int, int], video_t: Optional[float] = None) -> Optional[np.ndarray]:
        """The panel picture, or None when nothing may be shown (the caller then draws no panel at all)."""
        if not p.visible:
            return None
        k = self.key(p, size, video_t if p.kind == "video" else None)
        hit = self._cache.get(k)
        if hit is not None:
            self._cache.move_to_end(k)
            return hit
        img = self._draw(p, size, video_t)
        if img is None:
            return None
        self.renders += 1
        self._cache[k] = img
        while len(self._cache) > CACHE:
            self._cache.popitem(last=False)
        return img

    def _draw(self, p: Presentation, size: Tuple[int, int], video_t: Optional[float]) -> Optional[np.ndarray]:
        w, h = size
        if p.phase == "card" or p.kind == "card" and not p.asset:
            if p.kind == "card" and p.role in ("intro", "closing"):
                return text_card(size, p.title, p.text)
            return numbered_card(size, p.title, p.number, p.count)
        if p.kind == "topic":
            return text_card(size, f"{p.title}  {p.number}/{p.count}" if p.number else p.title, p.text,
                             p.subtext, big=True)
        if p.kind == "text":
            return text_card(size, p.title, p.text, p.subtext, p.label, big=True)
        if p.kind == "video":
            if self.video_frame is None:
                return None                                    # no frame source: no panel (fail safe)
            frame = self.video_frame(self.root / p.asset, max(0.0, video_t or 0.0))
            return None if frame is None else Ly.prepare_panel(frame, Ly.Rect(0, 0, w, h), p.label or None)
        if p.asset:
            still = self.load_still(self.root / p.asset)
            if still is None:
                return None                                    # an unreadable file hides the panel
            if p.kind == "headline":
                return self._headline(still, p, size)
            label = " | ".join(x for x in (p.label, p.subtext) if x) or None
            return Ly.prepare_panel(still, Ly.Rect(0, 0, w, h), label)
        if p.kind == "headline":
            return text_card(size, p.title, p.text, p.subtext, p.label)
        return None

    @staticmethod
    def _headline(still: np.ndarray, p: Presentation, size: Tuple[int, int]) -> np.ndarray:
        """A headline over its illustration: the picture in the upper part, the headline and source below."""
        w, h = size
        img = np.full((h, w, 3), CARD_BG, dtype=np.uint8)
        pic_h = int(h * 0.58)
        img[:pic_h] = Ly.prepare_panel(still, Ly.Rect(0, 0, w, pic_h), p.label or None)
        px = max(13, h // 16)
        y = _text_block(img, _wrap(p.text, w * 0.92, px, 2), pic_h + h // 30, px)
        if p.subtext:
            _text_block(img, [p.subtext], y + h // 60, max(10, h // 26), (200, 200, 200))
        return img


def video_position(p: Presentation, elapsed_s: float, card_s: float = 0.0) -> float:
    """Where a video item is on the program clock (both surfaces use this; neither runs its own clock)."""
    return max(0.0, elapsed_s - card_s)
