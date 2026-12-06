"""BOX2 stage manager: performer queue, performance timer and performer cues (Issue #11 V5).

The stage manager runs inside the stream service, which is the only process that sees the stage (is someone
tracked on stage?) and hears the authorized stage microphone (is someone speaking?). Commands from the CLI,
the console, the website and chat reach it through the shared gateway and a small inbox in state.json; each
op carries a sequence number and an issue time, and an op older than ``OP_TTL_S`` is answered "expired" and
never executed.

Timer
    * Check-in binds a booking (or a host-added walk-up) to the queue. ``stage.start`` arms the next
      checked-in performer.
    * An armed timer starts by itself once a person has been tracked on stage for ``presence_s`` *and* there
      has been ``speech_s`` of speech on the authorized stage mic within ``speech_window_s``. This is presence
      and voice activity only: nobody is identified, and no face or voice is recognized or stored. Without an
      authorized mic the host starts the timer.
    * The timer is monotonic (``time.monotonic``) and never resets on pauses: walking into the crowd or a
      silent bit does not stop it. Out of frame for ``exit_s`` ends the set, frozen at the last sighting; the
      host can resume it within ``resume_window_s`` without losing time.
    * The host can arm, start (override), stop, extend, advance and mark a no-show at any moment.

Cues (bounded; never a siren, never rapid flashing)
    * a spotlight pulse of ``spot_pulse_s`` at every ``spot_every_s`` mark of the set;
    * a steady wrap-up light from ``wrap_warn_s`` before the allotted time, for at most ``wrap_max_s``;
    * when time is up *and* the next performer is checked in and waiting, a moderate chime, at most
      ``chime_max`` times, ``chime_repeat_s`` apart.
    * Everything clears at once when the performer leaves the frame, the set ends or is cancelled, the
      mode leaves the public stage (revocation), the host clears cues, or the actuator faults.
    * The cue worker keeps only the latest wanted state; a switch-on older than ``CUE_TTL_S`` is dropped, a
      light is never on longer than its bound, and the light goes off if the stage manager stops ticking.

Actuators: ``fake`` (default: records what would happen), ``none``, and the physical adapters (camera
spotlight, local chime), which stay off until the owner configures them after the physical validation
procedure. Nothing here ever switches a physical light or sound in tests.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

try:
    import box2_presentation
except ImportError:  # pragma: no cover
    from tools.jetson import box2_presentation  # type: ignore

OP_TTL_S = 20.0        # a stage op older than this is never executed
CUE_TTL_S = 1.5        # a switch-on older than this is dropped by the cue worker
MIN_TOGGLE_S = 2.0     # the light switches on no sooner than 2 s after its last change (at most 0.5 Hz)
HEARTBEAT_S = 3.0      # no tick for this long: the cue worker switches everything off
MAX_SET_S = 60 * 60.0  # no set is ever allotted more than an hour
BUMPER_S = 10 * 60.0   # a finished performer's post-set promos stay up between sets, at most this long

DEFAULTS: Dict[str, Any] = {
    "allotted_min": 10.0, "presence_s": 3.0, "speech_s": 1.0, "speech_window_s": 4.0, "speech_dbfs": -42.0,
    "absent_clear_s": 3.0, "exit_s": 45.0, "resume_window_s": 300.0,
    "spot_every_s": 300.0, "spot_pulse_s": 3.0, "wrap_warn_s": 60.0, "wrap_max_s": 120.0,
    "chime_repeat_s": 60.0, "chime_max": 3, "brightness": 60, "chime_volume": 40,
    "actuator": "fake", "chime": "none", "chime_device": "", "cues": True,
}
_BOUNDS: Dict[str, Tuple[float, float]] = {
    "allotted_min": (1, 60), "presence_s": (1, 30), "speech_s": (0.3, 10), "speech_window_s": (1, 20),
    "speech_dbfs": (-70, -10), "absent_clear_s": (1, 10), "exit_s": (10, 300), "resume_window_s": (0, 900),
    "spot_every_s": (120, 900), "spot_pulse_s": (1, 5), "wrap_warn_s": (15, 180), "wrap_max_s": (15, 180),
    "chime_repeat_s": (30, 300), "chime_max": (0, 3), "brightness": (10, 100), "chime_volume": (5, 60),
}


def settings(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """config.json "stage", merged with the defaults and clamped to the safe bounds (never louder, longer or
    faster than these, whatever the file says)."""
    raw = (cfg or {}).get("stage") if isinstance((cfg or {}).get("stage"), dict) else {}
    out = dict(DEFAULTS)
    for k, v in raw.items():
        if k in _BOUNDS:
            try:
                lo, hi = _BOUNDS[k]
                out[k] = min(hi, max(lo, float(v)))
            except (TypeError, ValueError):
                pass
        elif k in ("actuator", "chime", "chime_device") and isinstance(v, str):
            out[k] = v.strip()
        elif k == "cues" and isinstance(v, bool):
            out[k] = v
    out["chime_max"] = int(out["chime_max"])
    out["brightness"] = int(out["brightness"])
    out["chime_volume"] = int(out["chime_volume"])
    return out


# --------------------------------------------------------------------------- actuators
class ActuatorError(Exception):
    pass


class FakeActuator:
    """Records every switch with its time; used in tests and until the owner enables a physical actuator."""
    name = "fake"
    physical = False

    def __init__(self, clock: Callable[[], float] = time.monotonic, fail: bool = False):
        self.clock = clock
        self.events: List[Tuple[float, str, Any]] = []
        self.light_on = False
        self.fail = fail

    def light(self, on: bool, brightness: int) -> None:
        if self.fail:
            raise ActuatorError("fake fault")
        self.light_on = bool(on)
        self.events.append((self.clock(), "light", (bool(on), int(brightness))))

    def chime(self, volume: int) -> None:
        if self.fail:
            raise ActuatorError("fake fault")
        self.events.append((self.clock(), "chime", int(volume)))

    def clear(self) -> None:
        self.light_on = False
        self.events.append((self.clock(), "clear", None))


class NoActuator(FakeActuator):
    name = "none"

    def light(self, on, brightness):
        self.light_on = bool(on)

    def chime(self, volume):
        pass

    def clear(self):
        self.light_on = False


class CameraSpotlight:
    """The room camera's white LED through the NVR API (``SetWhiteLed``). Physical: enabled only by the owner's
    configuration after the validation procedure (docs/runbooks/ISSUE11_PHYSICAL_VALIDATION.md, P5). The
    camera's own siren is never used; ``chime`` goes to the local chime player, if one is configured."""
    name = "camera_spotlight"
    physical = True

    def __init__(self, call: Callable[[str, Dict[str, Any]], Any], channel: int = 0,
                 chime: Optional["LocalChime"] = None):
        self.call = call
        self.channel = int(channel)
        self.chime_player = chime
        self.light_on = False

    def light(self, on: bool, brightness: int) -> None:
        try:
            self.call("SetWhiteLed", {"WhiteLed": {"channel": self.channel, "state": 1 if on else 0,
                                                   "bright": max(10, min(100, int(brightness)))}})
        except Exception as exc:  # network, login, refusal
            raise ActuatorError(f"spotlight: {type(exc).__name__}") from exc
        self.light_on = bool(on)

    def chime(self, volume: int) -> None:
        if self.chime_player is not None:
            self.chime_player.chime(volume)

    def clear(self) -> None:
        self.light(False, 10)


class LocalChime:
    """A short, soft two-tone chime from the Jetson's own audio output (``aplay``). Never a siren pattern:
    0.9 s, two tones, amplitude bounded by ``volume`` (at most 60 of 100)."""
    name = "local_chime"
    physical = True

    def __init__(self, device: str, workdir: Path, runner: Callable[..., Any] = subprocess.Popen):
        self.device = device
        self.workdir = Path(workdir)
        self.runner = runner

    def wav(self, volume: int) -> Path:
        import math
        import struct
        import wave
        vol = max(5, min(60, int(volume))) / 100.0
        path = self.workdir / f"chime_{int(vol * 100)}.wav"
        if path.exists():
            return path
        self.workdir.mkdir(parents=True, exist_ok=True)
        rate, frames = 22050, []
        for tone, start, dur in ((880.0, 0.0, 0.45), (660.0, 0.45, 0.45)):
            n = int(rate * dur)
            for i in range(n):
                env = min(1.0, i / (0.02 * rate)) * (1.0 - i / n) ** 1.5
                frames.append(int(32767 * 0.6 * vol * env * math.sin(2 * math.pi * tone * i / rate)))
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"".join(struct.pack("<h", f) for f in frames))
        return path

    def chime(self, volume: int) -> None:
        cmd = ["aplay", "-q"] + (["-D", self.device] if self.device else []) + [str(self.wav(volume))]
        try:
            self.runner(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise ActuatorError(f"chime: {exc}") from exc


def make_actuator(s: Dict[str, Any], camera_call=None, channel: int = 0, workdir: Optional[Path] = None):
    chime = LocalChime(s.get("chime_device", ""), workdir or Path("/tmp")) if s.get("chime") == "local" else None
    if s.get("actuator") == "camera_spotlight" and camera_call is not None:
        return CameraSpotlight(camera_call, channel, chime)
    if s.get("actuator") == "none":
        return NoActuator()
    return FakeActuator()


class CueWorker:
    """Applies the wanted cue state to an actuator: latest state only, stale switch-ons dropped, no rapid
    toggling, a hard bound on how long the light stays on, and everything off without a heartbeat or after a
    fault. ``step`` does one pass (tests drive it with a fake clock); ``start`` runs it on a thread."""

    def __init__(self, actuator, clock: Callable[[], float] = time.monotonic, max_on_s: float = 185.0,
                 brightness: int = 60, volume: int = 40):
        self.act = actuator
        self.clock = clock
        self.max_on_s = max_on_s
        self.brightness = brightness
        self.volume = volume
        self._lock = threading.Lock()
        self._want: Optional[Tuple[bool, float]] = None
        self._chime_req: Optional[float] = None
        self._clear_req = False
        self._light = False
        self._light_since: Optional[float] = None
        self._last_toggle = -1e9
        self._last_chime = -1e9
        self._beat = clock()
        self.fault = ""
        self.fault_at: Optional[float] = None
        self.stale_dropped = 0
        self.watchdog_offs = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ----- from the stage manager
    def want(self, light: bool, now: Optional[float] = None) -> None:
        with self._lock:
            self._want = (bool(light), self.clock() if now is None else now)

    def request_chime(self, now: Optional[float] = None) -> None:
        with self._lock:
            self._chime_req = self.clock() if now is None else now

    def clear(self) -> None:
        with self._lock:
            self._clear_req = True
            self._want = (False, self.clock())
            self._chime_req = None

    def heartbeat(self, now: Optional[float] = None) -> None:
        self._beat = self.clock() if now is None else now

    @property
    def light(self) -> bool:
        return self._light

    # ----- one pass
    def _switch(self, on: bool, now: float) -> None:
        try:
            self.act.light(on, self.brightness)
        except Exception as exc:
            self._fault(exc, now)
            return
        self._light = on
        self._light_since = now if on else None
        self._last_toggle = now

    def _fault(self, exc: Exception, now: float) -> None:
        self.fault = f"{type(exc).__name__}: {exc}"[:200]
        self.fault_at = now
        try:
            self.act.clear()
        except Exception:
            pass
        self._light = False
        self._light_since = None

    def step(self, now: Optional[float] = None) -> None:
        now = self.clock() if now is None else now
        with self._lock:
            want, self._want = self._want, None
            chime, self._chime_req = self._chime_req, None
            clear, self._clear_req = self._clear_req, False
        if clear:
            try:
                self.act.clear()
            except Exception as exc:
                self._fault(exc, now)
            self._light, self._light_since, self._last_toggle = False, None, now
        if want is not None:
            on, issued = want
            if on and now - issued > CUE_TTL_S:
                self.stale_dropped += 1  # never switch on late
            elif on != self._light:
                if on and self.fault:
                    pass  # after a fault nothing switches on until the stage manager resets it
                elif now - self._last_toggle >= MIN_TOGGLE_S or not on:
                    self._switch(on, now)
                else:
                    with self._lock:  # too soon: keep the wish, re-check next pass (it may go stale)
                        if self._want is None:
                            self._want = want
        if chime is not None:
            if now - chime <= CUE_TTL_S and now - self._last_chime >= 20.0 and not self.fault:
                try:
                    self.act.chime(self.volume)
                    self._last_chime = now
                except Exception as exc:
                    self._fault(exc, now)
            else:
                self.stale_dropped += 1
        if self._light and ((self._light_since is not None and now - self._light_since > self.max_on_s)
                            or now - self._beat > HEARTBEAT_S):
            self.watchdog_offs += 1
            self._switch(False, now)
            if self._light:  # could not switch off: fault path already cleared
                self._light = False

    def reset_fault(self) -> None:
        self.fault, self.fault_at = "", None

    def start(self, period: float = 0.1) -> "CueWorker":
        def loop():
            while not self._stop.wait(period):
                try:
                    self.step()
                except Exception as exc:  # pragma: no cover - never let the worker die with a light on
                    self._fault(exc, self.clock())
        self._thread = threading.Thread(target=loop, name="box2-cues", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.clear()
        self.step()
        self._stop.set()


# --------------------------------------------------------------------------- the queue and the timer
@dataclass
class Entry:
    ref: str
    name: str = ""                  # approved display name; '' = not shown on air
    allotted_s: float = 600.0
    state: str = "waiting"          # waiting | checked_in | on_stage | done | noshow | removed
    source: str = "walkup"          # walkup | booking
    promos: List[str] = field(default_factory=list)
    checked_in_epoch: Optional[float] = None

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Entry":
        return cls(ref=str(d["ref"])[:40], name=box2_presentation.display_name(d.get("name", "")),
                   allotted_s=min(MAX_SET_S, max(60.0, float(d.get("allotted_s", 600) or 600))),
                   state=str(d.get("state", "waiting")), source=str(d.get("source", "walkup")),
                   promos=[p for p in (d.get("promos") or []) if isinstance(p, str)][:3],
                   checked_in_epoch=d.get("checked_in_epoch"))


class StageError(Exception):
    pass


class StageManager:
    def __init__(self, s: Optional[Dict[str, Any]] = None, worker: Optional[CueWorker] = None,
                 path: Optional[os.PathLike] = None, mono: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, audit: Optional[Callable[..., None]] = None):
        self.s = s or settings({})
        self.mono, self.wall = mono, wall
        self.worker = worker or CueWorker(FakeActuator(mono), mono, brightness=self.s["brightness"],
                                          volume=self.s["chime_volume"])
        self.path = Path(path) if path else None
        self.audit = audit or (lambda *a, **k: None)
        self._lock = threading.RLock()
        self.queue: List[Entry] = []
        self.current: Optional[str] = None
        self.timer = "idle"                     # idle | armed | running | stopped
        self.allotted_s = 0.0
        self._frozen = 0.0
        self._start_mono: Optional[float] = None
        self._start_wall: Optional[float] = None
        self._stopped_mono: Optional[float] = None
        self.ended_reason = ""
        self.restored = False
        self._seq = 0
        # V6 post-set bumper: whose promos (looked up live, so a withdrawal or a stale line-up removes them)
        self._bumper_ref: Optional[str] = None
        self._bumper_until = 0.0
        # detection
        self._present_since: Optional[float] = None
        self._last_present: Optional[float] = None
        self._present_in_run = False
        self._speech: Deque[Tuple[float, float]] = deque()
        self._last_tick: Optional[float] = None
        self._mic_ok = False
        self._public = False
        # cues
        self._cleared_at: Optional[float] = None
        self._chimes = 0
        self._last_chime_e: Optional[float] = None
        self._light_wanted = False
        self._cue_reason = ""
        self._program_cues = True  # False while a program without performer cues is live (Issue #11 Oration)
        self._test_until: Optional[float] = None  # owner's bounded cue test (cue test light), off stage only
        self._load()

    # ----- persistence (mode 600; elapsed survives a service restart, flagged as restored)
    def _save(self) -> None:
        if self.path is None:
            return
        data = {"v": 1, "updated_epoch": self.wall(), "queue": [asdict(e) for e in self.queue],
                "current": self.current, "timer": self.timer, "allotted_s": self.allotted_s,
                "elapsed_s": round(self.elapsed(), 2), "start_wall": self._start_wall,
                "ended_reason": self.ended_reason, "seq": self._seq}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, self.path)

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            d = json.loads(self.path.read_text())
            if self.wall() - float(d.get("updated_epoch", 0)) > 12 * 3600:
                return  # yesterday's line-up: start clean
            self.queue = [Entry.from_dict(x) for x in d.get("queue") or [] if isinstance(x, dict) and x.get("ref")]
            self.current = d.get("current")
            self.allotted_s = float(d.get("allotted_s") or 0)
            self.ended_reason = str(d.get("ended_reason") or "")
            self._seq = int(d.get("seq") or 0)
            timer = d.get("timer")
            if timer == "running" and d.get("start_wall"):
                # start_wall is the wall time at which this set's elapsed time was zero
                gone = self.wall() - float(d["start_wall"])
                if 0 <= gone <= 4 * 3600:
                    self.timer, self.restored = "running", True
                    self._frozen, self._start_mono, self._start_wall = gone, self.mono(), float(d["start_wall"])
                else:  # the clock moved or the service was down for hours: keep what was saved, stopped
                    self.timer, self._frozen = "stopped", float(d.get("elapsed_s") or 0)
                    self._stopped_mono = self.mono()
            elif timer in ("armed", "stopped"):
                self.timer = timer
                self._frozen = float(d.get("elapsed_s") or 0)
                if timer == "stopped":
                    self._stopped_mono = self.mono()
        except (OSError, ValueError, TypeError, KeyError):
            self.queue, self.current, self.timer = [], None, "idle"

    # ----- queue helpers
    def _entry(self, ref: Optional[str]) -> Optional[Entry]:
        return next((e for e in self.queue if e.ref == ref), None)

    def _next_checked_in(self, exclude: Optional[str] = None) -> Optional[Entry]:
        return next((e for e in self.queue if e.state == "checked_in" and e.ref != exclude), None)

    def elapsed(self, now: Optional[float] = None) -> float:
        now = self.mono() if now is None else now
        if self.timer == "running" and self._start_mono is not None:
            return self._frozen + max(0.0, now - self._start_mono)
        return self._frozen

    def _start(self, now: float, how: str) -> None:
        e = self._entry(self.current)
        self.timer, self._start_mono, self._start_wall = "running", now, self.wall() - self._frozen
        self._present_in_run = self._present_since is not None
        if e is not None:
            e.state = "on_stage"
        self.ended_reason = ""
        self._bumper_ref = None  # someone is on stage: the previous performer's bumper ends
        self.audit("stage_timer_started", how=how, allotted_s=self.allotted_s, resumed_from=round(self._frozen, 1))

    def _end(self, now: float, reason: str, at: Optional[float] = None) -> None:
        """Stop the set (frozen at ``at``, default now) and clear the cues at once."""
        if self.timer == "running":
            stop_at = now if at is None else min(now, max(at, self._start_mono or at))
            self._frozen = self._frozen + max(0.0, stop_at - (self._start_mono or stop_at))
        self.timer, self._start_mono, self._stopped_mono = "stopped", None, now
        self.ended_reason = reason
        e = self._entry(self.current)
        if e is not None and e.state == "on_stage":
            e.state = "done"
        if e is not None and reason != "cancelled":
            self._bumper_ref, self._bumper_until = e.ref, self.wall() + BUMPER_S
        self._clear_cues(reason)
        self.audit("stage_set_ended", reason=reason, elapsed_s=round(self._frozen, 1), allotted_s=self.allotted_s)

    def _arm(self, e: Entry) -> None:
        self.current, self.timer, self._frozen = e.ref, "armed", 0.0
        self.allotted_s = e.allotted_s
        self._start_mono = self._start_wall = self._stopped_mono = None
        self._chimes, self._last_chime_e, self._cleared_at = 0, None, None
        self.ended_reason = ""
        self.worker.reset_fault()

    def _clear_cues(self, reason: str) -> None:
        self._light_wanted = False
        self._cue_reason = reason
        self.worker.clear()

    # ----- operations (from the gateway inbox)
    def apply(self, op: str, args: Dict[str, Any]) -> str:
        with self._lock:
            now = self.mono()
            fn = getattr(self, f"op_{op.replace('-', '_')}", None)
            if fn is None:
                raise StageError(f"unknown stage operation {op!r}")
            msg = fn(now, **{k: v for k, v in (args or {}).items() if k != "confirm_public"})
            self._save()
            return msg

    def op_add(self, now, name: str = "", minutes: Optional[float] = None, ref: str = "") -> str:
        clean = box2_presentation.display_name(name) if name else ""
        if name and not clean:
            raise StageError("that name cannot be shown on air (characters or a link); add the performer without a name")
        if ref and self._entry(ref):
            raise StageError(f"{ref} is already in the line-up")
        n = 1 + sum(1 for e in self.queue if e.ref.startswith("w"))
        ref = ref or f"w{n}"
        allotted = 60.0 * float(minutes if minutes is not None else self.s["allotted_min"])
        self.queue.append(Entry(ref, clean, min(MAX_SET_S, max(60.0, allotted)), "waiting", "walkup"))
        return f"Added {ref}{' (' + clean + ')' if clean else ''}, {int(allotted // 60)} min. Check them in when they arrive."

    def op_checkin(self, now, booking: str = "") -> str:
        e = self._entry(booking)
        if e is None:
            raise StageError(f"{booking or '(none)'} is not in tonight's line-up")
        if e.state != "waiting":
            raise StageError(f"{e.ref} is {e.state.replace('_', ' ')}, not waiting")
        e.state, e.checked_in_epoch = "checked_in", self.wall()
        return f"{e.ref} checked in{' (' + e.name + ')' if e.name else ''}."

    def op_start(self, now) -> str:
        """Call up the next checked-in performer: the timer is armed and starts on stage presence and speech."""
        if self.timer == "running":
            raise StageError("a set is running: end it first (stage.advance or timer.stop)")
        if self.timer == "armed":
            return "Already armed; the timer starts when they are on stage and speaking (or timer.start)."
        e = self._next_checked_in()
        if e is None:
            raise StageError("nobody is checked in")
        self._arm(e)
        return f"{e.ref}{' (' + e.name + ')' if e.name else ''} armed; the timer starts when they are on stage and speaking."

    op_arm = op_start

    def op_timer_start(self, now) -> str:
        if self.timer == "running":
            return "The timer is already running."
        if self.timer == "armed":
            self._start(now, "host")
            return "Timer started by the host."
        if self.timer == "stopped" and self._stopped_mono is not None and \
                now - self._stopped_mono <= self.s["resume_window_s"] and self.current:
            self._start(now, "host_resume")
            return f"Set resumed at {box2_presentation.mmss(self._frozen)} (no reset)."
        raise StageError("nothing to start: arm the next performer first (stage.start)")

    def op_timer_stop(self, now) -> str:
        if self.timer != "running":
            raise StageError("the timer is not running")
        self._end(now, "host")
        return f"Timer stopped at {box2_presentation.mmss(self._frozen)}; cues cleared."

    def op_timer_extend(self, now, minutes: float = 0) -> str:
        if self.timer not in ("armed", "running", "stopped") or not self.current:
            raise StageError("no set to extend")
        m = float(minutes or 0)
        if not 1 <= m <= 10:
            raise StageError("extend by 1 to 10 minutes")
        if self.allotted_s + 60 * m > MAX_SET_S:
            raise StageError("a set is at most 60 minutes")
        self.allotted_s += 60 * m
        self._chimes, self._last_chime_e = 0, None
        self.audit("stage_timer_extended", minutes=m, allotted_s=self.allotted_s)
        return f"Extended by {m:g} min; allotted {box2_presentation.mmss(self.allotted_s)}."

    def op_advance(self, now) -> str:
        """End this set and arm the next checked-in performer. With someone only armed (not started), they
        stay checked in and move to the back of the line."""
        msg, skipped = "", None
        if self.timer == "running":
            self._end(now, "host_advance")
        if self.timer == "stopped" and self.current:
            msg = f"Set ended at {box2_presentation.mmss(self._frozen)}. "
        elif self.timer == "armed":
            skipped = self._entry(self.current)
        self._clear_cues("advance")
        nxt = self._next_checked_in(exclude=skipped.ref if skipped else None)
        if nxt is None:
            if skipped is not None:
                return f"Nobody else is checked in; {skipped.ref} stays armed."
            self.current, self.timer, self._frozen, self.allotted_s = None, "idle", 0.0, 0.0
            return msg + "Nobody else is checked in."
        if skipped is not None:
            self.queue.remove(skipped)
            self.queue.append(skipped)
            msg = f"{skipped.ref} moved to the back of the line. "
        self._arm(nxt)
        return msg + f"Next: {nxt.ref}{' (' + nxt.name + ')' if nxt.name else ''}, armed."

    def op_noshow(self, now) -> str:
        if self.timer == "running":
            raise StageError("the performer is on stage; use stage.advance")
        target = self._entry(self.current) if self.timer == "armed" else None
        target = target or self._next_checked_in() or next((e for e in self.queue if e.state == "waiting"), None)
        if target is None:
            raise StageError("nobody is waiting")
        target.state = "noshow"
        msg = f"{target.ref} marked no-show."
        if self.current == target.ref:
            nxt = self._next_checked_in()
            if nxt is None:
                self.current, self.timer, self._frozen, self.allotted_s = None, "idle", 0.0, 0.0
            else:
                self._arm(nxt)
                msg += f" Next: {nxt.ref}{' (' + nxt.name + ')' if nxt.name else ''}, armed."
        return msg

    def op_remove(self, now, booking: str = "") -> str:
        """A cancellation (host or booking sync): out of the line-up; if on stage, the set ends and cues clear."""
        e = self._entry(booking)
        if e is None:
            raise StageError(f"{booking or '(none)'} is not in the line-up")
        if self.current == e.ref:
            if self.timer == "running":
                self._end(now, "cancelled")
            self._clear_cues("cancelled")
            self.current, self.timer, self._frozen, self.allotted_s = None, "idle", 0.0, 0.0
        e.state = "removed"
        return f"{e.ref} removed from the line-up."

    def op_cue_test(self, now, kind: str = "light", seconds: float = 3.0) -> str:
        """The owner's physical validation (ISSUE11_PHYSICAL_VALIDATION.md P5): one bounded light pulse or one
        chime through the same worker and actuator as a show, but only off the public stage and with no set
        armed or running. A light pulse is at most 5 seconds; the watchdog, stale-drop and fault rules apply."""
        if self._public:
            raise StageError("not on the public stage: a cue test runs only off air (standby or private)")
        if self.timer in ("armed", "running"):
            raise StageError("a set is armed or running: end it first")
        if self._test_until is not None:
            raise StageError("a cue test is already running")
        self.worker.reset_fault()
        act = getattr(self.worker.act, "name", "?")
        if kind == "light":
            secs = min(5.0, max(1.0, float(seconds)))
            self._test_until = now + secs
            self.worker.want(True, now)
            self._light_wanted, self._cue_reason = True, "owner cue test"
            self.audit("stage_cue_test", kind="light", seconds=secs, actuator=act)
            return (f"Light test on the {act} actuator: on for {secs:g} s at brightness {self.worker.brightness}, "
                    "then off. Check the result with: box2-stream lineup")
        if kind == "chime":
            self.worker.request_chime(now)
            self.audit("stage_cue_test", kind="chime", actuator=act)
            return (f"Chime test on the {act} actuator: one soft chime at volume {self.worker.volume}. "
                    "Check the result with: box2-stream lineup")
        raise StageError("cue test is light or chime")

    def _test_tick(self, now: float, public: bool) -> None:
        if public or self.timer in ("armed", "running") or now >= (self._test_until or now) or self.worker.fault:
            self._test_until = None
            self._clear_cues("cue test ended" if not self.worker.fault else "actuator fault")
            return
        self.worker.want(True, now)

    def op_cue_clear(self, now) -> str:
        self._test_until = None
        self._cleared_at = self.elapsed(now)
        self._chimes = max(self._chimes, int(self.s["chime_max"]))
        self._clear_cues("host_clear")
        return "Cues cleared."

    # ----- bookings (V6): replace the booking entries, keep walk-ups and everything already in progress
    def sync_bookings(self, rows: List[Dict[str, Any]]) -> int:
        """Tonight's booked sets from the website line-up (V6, box2_promo.stage_rows): adds new ones, refreshes
        approved names and promos, and takes a check-in made at the host desk. A set the website marks cancelled
        (or a no-show) leaves the line-up at once: if it is armed or on stage, that set ends and every cue clears
        (op_remove). A waiting set that merely drops out of the feed is removed; a set on stage is never ended
        just because the feed no longer lists it (the host marked it performed, say)."""
        with self._lock:
            now = self.mono()
            incoming = {str(r["ref"]): r for r in rows if isinstance(r, dict) and r.get("ref")}
            cancelled = {ref for ref, r in incoming.items() if r.get("cancelled") is True}
            for e in self.queue:
                if e.source != "booking" or e.state in ("done", "noshow", "removed"):
                    continue
                if e.ref in cancelled or (e.ref not in incoming and e.state in ("waiting", "checked_in")):
                    if self.current == e.ref:
                        self.op_remove(now, e.ref)
                    e.state = "removed"
            incoming = {ref: r for ref, r in incoming.items() if ref not in cancelled}
            known = {e.ref: e for e in self.queue}
            for ref, r in incoming.items():
                fresh = Entry.from_dict({**r, "source": "booking"})
                checked_in = r.get("checked_in") is True
                if ref in known:
                    e = known[ref]
                    e.name, e.promos = fresh.name, fresh.promos
                    if e.state in ("waiting", "checked_in") and self.current != ref:
                        e.allotted_s = fresh.allotted_s
                    if checked_in and e.state == "waiting":
                        e.state, e.checked_in_epoch = "checked_in", self.wall()
                else:
                    fresh.state = "checked_in" if checked_in else "waiting"
                    fresh.checked_in_epoch = self.wall() if checked_in else None
                    self.queue.append(fresh)
            self._save()
            return len(incoming)

    # ----- the service's per-frame call
    def tick(self, now: float, public: bool, present: Optional[bool], speech_dbfs: Optional[float],
             mic_ok: bool) -> None:
        with self._lock:
            dt = 0.0 if self._last_tick is None else min(0.5, max(0.0, now - self._last_tick))
            self._last_tick = now
            self._public, self._mic_ok = bool(public), bool(mic_ok)
            if present:
                if self._present_since is None:
                    self._present_since = now
                self._last_present = now
                if self.timer == "running":
                    self._present_in_run = True
            elif present is not None:
                self._present_since = None
            # present None = unknown (no stage picture right now): never ends a set; cues go off
            voiced = bool(public and mic_ok and speech_dbfs is not None and speech_dbfs >= self.s["speech_dbfs"])
            if voiced and dt > 0:
                self._speech.append((now, dt))
            while self._speech and now - self._speech[0][0] > self.s["speech_window_s"]:
                self._speech.popleft()
            # automatic start: an armed performer, tracked on stage and speaking on the authorized mic (never while
            # a spoken-word program is live: its timing is the owner's, not a comedy set's)
            if (self.timer == "armed" and public and self._program_cues and self.presence_ok(now)
                    and self.speech_ok()):
                self._start(now, "auto")
                self._save()
            # out of frame long enough: the set ends, frozen at the last sighting
            if (self.timer == "running" and public and self._present_in_run and present is False
                    and self._last_present is not None and now - self._last_present >= self.s["exit_s"]):
                self._end(now, "left_stage", at=self._last_present)
                self._save()
            if self._test_until is not None:
                self._test_tick(now, public)
            else:
                self._cues(now, public, present)
            self.worker.heartbeat(now)

    def presence_ok(self, now: float) -> bool:
        return self._present_since is not None and now - self._present_since >= self.s["presence_s"]

    def speech_ok(self) -> bool:
        return sum(d for _, d in self._speech) >= self.s["speech_s"]

    def next_waiting(self) -> Optional[Entry]:
        return self._next_checked_in(exclude=self.current)

    def _cues(self, now: float, public: bool, present: Optional[bool]) -> None:
        reason = ""
        if not self.s["cues"]:
            reason = "cues off in config"
        elif not self._program_cues:
            reason = "a program without performer cues is live"
        elif not public:
            reason = "not on the public stage"
        elif self.timer != "running":
            reason = "no set running"
        elif present is None:
            reason = "no stage picture"
        elif not present and (self._last_present is None or now - self._last_present >= self.s["absent_clear_s"]):
            reason = "performer out of frame"
        elif self.worker.fault:
            reason = "actuator fault"
        if reason:
            if self._light_wanted or self.worker.light:
                self._clear_cues(reason)
            self._cue_reason = reason
            return
        e, a = self.elapsed(now), self.allotted_s
        wrap_from = a - self.s["wrap_warn_s"]
        light, why = False, ""
        if wrap_from <= e < wrap_from + self.s["wrap_max_s"] and not (
                self._cleared_at is not None and self._cleared_at >= wrap_from):
            light, why = True, "wrap-up"
        else:
            k = int(e // self.s["spot_every_s"])
            mark = k * self.s["spot_every_s"]
            if k >= 1 and mark < wrap_from and e - mark < self.s["spot_pulse_s"] and not (
                    self._cleared_at is not None and self._cleared_at >= mark):
                light, why = True, f"{int(mark // 60)}-minute mark"
        self._light_wanted = light
        self._cue_reason = why
        self.worker.want(light, now)
        if (e >= a and self.next_waiting() is not None and self._chimes < self.s["chime_max"]
                and (self._last_chime_e is None or e - self._last_chime_e >= self.s["chime_repeat_s"])):
            self._chimes += 1
            self._last_chime_e = e
            self.worker.request_chime(now)
            self.audit("stage_cue_chime", count=self._chimes, elapsed_s=round(e, 1))

    def set_program_cues(self, allowed: bool) -> None:
        """Issue #11 Oration: a live program whose profile has no performer cues (spoken word) turns the cue
        light, chime and automatic set start off; they return when it ends. Cues stay opt-in outside comedy."""
        with self._lock:
            allowed = bool(allowed)
            if allowed != self._program_cues:
                self._program_cues = allowed
                if not allowed:
                    self._clear_cues("a program without performer cues is live")

    def fault(self, reason: str) -> None:
        """Called by the service on any internal fault: everything off."""
        with self._lock:
            self._clear_cues(f"fault: {reason}"[:80])

    # ----- what others see
    def presentation_view(self, now_wall: Optional[float] = None) -> "box2_presentation.StageView":
        with self._lock:
            now = self.mono()
            e = self._entry(self.current)
            nxt = self.next_waiting()
            name = e.name if e else ""
            nxt_name = nxt.name if nxt else ""
            if self.timer == "running":
                el = self.elapsed(now)
                state = "wrapup" if el >= self.allotted_s - self.s["wrap_warn_s"] else "performing"
                return box2_presentation.StageView(state, name, el, self.allotted_s, nxt_name)
            if self.timer == "armed":
                return box2_presentation.StageView("between", next_performer=name, promos=self._bumper())
            return box2_presentation.StageView("between", next_performer=nxt_name, promos=self._bumper())

    def _bumper(self) -> List[str]:
        """The last finished performer's promos: only while current (BUMPER_S), never for a removed entry, and
        as the latest line-up sync left them (a withdrawn or expired promotion has none)."""
        if self._bumper_ref is None or self.wall() >= self._bumper_until:
            return []
        b = self._entry(self._bumper_ref)
        return list(b.promos) if b is not None and b.state != "removed" else []

    def snapshot(self) -> Dict[str, Any]:
        """For status.json, the console, and the website (counts and opted-in names only; no booking contact)."""
        with self._lock:
            now = self.mono()
            v = self.presentation_view()
            counts: Dict[str, int] = {}
            for e in self.queue:
                counts[e.state] = counts.get(e.state, 0) + 1
            return {"state": v.state if self.timer == "running" else self.timer, "timer": self.timer,
                    "elapsed_s": round(self.elapsed(now), 1) if self.timer != "idle" else None,
                    "allotted_s": self.allotted_s or None, "performer": v.performer if self.timer == "running" else "",
                    "current": self.current, "next": (self.next_waiting().ref if self.next_waiting() else None),
                    "queue": counts, "ended_reason": self.ended_reason, "restored": self.restored,
                    "auto_start": {"presence": self.presence_ok(now), "speech": self.speech_ok(),
                                   "mic": self._mic_ok, "public": self._public},
                    "cue": {"light": self.worker.light, "reason": self._cue_reason, "chimes": self._chimes,
                            "fault": self.worker.fault, "actuator": getattr(self.worker.act, "name", "?"),
                            "stale_dropped": self.worker.stale_dropped, "watchdog_offs": self.worker.watchdog_offs}}

    def lineup(self, public_names_only: bool = False) -> List[str]:
        with self._lock:
            out = []
            for e in self.queue:
                if e.state == "removed":
                    continue
                name = e.name or ("" if public_names_only else "(name not shown on air)")
                mark = " <- current" if e.ref == self.current else ""
                out.append(f"{e.ref} {name} [{e.state.replace('_', ' ')}; {int(e.allotted_s // 60)} min]{mark}".replace("  ", " "))
            return out


# --------------------------------------------------------------------------- the inbox (commands -> service)
OPS = ("add", "checkin", "start", "arm", "timer_start", "timer_stop", "timer_extend", "advance", "noshow",
       "remove", "cue_clear", "cue_test", "list")


def request(paths, op: str, args: Optional[Dict[str, Any]] = None, by: str = "", wait_s: float = 6.0,
            clock: Callable[[], float] = time.time) -> Dict[str, Any]:
    """Hand an op to the stage manager in the stream service and wait for its answer."""
    try:
        import box2_control
    except ImportError:  # pragma: no cover
        from tools.jetson import box2_control  # type: ignore
    if op not in OPS:
        raise box2_control.CommandError(f"unknown stage operation {op!r}")
    if not box2_control.service_alive(paths):
        raise box2_control.CommandError("the stream service is not running, and the stage manager runs inside it. "
                                        "Nothing was changed.")
    holder: Dict[str, int] = {}

    def apply(st):
        seq = int(st.get("stage_seq", 0) or 0) + 1
        ops = [o for o in (st.get("stage_ops") or []) if isinstance(o, dict)][-19:]
        ops.append({"seq": seq, "op": op, "args": args or {}, "epoch": clock(), "by": str(by)[:80]})
        st["stage_ops"], st["stage_seq"] = ops, seq
        holder["seq"] = seq
    box2_control.mutate_state(paths, apply)
    seq = holder["seq"]
    resp = paths.home / "stage" / "responses.json"
    deadline = time.time() + wait_s
    while time.time() < deadline:
        try:
            r = json.loads(resp.read_text()).get(str(seq))
            if r is not None:
                return r
        except (OSError, ValueError, AttributeError):
            pass
        time.sleep(0.1)
    raise box2_control.CommandError(f"the stage manager did not answer within {wait_s:g} s; the op expires "
                                    f"unexecuted after {OP_TTL_S:g} s")


def respond(home: Path, seq: int, ok: bool, message: str) -> None:
    d = Path(home) / "stage"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = d / "responses.json"
    try:
        cur = json.loads(path.read_text())
        if not isinstance(cur, dict):
            cur = {}
    except (OSError, ValueError):
        cur = {}
    cur[str(seq)] = {"ok": bool(ok), "message": str(message)[:600], "epoch": time.time()}
    keep = dict(sorted(cur.items(), key=lambda kv: int(kv[0]))[-20:])
    tmp = d / ".responses.json.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(keep, fh)
    os.replace(tmp, path)


def drain(manager: StageManager, home: Path, state: Dict[str, Any], last_seq: int,
          clock: Callable[[], float] = time.time) -> int:
    """Apply the inbox ops newer than ``last_seq`` (service side). Stale ops are answered and never run."""
    for o in sorted((o for o in (state.get("stage_ops") or []) if isinstance(o, dict)),
                    key=lambda o: int(o.get("seq", 0) or 0)):
        seq = int(o.get("seq", 0) or 0)
        if seq <= last_seq:
            continue
        last_seq = seq
        age = clock() - float(o.get("epoch", 0) or 0)
        if age > OP_TTL_S or age < -30:
            respond(home, seq, False, f"expired before the stage manager saw it ({age:.0f} s); not executed")
            manager.audit("stage_op_expired", op=str(o.get("op"))[:40], age_s=round(age, 1))
            continue
        op = str(o.get("op", ""))
        try:
            if op == "list":
                msg = "\n".join(manager.lineup()) or "The line-up is empty."
            else:
                msg = manager.apply(op, o.get("args") or {})
            respond(home, seq, True, msg)
            manager.audit("stage_op", op=op, ok=True, by=str(o.get("by", ""))[:80])
        except (StageError, TypeError, ValueError) as exc:
            respond(home, seq, False, str(exc))
            manager.audit("stage_op", op=op, ok=False, by=str(o.get("by", ""))[:80])
    return last_seq
