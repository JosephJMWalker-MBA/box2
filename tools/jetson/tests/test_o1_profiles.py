"""Issue #11 Oration and Programming Profiles, slice O1: the catalog, metadata and the program file.

Profiles come from data (built-in, overridden or extended by config.json); metadata is exactly what the
operator typed (never looked up or guessed; empty fields are not shown); public fields are broadcast-safe and
private fields never reach the on-air templates; readings need verified rights before a public program; news items
are labelled reported (with source and date), commentary or unverified. The presentation shows a live public
program only in a public mode, and the stand-up show is unchanged.
"""
import json
import os
import stat
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from tools.jetson.tests import m5_support as sup  # noqa: F401  (puts tools/jetson on sys.path)
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore  # noqa: F401

import box2_authority as ba  # noqa: E402
import box2_presentation as pr  # noqa: E402
import box2_profiles as bp  # noqa: E402

M = ba.OperatingMode
NY = ZoneInfo("America/New_York")
TODAY = date(2026, 12, 6)
NOW = datetime(2026, 12, 6, 15, 0, tzinfo=NY).timestamp()
HOUSE_MODES = (M.STANDBY, M.PRIVATE, M.PRIVATE_REHEARSAL, M.OFF)
SPOKEN = ("scripture", "literary", "book_club", "speech_practice", "public_address", "news")
SCRIPTURE = {"speaker": "Joseph", "book": "John", "chapter": "3", "verses": "16-21", "translation": "KJV",
             "rights": "public_domain", "rights_note": "KJV, public domain in the US", "notes": "breathe at verse 18"}
TICKER = {"messages": ["BOOK STAGE TIME: https://box2.yurrmom.com", "SPONSOR: YURRMOM.COM"]}
JOKES = {"jokes": ["I tried stand-up once. Sat down after."]}


def tmp_store(test):
    d = tempfile.TemporaryDirectory(prefix="box2-o1-")
    test.addCleanup(d.cleanup)
    return bp.ProgramStore(Path(d.name) / "home")


class CatalogTests(unittest.TestCase):
    def test_built_in_profiles_load_cleanly_and_standup_is_the_legacy_default(self):
        c = bp.load_catalog({})
        self.assertEqual(c.problems, [])
        self.assertEqual(c.ids()[0], "standup")
        self.assertTrue(c.require("standup").legacy)
        for pid in SPOKEN:
            p = c.require(pid)
            self.assertTrue(p.available, pid)
            self.assertFalse(p.legacy, pid)
            self.assertEqual(p.category, "oration", pid)
            self.assertFalse(p.stage_cues, f"{pid}: no automatic comedy wrap-up signals")
            self.assertFalse(p.ads, f"{pid}: no sponsor breaks during spoken word")
            self.assertIn(p.music_live, ("silence", "restrained"), pid)
            self.assertIsNotNone(p.palette, pid)
        for pid in ("piano", "product_review"):
            self.assertFalse(c.require(pid).available, pid)
            self.assertTrue(c.require(pid).unavailable_reason)

    def test_each_spoken_profile_looks_different(self):
        c = bp.load_catalog({})
        palettes = {pid: tuple(sorted(c.require(pid).palette.items())) for pid in SPOKEN}
        badges = {c.require(pid).badge for pid in SPOKEN}
        self.assertEqual(len(set(palettes.values())), len(SPOKEN))
        self.assertEqual(len(badges), len(SPOKEN))

    def test_config_overrides_a_built_in_and_adds_a_profile_without_code(self):
        cfg = {"programming": {"profiles": {
            "scripture": {"badge": "THE WORD", "palette": {"accent": "#ff0000"}},
            "sermon": {"extends": "scripture", "label": "Sermon", "badge": "SERMON",
                       "fields": ["speaker", "title", "book", "chapter", "notes"],
                       "lower_third": [[["{speaker}"]], [["{title}"]]], "ticker": [["SERMON: {title}"]],
                       "rights_required": False, "required_public": ["title"]},
            "poetry_night": {"extends": "literary", "label": "Poetry night", "badge": "POETRY NIGHT"}}}}
        c = bp.load_catalog(cfg)
        self.assertEqual(c.problems, [])
        s = c.require("scripture")
        self.assertEqual(s.badge, "THE WORD")
        self.assertEqual(s.palette["accent"], (0, 0, 255), "BGR")
        self.assertEqual(s.source, "built-in + config")
        sermon = c.require("sermon")
        self.assertEqual(sermon.category, "oration")
        self.assertEqual(sermon.music_live, "silence", "inherited from scripture")
        self.assertFalse(sermon.legacy)
        self.assertEqual(bp.lower_lines(sermon, {"speaker": "Rev. A", "title": "Grace"}), ["Rev. A", "Grace"])
        self.assertEqual(c.require("poetry_night").fields, c.require("literary").fields)

    def test_broken_configuration_is_reported_not_fatal(self):
        cfg = {"programming": {"default": "news", "profiles": {
            "standup": {"available": False},
            "orphan": {"extends": "nothing", "label": "Orphan"},
            "BadId": {"label": "x"},
            "leaky": {"extends": "speech_practice", "label": "Leaky",
                      "ticker": [["NOTES: {notes}"], ["{topic}"]], "palette": {"accent": "red", "glow": "#000000"},
                      "music": {"live": "loud"}, "captions": {"font_scale": 9}}}}}
        c = bp.load_catalog(cfg)
        text = "\n".join(c.problems)
        self.assertIn("default profile cannot be switched off", text)
        self.assertIn("extends 'nothing'", text)
        self.assertIn("BadId", text)
        self.assertIn("notes, which is not a public field", text)
        self.assertIn("not a colour", text)
        self.assertIn("glow is not a palette key", text)
        self.assertIn("'loud' is not one of", text)
        self.assertIn("clamped", text)
        self.assertEqual(c.default, "standup")
        self.assertTrue(c.require("standup").available)
        self.assertIsNone(c.get("orphan"))
        leaky = c.require("leaky")
        self.assertEqual(leaky.music_live, "standard")
        self.assertEqual(leaky.caption_font_scale, 1.4)
        lines = bp.ticker_lines(leaky, {"topic": "Budget", "notes": "PRIVATE NOTE"})
        self.assertEqual(lines, ["Budget"], "a template naming a private field is dropped")

    def test_camera_roles_are_owner_verified_and_never_the_standby_presets(self):
        c = bp.load_catalog({"camera_preset_roles": {"lectern": 19, "wide": 17, "cand": 18, "stage": 3, "bad": "x"}})
        self.assertEqual(c.camera_roles, {"lectern": 19})
        self.assertEqual(len(c.problems), 4)
        self.assertEqual(c.camera_preset(c.require("scripture").camera_role, 16), (16, "stage"))
        self.assertEqual(c.camera_preset("lectern", 16), (19, "lectern"))
        preset, why = c.camera_preset("balcony", 16)
        self.assertEqual(preset, 16)
        self.assertIn("no verified preset", why)


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.c = bp.load_catalog({})

    def test_public_fields_are_broadcast_safe_and_private_fields_keep_their_text(self):
        p = self.c.require("scripture")
        self.assertEqual(bp.validate_value(p, "translation", "“KJV”"), '"KJV"')
        with self.assertRaises(bp.ProfileError):
            bp.validate_value(p, "attribution", "see evil.example.com", link_domains=pr.DEFAULT_LINK_DOMAINS)
        self.assertEqual(bp.validate_value(p, "attribution", "box2.yurrmom.com/credits",
                                           link_domains=pr.DEFAULT_LINK_DOMAINS), "box2.yurrmom.com/credits")
        self.assertEqual(bp.validate_value(p, "notes", "Pause — breathe ✝"), "Pause — breathe ✝")
        with self.assertRaises(bp.ProfileError):
            bp.validate_value(p, "speaker", "x" * 41)
        with self.assertRaises(bp.ProfileError):
            bp.validate_value(p, "rights", "probably fine")
        self.assertEqual(bp.validate_value(p, "rights", "Public Domain"), "public_domain")
        with self.assertRaises(bp.ProfileError):
            bp.validate_value(p, "headline", "x")
        self.assertEqual(bp.validate_value(p, "speaker", "   "), "", "empty clears")
        sp = self.c.require("speech_practice")
        self.assertEqual(bp.validate_value(sp, "target_minutes", "7.0"), "7")
        with self.assertRaises(bp.ProfileError):
            bp.validate_value(sp, "target_minutes", "600")

    def test_news_items_are_sourced_dated_or_labelled(self):
        with self.assertRaisesRegex(bp.ProfileError, "source and the date"):
            bp.validate_news({"headline": "Council passes budget", "kind": "reported"}, TODAY)
        with self.assertRaisesRegex(bp.ProfileError, "future"):
            bp.validate_news({"headline": "x", "kind": "reported", "source": "AP", "date": "2026-12-25"}, TODAY)
        with self.assertRaisesRegex(bp.ProfileError, "no links"):
            bp.validate_news({"headline": "read more at evil.example.com", "kind": "commentary"}, TODAY)
        rep = bp.validate_news({"headline": "Council passes budget", "kind": "reported", "source": "AP",
                                "date": "2026-12-05", "url": "https://apnews.com/article/x"}, TODAY)
        self.assertEqual(bp.news_line(rep), "REPORTED BY AP, Dec 5: Council passes budget")
        self.assertEqual(bp.news_line(rep, ["apnews.com"]), "REPORTED BY AP, Dec 5: Council passes budget (apnews.com)")
        un = bp.validate_news({"headline": "Snow day rumoured", "kind": "unverified"}, TODAY)
        self.assertEqual(bp.news_line(un), "UNVERIFIED: Snow day rumoured")
        com = bp.validate_news({"headline": "Why the budget matters", "kind": "commentary"}, TODAY)
        self.assertEqual(bp.news_line(com), "COMMENTARY: Why the budget matters")

    def test_templates_show_only_what_was_typed(self):
        p = self.c.require("scripture")
        self.assertEqual(bp.lower_lines(p, SCRIPTURE), ["Joseph", "John 3:16-21 - KJV"])
        self.assertEqual(bp.lower_lines(p, {"book": "Psalms", "chapter": "23"}), ["Psalms 23"])
        self.assertEqual(bp.lower_lines(p, {}), ["SCRIPTURE READING"], "nothing typed: the profile name only")
        self.assertEqual(bp.ticker_lines(p, {"book": "Ruth"}), [], "no chapter: no reading line is invented")
        for pid in SPOKEN:
            prof = self.c.require(pid)
            text = " ".join(bp.lower_lines(prof, {}) + bp.ticker_lines(prof, {}))
            for bad in ("None", "Unknown", "{", "}", "N/A"):
                self.assertNotIn(bad, text, pid)

    def test_private_fields_never_reach_the_broadcast(self):
        for pid in SPOKEN:
            p = self.c.require(pid)
            meta = {f.name: f"SECRET-{f.name}" if f.kind == "text" else "" for f in p.fields if not f.public}
            meta.update({f.name: "Shown" for f in p.fields if f.public and f.kind == "text"})
            vals = bp.public_values(p, meta)
            self.assertFalse([k for k in vals if not p.field(k).public], pid)
            out = " ".join(bp.lower_lines(p, meta) + bp.ticker_lines(p, meta))
            self.assertNotIn("SECRET", out, pid)

    def test_a_hand_edited_value_is_rechecked_before_it_goes_on_air(self):
        p = self.c.require("public_address")
        meta = {"speaker": "A" * 300, "title": "Visit evil.example.com now", "event": "Town hall"}
        self.assertEqual(bp.lower_lines(p, meta, pr.DEFAULT_LINK_DOMAINS), ["Town hall"])

    def test_readings_need_verified_rights_only_to_go_public(self):
        p = self.c.require("scripture")
        draft = {"metadata": dict(SCRIPTURE, rights="unverified")}
        self.assertEqual(bp.readiness(p, draft, "private"), [])
        problems = bp.readiness(p, draft, "public")
        self.assertEqual(len(problems), 1)
        self.assertIn("rights for a public reading are not verified", problems[0])
        self.assertEqual(bp.readiness(p, {"metadata": SCRIPTURE}, "public"), [])
        self.assertIn("Book (e.g. John) is needed", bp.readiness(p, {"metadata": {"rights": "own_work"}}, "public")[0])
        self.assertEqual(bp.readiness(self.c.require("book_club"), {"metadata": {"work_title": "Middlemarch"}},
                                      "public"), [], "a discussion needs no rights setting")


class ProgramStoreTests(unittest.TestCase):
    def setUp(self):
        self.c = bp.load_catalog({})
        self.store = tmp_store(self)

    def test_program_file_is_private_and_select_keeps_shared_fields(self):
        bp.select(self.store, self.c, "scripture", "cli:owner", now=NOW)
        bp.set_fields(self.store, self.c, {"speaker": "Joseph", "book": "John", "notes": "private"}, "cli:owner",
                      now=NOW)
        self.assertEqual(stat.S_IMODE(os.stat(self.store.path).st_mode), 0o600)
        d = bp.select(self.store, self.c, "literary", "cli:owner", now=NOW + 1)
        self.assertEqual(d["metadata"], {"speaker": "Joseph", "notes": "private"})
        self.assertEqual(d["rev"], 3)
        with self.assertRaisesRegex(bp.ProfileError, "not available yet"):
            bp.select(self.store, self.c, "piano", "cli:owner")
        with self.assertRaisesRegex(bp.ProfileError, "no profile"):
            bp.select(self.store, self.c, "karaoke", "cli:owner")

    def test_set_fields_is_all_or_nothing(self):
        bp.select(self.store, self.c, "scripture", "cli:owner", now=NOW)
        with self.assertRaises(bp.ProfileError):
            bp.set_fields(self.store, self.c, {"book": "John", "rights": "maybe"}, "cli:owner")
        self.assertEqual(self.store.load()["draft"]["metadata"], {})
        bp.set_fields(self.store, self.c, {"book": "John"}, "cli:owner")
        bp.set_fields(self.store, self.c, {"book": ""}, "cli:owner")
        self.assertEqual(self.store.load()["draft"]["metadata"], {})

    def test_begin_end_and_metadata_clearing(self):
        with self.assertRaisesRegex(bp.ProfileError, "no profile is selected"):
            bp.begin(self.store, self.c, "private", "cli:owner")
        bp.select(self.store, self.c, "scripture", "cli:owner", now=NOW)
        bp.set_fields(self.store, self.c, dict(SCRIPTURE, rights="unverified"), "cli:owner", now=NOW)
        with self.assertRaisesRegex(bp.ProfileError, "Not ready: the rights"):
            bp.begin(self.store, self.c, "public", "cli:owner", now=NOW)
        live = bp.begin(self.store, self.c, "private", "cli:owner", now=NOW, session_id="s1")
        self.assertEqual(live["audience"], "private")
        self.assertIsNone(bp.public_view(self.c, live, NOW), "private practice is never shown on air")
        with self.assertRaisesRegex(bp.ProfileError, "already live"):
            bp.begin(self.store, self.c, "private", "cli:owner", now=NOW)
        self.assertIsNone(bp.end(self.store, "x", audience="public"), "audience filter")
        ended = bp.end(self.store, "practice finished", now=NOW + 60)
        self.assertEqual(ended["metadata"]["notes"], "breathe at verse 18")
        data = self.store.load()
        self.assertIsNone(data["live"])
        self.assertNotIn("metadata", json.dumps(data["ended"]))
        self.assertNotIn("breathe", json.dumps(data["ended"]))
        self.assertEqual(data["ended"][-1]["reason"], "practice finished")
        self.assertIsNotNone(data["draft"], "the draft stays for the next run")

    def test_public_view_and_the_websites_summary(self):
        bp.select(self.store, self.c, "scripture", "cli:owner", now=NOW)
        bp.set_fields(self.store, self.c, SCRIPTURE, "cli:owner", now=NOW)
        self.assertEqual(bp.summary(self.c, self.store.load(), "public"), {}, "a draft is never reported publicly")
        live = bp.begin(self.store, self.c, "public", "console:owner", now=NOW)
        v = bp.public_view(self.c, live, NOW + 0.4)
        self.assertEqual(v.badge, "SCRIPTURE READING")
        self.assertEqual(v.lower_lines, ["Joseph", "John 3:16-21 - KJV"])
        self.assertEqual(v.music_live, "silence")
        self.assertFalse(v.stage_cues)
        self.assertAlmostEqual(v.fade, 0.5, places=2)
        pub = bp.summary(self.c, self.store.load(), "public")
        self.assertEqual(pub, {"profile": "scripture", "label": "Scripture reading"})
        owner = bp.summary(self.c, self.store.load(), "owner")
        self.assertTrue(owner["draft"]["ready_public"])
        self.assertEqual(owner["live"]["audience"], "public")

    def test_standup_and_unknown_live_profiles(self):
        self.assertIsNone(bp.public_view(self.c, {"audience": "public", "profile": "standup"}, NOW))
        v = bp.public_view(self.c, {"audience": "public", "profile": "gone", "metadata": {"speaker": "X"}}, NOW)
        self.assertEqual((v.badge, v.lower_lines, v.ticker, v.music_live, v.stage_cues), ("LIVE", [], [], "silence", False))

    def test_snapshot_marks_every_field_and_says_nothing_was_verified(self):
        bp.select(self.store, self.c, "news", "cli:owner", now=NOW)
        bp.set_fields(self.store, self.c, {"speaker": "Jo", "segment": "Roundup", "notes": "n"}, "cli:owner", now=NOW)
        bp.add_news(self.store, self.c, {"headline": "Budget passes", "kind": "reported", "source": "AP",
                                         "date": "2026-12-05"}, "cli:owner", now=NOW, today=TODAY)
        snap = bp.snapshot(self.c.require("news"), self.store.load()["draft"], self.c)
        self.assertEqual(snap["metadata"]["notes"], {"value": "n", "public": False})
        self.assertEqual(snap["metadata"]["speaker"], {"value": "Jo", "public": True})
        self.assertEqual(snap["news"][0]["kind"], "reported")
        self.assertIn("did not look up", snap["metadata_note"])
        with self.assertRaisesRegex(bp.ProfileError, "no news item 3"):
            bp.remove_news(self.store, self.c, 3, "cli:owner")
        bp.select(self.store, self.c, "scripture", "cli:owner", now=NOW)
        with self.assertRaisesRegex(bp.ProfileError, "no news items"):
            bp.add_news(self.store, self.c, {"headline": "x", "kind": "commentary"}, "cli:owner", today=TODAY)


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.c = bp.load_catalog({})
        self.sched = ba.ShowSchedule()

    def view(self, pid, meta, news=()):
        return bp.view_for(self.c.require(pid), meta, list(news), NOW - 30, NOW)

    def test_standup_presentation_is_unchanged(self):
        for mode in (M.PUBLIC_STAGE, M.STANDBY):
            for stage in (None, pr.StageView("performing", "Jo Q", 192, 600, "Sam R")):
                a = pr.plan(NOW, mode, stage, TICKER, JOKES, ["Owner line"], self.sched)
                b = pr.plan(NOW, mode, stage, TICKER, JOKES, ["Owner line"], self.sched, program=None)
                self.assertEqual(a, b)
                self.assertNotIn("profile", a.as_dict())
                self.assertIsNone(a.palette)

    def test_house_programming_is_identical_whatever_program_is_live(self):
        v = self.view("scripture", SCRIPTURE)
        for mode in HOUSE_MODES:
            plain = pr.plan(NOW, mode, None, TICKER, JOKES, ["House line"], self.sched)
            with_program = pr.plan(NOW, mode, None, TICKER, JOKES, ["House line"], self.sched, program=v)
            self.assertEqual(plain, with_program, mode)
            self.assertEqual(pr.phase_for(mode, pr.StageView(), v), pr.HOUSE)

    def test_a_public_program_has_its_own_badge_ticker_lower_third_and_colours(self):
        v = self.view("scripture", SCRIPTURE)
        p = pr.plan(NOW, M.PUBLIC_STAGE, pr.StageView(promos=["@jo on IG"]), TICKER, JOKES,
                    ["Scoped message"], self.sched, program=v)
        self.assertEqual((p.phase, p.badge, p.profile, p.theme), (pr.LIVE, "SCRIPTURE READING", "scripture", "classic"))
        self.assertEqual(p.messages, ["NOW READING: John 3:16-21 (KJV)", "Scoped message"])
        text = " ".join(p.messages)
        for absent in ("SPONSOR", "BOOK STAGE TIME", "Sat down", "@jo"):
            self.assertNotIn(absent, text, "no venue lines, jokes or performer promos under a reading")
        self.assertEqual(p.lower_third["lines"], ["Joseph", "John 3:16-21 - KJV"])
        self.assertFalse(p.lower_third["over"])
        self.assertEqual(p.palette, self.c.require("scripture").palette)
        self.assertEqual(p.as_dict()["profile"], "scripture")
        self.assertEqual(pr.phase_for(M.PUBLIC_STAGE, pr.StageView(), v), pr.LIVE)

    def test_speech_practice_shows_elapsed_and_target_but_never_overtime(self):
        v = bp.view_for(self.c.require("speech_practice"), {"topic": "Budget", "target_minutes": "1"}, [], NOW - 75, NOW)
        p = pr.plan(NOW, M.PUBLIC_REHEARSAL, None, TICKER, JOKES, [], self.sched, program=v)
        self.assertEqual((p.lower_third["elapsed"], p.lower_third["allotted"], p.lower_third["over"]),
                         ("1:15", "1:00", False))

    def test_news_ticker_labels_each_item(self):
        items = [bp.validate_news({"headline": "Budget passes", "kind": "reported", "source": "AP",
                                   "date": "2026-12-05"}, TODAY),
                 bp.validate_news({"headline": "Snow day rumoured", "kind": "unverified"}, TODAY)]
        p = pr.plan(NOW, M.PUBLIC_STAGE, None, TICKER, JOKES, [], self.sched,
                    program=self.view("news", {"segment": "Roundup"}, items))
        self.assertEqual(p.messages, ["Roundup", "REPORTED BY AP, Dec 5: Budget passes", "UNVERIFIED: Snow day rumoured"])

    def test_owner_messages_can_be_scoped_to_programs(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        ms = pr.MessageStore(Path(d.name) / "messages.json")
        ms.add("For everyone", end=NOW + 3600, now=NOW)
        ms.add("Comedy only", end=NOW + 3600, now=NOW, profiles=["standup"])
        ms.add("Scripture only", end=NOW + 3600, now=NOW, profiles=["scripture"])
        self.assertEqual(ms.active(NOW, pr.LIVE), ["For everyone", "Comedy only"], "stand-up as before")
        self.assertEqual(ms.active(NOW, pr.LIVE, "scripture"), ["For everyone", "Scripture only"])
        self.assertEqual(ms.active(NOW, pr.LIVE, "scripture", scoped_only=True), ["Scripture only"])
        self.assertEqual(ms.active(NOW, pr.LIVE, "news", scoped_only=True), [])

    def test_program_lower_third_draws_in_its_colours_and_fades_in(self):
        import numpy as np
        v = self.view("news", {"speaker": "Jo", "segment": "A very long segment title that must be shortened to fit"})
        p = pr.plan(NOW, M.PUBLIC_STAGE, None, TICKER, JOKES, [], self.sched, program=v)
        rect = (20, 500, 450, 572)
        frame = np.zeros((720, 1280, 3), np.uint8)
        self.assertTrue(pr.LowerThird().draw(frame, p.lower_third, rect))
        self.assertGreater(int(frame[500:572, 20:450].sum()), 0)
        accent = self.c.require("news").palette["accent"]
        self.assertEqual(tuple(int(x) for x in frame[540, 21]), tuple(int(c * 0.85) for c in accent))
        unfaded = dict(p.lower_third, fade=0.0)
        frame2 = np.zeros((720, 1280, 3), np.uint8)
        pr.LowerThird().draw(frame2, unfaded, rect)
        self.assertEqual(int(frame2.sum()), 0, "fade 0: nothing yet")


if __name__ == "__main__":
    unittest.main()
