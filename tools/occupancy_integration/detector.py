"""Body evidence for stage occupancy: person detectors and a sampler that never blocks the renderer.

* ``HogDetector``: OpenCV's built-in HOG person detector. CPU only, no model file, weak for sitting and
  kneeling. The baseline that runs anywhere.
* ``DnnDetector``: a person detector the owner supplies as a model file (SSD-style output), run through
  ``cv2.dnn``. No model is shipped: its licence and its GPU path on the Jetson must be checked first.
* ``Sampler``: takes at most ``hz`` frames a second from the render loop (a resize, no copy of the full frame),
  runs the detector on its own thread, and hands ``Observation``s to the gate. A frame offered while the
  detector is busy is dropped, never queued. The camera state (``view_id`` and whether the director has
  declared a move) is read when the frame is taken, not when detection ends.

A detector failure yields an observation with no view (not usable evidence). It never yields "empty", so a
crashed detector makes occupancy UNKNOWN (microphone closed) rather than VACANT by mistake or OCCUPIED.
Faces are not used anywhere here.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple

import cv2
import numpy as np

from tools.stage_occupancy.policy import Observation, PersonBox

MAX_WIDTH = 640


class PersonDetector(Protocol):
    def detect(self, frame: np.ndarray) -> List[PersonBox]: ...


def _norm_box(x: float, y: float, w: float, h: float, fw: int, fh: int, conf: float) -> Optional[PersonBox]:
    x0, y0 = max(0.0, x / fw), max(0.0, y / fh)
    x1, y1 = min(1.0, (x + w) / fw), min(1.0, (y + h) / fh)
    if x1 <= x0 or y1 <= y0:
        return None
    return PersonBox(x0, y0, x1 - x0, y1 - y0, max(0.0, min(1.0, conf)))


class HogDetector:
    def __init__(self, scale: float = 1.05, stride: Tuple[int, int] = (8, 8), hit_threshold: float = 0.0):
        self.hog = cv2.HOGDescriptor()
        self.hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        self.scale, self.stride, self.hit_threshold = scale, stride, hit_threshold

    def detect(self, frame: np.ndarray) -> List[PersonBox]:
        fh, fw = frame.shape[:2]
        rects, weights = self.hog.detectMultiScale(frame, hitThreshold=self.hit_threshold, winStride=self.stride,
                                                   padding=(8, 8), scale=self.scale)
        out = []
        for (x, y, w, h), wt in zip(rects, np.ravel(weights) if len(rects) else []):
            conf = 1.0 / (1.0 + math.exp(-float(wt)))            # SVM margin to 0..1
            b = _norm_box(float(x), float(y), float(w), float(h), fw, fh, conf)
            if b:
                out.append(b)
        return out


class DnnDetector:
    """SSD-style person detector: output ``[1, 1, N, 7]`` rows of (image, class, score, x0, y0, x1, y1),
    coordinates normalised. Another output layout needs its own parser."""

    def __init__(self, model: str = "", config: str = "", size: Tuple[int, int] = (300, 300), person_class: int = 1,
                 threshold: float = 0.4, scale: float = 1 / 127.5, mean: Tuple[float, float, float] = (127.5,) * 3,
                 swap_rb: bool = True, cuda: bool = False, net: Any = None):
        if net is None:
            net = cv2.dnn.readNet(model, config) if config else cv2.dnn.readNet(model)
            if cuda:
                net.setPreferableBackend(cv2.dnn.DNN_BACKEND_CUDA)
                net.setPreferableTarget(cv2.dnn.DNN_TARGET_CUDA_FP16)
        self.net = net
        self.size, self.person_class, self.threshold = size, person_class, threshold
        self.scale, self.mean, self.swap_rb = scale, mean, swap_rb

    def detect(self, frame: np.ndarray) -> List[PersonBox]:
        blob = cv2.dnn.blobFromImage(frame, self.scale, self.size, self.mean, swapRB=self.swap_rb, crop=False)
        self.net.setInput(blob)
        out = np.asarray(self.net.forward())
        if out.ndim != 4 or out.shape[-1] != 7:
            raise ValueError(f"unexpected detector output shape {out.shape}")
        boxes = []
        for row in out.reshape(-1, 7):
            if int(row[1]) != self.person_class or float(row[2]) < self.threshold:
                continue
            x0, y0, x1, y1 = (float(v) for v in row[3:7])
            b = _norm_box(x0, y0, x1 - x0, y1 - y0, 1, 1, float(row[2]))
            if b:
                boxes.append(b)
        return boxes


ViewState = Callable[[], Tuple[Optional[str], bool]]      # (calibrated view id or None, declared move in progress)


class Sampler:
    def __init__(self, detector: PersonDetector, sink: Callable[[Observation], None], view: ViewState,
                 hz: float = 5.0, clock: Callable[[], float] = time.monotonic, max_width: int = MAX_WIDTH):
        if not 0.5 <= hz <= 15:
            raise ValueError("hz between 0.5 and 15")
        self.detector, self.sink, self.view, self.clock = detector, sink, view, clock
        self.period = 1.0 / hz
        self.max_width = max_width
        self.taken = self.dropped = self.failed = 0
        self.detect_ms: deque = deque(maxlen=600)
        self._last_take: Optional[float] = None
        self._slot: Optional[Tuple[np.ndarray, float, Optional[str], bool]] = None
        self._busy = False
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "Sampler":
        self._thread = threading.Thread(target=self._run, name="occupancy-detector", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread:
            self._thread.join(timeout=2)

    def offer(self, frame: np.ndarray, t: Optional[float] = None) -> bool:
        """Called from the render loop with the frame it already has. Cheap: returns at once."""
        t = self.clock() if t is None else t
        if self._last_take is not None and t - self._last_take < self.period:
            return False
        with self._cond:
            if self._busy or self._slot is not None:
                self.dropped += 1
                return False
            view_id, moving = self.view()
            h, w = frame.shape[:2]
            if w > self.max_width:
                small = cv2.resize(frame, (self.max_width, int(round(h * self.max_width / w))),
                                   interpolation=cv2.INTER_AREA)
            else:
                small = frame.copy()
            self._slot = (small, t, view_id, moving)
            self._last_take = t
            self.taken += 1
            self._cond.notify()
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            with self._cond:
                while self._slot is None and not self._stop.is_set():
                    self._cond.wait(0.5)
                if self._stop.is_set():
                    return
                frame, t, view_id, moving = self._slot
                self._slot = None
                self._busy = True
            t0 = time.perf_counter()
            try:
                persons: Optional[Sequence[PersonBox]] = self.detector.detect(frame)
            except Exception:
                persons = None
                self.failed += 1
            self.detect_ms.append((time.perf_counter() - t0) * 1000.0)
            if persons is None:
                obs = Observation(t, None, (), False)          # not usable: never "empty"
            else:
                obs = Observation(t, view_id, tuple(persons), bool(moving))
            try:
                self.sink(obs)
            finally:
                with self._cond:
                    self._busy = False

    def stats(self) -> Dict[str, Any]:
        d = sorted(self.detect_ms)
        pick = lambda q: round(d[min(len(d) - 1, int(q * (len(d) - 1)))], 1) if d else None
        return {"taken": self.taken, "dropped": self.dropped, "failed": self.failed, "detect_ms_p50": pick(0.5),
                "detect_ms_p95": pick(0.95), "detect_ms_max": round(d[-1], 1) if d else None}
