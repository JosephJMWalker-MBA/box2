"""Replay evidence through the occupancy gate, offline.

Two inputs:

1. **An evidence file** (JSON lines), synthetic or exported from a rehearsal::

       {"t": 12.0, "obs": {"view": "stage-wide", "persons": [[x, y, w, h, conf], ...], "transition": false}}
       {"t": 12.0, "authority": {"mode": "public_stage", "room_audio": true, "provenance": true}}
       {"t": 12.1, "speech_dbfs": -22.5}
       {"t": 12.0, "present": true}        # optional ground truth (from the NVR review), for scoring only

2. **The sanitized Dec 11 records** (``tools/m0/tests/fixtures/dec11_caption_gaps_sanitized.json``) with a
   presence timeline the owner supplies from the NVR recording. Physical presence was **not recorded** by
   Box 2 that night, and no body detector ran, so this is a model: body observations are synthesised at 5 Hz
   while the owner says someone was on the stage, and removed where the miss model says the detector missed.
   ``--miss face`` assumes the body detector failed whenever the deployed face tracker lost the face (a
   pessimistic bound); ``--miss face+holding`` also during its holding periods; ``--miss none`` assumes it
   never missed. The result shows what the gate *would* do under that assumption, not what happened.

Scoring (when ground truth is known): seconds and episodes the microphone was closed while someone was on the
stage, seconds it was eligible while nobody was, and pre-gate sound samples that fell into closed time.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from tools.stage_occupancy.policy import (Authority, FloorCalibration, Observation, OccupancyConfig, OccupancyPolicy,
                                          PersonBox)

from .gate import EventBus, OccupancyGate

TZ = ZoneInfo("America/New_York")
STEP_S = 0.2
DEC11_VIEW = "model-view"
DEC11_FLOOR = FloorCalibration(DEC11_VIEW, ((0.05, 0.55), (0.95, 0.55), (0.95, 0.98), (0.05, 0.98)))
ON_STAGE = PersonBox(0.42, 0.30, 0.16, 0.60, 0.9)            # footpoint (0.50, 0.90): inside the model floor
MISS_STATES = {"face": {"lost", "acquiring", "searching", "ambiguous"},
               "face+holding": {"lost", "acquiring", "searching", "ambiguous", "holding"},
               "none": set()}


@dataclass
class Report:
    start: float
    end: float
    closed: List[Tuple[float, float, str]] = field(default_factory=list)     # (from, to, reason)
    events: List[Dict[str, Any]] = field(default_factory=list)
    alarms: int = 0
    present_closed_s: float = 0.0
    present_closed_episodes: int = 0
    absent_open_s: float = 0.0
    sound_samples: int = 0
    sound_closed: int = 0
    longest_present_closed_s: float = 0.0

    def lines(self, fmt=lambda t: f"{t:.1f}") -> List[str]:
        out = [f"replayed {fmt(self.start)} to {fmt(self.end)} ({self.end - self.start:.0f} s)",
               f"microphone closed while someone was on the stage: {self.present_closed_s:.1f} s in "
               f"{self.present_closed_episodes} episode(s), longest {self.longest_present_closed_s:.1f} s",
               f"microphone eligible while nobody was on the stage: {self.absent_open_s:.1f} s",
               f"pre-gate sound samples: {self.sound_samples}, of which {self.sound_closed} fell in closed time",
               f"speech-while-not-occupied alarms: {self.alarms}"]
        for e in self.events[:40]:
            out.append(f"  {fmt(e['t'])}  {e['kind']:<18} {e['reason']}")
        if len(self.events) > 40:
            out.append(f"  ... {len(self.events) - 40} more events")
        return out


def run(lines: Iterable[Dict[str, Any]], calibrations: Sequence[FloorCalibration],
        config: Optional[OccupancyConfig] = None, step_s: float = STEP_S) -> Report:
    rows = sorted((r for r in lines if isinstance(r, dict) and isinstance(r.get("t"), (int, float))),
                  key=lambda r: (r["t"], 0 if "authority" in r else 1))
    if not rows:
        raise ValueError("no evidence rows")
    auth = {"a": Authority("unknown", False, False)}
    present: Dict[str, Optional[bool]] = {"p": None}
    policy = OccupancyPolicy(calibrations, config)
    bus = EventBus()
    gate = OccupancyGate(policy, lambda now: auth["a"], bus)
    rep = Report(rows[0]["t"], rows[-1]["t"])
    bus.subscribe(lambda e: rep.events.append({"t": e.t, "kind": e.kind, "reason": getattr(e, "reason", "")})
                  if hasattr(e, "reason") else None)
    t0 = rows[0]["t"]
    k = 0
    t = t0
    i = 0
    clock = {"t": t0}

    def at(x: float) -> float:                     # polls in time order, whatever the rounding of the input
        clock["t"] = max(clock["t"], x)
        return clock["t"]

    closed_since: Optional[Tuple[float, str]] = None
    episode_open = False
    episode_len = 0.0
    while t <= rep.end + 1e-9:
        while i < len(rows) and rows[i]["t"] <= t + 1e-9:
            r = rows[i]
            if "authority" in r:
                a = r["authority"]
                auth["a"] = Authority(str(a.get("mode", "unknown")), bool(a.get("room_audio")), bool(a.get("provenance")))
            if "present" in r:
                present["p"] = bool(r["present"])
            if "obs" in r:
                o = r["obs"]
                persons = tuple(PersonBox(*map(float, p[:4]), float(p[4]) if len(p) > 4 else 1.0)
                                for p in o.get("persons") or [])
                gate.observe(Observation(float(r["t"]), o.get("view"), persons, bool(o.get("transition"))))
            if "speech_dbfs" in r:
                rep.sound_samples += 1
                if not gate.decide(at(float(r["t"]))).eligible:
                    rep.sound_closed += 1
                if gate.note_speech(at(float(r["t"])), float(r["speech_dbfs"])):
                    rep.alarms += 1
            i += 1
        d = gate.decide(at(t))
        if not d.eligible and closed_since is None:
            closed_since = (t, d.reason)
        elif d.eligible and closed_since is not None:
            rep.closed.append((closed_since[0], t, closed_since[1]))
            closed_since = None
        if present["p"] is True and not d.eligible:
            rep.present_closed_s += step_s
            episode_len += step_s
            if not episode_open:
                rep.present_closed_episodes += 1
                episode_open = True
            rep.longest_present_closed_s = max(rep.longest_present_closed_s, episode_len)
        else:
            episode_open, episode_len = False, 0.0
        if present["p"] is False and d.eligible:
            rep.absent_open_s += step_s
        k += 1
        t = t0 + k * step_s
    if closed_since is not None:
        rep.closed.append((closed_since[0], rep.end, closed_since[1]))
    rep.present_closed_s = round(rep.present_closed_s, 1)
    rep.absent_open_s = round(rep.absent_open_s, 1)
    rep.longest_present_closed_s = round(rep.longest_present_closed_s, 1)
    return rep


# ------------------------------------------------------------------------------------------- Dec 11 model
def parse_presence(text: str, night: datetime) -> List[Tuple[float, float]]:
    """``"21:03-21:48, 21:49:25-22:27:52"`` on the show night (times before noon are after midnight)."""
    out = []
    for part in [p.strip() for p in text.split(",") if p.strip()]:
        a, _, b = part.partition("-")
        pair = []
        for s in (a, b):
            fmt = "%H:%M:%S" if s.count(":") == 2 else "%H:%M"
            tm = datetime.strptime(s.strip(), fmt).time()
            d = night.date() + (timedelta(days=1) if tm.hour < 12 else timedelta())
            pair.append(datetime.combine(d, tm, TZ).timestamp())
        if pair[1] <= pair[0]:
            raise ValueError(f"{part}: the end is not after the start")
        out.append((pair[0], pair[1]))
    if not out:
        raise ValueError("give the presence times from the NVR review")
    return out


def dec11_lines(fixture: Dict[str, Any], presence: Sequence[Tuple[float, float]], miss: str = "face",
                hz: float = 5.0) -> List[Dict[str, Any]]:
    from tools.m0 import gap_correlate as G
    if miss not in MISS_STATES:
        raise ValueError(f"miss is one of {', '.join(MISS_STATES)}")
    journal = G.journal_events("\n".join(fixture["journal"])) if fixture["journal"] and isinstance(
        fixture["journal"][0], str) else list(fixture["journal"])
    tracking = [e for e in journal if e["kind"] == "tracking"]
    authority = [e for e in journal if e["kind"] == "authority"]
    t0 = min([p[0] for p in presence] + [tracking[0]["t"]]) - 30
    t1 = max([p[1] for p in presence] + [tracking[-1]["t"]]) + 30
    rows: List[Dict[str, Any]] = []
    public_from = next((e["t"] for e in authority if "public_stage" in e.get("msg", "").split("->")[-1]), t0)
    rows.append({"t": t0, "authority": {"mode": "public_stage" if t0 >= public_from else "standby",
                                        "room_audio": t0 >= public_from, "provenance": True}})
    if public_from > t0:
        rows.append({"t": public_from, "authority": {"mode": "public_stage", "room_audio": True, "provenance": True}})
    for s in fixture.get("integrity", []):
        ts = s.get("timestamp_epoch")
        if isinstance(ts, (int, float)) and t0 <= ts <= t1:
            if s.get("mic_verified") is False or s.get("mic_fail_closed_active"):
                rows.append({"t": ts, "authority": {"mode": "public_stage", "room_audio": True, "provenance": False}})
            lvl, floor = s.get("speech_rms_dbfs"), s.get("noise_floor_dbfs")
            if isinstance(lvl, (int, float)) and lvl > -45 and (not isinstance(floor, (int, float)) or lvl >= floor + 10):
                rows.append({"t": ts, "speech_dbfs": float(lvl)})
    k = 0
    state = None
    step = 1.0 / hz
    t = t0
    was_present = None
    while t <= t1:
        while k < len(tracking) and tracking[k]["t"] <= t:
            state = tracking[k].get("state")
            k += 1
        here = any(a <= t < b for a, b in presence)
        if here != was_present:
            rows.append({"t": t, "present": here})
            was_present = here
        missed = state in MISS_STATES[miss]
        persons = [[ON_STAGE.x, ON_STAGE.y, ON_STAGE.w, ON_STAGE.h, ON_STAGE.confidence]] if here and not missed else []
        rows.append({"t": round(t, 3), "obs": {"view": DEC11_VIEW, "persons": persons}})
        t += step
    return rows


def gap_lines(rep: Report, gaps: Sequence[Tuple[float, float]]) -> List[str]:
    out = []
    for g0, g1 in gaps:
        closed = sum(max(0.0, min(b, g1) - max(a, g0)) for a, b, _ in rep.closed)
        label = f"{datetime.fromtimestamp(g0, TZ):%H:%M:%S}-{datetime.fromtimestamp(g1, TZ):%H:%M:%S}"
        out.append(f"caption gap {label}: the occupancy gate would be closed for {closed:.0f} of {g1 - g0:.0f} s")
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.occupancy_integration.replay",
                                 description="Replay evidence through the occupancy gate (offline)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("file")
    f.add_argument("evidence")
    f.add_argument("--calibration", required=True)
    d = sub.add_parser("dec11", help="model the Dec 11 night from the sanitized records and an owner timeline")
    d.add_argument("--fixture", default="tools/m0/tests/fixtures/dec11_caption_gaps_sanitized.json")
    d.add_argument("--presence", required=True, help='from the NVR review, e.g. "21:03-21:48,21:49-22:28"')
    d.add_argument("--miss", default="face", choices=sorted(MISS_STATES))
    a = ap.parse_args(argv)
    try:
        if a.cmd == "file":
            from .calibration import load
            rows = [json.loads(x) for x in Path(a.evidence).read_text().splitlines() if x.strip()]
            for ln in run(rows, load(Path(a.calibration))).lines():
                print(ln)
            return 0
        fx = json.loads(Path(a.fixture).read_text())
        night = datetime(2026, 12, 11, 20, 0, tzinfo=TZ)
        presence = parse_presence(a.presence, night)
        rep = run(dec11_lines(fx, presence, a.miss), [DEC11_FLOOR])
        fmt = lambda t: f"{datetime.fromtimestamp(t, TZ):%H:%M:%S}"
        print(f"MODEL, not a measurement: body evidence synthesised while the owner says someone was on the stage; "
              f"detector misses: {a.miss}")
        for ln in rep.lines(fmt):
            print(ln)
        gaps = [tuple(parse_presence(g, night)[0]) for g in fx.get("gaps", [])]
        for ln in gap_lines(rep, gaps):
            print(ln)
        return 0
    except (OSError, ValueError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
