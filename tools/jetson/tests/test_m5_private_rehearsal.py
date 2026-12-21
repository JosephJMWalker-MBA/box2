"""M5a: PRIVATE_REHEARSAL in the authority kernel and in the stream service.

Private rehearsal is an explicit, time-bounded operator grant for *local* capture and transcription.
It must never put room picture or sound on air, never arm on-air face tracking, never switch on live
captions, and never turn into the public stage on its own (not when the nightly window opens, not
when the grant expires).
"""
import itertools
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

try:
    from tools.jetson import box2_authority as ba
    from tools.jetson.tests import test_m2_authority_integration as m2
except ImportError:  # run from tools/jetson
    import box2_authority as ba  # type: ignore
    from tests import test_m2_authority_integration as m2  # type: ignore

M = ba.OperatingMode
NIGHT = datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc)   # 22:00 New York, inside the nightly window
DAY = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)    # 13:00 New York, outside


def grant(now, minutes=30, **kw):
    g = {"session_id": "s-test", "started_epoch": now.timestamp() - 1, "until_epoch": now.timestamp() + minutes * 60,
         "subject": "owner", "authorized_by": "owner", "origin": "test"}
    g.update(kw)
    return g


def state(now, **kw):
    return {"desired": "on", "view": "privacy", "private": True, "private_rehearsal": grant(now, **kw)}


class KernelTests(unittest.TestCase):
    def setUp(self):
        self.s = ba.ShowSchedule()
        self.p = ba.AuthorityPolicy()

    def resolve(self, st, now=NIGHT, policy=None):
        return ba.resolve_mode(st, now, self.s, policy or self.p)

    def test_grant_gives_private_rehearsal_even_inside_the_nightly_window(self):
        d = self.resolve(state(NIGHT))
        self.assertEqual(d.mode, M.PRIVATE_REHEARSAL)
        self.assertEqual(d.view, "privacy")
        self.assertIn("operator owner", d.authorization)
        self.assertIsNone(ba.house_snapshot_fields(d, NIGHT), "private rehearsal must never arm the on-air director")

    def test_authorities_never_put_the_room_on_air_under_any_policy(self):
        names = ("live_captions", "local_recording", "exterior_camera", "exterior_camera_in_private",
                 "standby_room_audio", "public_session_capture", "session_transcription")
        for values in itertools.product((True, False), repeat=len(names)):
            policy = ba.AuthorityPolicy(**dict(zip(names, values)))
            a = ba.authorities_for(M.PRIVATE_REHEARSAL, policy)
            with self.subTest(policy=policy):
                self.assertFalse(a.room_video)
                self.assertFalse(a.room_audio)
                self.assertFalse(a.asr)
                self.assertFalse(a.face_tracking)
                self.assertTrue(a.broadcast_output)
                self.assertTrue(a.session_capture)
                self.assertEqual(a.session_transcription, policy.session_transcription)

    def test_capture_authority_only_in_capture_modes(self):
        for mode in M:
            a = ba.authorities_for(mode, self.p)
            self.assertEqual(a.session_capture, mode in ba.CAPTURE_MODES, mode)
        off = ba.AuthorityPolicy(public_session_capture=False)
        self.assertFalse(ba.authorities_for(M.PUBLIC_STAGE, off).session_capture)
        self.assertFalse(ba.authorities_for(M.PUBLIC_STAGE, off).session_transcription)

    def test_expiry_returns_to_standby_not_to_the_public_stage(self):
        st = state(NIGHT)
        st["private_rehearsal"]["started_epoch"] = NIGHT.timestamp() - 1800
        st["private_rehearsal"]["until_epoch"] = NIGHT.timestamp() - 1
        d = self.resolve(st)
        self.assertEqual(d.mode, M.STANDBY)
        self.assertEqual(d.reason, "private_rehearsal_ended")
        self.assertFalse(ba.authorities_for(d.mode, self.p).session_capture)

    def test_invalid_grants_fail_closed_to_private_room(self):
        cases = {
            "guest without consent": state(NIGHT, subject="guest"),
            "unknown subject": state(NIGHT, subject="audience"),
            "no operator": state(NIGHT, authorized_by=""),
            "no session": state(NIGHT, session_id=""),
            "too long": state(NIGHT, minutes=241),
            "malformed": {"desired": "on", "private_rehearsal": {"session_id": "x"}},
            "not an object": {"desired": "on", "private_rehearsal": "yes"},
        }
        for name, st in cases.items():
            with self.subTest(name):
                d = self.resolve(st)
                self.assertEqual(d.mode, M.PRIVATE)
                self.assertTrue(d.reason.startswith("private_rehearsal_refused"), d.reason)
        disabled = ba.AuthorityPolicy.from_config({"private_rehearsal": {"enabled": False}})
        self.assertEqual(self.resolve(state(NIGHT), policy=disabled).mode, M.PRIVATE)

    def test_guest_with_consent_reference_and_configured_limit(self):
        d = self.resolve(state(NIGHT, subject="guest", consent_ref="signed form 2026-12-09"))
        self.assertEqual(d.mode, M.PRIVATE_REHEARSAL)
        self.assertIn("consent signed form", d.authorization)
        short = ba.AuthorityPolicy.from_config({"private_rehearsal": {"max_minutes": 20}})
        self.assertEqual(self.resolve(state(NIGHT, minutes=30), policy=short).mode, M.PRIVATE)

    def test_off_still_wins(self):
        st = state(DAY)
        st["desired"] = "off"
        self.assertEqual(self.resolve(st, DAY).mode, M.OFF)

    def test_status_labels(self):
        d = self.resolve(state(DAY), DAY)
        st = ba.AuthorityState(decision=d, authorities=ba.authorities_for(d.mode, self.p), policy=self.p,
                               schedule=self.s).as_status(DAY)
        self.assertEqual(st["mode_label"], "Private rehearsal")
        self.assertEqual(st["on_air"], "house programming only (no room picture or sound)")
        self.assertIn("NOT acknowledged", st["nvr_independent_recording"])


class ServiceTests(m2.AuthorityIntegrationBase):
    """The stream service with counted fake camera, microphone and encoder (see test_m2_authority_integration)."""

    def setUp(self):
        super().setUp()
        self.aims = []
        self.aim_times = []
        original = self.bs.DirectorStream._move_ptz

        def record(stream, target):
            self.aim_times.append(time.monotonic())
            self.aims.append(target)
            return original(stream, target)
        p = mock.patch.object(self.bs.DirectorStream, "_move_ptz", autospec=True, side_effect=record)
        p.start()
        self.addCleanup(p.stop)

    def rehearsal_state(self, minutes=30):
        now = datetime.now(timezone.utc)
        return dict(view="privacy", private=True, private_rehearsal=grant(now, minutes=minutes))

    def test_private_rehearsal_puts_nothing_from_the_room_on_air_and_aims_at_the_stage(self):
        self.write_state(desired="on", **self.rehearsal_state())
        s = self.start(self.cfg())
        time.sleep(3.0)
        self.assertEqual(s.stats["operating_mode"], "private_rehearsal")
        self.assertEqual(s.stats["authority"]["mode_label"], "Private rehearsal")
        self.assertEqual(self.rig.room_opens(), [], "the on-air room camera reader opened in private rehearsal")
        self.assertEqual(self.rig.mic_opens, [], "the on-air room microphone opened in private rehearsal")
        self.assertEqual(s.adapter.director.mode.value, "off")
        frames = self.frames_after(0)
        self.assertGreaterEqual(len(frames), 20, "house programming must continue on air")
        self.assertTrue(all(red < 0.01 for red in frames), "room pixels reached the broadcast")
        self.assertLess(self.max_gap(), m2.MAX_GAP_S)
        self.assertEqual(s._ptz_target, "stage")
        self.assertTrue(s.authorities.session_capture)
        self.assertFalse(s.authorities.asr)

    def test_standby_to_private_rehearsal_to_expiry(self):
        self._transition(False)

    def test_repeat_unforced_transition(self):
        self._transition(False)

    def test_detect_blocked_fake_sink_at_expiry(self):
        self._transition(True)

    def _transition(self, inject):
        spans = []
        blocked = []

        def trace(cls, name):
            original = getattr(cls, name)

            def call(obj, *args, **kwargs):
                start = time.monotonic()
                cpu = time.thread_time()
                try:
                    if inject and name == "write" and self.aims[-2:] == ["stage", "privacy"] and not blocked:
                        with self.rig.lock:
                            last = self.rig.frames[-1][0]
                        blocked.append(last)
                        time.sleep(max(0, last + 1.253702453 - time.monotonic()))
                    return original(obj, *args, **kwargs)
                finally:
                    spans.append((start, time.monotonic(), time.thread_time()-cpu, name))

            patcher = mock.patch.object(cls, name, call)
            patcher.start()
            self.addCleanup(patcher.stop)

        for method in ("_poll_authority", "_render_private_canvas", "_sync_director_authorization"):
            trace(self.bs.DirectorStream, method)
        for method in ("pause", "resume"):
            trace(self.bs.PrimaryCameraReader, method)
        trace(self.bs.box2_authority.AuditLog, "record")
        trace(m2.FakeEncoderStdin, "write")
        self.write_state(desired="on", view="privacy")
        s = self.start(self.cfg())
        self.assertTrue(m2.wait_for(lambda: len(self.rig.room_opens()) == 1, 3.0), "standby opens the wall-sign camera")
        t_start = time.monotonic()
        self.write_state(**self.rehearsal_state(minutes=0.05))  # 3-second grant
        self.assertTrue(m2.wait_for(lambda: s.stats.get("operating_mode") == "private_rehearsal", 1.5))
        self.assertTrue(m2.wait_for(lambda: s.cam_reader.paused, 1.0), "on-air camera reader must be released")
        self.assertIn("stage", self.aims)
        time.sleep(max(0.0, t_start + 1.2 - time.monotonic()))
        late = self.frames_after(t_start + 0.7)
        self.assertTrue(late and all(red < 0.01 for red in late))
        # Expiry: back to standby (wall sign), never to the public stage.
        self.assertTrue(m2.wait_for(lambda: s.stats.get("operating_mode") == "standby", 6.0))
        self.assertEqual(self.aims[-1], "privacy")
        self.assertEqual(self.rig.mic_opens, [])
        modes = [e.get("mode") for e in self.audit() if e["event"] == "mode_change"]
        self.assertEqual(modes[-2:], ["private_rehearsal", "standby"])
        self.assertTrue(m2.wait_for(lambda: self.rig.frames[-1][0] > self.aim_times[-1], 3.0))
        # The old failure left a scalar maximum with no phase. Report only synthetic
        # monotonic offsets. Keep the independent maximum-gap assertion unchanged.
        with self.rig.lock:
            frames = [t for t, _ in self.rig.frames]
        left, right = max(zip(frames, frames[1:]), key=lambda pair: pair[1] - pair[0])
        stage, expiry = self.aim_times[-2:]

        def phase(t):
            return "standby" if t < stage else "private" if t < expiry else "expiry"

        def ms(t):
            return round(t*1000, 2)

        print("G2-M5 phases", "injected" if inject else "natural",
              {label: max((ms(b-a) for a,b in zip(frames, frames[1:]) if phase(b) == label), default=None)
               for label in ("standby", "private", "expiry")},
              (phase(left), phase(right)),
              [(name, ms(a-left), ms(b-a), ms(cpu)) for a,b,cpu,name in spans if a < right and b > left])
        print("G2-M5 offsets_ms", dict(
            longest_gap=round((right-left)*1000, 2),
            start=round((left-t_start)*1000), end=round((right-t_start)*1000),
            aims=[(name, round((t-t_start)*1000)) for name, t in zip(self.aims, self.aim_times)]))
        if inject:
            self.assertEqual(blocked, [left])
            self.assertGreaterEqual(right-left, 1.2537)
            self.assertGreater(self.max_gap(), m2.MAX_GAP_S)
            self.assertTrue(any(name == "write" and b-a > m2.MAX_GAP_S and a < right and b > left
                                for a,b,_,name in spans))
            return
        self.assertLess(self.max_gap(), m2.MAX_GAP_S)

    def test_public_stage_to_private_rehearsal_revokes_on_air_room_media(self):
        self.write_state(desired="on", view="stage")
        s = self.start(self.cfg())
        self.assertTrue(m2.wait_for(lambda: self.rig.mic_opens and s.adapter.director.mode.value == "live", 6.0))
        t0 = time.monotonic()
        self.write_state(**self.rehearsal_state())
        self.assertTrue(m2.wait_for(lambda: s.cam_reader.paused and s.adapter.director.mode.value == "off", 1.5))
        self.assertTrue(m2.wait_for(lambda: any(kind == "mic" for kind, _ in self.rig.terminated), 1.5),
                        "on-air microphone process must be stopped")
        time.sleep(1.0)
        late = self.frames_after(t0 + 0.7)
        self.assertTrue(late and all(red < 0.01 for red in late), "room pixels on air after private rehearsal began")
        self.assertEqual(s._ptz_target, "stage", "the camera stays on the stage for the local recording")
        self.assertLess(self.max_gap(), m2.MAX_GAP_S)


if __name__ == "__main__":
    unittest.main()
