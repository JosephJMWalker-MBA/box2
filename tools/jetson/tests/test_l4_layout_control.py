"""L4 (Issue #11): house-programming layouts through the shared gateway, the CLI and the Director Console.

* ``layout.manage`` is a separate capability. Local owner sources (CLI, console) have it. No remote source or
  Twitch role gets it by default; the website gets it only through an owner grant.
* Holding, skipping or rotating segments and editing the program guide change only layout.json. They never change
  the operating mode, capture or what the room shows.
* Guide text and ticker text are never written to the audit log.
* Ticker lines can be scoped to one house segment (house programming only, never with a program).
* Previews are rendered off air, from the real ChessHeat folder; synthetic data is labelled.
* The console, the gateway and the website link never load the video stack (numpy, PIL, OpenCV).
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

try:
    from tools.jetson.tests import m5_support as sup
    from tools.jetson.tests.test_m5_console import ConsoleTestBase
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore
    from tests.test_m5_console import ConsoleTestBase  # type: ignore

import box2_gateway as gw  # noqa: E402
import box2_layout_model as LM  # noqa: E402
import box2_presentation as bp  # noqa: E402

FX = Path(__file__).parent / "fixtures" / "chessheat"
CLI = gw.Principal.owner("cli")
WEB = gw.Principal("website", "website:owner")
MOD = gw.Principal("twitch", "twitch:41234", frozenset({"moderator"}), "SomeMod")
SECRET_GUIDE = "GUIDE-SECRET-5521 chess at four"
SECRET_LINE = "TICKER-SECRET-8812 doors at 8:45"


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def install_feed(home, at, synthetic_live=False):
    """The repository's ChessHeat fixtures in BOX2_HOME/chessheat, current.json written at ``at``."""
    d = Path(home) / "chessheat"
    (d / "library").mkdir(parents=True, exist_ok=True)
    shutil.copy(FX / ("synthetic_recurrence.json" if synthetic_live else "real_attribution_startpos.json"),
                d / "current.json")
    shutil.copy(FX / "real_paired_e2e4.json", d / "library" / "e2e4.json")
    shutil.copy(FX / "synthetic_studies.json", d / "studies.json")
    os.utime(d / "current.json", (at, at))
    return d


class Base(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")  # standby, whatever the hour
        self.clock = Clock()
        self.g = gw.Gateway(self.home.paths, clock=self.clock)

    def configure(self, **kw):
        cfg = json.loads(self.home.paths.config.read_text())
        cfg.update(kw)
        self.home.paths.config.write_text(json.dumps(cfg))

    def run_ok(self, p, cid, args=None):
        r = self.g.execute(p, cid, args or {})
        self.assertTrue(r.ok, f"{cid}: {r.reason} {r.message}")
        return r.message

    def refused(self, p, cid, args=None):
        r = self.g.execute(p, cid, args or {})
        self.assertFalse(r.ok, f"{cid} should be refused: {r.message}")
        return r

    def layout(self):
        return LM.LayoutStore(self.home.paths.home / LM.STATE_FILE).load()

    def snapshot(self):
        """Everything a layout command must leave alone: the mode, the authorities and the state file."""
        d = self.home.decision()
        return d.as_dict(), self.home.paths.state.read_bytes()


class AuthorityTests(Base):
    def test_layout_manage_is_never_a_remote_default(self):
        self.assertIn("layout.manage", gw.CAPABILITIES)
        self.assertNotIn("layout.manage", gw.SENSITIVE, "arranging house programming is not itself sensitive")
        for caps in list(gw.DEFAULT_SOURCE_CAPS.values()) + list(gw.DEFAULT_ROLE_CAPS.values()):
            self.assertNotIn("layout.manage", caps)
        self.configure(gateway={"sources": {"website": {"enabled": True}, "twitch": {"enabled": True}}})
        for cid, args in (("layout.hold", {"segment": "chess_chill"}), ("layout.next", {}),
                          ("guide.add", {"text": "hello"}), ("layout.rotation", {"spec": "default"})):
            self.assertEqual(self.refused(WEB, cid, args).reason, "capability", cid)
            self.assertEqual(self.refused(MOD, cid, args).reason, "capability", cid)
        self.assertEqual(self.layout(), {}, "nothing was written")
        self.assertIn("Layouts:", self.run_ok(WEB, "layout.status"), "status needs only status.read")

    def test_an_owner_grant_lets_the_website_arrange_house_programming(self):
        self.configure(gateway={"sources": {"website": {"enabled": True, "capabilities": [
            "status.read", "view.safe", "capture.stop", "cue.clear", "layout.manage"]}}})
        self.assertIn("Holding Chess & Chill", self.run_ok(WEB, "layout.hold", {"segment": "chess_chill"}))
        self.assertEqual(self.layout()["hold"]["by"], "website:website:owner")


class CommandTests(Base):
    def test_hold_release_next_and_rotation_change_only_layout_json(self):
        before = self.snapshot()
        msg = self.run_ok(CLI, "layout.hold", {"segment": "chess_chill", "minutes": 30})
        self.assertIn("Holding Chess & Chill in house programming for 30 min", msg)
        self.assertIn("layouts are off in config.json", msg, "the owner is told it waits for layouts.enabled")
        hold = self.layout()["hold"]
        self.assertEqual((hold["segment"], hold["until"]), ("chess_chill", self.clock.t + 1800))
        self.assertEqual(stat.S_IMODE((self.home.paths.home / LM.STATE_FILE).stat().st_mode), 0o600)
        self.assertIn("Hold: Chess & Chill until", self.run_ok(CLI, "layout.status"))
        self.assertEqual(self.run_ok(CLI, "layout.release"), "Hold released; the rotation continues.")
        self.assertEqual(self.run_ok(CLI, "layout.release"), "There was no hold.")
        self.run_ok(CLI, "layout.next")
        self.run_ok(CLI, "layout.next")
        self.assertEqual(self.layout()["skip"], 2)
        self.assertIn("30-3600 seconds", self.refused(CLI, "layout.rotation", {"spec": "house_sign=5"}).message)
        self.assertIn("Rotation set: Chess & Chill 600 s, House sign 300 s",
                      self.run_ok(CLI, "layout.rotation", {"spec": "chess_chill=600,house_sign=300"}))
        self.assertIn("Rotation (owner override): Chess & Chill 600 s", self.run_ok(CLI, "layout.status"))
        self.run_ok(CLI, "layout.rotation", {"spec": "default"})
        self.assertNotIn("owner override", self.run_ok(CLI, "layout.status"))
        self.assertEqual(self.refused(CLI, "layout.hold", {"segment": "stage_first"}).reason, "args",
                         "a live composition is never a house segment")
        self.assertEqual(self.refused(CLI, "layout.hold", {"segment": "chess_chill", "minutes": 721}).reason,
                         "args")
        self.assertEqual(self.snapshot(), before, "no layout command changes the mode, capture or the room")
        self.configure(layouts={"enabled": True})
        self.assertNotIn("layouts are off", self.run_ok(CLI, "layout.hold", {"segment": "house_sign"}))

    def test_guide_text_never_reaches_the_audit(self):
        msg = self.run_ok(CLI, "guide.add", {"text": SECRET_GUIDE})
        self.assertIn("Guide line 1 added", msg)
        self.assertIn(SECRET_GUIDE, self.run_ok(CLI, "guide.list"))
        self.assertNotIn(SECRET_GUIDE, self.home.paths.audit.read_text())
        self.assertIn("guide.add", self.home.paths.audit.read_text(), "the command itself is audited")
        long = self.run_ok(CLI, "guide.add", {"text": "x" * (LM.MAX_GUIDE_TEXT + 40)})
        self.assertIn("x" * LM.MAX_GUIDE_TEXT, long, "cut to the guide's limit, and the owner sees what was kept")
        self.assertNotIn("x" * (LM.MAX_GUIDE_TEXT + 1), long)
        self.run_ok(CLI, "guide.remove", {"id": "2"})
        for i in range(LM.MAX_GUIDE - 1):
            self.run_ok(CLI, "guide.add", {"text": f"line {i}"})
        self.assertIn("at most", self.refused(CLI, "guide.add", {"text": "one too many"}).message)
        self.assertEqual(self.run_ok(CLI, "guide.remove", {"id": "1"}), "Guide line 1 removed.")
        self.assertIn("no guide line", self.refused(CLI, "guide.remove", {"id": "1"}).message)
        self.assertNotIn(SECRET_GUIDE, self.run_ok(CLI, "guide.list"))

    def test_ticker_lines_scoped_to_a_segment_run_only_there(self):
        self.assertIn("only in house programming",
                      self.refused(CLI, "message.add", {"text": "x", "hours": 2, "phase": "live",
                                                        "segment": "chess_chill"}).message)
        self.assertIn("not both", self.refused(CLI, "message.add", {"text": "x", "hours": 2, "profile": "scripture",
                                                                     "segment": "chess_chill"}).message)
        self.assertEqual(self.refused(CLI, "message.add", {"text": "x", "hours": 2, "segment": "stage"}).reason,
                         "args")
        msg = self.run_ok(CLI, "message.add", {"text": SECRET_LINE, "hours": 2, "segment": "chess_chill"})
        self.assertIn("only during Chess & Chill in house programming", msg)
        row = json.loads((self.home.paths.home / "messages.json").read_text())["messages"][0]
        self.assertEqual((row["phases"], row["segments"]), (["house"], ["chess_chill"]))
        self.assertIn("only during house segment chess_chill", self.run_ok(CLI, "message.list"))
        self.assertNotIn(SECRET_LINE, self.home.paths.audit.read_text())
        import box2_message_cli
        previewed = box2_message_cli.preview_plan(self.home.control(), "house", now=self.clock.t + 60,
                                                  segment="chess_chill").messages
        self.assertIn(SECRET_LINE, previewed, "the still of a segment shows that segment's own lines")
        self.assertNotIn(SECRET_LINE, box2_message_cli.preview_plan(self.home.control(), "house",
                                                                    now=self.clock.t + 60).messages)
        store = gw.message_store(self.home.paths)
        now = self.clock.t + 60
        self.assertIn(SECRET_LINE, store.active(now, bp.HOUSE, segment="chess_chill"))
        for phase, seg in ((bp.HOUSE, "house_sign"), (bp.HOUSE, None), (bp.LIVE, "chess_chill"),
                           (bp.BETWEEN, "chess_chill")):
            self.assertNotIn(SECRET_LINE, store.active(now, phase, segment=seg), (phase, seg))

    def test_preview_and_status_use_the_real_folder_and_label_synthetic_data(self):
        out = self.run_ok(CLI, "layout.preview", {"segment": "chessheat_live"})
        self.assertIn("Unavailable: ", out, "no feed: the segment is skipped, nothing is invented")
        install_feed(self.home.paths.home, self.clock.t - 10)
        out = self.run_ok(CLI, "layout.preview", {"segment": "chessheat_live"})
        self.assertIn("ChessHeat Live: chess_first, badge CHESSHEAT LIVE", out)
        self.assertIn("ChessHeat research inspection layer, not a validated heat model", out)
        self.assertNotIn("SYNTHETIC", out, "a real ChessHeat record is not labelled synthetic")
        self.assertIn("Nothing was put on air", out)
        study = self.run_ok(CLI, "layout.preview", {"segment": "position_study"})
        self.assertIn("[SYNTHETIC DATA]", study)
        status = self.run_ok(CLI, "layout.status")
        self.assertIn("ChessHeat feed: live, 10 s old; library 1; validated studies 1", status)
        for sid in LM.SEGMENTS:
            self.assertIn(f"  {sid}: ", status)
        self.clock.t += 600  # stale: still shown with its age, but never called live
        self.assertIn("ChessHeat feed: stale", self.run_ok(CLI, "layout.status"))
        out = self.run_ok(CLI, "layout.preview", {"segment": "chessheat_live"})
        self.assertIn("CHESSHEAT: NOT LIVE", out)
        self.assertIn("Last ChessHeat update 10 min ago", out)
        self.assertNotIn("CHESSHEAT LIVE", out)
        self.clock.t += 1800  # past drop_after_s: the segment is skipped
        self.assertIn("ChessHeat feed: expired", self.run_ok(CLI, "layout.status"))
        self.assertIn("Unavailable", self.run_ok(CLI, "layout.preview", {"segment": "chessheat_live"}))


class ImportBoundaryTests(unittest.TestCase):
    def test_the_console_gateway_and_link_never_load_the_video_stack(self):
        code = ("import sys; import box2_console, box2_gateway, box2_link, box2_layout_model, box2_layout_cli; "
                "heavy = [m for m in ('numpy', 'PIL', 'cv2') if m in sys.modules]; print(heavy); "
                "sys.exit(1 if heavy else 0)")
        r = subprocess.run([sys.executable, "-c", code], cwd=sup.JETSON, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_drawing_module_re_exports_the_model(self):
        import box2_layouts as L
        for name in ("SEGMENTS", "LayoutStore", "Sequencer", "segment_content", "guide_lines", "decorate_plan",
                     "MAX_GUIDE", "DEFAULT_ROTATION", "_record_panel", "cf"):
            self.assertIs(getattr(L, name), getattr(LM, name), name)


class ConfigTemplateTests(unittest.TestCase):
    def test_the_template_documents_the_defaults_and_keeps_layouts_off(self):
        cfg = json.loads((sup.JETSON / "config.json.example").read_text())
        self.assertIs(cfg["layouts"]["enabled"], False)
        self.assertEqual(LM.settings(cfg), LM.settings({}), "the template is exactly the built-in defaults")
        self.assertEqual([tuple(r) for r in cfg["layouts"]["rotation"]], [tuple(r) for r in LM.DEFAULT_ROTATION])


class CliTests(Base):
    def cli(self, cmd, *args, ok=True):
        env = dict(os.environ, BOX2_HOME=str(self.home.paths.home))
        r = subprocess.run([sys.executable, str(sup.JETSON / "box2_stream.py"), cmd, *args],
                           capture_output=True, text=True, timeout=120, env=env)
        if ok:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        else:
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        return r.stdout + r.stderr

    def test_the_owner_flow_from_the_command_line(self):
        import time
        install_feed(self.home.paths.home, time.time())
        before = self.snapshot()
        self.assertIn("ChessHeat feed: live", self.cli("layout", "status"))
        self.assertIn("Holding ChessHeat Live", self.cli("layout", "hold", "chessheat_live", "--minutes", "20"))
        self.assertIn("Hold released", self.cli("layout", "release"))
        self.cli("layout", "next")
        self.assertIn("Refused", self.cli("layout", "rotation", "house_sign=5", ok=False))
        self.assertIn("Guide line 1 added", self.cli("guide", "add", "Chess & Chill every afternoon"))
        self.assertIn("#1 [order 10] Chess & Chill every afternoon", self.cli("guide", "list"))
        self.assertIn("removed", self.cli("guide", "remove", "1"))
        self.assertIn("only during Chess & Chill", self.cli("message", "add", "Tea is on", "--hours", "2",
                                                            "--segment", "chess_chill"))
        png = self.home.root / "live.png"
        out = self.cli("layout", "preview", "chessheat_live", "--png", str(png), "--room", "private")
        self.assertIn("ChessHeat Live: chess_first", out)
        self.assertTrue(png.read_bytes().startswith(b"\x89PNG"))
        self.assertIn("exists", self.cli("layout", "preview", "chessheat_live", "--png", str(png), ok=False))
        out_dir = self.home.root / "previews"
        out = self.cli("layout", "previews", "--dir", str(out_dir))
        self.assertIn("contact-sheet", out)
        self.assertIn("SYNTHETIC ChessHeat data", out, "the synthetic study is labelled")
        names = sorted(p.name for p in out_dir.iterdir())
        for want in ("chessheat_live-standby.png", "chessheat_live-private.png", "chess_chill-standby.png",
                     "house_sign-standby.png", "position_study-private.png", "stage_first-live.png",
                     "between_sets-public.png", "contact-sheet.jpg"):
            self.assertIn(want, names)
        self.assertIn("not empty", self.cli("layout", "previews", "--dir", str(out_dir), ok=False))
        self.assertEqual(self.snapshot(), before, "nothing on the command line changed the room")
        self.assertFalse(list(self.home.paths.home.glob("*.png")), "no still is left in BOX2_HOME")


class ConsoleLayoutTests(ConsoleTestBase):
    def setUp(self):
        super().setUp()
        self.home.set_state(desired="on", view="privacy")  # standby, whatever the hour
        self.rendered = []
        self.app.layout_preview_renderer = lambda seg, room: self.rendered.append((seg, room)) or b"\x89PNG fake"
        install_feed(self.home.paths.home, self.clock() - 5)
        self.login()

    def dashboard(self):
        resp, page = self.request("GET", "/")
        self.assertEqual(resp.status, 200)
        return page.decode()

    def layout(self):
        return LM.LayoutStore(self.home.paths.home / LM.STATE_FILE).load()

    def test_the_house_card_shows_state_and_offers_the_controls(self):
        page = self.dashboard()
        self.assertIn('id="house"', page)
        self.assertIn("Layouts are <b>off</b>", page)
        self.assertIn('action="/action/layout-hold"', page)
        self.assertIn('<option value="chess_chill">Chess &amp; Chill</option>', page)
        self.assertIn("ChessHeat feed: live, 5 s old; library 1; validated studies 1.", page)
        self.assertIn('src="/layout/preview/chessheat_live.png?room=standby"', page)
        self.assertIn('loading="lazy"', page)
        self.assertIn("SYNTHETIC test data", page, "the synthetic study is labelled in its caption")
        self.assertEqual(self.rendered, [], "the dashboard itself renders nothing")

    def test_hold_rotation_guide_and_ticker_lines_from_the_console(self):
        resp, _ = self.post("/action/layout-hold", {"segment": "chess_chill"}, csrf=False)
        self.assertEqual(resp.status, 403)
        self.assertEqual(self.layout(), {})
        resp, body = self.post("/action/layout-hold", {"segment": "chess_chill", "minutes": "15"}, accept_json=True)
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(self.layout()["hold"]["segment"], "chess_chill")
        page = self.dashboard()
        self.assertIn("Holding <b>Chess &amp; Chill</b> until", page)
        self.assertIn('<option value="chess_chill" selected>', page, "the picker shows the held segment")
        self.post("/action/layout-release")
        self.assertIsNone(self.layout()["hold"])
        self.post("/action/layout-next")
        self.assertEqual(self.layout()["skip"], 1)
        resp, body = self.post("/action/layout-rotation", {"spec": "house_sign=5"}, accept_json=True)
        self.assertEqual(resp.status, 409, body)
        self.post("/action/layout-rotation", {"spec": "chess_chill=600,house_sign=120"})
        self.assertEqual(self.layout()["rotation"], [["chess_chill", 600.0], ["house_sign", 120.0]])
        self.assertIn("Rotation (your override)", self.dashboard())
        self.post("/action/layout-rotation-default")
        self.assertIsNone(self.layout()["rotation"])
        self.post("/action/guide-add", {"text": "Chess <b>&</b> Chill at 4"})
        page = self.dashboard()
        self.assertIn("Chess &lt;b&gt;&amp;&lt;/b&gt; Chill at 4", page, "guide text is escaped")
        self.post("/action/guide-remove", {"id": "1"})
        self.assertEqual(self.layout()["guide"], [])
        resp, body = self.post("/action/message-add", {"text": "Tea", "phase": "live", "segment": "chess_chill",
                                                       "hours": "2"}, accept_json=True)
        self.assertEqual(resp.status, 409, body)
        self.post("/action/message-add", {"text": "Tea <i>is</i> on", "phase": "house", "segment": "chess_chill",
                                          "hours": "2"})
        rows = json.loads((self.home.paths.home / "messages.json").read_text())["messages"]
        self.assertEqual([(r["segments"], r["phases"]) for r in rows], [(["chess_chill"], ["house"])])
        page = self.dashboard()
        self.assertIn("Tea &lt;i&gt;is&lt;/i&gt; on", page)
        self.assertIn("(house: Chess &amp; Chill; until", page)
        self.post("/action/message-add", {"text": "Doors 8:45", "phase": "all", "hours": "1.5"})
        self.post("/action/message-remove", {"id": rows[0]["id"]})
        left = json.loads((self.home.paths.home / "messages.json").read_text())["messages"]
        self.assertEqual([r["text"] for r in left], ["Doors 8:45"])
        self.assertEqual(self.home.decision().mode.value, "standby", "the room never changed")

    def test_previews_are_cached_until_something_they_show_changes(self):
        resp, img = self.request("GET", "/layout/preview/chessheat_live.png?room=standby")
        self.assertEqual((resp.status, resp.getheader("Content-Type"), img), (200, "image/png", b"\x89PNG fake"))
        self.request("GET", "/layout/preview/chessheat_live.png?room=standby")
        self.assertEqual(self.rendered, [("chessheat_live", "standby")], "cached")
        self.request("GET", "/layout/preview/chessheat_live.png?room=private")
        self.post("/action/guide-add", {"text": "New line"})
        self.request("GET", "/layout/preview/chessheat_live.png?room=standby")
        self.assertEqual(self.rendered, [("chessheat_live", "standby"), ("chessheat_live", "private"),
                                         ("chessheat_live", "standby")], "re-rendered after the guide changed")
        for path in ("/layout/preview/stage_first.png", "/layout/preview/chessheat_live.png?room=public",
                     "/layout/preview/..%2Fconfig.png"):
            self.assertEqual(self.request("GET", path)[0].status, 404, path)
        resp, _ = self.request("GET", "/layout/preview/chessheat_live.png", cookie=False)
        self.assertIn(resp.status, (302, 303, 401), "previews need the signed-in owner")

    def test_a_broken_layout_file_never_breaks_the_dashboard(self):
        with mock.patch.object(LM.LayoutStore, "effective", side_effect=RuntimeError("disk")):
            page = self.dashboard()
        self.assertIn("The layout settings could not be read (RuntimeError)", page)
        self.assertIn('id="status"', page)

    def test_the_real_preview_is_a_png_rendered_off_air(self):
        import time
        install_feed(self.home.paths.home, time.time())  # the child process reads the real clock
        self.app.layout_preview_renderer = self.app._render_layout_preview
        resp, img = self.request("GET", "/layout/preview/chessheat_live.png?room=private")
        self.assertEqual(resp.status, 200, img[:300])
        self.assertTrue(img.startswith(b"\x89PNG"), img[:40])
        self.assertEqual(self.home.decision().mode.value, "standby")
        self.assertFalse(list(self.home.paths.home.glob("*.png")), "no preview file is left behind")
        self.assertNotIn("layout.preview", self.home.paths.audit.read_text() if self.home.paths.audit.exists()
                         else "", "rendering a still is not an audited command")


if __name__ == "__main__":
    unittest.main()
