"""Standby wall-sign cinematography (Issue #11, P1 "Standby cinematography"; Phase 0 roadmap M4 "privacy-preset
focus verification").

In STANDBY the room camera is authorized only to show the BOX 2 wall sign. The service recalls preset 17 and,
before this module, cropped fixed coordinates from whatever the camera delivered. Preset arrival is not proof of
composition: the lens may still be hunting, the preset may have drifted, the camera may have stopped elsewhere,
or the picture may be dark. This module decides, frame by frame, whether the sign is really there and sharp:

* **Calibration** (owner-made, versioned, restorable): the sign's region in the frame, a small grey reference
  image of the sign and its baseline sharpness. Saving never moves the camera.
* **Validation** after the camera settles: the reference is template-matched near the calibrated region
  (position), the matched region's Laplacian variance is compared with the baseline (focus), and its exposure
  is checked. Showing the sign needs consecutive good readings; any bad reading falls back to the synthetic
  BOX 2 card at once (fail closed: room pixels go on air only when the sign is positively found).
* **Composition**: the matched region is scaled to fit with a bounded upscale, instead of being stretched to
  the full width (the old 3-4x digital stretch of a 640x360 crop was a large part of the blur).
* **Focus correction** (off by default; physical): with owner authorization, a bounded number of attempts to
  restore the calibrated focus position, only in STANDBY, outside the show window, with cool-downs.
* **Manual camera control** (Issue #11, owner comments of 2026-12-05): the owner may move the camera with the
  Reolink app at any time, and the camera's own monitor-point return, patrol or auto-tracking may move it too.
  None of that may put the room on air. A calibration is bound to the preset it was saved on (another standby
  preset shows the card until it is calibrated). Without a calibration, the deployed fixed crop is shown only
  while the picture still matches the still reference taken right after the Director placed the camera; any
  departure shows the card until the Director places it again or a calibration is saved. A calibrated sign is
  re-checked on every frame between full readings. The camera position never changes what is authorized:
  this module only chooses between the sign and the card.

Nothing here opens a camera, moves the PTZ or talks to the network: the service passes frames in and injects
the focus actuator.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - the service and the tests require OpenCV
    cv2 = None  # type: ignore

# States. Only VERIFIED and SOFT put the sign (room pixels) on air when a calibration exists.
UNCALIBRATED = "uncalibrated"
NO_SIGNAL = "no_signal"
SETTLING = "settling"
CONFIRMING = "confirming"
VERIFIED = "verified"
SOFT = "soft_focus"
BLURRY = "blurry"
MISFRAMED = "misframed"
UNREADABLE = "unreadable"
MOVED = "moved"                    # the picture left the Director's placement (manual control, auto-return, tracking)
SHOW_STATES = (VERIFIED, SOFT)

DEFAULTS: Dict[str, Any] = {
    "uncalibrated": "legacy",     # legacy (the deployed fixed crop) | card (synthetic BOX 2 card until calibrated)
    "settle_s": 3.5,              # after the PTZ slew ends, before the first reading counts
    "eval_interval_s": 0.5,
    "match_min": 0.55,            # normalized cross-correlation with the reference
    "max_offset_frac": 0.08,      # of the frame width, from the calibrated position
    "search_margin_frac": 0.12,
    "sharp_ok_ratio": 0.70,       # of the calibrated sharpness: at or above = sharp
    "sharp_min_ratio": 0.35,      # below = too blurry to show
    "luma_min": 14.0,
    "luma_max": 245.0,
    "texture_min": 4.0,           # grey-level standard deviation; a uniform picture is not the sign
    "verify_consecutive": 2,
    "style": "fit",               # fit | fullbleed
    "max_upscale": 2.5,
    "sharpen": 0.5,
    "focus_correction": "off",    # off | focus_pos (needs owner authorization and a probed capability)
    "focus_persist_s": 10.0,
    "focus_max_attempts": 2,
    "focus_retry_s": 60.0,
    "focus_cooldown_s": 1800.0,
    "motion_guard": True,         # card when the picture departs from where the Director placed the camera
    "motion_min": 0.6,            # correlation with the placement reference; below = moved
    "motion_still": 0.9,          # frame-to-frame correlation that counts as a still camera
    "motion_still_s": 1.5,        # still this long after a placement before the reference is taken
    "motion_window_s": 20.0,      # no still picture within this after a placement: card until the next one
    "motion_refresh_s": 60.0,     # follow gradual light changes: refresh the reference while it matches well
    "motion_refresh_min": 0.85,
}
MOTION_W = 96
REF_W = 240
CAL_FILE = "calibration.json"


def settings(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    s = dict(DEFAULTS)
    s.update(((cfg or {}).get("standby") or {}) if isinstance((cfg or {}).get("standby"), dict) else {})
    if s["uncalibrated"] not in ("legacy", "card"):
        s["uncalibrated"] = "card"  # an unknown value fails closed
    if s["focus_correction"] not in ("off", "focus_pos"):
        s["focus_correction"] = "off"
    s["motion_guard"] = s.get("motion_guard") is not False  # only an explicit false switches it off
    return s


def _small(gray: np.ndarray, roi_px: Tuple[int, int, int, int]) -> Optional[np.ndarray]:
    """The region, grey, at MOTION_W wide and lightly blurred: cheap enough for every frame."""
    x1, y1, x2, y2 = roi_px
    crop = gray[y1:y2, x1:x2]
    if crop.size == 0 or crop.shape[0] < 4 or crop.shape[1] < 4:
        return None
    h = max(8, int(round(MOTION_W * crop.shape[0] / float(crop.shape[1]))))
    return cv2.GaussianBlur(cv2.resize(crop, (MOTION_W, h), interpolation=cv2.INTER_AREA), (3, 3), 0).astype(np.float32)


def similarity(a: Optional[np.ndarray], b: Optional[np.ndarray]) -> float:
    """Normalized correlation of two same-size patches (insensitive to overall brightness and contrast). A flat
    patch has no structure to compare: then 1 - mean absolute difference / 64, so a large change still shows."""
    if a is None or b is None or a.shape != b.shape:
        return 0.0
    da, db = a - a.mean(), b - b.mean()
    na, nb = float(np.sqrt((da * da).sum())), float(np.sqrt((db * db).sum()))
    if na < 1e-3 * a.size or nb < 1e-3 * b.size:
        return max(0.0, 1.0 - float(np.abs(a - b).mean()) / 64.0)
    return float((da * db).sum() / (na * nb))


def sharpness(gray: np.ndarray) -> float:
    """Mean gradient energy (Tenengrad) at half the reference width. Measured on synthetic signs it falls
    smoothly with blur (sigma 0.5/0.9/1.5/2.5/4 px -> 0.93/0.79/0.55/0.26/0.09 of sharp), where the Laplacian
    variance collapses at the first trace of softness."""
    h, w = gray.shape[:2]
    small = cv2.resize(gray, (max(8, REF_W // 2), max(4, int(round((REF_W // 2) * h / float(max(1, w)))))),
                       interpolation=cv2.INTER_AREA).astype(np.float64)
    gx = cv2.Sobel(small, cv2.CV_64F, 1, 0)
    gy = cv2.Sobel(small, cv2.CV_64F, 0, 1)
    return float((gx * gx + gy * gy).mean())


def _gray(frame: np.ndarray) -> np.ndarray:
    return frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)


def _ref_size(roi_w: int, roi_h: int) -> Tuple[int, int]:
    w = REF_W
    return w, max(8, int(round(w * roi_h / float(max(1, roi_w)))))


def roi_pixels(roi: Tuple[float, float, float, float], w: int, h: int) -> Tuple[int, int, int, int]:
    x1, y1, x2, y2 = roi
    return (max(0, int(round(x1 * w))), max(0, int(round(y1 * h))),
            min(w, int(round(x2 * w))), min(h, int(round(y2 * h))))


def parse_roi(text: str) -> Tuple[float, float, float, float]:
    try:
        vals = tuple(float(v) for v in text.split(","))
    except ValueError:
        raise ValueError("the region is four numbers: x1,y1,x2,y2 (fractions of the picture, 0 to 1)")
    if len(vals) != 4 or not (0.0 <= vals[0] < vals[2] <= 1.0 and 0.0 <= vals[1] < vals[3] <= 1.0):
        raise ValueError("the region is x1,y1,x2,y2 with 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1")
    if (vals[2] - vals[0]) < 0.05 or (vals[3] - vals[1]) < 0.05:
        raise ValueError("the region must be at least 5% of the picture in each direction")
    return vals  # type: ignore[return-value]


def legacy_roi(cfg_ticker_placeholder: Optional[Dict[str, Any]] = None) -> Tuple[float, float, float, float]:
    """The deployed fixed crop (ticker.json privacy_placeholder, 640x360 coordinates) as fractions."""
    p = cfg_ticker_placeholder or {}
    return (float(p.get("crop_x1", 0)) / 640.0, float(p.get("crop_y1", 54)) / 360.0,
            float(p.get("crop_x2", 356)) / 640.0, float(p.get("crop_y2", 224)) / 360.0)


# --------------------------------------------------------------------------------------------- calibration
@dataclass
class Calibration:
    version: str
    roi: Tuple[float, float, float, float]
    ref_file: str
    baseline_sharpness: float
    source_size: Tuple[int, int]
    created_epoch: float
    created_by: str = "owner"
    preset_id: Optional[int] = None
    camera: Dict[str, Any] = field(default_factory=dict)  # optional read-only probe values (zoom/focus positions)
    note: str = ""

    def as_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["roi"], d["source_size"] = list(self.roi), list(self.source_size)
        return d


class CalibrationStore:
    """``<BOX2_HOME>/standby/``: calibration.json (current), ref-<version>.png, history/<version>.json."""

    def __init__(self, directory: os.PathLike):
        self.dir = Path(directory)

    def _ensure(self) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.dir / "history").mkdir(mode=0o700, exist_ok=True)

    def current(self) -> Optional[Calibration]:
        try:
            d = json.loads((self.dir / CAL_FILE).read_text())
            cal = Calibration(version=str(d["version"]), roi=tuple(d["roi"]), ref_file=str(d["ref_file"]),
                              baseline_sharpness=float(d["baseline_sharpness"]),
                              source_size=tuple(d["source_size"]), created_epoch=float(d["created_epoch"]),
                              created_by=str(d.get("created_by", "owner")), preset_id=d.get("preset_id"),
                              camera=dict(d.get("camera") or {}), note=str(d.get("note", "")))
            parse_roi(",".join(str(v) for v in cal.roi))
            if cal.baseline_sharpness <= 0 or not (self.dir / cal.ref_file).is_file():
                return None
            return cal
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def reference(self, cal: Calibration) -> Optional[np.ndarray]:
        img = cv2.imread(str(self.dir / cal.ref_file), cv2.IMREAD_GRAYSCALE)
        return img if img is not None and img.size else None

    def mtime(self) -> float:
        try:
            return (self.dir / CAL_FILE).stat().st_mtime
        except OSError:
            return 0.0

    def save(self, frame: np.ndarray, roi: Tuple[float, float, float, float], *, created_by: str = "owner",
             preset_id: Optional[int] = None, camera: Optional[Dict[str, Any]] = None, note: str = "",
             now: Optional[float] = None) -> Calibration:
        now = time.time() if now is None else now
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = roi_pixels(roi, w, h)
        crop = _gray(frame)[y1:y2, x1:x2]
        if crop.size == 0:
            raise ValueError("the region is empty")
        ref = cv2.resize(crop, _ref_size(x2 - x1, y2 - y1), interpolation=cv2.INTER_AREA)
        base = sharpness(ref)
        if float(ref.std()) < DEFAULTS["texture_min"] or base < 1.0:
            raise ValueError("the region has no detail (is the sign in it, and is the room lit?); nothing was saved")
        self._ensure()
        version = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        n = 2
        while (self.dir / f"ref-{version}.png").exists():
            version = f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}-{n}"
            n += 1
        ref_file = f"ref-{version}.png"
        cv2.imwrite(str(self.dir / ref_file), ref)
        os.chmod(self.dir / ref_file, 0o600)
        cal = Calibration(version=version, roi=tuple(float(v) for v in roi), ref_file=ref_file,  # type: ignore[arg-type]
                          baseline_sharpness=round(base, 3), source_size=(w, h), created_epoch=now,
                          created_by=created_by, preset_id=preset_id, camera=dict(camera or {}), note=note[:200])
        self._write_current(cal)
        return cal

    def _write_current(self, cal: Calibration) -> None:
        self._ensure()
        data = json.dumps(cal.as_dict(), indent=1)
        hist = self.dir / "history" / f"{cal.version}.json"
        if not hist.exists():
            hist.write_text(data)
            os.chmod(hist, 0o600)
        tmp = self.dir / f".{CAL_FILE}.tmp"
        tmp.write_text(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.dir / CAL_FILE)

    def versions(self) -> List[Dict[str, Any]]:
        out = []
        cur = self.current()
        for p in sorted((self.dir / "history").glob("*.json")) if (self.dir / "history").is_dir() else []:
            try:
                d = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            out.append({"version": d.get("version"), "roi": d.get("roi"), "created_by": d.get("created_by"),
                        "created_epoch": d.get("created_epoch"), "note": d.get("note", ""),
                        "current": bool(cur and cur.version == d.get("version")),
                        "reference_present": (self.dir / str(d.get("ref_file", ""))).is_file()})
        return out

    def restore(self, version: str) -> Calibration:
        p = self.dir / "history" / f"{version}.json"
        if "/" in version or not p.is_file():
            raise ValueError(f"no saved calibration {version!r} (see: box2-stream sign list)")
        d = json.loads(p.read_text())
        if not (self.dir / d["ref_file"]).is_file():
            raise ValueError(f"calibration {version} has lost its reference image; choose another")
        self._write_current(Calibration(version=d["version"], roi=tuple(d["roi"]), ref_file=d["ref_file"],
                                        baseline_sharpness=float(d["baseline_sharpness"]),
                                        source_size=tuple(d["source_size"]), created_epoch=float(d["created_epoch"]),
                                        created_by=d.get("created_by", "owner"), preset_id=d.get("preset_id"),
                                        camera=d.get("camera") or {}, note=d.get("note", "")))
        cal = self.current()
        assert cal is not None
        return cal

    def clear(self) -> bool:
        """Back to uncalibrated (history and references are kept for restore)."""
        try:
            (self.dir / CAL_FILE).unlink()
            return True
        except FileNotFoundError:
            return False


# ---------------------------------------------------------------------------------------------- validation
@dataclass
class Verdict:
    state: str
    show_sign: bool
    legacy: bool = False
    reason: str = ""
    score: Optional[float] = None
    offset_frac: Optional[float] = None
    sharpness_ratio: Optional[float] = None
    luma: Optional[float] = None
    roi_px: Optional[Tuple[int, int, int, int]] = None
    calibration: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        if self.roi_px is not None:
            d["roi_px"] = list(self.roi_px)
        return d


class StandbyValidator:
    """Decides whether the wall sign may go on air. Call ``evaluate`` with every standby frame."""

    def __init__(self, store: CalibrationStore, cfg: Optional[Dict[str, Any]] = None,
                 legacy_roi_frac: Optional[Tuple[float, float, float, float]] = None, preset_id: Optional[int] = None):
        self.store = store
        self.s = settings(cfg)
        self.legacy_roi = legacy_roi_frac or legacy_roi()
        self.preset_id = int(preset_id) if preset_id is not None else None
        self.mismatch: Optional[int] = None  # the preset a stored calibration was saved on, when it is not ours
        self._placed: Optional[float] = None  # monotonic time of the Director's last placement (None: not yet)
        self._mref: Optional[np.ndarray] = None
        self._mref_t = 0.0
        self._mprev: Optional[np.ndarray] = None
        self._mstill_since: Optional[float] = None
        self._mpatch: Optional[np.ndarray] = None  # the calibrated sign at the last full reading
        self._cal: Optional[Calibration] = None
        self._ref: Optional[np.ndarray] = None
        self._cal_mtime = -1.0
        self._good = 0
        self._last_eval = -1e9
        self._last: Verdict = Verdict(NO_SIGNAL, False, reason="no frame yet")
        self.reload()

    @property
    def calibration(self) -> Optional[Calibration]:
        return self._cal

    @property
    def legacy_allowed(self) -> bool:
        """The deployed fixed crop may be used: no calibration, none saved for another preset, setting legacy."""
        return self._cal is None and self.mismatch is None and self.s["uncalibrated"] == "legacy"

    def reload(self) -> bool:
        m = self.store.mtime()
        if m == self._cal_mtime:
            return False
        self._cal_mtime = m
        cal = self.store.current()
        ref = self.store.reference(cal) if cal else None
        self._cal, self._ref = (cal, ref) if (cal is not None and ref is not None) else (None, None)
        self.mismatch = None
        if (self._cal is not None and self.preset_id is not None and self._cal.preset_id is not None
                and int(self._cal.preset_id) != self.preset_id):
            # Saved on another preset (for example 17 while standby now uses 18): never used, and never the
            # unverified crop either. The calibration itself is kept untouched for restore or comparison.
            self.mismatch, self._cal, self._ref = int(self._cal.preset_id), None, None
        self._good = 0
        self._mpatch = None
        return True

    def reset(self, now_mono: Optional[float] = None) -> None:
        """The Director placed the camera (a transition, a preset recall): confirmations and the placement
        reference start again."""
        self._good = 0
        self._last_eval = -1e9
        self._placed = now_mono
        self._mref = self._mprev = self._mpatch = None
        self._mstill_since = None

    def evaluate(self, frame: Optional[np.ndarray], now_mono: float, slew_until: float = 0.0) -> Verdict:
        if frame is None:
            self._good = 0
            self._last = Verdict(NO_SIGNAL, False, reason="no fresh picture from the room camera")
            return self._last
        if self._placed is None:
            self._placed = now_mono  # the first picture after start-up: the Director has just placed the camera
        if self._cal is None:
            if self.mismatch is not None:
                self._last = Verdict(UNCALIBRATED, False, reason=(
                    f"the calibration was saved on preset {self.mismatch}; standby uses preset {self.preset_id}: "
                    f"synthetic BOX 2 card until a calibration is saved on preset {self.preset_id}"))
                return self._last
            if self.s["uncalibrated"] != "legacy":
                self._last = Verdict(UNCALIBRATED, False, reason="not calibrated: synthetic BOX 2 card")
                return self._last
            if not self.s["motion_guard"] or now_mono < slew_until:
                # The Director's own slew is covered by the service's held picture, as deployed.
                self._last = Verdict(UNCALIBRATED, True, legacy=True,
                                     reason="not calibrated: showing the deployed fixed crop (unverified)")
                return self._last
            self._last = self._placement(frame, now_mono, slew_until)
            return self._last
        if now_mono < slew_until + float(self.s["settle_s"]):
            self._good = 0
            self._last = Verdict(SETTLING, False, reason="camera moving or settling", calibration=self._cal.version)
            return self._last
        if now_mono - self._last_eval < float(self.s["eval_interval_s"]) and self._last.state not in (NO_SIGNAL, SETTLING):
            if self._last.state in SHOW_STATES and self.s["motion_guard"] and self._mpatch is not None \
                    and self._last.roi_px is not None:
                # Between full readings, every frame: the sign must still be where it was found.
                if similarity(_small(_gray(frame), self._last.roi_px), self._mpatch) < float(self.s["motion_min"]):
                    self._good = 0
                    self._mpatch = None
                    self._last = Verdict(MOVED, False, reason="the picture moved off the sign",
                                         calibration=self._cal.version)
            return self._last
        self._last_eval = now_mono
        self._last = self._measure(frame)
        if self._last.state in SHOW_STATES and self._last.roi_px is not None:
            self._mpatch = _small(_gray(frame), self._last.roi_px)
        return self._last

    def _placement(self, frame: np.ndarray, now_mono: float, slew_until: float) -> Verdict:
        """Uncalibrated: the deployed fixed crop, but only while the picture matches the still reference taken
        right after the Director placed the camera. Anything else is the card."""
        gray = _gray(frame)
        h, w = gray.shape[:2]
        cur = _small(gray, roi_pixels(self.legacy_roi, w, h))
        s = self.s
        start = max(float(self._placed or 0.0), slew_until)
        if self._mref is None:
            still = similarity(cur, self._mprev) >= float(s["motion_still"])
            self._mprev = cur
            if not still:
                self._mstill_since = None
            elif self._mstill_since is None:
                self._mstill_since = now_mono
            if now_mono > start + float(s["motion_window_s"]):
                return Verdict(MOVED, False, reason=("the camera did not settle after it was placed: synthetic BOX 2 "
                                                     "card until the Director places it again or a calibration is saved"))
            if self._mstill_since is not None and now_mono - self._mstill_since >= float(s["motion_still_s"]):
                self._mref, self._mref_t, self._good = cur, now_mono, int(s["verify_consecutive"])
            else:
                return Verdict(SETTLING, False, reason="not calibrated: waiting for the camera to settle")
        score = similarity(cur, self._mref)
        if score < float(s["motion_min"]):
            self._good = 0
            return Verdict(MOVED, False, score=round(score, 3), reason=(
                "not calibrated, and the picture moved from where the Director placed the camera (the Reolink app, "
                "the monitor point, patrol or tracking?): synthetic BOX 2 card"))
        self._good += 1
        if self._good < int(s["verify_consecutive"]):
            return Verdict(CONFIRMING, False, score=round(score, 3), reason="not calibrated: picture back; confirming")
        if score >= float(s["motion_refresh_min"]) and now_mono - self._mref_t >= float(s["motion_refresh_s"]):
            self._mref, self._mref_t = cur, now_mono  # gradual light changes; a camera move is never this close
        return Verdict(UNCALIBRATED, True, legacy=True, score=round(score, 3),
                       reason="not calibrated: showing the deployed fixed crop (unverified)")

    def _measure(self, frame: np.ndarray) -> Verdict:
        cal, ref, s = self._cal, self._ref, self.s
        assert cal is not None and ref is not None
        gray = _gray(frame)
        h, w = gray.shape[:2]
        ex1, ey1, ex2, ey2 = roi_pixels(cal.roi, w, h)
        rw, rh = max(1, ex2 - ex1), max(1, ey2 - ey1)
        scale = ref.shape[1] / float(rw)
        mx, my = int(round(w * s["search_margin_frac"])), int(round(h * s["search_margin_frac"]))
        sx1, sy1, sx2, sy2 = max(0, ex1 - mx), max(0, ey1 - my), min(w, ex2 + mx), min(h, ey2 + my)
        window = gray[sy1:sy2, sx1:sx2]
        win = cv2.resize(window, (max(1, int(round(window.shape[1] * scale))), max(1, int(round(window.shape[0] * scale)))),
                         interpolation=cv2.INTER_AREA)
        base = dict(calibration=cal.version)
        if win.shape[0] < ref.shape[0] or win.shape[1] < ref.shape[1]:
            self._good = 0
            return Verdict(MISFRAMED, False, reason="picture smaller than the calibrated region", **base)
        res = cv2.matchTemplate(win, ref, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        fx1 = sx1 + int(round(loc[0] / scale))
        fy1 = sy1 + int(round(loc[1] / scale))
        roi_px = (fx1, fy1, min(w, fx1 + rw), min(h, fy1 + rh))
        offset = float(np.hypot(fx1 - ex1, fy1 - ey1)) / float(w)
        score = float(score) if np.isfinite(score) else 0.0
        crop = gray[roi_px[1]:roi_px[3], roi_px[0]:roi_px[2]]
        luma = float(crop.mean()) if crop.size else 0.0
        common = dict(score=round(score, 3), offset_frac=round(offset, 4), luma=round(luma, 1), roi_px=roi_px, **base)
        if score < s["match_min"] or offset > s["max_offset_frac"]:
            self._good = 0
            return Verdict(MISFRAMED, False, reason=("the sign is not where it was calibrated" if score >= s["match_min"]
                                                     else "the sign was not found"), **common)
        if not (s["luma_min"] <= luma <= s["luma_max"]) or float(crop.std()) < s["texture_min"]:
            self._good = 0
            return Verdict(UNREADABLE, False, reason="too dark, too bright or featureless", **common)
        sharp = sharpness(cv2.resize(crop, (ref.shape[1], ref.shape[0]), interpolation=cv2.INTER_AREA))
        ratio = sharp / cal.baseline_sharpness
        common["sharpness_ratio"] = round(ratio, 3)
        if ratio < s["sharp_min_ratio"]:
            self._good = 0
            return Verdict(BLURRY, False, reason="out of focus", **common)
        self._good += 1
        if self._good < int(s["verify_consecutive"]):
            return Verdict(CONFIRMING, False, reason="sign found; confirming", **common)
        if ratio < s["sharp_ok_ratio"]:
            return Verdict(SOFT, True, reason="sign found; focus softer than calibrated", **common)
        return Verdict(VERIFIED, True, reason="sign found and sharp", **common)


# --------------------------------------------------------------------------------------------- composition
def compose(frame: np.ndarray, roi_px: Tuple[int, int, int, int], out_w: int, out_h: int, top_matte_h: int,
            style: str = "fit", max_upscale: float = 2.5, sharpen: float = 0.5,
            background: Tuple[int, int, int] = (10, 10, 12)) -> np.ndarray:
    """The located sign on the visible area below the matte. ``fit`` keeps the aspect ratio and caps the upscale;
    ``fullbleed`` stretches to the full width like the deployed renderer, but from the located region."""
    x1, y1, x2, y2 = roi_px
    sub = frame[y1:y2, x1:x2]
    out = np.full((out_h, out_w, 3), background, dtype=np.uint8)
    vis_h = max(16, out_h - top_matte_h)
    if sub.size == 0:
        return out
    if style == "fullbleed":
        out[top_matte_h:out_h, :] = cv2.resize(sub, (out_w, vis_h), interpolation=cv2.INTER_LANCZOS4)
        return out
    ch, cw = sub.shape[:2]
    k = min(out_w * 0.92 / cw, vis_h * 0.92 / ch, float(max_upscale))
    tw, th = max(2, int(round(cw * k))), max(2, int(round(ch * k)))
    vis = cv2.resize(sub, (tw, th), interpolation=cv2.INTER_LANCZOS4 if k > 1 else cv2.INTER_AREA)
    if sharpen > 0 and k > 1.2:
        blur = cv2.GaussianBlur(vis, (0, 0), sigmaX=max(0.8, k * 0.6))
        vis = cv2.addWeighted(vis, 1.0 + sharpen, blur, -sharpen, 0)
    xo = (out_w - tw) // 2
    yo = top_matte_h + (vis_h - th) // 2
    out[yo:yo + th, xo:xo + tw] = vis
    return out


def preview_image(frame: np.ndarray, verdict: Verdict, roi_frac: Tuple[float, float, float, float]) -> np.ndarray:
    """The whole camera picture with the calibrated region (yellow) and the located sign (green or red)."""
    img = frame.copy()
    h, w = img.shape[:2]
    ex = roi_pixels(roi_frac, w, h)
    cv2.rectangle(img, ex[:2], ex[2:], (0, 220, 255), 1)
    if verdict.roi_px:
        col = (60, 200, 60) if verdict.show_sign else (40, 40, 230)
        cv2.rectangle(img, tuple(verdict.roi_px[:2]), tuple(verdict.roi_px[2:]), col, 2)
    label = f"{verdict.state} score={verdict.score} sharp={verdict.sharpness_ratio}"
    cv2.putText(img, label[:70], (6, max(14, h // 24)), cv2.FONT_HERSHEY_SIMPLEX, max(0.35, w / 1600.0),
                (255, 255, 255), 1, cv2.LINE_AA)
    return img


# ---------------------------------------------------------------------------------------------- focus
class FocusCorrector:
    """Bounded focus restoration (physical; ``focus_correction`` must be set by the owner, default off).

    ``actuator()`` returns True when the camera accepted the command. ``allowed`` is decided by the caller:
    STANDBY only, outside the show window, camera aimed at the sign. Attempts per episode are capped, spaced, and
    followed by a cool-down; an episode ends when the sign is sharp again. Nothing is queued: a refused or
    disallowed attempt is simply not made.
    """

    def __init__(self, cfg: Optional[Dict[str, Any]], actuator: Optional[Callable[[], bool]]):
        self.s = settings(cfg)
        self.actuator = actuator
        self.attempts = 0
        self.bad_since: Optional[float] = None
        self.next_allowed = 0.0
        self.log: List[Dict[str, Any]] = []

    @property
    def enabled(self) -> bool:
        return self.s["focus_correction"] != "off" and self.actuator is not None

    def consider(self, verdict: Verdict, now: float, allowed: bool) -> Optional[Dict[str, Any]]:
        if verdict.state == VERIFIED:
            self.attempts, self.bad_since = 0, None
            return None
        if verdict.state not in (BLURRY, SOFT):
            self.bad_since = None
            return None
        if self.bad_since is None:
            self.bad_since = now
        if not (self.enabled and allowed) or now - self.bad_since < float(self.s["focus_persist_s"]) \
                or now < self.next_allowed:
            return None
        if self.attempts >= int(self.s["focus_max_attempts"]):
            self.next_allowed = now + float(self.s["focus_cooldown_s"])
            self.attempts = 0
            event = {"event": "standby_focus_gave_up", "cooldown_s": self.s["focus_cooldown_s"]}
            self.log.append(event)
            return event
        self.attempts += 1
        try:
            ok = bool(self.actuator())  # type: ignore[misc]
        except Exception as exc:  # an actuator fault is reported, never retried at once
            ok = False
            err = exc.__class__.__name__
        else:
            err = ""
        self.next_allowed = now + float(self.s["focus_retry_s"])
        event = {"event": "standby_focus_attempt", "attempt": self.attempts, "accepted": ok,
                 "state": verdict.state, "sharpness_ratio": verdict.sharpness_ratio, "error": err}
        self.log.append(event)
        return event
