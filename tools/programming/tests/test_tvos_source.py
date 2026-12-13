"""The tvOS stage screen's fixed rules, kept in step with the server and the reference client.

The protocol code lives in ``clients/tvos/Box2StageCore`` (Foundation only): the swift-core CI job compiles and
tests it, type-checks the app's model code (``clients/tvos/AppModelCheck``) and runs it against the real server
(``tools/programming/stage_probe_interop.py``). The app itself needs Xcode and has not been built. These checks
run in the Python suite on every push."""
from __future__ import annotations

import plistlib
import re
import unittest
from pathlib import Path

from tools.programming import display_client as C
from tools.programming import display_server as D
from tools.programming import endpoints as EP

TVOS = Path(__file__).resolve().parents[3] / "clients" / "tvos"
ROOT = TVOS / "Box2Stage"
SRC = ROOT / "Box2Stage"
CORE = TVOS / "Box2StageCore" / "Sources" / "Box2StageCore"


def app() -> str:
    return "\n".join(p.read_text() for p in sorted(SRC.glob("*.swift")))


def core() -> str:
    return "\n".join(p.read_text() for p in sorted(CORE.glob("*.swift")))


class TvosSourceTests(unittest.TestCase):
    def test_protocol_version_paths_and_backoff_match_the_server(self):
        s = core()
        self.assertIn(f"public static let version = {D.PROTOCOL}", s)
        self.assertEqual(D.PROTOCOL, C.PROTOCOL)
        backoff = re.search(r"backoff: \[Double\] = \[([^\]]+)\]", s).group(1)
        self.assertEqual([float(x) for x in backoff.split(",")], list(C.BACKOFF))
        self.assertIn('keyHeader = "X-Display-Key"', s)
        self.assertIn('pairTokenHeader = "X-Pair-Token"', s)
        self.assertIn('path: "/pair"', s)
        self.assertIn('q.path = "/pair/status"', s)
        a = app()
        for path in ('"/hello"', '"/events"', '"/ack"'):
            self.assertIn(path, a)

    def test_key_and_pair_token_never_in_a_url_and_no_proxy_or_cache(self):
        everything = app() + core()
        self.assertNotIn("?k=", everything)
        self.assertNotRegex(everything, r'URLQueryItem\(name: "(k|key|poll)"')
        s = core()
        self.assertIn("connectionProxyDictionary = [:]", s)
        self.assertIn("urlCache = nil", s)
        self.assertIn("httpCookieStorage = nil", s)
        self.assertIn("kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly", app())
        self.assertIn("StageSession.make()", (SRC / "StageModel.swift").read_text())

    def test_blanks_on_every_failure_path(self):
        model = (SRC / "StageModel.swift").read_text()
        self.assertGreaterEqual(model.count("blank()"), 8)
        for case in ("catch StageError.refused", "catch StageError.incompatible", "} catch {",
                     "case .blankNoAck:", "case .blankAndAck(let v):"):
            self.assertIn(case, model)
        self.assertIn("timeIntervalSince(lastEvent) > blankAfter", model)
        self.assertIn("StageRules.decide(view, shown: shown)", model)
        self.assertIn("if view.v < shown { return .ignore }", core())
        self.assertNotIn("bytes.lines", model)              # an event ends at an empty line; read bytes
        self.assertIn("parser.feed(byte: b)", model)
        self.assertIn("isIdleTimerDisabled = true", app())

    def test_only_the_picture_is_drawn(self):
        stage = (SRC / "Box2StageApp.swift").read_text()
        stage = stage[stage.index("struct StageView"):]
        self.assertNotIn("Text(", stage)                # no words on the stage screen
        self.assertIn("Image(uiImage: image)", stage)

    def test_pairing_shows_the_code_and_stores_the_key_in_the_keychain(self):
        setup = (SRC / "SetupView.swift").read_text()
        model = (SRC / "PairingModel.swift").read_text()
        self.assertIn("PairingClient(transport: URLSessionTransport(server: server), kind: \"tvos\"", model)
        self.assertIn("ticket.displayCode", model)
        self.assertIn("KeyStore.save($0)", setup)
        self.assertIn("StageRules.serverAddress(address)", setup)
        self.assertIn("tvos", EP.ENDPOINT_KINDS)

    def test_plist_allows_local_network_only(self):
        info = plistlib.loads((SRC / "Info.plist").read_bytes())
        ats = info["NSAppTransportSecurity"]
        self.assertEqual(ats, {"NSAllowsLocalNetworking": True})
        self.assertTrue(info["NSLocalNetworkUsageDescription"])

    def test_no_type_named_view_in_the_module(self):
        self.assertNotRegex(app() + core(), r"\bstruct View\b")

    def test_the_app_uses_the_core_package_and_the_check_covers_the_models(self):
        self.assertIn("path: ../Box2StageCore", (ROOT / "project.yml").read_text())
        check = TVOS / "AppModelCheck" / "Sources" / "Box2StageAppCheck"
        for name in ("StageModel.swift", "PairingModel.swift"):
            link = check / name
            self.assertTrue(link.is_symlink(), name)
            self.assertEqual(link.resolve(), (SRC / name).resolve())


if __name__ == "__main__":
    unittest.main()


class MacBuildTests(unittest.TestCase):
    """The Mac build procedure: the project needs no hand edits, signing stays local, the script fails closed."""

    def test_project_takes_signing_from_an_ignored_local_file(self):
        spec = (ROOT / "project.yml").read_text()
        self.assertNotIn("PRODUCT_BUNDLE_IDENTIFIER", spec, "a bundle id in project.yml means editing it per Mac")
        self.assertNotIn("DEVELOPMENT_TEAM", spec)
        self.assertEqual(len(re.findall(r"(?m)^      (?:Debug|Release): Box2Stage/Local\.xcconfig$", spec)), 2)
        self.assertRegex(spec, r"\n    scheme: \{\}\n", "xcodebuild -scheme needs the generated scheme")
        ignore = (TVOS / ".gitignore").read_text().split()
        for entry in ("Box2Stage/Box2Stage/Local.xcconfig", "Box2Stage/Box2Stage.xcodeproj/", "Box2Stage/build/"):
            self.assertIn(entry, ignore)
        example = (SRC / "Local.xcconfig.example").read_text()
        for key in ("DEVELOPMENT_TEAM", "PRODUCT_BUNDLE_IDENTIFIER", "CODE_SIGN_STYLE"):
            self.assertRegex(example, rf"(?m)^{key} = \S+$")

    def run_script(self, *args):
        import subprocess
        return subprocess.run(["bash", str(ROOT / "mac_build.sh"), *args], capture_output=True, text=True,
                              timeout=30)

    def test_script_refuses_bad_arguments_before_anything_else(self):
        for args in ((), ("project",), ("project", "abc", "com.me.app"), ("project", "ABCDE12345", "nodots"),
                     ("project", "ABCDE12345", "org.example.box2stage"), ("all", "ABCDE12345", "com.yourname.x"),
                     ("unknown",)):
            r = self.run_script(*args)
            self.assertEqual(r.returncode, 2, args)
        self.assertFalse((SRC / "Local.xcconfig").exists(), "a refused run wrote the local file")

    def test_script_needs_macos(self):
        import platform
        if platform.system() == "Darwin":           # pragma: no cover (CI and the Jetson are Linux)
            return
        r = self.run_script("project", "ABCDE12345", "com.someone.box2stage")
        self.assertEqual(r.returncode, 2)
        self.assertIn("needs macOS", r.stderr)
        self.assertFalse((SRC / "Local.xcconfig").exists())

    def test_script_is_strict_and_runbook_matches(self):
        script = (ROOT / "mac_build.sh").read_text()
        self.assertIn("set -euo pipefail", script)
        self.assertIn("CODE_SIGNING_ALLOWED=NO", script)
        self.assertIn("generic/platform=tvOS Simulator", script)
        self.assertIn("swift test --package-path", script)
        runbook = (TVOS.parents[1] / "docs" / "runbooks" / "APPLE_TV_STAGE_SCREEN.md").read_text()
        self.assertIn("./mac_build.sh all", runbook)
        for n in range(1, 15):
            self.assertIn(f"| E{n} |", runbook)
