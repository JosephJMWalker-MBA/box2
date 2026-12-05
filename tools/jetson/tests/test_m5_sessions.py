"""M5b: durable session ledger, the owner's commands, transcription layers, preservation and export.

These tests use real SQLite and real ffmpeg/ffprobe (CI installs ffmpeg). The speech engine is a fake:
a real faster-whisper run is recorded as manual evidence, because CI does not install the model.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_archive  # noqa: E402
import box2_authority  # noqa: E402
import box2_capture  # noqa: E402
import box2_control  # noqa: E402
import box2_sessions as bs  # noqa: E402
import box2_transcribe as bt  # noqa: E402

M = box2_authority.OperatingMode


def stored_media(store, session, seq, src, offset, duration):
    dst = store.media_dir(session) / f"seg-{seq:05d}.mp4"
    shutil.copyfile(src, dst)
    store.add_segment(session["id"], seq, dst.name, offset, duration)
    return dst


# =========================================================================== ledger
class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(sup.tmpdir(self))
        self.store = bs.SessionStore(self.tmp / "s" / "sessions.db", self.tmp / "s")
        self.clip = sup.make_media(self.tmp / "src.mp4", seconds=2)

    def finished_session(self, **kw):
        s = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL, **kw)
        self.store.mark_recording(s["id"])
        stored_media(self.store, s, 0, self.clip, 0.0, 2.0)
        return self.store.finish(s["id"], "test")

    def test_ids_permissions_and_private_flag(self):
        a = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL, now=1765000000)
        b = self.store.create_session(bs.KIND_PUBLIC_PERFORMANCE, now=1765000000)
        self.assertRegex(a["id"], bs.SESSION_ID_RE)
        self.assertIn("-pr-", a["id"])
        self.assertIn("-pp-", b["id"])
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(a["privacy"], "private")
        self.assertEqual(b["privacy"], "public")
        self.assertEqual(oct(os.stat(self.store.sessions_dir).st_mode & 0o777), "0o700")
        self.assertEqual(oct(os.stat(self.store.db_path).st_mode & 0o777), "0o600")
        self.assertEqual(oct(os.stat(self.store.sessions_dir / a["id"]).st_mode & 0o777), "0o700")
        with self.assertRaises(ValueError):
            self.store.create_session("broadcast_everything")
        with self.assertRaises(ValueError):
            self.store.create_session(bs.KIND_PRIVATE_REHEARSAL, session_id="../../etc")

    def test_original_asr_cannot_be_changed_or_deleted_alone(self):
        s = self.finished_session()
        run = self.store.start_asr_run(s["id"], "fake", "m", {"beam": 1})
        self.store.add_observations(s["id"], 0, run, [{"start": 0.5, "end": 1.5, "text": " raw words "}], offset_s=10)
        for sql in ("UPDATE asr_observations SET text = 'edited'", "DELETE FROM asr_observations"):
            with self.subTest(sql=sql):
                with self.assertRaises(sqlite3.DatabaseError):
                    with self.store.connect() as db:
                        db.execute(sql)
        obs = self.store.observations(s["id"])
        self.assertEqual([(o["start_s"], o["end_s"], o["text"]) for o in obs], [(10.5, 11.5, " raw words ")])
        # Only removing the whole session removes them, and the guard is restored afterwards.
        self.store.delete_session(s["id"], "test")
        self.assertIsNone(self.store.get(s["id"]))
        self.assertFalse((self.store.sessions_dir / s["id"]).exists())
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM purge_allow").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM asr_observations").fetchone()[0], 0)

    def test_lifecycle_rules(self):
        empty = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL)
        failed = self.store.finish(empty["id"], "operator finish")
        self.assertEqual(failed["state"], bs.FAILED)
        self.assertIn("no media", failed["end_reason"])
        with self.assertRaises(ValueError):
            self.store.save(empty["id"])
        active = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL)
        with self.assertRaises(ValueError):
            self.store.save(active["id"])
        with self.assertRaises(ValueError):
            self.store.delete_session(active["id"], "x")
        s = self.finished_session(title="first")
        self.assertEqual(s["state"], bs.FINISHED)
        again = self.store.finish(s["id"], "second call")
        self.assertEqual(again["end_reason"], "test", "finish is idempotent")
        saved = self.store.save(s["id"], title="Tight five", notes="closer works")
        self.assertEqual((saved["state"], saved["title"], saved["notes"]), (bs.SAVED, "Tight five", "closer works"))
        with self.assertRaises(ValueError):
            self.store.cancel(s["id"])
        other = self.finished_session()
        c = self.store.cancel(other["id"], now=1000.0)
        self.assertEqual(c["state"], bs.CANCELLED)
        self.assertEqual(self.store.restore(other["id"])["state"], bs.FINISHED)
        self.store.cancel(other["id"], now=1000.0)
        self.assertEqual(self.store.purge_cancelled(3600, now=1000.0 + 3599), [])
        self.assertEqual(self.store.purge_cancelled(3600, now=1000.0 + 3600), [other["id"]])
        self.assertIsNone(self.store.get(other["id"]))
        self.assertEqual(self.store.require(s["id"])["state"], bs.SAVED, "saved sessions never expire")

    def test_segments_record_hash_size_and_resolve_paths(self):
        s = self.finished_session()
        g = self.store.segments(s["id"])[0]
        path = self.store.segment_path(s, g)
        self.assertEqual(g["sha256"], bs.sha256_file(path))
        self.assertEqual(g["bytes"], path.stat().st_size)
        self.assertEqual(self.store.next_seq(s["id"]), 1)
        ext = self.store.create_session(bs.KIND_IMPORTED_CLIP)
        self.store.add_segment(ext["id"], 0, str(self.clip), 0.0, 2.0, external=True)
        self.assertEqual(self.store.segment_path(ext, self.store.segments(ext["id"])[0]), self.clip)

    def test_search_quotes_user_text_and_skips_cancelled(self):
        keep = self.finished_session(title="keep")
        gone = self.finished_session(title="gone")
        for s, text in ((keep, "the airline food bit"), (gone, "airline food again")):
            run = self.store.start_asr_run(s["id"], "fake", "m", {})
            self.store.add_observations(s["id"], 0, run, [{"start": 1, "end": 2, "text": text}], 0)
        self.store.cancel(gone["id"])
        for store_fts in (True, False):
            with self.subTest(fts=store_fts):
                self.store.fts = store_fts and self.store.fts
                hits = self.store.search("airline food")
                self.assertEqual([h["session_id"] for h in hits], [keep["id"]])
                # Operators and wildcards are treated as plain text, never as query syntax.
                for nasty in ('food" OR "x', "NEAR(airline food)", "*", "%", "_", "a\\b", ""):
                    self.store.search(nasty)

    def test_transcript_state_reflects_segment_results(self):
        s = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL)
        self.assertEqual(self.store.refresh_transcript_state(s["id"]), "pending")
        self.store.mark_recording(s["id"])
        stored_media(self.store, s, 0, self.clip, 0, 2)
        stored_media(self.store, s, 1, self.clip, 2, 2)
        self.store.finish(s["id"], "t")
        self.store.set_segment_asr(s["id"], 0, "done")
        self.store.set_segment_asr(s["id"], 1, "failed", "boom")
        self.assertEqual(self.store.refresh_transcript_state(s["id"]), "partial")
        self.store.set_segment_asr(s["id"], 1, "no_audio")
        self.assertEqual(self.store.refresh_transcript_state(s["id"]), "complete")
        off = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL, transcribe=False)
        stored_media(self.store, off, 0, self.clip, 0, 2)
        self.assertEqual(self.store.segments(off["id"])[0]["asr_status"], "skipped")
        self.assertEqual(self.store.finish(off["id"], "t")["transcript_state"], "disabled")

    def test_two_writers_share_the_database(self):
        other = bs.SessionStore(self.store.db_path, self.store.sessions_dir)
        s = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL)
        errors = []

        def writer(store, tag):
            try:
                for i in range(25):
                    store.event(s["id"], f"{tag}-{i}")
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)
        threads = [threading.Thread(target=writer, args=(st, t)) for st, t in ((self.store, "a"), (other, "b"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len([e for e in self.store.events(s["id"]) if e["event"][0] in "ab"]), 50)

    def test_time_helpers(self):
        self.assertEqual(bs.parse_offset("1:15.5"), 75.5)
        self.assertEqual(bs.parse_offset("0:01:15"), 75)
        self.assertEqual(bs.hms(3725), "1:02:05")
        with self.assertRaises(ValueError):
            bs.parse_offset("1:2:3:4")
        # 1:30 AM New York on the night DST ends is ambiguous in local time; ids use the instant.
        self.assertEqual(bs.local_time(1793511000, "%H:%M %Z"), "01:30 EDT")
        self.assertEqual(bs.local_time(1793514600, "%H:%M %Z"), "01:30 EST")


# =========================================================================== transcription
class FakeEngine:
    name = "fake-asr"
    model = "fake-1"
    params = {"beam_size": 1}

    def __init__(self, results=None, fail_on=(), unavailable=False):
        self.results = results or [{"start": 0.2, "end": 1.0, "text": " Hello room.", "avg_logprob": -0.2,
                                    "no_speech_prob": 0.01},
                                   {"start": 1.1, "end": 1.8, "text": " (mumbled)", "avg_logprob": -2.0,
                                    "no_speech_prob": 0.9}]
        self.fail_on = set(fail_on)
        self.unavailable = unavailable
        self.calls = 0

    def ensure_ready(self):
        if self.unavailable:
            raise bt.TranscriptionUnavailable("model not installed")

    def transcribe_pcm(self, audio):
        self.calls += 1
        if self.calls in self.fail_on:
            raise RuntimeError("decoder crashed")
        assert audio.dtype.name == "float32" and audio.size > 16000
        return [dict(r) for r in self.results]


class TranscriptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(sup.tmpdir(self))
        self.store = bs.SessionStore(self.tmp / "s" / "sessions.db", self.tmp / "s")
        self.clip = sup.make_media(self.tmp / "a.mp4", seconds=2)
        self.silent = sup.make_media(self.tmp / "v.mp4", seconds=2, audio=False)
        self.s = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL)
        self.store.mark_recording(self.s["id"])
        stored_media(self.store, self.s, 0, self.clip, 0.0, 2.0)
        stored_media(self.store, self.s, 1, self.clip, 2.0, 2.0)
        self.store.finish(self.s["id"], "t")

    def hashes(self):
        return [g["sha256"] for g in self.store.segments(self.s["id"])], \
            [bs.sha256_file(self.store.segment_path(self.s, g)) for g in self.store.segments(self.s["id"])]

    def test_original_and_filtered_layers_are_separate_and_timed_to_the_media(self):
        result = bt.transcribe_session(self.store, self.s["id"], FakeEngine())
        self.assertEqual(result["state"], "complete")
        obs = self.store.observations(self.s["id"])
        self.assertEqual([round(o["start_s"], 2) for o in obs], [0.2, 1.1, 2.2, 3.1], "segment offsets applied")
        self.assertEqual(obs[0]["text"], " Hello room.", "original text stored exactly")
        self.assertIn("(mumbled)", [o["text"].strip() for o in obs], "low-confidence output is kept in the original")
        caps = self.store.caption_lines(self.s["id"])
        self.assertEqual([c["text"] for c in caps], ["Hello room.", "Hello room."])
        self.assertTrue(all(c["source"] == bt.CAPTION_FILTER_SOURCE for c in caps))
        self.assertEqual(self.store.asr_runs(self.s["id"])[0]["engine"], "fake-asr")
        recorded, actual = self.hashes()
        self.assertEqual(recorded, actual, "media untouched")

    def test_unavailable_engine_keeps_segments_pending_and_media_intact(self):
        result = bt.transcribe_session(self.store, self.s["id"], FakeEngine(unavailable=True))
        self.assertEqual(result["state"], "unavailable")
        s = self.store.require(self.s["id"])
        self.assertEqual(s["transcript_state"], "unavailable")
        self.assertIn("model not installed", s["transcript_error"])
        self.assertEqual([g["asr_status"] for g in self.store.segments(self.s["id"])], ["pending", "pending"])
        self.assertEqual(self.store.refresh_transcript_state(self.s["id"]), "unavailable", "stays visible")
        # Installing the model later and re-running completes it.
        self.assertEqual(bt.transcribe_session(self.store, self.s["id"], FakeEngine())["state"], "complete")

    def test_engine_switched_off_is_reported_not_silently_complete(self):
        result = bt.transcribe_session(self.store, self.s["id"], None)
        self.assertEqual(result["state"], "unavailable")
        self.assertIn("switched off", self.store.require(self.s["id"])["transcript_error"])
        self.assertIsNone(bt.engine_from_config({"sessions": {"asr_engine": "none"}}))
        with self.assertRaises(bt.TranscriptionUnavailable):
            bt.engine_from_config({"sessions": {"asr_engine": "cloud-something"}})
        eng = bt.engine_from_config({"sessions": {"asr_model": "tiny.en", "asr_model_dir": str(self.tmp / "none")}})
        self.assertTrue(eng.params["local_files_only"], "no downloads unless the owner allows them")

    def test_one_failed_segment_never_stops_the_rest_and_can_be_retried(self):
        result = bt.transcribe_session(self.store, self.s["id"], FakeEngine(fail_on={1}))
        self.assertEqual((result["done"], result["failed"], result["state"]), (1, 1, "partial"))
        segs = self.store.segments(self.s["id"])
        self.assertEqual([g["asr_status"] for g in segs], ["failed", "done"])
        self.assertIn("decoder crashed", segs[0]["asr_error"])
        first = [(o["id"], o["text"]) for o in self.store.observations(self.s["id"])]
        self.assertIn("transcription_failed", [e["event"] for e in self.store.events(self.s["id"])])
        retry = bt.transcribe_session(self.store, self.s["id"], FakeEngine(), retry_failed=True)
        self.assertEqual(retry["state"], "complete")
        after = [(o["id"], o["text"]) for o in self.store.observations(self.s["id"])]
        self.assertTrue(set(first) <= set(after), "earlier observations unchanged")
        self.assertEqual(len(self.store.asr_runs(self.s["id"])), 2)

    def test_segment_without_audio(self):
        stored_media(self.store, self.s, 2, self.silent, 4.0, 2.0)
        result = bt.transcribe_session(self.store, self.s["id"], FakeEngine())
        self.assertEqual((result["no_audio"], result["state"]), (1, "complete"))

    def test_damaged_segment_is_failed_not_fatal(self):
        bad = self.store.media_dir(self.s) / "seg-00002.mp4"
        bad.write_bytes(b"\x00" * 4096)
        self.store.add_segment(self.s["id"], 2, bad.name, 4.0, 2.0)
        result = bt.transcribe_session(self.store, self.s["id"], FakeEngine())
        self.assertEqual((result["done"], result["failed"], result["state"]), (2, 1, "partial"))

    def test_cli_worker_runs_as_a_separate_process(self):
        cfg = self.tmp / "config.json"
        cfg.write_text(json.dumps({"sessions": {"asr_engine": "none"}}))
        res = subprocess.run([sys.executable, str(sup.JETSON / "box2_transcribe.py"), "--db", str(self.store.db_path),
                              "--sessions-dir", str(self.store.sessions_dir), "--config", str(cfg),
                              "--session", self.s["id"]], capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 3, res.stderr)
        self.assertEqual(json.loads(res.stdout.strip().splitlines()[-1])["state"], "unavailable")


# =========================================================================== command layer
class ControlTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.c = self.home.control(wait_s=0.5)
        self.home.set_state(desired="on", view="auto")

    def test_private_rehearsal_request_is_rollback_safe(self):
        session, msg = self.c.rehearsal_start(minutes=30, title="new ten")
        st = self.home.state()
        self.assertEqual((st["view"], st["private"]), ("privacy", True))
        g = st["private_rehearsal"]
        self.assertEqual(g["session_id"], session["id"])
        self.assertAlmostEqual(g["until_epoch"] - g["started_epoch"], 1800, delta=1)
        self.assertEqual(self.home.decision().mode, M.PRIVATE_REHEARSAL)
        self.assertIn("ON THIS DEVICE ONLY", msg)
        self.assertIn("Nothing from the room goes on air", msg)
        # Older services: M2 reads the private flag (captures nothing); pre-M2 reads "privacy" as standby.
        self.assertTrue(box2_authority.is_private_state(st))
        self.assertNotIn(st["view"], ("stage", "rehearse", "auto"))
        a = self.home.audit_events()[-1]
        self.assertEqual((a["command"], a["private"], a["origin"], a["operator"]), ("rehearse", True, "cli", "owner"))

    def test_refusals(self):
        self.home.set_state(desired="off")
        with self.assertRaisesRegex(box2_control.CommandError, "stream is off"):
            self.c.rehearsal_start(5)
        self.home.set_state(desired="on")
        for minutes in (0, 241):
            with self.assertRaisesRegex(box2_control.CommandError, "Choose 1 to 240"):
                self.c.rehearsal_start(minutes)
        with mock.patch.object(box2_control, "disk_free_gb", return_value=1.0):
            cfg = dict(self.home.cfg, sessions=dict(self.home.cfg["sessions"], min_free_gb_to_start=4))
            self.home.paths.config.write_text(json.dumps(cfg))
            with self.assertRaisesRegex(box2_control.CommandError, "Nothing was recorded"):
                self.c.rehearsal_start(5)
            self.home.paths.config.write_text(json.dumps(self.home.cfg))
        self.c.rehearsal_start(5)
        with self.assertRaisesRegex(box2_control.CommandError, "already active"):
            self.c.rehearsal_start(5)
        with self.assertRaisesRegex(box2_control.CommandError, "public mode"):
            self.c.record_start()
        off = dict(self.home.cfg, private_rehearsal={"enabled": False})
        self.home.paths.config.write_text(json.dumps(off))
        self.c.finish()
        with self.assertRaisesRegex(box2_control.CommandError, "switched off"):
            self.c.rehearsal_start(5)

    def test_guest_needs_and_records_consent(self):
        session, _ = self.c.rehearsal_start(10, guest_consent="signed form 12/05 #3")
        self.assertEqual((session["subject"], session["consent_ref"]), ("guest", "signed form 12/05 #3"))
        self.assertEqual(self.home.decision().mode, M.PRIVATE_REHEARSAL)

    def test_finish_cancel_save_restore_without_a_running_service(self):
        session, msg = self.c.rehearsal_start(10)
        self.assertIn("does not look like it is running", msg)
        s, msg = self.c.finish()
        self.assertEqual(s["state"], bs.FAILED, "no recorder ran, so nothing was recorded")
        st = self.home.state()
        self.assertNotIn("private_rehearsal", st)
        self.assertEqual((st["view"], st.get("private")), ("privacy", None))
        self.assertEqual(self.home.decision().mode, M.STANDBY)
        # With media: cancel, restore, save.
        session, _ = self.c.rehearsal_start(10)
        clip = sup.make_media(self.home.root / "c.mp4", seconds=2)
        stored_media(self.c.store, self.c.store.require(session["id"]), 0, clip, 0, 2)
        s, msg = self.c.cancel()
        self.assertEqual(s["state"], bs.CANCELLED)
        self.assertIn("restore", msg)
        self.c.store.restore(session["id"])
        s, msg = self.c.save(session["id"], title="keeper")
        self.assertEqual((s["state"], s["title"]), (bs.SAVED, "keeper"))
        self.assertEqual([a["command"] for a in self.home.audit_events()],
                         ["rehearse", "finish", "rehearse", "cancel", "save"])

    def test_finish_then_choices(self):
        for then, mode, private in (("auto", None, None), ("private", M.PRIVATE, True), ("standby", M.STANDBY, None)):
            with self.subTest(then=then):
                self.c.rehearsal_start(10)
                self.c.finish(then=then)
                st = self.home.state()
                self.assertEqual(st.get("private"), private)
                if mode:
                    self.assertEqual(self.home.decision().mode, mode)
                else:
                    self.assertEqual(st["view"], "auto")

    def test_any_view_command_ends_a_private_rehearsal_first(self):
        for command in ("stage", "standby", "private", "auto", "off"):
            with self.subTest(command=command):
                self.home.set_state(desired="on")
                session, _ = self.c.rehearsal_start(10)
                msg = self.c.set_view(command)
                self.assertIn(session["id"], msg)
                self.assertNotIn("private_rehearsal", self.home.state())
                self.assertNotIn(self.c.store.require(session["id"])["state"], bs.ACTIVE_STATES)
        self.home.set_state(desired="on")
        self.c.rehearsal_start(10)
        msg = self.c.rehearse_public(5)
        self.assertIn("ON AIR", msg)
        self.assertIn("rehearse --private", msg)
        self.assertEqual(self.home.decision().mode, M.PUBLIC_REHEARSAL)
        self.assertNotIn("private_rehearsal", self.home.state())

    def test_public_recording_only_in_public_modes(self):
        self.c.set_view("stage")
        s, msg = self.c.record_start("open mic")
        self.assertEqual(self.home.state()["public_recording"]["session_id"], s["id"])
        self.assertEqual(s["privacy"], "public")
        with self.assertRaisesRegex(box2_control.CommandError, "already active"):
            self.c.record_start()
        s, msg = self.c.record_stop()
        self.assertNotIn("public_recording", self.home.state())
        with self.assertRaisesRegex(box2_control.CommandError, "No public recording"):
            self.c.record_stop()
        off = dict(self.home.cfg, sessions=dict(self.home.cfg["sessions"], public_capture=False))
        self.home.paths.config.write_text(json.dumps(off))
        with self.assertRaisesRegex(box2_control.CommandError, "switched off"):
            self.c.record_start()

    def test_restore_standby_clears_every_request(self):
        self.c.set_view("stage")
        self.c.record_start()
        msg = self.c.restore_standby()
        st = self.home.state()
        self.assertNotIn("public_recording", st)
        self.assertEqual(self.home.decision().mode, M.STANDBY)
        self.assertIn("STANDBY", msg)

    def test_status_reports_mode_session_timers_and_disk(self):
        session, _ = self.c.rehearsal_start(20)
        st = self.c.status()
        self.assertEqual((st["mode"], st["mode_label"], st["public"]), ("private_rehearsal", "Private rehearsal", False))
        self.assertFalse(st["authorities"]["room_video"])
        self.assertTrue(st["authorities"]["session_capture"])
        self.assertFalse(st["recording"], "no recorder attached")
        self.assertEqual(st["session"]["id"], session["id"])
        self.assertGreater(st["session"]["remaining_s"], 19 * 60)
        self.assertIn("disk_free_gb", st)
        json.dumps(st)

    def test_state_writes_are_serialized(self):
        def bump():
            for _ in range(40):
                box2_control.mutate_state(self.home.paths, lambda cur: cur.update(n=cur.get("n", 0) + 1))
        threads = [threading.Thread(target=bump) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.home.state()["n"], 120)
        self.assertEqual(oct(os.stat(self.home.paths.state).st_mode & 0o777), "0o644")


# =========================================================================== preservation and export
class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.c = self.home.control(wait_s=0.2)
        self.store = self.c.store

    def session_with_layers(self):
        clip = sup.make_media(self.home.root / "c.mp4", seconds=2)
        s = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL, title="bit")
        self.store.mark_recording(s["id"])
        stored_media(self.store, s, 0, clip, 0.0, 2.0)
        stored_media(self.store, s, 1, clip, 2.0, 2.0)
        run = self.store.start_asr_run(s["id"], "fake", "m", {"beam_size": 1})
        self.store.add_observations(s["id"], 0, run, [{"start": 0.5, "end": 1.5, "text": " First line.",
                                                        "avg_logprob": -0.1, "no_speech_prob": 0.0}], 0.0)
        self.store.add_observations(s["id"], 1, run, [{"start": 0.1, "end": 1.0, "text": " Second line, damn.",
                                                        "avg_logprob": -0.1, "no_speech_prob": 0.0}], 2.0)
        self.store.add_caption_lines(s["id"], [{"start_s": 0.5, "end_s": 1.5, "text": "First line."}], "filter:v1")
        self.store.add_highlight(s["id"], 2.0, 3.5, "closer", "tighten")
        return self.store.finish(s["id"], "t")

    def test_portable_export_is_complete_and_verifiable(self):
        s = self.session_with_layers()
        out = box2_archive.export_session(self.store, s["id"], self.home.root / "exports")
        manifest = json.loads((out / "manifest.json").read_text())
        self.assertEqual((manifest["format"], manifest["version"]), ("box2-session-export", 1))
        self.assertEqual(manifest["session"]["privacy"], "private")
        self.assertIn("do not establish authorship", manifest["evidence_note"].lower().replace("they ", ""))
        self.assertEqual([m["file"] for m in manifest["media"]], ["media/seg-00000.mp4", "media/seg-00001.mp4"])
        self.assertEqual(box2_archive.verify_export(out), [])
        orig = (out / "transcript.original.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(x)["text"] for x in orig], [" First line.", " Second line, damn."])
        self.assertIn("00:00:02,100 --> 00:00:03,000", (out / "transcript.original.srt").read_text())
        self.assertTrue((out / "transcript.original.vtt").read_text().startswith("WEBVTT"))
        self.assertNotIn("Second", (out / "captions.filtered.srt").read_text(), "layers stay separate")
        self.assertEqual(json.loads((out / "highlights.json").read_text())[0]["label"], "closer")
        (out / "media" / "seg-00001.mp4").write_bytes(b"tampered")
        self.assertTrue(any("seg-00001" in p for p in box2_archive.verify_export(out)))
        # Variants: without media, and as a zip.
        lite = box2_archive.export_session(self.store, s["id"], self.home.root / "exports", include_media=False)
        self.assertFalse((lite / "media").exists())
        self.assertNotEqual(lite, out)
        z = box2_archive.export_session(self.store, s["id"], self.home.root / "exports", make_zip=True)
        with zipfile.ZipFile(z) as zf:
            self.assertIn(f"{z.stem}/manifest.json", zf.namelist())
        z2 = box2_archive.export_session(self.store, s["id"], self.home.root / "exports", make_zip=True)
        self.assertNotEqual(z2, z, "a later zip export never overwrites an earlier one")
        self.assertTrue(z.exists() and z2.exists())
        active = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL)
        with self.assertRaises(box2_control.CommandError):
            box2_archive.export_session(self.store, active["id"], self.home.root / "exports")

    def test_render_and_parse_round_trip(self):
        lines = [{"start_s": 1.25, "end_s": 2.5, "text": "one"}, {"start_s": 3661.0, "end_s": 3662.0, "text": "two"}]
        back = box2_archive.parse_srt(box2_archive.to_srt(lines))
        self.assertEqual([(round(x["start_s"], 2), x["text"]) for x in back], [(1.25, "one"), (3661.0, "two")])
        self.assertIn("[1:01:01] two", box2_archive.to_txt(lines))

    def ring(self, files, now):
        ring = self.home.paths.clip_base(self.home.cfg) / "ring"
        src = sup.make_media(self.home.root / "ring-src.ts", seconds=3, fmt="mpegts")
        for i, end in enumerate(files):
            p = ring / f"seg_{i:04d}.ts"
            p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, p)
            os.utime(p, (now - end, now - end))
        return ring

    def audit_line(self, ts, **kw):
        with self.home.paths.audit.open("a") as fh:
            fh.write(json.dumps({"ts_utc": datetime.fromtimestamp(ts, timezone.utc).isoformat(), **kw}) + "\n")

    def test_preserve_from_ring_needs_audit_coverage_or_explicit_confirmation(self):
        now = time.time()
        cfg = dict(self.home.cfg, clip_segment_seconds=3)
        self.home.paths.config.write_text(json.dumps(cfg))
        self.ring([60, 57, 54, 3600], now)
        log = self.home.paths.clip_base(cfg) / "captions.jsonl"
        log.write_text(json.dumps({"start_epoch": now - 62, "end_epoch": now - 61, "text": "on-air caption"}) + "\n")
        with self.assertRaisesRegex(box2_control.CommandError, "accept-unaudited"):
            box2_archive.preserve_from_ring(self.c, minutes=2)
        self.assertEqual(self.store.list_sessions(), [], "nothing created when refused")
        self.audit_line(now - 7200, event="service_start", mode="standby", reason="outside_window")
        self.audit_line(now - 90, event="mode_change", mode="public_stage", reason="manual_stage")
        s = box2_archive.preserve_from_ring(self.c, minutes=2, title="last set")
        self.assertEqual((s["kind"], s["state"], s["title"]), (bs.KIND_PRESERVED_BROADCAST, bs.FINISHED, "last set"))
        prov = json.loads(s["provenance_json"])
        self.assertTrue(prov["audit_coverage"])
        self.assertEqual([m["mode"] for m in prov["modes_on_air"]], ["standby", "public_stage"])
        self.assertEqual(len(prov["ring_files"]), 3, "the hour-old ring file is outside the window")
        segs = self.store.segments(s["id"])
        self.assertEqual(len(segs), 3)
        for g in segs:
            self.assertEqual(sup.probe_streams(self.store.segment_path(s, g)), ["audio", "video"])
        self.assertEqual([round(g["start_offset_s"]) for g in segs], [0, 3, 6])
        caps = self.store.caption_lines(s["id"])
        self.assertEqual([(c["text"], c["source"]) for c in caps], [("on-air caption", box2_archive.LIVE_CAPTIONS_SOURCE)])
        self.assertEqual(self.store.observations(s["id"]), [], "live captions are never stored as original ASR")
        # The ring itself is left as it was.
        self.assertEqual(len(list((self.home.paths.clip_base(cfg) / "ring").glob("*.ts"))), 4)

    def test_preserve_unaudited_window_records_the_owner_confirmation(self):
        now = time.time()
        self.home.paths.config.write_text(json.dumps(dict(self.home.cfg, clip_segment_seconds=3)))
        self.ring([30], now)
        s = box2_archive.preserve_from_ring(self.c, minutes=1, accept_unaudited=True)
        prov = json.loads(s["provenance_json"])
        self.assertTrue(prov["owner_confirmed_unaudited"])
        self.assertEqual([m["mode"] for m in prov["modes_on_air"]], ["unknown (no audit record)"])
        self.assertTrue(self.home.audit_events()[-1]["accept_unaudited"])
        with self.assertRaisesRegex(box2_control.CommandError, "nothing between"):
            box2_archive.preserve_from_ring(self.c, since_epoch=now - 10000, until_epoch=now - 9000)

    def test_import_saved_clips_by_reference(self):
        saved = self.home.paths.clip_base(self.home.cfg) / "saved"
        clip = sup.make_media(saved / "clip_20261204_223000.mp4", seconds=2)
        (saved / "clip_20261204_223000.srt").write_text("1\n00:00:00,500 --> 00:00:01,500\nhello there\n")
        before = (bs.sha256_file(clip), clip.stat().st_mtime)
        imported = box2_archive.import_saved_clips(self.c)
        self.assertEqual(len(imported), 1)
        s = imported[0]
        g = self.store.segments(s["id"])[0]
        self.assertEqual((g["external"], Path(g["path"])), (1, clip.resolve()))
        self.assertEqual([c["text"] for c in self.store.caption_lines(s["id"])], ["hello there"])
        self.assertEqual((bs.sha256_file(clip), clip.stat().st_mtime), before, "original untouched")
        self.assertEqual(box2_archive.import_saved_clips(self.c), [], "importing twice adds nothing")
        out = box2_archive.export_session(self.store, s["id"], self.home.root / "x")
        self.assertEqual(box2_archive.verify_export(out), [])
        # Deleting the imported session never deletes the original clip.
        self.store.delete_session(s["id"], "test")
        self.assertTrue(clip.exists())


if __name__ == "__main__":
    unittest.main()
