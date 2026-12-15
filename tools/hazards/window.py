"""The protected window shared by the hazard tools: never 20:30-02:30 New York, and only on a synchronized clock.

Same rule as the guarded installer (``tools/deploy/p1_install.py``), restated here so these tools do not import
the pinned installer.
"""
from __future__ import annotations

import subprocess
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
WINDOW_START = dtime(20, 30)
WINDOW_END = dtime(2, 30)


def _now() -> float:
    return datetime.now(timezone.utc).timestamp()


def in_window(epoch: float) -> bool:
    t = datetime.fromtimestamp(epoch, NY).time()
    return t >= WINDOW_START or t < WINDOW_END


def next_window_start(epoch: float) -> float:
    """The next 20:30 New York at or after ``epoch`` (outside the window, this evening's)."""
    local = datetime.fromtimestamp(epoch, NY)
    start = datetime.combine(local.date(), WINDOW_START).replace(tzinfo=NY)
    if start.timestamp() < epoch:
        start = datetime.combine(local.date() + timedelta(days=1), WINDOW_START).replace(tzinfo=NY)
    return start.timestamp()


def clock_synced() -> Optional[str]:
    """None when the system clock is network-synchronized; otherwise why not (fail closed)."""
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True,
                             text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the clock's synchronization cannot be checked ({type(exc).__name__})"
    if out.returncode != 0 or out.stdout.strip() != "yes":
        return f"the system clock is not synchronized (NTPSynchronized={out.stdout.strip() or 'empty'})"
    return None


def guard_message(now: Optional[Callable[[], float]] = None,
                  synced: Optional[Callable[[], Optional[str]]] = None) -> Optional[str]:
    """None when work may start now; otherwise the reason it may not."""
    t = (now or _now)()
    if in_window(t):
        return "it is inside 20:30-02:30 New York, when the broadcast is protected"
    return (synced or clock_synced)()
