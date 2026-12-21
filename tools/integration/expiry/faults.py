"""Additional negative controls, without rerunning the writer benchmark."""
import os
import struct
import time
import unittest
from unittest.mock import patch

from tools.jetson.tests import test_m2_authority_integration as m2
from tools.jetson.tests import test_expiry_edges as edges


class Faults(unittest.TestCase):
    fence = edges.Edges.fence
    stage = edges.Edges.stage

    def test_overflow(self):
        lease = self.fence(5)
        read = os.read
        def overflow(fd, count):
            if fd == lease.fd:
                return struct.pack("iIII", -1, 0x4000, 0, 0)
            return read(fd, count)
        with patch.object(os, "read", overflow):
            self.state.with_name("unrelated").write_text("wake")
            self.assertTrue(lease.closed.wait(1))
        self.assertFalse(lease.valid())

    def test_missing_malformed(self):
        for data in (None, b"{"):
            lease = self.fence(5)
            if data is None:
                self.state.unlink()
            else:
                self.state.write_bytes(data)
            self.assertTrue(lease.closed.wait(1))
            self.assertFalse(lease.valid())
            decision = edges.control.current_decision(lease.paths, cfg=lease.cfg,
                         state=dict(desired="on", view="stage"))[0]
            initial = edges.expiry.Lease(lease.paths, lease.cfg, decision, lambda _: None)
            self.addCleanup(initial.cancel)
            self.assertFalse(initial.valid())

    @patch.object(edges.captions, "HAS_WHISPER", False)
    def test_worker_restart(self):
        lease = self.fence(4)
        log = self.state.parent/"speech.jsonl"
        pcm = edges.np.full(2400, .25, dtype=edges.np.float32)
        lease.cancel()
        for _ in range(2):
            engine = edges.captions.LiveCaptionEngine(captions_log=log)
            engine.push_mic_pcm48_mono(pcm, True, lease=lease)
            engine.stop()
            engine._worker.join(1)
            self.assertFalse(engine._worker.is_alive())
            self.assertFalse(engine._in_chunks)
            self.assertFalse(engine.get_snapshot().text)
            self.assertFalse(log.exists())


class Grants(m2.AuthorityIntegrationBase):
    def test_fresh_operator_grant(self):
        self.write_state(desired="on", view="stage")
        stream = self.start(self.cfg(nightly_live_stage=False))
        self.assertTrue(m2.wait_for(lambda: self.rig.mic_opens, 6))
        old = stream.media_lease
        self.write_state(view="private")
        self.assertTrue(old.closed.wait(1))
        self.write_state(view="rehearse", view_until=time.time()+8)
        self.assertTrue(m2.wait_for(lambda: stream.media_lease is not None
            and stream.media_lease is not old and stream.media_lease.valid()
            and len(self.rig.mic_opens) >= 2, 6))
        self.assertFalse(old.valid())
