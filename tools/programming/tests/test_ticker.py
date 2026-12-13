"""Programmable ticker: kinds, expiry, rotation, sponsors, evergreen fallback and the guarded compiler."""
from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.jetson import box2_presentation
from tools.programming import schedule, ticker as K
from tools.programming import testkit
from tools.programming import text as T

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 18, 18, 0, tzinfo=TZ).timestamp()
DAY = 86400.0


class TickerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        (self.home / "box2-stream").mkdir()
        self.store = K.TickerStore(self.home / "box2-stream" / "messages.json")

    def tearDown(self):
        self._tmp.cleanup()

    def add(self, kind, text, **kw):
        kw.setdefault("now", NOW)
        if kind in K.EXPIRING and "end" not in kw:
            kw["end"] = NOW + DAY
        return self.store.add_entry(kind, text, **kw)

    def lines(self, at=NOW, **ctx):
        return K.compose(self.store.load(), at, K.TickerContext(**ctx))

    # ---------------------------------------------------------------------------------- validation
    def test_kind_rules(self):
        with self.assertRaises(K.TickerError):
            self.store.add_entry("evergreen", "Box 2 at Canton Refinery", end=NOW + DAY, now=NOW)
        for kind in ("announcement", "promo"):
            with self.assertRaisesRegex(K.TickerError, "must expire"):
                self.store.add_entry(kind, "Something", now=NOW)
        with self.assertRaisesRegex(K.TickerError, "90 days"):
            self.add("promo", "Too long", end=NOW + 91 * DAY)
        with self.assertRaisesRegex(K.TickerError, "consent"):
            self.add("performer", "Catch Sam next week")
        with self.assertRaisesRegex(K.TickerError, "every"):
            self.add("promo", "x", every=3)
        with self.assertRaises(K.TickerError):
            self.add("bogus", "x")

    def test_text_rules(self):
        for bad in ("NOW ON STAGE: someone", "Call 330-555-0100", "Write to someone@example.com",
                    "See https://evil.example.com"):
            with self.assertRaises(T.ContentError):
                self.add("evergreen", bad)
        self.add("evergreen", "Watch at twitch.tv/cantonrefinery")
        self.assertEqual(K.performer_text("Sam", [("Instagram", "@sam_jokes")], "Fri Dec 19 at Box 2"),
                         "Catch Sam (@sam_jokes on Instagram) next: Fri Dec 19 at Box 2")
        with self.assertRaisesRegex(Exception, "web address"):
            K.performer_text("Sam", [("Instagram", "@sam.jokes")])

    # -------------------------------------------------------------------------------- composition
    def test_evergreen_fallback_and_expiry(self):
        self.assertEqual(self.lines(), list(K.FALLBACK))
        self.add("evergreen", "Box 2 comedy at Canton Refinery")
        self.add("announcement", "Holiday show Dec 19", end=NOW + 3600)
        self.assertEqual(self.lines(), ["Holiday show Dec 19", "Box 2 comedy at Canton Refinery"])
        self.assertEqual(self.lines(at=NOW + 3600), ["Box 2 comedy at Canton Refinery"])   # expired: evergreen

    def test_hand_edited_row_cannot_bypass_rules(self):
        rows = [{"id": "1", "text": "Old Black Friday deal", "phases": list(K.PHASES), "kind": "promo",
                 "start_epoch": None, "end_epoch": None, "order": 10},
                {"id": "2", "text": "Sam", "phases": list(K.PHASES), "kind": "performer",
                 "start_epoch": None, "end_epoch": NOW + DAY, "order": 20},
                {"id": "3", "text": "NOW ON STAGE: Sam", "phases": list(K.PHASES), "kind": "evergreen",
                 "start_epoch": None, "end_epoch": None, "order": 30}]
        self.assertEqual(K.compose(rows, NOW, K.TickerContext()), list(K.FALLBACK))

    def test_rows_from_the_existing_console_keep_working(self):
        legacy = box2_presentation.MessageStore(self.home / "box2-stream" / "messages.json")
        legacy.add("Box 2 comedy every night but Tuesday", now=NOW)
        legacy.add("Holiday show Dec 19", end=NOW + 3600, now=NOW)
        self.assertEqual(self.lines(), ["Holiday show Dec 19", "Box 2 comedy every night but Tuesday"])
        self.assertEqual(self.lines(at=NOW + 3600), ["Box 2 comedy every night but Tuesday"])

    def test_promos_rotate_two_per_cycle(self):
        for k in range(4):
            self.add("promo", f"Promo {k}")
        seen = set()
        for cycle in range(4):
            got = [x for x in self.lines(at=NOW + cycle * K.ROTATE_S) if x.startswith("Promo")]
            self.assertEqual(len(got), 2)
            seen.update(got)
        self.assertEqual(seen, {f"Promo {k}" for k in range(4)})

    def test_sponsor_every_n_lines(self):
        for k in range(6):
            self.add("evergreen", f"Evergreen {k}")
        self.add("sponsor", "Brought to you by yurrmom.com", every=3, end=None)
        got = self.lines()
        self.assertEqual(got.count("Brought to you by yurrmom.com"), 2)
        self.assertEqual(got[0], "Brought to you by yurrmom.com")
        self.assertEqual(got[4], "Brought to you by yurrmom.com")

    def test_segment_scoped_and_now_line_only_from_engine(self):
        self.add("evergreen", "Box 2")
        self.add("announcement", "Vote for your favourite mother", program_segments=["roasts"])
        self.assertNotIn("Vote for your favourite mother", self.lines(phase=K.LIVE))
        got = self.lines(phase=K.LIVE, program_segment="roasts", now_title="Yurrmom Roasts")
        self.assertEqual(got[:2], ["NOW: YURRMOM ROASTS", "Vote for your favourite mother"])
        self.assertNotIn("NOW: YURRMOM ROASTS", self.lines(phase=K.LIVE, now_title="Yurrmom Roasts"))

    def test_guide_lines_from_schedule(self):
        sched = schedule.ProgramSchedule.from_dict(testkit.friday_schedule())
        guide = sched.guide_lines(NOW)
        self.assertEqual(guide[0], "TONIGHT: 8:50 PM OPENING | 9:00 PM YURRMOM NEWSROOM")
        self.assertTrue(all(not g.startswith("NOW") for g in guide))
        late = datetime(2026, 12, 18, 21, 20, tzinfo=TZ).timestamp()
        self.assertEqual(sched.guide_lines(late)[0], "TONIGHT: 9:45 PM PICTURE THIS | 10:15 PM AFTER HOURS")
        self.add("evergreen", "Box 2")
        self.assertEqual(K.legacy_lines(self.store.load(), NOW, guide)[0], guide[0])

    # ------------------------------------------------------------------------------- the compiler
    def ticker_file(self, data=None, mode=0o640):
        p = self.home / "box2-stream" / "ticker.json"
        p.write_text(json.dumps(data if data is not None else {
            "messages": ["BLACK FRIDAY at Box 2"], "seasonal_theme": "classic", "privacy_mode": "auto",
            "privacy_placeholder": {"enabled": True}, "onstage_level": 0.2}))
        os.chmod(p, mode)
        return p

    def test_apply_keeps_other_keys_mode_and_backs_up(self):
        p = self.ticker_file()
        before = json.loads(p.read_text())
        backups = self.home / "box2-programming" / "ticker-backups"
        res = K.apply_legacy(p, ["Box 2 comedy at Canton Refinery"], backups, self.home, now=NOW)
        after = json.loads(p.read_text())
        self.assertTrue(res.changed)
        self.assertEqual(after["messages"], ["Box 2 comedy at Canton Refinery"])
        self.assertEqual({k: v for k, v in after.items() if k != "messages"},
                         {k: v for k, v in before.items() if k != "messages"})
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o640)
        bk = Path(res.backup)
        self.assertEqual(json.loads(bk.read_text()), before)
        self.assertEqual(stat.S_IMODE(bk.stat().st_mode), 0o600)
        again = K.apply_legacy(p, ["Box 2 comedy at Canton Refinery"], backups, self.home, now=NOW + 1)
        self.assertFalse(again.changed)
        self.assertEqual(len(list(backups.glob("ticker-*.json"))), 1)
        K.restore_legacy(p, backups, self.home)
        self.assertEqual(json.loads(p.read_text()), before)

    def test_apply_refuses_damaged_files_and_dry_run_writes_nothing(self):
        backups = self.home / "b"
        with self.assertRaisesRegex(K.TickerError, "does not exist"):
            K.apply_legacy(self.home / "box2-stream" / "ticker.json", ["x"], backups, self.home)
        p = self.home / "box2-stream" / "ticker.json"
        p.write_text("{broken")
        with self.assertRaisesRegex(K.TickerError, "not valid JSON"):
            K.apply_legacy(p, ["x"], backups, self.home)
        self.assertEqual(p.read_text(), "{broken")
        p = self.ticker_file([1, 2])
        with self.assertRaisesRegex(K.TickerError, "not a JSON object"):
            K.apply_legacy(p, ["x"], backups, self.home)
        p = self.ticker_file()
        raw = p.read_bytes()
        res = K.apply_legacy(p, ["Box 2"], backups, self.home, dry_run=True)
        self.assertTrue(res.changed)
        self.assertEqual(p.read_bytes(), raw)
        self.assertFalse(backups.exists())
        with self.assertRaises(Exception):
            K.apply_legacy(p, ["NOW ON STAGE: Sam"], backups, self.home)
        self.assertEqual(p.read_bytes(), raw)

    def test_apply_refuses_during_a_guarded_install(self):
        p = self.ticker_file()
        raw = p.read_bytes()
        rec = self.home / "box2-showstart-install"
        rec.mkdir()
        (rec / "checkpoints.jsonl").write_text(json.dumps({"state": "hotfix"}) + "\n"
                                               + json.dumps({"state": "preserved"}) + "\n")
        with self.assertRaisesRegex(K.TickerError, "guarded install"):
            K.apply_legacy(p, ["Box 2"], self.home / "b", self.home)
        self.assertEqual(p.read_bytes(), raw)
        with open(rec / "checkpoints.jsonl", "a") as f:
            f.write(json.dumps({"state": "restarted"}) + "\n")
        self.assertTrue(K.apply_legacy(p, ["Box 2"], self.home / "b", self.home).changed)

    # ------------------------------------------------------------------------------------ proposal
    NOT_YET = ("NEWSROOM", "ROAST", "PICTURE THIS", "IMPROV", "BOOK", "SUBMIT", "TONIGHT", "WALK", "PARKING",
               "ADDRESS", "FREE", "CLIP", "NOW ON STAGE")

    def test_proposal_lines_follow_the_rules_and_advertise_nothing_unoperational(self):
        lines, deferred = K.load_proposal()
        self.assertGreaterEqual(len(lines), 8)
        for p in lines:
            self.assertIn(p.kind, ("evergreen", "sponsor"))
            self.assertTrue(p.basis, p.key)
            for word in self.NOT_YET:
                self.assertNotIn(word, p.text.upper(), p.key)
        self.assertIn("friday-lineup", deferred)
        self.assertIn("booking", deferred)
        show = next(p for p in lines if p.key == "show-nights")
        self.assertTrue(any("show-start" in c for c in show.confirm))

    def test_adopt_by_key_once_and_never_deferred(self):
        out = K.adopt(self.store, ["tagline", "sponsor", "tagline"], now=NOW)
        self.assertEqual([o[0] for o in out], ["tagline", "sponsor"])
        rows = self.store.load()
        self.assertEqual(sorted(r["proposal_key"] for r in rows), ["sponsor", "tagline"])
        self.assertEqual(next(r for r in rows if r["kind"] == "sponsor")["every"], 5)
        self.assertEqual(K.adopt(self.store, ["tagline"], now=NOW), [("tagline", "already adopted")])
        for bad, msg in ((["booking"], "deferred"), (["nope"], "not a proposed line"),
                         (["twitch", "booking"], "deferred")):
            with self.assertRaises(K.TickerError) as cm:
                K.adopt(self.store, bad, now=NOW)
            self.assertIn(msg, str(cm.exception))
        self.assertEqual(len(self.store.load()), 2)                   # a refused call adds nothing
        self.assertIn("EVERYBODY STARTS SOMEWHERE. START HERE.", self.lines())

    def test_proposal_file_is_checked(self):
        bad = self.home / "bad.json"
        data = json.loads(K.PROPOSAL.read_text())
        data["lines"].append(dict(data["lines"][0], key="x", text="NOW ON STAGE: SOMEONE"))
        bad.write_text(json.dumps(data))
        with self.assertRaises(T.ContentError):
            K.load_proposal(bad)
        data["lines"][-1] = dict(data["lines"][0], key="y", kind="promo")
        bad.write_text(json.dumps(data))
        with self.assertRaises(K.TickerError):
            K.load_proposal(bad)

    def test_cli_end_to_end(self):
        env = {"BOX2_HOME_DIR": str(self.home)}
        old = os.environ.copy()
        os.environ.update(env)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(K.main(["evergreen", "Box 2 comedy at Canton Refinery"]), 0)
                self.assertEqual(K.main(["sponsor", "Brought to you by yurrmom.com", "--every", "4"]), 0)
                self.assertEqual(K.main(["list"]), 0)
            self.assertIn("sponsor", out.getvalue())
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(K.main(["promo", "No expiry"]), 2)
            self.assertIn("must expire", err.getvalue())
            p = self.ticker_file()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(K.main(["apply"]), 0)
            self.assertEqual(json.loads(p.read_text())["messages"],
                             ["Brought to you by yurrmom.com", "Box 2 comedy at Canton Refinery"])
        finally:
            os.environ.clear()
            os.environ.update(old)


if __name__ == "__main__":
    unittest.main()
