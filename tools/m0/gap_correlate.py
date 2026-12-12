#!/usr/bin/env python3
"""Line up the deployed stream's own records around caption gaps (read-only; no caption text).

The deployed code (``ab97b31``) feeds live captions only while the performer counts as *framed*, the stage
microphone passes its provenance check, the view is the stage and ASR is authorized. The same framed flag
sets the broadcast microphone's gate (``gate_mic_offstage``, default on, offstage level 0.0). In that code
"framed" is not "on the stage": it is the tracker state ``tracking`` or ``holding``, **or** a digital zoom
above 1.15x, **or** the optical zoom beyond its wide position. A caption gap can therefore come from the
framed test, the microphone check, a mode or view change, the caption engine, or quiet. This tool does not
decide that on one signal. For each gap it lines up:

* the framed flag at each integrity sample, read from ``asr_lag_ms``: the deployed code writes 0 exactly
  when the flag is off, and the time since the caption text last changed (capped at 2500 ms) when it is on
  (valid once the night's first caption exists; this is a reading of ab97b31's code, not a general rule);
* tracker states from the journal (``Stage Director state: <state>, action: <action>, candidates: <n>``);
* framed intervals from ``sets.jsonl`` (logged when a set closes: 25 s grace, 15 s minimum, so not
  instantaneous);
* signal-integrity samples (every 15 s, faster on faults): microphone verified or fail-closed, the
  pre-gate sound level at the camera microphone against its noise floor, stall counters;
* view, authority, director and microphone/camera lines from the journal, and owner commands from the audit;
* caption timing (start, end, word count; never the words).

What these records cannot show, and every verdict says so:

* **physical stage occupancy**: nothing in them records whether anyone stood on the stage;
* **speech**: the level is sound at the camera microphone (the performer, the audience, the room), not
  recognised speech;
* **the gate's actual level**: it is inferred from the code and the default configuration, not recorded;
* **what reached Twitch**.

It reads a capture folder made by ``p1_broadcast_capture.py`` (its ``shareable`` folder), so it runs the
same on the Jetson or on a copy:

    python3 gap_correlate.py ~/box2-p1-evidence-<UTC>/shareable --date 2026-12-11 \\
        --gap 21:10:24-21:17:02 --gap 21:48:19-21:49:25 --gap 22:19:32-22:20:16

Each verdict says what the records are *consistent with*. The NVR recording (was the performer on the stage
and speaking?) and the Twitch VOD (was the stage microphone audible?) remain the reference checks.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.dont_write_bytecode = True

TZ = "America/New_York"
LEAD_S = 90.0      # look this far before a gap: what changed just before the captions stopped
TAIL_S = 30.0
SPEECH_OVER_FLOOR_DB = 8.0   # a pre-gate level this far above the noise floor counts as sound present
SPEECH_MIN_DBFS = -60.0
ASR_LAG_CAP_MS = 2500.0      # the deployed code caps asr_lag_ms here: framed, caption text unchanged >= 2.5 s
NOT_RECORDED = ("physical stage occupancy (no record shows whether anyone stood on the stage)",
                "the microphone gate's actual level (inferred from code and the default configuration)",
                "whether the sound was the performer speaking (the level is sound at the camera microphone)",
                "what reached Twitch")
LIMITS_NOTE = ("Not recorded: " + "; ".join(NOT_RECORDED) + ". Check the NVR recording (on the stage and "
               "speaking?) and the Twitch VOD (stage microphone audible?).")
MIC_VERIFIED_SILENT_DBFS = -89.0  # -90 is the code's value when no microphone audio was taken at all

STATE_RE = re.compile(r"Stage Director state: (?P<state>[a-z_]+), action: (?P<action>[a-z_]+), "
                      r"candidates: (?P<n>\d+)")
TS_RE = re.compile(r"^(?P<dt>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:[.,]\d+)?(?P<tz>Z|[+-]\d\d:?\d\d)?\s")
CLASSES = (
    ("tracking", ("Stage Director state:",)),
    ("set", ("onstage session started", "onstage set")),
    ("director", ("Stage Director: armed", "Stage Director: disarmed", "ARM FAILED", "subject selection")),
    ("view", ("view transition",)),
    ("authority", ("Authority:",)),
    ("microphone", ("FAIL-CLOSED", "STAGE_MIC", "mic reader warning", "Stage mic")),
    ("camera", ("Camera connection", "no new video", "restarting", "reconnect", "token renewal")),
    ("capture", ("capture:",)),
)


def _zone():
    from zoneinfo import ZoneInfo
    return ZoneInfo(TZ)


def parse_journal_ts(line: str) -> Optional[float]:
    m = TS_RE.match(line)
    if not m:
        return None
    base = datetime.strptime(m.group("dt"), "%Y-%m-%dT%H:%M:%S")
    tz = m.group("tz")
    if not tz:
        return base.replace(tzinfo=_zone()).timestamp()
    if tz == "Z":
        return base.replace(tzinfo=timezone.utc).timestamp()
    sign = -1 if tz[0] == "-" else 1
    digits = tz[1:].replace(":", "")
    off = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return base.replace(tzinfo=timezone(sign * off)).timestamp()


def classify(line: str) -> Optional[str]:
    for name, needles in CLASSES:
        if any(n in line for n in needles):
            return name
    return None


def journal_events(text: str) -> List[Dict[str, Any]]:
    out = []
    for line in text.splitlines():
        kind = classify(line)
        ts = parse_journal_ts(line) if kind else None
        if ts is None:
            continue
        ev: Dict[str, Any] = {"t": ts, "kind": kind}
        m = STATE_RE.search(line)
        if m:
            ev.update(state=m.group("state"), action=m.group("action"), candidates=int(m.group("n")))
        else:
            # keep only the message part, shortened; the capture has already redacted it
            msg = line.split(": ", 1)[1] if ": " in line else line
            ev["msg"] = msg.strip()[:160]
        out.append(ev)
    out.sort(key=lambda e: e["t"])
    return out


def parse_gap(text: str, day: date) -> Tuple[float, float]:
    a, b = text.split("-", 1)

    def at(hms: str, d: date) -> datetime:
        parts = [int(x) for x in hms.strip().split(":")]
        while len(parts) < 3:
            parts.append(0)
        return datetime.combine(d, dtime(parts[0], parts[1], parts[2]), tzinfo=_zone())
    start = at(a, day)
    if start.hour < 12:            # a show runs 21:00-02:00: an early-morning time is the next day
        start = at(a, day + timedelta(days=1))
    end = at(b, start.date())
    if end <= start:
        end = at(b, start.date() + timedelta(days=1))
    return start.timestamp(), end.timestamp()


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            v = json.loads(line)
        except ValueError:
            continue
        if isinstance(v, dict):
            out.append(v)
    return out


def load_folder(share: Path) -> Dict[str, Any]:
    sets_path = share / "sets_window.json"
    sets = json.loads(sets_path.read_text()) if sets_path.exists() else []
    journal = (share / "journal.txt").read_text(errors="replace") if (share / "journal.txt").exists() else ""
    return {
        "journal": journal_events(journal),
        "integrity": _load_jsonl(share / "integrity_window.jsonl"),
        "sets": [s for s in sets if isinstance(s, dict)],
        "audit": _load_jsonl(share / "audit_window.jsonl"),
        "captions": _load_jsonl(share / "caption_timing_window.jsonl"),
        "have": {name: (share / name).exists() for name in (
            "journal.txt", "integrity_window.jsonl", "sets_window.json", "audit_window.jsonl",
            "caption_timing_window.jsonl")},
    }


def _ts(e: Dict[str, Any]) -> Optional[float]:
    for k in ("timestamp_epoch", "epoch", "ts", "start_epoch"):
        if isinstance(e.get(k), (int, float)):
            return float(e[k])
    if isinstance(e.get("ts_utc"), str):
        try:
            return datetime.fromisoformat(e["ts_utc"].replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _hms(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, _zone()).strftime("%H:%M:%S")


def correlate(data: Dict[str, Any], start: float, end: float) -> Dict[str, Any]:
    dur = end - start
    lo, hi = start - LEAD_S, end + TAIL_S
    caps = sorted((c for c in data["captions"] if isinstance(c.get("start_epoch"), (int, float))),
                  key=lambda c: c["start_epoch"])
    inside = [c for c in caps if _overlap(c["start_epoch"], c.get("end_epoch", c["start_epoch"]), start, end) > 0]
    before = [c for c in caps if c.get("end_epoch", c["start_epoch"]) <= start]
    after = [c for c in caps if c["start_epoch"] >= end]

    framed_s = sum(_overlap(float(s["start_epoch"]), float(s["end_epoch"]), start, end)
                   for s in data["sets"] if isinstance(s.get("start_epoch"), (int, float))
                   and isinstance(s.get("end_epoch"), (int, float)))
    tracking = [e for e in data["journal"] if e["kind"] == "tracking"]
    state_at_start = next((e for e in reversed(tracking) if e["t"] <= start), None)
    states_in = [e for e in tracking if start < e["t"] <= end]
    seen_states = sorted({e["state"] for e in ([state_at_start] if state_at_start else []) + states_in})
    max_candidates = max([e["candidates"] for e in ([state_at_start] if state_at_start else []) + states_in],
                         default=None)

    samples = sorted((s for s in data["integrity"] if _ts(s) is not None and start <= _ts(s) <= end), key=_ts)
    mic_bad = [s for s in samples if s.get("mic_verified") is False or s.get("mic_fail_closed_active") is True]
    first_caption = caps[0]["start_epoch"] if caps else None
    sound, levels, timeline = [], [], []
    flag_on, flag_off, stale = [], [], []
    for s in samples:
        lvl, floor, lag = s.get("speech_rms_dbfs"), s.get("noise_floor_dbfs"), s.get("asr_lag_ms")
        flag = framed_flag(s, first_caption)
        if flag is True:
            flag_on.append(s)
            if isinstance(lag, (int, float)) and lag >= ASR_LAG_CAP_MS:
                stale.append(s)
        elif flag is False:
            flag_off.append(s)
        heard = False
        if isinstance(lvl, (int, float)):
            levels.append(float(lvl))
            heard = (s.get("mic_verified") is not False and lvl > SPEECH_MIN_DBFS
                     and (not isinstance(floor, (int, float)) or lvl >= floor + SPEECH_OVER_FLOOR_DB))
            if heard:
                sound.append(s)
        timeline.append({"at": _hms(_ts(s)), "framed_flag": flag, "level_dbfs": lvl, "floor_dbfs": floor,
                         "sound": heard, "asr_lag_ms": lag, "mic_verified": s.get("mic_verified"),
                         "status": s.get("status_code")})
    codes: Dict[str, int] = {}
    for s in samples:
        codes[str(s.get("status_code"))] = codes.get(str(s.get("status_code")), 0) + 1

    def counter_delta(key: str) -> Optional[int]:
        vals = [s.get(key) for s in samples if isinstance(s.get(key), (int, float))]
        return int(vals[-1] - vals[0]) if len(vals) >= 2 else None

    context = [e for e in data["journal"] if lo <= e["t"] <= hi and e["kind"] != "tracking"]
    audit = [a for a in data["audit"] if _ts(a) is not None and lo <= _ts(a) <= hi]
    view_changes = [e for e in context if e["kind"] in ("view", "authority", "director")]
    lost_s = tracker_time_in(tracking, start, end, ("lost", "acquiring", "searching", "ambiguous"))

    findings: List[str] = []
    against: List[str] = []
    known = len(flag_on) + len(flag_off)
    framed_share = framed_s / dur if dur > 0 and data["sets"] else None
    if known:
        off_share = len(flag_off) / known
    elif framed_share is not None:
        off_share = 1.0 - framed_share
    elif seen_states:
        off_share = 0.0 if {"tracking", "holding"} & set(seen_states) else 1.0
    else:
        off_share = None
    if view_changes:
        cause = "view_change"
        verdict = "a mode, view or director change"
        findings.append(f"{len(view_changes)} view/authority/director line(s) within {LEAD_S:.0f} s before or "
                        "during the gap")
    elif mic_bad:
        cause = "mic_fail_closed"
        verdict = "the microphone check failing closed (broadcast microphone and captions both cut)"
        findings.append(f"{len(mic_bad)} of {len(samples)} integrity samples with the microphone not verified")
    elif not samples:
        cause = "insufficient"
        verdict = "insufficient evidence (no integrity samples in the gap)"
    elif off_share is None:
        cause = "insufficient"
        verdict = "insufficient evidence (no framing record in the gap)"
    elif off_share >= 0.75:
        cause = "not_framed_with_sound" if sound else "not_framed_quiet"
        verdict = ("not framed by the deployed test: by the code, no captions were fed and the broadcast "
                   "microphone went to its offstage level"
                   + ("; sound reached the camera microphone, but whether it was the performer on the stage is "
                      "not recorded" if sound else "; no sound above the floor in the samples"))
    elif off_share > 0.25:
        cause = "framing_intermittent"
        verdict = ("framing intermittent: the framed flag was off in part of the gap, so captions and the "
                   "broadcast microphone were cut in part of it"
                   + ("; sound reached the camera microphone" if sound else "")
                   + (f"; while framed, the caption text did not change for 2.5 s or more in {len(stale)} of "
                      f"{len(flag_on)} samples, so the caption engine also produced no text" if stale else ""))
    elif sound and stale:
        cause = "framed_captions_stalled"
        verdict = ("framed, microphone verified and sound present, but the caption text did not change for "
                   "2.5 s or more: the caption engine produced no text (the sound may not be recognisable "
                   "speech, such as laughter, shouting or music, or the engine fell behind)")
    elif sound:
        cause = "framed_sound_no_captions"
        verdict = "framed, microphone verified and sound present, but no captions finalized"
    else:
        cause = "framed_quiet"
        verdict = "quiet: framed and microphone verified, no sound above the noise floor in the samples"
    if known:
        findings.append(f"framed flag (asr_lag_ms) off in {len(flag_off)} of {known} samples, on in {len(flag_on)}"
                        + (f"; caption text unchanged for 2.5 s or more in {len(stale)} of the on samples"
                           if stale else ""))
    if sound:
        findings.append(f"sound above the camera microphone's noise floor in {len(sound)} of {len(samples)} "
                        "samples (not identified as speech)")
    if framed_share is not None:
        (findings if off_share is not None and off_share >= 0.5 else against).append(
            f"sets.jsonl counts {framed_s:.0f} of {dur:.0f} s ({framed_share:.0%}) inside a set "
            "(25 s grace, 15 s minimum: not instantaneous)")
    if lost_s:
        findings.append(f"tracker lost, acquiring or ambiguous for {lost_s:.0f} s of the gap (a zoomed-in shot "
                        "still counts as framed, so this alone does not decide the flag)")
    if "ambiguous" in seen_states:
        findings.append("tracker AMBIGUOUS (two or more faces): the deployed code waits for "
                        "`box2-stream select ...` and never auto-picks")
    if max_candidates is not None and max_candidates >= 2:
        findings.append(f"up to {max_candidates} face candidates on stage in the logged tracker states")
    if inside:
        against.append(f"{len(inside)} caption line(s) inside the gap")
    if len(samples) < max(2, int(dur // 15) - 1):
        against.append(f"only {len(samples)} integrity samples for {dur:.0f} s (expected about {int(dur // 15)})")
    return {
        "gap": f"{_hms(start)} to {_hms(end)}", "duration_s": round(dur, 1), "verdict": verdict, "cause": cause,
        "supports": findings, "weakens": against, "not_recorded": list(NOT_RECORDED),
        "captions": {"inside": len(inside), "last_before": _hms(before[-1]["end_epoch"]) if before else None,
                     "first_after": _hms(after[0]["start_epoch"]) if after else None},
        "framed_s": round(framed_s, 1) if data["sets"] else None,
        "framed_flag": {"on": len(flag_on), "off": len(flag_off), "unknown": len(samples) - known,
                        "caption_text_stale": len(stale)},
        "tracker": {"at_start": None if not state_at_start else
                    dict({k: state_at_start[k] for k in ("state", "action", "candidates")}, since=_hms(state_at_start["t"])),
                    "changes": [{"at": _hms(e["t"]), "state": e["state"], "action": e["action"],
                                 "candidates": e["candidates"]} for e in states_in],
                    "states_seen": seen_states, "max_candidates": max_candidates,
                    "lost_or_acquiring_s": round(lost_s, 1)},
        "integrity": {"samples": len(samples), "status_codes": codes, "mic_not_verified": len(mic_bad),
                      "sound_samples": len(sound),
                      "level_dbfs_median": round(median(levels), 1) if levels else None,
                      "level_dbfs_max": round(max(levels), 1) if levels else None,
                      "asr_lag_ms_max": max([s.get("asr_lag_ms") for s in samples
                                             if isinstance(s.get("asr_lag_ms"), (int, float))], default=None),
                      "mic_interruptions_delta": counter_delta("mic_interruption_count"),
                      "video_stalls_delta": counter_delta("video_stall_count")},
        "timeline": timeline,
        "context": [{"at": _hms(e["t"]), "kind": e["kind"], "msg": e.get("msg", "")} for e in context],
        "audit": [{"at": _hms(_ts(a)), **{k: a.get(k) for k in ("event", "command", "mode", "reason", "view")
                                          if a.get(k) is not None}} for a in audit],
    }


def framed_flag(sample: Dict[str, Any], first_caption: Optional[float]) -> Optional[bool]:
    """ab97b31 writes ``asr_lag_ms`` as 0 when the framed flag is off, else the time since the caption text last
    changed (capped at 2500). Before the night's first caption both read 0, so the flag is unknown there."""
    lag, ts = sample.get("asr_lag_ms"), _ts(sample)
    if not isinstance(lag, (int, float)) or ts is None or first_caption is None or ts < first_caption:
        return None
    return lag > 0


def tracker_time_in(tracking: List[Dict[str, Any]], start: float, end: float, states: Sequence[str]) -> float:
    """Seconds of [start, end] spent in the given tracker states, from the logged state changes."""
    total, cur_state, cur_t = 0.0, None, start
    for e in tracking:
        if e["t"] <= start:
            cur_state = e["state"]
            continue
        if e["t"] >= end:
            break
        if cur_state in states:
            total += e["t"] - cur_t
        cur_state, cur_t = e["state"], e["t"]
    if cur_state in states:
        total += end - cur_t
    return total


def render(results: Sequence[Dict[str, Any]], have: Dict[str, bool]) -> str:
    lines = ["# Caption gaps: what the deployed stream's own records show", "",
             "Read-only. No caption text is used: only caption start and end times.", "",
             "\"Framed\" is the deployed code's test (tracker tracking or holding, or a zoomed-in shot), not "
             "presence on the stage. The level is sound at the camera microphone before the gate, not "
             "recognised speech.", "",
             "Sources present: " + ", ".join(f"{k} {'yes' if v else 'NO'}" for k, v in have.items()), ""]
    for r in results:
        lines += [f"## {r['gap']} ({r['duration_s']:.0f} s)", "",
                  f"**Consistent with:** {r['verdict']}.", "", f"*{LIMITS_NOTE}*", ""]
        for s in r["supports"]:
            lines.append(f"- supports: {s}")
        for s in r["weakens"]:
            lines.append(f"- weakens or limits: {s}")
        c, t, i, ff = r["captions"], r["tracker"], r["integrity"], r["framed_flag"]
        lines += ["", f"- Captions: {c['inside']} inside; last before {c['last_before']}; first after {c['first_after']}",
                  f"- Framed flag at the samples (from asr_lag_ms): on {ff['on']}, off {ff['off']}, unknown "
                  f"{ff['unknown']}; caption text unchanged 2.5 s or more in {ff['caption_text_stale']}",
                  f"- Tracker at the start: {t['at_start']}; changes in the gap: {len(t['changes'])}; "
                  f"states seen: {', '.join(t['states_seen']) or 'none logged'}; lost, acquiring or ambiguous "
                  f"{t['lost_or_acquiring_s']} s; max candidates: {t['max_candidates']}",
                  f"- Integrity: {i['samples']} samples {i['status_codes']}; microphone not verified in "
                  f"{i['mic_not_verified']}; sound above the floor in {i['sound_samples']}; pre-gate level median "
                  f"{i['level_dbfs_median']} "
                  f"max {i['level_dbfs_max']} dBFS; ASR lag max {i['asr_lag_ms_max']} ms; microphone interruptions "
                  f"+{i['mic_interruptions_delta']}; video stalls +{i['video_stalls_delta']}"]
        for x in r["timeline"][:40]:
            flag = {True: "framed", False: "NOT framed", None: "framing unknown"}[x["framed_flag"]]
            lines.append(f"  - {x['at']} sample: {flag}; level {x['level_dbfs']} dBFS, floor {x['floor_dbfs']}"
                         f"{' (sound)' if x['sound'] else ''}; asr_lag {x['asr_lag_ms']} ms; {x['status']}")
        for e in t["changes"][:20]:
            lines.append(f"  - {e['at']} tracker {e['state']} / {e['action']} / {e['candidates']} candidate(s)")
        for e in r["context"][:20]:
            lines.append(f"  - {e['at']} {e['kind']}: {e['msg']}")
        for a in r["audit"][:20]:
            lines.append(f"  - {a['at']} audit: {json.dumps({k: v for k, v in a.items() if k != 'at'})}")
        lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Correlate caption gaps with tracking, framing, microphone and "
                                             "caption records (read-only)")
    ap.add_argument("folder", help="the capture's shareable folder")
    ap.add_argument("--date", required=True, help="local date the show started (YYYY-MM-DD)")
    ap.add_argument("--gap", action="append", required=True, help="HH:MM:SS-HH:MM:SS local time; repeat")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    share = Path(args.folder).expanduser()
    if (share / "shareable").is_dir():
        share = share / "shareable"
    if not share.is_dir():
        print(f"not a folder: {share}")
        return 2
    day = datetime.strptime(args.date, "%Y-%m-%d").date()
    data = load_folder(share)
    results = [correlate(data, *parse_gap(g, day)) for g in args.gap]
    print(json.dumps(results, indent=1) if args.json else render(results, data["have"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
