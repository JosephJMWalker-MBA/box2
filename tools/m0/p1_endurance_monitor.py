#!/usr/bin/env python3
"""P1 broadcast acceptance on the Jetson: status, a pre-show smoke test and the five-hour endurance test.

Owner-run and read-only. It never starts, stops or restarts a service, changes a mode, moves a camera or
writes a BOX 2 file. It writes only its own new folder ``~/box2-p1-<smoke|endurance>-<UTC>/`` (mode 700).

    python3 p1_endurance_monitor.py status                       # one look at the broadcast now
    python3 p1_endurance_monitor.py smoke --minutes 20           # pre-show smoke test, automated half
    nohup python3 p1_endurance_monitor.py run --hours 5.3 > ~/p1-endurance.log 2>&1 &
    python3 p1_endurance_monitor.py analyse-ring ~/box2-p1-endurance-<UTC>   # after 2:30 AM: the recording
    python3 p1_endurance_monitor.py report ~/box2-p1-endurance-<UTC>   # judge a saved folder again

Two kinds of work, kept apart so the measurement does not load the broadcast it measures:

* **Continuous and light** (``smoke`` and ``run``, during the broadcast): read ``status.json``, a system record
  from ``/proc`` and ``/sys``, and the name, time and size of the newest closed recording segment. Nothing is
  decoded. On a 4-core x86 test machine that was 0.26 % of one core at ten times the real sampling rate; on the
  Jetson the monitor reports its own CPU use (``monitor_overhead``).
* **Expensive** (``analyse-ring``, after the show): decoding the listed recording segments for silence holes,
  timestamp gaps, decode errors and repeated or frozen pictures. It refuses to start between 8:30 PM and
  2:30 AM New York, stops itself if that window opens, and runs one FFmpeg thread at the lowest priority.
  The ring keeps about 12 hours, so run it the same night or early morning; overwritten segments are listed.

Each criterion is PASS, FAIL, REVIEW (the instrument flagged something a person must look at), NOT MEASURED
(the running version does not report it, or the condition never occurred, e.g. room audio was never on
air) or INFO. The report keeps separate sections, because they are separate problems:

* ``pacing`` and ``audio``: the December slow-motion broadcast and choppy microphone, repaired by the P1
  hotfix (5e74895);
* ``picture``: repeated and frozen frames. The hotfix holds real time by repeating the last picture when
  rendering falls behind, so a slow picture would not show in the speed: it is measured here instead;
* ``watchdog``: the 20-second "no new video" restarts. Unresolved: the hotfix only names their cause.
  A run without one is the absence of a stall in that run, not a repair;
* ``continuity``, ``resources``, ``privacy`` (as the device reports it) and ``info``.

It is the device's own view. It cannot see what Twitch viewers received: the phone checks off the venue
network and the Twitch VOD analysis in ``docs/runbooks/BROADCAST_RELIABILITY.md`` are needed as well.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import resource
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

sys.dont_write_bytecode = True
_now = lambda: datetime.now(timezone.utc)  # noqa: E731  (a seam for the tests)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from m0_capture import run_readonly  # noqa: E402
import p1_broadcast_capture as cap  # noqa: E402

# Acceptance thresholds (docs/runbooks/BROADCAST_RELIABILITY.md, section 3).
MIN_SPEED = 0.99                 # every 60 s window (600 s before the fix): media s per wall s
MAX_MEDIA_DEFICIT_S = 5.0        # over the whole run: wall seconds minus media seconds
MAX_DROP_FRACTION = 0.001        # microphone chunks discarded (skipped speech), of chunks mixed with room audio
MAX_UNDERRUN_FRACTION = 0.001    # microphone queue ran dry while the microphone was live (a gap)
MAX_AV_OFFSET_DRIFT_MS = 100.0
MAX_AV_OFFSET_LEVEL_MS = 150.0   # P1 revision: every monitored sample's writer offset within +/- this (Dec 12)
MAX_REPEAT_FRACTION = 0.05       # repeated frames, of frames sent, over the run
MIN_WINDOW_PICTURE_FRACTION = 0.80  # every minute: at least 80 % of frames sent are new pictures
MIN_RING_PICTURE_FRACTION = 0.80    # the same, measured in the recording (camera area), room on air
MAX_TEMP_C = 85.0
MIN_MEM_AVAILABLE_FRACTION = 0.10
MAX_RSS_GROWTH_MB = 256.0
CHUNK_SAMPLES = 2400             # the mixer's 50 ms chunk at 48 kHz
PRIVATE_MODES = ("private", "private_rehearsal")
ROOM_FLAGS = ("room_video", "room_audio", "asr", "face_tracking")
EXTRA_JOURNAL_PATTERNS = ("VOD rollover",)
WINDOW_START, WINDOW_END = 20 * 60 + 30, 2 * 60 + 30  # New York minutes: decoding is refused in between
SMOKE_END_BY = 20 * 60 + 15  # the smoke test ends by 8:15 PM, so a rollback can still start by 8:20 PM
SEGMENT_MTIME_TOLERANCE_S = 1.0
GPU_LOAD_PATHS = ("/sys/devices/gpu.0/load", "/sys/devices/platform/gpu.0/load",
                  "/sys/devices/platform/17000000.ga10b/load", "/sys/devices/platform/17000000.gpu/load",
                  "/sys/devices/platform/bus@0/17000000.gpu/load")

SECTIONS = (
    ("pacing", "Frame pacing (the P1 slow-motion broadcast; repaired by the hotfix)"),
    ("audio", "Microphone and audio delivery (the P1 choppy audio; repaired by the hotfix)"),
    ("picture", "Picture: repeated and frozen frames (repeats must not hide a slow picture)"),
    ("timing", "Start-up and media-path timing (P1 revision: lifetime totals beside the monitored interval)"),
    ("watchdog", "20-second watchdog stalls (UNRESOLVED separate problem; the hotfix only names the cause)"),
    ("continuity", "Continuity"),
    ("resources", "Resources and temperature"),
    ("privacy", "Privacy isolation as the device reports it (the phone and listening checks decide)"),
    ("info", "Recorded for the evidence"),
)


# ------------------------------------------------------------------------------------------------ sampling

def temps() -> Dict[str, float]:
    out = {}
    for z in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
        try:
            out[(z / "type").read_text().strip()] = int((z / "temp").read_text()) / 1000.0
        except (OSError, ValueError):
            pass
    return out


def meminfo() -> Dict[str, float]:
    out = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in ("MemTotal", "MemAvailable"):
                out[key] = int(rest.split()[0]) / 1024.0
    except (OSError, ValueError, IndexError):
        pass
    return out


def mem_available_mb() -> Optional[float]:
    return meminfo().get("MemAvailable")


def cpu_jiffies() -> Optional[Tuple[int, int]]:
    """(busy, total) jiffies of all CPUs since boot."""
    try:
        fields = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:]]
    except (OSError, ValueError, IndexError):
        return None
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
    return sum(fields) - idle, sum(fields)


def proc_stat(pid: int) -> Optional[Dict[str, Any]]:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        comm = raw[raw.index("(") + 1:raw.rindex(")")]
        rest = raw[raw.rindex(")") + 2:].split()
        rss_kb = 0
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss_kb = int(line.split()[1])
        return {"comm": comm, "ppid": int(rest[1]), "cpu_ticks": int(rest[11]) + int(rest[12]),
                "rss_mb": rss_kb / 1024.0}
    except (OSError, ValueError, IndexError):
        return None


def service_pid() -> Optional[int]:
    out = run_readonly(["systemctl", "--user", "show", "-p", "MainPID", "--value", "box2-stream.service"], timeout=10)
    try:
        pid = int(out.strip().splitlines()[0])
    except (ValueError, IndexError):
        return None
    return pid or None


def stream_processes(main_pid: Optional[int]) -> Dict[str, Any]:
    """CPU ticks and memory of the stream service and its FFmpeg children (no command lines are read: they
    carry the camera and Twitch addresses)."""
    if not main_pid:
        return {}
    main = proc_stat(main_pid)
    if not main:
        return {}
    kids = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            st = proc_stat(int(d.name))
            if st and st["ppid"] == main_pid and st["comm"].startswith("ffmpeg"):
                kids.append(st)
    return {"box2_ticks": main["cpu_ticks"], "box2_rss_mb": round(main["rss_mb"], 1),
            "ffmpeg_ticks": sum(k["cpu_ticks"] for k in kids), "ffmpeg_rss_mb": round(sum(k["rss_mb"] for k in kids), 1),
            "ffmpeg_procs": len(kids)}


def gpu_load_pct() -> Optional[float]:
    for p in GPU_LOAD_PATHS:
        try:
            return int(Path(p).read_text().strip()) / 10.0
        except (OSError, ValueError):
            continue
    return None


def cpu_clock_ratio() -> Optional[float]:
    """Lowest current/maximum clock over the CPUs (below 1 under load can mean thermal throttling)."""
    ratios = []
    for d in Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq"):
        try:
            ratios.append(int((d / "scaling_cur_freq").read_text()) / int((d / "cpuinfo_max_freq").read_text()))
        except (OSError, ValueError, ZeroDivisionError):
            pass
    return round(min(ratios), 3) if ratios else None


class SystemSampler:
    """One system record per call; CPU percentages are over the time since the previous call."""

    def __init__(self, pid_getter=service_pid, pid_refresh_s: float = 300.0):
        self.pid_getter = pid_getter
        self.pid_refresh_s = pid_refresh_s
        self.pid: Optional[int] = None
        self.pid_checked = -math.inf
        self.prev: Optional[Dict[str, Any]] = None
        self.ticks_per_s = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100

    def service(self, now: float) -> Optional[int]:
        """The service's main PID, asked of systemd again only when the process is gone or every 5 minutes."""
        if self.pid and now - self.pid_checked < self.pid_refresh_s and os.path.exists(f"/proc/{self.pid}"):
            return self.pid
        self.pid, self.pid_checked = self.pid_getter(), now
        return self.pid

    @staticmethod
    def own_cpu_s() -> float:
        me, kids = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
        return me.ru_utime + me.ru_stime + kids.ru_utime + kids.ru_stime

    def __call__(self) -> Dict[str, Any]:
        now = time.monotonic()
        jiff = cpu_jiffies()
        pid = self.service(now)
        own = self.own_cpu_s()
        procs = stream_processes(pid)
        mem = meminfo()
        rec: Dict[str, Any] = {"t": round(time.time(), 1), "mono": round(now, 2), "temps": temps(),
                               "mem_available_mb": round(mem["MemAvailable"], 1) if "MemAvailable" in mem else None,
                               "mem_total_mb": round(mem["MemTotal"], 1) if "MemTotal" in mem else None,
                               "gpu_pct": gpu_load_pct(), "cpu_clock_ratio": cpu_clock_ratio()}
        try:
            rec["load"] = Path("/proc/loadavg").read_text().split()[:3]
        except OSError:
            pass
        for k in ("box2_rss_mb", "ffmpeg_rss_mb", "ffmpeg_procs"):
            if k in procs:
                rec[k] = procs[k]
        prev = self.prev
        if prev and now > prev["mono"]:  # the monitor itself, its commands included (100 = one core)
            rec["monitor_cpu_pct"] = round(100.0 * (own - prev["own"]) / (now - prev["mono"]), 3)
        if prev and jiff and prev.get("jiff"):
            busy, total = jiff[0] - prev["jiff"][0], jiff[1] - prev["jiff"][1]
            rec["cpu_pct"] = round(100.0 * busy / total, 1) if total > 0 else None
        if prev and procs and prev.get("pid") == pid:
            wall = now - prev["mono"]
            for k in ("box2", "ffmpeg"):
                d = procs[f"{k}_ticks"] - prev["procs"][f"{k}_ticks"]
                if wall > 0 and d >= 0:
                    rec[f"{k}_cpu_pct"] = round(100.0 * d / self.ticks_per_s / wall, 1)  # 100 = one core
        self.prev = {"mono": now, "jiff": jiff, "pid": pid, "procs": procs, "own": own}
        return rec


_P1_EVENTS_SEEN = {"total": 0}


def p1_compact(p1: Any) -> Optional[Dict[str, Any]]:
    """The P1 revision's lifetime timing, reduced for one sample: per path [count, >100 ms, >250 ms, worst ms],
    the counters, the start-up timeline, and the notable events only when new ones arrived (the stream keeps the
    first 40 and the latest 40). Keeps a 5-hour samples file small."""
    if not isinstance(p1, dict):
        return None
    paths = {}
    for name, st in (p1.get("paths") or {}).items():
        if isinstance(st, dict):
            over = st.get("over_ms") or {}
            paths[name] = [st.get("n"), over.get("100"), over.get("250"), st.get("worst_ms")]
    out = {"paths": paths, "counters": p1.get("counters") or {}, "startup": p1.get("startup") or {},
           "events_total": p1.get("events_total"), "since_s": p1.get("since_s"),
           "instrumentation_errors": p1.get("instrumentation_errors")}
    total = p1.get("events_total") or 0
    if total != _P1_EVENTS_SEEN["total"]:
        _P1_EVENTS_SEEN["total"] = total
        out["events"] = p1.get("events") or []
    return out


def sample(home: Path) -> Dict[str, Any]:
    st = cap.read_json(home / "status.json")
    auth = st.get("authority") if isinstance(st.get("authority"), dict) else {}
    flags = auth.get("authorities") if isinstance(auth.get("authorities"), dict) else {}
    sig = st.get("signal_integrity") if isinstance(st.get("signal_integrity"), dict) else {}
    show = st.get("show") if isinstance(st.get("show"), dict) else {}
    return {
        "t": round(time.time(), 1), "mono": round(time.monotonic(), 2),
        "state": st.get("state"), "since": st.get("since"), "restarts": st.get("restarts"),
        "last_error": st.get("last_error"),
        "mode": st.get("operating_mode"), "view": st.get("view"), "fps": st.get("fps"),
        "out_time": st.get("out_time"), "speed_60s": st.get("speed_60s"), "bitrate": st.get("bitrate"),
        "frame_clock": st.get("frame_clock"), "audio_health": st.get("audio_health"),
        "framed": bool(st.get("active_set_start_epoch")), "ptz": st.get("ptz"), "render": st.get("render"),
        "shot": st.get("shot"), "cadence": st.get("stream_cadence"),
        "authorities": {k: flags.get(k) for k in ROOM_FLAGS + ("local_recording",) if k in flags} or None,
        "on_air": auth.get("on_air"),
        "signal": {k: sig.get(k) for k in ("status", "mic_verified", "av_drift_ms", "mic_interruptions",
                                           "focus_sharpness") if k in sig} or None,
        "show": {k: show.get(k) for k in ("window_open", "requested_mode", "on_air_view", "verified") if k in show}
        or None,
        "ad_break": st.get("ad_shield_active"),
        "p1": p1_compact(st.get("p1_timing")),
    }


def installed_from(home: Path) -> Optional[str]:
    try:
        first = (home / "INSTALLED_FROM.txt").read_text().splitlines()[0]
    except (OSError, IndexError):
        return None
    m = re.search(r"from ([0-9a-f]{7,40})", first)
    return m.group(1) if m else "unknown"


# ------------------------------------------------------------------------------------------------ helpers

def _num(d: Any, key: str) -> Optional[float]:
    v = d.get(key) if isinstance(d, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def encoder_runs(samples: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Consecutive live samples of one encoder run (a run ends when ``since`` changes or the state drops)."""
    out: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    for s in samples:
        if s.get("state") == "live" and cur and s.get("since") == cur[-1].get("since"):
            cur.append(s)
            continue
        if cur:
            out.append(cur)
        cur = [s] if s.get("state") == "live" else []
    if cur:
        out.append(cur)
    return out


def trend_per_min(points: List[Tuple[float, float]]) -> Optional[float]:
    """Least-squares slope per minute of (monotonic seconds, value) points; None with fewer than 3."""
    if len(points) < 3:
        return None
    mx = sum(x for x, _ in points) / len(points)
    my = sum(y for _, y in points) / len(points)
    var = sum((x - mx) ** 2 for x, _ in points)
    return None if var <= 0 else round(60.0 * sum((x - mx) * (y - my) for x, y in points) / var, 2)


def pairs(samples: List[Dict[str, Any]]) -> Iterable[Tuple[Dict[str, Any], Dict[str, Any]]]:
    for run in encoder_runs(samples):
        yield from zip(run, run[1:])


def delta(a: Dict[str, Any], b: Dict[str, Any], group: str, key: str) -> Optional[float]:
    x, y = _num(a.get(group), key), _num(b.get(group), key)
    if x is None or y is None or y < x:
        return None  # not reported, or the counter restarted with a new encoder run
    return y - x


def room_audio(s: Dict[str, Any]) -> Optional[bool]:
    flags = s.get("authorities")
    return flags.get("room_audio") if isinstance(flags, dict) else None


def picture_windows(samples: List[Dict[str, Any]], window_s: float = 60.0) -> List[Dict[str, float]]:
    """New pictures and repeats per window of about a minute, from the frame-clock counters."""
    out = []
    for run in encoder_runs(samples):
        i = 0
        while i < len(run) - 1:
            j = i + 1
            while j < len(run) and run[j]["mono"] - run[i]["mono"] < window_s:
                j += 1
            if j >= len(run):
                break
            rend = delta(run[i], run[j], "frame_clock", "rendered")
            rep = delta(run[i], run[j], "frame_clock", "repeated")
            wall = run[j]["mono"] - run[i]["mono"]
            if rend is not None and rep is not None and rend + rep > 0:
                out.append({"t": run[i]["t"], "picture_fraction": rend / (rend + rep),
                            "pictures_per_s": rend / wall, "frames_per_s": (rend + rep) / wall})
            i = j
    return out


def classify_journal(events: List[str]) -> Dict[str, Any]:
    """Recoveries in the stream journal, by cause. ``problem:`` lines are the service restarting the
    encoder; the hotfix adds the watchdog's reason in parentheses."""
    watchdog, exits, other, planned = [], [], [], 0
    for e in events:
        if "VOD rollover" in e:
            planned += 1
            continue
        if "problem:" not in e:
            continue
        at = e.split()[0] if e.split() else ""
        if "no new video" in e:
            cls = ("encoder input blocked (FFmpeg not reading: output or encoder stalled)"
                   if "encoder input blocked" in e else
                   "renderer wrote no frame" if "renderer wrote no frame" in e else
                   "unclassified (message without the hotfix's detail)")
            watchdog.append({"at": at, "class": cls})
        elif "ffmpeg exited" in e:
            exits.append({"at": at, "message": cap.sanitize(e.split("problem:", 1)[1].strip())[:160]})
        else:
            other.append({"at": at, "message": cap.sanitize(e.split("problem:", 1)[1].strip())[:160]})
    classes: Dict[str, int] = {}
    for w in watchdog:
        classes[w["class"]] = classes.get(w["class"], 0) + 1
    return {"watchdog": watchdog, "watchdog_classes": classes, "encoder_exits": exits, "other": other,
            "planned_rollovers": planned}


def _median(xs: List[float]) -> Optional[float]:
    return round(statistics.median(xs), 1) if xs else None


def _p95(xs: List[float]) -> Optional[float]:
    if not xs:
        return None
    ys = sorted(xs)
    return round(ys[min(len(ys) - 1, int(0.95 * len(ys)))], 1)


# ------------------------------------------------------------------------------------------------ judging

def timing_report(samples: List[Dict[str, Any]], info) -> None:
    """The P1 revision's timing: the start-up timeline, every media path's lifetime totals and their change over
    the monitored interval, the scheduler's late wake-ups, and the notable events (stalls, catch-ups, resyncs,
    clock-mode changes, discards). Reported, never judged: the criteria above judge the outcomes."""
    runs = []
    for run in encoder_runs(samples):
        with_p1 = [s for s in run if isinstance(s.get("p1"), dict)]
        if not with_p1:
            continue
        first, last = with_p1[0]["p1"], with_p1[-1]["p1"]
        window = {}
        for name, now in (last.get("paths") or {}).items():
            was = (first.get("paths") or {}).get(name) or [0, 0, 0, None]
            window[name] = {"count": (now[0] or 0) - (was[0] or 0), "over_100ms": (now[1] or 0) - (was[1] or 0),
                            "over_250ms": (now[2] or 0) - (was[2] or 0)}
        events, seen = [], set()
        for s in with_p1:
            for ev in s["p1"].get("events") or []:
                key = (ev.get("t"), ev.get("kind"))
                if key not in seen:
                    seen.add(key)
                    events.append(ev)
        runs.append({
            "since": run[0].get("since"),
            "startup_s": last.get("startup"),
            "lifetime_paths": {k: {"count": v[0], "over_100ms": v[1], "over_250ms": v[2], "worst_ms": v[3]}
                               for k, v in (last.get("paths") or {}).items()},
            "monitored_paths": window,
            "events_total": last.get("events_total"), "events": events[:120],
            "instrumentation_errors": last.get("instrumentation_errors"),
        })
    if not runs:
        info("timing", "p1_timing", "not reported by this version", "the P1 revision reports it")
        return
    info("timing", "p1_timing", runs,
         "per encoder run: start-up timeline (seconds after the stream object was created), each media path's "
         "lifetime count / >100 ms / >250 ms / worst, the same counts over the monitored interval, and events. "
         "A stall before monitoring shows in the lifetime and the events, not in the interval")


def judge(samples: List[Dict[str, Any]], journal_events: List[str], ring: List[Dict[str, Any]],
          system: List[Dict[str, Any]], hours: float, kind: str = "endurance",
          expect_commit: Optional[str] = None, commit: Optional[str] = None,
          ring_pending: int = 0, ring_missing: int = 0) -> Dict[str, Any]:
    """`ring` holds analysed recording segments (analyse-ring); `ring_pending` counts segments listed during the
    run and not analysed yet, `ring_missing` those the ring overwrote before they could be analysed."""
    res: Dict[str, Dict[str, Any]] = {}
    smoke = kind == "smoke"
    pending_note = (f"{ring_pending} recording segments listed, not analysed yet: run `p1_endurance_monitor.py "
                    "analyse-ring <folder>` after 2:30 AM (decoding during the broadcast would load it)")

    def put(section, name, ok, value, need, result=None):
        if result is None:
            result = "NOT MEASURED" if ok is None else ("PASS" if ok else "FAIL")
        res[name] = {"section": section, "result": result, "value": value, "required": need}

    def info(section, name, value, note):
        res[name] = {"section": section, "result": "INFO", "value": value, "required": note}

    live = [s for s in samples if s.get("state") == "live"]
    span_h = (samples[-1]["mono"] - samples[0]["mono"]) / 3600.0 if len(samples) > 1 else 0.0
    journal = classify_journal(journal_events)

    # ---- pacing (repaired) -------------------------------------------------------------------------
    deficit, measured_pairs = 0.0, 0
    for a, b in pairs(samples):
        wall = b["mono"] - a["mono"]
        sp = cap.speed_between(a, b, wall)
        if sp is not None:
            deficit += wall * (1.0 - sp)
            measured_pairs += 1
    windows = [float(s["speed_60s"]) for s in live if isinstance(s.get("speed_60s"), (int, float))]
    window_s = 60
    if not windows:  # before the fix: 10-minute windows of out_time (status.json is up to ~1.5 s old)
        window_s = 600
        for run in encoder_runs(samples):
            i = 0
            while i < len(run):
                j = i
                while j < len(run) and run[j]["mono"] - run[i]["mono"] < window_s:
                    j += 1
                if j >= len(run):
                    break
                sp = cap.speed_between(run[i], run[j], run[j]["mono"] - run[i]["mono"])
                if sp is not None:
                    windows.append(sp)
                i = j
    put("pacing", "speed_every_window", (min(windows) >= MIN_SPEED) if windows else None,
        {"min": min(windows) if windows else None, "median": sorted(windows)[len(windows) // 2] if windows else None,
         "windows": len(windows), "window_s": window_s}, f"every {window_s} s window >= {MIN_SPEED}")
    put("pacing", "media_deficit", (deficit <= MAX_MEDIA_DEFICIT_S) if measured_pairs else None, round(deficit, 2),
        f"<= {MAX_MEDIA_DEFICIT_S} s behind real time over the run (resolution about 3 s)")
    fc_pairs = [(a, b) for a, b in pairs(samples) if delta(a, b, "frame_clock", "rendered") is not None]
    resets = sum(delta(a, b, "frame_clock", "resets") or 0 for a, b in fc_pairs)
    put("pacing", "frame_clock_resets", (resets == 0) if fc_pairs else None,
        resets if fc_pairs else "not reported by this version",
        "0 schedule resets (each is a stall over 1 s: picture and sound skip ahead)")
    spreads, offset_runs, before = [], [], []
    for run in encoder_runs(samples):
        pts = [(float(s["mono"]), _num(s.get("audio_health"), "av_writer_offset_ms")) for s in run
               if isinstance(s.get("mono"), (int, float))]
        pts = [(m, o) for m, o in pts if o is not None]
        if len(pts) >= 2:
            offs = [o for _, o in pts]
            spreads.append(max(offs) - min(offs))
            offset_runs.append({"since": run[0].get("since"), "first_ms": offs[0], "last_ms": offs[-1],
                                "spread_ms": max(offs) - min(offs), "trend_ms_per_min": trend_per_min(pts)})
        ah0 = run[0].get("audio_health")
        if isinstance(ah0, dict):
            # absolute counters at the first monitored sample: what happened between the process start
            # (initialization included) and the start of monitoring
            before.append({"since": run[0].get("since"),
                           **{k: _num(ah0, k) for k in ("mixer_resyncs", "write_stalls", "write_stall_s",
                                                        "mic_chunks_dropped", "mic_underruns")}})
    # The criterion is unchanged and strict: the spread (max - min) of the writer offset per encoder run.
    # The value also shows first, last and trend, because a spread is not a drift: the offset includes
    # frames queued inside FFmpeg, and an offset set before monitoring is already in the first sample.
    put("pacing", "av_offset_drift", (max(spreads) <= MAX_AV_OFFSET_DRIFT_MS) if spreads else None,
        {"worst_spread_ms": max(spreads) if spreads else None, "encoder_runs": len(spreads), "runs": offset_runs},
        f"sound and picture written in step: spread <= {MAX_AV_OFFSET_DRIFT_MS:.0f} ms per encoder run "
        "(spread, with first, last and trend reported)")
    # Dec 12: a constant 0.4 s lead passed the spread test above. The level is now bounded too, at every
    # monitored live sample. Both are writer offsets (what the program wrote into the encoder's two pipes):
    # neither shows what a viewer hears and sees; the encoded sync probe (av_sync_probe) measures that.
    levels = [o for o in (_num(s.get("audio_health"), "av_writer_offset_ms") for s in live) if o is not None]
    worst_level = max(levels, key=abs) if levels else None
    outside = [o for o in levels if abs(o) > MAX_AV_OFFSET_LEVEL_MS]
    put("pacing", "av_offset_level", (not outside) if levels else None,
        {"worst_ms": worst_level, "samples": len(levels), "samples_outside": len(outside)} if levels
        else "not reported by this version",
        f"every monitored sample's writer offset within +/-{MAX_AV_OFFSET_LEVEL_MS:.0f} ms "
        "(writer offset only: the encoded A/V sync is measured separately with av_sync_probe)")

    # ---- audio (repaired) --------------------------------------------------------------------------
    ah_pairs = [(a, b) for a, b in pairs(samples) if delta(a, b, "audio_health", "samples_written") is not None]
    room_pairs = [(a, b) for a, b in ah_pairs if room_audio(a) is not False and room_audio(b) is not False]
    chunks = sum(delta(a, b, "audio_health", "samples_written") for a, b in room_pairs) / CHUNK_SAMPLES
    drops = sum(delta(a, b, "audio_health", "mic_chunks_dropped") or 0 for a, b in room_pairs)
    under = sum(delta(a, b, "audio_health", "mic_underruns") or 0 for a, b in room_pairs)
    room_s = sum(b["mono"] - a["mono"] for a, b in room_pairs)
    if not ah_pairs:
        for name in ("mic_drops", "mic_underruns"):
            put("audio", name, None, "not reported by this version", "the P1 fix reports it")
    elif chunks < 1:
        for name in ("mic_drops", "mic_underruns"):
            put("audio", name, None, "room audio was never on air",
                "measure during a public mode (the show window, or `box2-stream rehearse --public 15`)")
    else:
        put("audio", "mic_drops", drops / chunks <= MAX_DROP_FRACTION,
            {"dropped": int(drops), "chunks": int(chunks), "room_audio_minutes": round(room_s / 60.0, 1)},
            f"<= {MAX_DROP_FRACTION:.1%} of microphone chunks discarded")
        put("audio", "mic_underruns", under / chunks <= MAX_UNDERRUN_FRACTION, int(under),
            f"<= {MAX_UNDERRUN_FRACTION:.1%} (each is a 50 ms gap in live speech)")
    # The production standard while a performer is on stage: no discarded chunk, no gap, no microphone outage.
    # (The CI bench test tolerates one 50 ms gap on shared GitHub runners; that tolerance is test-only.)
    set_pairs = [(a, b) for a, b in room_pairs if a.get("framed") and b.get("framed") and a.get("mode") == b.get("mode")]
    events = []
    for a, b in room_pairs:
        d = delta(a, b, "audio_health", "mic_chunks_dropped") or 0
        u = delta(a, b, "audio_health", "mic_underruns") or 0
        i = delta(a, b, "signal", "mic_interruptions") or 0
        if d or u or i:
            events.append({"utc": datetime.fromtimestamp(b["t"], timezone.utc).strftime("%H:%M:%S"),
                           "dropped": int(d), "underruns": int(u), "interruptions": int(i),
                           "in_set": bool(a.get("framed") and b.get("framed"))})
    need_sets = ("0 discarded microphone chunks, 0 underruns (50 ms gaps) and 0 microphone interruptions while a "
                 "performer is framed: the production standard; the CI bench's one-gap tolerance does not apply")
    if not ah_pairs:
        put("audio", "mic_in_sets", None, "not reported by this version", need_sets)
    elif not set_pairs:
        if smoke:
            info("audio", "mic_in_sets", "no performer framed", "judged on the show night, during real sets")
        else:
            put("audio", "mic_in_sets", None, "no performer was framed while room audio was on air", need_sets)
    else:
        sd = sum(delta(a, b, "audio_health", "mic_chunks_dropped") or 0 for a, b in set_pairs)
        su = sum(delta(a, b, "audio_health", "mic_underruns") or 0 for a, b in set_pairs)
        si = sum(delta(a, b, "signal", "mic_interruptions") or 0 for a, b in set_pairs)
        put("audio", "mic_in_sets", sd == 0 and su == 0 and si == 0,
            {"set_minutes": round(sum(b["mono"] - a["mono"] for a, b in set_pairs) / 60.0, 1), "dropped": int(sd),
             "underruns": int(su), "mic_interruptions": int(si),
             "events": [e for e in events if e["in_set"]][:20]}, need_sets)
    info("audio", "mic_events", {"count": len(events), "first": events[:20]},
         "every sample interval in which microphone audio was discarded, ran dry or lost its source (UTC)")
    resync = sum(delta(a, b, "audio_health", "mixer_resyncs") or 0 for a, b in ah_pairs)
    put("audio", "mixer_resyncs", (resync == 0) if ah_pairs else None,
        int(resync) if ah_pairs else "not reported by this version",
        "0 during monitoring (each drops sound time: a stall over 0.25 s in 5e74895, over 1 s in the P1 revision)")
    # P1 revision: why microphone chunks were discarded or withheld, over the monitored interval.
    cause_keys = ("mic_dropped_after_open", "mic_dropped_mixer_late", "mic_dropped_steady", "mic_reader_opens",
                  "mic_withheld_revoked", "mic_withheld_source", "mic_withheld_view", "mixer_catchups")
    if ah_pairs and any(isinstance((b.get("audio_health") or {}).get("mic_dropped_steady"), (int, float))
                        for _, b in ah_pairs):
        info("audio", "mic_discard_causes",
             {k: int(sum(delta(a, b, "audio_health", k) or 0 for a, b in ah_pairs)) for k in cause_keys},
             "discards by cause (within 2 s of the reader opening / the mixer late / neither) and chunks withheld "
             "because room audio was revoked, the source changed or the view changed: withheld audio is a "
             "privacy refusal, not a discard, and is not counted in mic_drops")
    else:
        info("audio", "mic_discard_causes", "not reported by this version", "the P1 revision reports the causes")
    info("audio", "audio_counters_before_monitoring", before or "not reported by this version",
         "absolute counters at each encoder run's first sample: start-up events the interval criteria cannot "
         "see; any non-zero value needs an explanation before acceptance")
    def ring_put(section, name, ok, value, need, result=None):
        """A recording criterion: INFO in the smoke test until analysed; NOT MEASURED with the reason otherwise."""
        if ok is None and result is None and ring_pending:
            value = pending_note
        if ok is None and result is None and smoke:
            info(section, name, value, need + " (not part of the pre-show decision)")
        else:
            put(section, name, ok, value, need, result=result)

    rings = [r for r in ring if isinstance(r.get("audio"), dict) and "dropouts" in r["audio"]]
    holes = [r for r in rings if r["audio"].get("dropouts")]
    ring_put("audio", "ring_audio_clean", (not holes) if rings else None,
             {"segments_checked": len(rings), "segments_with_dropouts": len(holes),
              "dropouts": sum(r["audio"]["dropouts"] for r in holes)},
             "0 digital-silence holes in the sampled recording segments")
    lat = [_num(s.get("signal"), "av_drift_ms") for s in live if room_audio(s)]
    lat = [x for x in lat if x is not None]
    info("audio", "mic_queue_latency_ms", {"median": _median(lat), "max": max(lat) if lat else None},
         "microphone queue depth while room audio is on air (above ~150 ms the queue is backing up)")

    # ---- picture ------------------------------------------------------------------------------------
    rend = sum(delta(a, b, "frame_clock", "rendered") or 0 for a, b in fc_pairs)
    rep = sum(delta(a, b, "frame_clock", "repeated") or 0 for a, b in fc_pairs)
    worst_ms = max((_num(s.get("frame_clock"), "worst_render_ms") or 0.0 for s in live), default=None)
    if fc_pairs and rend + rep > 0:
        put("picture", "repeat_fraction", rep / (rend + rep) <= MAX_REPEAT_FRACTION,
            {"repeated": int(rep), "frames_sent": int(rend + rep), "fraction": round(rep / (rend + rep), 4),
             "worst_render_ms": worst_ms}, f"<= {MAX_REPEAT_FRACTION:.0%} of frames sent are repeats")
    else:
        put("picture", "repeat_fraction", None, "not reported by this version", "the P1 fix reports it")
    pw = picture_windows(samples)
    nominal = next((float(s["render"]["fps"]) for s in live if isinstance(s.get("render"), dict)
                    and isinstance(s["render"].get("fps"), (int, float))), None)
    if pw:
        worst = min(pw, key=lambda w: w["picture_fraction"])
        put("picture", "worst_minute_pictures", worst["picture_fraction"] >= MIN_WINDOW_PICTURE_FRACTION,
            {"picture_fraction": round(worst["picture_fraction"], 4),
             "pictures_per_s": round(worst["pictures_per_s"], 2), "nominal_fps": nominal,
             "at_utc": datetime.fromtimestamp(worst["t"], timezone.utc).strftime("%H:%M:%S"),
             "median_pictures_per_s": round(statistics.median(w["pictures_per_s"] for w in pw), 2),
             "minutes": len(pw)},
            f"every minute: >= {MIN_WINDOW_PICTURE_FRACTION:.0%} of frames sent are new pictures")
    else:
        put("picture", "worst_minute_pictures", None, "not reported by this version", "the P1 fix reports it")
    pics = [r for r in ring if isinstance(r.get("picture"), dict) and r["picture"].get("frames")]
    on_air = [r for r in pics if r.get("room_video")]
    if on_air:
        worst_r = max(on_air, key=lambda r: r["picture"].get("repeat_fraction", 0.0))
        low = [r for r in on_air if 1.0 - r["picture"].get("repeat_fraction", 0.0) < MIN_RING_PICTURE_FRACTION]
        ring_put("picture", "ring_picture_repeats", None,
            {"segments": len(on_air), "segments_below": len(low),
             "lowest_picture_fraction": round(1.0 - worst_r["picture"]["repeat_fraction"], 4),
             "lowest_segment": worst_r.get("file")},
            f"camera area, room on air: >= {MIN_RING_PICTURE_FRACTION:.0%} new pictures per segment "
            "(catches a camera that delivers fewer pictures than the broadcast rate; a still, denoised "
            "scene can read as repeated, so a low segment needs a look)",
            result="PASS" if not low else "REVIEW")
        frozen = [r for r in on_air if r["picture"].get("freezes")]
        ring_put("picture", "ring_freezes", None,
            {"segments_with_freezes": len(frozen),
             "longest_s": max((r["picture"].get("longest_freeze_s", 0.0) for r in frozen), default=0.0),
             "files": [r.get("file") for r in frozen][:10]},
            f"no camera-area freeze of {cap.FREEZE_MIN_S:.0f} s or more while the room is on air "
            "(look at a flagged segment on the Jetson: an empty, perfectly still stage can read as frozen)",
            result="PASS" if not frozen else "REVIEW")
    else:
        for name in ("ring_picture_repeats", "ring_freezes"):
            ring_put("picture", name, None, "no recording segment sampled while the room camera was on air",
                     "sampled from the local recording ring while the room is on air")
    vid = [r for r in ring if isinstance(r.get("video"), dict) and "timestamp_gaps" in r["video"]]
    gaps = [r for r in vid if r["video"].get("timestamp_gaps")]
    ring_put("picture", "ring_video_gaps", (not gaps) if vid else None,
             {"segments_checked": len(vid), "segments_with_gaps": len(gaps)}, "0 timestamp gaps in sampled segments")
    dec = [r for r in ring if isinstance(r.get("decode"), dict) and "decode_error_lines" in r["decode"]]
    bad = [r for r in dec if r["decode"].get("decode_error_lines")]
    ring_put("picture", "ring_decode_errors", (not bad) if dec else None,
             {"segments_checked": len(dec), "segments_with_errors": len(bad)}, "0 decode errors in sampled segments")
    if ring_missing:
        info("picture", "ring_overwritten", ring_missing,
             "segments the 12-hour ring overwrote before analyse-ring reached them (not measured)")

    # ---- start-up and media-path timing (P1 revision) ------------------------------------------------
    timing_report(samples, info)

    # ---- watchdog (unresolved) ---------------------------------------------------------------------
    put("watchdog", "watchdog_stalls", not journal["watchdog"],
        {"count": len(journal["watchdog"]), "by_cause": journal["watchdog_classes"],
         "events": journal["watchdog"][:20]},
        "0 in this run. Zero is the absence of a stall in this run, not a repair: the class stays open")
    put("watchdog", "other_recoveries", not (journal["encoder_exits"] or journal["other"]),
        {"encoder_exits": journal["encoder_exits"][:10], "other": journal["other"][:10]},
        "0 encoder exits or other service recoveries")
    ws = sum(delta(a, b, "audio_health", "write_stalls") or 0 for a, b in ah_pairs)
    wss = sum(delta(a, b, "audio_health", "write_stall_s") or 0 for a, b in ah_pairs)
    info("watchdog", "audio_write_stalls", {"count": int(ws), "seconds": round(wss, 2)} if ah_pairs else
         "not reported by this version",
         "the encoder not taking audio for a while: an early sign of the output stalls behind the watchdog")

    # ---- continuity ----------------------------------------------------------------------------------
    need_h = hours * 0.98
    put("continuity", "duration", span_h >= need_h if samples else None, round(span_h, 3),
        f">= {hours:g} h" if not smoke else f">= {hours * 60:g} min")
    put("continuity", "always_live", len(live) == len(samples) if samples else None,
        f"{len(live)}/{len(samples)} samples live", "every sample live")
    sinces = {s.get("since") for s in live if s.get("since")}
    restarts = {s.get("restarts") for s in samples if s.get("restarts") is not None}
    allowed = 1 + journal["planned_rollovers"]
    put("continuity", "no_restarts", (len(sinces) <= allowed and len(restarts) <= 1) if samples else None,
        {"encoder_runs": len(sinces), "planned_vod_rollovers": journal["planned_rollovers"],
         "restart_counter_values": sorted(restarts)}, "one encoder run (plus any scheduled VOD rollover)")
    tee = [e for e in journal_events if "Slave muxer" in e or "ffmpeg:" in e]
    put("continuity", "no_encoder_errors", not tee, len(tee), "0 FFmpeg error lines")

    # ---- resources -----------------------------------------------------------------------------------
    hot = max((max(s.get("temps", {}).values(), default=0.0) for s in system), default=None)
    zones: Dict[str, float] = {}
    for s in system:
        for k, v in (s.get("temps") or {}).items():
            zones[k] = max(zones.get(k, v), v)
    put("resources", "temperature", (hot < MAX_TEMP_C) if hot else None,
        {"hottest_c": hot, "by_zone_max": zones}, f"< {MAX_TEMP_C} C")
    avail = [s["mem_available_mb"] for s in system if isinstance(s.get("mem_available_mb"), (int, float))]
    total = next((s["mem_total_mb"] for s in system if isinstance(s.get("mem_total_mb"), (int, float))), None)
    put("resources", "memory_headroom",
        (min(avail) >= MIN_MEM_AVAILABLE_FRACTION * total) if (avail and total) else None,
        {"min_available_mb": min(avail) if avail else None, "total_mb": total},
        f">= {MIN_MEM_AVAILABLE_FRACTION:.0%} of memory available at all times")
    rss = [(s["mono"], (s.get("box2_rss_mb") or 0.0) + (s.get("ffmpeg_rss_mb") or 0.0)) for s in system
           if isinstance(s.get("box2_rss_mb"), (int, float)) and isinstance(s.get("mono"), (int, float))]
    growth = None
    if rss and rss[-1][0] - rss[0][0] >= 80 * 60:
        t0, t1 = rss[0][0], rss[-1][0]
        early = [m for t, m in rss if t0 + 600 <= t <= t0 + 2400]
        late = [m for t, m in rss if t >= t1 - 1800]
        if early and late:
            growth = round(statistics.median(late) - statistics.median(early), 1)
    if smoke:
        info("resources", "memory_growth", growth, "judged in the five-hour run, not the smoke test")
    else:
        put("resources", "memory_growth", (growth <= MAX_RSS_GROWTH_MB) if growth is not None else None,
            {"growth_mb": growth, "first_mb": rss[0][1] if rss else None, "last_mb": rss[-1][1] if rss else None},
            f"stream service + FFmpeg memory grows <= {MAX_RSS_GROWTH_MB:.0f} MB from the first to the last half hour")
    cpu = [s["cpu_pct"] for s in system if isinstance(s.get("cpu_pct"), (int, float))]
    box2 = [s["box2_cpu_pct"] for s in system if isinstance(s.get("box2_cpu_pct"), (int, float))]
    ff = [s["ffmpeg_cpu_pct"] for s in system if isinstance(s.get("ffmpeg_cpu_pct"), (int, float))]
    gpu = [s["gpu_pct"] for s in system if isinstance(s.get("gpu_pct"), (int, float))]
    clk = [s["cpu_clock_ratio"] for s in system if isinstance(s.get("cpu_clock_ratio"), (int, float))]
    info("resources", "cpu", {"all_cpus_pct": {"median": _median(cpu), "p95": _p95(cpu), "max": max(cpu, default=None)},
                              "stream_service_pct_of_one_core": {"median": _median(box2), "p95": _p95(box2)},
                              "ffmpeg_pct_of_one_core": {"median": _median(ff), "p95": _p95(ff)}},
         "recorded; the pacing and picture criteria decide whether the load is too high")
    own = [s["monitor_cpu_pct"] for s in system if isinstance(s.get("monitor_cpu_pct"), (int, float))]
    info("resources", "monitor_overhead", {"pct_of_one_core": {"median": _median(own), "max": max(own, default=None)}},
         "this monitor's own CPU use, its commands included (it decodes nothing during the broadcast)")
    info("resources", "gpu_and_clock", {"gpu_pct": {"median": _median(gpu), "max": max(gpu, default=None)},
                                        "lowest_cpu_clock_ratio": min(clk, default=None)},
         "a clock ratio well below 1 under load with high temperatures suggests thermal throttling")

    # ---- privacy (device-reported) -------------------------------------------------------------------
    priv, entered = [], None
    for s in samples:  # skip the first 5 s of a private stretch: status fields settle within about 2 s
        if s.get("mode") not in PRIVATE_MODES:
            entered = None
            continue
        entered = s["mono"] if entered is None else entered
        if s["mono"] - entered >= 5.0:
            priv.append(s)
    leaks = [s for s in priv if isinstance(s.get("authorities"), dict)
             and any(s["authorities"].get(k) for k in ROOM_FLAGS)]
    mic_on = [s for s in priv if isinstance(s.get("signal"), dict) and s["signal"].get("mic_verified")]
    if priv:
        put("privacy", "private_mode_isolated", not leaks and not mic_on,
            {"private_samples": len(priv), "samples_with_room_on_air": len(leaks),
             "samples_with_microphone_verified": len(mic_on)},
            "in private modes the device reports no room picture, room sound, captions or tracking on air")
    elif smoke:
        put("privacy", "private_mode_isolated", None, "no private-mode sample",
            "switch to `box2-stream private` for two minutes during the smoke test")
    else:
        info("privacy", "private_mode_isolated", "private mode not used in this run",
             "exercised in the smoke test; the show itself stays public")

    # ---- info ----------------------------------------------------------------------------------------
    if expect_commit:
        put("info", "installed_revision", bool(commit) and commit.startswith(expect_commit), commit or "unknown",
            f"INSTALLED_FROM.txt names {expect_commit}")
    else:
        info("info", "installed_revision", commit or "unknown", "from INSTALLED_FROM.txt")
    framed = sum(1 for s in samples if s.get("framed"))
    shots = sorted({s["shot"] for s in samples if isinstance(s.get("shot"), str)})
    ptz_moves = len({json.dumps(s["ptz"], sort_keys=True) for s in samples if isinstance(s.get("ptz"), dict)})
    info("info", "camera_direction_seen", {"samples_with_performer_framed": framed, "shots": shots,
                                           "ptz_commands_seen": ptz_moves},
         "automated framing keeps working during sets (watch it on the phone)")
    paths = sorted({json.dumps(s["render"], sort_keys=True) for s in samples if isinstance(s.get("render"), dict)})
    info("info", "render_path", [json.loads(x) for x in paths] or "not reported by this version",
         "high-res ingest (4K decode, 1080p at 15 fps) is the heavier load")
    modes: List[str] = []
    for s in samples:
        key = f"{s.get('mode')}/{s.get('view')}"
        if not modes or modes[-1] != key:
            modes.append(key)
    info("info", "programming_transitions", {"sequence": modes[:40], "transitions": max(0, len(modes) - 1),
                                             "ad_break_samples": sum(1 for s in samples if s.get("ad_break"))},
         "mode/view changes seen (standby, show start, sets, breaks, show end)")
    rates = [s.get("bitrate") for s in live if isinstance(s.get("bitrate"), str)]
    kbps = []
    for r in rates:
        m = re.match(r"\s*([0-9.]+)kbits/s", r)
        if m:
            kbps.append(float(m.group(1)))
    info("info", "output_bitrate_kbps", {"median": _median(kbps), "min": min(kbps, default=None)},
         "FFmpeg's reported output bitrate")

    sections = {}
    for key, title in SECTIONS:
        items = [v["result"] for v in res.values() if v["section"] == key]
        sections[key] = {"title": title, "verdict": verdict_of(items)}
    overall = verdict_of([v["result"] for v in res.values()])
    return {"kind": kind, "verdict": overall, "sections": sections, "criteria": res,
            "note": "device-side only; acceptance also needs the manual checks, the off-network phone checks and "
                    "the Twitch VOD analysis (docs/runbooks/BROADCAST_RELIABILITY.md)"}


def verdict_of(results: List[str]) -> str:
    judged = [r for r in results if r != "INFO"]
    if not judged:
        return "INFO"
    if "FAIL" in judged:
        return "FAIL"
    if any(r in ("REVIEW", "NOT MEASURED") for r in judged):
        return "INCOMPLETE"
    return "PASS"


# ------------------------------------------------------------------------------------------------ running

def monitor(args, kind: str, hours: float, every_s: float, ring_every_s: float, sys_every_s: float) -> Path:
    home = Path(args.box2_home).expanduser()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out).expanduser() if args.out else Path.home() / f"box2-p1-{kind}-{stamp}"
    out.mkdir(parents=True, exist_ok=False)
    os.chmod(out, 0o700)
    clips = Path(cap.read_json(home / "config.json").get("clip_dir") or "/mnt/ssd/box2-clips").expanduser()
    started = datetime.now(timezone.utc)
    meta = {"kind": kind, "hours": hours, "started_utc": started.isoformat(timespec="seconds"),
            "installed_from": installed_from(home), "expect_commit": getattr(args, "expect_commit", None) or None,
            "ring_dir": str(clips / "ring")}
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    system = getattr(args, "system_sampler", None) or SystemSampler()
    end_mono = time.monotonic() + hours * 3600.0
    next_ring = next_sys = 0.0
    last: Dict[str, Any] = {}
    with (out / "samples.jsonl").open("a") as fs, (out / "ring.jsonl").open("a") as fr, \
            (out / "system.jsonl").open("a") as fy:
        while time.monotonic() < end_mono:
            prev, last = last, sample(home)
            fs.write(json.dumps(cap.redact(last)) + "\n")
            fs.flush()
            now = time.monotonic()
            if now >= next_sys:
                fy.write(json.dumps(system()) + "\n")
                fy.flush()
                next_sys = now + sys_every_s
            if now >= next_ring and (clips / "ring").is_dir():
                seg = newest_closed_segment(clips / "ring")
                if seg is not None:  # listed only: decoding waits for analyse-ring, after the show
                    flags = [s.get("authorities") or {} for s in (prev, last)]
                    entry = {"t": round(time.time(), 1), "file": seg[0], "mtime": seg[1], "bytes": seg[2],
                             "mode": last.get("mode"), "framed": bool(last.get("framed")),
                             "room_video": all(f.get("room_video") for f in flags)}
                    fr.write(json.dumps(cap.redact(entry)) + "\n")
                    fr.flush()
                next_ring = now + ring_every_s
            time.sleep(every_s)
    since = started.strftime("%Y-%m-%d %H:%M:%S UTC")
    raw = run_readonly(["journalctl", "--user", "-u", "box2-stream.service", "--since", since, "--no-pager",
                        "-o", "short-iso"], timeout=120)
    patterns = tuple(cap.JOURNAL_PATTERNS) + EXTRA_JOURNAL_PATTERNS
    (out / "journal_events.txt").write_text(cap.sanitize(
        "\n".join(ln for ln in raw.splitlines() if any(p in ln for p in patterns))))
    return out


def newest_closed_segment(ring: Path) -> Optional[Tuple[str, float, int]]:
    """(name, mtime, bytes) of the second-newest segment (the newest is still being written); one scandir."""
    found = []
    try:
        with os.scandir(ring) as it:
            for e in it:
                if e.name.startswith("seg_") and e.name.endswith(".ts"):
                    st = e.stat()
                    found.append((st.st_mtime, e.name, st.st_size))
    except OSError:
        return None
    if len(found) < 2:
        return None
    found.sort()
    mtime, name, size = found[-2]
    return name, round(mtime, 3), size


def ny_minute() -> int:
    t = _now().astimezone(cap._zone())
    return t.hour * 60 + t.minute


def in_window(minute: Optional[int] = None) -> bool:
    m = ny_minute() if minute is None else minute
    return m >= WINDOW_START or m < WINDOW_END


def analyse_ring(out: Path) -> int:
    """After the show: decode the segments listed during the run, one at a time, at the lowest priority."""
    if in_window():
        print("REFUSED: decoding recordings loads the Jetson; it is not started between 8:30 PM and 2:30 AM "
              "New York. Run it after 2:30 AM (the ring keeps about 12 hours).")
        return 2
    meta = cap.read_json(out / "meta.json")
    ring_dir = Path(meta.get("ring_dir") or "")
    listed = load_jsonl(out / "ring.jsonl")
    done_path = out / "ring-analysis.jsonl"
    done = {(r.get("file"), r.get("mtime")) for r in load_jsonl(done_path)}
    todo = [e for e in listed if (e.get("file"), e.get("mtime")) not in done and "mtime" in e]
    if not meta.get("ring_dir") or not ring_dir.is_dir():
        print(f"FAIL: the recording ring folder of this run is not available ({meta.get('ring_dir')})")
        return 1
    cap.low_impact()
    analysed = missing = 0
    started = time.monotonic()
    with done_path.open("a") as f:
        for n, e in enumerate(todo, 1):
            if in_window():
                print(f"STOPPED at 8:30 PM New York with {len(todo) - n + 1} segments left; run it again after "
                      "2:30 AM (finished ones are kept).")
                break
            seg = ring_dir / str(e["file"])
            rec = dict(e)
            try:
                before = seg.stat().st_mtime
            except OSError:
                before = None
            if before is None or abs(before - float(e["mtime"])) > SEGMENT_MTIME_TOLERANCE_S:
                rec["missing"] = "overwritten by the ring" if before is not None else "deleted"
                missing += 1
            else:
                rec.update(cap.analyse_file(seg))
                try:
                    after = seg.stat().st_mtime
                except OSError:
                    after = None
                if after != before:  # rewritten while it was being read
                    rec = dict(e, missing="overwritten while analysed")
                    missing += 1
                else:
                    analysed += 1
            f.write(json.dumps(cap.redact(rec)) + "\n")
            f.flush()
            print(f"  {n}/{len(todo)} {e['file']}: {rec.get('missing') or 'analysed'}", flush=True)
    print(f"analysed {analysed}, not available {missing}, in {time.monotonic() - started:.0f} s "
          "(one FFmpeg thread, lowest priority)\n")
    return report(out, float(meta.get("hours") or 0.0))


def run(args) -> int:
    out = monitor(args, "endurance", args.hours, args.every_s, args.ring_every_s, 60.0)
    return report(out, args.hours)


def smoke(args) -> int:
    out = monitor(args, "smoke", args.minutes / 60.0, min(args.every_s, 5.0), 60.0, 10.0)
    (out / "manual_checks.md").write_text(MANUAL_CHECKS)
    code = report(out, args.minutes / 60.0)
    print(f"\nNow do the manual checks and record each result in {out / 'manual_checks.md'}")
    return code


MANUAL_CHECKS = """# P1 smoke test: manual checks (docs/runbooks/P1_INSTALL_DAY.md, CP7)

Write PASS, FAIL or NOT RUN after each, with what you saw. Watch on a phone OFF the venue Wi-Fi, on the
Twitch channel, at Source quality. Only people who agreed to be on air may be in the room while the
public rehearsal is on.

1. Continuous microphone: talk at the stage microphone for 2 minutes. No choppy, skipped or missing
   syllables on the phone.                                                                    Result:
2. Real-time pacing: the phone stays at the live edge for 10 minutes: no loading spinner, and a clock
   held up to the camera matches a real clock within the stream delay.                        Result:
3. Audio/video sync: clap three times in view of the camera. On the phone, sound and picture of each
   clap line up. Then `box2-stream clip 60s smoke-clap` (with the `s`: a bare 60 means 60 minutes)
   and check the clip on the Jetson (it stays private).                                       Result:
4. Automated camera direction and optical presets: walk onto the stage, move, walk off. The camera
   frames you, follows, and goes back to its resting view. The Reolink app's preset list (16, 17, 18
   and the others) is the same as in your screenshot from before the install.                Result:
5. Standby and scheduled transitions: `box2-stream show status` says READY; the public rehearsal ends
   back in standby on its own (or with `box2-stream done`); at 9:00 PM the show goes on air (checked
   at the start of the endurance test).                                                       Result:
6. Recording and privacy isolation: `box2-stream record start`, 60 s, `box2-stream record stop`;
   `box2-stream sessions` lists the recording. Then `box2-stream private` for 2 minutes: the phone shows
   house programming only (no room picture, no room sound); `box2-stream mode` says private; the NVR,
   camera SD card and cloud are not recording the room (Reolink app). Then `box2-stream auto`.   Result:
7. Programming transitions: `box2-stream dj ad-now` plays a house spot and returns; music, ticker and
   the standby and stage screens change with no frozen picture and no gap in the sound.       Result:
"""


def status(args) -> int:
    home = Path(args.box2_home).expanduser()
    s = cap.redact(sample(home))
    sysrec = SystemSampler()()
    raw = run_readonly(["journalctl", "--user", "-u", "box2-stream.service", "--since", "12 hours ago", "--no-pager",
                        "-o", "short-iso"], timeout=60)
    journal = classify_journal([ln for ln in raw.splitlines() if "problem:" in ln or "VOD rollover" in ln])
    active = run_readonly(["systemctl", "--user", "is-active", "box2-stream.service"], timeout=10).strip()
    record = {"service": active.splitlines()[0] if active else "unknown", "installed_from": installed_from(home),
              "status": s, "system": sysrec,
              "last_12h": {"watchdog_stalls": len(journal["watchdog"]), "by_cause": journal["watchdog_classes"],
                           "encoder_exits": len(journal["encoder_exits"]), "other_recoveries": len(journal["other"]),
                           "planned_rollovers": journal["planned_rollovers"]}}
    if args.json:
        print(json.dumps(record, indent=1))
        return 0
    fc, ah = s.get("frame_clock") or {}, s.get("audio_health") or {}
    sent = (fc.get("rendered") or 0) + (fc.get("repeated") or 0)
    rep_pct = f"{100.0 * (fc.get('repeated') or 0) / sent:.2f} %" if sent else "n/a"
    render = s.get("render") or {}
    hot = max((sysrec.get("temps") or {}).values(), default=None)
    lines = [
        f"BOX 2 broadcast status (read-only), {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')}",
        f"  installed from     {record['installed_from'] or 'no INSTALLED_FROM.txt'}",
        f"  service            {record['service']}; state {s.get('state')} since {s.get('since')}; "
        f"restarts {s.get('restarts')}; last error {s.get('last_error') or 'none'}",
        f"  mode / view        {s.get('mode')} / {s.get('view')}; on air: {s.get('on_air')}",
        f"  speed (60 s)       {s.get('speed_60s') or 'not reported'} (1.00 = real time); encoded {s.get('out_time')}; "
        f"bitrate {s.get('bitrate')}",
        f"  frames             rendered {fc.get('rendered', '-')}, repeated {fc.get('repeated', '-')} ({rep_pct}), "
        f"schedule resets {fc.get('resets', '-')}, worst render {fc.get('worst_render_ms', '-')} ms",
        f"  render path        {render.get('size', '?')} at {render.get('fps', '?')} fps; "
        f"high-res ingest {render.get('high_res_ingest', '?')}",
        f"  audio (since start) mic discards {ah.get('mic_chunks_dropped', '-')}, underruns {ah.get('mic_underruns', '-')}, "
        f"mixer resyncs {ah.get('mixer_resyncs', '-')}, A/V writer offset {ah.get('av_writer_offset_ms', '-')} ms, "
        f"audio write stalls {ah.get('write_stalls', '-')} ({ah.get('write_stall_s', '-')} s)",
        f"  last 12 h          watchdog stalls {record['last_12h']['watchdog_stalls']} {journal['watchdog_classes'] or ''}; "
        f"encoder exits {record['last_12h']['encoder_exits']}; other recoveries {record['last_12h']['other_recoveries']}; "
        f"planned VOD rollovers {record['last_12h']['planned_rollovers']}",
        f"  resources          memory available {sysrec.get('mem_available_mb')} of {sysrec.get('mem_total_mb')} MB; "
        f"stream service {sysrec.get('box2_rss_mb', '-')} MB + FFmpeg {sysrec.get('ffmpeg_rss_mb', '-')} MB; "
        f"load {' '.join(sysrec.get('load', []))}; GPU {sysrec.get('gpu_pct', '-')} %; hottest {hot} C",
        "  (counters are totals since the encoder started; 'smoke' and 'run' judge them over time)",
    ]
    print("\n".join(lines))
    return 0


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
    meta = cap.read_json(out / "meta.json")
    kind = meta.get("kind") or "endurance"
    hours = float(meta.get("hours") or hours)
    events = (out / "journal_events.txt").read_text().splitlines() if (out / "journal_events.txt").exists() else []
    listed = load_jsonl(out / "ring.jsonl")
    done = load_jsonl(out / "ring-analysis.jsonl")
    analysed = [r for r in done if "missing" not in r]
    seen = {(r.get("file"), r.get("mtime")) for r in done}
    # Folders from before the light/expensive split hold their analyses in ring.jsonl itself.
    analysed += [r for r in listed if "mtime" not in r and isinstance(r.get("audio"), dict)]
    pending = sum(1 for r in listed if "mtime" in r and (r.get("file"), r.get("mtime")) not in seen)
    result = judge(load_jsonl(out / "samples.jsonl"), events, analysed,
                   load_jsonl(out / "system.jsonl"), hours, kind=kind, expect_commit=meta.get("expect_commit"),
                   commit=meta.get("installed_from"), ring_pending=pending,
                   ring_missing=sum(1 for r in done if "missing" in r))
    (out / "report.json").write_text(json.dumps(result, indent=1))
    title = "P1 smoke test (automated part)" if kind == "smoke" else "P1 endurance"
    lines = [f"# {title}: {result['verdict']}", ""]
    for key, sec in result["sections"].items():
        lines += [f"## {sec['title']}: {sec['verdict']}", ""]
        for name, v in result["criteria"].items():
            if v["section"] == key:
                lines.append(f"- **{v['result']}** {name}: {json.dumps(v['value'])} (required: {v['required']})")
        lines.append("")
    lines += [result["note"]]
    (out / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if result["verdict"] == "PASS" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="P1 broadcast status, smoke test and five-hour endurance (read-only)")
    ap.add_argument("command", nargs="?", default="run", choices=("run", "smoke", "status", "report",
                                                                  "analyse-ring"))
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--hours", type=float, default=5.0)
    ap.add_argument("--minutes", type=float, default=15.0, help="smoke test length")
    ap.add_argument("--every-s", type=float, default=10.0)
    ap.add_argument("--ring-every-s", type=float, default=300.0)
    ap.add_argument("--box2-home", default="~/box2-stream")
    ap.add_argument("--out", default="")
    ap.add_argument("--expect-commit", default="", help="fail unless INSTALLED_FROM.txt names this commit")
    ap.add_argument("--json", action="store_true", help="status: print the record as JSON")
    args = ap.parse_args(argv)
    if args.command == "report":
        if not args.folder:
            ap.error("report needs the folder")
        return report(Path(args.folder).expanduser(), args.hours)
    if args.command == "status":
        return status(args)
    if args.command == "analyse-ring":
        if not args.folder:
            ap.error("analyse-ring needs the folder")
        return analyse_ring(Path(args.folder).expanduser())
    try:
        os.nice(10)  # the monitor yields to the broadcast
    except OSError:
        pass
    if args.command == "smoke":
        m = ny_minute()
        if in_window(m) or m + args.minutes + 1 > SMOKE_END_BY:
            print(f"REFUSED: a {args.minutes:g}-minute smoke test started now would not end by 8:15 PM New York, "
                  "which leaves a rollback (it must start by 8:20 PM) no time. Run it on another afternoon.")
            return 2
        return smoke(args)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
