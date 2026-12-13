"""The stage director: one set's lifecycle, the spotlight, the 60-second grace and private overtime enforcement.

It implements the owner's direction of 2026-12-07 (Issue #11): *the room operates like a comedy club; the
stream operates like a television station. Enforcement stays in the room; entertainment continues on the
stream.*

Lifecycle (one set at a time; monotonic clock; nothing hard-coded to five minutes)::

    IDLE --authorize--> AUTHORIZED --stage entered (or host start)--> PERFORMING
    PERFORMING --allotted time ends--> GRACE (spotlight off, 60 s whatever the booking length)
    GRACE --performer leaves--> IDLE (no alarm; back to house programming)
    GRACE --60 s pass--> CUT: 1. cut the program to house and isolate the stage microphone,
                              2. verify both,
                              3. only then, and only if the stage is *confirmed* occupied:
                                 one brief bounded room alarm, then the calibrated safe standby preset
    CUT --stage confirmed clear--> IDLE (alarm stopped, isolation released)

Rules it keeps:

* **Occupancy** (from ``tools.occupancy_integration``) is the only evidence of presence. Unknown occupancy
  never justifies an alarm, a preset move or a timer start. Speech is not an input.
* **Isolation first.** The alarm and the preset move are issued only after the broadcast *confirms* the cut and
  the stage microphone isolation. If it cannot confirm, the director asks for a neutral output (public delivery
  stopped) and suppresses the alarm and the preset move until isolation is confirmed. Nothing about the
  enforcement is shown or heard on the stream.
* **No automatic extension.** Only the host or owner extends, starts, stops or cancels; whether another
  comedian is waiting changes nothing. Host commands win over the timer.
* **Revocation** (the kernel leaves the public stage) clears the light and the alarm at once.
* **Faults** (an actuator raising or not answering in 2 s) make that device unavailable: the light is switched
  off, the alarm and preset moves are suppressed, the program cut still happens (it is not an actuator).
* **Restart safety.** State is saved (mode 600, atomically). After a restart, an alarm that was issued is never
  issued again, stale or repeated commands are refused (sequence numbers, 20 s age limit), and an alarm needs
  fresh confirmed occupancy (the occupancy state starts unknown).
* **Next set.** A new set can be authorized only once the stage has been confirmed clear after a set that ended
  with someone still on it.
* **No recording, no identity.** No event starts a recording or carries a name; ``ref`` is an opaque booking
  reference chosen by the host.

Everything here runs with fake devices by default (``actuators.Fake*``); see ``docs/design/STAGE_EVENTS.md``.
"""
from __future__ import annotations

import itertools
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from tools.occupancy_integration.gate import EventBus
from tools.stage_occupancy.policy import (OCCUPANCY_UNKNOWN, OCCUPIED, PUBLIC_STAGE_MODES, STAGE_ENTERED,
                                          STAGE_LEFT, UNKNOWN, VACANT, Authority, OccupancyEvent)

from .actuators import ALARM_MAX_S, ALARM_MIN_S, ActuatorError, Guarded

IDLE, AUTHORIZED, PERFORMING, GRACE, CUT = "idle", "authorized", "performing", "grace", "cut"
GRACE_S = 60.0                  # owner direction: regardless of booking length
OP_TTL_S = 20.0                 # a command older than this is refused
MAX_SET_S = 60 * 60.0           # no set is ever allotted more than an hour, extensions included
HEARTBEAT_S = 3.0               # no step for this long: lights off, alarm stopped (the watchdog)
LIGHT_MARGIN_S = 300.0          # the light is never on longer than the allotted time plus this
VERIFY_RETRY_S = 1.0
COMMANDERS = ("owner", "host")  # audience, chat, voice and program cues can never command the stage

DEFAULTS: Dict[str, float] = {"exit_s": 45.0, "start_by_s": 900.0, "alarm_s": 3.0, "brightness": 85.0}
BOUNDS: Dict[str, Tuple[float, float]] = {"exit_s": (10.0, 300.0), "start_by_s": (60.0, 3600.0),
                                          "alarm_s": (ALARM_MIN_S, ALARM_MAX_S), "brightness": (10.0, 100.0)}


def settings(raw: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    out = dict(DEFAULTS)
    for k, v in (raw or {}).items():
        if k in BOUNDS:
            lo, hi = BOUNDS[k]
            try:
                out[k] = max(lo, min(hi, float(v)))
            except (TypeError, ValueError):
                pass
    return out


@dataclass(frozen=True)
class StageEvent:
    kind: str
    t: float                 # monotonic
    wall: float
    set_id: str = ""
    detail: Tuple[Tuple[str, Any], ...] = ()

    def get(self, key: str, default: Any = None) -> Any:
        return dict(self.detail).get(key, default)


@dataclass
class Result:
    ok: bool
    message: str


@dataclass
class SetState:
    set_id: str
    ref: str
    minutes: float
    authorized_at: float                 # monotonic
    started_at: Optional[float] = None
    expires_at: Optional[float] = None
    grace_end: Optional[float] = None
    left_at: Optional[float] = None
    cut_at: Optional[float] = None
    isolation: str = ""                  # "", "requested", "verified", "unconfirmed"
    alarm_issued: bool = False
    alarm_until: Optional[float] = None
    silenced: bool = False
    preset_standby: bool = False
    last_remaining: Optional[int] = None
    verify_at: float = float("-inf")     # when isolation was last checked
    extensions: List[float] = field(default_factory=list)


class StageDirector:
    def __init__(self, *, light: Any, alarm: Any, presets: Any, router: Any,
                 authority: Callable[[float], Authority], bus: Optional[EventBus] = None,
                 mono: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 state_path: Optional[Path] = None, config: Optional[Dict[str, Any]] = None,
                 call_timeout_s: float = 2.0):
        self.light, self.alarm, self.presets, self.router = light, alarm, presets, router
        self.authority = authority
        self.bus = bus or EventBus()
        self.mono, self.wall = mono, wall
        self.state_path = state_path
        self.s = settings(config)
        self.g = {n: Guarded(n, call_timeout_s) for n in ("light", "alarm", "presets")}
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self.phase = IDLE
        self.cur: Optional[SetState] = None
        self.occupancy = UNKNOWN
        self.occupancy_since = mono()
        self.must_clear = False
        self.last_seq = 0
        self.light_on = False
        self.light_on_since: Optional[float] = None
        self.light_limit: Optional[float] = None
        self.last_step = mono()
        self.history: List[StageEvent] = []
        self._neutral_asked = False
        self._moved_away = False            # the camera was sent to the standby preset by an enforcement
        self._load()

    # ------------------------------------------------------------------------------------------ events
    def _emit(self, kind: str, **detail: Any) -> None:
        e = StageEvent(kind, self.mono(), self.wall(), self.cur.set_id if self.cur else "",
                       tuple(sorted(detail.items())))
        self.history.append(e)
        del self.history[:-500]
        self.bus.publish(e)

    # ------------------------------------------------------------------------------------------ inputs
    def on_occupancy(self, e: Any) -> None:
        """Subscribed to the occupancy gate's bus: only confirmed transitions count."""
        if not isinstance(e, OccupancyEvent):
            return
        with self._lock:
            self.occupancy, self.occupancy_since = e.state, e.t
            if e.state == VACANT:
                self.must_clear = False
            self._on_presence(e.kind, e.t)
            self._save()

    def _public(self, now: float) -> bool:
        try:
            a = self.authority(now)
        except Exception:
            return False                    # an unreadable kernel is not a public stage
        return a.mode in PUBLIC_STAGE_MODES and "private" not in a.mode

    @property
    def isolating(self) -> bool:
        """True while overtime enforcement holds the stage microphone closed (until the stage clears)."""
        return self.phase == CUT

    # ------------------------------------------------------------------------------------------ commands
    def command(self, op: str, *, principal: str, seq: int, issued_at: float, **args: Any) -> Result:
        with self._lock:
            now, wall = self.mono(), self.wall()
            if principal not in COMMANDERS:
                return self._refuse(op, f"{principal} cannot command the stage")
            if wall - float(issued_at) > OP_TTL_S or float(issued_at) - wall > 5.0:
                return self._refuse(op, "expired: the command is older than 20 s (or from the future)")
            if int(seq) <= self.last_seq:
                return self._refuse(op, "duplicate or out of order (already handled)")
            self.last_seq = int(seq)
            handler = getattr(self, f"_op_{op.replace('-', '_')}", None)
            if handler is None:
                self._save()
                return self._refuse(op, "unknown stage command")
            res = handler(now, **args)
            self._emit("command", op=op, principal=principal, ok=res.ok, message=res.message)
            self._save()
            return res

    def _refuse(self, op: str, why: str) -> Result:
        self._emit("command_refused", op=op, reason=why)
        return Result(False, why)

    def _op_authorize(self, now: float, minutes: float = 10.0, ref: str = "") -> Result:
        if self.phase != IDLE:
            return Result(False, f"a set is already {self.phase}; stop or cancel it first")
        if self.must_clear:
            return Result(False, "the stage has not been confirmed clear since the last set ended")
        if not self._public(now):
            return Result(False, "the stage is not public now (the kernel decides that)")
        try:
            minutes = float(minutes)
        except (TypeError, ValueError):
            return Result(False, "minutes must be a number")
        if not 1.0 <= minutes <= MAX_SET_S / 60:
            return Result(False, f"minutes must be between 1 and {MAX_SET_S / 60:g}")
        ref = "".join(ch for ch in str(ref)[:40] if ch.isalnum() or ch in "-_")
        self.cur = SetState(f"set-{int(self.wall())}-{next(self._ids)}", ref, minutes, now)
        self.phase = AUTHORIZED
        self._emit("set_authorized", minutes=minutes, ref=ref)
        if self._moved_away:                 # back to the stage position before anyone performs
            self._preset(now, "stage")
        if self.occupancy == OCCUPIED:
            self._emit("waiting_for_entry", note="someone is already on stage: the host starts the timer")
        return Result(True, f"Authorized {minutes:g} minutes; the timer starts when the performer is on stage.")

    def _op_start(self, now: float) -> Result:
        if self.phase != AUTHORIZED:
            return Result(False, "nothing is authorized to start")
        if not self._public(now):
            return Result(False, "the stage is not public now")
        self._start(now, "host start")
        return Result(True, "Timer started by the host.")

    def _op_extend(self, now: float, minutes: float = 0.0) -> Result:
        if self.phase not in (PERFORMING, GRACE) or self.cur is None or self.cur.expires_at is None:
            return Result(False, "only a running set (or its grace) can be extended; after the cut, the stage "
                                 "must clear and a new set be authorized")
        try:
            minutes = float(minutes)
        except (TypeError, ValueError):
            return Result(False, "minutes must be a number")
        if not 0.5 <= minutes <= 30:
            return Result(False, "extend by 0.5 to 30 minutes")
        c = self.cur
        base = c.expires_at if self.phase == PERFORMING else now
        new_exp = min(base + minutes * 60, (c.started_at or now) + MAX_SET_S)
        if new_exp <= now:
            return Result(False, "the set is already at its one-hour limit")
        c.expires_at, c.grace_end = new_exp, None
        c.extensions.append(minutes)
        if self.phase == GRACE:
            self.phase = PERFORMING
            self._light(True, now)
        self.light_limit = new_exp + LIGHT_MARGIN_S
        self._emit("set_extended", minutes=minutes, remaining_s=round(new_exp - now, 1))
        return Result(True, f"Extended by {minutes:g} minutes.")

    def _op_stop(self, now: float) -> Result:
        if self.phase == IDLE:
            return Result(False, "no set to stop")
        if self.phase == CUT:
            self._alarm_stop(now, "host stop")
            self.cur.silenced = True
            return Result(True, "Alarm stopped. The program stays on house programming and the stage microphone "
                                "stays isolated until the stage is clear.")
        self._end(now, "host stop")
        return Result(True, "Set ended by the host.")

    def _op_cancel(self, now: float) -> Result:
        if self.phase != AUTHORIZED:
            return Result(False, "only an authorized set that has not started can be cancelled")
        self._end(now, "cancelled")
        return Result(True, "Authorization cancelled.")

    def _op_silence(self, now: float) -> Result:
        if self.cur is None:
            return Result(False, "nothing to silence")
        self.cur.silenced = True
        self._alarm_stop(now, "silenced by the owner")
        return Result(True, "Alarm silenced for this set.")

    def _op_reset_device(self, now: float, device: str = "") -> Result:
        if device not in self.g:
            return Result(False, "unknown device")
        self.g[device].reset()
        self._emit("device_reset", device=device)
        return Result(True, f"{device} will be tried again.")

    # ------------------------------------------------------------------------------------------ the clock
    def step(self, now: Optional[float] = None) -> None:
        """Called a few times a second. Applies deadlines, revocation and the light bound."""
        with self._lock:
            now = self.mono() if now is None else now
            self.last_step = now
            if self.phase != IDLE and not self._public(now) and self.phase != CUT:
                self._end(now, "revoked: the stage is no longer public")
                self._save()
                return
            if self.phase == CUT and not self._public(now):
                self._alarm_stop(now, "revoked")
            c = self.cur
            if self.phase == AUTHORIZED and c and now - c.authorized_at > self.s["start_by_s"]:
                self._end(now, "lapsed: nobody took the stage")
            elif self.phase == PERFORMING and c and c.expires_at is not None:
                if c.left_at is not None and now - c.left_at >= self.s["exit_s"]:
                    self._end(now, "performer left the stage", at=c.left_at)
                elif now >= c.expires_at:
                    self.phase = GRACE
                    c.grace_end = c.expires_at + GRACE_S
                    self._light(False, now)
                    self._emit("set_expired", grace_s=GRACE_S)
                    self._emit("display", cue="wrap")
                else:
                    rem = int(c.expires_at - now)
                    if rem != c.last_remaining:
                        c.last_remaining = rem
                        self._emit("display", cue="timer", remaining_s=rem)
            if self.phase == GRACE and c and c.grace_end is not None and now >= c.grace_end:
                self._cut(now)
            if self.phase == CUT and c:
                self._enforce(now)
            if self.light_on and self.light_limit is not None and now > self.light_limit:
                self._light(False, now)
                self._emit("light_bound_reached")
            if c and c.alarm_until is not None and now >= c.alarm_until:
                self._alarm_stop(now, "bounded length reached")
            self._save()

    def watchdog(self, now: Optional[float] = None) -> bool:
        """Run by a separate thread: if ``step`` has not run for HEARTBEAT_S, switch everything off."""
        now = self.mono() if now is None else now
        if now - self.last_step < HEARTBEAT_S:
            return True
        with self._lock:
            acted = self.light_on or bool(self.cur and self.cur.alarm_until is not None)
            if self.light_on:
                self._light(False, now)
            if self.cur and self.cur.alarm_until is not None:
                self._alarm_stop(now, "watchdog: the director stopped stepping")
            if acted:
                self._emit("watchdog_safe_off")
        return False

    # ------------------------------------------------------------------------------------------ transitions
    def _on_presence(self, kind: str, t: float) -> None:
        c, now = self.cur, self.mono()
        if kind == STAGE_ENTERED:
            if self.phase == AUTHORIZED and self._public(now):
                self._start(now, "performer on stage")
            elif self.phase == PERFORMING and c:
                c.left_at = None
            elif self.phase == CUT and c:
                self._enforce(now)
        elif kind == STAGE_LEFT:
            if self.phase == PERFORMING and c:
                c.left_at = now
            elif self.phase == GRACE:
                self._end(now, "performer left during the grace period")
            elif self.phase == CUT:
                self._clear_enforcement(now)
        elif kind == OCCUPANCY_UNKNOWN:
            self._emit("occupancy_unknown", note="no timer, alarm or preset decision is made on unknown occupancy")

    def _start(self, now: float, how: str) -> None:
        c = self.cur
        c.started_at, c.expires_at = now, now + c.minutes * 60
        self.phase = PERFORMING
        self.light_limit = c.expires_at + LIGHT_MARGIN_S
        self._light(True, now)
        self._emit("set_started", how=how, minutes=c.minutes)
        self._emit("display", cue="timer", remaining_s=int(c.minutes * 60))

    def _end(self, now: float, reason: str, at: Optional[float] = None) -> None:
        c = self.cur
        self._light(False, now)
        if c and c.alarm_until is not None:
            self._alarm_stop(now, reason)
        if self.phase == CUT:
            self._release(now)
        if c and c.started_at is not None and self.occupancy != VACANT:
            self.must_clear = True           # the next set waits for a confirmed clear stage
        played = None if not (c and c.started_at is not None) else round((at or now) - c.started_at, 1)
        self._emit("set_ended", reason=reason, played_s=played)
        self._emit("display", cue="clear")
        self.phase, self.cur = IDLE, None

    def _cut(self, now: float) -> None:
        c = self.cur
        self.phase = CUT
        c.cut_at = now
        self.must_clear = True
        self._light(False, now)
        # Order matters: the program leaves the stage and the stage microphone is isolated BEFORE anything
        # happens in the room.
        try:
            self.router.cut_to_house()
            self.router.isolate_stage_audio()
            c.isolation = "requested"
        except Exception as exc:
            c.isolation = "unconfirmed"
            self._emit("isolation_request_failed", error=type(exc).__name__)
        self._emit("program_cut", note="house programming; stage microphone isolated")
        self._verify(now)

    def _verify(self, now: float) -> bool:
        c = self.cur
        try:
            ok = bool(self.router.verify())
        except Exception:
            ok = False
        if ok:
            if c.isolation != "verified":
                self._emit("isolation_verified")
            c.isolation = "verified"
            return True
        if not self._neutral_asked:
            try:
                self.router.neutral()
            except Exception:
                pass
            self._neutral_asked = True
            self._emit("isolation_unconfirmed", action="neutral output; alarm and preset move suppressed")
        c.isolation = "unconfirmed"
        c.verify_at = now
        return False

    def _enforce(self, now: float) -> None:
        c = self.cur
        if c.isolation != "verified":
            if now - c.verify_at >= VERIFY_RETRY_S and not self._verify(now):
                return
            if c.isolation != "verified":
                return
        if self.occupancy != OCCUPIED:
            return                           # unknown or vacant never justifies an alarm or a preset move
        if not self._public(now):
            return
        if not c.alarm_issued and not c.silenced:
            c.alarm_issued = True            # saved before the call: at most once, even across a crash
            self._save()
            if self.g["alarm"].ok:
                secs = self.s["alarm_s"]
                try:
                    self.g["alarm"].call(self.alarm.sound, secs)
                    c.alarm_until = now + secs
                    self._emit("room_alarm", seconds=secs)
                except ActuatorError as exc:
                    self._emit("device_fault", device="alarm", error=str(exc))
            else:
                self._emit("room_alarm_suppressed", reason="alarm device unavailable")
        if not c.preset_standby:
            c.preset_standby = True
            self._preset(now, "standby")

    def _clear_enforcement(self, now: float) -> None:
        self._alarm_stop(now, "stage clear")
        self._release(now)
        self.must_clear = False
        self._emit("enforcement_cleared")
        self._emit("display", cue="clear")
        self._emit("set_ended", reason="stage clear after the cut", played_s=None)
        self.phase, self.cur = IDLE, None
        self._neutral_asked = False

    def _release(self, now: float) -> None:
        try:
            self.router.release()
        except Exception as exc:
            self._emit("release_failed", error=type(exc).__name__)

    # ------------------------------------------------------------------------------------------ devices
    def _light(self, on: bool, now: float) -> None:
        if on == self.light_on:
            return
        if not self.g["light"].ok:
            if on:
                self._emit("light_suppressed", reason="light device unavailable")
            self.light_on, self.light_on_since = False, None
            return
        try:
            self.g["light"].call(self.light.set, on, int(self.s["brightness"]))
        except ActuatorError as exc:
            self._emit("device_fault", device="light", error=str(exc))
            on = False
        self.light_on = on
        self.light_on_since = now if on else None

    def _alarm_stop(self, now: float, why: str) -> None:
        c = self.cur
        if c is None or c.alarm_until is None:
            return
        c.alarm_until = None
        try:
            if self.g["alarm"].ok:
                self.g["alarm"].call(self.alarm.stop)
        except ActuatorError as exc:
            self._emit("device_fault", device="alarm", error=str(exc))
        self._emit("room_alarm_stopped", reason=why)

    def _preset(self, now: float, which: str) -> None:
        if not self.g["presets"].ok:
            self._emit("preset_suppressed", which=which, reason="camera presets unavailable")
            return
        try:
            self.g["presets"].call(self.presets.go, which)
            self._emit(f"preset_{which}")
            self._moved_away = which == "standby"
        except ActuatorError as exc:
            cause = exc.__cause__ if isinstance(exc.__cause__, ActuatorError) else None
            if cause is not None:            # not configured: not a device fault
                self.g["presets"].reset()
                self._emit("preset_suppressed", which=which, reason=str(cause))
            else:
                self._emit("device_fault", device="presets", error=str(exc))

    # ------------------------------------------------------------------------------------------ status
    def status(self, now: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            now = self.mono() if now is None else now
            c = self.cur
            out: Dict[str, Any] = {"phase": self.phase, "occupancy": self.occupancy, "light_on": self.light_on,
                                   "isolating": self.isolating, "must_clear": self.must_clear,
                                   "devices": {k: (g.fault or "ok") for k, g in self.g.items()}}
            if c:
                out.update({"set_id": c.set_id, "minutes": c.minutes, "extensions": list(c.extensions),
                            "isolation": c.isolation, "alarm_issued": c.alarm_issued, "silenced": c.silenced})
                if c.expires_at is not None:
                    out["remaining_s"] = round(c.expires_at - now, 1)
                if c.grace_end is not None and self.phase == GRACE:
                    out["grace_left_s"] = round(c.grace_end - now, 1)
            return out

    # ------------------------------------------------------------------------------------------ persistence
    def _save(self) -> None:
        if self.state_path is None:
            return
        now, wall = self.mono(), self.wall()
        to_wall = (lambda t: None if t is None else round(wall + (t - now), 3))
        c = self.cur
        data: Dict[str, Any] = {"phase": self.phase, "last_seq": self.last_seq, "must_clear": self.must_clear,
                                "moved_away": self._moved_away, "saved_wall": round(wall, 3)}
        if c:
            data["set"] = {"set_id": c.set_id, "ref": c.ref, "minutes": c.minutes,
                           "authorized_at": to_wall(c.authorized_at), "started_at": to_wall(c.started_at),
                           "expires_at": to_wall(c.expires_at), "grace_end": to_wall(c.grace_end),
                           "alarm_issued": c.alarm_issued, "silenced": c.silenced,
                           "preset_standby": c.preset_standby, "extensions": c.extensions}
        self.state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.state_path.with_name(f".{self.state_path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.state_path)

    def _load(self) -> None:
        if self.state_path is None or not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return
        now, wall = self.mono(), self.wall()
        to_mono = (lambda w: None if w is None else now - (wall - float(w)))
        self.last_seq = int(data.get("last_seq", 0))
        self.must_clear = bool(data.get("must_clear"))
        self._moved_away = bool(data.get("moved_away"))
        s = data.get("set")
        phase = data.get("phase", IDLE)
        if not s or phase == IDLE:
            return
        c = SetState(s["set_id"], s.get("ref", ""), float(s["minutes"]), to_mono(s["authorized_at"]),
                     to_mono(s.get("started_at")), to_mono(s.get("expires_at")), to_mono(s.get("grace_end")))
        c.alarm_issued, c.silenced = bool(s.get("alarm_issued")), bool(s.get("silenced"))
        c.preset_standby = bool(s.get("preset_standby"))
        c.extensions = list(s.get("extensions") or [])
        self.cur, self.phase = c, phase
        self._emit("restored", phase=phase, alarm_already_issued=c.alarm_issued)
        if phase == CUT:
            # The broadcast may have restarted too: ask for the cut and isolation again, and verify.
            self.phase = GRACE
            c.grace_end = now
            self._cut(now)
        elif phase == PERFORMING and c.expires_at is not None:
            self.light_limit = c.expires_at + LIGHT_MARGIN_S
            self._light(True, now)
