"""M5c: the Director Console over real HTTP on a loopback port.

Checks sign-in, sessions, CSRF and origin checks, rate limiting, Host validation, security headers,
escaping, media byte ranges, downloads and that every control goes through the shared command layer.
"""
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse
from unittest import mock
import zipfile

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_console  # noqa: E402
import box2_control  # noqa: E402
import box2_sessions as bs  # noqa: E402

PASSWORD = "correct horse battery"


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


class ConsoleTestBase(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="auto")
        box2_console.set_password(self.home.paths.console_secret, PASSWORD)
        self.clock = Clock()
        self.launched = []
        self.app = box2_console.ConsoleApp(self.home.paths, clock=self.clock, control_wait_s=0.2,
                                           transcribe_launcher=self.launched.append)
        self.srv = box2_console.make_server(self.app, "127.0.0.1", 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.cookie = None
        self.csrf = None

    def request(self, method, path, body=None, headers=None, host=None, cookie=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        if cookie and self.cookie:
            h["Cookie"] = self.cookie
        if isinstance(body, dict):
            body = urllib.parse.urlencode(body)
            h["Content-Type"] = "application/x-www-form-urlencoded"
        h.update(headers or {})
        conn.request(method, path, body=body, headers=h)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def login(self, password=PASSWORD, client_cookie=True):
        resp, page = self.request("GET", "/login", cookie=False)
        nonce_cookie = resp.getheader("Set-Cookie").split(";")[0]
        nonce = re.search(rb'name="login_csrf" value="([^"]+)"', page).group(1).decode()
        resp, page = self.request("POST", "/login", {"password": password, "login_csrf": nonce},
                                  headers={"Cookie": nonce_cookie, "Origin": f"http://127.0.0.1:{self.port}"},
                                  cookie=False)
        if resp.status == 303:
            cookies = [v for k, v in resp.getheaders() if k.lower() == "set-cookie"]
            self.cookie = [c for c in cookies if c.startswith("box2_console=")][0].split(";")[0]
            _, home = self.request("GET", "/")
            self.csrf = re.search(rb'name="csrf" content="([^"]+)"', home).group(1).decode()
        return resp, page

    def post(self, path, fields=None, csrf=True, origin=True, accept_json=False):
        fields = dict(fields or {})
        if csrf:
            fields["csrf"] = self.csrf
        headers = {}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        if accept_json:
            headers["Accept"] = "application/json"
        return self.request("POST", path, fields, headers=headers)


class AuthTests(ConsoleTestBase):
    def test_everything_needs_a_signed_in_owner(self):
        for path in ("/", "/sessions", "/api/status", "/media/20261205-210000-pr-abcd/0",
                     "/sessions/20261205-210000-pr-abcd/export.zip"):
            with self.subTest(path=path):
                resp, _ = self.request("GET", path)
                self.assertIn(resp.status, (303, 401))
                if resp.status == 303:
                    self.assertEqual(resp.getheader("Location"), "/login")
        resp, _ = self.request("POST", "/action/stage", {"confirm_public": "yes"})
        self.assertEqual(resp.status, 401)
        self.assertNotIn("stage", json.dumps(self.home.state()))

    def test_login_sets_a_hardened_cookie_and_wrong_passwords_lock_out(self):
        for _ in range(5):
            resp, body = self.login("wrong password!")
            self.assertEqual(resp.status, 401)
            self.assertIn(b"Wrong password", body)
        resp, body = self.login(PASSWORD)
        self.assertEqual(resp.status, 429, "locked even with the right password")
        self.assertTrue(int(resp.getheader("Retry-After")) > 0)
        self.clock.t += 15 * 60 + 1
        resp, _ = self.login(PASSWORD)
        self.assertEqual(resp.status, 303)
        cookie = [v for k, v in resp.getheaders() if k.lower() == "set-cookie" and v.startswith("box2_console=")][0]
        for flag in ("HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, cookie)
        self.assertGreaterEqual(len(cookie.split(";")[0].split("=", 1)[1]), 40)
        events = [a["event"] for a in self.home.audit_events()]
        self.assertEqual(events.count("console_login_failed"), 5)
        self.assertIn("console_login_locked", events)
        self.assertIn("console_login", events)
        self.assertNotIn(PASSWORD, self.home.paths.audit.read_text())

    def test_login_form_needs_its_own_token(self):
        resp, _ = self.request("POST", "/login", {"password": PASSWORD, "login_csrf": "forged"},
                               headers={"Cookie": "box2_login=other"}, cookie=False)
        self.assertEqual(resp.status, 403)

    def test_idle_and_absolute_expiry_and_password_change(self):
        self.login()
        self.assertEqual(self.request("GET", "/")[0].status, 200)
        self.clock.t += 29 * 60
        self.assertEqual(self.request("GET", "/")[0].status, 200)
        self.clock.t += 31 * 60
        self.assertEqual(self.request("GET", "/")[0].status, 303, "idle 31 minutes")
        self.login()
        for _ in range(25):
            self.clock.t += 29 * 60
            self.request("GET", "/api/status")
        self.assertEqual(self.request("GET", "/")[0].status, 303, "12 hours absolute")
        self.login()
        time.sleep(0.02)
        box2_console.set_password(self.home.paths.console_secret, "another long password")
        self.assertEqual(self.request("GET", "/")[0].status, 303, "a new password signs everyone out")

    def test_logout(self):
        self.login()
        resp, _ = self.post("/logout")
        self.assertEqual(resp.status, 303)
        self.assertEqual(self.request("GET", "/")[0].status, 303)

    def test_password_rules_and_file_mode(self):
        with self.assertRaises(box2_control.CommandError):
            box2_console.set_password(self.home.paths.console_secret, "short")
        rec = json.loads(self.home.paths.console_secret.read_text())
        self.assertEqual(rec["scheme"], "scrypt")
        self.assertNotIn(PASSWORD, self.home.paths.console_secret.read_text())
        self.assertEqual(oct(self.home.paths.console_secret.stat().st_mode & 0o777), "0o600")
        out = subprocess.run([sys.executable, str(sup.JETSON / "box2_stream.py"), "console-password", "--stdin"],
                             input="a fresh long password\n", capture_output=True, text=True, timeout=60,
                             env={"BOX2_HOME": str(self.home.paths.home), "PATH": "/usr/bin:/bin"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(box2_console.PasswordFile(self.home.paths.console_secret).verify("a fresh long password"))


class RequestHygieneTests(ConsoleTestBase):
    def test_security_headers_on_every_response(self):
        self.login()
        for path in ("/", "/login", "/static/console.css", "/nope"):
            resp, _ = self.request("GET", path)
            with self.subTest(path=path):
                csp = resp.getheader("Content-Security-Policy")
                self.assertIn("script-src 'self'", csp)
                self.assertNotIn("unsafe-inline", csp)
                self.assertIn("frame-ancestors 'none'", csp)
                self.assertEqual(resp.getheader("X-Frame-Options"), "DENY")
                self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
                self.assertEqual(resp.getheader("Cache-Control"), "no-store")
                self.assertEqual(resp.getheader("Server"), "BOX2Console")
        _, page = self.request("GET", "/")
        self.assertNotRegex(page, rb"<script>|<script [^>]*>[^<]|\son[a-z]+=", "no inline script or handlers")

    def test_foreign_host_names_are_refused(self):
        self.login()
        resp, _ = self.request("GET", "/", host="attacker.example")
        self.assertEqual(resp.status, 400)
        self.assertEqual(self.request("GET", "/", host=f"localhost:{self.port}")[0].status, 200)

    def test_csrf_and_origin(self):
        self.login()
        resp, _ = self.post("/action/private", csrf=False)
        self.assertEqual(resp.status, 403)
        resp, _ = self.request("POST", "/action/private", {"csrf": self.csrf},
                               headers={"Origin": "http://evil.example"})
        self.assertEqual(resp.status, 403)
        self.assertNotEqual(self.home.decision().mode.value, "private")
        resp, _ = self.post("/action/private")
        self.assertEqual(resp.status, 303)
        self.assertEqual(self.home.decision().mode.value, "private")
        audit = [a for a in self.home.audit_events() if a["event"] == "operator_command"][-1]
        self.assertEqual((audit["command"], audit["origin"], audit["operator"]), ("private", "console", "owner"))

    def test_limits_and_paths(self):
        self.login()
        resp, _ = self.request("POST", "/action/private", "x=" + "a" * 40000,
                               headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(resp.status, 413)
        for path in ("/static/../box2_console.py", "/static/console.css.bak", "/media/..%2f..%2fetc/0",
                     "/sessions/../config.json", "/media/20261205-210000-pr-abcd/99"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path)[0].status, 404)
        self.assertEqual(self.request("PUT", "/")[0].status, 405)

    def test_startup_rules(self):
        s = box2_console.ConsoleSettings()
        self.assertIsNone(s.startup_problem())
        s.bind = "0.0.0.0"
        self.assertIn("TLS", s.startup_problem())
        s.allow_insecure_lan = True
        self.assertIsNone(s.startup_problem())
        s.tls_cert, s.tls_key = "/nonexistent.pem", "/nonexistent.key"
        self.assertIn("readable", s.startup_problem())
        self.home.paths.console_secret.unlink()
        out = subprocess.run([sys.executable, str(sup.JETSON / "box2_stream.py"), "console", "--port", "0"],
                             capture_output=True, text=True, timeout=60,
                             env={"BOX2_HOME": str(self.home.paths.home), "PATH": "/usr/bin:/bin"})
        self.assertEqual(out.returncode, 2)
        self.assertIn("console-password", out.stderr)


class TlsTests(unittest.TestCase):
    def test_tls_sets_secure_cookie_and_hsts(self):
        import ssl
        home = sup.Home(sup.tmpdir(self))
        cert, key = home.root / "cert.pem", home.root / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost",
                        "-days", "1", "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True,
                       timeout=60)
        settings = box2_console.ConsoleSettings(bind="0.0.0.0", tls_cert=str(cert), tls_key=str(key))
        self.assertIsNone(settings.startup_problem())
        box2_console.set_password(home.paths.console_secret, PASSWORD)
        app = box2_console.ConsoleApp(home.paths, settings)
        srv = box2_console.make_server(app, "127.0.0.1", 0)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        conn = http.client.HTTPSConnection("127.0.0.1", srv.server_address[1], context=ctx, timeout=20)
        conn.request("GET", "/login")
        resp = conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 200)
        self.assertIn("Secure", resp.getheader("Set-Cookie"))
        self.assertIn("max-age", resp.getheader("Strict-Transport-Security"))
        conn.close()


class InstallTests(unittest.TestCase):
    def test_installer_never_enables_or_starts_the_console(self):
        text = (sup.JETSON / "install_service.sh").read_text()
        for line in text.splitlines():
            if "systemctl" in line or "UNIT_DIR}/" in line:
                self.assertNotIn("box2-console", line, line)


class ControlTests(ConsoleTestBase):
    def test_dashboard_shows_private_rehearsal_status_and_timers(self):
        self.login()
        resp, _ = self.post("/action/rehearse-private", {"minutes": "20", "title": "<b>tag</b> work"})
        self.assertEqual(resp.status, 303)
        _, page = self.request("GET", "/")
        self.assertIn(b"Private rehearsal", page)
        self.assertIn(b"house programming only", page)
        self.assertIn(b"NOT recording", page)
        self.assertIn(b"&lt;b&gt;tag&lt;/b&gt; work", page, "titles are escaped")
        self.assertNotIn(b"<b>tag</b>", page)
        self.assertIn(b'id="remaining"', page)
        _, status = self.request("GET", "/api/status")
        st = json.loads(status)
        self.assertEqual((st["mode"], st["air_class"], st["public"]), ("private_rehearsal", "private", False))
        self.assertGreater(st["session"]["remaining_s"], 19 * 60)
        resp, body = self.post("/action/finish", {"then": "auto"}, accept_json=True)
        self.assertEqual(resp.status, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertNotIn("private_rehearsal", self.home.state())
        self.assertEqual(self.home.state()["view"], "auto")

    def test_refusals_are_shown_not_applied(self):
        self.login()
        self.post("/action/rehearse-private", {"minutes": "20"})
        resp, body = self.post("/action/rehearse-private", {"minutes": "20"}, accept_json=True)
        self.assertEqual(resp.status, 409)
        self.assertIn("already active", json.loads(body)["message"])
        self.post("/action/cancel")
        resp, _ = self.post("/action/rehearse-private", {"minutes": "999"})
        _, page = self.request("GET", "/")
        self.assertIn(b"Choose 1 to 240", page)

    def test_going_public_needs_explicit_confirmation(self):
        self.login()
        # A refusal changes nothing. (Inside 21:00-02:00 the auto schedule is already public, so the check is
        # "unchanged", not "not public": the test once failed when run at night.)
        before = (self.home.state(), self.home.decision().mode.value)
        for action in ("stage", "rehearse-public", "on"):
            with self.subTest(action=action):
                resp, body = self.post(f"/action/{action}", accept_json=True)
                self.assertEqual(resp.status, 409)
                self.assertIn("confirmation", json.loads(body)["message"])
        self.assertEqual((self.home.state(), self.home.decision().mode.value), before)
        self.assertNotIn(self.home.state().get("view"), ("stage", "rehearse"))
        self.post("/action/stage", {"confirm_public": "yes"})
        self.assertEqual(self.home.decision().mode.value, "public_stage")
        _, page = self.request("GET", "/")
        self.assertIn(b"ON AIR: stage camera and microphone (PUBLIC)", page)
        self.post("/action/restore-standby")
        self.assertEqual(self.home.decision().mode.value, "standby")


class SessionPageTests(ConsoleTestBase):
    def setUp(self):
        super().setUp()
        store = self.app.store
        clip = sup.make_media(self.home.root / "c.mp4", seconds=2)
        s = store.create_session(bs.KIND_PRIVATE_REHEARSAL, title="closer <i>v2</i>")
        store.mark_recording(s["id"])
        for seq in (0, 1):
            shutil.copyfile(clip, store.media_dir(s) / f"seg-{seq:05d}.mp4")
            store.add_segment(s["id"], seq, f"seg-{seq:05d}.mp4", seq * 2.0, 2.0)
        run = store.start_asr_run(s["id"], "fake", "m", {})
        store.add_observations(s["id"], 1, run, [{"start": 0.5, "end": 1.5, "text": " <script>x</script> punchline"}], 2.0)
        store.finish(s["id"], "test")
        self.sid = s["id"]
        self.size = (store.media_dir(s) / "seg-00001.mp4").stat().st_size
        self.login()

    def test_review_page_search_and_escaping(self):
        resp, page = self.request("GET", f"/sessions/{self.sid}")
        self.assertEqual(resp.status, 200)
        self.assertIn(b"closer &lt;i&gt;v2&lt;/i&gt;", page)
        self.assertIn(b"&lt;script&gt;x&lt;/script&gt; punchline", page)
        self.assertNotIn(b"<script>x", page)
        self.assertIn(b'data-seek="2.50"', page, "transcript lines seek to session time")
        self.assertIn(f'src="/media/{self.sid}/0"'.encode(), page)
        _, page = self.request("GET", "/sessions?q=punchline")
        self.assertIn(f"/sessions/{self.sid}#t=2.5".encode(), page)
        _, page = self.request("GET", "/sessions?q=%22%20OR%20*")
        self.assertIn(b"0 match", page)

    def test_media_supports_byte_ranges(self):
        resp, data = self.request("GET", f"/media/{self.sid}/1", headers={"Range": "bytes=0-99"})
        self.assertEqual(resp.status, 206)
        self.assertEqual(len(data), 100)
        self.assertEqual(resp.getheader("Content-Range"), f"bytes 0-99/{self.size}")
        self.assertEqual(resp.getheader("Content-Type"), "video/mp4")
        resp, data = self.request("GET", f"/media/{self.sid}/1", headers={"Range": "bytes=-10"})
        self.assertEqual((resp.status, len(data)), (206, 10))
        resp, data = self.request("GET", f"/media/{self.sid}/1")
        self.assertEqual((resp.status, len(data)), (200, self.size))
        resp, _ = self.request("GET", f"/media/{self.sid}/1", headers={"Range": f"bytes={self.size}-"})
        self.assertEqual(resp.status, 416)

    def test_export_leaves_no_temporary_files_and_sweeps_stale_ones(self):
        tmp_root = self.home.paths.sessions_dir(self.home.cfg) / ".export-tmp"
        stale, fresh = tmp_root / "stale", tmp_root / "fresh"
        for d in (stale, fresh):
            d.mkdir(parents=True)
            (d / "part.zip").write_bytes(b"x")
        old = time.time() - 7200
        os.utime(stale, (old, old))
        seen = []
        real_send = box2_console.Handler._send

        def spy(handler, resp, head_only=False):  # what is on disk when the first byte goes out
            if resp.cleanup is not None:
                orig_write = handler.wfile.write

                def write(b):
                    if not seen:
                        seen.append(resp.cleanup.exists())
                    return orig_write(b)
                handler.wfile.write = write
            return real_send(handler, resp, head_only)
        with mock.patch.object(box2_console.Handler, "_send", spy):
            resp, data = self.request("GET", f"/sessions/{self.sid}/export.zip?media=0")
        self.assertEqual(resp.status, 200)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            self.assertIn(f"{self.sid}/manifest.json", zf.namelist())
        self.assertEqual(seen, [False], "the temporary folder is gone before the download starts")
        self.assertEqual(sorted(p.name for p in tmp_root.iterdir()), ["fresh"],
                         "a stale export (over an hour old) is swept, a recent one is left")

    def test_file_removed_after_the_check_is_a_plain_404(self):
        gone = self.home.root / "gone.mp4"
        with mock.patch.object(self.app, "media", lambda sid, seq, req: box2_console.Response(
                200, content_type="video/mp4", file=gone, file_range=(0, 9))):
            resp, data = self.request("GET", f"/media/{self.sid}/1")
        self.assertEqual((resp.status, data), (404, b"Not found"))
        resp, _ = self.request("GET", f"/sessions/{self.sid}")
        self.assertEqual(resp.status, 200, "the server keeps serving")

    def test_highlights_save_transcribe_export_delete(self):
        resp, _ = self.post(f"/sessions/{self.sid}/highlight", {"start": "0:02", "end": "3.5", "label": "tag"})
        self.assertEqual(resp.status, 303)
        self.assertEqual(self.app.store.highlights(self.sid)[0]["label"], "tag")
        self.post(f"/sessions/{self.sid}/save", {"title": "Closer", "notes": "works"})
        self.assertEqual(self.app.store.require(self.sid)["state"], bs.SAVED)
        self.post(f"/sessions/{self.sid}/transcribe")
        self.assertEqual(self.launched, [self.sid])
        resp, data = self.request("GET", f"/sessions/{self.sid}/transcript?layer=original&format=srt")
        self.assertIn(b"00:00:02,500 --> 00:00:03,500", data)
        self.assertIn("attachment", resp.getheader("Content-Disposition"))
        resp, data = self.request("GET", f"/sessions/{self.sid}/export.zip")
        self.assertEqual(resp.status, 200)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            manifest = json.loads(zf.read(f"{self.sid}/manifest.json"))
        self.assertIn(f"{self.sid}/media/seg-00001.mp4", names)
        self.assertEqual(manifest["format"], "box2-session-export")
        self.assertEqual(list((self.home.paths.sessions_dir(self.home.cfg) / ".export-tmp").iterdir()), [],
                         "temporary export removed after download")
        resp, _ = self.post(f"/sessions/{self.sid}/delete", {"confirm": "nope"})
        self.assertIsNotNone(self.app.store.get(self.sid))
        resp, _ = self.post(f"/sessions/{self.sid}/delete", {"confirm": self.sid[-4:]})
        self.assertEqual(resp.getheader("Location"), "/sessions")
        self.assertIsNone(self.app.store.get(self.sid))
        commands = [a["command"] for a in self.home.audit_events() if a["event"] == "operator_command"]
        self.assertEqual(commands, ["highlight", "save", "transcribe", "export", "sessions-delete"])


if __name__ == "__main__":
    unittest.main()
