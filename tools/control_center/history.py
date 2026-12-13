"""Resource and performance history: one small sample every 10 seconds, the last 24 hours kept.

A sample holds only numbers: the Jetson's CPU use, memory, temperature, free disk and load, the broadcast's
frame rate and whether it reported in time, and the Control Center's own memory. No names, captions or
addresses. Samples go to ``<root>/control_center_history.jsonl`` (mode 600). The file is cut back to 24 hours
when the Control Center starts and every hour, so it stays under about 2 MB.

Charts are drawn on the server as SVG with a text summary (lowest, highest, latest) for screen readers and a
table of values, so they need no JavaScript and no outside library.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

INTERVAL_S = 10.0
KEEP_S = 24 * 3600.0
FIELDS: Dict[str, Tuple[str, str]] = {
    "cpu_pct": ("Jetson CPU use", "%"),
    "mem_used_pct": ("Memory in use", "%"),
    "temp_c": ("Hottest sensor", "°C"),
    "load1": ("Load (1 minute)", ""),
    "disk_free_gb": ("Free disk", "GB"),
    "stream_fps": ("Broadcast frames per second", "fps"),
    "cc_rss_mb": ("Control Center memory", "MB"),
}


class CpuMeter:
    """CPU use between two reads of /proc/stat (all cores together)."""

    def __init__(self, stat: Path = Path("/proc/stat")):
        self.stat = stat
        self._last: Optional[Tuple[int, int]] = None

    def read(self) -> Optional[float]:
        try:
            parts = self.stat.read_text().splitlines()[0].split()
            vals = [int(x) for x in parts[1:]]
        except (OSError, ValueError, IndexError):
            return None
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals[:8])
        last, self._last = self._last, (idle, total)
        if last is None or total <= last[1]:
            return None
        return round(100.0 * (1 - (idle - last[0]) / (total - last[1])), 1)


def own_rss_mb(status: Path = Path("/proc/self/status")) -> Optional[float]:
    try:
        for line in status.read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 1)
    except (OSError, ValueError, IndexError):
        pass
    return None


class History:
    def __init__(self, path: Path, sample: Callable[[], Dict[str, Any]], clock: Callable[[], float] = time.time,
                 interval_s: float = INTERVAL_S, keep_s: float = KEEP_S):
        self.path = path
        self._sample = sample
        self.clock = clock
        self.interval_s = interval_s
        self.keep_s = keep_s
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_trim = -1e9
        self.errors = 0

    # ------------------------------------------------------------------------------------------ writing
    def record(self) -> Optional[Dict[str, Any]]:
        try:
            raw = self._sample()
        except Exception:
            self.errors += 1
            return None
        row: Dict[str, Any] = {"t": round(self.clock(), 1)}
        for k in FIELDS:
            v = raw.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                row[k] = round(float(v), 2)
        row["stream_ok"] = bool(raw.get("stream_ok"))
        line = json.dumps(row, separators=(",", ":")) + "\n"
        with self._lock:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as fh:
                fh.write(line)
            if row["t"] - self._last_trim >= 3600:
                self._trim(row["t"])
        return row

    def _trim(self, now: float) -> None:
        self._last_trim = now
        rows = self._read_unlocked(now - self.keep_s)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            for r in rows:
                fh.write(json.dumps(r, separators=(",", ":")) + "\n")
        os.replace(tmp, self.path)

    def start(self) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            while not self._stop.is_set():
                self.record()
                self._stop.wait(self.interval_s)
        self._thread = threading.Thread(target=loop, name="cc-history", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------------------------------ reading
    def _read_unlocked(self, since: float) -> List[Dict[str, Any]]:
        out = []
        try:
            with self.path.open() as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict) and isinstance(r.get("t"), (int, float)) and r["t"] >= since:
                        out.append(r)
        except OSError:
            pass
        return out

    def rows(self, since_s: float) -> List[Dict[str, Any]]:
        with self._lock:
            return self._read_unlocked(self.clock() - since_s)


# ------------------------------------------------------------------------------------------------ drawing
def with_unit(value: float, unit: str) -> str:
    """``42%``, ``51°C``, ``10 fps``, ``57.7 GB``."""
    return f"{value:g}{unit}" if unit in ("%", "°C", "") else f"{value:g} {unit}"


def summary(rows: Sequence[Dict[str, Any]], key: str) -> Optional[Dict[str, float]]:
    vals = [float(r[key]) for r in rows if isinstance(r.get(key), (int, float))]
    if not vals:
        return None
    return {"min": min(vals), "max": max(vals), "latest": vals[-1], "n": len(vals)}


def downsample(points: Sequence[Tuple[float, float]], limit: int = 240) -> List[Tuple[float, float]]:
    """At most ``limit`` points, keeping each bucket's highest value (a spike must stay visible)."""
    if len(points) <= limit:
        return list(points)
    step = len(points) / limit
    out = []
    for i in range(limit):
        bucket = points[int(i * step):max(int((i + 1) * step), int(i * step) + 1)]
        out.append(max(bucket, key=lambda p: p[1]))
    return out


def svg_chart(rows: Sequence[Dict[str, Any]], key: str, start: float, end: float, esc: Callable[[Any], str],
              width: int = 640, height: int = 120) -> str:
    label, unit = FIELDS[key]
    pts = downsample([(float(r["t"]), float(r[key])) for r in rows if isinstance(r.get(key), (int, float))])
    s = summary(rows, key)
    if not pts or s is None:
        return f"<p class='muted'>{esc(label)}: no samples yet.</p>"
    lo = 0.0 if s["min"] >= 0 else s["min"]
    hi = 100.0 if unit == "%" else max(s["max"] * 1.1, lo + 1.0)
    span_t = max(end - start, 1.0)

    def xy(t: float, v: float) -> str:
        x = 40 + (width - 50) * (t - start) / span_t
        y = 10 + (height - 30) * (1 - (v - lo) / (hi - lo))
        return f"{x:.1f},{y:.1f}"
    line = " ".join(xy(t, v) for t, v in pts)
    dots = "".join(f"<circle cx='{xy(t, v).split(',')[0]}' cy='{xy(t, v).split(',')[1]}' r='3' class='dot'/>"
                   for t, v in pts) if len(pts) <= 3 else ""      # one or two samples draw no visible line
    n = int(s["n"])
    text = (f"{label}: lowest {with_unit(s['min'], unit)}, highest {with_unit(s['max'], unit)}, "
            f"latest {with_unit(s['latest'], unit)}, {n} sample{'' if n == 1 else 's'}")
    return (f"<figure class='chart'><svg viewBox='0 0 {width} {height}' role='img' aria-label='{esc(text)}' "
            f"preserveAspectRatio='none'><line x1='40' y1='{height - 20}' x2='{width - 10}' y2='{height - 20}' "
            f"class='axis'/><text x='2' y='16' class='lbl'>{hi:g}</text><text x='2' y='{height - 22}' "
            f"class='lbl'>{lo:g}</text><polyline points='{line}' class='series'/>{dots}</svg>"
            f"<figcaption>{esc(text)}</figcaption></figure>")
