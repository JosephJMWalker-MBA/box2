"""Issue #11 / V1: standby wall-sign validation, calibration, composition and bounded focus correction.

Synthetic camera pictures only: a textured wall with a BOX 2 sign, the same picture shifted, blurred, dark, or
with the camera pointed somewhere else. No camera, NVR or PTZ is involved.
"""
import json
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

try:
    from tools.jetson.tests import m5_support  # noqa: F401  (puts tools/jetson on sys.path)
except ImportError:  # run from tools/jetson
    from tests import m5_support  # type: ignore  # noqa: F401

import box2_standby as sb  # noqa: E402

W, H = 640, 360
ROI = (0.30, 0.25, 0.70, 0.62)  # where the sign is in the calibrated picture


def wall(seed=1):
    rng = np.random.default_rng(seed)
    base = rng.integers(70, 110, size=(H // 8, W // 8, 3), dtype=np.uint8)
    return cv2.resize(base, (W, H), interpolation=cv2.INTER_NEAREST)


def scene(dx=0, dy=0, blur=0.0, gain=1.0, sign=True, seed=1):
    img = wall(seed)
    if sign:
        x1, y1 = int(ROI[0] * W) + 12 + dx, int(ROI[1] * H) + 10 + dy
        x2, y2 = int(ROI[2] * W) - 12 + dx, int(ROI[3] * H) - 10 + dy
        cv2.rectangle(img, (x1, y1), (x2, y2), (20, 20, 25), -1)
        cv2.rectangle(img, (x1 + 6, y1 + 6), (x2 - 6, y2 - 6), (40, 150, 240), 3)
        cv2.putText(img, "BOX 2", (x1 + 24, y1 + 78), cv2.FONT_HERSHEY_DUPLEX, 2.0, (60, 170, 250), 4, cv2.LINE_AA)
        cv2.putText(img, "CANTON", (x1 + 60, y2 - 22), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (230, 230, 230), 2, cv2.LINE_AA)
    else:  # the camera stopped on the room: a bright doorway and a figure
        cv2.rectangle(img, (420, 60), (520, 320), (200, 200, 190), -1)
        cv2.ellipse(img, (300, 200), (40, 110), 0, 0, 360, (90, 60, 50), -1)
    if blur:
        img = cv2.GaussianBlur(img, (0, 0), blur)
    if gain != 1.0:
        img = np.clip(img.astype(np.float32) * gain, 0, 255).astype(np.uint8)
    return img


class StandbyTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.store = sb.CalibrationStore(self.dir / "standby")

    def validator(self, **cfg):
        return sb.StandbyValidator(self.store, {"standby": dict(cfg)})

    def calibrate(self, frame=None, roi=ROI):
        return self.store.save(scene() if frame is None else frame, roi, now=1_800_000_000.0)

    def verify(self, v, frame, t0=100.0, n=2):
        r = None
        for i in range(n):
            r = v.evaluate(frame, t0 + i * 1.0)
        return r

    def test_uncalibrated_keeps_the_deployed_crop_or_the_card_by_setting(self):
        v = self.validator()
        r = v.evaluate(scene(), 10.0)
        self.assertEqual((r.state, r.show_sign), (sb.SETTLING, False), "the card until the camera is seen still")
        for i in range(1, 6):
            r = v.evaluate(scene(), 10.0 + i * 0.4)
        self.assertEqual((r.state, r.show_sign, r.legacy), (sb.UNCALIBRATED, True, True))
        r = self.validator(motion_guard=False).evaluate(scene(), 10.0)
        self.assertEqual((r.state, r.show_sign, r.legacy), (sb.UNCALIBRATED, True, True), "the deployed behaviour")
        r = self.validator(uncalibrated="card").evaluate(scene(), 10.0)
        self.assertEqual((r.state, r.show_sign), (sb.UNCALIBRATED, False))
        r = self.validator(uncalibrated="bogus").evaluate(scene(), 10.0)
        self.assertFalse(r.show_sign, "an unknown setting fails closed")

    def test_verified_needs_consecutive_readings_and_tracks_small_drift(self):
        cal = self.calibrate()
        self.assertTrue((self.dir / "standby" / cal.ref_file).exists())
        self.assertEqual(oct((self.dir / "standby").stat().st_mode & 0o777), "0o700")
        v = self.validator()
        first = v.evaluate(scene(), 100.0)
        self.assertEqual((first.state, first.show_sign), (sb.CONFIRMING, False))
        r = v.evaluate(scene(), 101.0)
        self.assertEqual((r.state, r.show_sign), (sb.VERIFIED, True), r)
        self.assertGreater(r.score, 0.9)
        r = self.verify(self.validator(), scene(dx=14, dy=-6))
        self.assertEqual(r.state, sb.VERIFIED, r)
        ex = sb.roi_pixels(ROI, W, H)
        self.assertAlmostEqual(r.roi_px[0] - ex[0], 14, delta=2)
        self.assertAlmostEqual(r.roi_px[1] - ex[1], -6, delta=2)

    def test_camera_elsewhere_dark_or_blurry_falls_back_to_the_card_at_once(self):
        self.calibrate()
        v = self.validator()
        self.assertEqual(self.verify(v, scene()).state, sb.VERIFIED)
        for frame, expected in ((scene(sign=False), (sb.MISFRAMED,)),
                                (scene(dx=120), (sb.MISFRAMED,)),
                                (scene(gain=0.08), (sb.MISFRAMED, sb.UNREADABLE)),
                                (scene(blur=4.0), (sb.BLURRY, sb.MISFRAMED))):
            v.reset()
            r = v.evaluate(frame, 500.0)
            self.assertIn(r.state, expected, r)
            self.assertFalse(r.show_sign, f"{r.state}: no room pixels on air")
        r = v.evaluate(None, 501.0)
        self.assertEqual((r.state, r.show_sign), (sb.NO_SIGNAL, False))

    def test_slightly_soft_focus_still_shows_but_is_flagged(self):
        self.calibrate()
        self.assertEqual(self.verify(self.validator(), scene(blur=0.9)).state, sb.VERIFIED)
        r = self.verify(self.validator(), scene(blur=1.5))
        self.assertEqual((r.state, r.show_sign), (sb.SOFT, True), r)
        self.assertLess(r.sharpness_ratio, 0.7)

    def test_settling_after_a_move_requires_fresh_confirmation(self):
        self.calibrate()
        v = self.validator()
        self.assertTrue(self.verify(v, scene()).show_sign)
        r = v.evaluate(scene(), 200.0, slew_until=199.0)
        self.assertEqual((r.state, r.show_sign), (sb.SETTLING, False))
        r = v.evaluate(scene(), 203.0, slew_until=199.0)
        self.assertEqual(r.state, sb.CONFIRMING, "one good reading after settling is not enough")
        self.assertEqual(v.evaluate(scene(), 204.0, slew_until=199.0).state, sb.VERIFIED)

    def test_save_restore_list_and_clear(self):
        with self.assertRaises(ValueError):
            self.store.save(np.full((H, W, 3), 90, np.uint8), ROI)
        self.assertIsNone(self.store.current(), "a featureless picture saves nothing")
        a = self.calibrate()
        b = self.store.save(scene(dx=20), (0.33, 0.25, 0.73, 0.62), now=1_800_000_100.0, note="moved")
        self.assertEqual(self.store.current().version, b.version)
        self.assertEqual([x["version"] for x in self.store.versions()], [a.version, b.version])
        self.store.restore(a.version)
        self.assertEqual(self.store.current().version, a.version)
        with self.assertRaises(ValueError):
            self.store.restore("../etc")
        v = self.validator()
        self.assertEqual(v.calibration.version, a.version)
        self.assertTrue(self.store.clear())
        self.assertTrue(v.reload())
        self.assertIsNone(v.calibration)
        self.assertEqual(len(self.store.versions()), 2, "history is kept for restore")
        data = json.loads((self.dir / "standby" / "history" / f"{b.version}.json").read_text())
        self.assertEqual(data["note"], "moved")

    def test_corrupt_calibration_is_treated_as_uncalibrated(self):
        self.calibrate()
        (self.dir / "standby" / "calibration.json").write_text("{not json")
        self.assertEqual(self.validator(uncalibrated="card").evaluate(scene(), 1.0).state, sb.UNCALIBRATED)

    def test_roi_parsing(self):
        self.assertEqual(sb.parse_roi("0.1,0.2,0.5,0.6"), (0.1, 0.2, 0.5, 0.6))
        for bad in ("1,2,3", "0.5,0.2,0.1,0.6", "a,b,c,d", "0,0,0.01,0.5"):
            with self.assertRaises(ValueError):
                sb.parse_roi(bad)

    def test_composition_fits_with_a_bounded_upscale(self):
        frame = scene()
        roi = sb.roi_pixels(ROI, W, H)
        out = sb.compose(frame, roi, 1280, 720, 110, style="fit", max_upscale=2.0)
        self.assertEqual(out.shape, (720, 1280, 3))
        cols = np.where(out[110:].max(axis=(0, 2)) > 12)[0]
        self.assertLessEqual(cols[-1] - cols[0] + 1, int((roi[2] - roi[0]) * 2.0) + 2, "upscale capped at 2x")
        self.assertTrue((out[:110] == np.array([10, 10, 12], np.uint8)).all(), "the matte area is left for the header")
        full = sb.compose(frame, roi, 1280, 720, 110, style="fullbleed")
        self.assertGreater(full[110:, :8].max(), 12, "fullbleed fills the width")
        self.assertEqual(sb.compose(frame, (5, 5, 5, 5), 1280, 720, 110).max(), 12)

    def test_preview_marks_regions(self):
        self.calibrate()
        r = self.verify(self.validator(), scene())
        img = sb.preview_image(scene(), r, ROI)
        self.assertEqual(img.shape, (H, W, 3))


class FocusCorrectorTests(unittest.TestCase):
    def blurry(self):
        return sb.Verdict(sb.BLURRY, False, sharpness_ratio=0.2)

    def test_off_by_default_and_without_an_actuator(self):
        calls = []
        fc = sb.FocusCorrector({}, lambda: calls.append(1) or True)
        for t in range(0, 4000, 30):
            fc.consider(self.blurry(), float(t), allowed=True)
        self.assertEqual(calls, [])
        fc = sb.FocusCorrector({"standby": {"focus_correction": "focus_pos"}}, None)
        self.assertIsNone(fc.consider(self.blurry(), 100.0, True))

    def test_bounded_spaced_attempts_then_cooldown_and_reset(self):
        calls = []
        fc = sb.FocusCorrector({"standby": {"focus_correction": "focus_pos", "focus_max_attempts": 2,
                                            "focus_retry_s": 60, "focus_cooldown_s": 1800, "focus_persist_s": 10}},
                               lambda: calls.append(1) or True)
        events = [fc.consider(self.blurry(), float(t), allowed=True) for t in range(0, 600, 5)]
        events = [e for e in events if e]
        self.assertEqual(len(calls), 2, "two attempts per episode")
        self.assertEqual([e["event"] for e in events], ["standby_focus_attempt", "standby_focus_attempt",
                                                        "standby_focus_gave_up"])
        self.assertIsNone(fc.consider(self.blurry(), 1000.0, True), "cool-down")
        fc.consider(sb.Verdict(sb.VERIFIED, True), 2500.0, True)
        self.assertEqual(fc.attempts, 0)
        self.assertIsNone(fc.consider(self.blurry(), 2600.0, allowed=False), "not allowed: nothing is sent or queued")
        self.assertIsNone(fc.consider(self.blurry(), 2700.0, allowed=False))
        self.assertEqual(len(calls), 2)

    def test_actuator_fault_is_reported_not_retried_at_once(self):
        def boom():
            raise OSError("camera")
        fc = sb.FocusCorrector({"standby": {"focus_correction": "focus_pos", "focus_persist_s": 0}}, boom)
        e = fc.consider(self.blurry(), 100.0, True)
        self.assertEqual((e["accepted"], e["error"]), (False, "OSError"))
        self.assertIsNone(fc.consider(self.blurry(), 101.0, True))


if __name__ == "__main__":
    unittest.main()
