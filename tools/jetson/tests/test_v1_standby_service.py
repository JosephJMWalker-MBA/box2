"""Issue #11 / V1 integration: the real DirectorStream in STANDBY with the standby validator.

The fake room camera delivers either a picture of the wall sign (its letters drawn in pure red, so the fake
encoder can see when room pixels are on air) or a solid red picture (the camera pointed at the room). The
fake encoder measures the red fraction of every broadcast frame. No camera, NVR, PTZ or network is used.
"""
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

import cv2
import numpy as np

try:
    from tools.jetson.tests import test_m2_authority_integration as m2
except ImportError:  # run from tools/jetson
    from tests import test_m2_authority_integration as m2  # type: ignore

import box2_standby as sb  # noqa: E402

ROI = (0.30, 0.25, 0.70, 0.62)


def sign_frame():
    rng = np.random.default_rng(3)
    img = cv2.resize(rng.integers(70, 110, size=(m2.H // 8, m2.W // 8, 3), dtype=np.uint8), (m2.W, m2.H),
                     interpolation=cv2.INTER_NEAREST)
    x1, y1, x2, y2 = sb.roi_pixels(ROI, m2.W, m2.H)
    cv2.rectangle(img, (x1 + 12, y1 + 10), (x2 - 12, y2 - 10), (20, 20, 25), -1)
    cv2.putText(img, "BOX 2", (x1 + 30, y1 + 80), cv2.FONT_HERSHEY_DUPLEX, 2.0, (0, 0, 255), 6, cv2.LINE_AA)
    cv2.putText(img, "CANTON", (x1 + 70, y2 - 24), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (230, 230, 230), 2, cv2.LINE_AA)
    return img


ROOM = np.full((m2.H, m2.W, 3), (0, 0, 255), dtype=np.uint8)  # the camera pointed at the room


class StandbyServiceTests(m2.AuthorityIntegrationBase):
    def setUp(self):
        super().setUp()
        self.room_frame = sign_frame()
        test = self

        def read(cap):
            time.sleep(1 / 30.0)
            if not cap.open:
                return False, None
            return True, (test.room_frame if cap.url == m2.ROOM_URL else cap.frame).copy()
        p = mock.patch.object(m2.FakeCapture, "read", read)
        p.start()
        self.addCleanup(p.stop)

    def standby_cfg(self, **standby):
        return self.cfg(standby=dict({"settle_s": 0.2, "eval_interval_s": 0.25}, **standby))

    def calibrate(self):
        return sb.CalibrationStore(self.home / "standby").save(sign_frame(), ROI)

    def red_now(self, seconds=1.0):
        t0 = time.monotonic()
        time.sleep(seconds)
        frames = self.frames_after(t0)
        self.assertGreater(len(frames), 3)
        return frames

    def test_calibrated_standby_puts_room_pixels_on_air_only_when_the_sign_is_found(self):
        self.calibrate()
        self.write_state(desired="on", view="privacy")
        s = self.start(self.standby_cfg())
        self.assertTrue(m2.wait_for(lambda: (s.stats.get("standby") or {}).get("state") == sb.VERIFIED, 8))
        self.assertTrue(any(r > 0.002 for r in self.red_now()), "the verified sign is on air")
        self.room_frame = ROOM
        self.assertTrue(m2.wait_for(lambda: (s.stats.get("standby") or {}).get("state") == sb.MISFRAMED, 4))
        frames = self.red_now(1.5)
        self.assertTrue(all(r < 0.001 for r in frames[2:]), "camera on the room: only the synthetic card")
        self.room_frame = sign_frame()
        self.assertTrue(m2.wait_for(lambda: (s.stats.get("standby") or {}).get("state") == sb.VERIFIED, 4))
        states = [e["state"] for e in self.audit() if e["event"] == "standby_framing"]
        self.assertIn(sb.MISFRAMED, states)
        self.assertEqual(states[-1], sb.VERIFIED)

    def test_uncalibrated_policy_legacy_or_card(self):
        self.room_frame = ROOM
        self.write_state(desired="on", view="privacy")
        s = self.start(self.standby_cfg())
        self.assertTrue(m2.wait_for(lambda: (s.stats.get("standby") or {}).get("state") == sb.UNCALIBRATED, 6))
        self.assertTrue(any(r > 0.2 for r in self.red_now()), "legacy: the deployed fixed crop, unverified")
        self.stop()
        s = self.start(self.standby_cfg(uncalibrated="card"))
        self.assertTrue(m2.wait_for(lambda: (s.stats.get("standby") or {}).get("state") == sb.UNCALIBRATED, 6))
        self.assertTrue(all(r < 0.001 for r in self.red_now()[2:]), "card policy: no room pixels")

    def heartbeat(self, s):
        """What the service supervisor does every second: status.json with the stream's stats."""
        import threading
        stop = threading.Event()

        def beat():
            while not stop.is_set():
                tmp = self.home / ".status.tmp"
                tmp.write_text(json.dumps({"state": "live", **{k: v for k, v in s.stats.items() if k != "authority"}},
                                          default=str))
                os.replace(tmp, self.home / "status.json")
                stop.wait(0.3)
        threading.Thread(target=beat, daemon=True).start()
        self.addCleanup(stop.set)

    def test_preview_and_save_through_the_cli_and_refusal_outside_standby(self):
        self.write_state(desired="on", view="privacy")
        s = self.start(self.standby_cfg())
        self.heartbeat(s)
        self.assertTrue(m2.wait_for(lambda: (self.home / "status.json").exists() and s.stats.get("standby"), 8))
        # Uncalibrated, the first moments after a placement wait for a still camera (the motion guard).
        self.assertTrue(m2.wait_for(lambda: (s.stats.get("standby") or {}).get("state") not in (None, sb.SETTLING), 8))
        import contextlib
        import io
        import types
        import box2_control
        import box2_standby_cli
        paths = box2_control.Paths.from_home(self.home)

        def cli(*args):  # the CLI entry point in-process (the harness blocks subprocesses)
            out, err, rc = io.StringIO(), "", 0
            try:
                with contextlib.redirect_stdout(out):
                    rc = box2_standby_cli.main(list(args), box2_control.Control(paths, origin="cli"))
            except box2_control.CommandError as exc:
                err, rc = str(exc), exc.code
            return types.SimpleNamespace(returncode=rc, stdout=out.getvalue(), stderr=err)
        out = cli("preview", "--roi", ",".join(str(v) for v in ROI))
        self.assertEqual(out.returncode, 0, out.stderr)
        pv = self.home / "standby" / "preview.jpg"
        self.assertTrue(pv.exists())
        self.assertEqual(oct(pv.stat().st_mode & 0o777), "0o600")
        out = cli("save", "--roi", ",".join(str(v) for v in ROI), "--note", "after preset 17 reset")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("saved", out.stdout)
        self.assertTrue(m2.wait_for(lambda: (s.stats.get("standby") or {}).get("state") == sb.VERIFIED, 6))
        self.assertTrue(any(e["event"] == "standby_calibration_saved" for e in self.audit()))
        self.assertIn("* ", cli("list").stdout)
        self.write_state(view="private")
        self.assertTrue(m2.wait_for(lambda: s.stats.get("operating_mode") == "private", 6))
        out = cli("preview")
        self.assertEqual(out.returncode, 2)
        self.assertIn("not on the wall sign", out.stderr)

    def test_standby_tells_the_integrity_monitor_the_mic_is_isolated_on_purpose(self):
        self.calibrate()
        self.write_state(desired="on", view="privacy")
        s = self.start(self.standby_cfg())
        seen = []
        real = s.integrity_monitor.evaluate

        def spy(**kw):
            seen.append(kw.get("mic_expected"))
            return real(**kw)
        s.integrity_monitor.evaluate = spy
        self.assertTrue(m2.wait_for(lambda: len(seen) >= 2, 6))
        self.assertEqual(set(seen), {False}, "room audio is not authorized in standby")
        self.assertEqual(s.stats["signal_integrity"]["mic_interruptions"], 0)


if __name__ == "__main__":
    unittest.main()
