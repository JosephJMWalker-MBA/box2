"""The tvOS stage-screen source has not been compiled here (no Xcode). These checks keep its fixed protocol
rules in step with the server and the reference client, which CI does run."""
from __future__ import annotations

import plistlib
import re
import unittest
from pathlib import Path

from tools.programming import display_client as C
from tools.programming import display_server as D

ROOT = Path(__file__).resolve().parents[3] / "clients" / "tvos" / "Box2Stage"
SRC = ROOT / "Box2Stage"


def swift() -> str:
    return "\n".join(p.read_text() for p in sorted(SRC.glob("*.swift")))


class TvosSourceTests(unittest.TestCase):
    def test_protocol_version_and_paths_match_the_server(self):
        s = swift()
        self.assertIn(f"static let protocolVersion = {D.PROTOCOL}", s)
        self.assertEqual(D.PROTOCOL, C.PROTOCOL)
        for path in ('"/hello"', '"/events"', '"/ack"', '"/p/"', '".jpg"'):
            self.assertIn(path, s)
        self.assertIn('"X-Display-Key"', s)
        backoff = re.search(r"backoff: \[Double\] = \[([^\]]+)\]", s).group(1)
        self.assertEqual([float(x) for x in backoff.split(",")], list(C.BACKOFF))

    def test_key_never_in_a_url_and_no_proxy_or_cache(self):
        s = swift()
        self.assertNotIn("?k=", s)
        self.assertNotRegex(s, r"URLQueryItem\(name: \"k\"")
        self.assertIn("connectionProxyDictionary = [:]", s)
        self.assertIn("urlCache = nil", s)
        self.assertIn("kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly", s)

    def test_blanks_on_every_failure_path(self):
        s = swift()
        model = (SRC / "StageModel.swift").read_text()
        self.assertGreaterEqual(model.count("blank()"), 8)
        for case in ("catch StageError.refused", "catch StageError.incompatible", "} catch {"):
            self.assertIn(case, model)
        self.assertIn("timeIntervalSince(lastEvent) > blankAfter", model)
        self.assertIn("if view.v < shown { return }", model)
        self.assertNotIn("bytes.lines", model)              # an event ends at an empty line; read bytes
        self.assertIn("isIdleTimerDisabled = true", s)

    def test_only_the_picture_is_drawn(self):
        app = (SRC / "Box2StageApp.swift").read_text()
        stage = app[app.index("struct StageView"):]
        self.assertNotIn("Text(", stage)                # no words on the stage screen
        self.assertIn("Image(uiImage: image)", stage)

    def test_plist_allows_local_network_only(self):
        info = plistlib.loads((SRC / "Info.plist").read_bytes())
        ats = info["NSAppTransportSecurity"]
        self.assertEqual(ats, {"NSAllowsLocalNetworking": True})
        self.assertTrue(info["NSLocalNetworkUsageDescription"])

    def test_no_type_named_view_in_the_module(self):
        self.assertNotRegex(swift(), r"\bstruct View\b")


if __name__ == "__main__":
    unittest.main()
