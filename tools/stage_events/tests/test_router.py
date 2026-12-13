"""The stage director's file router (R2's hold): what it writes and when it calls isolation verified."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from tools.stage_events.router import ACK_FILE, ACK_FRESH_S, HOLD_FILE, REFRESH_S, FileRouter


class RouterTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "stage"
        self.w = [1_000_000.0]
        self.r = FileRouter(self.folder, set_id=lambda: "set-1", wall=lambda: self.w[0])

    def hold(self):
        return json.loads((self.folder / HOLD_FILE).read_text())

    def ack(self, **over):
        body = {"v": 1, "set": "set-1", "t": self.w[0], "room_frames_since_hold": False,
                "house_frame_since_hold": True, "mic_gate": 0.0}
        body.update(over)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / ACK_FILE).write_text(json.dumps(body))

    def test_nothing_is_written_until_a_cut(self):
        self.r.heartbeat()
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.r.verify())

    def test_the_cut_writes_a_private_hold_and_isolation_needs_no_second_file(self):
        self.r.cut_to_house()
        self.r.isolate_stage_audio()
        self.assertEqual(self.hold(), {"v": 1, "hold": True, "set": "set-1", "t": self.w[0]})
        self.assertEqual((self.folder / HOLD_FILE).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(sorted(os.listdir(self.folder)), [HOLD_FILE])

    def test_the_heartbeat_keeps_a_live_hold_fresh_and_no_more_often_than_needed(self):
        self.r.cut_to_house()
        t0 = self.hold()["t"]
        self.w[0] += REFRESH_S / 2
        self.r.heartbeat()
        self.assertEqual(self.hold()["t"], t0)
        self.w[0] += REFRESH_S
        self.r.heartbeat()
        self.assertEqual(self.hold()["t"], self.w[0])

    def test_verified_only_by_a_fresh_acknowledgement_of_this_set(self):
        self.r.cut_to_house()
        self.assertFalse(self.r.verify())                 # no answer yet
        self.ack()
        self.assertTrue(self.r.verify())
        for bad in ({"set": "set-0"}, {"room_frames_since_hold": True}, {"house_frame_since_hold": False},
                    {"mic_gate": 0.02}, {"mic_gate": None}, {"v": 2}, {"t": self.w[0] - 60},
                    {"t": "now"}):
            self.ack(**bad)
            self.assertFalse(self.r.verify(), bad)
        (self.folder / ACK_FILE).write_text("{torn")
        self.assertFalse(self.r.verify())
        self.ack()
        self.w[0] += ACK_FRESH_S + 0.5                    # the renderer stopped answering
        self.assertFalse(self.r.verify())

    def test_an_acknowledgement_older_than_the_hold_is_not_verification(self):
        self.ack(t=self.w[0] - 0.5)                       # left over from before this cut
        self.r.cut_to_house()
        self.assertFalse(self.r.verify())

    def test_release_ends_the_hold(self):
        self.r.cut_to_house()
        self.r.neutral()
        self.assertTrue(self.hold()["neutral"])
        self.r.release()
        h = self.hold()
        self.assertFalse(h["hold"])
        self.assertNotIn("neutral", h)
        self.assertFalse(self.r.verify())


if __name__ == "__main__":
    unittest.main()
