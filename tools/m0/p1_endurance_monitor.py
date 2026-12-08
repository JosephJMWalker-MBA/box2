#!/usr/bin/env python3
"""P1 endurance test: watch the live broadcast for five hours and judge it against fixed criteria (owner-run).

Read-only. It never starts, stops or restarts a service, moves a camera or writes a BOX 2 file; it reads
``status.json`` every 10 s, the journal, the newest local ring segment every 10 minutes and the board's
temperatures, and writes its own folder ``~/box2-p1-endurance-<UTC>/``.

    nohup python3 p1_endurance_monitor.py --hours 5 > ~/p1-endurance.log 2>&1 &
    python3 p1_endurance_monitor.py report ~/box2-p1-endurance-<UTC>     # judge again from the samples

The result is a list of criteria, each PASS, FAIL or NOT MEASURED (the deployed code before the P1 fix
does not report frame-clock and audio-health counters). It is the device's own view: it cannot see what
Twitch viewers received. The independent checks (a phone off the venue network, the Twitch VOD) are in
``docs/runbooks/BROADCAST_RELIABILITY.md`` and must pass as well before the test counts.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from m0_capture import run_readonly  # noqa: E402
import p1_broadcast_capture as cap  # noqa: E402

# Acceptance thresholds (docs/runbooks/BROADCAST_RELIABILITY.md, section 3).
MIN_SPEED = 0.99             # every 60 s window (600 s before the fix): media s per wall s
MAX_MEDIA_DEFICIT_S = 5.0    # over the whole run: wall seconds minus media seconds
MAX_DROP_FRACTION = 0.001    # microphone chunks discarded (choppy speech), of chunks delivered
MAX_UNDERRUN_FRACTION = 0.001
MAX_AV_OFFSET_DRIFT_MS = 100.0
MAX_REPEAT_FRACTION = 0.05   # repeated frames, of frames rendered (the render loop keeps up)
MAX_TEMP_C = 85.0


def temps() -> Dict[str, float]:
    out = {}
    for z in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
        try:
            out[(z / "type").read_text().strip()] = int((z / "temp").read_text()) / 1000.0
        except (OSError, ValueError):
            pass
    return out


def mem_available_mb() -> Optional[float]:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024.0
    except (OSError, ValueError):
        pass
    return None


def sample(home: Path) -> Dict[str, Any]:
    st = cap.read_json(home / "status.json")
    return {
        "t": round(time.time(), 1), "mono": round(time.monotonic(), 2),
        "state": st.get("state"), "since": st.get("since"), "restarts": st.get("restarts"),
        "mode": st.get("operating_mode"), "view": st.get("view"), "fps": st.get("fps"),
        "out_time": st.get("out_time"), "speed_60s": st.get("speed_60s"),
        "frame_clock": st.get("frame_clock"), "audio_health": st.get("audio_health"),
        "framed": bool(st.get("active_set_start_epoch")), "ptz": st.get("ptz"), "render": st.get("render"),
    }


def judge(samples: List[Dict[str, Any]], journal_events: List[str], ring: List[Dict[str, Any]],
          system: List[Dict[str, Any]], hours: float) -> Dict[str, Any]:
    res: Dict[str, Dict[str, Any]] = {}

    def put(name, ok, value, need):
        res[name] = {"result": "NOT MEASURED" if ok is None else ("PASS" if ok else "FAIL"),
                     "value": value, "required": need}

    live = [s for s in samples if s.get("state") == "live"]
    span_h = (samples[-1]["mono"] - samples[0]["mono"]) / 3600.0 if len(samples) > 1 else 0.0
    put("duration", span_h >= hours * 0.98 if samples else None, round(span_h, 2), f">= {hours} h")
    put("always_live", len(live) == len(samples) if samples else None,
        f"{len(live)}/{len(samples)} samples live", "every sample live")
    sinces = {s.get("since") for s in samples if s.get("since")}
    restarts = {s.get("restarts") for s in samples if s.get("restarts") is not None}
    put("no_restarts", (len(sinces) <= 1 and len(restarts) <= 1) if samples else None,
        {"encoder_starts": len(sinces), "restart_counter_values": sorted(restarts)}, "one encoder run")
    watchdog = [e for e in journal_events if "no new video" in e or "restarting" in e]
    put("no_watchdog", not watchdog, len(watchdog), "0 watchdog restarts")
    tee = [e for e in journal_events if "Slave muxer" in e or "ffmpeg:" in e]
    put("no_encoder_errors", not tee, len(tee), "0 FFmpeg error lines")

    # Speed. status.json is rewritten once a second, so a reading of it can be up to ~1.5 s old: short
    # windows built from it are too coarse. The P1 fix reports speed_60s itself (from every FFmpeg progress
    # line; within about 0.5 % of the true speed in the bench, enough to tell 1.0 from Dec 6's 0.985); before
    # the fix, 10-minute windows of out_time are used instead.
    deficit = 0.0
    for a, b in zip(live, live[1:]):
        wall = b["mono"] - a["mono"]
        sp = cap.speed_between(a, b, wall)
        if sp is not None:
            deficit += wall * (1.0 - sp)
    windows = [float(s["speed_60s"]) for s in live if isinstance(s.get("speed_60s"), (int, float))]
    window_s = 60
    if not windows:
        window_s = 600
        i = 0
        while i < len(live):
            j = i
            while j < len(live) and live[j]["mono"] - live[i]["mono"] < window_s:
                j += 1
            if j >= len(live):
                break
            sp = cap.speed_between(live[i], live[j], live[j]["mono"] - live[i]["mono"])
            if sp is not None:
                windows.append(sp)
            i = j
    put("speed_every_window", (min(windows) >= MIN_SPEED) if windows else None,
        {"min": min(windows) if windows else None, "median": sorted(windows)[len(windows) // 2] if windows else None,
         "windows": len(windows), "window_s": window_s}, f"every {window_s} s window >= {MIN_SPEED}")
    put("media_deficit", (deficit <= MAX_MEDIA_DEFICIT_S) if len(live) > 1 else None, round(deficit, 2),
        f"<= {MAX_MEDIA_DEFICIT_S} s behind real time over the run (resolution about 3 s)")

    # Counters added by the P1 fix (absent before it).
    ah = [s["audio_health"] for s in live if isinstance(s.get("audio_health"), dict)]
    fc = [s["frame_clock"] for s in live if isinstance(s.get("frame_clock"), dict)]
    if len(ah) >= 2:
        first, last = ah[0], ah[-1]
        chunks = max(1.0, (last.get("samples_written", 0) - first.get("samples_written", 0)) / 2400.0)
        drops = last.get("mic_chunks_dropped", 0) - first.get("mic_chunks_dropped", 0)
        under = last.get("mic_underruns", 0) - first.get("mic_underruns", 0)
        resync = last.get("mixer_resyncs", 0) - first.get("mixer_resyncs", 0)
        offs = [a.get("av_writer_offset_ms") for a in ah if isinstance(a.get("av_writer_offset_ms"), (int, float))]
        put("mic_drops", drops / chunks <= MAX_DROP_FRACTION, {"dropped": drops, "chunks": int(chunks)},
            f"<= {MAX_DROP_FRACTION:.1%} of microphone chunks")
        put("mic_underruns", under / chunks <= MAX_UNDERRUN_FRACTION, under, f"<= {MAX_UNDERRUN_FRACTION:.1%}")
        put("mixer_resyncs", resync == 0, resync, "0")
        put("av_offset_drift", (max(offs) - min(offs) <= MAX_AV_OFFSET_DRIFT_MS) if offs else None,
            {"min": min(offs) if offs else None, "max": max(offs) if offs else None},
            f"spread <= {MAX_AV_OFFSET_DRIFT_MS:.0f} ms")
    else:
        for name in ("mic_drops", "mic_underruns", "mixer_resyncs", "av_offset_drift"):
            put(name, None, "not reported by this version", "the P1 fix reports it")
    if len(fc) >= 2:
        first, last = fc[0], fc[-1]
        rendered = max(1, last.get("rendered", 0) - first.get("rendered", 0))
        repeated = last.get("repeated", 0) - first.get("repeated", 0)
        put("frame_clock_resets", last.get("resets", 0) - first.get("resets", 0) == 0,
            last.get("resets", 0) - first.get("resets", 0), "0 schedule resets (no stall over 1 s)")
        put("render_keeps_up", repeated / rendered <= MAX_REPEAT_FRACTION,
            {"repeated": repeated, "rendered": rendered, "worst_render_ms": last.get("worst_render_ms")},
            f"repeats <= {MAX_REPEAT_FRACTION:.0%} of rendered frames")
    else:
        for name in ("frame_clock_resets", "render_keeps_up"):
            put(name, None, "not reported by this version", "the P1 fix reports it")

    drops = [r for r in ring if isinstance(r.get("audio"), dict) and r["audio"].get("dropouts")]
    put("ring_audio_clean", (not drops) if ring else None,
        {"segments_checked": len(ring), "segments_with_dropouts": len(drops)}, "0 dropouts in sampled ring segments")
    hot = max((max(s.get("temps", {}).values(), default=0.0) for s in system), default=None)
    put("temperature", (hot < MAX_TEMP_C) if hot else None, hot, f"< {MAX_TEMP_C} C")
    framed = sum(1 for s in samples if s.get("framed"))
    res["camera_direction_seen"] = {"result": "INFO", "value": f"{framed} samples with a performer framed",
                                    "required": "automated framing keeps working during sets (watch it)"}
    paths = sorted({json.dumps(s["render"], sort_keys=True) for s in samples if isinstance(s.get("render"), dict)})
    res["render_path"] = {"result": "INFO", "value": [json.loads(x) for x in paths] or "not reported by this version",
                          "required": "record it: high-res ingest (4K decode, 1080p at 15 fps) is the heavier load"}
    verdict = "PASS" if all(v["result"] in ("PASS", "INFO") for v in res.values()) else (
        "FAIL" if any(v["result"] == "FAIL" for v in res.values()) else "INCOMPLETE")
    return {"verdict": verdict, "criteria": res,
            "note": "device-side only; also needs the off-network phone checks and the Twitch VOD analysis"}


def run(args) -> int:
    home = Path(args.box2_home).expanduser()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out).expanduser() if args.out else Path.home() / f"box2-p1-endurance-{stamp}"
    out.mkdir(parents=True, exist_ok=False)
    os.chmod(out, 0o700)
    clips = Path(cap.read_json(home / "config.json").get("clip_dir") or "/mnt/ssd/box2-clips").expanduser()
    started = datetime.now(timezone.utc)
    end_mono = time.monotonic() + args.hours * 3600.0
    next_ring = next_sys = 0.0
    with (out / "samples.jsonl").open("a") as fs, (out / "ring.jsonl").open("a") as fr, \
            (out / "system.jsonl").open("a") as fy:
        while time.monotonic() < end_mono:
            fs.write(json.dumps(cap.redact(sample(home))) + "\n")
            fs.flush()
            now = time.monotonic()
            if now >= next_sys:
                fy.write(json.dumps({"t": round(time.time(), 1), "temps": temps(), "mem_available_mb": mem_available_mb(),
                                     "load": Path("/proc/loadavg").read_text().split()[:3]}) + "\n")
                fy.flush()
                next_sys = now + 60.0
            if now >= next_ring and (clips / "ring").is_dir():
                segs = sorted((clips / "ring").glob("seg_*.ts"), key=lambda p: p.stat().st_mtime)
                if len(segs) >= 2:
                    seg = segs[-2]  # the newest closed segment
                    entry = {"t": round(time.time(), 1), "file": seg.name}
                    entry.update(cap.analyse_file(seg))
                    fr.write(json.dumps(entry) + "\n")
                    fr.flush()
                next_ring = now + args.ring_every_s
            time.sleep(args.every_s)
    since = started.strftime("%Y-%m-%d %H:%M:%S UTC")
    raw = run_readonly(["journalctl", "--user", "-u", "box2-stream.service", "--since", since, "--no-pager",
                        "-o", "short-iso"], timeout=120)
    (out / "journal_events.txt").write_text(cap.sanitize(
        "\n".join(ln for ln in raw.splitlines() if any(p in ln for p in cap.JOURNAL_PATTERNS))))
    return report(out, args.hours)


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def report(out: Path, hours: float) -> int:
    events = (out / "journal_events.txt").read_text().splitlines() if (out / "journal_events.txt").exists() else []
    result = judge(load_jsonl(out / "samples.jsonl"), events, load_jsonl(out / "ring.jsonl"),
                   load_jsonl(out / "system.jsonl"), hours)
    (out / "report.json").write_text(json.dumps(result, indent=1))
    lines = [f"# P1 endurance: {result['verdict']}", ""]
    for name, v in result["criteria"].items():
        lines.append(f"- **{v['result']}** {name}: {json.dumps(v['value'])} (required: {v['required']})")
    lines += ["", result["note"]]
    (out / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if result["verdict"] == "PASS" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="P1 five-hour endurance monitor (read-only)")
    ap.add_argument("command", nargs="?", default="run", choices=("run", "report"))
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--hours", type=float, default=5.0)
    ap.add_argument("--every-s", type=float, default=10.0)
    ap.add_argument("--ring-every-s", type=float, default=600.0)
    ap.add_argument("--box2-home", default="~/box2-stream")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    if args.command == "report":
        if not args.folder:
            ap.error("report needs the endurance folder")
        return report(Path(args.folder).expanduser(), args.hours)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
