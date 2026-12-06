#!/usr/bin/env python3
"""BOX 2 adaptive broadcast layouts (Issue #11): compositions, house-programming rotation and the program guide.

What this module may change is only *how* the house broadcast is arranged. It never decides what the room
shows. Every composition is built from:

* ``base``: the canvas the stream has already produced under the authority kernel. In standby that is the
  wall sign. In private and private rehearsal it is the synthetic house card, the same for both. In a public
  mode it is the stage picture;
* ChessHeat content from ``box2_chessfeed``: only the records' own values, no analysis of its own;
* the exterior frame, only when the stream passes one. It does that only while the authority allows the
  exterior camera;
* owner-written guide lines, the schedule's own next show, and approved promotions.

Rules (tests in tests/test_l*_*.py):

* Rotation runs only in house programming. A live set or reading keeps the stage-first stream untouched, and
  nothing here can start, stop or interrupt one.
* The rotation and its timing never depend on the operating mode. Private and private rehearsal render
  identically, so a viewer cannot tell that a rehearsal started.
* A transition blends only frames of the same privacy class (room pixels or none). Leaving a mode with room
  pixels is always a cut, never a fade that carries them on.
* Any failure returns ``base``, which is already safe.
* Costs are bounded. Boards and panels are drawn when their content changes, not per frame. Each frame adds
  at most a few resizes, copies and, during a transition, one blend.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - the stream and CI both have OpenCV
    cv2 = None

from PIL import Image, ImageDraw, ImageFont

try:
    import box2_chessfeed as cf
    import box2_presentation
    import box2_layout_model as _model
    from box2_layout_model import *  # noqa: F401,F403 - the model, re-exported
except ImportError:  # pragma: no cover
    from tools.jetson import box2_chessfeed as cf, box2_presentation  # type: ignore
    from tools.jetson import box2_layout_model as _model  # type: ignore
    from tools.jetson.box2_layout_model import *  # type: ignore # noqa: F401,F403

# the model's module-level names (constants included), so ``box2_layouts.X`` keeps working for every X
globals().update({k: v for k, v in vars(_model).items() if not k.startswith("__") and k not in globals()})


# --------------------------------------------------------------------------- drawing
RGB = Tuple[int, int, int]
BG_TOP, BG_BOTTOM = (14, 16, 32), (30, 18, 44)
PANEL_BG = (22, 24, 44)
ACCENT: RGB = (240, 150, 64)
GOLD: RGB = (224, 165, 38)
TEXT: RGB = (246, 244, 236)
MUTED: RGB = (178, 182, 204)
WARN: RGB = (255, 128, 96)
LIGHT_SQ: RGB = (234, 214, 178)
DARK_SQ: RGB = (168, 122, 86)
FONT_FILES = {
    "bold": ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    "regular": ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
}
GLYPHS = {"k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟"}


@lru_cache(maxsize=64)
def font(kind: str, size: int) -> Tuple[Any, bool]:
    """(font, is_truetype). DejaVu has the chess glyphs; without it pieces are drawn as letters."""
    for path in FONT_FILES.get(kind, FONT_FILES["regular"]):
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size), "dejavu" in path.lower()
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size), False
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default(), False


def text_sizes(out_h: int) -> Dict[str, int]:
    """Text heights per style, scaled to the output: legible on a phone at a 360-line stream (secondary text
    stays at least ~9 pixels tall there)."""
    return {"badge": max(14, out_h // 26), "title": max(14, out_h // 28), "big": max(16, out_h // 20),
            "body": max(12, out_h // 34), "small": max(11, out_h // 40), "caveat": max(11, out_h // 40),
            "warn": max(12, out_h // 34), "legend": max(11, out_h // 40), "extra": max(11, out_h // 40)}


def heat_rgba(value: float, scale: str) -> Optional[Tuple[int, int, int, float]]:
    """The ChessHeat viewer's colours (viewer/app.js getColor / getRecurrenceColor)."""
    if scale == "regret":
        return (229, 62, 62, max(0.0, min(200.0, value)) / 200.0 * 0.8)
    if scale == "outcome":
        if value > 0:
            return (49, 130, 206, min(300.0, value) / 300.0 * 0.7)
        return (229, 62, 62, min(300.0, abs(value)) / 300.0 * 0.7)
    if scale == "count":
        return (128, 90, 213, 0.2 + min(15.0, value) / 15.0 * 0.6)
    if scale == "mate":
        return (221, 107, 32, 0.7) if value > 0 else None
    if scale == "recurrence":
        if value <= 0:
            return None
        frac = value if value <= 1 else min(10.0, value) / 10.0
        return (56, 161, 105, 0.2 + frac * 0.7)
    return None


LEGENDS = {"regret": "no tint 0 cp  ->  strong red 200+ cp regret", "outcome": "red: below 0 cp  |  blue: above",
           "count": "pale: few moves  ->  deep purple: 15+", "mate": "orange: a mate outcome",
           "recurrence": "pale: rare  ->  deep green: frequent"}


def _blend(base: RGB, rgba: Optional[Tuple[int, int, int, float]]) -> RGB:
    if not rgba:
        return base
    r, g, b, a = rgba
    return (int(base[0] * (1 - a) + r * a), int(base[1] * (1 - a) + g * a), int(base[2] * (1 - a) + b * a))


def render_board(spec: BoardSpec, size: int) -> np.ndarray:
    """A board image (BGR, ``size`` square) with coordinates; white at the bottom."""
    size = int(size)
    margin = max(10, size // 22)
    sq = (size - 2 * margin) // 8
    inner = sq * 8
    off = (size - inner) // 2
    img = Image.new("RGB", (size, size), (34, 30, 40))
    draw = ImageDraw.Draw(img)
    glyph_font, has_glyphs = font("regular", int(sq * 0.84))
    letter_font, _ = font("bold", int(sq * 0.5))
    coord_font, _ = font("bold", max(9, int(margin * 0.72)))
    hl = set(spec.highlight)
    for row in range(8):
        for col in range(8):
            name = f"{cf.FILES[col]}{8 - row}"
            base = LIGHT_SQ if (row + col) % 2 == 0 else DARK_SQ
            colour = base
            if name in spec.heat:
                colour = _blend(colour, heat_rgba(spec.heat[name], spec.scale))
            if name in hl:
                colour = _blend(colour, (247, 236, 90, 0.45))
            x0, y0 = off + col * sq, off + row * sq
            draw.rectangle([x0, y0, x0 + sq - 1, y0 + sq - 1], fill=colour)
            piece = spec.fen.board.get(name)
            if piece:
                white = piece.isupper()
                fill, stroke = ((250, 248, 240), (24, 20, 20)) if white else ((26, 22, 24), (236, 232, 222))
                cx, cy = x0 + sq / 2, y0 + sq / 2
                if has_glyphs:
                    draw.text((cx, cy + sq * 0.02), GLYPHS[piece.lower()], font=glyph_font, fill=fill, anchor="mm",
                              stroke_width=max(1, sq // 26), stroke_fill=stroke)
                else:
                    draw.ellipse([x0 + sq * 0.16, y0 + sq * 0.16, x0 + sq * 0.84, y0 + sq * 0.84], fill=fill,
                                 outline=stroke, width=max(1, sq // 20))
                    draw.text((cx, cy), piece.upper(), font=letter_font, fill=stroke, anchor="mm")
    for i in range(8):
        draw.text((off + i * sq + sq / 2, off + inner + margin / 2), cf.FILES[i], font=coord_font,
                  fill=(214, 208, 196), anchor="mm")
        draw.text((off - margin / 2, off + i * sq + sq / 2), str(8 - i), font=coord_font, fill=(214, 208, 196),
                  anchor="mm")
    if spec.synthetic:
        _synthetic_band(draw, size, size, cf.SYNTHETIC_WATERMARK)
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)


def _synthetic_band(draw: "ImageDraw.ImageDraw", w: int, h: int, text: str) -> None:
    f, _ = font("bold", max(10, h // 30))
    bh = max(16, h // 14)
    y = h // 2 - bh // 2
    draw.rectangle([0, y, w, y + bh], fill=(178, 24, 24))
    draw.text((w / 2, y + bh / 2), text, font=f, fill=(255, 255, 255), anchor="mm")


def _wrap(text: str, f: Any, width: int) -> List[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if f.getlength(trial) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


@dataclass
class PanelResult:
    image: np.ndarray
    drawn: List[str]
    overflow: bool
    min_text_px: int


def render_panel(rows: Sequence[Tuple[str, str]], w: int, h: int, out_h: int, scale: str = "") -> PanelResult:
    """The contextual panel (BGR). Optional rows (style "extra": the guide, record kind) are dropped first when
    space runs out; ``overflow`` reports that a required row did not fit (tests require it never does)."""
    res = _render_panel(rows, w, h, out_h)
    if res.overflow:
        required = [r for r in rows if r[0] != "extra"]
        fitted = list(required)
        for r in rows:  # keep as many optional rows as fit, in order
            if r[0] == "extra":
                trial = [x for x in rows if x in fitted or x is r]
                if not _render_panel(trial, w, h, out_h).overflow:
                    fitted = trial
        res = _render_panel(fitted, w, h, out_h)
    return res


def _render_panel(rows: Sequence[Tuple[str, str]], w: int, h: int, out_h: int) -> PanelResult:
    sizes = text_sizes(out_h)
    pad = max(10, w // 24)
    img = Image.new("RGB", (w, h), PANEL_BG)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, max(3, w // 120), h], fill=ACCENT)
    y = pad
    drawn: List[str] = []
    overflow = False
    smallest = 10 ** 6
    for style, text in rows:
        if style == "legend":
            sc = text
            if not sc:
                continue
            f, _ = font("regular", sizes["legend"])
            bar_h = max(8, sizes["legend"] // 2)
            need = bar_h + sizes["legend"] + pad // 2
            if y + need > h - pad:
                overflow = True
                break
            bw = w - 2 * pad
            for i in range(bw):
                v = {"regret": 200.0 * i / bw, "outcome": -300 + 600.0 * i / bw, "count": 15.0 * i / bw,
                     "mate": 1.0, "recurrence": i / bw}.get(sc, 0.0)
                c = _blend(LIGHT_SQ, heat_rgba(v, sc))
                draw.line([(pad + i, y), (pad + i, y + bar_h)], fill=c)
            y += bar_h + 4
            draw.text((pad, y), LEGENDS.get(sc, ""), font=f, fill=MUTED)
            smallest = min(smallest, sizes["legend"])
            y += sizes["legend"] + pad // 2
            drawn.append(f"[legend:{sc}]")
            continue
        kind = "bold" if style in ("badge", "title", "big", "warn") else "regular"
        f, _ = font(kind, sizes.get(style, sizes["body"]))
        colour = {"badge": ACCENT, "warn": WARN, "small": MUTED, "extra": MUTED, "caveat": GOLD}.get(style, TEXT)
        lines = _wrap(text, f, w - 2 * pad)
        line_h = int(sizes.get(style, sizes["body"]) * 1.25)
        if y + line_h * len(lines) > h - pad:
            overflow = True
            break
        for ln in lines:
            draw.text((pad, y), ln, font=f, fill=colour)
            y += line_h
        smallest = min(smallest, sizes.get(style, sizes["body"]))
        y += max(4, line_h // 4) if style in ("badge", "big", "title") else max(2, line_h // 8)
        drawn.append(text)
    return PanelResult(cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR), drawn, overflow,
                       smallest if smallest < 10 ** 6 else 0)


def _background(w: int, h: int) -> np.ndarray:
    ramp = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    top = np.array(BG_TOP[::-1], np.float32)
    bottom = np.array(BG_BOTTOM[::-1], np.float32)
    col = (top[None, :] * (1 - ramp) + bottom[None, :] * ramp).astype(np.uint8)
    return np.ascontiguousarray(np.broadcast_to(col[:, None, :], (h, w, 3)))


def _paste(dst: np.ndarray, src: np.ndarray, x: int, y: int) -> None:
    h, w = src.shape[:2]
    H, W = dst.shape[:2]
    x2, y2 = min(W, x + w), min(H, y + h)
    if x2 > x and y2 > y:
        dst[y:y2, x:x2] = src[:y2 - y, :x2 - x]


def _inset(img: np.ndarray, w: int, h: int, border: RGB = (90, 90, 110)) -> np.ndarray:
    small = cv2.resize(img, (max(2, w), max(2, h)), interpolation=cv2.INTER_AREA)
    cv2.rectangle(small, (0, 0), (small.shape[1] - 1, small.shape[0] - 1), border[::-1], max(1, h // 120))
    return small


@dataclass
class Geometry:
    board: Optional[Tuple[int, int, int]] = None          # x, y, size
    panel: Optional[Tuple[int, int, int, int]] = None     # x, y, w, h
    inset: Optional[Tuple[int, int, int, int]] = None     # the house canvas, scaled
    exterior: Optional[Tuple[int, int, int, int]] = None


def geometry(composition: str, out_w: int, out_h: int, top_h: int, sign_inset: bool, exterior: bool,
             board: bool) -> Geometry:
    """Where things go, as a pure function of the output size (tests check legibility from this)."""
    m = max(12, out_h // 45)
    ch = out_h - top_h
    g = Geometry()
    if composition == CHESS_FIRST:
        size = int(min(ch - 2 * m, out_w * 0.56))
        g.board = (m * 2, top_h + (ch - size) // 2, size)
        px = g.board[0] + size + m * 2
        pw = out_w - px - m * 2
        stack = 0
        if sign_inset:  # at most 30% of the picture height, right-aligned under the panel
            ih = int(min(ch * 0.30, pw * ch / out_w))
            iw = int(ih * out_w / ch)
            g.inset = (px + pw - iw, top_h + ch - m - ih, iw, ih)
            stack += ih + m
        if exterior:
            eh = int(ch * 0.2)
            ew = int(eh * 16 / 9)
            g.exterior = (px, top_h + ch - m - eh, ew, eh) if sign_inset and ew + m <= pw - (g.inset[2] if g.inset else 0) \
                else (px, top_h + ch - m - stack - eh, ew, eh)
            if g.exterior[1] < top_h + ch - m - stack:
                stack += eh + m
        g.panel = (px, top_h + m, pw, ch - 2 * m - stack)
    elif composition == SPLIT_SCREEN:
        half = out_w // 2
        size = int(min(ch - 2 * m, half - 3 * m))
        g.board = (half + (half - size) // 2, top_h + (ch - size) // 2, size)
        iw = half - 3 * m
        ih = int(iw * ch / out_w)
        g.inset = (2 * m, top_h + m, iw, ih)
        g.panel = (2 * m, top_h + 2 * m + ih, iw, max(0, ch - ih - 3 * m))
        if exterior:
            eh = int(ch * 0.18)
            ew = int(eh * 16 / 9)
            g.exterior = (2 * m + iw - ew, top_h + ch - m - eh, ew, eh)
            g.panel = (2 * m, g.panel[1], iw - ew - m, g.panel[3])
    elif composition == BETWEEN_SETS:
        iw = int(out_w * 0.64)
        ih = int(iw * ch / out_w)
        g.inset = (m, top_h + (ch - ih) // 2, iw, ih)
        g.panel = (iw + 2 * m, top_h + m, out_w - iw - 3 * m, ch - 2 * m)
    elif composition == HOUSE_SIGN and board:
        # the legacy ChessHeat card's place: right column above the countdown card (382x362 at 720p)
        k = out_h / 720.0
        cw, chh = int(382 * k), int(362 * k)
        x, y = out_w - int(26 * k) - cw, max(top_h + m // 2, int(148 * k))
        size = int(chh * 0.70)
        g.board = (x + (cw - size) // 2, y, size)
        g.panel = (x, y + size, cw, chh - size)
    return g


class Composer:
    """Composes house programming over the already-safe base canvas, with cached boards and panels and
    privacy-class-aware transitions."""

    def __init__(self, out_w: int, out_h: int, top_h: int, transition: str = "crossfade",
                 transition_s: float = 1.0):
        self.out_w, self.out_h, self.top_h = int(out_w), int(out_h), int(top_h)
        self.transition = transition if transition in ("crossfade", "cut") else "crossfade"
        self.transition_s = max(0.0, float(transition_s))
        self._bg = _background(self.out_w, self.out_h)
        self._board_cache: Dict[Any, np.ndarray] = {}
        self._panel_cache: Dict[Any, PanelResult] = {}
        self._last: Optional[np.ndarray] = None
        self._last_key: Optional[Tuple[str, str]] = None
        self._last_class: Optional[str] = None
        self._fade_from: Optional[np.ndarray] = None
        self._fade_start = 0.0
        self.last_panel: Optional[PanelResult] = None
        self.stats = {"board_renders": 0, "panel_renders": 0, "transitions": 0, "cuts": 0}

    def _board(self, spec: BoardSpec, size: int) -> np.ndarray:
        key = (spec.key(), size)
        img = self._board_cache.get(key)
        if img is None:
            if len(self._board_cache) > 8:
                self._board_cache.clear()
            img = render_board(spec, size)
            self._board_cache[key] = img
            self.stats["board_renders"] += 1
        return img

    def _panel(self, rows: Sequence[Tuple[str, str]], w: int, h: int, scale: str) -> PanelResult:
        key = (tuple(rows), w, h, scale)
        res = self._panel_cache.get(key)
        if res is None:
            if len(self._panel_cache) > 16:
                self._panel_cache.clear()
            res = render_panel(rows, w, h, self.out_h, scale)
            self._panel_cache[key] = res
            self.stats["panel_renders"] += 1
        self.last_panel = res
        return res

    def render(self, base: np.ndarray, content: Content, extra_rows: Sequence[Tuple[str, str]] = (),
               exterior: Optional[np.ndarray] = None) -> np.ndarray:
        """One composition, no transition. ``base`` must already be safe for the current mode."""
        comp = content.composition
        if comp == STAGE_FIRST or not content.available:
            return base
        show_ext = exterior is not None and content.exterior == "inset"
        g = geometry(comp, self.out_w, self.out_h, self.top_h, content.sign_inset, show_ext,
                     content.board is not None)
        if comp == HOUSE_SIGN:
            out = base.copy()
            if g.board and content.board is not None:
                bx, by, bs = g.board
                _paste(out, self._board(content.board, bs), bx, by)
                if g.panel and g.panel[3] > 0:
                    px, py, pw, ph = g.panel
                    _paste(out, self._panel(content.panel, pw, ph, content.board.scale).image, px, py)
            return out
        out = self._bg.copy()
        content_area = base[self.top_h:, :] if self.top_h < base.shape[0] else base
        if g.inset:
            x, y, w, h = g.inset
            _paste(out, _inset(content_area, w, h), x, y)
        if g.board and content.board is not None:
            bx, by, bs = g.board
            _paste(out, self._board(content.board, bs), bx, by)
        if g.panel and g.panel[2] > 0 and g.panel[3] > 0:
            px, py, pw, ph = g.panel
            rows = list(content.panel) + list(extra_rows)
            scale = content.board.scale if content.board is not None else ""
            _paste(out, self._panel(rows, pw, ph, scale).image, px, py)
        if show_ext and g.exterior:
            x, y, w, h = g.exterior
            _paste(out, _inset(exterior, w, h, (120, 160, 120)), x, y)
        return out

    def compose(self, base: np.ndarray, content: Optional[Content], now_mono: float, privacy_class: str,
                extra_rows: Sequence[Tuple[str, str]] = (), exterior: Optional[np.ndarray] = None) -> np.ndarray:
        """``privacy_class``: "room" while the base holds room-camera pixels (standby's wall sign, the stage),
        "none" otherwise (private, private rehearsal). A fade only ever blends frames of the same class."""
        if content is None or not content.available or content.composition == STAGE_FIRST:
            self._reset()
            return base
        frame = self.render(base, content, extra_rows, exterior)
        key = (content.segment, content.composition)
        if self._last_class is not None and privacy_class != self._last_class:
            self._fade_from = None  # a cut: never carry pixels across a privacy-class change
            self.stats["cuts"] += 1
        elif self._last_key is not None and key != self._last_key and self._last is not None:
            if self.transition == "crossfade" and self.transition_s > 0:
                self._fade_from, self._fade_start = self._last, now_mono
                self.stats["transitions"] += 1
            else:
                self._fade_from = None
                self.stats["cuts"] += 1
        out = frame
        if self._fade_from is not None:
            a = (now_mono - self._fade_start) / self.transition_s if self.transition_s > 0 else 1.0
            if a >= 1.0 or self._fade_from.shape != frame.shape:
                self._fade_from = None
            else:
                out = cv2.addWeighted(self._fade_from, 1.0 - a, frame, a, 0.0)
        self._last, self._last_key, self._last_class = out, key, privacy_class
        return out

    def _reset(self) -> None:
        self._last = self._fade_from = None
        self._last_key = self._last_class = None


# --------------------------------------------------------------------------- runtime (the stream's use)
class LayoutRuntime:
    """What the stream holds: settings, the feed, the owner's state, the sequencer and the composer."""

    def __init__(self, home: os.PathLike, cfg: Optional[Dict[str, Any]], out_w: int, out_h: int, top_h: int):
        self.home = Path(home)
        self.settings = settings(cfg)
        self.enabled = bool(self.settings["enabled"])
        self.feed = cf.ChessFeed(self.home, self.settings)
        self.store = LayoutStore(self.home / STATE_FILE)
        self.sequencer = Sequencer()
        self.composer = Composer(out_w, out_h, top_h, self.settings["transition"], self.settings["transition_s"])
        self.tick: Optional[Tick] = None
        self.content: Optional[Content] = None
        self.guide: List[str] = []
        self._next_state = 0.0
        self._state: Dict[str, Any] = {"rotation": list(DEFAULT_ROTATION), "hold": None, "skip": 0}
        self._guide_rows: List[Dict[str, Any]] = []
        self.errors = 0
        self.last_error = ""

    def update(self, now: float, countdown_epoch: Optional[float], tz: Any) -> Optional[Content]:
        """Once or twice a second: poll the feed and the owner's state, advance the rotation, build content."""
        if not self.enabled:
            return None
        if now >= self._next_state:
            self._next_state = now + 1.0
            self._state = self.store.effective(self.settings, now)
            self._guide_rows = self.store.guide()
        feed = self.feed.poll(now)
        avail = {}
        cache: Dict[str, Content] = {}
        for sid, _ in self._state["rotation"]:
            if sid not in cache:
                cache[sid] = segment_content(sid, self.settings, feed, now, now)
            avail[sid] = cache[sid].available
        hold = (self._state.get("hold") or {}).get("segment")
        if hold and hold not in cache:
            cache[hold] = segment_content(hold, self.settings, feed, now, now)
            avail[hold] = cache[hold].available
        self.tick = self.sequencer.tick(now, self._state["rotation"], avail, hold, self._state["skip"])
        self.content = segment_content(self.tick.segment, self.settings, feed, now, self.tick.since)
        self.guide = guide_lines(self._guide_rows, self.tick, countdown_epoch, now, tz)
        return self.content

    def compose(self, base: np.ndarray, now_mono: float, privacy_class: str,
                exterior: Optional[np.ndarray] = None) -> np.ndarray:
        """The house composition over ``base``; on any failure ``base`` itself (already safe), once logged by
        the caller through ``last_error``."""
        if not self.enabled or self.content is None:
            return base
        try:
            return self.composer.compose(base, self.content, now_mono, privacy_class, self.panel_extra(), exterior)
        except Exception as exc:  # noqa: BLE001 - the fallback is the safe canvas
            self.errors += 1
            self.last_error = f"{type(exc).__name__}: {exc}"[:200]
            return base

    def panel_extra(self) -> List[Tuple[str, str]]:
        return [("extra", g) for g in self.guide[:4]]

    def status(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"enabled": self.enabled}
        if not self.enabled:
            return d
        if self.tick is not None:
            d.update({"segment": self.tick.segment, "since": round(self.tick.since, 1), "why": self.tick.why,
                      "next": self.tick.next_segment, "ends": None if self.tick.ends is None else round(self.tick.ends, 1)})
        if self.content is not None:
            d["content"] = self.content.summary()
        d["hold"] = self._state.get("hold")
        d["rotation"] = [list(r) for r in self._state.get("rotation") or []]
        d["feed"] = self.feed.state.summary()
        d["errors"] = self.errors
        return d


# --------------------------------------------------------------------------- synthetic stand-ins (previews)
def synthetic_canvas(kind: str, out_w: int, out_h: int, top_h: int) -> np.ndarray:
    """Labelled stand-ins for previews and tests: no camera pixels. ``kind``: sign | private | stage |
    exterior."""
    img = Image.new("RGB", (out_w, out_h), (18, 18, 22))
    d = ImageDraw.Draw(img)
    big, _ = font("bold", max(14, out_h // 9))
    small, _ = font("bold", max(11, out_h // 36))
    mid_y = top_h + (out_h - top_h) // 2
    if kind == "sign":
        for y in range(top_h, out_h):  # a brick-ish wall
            shade = 46 + int(10 * math.sin(y / max(1, out_h / 60)))
            d.line([(0, y), (out_w, y)], fill=(shade + 14, shade - 6, shade - 12))
        bw, bh = int(out_w * 0.46), int((out_h - top_h) * 0.42)
        x0, y0 = (out_w - bw) // 2, mid_y - bh // 2
        d.rounded_rectangle([x0, y0, x0 + bw, y0 + bh], radius=bh // 10, fill=(24, 22, 30), outline=(250, 160, 70),
                            width=max(2, out_h // 180))
        d.text((out_w / 2, mid_y - bh * 0.08), "BOX 2", font=big, fill=(255, 176, 84), anchor="mm")
        d.text((out_w / 2, mid_y + bh * 0.28), "CANTON REFINERY", font=small, fill=(230, 230, 236), anchor="mm")
        label = "SYNTHETIC WALL-SIGN STAND-IN (NO CAMERA PIXELS)"
    elif kind == "private":
        for y in range(out_h):
            t = y / out_h
            d.line([(0, y), (out_w, y)], fill=(int(14 + 22 * t), int(10 + 12 * t), int(10 + 20 * t)))
        d.text((out_w / 2 - out_w * 0.08, mid_y), "BOX 2", font=big, fill=(240, 150, 64), anchor="mm")
        label = "SYNTHETIC HOUSE-CARD STAND-IN (NO CAMERA PIXELS)"
    elif kind == "stage":
        for y in range(top_h, out_h):
            t = (y - top_h) / max(1, out_h - top_h)
            d.line([(0, y), (out_w, y)], fill=(int(40 + 30 * t), int(30 + 20 * t), int(34 + 16 * t)))
        cx = out_w // 2
        d.ellipse([cx - out_h * 0.05, mid_y - out_h * 0.22, cx + out_h * 0.05, mid_y - out_h * 0.12], fill=(70, 66, 80))
        d.rectangle([cx - out_h * 0.08, mid_y - out_h * 0.12, cx + out_h * 0.08, out_h - out_h * 0.08], fill=(62, 58, 74))
        d.line([(cx + out_h * 0.16, mid_y - out_h * 0.06), (cx + out_h * 0.16, out_h - out_h * 0.06)],
               fill=(150, 150, 160), width=max(2, out_h // 200))
        label = "SYNTHETIC STAGE STAND-IN (NO CAMERA PIXELS)"
    else:
        d.rectangle([0, 0, out_w, out_h], fill=(44, 52, 46))
        for i in range(6):
            x = int(out_w * (0.08 + i * 0.15))
            d.line([(x, int(out_h * 0.55)), (x + int(out_w * 0.05), out_h)], fill=(200, 200, 160), width=max(2, out_h // 90))
        label = "SYNTHETIC EXTERIOR STAND-IN"
    d.rectangle([0, out_h - small.size * 2 if hasattr(small, "size") else out_h - 30, out_w, out_h], fill=(150, 20, 20))
    d.text((out_w / 2, out_h - (small.size if hasattr(small, "size") else 15)), label, font=small,
           fill=(255, 255, 255), anchor="mm")
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
