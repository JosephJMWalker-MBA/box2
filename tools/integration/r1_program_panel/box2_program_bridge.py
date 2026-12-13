"""Program panel bridge (integration candidate R1): the program's picture beside the stage camera.

Installed beside ``box2_stream.py``. Off unless ``config.json`` has ``"program_panel": {"enabled": true}``; when
off, nothing is read or written and every frame is returned unchanged.

What the renderer gets:

* ``compose(rendered, public, stage_view, now_epoch)`` once per frame, inside the stage branch, after the wall
  overlay and before the captions and ticker. It returns the side-by-side picture (the stage picture scaled into
  the left box, the program panel copied into the right box) or the frame unchanged.
* ``write_context(mode, view)`` from the authority poll: ``context.json`` for the program engine (mode, view,
  time and the panel size it must render), atomically, mode 600.

Rules:

* **Authority first, every frame.** The panel is drawn only when the renderer itself says public mode and stage
  view. Leaving the stage view (privacy, standby, private, off) hides it on the next frame; the program engine
  cannot override that.
* **Freshness.** The publisher's heartbeat must be under 2 s old, its picture the exact advertised size, and the
  file present; otherwise the panel is hidden.
* **No decoding and bounded work here.** The files are looked at no more than 4 times a second (one ``stat``);
  a new picture is one raw read. Per frame: a copy of the prepared background, one resize of the stage picture,
  one copy of the panel.
* **Never raises.** Any error hides the panel, is counted and is logged at most once a minute; the broadcast
  carries on.
* **Evidence.** ``panel_shown`` / ``panel_hidden`` lines (mode 600, numbers and hashes only) give the first
  composed frame of each picture, for the encoder-composition sync measurement.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

try:
    import cv2
    import numpy as np
except Exception:  # pragma: no cover - the renderer itself needs both
    cv2 = None
    np = None

PUBLIC_MODES = ("public_stage", "public_rehearsal")
POLL_S = 0.25
STALE_S = 2.0
BACKGROUND_BGR = (24, 20, 18)
FRAME_BGR = (72, 64, 58)


def caption_band_height(out_h: int) -> int:
    """Production's caption metrics (``tools/program_engine/layout.caption_band_height`` with defaults)."""
    s = out_h / 720.0
    font, margin = round(38 * s), round(28 * s)
    box = 2 * round(font * 1.18) + round(font * 0.24) + 2 * round(font * 0.38)
    return int(box + margin + round(16 * s))


def side_by_side(out_w: int, out_h: int, top_matte_h: int) -> Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]:
    """The camera box and the panel box (x, y, w, h); identical to ``layout.SideBySide.fit``."""
    s = out_h / 720.0
    top = int(top_matte_h)
    cap = caption_band_height(out_h)
    margin, gutter = int(round(24 * s)), int(round(16 * s))
    box_w = (out_w - 2 * margin - gutter) // 2
    box_h = box_w * 9 // 16
    band = out_h - cap - top
    if box_h > band:
        box_h = band
        box_w = box_h * 16 // 9
    box_w, box_h = box_w - box_w % 2, box_h - box_h % 2
    x0 = (out_w - (2 * box_w + gutter)) // 2
    y = top + (band - box_h) // 2
    return (x0, y, box_w, box_h), (x0 + box_w + gutter, y, box_w, box_h)


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


class ProgramBridge:
    def __init__(self, folder: Optional[Path], out_w: int, out_h: int, top_matte_h: int, enabled: bool = False,
                 wall: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic):
        self.enabled = bool(enabled and folder is not None and cv2 is not None)
        self.root = Path(folder).expanduser() if folder is not None else None
        self.wall, self.mono = wall, mono
        self.camera, self.panel_box = side_by_side(out_w, out_h, top_matte_h)
        self.out_w, self.out_h = out_w, out_h
        self._bg = None
        self._panel = None                 # the prepared picture (h, w, 3) or None
        self._meta: Dict[str, Any] = {}
        self._mtime: Optional[int] = None
        self._next_poll = 0.0
        self._shown_key: Optional[str] = None
        self._last_error_log = 0.0
        self.counters = {"frames_composed": 0, "pictures_loaded": 0, "errors": 0, "hidden_stale": 0}
        self.last_reason = "off" if not self.enabled else "no picture yet"

    @classmethod
    def from_config(cls, cfg: Dict[str, Any], out_w: int, out_h: int, top_matte_h: int, **kw) -> "ProgramBridge":
        pc = cfg.get("program_panel") if isinstance(cfg, dict) else None
        pc = pc if isinstance(pc, dict) else {}
        folder = pc.get("folder") or str(Path.home() / "box2-programming")
        return cls(Path(folder), int(out_w), int(out_h), int(top_matte_h), enabled=bool(pc.get("enabled")), **kw)

    # -------------------------------------------------------------------------------------- files
    @property
    def panel_dir(self) -> Path:
        return self.root / "broadcast"

    def write_context(self, mode: str, view: str) -> None:
        if not self.enabled:
            return
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            body = {"mode": str(mode), "view": str(view), "t": round(self.wall(), 3),
                    "panel": {"w": self.panel_box[2], "h": self.panel_box[3]}}
            _write_atomic(self.root / "context.json", json.dumps(body, sort_keys=True).encode())
        except Exception as exc:
            self._fault("context", exc)

    def _poll(self, now_mono: float) -> None:
        if now_mono < self._next_poll:
            return
        self._next_poll = now_mono + POLL_S
        meta_path = self.panel_dir / "panel.json"
        try:
            m = meta_path.stat().st_mtime_ns
        except OSError:
            self._meta, self._panel, self._mtime = {}, None, None
            return
        if m == self._mtime:
            return
        self._mtime = m
        meta = json.loads(meta_path.read_text())
        if not isinstance(meta, dict) or meta.get("v") != 1:
            raise ValueError("unknown panel format")
        if meta.get("visible") and meta.get("key") != self._meta.get("key"):
            w, h = int(meta["w"]), int(meta["h"])
            raw = (self.panel_dir / "panel.bgr").read_bytes()
            if len(raw) != w * h * 3:
                raise ValueError("panel picture has the wrong size")
            img = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)
            bw, bh = self.panel_box[2], self.panel_box[3]
            if (w, h) != (bw, bh):
                img = cv2.resize(img, (bw, bh), interpolation=cv2.INTER_AREA)
            self._panel = np.ascontiguousarray(img)
            self.counters["pictures_loaded"] += 1
        elif not meta.get("visible"):
            self._panel = None
        self._meta = meta

    # -------------------------------------------------------------------------------------- frame
    def compose(self, rendered: Any, public: bool, stage_view: bool, now_epoch: Optional[float] = None,
                now_mono: Optional[float] = None) -> Any:
        if not self.enabled:
            return rendered
        try:
            if not (public and stage_view):
                return self._hide(rendered, "not public stage")
            now_mono = self.mono() if now_mono is None else now_mono
            now_epoch = self.wall() if now_epoch is None else now_epoch
            self._poll(now_mono)
            if self._panel is None or not self._meta.get("visible"):
                return self._hide(rendered, "no program picture")
            if now_epoch - float(self._meta.get("t", 0.0)) > STALE_S:
                self.counters["hidden_stale"] += 1
                return self._hide(rendered, "publisher heartbeat stale")
            if rendered.shape[:2] != (self.out_h, self.out_w):
                return self._hide(rendered, "unexpected frame size")
            if self._bg is None:
                self._bg = self._background()
            out = self._bg.copy()
            x, y, w, h = self.camera
            out[y:y + h, x:x + w] = cv2.resize(rendered, (w, h), interpolation=cv2.INTER_LINEAR)
            x, y, w, h = self.panel_box
            out[y:y + h, x:x + w] = self._panel
            self.counters["frames_composed"] += 1
            key = str(self._meta.get("key"))
            if key != self._shown_key:
                self._shown_key = key
                self.last_reason = "shown"
                self._log({"event": "panel_shown", "key": key, "seq": self._meta.get("seq"),
                           "segment": self._meta.get("segment"), "number": self._meta.get("number"),
                           "changed_at": self._meta.get("changed_at"),
                           "state_updated": self._meta.get("state_updated"), "first_frame": round(now_epoch, 3)})
            return out
        except Exception as exc:
            self._fault("compose", exc)
            self._panel, self._meta = None, {}
            return self._hide(rendered, "error")

    def _hide(self, rendered: Any, reason: str) -> Any:
        if self._shown_key is not None:
            self._log({"event": "panel_hidden", "key": self._shown_key, "reason": reason,
                       "t": round(self.wall(), 3)})
            self._shown_key = None
        self.last_reason = reason
        return rendered

    def _background(self):
        bg = np.full((self.out_h, self.out_w, 3), BACKGROUND_BGR, dtype=np.uint8)
        t = max(1, int(round(2 * self.out_h / 720.0)))
        for (x, y, w, h) in (self.camera, self.panel_box):
            cv2.rectangle(bg, (x - t, y - t), (x + w + t - 1, y + h + t - 1), FRAME_BGR, t)
        return bg

    def _fault(self, where: str, exc: Exception) -> None:
        self.counters["errors"] += 1
        now = self.mono()
        if now - self._last_error_log >= 60.0:
            self._last_error_log = now
            self._log({"event": "panel_error", "where": where, "error": type(exc).__name__,
                       "t": round(self.wall(), 3)})

    def _log(self, row: Dict[str, Any]) -> None:
        if self.root is None:
            return
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.root / "program_panel.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as fh:
                fh.write(json.dumps(row, sort_keys=True) + "\n")
        except OSError:
            pass

    def snapshot(self) -> Dict[str, Any]:
        return {"enabled": self.enabled, "showing": self._shown_key is not None, "reason": self.last_reason,
                **self.counters}
