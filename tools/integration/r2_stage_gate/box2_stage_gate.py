"""Stage gate (integration candidate R2): occupancy decides the stage microphone; the stage director's hold.

Installed beside ``box2_stream.py`` with two generated helpers (``box2_occupancy_policy.py``, an unchanged copy
of ``tools/stage_occupancy/policy.py``, and ``box2_occupancy_detector.py``, ``tools/occupancy_integration/
detector.py`` with its one import adjusted). Two independent switches in ``config.json``, both off by default:

``"stage_gate": {"occupancy": false, "hold": false, "folder": "~/box2-programming/stage",
                 "calibration": "~/box2-programming/stage_floor.json"}``

**Occupancy** (``occupancy: true``): the mixer's "performer on stage" input becomes physical occupancy of the
calibrated stage floor (body detection, 5 times a second, in a worker thread), not face framing. The mixer's
own checks are unchanged and still come first (microphone provenance, the authority kernel, the privacy view),
and so are its attack and release. Unknown occupancy (no calibration for the camera's current state, stale or
failed detection, a missing helper) means *closed*. Speech is not an input. Off: exactly today's behaviour.

**Hold** (``hold: true``): the stage director's overtime cut. While ``stage_hold.json`` asks for it (and is
under 5 s old), the renderer draws the synthetic house canvas (no room pixels at all, the same branch as private
mode), the stage microphone's target is 0 and captions stop. The renderer writes ``stage_hold_ack.json``: whether
any room frame was drawn since the hold began and the microphone gate's actual level, so the director can
*verify* isolation before anything happens in the room. The hold never changes the operating mode, the camera
aim or the authorities. The hold restricts and never grants: if the director stops refreshing it (5 s), the
broadcast returns to what the authority kernel allows, and the director, no longer verified, takes no action in
the room. While it holds, the stage microphone closes with an 80 ms time constant instead of the 0.65 s release.
Off: the files are not read.

With occupancy on, the hooks also force the mixer's existing off-stage gate on at 0 (``gate_mic_offstage``,
``offstage_mic_scale``), so "off the stage" is always muted whatever those two settings say.

Nothing here raises into the render loop or the mixer: an error closes the microphone (occupancy) or keeps the
hold's last answer for at most 5 s, and is counted.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

try:
    import box2_occupancy_policy as OP
    import box2_occupancy_detector as OD
except ImportError:
    try:
        from tools.jetson import box2_occupancy_policy as OP
        from tools.jetson import box2_occupancy_detector as OD
    except ImportError:          # pragma: no cover - a broken install: occupancy then fails closed
        OP = OD = None

HOLD_STALE_S = 5.0
HOLD_POLL_S = 0.25


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def load_calibrations(path: Path):
    """``stage_floor.json`` (the format of ``tools/occupancy_integration/calibration.py``). Missing or invalid:
    no calibration, so nothing counts as evidence and the microphone stays closed."""
    raw = json.loads(Path(path).expanduser().read_text())
    out = []
    for v in raw.get("views", []):
        out.append(OP.FloorCalibration(str(v["view_id"]), tuple(tuple(map(float, p)) for p in v["polygon"])))
    return out


class StageGate:
    def __init__(self, *, occupancy: bool = False, hold: bool = False, folder: Optional[Path] = None,
                 calibration: Optional[Path] = None, detector: Any = None, hz: float = 5.0,
                 mono: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 start_thread: bool = True):
        self.occupancy_on, self.hold_on = bool(occupancy), bool(hold and folder is not None)
        self.folder = Path(folder).expanduser() if folder is not None else None
        self.mono, self.wall = mono, wall
        self.reason = "off"
        self.errors = 0
        self.policy = None
        self.sampler = None
        self._lock = threading.Lock()
        self._hold_lock = threading.Lock()   # the render loop and the mixer thread both ask
        self._view_now: Optional[str] = None
        self._hold: Dict[str, Any] = {}
        self._hold_read_at = -1e9
        self._hold_mtime: Optional[int] = None
        self._hold_since: Optional[float] = None
        self._room_frame_at = -1e9
        self._private_frame_at = -1e9
        if self.occupancy_on:
            try:
                if OP is None or OD is None:
                    raise ImportError("occupancy helpers missing")
                cals = load_calibrations(calibration) if calibration else []
                self.policy = OP.OccupancyPolicy(cals)
                det = detector if detector is not None else OD.HogDetector()
                self.sampler = OD.Sampler(det, self._observe, self._view_state, hz=hz, clock=mono)
                if start_thread:
                    self.sampler.start()
                self.reason = "waiting for evidence" if cals else "no stage floor calibration: microphone closed"
            except Exception as exc:
                self.policy, self.sampler = None, None
                self.errors += 1
                self.reason = f"occupancy unavailable ({type(exc).__name__}): microphone closed"

    @classmethod
    def from_config(cls, cfg: Dict[str, Any], **kw) -> "StageGate":
        sc = cfg.get("stage_gate") if isinstance(cfg, dict) else None
        sc = sc if isinstance(sc, dict) else {}
        home = Path.home() / "box2-programming"
        return cls(occupancy=bool(sc.get("occupancy")), hold=bool(sc.get("hold")),
                   folder=Path(sc.get("folder") or home / "stage"),
                   calibration=Path(sc.get("calibration") or home / "stage_floor.json"), **kw)

    # ------------------------------------------------------------------------------------ occupancy
    def _view_state(self):
        return self._view_now, self._moving

    _moving = False

    def _observe(self, obs) -> None:
        with self._lock:
            self.policy.observe(obs)

    def offer(self, frame: Any, now: float, ptz_target: str, zoom_pos: Any, moving: bool) -> None:
        """From the render loop's stage branch with the frame it already has. Cheap; never raises."""
        self._room_frame_at = now
        if self.sampler is None:
            return
        try:
            self._view_now = f"{ptz_target}@{int(zoom_pos)}"
            self._moving = bool(moving)
            self.sampler.offer(frame, now)
        except Exception:
            self.errors += 1

    def state(self, now: Optional[float] = None) -> str:
        if self.policy is None:
            return "unknown"
        now = self.mono() if now is None else now
        with self._lock:
            self.policy.poll(now)
            return self.policy.state

    def onstage(self, framed: bool) -> bool:
        """The mixer's "performer on stage" input. Off: face framing, as today. On: confirmed occupancy only."""
        try:
            if self.hold_active():
                return False
            if not self.occupancy_on:
                return bool(framed)
            return self.state() == OP.OCCUPIED
        except Exception:
            self.errors += 1
            return False if self.occupancy_on else bool(framed)

    # ----------------------------------------------------------------------------------------- hold
    def _read_hold(self) -> None:
        now = self.mono()
        if now - self._hold_read_at < HOLD_POLL_S:
            return
        self._hold_read_at = now
        path = self.folder / "stage_hold.json"
        try:
            m = path.stat().st_mtime_ns
        except OSError:
            self._hold, self._hold_mtime = {}, None
            return
        if m == self._hold_mtime:
            return
        self._hold_mtime = m
        try:
            d = json.loads(path.read_text())
            self._hold = d if isinstance(d, dict) and d.get("v") == 1 else {}
        except (OSError, ValueError):
            self.errors += 1                        # a torn read: keep the last answer until the next poll

    def hold_active(self) -> bool:
        if not self.hold_on:
            return False
        try:
            with self._hold_lock:
                self._read_hold()
                h = self._hold
                active = bool(h.get("hold")) and self.wall() - float(h.get("t", 0.0)) <= HOLD_STALE_S
                if active and self._hold_since is None:
                    self._hold_since = self.mono()
                elif not active:
                    self._hold_since = None
                return active
        except Exception:                           # a malformed hold body: count it, keep broadcasting as allowed
            self.errors += 1
            return False

    def note_private_frame(self, now: float) -> None:
        self._private_frame_at = now

    def write_ack(self, mic_gate: Optional[float]) -> None:
        """From the authority poll: what the broadcast actually did while a hold is active."""
        if not self.hold_on or not self.hold_active():
            return
        since = self._hold_since if self._hold_since is not None else self.mono()
        body = {"v": 1, "set": self._hold.get("set"), "t": round(self.wall(), 3),
                "room_frames_since_hold": self._room_frame_at > since,
                "house_frame_since_hold": self._private_frame_at > since,
                "mic_gate": None if mic_gate is None else round(float(mic_gate), 4)}
        try:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            _write_atomic(self.folder / "stage_hold_ack.json", json.dumps(body, sort_keys=True).encode())
        except OSError:
            self.errors += 1

    # --------------------------------------------------------------------------------------- status
    def snapshot(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"occupancy": self.occupancy_on, "hold_switch": self.hold_on, "errors": self.errors}
        if self.occupancy_on:
            out.update(state=self.state(), view=self._view_now, reason=self.reason)
            if self.sampler is not None:
                out["detector"] = self.sampler.stats()
        if self.hold_on:
            out["hold"] = self.hold_active()
        return out

    def stop(self) -> None:
        if self.sampler is not None:
            self.sampler.stop()
