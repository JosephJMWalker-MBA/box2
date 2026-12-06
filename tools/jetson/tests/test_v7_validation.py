"""Issue #11 / V7: the owner's bounded physical cue test, exercised on the fake actuator only.

``box2-stream cue test light|chime`` exists so the spotlight and chime can be validated off air, outside show
hours, without putting the room on the public stage. These tests pin its limits: at most a 5-second pulse,
then off; never on the public stage or with a set armed or running; ended at once by going public, by a set,
by ``cue clear`` or by a fault; one chime at most; only from the CLI or the console (never the website, chat
or an agent, whatever they are granted); refused during show hours and the 30 minutes before; and the CLI
needs ``--confirm``. Nothing physical is switched here.
"""
import contextlib
import io
import json
import time
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_control  # noqa: E402
import box2_gateway as gw  # noqa: E402
import box2_stage as st  # noqa: E402

NY = ZoneInfo("America/New_York")


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Rig:
    def __init__(self):
        self.mono, self.wall = Clock(1000.0), Clock(1_800_000_000.0)
        self.s = st.settings({})
        self.act = st.FakeActuator(self.mono)
        self.worker = st.CueWorker(self.act, self.mono, brightness=self.s["brightness"], volume=self.s["chime_volume"])
        self.events = []
        self.m = st.StageManager(self.s, self.worker, mono=self.mono, wall=self.wall,
                                 audit=lambda ev, **kw: self.events.append((ev, kw)))

    def run(self, seconds, public=False, present=None, step=0.1):
        for _ in range(int(round(seconds / step))):
            self.mono.t += step
            self.m.tick(self.mono.t, public, present, None, False)
            self.worker.step(self.mono.t)

    def lights(self):
        return [(round(t, 1), v[0]) for t, k, v in self.act.events if k == "light"]


class CueTestTests(unittest.TestCase):
    def test_light_pulse_is_bounded_then_off(self):
        r = Rig()
        r.run(0.2)
        msg = r.m.apply("cue_test", {"kind": "light", "seconds": 30})
        self.assertIn("on for 5 s", msg, "clamped to 5 seconds")
        r.run(8)
        self.assertEqual([v for _, v in r.lights()], [True], "switched on once")
        on = r.lights()[0][0]
        off = next(round(tt, 1) for tt, k, _ in r.act.events if k == "clear" and tt > on)
        self.assertLessEqual(off - on, 5.2, "and everything cleared within the 5 s bound")
        self.assertFalse(r.act.light_on)
        self.assertEqual(r.events[-1][0], "stage_cue_test")
        self.assertIn("1 s", r.m.apply("cue_test", {"kind": "light", "seconds": 0.2}), "at least 1 second")

    def test_refused_on_air_or_with_a_set_and_ended_by_going_public(self):
        r = Rig()
        r.run(0.2, public=True)
        with self.assertRaisesRegex(st.StageError, "public stage"):
            r.m.apply("cue_test", {"kind": "light"})
        r.run(0.2, public=False)
        r.m.apply("add", {"name": "Jo"})
        r.m.apply("checkin", {"booking": "w1"})
        r.m.apply("start", {})
        with self.assertRaisesRegex(st.StageError, "armed or running"):
            r.m.apply("cue_test", {"kind": "chime"})
        r.m.apply("remove", {"booking": "w1"})
        r.m.apply("cue_test", {"kind": "light", "seconds": 5})
        with self.assertRaisesRegex(st.StageError, "already running"):
            r.m.apply("cue_test", {"kind": "light"})
        r.run(2.5)  # the remove just cleared the cues: no switch-on sooner than 2 s after it
        self.assertTrue(r.act.light_on)
        r.run(0.2, public=True)  # the stage goes public mid-test: off at once
        self.assertFalse(r.act.light_on)
        self.assertIsNone(r.m._test_until)
        r.run(0.2, public=False)
        with self.assertRaisesRegex(st.StageError, "light or chime"):
            r.m.apply("cue_test", {"kind": "siren"})

    def test_cue_clear_and_fault_end_the_test(self):
        r = Rig()
        r.run(0.2)
        r.m.apply("cue_test", {"kind": "light", "seconds": 5})
        r.run(1)
        r.m.apply("cue_clear", {})
        r.run(0.3)
        self.assertFalse(r.act.light_on)
        r.run(3)
        r.act.fail = True
        r.m.apply("cue_test", {"kind": "light", "seconds": 5})
        r.run(1)
        self.assertTrue(r.worker.fault)
        self.assertFalse(r.act.light_on)
        self.assertIsNone(r.m._test_until, "a fault ends the test")

    def test_one_chime(self):
        r = Rig()
        r.run(0.2)
        self.assertIn("one soft chime at volume 40", r.m.apply("cue_test", {"kind": "chime"}))
        r.m.apply("cue_test", {"kind": "chime"})
        r.run(2)
        self.assertEqual(len([e for e in r.act.events if e[1] == "chime"]), 1, "the worker's 20 s spacing holds")


class GatewayAndCliTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="privacy")
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["gateway"] = {"sources": {"website": {"enabled": True}, "twitch": {"enabled": True}}}
        self.home.paths.config.write_text(json.dumps(cfg))

    def at(self, hour, minute=0):
        return datetime(2026, 12, 8, hour, minute, tzinfo=NY).timestamp()  # a Tuesday: no show that night

    def test_only_local_and_outside_show_hours(self):
        g = gw.Gateway(self.home.paths, clock=Clock(self.at(15)))
        g.ledger.grant("website:host", "stage.manage", "owner", g.clock(), g.clock() + 3600)
        r = g.execute(gw.Principal("website", "website:host"), "cue.test", {"kind": "light"})
        self.assertFalse(r.ok)
        self.assertIn("only from the CLI or the Director Console", r.message)
        r = g.execute(gw.Principal("twitch", "twitch:5", frozenset({"moderator", "broadcaster"})), "cue.test",
                      {"kind": "light"})
        self.assertFalse(r.ok)
        owner = gw.Principal.owner("cli", "owner")
        r = g.execute(owner, "cue.test", {"kind": "light"})
        self.assertFalse(r.ok)
        self.assertIn("not running", r.message, "with no stream service, nothing to test (and nothing switched)")
        friday = datetime(2026, 12, 11, 21, 30, tzinfo=NY).timestamp()
        for when in (friday, friday - 55 * 60):  # 21:30 inside the window, and 20:35 (25 minutes before it)
            r = gw.Gateway(self.home.paths, clock=Clock(when)).execute(owner, "cue.test", {"kind": "chime"})
            self.assertFalse(r.ok)
            self.assertIn("show hours", r.message)
        r = g.execute(owner, "cue.test", {"kind": "siren"})
        self.assertFalse(r.ok)

    def test_not_in_public_or_rehearsal_modes(self):
        owner = gw.Principal.owner("cli", "owner")
        self.home.set_state(view="stage", private=None)
        r = gw.Gateway(self.home.paths, clock=Clock(self.at(15))).execute(owner, "cue.test", {"kind": "light"})
        self.assertEqual((r.ok, r.reason), (False, "mode"))

    def test_cli_needs_confirm(self):
        import box2_stage_cli
        c = box2_control.Control(self.home.paths, origin="cli")
        for argv in (["test", "light"], ["test"], ["test", "siren", "--confirm"], ["test", "light", "x", "--confirm"]):
            with self.assertRaises(box2_control.CommandError):
                with contextlib.redirect_stdout(io.StringIO()):
                    box2_stage_cli.main("cue", argv, c)


class SchemaInspectionTests(unittest.TestCase):
    """W1: the read-only inspector against a real PR #5 database, and the runbook's expected list."""

    PR5_REF = "origin/codex/private-room-top5"

    def pr5_db(self, path):
        import sqlite3
        import subprocess
        if subprocess.run(["git", "rev-parse", "--verify", "-q", self.PR5_REF], cwd=sup.REPO,
                          capture_output=True).returncode != 0:
            subprocess.run(["git", "fetch", "-q", "origin", "codex/private-room-top5:refs/remotes/" + self.PR5_REF[7:]],
                           cwd=sup.REPO, check=True, timeout=120)
        names = subprocess.run(["git", "ls-tree", "--name-only", self.PR5_REF, "migrations/"], cwd=sup.REPO,
                               capture_output=True, text=True, check=True).stdout.split()
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
        for name in sorted(n for n in names if n.endswith(".sql")):
            sql = subprocess.run(["git", "show", f"{self.PR5_REF}:{name}"], cwd=sup.REPO, capture_output=True,
                                 text=True, check=True).stdout
            db.executescript(sql)
            db.execute("INSERT INTO schema_migrations VALUES (?, ?)", (name.split("/")[-1], "2026-12-06T00:00:00Z"))
        db.execute("INSERT INTO show_nights(id,show_date,timezone,start_at_utc,end_at_utc,created_at) "
                   "VALUES (1,'2030-01-04','America/New_York','2030-01-05T02:00:00Z','2030-01-05T07:00:00Z','x')")
        db.execute("INSERT INTO slots(id,show_night_id,start_at_utc,end_at_utc,visibility) VALUES (1,1,'a','b','public')")
        db.execute("INSERT INTO bookings(id,slot_id,stage_name,full_name,email,performance_type,consent_level,"
                   "livestream_allowed,archive_allowed,clips_allowed,terms_version,consented_at,orientation_version,"
                   "created_at,updated_at) VALUES ('b1',1,'Marker Stage','Marker Legal','marker-7f3a@example.test',"
                   "'standup','private',0,0,0,'t','x','t','x','x')")
        db.commit()
        db.close()

    def test_read_only_names_only_and_matches_the_runbook(self):
        import hashlib
        import re
        import shutil
        import subprocess
        if not shutil.which("php"):
            raise AssertionError("php is required for the website tests (CI installs it)")
        tmp = sup.tmpdir(self)
        db = f"{tmp}/box2.sqlite"
        self.pr5_db(db)
        before = hashlib.sha256(open(db, "rb").read()).hexdigest()
        out = subprocess.run(["php", str(sup.REPO / "web" / "director" / "tools" / "schema_inspect.php"), db],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(hashlib.sha256(open(db, "rb").read()).hexdigest(), before, "the database is unchanged")
        import os
        self.assertEqual(sorted(os.listdir(tmp)), ["box2.sqlite"], "no journal or WAL file was created")
        for marker in ("Marker Stage", "Marker Legal", "marker-7f3a", "2030-01-04"):
            self.assertNotIn(marker, out.stdout, "never a row")
        self.assertIn("read-only open: yes", out.stdout)
        self.assertIn("- `001.sql`", out.stdout)
        table = lambda text: [l for l in text.splitlines() if l.startswith("| `")]
        doc = (sup.REPO / "docs" / "runbooks" / "ISSUE11_PHYSICAL_VALIDATION.md").read_text()
        expected = re.search(r"<!-- schema:pr5 -->(.*?)<!-- /schema:pr5 -->", doc, re.S).group(1)
        self.assertEqual(table(out.stdout), table(expected), "the runbook appendix matches PR #5's schema")
        bad = subprocess.run(["php", str(sup.REPO / "web" / "director" / "tools" / "schema_inspect.php"),
                              f"{tmp}/missing.sqlite"], capture_output=True, text=True, timeout=60)
        self.assertEqual(bad.returncode, 2)


if __name__ == "__main__":
    unittest.main()
