"""Box2 program engine: the side-by-side composition (performer left, program picture right).

Taken from the Friday OBS kit's layout (two 16:9 boxes, 608x342 at 1280x720) and fitted to the Jetson's
broadcast frame: the boxes sit between the ticker's top matte and the caption band, so the ticker and
captions, drawn afterwards by the renderer as today, never cover the performer or the picture.

Per frame the renderer would do only:  copy the prepared background, resize the shot director's crop
into the camera box (a smaller target than today's full-frame resize) and copy the prepared panel.
Everything else (decoding, scaling and labelling stills, the background) happens once, off the frame
thread, when the program changes. This module is offline reference code: it is not wired into the
renderer (that integration is gated on P1 acceptance).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

import cv2
import numpy as np

BACKGROUND_BGR = (12, 10, 10)
FRAME_BGR = (60, 52, 48)
LABEL_FG_BGR = (235, 235, 235)


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    def slices(self) -> Tuple[slice, slice]:
        return slice(self.y, self.y + self.h), slice(self.x, self.x + self.w)

    def overlaps(self, other: "Rect") -> bool:
        return not (self.x + self.w <= other.x or other.x + other.w <= self.x or
                    self.y + self.h <= other.y or other.y + other.h <= self.y)


def caption_band_height(out_h: int, font_px: Optional[int] = None, bottom_margin_px: Optional[int] = None,
                        lines: int = 2) -> int:
    """Height the renderer's captions may take at the bottom, from the caption overlay's own metrics
    (box2_captions.LiveCaptionOverlay: font 38 px at 720 unless ticker.json sets live_captions.font_size,
    line 1.18 x font, gap 0.24, padding 0.38, bottom margin 28 px at 720), plus a little air."""
    s = out_h / 720.0
    font = round(38 * s) if font_px is None else int(font_px)
    margin = round(28 * s) if bottom_margin_px is None else int(bottom_margin_px)
    box = lines * round(font * 1.18) + (lines - 1) * round(font * 0.24) + 2 * round(font * 0.38)
    return int(box + margin + round(16 * s))


@dataclass(frozen=True)
class SideBySide:
    out_w: int
    out_h: int
    camera: Rect
    panel: Rect
    top_matte_h: int
    caption_h: int

    @classmethod
    def fit(cls, out_w: int, out_h: int, top_matte_h: Optional[int] = None, caption_font_px: Optional[int] = None,
            caption_margin_px: Optional[int] = None) -> "SideBySide":
        """Pass the renderer's actual top matte and caption settings; the defaults are production's."""
        s = out_h / 720.0
        top = int(round(110 * s)) if top_matte_h is None else int(top_matte_h)
        cap = caption_band_height(out_h, caption_font_px, caption_margin_px)
        margin, gutter = int(round(24 * s)), int(round(16 * s))
        box_w = (out_w - 2 * margin - gutter) // 2
        box_h = box_w * 9 // 16
        band = out_h - cap - top
        if box_h > band:                       # a short frame: shrink to fit the band, keep 16:9
            box_h = band
            box_w = box_h * 16 // 9
        box_w, box_h = box_w - box_w % 2, box_h - box_h % 2
        x0 = (out_w - (2 * box_w + gutter)) // 2
        y = top + (band - box_h) // 2
        return cls(out_w, out_h, Rect(x0, y, box_w, box_h), Rect(x0 + box_w + gutter, y, box_w, box_h), top, cap)

    def background(self) -> np.ndarray:
        """Prepared once. A thin frame around each box; everything else plain."""
        bg = np.full((self.out_h, self.out_w, 3), BACKGROUND_BGR, dtype=np.uint8)
        t = max(1, int(round(2 * self.out_h / 720.0)))
        for r in (self.camera, self.panel):
            cv2.rectangle(bg, (r.x - t, r.y - t), (r.x + r.w + t - 1, r.y + r.h + t - 1), FRAME_BGR, t)
        return bg


FONT_CANDIDATES = (                      # the caption overlay's fonts (box2_captions.FONT_CANDIDATES)
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
)


def _font(px: int):
    try:
        from PIL import ImageFont
    except ImportError:
        return None
    for fp in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(fp, px)
        except OSError:
            continue
    return None


def _draw_label(out: np.ndarray, label: str) -> None:
    """A darkened strip along the bottom with the label, about 19 px tall in a 342 px panel. Long labels
    shrink to fit; they never overflow. Pillow draws any character (the separator dot, accents);
    without Pillow, OpenCV draws an ASCII version."""
    h, w = out.shape[:2]
    target = max(12, int(round(h * 0.055)))
    pad = target // 2
    font = _font(target)
    if font is not None:
        from PIL import Image, ImageDraw
        size = target
        while size > 8 and font.getlength(label) > w - 2 * pad:
            size -= 1
            font = _font(size)
        top, bottom = font.getbbox(label)[1], font.getbbox(label)[3]
        strip_h = (bottom - top) + 2 * pad
        strip = out[h - strip_h:, :]
        strip[:] = (strip.astype(np.uint16) * 2 // 5).astype(np.uint8)
        img = Image.fromarray(np.ascontiguousarray(out[h - strip_h:, :, ::-1]))
        ImageDraw.Draw(img).text((pad, pad - top), label, font=font, fill=LABEL_FG_BGR[::-1])
        out[h - strip_h:, :] = np.asarray(img)[:, :, ::-1]
        return
    text = label.replace("\u00b7", "-").encode("ascii", "replace").decode()
    face = cv2.FONT_HERSHEY_DUPLEX
    fs = cv2.getFontScaleFromHeight(face, target, 1)
    thick = max(1, target // 12)
    (tw, th), base = cv2.getTextSize(text, face, fs, thick)
    while tw > w - 2 * pad and fs > 0.2:
        fs *= 0.9
        (tw, th), base = cv2.getTextSize(text, face, fs, thick)
    strip_h = th + base + 2 * pad
    strip = out[h - strip_h:, :]
    strip[:] = (strip.astype(np.uint16) * 2 // 5).astype(np.uint8)
    cv2.putText(out, text, (pad, h - pad - base), face, fs, LABEL_FG_BGR, thick, cv2.LINE_AA)


def prepare_panel(image_bgr: np.ndarray, box: Rect, label: Optional[str] = None) -> np.ndarray:
    """Off the frame thread: fit a still into the panel box (letterboxed, never cropped, so nothing in a
    prompt is cut off) and draw its label at a size readable on air."""
    out = np.zeros((box.h, box.w, 3), dtype=np.uint8)
    ih, iw = image_bgr.shape[:2]
    scale = min(box.w / iw, box.h / ih)
    w, h = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
    resized = cv2.resize(image_bgr, (w, h), interpolation=cv2.INTER_AREA)
    x, y = (box.w - w) // 2, (box.h - h) // 2
    out[y:y + h, x:x + w] = resized
    if label:
        _draw_label(out, label)
    return out


def compose(layout: SideBySide, background: np.ndarray, camera_crop: np.ndarray, panel: np.ndarray,
            out: Optional[np.ndarray] = None) -> np.ndarray:
    """The per-frame step: background copy, one resize into the camera box, one panel copy.
    Captions and the ticker are drawn afterwards by the renderer, as today."""
    if out is None:
        out = background.copy()
    else:
        np.copyto(out, background)
    ys, xs = layout.camera.slices()
    out[ys, xs] = cv2.resize(camera_crop, (layout.camera.w, layout.camera.h), interpolation=cv2.INTER_LINEAR)
    ys, xs = layout.panel.slices()
    out[ys, xs] = panel
    return out


def stage_frame(size: Tuple[int, int], image_bgr: Optional[np.ndarray], label: Optional[str] = None) -> np.ndarray:
    """What a stage display shows: the same still, full screen, or black. No camera, captions, ticker,
    notes or next item; a stage display never shows anything the broadcast panel does not."""
    w, h = size
    if image_bgr is None:
        return np.zeros((h, w, 3), dtype=np.uint8)
    return prepare_panel(image_bgr, Rect(0, 0, w, h), label)
