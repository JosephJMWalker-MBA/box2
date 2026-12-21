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
