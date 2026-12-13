"""The stage hub: one place where the stage's parts meet, holding no authority of its own.

It connects, without letting any of them widen another:

========================  ======================================================================================
Part                      Rule
========================  ======================================================================================
physical occupancy        ``OccupancyGate`` (body evidence on the calibrated floor) is the only presence input
microphone eligibility    occupancy within the kernel's authority (``mic_eligible``), *and* not while the
                          director holds the stage isolated after an overtime cut; it can only narrow
performance timer         ``StageDirector``: starts on a confirmed entry after the host authorizes a set
stage lighting            the director's spotlight: on for the authorized set, off at expiry, bounded
overtime alarm            the director: only after the cut and isolation are *verified*, only on confirmed
                          occupancy, once per set, bounded, silenced by the owner
camera composition        a *hint* from the set's phase (follow the performer, hold wide, house); face tracking
                          chooses framing inside it and never touches the microphone
spoken commands           ``VoiceGate`` with the hub's own occupancy and isolation; voice cannot command the stage
performer display         cues (timer, wrap, clear) for the stage screen; private, never on the broadcast
audience interaction      signals only: an extension request is queued for the host; nothing else happens
========================  ======================================================================================

The log is private (mode 600) and holds event names, phases and reasons, never utterance text or names.
"""
from __future__ import annotations

import json
import os
import threading
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

from tools.occupancy_integration.gate import EventBus, OccupancyGate, SpeechAlarm
from tools.stage_occupancy.policy import Authority, MicDecision, OccupancyEvent

from .director import CUT, GRACE, IDLE, PERFORMING, StageDirector, StageEvent

AUDIENCE_KINDS = ("reaction", "extension_request", "topic", "vote")


@dataclass(frozen=True)
class Composition:
    """What the camera should aim for. A hint for the existing tracker, which still decides the framing."""
    target: str          # "performer", "stage_wide" or "house"
    reason: str


@dataclass(frozen=True)
class HostRequest:
    source: str          # "audience", "chat", ...; never a principal that can command the stage
    kind: str
    minutes: float
    t: float


class StageHub:
    def __init__(self, gate: OccupancyGate, director: StageDirector, *,
                 voice: Any = None, log_path: Optional[Path] = None,
                 wall: Optional[Callable[[], float]] = None):
        self.gate, self.director, self.voice = gate, director, voice
        self.log_path = log_path
        self.wall = wall or director.wall
        self.requests: Deque[HostRequest] = deque(maxlen=20)
        self.display_cue: Dict[str, Any] = {"cue": "clear"}
        self.counts: Dict[str, int] = {}
        self._lock = threading.Lock()
        gate.bus.subscribe(director.on_occupancy)
        gate.bus.subscribe(self._record)
        director.bus.subscribe(self._record)

    # ---------------------------------------------------------------------------------------- microphone
    def mic(self, now: float) -> MicDecision:
        d = self.gate.decide(now)
        if d.eligible and self.director.isolating:
            return MicDecision(False, "stage isolated after the overtime cut")
        return d

    def mic_target(self, now: float) -> float:
        return 1.0 if self.mic(now).eligible else 0.0

    def captions_allowed(self, now: float) -> bool:
        return self.mic(now).eligible

    # ---------------------------------------------------------------------------------------- camera
    def composition(self, now: float) -> Composition:
        phase = self.director.phase
        if phase == CUT:
            return Composition("house", "overtime cut: the program is on house programming")
        if phase in (PERFORMING, GRACE):
            return Composition("performer", "a set is running: the tracker follows the performer")
        return Composition("stage_wide", "no set running")

    # ---------------------------------------------------------------------------------------- voice
    def voice_decide(self, utterance: Any, now: float, ctx: Any) -> Any:
        """The voice gate's decision with the hub's own occupancy state and the isolation rule applied.
        The utterance's claimed occupancy is ignored: the hub's evidence is used instead."""
        if self.voice is None:
            return None
        from tools.programming.voice import Decision
        parsed = self.voice.parse(utterance.text)
        if parsed is not None and self.director.isolating:
            return Decision(False, parsed[0], parsed[1], "stage isolated after the overtime cut")
        u = replace(utterance, occupancy=self.gate.policy.state)
        return self.voice.decide(u, now, ctx)

    # ---------------------------------------------------------------------------------------- audience
    def audience(self, kind: str, now: float, source: str = "audience", minutes: float = 0.0) -> str:
        """Audience input is a signal. An extension request is queued for the host and does nothing else."""
        if kind not in AUDIENCE_KINDS:
            return "ignored: unknown audience signal"
        self._count(f"audience_{kind}")
        if kind == "extension_request":
            if self.director.phase not in (PERFORMING, GRACE):
                return "ignored: no set is running"
            m = max(0.5, min(5.0, float(minutes or 1.0)))
            self.requests.append(HostRequest(source, kind, m, now))
            self._log({"event": "host_request_queued", "kind": kind, "minutes": m})
            return "queued for the host"
        return "noted"

    def take_requests(self) -> List[HostRequest]:
        out = list(self.requests)
        self.requests.clear()
        return out

    # ---------------------------------------------------------------------------------------- clock
    def tick(self, now: float) -> None:
        self.gate.decide(now)          # applies the evidence age bounds (may publish occupancy_unknown)
        self.director.step(now)
        beat = getattr(self.director.router, "heartbeat", None)
        if beat is not None:           # a file router keeps a live hold fresh for the renderer
            beat()

    def status(self, now: float) -> Dict[str, Any]:
        m = self.mic(now)
        return {"microphone": "eligible" if m.eligible else "closed", "microphone_reason": m.reason,
                "occupancy": self.gate.policy.state, "set": self.director.status(now),
                "composition": self.composition(now).target, "display": dict(self.display_cue),
                "host_requests": len(self.requests), "counts": dict(self.counts)}

    # ---------------------------------------------------------------------------------------- record
    def _count(self, key: str) -> None:
        with self._lock:
            self.counts[key] = self.counts.get(key, 0) + 1

    def _record(self, e: Any) -> None:
        if isinstance(e, StageEvent):
            if e.kind == "display":
                self.display_cue = dict(e.detail)
                return                                   # the countdown is not logged every second
            row: Dict[str, Any] = {"event": e.kind, "set": e.set_id}
            for k in ("reason", "op", "principal", "ok", "minutes", "seconds", "which", "device", "how",
                      "played_s"):
                v = e.get(k)
                if v is not None:
                    row[k] = v
        elif isinstance(e, OccupancyEvent):
            row = {"event": e.kind, "state": e.state, "reason": e.reason}
        elif isinstance(e, SpeechAlarm):
            row = {"event": e.kind, "occupancy": e.occupancy}
        else:
            return
        self._count(row["event"])
        self._log(row)

    def _log(self, row: Dict[str, Any]) -> None:
        if self.log_path is None:
            return
        row = dict(row, t=round(self.wall(), 3))
        self.log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
