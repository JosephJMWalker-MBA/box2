"""Stage occupancy policy: "If I'm on stage, pick it up. If I'm off stage, mute it."

A pure, offline reference. It is not wired into the broadcast and imports nothing from it.

Three separate questions, answered by three separate parts:

* **Where is a body?** Body evidence (a person box from a body detector, never a face and never sound), in a
  camera state whose floor geometry was measured (``FloorCalibration``). The point that decides is the
  footpoint: the middle of the box's bottom edge, where the person stands, sits or kneels.
* **Is the stage occupied?** ``OccupancyPolicy``: a small state machine with hysteresis on entry and exit, a
  freshness bound, and a bounded hold across a camera move that the director declared beforehand. Missing,
  stale or unmeasured evidence is never treated as presence.
* **May the stage microphone be heard?** ``mic_eligible``: public-mode room-audio authority AND verified
  microphone provenance AND a fresh OCCUPIED state. Occupancy can only narrow what authority allows; it can
  never widen it.

Composition (faces, tracking, framing) is not an input here. Turning away, reading, sitting, kneeling or a
lost face does not change occupancy while the body's footpoint stays on the stage floor.

Occupancy changes are published as ``OccupancyEvent`` for lighting, timers, session controls and program
cues. An event carries no authority, consent or recording state, and a subscriber cannot change the policy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

OCCUPIED = "occupied"
VACANT = "vacant"
UNKNOWN = "unknown"

STAGE_ENTERED = "stage_entered"
STAGE_LEFT = "stage_left"
OCCUPANCY_UNKNOWN = "occupancy_unknown"

Point = Tuple[float, float]


def _inside(polygon: Sequence[Point], x: float, y: float) -> bool:
    """Ray casting; a point exactly on an edge may fall either way, so calibrate with a margin."""
    inside = False
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            if x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


@dataclass(frozen=True)
class FloorCalibration:
    """The stage floor as seen in one fixed camera state, in normalised image coordinates (0..1).

    ``view_id`` names that camera state exactly (for example a preset at a fixed optical zoom). Evidence from
    any other camera state, or from a moving camera, is not evidence of occupancy.
    """
    view_id: str
    polygon: Tuple[Point, ...]

    def __post_init__(self):
        if not self.view_id:
            raise ValueError("a calibration names its camera state")
        if len(self.polygon) < 3:
            raise ValueError("a stage floor polygon needs at least 3 points")
        for x, y in self.polygon:
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise ValueError("polygon points are normalised image coordinates (0..1)")

    def contains(self, x: float, y: float) -> bool:
        return _inside(self.polygon, x, y)


@dataclass(frozen=True)
class PersonBox:
    """A body detection (not a face) in normalised image coordinates."""
    x: float
    y: float
    w: float
    h: float
    confidence: float = 1.0

    @property
    def footpoint(self) -> Point:
        return (self.x + self.w / 2.0, self.y + self.h)


@dataclass(frozen=True)
class Observation:
    """One body-detector result. ``t`` is a monotonic time in seconds.

    ``in_transition`` is True only when the director has declared that the camera is moving between
    calibrated states. An observation from an uncalibrated camera state is not evidence either way.
    """
    t: float
    view_id: Optional[str]
    persons: Tuple[PersonBox, ...] = ()
    in_transition: bool = False


@dataclass(frozen=True)
class OccupancyConfig:
    """Timings in seconds. Proposals until measured on the stage; see docs/design/STAGE_OCCUPANCY.md."""
    enter_s: float = 0.5          # a footpoint on the floor this long before the stage counts as occupied
    exit_outside_s: float = 0.5   # a body seen only off the floor this long: the performer left
    exit_empty_s: float = 2.0     # no body seen at all this long: the stage is empty
    stale_s: float = 1.0          # no usable evidence this long: unknown (fails closed)
    transition_hold_s: float = 3.0  # a declared camera move may hold OCCUPIED this long, no longer
    min_confidence: float = 0.5

    def __post_init__(self):
        for name in ("enter_s", "exit_outside_s", "exit_empty_s", "stale_s", "transition_hold_s"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if not 0.0 < self.min_confidence <= 1.0:
            raise ValueError("min_confidence must be in (0, 1]")


@dataclass(frozen=True)
class OccupancyEvent:
    """A change of stage occupancy. Deliberately carries no authority, consent or recording state."""
    kind: str
    t: float
    state: str
    previous: str
    reason: str


INSIDE, OUTSIDE_ONLY, EMPTY, NOT_USABLE = "inside", "outside_only", "empty", "not_usable"


class OccupancyPolicy:
    """Stage occupancy from body evidence. Call ``observe`` for each detector result and ``poll`` on a timer
    (or before every read) so that missing evidence turns into UNKNOWN even when no observation arrives."""

    def __init__(self, calibrations: Iterable[FloorCalibration], config: Optional[OccupancyConfig] = None):
        self.config = config or OccupancyConfig()
        self.calibrations: Dict[str, FloorCalibration] = {}
        for cal in calibrations:
            if cal.view_id in self.calibrations:
                raise ValueError(f"two calibrations for {cal.view_id}")
            self.calibrations[cal.view_id] = cal
        self.state = UNKNOWN
        self.last_usable_t: Optional[float] = None
        self._inside_since: Optional[float] = None
        self._outside_since: Optional[float] = None
        self._empty_since: Optional[float] = None
        self._transition_since: Optional[float] = None
        self._last_obs_t: Optional[float] = None
        self._last_poll_t: Optional[float] = None
        self._subscribers: List[Callable[[OccupancyEvent], None]] = []
        self.subscriber_errors = 0

    # ------------------------------------------------------------------ evidence
    def classify(self, obs: Observation) -> str:
        if obs.in_transition or obs.view_id not in self.calibrations:
            return NOT_USABLE
        cal = self.calibrations[obs.view_id]
        bodies = [p for p in obs.persons if p.confidence >= self.config.min_confidence]
        if not bodies:
            return EMPTY
        if any(cal.contains(*p.footpoint) for p in bodies):
            return INSIDE
        return OUTSIDE_ONLY

    # ------------------------------------------------------------------ events
    def subscribe(self, callback: Callable[[OccupancyEvent], None]) -> None:
        self._subscribers.append(callback)

    def _set(self, state: str, t: float, reason: str, out: List[OccupancyEvent]) -> None:
        if state == self.state:
            return
        kind = {OCCUPIED: STAGE_ENTERED, VACANT: STAGE_LEFT, UNKNOWN: OCCUPANCY_UNKNOWN}[state]
        event = OccupancyEvent(kind=kind, t=t, state=state, previous=self.state, reason=reason)
        self.state = state
        if state != OCCUPIED:
            self._inside_since = None
        out.append(event)
        for cb in list(self._subscribers):
            try:
                cb(event)
            except Exception:  # a consumer can never change or stop the policy
                self.subscriber_errors += 1

    # ------------------------------------------------------------------ time
    def poll(self, now: float) -> List[OccupancyEvent]:
        """Apply the freshness and camera-move bounds at ``now`` (one monotonic clock, polls in order)."""
        if self._last_poll_t is not None and now < self._last_poll_t:
            raise ValueError("polls must be in time order (monotonic clock)")
        self._last_poll_t = now
        return self._bounds(now)

    def _bounds(self, now: float) -> List[OccupancyEvent]:
        out: List[OccupancyEvent] = []
        cfg = self.config
        if self._transition_since is not None and self.state == OCCUPIED:
            if now - self._transition_since > cfg.transition_hold_s:
                self._set(UNKNOWN, now, "camera move outlasted the hold", out)
            return out
        if self.state != UNKNOWN and (self.last_usable_t is None or now - self.last_usable_t > cfg.stale_s):
            self._set(UNKNOWN, now, "no fresh body evidence from a calibrated view", out)
        return out

    def observe(self, obs: Observation) -> List[OccupancyEvent]:
        """``obs.t`` is the capture time of the frame the detector used (observations in time order)."""
        if self._last_obs_t is not None and obs.t < self._last_obs_t:
            raise ValueError("observations must arrive in time order (monotonic clock)")
        self._last_obs_t = obs.t
        out = self._bounds(obs.t)
        cfg = self.config
        kind = self.classify(obs)
        t = obs.t
        if kind == NOT_USABLE:
            if obs.in_transition and self.state == OCCUPIED and self._transition_since is None:
                self._transition_since = t
            # Evidence that is not usable never refreshes anything; poll() applies the bounds.
            return out
        self._transition_since = None
        self.last_usable_t = t
        if kind == INSIDE:
            self._outside_since = self._empty_since = None
            if self._inside_since is None:
                self._inside_since = t
            if self.state != OCCUPIED and t - self._inside_since >= cfg.enter_s:
                self._set(OCCUPIED, t, "body on the stage floor", out)
            return out
        self._inside_since = None
        if kind == OUTSIDE_ONLY:
            self._empty_since = None
            if self._outside_since is None:
                self._outside_since = t
            if self.state == OCCUPIED and t - self._outside_since >= cfg.exit_outside_s:
                self._set(VACANT, t, "body left the stage floor", out)
            elif self.state == UNKNOWN:
                self._set(VACANT, t, "body seen off the stage floor only", out)
            return out
        # EMPTY
        self._outside_since = None
        if self._empty_since is None:
            self._empty_since = t
        if self.state == OCCUPIED and t - self._empty_since >= cfg.exit_empty_s:
            self._set(VACANT, t, "no body on the stage", out)
        elif self.state == UNKNOWN:
            self._set(VACANT, t, "stage seen empty", out)
        return out

    def occupied(self, now: float) -> bool:
        """True only for a fresh OCCUPIED state (applies the bounds first)."""
        self.poll(now)
        return self.state == OCCUPIED


# The deployed authority kernel's modes (box2_authority.Mode at ab97b31) in which the stage is on air.
PUBLIC_STAGE_MODES = ("public_stage", "public_rehearsal")


@dataclass(frozen=True)
class Authority:
    """What the existing authority kernel and microphone check already decide (inputs, not changed here)."""
    mode: str                      # the kernel's mode: off, private, standby, public_stage, public_rehearsal, ...
    room_audio_allowed: bool       # the kernel's verdict for the stage microphone in this mode
    mic_provenance_verified: bool  # the fail-closed microphone provenance check


@dataclass(frozen=True)
class MicDecision:
    eligible: bool
    reason: str


def mic_eligible_now(authority: Authority, policy: OccupancyPolicy, now: float) -> MicDecision:
    """``mic_eligible`` on the occupancy state after the freshness bounds are applied at ``now``."""
    policy.poll(now)
    return mic_eligible(authority, policy.state)


def mic_eligible(authority: Authority, occupancy_state: str) -> MicDecision:
    """The stage microphone may be heard only if every condition holds. Occupancy narrows; never widens."""
    if "private" in authority.mode:
        return MicDecision(False, "private mode")
    if authority.mode not in PUBLIC_STAGE_MODES:
        return MicDecision(False, f"not a public stage mode ({authority.mode})")
    if not authority.room_audio_allowed:
        return MicDecision(False, "room audio not authorized in this mode")
    if not authority.mic_provenance_verified:
        return MicDecision(False, "microphone provenance not verified")
    if occupancy_state != OCCUPIED:
        return MicDecision(False, f"stage {occupancy_state}")
    return MicDecision(True, "performer on stage")
