"""Box2 program engine: stage displays, kept separate from the engine.

The engine knows nothing about how a stage display is reached. A display endpoint (an Apple TV today,
perhaps an iPad or a plain HDMI screen later) is an adapter with two methods, driven by
StageDisplayDriver, which follows the same state and clock as the broadcast renderer and applies the
same gate. No adapter for a real device is included yet: that is a separate, approved step.
"""
from __future__ import annotations

from typing import List, Optional, Protocol, Tuple

from .engine import Context, Follower, Presentation, PresentationGate, State, resolve
from .plan import ShowPlan


class StageDisplay(Protocol):
    def show(self, p: Presentation, image_path: str) -> None: ...
    def clear(self) -> None: ...


class StageDisplayDriver:
    """Calls the adapter only when the picture changes; returns an acknowledgement for prompts.jsonl."""

    def __init__(self, display: StageDisplay, plan: ShowPlan) -> None:
        self.display, self.plan = display, plan
        self.follower, self.gate = Follower(), PresentationGate()
        self.state: Optional[State] = None
        self.current: Optional[Tuple[int, Optional[str], Optional[str]]] = None   # seq, item, phase

    def poll(self, state: State, now: float, ctx: Context) -> Optional[dict]:
        if self.follower.accept(state):
            self.state = state
        if self.state is None:
            return None
        p = resolve(self.state, self.plan, now)
        show, _lost = self.gate.update(p, ctx)
        key = (p.seq, p.item, p.phase) if show else None
        if key == self.current:
            return None
        self.current = key
        if show:
            self.display.show(p, str(self.plan.path(p.asset)))
            return {"t": round(now, 3), "event": "stage_shown", "seq": p.seq, "item": p.item,
                    "number": p.number, "phase": p.phase}
        self.display.clear()
        return {"t": round(now, 3), "event": "stage_cleared", "seq": p.seq}


class RecordingDisplay:
    """Test adapter: remembers what it was asked to show."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, Optional[str], Optional[str]]] = []

    def show(self, p: Presentation, image_path: str) -> None:
        self.calls.append(("show", p.item, p.phase))

    def clear(self) -> None:
        self.calls.append(("clear", None, None))
