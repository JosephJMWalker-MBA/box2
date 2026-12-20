import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tools.jetson.box2_delivery import Book, Cycle, EASTERN, Sample, slot
from tools.jetson import box2_authority as A


def at(iso, fold=0):
    return datetime.fromisoformat(iso).replace(tzinfo=EASTERN, fold=fold).timestamp()


class Clock(unittest.TestCase):
    def test_phase_at_every_boundary(self):
        for hhmm, phase in [("01:59","window"), ("02:00","post"), ("02:09","post"), ("02:10","house"),
                            ("20:29","house"), ("20:30","pre"), ("20:59","pre"), ("21:00","window")]:
            s = slot(at("2026-12-20 " + hhmm))
            self.assertEqual(s.phase, phase)
            self.assertEqual(s.end-s.start, (340 if s.profile == "comedy" else 1100)*60)

    def test_dst_and_midnight(self):
        self.assertEqual(slot(at("2026-12-19 21:00")), slot(at("2026-12-20 00:01")))
        self.assertEqual(slot(at("2026-11-01 01:55", 0)), slot(at("2026-11-01 01:10", 1)))
        self.assertEqual(slot(at("2026-03-08 03:00")).phase, "post")
        self.assertEqual(slot(at("2026-03-08 03:10")).phase, "house")
        for date in ("2026-11-01", "2026-03-08"):
            post = slot(at(date+" 01:59"))
            sched = A.ShowSchedule()
            start, end = sched.current_window(datetime.fromtimestamp(post.start+1900,EASTERN))
            self.assertEqual(post.end, end.timestamp()+600)
            self.assertEqual(start.timestamp(), post.start+1800)

    def test_policy_unchanged_on_closed_show_date(self):
        sched = A.ShowSchedule(weekdays=frozenset())
        for hhmm in ("01:05","02:02","02:10","20:30","21:00"):
            t = at("2026-12-19 "+hhmm)
            slot(t)
            dec = A.resolve_mode({"desired":"on"},datetime.fromtimestamp(t,EASTERN),sched,A.AuthorityPolicy())
            grants = A.authorities_for(dec.mode,A.AuthorityPolicy())
            self.assertFalse(grants.room_audio or grants.asr or grants.face_tracking or grants.session_capture)


class Traffic(unittest.TestCase):
    def setUp(self):
        self.t = at("2026-12-19 21:05")
        self.b = Book()
        self.c = Cycle(self.b)
        self.on = False
        self.actions = []

    def step(self, dt, state="offline", *, allowed=True, prepared=True, sid="71", age=0, metadata=True):
        now=self.t+dt
        action=self.c.decide(now,Sample(now-age,state,"test",sid,now-2,metadata),self.on,allowed,
                             metadata_ready=prepared)
        if action in ("disconnect","connect"):
            self.actions.append((dt,action))
            self.on=action=="connect"
        return action

    def boot(self):
        self.step(0)
        self.step(15)
        self.assertEqual(self.step(30),"connect")

    def test_no_early_bind_no_unapproved_profile(self):
        for t in (0,15,30,60):
            self.step(t,prepared=False)
        self.assertEqual(self.c.state,"await_metadata")
        self.assertFalse(self.on)
        self.assertEqual(self.step(61,age=1),"connect")
        self.assertEqual(self.step(62,age=2),"wait")

    def test_outage_stale_and_repeated_are_not_loss(self):
        self.boot()
        self.step(75)
        for t in range(76,106):
            self.step(t,age=t-75)
        self.step(106,"unknown")
        self.step(121,"live",age=45)
        self.assertEqual(self.c.state,"unknown")
        self.step(136)
        self.step(151)
        self.assertTrue(self.on)
        self.step(166,"live")
        self.assertEqual(self.c.state,"verified")
        self.assertEqual(len(self.actions),1)

    def test_unknown_does_not_trigger_initial_connection(self):
        for dt in (0,15,30,50,90):
            self.step(dt,"unknown")
        self.assertFalse(self.actions)

    def test_loss_backoff_and_budget_survive_restart(self):
        self.boot()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"book"
            for t in range(45,900,15):
                self.step(t)
                if t in (90,270,600):
                    self.b.save(path)
                    self.b=Book.load(path)
                    self.c=Cycle(self.b)
                    self.on=False
            self.assertEqual(len([a for _,a in self.actions if a=="connect"]),4)
            self.assertEqual(self.c.state,"retry_limit")
            self.assertEqual(path.stat().st_mode & 0o777,0o600)

    def test_crash_after_reservation_and_duplicate_ticks(self):
        self.boot()
        self.c=Cycle(self.b)
        self.on=False
        for t in (31,31,45,45,60,60,75,75):
            self.step(t)
        self.assertEqual(self.actions,[(30,"connect"),(75,"connect")])

    def test_handoff_at_each_boundary_with_disconnected_gap(self):
        self.boot()
        self.step(45,"live")
        for day,sid in [("2026-12-20 02:10","72"),("2026-12-20 20:30","73")]:
            d=at(day)-self.t
            self.assertEqual(self.step(d,"live"),"disconnect")
            self.assertEqual(self.step(d,"live"),"wait")
            self.step(d+15,"live")
            for sec in (30,45,60,75,90):
                self.step(d+sec)
                self.assertFalse(self.on)
            self.assertEqual(self.step(d+105),"connect")
            self.step(d+120,"live",sid="71")
            self.assertEqual(self.c.state,"identity_unverified")
            self.step(d+135,"live",sid=sid)
            self.assertEqual(self.c.state,"verified")
        self.assertEqual(len(self.b.streams),3)

    def test_late_boundary_and_clock_rollback(self):
        self.boot()
        d = at("2026-12-23 08:07")-self.t
        self.assertEqual(self.step(d),"disconnect")
        self.assertEqual(self.step(d-86400),"wait")
        self.assertEqual(self.c.state,"clock_rollback")
        self.step(d+30)
        self.step(d+105)
        self.step(d+120)
        self.assertTrue(self.on)
        self.assertEqual(len(self.actions),3)

    def test_private_or_revoked_output_cannot_start_or_recover(self):
        self.boot()
        self.assertEqual(self.step(31,allowed=False),"disconnect")
        for dt in (32,60,100,900):
            self.step(dt,allowed=False)
        self.assertFalse(self.on)
        self.assertEqual(self.c.state,"blocked")

    def test_publication_identity_and_vod_pair(self):
        self.boot()
        self.step(45,"live",metadata=False)
        self.assertEqual(self.c.state,"metadata_mismatch")
        first=self.b.session
        self.b.streams[str(first+1)]="72"
        self.b.archive({"71":"8","72":"8"})
        self.assertFalse(self.b.pair(first,first+1))
        self.b.archive({"71":"8","72":"9"})
        self.assertTrue(self.b.pair(first,first+1))
        self.b.archive(None)  # provider error preserves the local historical record
        self.assertTrue(self.b.pair(first,first+1))
        self.b.archive({"71":"8"})
        self.assertFalse(self.b.pair(first,first+1))
        self.b.archive({})
        self.assertFalse(self.b.videos)

    def test_corrupt_book_must_not_reset_attempts(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"book"
            p.write_text("{}")
            p.chmod(0o600)
            with self.assertRaises(ValueError):
                Book.load(p)
