"""Requested versus observed: every change the Control Center asks for, and what the broadcast then reported.

Each control that the running broadcast reports back (music mode, captions, music source, next track) is
recorded with the value it had before, the value asked for, and its outcome:

* ``waiting``: asked for; the broadcast has not reported it yet (at most the control's own limit, usually 8 s);
* ``confirmed``: the broadcast's own status now shows it, with the time it was first seen;
* ``not confirmed``: the limit passed and the broadcast still reports something else (that value is kept);
* ``not reported``: the installed version does not report this setting back, so it cannot be confirmed.

Outcomes are worked out from the same live snapshot every page uses, so a page reload, a second browser or a
lost connection does not lose them. The last 30 are kept in memory only (they are also in the audit log).
"""
from __future__ import annotations

import itertools
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional

KEEP = 30
WAITING, CONFIRMED, NOT_CONFIRMED, NOT_REPORTED = "waiting", "confirmed", "not confirmed", "not reported"


@dataclass
class Change:
    id: int
    label: str
    requested_at: float
    field: str = ""
    before: Any = None
    equals: Any = None
    changes: bool = False
    within_s: float = 8.0
    state: str = WAITING
    observed: Any = None
    settled_at: Optional[float] = None

    def target_text(self) -> str:
        if self.changes:
            return "a different value"
        return "unknown" if self.equals is None else str(self.equals)


class ChangeTracker:
    def __init__(self, get: Callable[[Dict[str, Any], str], Any], clock: Callable[[], float] = time.time):
        self._get = get
        self.clock = clock
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._items: List[Change] = []

    def requested(self, label: str, expect: Optional[Dict[str, Any]]) -> Change:
        with self._lock:
            c = Change(next(self._ids), label, self.clock())
            if expect:
                c.field = str(expect.get("field", ""))
                c.before = expect.get("from")
                c.changes = bool(expect.get("changes"))
                c.equals = expect.get("equals")
                c.within_s = float(expect.get("within_s", 8.0))
            else:
                c.state = NOT_REPORTED
                c.settled_at = c.requested_at
            self._items.append(c)
            del self._items[:-KEEP]
            return c

    def observe(self, snap: Dict[str, Any], fresh: bool) -> None:
        """Settles waiting changes against a snapshot. A stale snapshot confirms nothing."""
        now = self.clock()
        with self._lock:
            for c in self._items:
                if c.state != WAITING:
                    continue
                v = self._get(snap, c.field)
                c.observed = v
                done = (v not in (None, "") and v != c.before) if c.changes else (v == c.equals)
                if done and fresh:
                    c.state, c.settled_at = CONFIRMED, now
                elif now - c.requested_at > c.within_s:
                    c.state, c.settled_at = NOT_CONFIRMED, now

    def recent(self, n: int = 10) -> List[Dict[str, Any]]:
        with self._lock:
            return [asdict(c) | {"target": c.target_text()} for c in reversed(self._items[-n:])]
