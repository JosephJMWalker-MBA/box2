"""Reference client for the Box2 performer display protocol (version 1).

It does what every stage screen must do, and CI runs it against the real server, so the rules the tvOS app
follows are tested here first:

* ``GET /hello`` first; a different protocol version shows nothing;
* ``GET /events`` (server-sent events): ``view`` carries the picture to show, ``beat`` arrives every second;
* fetch ``src`` with the key in the ``X-Display-Key`` header (never in a URL that could be logged), decode,
  put it on screen, and only then ``POST /ack {"v": ...}``;
* **blank** when the view says not visible, when nothing has arrived for ``blank_after_s`` (3 s), when the
  stream ends or fails, when a picture cannot be fetched or decoded, and when the key is refused;
* reconnect with a growing pause (0.5 s up to 5 s). A revoked screen stays blank.

The screen never draws anything but the picture it was sent: no title, no next item, no status text.

Run as a Linux HDMI kiosk (offline prototype; serving the display on the venue network needs the owner's
approval). Pair it once (the owner opens pairing in the Control Center and types the code it prints), then run::

    python3 -m tools.programming.display_client pair http://127.0.0.1:8766 --key-out ~/.box2-display.key
    BOX2_DISPLAY_KEY_FILE=~/.box2-display.key python3 -m tools.programming.display_client http://127.0.0.1:8766
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

import cv2
import numpy as np

PROTOCOL = 1
FETCH_TIMEOUT_S = 2.0
BACKOFF = (0.5, 1.0, 2.0, 4.0, 5.0)

Presenter = Callable[[Optional[np.ndarray]], None]     # None means blank; returns once it is on screen
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # a stage screen never uses a proxy


class Refused(Exception):
    """The server refused the key (revoked or wrong)."""


class Incompatible(Exception):
    """The server speaks another protocol version."""


def _events(resp) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """Server-sent events from a streaming response: (event name, data)."""
    name, data = "message", []
    while True:
        line = resp.readline()
        if not line:
            return                                      # the server closed the stream
        line = line.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                try:
                    payload = json.loads("\n".join(data))
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    yield name, payload
            name, data = "message", []
        elif line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


class StageClient:
    def __init__(self, base: str, key: str, present: Presenter, clock: Callable[[], float] = time.time):
        self.base = base.rstrip("/")
        self.key = key
        self.present = present
        self.clock = clock
        self.blank_after_s = 3.0
        self.shown = -1                                  # version of the view on screen
        self.showing = False
        self.endpoint: Optional[str] = None
        self.connected = False
        self.log: list = []                              # (time, what) for tests and measurement
        self._stop = threading.Event()

    # ---------------------------------------------------------------------------------------- http
    def _request(self, path: str, data: Optional[bytes] = None, timeout: float = FETCH_TIMEOUT_S):
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET",
                                     headers={"X-Display-Key": self.key, "Cache-Control": "no-store"})
        try:
            return _OPENER.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                raise Refused() from None
            raise

    def hello(self) -> Dict[str, Any]:
        with self._request("/hello") as r:
            h = json.loads(r.read())
        if h.get("protocol") != PROTOCOL:
            raise Incompatible(f"server protocol {h.get('protocol')!r}, client {PROTOCOL}")
        self.blank_after_s = float(h.get("blank_after_s", 3.0))
        self.endpoint = h.get("endpoint")
        return h

    # -------------------------------------------------------------------------------------- screen
    def blank(self, why: str) -> None:
        if self.showing or self.shown == -1:
            self.present(None)
        self.showing = False
        self.log.append((self.clock(), f"blank: {why}"))

    def _ack(self, v: int) -> None:
        try:
            with self._request("/ack", json.dumps({"v": v}).encode()):
                pass
        except (OSError, urllib.error.URLError, Refused):
            pass                                         # an unacknowledged view shows as "behind" on the console

    def _view(self, d: Dict[str, Any]) -> None:
        v = int(d.get("v", -1))
        if v < self.shown:
            return
        if not d.get("visible"):
            self.blank("not visible")
            self.shown = v
            self._ack(v)
            return
        src = str(d.get("src") or "")
        if not (src.startswith("/p/") and src.endswith(".jpg")):
            return self.blank("unexpected picture address")
        try:
            with self._request(src) as r:
                body = r.read(8 * 1024 * 1024)
        except (OSError, urllib.error.URLError) as exc:
            return self.blank(f"fetch failed ({type(exc).__name__})")
        img = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return self.blank("picture did not decode")
        self.present(img)
        self.showing, self.shown = True, v
        self.log.append((self.clock(), f"show v{v}"))
        self._ack(v)

    # ---------------------------------------------------------------------------------------- loop
    def run_once(self) -> None:
        """One connection: hello, then events until the stream ends, goes quiet or fails."""
        self.connected = False
        self.hello()
        self.shown = -1                                  # a restarted server counts versions from 1 again
        with self._request("/events", timeout=self.blank_after_s) as resp:
            self.connected = True
            for name, data in _events(resp):
                if self._stop.is_set():
                    return
                if name == "view":
                    self._view(data)
                # a beat needs no action: the read timeout is the watchdog

    def run(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            try:
                self.run_once()
                self.blank("stream ended")
            except Refused:
                self.blank("key refused")
                attempt = len(BACKOFF) - 1
            except Incompatible as exc:
                self.blank(str(exc))
                attempt = len(BACKOFF) - 1
            except (socket.timeout, TimeoutError):
                self.blank("no events for the blank-after time")
            except (OSError, urllib.error.URLError, ValueError) as exc:
                self.blank(f"connection failed ({type(exc).__name__})")
            if self.connected:
                attempt, self.connected = 0, False
            wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            attempt += 1
            self._stop.wait(wait)

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.run, daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()


class WindowPresenter:
    """Full-screen OpenCV window for an HDMI screen. ``present`` returns once the frame has been drawn."""

    def __init__(self, size: Tuple[int, int] = (1280, 720), window: str = "box2-stage"):
        self.window = window
        self.black = np.zeros((size[1], size[0], 3), np.uint8)
        self.frame = self.black
        self.cond = threading.Condition()
        self.drawn = 0
        self.wanted = 0

    def __call__(self, img: Optional[np.ndarray]) -> None:
        with self.cond:
            self.frame = self.black if img is None else img
            self.wanted += 1
            want = self.wanted
            self.cond.wait_for(lambda: self.drawn >= want, timeout=1.0)

    def loop(self, stop: threading.Event) -> None:
        cv2.namedWindow(self.window, cv2.WINDOW_NORMAL)
        cv2.setWindowProperty(self.window, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
        while not stop.is_set():
            with self.cond:
                frame, want = self.frame, self.wanted
            cv2.imshow(self.window, frame)
            cv2.waitKey(15)
            with self.cond:
                self.drawn = want
                self.cond.notify_all()
        cv2.destroyAllWindows()


def _read_key(path: Optional[str]) -> str:
    if path:
        p = Path(path).expanduser()
        if p.stat().st_mode & 0o077:
            raise SystemExit(f"refused: {p} must be readable by its owner only (chmod 600)")
        return p.read_text().strip()
    k = os.environ.get("BOX2_DISPLAY_KEY", "")
    if not k:
        raise SystemExit("refused: give the key in a file (--key-file or BOX2_DISPLAY_KEY_FILE), never on the command line")
    return k


class PairingRefused(Exception):
    """Pairing is closed, busy, expired or refused: the message says which, in owner language."""


def _pair_json(req: urllib.request.Request, timeout: float = FETCH_TIMEOUT_S) -> Tuple[int, Dict[str, Any]]:
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read(4096) or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read(4096) or b"{}")
        except ValueError:
            return e.code, {}


def pair(server: str, key_out: Path, kind: str = "linux-hdmi", label: str = "", poll_s: float = 1.0,
         show: Callable[[str], None] = print, timeout_s: float = 600.0) -> str:
    """Asks to be paired, shows the six-digit code, waits for the owner to approve it in the Control Center,
    then writes the key to ``key_out`` (mode 600, never overwritten). Returns the endpoint name."""
    key_out = Path(key_out).expanduser()
    if key_out.exists():
        raise PairingRefused(f"{key_out} already exists; remove it first (a key is never overwritten)")
    body = json.dumps({"kind": kind, "label": label or socket.gethostname()[:40]}).encode()
    status, got = _pair_json(urllib.request.Request(server.rstrip("/") + "/pair", data=body, method="POST",
                                                    headers={"Content-Type": "application/json"}))
    if status != 201 or not str(got.get("code", "")).isdigit():
        raise PairingRefused(got.get("message") or f"the server refused (HTTP {status})")
    code = str(got["code"])
    show(f"Pairing code: {code[:3]} {code[3:]}  (type it in the Control Center, Stage screens)")
    deadline = time.time() + min(float(got.get("expires_in", 600)), timeout_s)
    query = urllib.parse.urlencode({"id": got["id"]})
    while time.time() < deadline:
        time.sleep(poll_s)
        status, st = _pair_json(urllib.request.Request(f"{server.rstrip('/')}/pair/status?{query}",
                                                       headers={"X-Pair-Token": got["poll"]}))
        if status != 200:
            continue
        if st.get("state") == "approved" and len(str(st.get("key", ""))) >= 16:
            fd = os.open(key_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(str(st["key"]) + "\n")
            return str(st.get("endpoint", ""))
        if st.get("state") != "pending":
            raise PairingRefused("the request expired, was refused or was already collected; start again")
    raise PairingRefused("nobody approved the code in time; start again")


def pair_main(argv) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.display_client pair",
                                 description="pair this screen with the Control Center (no key to type)")
    ap.add_argument("server", help="for example http://127.0.0.1:8766")
    ap.add_argument("--key-out", required=True, help="where to keep this screen's key (mode 600)")
    ap.add_argument("--kind", default="linux-hdmi")
    ap.add_argument("--label", default="")
    a = ap.parse_args(argv)
    try:
        name = pair(a.server, Path(a.key_out), a.kind, a.label)
    except (PairingRefused, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3
    print(f"paired as {name}; the key is in {a.key_out}")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["pair"]:
        return pair_main(argv[1:])
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.display_client",
                                 description="Box2 stage screen: reference client (protocol 1)")
    ap.add_argument("server", help="for example http://127.0.0.1:8766")
    ap.add_argument("--key-file", default=os.environ.get("BOX2_DISPLAY_KEY_FILE"))
    ap.add_argument("--headless", action="store_true", help="print what would be shown instead of drawing it")
    a = ap.parse_args(argv)
    key = _read_key(a.key_file)
    stop = threading.Event()
    if a.headless:
        client = StageClient(a.server, key, lambda img: print("blank" if img is None else f"show {img.shape[1]}x{img.shape[0]}",
                                                               flush=True))
        try:
            client.run()
        except KeyboardInterrupt:
            pass
        return 0
    win = WindowPresenter()
    client = StageClient(a.server, key, win)
    client.start()
    try:
        win.loop(stop)
    except KeyboardInterrupt:
        pass
    client.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
