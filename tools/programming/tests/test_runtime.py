"""The command layer (one writer), the program-event ledger, the material export and spoken commands."""
from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.program_engine.engine import CommandRefused, Context
from tools.programming import engine as E
from tools.programming import ledger as L
from tools.programming import runtime as R
from tools.programming import schedule, testkit
from tools.programming import voice as V
from tools.stage_occupancy.policy import Authority

TZ = ZoneInfo("America/New_York")
PUB = Context("public_stage", "stage")
OK_MIC = Authority("public_stage", True, True)


def at(h, m, s=0):
    d = 18 if h >= 12 else 19
    return datetime(2026, 12, d, h, m, s, tzinfo=TZ).timestamp()


class Ctx:
    def __init__(self, ctx=PUB):
        self.ctx = ctx

    def __call__(self, now):
        return self.ctx


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.pkg_dir = testkit.make_package(self.base / "pkg")
        self.ctx = Ctx()
        sched = schedule.ProgramSchedule.from_dict(testkit.friday_schedule())
        self.rt = R.ProgramRuntime(self.base / "prog", self.ctx, sched)
        self.rt.load_package(self.pkg_dir, at(20, 0))
        self.night = self.base / "prog" / "ledger" / "2026-12-18.jsonl"

    def tearDown(self):
        self._tmp.cleanup()

    def ledger(self):
        return L.read(self.night)


class RuntimeTests(_Base):
    def test_files_are_private(self):
        self.rt.command("start", "roasts", now=at(21, 15))
        for p in (self.base / "prog", self.base / "prog" / "ledger"):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700)
        for p in (self.rt.state_path, self.night):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_scheduled_night_through_the_runtime(self):
        self.rt.command("arm", 120, now=at(20, 50))
        t = at(20, 50)
        while t <= at(22, 20):
            self.rt.tick(now=t)
            t += 5
        events = [(r["event"], r.get("segment")) for r in self.ledger() if r["event"] == "segment_started"]
        self.assertEqual(events, [("segment_started", "newsroom"), ("segment_started", "roasts"),
                                  ("segment_started", "picture-this")])
        self.assertTrue(all(r["session"] and r["package"] for r in self.ledger()))
        self.assertIsNone(self.rt.read_state()["segment"])

    def test_unknown_or_stale_context_is_not_presentable(self):
        fc = R.FileContext(self.base / "ctx.json")
        self.assertEqual(fc(at(21, 0)), R.UNKNOWN)
        (self.base / "ctx.json").write_text(json.dumps({"mode": "public_stage", "view": "stage", "t": at(21, 0)}))
        self.assertTrue(fc(at(21, 0, 2)).presentable)
        self.assertFalse(fc(at(21, 0, 30)).presentable)                  # stale
        (self.base / "ctx.json").write_text("{bad")
        self.assertFalse(fc(at(21, 0)).presentable)
        self.ctx.ctx = R.UNKNOWN
        with self.assertRaises(CommandRefused):
            self.rt.command("arm", 60, now=at(20, 50))

    def test_package_swap_refused_while_running_and_tampering_refused(self):
        self.rt.command("start", "roasts", now=at(21, 15))
        other = testkit.make_package(self.base / "other", roasts=2)
        with self.assertRaises(CommandRefused):
            self.rt.load_package(other, at(21, 16))
        self.rt.command("end", now=at(21, 17))
        self.rt.load_package(other, at(21, 18))
        (other / "roasts/01.jpg").write_bytes((other / "roasts/02.jpg").read_bytes())
        os.utime(other / "PACKAGE.json")                                  # the runtime re-verifies on change
        with self.assertRaisesRegex(CommandRefused, "refused"):
            self.rt.command("start", "roasts", now=at(21, 19))

    def test_improv_draw_is_recorded_and_history_avoids_repeats(self):
        self.rt.command("start", {"segment": "improv", "seed": 5}, now=at(22, 20))
        first = self.rt.read_state()["run"]["topics"]
        self.assertEqual(len(first), 10)
        self.rt.command("end", now=at(22, 50))
        self.rt.command("start", {"segment": "improv", "seed": 5}, now=at(22, 51))
        second = self.rt.read_state()["run"]["topics"]
        self.assertFalse(set(first) & set(second))
        seeds = [r.get("seed") for r in self.ledger() if r["event"] == "segment_started"]
        self.assertEqual(seeds, [5, 5])

    def test_cli(self):
        root = self.base / "cli"
        (self.base / "cli-ctx.json").write_text(json.dumps({"mode": "public_stage", "view": "stage",
                                                            "t": datetime.now().timestamp()}))
        args = ["--root", str(root), "--context-file", str(self.base / "cli-ctx.json")]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(R.main(args + ["load", str(self.pkg_dir)]), 0)
            self.assertEqual(R.main(args + ["start", "roasts"]), 0)
            self.assertEqual(R.main(args + ["goto", "3"]), 0)
            self.assertEqual(R.main(args + ["goto", "99"]), 2)
            self.assertEqual(R.main(args + ["start", "roasts", "bogus=1"]), 2)
            self.assertEqual(R.main(args + ["highlight", "good tag"]), 0)
            self.assertEqual(R.main(args + ["start", "picture-this"]), 0)
        self.assertIn("Yurrmom Roasts: item 3 of 6", out.getvalue())
        self.assertNotIn("pt/", out.getvalue())
        self.assertIn("there is no item 99", err.getvalue())


class LedgerTests(_Base):
    def run_roasts(self):
        self.rt.command("start", "roasts", now=at(21, 15))
        self.rt.command("score", 2, now=at(21, 15, 10))
        self.rt.highlight("great tag", now=at(21, 15, 20))
        self.rt.command("next", now=at(21, 15, 25))
        self.rt.tick(now=at(21, 15, 40))
        self.rt.command("hide", now=at(21, 15, 50))
        return [{"start_epoch": at(21, 15, 2), "end_epoch": at(21, 15, 6), "text": "first riff"},
                {"start_epoch": at(21, 15, 24), "end_epoch": at(21, 15, 27), "text": "straddles: midpoint in 2"},
                {"start_epoch": at(21, 15, 30), "end_epoch": at(21, 15, 33), "text": "second riff"},
                {"start_epoch": at(21, 16, 30), "end_epoch": at(21, 16, 33), "text": "after: not exported"}]

    def test_intervals_and_export_times_only_by_default(self):
        caps = self.run_roasts()
        recs = self.ledger()
        show = self.rt.show()
        session = recs[-1]["session"]
        data = L.export(recs, show, caps, session=session)
        self.assertEqual(data["format"], "box2-material-export")
        self.assertFalse(data["words_included"])
        self.assertIn("do not establish authorship", data["notice"])
        e1, e2 = data["entries"][:2]
        self.assertEqual((e1["item"], e1["start"], e1["end"]), ("r01", at(21, 15), at(21, 15, 25)))
        self.assertEqual(e1["prompt"]["origin"], "generated")
        self.assertEqual(e1["prompt"]["label"], "FICTIONAL - AI-GENERATED")
        self.assertEqual([c["event"] for c in e1["commands"]], ["scored"])
        self.assertEqual(e1["highlights"][0]["note"], "great tag")
        self.assertEqual(len(e1["transcript_refs"]), 1)
        self.assertNotIn("performer_words", e1)
        self.assertNotIn("first riff", json.dumps(data))
        self.assertEqual((e2["item"], e2["end"]), ("r02", at(21, 15, 50)))       # closed by hide
        self.assertEqual(len(e2["transcript_refs"]), 2)

    def test_export_words_only_with_consent_and_kept_apart(self):
        caps = self.run_roasts()
        recs = self.ledger()
        data = L.export(recs, self.rt.show(), caps, session=recs[-1]["session"], consent="owner's own set, Dec 18")
        e1 = data["entries"][0]
        self.assertEqual([w["text"] for w in e1["performer_words"]], ["first riff"])
        self.assertNotIn("text", e1["prompt"])                     # an image: no words of Box 2's own
        self.assertEqual(data["words_origin"], L.WORDS_ORIGIN)
        out = L.write_private(self.base / "exports" / "x.json", data)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        with self.assertRaises(Exception):
            L.export(recs, self.rt.show(), caps, session="s", consent="call 330-555-0100")

    def test_newsroom_export_keeps_sources(self):
        self.rt.command("start", {"segment": "newsroom", "number": 1}, now=at(21, 0))
        self.rt.command("next", now=at(21, 2))
        self.rt.command("end", now=at(21, 3))
        recs = self.ledger()
        data = L.export(recs, self.rt.show(), [], session=recs[-1]["session"])
        rep, sat = data["entries"]
        self.assertEqual(rep["prompt"]["origin"], "reported")
        self.assertEqual(rep["prompt"]["source"]["source_url"], "https://example.org/news/1")
        self.assertEqual(sat["prompt"]["origin"], "satire")
        self.assertEqual(sat["prompt"]["label"], "SATIRE - NOT A NEWS REPORT")

    def test_torn_line_is_skipped(self):
        self.run_roasts()
        with open(self.night, "a") as f:
            f.write('{"t": 1, "event": "item_sta')
        self.assertTrue(all("event" in r for r in L.read(self.night)))


class VoiceTests(_Base):
    def utt(self, text, t, source="stage_mic", authority=OK_MIC, occupancy="occupied"):
        return V.Utterance(t - 1.0, t, text, source, authority, occupancy)

    def test_parse(self):
        p = V.VoiceGate.parse
        self.assertEqual(p("Box Two, next!"), ("next", None))
        self.assertEqual(p("okay box 2 hold it"), ("hold", None))
        self.assertEqual(p("Shout out a topic"), ("topic", None))
        self.assertEqual(p("box two plus one"), ("score", 1))
        self.assertIsNone(p("so I told my mother box two next"))          # not near the start
        self.assertIsNone(p("box two next because I said so and more words"))   # a sentence, not a command
        self.assertIsNone(p("box two dance"))
        self.assertIsNone(p("next"))

    def test_authorization_is_required(self):
        g, ctx, now = V.VoiceGate(), PUB, at(21, 15, 10)
        cases = [
            (self.utt("box two next", now, source="room_mic"), "not the stage microphone"),
            (self.utt("box two next", now, authority=None), "authority unknown"),
            (self.utt("box two next", now, occupancy="vacant"), "stage vacant"),
            (self.utt("box two next", now, authority=Authority("private_rehearsal", True, True)), "private"),
            (self.utt("box two next", now, authority=Authority("public_stage", True, False)), "provenance"),
            (self.utt("box two next", now - 10), "stale"),
        ]
        for u, why in cases:
            d = g.decide(u, now, ctx)
            self.assertFalse(d.accepted)
            self.assertIn(why, d.reason)
        d = g.decide(self.utt("box two next", now), now, Context("public_stage", "privacy"))
        self.assertIn("not presentable", d.reason)

    def test_self_trigger_protection_and_rate(self):
        g, now = V.VoiceGate(), at(21, 15, 10)
        g.note_synthetic(now - 3, now - 0.5, "Your topic: box two next")
        self.assertIn("own sound", g.decide(self.utt("box two next", now), now, PUB).reason)
        g2 = V.VoiceGate()
        g2.note_synthetic(now - 20, now - 15, V.announcement("Box two hold", 1))
        self.assertIn("announced", g2.decide(self.utt("box two hold", now), now, PUB).reason)
        g3 = V.VoiceGate()
        self.assertTrue(g3.decide(self.utt("box two next", now), now, PUB).accepted)
        self.assertIn("repeated", g3.decide(self.utt("box two next", now + 1), now + 1, PUB).reason)
        accepted = sum(g3.decide(self.utt("box two next", now + 3 * k), now + 3 * k, PUB).accepted
                       for k in range(1, 15))
        self.assertEqual(accepted, V.RATE_MAX - 1)

    def test_run_executes_through_runtime_and_logs_without_words(self):
        g = V.VoiceGate()
        self.rt.command("start", "roasts", now=at(21, 15))
        d = V.run(g, self.rt, self.utt("box two next", at(21, 15, 5)), at(21, 15, 5))
        self.assertTrue(d.accepted)
        self.assertEqual(self.rt.read_state()["index"], 1)
        d = V.run(g, self.rt, self.utt("box two mark that", at(21, 15, 9)), at(21, 15, 9))
        self.assertTrue(d.accepted)
        d = V.run(g, self.rt, self.utt("shout out a topic", at(21, 15, 12)), at(21, 15, 12))
        self.assertFalse(d.accepted)                                   # roasts visible: no improv start
        recs = self.ledger()
        self.assertEqual([r["source"] for r in recs if r["event"] == "item_started"][-1], "voice")
        self.assertTrue(any(r["event"] == "highlight" and r["source"] == "voice" for r in recs))
        self.assertNotIn("box two", json.dumps(recs).lower())

    def test_voice_draws_and_advances_improv(self):
        g = V.VoiceGate()
        d = V.run(g, self.rt, self.utt("shout out a topic", at(22, 20)), at(22, 20))
        self.assertTrue(d.accepted)
        s = self.rt.read_state()
        self.assertEqual((s["segment"], s["index"]), ("improv", 0))
        V.run(g, self.rt, self.utt("shout out another topic", at(22, 25)), at(22, 25))
        self.assertEqual(self.rt.read_state()["index"], 1)


if __name__ == "__main__":
    unittest.main()
