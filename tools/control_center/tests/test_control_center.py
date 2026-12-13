"""The Control Center end to end, against byte-identical copies of the installed ab97b31 and c74ccbb folders.

Each server runs in its own process with a test password. Nothing here touches a camera, an encoder, the NVR or
the network beyond 127.0.0.1: the installed commands only write the fixture's state files, as they would on the
Jetson with the broadcast service stopped.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from tools.control_center.tests.fixture import REPO, Client, Server, build_installed
from tools.programming import endpoints as EP
from tools.programming import testkit as TKIT

SECRETS = {
    "stream_key": "live_000000000000fixturekey",
    "nvr_password": "fixture-nvr-pass-7731",
    "nvr_ip": "192.0.2.55",
}
PAGES = ("/", "/broadcast", "/camera", "/audio", "/control", "/ticker", "/packages", "/schedule", "/sessions",
         "/exports", "/screens", "/system", "/clips")


def write_status(state: Path, **extra) -> None:
    status = {"state": "live", "since": "2026-12-13 15:00:00", "restarts": 0, "nvr_ip": SECRETS["nvr_ip"],
              "last_error": f"rtmp://live.twitch.tv/app/{SECRETS['stream_key']} reconnect", "fps": 10.0,
              "bitrate": "2500kbits/s", "mode": "standby", "view": "standby", "operating_mode": "standby",
              "mic_dbfs": -42.0, "mic_gated": True, "mic_authority": "standby", "mic_source_id": "usb-fixture-mic",
              "music_mode": "auto", "music_playing": True, "music_track": "Fixture Track", "captions_enabled": True,
              "last_caption": "a private line from the room", "updated": time.time()}
    status.update(extra)
    (state / "status.json").write_text(json.dumps(status))


class Base(unittest.TestCase):
    rev = "ab97b31"
    extra: tuple = ()

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="cc-test-"))
        cls.code = build_installed(cls.rev, cls.tmp / "box2-stream")
        cfg = json.loads((cls.code / "config.json").read_text()) if (cls.code / "config.json").exists() else {}
        cfg.update({"stream_key": SECRETS["stream_key"], "nvr_password": SECRETS["nvr_password"],
                    "nvr_ip": SECRETS["nvr_ip"]})
        (cls.code / "config.json").write_text(json.dumps(cfg))
        cls.root = cls.tmp / "box2-programming"
        cls.home = cls.tmp / "home"
        cls.home.mkdir()
        cls.server = Server(cls.code, cls.root, cls.home, cls.extra)
        cls.c = Client(cls.server.port)
        assert cls.c.login() == 303

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def state(self) -> dict:
        try:
            return json.loads((self.code / "state.json").read_text())
        except OSError:
            return {}

    def audit(self) -> list:
        try:
            lines = (self.code / "audit.jsonl").read_text().splitlines()
        except OSError:
            return []
        return [json.loads(x) for x in lines if x.strip()]

    def flashes(self, path: str) -> str:
        return self.c.page(path).decode()


class SignInTests(unittest.TestCase):
    """A server of its own: the sign-in limiter locks the test address."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="cc-signin-"))
        cls.code = build_installed("ab97b31", cls.tmp / "box2-stream")
        cls.server = Server(cls.code, cls.tmp / "root", cls.tmp, ("--upload-max-mb", "1"))

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_1_every_page_needs_sign_in(self):
        c = Client(self.server.port)
        for path in PAGES + ("/sessions/x",):
            status, headers, _ = c.request("GET", path)
            self.assertEqual(status, 303, path)
            self.assertEqual(headers["location"], "/login")
        status, _, body = c.request("GET", "/api/live")
        self.assertEqual(status, 401)
        for path in ("/act/music.on", "/action/private", "/screens/open", "/ticker/apply", "/packages/load"):
            status, _, _ = c.request("POST", path, form={"csrf": "x"})
            self.assertEqual(status, 401, path)
        status, _, _ = c.request("PUT", "/upload?name=x", body=b"PK", headers={"Content-Type": "application/zip"})
        self.assertEqual(status, 401)
        self.assertFalse((self.code / "state.json").exists())

    def test_2_wrong_host_and_stale_sign_in_page(self):
        c = Client(self.server.port)
        status, _, _ = c.request("GET", "/login", headers={"Host": "evil.example:80"})
        self.assertEqual(status, 400)
        status, _, _ = c.request("POST", "/login", form={"login_csrf": "made-up", "password": "x"})
        self.assertEqual(status, 403)

    def test_3_upload_over_the_limit(self):
        c = Client(self.server.port)
        self.assertEqual(c.login(), 303)
        c.page("/packages")
        status, _, body = c.request("PUT", "/upload?name=big", body=b"\0" * (2 << 20),
                                    headers={"Content-Type": "application/zip", "X-CSRF-Token": c.csrf})
        self.assertEqual(status, 413)
        self.assertFalse((self.tmp / "root" / "incoming" / "big").exists())

    def test_4_repeated_wrong_passwords_lock_the_address(self):
        c = Client(self.server.port)
        codes = [c.login("wrong") for _ in range(8)]
        self.assertIn(401, codes)
        self.assertEqual(codes[-1], 429)
        self.assertEqual(c.login(), 429)               # even the right password waits
        events = [json.loads(x)["event"] for x in (self.code / "audit.jsonl").read_text().splitlines()]
        self.assertIn("control_center_login_failed", events)
        self.assertIn("control_center_login_locked", events)


class PageTests(Base):
    def test_every_page_renders_without_errors_or_secrets(self):
        write_status(self.code)
        for path in PAGES:
            with self.subTest(path=path):
                page = self.c.page(path).decode()
                self.assertIn("<nav", page)
                self.assertNotIn("Traceback", page)
                for secret in SECRETS.values():
                    self.assertNotIn(secret, page, f"{path} shows a secret")
                self.assertNotIn("a private line from the room", page)
        for api in ("/api/live", "/api/status"):
            status, _, body = self.c.request("GET", api)
            self.assertEqual(status, 200)
            for secret in SECRETS.values():
                self.assertNotIn(secret, body.decode(), api)
            self.assertNotIn("a private line from the room", body.decode())

    def test_live_snapshot_reports_fresh_and_stale(self):
        write_status(self.code)
        time.sleep(1.1)
        snap = self.c.live()
        self.assertTrue(snap["stream"]["fresh"])
        self.assertEqual(snap["stream"]["health_class"], "ok")
        self.assertEqual(snap["stream"]["music_text"], "auto: Fixture Track")
        self.assertEqual(snap["meta"]["revision"], "ab97b31 (test fixture)")
        old = time.time() - 120
        os.utime(self.code / "status.json", (old, old))
        time.sleep(1.1)
        snap = self.c.live()
        self.assertFalse(snap["stream"]["fresh"])
        self.assertEqual(snap["stream"]["health_class"], "bad")
        self.assertEqual(snap["stream"]["music_text"], "unknown")

    def test_static_files_and_path_tricks(self):
        for name in ("cc.css", "cc.js", "installed/console.js"):
            status, _, _ = self.c.request("GET", f"/static/{name}")
            self.assertEqual(status, 200, name)
        for path in ("/static/../app.py", "/static/%2e%2e/app.py", "/static/installed/../../config.json",
                     "/../config.json"):
            status, _, body = self.c.request("GET", path)
            self.assertIn(status, (400, 404), path)
            self.assertNotIn(SECRETS["stream_key"].encode(), body)

    def test_installed_capabilities_are_shown_as_they_are(self):
        page = self.c.page("/system").decode()
        self.assertIn("ab97b31 (test fixture)", page)
        self.assertIn("show-start (method): not in this version", page)
        overview = self.c.page("/broadcast").decode()
        self.assertNotIn("START SHOW", overview)


class CommandTests(Base):
    def test_music_controls_write_state_and_ask_for_confirmation(self):
        self.c.page("/audio")
        status, reply = self.c.act("/act/music.off")
        self.assertEqual(status, 200, reply)
        self.assertTrue(reply["ok"])
        self.assertEqual(self.state()["music"]["mode"], "off")
        self.assertEqual(reply["expect"]["field"], "stream.music_mode")
        self.assertEqual(reply["expect"]["equals"], "off")
        status, reply = self.c.act("/act/music.volume", value="35")
        self.assertTrue(reply["ok"], reply)
        self.assertAlmostEqual(self.state()["music"]["idle_volume"], 0.35)
        self.assertIn("does not report it back", reply["message"])
        status, reply = self.c.act("/act/music.onstage-mode", mode="bed")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(self.state()["music"]["onstage_mode"], "bed")

    def test_refusals_change_nothing_and_are_audited(self):
        self.c.page("/audio")
        before = (self.code / "state.json").read_bytes() if (self.code / "state.json").exists() else b""
        for path, form in (("/act/music.volume", {"value": "155"}), ("/act/music.source", {"source": "spotify"}),
                           ("/act/nvr.ack", {}), ("/act/clip.minutes", {"minutes": "0"}),
                           ("/act/nope", {})):
            status, reply = self.c.act(path, **form)
            self.assertEqual(status, 409, path)
            self.assertFalse(reply["ok"])
        after = (self.code / "state.json").read_bytes() if (self.code / "state.json").exists() else b""
        self.assertEqual(before, after)
        refused = [e for e in self.audit() if e["event"] == "control_center_command" and e.get("refused")]
        self.assertGreaterEqual(len(refused), 5)
        self.assertTrue(all(e["origin"] == "control_center" for e in refused))

    def test_camera_select_and_nvr_acknowledgement(self):
        self.c.page("/camera")
        status, reply = self.c.act("/act/camera.select", rule="left")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(self.state()["subject_select"]["rule"], "left")
        status, reply = self.c.act("/act/nvr.ack", confirm="yes")
        self.assertTrue(reply["ok"], reply)
        self.assertIn("nvr_ack_epoch", self.state())

    def test_old_ticker_line_removal_checks_the_line(self):
        from tools.control_center.actions import joke_digest

        def jokes():
            return json.loads((self.code / "jokes.json").read_text())["jokes"]
        before = jokes()
        self.assertIn("Remove", self.c.page("/ticker").decode())
        status, reply = self.c.act("/act/ticker.joke-remove", n="1", digest=joke_digest("not the line"))
        self.assertEqual(status, 409)
        self.assertEqual(jokes(), before)
        status, reply = self.c.act("/act/ticker.joke-remove", n="1", digest=joke_digest(before[0].strip()))
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(jokes(), before[1:])

    def test_theme(self):
        self.c.page("/ticker")
        status, reply = self.c.act("/act/ticker.theme", theme="classic")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(json.loads((self.code / "ticker.json").read_text()).get("seasonal_theme"), "classic")

    def test_flash_and_redirect_without_javascript(self):
        self.c.page("/audio")
        status, headers, _ = self.c.post("/act/music.auto")
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/audio")
        self.assertIn("Music automatic", self.c.page("/audio").decode())
        status, headers, _ = self.c.post("/act/music.auto", back="https://evil.example/")
        self.assertEqual(headers["location"], "/audio")

    def test_csrf_and_origin(self):
        self.c.page("/audio")
        status, _, _ = self.c.request("POST", "/act/music.on", form={"csrf": "wrong"})
        self.assertEqual(status, 403)
        status, _, _ = self.c.request("POST", "/act/music.on", form={"csrf": self.c.csrf},
                                      headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.c.request("PUT", "/act/music.on", body=b"", headers={"X-CSRF-Token": self.c.csrf})
        self.assertEqual(status, 405)
        status, _, _ = self.c.request("DELETE", "/")
        self.assertEqual(status, 405)
        status, _, _ = self.c.request("POST", "/act/music.on", body=b"x" * 70000,
                                      headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 413)

    def test_director_console_actions_keep_their_own_rules(self):
        self.c.page("/broadcast")
        status, reply = self.c.act("/action/stage")                      # no public confirmation ticked
        self.assertEqual(status, 409)
        self.assertIn("confirmation", reply["message"])
        status, reply = self.c.act("/action/private")
        self.assertTrue(reply["ok"], reply)
        events = [e for e in self.audit() if e["event"] == "control_center_console"]
        self.assertTrue(any(e["action"] == "/action/private" for e in events))
        status, headers, _ = self.c.post("/action/standby")
        self.assertEqual(headers["location"], "/broadcast")

    def test_audit_records_the_exact_command(self):
        self.c.page("/audio")
        self.c.act("/act/captions.off")
        last = [e for e in self.audit() if e["event"] == "control_center_command"][-1]
        self.assertEqual(last["argv"], ["captions", "off"])
        self.assertEqual(last["origin"], "control_center")


class ProgrammingTests(Base):
    def test_ticker_lines_apply_and_restore(self):
        self.c.page("/ticker")
        status, headers, _ = self.c.post("/ticker/add", kind="evergreen", text="Box2 comedy nightly at nine",
                                         back="/ticker")
        self.assertEqual(status, 303)
        self.assertIn("Nothing is on air until you press Apply", self.c.page("/ticker").decode())
        before = (self.code / "ticker.json").read_text()
        self.c.post("/ticker/apply", confirm="yes")
        after = json.loads((self.code / "ticker.json").read_text())
        self.assertIn("BOX2 COMEDY NIGHTLY AT NINE", json.dumps(after).upper())
        self.c.post("/ticker/restore")
        self.assertEqual(json.loads((self.code / "ticker.json").read_text()), json.loads(before))
        events = [e for e in self.audit() if e["event"] == "control_center_programming"]
        self.assertEqual([e["action"] for e in events][-3:], ["/ticker/add", "/ticker/apply", "/ticker/restore"])

    def _zip(self, folder: Path, top: str = "week") -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(folder.rglob("*")):
                if p.is_file():
                    z.write(p, f"{top}/{p.relative_to(folder)}")
            z.writestr("__MACOSX/._junk", "x")
        return buf.getvalue()

    def _put(self, name: str, data: bytes, **headers):
        h = {"Content-Type": "application/zip", "X-CSRF-Token": self.c.csrf}
        h.update(headers)
        return self.c.request("PUT", f"/upload?name={name}", body=data, headers=h)

    def test_upload_check_and_load_keep_picture_this_concealed(self):
        pkg = TKIT.make_package(self.tmp / "pkg-src")
        manifest = json.loads((pkg / "PACKAGE.json").read_text())
        blind = [s for s in manifest["segments"] if s.get("concealed")][0]
        hidden = {it["visual"]["sha256"] for it in blind["items"]} | {it["visual"]["file"] for it in blind["items"]}
        self.c.page("/packages")
        status, _, body = self._put("friday-test", self._zip(pkg))
        self.assertEqual(status, 200, body)
        reply = json.loads(body)
        self.assertTrue(reply["ok"])
        for h in hidden:
            self.assertNotIn(h, reply["message"])
        self.assertTrue((self.root / "incoming" / "friday-test" / "PACKAGE.json").is_file())
        self.assertFalse((self.root / "incoming" / "friday-test" / "__MACOSX").exists())
        self.c.post("/packages/check", name="friday-test", back="/packages")
        self.assertIn("READY", self.c.page("/packages").decode())
        self.c.post("/packages/load", name="friday-test", back="/packages")
        pages = "".join(self.c.page(p).decode() for p in PAGES)
        for h in hidden:
            self.assertNotIn(h, pages)
        self.assertEqual(sorted(p.name for p in (self.root / "incoming").iterdir()), ["friday-test"])

    def test_upload_refusals(self):
        pkg = TKIT.make_package(self.tmp / "pkg-src2")
        good = self._zip(pkg)
        self.c.page("/packages")
        status, _, _ = self._put("friday-x", good, **{"X-CSRF-Token": "wrong"})
        self.assertEqual(status, 403)
        status, _, _ = self._put("friday-x", good, Origin="http://evil.example")
        self.assertEqual(status, 403)
        status, _, _ = self._put("Bad%20Name", good)
        self.assertEqual(status, 400)
        status, _, _ = self._put("friday-x", good, **{"Content-Type": "text/html"})
        self.assertEqual(status, 415)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("PACKAGE.json", "{}")
            z.writestr("../escape.json", "{}")
        status, _, body = self._put("friday-y", buf.getvalue())
        self.assertEqual(status, 409)
        self.assertIn("Upload refused", json.loads(body)["message"])
        status, _, _ = self._put("friday-z", b"not a zip at all")
        self.assertEqual(status, 409)
        names = sorted(p.name for p in (self.root / "incoming").iterdir()) if (self.root / "incoming").exists() else []
        self.assertNotIn("friday-x", names)
        self.assertNotIn("friday-y", names)
        self.assertNotIn("friday-z", names)
        self.assertFalse(any(n.startswith(".") for n in names), names)
        self.assertFalse((self.tmp / "escape.json").exists())
        self.assertFalse((self.root / "escape.json").exists())


class ScreenTests(Base):
    def test_pairing_flow(self):
        page = self.c.page("/screens").decode()
        self.assertIn("Pairing is closed", page)
        pairing = EP.Pairing(self.root, EP.EndpointRegistry(self.root / EP.ENDPOINTS_FILE))
        with self.assertRaises(EP.PairingError):
            pairing.request("tvos", "Stage TV", "192.0.2.10")
        self.c.post("/screens/open")
        req = pairing.request("tvos", "Stage TV", "192.0.2.10")
        page = self.c.page("/screens").decode()
        self.assertIn("1 screen(s) waiting", page)
        self.assertNotIn(req["code"], page)                    # codes are read on the screen, never listed
        wrong = f"{(int(req['code']) + 1) % 10 ** 6:06d}"
        status, reply = self.c.act("/screens/approve", code=wrong, name="stage-tv", kind="tvos")
        self.assertEqual(status, 409)
        self.assertEqual(pairing.status(req["id"], req["poll"])["state"], "pending")
        status, reply = self.c.act("/screens/approve", code=req["code"], name="stage-tv", kind="tvos")
        self.assertTrue(reply["ok"], reply)
        got = pairing.status(req["id"], req["poll"])
        self.assertEqual(got["state"], "approved")
        self.assertTrue(got["key"])
        self.assertEqual(pairing.status(req["id"], req["poll"])["state"], "unknown")      # once only
        reg = EP.EndpointRegistry(self.root / EP.ENDPOINTS_FILE)
        self.assertEqual(reg.identify(got["key"]), "stage-tv")
        page = self.c.page("/screens").decode()
        self.assertIn("stage-tv", page)
        self.assertNotIn(got["key"], page)
        status, reply = self.c.act("/screens/revoke", name="stage-tv")
        self.assertTrue(reply["ok"])
        self.assertIsNone(EP.EndpointRegistry(self.root / EP.ENDPOINTS_FILE).identify(got["key"]))
        self.c.post("/screens/close")
        with self.assertRaises(EP.PairingError):
            pairing.request("tvos", "Stage TV", "192.0.2.10")

    def test_manual_key_is_shown_once(self):
        self.c.page("/screens")
        status, _, body = self.c.post("/screens/add", name="hdmi-1", kind="linux-hdmi")
        self.assertEqual(status, 200)
        key = re.search(rb"<code class='key'>([^<]+)</code>", body).group(1).decode()
        self.assertEqual(EP.EndpointRegistry(self.root / EP.ENDPOINTS_FILE).identify(key), "hdmi-1")
        self.assertNotIn(key, self.c.page("/screens").decode())
        self.assertNotIn(key, (self.code / "audit.jsonl").read_text())


class ShowStartTests(Base):
    rev = "c74ccbb"

    def test_show_card_appears_with_the_show_start_fix(self):
        page = self.c.page("/system").decode()
        self.assertIn("show-start (method): yes", page)
        self.assertIn("show-verdict", self.c.page("/broadcast").decode())


class CommandLineTests(unittest.TestCase):
    def run_cc(self, *args):
        env = dict(os.environ, PYTHONPATH=str(REPO))
        env.pop("BOX2_HOME", None)
        return subprocess.run([sys.executable, "-m", "tools.control_center", *args], cwd=REPO, env=env,
                              capture_output=True, text=True, timeout=120)

    def test_check_and_refusals(self):
        tmp = Path(tempfile.mkdtemp(prefix="cc-cli-"))
        try:
            r = self.run_cc("check", "--code", str(tmp))
            self.assertEqual(r.returncode, 2)
            self.assertIn("not an installed Box2 folder", r.stderr)
            code = build_installed("ab97b31", tmp / "box2-stream")
            r = self.run_cc("check", "--code", str(code))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertRegex(r.stdout, r"music\s+command\s+yes")
            self.assertRegex(r.stdout, r"show-start\s+method\s+not in this version")
            for extra in (("--bind", "0.0.0.0"), ("--bind", "0.0.0.0", "--allow-lan")):
                r = self.run_cc("serve", "--code", str(code), "--root", str(tmp / "root"), "--port", "0", *extra)
                self.assertEqual(r.returncode, 2, (extra, r.stdout, r.stderr))
            (code / "console_auth.json").unlink()
            r = self.run_cc("serve", "--code", str(code), "--root", str(tmp / "root"), "--port", "0")
            self.assertEqual(r.returncode, 2)
            self.assertIn("no owner password", r.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
