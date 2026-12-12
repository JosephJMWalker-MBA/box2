#!/usr/bin/env python3
"""P1 broadcast reliability: read-only evidence for a live set with choppy audio and buffering (owner-run).

Run it on the Jetson. It changes nothing: it starts, stops or restarts no service, moves no camera, and
writes only into a new folder in your home directory.

    python3 p1_broadcast_capture.py                                  # Dec 7 2026, 21:30-23:30 ET (the set)
    python3 p1_broadcast_capture.py --date 2026-12-07 --from 21:30 --to 23:30 --set-start 21:46
    python3 p1_broadcast_capture.py --copy-media --copy-private      # also keep the set's local media/captions
    python3 p1_broadcast_capture.py analyse ~/Downloads/twitch-vod.mp4   # measure any recording
    python3 p1_broadcast_capture.py nvr-list                         # the NVR's recordings for the window
    python3 p1_broadcast_capture.py nvr-download --stream main       # copy them (outside show hours)
    python3 p1_broadcast_capture.py --date 2026-12-11 --from 20:30 --to 23:00 --set-start 21:00 \
        --gap 21:10:24-21:17:02 --gap 21:48:19-21:49:25             # also line up the records around gaps

The capture folder ``~/box2-p1-evidence-<UTC>/`` holds:

* ``shareable/`` (also packed as ``.tar.gz``): ``summary.md``, the stream-service journal for the window
  (redacted), the delivery measurements (``speed_probe.json``: encoded media seconds per wall second, from two
  readings of ``status.json`` a minute apart), status, signal-integrity and audit records for the window,
  set timings (no names), caption timing (start, end and word count, never the words), the session
  ledger's sessions (ids, kinds, states and times only), an inventory and analysis of local recordings that
  overlap the window, system load and temperatures, the delivery-related settings and the deployed file
  hashes; with ``--gap`` also ``gaps.md``, which lines up tracking, framing, microphone, view and caption
  records around each caption gap (see ``gap_correlate.py``);
* ``private/`` (never packed; mode 700): with ``--copy-media`` copies of the ring segments, saved clips and
  session media that overlap the window; with ``--copy-private`` the live-caption lines for the window.
  Keep it on a private disk. Recordings and captions can contain a performer's material.

``analyse`` measures a media file (a Twitch VOD download, an NVR export, a ring segment): duration, decode
errors, digital-silence dropouts inside the audio, and video timestamp gaps. ``nvr-list`` and
``nvr-download`` use the NVR's own read-only Search and Download commands with the stream service's NVR
login; they are untested against your NVR, so the Reolink app's Playback > Download remains the reference
way to export footage.
"""
from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
import os
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from m0_capture import run_readonly  # noqa: E402
from sanitize import sanitize  # noqa: E402

TZ = "America/New_York"
UNITS = ("box2-stream.service", "box2-console.service")
JOURNAL_PATTERNS = (
    "no new video", "restarting", "problem:", "ffmpeg:", "Slave muxer", "tee", "Authority:", "view transition",
    "streaming", "recovered", "reconnect", "Camera", "camera", "mic", "Mic", "FAIL-CLOSED", "STAGE_MIC",
    "Traceback", "Error", "error", "onstage set", "P2 shot", "optical", "rollover", "SHOW START", "Show start",
    "4K", "ingest", "Stage Director",
)
STATUS_KEYS = ("state", "since", "updated", "restarts", "last_error", "operating_mode", "view", "frame", "fps",
               "bitrate", "out_time", "speed_60s", "frame_clock", "audio_health", "signal_integrity", "ptz",
               "mode", "stream_cadence", "mic_authority", "mic_gated", "music_playing", "clip_buffer", "render")
CONFIG_KEYS = ("stream_mode", "output_width", "output_height", "output_fps", "bitrate", "bitrate_1080p",
               "nvr_channel", "nvr_stream", "enable_clip_buffer", "clip_segment_seconds", "clip_segment_wrap",
               "live_captions_enabled", "asr_model", "chessheat_enabled", "radio_control_enabled",
               "stage_mic_enabled", "enable_live_optical_shot_moves", "gate_mic_offstage", "offstage_mic_scale",
               "mute_mic_in_privacy", "mic_gain",
               "scheduled_refresh_hours", "vod_refresh_hours", "show_start", "layouts")
AUDIT_KEYS = {"ts_utc", "ts_local", "event", "mode", "reason", "previous", "previous_reason", "view", "command",
              "origin", "kind", "state", "verified", "problems", "latency_s", "changes"}
SET_KEYS = ("type", "start_epoch", "end_epoch", "duration_s")
# The session ledger: never titles, notes, subjects, consent references or who authorized it.
SESSION_COLUMNS = ("id", "kind", "state", "privacy", "origin", "created_epoch", "started_epoch", "ended_epoch",
                   "planned_end_epoch", "end_reason", "interrupted", "transcript_state")
CAPTION_GAP_S = 20.0
# ab97b31's defaults when config.json does not set them (box2_stream.py: clip_segment_seconds 15, wrap 2880).
DEPLOYED_SEGMENT_S = 15.0
ROOM_AUDIO_OFF_MODES = ("off", "private", "standby", "private_rehearsal")
MEDIA_EXTS = (".ts", ".mp4", ".flv", ".mkv", ".m4a", ".wav")
DROPOUT_DBFS = -75.0      # digital silence: what a mixer underrun or a lost audio packet leaves
PRESENT_DBFS = -50.0      # audio around a dropout (a real room never sits below this for long)


def _zone():
    from zoneinfo import ZoneInfo
    return ZoneInfo(TZ)


# None: FFmpeg's default, which decodes on every core. low_impact() sets 1 for analysis on the Jetson, so a
# measurement never competes with the broadcast's encoder and renderer for more than a fraction of one core.
FFMPEG_THREADS: Optional[int] = None


def low_impact() -> None:
    """One FFmpeg decoding/filter thread and the lowest CPU priority for everything this process runs."""
    global FFMPEG_THREADS
    FFMPEG_THREADS = 1
    try:
        os.nice(19 - os.nice(0))
    except OSError:
        pass


def _limit() -> List[str]:
    return ["-threads", str(FFMPEG_THREADS), "-filter_threads", str(FFMPEG_THREADS)] if FFMPEG_THREADS else []


def _ffmpeg() -> str:
    return shutil.which("ffmpeg") or "/usr/bin/ffmpeg"


def _ffprobe() -> str:
    return shutil.which("ffprobe") or "/usr/bin/ffprobe"


def read_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


SECRET_KEY_PARTS = ("password", "passwd", "secret", "token", "twitch_key", "stream_key", "api_key", "apikey",
                    "credential")
IDENTITY_KEY_WORDS = {"user", "email", "phone", "ip", "mac", "subject", "performer"}


def redact(obj: Any) -> Any:
    """Redact a JSON-able structure value by value (sanitizing serialized JSON text could break it)."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            key = str(k).lower()
            hidden = any(p in key for p in SECRET_KEY_PARTS) or bool(IDENTITY_KEY_WORDS & set(key.split("_")))
            out[k] = "<hidden>" if hidden and v not in (None, "", [], {}) else redact(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return sanitize(obj)
    return obj


def out_time_s(value: Any) -> Optional[float]:
    try:
        h, m, s = str(value).split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    except (ValueError, AttributeError):
        return None


def speed_between(a: Dict[str, Any], b: Dict[str, Any], wall_s: float) -> Optional[float]:
    """Encoded media seconds per wall second between two status readings of the same encoder."""
    oa, ob = out_time_s(a.get("out_time")), out_time_s(b.get("out_time"))
    if oa is None or ob is None or wall_s <= 0 or ob < oa or a.get("since") != b.get("since"):
        return None
    return round((ob - oa) / wall_s, 4)


def ring_speed(segments: List[Dict[str, Any]], segment_s: float) -> Optional[float]:
    """Media per wall second from consecutive ring segments: each holds segment_s of media and is closed
    when the next one starts, so the spacing of their modification times is the wall time it took.

    segment_s must be the deployed value (config, else ab97b31's default of 15 s): the Dec 12 capture
    assumed 10 s and reported 0.665 for an encoder running at 1.0. A segment ends on the first keyframe
    after its boundary (every 2 s at ab97b31), so single spans vary; their average does not."""
    times = sorted(s["mtime"] for s in segments if s.get("mtime"))
    if len(times) < 4 or segment_s <= 0:
        return None
    spans = [b - a for a, b in zip(times, times[1:]) if 0 < b - a < segment_s * 4]
    if len(spans) < 3:
        return None
    return round(segment_s * len(spans) / sum(spans), 4)


# ------------------------------------------------------------------------------------------ media analysis

def mode_changes(path: Path) -> List[Tuple[float, str]]:
    """(epoch, mode) for every mode the audit log records being entered, the service start included."""
    out: List[Tuple[float, str]] = []
    if not path.exists():
        return out
    with path.open(errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("event") not in ("mode_change", "service_start"):
                continue
            if not isinstance(e.get("mode"), str) or not isinstance(e.get("ts_utc"), str):
                continue
            try:
                out.append((datetime.fromisoformat(e["ts_utc"].replace("Z", "+00:00")).timestamp(), e["mode"]))
            except ValueError:
                continue
    return sorted(out)


def mode_at(changes: List[Tuple[float, str]], epoch: float) -> str:
    """The mode in effect at an instant; a change stamped at that instant is already in effect."""
    mode = "unknown"
    for ts, m in changes:
        if ts > epoch:
            break
        mode = m
    return mode


def status_by_mode(integ: List[Dict[str, Any]], changes: List[Tuple[float, str]]) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    for e in integ:
        ts = e.get("timestamp_epoch")
        mode = mode_at(changes, float(ts)) if isinstance(ts, (int, float)) else "unknown"
        code = str(e.get("status_code") or e.get("status") or "?")
        out.setdefault(mode, {})
        out[mode][code] = out[mode].get(code, 0) + 1
    return out


def audio_dropouts(path: Path, max_seconds: Optional[float] = None) -> Dict[str, Any]:
    """Runs of digital silence (20 ms to 1 s) with audio on both sides: what choppy delivery leaves behind.
    Natural pauses in a room keep a noise floor and are not counted."""
    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", *_limit(), "-i", str(path)]
    if max_seconds:
        cmd += ["-t", str(max_seconds)]
    cmd += ["-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "pipe:1"]
    try:
        pcm = subprocess.run(cmd, capture_output=True, timeout=3600, stdin=subprocess.DEVNULL).stdout
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"error": type(exc).__name__}
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    win = 80  # 10 ms at 8 kHz
    levels = []
    for w in range(len(samples) // win):
        seg = samples[w * win:(w + 1) * win]
        rms = math.sqrt(sum(s * s for s in seg) / win) / 32768.0
        levels.append(20.0 * math.log10(max(rms, 1e-7)))
    return dropouts_from_levels(levels, window_s=0.01) | {"audio_s": round(len(samples) / 8000.0, 2)}


def dropouts_from_levels(levels: List[float], window_s: float = 0.01) -> Dict[str, Any]:
    runs: List[Dict[str, float]] = []
    i, n = 0, len(levels)
    while i < n:
        if levels[i] < DROPOUT_DBFS:
            j = i
            while j < n and levels[j] < DROPOUT_DBFS:
                j += 1
            length = (j - i) * window_s
            before = levels[max(0, i - 5):i]
            after = levels[j:j + 5]
            if (0.02 <= length <= 1.0 and before and after and max(before) > PRESENT_DBFS
                    and max(after) > PRESENT_DBFS):
                runs.append({"at_s": round(i * window_s, 2), "length_s": round(length, 3)})
            i = j
        else:
            i += 1
    total = n * window_s
    return {"dropouts": len(runs), "dropout_s": round(sum(r["length_s"] for r in runs), 2),
            "dropouts_per_min": round(len(runs) / (total / 60.0), 2) if total >= 60 else None,
            "first_dropouts": runs[:20]}


def video_timing(path: Path) -> Dict[str, Any]:
    """Video packet timestamp gaps (frozen or missing pictures) and the nominal frame interval."""
    try:
        out = subprocess.run([_ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "packet=pts_time", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=3600, stdin=subprocess.DEVNULL).stdout
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"error": type(exc).__name__}
    return timing_from_pts(parse_pts(out))


def parse_pts(text: str) -> List[float]:
    """ffprobe's csv lines (some versions end each with a comma); N/A and blanks are skipped."""
    pts = []
    for field in text.replace(",", "\n").split():
        try:
            pts.append(float(field))
        except ValueError:
            pass
    return sorted(pts)


def timing_from_pts(pts: List[float]) -> Dict[str, Any]:
    if len(pts) < 10:
        return {"video_packets": len(pts)}
    deltas = sorted(b - a for a, b in zip(pts, pts[1:]) if b > a)
    if not deltas:
        return {"video_packets": len(pts)}
    nominal = deltas[len(deltas) // 2]
    gaps = [(a, b - a) for a, b in zip(pts, pts[1:]) if b - a > max(0.25, 3 * nominal)]
    return {"video_packets": len(pts), "nominal_frame_s": round(nominal, 4),
            "video_fps": round(1.0 / nominal, 2) if nominal else None,
            "timestamp_gaps": len(gaps), "longest_gap_s": round(max((g for _, g in gaps), default=0.0), 3),
            "first_gaps": [{"at_s": round(a, 2), "gap_s": round(g, 3)} for a, g in gaps[:20]]}


FREEZE_NOISE = "-60dB"       # freezedetect: a picture that changes by less than this is the same picture
FREEZE_MIN_S = 1.0
# mpdecimate drops a frame only when no 8x8 block of it changed by more than about one grey level per pixel:
# an exact repeat (encoded as skipped blocks) goes, a live camera picture with its sensor noise stays.
REPEAT_FILTER = "mpdecimate=hi=64:lo=64:frac=0"
_PTS_TIME = re.compile(r"pts_time:\s*(-?[0-9.]+)")
_FREEZE = re.compile(r"lavfi\.freezedetect\.freeze_(start|duration|end):\s*(-?[0-9.]+)")


def picture_changes(path: Path, max_seconds: Optional[float] = None, window_s: float = 60.0,
                    timeout_s: float = 4 * 3600.0) -> Dict[str, Any]:
    """Repeated and frozen pictures in the centre half of the frame, the camera's area (the ticker, clock and
    logo sit at the edges and keep moving when the camera picture does not).

    * repeats: frames identical to the one before (see REPEAT_FILTER). The P1 frame clock repeats the last
      picture when rendering falls behind, and a camera that delivers fewer pictures than the broadcast rate
      leaves repeats too: neither shows in the stream's speed, which stays at real time. A still, heavily
      denoised scene can read as repeated, so a high value is a reason to look at the recording.
    * freezes: the picture stays the same for FREEZE_MIN_S or longer.
    """
    vf = f"crop=iw/2:ih/2,showinfo,freezedetect=n={FREEZE_NOISE}:d={FREEZE_MIN_S},{REPEAT_FILTER},showinfo"
    cmd = [_ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "info", *_limit(), "-i", str(path)]
    if max_seconds:
        cmd += ["-t", str(max_seconds)]
    cmd += ["-map", "0:v:0", "-vf", vf, "-f", "null", "-"]
    every: Dict[int, int] = {}
    kept: Dict[int, int] = {}
    first = last = None
    freezes: List[Dict[str, float]] = []
    open_freeze = None
    deadline = time.monotonic() + timeout_s
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                text=True, errors="replace")
    except OSError as exc:
        return {"error": type(exc).__name__}
    try:
        for line in proc.stderr:
            if time.monotonic() > deadline:
                proc.kill()
                return {"error": "TimeoutExpired"}
            if "Parsed_showinfo_" in line:
                m = _PTS_TIME.search(line)
                if not m:
                    continue
                t = float(m.group(1))
                first = t if first is None else first
                last = t
                bucket = int((t - first) // window_s)
                into = every if "Parsed_showinfo_1 " in line else kept if "Parsed_showinfo_4 " in line else None
                if into is not None:
                    into[bucket] = into.get(bucket, 0) + 1
                continue
            m = _FREEZE.search(line)
            if m:
                key, value = m.group(1), float(m.group(2))
                if key == "start":
                    open_freeze = {"at_s": value}
                elif key == "duration" and open_freeze is not None:
                    open_freeze["length_s"] = value
                elif key == "end" and open_freeze is not None:
                    open_freeze.setdefault("length_s", value - open_freeze["at_s"])
                    freezes.append(open_freeze)
                    open_freeze = None
        proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        proc.stderr.close()
    if open_freeze is not None and last is not None:  # still frozen when the recording ends
        open_freeze["length_s"] = max(0.0, last - open_freeze["at_s"])
        freezes.append(open_freeze)
    for f in freezes:
        f["at_s"] = round(f["at_s"] - (first or 0.0), 2)
        f["length_s"] = round(f["length_s"], 2)
    return picture_summary(every, kept, freezes, window_s)


def picture_summary(every: Dict[int, int], kept: Dict[int, int], freezes: List[Dict[str, float]],
                    window_s: float = 60.0) -> Dict[str, Any]:
    frames, pictures = sum(every.values()), sum(kept.values())
    if not frames:
        return {"frames": 0}
    windows = [(b, kept.get(b, 0) / n) for b, n in sorted(every.items()) if n >= 10]
    worst = min(windows, key=lambda w: w[1]) if windows else None
    return {"frames": frames, "pictures": pictures, "repeat_fraction": round(1.0 - pictures / frames, 4),
            "windows": len(windows), "window_s": window_s,
            "worst_window": {"at_s": worst[0] * window_s, "picture_fraction": round(worst[1], 4)} if worst else None,
            "freezes": len(freezes), "frozen_s": round(sum(f["length_s"] for f in freezes), 2),
            "longest_freeze_s": round(max((f["length_s"] for f in freezes), default=0.0), 2),
            "first_freezes": freezes[:20]}


def decode_errors(path: Path) -> Dict[str, Any]:
    try:
        res = subprocess.run([_ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", *_limit(), "-i", str(path),
                              "-f", "null", "-"], capture_output=True, text=True, timeout=3600,
                             stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"error": type(exc).__name__}
    lines = [ln for ln in res.stderr.splitlines() if ln.strip()]
    return {"decode_error_lines": len(lines), "first_errors": [sanitize(ln)[:200] for ln in lines[:10]]}


def probe_media(path: Path) -> Dict[str, Any]:
    try:
        out = subprocess.run([_ffprobe(), "-v", "error", "-show_entries",
                              "stream=codec_type,codec_name,width,height,sample_rate,channels,avg_frame_rate,duration",
                              "-show_entries", "format=duration,bit_rate", "-of", "json", str(path)],
                             capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL).stdout
        info = json.loads(out or "{}")
    except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
        return {"error": type(exc).__name__}
    streams = []
    for s in info.get("streams", []):
        streams.append({k: s.get(k) for k in ("codec_type", "codec_name", "width", "height", "sample_rate",
                                               "channels", "avg_frame_rate", "duration") if s.get(k) is not None})
    fmt = info.get("format", {})
    return {"duration_s": round(float(fmt.get("duration") or 0.0), 2), "bit_rate": fmt.get("bit_rate"),
            "streams": streams}


def analyse_file(path: Path, deep: bool = True) -> Dict[str, Any]:
    res: Dict[str, Any] = {"file": path.name, "bytes": path.stat().st_size}
    res.update(probe_media(path))
    if deep:
        res["audio"] = audio_dropouts(path)
        res["video"] = video_timing(path)
        res["decode"] = decode_errors(path)
        res["picture"] = picture_changes(path)
    return res


# ------------------------------------------------------------------------------------------------ capture

class Capture:
    def __init__(self, args):
        self.args = args
        self.home = Path(args.box2_home).expanduser()
        cfg = read_json(self.home / "config.json")
        self.cfg = cfg
        self.clips = Path(args.clips or cfg.get("clip_dir") or ("/mnt/ssd/box2-clips" if Path("/mnt/ssd").exists()
                                                                 else str(self.home / "clips"))).expanduser()
        day = datetime.strptime(args.date, "%Y-%m-%d").date()
        zone = _zone()
        def at(hm: str, base=day) -> datetime:
            h, m = (int(x) for x in hm.split(":"))
            return datetime(base.year, base.month, base.day, h, m, tzinfo=zone)
        self.start = at(args.from_)
        end = at(args.to)
        if end <= self.start:
            end = at(args.to, day + timedelta(days=1))
        self.end = end
        self.set_start = at(args.set_start) if args.set_start else None
        if self.set_start and self.set_start < self.start:
            self.set_start = at(args.set_start, day + timedelta(days=1))
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.out = Path(args.out).expanduser() if args.out else Path.home() / f"box2-p1-evidence-{stamp}"
        self.share = self.out / "shareable"
        self.private = self.out / "private"
        self.facts: Dict[str, Any] = {}

    def in_window(self, epoch: Optional[float]) -> bool:
        return epoch is not None and self.start.timestamp() <= float(epoch) <= self.end.timestamp()

    def write(self, name: str, data: Any) -> None:
        path = self.share / name
        # Everything shareable is redacted, structured records included: status.json's last_error can carry
        # the RTMP URL with the stream key, integrity records can carry addresses.
        path.write_text(sanitize(data) if isinstance(data, str) else json.dumps(redact(data), indent=1, default=str))
        os.chmod(path, 0o600)

    def write_lines(self, name: str, records: List[Any]) -> None:
        path = self.share / name
        path.write_text("".join(json.dumps(redact(r), default=str) + "\n" for r in records))
        os.chmod(path, 0o600)

    # --- sources
    def journal(self) -> None:
        since = self.start.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        until = self.end.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        parts, events = [], []
        for unit in UNITS:
            raw = run_readonly(["journalctl", "--user", "-u", unit, "--since", since, "--until", until,
                                "--no-pager", "-o", "short-iso"], timeout=120)
            parts.append(f"===== {unit}\n{raw}")
            events += [ln for ln in raw.splitlines() if any(p in ln for p in JOURNAL_PATTERNS)]
        self.write("journal.txt", "\n".join(parts))
        self.write("journal_events.txt", "\n".join(events))
        self.facts["journal_event_lines"] = len(events)
        self.facts["watchdog_restarts"] = sum("no new video" in ln for ln in events)
        self.facts["ffmpeg_error_lines"] = sum("ffmpeg:" in ln for ln in events)
        self.facts["tee_slave_failures"] = sum("Slave muxer" in ln for ln in events)

    def status_and_speed(self) -> None:
        path = self.home / "status.json"
        first = read_json(path)
        self.write("status.json", {k: first.get(k) for k in STATUS_KEYS if k in first})
        probe: Dict[str, Any] = {"method": "two readings of status.json out_time, wall clock between them"}
        if self.args.speed_probe_s > 0 and first.get("state") == "live":
            w0 = time.monotonic()
            time.sleep(self.args.speed_probe_s)
            second = read_json(path)
            wall = time.monotonic() - w0
            probe.update(first_out_time=first.get("out_time"), second_out_time=second.get("out_time"),
                         wall_s=round(wall, 1), speed=speed_between(first, second, wall),
                         speed_60s_reported=second.get("speed_60s"), fps=second.get("fps"),
                         frame_clock=second.get("frame_clock"), audio_health=second.get("audio_health"))
        else:
            probe["skipped"] = "stream not live" if first.get("state") != "live" else "--speed-probe-s 0"
        self.facts["speed_now"] = probe.get("speed")
        self.write("speed_probe.json", probe)

    # The deployed integrity log stamps each record with ``timestamp_epoch``.
    def jsonl_window(self, path: Path, keys=None,
                     ts_keys=("timestamp_epoch", "epoch", "ts", "ts_epoch", "start_epoch"), end_key=None):
        out = []
        if not path.exists():
            return None
        with path.open(errors="replace") as fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                ts = next((e.get(k) for k in ts_keys if isinstance(e.get(k), (int, float))), None)
                if ts is None and isinstance(e.get("ts_utc"), str):
                    try:
                        ts = datetime.fromisoformat(e["ts_utc"].replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        ts = None
                end_ts = e.get(end_key) if end_key else None
                if isinstance(end_ts, (int, float)) and ts is not None:
                    # an interval (a set) belongs to the window if it overlaps it
                    if end_ts < self.start.timestamp() or ts > self.end.timestamp():
                        continue
                elif not self.in_window(ts):
                    continue
                out.append({k: v for k, v in e.items() if k in keys} if keys else e)
        return out

    def records(self) -> None:
        integ = self.jsonl_window(self.clips / "integrity.jsonl")
        if integ is None:
            self.facts["integrity"] = "no integrity.jsonl"
        else:
            safe = [{k: v for k, v in e.items() if not isinstance(v, str) or len(v) < 120} for e in integ]
            self.write_lines("integrity_window.jsonl", safe)
            drift = [e.get("av_drift_ms") for e in integ if isinstance(e.get("av_drift_ms"), (int, float))]
            statuses: Dict[str, int] = {}
            for e in integ:
                code = str(e.get("status_code") or e.get("status") or "?")
                statuses[code] = statuses.get(code, 0) + 1
            by_mode = status_by_mode(integ, mode_changes(self.home / "audit.jsonl"))
            self.facts["integrity"] = {
                "records": len(integ), "status_codes": statuses, "status_codes_by_authority_mode": by_mode,
                # The authority turns room audio off in these modes, so the microphone is not taken and the
                # monitor reports it as interrupted: expected there, a fault only in a public mode.
                "mic_interrupted_while_room_audio_on": sum(n for m, codes in by_mode.items()
                                                           if m not in ROOM_AUDIO_OFF_MODES and m != "unknown"
                                                           for c, n in codes.items() if c == "STAGE_MIC_INTERRUPTED"),
                # av_drift_ms in the deployed code is (mic queue chunks - 2) * 50: 150 means the 5-chunk queue was
                # full, i.e. the mixer was not keeping up and microphone audio was being thrown away.
                "mic_queue_full_fraction": round(sum(1 for d in drift if d >= 150) / len(drift), 3) if drift else None,
            }
        audit = self.jsonl_window(self.home / "audit.jsonl", keys=AUDIT_KEYS)
        if audit is not None:
            self.write_lines("audit_window.jsonl", audit)
            self.facts["audit_events"] = len(audit)
        sets = self.jsonl_window(self.clips / "sets.jsonl", keys=set(SET_KEYS), end_key="end_epoch")
        if sets is not None:
            self.write("sets_window.json", sets)
            self.facts["sets_in_window"] = [{"start": datetime.fromtimestamp(s["start_epoch"], _zone()).strftime("%H:%M:%S"),
                                             "duration_s": s.get("duration_s")} for s in sets if "start_epoch" in s]
        caps = self.jsonl_window(self.clips / "captions.jsonl", ts_keys=("start_epoch", "end_epoch", "epoch", "ts"))
        self.facts["caption_lines_in_window"] = None if caps is None else len(caps)
        if caps is not None:
            timing = sorted(({"start_epoch": c.get("start_epoch"), "end_epoch": c.get("end_epoch"),
                              "words": len(str(c.get("text") or "").split())} for c in caps
                             if isinstance(c.get("start_epoch"), (int, float))), key=lambda c: c["start_epoch"])
            self.write_lines("caption_timing_window.jsonl", timing)
            gaps = []
            for prev, nxt in zip(timing, timing[1:]):
                gap = float(nxt["start_epoch"]) - float(prev.get("end_epoch") or prev["start_epoch"])
                if gap >= CAPTION_GAP_S:
                    gaps.append({"from": datetime.fromtimestamp(float(prev.get("end_epoch") or prev["start_epoch"]),
                                                                _zone()).strftime("%H:%M:%S"),
                                 "to": datetime.fromtimestamp(float(nxt["start_epoch"]), _zone()).strftime("%H:%M:%S"),
                                 "s": round(gap, 1)})
            self.facts["caption_gaps_over_20s"] = gaps
        if caps and self.args.copy_private:
            p = self.private / "captions_window.jsonl"
            p.write_text("\n".join(json.dumps(c) for c in caps) + "\n")
            os.chmod(p, 0o600)

    def sessions(self) -> None:
        """The session ledger, read from a private copy (SQLite never opens the live file), ids and states only."""
        import sqlite3
        sess_dir = Path((self.cfg.get("sessions") or {}).get("dir") or (self.clips.parent / "box2-sessions"))
        db = sess_dir.expanduser() / "sessions.db"
        if not db.exists():
            self.facts["sessions"] = f"no ledger at {db.name}"
            return
        tmp = self.private / ".ledger-copy"
        tmp.mkdir(mode=0o700)
        try:
            for suffix in ("", "-wal"):
                src = Path(str(db) + suffix)
                if src.exists():
                    shutil.copyfile(src, tmp / ("sessions.db" + suffix))
            con = sqlite3.connect(f"file:{tmp / 'sessions.db'}?mode=ro", uri=True)
            try:
                have = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
                cols = [c for c in SESSION_COLUMNS if c in have]
                since = self.start.timestamp() - 48 * 3600
                rows = con.execute(f"SELECT {', '.join(cols)} FROM sessions WHERE created_epoch >= ? "
                                   "ORDER BY created_epoch", (since,)).fetchall()
                total = con.execute("SELECT kind, state, COUNT(*) FROM sessions GROUP BY kind, state").fetchall()
            finally:
                con.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        recent = [dict(zip(cols, r)) for r in rows]
        for r in recent:
            for k in ("created_epoch", "started_epoch", "ended_epoch", "planned_end_epoch"):
                if isinstance(r.get(k), (int, float)):
                    r[k.replace("_epoch", "_local")] = datetime.fromtimestamp(r[k], _zone()).isoformat(timespec="seconds")
        self.write("sessions_recent.json", {"since_hours_before_window": 48, "sessions": recent,
                                            "all_time_by_kind_and_state": [list(t) for t in total]})
        self.facts["sessions"] = {"created_since_48h_before_window": len(recent),
                                  "public_in_window": sum(1 for r in recent if "public" in str(r.get("kind"))
                                                          and self.in_window(r.get("created_epoch")))}

    def gaps(self) -> None:
        if not getattr(self.args, "gap", None):
            return
        import gap_correlate
        data = gap_correlate.load_folder(self.share)
        day = datetime.strptime(self.args.date, "%Y-%m-%d").date()
        results = [gap_correlate.correlate(data, *gap_correlate.parse_gap(g, day)) for g in self.args.gap]
        self.write("gaps.md", gap_correlate.render(results, data["have"]))
        self.write("gaps.json", results)
        self.facts["gap_verdicts"] = {r["gap"]: r["verdict"] for r in results}

    def media(self) -> None:
        found: List[Dict[str, Any]] = []
        roots = [("ring", self.clips / "ring"), ("saved", self.clips / "saved")]
        sess_dir = Path((self.cfg.get("sessions") or {}).get("dir") or (self.clips.parent / "box2-sessions"))
        roots.append(("sessions", sess_dir))
        seg_cfg = self.cfg.get("clip_segment_seconds")
        seg_s = float(seg_cfg) if isinstance(seg_cfg, (int, float)) and seg_cfg > 0 else DEPLOYED_SEGMENT_S
        ring_all = []
        for kind, root in roots:
            if not root.is_dir():
                continue
            for p in sorted(root.rglob("*")):
                if not p.is_file() or p.suffix.lower() not in MEDIA_EXTS:
                    continue
                st = p.stat()
                if kind == "ring":
                    ring_all.append({"mtime": st.st_mtime})
                # A file overlaps the window if it was written during it (or covers it: long files end later).
                if not (self.start.timestamp() <= st.st_mtime <= self.end.timestamp() + 4 * 3600):
                    continue
                found.append({"kind": kind, "path": p, "mtime": st.st_mtime, "bytes": st.st_size,
                              "when": "in" if st.st_mtime <= self.end.timestamp() else "after"})
        self.facts["ring_speed_recent"] = ring_speed(ring_all, seg_s)
        self.facts["ring_segment_seconds"] = {"value": seg_s,
                                              "source": "config" if isinstance(seg_cfg, (int, float)) and seg_cfg > 0
                                              else "ab97b31 default"}
        if ring_all:
            oldest = min(r["mtime"] for r in ring_all)
            # A segment's mtime is when it closed, so it holds media from about seg_s before that.
            self.facts["ring_coverage"] = {
                "oldest_segment_closed": datetime.fromtimestamp(oldest, _zone()).isoformat(timespec="seconds"),
                "newest_segment_closed": datetime.fromtimestamp(max(r["mtime"] for r in ring_all),
                                                                _zone()).isoformat(timespec="seconds"),
                "window_start_still_in_ring": oldest - seg_s <= self.start.timestamp(),
                "window_end_still_in_ring": oldest - seg_s <= self.end.timestamp()}
        else:
            self.facts["ring_coverage"] = None
        report = []
        for item in found[: self.args.max_media]:
            entry = {"kind": item["kind"], "name": item["path"].name, "bytes": item["bytes"], "when": item["when"],
                     "written": datetime.fromtimestamp(item["mtime"], _zone()).isoformat(timespec="seconds")}
            if self.args.analyse_media:
                entry.update(analyse_file(item["path"]))
            report.append(entry)
            if self.args.copy_media:
                dest = self.private / "media" / item["kind"] / item["path"].name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item["path"], dest)
                os.chmod(dest, 0o600)
        self.write("media_in_window.json", report)
        self.facts["media_files_written_in_window"] = sum(1 for x in found if x["when"] == "in")
        self.facts["media_files_written_after_window"] = sum(1 for x in found if x["when"] == "after")

    def system(self) -> None:
        parts = [run_readonly(["uptime"]), run_readonly(["free", "-m"]), run_readonly(["df", "-h"]),
                 run_readonly(["timeout", "8", "tegrastats", "--interval", "1000"], timeout=12)]
        for f in ("/proc/loadavg", "/proc/net/dev", "/proc/net/snmp", "/proc/pressure/cpu", "/proc/pressure/io"):
            try:
                parts.append(f"== {f}\n" + Path(f).read_text())
            except OSError:
                pass
        zones = []
        for z in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
            try:
                zones.append(f"{(z / 'type').read_text().strip()}={int((z / 'temp').read_text()) / 1000:.1f}C")
            except (OSError, ValueError):
                pass
        parts.append("== thermal " + " ".join(zones))
        procs = []
        for d in Path("/proc").glob("[0-9]*"):
            try:
                cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                if "box2" in cmd or cmd.startswith(("ffmpeg", "/usr/bin/ffmpeg")):
                    stat = (d / "stat").read_text().split()
                    procs.append(f"{d.name} utime={stat[13]} stime={stat[14]} {sanitize(cmd)[:160]}")
            except (OSError, IndexError):
                pass
        parts.append("== processes (cpu ticks)\n" + "\n".join(procs))
        self.write("system.txt", "\n".join(parts))

    def config_and_hashes(self) -> None:
        self.write("delivery_config.json", {k: self.cfg.get(k) for k in CONFIG_KEYS if k in self.cfg})
        lines = []
        for p in sorted(self.home.glob("*.py")):
            lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}")
        self.write("deployed_hashes.txt", "\n".join(lines))

    def summary(self) -> None:
        f = self.facts
        lines = [
            "# P1 broadcast evidence (read-only capture)",
            "",
            f"Window: {self.start.isoformat()} to {self.end.isoformat()}"
            + (f"; set start {self.set_start.isoformat()}" if self.set_start else ""),
            "",
            "## Delivery measurements",
            "",
            f"- Encoder speed now (media s per wall s, 1.0 = real time): **{f.get('speed_now')}**",
            f"- Ring-segment speed over the recent ring: {f.get('ring_speed_recent')} (segments of "
            f"{(f.get('ring_segment_seconds') or {}).get('value')} s, {(f.get('ring_segment_seconds') or {}).get('source')})",
            f"- Ring coverage: {json.dumps(f.get('ring_coverage'))}",
            f"- Watchdog restarts (\"no new video\") in the window: {f.get('watchdog_restarts')}",
            f"- FFmpeg error lines: {f.get('ffmpeg_error_lines')}; tee output failures: {f.get('tee_slave_failures')}",
            f"- Signal-integrity records: {json.dumps({k: v for k, v in (f.get('integrity') or {}).items() if k != 'status_codes_by_authority_mode'} if isinstance(f.get('integrity'), dict) else f.get('integrity'))}",
            f"- By authority mode: {json.dumps((f.get('integrity') or {}).get('status_codes_by_authority_mode') if isinstance(f.get('integrity'), dict) else None)}",
            f"- Sets in the window: {json.dumps(f.get('sets_in_window'))}",
            f"- Local media files written in the window: {f.get('media_files_written_in_window')}; in the 4 h after it: "
            f"{f.get('media_files_written_after_window')} (`media_in_window.json`, field `when`)",
            f"- Caption lines in the window: {f.get('caption_lines_in_window')} (text kept only in private/)",
            f"- Caption gaps of 20 s or more: {json.dumps(f.get('caption_gaps_over_20s'))}",
            f"- Session ledger: {json.dumps(f.get('sessions'))} (`sessions_recent.json`)",
            f"- Caption gaps lined up with the records (`gaps.md`): {json.dumps(f.get('gap_verdicts'))}",
            "",
            "## How to read it",
            "",
            "- A speed below 1.000 means the broadcast falls behind real time; Twitch players then run out of",
            "  buffer. 0.985 (29.5 of 30 fps) loses about 54 s per hour.",
            "- `STAGE_MIC_INTERRUPTED` in off, private, standby or private rehearsal is expected: the authority",
            "  turns room audio off there. `mic_interrupted_while_room_audio_on` counts it in a public mode only.",
            "- Ring speed needs the deployed segment length; if the window is no longer in the ring, the show's",
            "  local recording has been overwritten and only the NVR and the Twitch VOD remain.",
            "- `mic_queue_full_fraction` is the share of integrity samples with the 5-chunk microphone queue full;",
            "  then the mixer is behind and microphone audio is being discarded (choppy speech).",
            "- In `media_in_window.json`, `audio.dropouts` counts short runs of digital silence inside audio,",
            "  `video.timestamp_gaps` counts frozen or missing pictures. Compare a local recording with the Twitch",
            "  VOD: problems in both started in the Jetson; problems only in the VOD started after it.",
            "",
            "Nothing was changed: no service, camera, NVR, Twitch or BOX 2 file was touched.",
        ]
        self.write("summary.md", "\n".join(lines) + "\n")
        self.write("facts.json", f)

    def run(self) -> Path:
        self.out.mkdir(parents=True, exist_ok=False)
        os.chmod(self.out, 0o700)
        self.share.mkdir()
        self.private.mkdir()
        os.chmod(self.private, 0o700)
        for step in (self.journal, self.status_and_speed, self.records, self.sessions, self.gaps, self.media,
                     self.system, self.config_and_hashes):
            try:
                step()
            except Exception as exc:  # report the failure, keep the rest
                self.facts[f"{step.__name__}_error"] = f"{type(exc).__name__}: {sanitize(str(exc))[:200]}"
        self.summary()
        archive = self.out.with_suffix(".tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(self.share, arcname=self.out.name)
        os.chmod(archive, 0o600)
        return archive


# --------------------------------------------------------------------------------------------- NVR export

def _tls_opener():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE   # the NVR's self-signed LAN certificate
    ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))


def search_body(channel: int, stream: str, start: datetime, end: datetime) -> list:
    def t(d: datetime) -> dict:
        return {"year": d.year, "mon": d.month, "day": d.day, "hour": d.hour, "min": d.minute, "sec": d.second}
    return [{"cmd": "Search", "action": 0, "param": {"Search": {
        "channel": int(channel), "onlyStatus": 0, "streamType": stream, "StartTime": t(start), "EndTime": t(end)}}}]


def nvr_export(args, download: bool) -> int:
    home = Path(args.box2_home).expanduser()
    cfg = read_json(home / "config.json")
    ip = args.nvr_ip or read_json(home / "status.json").get("nvr_ip")
    if not ip or not cfg.get("nvr_user") or not cfg.get("nvr_password"):
        print("NVR address or login not found (status.json nvr_ip, config.json nvr_user/nvr_password).")
        return 2
    cap = Capture(args)
    opener = _tls_opener()

    def call(query: str, body: list, timeout: float = 15.0) -> dict:
        req = urllib.request.Request(f"https://{ip}/api.cgi?{query}", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read(4 << 20))[0]

    login = call("cmd=Login", [{"cmd": "Login", "action": 0, "param": {"User": {
        "Version": "0", "userName": cfg["nvr_user"], "password": cfg["nvr_password"]}}}])
    if login.get("code") != 0:
        print("NVR login refused.")
        return 3
    token = login["value"]["Token"]["name"]
    try:
        # The NVR keeps local (venue) time; the window is given in ET.
        start, end = cap.start.replace(tzinfo=None), cap.end.replace(tzinfo=None)
        res = call(f"cmd=Search&token={token}", search_body(args.channel, args.stream, start, end))
        files = ((res.get("value") or {}).get("SearchResult") or {}).get("File") or []
        listing = [{"name": f.get("name"), "size": f.get("size"), "start": f.get("StartTime"),
                    "end": f.get("EndTime")} for f in files]
        print(json.dumps({"channel": args.channel, "stream": args.stream, "files": listing}, indent=1))
        if not download:
            return 0
        dest = Path(args.out or (Path.home() / "box2-p1-nvr-export")).expanduser()
        dest.mkdir(parents=True, exist_ok=True)
        os.chmod(dest, 0o700)
        for f in listing:
            name = str(f["name"] or "")
            if not name:
                continue
            safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)[-120:]
            target = dest / safe
            if target.exists():
                print(f"kept existing {target.name}")
                continue
            q = urllib.parse.urlencode({"cmd": "Download", "source": name, "output": safe, "token": token})
            with opener.open(urllib.request.Request(f"https://{ip}/api.cgi?{q}"), timeout=60) as resp, \
                    open(str(target) + ".part", "wb") as out:
                shutil.copyfileobj(resp, out, 1 << 20)
            os.replace(str(target) + ".part", target)
            os.chmod(target, 0o600)
            print(f"saved {target} ({target.stat().st_size} bytes)")
        return 0
    finally:
        try:
            call(f"cmd=Logout&token={token}", [{"cmd": "Logout", "action": 0, "param": {}}], timeout=5)
        except Exception:
            pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="P1 broadcast evidence capture (read-only)")
    ap.add_argument("command", nargs="?", default="capture", choices=("capture", "analyse", "nvr-list", "nvr-download"))
    ap.add_argument("files", nargs="*")
    ap.add_argument("--date", default="2026-12-07")
    ap.add_argument("--from", dest="from_", default="21:30")
    ap.add_argument("--to", default="23:30")
    ap.add_argument("--set-start", default="21:46")
    ap.add_argument("--box2-home", default="~/box2-stream")
    ap.add_argument("--clips", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--speed-probe-s", type=float, default=60.0)
    ap.add_argument("--copy-media", action="store_true")
    ap.add_argument("--copy-private", action="store_true")
    ap.add_argument("--no-analyse-media", dest="analyse_media", action="store_false")
    ap.add_argument("--max-media", type=int, default=400)
    ap.add_argument("--channel", type=int, default=0)
    ap.add_argument("--stream", default="main", choices=("main", "sub"))
    ap.add_argument("--low-impact", action="store_true",
                    help="analyse: one FFmpeg thread at the lowest priority (always on for capture)")
    ap.add_argument("--nvr-ip", default="")
    ap.add_argument("--gap", action="append", default=[],
                    help="a caption gap HH:MM:SS-HH:MM:SS (local); repeat; adds gaps.md")
    args = ap.parse_args(argv)
    if args.command == "capture" or args.low_impact:
        low_impact()  # on the Jetson the broadcast is running: one thread, lowest priority
    if args.command == "analyse":
        if not args.files:
            ap.error("analyse needs one or more media files")
        print(json.dumps([analyse_file(Path(f).expanduser()) for f in args.files], indent=1))
        return 0
    if args.command in ("nvr-list", "nvr-download"):
        return nvr_export(args, download=args.command == "nvr-download")
    archive = Capture(args).run()
    print(f"Evidence folder: {archive.with_suffix('').with_suffix('')}\nShareable archive: {archive}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
