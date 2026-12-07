"""Issue #14: reliable scheduled show starts, owner recovery and truthful output (deterministic, offline).

Times are real zoned instants in America/New_York. The incident instant is Sun 2026-12-06 21:02:38 EST.
Nothing here touches a camera, the NVR, Twitch or a service: "verified" means this device's own stream
status said so (the stream is faked here), and the runbook adds the independent check on Twitch.
"""
import json
import os
import subprocess
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

try:
    from tools.jetson.tests import m5_support as sup
    from tools.jetson.tests.test_m5_console import ConsoleTestBase
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore
    from tests.test_m5_console import ConsoleTestBase  # type: ignore

import box2_authority as A  # noqa: E402
import box2_capture  # noqa: E402
import box2_control  # noqa: E402
import box2_showstart as S  # noqa: E402

M = A.OperatingMode
NY = ZoneInfo("America/New_York")


def ny(*args):
    return datetime(*args, tzinfo=NY).astimezone(timezone.utc)


def ep(*args):
    return ny(*args).timestamp()


INCIDENT = ny(2026, 12, 6, 21, 2, 38)
SHOW_START = ep(2026, 12, 6, 21, 0)
NEXT_START = ep(2026, 12, 7, 21, 0)
CFG = {"show_schedule": {"timezone": "America/New_York", "start": "21:00", "end": "02:00",
                         "weekdays": ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]},
       "nightly_live_stage": {"enabled": True}}
SCHED = A.ShowSchedule.from_config(CFG)
POL = A.AuthorityPolicy.from_config(CFG)


def decide(state, at, forced=False):
    return A.resolve_mode(state, at, SCHED, POL, forced)


class Clock:
    def __init__(self, t):
        self.t = float(t)

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self), **CFG)
        self.clock = Clock(ep(2026, 12, 6, 20, 30))

    def ctl(self, origin="cli"):
        return box2_control.Control(self.home.paths, origin=origin, clock=self.clock, wait_s=0.5)

    def write_status(self, age_s=0.0, **kw):
        st = {"state": "live", "operating_mode": "public_stage", "view": "stage", "frame": 1000,
              "authority": {"reason": "nightly_live_window",
                            "authorities": {"room_video": True, "room_audio": True}},
              "show": {"room_frames": True}, "ptz": {"target": "stage", "ok": True}}
        st.update(kw)
        self.home.paths.status.write_text(json.dumps(st))
        t = self.clock.t - age_s
        os.utime(self.home.paths.status, (t, t))
        return st

    def events(self, name=None):
        ev = self.home.audit_events()
        return [e for e in ev if name is None or e.get("event") == name or e.get("command") == name]


# --------------------------------------------------------------------------- the incident, replayed
class IncidentReplayTests(Base):
    def test_the_deployed_standby_trap_and_the_fix(self):
        # Before the fix every standby path wrote view=privacy with no end: the nightly window never applied.
        legacy = {"desired": "on", "view": "privacy"}
        d = decide(legacy, INCIDENT)
        self.assertEqual((d.mode, d.reason, d.view), (M.STANDBY, "operator_standby", "privacy"))
        # The countdown card (drawn only in that view) then said SHOWTIME; it now says the show is delayed.
        self.assertEqual(S.countdown_words(0)[0], "SHOW DELAYED")
        # The owner gets the reason and the one command that clears it.
        pf = S.preflight(legacy, INCIDENT, SCHED, POL, False, {}, None)
        self.assertEqual(pf["verdict"], S.DELAYED)
        self.assertEqual(pf["blockers"][0]["code"], "standby_no_end")
        # A standby written by the fixed control layer ends at the start.
        bounded = {"desired": "on", "view": "privacy", "view_until": SHOW_START}
        self.assertEqual(decide(bounded, ny(2026, 12, 6, 20, 59, 59)).mode, M.STANDBY)
        d = decide(bounded, INCIDENT)
        self.assertEqual((d.mode, d.reason), (M.PUBLIC_STAGE, "nightly_live_window"))

    def test_every_standby_writer_now_ends_at_the_next_start(self):
        c = self.ctl()
        self.home.set_state(desired="on", view="auto")
        for run in (lambda: c.set_view("standby"), lambda: c.set_view("privacy"), lambda: c.set_view("brb"),
                    c.restore_standby, c.show_end):
            run()
            st = self.home.state()
            self.assertEqual((st["view"], st.get("view_until")), ("privacy", SHOW_START))
            self.assertEqual(decide(st, INCIDENT).mode, M.PUBLIC_STAGE)

    def test_finish_and_cancel_of_a_private_rehearsal_end_at_the_next_start(self):
        for action in ("finish", "cancel"):
            self.home.set_state(desired="on", view="privacy", private=True, private_rehearsal={
                "session_id": "20261206-200000-pr-ab12", "until_epoch": self.clock.t + 600})
            c = self.ctl()
            with mock.patch.object(box2_control.Control, "_await_or_finish", return_value={"id": "x", "state": "finished"}), \
                    mock.patch.object(c, "_store", mock.MagicMock()):
                c._store.cancel.return_value = {"id": "x"}
                c._store.summary.return_value = {"recorded_s": 1, "segments": 1, "transcript_state": "none"}
                (c.finish if action == "finish" else c.cancel)()
            st = self.home.state()
            self.assertEqual((st["view"], st.get("view_until"), st.get("private")), ("privacy", SHOW_START, None))

    def test_capture_expiry_writes_a_bounded_standby(self):
        cap = box2_capture.CaptureController(self.home.paths, lambda: "unused", log=lambda m: None)
        sid = "20261206-200000-pr-ab12"
        self.home.set_state(desired="on", view="privacy", private_rehearsal={
            "session_id": sid, "started_epoch": time.time() - 3600, "until_epoch": time.time() - 5,
            "subject": "owner", "consent_ref": "owner", "authorized_by": "owner", "origin": "cli"})
        cap.poll_once(now=ep(2026, 12, 6, 20, 45))       # ended before the show: standby until 21:00
        st = self.home.state()
        self.assertNotIn("private_rehearsal", st)
        self.assertEqual((st["view"], st.get("view_until")), ("privacy", SHOW_START))
        self.assertIn("private_rehearsal_expired", [e["event"] for e in self.home.audit_events()])
        self.home.set_state(private_rehearsal={
            "session_id": sid, "started_epoch": time.time() - 3600, "until_epoch": time.time() - 5,
            "subject": "owner", "consent_ref": "owner", "authorized_by": "owner", "origin": "cli"})
        cap.poll_once(now=ep(2026, 12, 6, 21, 30))       # ended inside the show: never straight to public
        self.assertEqual(self.home.state().get("view_until"), NEXT_START)
        self.assertEqual(decide(self.home.state(), ny(2026, 12, 6, 21, 31)).mode, M.STANDBY)


# --------------------------------------------------------------------------- scheduled start and preflight
class ScheduledStartTests(Base):
    def test_scheduled_start_is_ready_only_with_a_live_stream(self):
        st = {"desired": "on", "view": "auto"}
        at = ny(2026, 12, 6, 20, 30)
        self.assertEqual(decide(st, ny(2026, 12, 6, 20, 59, 59)).reason, "outside_nightly_window")
        self.assertEqual(decide(st, ny(2026, 12, 6, 21, 0, 0)).mode, M.PUBLIC_STAGE)
        live = {"state": "live", "operating_mode": "standby", "view": "privacy"}
        pf = S.preflight(st, at, SCHED, POL, False, live, 1.0)
        self.assertEqual((pf["verdict"], pf["at_start_mode"]), (S.READY, "public_stage"))
        # No status: never reported ready (nothing is fabricated).
        pf = S.preflight(st, at, SCHED, POL, False, None, None)
        self.assertEqual((pf["verdict"], pf["blockers"][0]["code"]), (S.BLOCKED, "stream_service_down"))

    def test_restart_around_showtime_resolves_from_state_and_time_alone(self):
        st = {"desired": "on", "view": "privacy", "view_until": SHOW_START}
        for at in (ny(2026, 12, 6, 21, 0, 0), ny(2026, 12, 6, 21, 0, 5), ny(2026, 12, 7, 1, 59, 59)):
            self.assertEqual(decide(st, at).mode, M.PUBLIC_STAGE)
        self.assertEqual(decide(st, ny(2026, 12, 7, 2, 0, 0)).reason, "outside_nightly_window")

    def test_stale_or_malformed_state_fails_closed(self):
        for bad in ("soon", "", [], {"x": 1}, True):
            st = {"desired": "on", "view": "privacy", "view_until": bad}
            self.assertEqual(decide(st, INCIDENT).reason, "operator_standby", bad)
        pf = S.preflight({"desired": "on", "view": "privacy", "view_until": "soon"}, ny(2026, 12, 6, 20, 0),
                         SCHED, POL, False, {"state": "live"}, 1.0)
        self.assertIn("standby_no_end", [b["code"] for b in pf["blockers"]])
        # A stale stream status is never "live".
        v = S.verify_output({"state": "live", "operating_mode": "public_stage", "view": "stage"}, 60.0)
        self.assertFalse(v["verified"])
        self.assertIn("stale", v["problems"][0])

    def test_midnight_and_dst_bounds_are_real_instants(self):
        b = S.standby_bound(SCHED, POL, ny(2026, 12, 7, 1, 30))       # inside the window that began Dec 6
        self.assertEqual(b, NEXT_START)
        b = S.standby_bound(SCHED, POL, ny(2026, 3, 8, 1, 30))        # spring forward (EST -> EDT at 2 AM)
        self.assertEqual(datetime.fromtimestamp(b, timezone.utc), datetime(2026, 3, 9, 1, 0, tzinfo=timezone.utc))
        b = S.standby_bound(SCHED, POL, ny(2026, 11, 1, 12, 0))       # fall back (EDT -> EST)
        self.assertEqual(datetime.fromtimestamp(b, timezone.utc), datetime(2026, 11, 2, 2, 0, tzinfo=timezone.utc))
        off = A.AuthorityPolicy.from_config({"nightly_live_stage": {"enabled": False}})
        self.assertIsNone(S.standby_bound(SCHED, off, INCIDENT))      # no schedule: standby holds

    def test_tuesday_style_schedules_and_exceptions_are_respected(self):
        sched = A.ShowSchedule.from_config({"show_schedule": {"weekdays": ["sun", "mon", "wed", "thu", "fri", "sat"],
                                                              "exceptions": {"2026-12-09": "off"}}})
        b = S.next_start_after(sched, ny(2026, 12, 8, 12, 0))         # Tuesday off, Wednesday Dec 9 overridden
        self.assertEqual(b, ny(2026, 12, 10, 21, 0))


class ConsentAndPolicyTests(Base):
    def test_private_rehearsal_conflict(self):
        grant = {"session_id": "20261206-200000-pr-ab12", "started_epoch": ep(2026, 12, 6, 20, 0),
                 "until_epoch": ep(2026, 12, 6, 21, 30), "subject": "owner", "consent_ref": "owner",
                 "authorized_by": "owner", "origin": "cli"}
        st = {"desired": "on", "view": "privacy", "private": True, "private_rehearsal": grant}
        pf = S.preflight(st, ny(2026, 12, 6, 20, 30), SCHED, POL, False, {"state": "live"}, 1.0)
        self.assertEqual((pf["verdict"], pf["blockers"][0]["code"]), (S.BLOCKED, "rehearsal_past_start"))
        self.assertEqual(decide(st, INCIDENT).mode, M.PRIVATE_REHEARSAL)       # nothing public while it runs
        # A grant that ends before the start: the capture clears it to a bounded standby, so the show starts.
        early = dict(grant, until_epoch=ep(2026, 12, 6, 20, 45))
        pf = S.preflight(dict(st, private_rehearsal=early), ny(2026, 12, 6, 20, 30), SCHED, POL, False,
                         {"state": "live"}, 1.0)
        self.assertEqual((pf["verdict"], pf["at_start_mode"]), (S.READY, "public_stage"))

    def test_start_refuses_without_permission_and_changes_nothing(self):
        self.clock.t = INCIDENT.timestamp()
        grant = {"session_id": "20261206-200000-pr-ab12", "started_epoch": self.clock.t - 600,
                 "until_epoch": self.clock.t + 1800, "subject": "owner", "consent_ref": "owner",
                 "authorized_by": "owner", "origin": "cli"}
        self.home.set_state(desired="on", view="privacy", private=True, private_rehearsal=grant)
        before = self.home.paths.state.read_text()
        with self.assertRaisesRegex(box2_control.CommandError, "private rehearsal is running"):
            self.ctl().show_start()
        self.assertEqual(self.home.paths.state.read_text(), before)
        # Ticker privacy flag: never overridden.
        self.home.set_state(private_rehearsal=None, private=None)
        self.home.paths.ticker.write_text(json.dumps({"privacy_mode": True}))
        before = self.home.paths.state.read_text()
        with self.assertRaisesRegex(box2_control.CommandError, "privacy flag"):
            self.ctl().show_start()
        self.assertEqual(self.home.paths.state.read_text(), before)
        self.home.paths.ticker.write_text("{}")
        # No standing authorization for the nightly stage: refused (the owner can still use "stage").
        cfg = dict(CFG, nightly_live_stage={"enabled": False})
        self.home.paths.config.write_text(json.dumps(dict(self.home.cfg, **cfg)))
        with self.assertRaisesRegex(box2_control.CommandError, "switched off"):
            self.ctl().show_start()
        self.assertEqual(self.home.paths.state.read_text(), before)
        # Outside the window: refused.
        self.home.paths.config.write_text(json.dumps(self.home.cfg))
        self.clock.t = ep(2026, 12, 6, 18, 0)
        with self.assertRaisesRegex(box2_control.CommandError, "No show window is open"):
            self.ctl().show_start()
        self.assertEqual(self.home.paths.state.read_text(), before)

    def test_a_refused_rehearsal_grant_never_opens_the_room(self):
        st = {"desired": "on", "view": "privacy", "private_rehearsal": {"session_id": "x"}}
        self.assertEqual(decide(st, INCIDENT).mode, M.PRIVATE)
        self.assertEqual(S.preflight(st, INCIDENT, SCHED, POL, False, {}, None)["verdict"], S.DELAYED)

    def test_safe_hold_never_ends_on_a_timer(self):
        self.ctl().show_hold(verify=False)
        st = self.home.state()
        self.assertTrue(st.get("private"))
        for at in (INCIDENT, ny(2026, 12, 7, 21, 0, 1), ny(2026, 12, 20, 22, 0)):
            d = decide(st, at)
            self.assertEqual(d.mode, M.PRIVATE)
            auths = A.authorities_for(d.mode, POL)
            self.assertFalse(auths.room_video or auths.room_audio)
        self.assertIn("show_hold", [e.get("command") for e in self.home.audit_events()])


# --------------------------------------------------------------------------- owner controls and verification
class OwnerControlTests(Base):
    def advance_frames(self, by=30, **kw):
        def sleep(_s):
            self.clock.t += 1.0
            cur = json.loads(self.home.paths.status.read_text())
            cur["frame"] = cur.get("frame", 0) + by
            cur.update(kw)
            self.home.paths.status.write_text(json.dumps(cur))
            os.utime(self.home.paths.status, (self.clock.t, self.clock.t))
        return sleep

    def test_owner_start_from_the_incident_state_is_verified_on_this_device(self):
        self.clock.t = INCIDENT.timestamp()
        self.home.set_state(desired="on", view="privacy")                 # the deployed trap
        self.write_status()
        out = self.ctl().show_start(sleep=self.advance_frames())
        self.assertIn("VERIFIED on this device", out)
        self.assertEqual(self.home.state()["view"], "auto")
        self.assertEqual(decide(self.home.state(), INCIDENT).mode, M.PUBLIC_STAGE)
        cmds = [e.get("command") for e in self.home.audit_events()]
        self.assertIn("show_start", cmds)
        res = [e for e in self.home.audit_events() if e.get("command") == "show_start_result"]
        self.assertTrue(res[-1]["verified"])

    def test_requested_is_not_reported_as_on_air(self):
        self.clock.t = INCIDENT.timestamp()
        self.home.set_state(desired="on", view="privacy")
        self.write_status(operating_mode="standby", view="privacy")       # the stream has not switched
        out = self.ctl().show_start(sleep=self.advance_frames())
        self.assertIn("NOT VERIFIED", out)
        self.assertIn("on-air view is 'privacy'", out)
        res = [e for e in self.home.audit_events() if e.get("command") == "show_start_result"]
        self.assertFalse(res[-1]["verified"])

    def test_duplicate_start_is_idempotent_and_retry_verifies_later(self):
        self.clock.t = INCIDENT.timestamp()
        self.home.set_state(desired="on", view="privacy")
        self.write_status(age_s=120)                                      # network outage / hung stream
        out = self.ctl().show_start(sleep=lambda s: setattr(self.clock, "t", self.clock.t + 1))
        self.assertIn("NOT VERIFIED", out)
        self.assertIn("stale", out)
        state_after_first = self.home.paths.state.read_text()
        self.write_status()                                               # the stream recovers
        out = self.ctl().show_start(sleep=self.advance_frames())          # retry: no second state change
        self.assertIn("already has the stage on air (no change)", out)
        self.assertIn("VERIFIED on this device", out)
        self.assertEqual(self.home.paths.state.read_text(), state_after_first)
        self.assertEqual([e.get("command") for e in self.home.audit_events()].count("show_start"), 1)

    def test_revocation_mid_transition_is_never_reported_live(self):
        self.clock.t = INCIDENT.timestamp()
        self.home.set_state(desired="on", view="privacy")
        self.write_status(operating_mode="standby", view="privacy")
        revoked = {"done": False}

        def sleep(_s):
            self.clock.t += 1.0
            if not revoked["done"]:
                revoked["done"] = True
                box2_control.Control(self.home.paths, clock=self.clock).set_view("private")
                self.write_status(operating_mode="private", view="privacy",
                                  authority={"reason": "operator_private",
                                             "authorities": {"room_video": False, "room_audio": False}})
        out = self.ctl().show_start(sleep=sleep)
        self.assertIn("NOT VERIFIED", out)
        self.assertEqual(decide(self.home.state(), INCIDENT).mode, M.PRIVATE)

    def test_component_failures_are_named(self):
        cases = {
            "camera did not confirm": {"ptz": {"target": "stage", "ok": False}},
            "not delivering pictures": {"show": {"room_frames": False}},
            "not 'live'": {"state": "recovering", "last_error": "ffmpeg exited: Connection refused"},
        }
        for words, kw in cases.items():
            st = dict({"state": "live", "operating_mode": "public_stage", "view": "stage", "frame": 5}, **kw)
            v = S.verify_output(st, 1.0)
            self.assertFalse(v["verified"], words)
            self.assertTrue(any(words in p for p in v["problems"]), (words, v))
        v = S.verify_output({"state": "live", "operating_mode": "public_stage", "view": "stage", "frame": 5}, 1.0,
                            prev_frame=5)
        self.assertIn("encoder is not advancing", v["problems"][0])

    def test_arm_fixes_only_leftover_standby_or_a_stopped_stream(self):
        self.write_status(operating_mode="standby", view="privacy")
        self.home.set_state(desired="on", view="privacy")                 # legacy, no end
        out = self.ctl().show_arm()
        self.assertIn("standby now ends at the show start", out)
        self.assertIn("SHOW: READY", out)
        self.assertEqual(self.home.state()["view_until"], SHOW_START)
        # Private (SAFE HOLD) is reported, not changed.
        self.home.set_state(private=True, view_until=None)
        before = self.home.paths.state.read_text()
        out = self.ctl().show_arm()
        self.assertIn("BLOCKER safe_hold", out)
        self.assertEqual(json.loads(before).get("private"), self.home.state().get("private"))
        # Stream off: turned on in a standby that ends at the start.
        self.home.set_state(desired="off", private=None, view="auto")
        self.ctl().show_arm()
        st = self.home.state()
        self.assertEqual((st["desired"], st["view"], st["view_until"]), ("on", "privacy", SHOW_START))
        # During the window ARM refuses: START SHOW is the command.
        self.clock.t = INCIDENT.timestamp()
        with self.assertRaisesRegex(box2_control.CommandError, "show start"):
            self.ctl().show_arm()

    def test_end_holds_through_tonight_and_tomorrow_starts(self):
        self.clock.t = ep(2026, 12, 6, 23, 0)
        self.ctl().show_end()
        st = self.home.state()
        self.assertEqual(st["view_until"], NEXT_START)
        self.assertEqual(decide(st, ny(2026, 12, 6, 23, 30)).mode, M.STANDBY)
        self.assertEqual(decide(st, ny(2026, 12, 7, 21, 0, 1)).mode, M.PUBLIC_STAGE)


class ConsoleShowTests(ConsoleTestBase):
    def test_show_controls_need_the_owner_and_never_misstate_standby(self):
        resp, _ = self.request("POST", "/action/show-start", {"confirm_public": "yes"})
        self.assertEqual(resp.status, 401)
        self.assertEqual(self.home.state().get("view"), "auto")
        self.login()
        self.home.set_state(view="privacy")
        _, page = self.request("GET", "/")
        for words in (b"START SHOW", b"SAFE HOLD", b"ARM tonight", b"END show", b'id="show-verdict"'):
            self.assertIn(words, page)
        api = json.loads(self.request("GET", "/api/status", headers={"Accept": "application/json"})[1])
        self.assertIn("The stage is NOT on air", api["on_air_text"])
        self.assertNotIn("PUBLIC", api["on_air_text"])
        self.assertTrue(api["show_text"].startswith("SHOW: "))
        before = self.home.paths.state.read_text()
        self.post("/action/show-start", {})                       # no confirmation tick: refused
        self.assertEqual(self.home.paths.state.read_text(), before)
        self.post("/action/show-hold")
        self.assertTrue(self.home.state().get("private"))
        self.post("/action/show-end")
        st = self.home.state()
        self.assertEqual((st["view"], st.get("private")), ("privacy", None))
        self.assertGreater(st["view_until"], time.time())
        cmds = [e.get("command") for e in self.home.audit_events()]
        self.assertIn("show_hold", cmds)
        self.assertIn("show_end", cmds)


class StreamWatchTests(unittest.TestCase):
    def setUp(self):
        import box2_stream
        self.b2s = box2_stream
        self.audit = []
        self.fake = SimpleNamespace(
            _show_watch={"requested_mono": None, "requested_epoch": None, "verified": False, "late": False},
            _decision=None, schedule=SCHED, auth_policy=POL, _last_room_frame_mono=None, current_view_mode="privacy",
            stats={}, audit=SimpleNamespace(record=lambda ev, **kw: self.audit.append(dict(kw, event=ev))),
            _show_deadline_s=30.0)

    def step(self, at, mono, state, view, room_mono=None):
        self.fake._decision = decide(state, at)
        self.fake.current_view_mode = view
        self.fake._last_room_frame_mono = room_mono
        with mock.patch.object(self.b2s, "log", lambda *a, **k: None):
            self.b2s.DirectorStream._watch_show_start(self.fake, at, mono)

    def test_blocked_start_is_audited_once_per_window_with_its_reason(self):
        legacy = {"desired": "on", "view": "privacy"}
        for i in range(5):
            self.step(ny(2026, 12, 6, 21, 0, i), 100.0 + i, legacy, "privacy", 100.0 + i)
        blocked = [a for a in self.audit if a["event"] == "show_start_blocked"]
        self.assertEqual(len(blocked), 1)
        self.assertEqual((blocked[0]["reason"], blocked[0]["mode"]), ("operator_standby", "standby"))
        self.assertFalse(self.fake.stats["show"]["verified"])

    def test_late_readiness_then_verified_and_camera_failure(self):
        auto = {"desired": "on", "view": "auto"}
        self.step(ny(2026, 12, 6, 21, 0, 0), 100.0, auto, "stage", None)       # no camera pictures yet
        self.step(ny(2026, 12, 6, 21, 0, 31), 131.0, auto, "stage", None)      # past the deadline
        late = [a for a in self.audit if a["event"] == "show_start_not_verified"]
        self.assertEqual(len(late), 1)
        self.assertIn("no stage camera pictures (house card on air)", late[0]["problems"])
        self.step(ny(2026, 12, 6, 21, 0, 40), 140.0, auto, "stage", 139.5)     # the camera arrives
        ok = [a for a in self.audit if a["event"] == "show_start_verified"]
        self.assertEqual(len(ok), 1)
        self.assertEqual(ok[0]["latency_s"], 40.0)
        self.assertTrue(self.fake.stats["show"]["verified"])
        self.step(ny(2026, 12, 6, 21, 1, 0), 160.0, auto, "stage", 159.9)      # no duplicate records
        self.assertEqual(len([a for a in self.audit if a["event"] == "show_start_verified"]), 1)


# --------------------------------------------------------------------------- truthful words
class WordingTests(unittest.TestCase):
    def test_countdown_never_claims_showtime(self):
        for rem in (0, -5):
            big, sub = S.countdown_words(rem)
            self.assertEqual(big, "SHOW DELAYED")
            self.assertNotIn("SHOWTIME", big + sub)
            self.assertNotIn("RETURNING", sub)
        self.assertIn("SCHEDULED 9:00 PM ET", S.countdown_words(60)[1])
        self.assertIn("SCHEDULED 8:30 PM ET", S.countdown_words(60, 20, 30)[1])

    def test_expired_seasonal_labels_retire(self):
        from datetime import date
        self.assertEqual(S.effective_seasonal_theme("black_friday", date(2026, 11, 27)), "black_friday")
        self.assertEqual(S.effective_seasonal_theme("black_friday", date(2026, 11, 30)), "black_friday")
        self.assertEqual(S.effective_seasonal_theme("black_friday", date(2026, 12, 6)), "classic")
        self.assertEqual(S.effective_seasonal_theme("thanksgiving", date(2026, 12, 6)), "classic")
        self.assertTrue(S.mentions_retired_theme("BLACK FRIDAY | STANDBY", date(2026, 12, 6)))
        self.assertFalse(S.mentions_retired_theme("BLACK FRIDAY | STANDBY", date(2026, 11, 27)))
        self.assertFalse(S.mentions_retired_theme("STAGE STANDBY", date(2026, 12, 6)))

    def test_stream_uses_the_retired_theme(self):
        import box2_stream
        from datetime import date
        self.assertEqual(box2_stream.seasonal_theme_now("black_friday", date(2026, 12, 6)), "classic")
        self.assertEqual(box2_stream.seasonal_theme_now("bf", date(2026, 11, 28)), "black_friday")


class CliTests(unittest.TestCase):
    def test_show_cli_reports_and_refuses_without_changing_state(self):
        home = Path(sup.tmpdir(self))
        (home / "config.json").write_text(json.dumps({"show_schedule": {"weekdays": []}}))
        env = dict(os.environ, BOX2_HOME=str(home))
        script = str(sup.JETSON / "box2_stream.py")
        r = subprocess.run([sys.executable, script, "show", "status", "--json"], env=env, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(json.loads(r.stdout)["verdict"], S.NO_SHOW)
        r = subprocess.run([sys.executable, script, "show", "start"], env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("REFUSED", r.stderr)
        self.assertFalse((home / "state.json").exists())


class GatewayShowTests(Base):
    """On the feature branch the console reaches the control layer through the shared gateway (Issue #11 V2)."""

    def setUp(self):
        super().setUp()
        try:
            import box2_gateway
        except ImportError:  # the deployed revision has no gateway: the console calls the control layer
            box2_gateway = None
        self.gw = box2_gateway

    def test_show_controls_are_venue_only(self):
        if self.gw is None:
            return
        cfg = json.loads(self.home.paths.config.read_text())
        cfg["gateway"] = {"sources": {"website": {"enabled": True, "capabilities": [
            "status.read", "view.safe", "view.auto"]}}}
        self.home.paths.config.write_text(json.dumps(cfg))
        g = self.gw.Gateway(self.home.paths, clock=self.clock)
        for cap in ("view.public", "view.auto"):  # even with every grant, the website cannot run them
            g.ledger.grant("website:owner", cap, "owner", self.clock(), self.clock() + 3600)
        self.home.set_state(desired="on", view="auto")
        web = self.gw.Principal("website", "website:owner")
        for cid, args in (("show.hold", {}), ("show.end", {}), ("show.arm", {}),
                          ("show.start", {"confirm_public": True})):
            before = self.home.paths.state.read_text()
            self.clock.t += 20.0  # past the gateway's remote rate limit, so the refusal is the venue rule
            r = g.execute(web, cid, args)
            self.assertFalse(r.ok, cid)
            self.assertIn("venue", r.message)
            self.assertEqual(self.home.paths.state.read_text(), before, cid)
        r = g.execute(web, "show.status")
        self.assertTrue(r.ok, r.message)
        self.assertTrue(r.message.startswith("SHOW: "))
        r = g.execute(self.gw.Principal.owner("console"), "show.hold")
        self.assertTrue(r.ok, r.message)
        self.assertTrue(self.home.state().get("private"))
        r = g.execute(self.gw.Principal.owner("console"), "show.end")
        self.assertTrue(r.ok, r.message)
        self.assertGreater(self.home.state()["view_until"], time.time())  # the gateway's control uses real time


class RunbookTests(unittest.TestCase):
    def test_every_command_in_the_owner_runbook_exists(self):
        import re
        text = (sup.REPO / "docs" / "runbooks" / "SHOW_START.md").read_text()
        shows = set(re.findall(r"box2-stream show ([a-z]+)", text))
        self.assertEqual(shows - {"status", "arm", "start", "hold", "end"}, set())
        self.assertIn("box2-stream show start --end-rehearsal", text)
        src = (sup.JETSON / "box2_stream.py").read_text() + (sup.JETSON / "box2_session_cli.py").read_text()
        for cmd in set(re.findall(r"`box2-stream ([a-z-]+)", text)) - {"show"}:
            self.assertRegex(src, rf"['\"]{re.escape(cmd)}['\"]", cmd)
        self.assertIn("finish [--then standby|auto|private]", src)


if __name__ == "__main__":
    unittest.main()
