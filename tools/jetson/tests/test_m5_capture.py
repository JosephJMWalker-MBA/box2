"""M5b: the capture controller with a real ffmpeg recorder.

The camera is simulated by a synthetic H.264/AAC file played in real time (``-re``), so ffmpeg runs
exactly the command the service uses on the Jetson, minus the NVR URL. Each test checks what is
recorded, when recording stops, what happens to the operating mode, and that media is kept.
"""
import json
import shutil
import time
import unittest

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_authority  # noqa: E402
import box2_capture  # noqa: E402
import box2_control  # noqa: E402
import box2_sessions as bs  # noqa: E402

M = box2_authority.OperatingMode


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.home.set_state(desired="on", view="auto")
        self.src = sup.make_media(self.home.root / "camera.mp4", seconds=6)
        self.short = sup.make_media(self.home.root / "short.mp4", seconds=3)
        self.disk = [100.0]
        self.logs = []
        self.launcher = sup.Launcher()
        self.controllers = []

    def tearDown(self):
        for ctl in self.controllers:
            ctl.stop("test teardown")

    def controller(self, source=None, loop=True, **kw):
        source = source or self.src
        ctl = box2_capture.CaptureController(
            self.home.paths, lambda: str(source), ffmpeg=sup.FFMPEG, ffprobe=sup.FFPROBE, poll_s=0.2,
            realtime_source=True, loop_source=loop, transcribe_launcher=self.launcher,
            disk_free_fn=lambda p: self.disk[0], log=self.logs.append, secrets=("hunter2",), **kw)
        self.controllers.append(ctl)
        return ctl

    def segments(self, sid):
        return self.home.store().segments(sid)

    def assert_media_intact(self, sid, min_segments=1):
        store = self.home.store()
        s = store.require(sid)
        segs = store.segments(sid)
        self.assertGreaterEqual(len(segs), min_segments)
        for g in segs:
            path = store.segment_path(s, g)
            self.assertEqual(bs.sha256_file(path), g["sha256"])
            self.assertEqual(sup.probe_streams(path), ["audio", "video"], g)
        return segs

    def test_private_rehearsal_records_clean_media_and_finishes_to_standby(self):
        ctl = self.controller()
        ctl.start()
        session, _ = self.home.control().rehearsal_start(10, title="tag work")
        sid = session["id"]
        self.assertTrue(sup.wait_for(lambda: len(self.segments(sid)) >= 2, 20), self.logs)
        cap = json.loads(self.home.paths.capture_status.read_text())
        self.assertTrue(cap["recording"])
        self.assertEqual((cap["session_id"], cap["kind"]), (sid, bs.KIND_PRIVATE_REHEARSAL))
        self.assertEqual(self.home.control().status()["recording"], True)
        self.assertEqual(self.home.decision().mode, M.PRIVATE_REHEARSAL)
        s, msg = self.home.control().finish()
        self.assertEqual(s["state"], bs.FINISHED, msg)
        self.assertEqual(s["end_reason"], "operator ended the session")
        self.assertFalse(s["interrupted"])
        self.assertIsNone(ctl.recorder)
        self.assertEqual(self.home.decision().mode, M.STANDBY)
        segs = self.assert_media_intact(sid, 2)
        # Offsets follow the media: contiguous, starting near the session start.
        self.assertLess(segs[0]["start_offset_s"], 2.0)
        for a, b in zip(segs, segs[1:]):
            self.assertAlmostEqual(b["start_offset_s"], a["start_offset_s"] + a["duration_s"], delta=0.25)
        self.assertEqual([g["run"] for g in segs], [1] * len(segs))
        self.assertIn(sid, self.launcher.calls, "transcription is started for finished segments")
        events = [e["event"] for e in self.home.store().events(sid)]
        self.assertEqual(events[:2], ["created", "run_started"])
        self.assertIn("finished", events)
        audit = [a["event"] for a in self.home.audit_events()]
        self.assertIn("capture_started", audit)
        self.assertIn("capture_finished", audit)

    def test_grant_expiry_finishes_and_returns_to_standby(self):
        ctl = self.controller()
        ctl.start()
        session, _ = self.home.control().rehearsal_start(10)
        sid = session["id"]
        sup.wait_for(lambda: len(self.segments(sid)) >= 1, 20)
        box2_control.mutate_state(self.home.paths, lambda cur: cur["private_rehearsal"].update(
            until_epoch=time.time() + 1.0))
        self.assertTrue(sup.wait_for(lambda: "private_rehearsal" not in self.home.state(), 15))
        s = self.home.store().require(sid)
        self.assertEqual((s["state"], s["end_reason"]), (bs.FINISHED, "time up"))
        st = self.home.state()
        self.assertEqual((st["view"], st.get("private")), ("privacy", None))
        self.assertEqual(self.home.decision().mode, M.STANDBY)
        self.assertIn("private_rehearsal_expired", [a["event"] for a in self.home.audit_events()])
        self.assert_media_intact(sid)
        self.assertIsNone(ctl.recorder)

    def test_low_disk_stops_keeps_media_and_falls_back_to_private_room(self):
        cfg = dict(self.home.cfg, sessions=dict(self.home.cfg["sessions"], stop_free_gb=1.5))
        self.home.paths.config.write_text(json.dumps(cfg))
        ctl = self.controller()
        ctl.start()
        session, _ = self.home.control().rehearsal_start(10)
        sid = session["id"]
        sup.wait_for(lambda: len(self.segments(sid)) >= 1, 20)
        self.disk[0] = 0.4
        self.assertTrue(sup.wait_for(lambda: "private_rehearsal" not in self.home.state(), 15))
        s = self.home.store().require(sid)
        self.assertEqual(s["state"], bs.FINISHED)
        self.assertTrue(s["end_reason"].startswith("disk low"), s["end_reason"])
        self.assertTrue(self.home.state()["private"])
        self.assertEqual(self.home.decision().mode, M.PRIVATE, "nothing is captured once recording cannot continue")
        self.assertIn("disk_low", [e["event"] for e in self.home.store().events(sid)])
        self.assertIn("capture_stopped_disk_low", [a["event"] for a in self.home.audit_events()])
        self.assert_media_intact(sid)
        status = json.loads(self.home.paths.capture_status.read_text())
        self.assertIn("disk low", status["last_error"])

    def test_source_interruption_keeps_the_session_and_resumes(self):
        ctl = self.controller(source=self.short, loop=False)
        ctl.start()
        session, _ = self.home.control().rehearsal_start(10)
        sid = session["id"]
        store = self.home.store()
        self.assertTrue(sup.wait_for(lambda: any(e["event"] == "capture_resumed" for e in store.events(sid)), 25),
                        self.logs)
        self.assertTrue(sup.wait_for(lambda: any(g["run"] == 2 for g in self.segments(sid)), 15))
        s, _ = self.home.control().finish()
        self.assertEqual(s["state"], bs.FINISHED)
        self.assertTrue(s["interrupted"], "a gap marks the session as interrupted")
        segs = self.assert_media_intact(sid, 2)
        seqs = [g["seq"] for g in segs]
        self.assertEqual(seqs, sorted(set(seqs)), "segment numbers continue across runs")
        run1 = [g for g in segs if g["run"] == 1]
        run2 = [g for g in segs if g["run"] == 2]
        self.assertGreaterEqual(run2[0]["start_offset_s"], run1[-1]["start_offset_s"] + run1[-1]["duration_s"] - 0.25)
        self.assertIn("capture_gap", [e["event"] for e in store.events(sid)])
        self.assertTrue(any("retrying" in m for m in self.logs))

    def test_service_restart_resumes_the_same_session(self):
        first = self.controller()
        first.start()
        session, _ = self.home.control().rehearsal_start(10)
        sid = session["id"]
        sup.wait_for(lambda: len(self.segments(sid)) >= 1, 20)
        first.stop("service restart")
        self.controllers.remove(first)
        self.assertEqual(self.home.store().require(sid)["state"], bs.RECORDING, "a restart is not an end")
        self.assertIn("private_rehearsal", self.home.state())
        second = self.controller()
        second.start()
        self.assertTrue(sup.wait_for(lambda: any(g["run"] == 2 for g in self.segments(sid)), 20), self.logs)
        s, _ = self.home.control().finish()
        self.assertEqual(s["state"], bs.FINISHED)
        events = [e["event"] for e in self.home.store().events(sid)]
        self.assertIn("capture_interrupted", events)
        self.assertIn("capture_resumed", events)
        self.assert_media_intact(sid, 2)

    def test_orphaned_session_is_recovered_and_closed(self):
        store = self.home.store()
        orphan = store.create_session(bs.KIND_PRIVATE_REHEARSAL, state=bs.RECORDING)
        fresh = store.create_session(bs.KIND_PRIVATE_REHEARSAL)  # a command is still writing its request
        shutil.copyfile(self.short, store.media_dir(orphan) / "seg-00000.mp4")
        ctl = self.controller()
        ctl.poll_once()
        self.assertEqual(store.require(orphan["id"])["state"], bs.RECORDING, "recently alive: not an orphan yet")
        store.update(orphan["id"], started_epoch=time.time() - 120, heartbeat_epoch=time.time() - 60)
        ctl.poll_once()
        self.assertEqual(store.require(fresh["id"])["state"], bs.REQUESTED)
        s = store.require(orphan["id"])
        self.assertEqual(s["state"], bs.FINISHED)
        self.assertTrue(s["interrupted"])
        self.assertIn("interrupted", s["end_reason"])
        segs = store.segments(orphan["id"])
        self.assertEqual(len(segs), 1)
        self.assertAlmostEqual(segs[0]["duration_s"], 3.0, delta=0.3)
        self.assertIn("segment_recovered", [e["event"] for e in store.events(orphan["id"])])
        self.assertEqual(ctl.recorder_starts, 0)

    def test_requests_that_are_not_authorized_never_start_the_recorder(self):
        ctl = self.controller()
        cases = [
            # A guest grant without a consent reference is refused: the room stays private.
            ({"desired": "on", "view": "privacy", "private": True,
              "private_rehearsal": {"session_id": "x", "started_epoch": time.time(), "until_epoch": time.time() + 600,
                                    "subject": "guest", "authorized_by": "owner"}}, M.PRIVATE, True),
            # Stream off: the grant is cleared.
            ({"desired": "off", "view": "privacy", "private": True,
              "private_rehearsal": {"session_id": "y", "started_epoch": time.time(), "until_epoch": time.time() + 600,
                                    "subject": "owner", "authorized_by": "owner"}}, M.OFF, None),
            # A public recording request while the room is private.
            ({"desired": "on", "view": "privacy", "private": True,
              "public_recording": {"session_id": "z", "started_epoch": time.time()}}, M.PRIVATE, True),
            # A public recording request in standby.
            ({"desired": "on", "view": "privacy", "public_recording": {"session_id": "w"}}, M.STANDBY, None),
        ]
        for state, mode, private in cases:
            with self.subTest(mode=mode):
                box2_control.mutate_state(self.home.paths, lambda cur, st=state: dict(st))
                self.assertEqual(self.home.decision().mode, mode)
                ctl.poll_once()
                ctl.poll_once()
                st = self.home.state()
                self.assertIsNone(box2_control.active_request(st), st)
                self.assertEqual(st.get("private"), private)
        self.assertEqual(ctl.recorder_starts, 0)
        self.assertEqual(self.home.store().list_sessions(), [])

    def test_malformed_session_id_is_refused_once_and_room_stays_private(self):
        """A hand-edited request with a bad id records nothing and creates no sessions (fails closed)."""
        ctl = self.controller()
        now = time.time()
        for bad in ("../../etc", "x", "", "20261205-214501-pr-ZZZZ"):
            with self.subTest(bad=bad):
                box2_control.mutate_state(self.home.paths, lambda cur, b=bad: {
                    "desired": "on", "view": "privacy", "private": True,
                    "private_rehearsal": {"session_id": b, "started_epoch": now, "until_epoch": now + 600,
                                          "subject": "owner", "authorized_by": "owner"}})
                for _ in range(3):
                    ctl.poll_once()
                st = self.home.state()
                self.assertNotIn("private_rehearsal", st)
                self.assertTrue(st.get("private"), "fails closed to the private room, not to the stage")
                self.assertEqual(self.home.decision().mode, M.PRIVATE)
        self.assertEqual(ctl.recorder_starts, 0)
        self.assertEqual(self.home.store().list_sessions(), [])
        self.assertFalse((self.home.paths.home.parent / "etc").exists())
        refusals = [a for a in self.home.audit_events() if a["event"] == "capture_request_refused"]
        self.assertGreaterEqual(len(refusals), 1)

    def test_public_recording_stops_when_the_public_mode_ends(self):
        ctl = self.controller()
        ctl.start()
        c = self.home.control()
        c.set_view("stage")
        session, _ = c.record_start("late show")
        sid = session["id"]
        self.assertTrue(sup.wait_for(lambda: len(self.segments(sid)) >= 1, 20), self.logs)
        c.set_view("standby")
        self.assertTrue(sup.wait_for(lambda: "public_recording" not in self.home.state(), 15))
        s = self.home.store().require(sid)
        self.assertEqual(s["state"], bs.FINISHED)
        self.assertIn("not authorized in standby", s["end_reason"])
        self.assertIn("public_recording_ended", [a["event"] for a in self.home.audit_events()])
        self.assert_media_intact(sid)

    def test_one_transcription_at_a_time_and_hourly_purge_of_cancelled_sessions(self):
        ctl = self.controller()
        store = self.home.store()
        sids = []
        for i in range(4):
            s = store.create_session(bs.KIND_PRIVATE_REHEARSAL, title=f"take {i}")
            store.mark_recording(s["id"])
            shutil.copyfile(self.short, store.media_dir(s) / "seg-00000.mp4")
            store.add_segment(s["id"], 0, "seg-00000.mp4", 0.0, 3.0)
            store.finish(s["id"], "test")
            sids.append(s["id"])

        class Proc:
            rc = None

            def poll(self):
                return self.rc

        procs = {}
        ctl.transcribe_launcher = lambda sid: procs.setdefault(sid, Proc())
        now = time.time()
        for sid in sids[:3]:
            ctl._maybe_transcribe(sid, now, force=True)
        self.assertEqual(list(procs), sids[:1], "the others wait for the one transcription slot")
        ctl._tend_transcription(now + 1)
        self.assertEqual(list(procs), sids[:1])
        procs[sids[0]].rc = 0
        ctl._tend_transcription(now + 2)
        self.assertEqual(list(procs), sids[:2], "the next waiting session starts when the slot frees")
        procs[sids[1]].rc = 0
        ctl._tend_transcription(now + 3)
        self.assertEqual(list(procs), sids[:3], "then the last one")

        store.cancel(sids[0], now=now - 30 * 3600)   # cancelled 30 hours ago
        store.cancel(sids[3], now=now - 3600)        # cancelled an hour ago
        store.save(sids[1])
        ctl._next_purge = now + 10                   # a check has just run
        ctl._purge_cancelled(now)
        self.assertIsNotNone(store.get(sids[0]), "checked at most hourly")
        ctl._purge_cancelled(now + 11)
        self.assertIsNone(store.get(sids[0]), "removed after the 24-hour retention")
        self.assertEqual(store.require(sids[3])["state"], bs.CANCELLED, "still restorable within the retention")
        self.assertEqual(store.require(sids[1])["state"], bs.SAVED)
        self.assertEqual(store.require(sids[2])["state"], bs.FINISHED, "finished sessions are never purged")
        purges = [a for a in self.home.audit_events() if a["event"] == "sessions_purged"]
        self.assertEqual([p["sessions"] for p in purges], [[sids[0]]])

    def test_recorder_command_and_error_text(self):
        rec = box2_capture.SessionRecorder(self.home.root / "m", "http://192.0.2.10/flv?token=hunter2", run=3,
                                           first_seq=7, segment_seconds=60, ffmpeg=sup.FFMPEG, secrets=["hunter2"])
        cmd = rec.command()
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "copy", "the camera's video is never re-encoded")
        self.assertIn("-rw_timeout", cmd)
        self.assertEqual(cmd[cmd.index("-segment_start_number") + 1], "7")
        self.assertIn("movflags=+frag_keyframe+empty_moov+default_base_moof", cmd)
        self.assertEqual(box2_capture.scrub("open http://192.0.2.10/flv?token=hunter2 failed", ["hunter2"]),
                         "open http://192.0.2.10/flv?token=<hidden> failed")


if __name__ == "__main__":
    unittest.main()
