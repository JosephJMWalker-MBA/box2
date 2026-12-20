"""The generic program engine: one clock for Newsroom, visual decks and Improv Arena (synthetic packages)."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.program_engine.engine import CommandRefused, Context
from tools.programming import engine as E
from tools.programming import package, schedule, testkit, topics

TZ = ZoneInfo("America/New_York")
PUB = Context("public_stage", "stage")
STANDBY = Context("standby", "standby")
PRIVATE = Context("private_rehearsal", "private")


def at(h, m, s=0, d=18):
    return datetime(2026, 12, d if h >= 12 else d + 1, h, m, s, tzinfo=TZ).timestamp()


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.pkg = package.load(testkit.make_package(Path(cls._tmp.name) / "pkg", video=True))
        cls.lib = topics.load_library()
        cls.show = E.Show(cls.pkg, cls.lib)
        sched = schedule.ProgramSchedule.from_dict(testkit.friday_schedule())
        cls.steps = E.schedule_steps(cls.show, sched.occurrences(date(2026, 12, 18)))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.s = E.initial_state("test")
        self.records = []

    def do(self, cmd, now, ctx=PUB, arg=None):
        self.s, recs = E.apply(self.s, self.show, cmd, now, ctx, arg=arg)
        self.records += recs
        return recs

    def run_until(self, start, end, ctx=PUB, step=1.0, steps=None):
        t = start
        while t <= end:
            self.s, recs = E.tick(self.s, self.show, t, ctx, self.steps if steps is None else steps)
            self.records += recs
            t += step
        return t

    def events(self, name):
        return [r for r in self.records if r["event"] == name]


class ScheduleTests(_Base):
    def test_friday_steps(self):
        got = [(s.id, datetime.fromtimestamp(s.at, TZ).strftime("%H:%M"), s.expected, s.segment, s.action)
               for s in self.steps]
        self.assertEqual(got, [("newsroom", "21:00", None, "newsroom", "start"),
                               ("roasts", "21:15", "newsroom", "roasts", "start"),
                               ("picture-this", "21:45", "roasts", "picture-this", "start"),
                               ("after-hours", "22:15", "picture-this", None, "end")])

    def test_unarmed_does_nothing(self):
        self.run_until(at(20, 55), at(22, 30), step=5)
        self.assertIsNone(self.s["segment"])
        self.assertEqual(self.records, [])

    def test_armed_friday_runs_and_ends_itself(self):
        self.do("arm", at(20, 50), STANDBY, 120)
        self.run_until(at(20, 50), at(22, 20), step=1)
        started = [(r["segment"], datetime.fromtimestamp(r["t"], TZ).strftime("%H:%M:%S"))
                   for r in self.events("segment_started")]
        self.assertEqual(started, [("newsroom", "21:00:00"), ("roasts", "21:15:00"), ("picture-this", "21:45:00")])
        self.assertEqual(self.events("program_ended")[-1]["how"], "scheduled")
        self.assertIsNone(self.s["segment"])
        self.assertFalse(E.resolve(self.s, self.show, at(22, 20)).visible)

    def test_short_segment_waits_for_its_slot(self):
        self.do("arm", at(20, 50), STANDBY, 120)
        self.run_until(at(20, 50), at(21, 30), step=1)
        self.assertEqual(self.s["segment"], "roasts")
        self.assertTrue(self.s["ended"])                       # the panel is clear, not on Picture This early
        self.assertFalse(E.resolve(self.s, self.show, at(21, 30)).visible)
        self.assertIn("waiting for the next scheduled segment", self.events("segment_complete")[-1]["reason"])

    def test_schedule_never_undoes_a_manual_change(self):
        self.do("arm", at(20, 50), STANDBY, 120)
        self.run_until(at(20, 50), at(21, 5), step=1)
        self.do("start", at(21, 5), arg="picture-this")
        self.run_until(at(21, 5), at(21, 20), step=1)          # roasts' step expects newsroom: it must not fire
        self.assertEqual(self.s["segment"], "picture-this")
        self.assertEqual(self.s["fired"]["roasts"], "missed")
        self.assertIn("expected newsroom", self.events("schedule_missed")[0]["reason"])

    def test_scheduled_start_needs_the_public_stage(self):
        self.do("arm", at(20, 50), STANDBY, 120)
        self.run_until(at(20, 50), at(21, 5), ctx=STANDBY, step=1)
        self.assertIsNone(self.s["segment"])
        self.assertEqual(self.s["fired"]["newsroom"], "missed")
        self.assertIn("mode standby", self.events("schedule_missed")[0]["reason"])

    def test_late_tick_inside_window_still_fires_outside_it_misses(self):
        self.do("arm", at(20, 50), STANDBY, 120)
        self.s, recs = E.tick(self.s, self.show, at(21, 1, 30), PUB, self.steps)
        self.assertEqual(self.s["segment"], "newsroom")
        s2 = E.initial_state("x")
        s2, _ = E.apply(s2, self.show, "arm", at(20, 50), STANDBY, arg=120)
        s2, recs = E.tick(s2, self.show, at(21, 2, 1), PUB, self.steps)
        self.assertIsNone(s2["segment"])
        self.assertEqual(s2["fired"]["newsroom"], "missed")

    def test_intermission_pauses_and_next_segment_still_starts(self):
        data = testkit.friday_schedule()
        data["blocks"][2]["end"] = "21:40"
        data["blocks"].insert(3, {"id": "break", "title": "Intermission", "kind": "intermission", "weekdays": ["fri"],
                                  "start": "21:40", "end": "21:45"})
        sched = schedule.ProgramSchedule.from_dict(data)
        steps = E.schedule_steps(self.show, sched.occurrences(date(2026, 12, 18)))
        self.assertIn(("break", "pause"), [(s.id, s.action) for s in steps])
        pkg = package.load(testkit.make_package(Path(self._tmp.name) / "long", roast_dwell=600))
        show = E.Show(pkg, self.lib)
        s = E.initial_state("x")
        s, _ = E.apply(s, show, "arm", at(20, 50), STANDBY, arg=120)
        recs = []
        t = at(20, 50)
        while t <= at(21, 46):
            s, r = E.tick(s, show, t, PUB, steps)
            recs += r
            if t == at(21, 42):
                self.assertTrue(s["ended"])
                self.assertFalse(E.resolve(s, show, t).visible)
            t += 1
        self.assertEqual(s["segment"], "picture-this")
        self.assertTrue(any(r["event"] == "segment_paused" for r in recs))

    def test_arming_rules(self):
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "arm", at(20, 50), PRIVATE, arg=60)
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "arm", at(20, 50, d=19), STANDBY, arg=60)     # not the package's date
        for bad in (0, 241, True, "60"):
            with self.assertRaises(CommandRefused):
                E.apply(self.s, self.show, "arm", at(20, 50), STANDBY, arg=bad)
        self.do("arm", at(20, 50), STANDBY, 10)
        self.run_until(at(20, 50), at(21, 1), step=5)
        self.assertIsNone(self.s["armed_until"])
        self.assertEqual(self.events("disarmed")[0]["reason"], "expired")
        self.assertIsNone(self.s["segment"])

    def test_private_mode_disarms(self):
        self.do("arm", at(20, 50), STANDBY, 120)
        self.run_until(at(20, 50), at(20, 51), ctx=PRIVATE, step=5)
        self.assertIsNone(self.s["armed_until"])
        self.assertEqual(self.events("disarmed")[0]["reason"], "mode private_rehearsal")


class RevocationTests(_Base):
    def test_leaving_public_stage_hides_holds_and_disarms(self):
        self.do("arm", at(20, 50), STANDBY, 120)
        self.run_until(at(20, 59), at(21, 16), step=1)
        self.assertEqual(self.s["segment"], "roasts")
        self.s, recs = E.tick(self.s, self.show, at(21, 16, 1), PRIVATE, self.steps)
        events = [r["event"] for r in recs]
        self.assertIn("presentation_lost", events)
        self.assertIn("disarmed", events)
        self.assertLess(events.index("presentation_lost"), events.index("disarmed"))
        self.assertTrue(self.s["hidden"])
        self.assertIsNone(self.s["armed_until"])
        for surface in (E.BROADCAST, E.PERFORMER):
            self.assertFalse(E.resolve(self.s, self.show, at(21, 16, 1), surface).visible)
        # Back on the public stage: nothing returns by itself.
        self.run_until(at(21, 16, 2), at(21, 50), step=5)
        self.assertTrue(self.s["hidden"])
        self.assertEqual(self.s["segment"], "roasts")
        self.assertFalse(E.resolve(self.s, self.show, at(21, 50)).visible)

    def test_hidden_on_the_same_tick_as_revocation(self):
        self.do("start", at(21, 0), arg="roasts")
        self.s, _ = E.tick(self.s, self.show, at(21, 0, 1), PUB)
        s, _ = E.tick(self.s, self.show, at(21, 0, 2), Context("public_stage", "standby"))
        self.assertFalse(E.resolve(s, self.show, at(21, 0, 2)).visible)

    def test_revoked_before_first_tick_after_manual_or_scheduled_start(self):
        manual, _ = E.apply(self.s, self.show, "start", at(21, 0), PUB, arg="roasts")
        armed, _ = E.apply(self.s, self.show, "arm", at(20, 50), STANDBY, arg=120)
        scheduled, _ = E.tick(armed, self.show, at(21, 0), PUB, self.steps)
        for started in (manual, scheduled):
            self.assertTrue(E.resolve(started, self.show, at(21, 0)).visible)
            for context in (PRIVATE, Context("unknown", "unknown"), STANDBY):
                state, _ = E.tick(started, self.show, at(21, 0) + 0.05, context, self.steps)
                state, _ = E.tick(state, self.show, at(21, 1), PUB, self.steps)
                self.assertTrue(state["hidden"])
                self.assertIsNone(state["armed_until"])
                self.assertEqual(state["clock"]["state"], "held")
                for surface in (E.BROADCAST, E.PERFORMER):
                    self.assertFalse(E.resolve(state, self.show, at(21, 1), surface).visible)

    def test_private_and_stale_cannot_queue_manual_reveal(self):
        pending, _ = E.apply(self.s, self.show, "start", at(20, 59), STANDBY, arg="roasts")
        for context in (PRIVATE, Context("unknown", "unknown"), Context("public_stage", "privacy")):
            state, _ = E.tick(pending, self.show, at(20, 59, 1), context)
            self.assertTrue(state["hidden"])
            for cmd, arg in (("start", "newsroom"), ("resume", None), ("next", None),
                             ("goto", 1), ("show", None), ("skip", None)):
                with self.assertRaises(CommandRefused):
                    E.apply(state, self.show, cmd, at(21, 0), context, arg=arg)
            self.assertFalse(E.resolve(state, self.show, at(21, 0)).visible)
            ended, _ = E.apply(state, self.show, "end", at(21, 0), context)
            self.assertIsNone(ended["segment"])

    def test_package_changed_refuses_commands(self):
        self.do("start", at(21, 0), arg="roasts")
        other = E.Show(package.load(testkit.make_package(Path(self._tmp.name) / "other", roasts=3)), self.lib)
        with self.assertRaises(CommandRefused):
            E.apply(self.s, other, "next", at(21, 0, 5), PUB)
        self.assertFalse(E.resolve(self.s, other, at(21, 0, 5)).visible)
        E.apply(self.s, other, "end", at(21, 0, 5), PUB)          # ending is always allowed


class CommandTests(_Base):
    def test_auto_advance_exact_instants_despite_tick_lag(self):
        self.do("start", at(21, 15), arg="roasts")
        self.s, recs = E.tick(self.s, self.show, at(21, 16, 47), PUB)       # one late tick
        starts = [r for r in recs if r["event"] == "item_started"]
        self.assertEqual([r["item"] for r in starts], ["r02", "r03", "r04"])
        self.assertEqual([r["t"] for r in starts], [at(21, 15, 30), at(21, 16), at(21, 16, 30)])

    def test_hold_resume_preserves_remaining_time(self):
        self.do("start", at(21, 15), arg="roasts")
        self.do("hold", at(21, 15, 10))
        self.run_until(at(21, 15, 10), at(21, 25), step=5)
        self.assertEqual(self.s["index"], 0)
        self.do("resume", at(21, 25))
        self.s, recs = E.tick(self.s, self.show, at(21, 25, 20), PUB)
        self.assertEqual(recs[-1]["item"], "r02")
        self.assertEqual(recs[-1]["t"], at(21, 25, 20))

    def test_next_prev_goto_hide_show(self):
        self.do("start", at(21, 15), arg="roasts")
        self.do("next", at(21, 15, 3))
        self.assertEqual(E.resolve(self.s, self.show, at(21, 15, 3)).item, "r02")
        self.do("prev", at(21, 15, 4))                              # within 5 s: back one
        self.assertEqual(E.resolve(self.s, self.show, at(21, 15, 4)).item, "r01")
        self.do("next", at(21, 15, 5))
        self.do("prev", at(21, 15, 12))                             # after 5 s: restart the same item
        self.assertEqual(E.resolve(self.s, self.show, at(21, 15, 12)).item, "r02")
        self.do("goto", at(21, 15, 13), arg=5)
        self.assertEqual(E.resolve(self.s, self.show, at(21, 15, 13)).number, 5)
        self.do("hide", at(21, 15, 14))
        self.assertFalse(E.resolve(self.s, self.show, at(21, 15, 20)).visible)
        self.run_until(at(21, 15, 14), at(21, 20), step=5)          # hidden: the clock does not run
        self.do("show", at(21, 20))
        self.assertEqual(E.resolve(self.s, self.show, at(21, 20)).number, 5)
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "goto", at(21, 20), PUB, arg=99)
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "topic", at(21, 20), PUB)

    def test_refusals_change_nothing(self):
        before = copy.deepcopy(self.s)
        for cmd in ("next", "prev", "hold", "resume", "hide", "show", "end", "skip", "score", "deeper", "bogus"):
            with self.assertRaises(CommandRefused):
                E.apply(self.s, self.show, cmd, at(21, 0), PUB)
        self.assertEqual(self.s, before)

    def test_skip_moves_to_next_segment_and_never_starts_improv(self):
        self.do("start", at(21, 15), arg="roasts")
        self.do("skip", at(21, 16))
        self.assertEqual(self.s["segment"], "picture-this")
        self.do("skip", at(21, 17))
        self.assertIsNone(self.s["segment"])
        self.assertEqual(self.events("program_ended")[-1]["how"], "skip")

    def test_scoring(self):
        self.do("start", at(21, 15), arg="roasts")
        self.do("score", at(21, 15, 5), arg=3)
        self.do("score", at(21, 15, 6), arg=-1)
        self.assertEqual(E.resolve(self.s, self.show, at(21, 15, 6)).score, 2)
        for bad in (0, 11, True, "3"):
            with self.assertRaises(CommandRefused):
                E.apply(self.s, self.show, "score", at(21, 15, 7), PUB, arg=bad)
        self.do("start", at(21, 16), arg="picture-this")
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "score", at(21, 16, 5), PUB, arg=1)       # scoring off there

    def test_video_item_lasts_at_least_its_length(self):
        clip = [i for i in self.pkg.segments["roasts"].items if i.kind == "video"][0]
        self.assertGreaterEqual(clip.dwell_s, clip.duration_s)
        self.do("start", at(21, 15), arg={"segment": "roasts", "number": 7})
        p = E.resolve(self.s, self.show, at(21, 15))
        self.assertEqual((p.kind, p.asset), ("video", "roasts/clip.mp4"))


class ConcealmentTests(_Base):
    def test_card_then_reveal_and_no_previews(self):
        self.do("start", at(21, 45), arg="picture-this")
        p = E.resolve(self.s, self.show, at(21, 45, 1))
        self.assertEqual((p.phase, p.kind, p.asset, p.text, p.number), ("card", "card", None, "", 1))
        p = E.resolve(self.s, self.show, at(21, 45, 4))
        self.assertEqual((p.phase, p.asset), ("item", "pt/01.jpg"))
        self.assertTrue(p.concealed)
        # Whatever the time, resolve names only the current item.
        for k in range(0, 23):
            q = E.resolve(self.s, self.show, at(21, 45, k))
            self.assertIn(q.asset, (None, "pt/01.jpg"))

    def test_concealed_status_and_records_carry_numbers_only(self):
        self.do("arm", at(21, 44), PUB, 60)
        self.do("start", at(21, 45), arg="picture-this")
        self.run_until(at(21, 45), at(21, 48), step=1)
        lines = "\n".join(E.status_lines(self.s, self.show, at(21, 46)))
        self.assertNotIn("pt/", lines)
        blob = json.dumps(self.records)
        self.assertNotIn("pt/", blob)
        self.assertNotIn("sha256", blob)

    def test_notes_only_on_performer_surface_in_prepared_segments(self):
        self.do("start", at(21, 0), arg={"segment": "newsroom", "number": 1})
        b = E.resolve(self.s, self.show, at(21, 0), E.BROADCAST)
        p = E.resolve(self.s, self.show, at(21, 0), E.PERFORMER)
        self.assertEqual(b.notes, ())
        self.assertTrue(p.notes and p.notes[0].startswith("Facts: "))
        self.assertEqual(b.subtext, "Source: Example Wire, Dec 17, 2026")
        self.do("goto", at(21, 1), arg=2)
        sat = E.resolve(self.s, self.show, at(21, 1), E.BROADCAST)
        self.assertEqual(sat.label, package.LABEL_SATIRE)
        self.assertEqual(sat.subtext, "")
        self.do("start", at(21, 45), arg="picture-this")
        self.assertEqual(E.resolve(self.s, self.show, at(21, 45, 5), E.PERFORMER).notes, ())


class ImprovTests(_Base):
    def draw(self, n=10, seed=7):
        return topics.draw(self.lib, n, seed)

    def test_improv_needs_a_valid_draw(self):
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "start", at(22, 20), PUB, arg="improv")
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "start", at(22, 20), PUB, arg={"segment": "improv", "topics": ["no-such"]})
        ids = self.draw()
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "start", at(22, 20), PUB, arg={"segment": "improv", "topics": ids + ids[:1]})

    def test_topics_hold_indefinitely_and_deeper_shows_angles(self):
        ids = self.draw()
        self.do("start", at(22, 20), arg={"segment": "improv", "topics": ids, "seed": 7})
        self.run_until(at(22, 20), at(23, 50), step=30)            # 90 minutes: never advances by itself
        p = E.resolve(self.s, self.show, at(23, 50))
        self.assertEqual((p.item, p.number, p.count, p.kind), (ids[0], 1, 10, "topic"))
        self.assertIsNone(p.changes_at)
        self.do("deeper", at(23, 50))
        self.assertEqual(E.resolve(self.s, self.show, at(23, 50)).subtext, self.lib[ids[0]].angles[0])
        for _ in range(len(self.lib[ids[0]].angles) - 1):
            self.do("deeper", at(23, 50))
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "deeper", at(23, 50), PUB)
        self.do("topic", at(23, 51))
        p = E.resolve(self.s, self.show, at(23, 51))
        self.assertEqual((p.item, p.subtext), (ids[1], ""))
        self.assertEqual(self.events("segment_started")[-1]["seed"], 7)

    def test_last_topic_refuses_next(self):
        ids = self.draw(2)
        self.do("start", at(22, 20), arg={"segment": "improv", "topics": ids})
        self.do("topic", at(22, 21))
        with self.assertRaises(CommandRefused):
            E.apply(self.s, self.show, "topic", at(22, 22), PUB)


if __name__ == "__main__":
    unittest.main()
