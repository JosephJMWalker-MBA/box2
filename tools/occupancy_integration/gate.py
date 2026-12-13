"""The occupancy-based microphone gate and the stage events (integration candidate; not wired in).

``OccupancyGate`` joins three things that stay separate:

* the authority kernel's verdict and the microphone provenance check (``authority(now)``, read only);
* the occupancy policy (``tools/stage_occupancy/policy.py``, unchanged), fed only by body observations;
* the gate's output, ``mic_target(now)``: 1.0 or 0.0 for the mixer's existing gate (its attack and release stay
  as they are), and ``captions_allowed(now)`` for the caption feed.

Sound never opens anything. ``note_speech`` only raises an information alarm ("speech while the stage is not
occupied") for the console; it cannot change a decision. Framing and faces are not inputs.

Stage events (``stage_entered``, ``stage_left``, ``occupancy_unknown``) go to an ``EventBus`` for lighting,
timers, session controls and program cues. Subscribers get frozen events, cannot change the gate, and a
failing subscriber is counted and ignored. No event starts a recording: ``RecordingOffer`` only offers.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from tools.stage_occupancy.policy import (OCCUPANCY_UNKNOWN, OCCUPIED, STAGE_ENTERED, STAGE_LEFT, Authority,
                                          MicDecision, Observation, OccupancyEvent, OccupancyPolicy, mic_eligible)

SPEECH_ALARM = "speech_while_stage_not_occupied"


@dataclass(frozen=True)
class SpeechAlarm:
    kind: str
    t: float
    occupancy: str
    level_dbfs: float
    note: str = "information only: the microphone stays closed until the stage is occupied"


class EventBus:
    def __init__(self):
        self._subs: List[Callable[[Any], None]] = []
        self.errors = 0
        self._lock = threading.Lock()

    def subscribe(self, cb: Callable[[Any], None]) -> None:
        with self._lock:
            self._subs.append(cb)

    def publish(self, event: Any) -> None:
        with self._lock:
            subs = list(self._subs)
        for cb in subs:
            try:
                cb(event)
            except Exception:
                self.errors += 1


class OccupancyGate:
    def __init__(self, policy: OccupancyPolicy, authority: Callable[[float], Authority],
                 bus: Optional[EventBus] = None, speech_threshold_dbfs: float = -35.0, alarm_every_s: float = 30.0):
        self.policy = policy
        self.authority = authority
        self.bus = bus or EventBus()
        self.speech_threshold_dbfs = speech_threshold_dbfs
        self.alarm_every_s = alarm_every_s
        self.alarms = 0
        self.last_reason = "no evidence yet"
        self._last_alarm: Optional[float] = None
        self._lock = threading.Lock()

    def _publish(self, events: List[OccupancyEvent]) -> None:
        for e in events:
            self.last_reason = e.reason
            self.bus.publish(e)

    def observe(self, obs: Observation) -> List[OccupancyEvent]:
        with self._lock:
            events = self.policy.observe(obs)
        self._publish(events)
        return events

    def decide(self, now: float) -> MicDecision:
        with self._lock:
            events = self.policy.poll(now)
            state = self.policy.state
        self._publish(events)
        return mic_eligible(self.authority(now), state)

    def mic_target(self, now: float) -> float:
        return 1.0 if self.decide(now).eligible else 0.0

    def captions_allowed(self, now: float) -> bool:
        return self.decide(now).eligible

    def note_speech(self, now: float, level_dbfs: float) -> Optional[SpeechAlarm]:
        """Speech measured before the gate. Raises an alarm when the stage is not occupied but everything else
        would allow the microphone; returns None otherwise. Never changes the decision."""
        if level_dbfs < self.speech_threshold_dbfs:
            return None
        auth = self.authority(now)
        with self._lock:
            self.policy.poll(now)
            state = self.policy.state
        if state == OCCUPIED or not mic_eligible(auth, OCCUPIED).eligible:
            return None                    # open anyway, or closed for a reason occupancy does not change
        if self._last_alarm is not None and now - self._last_alarm < self.alarm_every_s:
            return None
        self._last_alarm = now
        self.alarms += 1
        alarm = SpeechAlarm(SPEECH_ALARM, now, state, round(level_dbfs, 1))
        self.bus.publish(alarm)
        return alarm

    def status(self, now: float) -> Dict[str, Any]:
        d = self.decide(now)
        last = self.policy.last_usable_t
        return {"occupancy": self.policy.state, "occupancy_reason": self.last_reason,
                "microphone": "eligible" if d.eligible else "closed", "microphone_reason": d.reason,
                "evidence_age_s": None if last is None else round(now - last, 2), "speech_alarms": self.alarms}


# ------------------------------------------------------------------------------------------- consumers
class SetTimer:
    """Set time from occupancy: starts on entry, pauses while occupancy is unknown, ends on leaving."""

    def __init__(self):
        self.running_since: Optional[float] = None
        self.accumulated = 0.0
        self.sets: List[Dict[str, float]] = []
        self._set_start: Optional[float] = None

    def __call__(self, e: Any) -> None:
        if not isinstance(e, OccupancyEvent):
            return
        if e.kind == STAGE_ENTERED:
            if self._set_start is None:
                self._set_start, self.accumulated = e.t, 0.0
            self.running_since = e.t
        elif e.kind == OCCUPANCY_UNKNOWN and self.running_since is not None:
            self.accumulated += e.t - self.running_since
            self.running_since = None
        elif e.kind == STAGE_LEFT and self._set_start is not None:
            if self.running_since is not None:
                self.accumulated += e.t - self.running_since
            self.sets.append({"start": self._set_start, "end": e.t, "on_stage_s": round(self.accumulated, 2)})
            self._set_start, self.running_since, self.accumulated = None, None, 0.0

    def elapsed(self, now: float) -> float:
        return self.accumulated + ((now - self.running_since) if self.running_since is not None else 0.0)


class RecordingOffer:
    """Offers a recording when someone takes the stage. It has no way to start one: archival recording is a
    separate consent (AGENTS.md rule 4), given by the performer and confirmed by the owner elsewhere."""

    def __init__(self):
        self.offered_at: Optional[float] = None

    def __call__(self, e: Any) -> None:
        if isinstance(e, OccupancyEvent):
            self.offered_at = e.t if e.kind == STAGE_ENTERED else None


class OccupancyLog:
    """Appends events to a private JSON-lines file per night, for later correlation with the program ledger.
    ``wall`` maps the policy's monotonic time to wall-clock time."""

    def __init__(self, folder: Path, wall: Callable[[float], float], tz: Any = None):
        self.folder, self.wall, self.tz = Path(folder), wall, tz

    def __call__(self, e: Any) -> None:
        if isinstance(e, OccupancyEvent):
            row = {"event": e.kind, "state": e.state, "previous": e.previous, "reason": e.reason}
        elif isinstance(e, SpeechAlarm):
            row = {"event": e.kind, "occupancy": e.occupancy, "level_dbfs": e.level_dbfs}
        else:
            return
        t = self.wall(e.t)
        row["t"] = round(t, 3)
        when = datetime.fromtimestamp(t, self.tz)
        night = (when if when.hour >= 12 else datetime.fromtimestamp(t - 12 * 3600, self.tz)).date().isoformat()
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.folder / f"{night}.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
