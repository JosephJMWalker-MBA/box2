"""Named display endpoints and the reference stage-screen client, run against the real server.

Every rule here is one the tvOS client must follow too (docs/design/PERFORMER_DISPLAY_PROTOCOL.md)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.program_engine.engine import Context
from tools.programming import display_client as C
from tools.programming import display_server as D
from tools.programming import panels, runtime as R, testkit

TZ = ZoneInfo("America/New_York")
PUB = Context("public_stage", "stage")
PRIV = Context("private_rehearsal", "private")
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def at(h, m, s=0):
    return datetime(2026, 12, 18, h, m, s, tzinfo=TZ).timestamp()


def wait_for(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


class Screen:
    """What a test screen is showing: None (black) or the last picture's size."""

    def __init__(self):
        self.lock = threading.Lock()
        self.now = "never"
        self.history = []

    def __call__(self, img):
        with self.lock:
            self.now = None if img is None else img.shape
            self.history.append(self.now)

    def showing(self):
        with self.lock:
            return self.now not in (None, "never")


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "box2" / D.ENDPOINTS_FILE

    def tearDown(self):
        self._tmp.cleanup()

    def test_add_identify_revoke_and_file_mode(self):
        reg = D.EndpointRegistry(self.path, legacy_key="legacy")
        k1 = reg.add("apple-tv", "tvos")
        k2 = reg.add("hdmi-1", "linux-hdmi")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(reg.identify(k1), "apple-tv")
        self.assertEqual(reg.identify(k2), "hdmi-1")
        self.assertEqual(reg.identify("legacy"), "default")
        self.assertIsNone(reg.identify(""))
        self.assertIsNone(reg.identify("guess"))
        names = [e["name"] for e in reg.listing()]
        self.assertEqual(names, ["default", "apple-tv", "hdmi-1"])
        self.assertNotIn(k1, json.dumps(reg.listing()))              # a listing never carries keys
        other = D.EndpointRegistry(self.path)                         # another process sees the revocation
        self.assertTrue(other.revoke("apple-tv"))
        self.assertIsNone(reg.identify(k1))
        self.assertFalse(other.revoke("apple-tv"))

    def test_names_kinds_and_duplicates_refused(self):
        reg = D.EndpointRegistry(self.path)
        for bad in ("", "Apple TV", "default", "x" * 40, "-lead"):
            with self.assertRaises(D.EndpointError):
                reg.add(bad)
        with self.assertRaises(D.EndpointError):
            reg.add("tv", "airplay")
        reg.add("tv", "tvos")
        with self.assertRaises(D.EndpointError):
            reg.add("tv", "tvos")

    def test_damaged_file_admits_only_the_legacy_key(self):
        reg = D.EndpointRegistry(self.path, legacy_key="legacy")
        k = reg.add("tv", "tvos")
        self.path.write_text("{not json")
        os.utime(self.path, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
        self.assertIsNone(reg.identify(k))
        self.assertEqual(reg.identify("legacy"), "default")

    def test_cli_prints_the_key_once(self):
        root = Path(self._tmp.name) / "root"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(D.main(["endpoint", "--root", str(root), "add", "stage-tv", "--kind", "tvos"]), 0)
        key = out.getvalue().strip().splitlines()[-1]
        self.assertEqual(D.EndpointRegistry(root / D.ENDPOINTS_FILE).identify(key), "stage-tv")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            D.main(["endpoint", "--root", str(root), "list"])
        self.assertIn("stage-tv", out.getvalue())
        self.assertNotIn(key, out.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(D.main(["endpoint", "--root", str(root), "add", "stage-tv"]), 2)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(D.main(["endpoint", "--root", str(root), "revoke", "stage-tv"]), 0)
        self.assertIsNone(D.EndpointRegistry(root / D.ENDPOINTS_FILE).identify(key))


class ClientAgainstServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.ctx = PUB
        self.rt = R.ProgramRuntime(base / "prog", lambda now: self.ctx)
        self.rt.load_package(testkit.make_package(base / "pkg"), at(20, 0))
        self.renderer = panels.PanelRenderer(self.rt.show().package.root)
        self.now = at(21, 15)
        self.feed = D.StageFeed(self.rt.state_path, self.rt.show, lambda now: self.ctx, self.renderer,
                                size=(320, 180), clock=lambda: self.now)
        self.registry = D.EndpointRegistry(base / D.ENDPOINTS_FILE)
        self.key = self.registry.add("stage-tv", "tvos")
        self.srv = D.serve(self.feed, "127.0.0.1", 0, self.registry)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.screen = Screen()
        self.client = C.StageClient(self.base, self.key, self.screen)
        self.clients = [self.client]

    def tearDown(self):
        for c in self.clients:
            c.stop()
        self.feed.stop()
        with contextlib.suppress(Exception):
            self.srv.shutdown()
            self.srv.server_close()
        self._tmp.cleanup()

    def health(self):
        req = urllib.request.Request(self.base + "/health", headers={"X-Display-Key": self.key})
        return json.loads(NOPROXY.open(req, timeout=2).read())

    def test_hello_then_show_ack_and_health(self):
        h = self.client.hello()
        self.assertEqual((h["protocol"], h["endpoint"], h["blank_after_s"]), (1, "stage-tv", 3.0))
        self.client.start()
        self.assertTrue(wait_for(lambda: self.health()["endpoints"][0]["streams"] == 1))
        self.assertFalse(self.screen.showing())
        self.rt.command("start", "roasts", now=self.now)
        self.assertTrue(wait_for(self.screen.showing))
        self.assertEqual(self.screen.now, (180, 320, 3))
        self.assertTrue(wait_for(lambda: self.health()["endpoints"][0]["status"] == "showing"))
        row = self.health()["endpoints"][0]
        self.assertEqual((row["name"], row["kind"]), ("stage-tv", "tvos"))
        self.assertGreaterEqual(row["latency"]["n"], 1)
        self.assertNotIn(self.key, json.dumps(self.health()))

    def test_authority_loss_blanks_the_screen(self):
        self.client.start()
        self.rt.command("start", "roasts", now=self.now)
        self.assertTrue(wait_for(self.screen.showing))
        self.ctx = PRIV
        self.assertTrue(wait_for(lambda: self.screen.now is None, 2.0))

    def test_revoked_screen_goes_blank_and_stays_blank(self):
        self.client.start()
        self.rt.command("start", "roasts", now=self.now)
        self.assertTrue(wait_for(self.screen.showing))
        t0 = time.time()
        self.assertTrue(D.EndpointRegistry(self.registry.path).revoke("stage-tv"))
        self.assertTrue(wait_for(lambda: self.screen.now is None, 3.0))
        self.assertLess(time.time() - t0, 3.0)
        self.rt.command("next", now=self.now + 1)
        self.now += 1
        time.sleep(1.0)
        self.assertIsNone(self.screen.now)
        self.assertTrue(any("key refused" in w for _, w in self.client.log))
        with self.assertRaises(urllib.error.HTTPError) as cm:
            NOPROXY.open(urllib.request.Request(self.base + "/hello", headers={"X-Display-Key": self.key}), timeout=2)
        self.assertEqual(cm.exception.code, 403)

    def test_server_gone_blanks_then_restart_reconnects(self):
        self.client.start()
        self.rt.command("start", "roasts", now=self.now)
        self.assertTrue(wait_for(self.screen.showing))
        self.feed.stop()
        self.srv.shutdown()
        self.srv.server_close()
        self.assertTrue(wait_for(lambda: self.screen.now is None, 4.0))
        feed2 = D.StageFeed(self.rt.state_path, self.rt.show, lambda now: self.ctx, self.renderer,
                            size=(320, 180), clock=lambda: self.now)
        self.feed = feed2
        self.srv = D.serve(feed2, "127.0.0.1", self.port, self.registry)
        self.assertTrue(wait_for(self.screen.showing, 10.0))       # version numbers restart: still shown

    def test_wrong_protocol_shows_nothing(self):
        old = D.PROTOCOL
        D.PROTOCOL = 2
        try:
            self.rt.command("start", "roasts", now=self.now)
            self.client.start()
            time.sleep(1.0)
            self.assertFalse(self.screen.showing())
            self.assertTrue(any("protocol" in w for _, w in self.client.log))
        finally:
            D.PROTOCOL = old

    def test_two_screens_same_picture_each_acknowledged(self):
        k2 = self.registry.add("hdmi-1", "linux-hdmi")
        s2 = Screen()
        c2 = C.StageClient(self.base, k2, s2)
        self.clients.append(c2)
        self.client.start()
        c2.start()
        self.rt.command("start", "roasts", now=self.now)
        self.assertTrue(wait_for(lambda: self.screen.showing() and s2.showing()))
        self.assertTrue(wait_for(lambda: all(r["status"] == "showing" for r in self.health()["endpoints"])))
        acked = {a["endpoint"] for a in self.feed.acks if a["v"] == self.feed.current["v"]}
        self.assertEqual(acked, {"stage-tv", "hdmi-1"})

    def test_health_is_for_this_machine_only(self):
        h = self.health()
        self.assertEqual(h["protocol"], 1)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            NOPROXY.open(self.base + "/health", timeout=2)
        self.assertEqual(cm.exception.code, 403)


class SilentServerTests(unittest.TestCase):
    """A server that sends one picture and then nothing: the screen must not keep showing it."""

    def test_quiet_stream_blanks_within_blank_after(self):
        import cv2
        import numpy as np
        ok, buf = cv2.imencode(".jpg", np.full((8, 8, 3), 200, np.uint8))
        jpeg = buf.tobytes()

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, body, ctype):
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/hello":
                    return self._send(json.dumps({"protocol": 1, "endpoint": "t", "blank_after_s": 1.0}).encode(),
                                      "application/json")
                if self.path == "/p/a.jpg":
                    return self._send(jpeg, "image/jpeg")
                if self.path == "/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(b'event: view\ndata: {"v": 1, "visible": true, "src": "/p/a.jpg"}\n\n')
                    self.wfile.flush()
                    time.sleep(4)                                      # then silence, connection still open
                    return

            def do_POST(self):
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        screen = Screen()
        client = C.StageClient(f"http://127.0.0.1:{srv.server_address[1]}", "k", screen)
        try:
            client.start()
            self.assertTrue(wait_for(screen.showing, 3.0))
            t0 = time.time()
            self.assertTrue(wait_for(lambda: screen.now is None, 3.0))
            self.assertLess(time.time() - t0, 2.0)                      # blank_after_s from the server: 1 s
            self.assertTrue(any("no events" in w for _, w in client.log))
        finally:
            client.stop()
            srv.shutdown()
            srv.server_close()

    def test_key_from_file_must_be_private(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "k"
            p.write_text("abc\n")
            p.chmod(0o644)
            with self.assertRaises(SystemExit):
                C._read_key(str(p))
            p.chmod(0o600)
            self.assertEqual(C._read_key(str(p)), "abc")


if __name__ == "__main__":
    unittest.main()
