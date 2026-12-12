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

Two kinds of counter, kept apart:
  * changes between monitored samples (every rate, resets, resyncs and stalls in the tables): they cover
    only the time the monitor was running;
  * the absolute counters at a run's first and last monitored sample: the first sample's values are what
    happened between the process start and the start of monitoring (initialization included).

The A/V writer offset is audio written minus video written (rendered plus repeated frames), as the
hotfix computes it. It includes frames still queued inside FFmpeg, so it cannot tell a media-time lead
from a queue; an offset already present at the first sample was set before monitoring began.
"""
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from p1_broadcast_capture import speed_between  # noqa: E402  (FFmpeg out_time per wall second)

KEYS = ("rendered", "repeated", "overruns", "resets")
AUDIO_LIFETIME_KEYS = ("mixer_resyncs", "write_stalls", "write_stall_s", "mic_chunks_dropped", "mic_underruns",
                       "samples_written")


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


def runs(samples):
    """Live samples grouped by renderer run ('since'), in monitor order."""
    out = {}
    for s in samples:
        if s.get("state") == "live" and isinstance(s.get("mono"), (int, float)):
            out.setdefault(s.get("since"), []).append(s)
    return out


def slope_per_min(points):
    """Least-squares slope (value per minute) of (mono seconds, value) points; None with fewer than 3."""
    if len(points) < 3:
        return None
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    var = sum((x - mx) ** 2 for x in xs)
    if var <= 0:
        return None
    return 60.0 * sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var


def lifetime(samples):
    """Per renderer run: absolute counters at the first and last monitored sample, and the writer offset."""
    out = []
    for since, run in runs(samples).items():
        first, last = run[0], run[-1]
        offs = [(s["mono"], counter(s, "av_writer_offset_ms", "audio_health")) for s in run]
        offs = [(m, o) for m, o in offs if o is not None]
        fps = next((s["render"].get("fps") for s in run if isinstance(s.get("render"), dict)), None)

        def absolute(rec):
            d = {k: counter(rec, k, "audio_health") for k in AUDIO_LIFETIME_KEYS}
            d.update({k: counter(rec, k) for k in KEYS})
            return d
        f_abs = absolute(first)
        media = {}
        if f_abs.get("samples_written") is not None:
            media["audio_s"] = round(f_abs["samples_written"] / 48000.0, 1)
        if fps and f_abs.get("rendered") is not None and f_abs.get("repeated") is not None:
            media["video_s"] = round((f_abs["rendered"] + f_abs["repeated"]) / float(fps), 1)
        out.append({
            "since": since, "samples": len(run), "monitored_min": round((last["mono"] - first["mono"]) / 60.0, 1),
            "first": f_abs, "last": absolute(last), "media_written_before_first_sample": media,
            "offset_first_ms": offs[0][1] if offs else None, "offset_last_ms": offs[-1][1] if offs else None,
            "offset_min_ms": min(o for _, o in offs) if offs else None,
            "offset_max_ms": max(o for _, o in offs) if offs else None,
            "offset_trend_ms_per_min": (round(slope_per_min(offs), 2) if slope_per_min(offs) is not None
                                        else None),
        })
    return out


class Tally:
    def __init__(self):
        self.wall, self.n = 0.0, {k: 0 for k in KEYS + ("mixer_resyncs", "write_stalls")}
        self.speed_media = self.speed_wall = 0.0
        self.views, self.sys, self.offsets = set(), [], []

    def add(self, b, wall, d):
        self.wall += wall
        for k, v in d.items():
            if k in self.n and v is not None:
                self.n[k] += v
        if d["speed"] is not None:
            self.speed_media += d["speed"] * wall
            self.speed_wall += wall
        self.views.add(str(b.get("view")))
        off = counter(b, "av_writer_offset_ms", "audio_health")
        if off is not None:
            self.offsets.append(off)

    def offset(self):
        return statistics.median(self.offsets) if self.offsets else None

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


MIC_KEYS = ("mic_chunks_dropped", "mic_underruns", "mic_reader_opens", "mic_dropped_after_open",
            "mic_dropped_mixer_late", "mic_dropped_steady", "mic_withheld_revoked", "mic_withheld_source",
            "mic_withheld_view")


def mic_timeline(samples):
    """Every monitored interval in which the microphone queue discarded or ran dry, with what the broadcast was
    doing (mode / view / performer framed / room audio), and the room-audio grants (the reader opens then).
    The P1 revision adds the discard causes; for older code only the totals are known."""
    events, grants = [], []
    for run in runs(samples).values():
        for a, b in zip(run, run[1:]):
            ra = (a.get("authorities") or {}).get("room_audio")
            rb = (b.get("authorities") or {}).get("room_audio")
            if rb and not ra:
                grants.append(b.get("t"))
            d = {}
            for k in MIC_KEYS:
                va, vb = counter(a, k, "audio_health"), counter(b, k, "audio_health")
                if va is not None and vb is not None and vb > va:
                    d[k] = vb - va
            if d.get("mic_chunks_dropped") or d.get("mic_underruns"):
                events.append({"t": b.get("t"), "from": f"{a.get('mode')}/{a.get('view')}",
                               "to": f"{b.get('mode')}/{b.get('view')}",
                               "framed": bool(a.get("framed") and b.get("framed")),
                               "room_audio": (ra, rb), **d})
    return events, grants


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


def time_utc(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%S") if isinstance(t, (int, float)) else "?"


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
    lines.append("Counters in the tables are changes between monitored samples: they cover the monitored time only.")
    lines.append(f"Whole run: pictures/s {total.rate('rendered'):.2f}; frames sent/s {total.sent():.2f}; "
                 f"repeats {total.repeat_pct():.1f} %; passes over a slot {total.overrun_pct():.1f} %; "
                 f"resets {total.n['resets']}; FFmpeg speed {fmt(total.speed(), 3)}; "
                 f"mixer resyncs during monitoring {total.n['mixer_resyncs']}; audio write stalls during monitoring "
                 f"{total.n['write_stalls']}")
    offs = [counter(s, "av_writer_offset_ms", "audio_health") for s in samples if s.get("state") == "live"]
    offs = [o for o in offs if o is not None]
    if offs:
        lines.append(f"A/V writer offset: min {min(offs):.0f} ms, max {max(offs):.0f} ms, spread {max(offs) - min(offs):.0f} ms")
    lines += ["", "Each renderer run, absolute counters (the first sample's values happened before monitoring began):"]
    for r in lifetime(samples):
        f, la = r["first"], r["last"]

        def few(d):
            return ", ".join(f"{k} {fmt(d.get(k), 0) if k != 'write_stall_s' else fmt(d.get(k), 2)}"
                             for k in ("mixer_resyncs", "write_stalls", "write_stall_s", "resets", "mic_chunks_dropped"))
        lines.append(f"  run since {r['since']}: {r['samples']} samples over {r['monitored_min']} min")
        lines.append(f"    at the first sample: {few(f)}; media written {json.dumps(r['media_written_before_first_sample'])}")
        lines.append(f"    at the last sample:  {few(la)}")
        lines.append(f"    writer offset: first {fmt(r['offset_first_ms'], 0)} ms, last {fmt(r['offset_last_ms'], 0)} ms, "
                     f"range {fmt(r['offset_min_ms'], 0)} to {fmt(r['offset_max_ms'], 0)} ms, trend "
                     f"{fmt(r['offset_trend_ms_per_min'], 2)} ms/min")
    lines.append("  The offset includes frames queued inside FFmpeg; a spread is not a trend.")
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
    events, grants = mic_timeline(samples)
    dropped = sum(e.get("mic_chunks_dropped", 0) for e in events)
    near = sum(e.get("mic_chunks_dropped", 0) for e in events
               if any(isinstance(g, (int, float)) and isinstance(e.get("t"), (int, float)) and 0 <= e["t"] - g <= 30
                      for g in grants))
    lines += ["", "Microphone discards and underruns by monitored interval (UTC; mode/view; framed; room audio):",
              f"  discards {dropped:.0f}, of which {near:.0f} within 30 s after room audio was granted (the reader "
              f"opens then); room-audio grants seen: {len(grants)}"]
    for e in events[:80]:
        utc = time_utc(e.get("t"))
        extra = ", ".join(f"{k} +{v:.0f}" for k, v in e.items() if k in MIC_KEYS)
        lines.append(f"  {utc}  {e['from']} -> {e['to']}  framed {'yes' if e['framed'] else 'no'}  "
                     f"room audio {e['room_audio'][0]}->{e['room_audio'][1]}  {extra}")
    if not events:
        lines.append("  none")
    p1 = [s.get("p1") for s in samples if isinstance(s.get("p1"), dict)]
    if p1:
        last = p1[-1]
        lines += ["", "P1 revision timing at the last sample (lifetime: since the stream object was created):",
                  "  start-up (s): " + json.dumps(last.get("startup") or {}),
                  "  paths [count, >100 ms, >250 ms, worst ms]: " + json.dumps(last.get("paths") or {}),
                  f"  notable events: {last.get('events_total')}; instrumentation errors: "
                  f"{last.get('instrumentation_errors')}"]
    lines += ["", "By minute (monitor clock):",
              "  min  pictures/s  sent/s  over-slot %  resets  speed  views                 box2 CPU  FFmpeg CPU  clock  A/V ms"]
    for k, t in sorted(by_minute(samples, system).items()):
        if t.wall <= 0:
            continue
        lines.append(f"  {k:4d}  {t.rate('rendered'):9.2f}  {t.sent():6.2f}  {t.overrun_pct():11.1f}  {t.n['resets']:6d}"
                     f"  {fmt(t.speed(), 3):>5s}  {','.join(sorted(t.views)):20s}"
                     f"  {fmt(med(t.sys, 'box2_cpu_pct')):>8s}  {fmt(med(t.sys, 'ffmpeg_cpu_pct')):>10s}"
                     f"  {fmt(med(t.sys, 'cpu_clock_ratio'), 2):>5s}  {fmt(t.offset(), 0):>6s}")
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
