#!/usr/bin/env python3
"""Offline A/V timing bench for the BOX 2 broadcast pipeline (local files only; no camera, NVR or Twitch).

It runs the real ``DirectorStream`` of a given checkout, with its real audio mixer and its real FFmpeg encoder
command, on a synthetic camera file. The only stand-in is the stage microphone: a synthetic real-time 1 kHz
tone that is pushed into the mixer's microphone queue on a wall-clock schedule, exactly as a live microphone
delivers it. The tone generator counts the chunks the queue throws away when it is full.

It measures what a viewer would notice:

* ``speed``: encoded media seconds per wall-clock second, after the warm-up. Below 1.0 the broadcast falls
  behind real time, so a Twitch player drains its buffer and stalls.
* ``mic_chunks_dropped``: 50 ms pieces of the stage microphone discarded before mixing (choppy speech).
* ``audio_gaps``: silent 10 ms windows inside the tone in the encoded output (audio underruns).

It proves nothing about the Jetson, the network or Twitch: it compares code under the same local conditions.
``--frame-cost-ms`` and ``--heavy-*`` add a fixed render cost per frame (a sleep in the overlay step) so a
fast development machine can stand in for a slower one; say so whenever you quote a result.

    python3 tools/m0/p1_av_bench.py --checkout . --seconds 90 --label branch
    python3 tools/m0/p1_av_bench.py --checkout /path/to/ab97b31 --frame-cost-ms 40 --label deployed-40ms
    python3 tools/m0/p1_av_bench.py --checkout /path/to/5e74895 --ffmpeg /path/to/ffmpeg-7 --label hf-ff7

``--ffmpeg`` runs the stream's encoder command with another FFmpeg build. FFmpeg 7 and later schedule inputs
together: an input whose stream is more than about 100 ms ahead of the others is paused, so a pipe write can
wait for the other input. ``stdin_writes`` in the report times every video pipe write (count, total, worst),
which the stream's own counters do not: its render time stops after the first write of a pass.

``--audio-pause S:MS`` pauses the audio mixer thread for MS milliseconds, S seconds after it starts (repeatable),
as a busy host stalls it. A pause past the mixer's resync threshold drops that audio time.

    python3 tools/m0/p1_av_bench.py --checkout /path/to/5e74895 --ffmpeg /path/to/ffmpeg-7 --audio-pause 15:600
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TONE_HZ = 1000.0
TONE_DBFS = -12.0
GAP_DBFS = -45.0


def _ffmpeg() -> str:
    return shutil.which("ffmpeg") or "/usr/bin/ffmpeg"


def _ffprobe() -> str:
    return shutil.which("ffprobe") or "/usr/bin/ffprobe"


# ----------------------------------------------------------------------------------------------- parent side

def prepare(work: Path, args) -> None:
    jetson = Path(args.checkout).resolve() / "tools" / "jetson"
    example = json.loads((jetson / "config.json.example").read_text())
    cfg = {k: v for k, v in example.items()
           if k not in ("nvr_mac", "nvr_user", "nvr_password", "twitch_key", "twitch_server")}
    cfg.update({
        "stream_mode": "director",
        "clip_dir": str(work / "clips"), "clip_segment_wrap": 64,
        "source_pace_fps": args.src_fps,
        "output_width": args.out_w, "output_height": args.out_h,
        # Nothing reaches a device or the network; no ASR model, no chess engine.
        "radio_control_enabled": False, "chessheat_enabled": False, "live_captions_enabled": False,
        "stage_mic_enabled": True,        # the bench replaces the reader with its synthetic tone
        "gate_mic_offstage": False,       # the synthetic camera never frames a performer
        "music_dir": str(work / "media" / "music"), "ads_dir": str(work / "media" / "ads"),
        "stage_beds_dir": str(work / "media" / "beds"),
        "sessions": {"dir": str(work / "sessions"), "asr_engine": "none"},
    })
    if args.output_fps:
        cfg["output_fps"] = args.output_fps
    for d in ("media/music", "media/ads", "media/beds"):
        (work / d).mkdir(parents=True, exist_ok=True)
    (work / "config.json").write_text(json.dumps(cfg, indent=1))
    (work / "state.json").write_text(json.dumps({"desired": "on", "view": "stage", "captions": {"enabled": False}}))
    (work / "ticker.json").write_text(json.dumps({"live_captions": {"enabled": False}}))
    gen = subprocess.run(
        [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin",
         "-f", "lavfi", "-i", f"testsrc2=size={args.src_w}x{args.src_h}:rate={args.src_fps}:duration={args.seconds + 30:.0f}",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", str(int(args.src_fps * 2)),
         "-y", str(work / "synthetic_source.mp4")], capture_output=True, text=True, timeout=300)
    if gen.returncode != 0:
        raise SystemExit("could not make the synthetic source: " + gen.stderr[-300:])


def analyse_audio(path: Path, skip_s: float) -> dict:
    """Silent 10 ms windows inside the tone, after skip_s of output media time."""
    pcm = subprocess.run([_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(path),
                          "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"],
                         capture_output=True, timeout=600).stdout
    import array
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    win = 480
    first = int(skip_s * 48000) // win
    gaps = runs = 0
    in_gap = False
    rms_sum = n = 0
    for w in range(first, len(samples) // win):
        seg = samples[w * win:(w + 1) * win]
        rms = math.sqrt(sum(s * s for s in seg) / win) / 32768.0
        dbfs = 20.0 * math.log10(max(rms, 1e-7))
        if dbfs < GAP_DBFS:
            gaps += 1
            if not in_gap:
                runs += 1
            in_gap = True
        else:
            in_gap = False
            rms_sum += dbfs
            n += 1
    return {"audio_s": round(len(samples) / 48000.0, 2), "gap_windows_10ms": gaps, "gap_runs": runs,
            "tone_level_dbfs": round(rms_sum / n, 1) if n else None}


def probe(path: Path) -> dict:
    out = subprocess.run([_ffprobe(), "-v", "error", "-show_entries", "stream=codec_type,nb_read_frames,duration",
                          "-count_frames", "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, timeout=600)
    try:
        info = json.loads(out.stdout or "{}")
    except ValueError:
        info = {}
    res = {"duration_s": round(float(info.get("format", {}).get("duration") or 0.0), 2)}
    for s in info.get("streams", []):
        if s.get("codec_type") == "video":
            res["video_frames"] = int(s.get("nb_read_frames") or 0)
    return res


def run_parent(args) -> dict:
    work = Path(tempfile.mkdtemp(prefix="box2-p1bench-"))
    try:
        prepare(work, args)
        cmd = [sys.executable, str(Path(__file__).resolve()), "--child", "--work", str(work)] + args.passthrough
        if args.cpus:
            cmd = ["taskset", "-c", args.cpus] + cmd
        env = dict(os.environ, BOX2_HOME=str(work), BOX2_DRY_RUN="1", PYTHONDONTWRITEBYTECODE="1")
        child = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=args.seconds + 300)
        report_path = work / "bench_report.json"
        if not report_path.exists():
            raise SystemExit("bench child failed:\n" + child.stdout[-2000:] + child.stderr[-3000:])
        report = json.loads(report_path.read_text())
        out = work / "out.flv"
        if out.exists():
            report["output"] = probe(out)
            report["output"].update(analyse_audio(out, skip_s=report.get("warmup_media_s", 0.0) + 1.0))
        report["label"] = args.label
        report["conditions"] = {
            "checkout": str(Path(args.checkout).resolve()), "seconds": args.seconds, "warmup_s": args.warmup,
            "source": f"{args.src_w}x{args.src_h}@{args.src_fps}", "output": f"{args.out_w}x{args.out_h}",
            "frame_cost_ms": args.frame_cost_ms, "heavy_every": args.heavy_every, "heavy_ms": args.heavy_ms,
            "cpus": args.cpus or "all", "machine": os.uname().machine,
            "note": "offline bench on a development machine; not the Jetson, not the network, not Twitch",
        }
        return report
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f"kept: {work}", file=sys.stderr)


# ------------------------------------------------------------------------------------------------ child side

def run_child(args) -> None:
    work = Path(args.work)
    checkout = Path(args.checkout).resolve()
    sys.path[:0] = [str(checkout / "tools" / "jetson"), str(checkout)]
    import numpy as np
    import box2_stream as b2s

    stats = {"mic_chunks_pushed": 0, "mic_chunks_dropped": 0}
    amp = 10 ** (TONE_DBFS / 20.0)

    def synthetic_mic(self):
        """Real-time stage microphone: one 50 ms chunk per 50 ms of wall clock, phase-continuous."""
        self._active_mic_kind = "usb_stage_mic"
        self._active_mic_id = "alsa:hw:9,0 (bench synthetic tone)"
        n = self.CHUNK_FRAMES
        t_index = 0
        next_t = time.monotonic()
        while not self._stop_event.is_set():
            now = time.monotonic()
            if now < next_t:
                time.sleep(min(0.01, next_t - now))
                continue
            next_t += self.CHUNK_SEC
            if not self._room_audio_allowed():
                continue
            idx = np.arange(t_index, t_index + n)
            t_index += n
            mono = (amp * np.sin(2.0 * math.pi * TONE_HZ * idx / self.SAMPLE_RATE) * 32767.0).astype(np.int16)
            chunk = np.repeat(mono[:, None], 2, axis=1).tobytes()
            with self._mic_lock:
                if self._mic_queue.maxlen is not None and len(self._mic_queue) >= self._mic_queue.maxlen:
                    stats["mic_chunks_dropped"] += 1
                self._mic_queue.append(chunk)
                self._last_mic_chunk_mono = time.monotonic()
            stats["mic_chunks_pushed"] += 1

    b2s.BroadcastAudioMixer._mic_reader_worker = synthetic_mic
    if args.ffmpeg:
        b2s.FFMPEG = str(Path(args.ffmpeg).resolve())

    class TimedPipe:
        """Times each video pipe write; everything else passes through."""

        def __init__(self, raw):
            self.raw, self.n, self.total, self.worst = raw, 0, 0.0, 0.0
            self.hist = {"<10ms": 0, "10-50ms": 0, "50-90ms": 0, "90-150ms": 0, ">=150ms": 0}

        def write(self, data):
            t0 = time.monotonic()
            r = self.raw.write(data)
            dt = time.monotonic() - t0
            self.n += 1
            self.total += dt
            self.worst = max(self.worst, dt)
            ms = dt * 1000.0
            key = ("<10ms" if ms < 10 else "10-50ms" if ms < 50 else "50-90ms" if ms < 90 else
                   "90-150ms" if ms < 150 else ">=150ms")
            self.hist[key] += 1
            return r

        def __getattr__(self, name):
            return getattr(self.raw, name)

    if args.audio_pause:
        # Pause the mixer thread once per entry: S:MS pauses it MS milliseconds, S seconds after it starts.
        # A pause past the mixer's 0.25 s resync threshold drops that audio time for good, as a stalled
        # mixer thread does on a busy host. 0:MS starts the audio MS milliseconds after the video.
        pauses = sorted((float(a), float(b) / 1000.0) for a, b in (x.split(":") for x in args.audio_pause))
        original_poll = b2s.BroadcastAudioMixer._poll_live_controls

        def pausing_poll(self, force=False):
            if not force:  # only the mixer loop's own call; the forced call at start-up is not the mixer
                t0 = self.__dict__.setdefault("_bench_t0", time.monotonic())
                while pauses and time.monotonic() - t0 >= pauses[0][0]:
                    time.sleep(pauses.pop(0)[1])
            return original_poll(self, force=force)

        b2s.BroadcastAudioMixer._poll_live_controls = pausing_poll

    frame_no = [0]
    if args.frame_cost_ms or args.heavy_ms:
        original_draw = b2s.TickerOverlay.draw

        def costly_draw(self, *a, **k):
            frame_no[0] += 1
            cost = args.frame_cost_ms
            if args.heavy_every and frame_no[0] % args.heavy_every == 0:
                cost += args.heavy_ms
            if cost:
                time.sleep(cost / 1000.0)
            return original_draw(self, *a, **k)

        b2s.TickerOverlay.draw = costly_draw

    cfg = json.loads((work / "config.json").read_text())
    report = {"result": "FAIL"}
    stream = None
    try:
        stream = b2s.DirectorStream(str(work / "synthetic_source.mp4"), str(work / "out.flv"), [], cfg,
                                    cam2_url=None, ip=None, token=None)
        report["stream_fps_setting"] = stream.fps
        report["ffmpeg"] = b2s.FFMPEG
        timed = TimedPipe(stream.proc.stdin)
        stream.proc.stdin = timed
        t_start = time.monotonic()
        time.sleep(args.warmup)
        fc1 = dict(stream.stats.get("frame_clock") or {})
        wn1, wt1, wh1 = timed.n, timed.total, dict(timed.hist)
        def out_s():
            v = str(stream.stats.get("out_time") or "00:00:00")
            try:
                h, m, s = v.split(":")
                return int(h) * 3600 + int(m) * 60 + float(s)
            except ValueError:
                return 0.0
        o1, w1, f1 = out_s(), time.monotonic(), stream.stats.get("frame", 0)
        d1, p1 = stats["mic_chunks_dropped"], stats["mic_chunks_pushed"]
        ah1 = dict(stream.stats.get("audio_health") or {})
        while time.monotonic() - t_start < args.seconds:
            if stream.proc.poll() is not None:
                report["reason"] = "encoder exited early"
                break
            time.sleep(0.5)
        o2, w2, f2 = out_s(), time.monotonic(), stream.stats.get("frame", 0)
        wall = w2 - w1
        report.update({
            "warmup_media_s": round(o1, 2),
            "measured_wall_s": round(wall, 1),
            "media_advanced_s": round(o2 - o1, 2),
            "speed": round((o2 - o1) / wall, 4) if wall > 0 else None,
            "output_fps": round((f2 - f1) / wall, 2) if wall > 0 else None,
            "media_behind_wall_s": round(wall - (o2 - o1), 2),
            "mic_chunks_pushed": stats["mic_chunks_pushed"] - p1,
            "mic_chunks_dropped": stats["mic_chunks_dropped"] - d1,
            "frame_clock": dict(stream.stats.get("frame_clock") or {}),
            "frame_clock_measured": {k: (v - fc1.get(k, 0)) for k, v in (stream.stats.get("frame_clock") or {}).items()
                                     if isinstance(v, (int, float)) and k != "worst_render_ms"},
            "stdin_writes": {"count": timed.n - wn1, "total_s": round(timed.total - wt1, 2),
                             "share_of_wall": round((timed.total - wt1) / wall, 3) if wall > 0 else None,
                             "mean_ms": round(1000.0 * (timed.total - wt1) / max(1, timed.n - wn1), 1),
                             "worst_ms_whole_run": round(1000.0 * timed.worst, 1),
                             "histogram": {k: v - wh1.get(k, 0) for k, v in timed.hist.items()}},
            # The P1 counters, over the measured interval (absent in code before the fix).
            "speed_60s_reported": stream.stats.get("speed_60s"),
            "render": stream.stats.get("render"),
            "audio_health": audio_health_delta(ah1, dict(stream.stats.get("audio_health") or {})),
            # The same counters since the mixer started, warm-up included: a resync before the measured
            # interval shows here and not in "audio_health" (the endurance monitor has the same blind spot).
            "audio_health_whole_run": {k: v for k, v in dict(stream.stats.get("audio_health") or {}).items()
                                       if k != "av_writer_offset_ms"},
        })
        report["result"] = "DONE"
    except Exception as exc:  # report, never hide
        report["reason"] = f"{type(exc).__name__}: {exc}"
    finally:
        if stream is not None:
            stream.stop()
            time.sleep(1.0)
    (work / "bench_report.json").write_text(json.dumps(report, indent=1))


def audio_health_delta(first: dict, last: dict) -> dict:
    if not last:
        return {}
    out = {k: round(v - first.get(k, 0), 3) for k, v in last.items()
           if isinstance(v, (int, float)) and k != "av_writer_offset_ms"}
    out["av_writer_offset_ms"] = [first.get("av_writer_offset_ms"), last.get("av_writer_offset_ms")]
    return out


def child_passthrough(args) -> list:
    """The arguments the measuring child process gets (everything that shapes the run)."""
    out = ["--checkout", args.checkout, "--seconds", str(args.seconds), "--warmup", str(args.warmup),
           "--frame-cost-ms", str(args.frame_cost_ms), "--heavy-every", str(args.heavy_every),
           "--heavy-ms", str(args.heavy_ms)]
    if args.ffmpeg:
        out += ["--ffmpeg", args.ffmpeg]
    for pause in args.audio_pause:
        a, _, b = pause.partition(":")
        float(a), float(b)  # refuse a malformed S:MS before anything starts
        out += ["--audio-pause", pause]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--checkout", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--seconds", type=float, default=90.0)
    ap.add_argument("--warmup", type=float, default=15.0)
    ap.add_argument("--src-w", type=int, default=640)
    ap.add_argument("--src-h", type=int, default=360)
    ap.add_argument("--src-fps", type=float, default=10.0)
    ap.add_argument("--out-w", type=int, default=1280)
    ap.add_argument("--out-h", type=int, default=720)
    ap.add_argument("--output-fps", type=float, default=None, help="config output_fps (the render rate)")
    ap.add_argument("--frame-cost-ms", type=float, default=0.0)
    ap.add_argument("--heavy-every", type=int, default=0)
    ap.add_argument("--heavy-ms", type=float, default=0.0)
    ap.add_argument("--cpus", default="", help="taskset CPU list, e.g. 0,1")
    ap.add_argument("--ffmpeg", default="", help="FFmpeg binary for the stream's encoder (default: the stream's own)")
    ap.add_argument("--audio-pause", action="append", default=[], metavar="S:MS",
                    help="pause the audio mixer MS ms at S s after it starts (repeatable; 0:MS delays its start)")
    ap.add_argument("--label", default="")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--json", default="", help="also write the report here")
    ap.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--work", default="", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.child:
        run_child(args)
        return 0
    args.passthrough = child_passthrough(args)
    report = run_parent(args)
    text = json.dumps(report, indent=1)
    print(text)
    if args.json:
        Path(args.json).write_text(text + "\n")
    return 0 if report.get("result") == "DONE" else 1


if __name__ == "__main__":
    sys.exit(main())
