"""Program schedule: recurring blocks, show-night overrides, midnight and DST, ad hoc sets; and the topic library."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.jetson import box2_authority as A
from tools.programming import schedule as S
from tools.programming import topics as Tp

TZ = ZoneInfo("America/New_York")


def hm(epoch):
    return datetime.fromtimestamp(epoch, TZ).strftime("%a %H:%M")


def base(**over):
    data = json.loads(json.dumps(S.FRIDAY_DEFAULT))
    data.update(over)
    return data


class ScheduleTests(unittest.TestCase):
    def test_friday_default(self):
        sch = S.ProgramSchedule.from_dict(base())
        occ = sch.occurrences(date(2026, 12, 18))
        self.assertEqual([(o.block.id, hm(o.start_epoch), hm(o.end_epoch)) for o in occ],
                         [("opening", "Fri 20:50", "Fri 21:00"), ("newsroom", "Fri 21:00", "Fri 21:15"),
                          ("roasts", "Fri 21:15", "Fri 21:45"), ("picture-this", "Fri 21:45", "Fri 22:15"),
                          ("after-hours", "Fri 22:15", "Sat 02:00")])
        self.assertEqual(sch.occurrences(date(2026, 12, 19)), [])      # Saturday: no Friday blocks

    def test_show_night_override_removes_public_blocks_only(self):
        show = A.ShowSchedule.from_config({"show_schedule": {"weekdays": ["sun", "mon", "wed", "thu", "fri", "sat"],
                                                             "exceptions": {"2026-12-18": "off"}}})
        sch = S.ProgramSchedule.from_dict(base(), show=show)
        self.assertEqual([o.block.id for o in sch.occurrences(date(2026, 12, 18))], ["opening"])
        self.assertEqual(len(sch.occurrences(date(2026, 12, 25))), 5)

    def test_cancelled_night(self):
        sch = S.ProgramSchedule.from_dict(base(exceptions=[{"date": "2026-12-25", "action": "cancel"}]))
        self.assertEqual(sch.occurrences(date(2026, 12, 25)), [])
        guide = sch.guide_lines(datetime(2026, 12, 25, 18, 0, tzinfo=TZ).timestamp())
        self.assertFalse(any(g.startswith("TONIGHT") for g in guide))           # next Friday only
        self.assertTrue(guide[0].startswith("FRIDAY AT BOX 2: 8:50 PM OPENING"))

    def test_after_midnight_block_belongs_to_the_night_before(self):
        data = base()
        data["blocks"][-1]["end"] = "00:30"
        data["blocks"].append({"id": "late", "title": "Late set", "kind": "segment", "segment": "late",
                               "weekdays": ["fri"], "start": "00:30", "end": "01:15"})
        sch = S.ProgramSchedule.from_dict(data)
        late = sch.occurrences(date(2026, 12, 18))[-1]
        self.assertEqual((late.block.id, hm(late.start_epoch)), ("late", "Sat 00:30"))
        self.assertEqual(sch.night_of(late.start_epoch), date(2026, 12, 18))

    def test_dst_nights(self):
        # 2026-03-08: clocks go forward at 02:00 (after the show window). 2026-11-01: back at 02:00.
        for d in (date(2026, 3, 6), date(2026, 10, 30)):
            sch = S.ProgramSchedule.from_dict(base())
            occ = sch.occurrences(d)
            self.assertEqual(hm(occ[1].start_epoch), "Fri 21:00")
            self.assertEqual(occ[1].end_epoch - occ[1].start_epoch, 15 * 60)
        data = base()
        data["blocks"] = [{"id": "x", "title": "Early", "kind": "segment", "segment": "x", "weekdays": ["sat"],
                           "start": "01:30", "end": "03:00"}]
        occ = S.ProgramSchedule.from_dict(data).occurrences(date(2026, 3, 7))[0]
        self.assertEqual(occ.end_epoch - occ.start_epoch, 30 * 60)           # 01:30 to 03:00 EDT is 30 minutes
        occ = S.ProgramSchedule.from_dict(data).occurrences(date(2026, 10, 31))[0]
        self.assertEqual(occ.end_epoch - occ.start_epoch, 150 * 60)          # the repeated hour counts

    def test_adhoc_and_now_next(self):
        data = base(adhoc=[{"id": "owner-set", "title": "Owner set", "date": "2026-12-16", "start": "21:30",
                            "end": "22:00"}])
        sch = S.ProgramSchedule.from_dict(data)
        occ = sch.occurrences(date(2026, 12, 16))
        self.assertEqual([(o.block.id, o.block.kind) for o in occ], [("owner-set", "adhoc")])
        cur, nxt = sch.now_next(datetime(2026, 12, 18, 21, 20, tzinfo=TZ).timestamp())
        self.assertEqual((cur.block.id, nxt.block.id), ("roasts", "picture-this"))

    def test_validation(self):
        bad = [
            base(version=2),
            base(timezone="Mars/Olympus"),
            base(blocks=[{"id": "Bad Id", "title": "x", "start": "21:00", "segment": "x", "weekdays": ["fri"]}]),
            base(blocks=[{"id": "a", "title": "x", "start": "25:00", "segment": "x", "weekdays": ["fri"]}]),
            base(blocks=[{"id": "a", "title": "x", "start": "21:00", "weekdays": ["fri"]}]),          # no segment
            base(blocks=[{"id": "a", "title": "x", "start": "21:00", "end": "21:30", "segment": "a",
                          "weekdays": ["fri"]},
                         {"id": "b", "title": "y", "start": "21:15", "end": "21:45", "segment": "b",
                          "weekdays": ["fri"]}]),                                                       # overlap
            base(blocks=[{"id": "a", "title": "NOW ON STAGE: x", "start": "21:00", "segment": "a",
                          "weekdays": ["fri"]}]),
        ]
        for data in bad:
            with self.assertRaises(S.ContentError):
                S.ProgramSchedule.from_dict(data)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text("{nope")
            with self.assertRaisesRegex(S.ScheduleError, "not valid JSON"):
                S.ProgramSchedule.load(p)


class TopicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = Tp.load_library()

    def test_library_is_large_relatable_and_clean(self):
        self.assertGreaterEqual(len(self.lib), 90)
        self.assertGreaterEqual(len({t for x in self.lib.values() for t in x.tags}), 10)
        for t in self.lib.values():
            self.assertLessEqual(len(t.text), 80)
            self.assertTrue(t.angles, t.id)

    def test_draw_is_seeded_unique_and_avoids_recent(self):
        a = Tp.draw(self.lib, 10, 42)
        self.assertEqual(a, Tp.draw(self.lib, 10, 42))
        self.assertEqual(len(set(a)), 10)
        b = Tp.draw(self.lib, 10, 43, recent=a)
        self.assertFalse(set(a) & set(b))
        everything = sorted(self.lib)
        c = Tp.draw(self.lib, 5, 1, recent=everything)                 # all recent: the oldest come back first
        self.assertEqual(c, everything[:5])
        food = Tp.draw(self.lib, 3, 1, tags=["food"])
        self.assertTrue(all("food" in self.lib[t].tags for t in food))
        for n in (0, 51):
            with self.assertRaises(Tp.TopicError):
                Tp.draw(self.lib, n, 1)

    def test_history(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "history.json"
            self.assertEqual(Tp.read_history(p), [])
            Tp.update_history(p, ["a", "b"])
            self.assertEqual(Tp.update_history(p, ["c", "a"]), ["b", "c", "a"])
            self.assertEqual(Tp.read_history(p), ["b", "c", "a"])

    def test_library_rejects_jokes_with_links_or_contacts(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lib.json"
            for text in ("See https://evil.example.com", "Call 330-555-0100"):
                p.write_text(json.dumps({"format": Tp.FORMAT, "version": 1, "topics": [{"id": "x", "text": text}]}))
                with self.assertRaises(Exception):
                    Tp.load_library(p)


if __name__ == "__main__":
    unittest.main()
