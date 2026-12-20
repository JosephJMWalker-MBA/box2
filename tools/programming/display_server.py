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
* it binds to 127.0.0.1 by default and every request needs a display key; serving it on the venue network
  needs the owner's approval (``--bind`` with ``--allow-lan``);
* each screen is a named **endpoint** with its own key (``display_endpoints.json``, mode 600), so a lost or
  replaced device is revoked on its own; a revoked key is refused at once, even mid-stream.

Protocol (version 1, ``docs/design/PERFORMER_DISPLAY_PROTOCOL.md``): ``GET /hello``, ``GET /events`` (server-sent
``view`` and ``beat`` events), ``GET /p/<token>.jpg``, ``POST /ack`` after the picture is on screen, and
``GET /health`` for the console. The browser page, the Python reference client and the tvOS client speak it.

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
BLANK_AFTER_S = 3.0
PROTOCOL = 1
SIZE = (1280, 720)
PAGE = Path(__file__).resolve().parent / "stage" / "index.html"
from .endpoints import (ENDPOINT_KINDS, ENDPOINTS_FILE, EndpointError, EndpointRegistry,  # noqa: F401
                        Pairing, PairingError)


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
        self.cue_endpoint = None
        self.clock = clock
        self.cond = threading.Condition()
        self.version = 0
        self.current: Dict[str, Any] = {"visible": False}
        self.jpeg: Optional[bytes] = None
        self.token: Optional[str] = None
        self._key: Any = None
        self._state: Optional[E.State] = None
        self._mtime: Optional[float] = None
        self.acks: List[Dict[str, Any]] = []
        self.streams: Dict[str, int] = {}               # endpoint -> open event streams
        self.seen: Dict[str, float] = {}                # endpoint -> last request or event sent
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

    def cue(self, endpoint, current, address):
        """Never put private content on shared current, JPEG, ACK, health or heartbeat."""
        if (not self.cue_endpoint or endpoint != self.cue_endpoint or endpoint == "default"
                or address not in ("127.0.0.1", "::1") or not current.get("visible")):
            return None
        try:
            from .performer_cues import card
            now = self.clock()
            if not self.context(now).presentable:
                return None
            state = json.loads(self.state_path.read_text())
            if state["seq"] != current.get("seq"):
                return None
            show = self.show()
            p = E.resolve(state, show, now, E.PERFORMER)
            return card(self.state_path.with_name("performer-cues.json"), now, show.fingerprint, p,
                        E.elapsed(state, now), state["clock"]["state"] == "held")
        except Exception:
            return None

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
    def ack(self, version: int, received: float, endpoint: str = "default") -> None:
        with self.cond:
            self.seen[endpoint] = received
            if version != self.current.get("v"):
                return
            self.acks.append({"v": version, "state_updated": self.current.get("state_updated"),
                              "published": self.current.get("published"), "painted": received,
                              "endpoint": endpoint})
            del self.acks[:-2000]

    def latency(self, since: Optional[float] = None, endpoint: Optional[str] = None) -> Dict[str, Any]:
        """Paint delays for state changes made at or after ``since`` (a page that connects later paints an
        older state; that is a connection delay, not the display's)."""
        d = sorted(a["painted"] - a["state_updated"] for a in self.acks
                   if a.get("state_updated") and (since is None or a["state_updated"] >= since)
                   and (endpoint is None or a.get("endpoint") == endpoint))
        if not d:
            return {"n": 0}
        pct = lambda q: d[min(len(d) - 1, int(round(q * (len(d) - 1))))]
        return {"n": len(d), "p50_ms": round(pct(0.5) * 1000, 1), "p95_ms": round(pct(0.95) * 1000, 1),
                "max_ms": round(d[-1] * 1000, 1)}


    def health(self, registry: "EndpointRegistry", now: Optional[float] = None) -> Dict[str, Any]:
        """For the console: each endpoint's connection and whether it is showing the current picture. The
        state is what the endpoints report (their acks), not proof of what a camera would see."""
        now = time.time() if now is None else now
        with self.cond:
            cur_v, published = self.current.get("v"), self.current.get("published") or 0.0
            acked = {}
            for a in self.acks:
                acked[a["endpoint"]] = a
            rows = []
            for e in registry.listing():
                n = e["name"]
                last = acked.get(n)
                showing = bool(last and last["v"] == cur_v)
                streams = self.streams.get(n, 0)
                status = ("disconnected" if not streams else "showing" if showing else
                          "behind" if now - published > 2.0 else "updating")
                rows.append({"name": n, "kind": e["kind"], "status": status, "streams": streams,
                             "last_seen_s": round(now - self.seen[n], 1) if n in self.seen else None,
                             "latency": self.latency(endpoint=n)})
        return {"protocol": PROTOCOL, "version": cur_v, "visible": bool(self.current.get("visible")),
                "endpoints": rows}


def _as_registry(key: Any) -> EndpointRegistry:
    return key if isinstance(key, EndpointRegistry) else EndpointRegistry(None, legacy_key=str(key))


def make_handler(feed: StageFeed, key: Any, pairing: Optional[Pairing] = None):
    """``key``: an EndpointRegistry, or one key (the Phase I single-key form). ``pairing``: answers ``/pair``
    while the owner has the pairing window open (see :mod:`tools.programming.endpoints`)."""
    page = PAGE.read_bytes()
    registry = _as_registry(key)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):            # no request logs (they would carry the key)
            pass

        def _key(self, url) -> str:
            return self.headers.get("X-Display-Key", "") or parse_qs(url.query).get("k", [""])[0]

        def _authorized(self, url) -> Optional[str]:
            name = registry.identify(self._key(url))
            if name:
                with feed.cond:
                    feed.seen[name] = time.time()
            return name

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Box2-Display", str(PROTOCOL))
            self.end_headers()
            self.wfile.write(body)

        def _length(self) -> Optional[int]:
            raw = self.headers.get("Content-Length", "0") or "0"
            if not raw.isdigit() or self.headers.get("Transfer-Encoding"):
                return None                          # a malformed or chunked body: refused, never guessed
            return int(raw)

        def _json(self, code: int, body: Dict[str, Any]) -> None:
            self._send(code, json.dumps(body).encode(), "application/json")

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/pair/status" and pairing is not None:
                rid = parse_qs(url.query).get("id", [""])[0][:64]
                return self._json(200, pairing.status(rid, self.headers.get("X-Pair-Token", "")[:128]))
            name = self._authorized(url)
            if not name:
                return self._send(403, b"forbidden\n", "text/plain")
            if url.path == "/hello":
                body = {"protocol": PROTOCOL, "endpoint": name, "heartbeat_s": HEARTBEAT_S,
                        "blank_after_s": BLANK_AFTER_S, "size": list(feed.size)}
                return self._send(200, json.dumps(body).encode(), "application/json")
            if url.path == "/health":                     # for the console on this machine, not for screens
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    return self._send(403, b"forbidden\n", "text/plain")
                return self._send(200, json.dumps(feed.health(registry)).encode(), "application/json")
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
                return self._events(url, name)
            if url.path == "/latency":
                return self._send(200, json.dumps(feed.latency()).encode(), "application/json")
            return self._send(404, b"not found\n", "text/plain")

        def do_POST(self):
            url = urlparse(self.path)
            n = self._length()
            if n is None:
                self.close_connection = True
                return self._send(400, b"bad length\n", "text/plain")
            if url.path == "/pair" and pairing is not None:
                if n > 512:
                    self.close_connection = True
                    return self._json(413, {"error": "too_large"})
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                    body = body if isinstance(body, dict) else {}
                    got = pairing.request(str(body.get("kind", "")), str(body.get("label", "")),
                                          self.client_address[0])
                except (ValueError, UnicodeDecodeError) as exc:
                    code = getattr(exc, "code", "bad_request")
                    return self._json(403 if code == "pairing_closed" else 429 if code == "busy" else 400,
                                      {"error": code, "message": str(exc)})
                return self._json(201, {**got, "protocol": PROTOCOL})
            name = self._authorized(url)
            if not name or url.path != "/ack":
                self.close_connection = True              # the body is not read: never reuse the connection
                return self._send(403, b"forbidden\n", "text/plain")
            if n > 256:
                self.close_connection = True
                return self._send(413, b"too large\n", "text/plain")
            try:
                v = int(json.loads(self.rfile.read(n) or b"{}").get("v", -1))
            except (ValueError, AttributeError):
                v = -1
            feed.ack(v, time.time(), name)
            self._send(204, b"", "text/plain")

        def _events(self, url, name: str):
            key = self._key(url)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            last = -1
            prior_cue = None
            with feed.cond:
                feed.streams[name] = feed.streams.get(name, 0) + 1
            try:
                while not feed._stop.is_set():
                    if registry.identify(key) != name:
                        return                              # revoked: the stream ends, the screen blanks
                    with feed.cond:
                        if feed.version == last:
                            feed.cond.wait(HEARTBEAT_S)
                        cur, ver = dict(feed.current), feed.version
                    # Recheck after waiting, before any data leaves the server.
                    if registry.identify(key) != name:
                        return
                    if ver != last:
                        prior_cue = None
                        last = ver
                        self.wfile.write(f"event: view\ndata: {json.dumps(cur)}\n\n".encode())
                    else:
                        self.wfile.write(f"event: beat\ndata: {json.dumps({'t': round(time.time(), 3)})}\n\n".encode())
                    if name == feed.cue_endpoint and registry.kind_of(name) == "browser":
                        cue = feed.cue(name, cur, self.client_address[0])
                        if cue != prior_cue and registry.identify(key) == name:
                            payload = json.dumps(dict(v=ver,card=cue))
                            self.wfile.write(f"event: cue\ndata: {payload}\n\n".encode())
                            prior_cue = cue
                    self.wfile.flush()
                    with feed.cond:
                        feed.seen[name] = time.time()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
            finally:
                with feed.cond:
                    feed.streams[name] = max(0, feed.streams.get(name, 1) - 1)
                self.close_connection = True

    return Handler


def serve(feed: StageFeed, host: str, port: int, key: Any, pairing: Optional[Pairing] = None) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), make_handler(feed, key, pairing))
    srv.daemon_threads = True
    threading.Thread(target=feed.run, daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def endpoints_main(argv) -> int:
    from .runtime import default_root
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.display_server endpoint",
                                 description="Named stage-display endpoints, each with its own key")
    ap.add_argument("--root", default=str(default_root()))
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_ = sub.add_parser("add", help="issue a key for a new screen (printed once)")
    a_.add_argument("name")
    a_.add_argument("--kind", default="other", choices=ENDPOINT_KINDS)
    sub.add_parser("list")
    r_ = sub.add_parser("revoke", help="refuse a screen's key from now on (open streams end within 1 s)")
    r_.add_argument("name")
    a = ap.parse_args(argv)
    reg = EndpointRegistry(Path(a.root) / ENDPOINTS_FILE)
    try:
        if a.cmd == "add":
            key = reg.add(a.name, a.kind)
            print(f"endpoint {a.name} ({a.kind}) added. Its key, shown only now; enter it on the device:\n{key}")
        elif a.cmd == "list":
            for e in reg.listing():
                print(f"{e['name']:<20} {e['kind']}")
        else:
            print("revoked" if reg.revoke(a.name) else "no such endpoint")
    except EndpointError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["endpoint"]:
        return endpoints_main(argv[1:])
    from .runtime import FileContext, ProgramRuntime, default_root
    from . import media
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.display_server",
                                 description="Box2 performer display (stage screen); offline prototype")
    ap.add_argument("--root", default=str(default_root()))
    ap.add_argument("--context-file")
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--allow-lan", action="store_true", help="needed to bind anything but 127.0.0.1")
    ap.add_argument("--port", type=int, default=8766)  # 8765 is the Director Console
    ap.add_argument("--cue-endpoint", help="one named local browser, private cards only")
    ap.add_argument("--screen-out-of-shot", action="store_true", help="owner verified every camera and reflection")
    ap.add_argument("--notes", action="store_true", help="show performer notes (prepared segments only)")
    a = ap.parse_args(argv)
    if a.cue_endpoint and (a.bind not in ("127.0.0.1", "::1") or a.allow_lan or a.notes
                           or a.cue_endpoint == "default" or not a.screen_out_of_shot):
        print("Private cues need a named loopback browser and an off-camera screen check.",file=sys.stderr)
        return 2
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
    registry = EndpointRegistry(root / ENDPOINTS_FILE, legacy_key=keyfile.read_text().strip())
    feed = StageFeed(rt.state_path, rt.show, rt.context, renderer, notes=a.notes)
    if a.cue_endpoint:
        if registry.kind_of(a.cue_endpoint) != "browser":
            return 2
        feed.cue_endpoint = a.cue_endpoint
    serve(feed, a.bind, a.port, registry, Pairing(root, registry))
    print(f"stage display on http://{a.bind}:{a.port}/?k=<key in {keyfile}>  (Ctrl-C stops it)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        feed.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
