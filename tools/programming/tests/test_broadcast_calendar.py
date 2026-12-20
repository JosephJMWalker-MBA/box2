"""Cross-check the existing programming clock and the two-session destination on real Eastern dates."""
from datetime import date, timedelta
import copy
import unittest

from tools.jetson import box2_authority as authority, box2_delivery as delivery
from tools.programming import schedule


class BroadcastCalendar(unittest.TestCase):
    def test_house_bookends_follow_delivery_on_both_dst_transitions_and_closed_nights(self):
        # A rehearsal fixture. Never arm a show or write an owner schedule.
        week = ["sun","mon","tue","wed","thu","fri","sat"]
        plan = copy.deepcopy(schedule.FRIDAY_DEFAULT)
        plan["blocks"][0].update(start="20:30", weekdays=week)
        plan["blocks"][-1]["end"] = "02:00"
        plan["blocks"].append(dict(id="closing", title="House closing", kind="after_hours",
                                   weekdays=week, start="02:00", end="02:10", public=False))
        policy = authority.ShowSchedule.from_config(dict(show_schedule=dict(
            weekdays=[d for d in week if d != "tue"], exceptions={"2027-01-15":"off"})))
        programs = schedule.ProgramSchedule.from_dict(plan, show=policy)
        for i in range(365):
            day = date(2027,1,1) + timedelta(days=i)
            with self.subTest(day=day):
                rows = programs.occurrences(day)
                opening, closing = rows[0], rows[-1]
                first = delivery.slot(opening.start_epoch)
                self.assertEqual((first.phase, first.start), ("pre", opening.start_epoch))
                self.assertEqual(delivery.slot(opening.end_epoch).phase,"window")
                self.assertEqual(delivery.slot(closing.start_epoch).phase,"post")
                self.assertEqual(closing.end_epoch,first.end)
                self.assertEqual(delivery.slot(first.end).profile,"daytime")
                segments = [row.block.segment for row in rows if row.block.public and row.block.segment]
                if day.weekday() == 4 and day != date(2027,1,15):
                    self.assertEqual(segments,["newsroom","roasts","picture-this"])
                else:
                    self.assertEqual(segments,[])
                if not policy.scheduled_on(day):
                    self.assertFalse(any(row.block.public for row in rows))
