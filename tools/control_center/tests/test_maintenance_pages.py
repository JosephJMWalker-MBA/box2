"""Maintenance page over HTTP against the real installed Director Console (c74ccbb, and ab97b31 without show
controls): plan, closed nights, safe hold through production's own action, room checks, return to the schedule."""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .test_control_center import Base

NY = ZoneInfo("America/New_York")


def _form(start: datetime, end: datetime, reason: str = "floor refinish") -> dict:
    return {"start_date": start.strftime("%Y-%m-%d"), "start_time": start.strftime("%H:%M"),
            "end_date": end.strftime("%Y-%m-%d"), "end_time": end.strftime("%H:%M"), "reason": reason}


class MaintenancePageTests(Base):
    rev = "c74ccbb"

    def setUp(self):
        shutil.rmtree(self.root / "maintenance", ignore_errors=True)      # the server is shared by the class
        self.c.page("/maintenance")                                       # the session's CSRF token
        self.c.post("/action/auto")                                       # production's own: back to the schedule

    def plans(self) -> list:
        return json.loads((self.root / "maintenance" / "plans.json").read_text())["plans"]

    def plan_two_days(self, soon: bool = False) -> dict:
        start = (datetime.now(NY) + timedelta(hours=1) if soon else
                 (datetime.now(NY) + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0))
        st, _, _ = self.c.post("/maintenance/plan", **_form(start, start + timedelta(days=2)))
        self.assertEqual(st, 303)
        return self.plans()[-1]

    def test_plan_closes_nights_and_keeps_the_reason_private(self):
        p = self.plan_two_days()
        self.assertEqual(p["state"], "planned")
        self.assertEqual(len(p["nights"]), 2, p["nights"])          # nights of day 1 and day 2 (every night here)
        self.assertNotIn("is not begun yet", self.c.page("/").decode())   # always beyond the 12-hour reminder horizon
        closed = json.loads((self.root / "maintenance" / "closed_nights.json").read_text())
        self.assertEqual([n["night"] for n in closed["nights"]], [n["night"] for n in p["nights"]])
        self.assertNotIn("floor", json.dumps(closed))
        st, hdr, body = self.c.request("GET", "/maintenance/closed-nights.json")
        self.assertEqual(st, 200)
        self.assertIn("attachment", hdr.get("content-disposition", ""))
        self.assertNotIn(b"floor", body)
        page = self.c.page("/maintenance").decode()
        self.assertIn("Begin maintenance: safe hold", page)
        self.assertIn("still goes live at its time", page)
        self.assertIn("Nothing is sent to the booking site automatically", page)
        events = [e for e in self.audit() if e.get("event") == "control_center_maintenance"]
        self.assertFalse(any("floor" in json.dumps(e) for e in events))
        # The program schedule treats the closed nights as cancelled.
        from tools.programming.schedule import FRIDAY_DEFAULT, ProgramSchedule
        (self.root / "program_schedule.json").write_text(json.dumps(FRIDAY_DEFAULT))
        try:
            sched = ProgramSchedule.load(self.root / "program_schedule.json")
            for n in p["nights"]:
                from datetime import date
                self.assertEqual(sched.occurrences(date.fromisoformat(n["night"])), [])
        finally:
            (self.root / "program_schedule.json").unlink()

    def test_refusals_change_nothing(self):
        now = datetime.now(NY)
        st, _, _ = self.c.post("/maintenance/plan", **_form(now + timedelta(days=2), now + timedelta(days=1)))
        self.assertEqual(st, 303)
        self.assertIn("the end must be after the start", self.c.page("/maintenance").decode())
        st, _, _ = self.c.post("/maintenance/plan", **_form(now + timedelta(days=1), now + timedelta(days=20)))
        self.assertIn("at most 14 days", self.c.page("/maintenance").decode())
        self.assertFalse((self.root / "maintenance" / "plans.json").exists())
        p = self.plan_two_days()
        st, _, _ = self.c.post("/maintenance/plan", **_form(datetime.fromtimestamp(p["start"], NY) + timedelta(hours=1),
                                                            datetime.fromtimestamp(p["end"], NY) + timedelta(hours=1)))
        self.assertIn("overlaps another open maintenance plan", self.c.page("/maintenance").decode())
        self.assertEqual(len(self.plans()), 1)

    def test_begin_uses_production_safe_hold_and_restore_needs_the_room_checks(self):
        p = self.plan_two_days(soon=True)
        self.assertIn("is not begun yet", self.c.page("/").decode())     # the overview reminds the owner
        st, _, _ = self.c.post("/maintenance/begin", id=p["id"])
        self.assertEqual(st, 303)
        self.assertTrue(self.state().get("private"), self.state())       # production's own safe hold was written
        self.assertEqual(self.plans()[-1]["state"], "holding")
        self.assertTrue(any(e.get("event") == "operator_command" and e.get("command") == "show_hold"
                            for e in self.audit()), "production audited it itself")
        self.assertIn("in the safe hold until you return it", self.c.page("/").decode())
        # Missing a room check: refused, and the broadcast stays in the safe hold.
        self.c.post("/maintenance/restore", id=p["id"], room_clear="1", cameras_untouched="1", confirm_public="yes")
        self.assertIn("confirm every room check first", self.c.page("/maintenance").decode())
        self.assertTrue(self.state().get("private"))
        self.assertEqual(self.plans()[-1]["state"], "holding")
        st, _, _ = self.c.post("/maintenance/restore", id=p["id"], room_clear="1", cameras_untouched="1",
                               nvr_checked="1", confirm_public="yes")
        self.assertEqual(st, 303)
        self.assertFalse(self.state().get("private"), self.state())
        self.assertEqual(self.state().get("view"), "auto")
        last = self.plans()[-1]
        self.assertEqual(last["state"], "restored")
        self.assertEqual(last["history"][-1]["checks"], sorted(["room_clear", "cameras_untouched", "nvr_checked"]))
        # Restored plans no longer close any night.
        closed = json.loads((self.root / "maintenance" / "closed_nights.json").read_text())
        self.assertEqual(closed["nights"], [])

    def test_cancel_while_holding_keeps_the_safe_hold(self):
        p = self.plan_two_days()
        self.c.post("/maintenance/begin", id=p["id"])
        self.c.post("/maintenance/cancel", id=p["id"])
        self.assertEqual(self.plans()[-1]["state"], "cancelled")
        self.assertTrue(self.state().get("private"), "cancelling a plan must not leave the safe hold")
        self.assertIn("stays in the safe hold", self.c.page("/maintenance").decode())

    def test_damaged_plans_file_is_reported_not_replaced(self):
        (self.root / "maintenance").mkdir(parents=True, exist_ok=True)
        (self.root / "maintenance" / "plans.json").write_text("{not json")
        self.assertIn("damaged", self.c.page("/maintenance").decode())
        self.assertIn("damaged", self.c.page("/").decode())
        now = datetime.now(NY)
        self.c.post("/maintenance/plan", **_form(now + timedelta(days=1), now + timedelta(days=2)))
        self.assertEqual((self.root / "maintenance" / "plans.json").read_text(), "{not json")


class MaintenanceWithoutShowControlsTests(Base):
    rev = "ab97b31"

    def test_begin_fails_closed_without_show_hold(self):
        start = (datetime.now(NY) + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        self.c.page("/maintenance")
        self.c.post("/maintenance/plan", **_form(start, start + timedelta(days=1)))
        pid = json.loads((self.root / "maintenance" / "plans.json").read_text())["plans"][-1]["id"]
        self.c.post("/maintenance/begin", id=pid)
        page = self.c.page("/maintenance").decode()
        self.assertIn("The safe hold was not accepted, so maintenance did not begin", page)
        plans = json.loads((self.root / "maintenance" / "plans.json").read_text())["plans"]
        self.assertEqual(plans[-1]["state"], "planned")
        self.assertIn("cannot begin", self.c.page("/connected").decode())
