"""Linux pipe and delayed inference checks, synthetic inputs only."""
import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np
from tools.jetson import box2_control as control, box2_expiry as expiry, box2_captions as captions


class Edges(unittest.TestCase):
    def fence(self, seconds=.3):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = control.Paths.from_home(tmp.name)
        self.state = paths.state
        self.stage(seconds)
        cfg = {"nightly_live_stage": False}
        decision = control.current_decision(paths, cfg=cfg)[0]
        lease = expiry.Lease(paths, cfg, decision, lambda _: None)
        self.addCleanup(lease.cancel)
        self.assertTrue(lease.valid())
        return lease

    def stage(self, seconds):
        self.state.write_text(json.dumps(dict(desired="on", view="stage", view_until=time.time()+seconds)))

    def pipe(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        os.set_blocking(r, False)
        return r, w

    def test_partial_frame_aborts(self):
        r, w = self.pipe()
        lease = self.fence()
        with self.assertRaises(BrokenPipeError):
            expiry.send(w, bytes(2**21), lease, "video")
        self.assertLess(lease.last["video"], lease.end)
        self.assertTrue(os.read(r, 4096))
        self.assertFalse(expiry.send(w, b"late", lease, "video"))

    def test_backpressure(self):
        r, w = self.pipe()
        lease = self.fence()
        self.assertTrue(expiry.send(w, b"live", lease, "audio"))
        self.assertEqual(os.read(r, 4), b"live")
        with self.assertRaises(BlockingIOError):
            while True:
                os.write(w, bytes(4096))
        self.assertFalse(expiry.send(w, b"protected", lease, "audio"))
        self.assertTrue(lease.closed.wait(1))
        with self.assertRaises(BlockingIOError):
            while True:
                self.assertFalse(any(os.read(r, 4096)))
        self.assertFalse(expiry.transfer(w, b"secret", lease, "audio"))
        self.assertEqual(os.read(r, 6), bytes(6))

    def test_cancel_no_replay(self):
        lease = self.fence(10)
        self.state.write_text('{"desired":"on","view":"privacy","private":true}')
        self.assertTrue(lease.closed.wait(1))
        self.stage(20)
        lease.refresh()
        self.assertFalse(lease.valid())

    def test_cannot_extend(self):
        lease = self.fence()
        end = lease.end
        self.stage(10)
        lease.refresh()
        self.assertEqual(lease.end, end)
        self.assertTrue(lease.closed.wait(1))

    @patch.object(captions, "HAS_WHISPER", False)
    def test_late_inference(self):
        lease = self.fence(.65)
        log = self.state.parent / "synthetic.jsonl"
        engine = captions.LiveCaptionEngine(captions_log=log, pause_commit_s=.04)
        self.addCleanup(engine.stop)
        entered, release = threading.Event(), threading.Event()

        def decode(_):
            entered.set()
            release.wait(2)
            print("ASR-RETURN ms", round((time.monotonic()-lease.end)*1000, 3), flush=True)
            return "Synthetic speech"

        engine._run_whisper = decode
        pcm = np.full(2400, .25, dtype=np.float32)
        engine.push_mic_pcm48_mono(pcm, True, lease=lease)
        self.assertTrue(entered.wait(.5))
        self.assertTrue(lease.closed.wait(1))
        release.set()
        engine.push_mic_pcm48_mono(pcm, True, lease=lease)
        engine.stop()
        engine._worker.join(timeout=1)
        self.assertFalse(engine._worker.is_alive())
        self.assertFalse(engine._in_chunks)
        self.assertFalse(engine.get_snapshot().text)
        self.assertFalse(log.exists())

    def test_staging_straddle(self):
        r, w = self.pipe()
        lease = self.fence(3)
        real = os.write

        def late(fd, data):
            if data == b"secret":
                lease.end = time.monotonic()
            return real(fd, data)

        with patch.object(os, "write", late):
            self.assertFalse(expiry.transfer(w, b"secret", lease, "video"))
        self.assertEqual(os.read(r, 6), bytes(6))
        self.assertNotIn("video", lease.last)

    def test_torn_session_recovery(self):
        from unittest.mock import Mock
        r, w = self.pipe()
        lease = self.fence(.18)
        session = expiry.Encoder()
        proc = Mock()
        proc.poll.return_value = None
        session.attach(proc)
        with self.assertRaises(BrokenPipeError):
            session.write(w, b"x" * 2097152, lease, "video")
        proc.kill.assert_called_once()
        self.assertTrue(lease.closed.is_set())
        with self.assertRaises(BrokenPipeError):
            session.write(w, bytes(64), None, "audio")
        r2, w2 = self.pipe()
        fresh = expiry.Encoder()
        self.assertTrue(fresh.write(w2, b"house", None, "video"))
        self.assertEqual(os.read(r2, 5), b"house")

    def test_ambiguous_kernel_return(self):
        r, w = self.pipe()
        lease = self.fence(3)
        real = os.splice
        session = expiry.Encoder()

        def late(*args, **kwargs):
            n = real(*args, **kwargs)
            lease.end = time.monotonic()
            return n

        with patch.object(os, "splice", late), self.assertRaises(BrokenPipeError):
            session.write(w, b"unit", lease, "audio")
        self.assertTrue(session.retired.is_set())
        self.assertTrue(lease.closed.is_set())
        self.assertNotIn("audio", lease.last)
        # This represents completion before a delayed return. No recall claim.
        self.assertEqual(os.read(r, 4), b"unit")

    def test_bounded_silence(self):
        r, w = self.pipe()
        lease = self.fence()
        lease.cancel()
        os.set_blocking(w, False)
        with self.assertRaises(BlockingIOError):
            while True:
                os.write(w, bytes(4096))
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            expiry.transfer(w, b"sensitive", lease, "audio")
        elapsed = time.monotonic()-start
        print("FALLBACK", elapsed, flush=True)
        self.assertLess(elapsed, 1)

    def test_rapid_replay(self):
        lease = self.fence(5)
        original = self.state.read_bytes()
        for data in (b'{"private":true}', original):
            tmp = self.state.with_suffix(".next")
            tmp.write_bytes(data)
            tmp.replace(self.state)
        self.assertTrue(lease.closed.wait(1))
        self.assertFalse(lease.valid())
        decision = control.current_decision(lease.paths, cfg=lease.cfg)[0]
        new = expiry.Lease(lease.paths, lease.cfg, decision, lambda _: None)
        self.addCleanup(new.cancel)
        self.assertTrue(new.valid())
        r, w = self.pipe()
        self.assertFalse(expiry.send(w, b"old", lease, "audio"))
        self.assertTrue(expiry.send(w, b"new", new, "audio"))
        self.assertEqual(os.read(r, 6), b"new")

    def test_watch_loss(self):
        lease = self.fence(5)
        import ctypes
        libc = ctypes.CDLL(None)
        wd = libc.inotify_add_watch(lease.fd, os.fsencode(self.state.parent), 0xFC8)
        self.assertGreaterEqual(wd, 0)
        self.assertEqual(libc.inotify_rm_watch(lease.fd, wd), 0)
        self.assertTrue(lease.closed.wait(1))
        self.assertFalse(lease.valid())

    def test_clock_step_latches(self):
        lease = self.fence(4)
        with patch.object(expiry.time, "time", return_value=lease.wall+5):
            self.assertFalse(lease.valid())
        self.assertFalse(lease.valid())

    def test_rollback_cannot_extend(self):
        lease = self.fence(.15)
        with patch.object(expiry.time, "time", return_value=lease.wall-500):
            self.assertTrue(lease.closed.wait(1))
            self.assertFalse(lease.valid())

    def test_caption_commit_race(self):
        lease = self.fence(2)
        log = self.state.parent/"captions.jsonl"
        now = time.time()
        captions.append_caption_log(log, now, now+1, "Allowed", lease=lease)
        prior = log.read_bytes()
        self.assertIn(b"Allowed", prior)
        with patch.object(os, "fsync", side_effect=lambda _: lease.cancel()):
            captions.append_caption_log(log, now, now+1, "Forbidden", lease=lease)
        self.assertEqual(log.read_bytes(), prior)
        self.assertFalse(any(p.name.startswith("tmp") for p in log.parent.iterdir()))

    def test_caption_rename_race(self):
        lease = self.fence(2)
        log = self.state.parent/"captions.jsonl"
        now = time.time()
        captions.append_caption_log(log, now, now+1, "Allowed", lease=lease)
        prior = log.read_bytes()
        real = os.replace

        def delayed(src, dest):
            lease.cancel()
            return real(src, dest)

        with patch.object(os, "replace", delayed):
            captions.append_caption_log(log, now, now+1, "Late", lease=lease)
        self.assertIn("caption_rollback", lease.last)
        self.assertEqual(log.read_bytes(), prior)

    def test_real_encoder_generation_after_tear(self):
        import subprocess
        cmd = ["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray",
               "-s", "1024x1024", "-i", "pipe:0", "-f", "rawvideo", "pipe:1"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as old:
            session = expiry.Encoder()
            session.attach(old)
            lease = self.fence(2)
            real = os.splice

            def torn(*args, **kwargs):
                n = real(*args, **kwargs)
                self.assertLess(n, 1024**2)
                lease.cancel()
                return n

            with patch.object(os, "splice", torn), self.assertRaises(BrokenPipeError):
                session.write(old.stdin.fileno(), b"x"*1024**2, lease, "video")
            output, _ = old.communicate(timeout=3)
            self.assertLess(old.returncode, 0)
            self.assertEqual(output, b"")
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as clean:
            fresh = expiry.Encoder()
            fresh.attach(clean)
            frame = bytes(1024**2)
            self.assertTrue(fresh.write(clean.stdin.fileno(), frame, None, "video"))
            output, _ = clean.communicate(timeout=3)
            self.assertEqual(clean.returncode, 0)
            self.assertEqual(output, frame)

    def test_priming_shifts_video_past_raw_end(self):
        def packet(pts):
            field = bytes([0x21 | ((pts >> 29) & 14), (pts >> 22) & 255,
                           1 | ((pts >> 14) & 254), (pts >> 7) & 255,
                           1 | ((pts << 1) & 254)])
            header = bytes.fromhex("47 41 00 10 00 00 01 e0 00 00 80 80 05")
            return (header + field).ljust(188, b"Z")
        clock = expiry.RecorderClock(0)
        clock.push(packet(415620))
        clock.push(packet(424920))
        [(due, data)] = list(clock.ready())
        self.assertEqual(len(data), 188)
        self.assertGreater(due, 4.73965572361962)
        self.assertAlmostEqual(due, 4.742666666666667)
