"""Stage events, offline: print what the stage director would do in a scripted scenario, with fake devices.

    python3 -m tools.stage_events simulate                     # overtime: grace, cut, isolation, alarm, preset
    python3 -m tools.stage_events simulate --scenario leaves   # leaves during the grace: no alarm
    python3 -m tools.stage_events simulate --scenario unconfirmed --minutes 3
    python3 -m tools.stage_events simulate --scenario unknown

Nothing here switches a light, sounds an alarm, moves a camera or touches the broadcast.
"""
from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from tools.stage_occupancy.policy import (OCCUPANCY_UNKNOWN, OCCUPIED, STAGE_ENTERED, STAGE_LEFT, UNKNOWN, VACANT,
                                          Authority, OccupancyEvent)

from . import actuators as A
from . import director as D

SCENARIOS = ("overtime", "leaves", "unconfirmed", "unknown", "extended")


def simulate(scenario: str = "overtime", minutes: float = 5.0) -> List[str]:
    clock = {"t": 0.0}
    rec = A.Recorder(lambda: clock["t"])
    router = A.FakeRouter(rec, verifies=scenario != "unconfirmed")
    d = D.StageDirector(light=A.FakeLight(rec), alarm=A.FakeAlarm(rec),
                        presets=A.FakePresets(rec, standby=17, stage=16), router=router,
                        authority=lambda now: Authority("public_stage", True, True),
                        mono=lambda: clock["t"], wall=lambda: 1_800_000_000.0 + clock["t"])
    d.bus.subscribe(lambda e: rec.add("stage", e))      # one ordered record of decisions and device calls
    seq = [0]

    def at(t: float) -> None:
        clock["t"] = t
        d.step(t)

    def occ(kind: str, state: str) -> None:
        d.on_occupancy(OccupancyEvent(kind, clock["t"], state, d.occupancy, "simulated"))

    def cmd(op: str, **args) -> None:
        seq[0] += 1
        d.command(op, principal="host", seq=seq[0], issued_at=1_800_000_000.0 + clock["t"], **args)

    occ(STAGE_LEFT, VACANT)
    cmd("authorize", minutes=minutes, ref="demo")
    at(5.0)
    occ(STAGE_ENTERED, OCCUPIED)
    exp = 5.0 + minutes * 60
    if scenario == "extended":
        at(exp - 30)
        cmd("extend", minutes=1)
        exp += 60
    at(exp)
    if scenario == "leaves":
        at(exp + 30)
        occ(STAGE_LEFT, VACANT)
    elif scenario == "unknown":
        at(exp + 10)
        occ(OCCUPANCY_UNKNOWN, UNKNOWN)
    t = exp
    while t < exp + 70:
        t += 1.0
        at(t)
    if scenario == "unconfirmed":
        router.verifies = True
        at(t + 1)
    if scenario == "unknown":
        occ(STAGE_ENTERED, OCCUPIED)
    at(clock["t"] + 6)
    occ(STAGE_LEFT, VACANT)

    lines = []
    for when, what, detail in rec.events:
        if isinstance(detail, D.StageEvent):
            e = detail
            if e.kind == "display" and e.get("cue") == "timer" and e.get("remaining_s") != int(minutes * 60):
                continue                     # the countdown ticks every second: show only its start
            info = ", ".join(f"{k}={v}" for k, v in e.detail if k != "message" and v is not None)
            lines.append(f"{when:8.1f}s  stage   {e.kind}" + (f"  [{info}]" if info else ""))
        else:
            lines.append(f"{when:8.1f}s  device  {what}" + (f" ({detail})" if detail is not None else ""))
    return lines


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.stage_events")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("simulate", help="print a scripted set with fake devices")
    s.add_argument("--scenario", choices=SCENARIOS, default="overtime")
    s.add_argument("--minutes", type=float, default=5.0)
    args = ap.parse_args(argv)
    print(f"Scenario {args.scenario}, {args.minutes:g}-minute set (fake devices; nothing physical happens)")
    for line in simulate(args.scenario, args.minutes):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
