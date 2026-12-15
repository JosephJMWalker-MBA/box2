"""Read-only maintenance views: ``python3 -m tools.maintenance status`` and ``closed-nights``.

Planning, beginning and returning to the schedule are done on the Control Center's Maintenance page, which asks
the installed broadcast for its own safe hold and nightly schedule. This command changes nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional, Sequence
from zoneinfo import ZoneInfo

from tools.programming.runtime import default_root

from .plans import Maintenance, MaintenanceError


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.maintenance", description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=str(default_root()))
    ap.add_argument("--tz", default="America/New_York")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="plans and their state (never the private reason)")
    sub.add_parser("closed-nights", help="the closed-nights file the booking site and program schedule read")
    a = ap.parse_args(argv)
    tz = ZoneInfo(a.tz)
    m = Maintenance(Path(a.root), tz)
    try:
        plans = m.plans()
    except MaintenanceError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    if a.cmd == "closed-nights":
        print(json.dumps(m._closed(plans), indent=1))
        return 0
    if not plans:
        print("No maintenance plans.")
    for p in plans:
        t = lambda e: datetime.fromtimestamp(e, tz).strftime("%Y-%m-%d %H:%M")
        nights = ", ".join(n["night"] for n in p["nights"]) or "none"
        print(f"{p['id']}  {p['state']:<9}  {t(p['start'])} to {t(p['end'])}  closes: {nights}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
