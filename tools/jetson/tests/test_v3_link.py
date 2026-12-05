"""Issue #11 / V3: the outbound website link.

Unit tests use a fake website. The end-to-end test runs the real booking site (the PR #5 tree, from git, with
web/director/overlay.py applied) on PHP's built-in server on 127.0.0.1: the host signs in, queues a command on
/admin/director, and the real Jetson link polls, verifies, runs it through the gateway and reports back.
No Jetson service, camera or public network is involved.
"""
import http.cookiejar
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_gateway as gw  # noqa: E402
import box2_link  # noqa: E402

PR5_REF = "origin/codex/private-room-top5"
WEB = sup.REPO / "web" / "director"


class FakeSite:
    """Answers polls like the PHP site: verifies the status, hands out queued command envelopes once."""

    def __init__(self, secret, kid="k1"):
        self.secret, self.kid = secret, kid
        self.queue, self.statuses, self.results = [], [], []
        self.down = False

    def command(self, cmd, args=None, ttl=90, now=None):
        now = time.time() if now is None else now
        body = {"v": 1, "typ": "command", "aud": "box2-jetson", "id": os.urandom(16).hex(), "iat": now,
                "exp": now + ttl, "src": "website", "sub": "host", "cmd": cmd, "args": args or {}}
        env = gw.seal(self.secret, self.kid, "command", body)
        self.queue.append(env)
        return body["id"], env

    def __call__(self, url, data, timeout):
        if self.down:
            raise OSError("connection refused")
        env = json.loads(data)
        body = gw.open_envelope(env, {self.kid: self.secret}, "status", now=time.time(), audience="box2-website")
        self.statuses.append(body["status"])
        self.results.extend(body["results"])
        out, self.queue = self.queue, []
        return json.dumps({"commands": out, "server_time": time.time()}).encode()


class LinkUnitTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")
        cfg = json.loads(self.home.paths.config.read_text())
        cfg.update(link={"enabled": True, "url": "https://box2.example.test/director/api/poll"},
                   gateway={"sources": {"website": {"enabled": True}}})
        self.home.paths.config.write_text(json.dumps(cfg))
        self.keys = box2_link.KeyStore(self.home.paths.home / "link_secret.json")
        self.kid, secret = self.keys.new()
        self.site = FakeSite(gw.decode_secret(secret), self.kid)
        self.link = box2_link.Link(self.home.paths, transport=self.site)

    def mode(self):
        return self.home.decision().mode.value

    def test_config_refuses_plain_http_and_credentials(self):
        lc = box2_link.LinkConfig.from_config
        self.assertTrue(lc({"link": {"enabled": True, "url": "https://box2.yurrmom.com/director/api/poll"}}).enabled)
        for url in ("http://box2.yurrmom.com/x", "https://u:p@box2.yurrmom.com/x", "https://box2.yurrmom.com/x?k=1"):
            c = lc({"link": {"enabled": True, "url": url}})
            self.assertFalse(c.enabled, url)
            self.assertTrue(c.problem)
        self.assertTrue(lc({"link": {"enabled": True, "url": "http://127.0.0.1:8080/director/api/poll"}}).enabled)
        self.assertFalse(lc({"link": ["on"]}).enabled)
        self.assertFalse(lc({}).enabled, "ships off")

    def test_keys_are_private_and_revocable(self):
        self.assertEqual(oct((self.home.paths.home / "link_secret.json").stat().st_mode & 0o777), "0o600")
        kid2, _ = self.keys.new()
        self.assertEqual((self.kid, kid2), ("k1", "k2"))
        self.assertTrue(self.keys.revoke("k1"))
        active, ring, revoked = self.keys.keyring()
        self.assertEqual((active, sorted(ring), revoked), ("k2", ["k2"], ["k1"]))
        self.assertEqual(self.keys.new()[0], "k3", "a revoked id is never reused")

    def test_command_round_trip_and_results_next_poll(self):
        cid, _ = self.site.command("view.private")
        r = self.link.poll_once()
        self.assertEqual((r["ok"], r["executed"]), (True, 1), r)
        self.assertEqual(self.mode(), "private")
        self.link.poll_once()
        self.assertEqual(self.site.results[0]["id"], cid)
        self.assertTrue(self.site.results[0]["ok"])
        caps = self.site.statuses[-1]["gateway"]["website_capabilities"]
        self.assertIn("view.safe", caps)
        self.assertNotIn("view.public", caps)

    def test_refusals_replays_and_expired_commands_change_nothing(self):
        _, env = self.site.command("view.stage", {"confirm_public": True})
        self.site.queue.append(dict(env))  # the same envelope twice: a replay
        self.site.command("view.private", ttl=90, now=time.time() - 200)  # expired before it arrived
        self.link.poll_once()
        self.link.poll_once()
        self.assertEqual(self.mode(), "standby")
        self.assertEqual([x["reason"] for x in self.site.results], ["capability", "replay", "expired"])

    def test_website_down_changes_nothing_and_results_wait(self):
        self.site.command("view.private")
        self.link.poll_once()
        self.site.down = True
        r = self.link.poll_once()
        self.assertFalse(r["ok"])
        self.assertIn("connection refused", r["error"])
        self.assertEqual(self.mode(), "private", "local state unaffected")
        self.assertEqual(len(self.link.pending), 1, "the result is reported once the website answers")
        self.site.down = False
        self.link.poll_once()
        self.assertEqual(len(self.site.results), 1)
        self.assertEqual(self.home.control().set_view("standby")[:7], "STANDBY", "local control never needs the link")

    def test_status_never_carries_private_session_details(self):
        c = self.home.control()
        c.rehearsal_start(5, title="SECRET-TITLE", guest_consent="SECRET-CONSENT")
        self.link.poll_once()
        text = json.dumps(self.site.statuses[-1])
        for secret in ("SECRET-TITLE", "SECRET-CONSENT", "guest", "-pr-"):
            self.assertNotIn(secret, text)
        self.assertTrue(self.site.statuses[-1]["session_active"])

    def test_link_off_or_unkeyed_never_contacts_the_website(self):
        calls = []
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["link"]["enabled"] = False
        self.home.paths.config.write_text(json.dumps(cfg))
        link = box2_link.Link(self.home.paths, transport=lambda *a: calls.append(a))
        self.assertFalse(link.poll_once()["ok"])
        cfg["link"]["enabled"] = True
        self.home.paths.config.write_text(json.dumps(cfg))
        self.keys.revoke("k1")
        self.assertIn("link key new", link.poll_once()["error"])
        self.assertEqual(calls, [])


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class WebsiteEndToEndTests(unittest.TestCase):
    """The real PHP site (PR #5 + overlay) and the real link, over HTTP on 127.0.0.1."""

    @classmethod
    def setUpClass(cls):
        if not shutil.which("php"):
            raise AssertionError("php is required for the website tests (CI installs it)")
        cls.tmp = Path(tempfile.mkdtemp(prefix="box2-site-"))
        site = cls.tmp / "site"
        site.mkdir()
        if subprocess.run(["git", "rev-parse", "--verify", "-q", PR5_REF], cwd=sup.REPO,
                          capture_output=True).returncode != 0:
            subprocess.run(["git", "fetch", "-q", "origin", "codex/private-room-top5:refs/remotes/" + PR5_REF[7:]],
                           cwd=sup.REPO, check=True, timeout=120)
        archive = subprocess.run(["git", "archive", PR5_REF], cwd=sup.REPO, capture_output=True, check=True)
        subprocess.run(["tar", "-x", "-C", str(site)], input=archive.stdout, check=True)
        subprocess.run([sys.executable, str(WEB / "overlay.py"), str(site)], check=True, capture_output=True)
        cls.site = site
        cls.home = sup.Home(cls.tmp / "jetson")
        cls.home.set_state(desired="on", view="privacy")
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        keys = box2_link.KeyStore(cls.home.paths.home / "link_secret.json")
        kid, secret = keys.new()
        cfg = json.loads(cls.home.paths.config.read_text())
        cfg.update(link={"enabled": True, "url": cls.base + "/director/api/poll", "interval_s": 2},
                   gateway={"sources": {"website": {"enabled": True}}})
        cls.home.paths.config.write_text(json.dumps(cfg))
        storage = cls.tmp / "var"
        php_cfg = cls.tmp / "config.php"
        php_cfg.write_text(
            "<?php return ['base_url'=>'%s','environment'=>'local','storage_path'=>'%s','public_path'=>'%s',"
            "'secret'=>str_repeat('s',64),'admin_password_hash'=>password_hash('synthetic-host-password',PASSWORD_DEFAULT),"
            "'director_link_enabled'=>true,'director_link_keys'=>['%s'=>'%s'],'director_link_revoked'=>[]];"
            % (cls.base, storage, site / "public", kid, secret))
        env = dict(os.environ, BOX2_CONFIG=str(php_cfg))
        subprocess.run(["php", "-r", "require 'app/bootstrap.php'; migrate();"], cwd=site, env=env, check=True)
        cls.server = subprocess.Popen(["php", "-S", f"127.0.0.1:{cls.port}", "-t", "public", "public/router.php"],
                                      cwd=site, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", cls.port), 0.1).close()
                break
            except OSError:
                time.sleep(0.05)
        cls.jar = http.cookiejar.CookieJar()
        cls.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cls.jar),
                                                 urllib.request.ProxyHandler({}), NoRedirect())
        cls.link = box2_link.Link(cls.home.paths)

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, path, data=None):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        try:
            with self.opener.open(urllib.request.Request(self.base + path, data=body), timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def csrf(self, html):
        return re.search(r'name="csrf" value="([a-f0-9]+)"', html).group(1)

    def sign_in(self):
        _, html = self.req("/admin/login")
        code, _ = self.req("/admin/login", {"csrf": self.csrf(html), "password": "synthetic-host-password"})
        self.assertEqual(code, 302)

    def mode(self):
        return self.home.decision().mode.value

    def test_end_to_end(self):
        # anonymous: no page, no queue; the API refuses unsigned and replayed polls
        self.assertEqual(self.req("/admin/director")[0], 302)
        code, body = self.req("/director/api/poll", {"x": "1"})
        self.assertEqual((code, json.loads(body)["error"]), (403, "format"))
        self.sign_in()
        code, html = self.req("/admin/director")
        self.assertEqual(code, 200)
        self.assertIn("has not contacted this site yet", html)
        self.assertTrue(self.link.poll_once()["ok"])
        _, html = self.req("/admin/director")
        self.assertIn("In contact with the Jetson", html)
        self.assertIn("Standby", html)
        # queue a granted command: the Jetson runs it on its next poll and reports back
        code, _ = self.req("/admin/director/command", {"csrf": self.csrf(html), "command": "view.private"})
        self.assertEqual(code, 302)
        self.assertEqual(self.mode(), "standby", "nothing happens until the Jetson polls")
        r = self.link.poll_once()
        self.assertEqual((r["ok"], r["executed"]), (True, 1), r)
        self.assertEqual(self.mode(), "private")
        self.link.poll_once()
        _, html = self.req("/admin/director")
        self.assertRegex(html, r"Private room \(no camera or microphone\)</td>\s*<td>done")
        # an ungranted on-air command is refused by the Jetson, and the page says so
        self.req("/admin/director/command", {"csrf": self.csrf(html), "command": "view.stage", "confirm_public": "yes"})
        self.link.poll_once()
        self.link.poll_once()
        self.assertEqual(self.mode(), "private")
        _, html = self.req("/admin/director")
        self.assertIn("refused by the Jetson: not permitted: view.stage needs view.public (an owner grant)", html)
        # CSRF and the kill switch
        self.assertEqual(self.req("/admin/director/command", {"csrf": "bad", "command": "view.standby"})[0], 422)
        import box2_gateway_cli
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            box2_gateway_cli.main(["off", "--source", "website"], self.home.control())
        self.req("/admin/director/command", {"csrf": self.csrf(html), "command": "view.standby"})
        self.link.poll_once()
        self.link.poll_once()
        self.assertEqual(self.mode(), "private", "paused on the Jetson")
        _, html = self.req("/admin/director")
        self.assertIn("PAUSED on the Jetson", html)
        self.assertIn("remote commands are paused by the owner", html)
        audit = [e for e in self.home.audit_events() if e["event"] == "gateway_command" and e["source"] == "website"]
        self.assertEqual([e["reason"] for e in audit], ["accepted", "capability", "kill_switch"])


    def test_website_ticker_messages_need_the_owner_grant(self):
        import box2_gateway_cli
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            box2_gateway_cli.main(["on"], self.home.control())
        self.sign_in()
        self.link.poll_once()
        _, html = self.req("/admin/director")
        self.assertIn("box2-stream gateway grant website:host message.post", html, "not granted yet")
        msg = {"command": "message.add", "text": "Doors 8:45 <b>tonight</b>", "phase": "house", "hours": "6"}
        self.req("/admin/director/command", {"csrf": self.csrf(html), **msg})
        self.link.poll_once()
        self.assertFalse((self.home.paths.home / "messages.json").exists(), "refused without the grant")
        with contextlib.redirect_stdout(io.StringIO()):
            box2_gateway_cli.main(["grant", "website:host", "message.post", "--hours", "1"], self.home.control())
        self.link.poll_once()
        _, html = self.req("/admin/director")
        self.assertNotIn("gateway grant website:host message.post", html, "the button is enabled once granted")
        self.req("/admin/director/command", {"csrf": self.csrf(html), **msg})
        self.link.poll_once()
        self.link.poll_once()
        rows = json.loads((self.home.paths.home / "messages.json").read_text())["messages"]
        self.assertEqual([(r["text"], r["phases"], r["created_by"]) for r in rows],
                         [("Doors 8:45 <b>tonight</b>", ["house"], "website:website:host")])
        _, html = self.req("/admin/director")
        self.assertIn("Message 1 added (house", html)
        self.assertIn("&lt;b&gt;tonight&lt;/b&gt;", html)
        self.assertNotIn("<b>tonight</b>", html, "Jetson text is escaped on the page")
        self.assertNotIn("Doors 8:45", self.home.paths.audit.read_text(), "the text is never audited")

    def test_php_director_checks_and_booking_site_regression(self):
        for f in sorted(WEB.rglob("*.php")):
            out = subprocess.run(["php", "-l", str(f)], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        shutil.copyfile(WEB / "tests" / "director.php", self.site / "tests" / "director.php")
        for script in ("director", "run", "http", "migrations", "blocks", "p1"):
            out = subprocess.run(["php", f"tests/{script}.php"], cwd=self.site, capture_output=True, text=True,
                                 timeout=300, env={k: v for k, v in os.environ.items() if k != "BOX2_CONFIG"})
            self.assertEqual(out.returncode, 0, f"{script}: {out.stdout[-800:]}{out.stderr[-800:]}")
            self.assertNotIn("FAIL", out.stdout)
            self.assertIn("PASS", out.stdout)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


if __name__ == "__main__":
    unittest.main()
