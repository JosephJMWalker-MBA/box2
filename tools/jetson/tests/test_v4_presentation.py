"""Issue #11 / V4: mode-aware broadcast presentation.

The planner (themes that retire, house programming identical in standby and private, the live lower third and
"between sets"), broadcast-safe text and link allow-list, owner messages (windows, order, phases, expiry), the
caption-safe layout, the countdown to the real next show (DST), the gateway and CLI message commands, the
ticker and countdown overlays and the stream's plan hook (including its neutral fallback).
"""
import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_authority as ba  # noqa: E402
import box2_control  # noqa: E402
import box2_gateway as gw  # noqa: E402
import box2_message_cli  # noqa: E402
import box2_presentation as pr  # noqa: E402

M = ba.OperatingMode
NY = ZoneInfo("America/New_York")
HOUSE_MODES = (M.STANDBY, M.PRIVATE, M.PRIVATE_REHEARSAL, M.OFF)
BF_TICKER = {"seasonal_theme": "black_friday",
             "messages": ["NOW ON STAGE: Open Mic Comedy Session", "BOOK STAGE TIME: https://box2.yurrmom.com",
                          "UP NEXT: Comedians In The Box", "BLACK FRIDAY DOORBUSTER: two drink minimum"],
             "privacy_placeholder": {}}
BF_JOKES = {"seasonal_greeting": "Happy Black Friday from BOX 2!",
            "jokes": ["My Black Friday haul was a parking ticket.", "I tried stand-up once. Sat down after."]}
PERFORMING = pr.StageView("performing", "Jo Q", elapsed_s=192, allotted_s=600, next_performer="Sam R")


def ts(y, mo, d, h=12, mi=0, tz=NY):
    return datetime(y, mo, d, h, mi, tzinfo=tz).timestamp()


class ThemeTests(unittest.TestCase):
    def test_black_friday_retires_after_cyber_monday_and_takes_its_jokes_with_it(self):
        sched = ba.ShowSchedule()
        p = pr.plan(ts(2026, 12, 5), M.STANDBY, None, BF_TICKER, BF_JOKES, [], sched)
        self.assertEqual(p.theme, "classic")
        self.assertIn("retired", p.theme_note)
        text = " ".join(p.messages).lower()
        self.assertNotIn("black friday", text)
        self.assertNotIn("doorbuster", text)
        self.assertIn("I tried stand-up once. Sat down after.", p.messages, "theme-free jokes stay")
        self.assertEqual(p.badge, "STAGE STANDBY")
        during = pr.plan(ts(2026, 11, 27), M.STANDBY, None, BF_TICKER, BF_JOKES, [], sched)
        self.assertEqual(during.theme, "black_friday")
        self.assertEqual(during.messages[0], "Happy Black Friday from BOX 2!")
        self.assertEqual(during.badge, "BLACK FRIDAY | STANDBY")

    def test_windows_follow_thanksgiving_each_year_and_until_overrides(self):
        self.assertEqual(pr.thanksgiving(2026), date(2026, 11, 26))
        self.assertEqual(pr.thanksgiving(2027), date(2027, 11, 25))
        tg = {"seasonal_theme": "thanksgiving"}
        self.assertEqual(pr.effective_theme(tg, date(2026, 11, 29))[0], "thanksgiving")
        self.assertEqual(pr.effective_theme(tg, date(2026, 11, 30))[0], "classic")
        self.assertEqual(pr.effective_theme(tg, date(2027, 11, 28))[0], "thanksgiving")
        self.assertEqual(pr.effective_theme({"seasonal_theme": "black_friday"}, date(2026, 11, 30))[0], "black_friday")
        self.assertEqual(pr.effective_theme({"seasonal_theme": "black_friday"}, date(2026, 12, 1))[0], "classic")
        until = {"seasonal_theme": "black_friday", "seasonal_theme_until": "2026-12-06"}
        self.assertEqual(pr.effective_theme(until, date(2026, 12, 6))[0], "black_friday", "the owner's date wins")
        self.assertEqual(pr.effective_theme(until, date(2026, 12, 7))[0], "classic")
        bad = pr.effective_theme({"seasonal_theme": "black_friday", "seasonal_theme_until": "soon"}, date(2026, 11, 27))
        self.assertEqual(bad[0], "classic")
        self.assertEqual(pr.effective_theme({"seasonal_theme": "BF"}, date(2026, 11, 27))[0], "black_friday")
        self.assertEqual(pr.effective_theme({}, date(2026, 11, 27)), ("classic", ""))


class PrivacyTests(unittest.TestCase):
    def test_every_house_mode_looks_identical_even_with_stage_data_present(self):
        sched = ba.ShowSchedule()
        for now in (ts(2026, 12, 5, 15), ts(2026, 12, 5, 22, 30), ts(2026, 12, 6, 1, 30)):
            plans = [pr.plan(now, m, PERFORMING, BF_TICKER, BF_JOKES, ["Book at box2.yurrmom.com"], sched)
                     for m in HOUSE_MODES]
            self.assertEqual(len({json.dumps(p.as_dict(), sort_keys=True) for p in plans}), 1)
            self.assertEqual(len({tuple(p.messages) for p in plans}), 1)
            for p in plans:
                self.assertEqual(p.phase, pr.HOUSE)
                self.assertIsNone(p.lower_third)
                text = " ".join(p.messages + [p.badge]).lower()
                for word in ("jo q", "sam r", "on stage", "up next", "private", "rehears", "record"):
                    self.assertNotIn(word, text)

    def test_legacy_live_claims_never_reach_the_ticker(self):
        for mode, stage in ((M.STANDBY, None), (M.PUBLIC_STAGE, None), (M.PUBLIC_STAGE, PERFORMING)):
            p = pr.plan(ts(2026, 12, 5, 22), mode, stage, BF_TICKER, {}, [], ba.ShowSchedule())
            claims = [m for m in p.messages if pr.LIVE_CLAIM.match(m)]
            if stage is None:
                self.assertEqual(claims, [], mode)
            else:
                self.assertEqual(claims, ["NOW ON STAGE: Jo Q", "UP NEXT: Sam R"], "only the stage manager's data")


class PhaseTests(unittest.TestCase):
    def test_live_phase_leads_with_the_performer_and_shows_the_set_timer(self):
        p = pr.plan(ts(2026, 12, 5, 22), M.PUBLIC_STAGE, PERFORMING, BF_TICKER, BF_JOKES, ["Tip the bartender"],
                    ba.ShowSchedule())
        self.assertEqual((p.phase, p.badge), (pr.LIVE, "LIVE COMEDY"))
        self.assertEqual(p.messages[:2], ["NOW ON STAGE: Jo Q", "UP NEXT: Sam R"])
        self.assertNotIn("I tried stand-up once. Sat down after.", p.messages, "no jokes under someone's set")
        self.assertEqual(p.lower_third, {"name": "Jo Q", "elapsed": "3:12", "allotted": "10:00", "over": False})
        self.assertIsNone(p.countdown_epoch)
        hidden = pr.plan(ts(2026, 12, 5, 22), M.PUBLIC_REHEARSAL, PERFORMING, {}, {}, [], None,
                         settings={"show_allotted": False})
        self.assertEqual(hidden.lower_third["allotted"], "")
        over = pr.plan(ts(2026, 12, 5, 22), M.PUBLIC_STAGE,
                       pr.StageView("wrapup", "Jo Q", elapsed_s=640, allotted_s=600), {}, {}, [], None)
        self.assertTrue(over.lower_third["over"])
        self.assertEqual(over.lower_third["elapsed"], "10:40")

    def test_between_sets_shows_who_is_next_and_promos(self):
        st = pr.StageView("between", next_performer="Sam R", promos=["Jo Q: next show Dec 12 at box2.yurrmom.com"])
        p = pr.plan(ts(2026, 12, 5, 22), M.PUBLIC_STAGE, st, {}, BF_JOKES, ["Tip the bartender"], ba.ShowSchedule())
        self.assertEqual((p.phase, p.badge), (pr.BETWEEN, "BETWEEN SETS"))
        self.assertEqual(p.messages[:2], ["UP NEXT: Sam R", "Jo Q: next show Dec 12 at box2.yurrmom.com"])
        self.assertIsNone(p.lower_third)
        unnamed = pr.plan(ts(2026, 12, 5, 22), M.PUBLIC_STAGE, pr.StageView("performing", "", 30, 600), {}, {}, [], None)
        self.assertEqual(unnamed.phase, pr.LIVE, "a set without an opted-in name is still live")
        self.assertEqual(unnamed.lower_third["name"], "", "timer only; the lower third says ON STAGE")
        self.assertFalse(any("NOW ON STAGE" in m for m in unnamed.messages))


class SafeTextTests(unittest.TestCase):
    def test_text_is_one_printable_line_with_allowed_links_only(self):
        self.assertEqual(pr.safe_text("  “Café”  night —\nfun\t "), '"Cafe" night - fun')
        self.assertEqual(pr.safe_text("Watch twitch.tv/cantonrefinery"), "Watch twitch.tv/cantonrefinery")
        self.assertEqual(pr.safe_text("https://www.twitch.tv/x"), "https://www.twitch.tv/x")
        for bad in ("", "   ", "\x00\x01", "😀😀"):
            with self.assertRaises(ValueError):
                pr.safe_text(bad)
        with self.assertRaisesRegex(ValueError, "141 characters"):
            pr.safe_text("x" * 141)
        for bad in ("go to evil.example.com", "http://box2.yurrmom.com.evil.io/x", "HTTPS://BIT.LY/abc",
                    "twitch.tv.example.net"):
            with self.assertRaisesRegex(ValueError, "links may only point"):
                pr.safe_text(bad)
        self.assertEqual(pr.display_name("<b>Jo</b>‮"), "<b>Jo</b>", "drawn as text, never markup")
        self.assertEqual(pr.display_name("visit evil.example.com"), "", "no links in names")
        self.assertEqual(len(pr.display_name("N" * 80)), 0, "over-long names are refused, not cut mid-word")


class MessageStoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.store = pr.MessageStore(self.dir / "messages.json")

    def test_windows_order_phases_and_private_file(self):
        now = 1_800_000_000.0
        self.store.add("Third", order=30, end=now + 3600, now=now)
        self.store.add("First", order=10, end=now + 3600, now=now)
        self.store.add("Later", start=now + 600, end=now + 3600, order=5, now=now)
        self.store.add("Live only", phases=["live"], end=now + 3600, order=1, now=now)
        self.assertEqual(self.store.active(now, pr.HOUSE), ["First", "Third"])
        self.assertEqual(self.store.active(now + 700, pr.HOUSE), ["Later", "First", "Third"])
        self.assertEqual(self.store.active(now, pr.LIVE), ["Live only", "First", "Third"])
        self.assertEqual(self.store.active(now + 3600, pr.HOUSE), [], "every message expires")
        self.assertEqual(stat.S_IMODE(os.stat(self.dir / "messages.json").st_mode), 0o600)
        self.assertTrue(self.store.remove("1"))
        self.assertFalse(self.store.remove("1"))
        with self.assertRaises(ValueError):
            self.store.add("x", phases=["private"], now=now)
        with self.assertRaises(ValueError):
            self.store.add("x", start=now + 10, end=now + 5, now=now)

    def test_a_hand_edited_file_cannot_bypass_the_checks(self):
        (self.dir / "messages.json").write_text(json.dumps({"messages": [
            {"id": "1", "text": "Visit evil.example.com", "phases": ["house"]},
            {"id": "2", "text": "x" * 500, "phases": ["house"]},
            {"id": "3", "text": "Fine", "phases": ["house"], "order": "nonsense-but-handled" and 3},
            {"text": "no id", "phases": ["house"]}]}))
        self.assertEqual(self.store.active(0, pr.HOUSE), ["Fine"])
        (self.dir / "messages.json").write_text("{not json")
        self.assertEqual(self.store.active(0, pr.HOUSE), [])


class LayoutTests(unittest.TestCase):
    def test_the_lower_third_never_covers_captions_the_header_or_the_pip(self):
        for out_w, out_h in ((1280, 720), (1920, 1080)):
            top = int(round(110 * out_h / 720))
            for font in range(20, 69, 4):
                for margin in (0, 28, 60):
                    band = pr.caption_band(out_w, out_h, font, margin)
                    self.assertTrue(0 <= band[0] < band[2] <= out_w and band[3] <= out_h)
                    r = pr.lower_third_rect(out_w, out_h, top, band)
                    if r is None:
                        continue
                    self.assertFalse(pr.intersects(r, band), (out_w, font, margin))
                    self.assertGreater(r[1], top)
                    self.assertTrue(0 <= r[0] and r[2] <= out_w)
            band = pr.caption_band(out_w, out_h, 38, 28)
            r = pr.lower_third_rect(out_w, out_h, top, band)
            self.assertIsNotNone(r, "the default layout has room")
            self.assertIsNone(pr.lower_third_rect(out_w, out_h, top, band, avoid=[r]), "never drawn over the PiP")
            self.assertIsNone(pr.lower_third_rect(out_w, out_h, out_h - 10, band), "never over the header")

    def test_drawn_pixels_stay_inside_the_rect(self):
        import numpy as np
        frame = np.zeros((720, 1280, 3), np.uint8)
        band = pr.caption_band(1280, 720, 38, 28)
        r = pr.lower_third_rect(1280, 720, 110, band)
        lt = pr.LowerThird()
        self.assertTrue(lt.draw(frame, {"name": "Jo Q", "elapsed": "3:12", "allotted": "10:00", "over": False}, r))
        ys, xs = np.nonzero(frame.any(axis=2))
        self.assertTrue(r[0] <= xs.min() and xs.max() < r[2] and r[1] <= ys.min() and ys.max() < r[3])
        self.assertFalse(frame[band[1]:band[3], band[0]:band[2]].any(), "caption band untouched")
        self.assertFalse(lt.draw(frame, None, r))
        self.assertFalse(lt.draw(frame, {"name": "x", "elapsed": "0:01"}, None))


class CountdownTests(unittest.TestCase):
    def test_house_counts_down_to_the_real_next_show_across_dst(self):
        sched = ba.ShowSchedule()
        p = pr.plan(ts(2027, 3, 14, 3), M.STANDBY, None, {}, {}, [], sched)  # the night DST starts
        self.assertEqual(datetime.fromtimestamp(p.countdown_epoch, NY).strftime("%Y-%m-%d %H:%M %Z"),
                         "2027-03-14 21:00 EDT")
        p = pr.plan(ts(2026, 11, 1, 3), M.PRIVATE, None, {}, {}, [], sched)  # the night DST ends
        self.assertEqual(datetime.fromtimestamp(p.countdown_epoch, NY).strftime("%Y-%m-%d %H:%M %Z"),
                         "2026-11-01 21:00 EST")
        tue_off = ba.ShowSchedule(weekdays=frozenset({0, 2, 3, 4, 5, 6}))
        p = pr.plan(ts(2026, 12, 8, 12), M.STANDBY, None, {}, {}, [], tue_off)  # a Tuesday
        self.assertEqual(datetime.fromtimestamp(p.countdown_epoch, NY).strftime("%a %H:%M"), "Wed 21:00")
        booked = pr.plan(ts(2026, 12, 5, 12), M.STANDBY, None, {}, {}, [], sched, next_show_epoch=ts(2026, 12, 9, 20))
        self.assertEqual(booked.countdown_epoch, ts(2026, 12, 9, 20), "a known booked show wins")
        self.assertIsNone(pr.plan(ts(2026, 12, 5, 22), M.PUBLIC_STAGE, None, {}, {}, [], sched).countdown_epoch)

    def test_labels(self):
        now = ts(2026, 12, 5, 15)
        self.assertEqual(pr.showtime_label(ts(2026, 12, 5, 21), now, NY), "TONIGHT 9:00 PM EST")
        self.assertEqual(pr.showtime_label(ts(2026, 12, 5, 21), now, NY, compact=True), "TONIGHT 9PM")
        self.assertEqual(pr.showtime_label(ts(2026, 12, 6, 21, 30), now, NY, compact=True), "TOMORROW 9:30PM")
        self.assertEqual(pr.showtime_label(ts(2026, 12, 9, 21), now, NY), "WED 9:00 PM EST")
        self.assertEqual(pr.showtime_label(ts(2027, 7, 9, 21), ts(2027, 7, 6), NY), "FRI 9:00 PM EDT")
        self.assertEqual(pr.showtime_label(now - 60, now, NY), "NOW")


class GatewayMessageTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")
        self.t = 1_800_000_000.0
        self.g = gw.Gateway(self.home.paths, clock=lambda: self.t)

    def test_owner_adds_lists_and_removes_and_the_text_is_never_audited(self):
        owner = gw.Principal.owner("cli", "owner")
        r = self.g.execute(owner, "message.add", {"text": "Book at box2.yurrmom.com tonight", "phase": "house",
                                                  "hours": 6})
        self.assertTrue(r.ok, r.message)
        self.assertIn("Message 1 added (house", r.message)
        r = self.g.execute(owner, "message.list", {})
        self.assertIn("#1 [active; house; order 10] Book at box2.yurrmom.com tonight", r.message)
        store = gw.message_store(self.home.paths)
        self.assertEqual(store.active(self.t + 1, pr.HOUSE), ["Book at box2.yurrmom.com tonight"])
        self.assertEqual(store.active(self.t + 6 * 3600, pr.HOUSE), [])
        self.assertTrue(self.g.execute(owner, "message.remove", {"id": "1"}).ok)
        self.assertFalse(self.g.execute(owner, "message.remove", {"id": "1"}).ok)
        log = self.home.paths.audit.read_text()
        self.assertNotIn("Book at", log)
        self.assertIn('"command": "message.add"', log)

    def test_expiry_is_required_and_bounded_and_text_is_checked(self):
        owner = gw.Principal.owner("cli", "owner")
        for args, why in (({"text": "No end"}, "every message expires"),
                          ({"text": "Too long", "hours": 24 * 91}, "between"),
                          ({"text": "Far", "start_epoch": self.t + 100 * 86400, "hours": 1}, "next 90 days"),
                          ({"text": "Visit evil.example.com", "hours": 1}, "links may only point"),
                          ({"text": "x", "phase": "private", "hours": 1}, "phase must be one of")):
            r = self.g.execute(owner, "message.add", args)
            self.assertFalse(r.ok, args)
            self.assertIn(why, r.message)
        self.assertNotIn("evil.example.com", self.home.paths.audit.read_text())

    def test_remote_sources_need_the_message_grant(self):
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["gateway"] = {"sources": {"website": {"enabled": True}, "twitch": {"enabled": True}}}
        self.home.paths.config.write_text(json.dumps(cfg))
        web = gw.Principal("website", "website:host")
        mod = gw.Principal("twitch", "twitch:123", frozenset({"moderator"}))
        args = {"text": "Hello", "hours": 1}
        self.assertEqual(self.g.execute(web, "message.add", args).reason, "capability")
        self.assertEqual(self.g.execute(mod, "message.add", args).reason, "capability")
        self.g.ledger.grant("website:host", "message.post", "owner", self.t, self.t + 3600)
        r = self.g.execute(web, "message.add", args)
        self.assertTrue(r.ok, r.message)
        self.assertIn('"created_by": "website:website:host"', (self.home.paths.home / "messages.json").read_text())
        self.assertIsNone(gw.parse_chat("!b2 message hello"), "no chat grammar for free text")


class CliTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")
        self.c = box2_control.Control(self.home.paths, origin="cli")

    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = box2_message_cli.main(list(argv), self.c)
        return rc, buf.getvalue()

    def test_add_with_local_times_list_remove(self):
        day = (datetime.now(NY) + timedelta(days=2)).date()
        start, end = f"{day} 18:00", f"{day + timedelta(days=1)} 02:00"
        rc, out = self.run_cli("add", "Doors at 8:45", "--phase", "house", "--from", start, "--until", end,
                               "--order", "5")
        self.assertEqual(rc, 0, out)
        row = json.loads((self.home.paths.home / "messages.json").read_text())["messages"][0]
        self.assertEqual(datetime.fromtimestamp(row["start_epoch"], NY).strftime("%Y-%m-%d %H:%M"), start)
        self.assertEqual(datetime.fromtimestamp(row["end_epoch"], NY).strftime("%Y-%m-%d %H:%M"), end)
        self.assertIn("scheduled", self.run_cli("list")[1])
        self.assertEqual(self.run_cli("remove", "1")[0], 0)
        with self.assertRaises(box2_control.CommandError):
            self.run_cli("add", "x", "--until", "tomorrow")
        with self.assertRaises(box2_control.CommandError):
            self.run_cli("add", "No end")
        with self.assertRaises(box2_control.CommandError):
            self.run_cli("bogus")

    def test_preview_plan_uses_the_owner_files(self):
        (self.home.paths.home / "ticker.json").write_text(json.dumps(BF_TICKER))
        self.run_cli("add", "House note", "--phase", "house", "--hours", "2")
        p = box2_message_cli.preview_plan(self.c, "house", now=ts(2026, 12, 5, 15))
        self.assertEqual(p.messages[:2], ["House note", "BOOK STAGE TIME: https://box2.yurrmom.com"],
                         "owner messages first, then the ticker file; live claims dropped")
        p = box2_message_cli.preview_plan(self.c, "live", "Jo <Q>", "Sam")
        self.assertEqual(p.lower_third["name"], "Jo <Q>")
        self.assertEqual(p.messages[:2], ["NOW ON STAGE: Jo <Q>", "UP NEXT: Sam"])
        self.assertNotIn("House note", p.messages)
        with self.assertRaises(box2_control.CommandError):
            box2_message_cli.preview_plan(self.c, "private")


class OverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import box2_stream
        cls.bs = box2_stream

    def ticker(self, data):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        (d / "ticker.json").write_text(json.dumps(data))
        (d / "jokes.json").write_text(json.dumps(BF_JOKES))
        return self.bs.TickerOverlay(config_path=str(d / "ticker.json"), jokes_path=str(d / "jokes.json"))

    def test_the_ticker_draws_the_plan_and_restores_legacy_without_one(self):
        t = self.ticker(BF_TICKER)
        t._reload() if hasattr(t, "_reload") else None
        legacy = t.full_ticker_str
        p = pr.plan(ts(2026, 12, 5, 15), M.PRIVATE, PERFORMING, t.data, t.jokes_data, ["House note"], ba.ShowSchedule())
        t.set_plan(p)
        self.assertEqual(t.theme(), "classic")
        self.assertIn("House note", t.full_ticker_str)
        for gone in ("NOW ON STAGE", "UP NEXT", "Jo Q", "Black Friday"):
            self.assertNotIn(gone, t.full_ticker_str)
        t.set_plan(None)
        self.assertEqual(t.full_ticker_str, legacy, "no plan: the deployed behaviour")

    def test_preview_render_keeps_the_lower_third_off_the_captions(self):
        import numpy as np
        p = pr.plan(ts(2026, 12, 5, 22), M.PUBLIC_STAGE, PERFORMING, {}, {}, [], None)
        frame = self.bs.render_presentation_preview(p)
        band = pr.caption_band(1280, 720, 38, 28)
        r = pr.lower_third_rect(1280, 720, 110, band)
        self.assertGreater(int(np.abs(frame[r[1]:r[3], r[0]:r[2]].astype(int) - 38).sum()), 0, "lower third drawn")
        house = pr.plan(ts(2026, 12, 5, 15), M.STANDBY, None, {}, {}, [], ba.ShowSchedule())
        frame = self.bs.render_presentation_preview(house)
        self.assertEqual(int(np.abs(frame[r[1]:r[3], r[0]:r[2]].astype(int) - 38).sum()), 0, "nothing in house")

    def test_countdown_card_names_the_real_show(self):
        cd = self.bs.ShowtimeCountdownOverlay()
        _, _ = cd._build_card(3600, "classic", ("SAT 9:00 PM EST", "SAT 9PM"))
        _, _ = cd._build_card(130 * 3600, "black_friday", ("FRI 9:00 PM EST", "FRI 9PM"))
        _, _ = cd._build_card(0, "thanksgiving", None)  # legacy call shape still works

    def stream(self, mode, messages_raise=False):
        bs = self.bs
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        store = pr.MessageStore(d / "messages.json")
        store.add("House note", phases=["house"], end=4.1e9 - 1, now=1.7e9)
        if messages_raise:
            store.active = lambda *a: (_ for _ in ()).throw(RuntimeError("disk"))
        fake = SimpleNamespace(
            _plan=None, _plan_mono=-1e9, _plan_error_logged=False, current_mode=mode, schedule=ba.ShowSchedule(),
            ticker=bs.TickerOverlay(config_path=str(d / "none.json"), jokes_path=str(d / "none.json")),
            countdown_overlay=bs.ShowtimeCountdownOverlay(), presenter_messages=store, presentation_settings={},
            stats={}, program_runtime=bs.box2_profiles.ProgramRuntime(d))  # no program: the stand-up show
        fake._stage_view = lambda: PERFORMING
        fake._apply_program = lambda program, mono: None
        return fake

    def test_the_stream_hook_plans_by_mode_and_fails_neutral(self):
        bs = self.bs
        for mode in HOUSE_MODES:
            s = self.stream(mode)
            p = bs.DirectorStream._update_plan(s, 10.0)
            self.assertEqual(p.phase, pr.HOUSE)
            self.assertEqual(s.stats["presentation"]["phase"], "house")
            self.assertIn("House note", s.ticker.full_ticker_str)
            self.assertNotIn("Jo Q", s.ticker.full_ticker_str)
            self.assertEqual(s.countdown_overlay.target_epoch, p.countdown_epoch)
            self.assertIs(bs.DirectorStream._update_plan(s, 10.2), p, "throttled to 2 Hz")
        s = self.stream(M.PUBLIC_STAGE)
        p = bs.DirectorStream._update_plan(s, 10.0)
        self.assertEqual((p.phase, p.lower_third["name"]), (pr.LIVE, "Jo Q"))
        s = self.stream(M.PUBLIC_STAGE, messages_raise=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            p = bs.DirectorStream._update_plan(s, 10.0)
        self.assertEqual((p.phase, p.badge, p.lower_third), (pr.HOUSE, "STAGE STANDBY", None))
        self.assertIn("neutral house programming", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
