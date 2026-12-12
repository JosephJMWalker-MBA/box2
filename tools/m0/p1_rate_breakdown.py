#!/usr/bin/env python3
"""Read-only: split a P1 monitor run's render rate by view and line it up with the encoder and the machine.

    python3 p1_rate_breakdown.py ~/box2-p1-smoke-<stamp>

Reads samples.jsonl and system.jsonl from the run folder that p1_endurance_monitor.py wrote. It writes
nothing, opens nothing else and needs no access to the broadcast.

Every rate is measured against the monitor's own clock (its monotonic time between samples), never
inferred from a nominal frame rate. FFmpeg's speed comes from FFmpeg's own output clock (out_time), an
independent source.

What it separates:
  * slow everywhere (a shared cost: CPU clock, contention, the encoder) or only in some views (work done
    only there, such as stage-view face detection);
  * encoder back-pressure: frames sent per second below nominal, FFmpeg speed below 1.0, frame-clock
    resets (stalls over 1 s);
  * where the pass time goes: "overruns" are passes whose timed part (render plus the first write) took
    longer than a slot. Repeat writes come after that timed part, so time spent in them never shows
    in overruns or in the worst render time.

"Pictures" are the renderer's completed render-loop passes (frame_clock.rendered), not distinct camera
images; "repeats" are the frames the frame clock wrote again to keep the broadcast on time.
"""
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from p1_broadcast_capture import speed_between  # noqa: E402  (FFmpeg out_time per wall second)

KEYS = ("rendered", "repeated", "overruns", "resets")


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


def counter(rec, key, block="frame_clock"):
    fc = rec.get(block)
    v = fc.get(key) if isinstance(fc, dict) else None
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def pairs(samples):
    """Consecutive live samples of one renderer run (same 'since'), with their counter deltas."""
    live = [s for s in samples if s.get("state") == "live" and isinstance(s.get("mono"), (int, float))]
    for a, b in zip(live, live[1:]):
        wall = b["mono"] - a["mono"]
        if a.get("since") != b.get("since") or wall <= 0:
            continue
        d = {}
        for k in KEYS:
            va, vb = counter(a, k), counter(b, k)
            d[k] = (vb - va) if va is not None and vb is not None and vb >= va else None
        if d["rendered"] is None or d["repeated"] is None:
            continue
        for k in ("mixer_resyncs", "write_stalls"):
            va, vb = counter(a, k, "audio_health"), counter(b, k, "audio_health")
            d[k] = (vb - va) if va is not None and vb is not None and vb >= va else None
        d["speed"] = speed_between(a, b, wall)
        yield a, b, wall, d


class Tally:
    def __init__(self):
        self.wall, self.n = 0.0, {k: 0 for k in KEYS + ("mixer_resyncs", "write_stalls")}
        self.speed_media = self.speed_wall = 0.0
        self.views, self.sys = set(), []

    def add(self, b, wall, d):
        self.wall += wall
        for k, v in d.items():
            if k in self.n and v is not None:
                self.n[k] += v
        if d["speed"] is not None:
            self.speed_media += d["speed"] * wall
            self.speed_wall += wall
        self.views.add(str(b.get("view")))

    def rate(self, k):
        return self.n[k] / self.wall if self.wall else 0.0

    def sent(self):
        return (self.n["rendered"] + self.n["repeated"]) / self.wall if self.wall else 0.0

    def repeat_pct(self):
        tot = self.n["rendered"] + self.n["repeated"]
        return 100.0 * self.n["repeated"] / tot if tot else 0.0

    def overrun_pct(self):
        return 100.0 * self.n["overruns"] / self.n["rendered"] if self.n["rendered"] else 0.0

    def speed(self):
        return self.speed_media / self.speed_wall if self.speed_wall else None


def by_view(samples):
    out = {}
    for _a, b, wall, d in pairs(samples):
        key = f"{b.get('mode')} / {b.get('view')}" + (" / set" if b.get("framed") else "")
        out.setdefault(key, Tally()).add(b, wall, d)
    return out


def by_minute(samples, system):
    mins = {}
    for _a, b, wall, d in pairs(samples):
        mins.setdefault(int(b["mono"] // 60), Tally()).add(b, wall, d)
    for s in system:
        if isinstance(s.get("mono"), (int, float)) and int(s["mono"] // 60) in mins:
            mins[int(s["mono"] // 60)].sys.append(s)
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
    views = by_view(samples)
    if not views:
        return "FAIL: no consecutive live samples with frame-clock counters", 2
    total = Tally()
    for _a, b, wall, d in pairs(samples):
        total.add(b, wall, d)
    nominal = next((s["render"].get("fps") for s in samples if isinstance(s.get("render"), dict)), None)
    lines = [f"Run folder: {folder.name}", ""]
    paths = sorted({json.dumps(s["render"], sort_keys=True) for s in samples if isinstance(s.get("render"), dict)})
    lines.append("Render path: " + ("; ".join(paths) if paths else "not reported"))
    lines.append(f"Live time measured by the monitor: {total.wall / 60:.1f} min. Nominal frames/s: {fmt(nominal)}")
    lines.append(f"Whole run: pictures/s {total.rate('rendered'):.2f}; frames sent/s {total.sent():.2f}; "
                 f"repeats {total.repeat_pct():.1f} %; passes over a slot {total.overrun_pct():.1f} %; "
                 f"resets {total.n['resets']}; FFmpeg speed {fmt(total.speed(), 3)}; "
                 f"mixer resyncs {total.n['mixer_resyncs']}; audio write stalls {total.n['write_stalls']}")
    offs = [counter(s, "av_writer_offset_ms", "audio_health") for s in samples if s.get("state") == "live"]
    offs = [o for o in offs if o is not None]
    if offs:
        lines.append(f"A/V writer offset: min {min(offs):.0f} ms, max {max(offs):.0f} ms, spread {max(offs) - min(offs):.0f} ms")
    lines += ["", "By view (mode / view / set):",
              f"  {'view':40s} {'minutes':>7s} {'pictures/s':>10s} {'repeats %':>9s} {'sent/s':>7s} "
              f"{'over-slot %':>11s} {'resets':>6s} {'speed':>6s}"]
    for key, t in sorted(views.items(), key=lambda kv: -kv[1].wall):
        lines.append(f"  {key:40s} {t.wall / 60:7.1f} {t.rate('rendered'):10.2f} {t.repeat_pct():9.1f} "
                     f"{t.sent():7.2f} {t.overrun_pct():11.1f} {t.n['resets']:6d} {fmt(t.speed(), 3):>6s}")
    lines += ["", "Machine during the run (medians; CPU 100 = one core):"]
    for key in ("cpu_pct", "box2_cpu_pct", "ffmpeg_cpu_pct", "monitor_cpu_pct", "gpu_pct", "cpu_clock_ratio"):
        vals = [r[key] for r in system if isinstance(r.get(key), (int, float))]
        lines.append(f"  {key:16s} median {fmt(med(system, key), 2)}  min {fmt(min(vals, default=None), 2)}"
                     f"  max {fmt(max(vals, default=None), 2)}")
    lines += ["", "By minute (monitor clock):",
              "  min  pictures/s  sent/s  over-slot %  resets  speed  views                 box2 CPU  FFmpeg CPU  clock"]
    for k, t in sorted(by_minute(samples, system).items()):
        if t.wall <= 0:
            continue
        lines.append(f"  {k:4d}  {t.rate('rendered'):9.2f}  {t.sent():6.2f}  {t.overrun_pct():11.1f}  {t.n['resets']:6d}"
                     f"  {fmt(t.speed(), 3):>5s}  {','.join(sorted(t.views)):20s}"
                     f"  {fmt(med(t.sys, 'box2_cpu_pct')):>8s}  {fmt(med(t.sys, 'ffmpeg_cpu_pct')):>10s}"
                     f"  {fmt(med(t.sys, 'cpu_clock_ratio'), 2):>5s}")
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
