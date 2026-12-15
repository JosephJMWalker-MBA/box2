"""Maintenance plans: closed nights against production's real show schedule (weekdays, DST, midnight), the
state machine, privacy of the reason, damaged files, cross-process writers and the program schedule's use."""
from __future__ import annotations

import hashlib
import io
import json
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.jetson import box2_authority
from tools.maintenance import plans as M
from tools.maintenance.__main__ import main as cli
from tools.programming.schedule import FRIDAY_DEFAULT, ProgramSchedule, ScheduleError

NY = ZoneInfo("America/New_York")
# The owner's operating model: Sun, Mon, Wed-Sat 21:00-02:00; Tuesday is outside performances.
SHOW = box2_authority.ShowSchedule.from_config({"show_schedule": {
    "start": "21:00", "end": "02:00", "weekdays": ["sun", "mon", "wed", "thu", "fri", "sat"]}})


def at(y, mo, d, h=0, mi=0) -> float:
    return datetime(y, mo, d, h, mi, tzinfo=NY).timestamp()


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.clock = Clock(at(2026, 12, 15, 12))          # Tuesday noon
        self.m = self.make()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self) -> M.Maintenance:
        return M.Maintenance(self.root, NY, M.windows_from_show_schedule(SHOW), clock=self.clock)


class NightTests(Base):
    def test_tuesday_is_not_closed_and_midnight_counts_for_the_night_before(self):
        # Mon 10:00 to Wed 01:00: Monday's show (21:00 Mon - 02:00 Tue) only; Tuesday has no show;
        # Wednesday's show starts 21:00 Wed, after the end.
        p = self.m.plan(at(2026, 12, 21, 10), at(2026, 12, 23, 1), "", by="owner")
        self.assertEqual([n["night"] for n in p["nights"]], ["2026-12-21"])
        # A plan from 01:00 to 03:00 Sunday morning closes Saturday's show, which runs until 02:00.
        p = self.m.plan(at(2026, 12, 27, 1), at(2026, 12, 27, 3), "", by="owner")
        self.assertEqual([n["night"] for n in p["nights"]], ["2026-12-26"])

    def test_dst_nights_use_the_real_instants(self):
        self.clock.t = at(2027, 3, 1)
        # Spring forward: Sat 13 Mar 2027 21:00 EST to Sun 14 Mar 02:00 (the clock jumps from 02:00 to 03:00).
        p = self.m.plan(at(2027, 3, 13, 12), at(2027, 3, 14, 12), "", by="owner")
        n = p["nights"][0]
        self.assertEqual(n["night"], "2027-03-13")
        start, end = datetime.fromisoformat(n["from"]), datetime.fromisoformat(n["until"])
        self.assertEqual((end - start).total_seconds(), 5 * 3600)
        self.assertEqual(start.utcoffset().total_seconds(), -5 * 3600)
        self.clock.t = at(2027, 11, 1)
        # Fall back: Sat 6 Nov 2027 21:00 EDT to Sun 7 Nov 02:00 EST: six real hours.
        p = self.m.plan(at(2027, 11, 6, 12), at(2027, 11, 7, 12), "", by="owner")
        n = p["nights"][0]
        span = datetime.fromisoformat(n["until"]) - datetime.fromisoformat(n["from"])
        self.assertEqual(span.total_seconds(), 6 * 3600)

    def test_production_date_exceptions_are_respected(self):
        show = box2_authority.ShowSchedule.from_config({"show_schedule": {
            "weekdays": ["sun", "mon", "wed", "thu", "fri", "sat"], "exceptions": {"2026-12-18": "off"}}})
        m = M.Maintenance(self.root, NY, M.windows_from_show_schedule(show), clock=self.clock)
        p = m.plan(at(2026, 12, 17, 12), at(2026, 12, 19, 12), "", by="owner")
        self.assertEqual([n["night"] for n in p["nights"]], ["2026-12-17"])   # Friday the 18th was already off


class StateTests(Base):
    def test_lifecycle_and_refusals(self):
        p = self.m.plan(at(2026, 12, 16, 9), at(2026, 12, 17, 9), "electrician", by="owner")
        with self.assertRaisesRegex(M.MaintenanceError, "overlaps"):
            self.m.plan(at(2026, 12, 16, 20), at(2026, 12, 18, 9), "", by="owner")
        with self.assertRaisesRegex(M.MaintenanceError, "only a plan in the safe hold"):
            self.m.restore(p["id"], "owner", {k: True for k, _ in M.RESTORE_CHECKS}, "ok")
        self.m.begin(p["id"], "owner", "SAFE HOLD: " + "x" * 1000)           # never refused after production acted
        self.assertTrue(self.m.get(p["id"])["history"][-1]["hold"].endswith("…"))
        with self.assertRaisesRegex(M.MaintenanceError, "room check"):
            self.m.restore(p["id"], "owner", {"room_clear": True}, "ok")
        self.m.restore(p["id"], "owner", {k: True for k, _ in M.RESTORE_CHECKS}, "Auto schedule ON")
        self.assertEqual(self.m.get(p["id"])["state"], "restored")
        with self.assertRaisesRegex(M.MaintenanceError, "restored"):
            self.m.cancel(p["id"], "owner")

    def test_only_one_plan_holds(self):
        a = self.m.plan(at(2026, 12, 16, 9), at(2026, 12, 17, 9), "", by="owner")
        b = self.m.plan(at(2026, 12, 18, 9), at(2026, 12, 19, 9), "", by="owner")
        self.m.begin(a["id"], "owner", "ok")
        with self.assertRaisesRegex(M.MaintenanceError, "already holding"):
            self.m.can_begin(b["id"])

    def test_bounds(self):
        for start, end, msg in ((at(2026, 12, 17), at(2026, 12, 16), "after the start"),
                                (at(2026, 12, 16), at(2026, 12, 31), "at most 14 days"),
                                (at(2026, 12, 14), at(2026, 12, 15, 11), "already past"),
                                (at(2028, 1, 1), at(2028, 1, 2), "within 365 days")):
            with self.assertRaisesRegex(M.MaintenanceError, msg):
                self.m.plan(start, end, "", by="owner")
        with self.assertRaisesRegex(M.MaintenanceError, "control characters"):
            self.m.plan(at(2026, 12, 16), at(2026, 12, 17), "a\x00b", by="owner")
        self.assertFalse(self.m.plans_path.exists())

    def test_attention(self):
        p = self.m.plan(at(2026, 12, 15, 20), at(2026, 12, 16, 9), "", by="owner")
        self.assertEqual([a["kind"] for a in self.m.attention()], ["begin_soon"])
        self.clock.t = at(2026, 12, 15, 21)
        self.assertEqual([a["kind"] for a in self.m.attention()], ["begin_late"])
        self.m.begin(p["id"], "owner", "ok")
        self.assertEqual([a["kind"] for a in self.m.attention()], ["holding"])
        self.clock.t = at(2026, 12, 16, 10)
        self.assertEqual([a["kind"] for a in self.m.attention()], ["restore_due"])   # never restored by itself
        self.assertEqual(self.m.get(p["id"])["state"], "holding")


class FileTests(Base):
    def test_reason_stays_private_and_files_are_owner_only(self):
        self.m.plan(at(2026, 12, 16, 9), at(2026, 12, 17, 9), "landlord inspection", by="owner")
        for name in ("plans.json", "closed_nights.json", "audit.jsonl"):
            mode = stat.S_IMODE((self.m.dir / name).stat().st_mode)
            self.assertEqual(mode, 0o600, name)
        self.assertEqual(stat.S_IMODE(self.m.dir.stat().st_mode), 0o700)
        self.assertNotIn("landlord", self.m.closed_path.read_text())
        self.assertNotIn("landlord", self.m.audit_path.read_text())
        self.assertIn(M.PUBLIC_TEXT, self.m.closed_path.read_text())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli(["--root", str(self.root), "status"]), 0)
            self.assertEqual(cli(["--root", str(self.root), "closed-nights"]), 0)
        self.assertNotIn("landlord", out.getvalue())

    def test_damaged_file_is_left_alone(self):
        self.m.dir.mkdir(parents=True)
        self.m.plans_path.write_text("{oops")
        with self.assertRaisesRegex(M.MaintenanceError, "damaged"):
            self.m.plan(at(2026, 12, 16, 9), at(2026, 12, 17, 9), "", by="owner")
        self.assertEqual(self.m.plans_path.read_text(), "{oops")

    def test_two_processes_do_not_lose_plans(self):
        other = self.make()
        self.m.plan(at(2026, 12, 16, 9), at(2026, 12, 17, 9), "", by="owner")
        other.plan(at(2026, 12, 18, 9), at(2026, 12, 19, 9), "", by="owner")
        self.assertEqual(len(self.m.plans()), 2)
        self.assertEqual(self.m.closed_nights(), ["2026-12-16", "2026-12-18"])


class ProgramScheduleTests(Base):
    def write_schedule(self) -> Path:
        path = self.root / "program_schedule.json"
        path.write_text(json.dumps(FRIDAY_DEFAULT))
        return path

    def test_closed_nights_cancel_the_program(self):
        path = self.write_schedule()
        friday = date(2026, 12, 18)
        self.assertTrue(ProgramSchedule.load(path).occurrences(friday))
        p = self.m.plan(at(2026, 12, 18, 9), at(2026, 12, 19, 9), "", by="owner")
        self.assertEqual(ProgramSchedule.load(path).occurrences(friday), [])
        self.assertTrue(ProgramSchedule.load(path).occurrences(date(2026, 12, 25)))   # the next Friday is open
        self.m.cancel(p["id"], "owner")
        self.assertTrue(ProgramSchedule.load(path).occurrences(friday))

    def test_untrustworthy_closed_nights_stop_the_schedule(self):
        path = self.write_schedule()
        (self.root / "maintenance").mkdir()
        (self.root / "maintenance" / M.CLOSED_FILE).write_text('{"format": "something else"}')
        with self.assertRaisesRegex(ScheduleError, "not a closed-nights file"):
            ProgramSchedule.load(path)


class ManifestTests(unittest.TestCase):
    def test_manifest_matches_the_files(self):
        folder = Path(M.__file__).resolve().parent
        for line in (folder / "MANIFEST.sha256").read_text().splitlines():
            digest, _, name = line.partition("  ")
            self.assertEqual(hashlib.sha256((folder / name).read_bytes()).hexdigest(), digest, name)


if __name__ == "__main__":
    unittest.main()
