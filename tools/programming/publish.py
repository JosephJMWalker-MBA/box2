"""The broadcast panel publisher: the program side of the renderer integration (candidate R1).

It runs beside the broadcast, never inside it. Four times a second it resolves the **broadcast** surface of
the program engine (the same state and clock the stage screen uses), renders the panel picture with the same
``PanelRenderer`` at the exact size the renderer asked for, and writes it for the renderer to copy:

* ``<root>/broadcast/panel.json``: ``{"v": 1, "t": heartbeat, "visible": bool, "key": hash, "w", "h",
  "seq", "segment", "number", "state_updated", "changed_at"}``; numbers and hashes only (a concealed Picture
  This item is never described here);
* ``<root>/broadcast/panel.bgr``: the picture, raw BGR bytes, ``w * h * 3``, written *before* the JSON that
  names it, both atomically and mode 600.

The renderer writes ``<root>/context.json`` (mode, view, time, panel size). A stale or missing context is "not
presentable", so the publisher withdraws the panel. The renderer applies its own checks on every frame
(public mode, stage view, a heartbeat under 2 s old): the publisher can only offer a picture.

The publisher decodes media; the renderer never does. A crash here hides the panel within 2 s and the
broadcast carries on.

    python3 -m tools.programming.publish            # loop (Ctrl-C stops it)
    python3 -m tools.programming.publish --once     # one step, prints what it published
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from tools.program_engine.engine import Context
from tools.program_engine.layout import SideBySide

from . import engine as E
from .panels import PanelRenderer, video_position

PERIOD_S = 0.25
HEARTBEAT_S = 0.5
DEFAULT_SIZE: Tuple[int, int] = (SideBySide.fit(1280, 720).panel.w, SideBySide.fit(1280, 720).panel.h)
MAX_SIDE = 2000


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def requested_size(context_path: Path) -> Tuple[int, int]:
    """The panel box the renderer asked for (written into its context file); the default otherwise."""
    try:
        d = json.loads(Path(context_path).read_text())
        w, h = int(d["panel"]["w"]), int(d["panel"]["h"])
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_SIZE
    if not (16 <= w <= MAX_SIDE and 16 <= h <= MAX_SIDE):
        return DEFAULT_SIZE
    return w, h


class Publisher:
    def __init__(self, state_path: Path, show: Callable[[], E.Show], context: Callable[[float], Context],
                 renderer: Optional[PanelRenderer], folder: Path, context_path: Optional[Path] = None,
                 clock: Callable[[], float] = time.time):
        self.state_path = Path(state_path)
        self.show, self.context, self.renderer = show, context, renderer
        self.folder = Path(folder)
        self.context_path = Path(context_path) if context_path else None
        self.clock = clock
        self.key: Optional[str] = None
        self.meta: Dict[str, Any] = {}
        self.last_write = 0.0
        self.errors = 0

    def _state(self) -> Optional[E.State]:
        try:
            s = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return None
        return s if isinstance(s, dict) else None

    def step(self) -> Dict[str, Any]:
        now = self.clock()
        size = requested_size(self.context_path) if self.context_path else DEFAULT_SIZE
        state, ctx = self._state(), self.context(now)
        img, p, vt = None, None, None
        if state is not None and ctx.presentable and self.renderer is not None:
            try:
                show = self.show()
                p = E.resolve(state, show, now, E.BROADCAST)
                if p.visible:
                    if p.kind == "video":
                        seg = show.package.segments[p.segment]
                        card = seg.card_s if seg.format == "visual" else 0.0
                        vt = round(video_position(p, E.elapsed(state, now), card), 1)
                    img = self.renderer.render(p, size, vt)
            except Exception:
                self.errors += 1
                img = None
        if img is not None and img.shape[:2] != (size[1], size[0]):
            img = None                                      # never publish a picture of the wrong size
        key = "blank" if img is None else hashlib.sha256(
            repr(self.renderer.key(p, size, vt if p.kind == "video" else None)).encode()).hexdigest()[:20]
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if key != self.key:
            if img is not None:
                _write_atomic(self.folder / "panel.bgr", img.tobytes())
            self.meta = {"v": 1, "visible": img is not None, "key": key, "w": size[0], "h": size[1],
                         "seq": state.get("seq") if state else None,
                         "segment": p.segment if (p is not None and img is not None) else None,
                         "number": p.number if (p is not None and img is not None) else None,
                         "state_updated": state.get("updated") if state else None,
                         "changed_at": round(now, 3)}
            self.key = key
            self._write_meta(now)
        elif now - self.last_write >= HEARTBEAT_S:
            self._write_meta(now)
        return dict(self.meta)

    def _write_meta(self, now: float) -> None:
        self.meta["t"] = round(now, 3)
        _write_atomic(self.folder / "panel.json", json.dumps(self.meta, sort_keys=True).encode())
        self.last_write = now

    def withdraw(self) -> None:
        """On exit: nothing may stay on the panel."""
        self.meta = {"v": 1, "visible": False, "key": "blank", "changed_at": round(self.clock(), 3)}
        self.key = "blank"
        try:
            self._write_meta(self.clock())
        except OSError:
            pass


def main(argv=None) -> int:
    from .runtime import FileContext, ProgramRuntime, default_root
    from . import media
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.publish",
                                 description="Publish the broadcast program panel for the renderer (candidate R1)")
    ap.add_argument("--root", default=str(default_root()))
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--ticker-guide", action="store_true", help="publish only short-lived upcoming schedule lines")
    a = ap.parse_args(argv)
    root = Path(a.root)
    ctx_path = root / "context.json"
    rt = ProgramRuntime(root, FileContext(ctx_path))
    renderers: Dict[str, PanelRenderer] = {}

    def renderer_for() -> Optional[PanelRenderer]:
        try:
            show = rt.show()
        except Exception:
            return None
        r = renderers.get(show.fingerprint)
        if r is None:
            renderers.clear()
            r = renderers[show.fingerprint] = PanelRenderer(
                show.package.root, video_frame=media.frame_source(show.package.root, root / "frames",
                                                                  show.package.hashes))
        return r

    pub = Publisher(rt.state_path, rt.show, rt.context, None, root / "broadcast", ctx_path)
    next_guide = 0
    try:
        while True:
            if a.ticker_guide and time.monotonic() >= next_guide:
                next_guide = time.monotonic()+20
                try:
                    from .editorial import publish_guide
                    publish_guide(root, time.time())
                except Exception:
                    print("Ticker guide unavailable, previous guide expires automatically", file=sys.stderr)
            pub.renderer = renderer_for()
            meta = pub.step()
            if a.once:
                print(json.dumps(meta, sort_keys=True))
                return 0
            time.sleep(PERIOD_S)
    except KeyboardInterrupt:
        pub.withdraw()
        return 0


if __name__ == "__main__":
    sys.exit(main())
