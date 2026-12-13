"""Pairing a stage screen: the protocol (endpoints.Pairing), its server routes and the reference client.

The tvOS app runs the same exchange (clients/tvos/Box2StageCore, checked against this server by
tools/programming/stage_probe_interop.py in the swift-core CI job)."""
from __future__ import annotations

import http.client
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tools.programming import display_client as C
from tools.programming import display_server as D
from tools.programming import endpoints as EP
from tools.programming import panels, runtime as R, testkit
from tools.program_engine.engine import Context


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class PairingProtocolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "prog"
        self.clock = Clock()
        self.reg = EP.EndpointRegistry(self.root / EP.ENDPOINTS_FILE)
        self.p = EP.Pairing(self.root, self.reg, self.clock)

    def tearDown(self):
        self._tmp.cleanup()

    def test_closed_until_the_owner_opens_it_and_it_closes_by_itself(self):
        with self.assertRaises(EP.PairingError) as cm:
            self.p.request("tvos", "TV", "192.0.2.1")
        self.assertEqual(cm.exception.code, "pairing_closed")
        self.p.open()
        self.assertTrue(self.p.window()["open"])
        self.p.request("tvos", "TV", "192.0.2.1")
        self.clock.t += EP.PAIR_WINDOW_S + 1
        self.assertFalse(self.p.window()["open"])
        with self.assertRaises(EP.PairingError):
            self.p.request("tvos", "TV", "192.0.2.1")

    def test_code_pairs_once_key_collected_once_and_never_listed(self):
        self.p.open()
        got = self.p.request("tvos", "Stage <b>TV</b>", "192.0.2.1")
        self.assertRegex(got["code"], r"^\d{6}$")
        win = self.p.window()
        self.assertEqual(win["waiting"][0]["label"], "Stage bTVb")                # cleaned label
        self.assertNotIn(got["code"], json.dumps(win))                            # codes are never listed
        self.assertEqual(self.p.status(got["id"], got["poll"])["state"], "pending")
        self.assertEqual(self.p.status(got["id"], "wrong token")["state"], "unknown")
        self.assertEqual(self.p.approve(got["code"], "stage-tv", "linux-hdmi"), "stage-tv")
        with self.assertRaises(EP.PairingError):
            self.p.approve(got["code"], "stage-tv-2")                             # a code works once
        st = self.p.status(got["id"], got["poll"])
        self.assertEqual((st["state"], st["endpoint"]), ("approved", "stage-tv"))
        self.assertEqual(self.reg.identify(st["key"]), "stage-tv")
        self.assertEqual(self.reg.kind_of("stage-tv"), "linux-hdmi")              # the owner's choice of kind
        self.assertEqual(self.p.status(got["id"], got["poll"])["state"], "unknown")  # collected once
        saved = (self.root / EP.PAIRING_FILE).read_text()
        self.assertNotIn(got["poll"], saved)                                      # only a digest is stored
        self.assertEqual(stat.S_IMODE(os.stat(self.root / EP.PAIRING_FILE).st_mode), 0o600)

    def test_limits_expiry_and_close(self):
        self.p.open()
        for i in range(EP.MAX_PER_ADDRESS):
            self.p.request("tvos", f"tv{i}", "192.0.2.1")
        with self.assertRaises(EP.PairingError) as cm:
            self.p.request("tvos", "tv", "192.0.2.1")
        self.assertEqual(cm.exception.code, "busy")
        self.p.request("tvos", "tv", "192.0.2.2")
        self.p.request("tvos", "tv", "192.0.2.3")
        with self.assertRaises(EP.PairingError):
            self.p.request("tvos", "tv", "192.0.2.4")                             # MAX_PENDING in all
        with self.assertRaises(EP.PairingError):
            self.p.request("toaster", "tv", "192.0.2.5")
        self.assertEqual(self.p.close(), EP.MAX_PENDING)
        self.p.open()
        got = self.p.request("tvos", "tv", "192.0.2.1")
        self.clock.t += EP.PAIR_TTL_S + 1
        with self.assertRaises(EP.PairingError):
            self.p.approve(got["code"], "late-tv")
        self.assertEqual(self.p.status(got["id"], got["poll"])["state"], "unknown")

    def test_an_uncollected_key_expires(self):
        self.p.open()
        got = self.p.request("tvos", "tv", "192.0.2.1")
        self.p.approve(got["code"], "stage-tv")
        self.clock.t += EP.COLLECT_S + 1
        self.assertEqual(self.p.status(got["id"], got["poll"])["state"], "unknown")

    def test_bad_names_and_codes(self):
        self.p.open()
        got = self.p.request("tvos", "tv", "192.0.2.1")
        for code, name in (("12345", "ok-name"), (got["code"], "Bad Name"), (got["code"], "-x")):
            with self.assertRaises(EP.PairingError):
                self.p.approve(code, name)
        self.assertEqual(self.p.status(got["id"], got["poll"])["state"], "pending")


class PairingServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        rt = R.ProgramRuntime(base / "prog", lambda now: Context("public_stage", "stage"))
        rt.load_package(testkit.make_package(base / "pkg"), time.time())
        self.feed = D.StageFeed(rt.state_path, rt.show, lambda now: Context("public_stage", "stage"),
                                panels.PanelRenderer(rt.show().package.root), size=(160, 90))
        self.reg = D.EndpointRegistry(base / D.ENDPOINTS_FILE)
        self.pairing = D.Pairing(base, self.reg)
        self.srv = D.serve(self.feed, "127.0.0.1", 0, self.reg, self.pairing)
        self.port = self.srv.server_address[1]
        self.server = f"http://127.0.0.1:{self.port}"
        self.base = base

    def tearDown(self):
        self.feed.stop()
        self.srv.shutdown()
        self.srv.server_close()
        self._tmp.cleanup()

    def raw(self, method, path, body=b"", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, data

    def test_routes(self):
        status, data = self.raw("POST", "/pair", json.dumps({"kind": "tvos"}).encode())
        self.assertEqual((status, json.loads(data)["error"]), (403, "pairing_closed"))
        self.pairing.open()
        status, data = self.raw("POST", "/pair", json.dumps({"kind": "tvos", "label": "TV"}).encode())
        self.assertEqual(status, 201)
        got = json.loads(data)
        self.assertEqual(got["protocol"], D.PROTOCOL)
        status, data = self.raw("GET", f"/pair/status?id={got['id']}", headers={"X-Pair-Token": got["poll"]})
        self.assertEqual(json.loads(data)["state"], "pending")
        status, data = self.raw("GET", f"/pair/status?id={got['id']}&poll={got['poll']}")   # token in a URL
        self.assertEqual(json.loads(data)["state"], "unknown")
        status, _ = self.raw("POST", "/pair", b"x" * 600, {"Content-Length": "600"})
        self.assertEqual(status, 413)
        status, _ = self.raw("POST", "/pair", b"{}", {"Content-Length": "abc"})
        self.assertEqual(status, 400)
        status, _ = self.raw("POST", "/ack", b"{}", {"Content-Length": "-5"})
        self.assertEqual(status, 400)
        status, data = self.raw("POST", "/pair", b"[1,2]")
        self.assertEqual(status, 400)

    def test_reference_client_pairs(self):
        self.pairing.open()
        shown = []
        result = {}
        out = self.base / "screen.key"
        t = threading.Thread(target=lambda: result.update(name=C.pair(self.server, out, "linux-hdmi", "hdmi",
                                                                      poll_s=0.05, show=shown.append)))
        t.start()
        deadline = time.time() + 5
        while not shown and time.time() < deadline:
            time.sleep(0.02)
        code = shown[0].split(":")[1].split("(")[0].replace(" ", "")
        self.pairing.approve(code, "hdmi-1")
        t.join(10)
        self.assertEqual(result.get("name"), "hdmi-1")
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        self.assertEqual(self.reg.identify(out.read_text().strip()), "hdmi-1")
        with self.assertRaises(C.PairingRefused):                                # never overwrites a key
            C.pair(self.server, out, poll_s=0.05, show=lambda s: None)
        self.pairing.close()
        with self.assertRaises(C.PairingRefused) as cm:
            C.pair(self.server, self.base / "other.key", poll_s=0.05, show=lambda s: None)
        self.assertIn("closed", str(cm.exception))
        self.assertFalse((self.base / "other.key").exists())


if __name__ == "__main__":
    unittest.main()
