#!/usr/bin/env python3
"""Encoded A/V synchronization probe: sound minus picture, measured in a recording of the broadcast.

The writer offset the stream reports (``av_writer_offset_ms``) compares what the program wrote into the two
encoder pipes. It does not include the camera's or the microphone's own latency, nor the encoder, nor Twitch,
so it cannot show what a viewer sees and hears. This probe measures that from the output itself.

1. ``make-card``: a short video, played on a phone or tablet held in the stage camera's view near the stage
   microphone. Every ``--period`` seconds the screen turns white and a 1 kHz beep sounds for 100 ms, together.
2. The broadcast is recorded as usual (the local recording ring or the Twitch VOD).
3. ``analyse``: finds each white flash in a region of the picture and each beep in the sound, pairs them, and
   reports sound minus picture per mark. Positive: the sound comes after the picture.

How to read it. The picture is sampled once per frame (``F`` = 100 ms at 10 frames per second), so a single
mark's measured offset ``m`` is off by up to one frame. Which way depends on how the frames were sampled: a
renderer that shows the latest camera picture shows a flash late (true offset in ``[m, m + F]``); a converter
that picks the nearest frame, such as a VOD transcode, shows it up to half a frame early or late (true offset in
``[m - F/2, m + F/2]``). Over many marks at varied points between frames (the phone's, camera's and encoder's
clocks are independent), the true offset lies between ``mean(m)`` and ``mean(m) + F/2``, widened by a 95 %
statistical bound of ``2 * F / sqrt(12 N)`` for N marks. The probe reports that range and judges all of it.
The acceptance window is ITU-R BT.1359's acceptability threshold: sound no more than 90 ms before the picture
and no more than 185 ms after it.

Verdict:

* FAIL if any single mark is certainly outside the window (``[m - F/2, m + F]`` entirely outside it), or the
  whole estimated range is outside it.
* PASS if at least ``--min-marks`` marks were paired, the whole estimated range is inside the window, and the
  marks' spread is no wider than one frame interval plus 40 ms (no drift or jitter during the measurement).
* INCONCLUSIVE otherwise: measure again (more marks, or a recording with more frames per second).

Limits: the phone's own screen and speaker are not perfectly simultaneous (typically within a few tens of
milliseconds; Bluetooth speakers add far more, so use the built-in speaker); the camera's exposure and the room
acoustics add a few milliseconds. The probe measures the whole chain as a viewer would receive it, including
these. Nothing here is uploaded; it reads a local file.

    python3 tools/m0/av_sync_probe.py make-card ~/sync-card.mp4
    python3 tools/m0/av_sync_probe.py analyse recording.flv --roi 0.40,0.30,0.20,0.30 --start 60 --end 180
    python3 tools/m0/av_sync_probe.py analyse recording.flv --roi auto --start 60 --end 180

``--roi auto`` finds the card: it divides the picture into 32 x 18 cells and picks the one whose brightness
rises at the card's period most often. It reports the cell it chose; nothing else in the picture is kept.
"""
from __future__ import annotations

import argparse
import array
import json
import math
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

CARD_FPS = 30
CARD_PERIOD_FRAMES = 61           # 2.033 s: flashes fall at varied points between a 10 fps broadcast's frames
CARD_MARK_FRAMES = 3              # 100 ms
DEFAULT_PERIOD_S = CARD_PERIOD_FRAMES / CARD_FPS
WINDOW_MS = (-90.0, 185.0)        # ITU-R BT.1359 acceptability: sound at most 90 ms early, 185 ms late
AUDIO_WIN_S = 0.005
MIN_MARKS = 10
SPREAD_SLACK_MS = 40.0
GRID = (32, 18)                   # --roi auto: cells across and down


def _ffmpeg() -> str:
    return shutil.which("ffmpeg") or "/usr/bin/ffmpeg"


def _ffprobe() -> str:
    return shutil.which("ffprobe") or "/usr/bin/ffprobe"


def make_card(out: Path, duration_s: float = 120.0, size: str = "1280x720") -> Path:
    """A flash + beep card: every 61 frames (2.033 s at 30 fps), 3 white frames and a 1 kHz beep that starts on
    the first white frame's instant to the sample (the sound is computed per sample, not per audio frame)."""
    fps, per, mark = CARD_FPS, CARD_PERIOD_FRAMES, CARD_MARK_FRAMES
    v_on = f"gte(n,{fps})*lt(mod(n-{fps},{per}),{mark})"
    a_on = f"gte(t,1)*lt(mod(floor(t*{fps}+1e-6)-{fps},{per}),{mark})"
    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin",
           "-f", "lavfi", "-i", f"color=c=black:s={size}:r={fps}:d={duration_s:.3f}",
           "-f", "lavfi", "-i", f"aevalsrc='0.5*sin(2*PI*1000*t)*{a_on}':s=48000:d={duration_s:.3f}",
           "-filter_complex", f"[0:v]drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='{v_on}'[v]",
           "-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
           "-c:a", "aac", "-b:a", "128k", "-shortest", "-y", str(out)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if res.returncode != 0:
        raise RuntimeError("could not make the card: " + res.stderr[-300:])
    return out


def _probe_starts(path: Path) -> dict:
    res = subprocess.run([_ffprobe(), "-v", "error", "-show_entries", "format=start_time:stream=codec_type,start_time",
                          "-of", "json", str(path)], capture_output=True, text=True, timeout=120)
    info = json.loads(res.stdout or "{}")
    fmt = float((info.get("format") or {}).get("start_time") or 0.0)
    out = {"format": fmt}
    for s in info.get("streams", []):
        if s.get("codec_type") in ("audio", "video") and s.get("codec_type") not in out:
            out[s["codec_type"]] = float(s.get("start_time") or fmt)
    return out


def _range_args(start_s, end_s):
    args = []
    if start_s:
        args += ["-ss", f"{start_s:.3f}"]
    if end_s:
        args += ["-to", f"{end_s:.3f}"]
    return args


def video_series(path: Path, roi=(0.0, 0.0, 1.0, 1.0), start_s=0.0, end_s=0.0):
    """(time_s, mean luma 0-255) per decoded frame inside the region, times relative to the file's start."""
    x, y, w, h = roi
    vf = (f"crop=iw*{w:.4f}:ih*{h:.4f}:iw*{x:.4f}:ih*{y:.4f},scale=8:8,format=gray,showinfo")
    cmd = [_ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "info", *(_range_args(start_s, end_s)),
           "-i", str(path), "-an", "-vf", vf, "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"]
    if start_s:
        cmd[cmd.index("-i"):cmd.index("-i")] = ["-copyts"]
    res = subprocess.run(cmd, capture_output=True, timeout=1800)
    if res.returncode != 0:
        raise RuntimeError("could not decode the picture: " + res.stderr.decode(errors="replace")[-300:])
    times = [float(m) for m in re.findall(rb"pts_time:\s*([-0-9.]+)", res.stderr)]
    data = res.stdout
    n = min(len(times), len(data) // 64)
    starts = _probe_starts(path)
    base = starts["format"]
    return [(times[i] - (base if start_s else 0.0), sum(data[i * 64:(i + 1) * 64]) / 64.0) for i in range(n)]


def grid_series(path: Path, start_s=0.0, end_s=0.0, grid=GRID):
    """(times, [per-cell mean luma series]) for the whole picture divided into grid cells."""
    gx, gy = grid
    vf = f"scale={gx}:{gy}:flags=area,format=gray,showinfo"
    cmd = [_ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "info", *(_range_args(start_s, end_s)),
           "-i", str(path), "-an", "-vf", vf, "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"]
    if start_s:
        cmd[cmd.index("-i"):cmd.index("-i")] = ["-copyts"]
    res = subprocess.run(cmd, capture_output=True, timeout=1800)
    if res.returncode != 0:
        raise RuntimeError("could not decode the picture: " + res.stderr.decode(errors="replace")[-300:])
    times = [float(m) for m in re.findall(rb"pts_time:\s*([-0-9.]+)", res.stderr)]
    cells = gx * gy
    n = min(len(times), len(res.stdout) // cells)
    base = _probe_starts(path)["format"] if start_s else 0.0
    t = [times[i] - base for i in range(n)]
    data = res.stdout
    return t, [[data[i * cells + c] for i in range(n)] for c in range(cells)]


def locate_card(path: Path, period_s=DEFAULT_PERIOD_S, start_s=0.0, end_s=0.0, grid=GRID, beeps=None):
    """The cell where the card flashes: the most brightness onsets that both follow the previous one by a whole
    number of periods (within 0.15 s) and have a beep within 0.4 s, weighted by how bright the flash is. Other
    periodic things in a room (a blinking light) have no beep with them. Returns (roi, details), or (None,
    details) if no cell shows the card."""
    gx, gy = grid
    t, cells = grid_series(path, start_s, end_s, grid)
    if beeps is None:
        beeps = onsets(audio_series(path, start_s, end_s), 20.0, period_s / 2.0)
    best, best_score, best_hits = None, 0.0, 0
    for c, vals in enumerate(cells):
        series = list(zip(t, vals))
        on = onsets(series, 20.0, period_s / 2.0)
        hits = 0
        for a, b in zip(on, on[1:]):
            k = round((b - a) / period_s)
            if k >= 1 and abs((b - a) - k * period_s) <= 0.15 and any(abs(x - b) <= 0.4 for x in beeps):
                hits += 1
        if hits:
            srt = sorted(vals)
            rise = srt[int(0.98 * (len(srt) - 1))] - srt[int(0.10 * (len(srt) - 1))]
            score = hits * rise
            if score > best_score:
                best, best_score, best_hits = c, score, hits
    details = {"grid": list(grid), "periodic_intervals_with_beep": best_hits, "beeps": len(beeps)}
    if best is None or best_hits < 3:
        return None, details
    cx, cy = best % gx, best // gx
    roi = (round(cx / gx, 5), round(cy / gy, 5), round(1.0 / gx, 5), round(1.0 / gy, 5))
    details["cell"] = [cx, cy]
    return roi, details


def audio_series(path: Path, start_s=0.0, end_s=0.0):
    """(time_s of each 5 ms window, RMS dBFS), times relative to the file's start."""
    starts = _probe_starts(path)
    if "audio" not in starts:
        return []
    cmd = [_ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "error", *(_range_args(start_s, end_s)),
           "-i", str(path), "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"]
    pcm = subprocess.run(cmd, capture_output=True, timeout=1800).stdout
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    win = int(48000 * AUDIO_WIN_S)
    t0 = (starts["audio"] - starts["format"]) if not start_s else start_s
    out = []
    for i in range(len(samples) // win):
        seg = samples[i * win:(i + 1) * win]
        rms = math.sqrt(sum(s * s for s in seg) / win) / 32768.0
        out.append((t0 + i * AUDIO_WIN_S, 20.0 * math.log10(max(rms, 1e-7))))
    return out


def onsets(series, min_rise, min_gap_s, low_pct=0.10, high_pct=0.98):
    """Times where the value crosses the midpoint between its quiet and loud levels, at least min_gap_s apart."""
    if len(series) < 3:
        return []
    vals = sorted(v for _, v in series)
    lo = vals[int(low_pct * (len(vals) - 1))]
    hi = vals[int(high_pct * (len(vals) - 1))]
    if hi - lo < min_rise:
        return []
    thr = (lo + hi) / 2.0
    out, prev, last = [], series[0][1], -1e9
    for t, v in series[1:]:
        if v >= thr > prev and t - last >= min_gap_s:
            out.append(t)
            last = t
        prev = v
    return out


def verdict_for(offsets_ms, frame_ms, window=WINDOW_MS, min_marks=MIN_MARKS):
    lo_w, hi_w = window
    res = AUDIO_WIN_S * 1000.0
    n = len(offsets_ms)
    if n == 0:
        return {"verdict": "INCONCLUSIVE", "why": "no flash was paired with a beep"}
    mean_m = statistics.fmean(offsets_ms)
    half = 2.0 * frame_ms / math.sqrt(12.0 * n) + res
    lo, hi = mean_m - half, mean_m + frame_ms / 2.0 + half
    spread = max(offsets_ms) - min(offsets_ms)
    out = {"marks": n, "frame_interval_ms": round(frame_ms, 1), "measured_mean_ms": round(mean_m, 1),
           "estimate_range_ms": [round(lo, 1), round(hi, 1)],
           "measured_min_ms": round(min(offsets_ms), 1), "measured_max_ms": round(max(offsets_ms), 1),
           "spread_ms": round(spread, 1), "window_ms": list(window)}
    certain_out = [m for m in offsets_ms if m + frame_ms + res < lo_w or m - frame_ms / 2.0 - res > hi_w]
    if certain_out:
        out.update(verdict="FAIL", why=f"{len(certain_out)} mark(s) certainly outside the window")
    elif hi < lo_w or lo > hi_w:
        out.update(verdict="FAIL", why="the whole estimated range is outside the window")
    elif n < min_marks:
        out.update(verdict="INCONCLUSIVE", why=f"only {n} marks paired (need {min_marks})")
    elif spread > frame_ms + 2 * res + SPREAD_SLACK_MS:
        out.update(verdict="INCONCLUSIVE", why="the offset moved during the measurement (spread wider than a frame)")
    elif lo >= lo_w and hi <= hi_w:
        out.update(verdict="PASS", why="the whole estimated range is inside the window")
    else:
        out.update(verdict="INCONCLUSIVE", why="the estimated range crosses the window's edge")
    return out


def analyse(path, roi=(0.0, 0.0, 1.0, 1.0), period_s=DEFAULT_PERIOD_S, skip_s=0.0, start_s=0.0, end_s=0.0,
            window=WINDOW_MS, min_marks=MIN_MARKS, frame_interval_ms=0.0) -> dict:
    """``frame_interval_ms``: how often the picture is really sampled when that is coarser than the file's frame
    spacing. The BOX 2 renderer makes 10 pictures a second and the encoder writes each three times (30 fps
    output), so pass 100 for its recordings; the larger of this and the file's spacing is used."""
    path = Path(path)
    located = None
    if roi == "auto":
        roi, located = locate_card(path, period_s, start_s, end_s)
        if roi is None:
            return {"verdict": "INCONCLUSIVE", "why": "the card was not found in the picture (--roi auto)",
                    "file": path.name, "roi": "auto", "located": located, "marks": 0}
    vid = video_series(path, roi, start_s, end_s)
    aud = audio_series(path, start_s, end_s)
    spacing_ms = 1000.0 * statistics.median([b[0] - a[0] for a, b in zip(vid, vid[1:])]) if len(vid) > 2 else 0.0
    frame_ms = max(spacing_ms, float(frame_interval_ms or 0.0))
    v_on = [t for t in onsets(vid, 40.0, period_s / 2.0) if t >= skip_s]
    a_on = [t for t in onsets(aud, 20.0, period_s / 2.0) if t >= skip_s]
    marks = []
    for v in v_on:
        near = [a for a in a_on if abs(a - v) < period_s / 2.0]
        if near:
            a = min(near, key=lambda x: abs(x - v))
            marks.append({"t_s": round(v, 3), "offset_ms": round(1000.0 * (a - v), 1)})
    result = verdict_for([m["offset_ms"] for m in marks], frame_ms, window, min_marks)
    result.update({"file": path.name, "roi": list(roi), "period_s": period_s, "file_frame_spacing_ms": round(spacing_ms, 1),
                   "flashes": len(v_on),
                   "beeps": len(a_on), "unpaired_flashes": len(v_on) - len(marks), "marks_detail": marks[:200],
                   "sign": "positive = sound after picture"})
    if located is not None:
        result["located"] = located
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make-card", help="write the flash + beep card video")
    mk.add_argument("out")
    mk.add_argument("--duration", type=float, default=120.0)
    an = sub.add_parser("analyse", help="measure sound minus picture in a recording")
    an.add_argument("file")
    an.add_argument("--roi", default="0,0,1,1",
                    help="x,y,w,h as fractions of the picture where the card is, or 'auto' to find it")
    an.add_argument("--period", type=float, default=DEFAULT_PERIOD_S)
    an.add_argument("--start", type=float, default=0.0, help="seconds into the file")
    an.add_argument("--end", type=float, default=0.0, help="seconds into the file (0: to the end)")
    an.add_argument("--min-marks", type=int, default=MIN_MARKS)
    an.add_argument("--frame-interval-ms", type=float, default=0.0,
                    help="the picture's real sampling interval if coarser than the file's (BOX 2 renderer: 100)")
    an.add_argument("--json", default="", help="also write the result here")
    args = ap.parse_args(argv)
    if args.cmd == "make-card":
        make_card(Path(args.out), args.duration)
        print(f"card written: {args.out} (a mark every {DEFAULT_PERIOD_S:.3f} s; play it full screen with the "
              "built-in speaker, not Bluetooth)")
        return 0
    if args.roi == "auto":
        roi = "auto"
    else:
        try:
            roi = tuple(float(x) for x in args.roi.split(","))
        except ValueError:
            roi = ()
        if len(roi) != 4 or not all(0.0 <= v <= 1.0 for v in roi) or roi[2] <= 0 or roi[3] <= 0:
            print("--roi needs x,y,w,h fractions between 0 and 1, or auto", file=sys.stderr)
            return 2
    res = analyse(Path(args.file), roi, args.period, start_s=args.start, end_s=args.end, min_marks=args.min_marks,
                  frame_interval_ms=args.frame_interval_ms)
    text = json.dumps({k: v for k, v in res.items() if k != "marks_detail"}, indent=1)
    print(text)
    if args.json:
        Path(args.json).write_text(json.dumps(res, indent=1) + "\n")
    return {"PASS": 0, "FAIL": 1}.get(res.get("verdict"), 3)


if __name__ == "__main__":
    sys.exit(main())
