"""Performer display: a vendor-neutral stage screen fed by the program clock (no Mac, no second encoder).

The server watches the program state (read-only), resolves the *performer* surface on the same clock as the
broadcast, renders the same panel picture with ``PanelRenderer`` and publishes it as one JPEG per change.
Any browser can show it full screen (an iPad on HDMI or mirrored to the Apple TV, a TV's browser, a small
kiosk computer); a direct-image endpoint (AirPlay photo, a native tvOS app) can take the same JPEGs. The
display is a peripheral: the program never depends on it, and its failure only blanks it.

Rules:

* only the current picture exists at a URL, under a random name that changes with every picture: no previews,
  no enumeration, no file names (concealed decks stay numbers only), ``Cache-Control: no-store``;
* the page blanks when the program hides, when the context is not presentable (authority revoked: checked on
  every loop, before the next tick writes the state), and when it misses the heartbeat for 3 s;
* performer notes (prepared segments only) are off unless ``--notes``: the stage screen may be in a camera's
  shot, and notes are never on air;
* it binds to 127.0.0.1 by default and every request needs the display key; serving it on the venue network
  needs the owner's approval (``--bind`` with ``--allow-lan``).

Measurement: the page reports each paint (``/ack``); ``latency()`` gives the delay from the state write to the
paint on this path. That is the software path only (state write -> render -> HTTP -> browser paint): screen
mirroring, the TV and the broadcast encoder each add their own delay, measured separately (Issue #18).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from tools.program_engine.engine import Context

from . import engine as E
from .panels import PanelRenderer, video_position

POLL_S = 0.05
HEARTBEAT_S = 1.0
SIZE = (1280, 720)
PAGE = Path(__file__).resolve().parent / "stage" / "index.html"


class StageFeed:
    """Resolves the performer surface and keeps the current picture. Thread-safe; one loop thread."""

    def __init__(self, state_path: Path, show: Callable[[], E.Show], context: Callable[[float], Context],
                 renderer: Optional[PanelRenderer] = None, size: Tuple[int, int] = SIZE, notes: bool = False,
                 clock: Callable[[], float] = time.time):
        self.state_path = Path(state_path)
        self.show = show
        self.context = context
        self.renderer = renderer
        self.size = size
        self.notes = notes
        self.clock = clock
        self.cond = threading.Condition()
        self.version = 0
        self.current: Dict[str, Any] = {"visible": False}
        self.jpeg: Optional[bytes] = None
        self.token: Optional[str] = None
        self._key: Any = None
        self._state: Optional[E.State] = None
        self._mtime: Optional[float] = None
        self.acks: List[Dict[str, float]] = []
        self._stop = threading.Event()

    # ---------------------------------------------------------------------------------------- inputs
    def _read_state(self) -> Optional[E.State]:
        try:
            m = self.state_path.stat().st_mtime_ns
        except OSError:
            self._state, self._mtime = None, None
            return None
        if m != self._mtime:
            try:
                self._state = json.loads(self.state_path.read_text())
            except (OSError, ValueError):
                self._state = None                     # a torn read: blank until the next good one
            self._mtime = m
        return self._state

    # ------------------------------------------------------------------------------------------ step
    def step(self) -> bool:
        """One loop iteration. Returns True when the picture changed."""
        now = self.clock()
        state = self._read_state()
        ctx = self.context(now)
        p = None
        show = None
        if state is not None and ctx.presentable:
            try:
                show = self.show()
                p = E.resolve(state, show, now, E.PERFORMER)
            except Exception:
                p = None
        if p is None or not p.visible:
            key = ("blank",)
        else:
            vt = None
            if p.kind == "video":
                seg = show.package.segments[p.segment]
                card = seg.card_s if seg.format == "visual" else 0.0
                vt = round(video_position(p, E.elapsed(state, now), card), 1)
            key = ("show", self.renderer.key(p, self.size, vt) if self.renderer else p.item, self.notes)
        if key == self._key:
            return False
        self._key = key
        if key[0] == "blank":
            view: Dict[str, Any] = {"visible": False}
            jpeg = None
        else:
            img = self.renderer.render(p, self.size, vt) if self.renderer else None
            if img is None:
                view, jpeg = {"visible": False}, None
            else:
                ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 88])
                jpeg = buf.tobytes() if ok else None
                view = {"visible": jpeg is not None}
                if jpeg is not None and self.notes and p.notes:
                    view["notes"] = list(p.notes)
        with self.cond:
            self.version += 1
            self.token = secrets.token_urlsafe(12) if jpeg else None
            self.jpeg = jpeg
            view.update(v=self.version, seq=state.get("seq") if state else None,
                        state_updated=state.get("updated") if state else None, published=round(now, 3),
                        src=f"/p/{self.token}.jpg" if self.token else None)
            self.current = view
            self.cond.notify_all()
        return True

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self.step()
            except Exception:                          # the display is a peripheral: blank, never crash
                with self.cond:
                    self.version += 1
                    self.current, self.jpeg, self.token, self._key = {"visible": False, "v": self.version}, None, None, None
                    self.cond.notify_all()
            self._stop.wait(POLL_S)

    def stop(self) -> None:
        self._stop.set()
        with self.cond:
            self.cond.notify_all()

    # --------------------------------------------------------------------------------- measurement
    def ack(self, version: int, received: float) -> None:
        with self.cond:
            if version != self.current.get("v"):
                return
            self.acks.append({"v": version, "state_updated": self.current.get("state_updated"),
                              "published": self.current.get("published"), "painted": received})

    def latency(self, since: Optional[float] = None) -> Dict[str, Any]:
        """Paint delays for state changes made at or after ``since`` (a page that connects later paints an
        older state; that is a connection delay, not the display's)."""
        d = sorted(a["painted"] - a["state_updated"] for a in self.acks
                   if a.get("state_updated") and (since is None or a["state_updated"] >= since))
        if not d:
            return {"n": 0}
        pct = lambda q: d[min(len(d) - 1, int(round(q * (len(d) - 1))))]
        return {"n": len(d), "p50_ms": round(pct(0.5) * 1000, 1), "p95_ms": round(pct(0.95) * 1000, 1),
                "max_ms": round(d[-1] * 1000, 1)}


def make_handler(feed: StageFeed, key: str):
    page = PAGE.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):            # no request logs (they would carry the key)
            pass

        def _authorized(self, url) -> bool:
            k = parse_qs(url.query).get("k", [""])[0] or self.headers.get("X-Display-Key", "")
            return secrets.compare_digest(k, key)

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            if not self._authorized(url):
                return self._send(403, b"forbidden\n", "text/plain")
            if url.path == "/":
                return self._send(200, page, "text/html; charset=utf-8")
            if url.path.startswith("/p/") and url.path.endswith(".jpg"):
                with feed.cond:
                    ok = feed.token is not None and url.path == f"/p/{feed.token}.jpg"
                    body = feed.jpeg if ok else None
                if body is None:
                    return self._send(404, b"gone\n", "text/plain")
                return self._send(200, body, "image/jpeg")
            if url.path == "/events":
                return self._events()
            if url.path == "/latency":
                return self._send(200, json.dumps(feed.latency()).encode(), "application/json")
            return self._send(404, b"not found\n", "text/plain")

        def do_POST(self):
            url = urlparse(self.path)
            if not self._authorized(url) or url.path != "/ack":
                return self._send(403, b"forbidden\n", "text/plain")
            n = min(int(self.headers.get("Content-Length", "0") or 0), 256)
            try:
                v = int(json.loads(self.rfile.read(n) or b"{}").get("v", -1))
            except (ValueError, AttributeError):
                v = -1
            feed.ack(v, time.time())
            self._send(204, b"", "text/plain")

        def _events(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            last = -1
            try:
                while not feed._stop.is_set():
                    with feed.cond:
                        if feed.version == last:
                            feed.cond.wait(HEARTBEAT_S)
                        cur, ver = dict(feed.current), feed.version
                    if ver != last:
                        last = ver
                        self.wfile.write(f"event: view\ndata: {json.dumps(cur)}\n\n".encode())
                    else:
                        self.wfile.write(f"event: beat\ndata: {json.dumps({'t': round(time.time(), 3)})}\n\n".encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

    return Handler


def serve(feed: StageFeed, host: str, port: int, key: str) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), make_handler(feed, key))
    srv.daemon_threads = True
    threading.Thread(target=feed.run, daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main(argv=None) -> int:
    from .runtime import FileContext, ProgramRuntime, default_root
    from . import media
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.display_server",
                                 description="Box2 performer display (stage screen); offline prototype")
    ap.add_argument("--root", default=str(default_root()))
    ap.add_argument("--context-file")
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--allow-lan", action="store_true", help="needed to bind anything but 127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--notes", action="store_true", help="show performer notes (prepared segments only)")
    a = ap.parse_args(argv)
    if a.bind not in ("127.0.0.1", "localhost", "::1") and not a.allow_lan:
        print("refused: serving the stage display on the network needs --allow-lan (and the owner's approval)",
              file=sys.stderr)
        return 2
    root = Path(a.root)
    rt = ProgramRuntime(root, FileContext(Path(a.context_file) if a.context_file else root / "context.json"))
    show = rt.show()
    renderer = PanelRenderer(show.package.root,
                             video_frame=media.frame_source(show.package.root, root / "frames", show.package.hashes))
    keyfile = root / "display.key"
    if not keyfile.exists():
        fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_urlsafe(18))
    key = keyfile.read_text().strip()
    feed = StageFeed(rt.state_path, rt.show, rt.context, renderer, notes=a.notes)
    serve(feed, a.bind, a.port, key)
    print(f"stage display on http://{a.bind}:{a.port}/?k=<key in {keyfile}>  (Ctrl-C stops it)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        feed.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
