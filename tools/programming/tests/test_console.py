"""The programming console: sign-in, CSRF and host checks, ticker, packages, schedule, control, exports,
stage-screen health, and that blind and concealed content never appears on its pages."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.program_engine import testcards
from tools.program_engine.engine import Context
from tools.programming import console as C
from tools.programming import display_server as D
from tools.programming import package as P
from tools.programming import panels, runtime as R, testkit

TZ = ZoneInfo("America/New_York")
PUB = Context("public_stage", "stage")
PRIV = Context("private_rehearsal", "private")
PASSWORD = "correct horse battery"
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def at(h, m, s=0, day=18):
    return datetime(2026, 12, day, h, m, s, tzinfo=TZ).timestamp()


class ConsoleCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root, self.home = base / "prog", base / "home"
        (self.home / "box2-stream").mkdir(parents=True)
        self.root.mkdir(mode=0o700)
        C.set_password(self.root / "console_auth.json", PASSWORD)
        self.now = at(21, 10)
        self.ctx = PUB
        self.settings = C.Settings(self.root, self.home, port=8770)
        self.app = C.ConsoleApp(self.settings, clock=lambda: self.now, context=lambda now: self.ctx)
        self.cookie = ""
        self.csrf = ""

    def tearDown(self):
        self._tmp.cleanup()

    # --------------------------------------------------------------------------------------- helpers
    def req(self, method, path, form=None, origin="http://127.0.0.1:8770", host="127.0.0.1:8770", cookie=None,
            query=None, referer=None):
        headers = {"host": host}
        if origin:
            headers["origin"] = origin
        if referer:
            headers["referer"] = referer
        c = self.cookie if cookie is None else cookie
        if c:
            headers["cookie"] = c
        body = urllib.parse.urlencode(form or {}, doseq=True).encode()
        return self.app.handle(C.Request(method, path, query or {}, headers, body, "127.0.0.1"))

    @staticmethod
    def set_cookie(resp, name):
        for k, v in resp.headers:
            if k == "Set-Cookie" and v.startswith(name + "="):
                return v.split(";", 1)[0]
        return None

    def login(self, password=PASSWORD):
        page = self.req("GET", "/login", cookie="")
        lt_cookie = self.set_cookie(page, C.LOGIN_COOKIE)
        lt = re.search(r"name='lt' value='([^']+)'", page.body.decode()).group(1)
        r = self.req("POST", "/login", {"lt": lt, "password": password}, cookie=lt_cookie)
        session = self.set_cookie(r, C.COOKIE)
        if r.status == 303 and session:
            self.cookie = session
            self.csrf = re.search(r"name='csrf' value='([^']+)'", self.get("/").body.decode()).group(1)
        return r

    def get(self, path, query=None):
        return self.req("GET", path, query=query)

    def post(self, path, form=None):
        r = self.req("POST", path, dict(form or {}, csrf=self.csrf))
        self.assertEqual(r.status, 303, r.body)
        return r

    def html(self, path, query=None):
        r = self.get(path, query)
        self.assertEqual(r.status, 200, r.body)
        return r.body.decode()

    def flashes(self, path="/"):
        return self.html(path)

    def incoming(self, name="fri", **kw):
        return testkit.make_package(self.root / "incoming" / name, **kw)


class AuthTests(ConsoleCase):
    def test_no_password_file_refuses_everything(self):
        os.unlink(self.root / "console_auth.json")
        self.assertEqual(self.req("GET", "/").status, 503)

    def test_unknown_host_refused_and_anonymous_redirected(self):
        self.assertEqual(self.req("GET", "/", host="evil.example:8770").status, 421)
        r = self.req("GET", "/")
        self.assertEqual((r.status, dict(r.headers)["Location"]), (303, "/login"))

    def test_wrong_password_and_rate_limit(self):
        for _ in range(5):
            self.assertEqual(self.login("wrong password!").status, 401)
        self.assertEqual(self.login().status, 429)                 # locked out, even with the right one
        self.now += 901
        self.assertEqual(self.login().status, 303)

    def test_login_needs_its_own_token_and_same_origin(self):
        page = self.req("GET", "/login", cookie="")
        lt_cookie = self.set_cookie(page, C.LOGIN_COOKIE)
        r = self.req("POST", "/login", {"password": PASSWORD}, cookie=lt_cookie)
        self.assertEqual(r.status, 400)
        lt = re.search(r"name='lt' value='([^']+)'", page.body.decode()).group(1)
        r = self.req("POST", "/login", {"lt": lt, "password": PASSWORD}, cookie=lt_cookie, origin="http://evil.example")
        self.assertEqual(r.status, 403)

    def test_session_cookie_flags_idle_expiry_and_password_change(self):
        r = self.login()
        header = next(v for k, v in r.headers if k == "Set-Cookie" and v.startswith(C.COOKIE))
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Strict", header)
        self.assertEqual(self.get("/").status, 200)
        self.now += 31 * 60
        self.assertEqual(self.get("/").status, 303)                 # idle too long
        self.login()
        C.set_password(self.root / "console_auth.json", "another long password")
        self.assertEqual(self.get("/").status, 303)                 # a new password signs everyone out

    def test_post_needs_csrf_and_same_origin(self):
        self.login()
        f = {"cmd": "hold"}
        self.assertEqual(self.req("POST", "/control", f).status, 403)                       # no token
        self.assertEqual(self.req("POST", "/control", dict(f, csrf="x")).status, 403)        # wrong token
        self.assertEqual(self.req("POST", "/control", dict(f, csrf=self.csrf), origin="http://evil.example").status, 403)
        self.assertEqual(self.req("POST", "/control", dict(f, csrf=self.csrf), origin=None).status, 403)
        r = self.req("POST", "/control", dict(f, csrf=self.csrf), origin=None, referer="http://127.0.0.1:8770/control")
        self.assertEqual(r.status, 303)

    def test_logout(self):
        self.login()
        self.post("/logout")
        self.assertEqual(self.get("/").status, 303)

    def test_password_file_is_private_and_compatible(self):
        rec = json.loads((self.root / "console_auth.json").read_text())
        self.assertEqual((rec["scheme"], rec["version"]), ("scrypt", 1))
        self.assertEqual((self.root / "console_auth.json").stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            C.set_password(self.root / "x.json", "short")


class TickerTests(ConsoleCase):
    def setUp(self):
        super().setUp()
        self.login()
        self.ticker = self.home / "box2-stream" / "ticker.json"
        self.ticker.write_text(json.dumps({"messages": ["BLACK FRIDAY at Box 2"], "seasonal_theme": "classic",
                                           "onstage_level": 0.2}))

    def test_add_preview_apply_restore(self):
        self.post("/ticker/add", {"kind": "evergreen", "text": "BOX 2 | CANTON REFINERY | ORIGINAL COMEDY"})
        page = self.html("/ticker")
        self.assertIn("BOX 2 | CANTON REFINERY | ORIGINAL COMEDY", page)
        self.assertIn("Nothing is on air until you press Apply", page)
        self.assertEqual(json.loads(self.ticker.read_text())["messages"], ["BLACK FRIDAY at Box 2"])
        self.post("/ticker/apply", {})                                 # no confirmation: refused
        self.assertIn("tick the box", self.html("/ticker"))
        self.post("/ticker/apply", {"confirm": "yes"})
        data = json.loads(self.ticker.read_text())
        self.assertIn("BOX 2 | CANTON REFINERY | ORIGINAL COMEDY", data["messages"])
        self.assertEqual((data["seasonal_theme"], data["onstage_level"]), ("classic", 0.2))
        self.post("/ticker/restore", {})
        self.assertEqual(json.loads(self.ticker.read_text())["messages"], ["BLACK FRIDAY at Box 2"])

    def test_expiring_kinds_need_an_end_and_html_is_escaped(self):
        self.post("/ticker/add", {"kind": "announcement", "text": "Special night"})
        self.assertIn("refused", self.html("/ticker"))
        self.post("/ticker/add", {"kind": "evergreen", "text": "<script>x</script> Box 2"})
        page = self.html("/ticker")
        self.assertNotIn("<script>x", page)

    def test_adopt_proposal_lines_and_refuse_deferred(self):
        self.post("/ticker/adopt", {"key": ["identity", "twitch"]})
        page = self.html("/ticker")
        self.assertIn("WATCH LIVE AT TWITCH.TV/CANTONREFINERY", page)
        self.post("/ticker/adopt", {"key": ["booking"]})
        self.assertIn("refused", self.html("/ticker"))
        self.assertEqual(len(self.app.store.load()), 2)


class PackageControlTests(ConsoleCase):
    def setUp(self):
        super().setUp()
        self.login()

    def concealed_markers(self, folder):
        pkg = P.load(folder)
        out = set()
        for sid in pkg.order:
            seg = pkg.segments[sid]
            if seg.concealed:
                for it in seg.items:
                    if it.asset:
                        out.add(it.asset.sha256)
                    out.update(t for t in (it.text, it.label, it.subtext) if t and not t.isdigit())
                    for k in ("prompt", "description", "alt"):
                        if it.meta.get(k):
                            out.add(str(it.meta[k]))
        return out

    def all_pages(self):
        return "".join(self.html(p) for p in ("/", "/control", "/packages", "/schedule", "/exports"))

    def test_check_load_start_and_concealment(self):
        folder = self.incoming()
        self.assertIn("not checked", self.html("/packages"))
        self.post("/packages/check", {"name": "fri"})
        page = self.html("/packages")
        self.assertIn("READY: the package loads", page)
        self.post("/packages/load", {"name": "fri"})
        self.assertIn("loaded:", self.html("/packages"))
        self.post("/control", {"cmd": "arm", "arg": "120"})
        self.post("/control", {"cmd": "start", "segment": "picture-this"})
        self.now += 5
        self.post("/control", {"cmd": "next"})
        self.post("/control", {"cmd": "hold"})
        pages = self.all_pages()
        markers = self.concealed_markers(folder)
        self.assertGreaterEqual(len(markers), 6)                      # the pictures' hashes at least
        for marker in markers:
            self.assertNotIn(marker, pages)
        self.assertNotIn("pt/", pages)
        self.assertIn("Picture This", pages)

    def test_blind_segment_items_not_listed(self):
        def blind(m):
            for s in m["segments"]:
                if s["id"] == "roasts":
                    s["mode"] = "blind"
                    s.pop("scoring", None)
        self.incoming(mutate=blind)
        self.post("/packages/check", {"name": "fri"})
        page = self.html("/packages")
        self.assertIn("roasts: Yurrmom Roasts (visual, 6 items; blind)", page)
        self.assertNotRegex(page, r"\b0[1-6] (image|ROAST)")

    def test_control_refused_without_authority(self):
        self.incoming()
        self.post("/packages/load", {"name": "fri"})
        self.ctx = PRIV
        self.post("/control", {"cmd": "arm", "arg": "60"})
        self.assertIn("refused", self.html("/control"))
        self.assertIn("NOT ARMED", self.html("/control"))

    def test_bad_folder_names_refused(self):
        for name in ("../prog", "", ".hidden", "a/b"):
            self.post("/packages/check", {"name": name})
            self.assertIn("refused", self.html("/packages"))
        (self.root / "incoming").mkdir(exist_ok=True)
        os.symlink(self._tmp.name, self.root / "incoming" / "link")
        self.assertNotIn(">link<", self.html("/packages"))

    def test_convert_dec11(self):
        testcards.make_package(self.root / "incoming" / "dec11", show_date="2026-12-11", items=4, item_s=60.0,
                               reveal_s=3.0, news=2, size=(320, 180))
        self.assertIn("Dec 11 format", self.html("/packages"))
        self.post("/packages/convert", {"source": "dec11", "output": "reuse", "cleared_by": "Owner",
                                        "statement": "AI-generated for Box 2; cleared for broadcast",
                                        "rights": "generated", "date": "2026-12-18", "pick": "roasts=1-3"})
        page = self.html("/packages")
        self.assertIn("reuse", page)
        self.post("/packages/check", {"name": "reuse"})
        self.assertIn("READY", self.html("/packages"))

    def test_highlight_and_exports(self):
        self.incoming()
        self.post("/packages/load", {"name": "fri"})
        self.post("/control", {"cmd": "arm", "arg": "120"})
        self.post("/control", {"cmd": "start", "segment": "roasts"})
        self.now += 10
        self.post("/control", {"cmd": "highlight", "note": "great tag"})
        self.now += 10
        self.post("/control", {"cmd": "next"})
        self.now += 10
        self.post("/control", {"cmd": "end"})
        page = self.html("/exports")
        self.assertIn("2026-12-18", page)
        night = self.html("/exports/night", {"n": "2026-12-18"})
        self.assertIn("roasts", night)
        session = re.search(r"<option>([^<]+)</option>", night).group(1)
        self.post("/exports/make", {"night": "2026-12-18", "session": session, "consent": ""})
        name = f"2026-12-18-{session}.json"
        f = self.root / "exports" / name
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        data = json.loads(f.read_text())
        self.assertFalse(data["words_included"])
        self.assertTrue(any(e["highlights"] for e in data["entries"]))
        r = self.get("/exports/file", {"name": name})
        self.assertEqual(r.status, 200)
        self.assertIn("attachment", dict(r.headers)["Content-Disposition"])
        for bad in ("../console_auth.json", "x.txt", ""):
            self.assertEqual(self.get("/exports/file", {"name": bad}).status, 404)
        self.assertEqual(self.get("/exports/night", {"n": "../../x"}).status, 404)

    def test_export_with_consent_includes_words(self):
        caps = self.home / "clips" / "captions.jsonl"
        caps.parent.mkdir(parents=True)
        self.incoming()
        self.post("/packages/load", {"name": "fri"})
        self.post("/control", {"cmd": "arm", "arg": "120"})
        self.post("/control", {"cmd": "start", "segment": "roasts"})
        t0 = self.now
        caps.write_text(json.dumps({"start_epoch": t0 + 2, "end_epoch": t0 + 4, "text": "my own words"}) + "\n")
        self.now += 20
        self.post("/control", {"cmd": "end"})
        night = self.html("/exports/night", {"n": "2026-12-18"})
        session = re.search(r"<option>([^<]+)</option>", night).group(1)
        self.post("/exports/make", {"night": "2026-12-18", "session": session, "consent": "signed form 12"})
        data = json.loads((self.root / "exports" / f"2026-12-18-{session}-words.json").read_text())
        self.assertTrue(data["words_included"])
        words = [w["text"] for e in data["entries"] for w in e.get("performer_words", [])]
        self.assertIn("my own words", words)


class ScheduleTests(ConsoleCase):
    def setUp(self):
        super().setUp()
        self.login()

    def test_create_edit_refuse_overlap_and_back_up(self):
        self.assertIn("Create the Friday schedule", self.html("/schedule"))
        self.post("/schedule/default", {})
        path = self.root / "program_schedule.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        page = self.html("/schedule")
        self.assertIn("newsroom", page)
        data = json.loads(path.read_text())
        idx = [b["id"] for b in data["blocks"]].index("newsroom")
        form = {}
        for i, b in enumerate(data["blocks"]):
            form.update({f"title_{i}": b["title"], f"days_{i}": ",".join(b["weekdays"]), f"start_{i}": b["start"],
                         f"end_{i}": b.get("end") or ""})
        form[f"end_{idx}"] = "21:20"                                      # overlaps the Roasts slot
        self.post("/schedule/save", form)
        self.assertIn("overlap", self.html("/schedule"))
        self.assertEqual(json.loads(path.read_text()), data)               # unchanged
        form[f"end_{idx}"] = "21:12"
        self.post("/schedule/save", form)
        self.assertEqual(next(b for b in json.loads(path.read_text())["blocks"] if b["id"] == "newsroom")["end"], "21:12")
        self.assertEqual(len(list((self.root / "schedule-backups").glob("*.json"))), 1)

    def test_segment_lengths_against_slots(self):
        self.post("/schedule/default", {})
        self.incoming()
        self.post("/packages/load", {"name": "fri"})
        page = self.html("/schedule")
        self.assertIn("min", page)
        self.assertIn("slot", page)


class ScreensAndServerTests(ConsoleCase):
    def test_overview_shows_stage_screen_health(self):
        self.login()
        self.assertIn("not set up", self.html("/"))
        key = "legacy-display-key-123"
        (self.root / "display.key").write_text(key)
        rt = R.ProgramRuntime(self.root, lambda now: self.ctx)
        rt.load_package(self.incoming(), self.now)
        reg = D.EndpointRegistry(self.root / D.ENDPOINTS_FILE, legacy_key=key)
        reg.add("stage-tv", "tvos")
        feed = D.StageFeed(rt.state_path, rt.show, lambda now: self.ctx, panels.PanelRenderer(rt.show().package.root),
                           size=(320, 180))
        srv = D.serve(feed, "127.0.0.1", 0, reg)
        try:
            self.settings.display_port = srv.server_address[1]
            page = self.html("/")
            self.assertIn("stage-tv (tvos): disconnected", page)
            self.assertNotIn(key, page)
        finally:
            feed.stop()
            srv.shutdown()
            srv.server_close()

    def test_real_server_headers(self):
        self.settings.port = 0
        srv = C.serve(self.app)
        try:
            base = f"http://127.0.0.1:{self.settings.port}"
            r = NOPROXY.open(base + "/login", timeout=3)
            h = r.headers
            self.assertIn("script-src 'none'", h["Content-Security-Policy"])
            self.assertEqual(h["X-Frame-Options"], "DENY")
            self.assertEqual(h["Cache-Control"], "no-store")
            self.assertNotIn("Python", h.get("Server", ""))
            with self.assertRaises(urllib.error.HTTPError) as cm:
                NOPROXY.open(urllib.request.Request(base + "/", data=b"x" * (C.MAX_BODY + 1), method="POST"), timeout=3)
            self.assertEqual(cm.exception.code, 413)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_network_needs_allow_lan_and_tls(self):
        args = ["--root", str(self.root), "--home", str(self.home)]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(C.main(args + ["--bind", "0.0.0.0"]), 2)
            self.assertEqual(C.main(args + ["--bind", "0.0.0.0", "--allow-lan"]), 2)
        self.assertIn("--allow-lan", err.getvalue())
        self.assertIn("TLS", err.getvalue())
        os.unlink(self.root / "console_auth.json")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(C.main(args), 2)


if __name__ == "__main__":
    unittest.main()
