#!/usr/bin/env python3
"""Read-only: split a P1 monitor run's picture rate by view and line it up with the machine's load.

    python3 p1_rate_breakdown.py ~/box2-p1-smoke-<stamp>

Reads samples.jsonl and system.jsonl from the run folder that p1_endurance_monitor.py wrote. It writes
nothing, opens nothing else and needs no access to the broadcast. It answers one question: was the slow
render loop slow everywhere (a shared cost: CPU clock, contention, the encoder) or only in some views
(work done only there, such as stage-view face detection)?

"Pictures" are the renderer's own completed render-loop passes (frame_clock.rendered), not distinct
camera images; "repeats" are the frames the frame clock wrote again to keep the broadcast on time.
"""
import json
import statistics
import sys
from pathlib import Path


def load(path):
    rows = []
    if path.exists():
        for line in path.read_text(errors="replace").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                rows.append(rec)
    return rows


def counter(rec, key):
    fc = rec.get("frame_clock")
    v = fc.get(key) if isinstance(fc, dict) else None
    return v if isinstance(v, (int, float)) else None


def pairs(samples):
    """Consecutive live samples of one renderer run (same 'since'), with their counter deltas."""
    live = [s for s in samples if s.get("state") == "live" and isinstance(s.get("mono"), (int, float))]
    for a, b in zip(live, live[1:]):
        wall = b["mono"] - a["mono"]
        ra, rb, qa, qb = counter(a, "rendered"), counter(b, "rendered"), counter(a, "repeated"), counter(b, "repeated")
        if a.get("since") != b.get("since") or wall <= 0 or None in (ra, rb, qa, qb) or rb < ra or qb < qa:
            continue
        yield a, b, wall, rb - ra, qb - qa


def by_view(samples):
    out = {}
    for _a, b, wall, rend, rep in pairs(samples):
        key = f"{b.get('mode')} / {b.get('view')}" + (" / set" if b.get("framed") else "")
        t = out.setdefault(key, [0.0, 0, 0])
        t[0] += wall
        t[1] += rend
        t[2] += rep
    return out


def by_minute(samples, system):
    mins = {}
    for _a, b, wall, rend, rep in pairs(samples):
        m = mins.setdefault(int(b["mono"] // 60), {"wall": 0.0, "rend": 0, "views": set(), "sys": []})
        m["wall"] += wall
        m["rend"] += rend
        m["views"].add(str(b.get("view")))
    for s in system:
        if isinstance(s.get("mono"), (int, float)) and int(s["mono"] // 60) in mins:
            mins[int(s["mono"] // 60)]["sys"].append(s)
    return mins


def med(rows, key):
    vals = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
    return statistics.median(vals) if vals else None


def fmt(v, digits=1):
    return "-" if v is None else f"{v:.{digits}f}"


def report(folder):
    samples, system = load(folder / "samples.jsonl"), load(folder / "system.jsonl")
    if not samples:
        return f"FAIL: no samples.jsonl records in {folder}", 2
    lines = [f"Run folder: {folder.name}", ""]
    paths = sorted({json.dumps(s["render"], sort_keys=True) for s in samples if isinstance(s.get("render"), dict)})
    lines.append("Render path: " + ("; ".join(paths) if paths else "not reported"))
    lines += ["", "By view (mode / view / set):", f"  {'view':40s} {'minutes':>7s} {'pictures/s':>10s} {'repeats %':>9s}"]
    views = by_view(samples)
    if not views:
        return "FAIL: no consecutive live samples with frame-clock counters", 2
    for key, (wall, rend, rep) in sorted(views.items(), key=lambda kv: -kv[1][0]):
        lines.append(f"  {key:40s} {wall / 60:7.1f} {rend / wall:10.2f} {100.0 * rep / max(1, rend + rep):9.1f}")
    lines += ["", "Machine during the run (medians; CPU 100 = one core):"]
    for key in ("cpu_pct", "box2_cpu_pct", "ffmpeg_cpu_pct", "monitor_cpu_pct", "gpu_pct", "cpu_clock_ratio"):
        vals = [r[key] for r in system if isinstance(r.get(key), (int, float))]
        lines.append(f"  {key:16s} median {fmt(med(system, key), 2)}  min {fmt(min(vals, default=None), 2)}"
                     f"  max {fmt(max(vals, default=None), 2)}")
    stalls = [s["audio_health"].get("write_stalls") for s in samples if isinstance(s.get("audio_health"), dict)]
    stalls = [v for v in stalls if isinstance(v, (int, float))]
    lines.append(f"  audio write stalls at the end: {stalls[-1] if stalls else '-'}")
    lines += ["", "By minute (monitor clock):", "  min  pictures/s  views                 box2 CPU  FFmpeg CPU  clock ratio"]
    for k, m in sorted(by_minute(samples, system).items()):
        if m["wall"] <= 0:
            continue
        lines.append(f"  {k:4d}  {m['rend'] / m['wall']:9.2f}  {','.join(sorted(m['views'])):20s}"
                     f"  {fmt(med(m['sys'], 'box2_cpu_pct')):>8s}  {fmt(med(m['sys'], 'ffmpeg_cpu_pct')):>10s}"
                     f"  {fmt(med(m['sys'], 'cpu_clock_ratio'), 2):>11s}")
    return "\n".join(lines), 0


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    folder = Path(argv[1]).expanduser()
    if not (folder / "samples.jsonl").is_file():
        print(f"FAIL: {folder}/samples.jsonl not found", file=sys.stderr)
        return 2
    text, code = report(folder)
    print(text, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
