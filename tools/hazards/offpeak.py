"""H2 and H4 remedy: run a heavy evidence job (a capture that decodes recordings, an NVR download) only off-peak.

``python3 -m tools.hazards.offpeak run [--deadline HH:MM] [--minutes N] -- COMMAND ...``

* Refuses to start inside 20:30-02:30 New York or on an unsynchronized clock.
* Refuses to start when ``--minutes`` (your estimate) would run past the deadline (default 20:15 New York, which
  leaves the last guarded rollback time free).
* Runs the command at the lowest CPU and disk priority (``nice -n 19``, and ``ionice -c3`` when present).
* At the deadline, stops the command (SIGTERM, then SIGKILL after 20 s) and exits 75: the result is INCOMPLETE,
  never presented as finished. Run it again the next morning.

It adds no network or bandwidth limit: an NVR download over the venue's internet connection still competes with
the broadcast, so download on the venue's own network where possible (H4).
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Callable, List, Optional, Sequence, Tuple

from .window import NY, guard_message

DEFAULT_DEADLINE = dtime(20, 15)
EXIT_INCOMPLETE = 75
GRACE_S = 20.0


def deadline_epoch(now: float, hhmm: dtime) -> float:
    local = datetime.fromtimestamp(now, NY)
    d = datetime.combine(local.date(), hhmm).replace(tzinfo=NY)
    if d.timestamp() <= now:                                  # after today's deadline but before 20:30
        return now
    return d.timestamp()


def wrap(cmd: List[str]) -> List[str]:
    out = ["nice", "-n", "19"] + list(cmd)
    if shutil.which("ionice"):
        out = ["ionice", "-c3"] + out
    return out


def run(cmd: List[str], deadline: float, wall: Callable[[], float], poll_s: float = 0.5) -> Tuple[int, bool]:
    """(exit status, stopped at the deadline)."""
    proc = subprocess.Popen(wrap(cmd), start_new_session=True)
    try:
        while True:
            rc = proc.poll()
            if rc is not None:
                return rc, False
            if wall() >= deadline:
                break
            time.sleep(poll_s)
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=GRACE_S)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        return EXIT_INCOMPLETE, True
    except BaseException:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        raise


def main(argv: Optional[Sequence[str]] = None, *, now: Optional[Callable[[], float]] = None,
         synced: Optional[Callable[[], Optional[str]]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.hazards.offpeak", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--deadline", default=DEFAULT_DEADLINE.strftime("%H:%M"), help="New York time, at most 20:25")
    r.add_argument("--minutes", type=float, default=0.0, help="your estimate of how long it takes")
    r.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("give the command after --")
    try:
        dl = datetime.strptime(a.deadline, "%H:%M").time()
    except ValueError:
        ap.error("--deadline is HH:MM")
    if dl > dtime(20, 25) or dl < dtime(2, 30):
        ap.error("--deadline is between 02:30 and 20:25 New York")
    wall = now or (lambda: datetime.now(timezone.utc).timestamp())
    problem = guard_message(now=wall, synced=synced)
    t = wall()
    end = deadline_epoch(t, dl)
    if not problem and end <= t:
        problem = f"it is past today's deadline ({a.deadline} New York)"
    if not problem and t + a.minutes * 60 > end:
        problem = f"{a.minutes:g} minutes from now is past the deadline ({a.deadline} New York)"
    if problem:
        print(f"REFUSED: {problem}. Nothing was started.", file=sys.stderr)
        return 3
    print(f"Running at the lowest priority until {datetime.fromtimestamp(end, NY):%H:%M} New York at the latest.",
          file=sys.stderr)
    rc, stopped = run(cmd, end, wall)
    if stopped:
        print("STOPPED AT THE DEADLINE: the job is INCOMPLETE. Run it again tomorrow morning.", file=sys.stderr)
        return EXIT_INCOMPLETE
    return rc


if __name__ == "__main__":
    sys.exit(main())
