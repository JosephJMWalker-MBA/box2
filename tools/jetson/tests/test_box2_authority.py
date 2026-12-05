"""M2 privacy and authorization kernel: schedule, mode priority, authorities, audit."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))   # tools/jetson
sys.path.insert(0, str(HERE.parents[3]))   # repository root (stage_director)

import box2_authority as ba  # noqa: E402
from stage_director.core import BookingSnapshot, CaptureLifecycle, Mode, StageDirector  # noqa: E402

NY = ZoneInfo("America/New_York")
UTC = timezone.utc


def ny(*args) -> datetime:
    """Aware UTC instant for a New York wall-clock time (fold=0)."""
    return datetime(*args, tzinfo=NY).astimezone(UTC)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.s = ba.ShowSchedule()

    def test_default_is_every_night_21_to_02_new_york(self):
        self.assertEqual(self.s.describe(), "21:00-02:00 America/New_York, every night")
        for day in range(1, 8):  # one full week in December (EST), including Tuesday 2026-12-08
            self.assertTrue(self.s.is_live(ny(2026, 12, day, 21, 0)), day)
            self.assertTrue(self.s.is_live(ny(2026, 12, day, 23, 59)), day)
        self.assertFalse(self.s.is_live(ny(2026, 12, 8, 20, 59, 59)))
        self.assertTrue(self.s.is_live(ny(2026, 12, 9, 1, 59, 59)))
        self.assertFalse(self.s.is_live(ny(2026, 12, 9, 2, 0)))
        self.assertFalse(self.s.is_live(ny(2026, 12, 9, 12, 0)))

    def test_summer_boundaries_edt(self):
        self.assertFalse(self.s.is_live(ny(2026, 7, 4, 20, 59, 59)))
        self.assertTrue(self.s.is_live(ny(2026, 7, 4, 21, 0)))
        self.assertTrue(self.s.is_live(ny(2026, 7, 5, 1, 59, 59)))
        self.assertFalse(self.s.is_live(ny(2026, 7, 5, 2, 0)))

    def test_spring_forward_night_ends_when_clocks_jump(self):
        # 2027-03-14 02:00 EST does not exist; clocks go 01:59:59 EST -> 03:00 EDT (07:00 UTC).
        start, end = self.s.window_starting(date(2027, 3, 13))
        self.assertEqual(start, datetime(2027, 3, 14, 2, 0, tzinfo=UTC))   # 21:00 EST
        self.assertEqual(end, datetime(2027, 3, 14, 7, 0, tzinfo=UTC))     # 03:00 EDT
        self.assertEqual(end - start, timedelta(hours=5))
        self.assertTrue(self.s.is_live(datetime(2027, 3, 14, 6, 59, 59, tzinfo=UTC)))
        self.assertFalse(self.s.is_live(datetime(2027, 3, 14, 7, 0, tzinfo=UTC)))
        # The next night starts at 21:00 EDT = 01:00 UTC.
        self.assertEqual(self.s.window_starting(date(2027, 3, 14))[0], datetime(2027, 3, 15, 1, 0, tzinfo=UTC))

    def test_fall_back_night_covers_both_one_am_hours(self):
        start, end = self.s.window_starting(date(2026, 10, 31))
        self.assertEqual(start, datetime(2026, 11, 1, 1, 0, tzinfo=UTC))   # 21:00 EDT
        self.assertEqual(end, datetime(2026, 11, 1, 7, 0, tzinfo=UTC))     # 02:00 EST
        self.assertEqual(end - start, timedelta(hours=6))
        first_130 = datetime(2026, 11, 1, 1, 30, tzinfo=NY)               # fold=0 (EDT)
        second_130 = datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=NY)      # fold=1 (EST)
        self.assertTrue(self.s.is_live(first_130.astimezone(UTC)))
        self.assertTrue(self.s.is_live(second_130.astimezone(UTC)))
        self.assertFalse(self.s.is_live(datetime(2026, 11, 1, 7, 0, tzinfo=UTC)))

    def test_configurable_weekdays_and_exceptions(self):
        s = ba.ShowSchedule.from_config({"show_schedule": {
            "weekdays": ["sun", "mon", "wed", "thu", "fri", "sat"],
            "exceptions": {"2026-12-09": "off", "2026-12-15": "on"}}})
        self.assertFalse(s.is_live(ny(2026, 12, 8, 22, 0)))   # Tuesday excluded
        self.assertTrue(s.is_live(ny(2026, 12, 8, 1, 0)))     # Monday night continues past midnight
        self.assertFalse(s.is_live(ny(2026, 12, 9, 22, 0)))   # Wednesday overridden off (outside gig)
        self.assertTrue(s.is_live(ny(2026, 12, 15, 22, 0)))   # Tuesday overridden on
        self.assertEqual(s.next_window(ny(2026, 12, 8, 12, 0))[0], ny(2026, 12, 10, 21, 0))

    def test_legacy_hour_keys_and_seconds_until_live(self):
        s = ba.ShowSchedule.from_config({"show_start_hour": 21, "show_end_hour": 2})
        self.assertEqual((s.start, s.end), (dtime(21, 0), dtime(2, 0)))
        self.assertEqual(s.seconds_until_live(ny(2026, 11, 27, 17, 55)), 11100.0)
        self.assertEqual(s.seconds_until_live(ny(2026, 11, 27, 21, 30)), 0.0)
        self.assertEqual(s.seconds_until_live(ny(2026, 11, 27, 2, 10)), 67800.0)
        # Across the spring-forward day the wall-clock gap is 23 hours of real time shorter by one.
        self.assertEqual(s.seconds_until_live(ny(2027, 3, 14, 3, 0)), 18 * 3600.0)

    def test_naive_datetimes_are_new_york_wall_clock(self):
        self.assertEqual(ba.localize_naive(datetime(2026, 12, 5, 21, 0)), datetime(2026, 12, 6, 2, 0, tzinfo=UTC))
        with self.assertRaises(ValueError):
            self.s.is_live(datetime(2026, 12, 5, 21, 0))


class ModeResolutionTests(unittest.TestCase):
    def setUp(self):
        self.s = ba.ShowSchedule()
        self.p = ba.AuthorityPolicy()
        self.night = ny(2026, 12, 5, 22, 0)
        self.day = ny(2026, 12, 5, 15, 0)

    def mode(self, state, now=None, ticker=False, policy=None):
        return ba.resolve_mode(state, now or self.night, self.s, policy or self.p, ticker_privacy_forced=ticker).mode

    def test_priority_table(self):
        M = ba.OperatingMode
        cases = [
            ({"desired": "off", "view": "stage"}, False, M.OFF),
            ({"desired": "on", "view": "private"}, True, M.PRIVATE),          # private beats forced standby
            ({"desired": "on", "view": "stage"}, True, M.STANDBY),            # ticker privacy beats manual stage
            ({"desired": "on", "view": "privacy"}, False, M.STANDBY),
            ({"desired": "on", "view": "brb"}, False, M.STANDBY),
            ({"desired": "on", "view": "stage"}, False, M.PUBLIC_STAGE),
            ({"desired": "on", "view": "auto"}, False, M.PUBLIC_STAGE),       # nightly authorized window
            ({"desired": "test", "view": "auto"}, False, M.PUBLIC_STAGE),
        ]
        for state, forced, expected in cases:
            with self.subTest(state=state, forced=forced):
                self.assertEqual(self.mode(state, ticker=forced), expected)
        self.assertEqual(self.mode({"desired": "on", "view": "auto"}, now=self.day), M.STANDBY)

    def test_private_never_expires_into_public(self):
        past = (self.night - timedelta(hours=1)).timestamp()
        d = ba.resolve_mode({"desired": "on", "view": "private", "view_until": past}, self.night, self.s, self.p)
        self.assertEqual(d.mode, ba.OperatingMode.PRIVATE)

    def test_rehearse_is_public_and_expires_to_schedule(self):
        until = (self.day + timedelta(minutes=30)).timestamp()
        st = {"desired": "on", "view": "rehearse", "view_until": until}
        d = ba.resolve_mode(st, self.day, self.s, self.p)
        self.assertEqual((d.mode, d.view), (ba.OperatingMode.PUBLIC_REHEARSAL, "stage"))
        self.assertEqual(d.window[1], datetime.fromtimestamp(until, UTC))
        self.assertEqual(self.mode(st, now=self.day + timedelta(minutes=31)), ba.OperatingMode.STANDBY)
        self.assertEqual(self.mode(st, now=self.night + timedelta(days=1)), ba.OperatingMode.PUBLIC_STAGE)

    def test_owner_can_disable_nightly_stage(self):
        off = ba.AuthorityPolicy.from_config({"nightly_live_stage": {"enabled": False}})
        self.assertEqual(self.mode({"desired": "on", "view": "auto"}, policy=off), ba.OperatingMode.STANDBY)

    def test_nightly_decision_names_owner_authorization_and_window(self):
        d = ba.resolve_mode({"desired": "on", "view": "auto"}, self.night, self.s, self.p)
        self.assertIn("owner_standing_authorization", d.authorization)
        self.assertEqual(d.window, (ny(2026, 12, 5, 21, 0), ny(2026, 12, 6, 2, 0)))

    def test_ticker_privacy_flag(self):
        self.assertTrue(ba.ticker_privacy_forced({"privacy_mode": True}))
        self.assertTrue(ba.ticker_privacy_forced({"privacy_placeholder": {"enabled": True}}))
        self.assertFalse(ba.ticker_privacy_forced({"privacy_placeholder": {"enabled": False}}))
        self.assertFalse(ba.ticker_privacy_forced(None))


class AuthorityTests(unittest.TestCase):
    def test_private_never_acquires_the_room(self):
        a = ba.authorities_for(ba.OperatingMode.PRIVATE, ba.AuthorityPolicy())
        self.assertEqual((a.room_video, a.room_audio, a.face_tracking, a.asr), (False, False, False, False))
        self.assertTrue(a.broadcast_output, "continuous broadcast of house programming")
        self.assertTrue(a.exterior_camera, "owner decision: parking lot stays on")
        no_ext = ba.AuthorityPolicy.from_config({"exterior_camera": {"enabled": True, "in_private": False}})
        self.assertFalse(ba.authorities_for(ba.OperatingMode.PRIVATE, no_ext).exterior_camera)

    def test_standby_uses_sign_camera_without_room_audio(self):
        a = ba.authorities_for(ba.OperatingMode.STANDBY, ba.AuthorityPolicy())
        self.assertEqual((a.room_video, a.room_audio, a.face_tracking, a.asr), (True, False, False, False))
        legacy = ba.AuthorityPolicy.from_config({"mute_mic_in_privacy": False})
        self.assertTrue(ba.authorities_for(ba.OperatingMode.STANDBY, legacy).room_audio)

    def test_public_modes_and_off(self):
        for mode in ba.PUBLIC_MODES:
            a = ba.authorities_for(mode, ba.AuthorityPolicy())
            self.assertTrue(all(a.as_dict().values()), mode)
        self.assertFalse(ba.authorities_for(ba.OperatingMode.PUBLIC_STAGE,
                                            ba.AuthorityPolicy.from_config({"live_captions_enabled": False})).asr)
        self.assertFalse(any(ba.authorities_for(ba.OperatingMode.OFF, ba.AuthorityPolicy()).as_dict().values()))
        self.assertEqual(ba.authorities_for("bogus", ba.AuthorityPolicy()), ba.DENY_ALL)

    def test_exterior_camera_can_be_switched_off(self):
        p = ba.AuthorityPolicy.from_config({"exterior_camera": {"enabled": False}})
        for mode in (ba.OperatingMode.STANDBY, ba.OperatingMode.PRIVATE, ba.OperatingMode.PUBLIC_STAGE):
            self.assertFalse(ba.authorities_for(mode, p).exterior_camera)

    def test_diff(self):
        a = ba.authorities_for(ba.OperatingMode.PUBLIC_STAGE, ba.AuthorityPolicy())
        b = ba.authorities_for(ba.OperatingMode.PRIVATE, ba.AuthorityPolicy())
        self.assertEqual(set(a.diff(b)), {"room_video", "room_audio", "face_tracking", "asr",
                                          "session_capture", "session_transcription"})


class AuditedSettingsTests(unittest.TestCase):
    def test_weakening_settings_are_reported(self):
        keys = {w["key"] for w in ba.privacy_weakening_settings({
            "mute_mic_in_privacy": False, "gate_mic_offstage": False, "offstage_mic_scale": 0.2,
            "operator_confirmation_required": False})}
        self.assertEqual(keys, {"mute_mic_in_privacy", "gate_mic_offstage", "offstage_mic_scale",
                                "operator_confirmation_required"})
        self.assertEqual(ba.privacy_weakening_settings({}), [])

    def test_ticker_privacy_keys_no_longer_hot_reload(self):
        self.assertEqual(ba.ignored_ticker_privacy_keys({"audio_mixer": {"mute_mic_in_privacy": False, "mic_gain": 2}}),
                         ["mute_mic_in_privacy"])

    def test_audit_log_appends_and_tails(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = ba.AuditLog(Path(tmp) / "sub" / "audit.jsonl")
            log.record("mode_change", from_mode="standby", to_mode="private")
            log.record("nvr_ack")
            tail = log.tail(5)
            self.assertEqual([e["event"] for e in tail], ["mode_change", "nvr_ack"])
            self.assertTrue(tail[0]["ts_local"].endswith(("-05:00", "-04:00")))
            self.assertIsNone(ba.AuditLog(Path("/proc/forbidden/audit.jsonl")).record("x"))


class SubjectSelectionTests(unittest.TestCase):
    def test_rules(self):
        from stage_director.geometry import BoundingBox
        boxes = [BoundingBox(10, 10, 30, 30), BoundingBox(300, 10, 60, 60), BoundingBox(600, 10, 40, 40)]
        self.assertEqual(ba.choose_subject(boxes, "largest", 640).x, 300)
        self.assertEqual(ba.choose_subject(boxes, "left", 640).x, 10)
        self.assertEqual(ba.choose_subject(boxes, "right", 640).x, 600)
        self.assertEqual(ba.choose_subject(boxes, "center", 640).x, 300)
        self.assertIsNone(ba.choose_subject(boxes, "nearest", 640))
        self.assertIsNone(ba.choose_subject([], "largest", 640))


class HouseSnapshotLifecycleTests(unittest.TestCase):
    """The owner's authorization drives the real stage_director lifecycle and ends with its window."""

    def test_nightly_window_arms_runs_and_expires(self):
        s, p = ba.ShowSchedule(), ba.AuthorityPolicy()
        now = ny(2026, 12, 5, 21, 30)
        d = ba.resolve_mode({"desired": "on", "view": "auto"}, now, s, p)
        snap = BookingSnapshot(**ba.house_snapshot_fields(d, now))
        self.assertTrue(snap.booking_id.startswith("house-nightly-20261206T0200"))
        director = StageDirector()
        self.assertEqual(director.arm(snap, now).mode, Mode.ARMED)
        self.assertEqual(director.start_set(now, 0.0, host_confirmed=True).mode, Mode.LIVE)
        self.assertEqual(director.capture_lifecycle, CaptureLifecycle.LIVE_PUBLIC)
        end = d.window[1]
        last = director.tick(end - timedelta(seconds=1), (end - now).total_seconds() - 1)
        self.assertEqual(last.mode, Mode.LIVE)
        after = director.tick(end + timedelta(seconds=1), (end - now).total_seconds() + 1)
        self.assertNotEqual(after.mode, Mode.LIVE, "authorization ends with the window")

    def test_no_snapshot_outside_public_modes(self):
        s, p = ba.ShowSchedule(), ba.AuthorityPolicy()
        now = ny(2026, 12, 5, 15, 0)
        for view in ("auto", "private", "privacy"):
            d = ba.resolve_mode({"desired": "on", "view": view}, now, s, p)
            self.assertIsNone(ba.house_snapshot_fields(d, now), view)

    def test_status_reports_nvr_acknowledgment(self):
        s, p = ba.ShowSchedule(), ba.AuthorityPolicy()
        now = ny(2026, 12, 5, 15, 0)
        d = ba.resolve_mode({"desired": "on", "view": "private"}, now, s, p)
        st = ba.AuthorityState(d, ba.authorities_for(d.mode, p), p, s)
        self.assertIn("NOT acknowledged", st.as_status(now)["nvr_independent_recording"])
        st.nvr_ack_epoch = now.timestamp()
        self.assertIn("owner acknowledged", st.as_status(now)["nvr_independent_recording"])
        json.dumps(st.as_status(now))


if __name__ == "__main__":
    unittest.main()
