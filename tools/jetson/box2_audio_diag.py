"""BOX2 audio-path diagnostics for captured sessions (Issue #11, D2).

A transcript that is "complete" with no observations says only that the recognizer ran. It does not say
whether speech was captured. This module measures what was actually recorded, segment by segment, and puts it
beside what the recognizer produced, so the owner can tell these apart:

* ``no_audio_track``: the segment file has no audio stream. The recorder keeps the source's first audio stream
  if there is one (``-map 0:a:0?``), so a source without audio is recorded silently without one.
* ``silent_source``: an audio stream is present but at or below -80 dBFS throughout: effectively digital
  silence from the source.
* ``too_quiet``: audio is present but every 30 s window is below the level at which the transcriber
  normalizes speech (peak under -44.4 dBFS or RMS under -58 dBFS, the transcriber's own thresholds).
* ``signal_no_speech``: audio has signal, the recognizer ran, and it returned no observations. It may be
  noise, music, or speech the recognizer missed. Only listening can tell.
* ``recognized_but_filtered``: the recognizer returned observations and the public-caption filter dropped all
  of them. The original observations are kept.
* ``speech_recognized``: the recognizer returned observations that survive the filter.
* ``not_transcribed``: the segment is not transcribed yet, or its transcription failed.
* ``media_missing``: the file is missing or cannot be decoded.

It only reads. Media, original observations and the ledger are never changed. ``save_check`` writes a derived
summary (levels and counts, no transcript text) to ``<session>/diagnostics/audio-check.json`` (mode 600).

Run as a script from any checkout, it writes nothing at all: it opens the ledger read-only (as the acceptance
report does), keeps no result and adds no audit line. This is how the owner checks the production sessions
before any newer revision is installed::

    python3 tools/jetson/box2_audio_diag.py --home ~/box2-stream last
    python3 tools/jetson/box2_audio_diag.py --home ~/box2-stream --path

``capture_audio_path`` describes, from the configuration and this code, where the capture's audio comes from
and where the broadcast microphone comes from. It does not open the camera, the NVR or the network.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

try:
    import box2_sessions
    import box2_transcribe
except ImportError:  # pragma: no cover
    from tools.jetson import box2_sessions, box2_transcribe  # type: ignore

RATE = 16000
WINDOW_S = 30.0                     # the transcriber normalizes per 30 s window
QUIET_PEAK = 0.006                  # box2_transcribe.normalize_windows: below this peak no gain is applied
QUIET_RMS_DB = -58.0                # ... or below this RMS
SILENCE_PEAK_DB = -80.0             # effectively digital silence
ACTIVE_FRAME_DB = -50.0             # a 20 ms frame above this RMS counts as "active"
DEFAULT_MAX_SEGMENTS = 30
CHECK_FILE = "audio-check.json"
CHECK_DIR = "diagnostics"

VERDICTS: Dict[str, Dict[str, str]] = {
    "speech_recognized": {
        "label": "Speech recognized",
        "means": "The recognizer returned text that passed the caption filter. The capture and recognition chain "
                 "works for this segment; it does not prove every word was captured.",
        "next": "Read the transcript; listen to a passage to check it.",
    },
    "recognized_but_filtered": {
        "label": "Recognized, all filtered",
        "means": "The recognizer returned observations, but the public-caption filter dropped all of them (low "
                 "confidence or a known false phrase). The original observations are kept.",
        "next": "Read the original transcript (box2-stream transcript ID); listen to the segment privately.",
    },
    "signal_no_speech": {
        "label": "Signal, no speech recognized",
        "means": "The audio has signal and the recognizer ran, but it returned nothing. It may be noise or music, "
                 "or speech the recognizer missed. Only listening can tell.",
        "next": "Listen to the segment privately (console session page). Then run box2-stream capture-selftest "
                "--speech --asr to check the recognizer on this device with synthetic speech.",
    },
    "too_quiet": {
        "label": "Audio too quiet",
        "means": "An audio track is present, but every 30 s window is below the level the transcriber normalizes "
                 "(peak under -44.4 dBFS or RMS under -58 dBFS).",
        "next": "Listen to the segment privately. Compare with box2-stream audio-path: the capture may be recording "
                "a different microphone from the one the broadcast uses.",
    },
    "silent_source": {
        "label": "Silent audio track",
        "means": "An audio track is present, but it stays at or below -80 dBFS: effectively digital silence from "
                 "the source.",
        "next": "Run box2-stream audio-path to see which source the capture records, and compare it with the "
                "broadcast microphone.",
    },
    "no_audio_track": {
        "label": "No audio track",
        "means": "The recorded file has no audio stream. The recorder keeps the source's first audio stream if "
                 "there is one (-map 0:a:0?), so a source without audio is recorded without it.",
        "next": "Run box2-stream audio-path to see which source the capture records.",
    },
    "not_transcribed": {
        "label": "Not transcribed",
        "means": "The recognizer has not processed this segment yet, or it failed.",
        "next": "Run box2-stream transcribe ID (add --retry-failed for failed segments).",
    },
    "media_missing": {
        "label": "Media missing or unreadable",
        "means": "The segment file is missing or cannot be decoded.",
        "next": "Run box2-stream acceptance-report to check the ledger hashes.",
    },
}
# Most informative first, when a session's segments disagree.
PRIORITY = ("speech_recognized", "recognized_but_filtered", "signal_no_speech", "too_quiet", "silent_source",
            "no_audio_track", "not_transcribed", "media_missing")


def db(x: float) -> float:
    return round(20.0 * math.log10(max(float(x), 1e-9)), 1)


def _tool(name: str) -> str:
    return box2_transcribe._tool(name)


# --------------------------------------------------------------------------- media
def audio_streams(path: os.PathLike, ffprobe: Optional[str] = None) -> List[Dict[str, Any]]:
    """The audio streams of a media file (codec, channels, sample rate)."""
    res = subprocess.run([ffprobe or _tool("ffprobe"), "-v", "error", "-select_streams", "a", "-show_entries",
                          "stream=index,codec_name,channels,sample_rate,channel_layout", "-of", "json", str(path)],
                         capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise RuntimeError(f"cannot read media: {res.stderr.strip()[:200]}")
    out = []
    for s in (json.loads(res.stdout or "{}").get("streams") or []):
        out.append({"index": int(s.get("index", 0)), "codec": s.get("codec_name", ""),
                    "channels": int(s.get("channels") or 0), "sample_rate": int(s.get("sample_rate") or 0),
                    "layout": s.get("channel_layout", "")})
    return out


def decode_channels(path: os.PathLike, channels: int, ffmpeg: Optional[str] = None):
    """The first audio stream at 16 kHz, one row per channel (float32, -1..1)."""
    import numpy as np
    channels = max(1, int(channels or 1))
    res = subprocess.run([ffmpeg or _tool("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path),
                          "-map", "0:a:0", "-vn", "-ac", str(channels), "-ar", str(RATE), "-f", "s16le", "pipe:1"],
                         capture_output=True, timeout=600)
    if res.returncode != 0:
        raise RuntimeError(f"audio decode failed: {res.stderr.decode(errors='replace').strip()[:200]}")
    data = np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    n = (data.size // channels) * channels
    return data[:n].reshape(-1, channels).T


def levels(samples) -> Dict[str, Any]:
    """Level statistics of mono samples at 16 kHz, with the transcriber's own quiet test per 30 s window."""
    import numpy as np
    x = np.asarray(samples, dtype=np.float32)
    if x.size == 0:
        return {"seconds": 0.0, "peak_dbfs": None, "rms_dbfs": None, "active_pct": 0.0, "zero_pct": 100.0,
                "clipped_pct": 0.0, "windows": 0, "quiet_windows": 0}
    peak = float(np.max(np.abs(x)))
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    frame = int(RATE * 0.02)
    usable = (x.size // frame) * frame
    active = 0.0
    if usable:
        frames = x[:usable].reshape(-1, frame).astype(np.float64)
        frame_rms = np.sqrt(np.mean(frames * frames, axis=1))
        active = float(np.mean(20.0 * np.log10(np.maximum(frame_rms, 1e-9)) > ACTIVE_FRAME_DB)) * 100.0
    win = int(RATE * WINDOW_S)
    windows = quiet = 0
    for start in range(0, x.size, win):
        chunk = x[start:start + win]
        c_peak = float(np.max(np.abs(chunk)))
        c_rms_db = 20.0 * math.log10(max(float(np.sqrt(np.mean(np.square(chunk, dtype=np.float64)))), 1e-6))
        windows += 1
        quiet += int(c_peak < QUIET_PEAK or c_rms_db < QUIET_RMS_DB)
    return {"seconds": round(x.size / RATE, 2), "peak_dbfs": db(peak), "rms_dbfs": db(rms),
            "active_pct": round(active, 1), "zero_pct": round(float(np.mean(x == 0.0)) * 100.0, 1),
            "clipped_pct": round(float(np.mean(np.abs(x) >= 0.999)) * 100.0, 2),
            "windows": windows, "quiet_windows": quiet}


def audio_class(streams: Sequence[Dict[str, Any]], mono: Optional[Dict[str, Any]]) -> str:
    if not streams:
        return "no_audio_track"
    if not mono or mono.get("peak_dbfs") is None or mono["peak_dbfs"] <= SILENCE_PEAK_DB:
        return "silent_source"
    if mono["windows"] and mono["quiet_windows"] == mono["windows"]:
        return "too_quiet"
    return "signal"


def verdict(audio: str, asr_status: str, observations: int, filtered_lines: int) -> str:
    if audio in ("no_audio_track", "silent_source", "too_quiet", "media_missing"):
        if observations > 0:  # the recognizer still heard something: report what it heard
            return "speech_recognized" if filtered_lines > 0 else "recognized_but_filtered"
        return audio
    if asr_status != "done":
        return "not_transcribed"
    if observations == 0:
        return "signal_no_speech"
    return "speech_recognized" if filtered_lines > 0 else "recognized_but_filtered"


def measure_file(path: os.PathLike, ffmpeg: Optional[str] = None, ffprobe: Optional[str] = None) -> Dict[str, Any]:
    """Streams and levels of one media file: the mono mix the transcriber hears, and each channel."""
    import numpy as np
    out: Dict[str, Any] = {"streams": [], "mono": None, "channels": []}
    try:
        streams = audio_streams(path, ffprobe)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        out["error"] = str(exc)[:200]
        out["audio"] = "media_missing"
        return out
    out["streams"] = streams
    if streams:
        try:
            chans = decode_channels(path, streams[0]["channels"], ffmpeg)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            out["error"] = str(exc)[:200]
            out["audio"] = "media_missing"
            return out
        out["mono"] = levels(np.mean(chans, axis=0) if chans.shape[0] > 1 else chans[0])
        if chans.shape[0] > 1:
            out["channels"] = [levels(c) for c in chans]
    out["audio"] = audio_class(streams, out["mono"])
    return out


# --------------------------------------------------------------------------- sessions
def _sample(items: List[Any], limit: Optional[int]) -> List[Any]:
    if not limit or len(items) <= limit:
        return list(items)
    step = (len(items) - 1) / float(limit - 1)
    picks = sorted({round(i * step) for i in range(limit)})
    return [items[i] for i in picks]


def check_session(store: "box2_sessions.SessionStore", session_id: str, *, max_segments: Optional[int] = DEFAULT_MAX_SEGMENTS,
                  ffmpeg: Optional[str] = None, ffprobe: Optional[str] = None, cfg: Optional[Dict[str, Any]] = None,
                  now: Optional[float] = None) -> Dict[str, Any]:
    """Every (or an even sample of) segment(s): streams, levels, ASR status, observation counts, verdict."""
    s = store.require(session_id)
    segs = store.segments(session_id)
    obs_by_seq: Dict[int, int] = {}
    obs_seq: Dict[int, int] = {}
    for ob in store.observations(session_id):
        obs_by_seq[ob["seq"]] = obs_by_seq.get(ob["seq"], 0) + 1
        obs_seq[ob["id"]] = ob["seq"]
    lines_by_seq: Dict[int, int] = {}
    for ln in store.caption_lines(session_id):
        seq = obs_seq.get(ln.get("observation_id"))
        if seq is not None:
            lines_by_seq[seq] = lines_by_seq.get(seq, 0) + 1
    rows = []
    for g in _sample(segs, max_segments):
        path = store.segment_path(s, g)
        if not Path(path).is_file():
            m: Dict[str, Any] = {"streams": [], "mono": None, "channels": [], "audio": "media_missing",
                                 "error": "file missing"}
        else:
            m = measure_file(path, ffmpeg, ffprobe)
        n_obs, n_lines = obs_by_seq.get(g["seq"], 0), lines_by_seq.get(g["seq"], 0)
        code = verdict(m["audio"], g["asr_status"], n_obs, n_lines)
        rows.append({"seq": g["seq"], "duration_s": round(float(g["duration_s"]), 1), "asr_status": g["asr_status"],
                     "observations": n_obs, "filtered_lines": n_lines, "streams": m["streams"],
                     "mono": m["mono"], "channels": m["channels"], "audio": m["audio"], "verdict": code,
                     **({"error": m["error"]} if m.get("error") else {})})
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    overall = next((v for v in PRIORITY if counts.get(v)), "media_missing" if segs else "none")
    runs = store.asr_runs(session_id)
    last_run = runs[-1] if runs else None
    run_info = None
    if last_run:
        try:
            params = json.loads(last_run.get("params_json") or "{}")
        except ValueError:
            params = {}
        run_info = {"engine": last_run.get("engine"), "model": last_run.get("model"),
                    "vad_filter": params.get("vad_filter"), "word_timestamps": params.get("word_timestamps")}
    result = {
        "session": session_id, "kind": s["kind"], "privacy": s["privacy"], "state": s["state"],
        "transcript_state": s["transcript_state"], "asr_runs": len(runs), "last_asr_run": run_info,
        "segments_total": len(segs), "segments_checked": len(rows),
        "observations_total": sum(obs_by_seq.values()), "filtered_lines_total": sum(lines_by_seq.values()),
        "counts": counts, "verdict": overall,
        "summary": summary_line(overall, counts, len(rows), len(segs)),
        "next": [VERDICTS[v]["next"] for v in PRIORITY if counts.get(v) and v != "speech_recognized"],
        "segments": rows, "checked_epoch": round(time.time() if now is None else now, 1),
        "capture_path": capture_audio_path(cfg) if cfg is not None else None,
    }
    return result


def summary_line(overall: str, counts: Dict[str, int], checked: int, total: int) -> str:
    if overall == "none":
        return "No recorded segments."
    parts = [f"{counts[v]} {VERDICTS[v]['label'].lower()}" for v in PRIORITY if counts.get(v)]
    scope = f"{checked} of {total} segments checked" if checked < total else f"{total} segment(s) checked"
    return f"{VERDICTS[overall]['label']}. {scope}: " + ", ".join(parts) + "."


def speech_status(summary: Dict[str, Any], observations: int) -> str:
    """One line separating 'the recognizer ran' from 'speech was recognized' (no media decoding)."""
    ts = summary.get("transcript_state")
    if ts == "complete":
        return ("speech recognized: %d original observation(s)" % observations if observations
                else "recognizer ran, NO speech recognized: run the audio check")
    if ts in ("pending", "running"):
        return f"transcription {ts}"
    if ts in ("failed", "partial", "unavailable"):
        return f"transcription {ts}: {summary.get('transcript_error') or 'see the session'}"
    return f"transcription {ts or 'none'}"


def check_path(store: "box2_sessions.SessionStore", session_id: str) -> Path:
    return store.sessions_dir / session_id / CHECK_DIR / CHECK_FILE


def save_check(store: "box2_sessions.SessionStore", result: Dict[str, Any]) -> Path:
    """Keep a derived copy of the check (levels and counts, no transcript text) beside the session."""
    path = check_path(store, result["session"])
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(result, fh, indent=1)
    os.replace(tmp, path)
    return path


def load_check(store: "box2_sessions.SessionStore", session_id: str) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(check_path(store, session_id).read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------- path trace
def _usb_discover():
    for cand in (CODE_DIR, CODE_DIR.parent.parent):
        if (cand / "stage_director" / "__init__.py").exists() and str(cand) not in sys.path:
            sys.path.insert(0, str(cand))
    try:
        from stage_director.signal_integrity import discover_authorized_usb_mic
        return discover_authorized_usb_mic
    except Exception:  # pragma: no cover - the package is installed beside the stream service
        return None


def capture_audio_path(cfg: Optional[Dict[str, Any]], alsa_cards: Optional[str] = None,
                       discover: Optional[Callable[[str, Optional[str]], Any]] = None) -> Dict[str, Any]:
    """Where the capture's audio comes from, and where the broadcast microphone comes from.

    From configuration and code only: no camera, NVR or network is opened. ``alsa_cards`` defaults to
    /proc/asound/cards when it exists (a local, read-only file).
    """
    cfg = cfg or {}
    sess = cfg.get("sessions", {}) if isinstance(cfg.get("sessions"), dict) else {}
    channel = int(cfg.get("nvr_channel", 0) or 0)
    stream = str(sess.get("source_stream", cfg.get("nvr_stream", "sub")))
    bitrate = str(sess.get("audio_bitrate", "128k"))
    match = cfg.get("usb_stage_mic_match", "StageMic")
    mic_enabled = bool(cfg.get("stage_mic_enabled", True))
    if alsa_cards is None:
        try:
            alsa_cards = Path("/proc/asound/cards").read_text()
        except OSError:
            alsa_cards = None
    discover = discover or _usb_discover()
    usb = None
    if alsa_cards is not None and discover is not None:
        found = discover(alsa_cards, match)
        usb = {"present": bool(found), "device": found[1] if found else ""}
    capture = {
        "source": f"NVR channel {channel}, '{stream}' stream (FLV over HTTP), the session recorder's own login",
        "audio_map": "the source's first audio stream, if it has one (-map 0:a:0?); without one, segments are "
                     "recorded with no audio track",
        "encode": f"AAC {bitrate}, 48 kHz, the source's channel count",
    }
    transcription = {
        "decode": "first audio stream, mixed to mono, 16 kHz",
        "engine": str(sess.get("asr_engine", "faster-whisper")), "model": str(sess.get("asr_model", cfg.get("asr_model", "base.en"))),
        "voice_activity_filter": "on (threshold 0.28, minimum silence 320 ms)",
        "normalization": "per 30 s window; no gain below peak -44.4 dBFS or RMS -58 dBFS",
    }
    broadcast = {
        "enabled": mic_enabled,
        "preference": (f"a USB stage microphone on this device whose ALSA name contains {match!r}, when one is "
                       f"connected; otherwise NVR channel {channel} audio" if match else
                       f"any USB audio device on this device, when one is connected; otherwise NVR channel {channel} audio"),
        "usb_now": usb,
    }
    notes = []
    if usb is None:
        notes.append("USB microphone presence not checked here (no /proc/asound/cards on this machine).")
    elif usb["present"]:
        notes.append("A USB stage microphone is connected. The broadcast uses it in public modes, but the session "
                     "recorder records NVR channel %d audio, not the USB microphone. A rehearsal therefore does not "
                     "record the USB microphone." % channel)
    else:
        notes.append("No USB stage microphone is connected now, so the broadcast and the session recorder both use "
                     "NVR channel %d audio (the recorder through its own stream)." % channel)
    same = None if usb is None else (not usb["present"])
    return {"capture": capture, "transcription": transcription, "broadcast_microphone": broadcast,
            "same_source_now": same, "notes": notes}


# --------------------------------------------------------------------------- text
def format_check(result: Dict[str, Any]) -> str:
    out = [f"Audio check for {result['session']} ({result['kind']}, {result['privacy']}, {result['state']})",
           f"Transcript: {result['transcript_state']}; {result['asr_runs']} recognizer run(s); "
           f"{result['observations_total']} original observation(s); {result['filtered_lines_total']} filtered line(s)",
           f"Verdict: {result['summary']}",
           f"  {VERDICTS.get(result['verdict'], {}).get('means', '')}".rstrip()]
    out.append("")
    out.append(" seq   secs  audio track           peak dBFS  rms dBFS  active%  quiet windows  obs  lines  verdict")
    for r in result["segments"]:
        st = r["streams"][0] if r["streams"] else None
        track = f"{st['codec']} {st['channels']}ch {st['sample_rate'] // 1000}k" if st else "none"
        mono = r["mono"] or {}
        peak = "-" if mono.get("peak_dbfs") is None else f"{mono['peak_dbfs']:.1f}"
        rms = "-" if mono.get("rms_dbfs") is None else f"{mono['rms_dbfs']:.1f}"
        quiet = f"{mono.get('quiet_windows', 0)}/{mono.get('windows', 0)}" if mono else "-"
        out.append(f"{r['seq']:>4} {r['duration_s']:>6.1f}  {track:<20} {peak:>9} {rms:>9} {mono.get('active_pct', 0):>8.1f}"
                   f"  {quiet:>13} {r['observations']:>4} {r['filtered_lines']:>6}  {VERDICTS[r['verdict']]['label']}")
        for i, ch in enumerate(r.get("channels") or []):
            out.append(f"       channel {i + 1}: peak {ch['peak_dbfs']} dBFS, rms {ch['rms_dbfs']} dBFS, "
                       f"active {ch['active_pct']}%")
    if result["next"]:
        out.append("")
        out.append("Next:")
        out.extend(f"  - {n}" for n in result["next"])
    if result.get("capture_path"):
        out.append("")
        out.append(format_path(result["capture_path"]))
    out.append("")
    out.append("This check only reads. The media, the original observations and the ledger are unchanged.")
    return "\n".join(out)


def format_path(p: Dict[str, Any]) -> str:
    c, t, b = p["capture"], p["transcription"], p["broadcast_microphone"]
    usb = b.get("usb_now")
    lines = ["Audio path (from the configuration and this code; nothing was opened):",
             f"  Session recorder source: {c['source']}",
             f"  Audio kept:              {c['audio_map']}",
             f"  Encoded as:              {c['encode']}",
             f"  Transcriber hears:       {t['decode']}; {t['engine']} {t['model']}; voice filter {t['voice_activity_filter']}",
             f"  Normalization:           {t['normalization']}",
             f"  Broadcast microphone:    {'enabled' if b['enabled'] else 'DISABLED (stage_mic_enabled false)'}; "
             f"{b['preference']}",
             "  USB microphone now:      " + ("not checked" if usb is None else
                                              (f"connected ({usb['device']})" if usb["present"] else "none connected"))]
    lines += [f"  Note: {n}" for n in p["notes"]]
    return "\n".join(lines)


# --------------------------------------------------------------------------- read-only command
class ReadOnlyLedger:
    """The parts of the session ledger the check reads, opened read-only: no file is created or changed."""

    def __init__(self, sessions_dir: os.PathLike):
        try:
            import box2_acceptance
        except ImportError:  # pragma: no cover
            from tools.jetson import box2_acceptance  # type: ignore
        self.sessions_dir = Path(sessions_dir)
        self._scratch = tempfile.TemporaryDirectory(prefix="box2-audio-check-")
        db = self.sessions_dir / "sessions.db"
        if not db.is_file():
            raise FileNotFoundError(f"no session ledger at {db}")
        self.conn = box2_acceptance._ro(db, Path(self._scratch.name))

    def close(self) -> None:
        self.conn.close()
        self._scratch.cleanup()

    def _rows(self, sql: str, args: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, tuple(args)).fetchall()]

    def get(self, session_id: str) -> Optional[Dict[str, Any]]:
        rows = self._rows("SELECT * FROM sessions WHERE id = ?", (session_id,))
        return rows[0] if rows else None

    def require(self, session_id: str) -> Dict[str, Any]:
        s = self.get(session_id)
        if s is None:
            raise KeyError(f"no session {session_id}")
        return s

    def resolve(self, text: str) -> str:
        text = str(text or "").strip()
        done = [r["id"] for r in self._rows("SELECT id FROM sessions WHERE state NOT IN (?, ?) "
                                            "ORDER BY created_epoch DESC", box2_sessions.ACTIVE_STATES)]
        if text in ("", "last"):
            if not done:
                raise KeyError("no finished session")
            return done[0]
        exact = [i for i in done if i == text]
        hits = exact or [i for i in done if i.endswith(text) or text in i]
        if len(hits) != 1:
            raise KeyError(f"{len(hits)} finished sessions match {text!r}")
        return hits[0]

    def segments(self, session_id: str) -> List[Dict[str, Any]]:
        return self._rows("SELECT * FROM segments WHERE session_id = ? ORDER BY seq", (session_id,))

    def observations(self, session_id: str) -> List[Dict[str, Any]]:
        return self._rows("SELECT id, seq FROM asr_observations WHERE session_id = ? ORDER BY start_s, id",
                          (session_id,))

    def caption_lines(self, session_id: str) -> List[Dict[str, Any]]:
        return self._rows("SELECT observation_id FROM caption_lines WHERE session_id = ?", (session_id,))

    def asr_runs(self, session_id: str) -> List[Dict[str, Any]]:
        return self._rows("SELECT * FROM asr_runs WHERE session_id = ? ORDER BY id", (session_id,))

    def segment_path(self, session: Dict[str, Any], segment: Dict[str, Any]) -> Path:
        return Path(segment["path"]) if segment["external"] else Path(session["media_dir"]) / segment["path"]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only audio check of a BOX2 session (writes nothing).")
    ap.add_argument("session", nargs="?", default="last", help="a session id, a unique part of one, or last")
    ap.add_argument("--home", default=os.environ.get("BOX2_HOME", str(Path.home() / "box2-stream")),
                    help="the BOX2 home whose config.json names the sessions folder (default ~/box2-stream)")
    ap.add_argument("--all", action="store_true", help=f"every segment (default up to {DEFAULT_MAX_SEGMENTS})")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--path", action="store_true", help="only describe the audio path")
    a = ap.parse_args(argv)
    try:
        import box2_control
    except ImportError:  # pragma: no cover
        from tools.jetson import box2_control  # type: ignore
    paths = box2_control.Paths.from_home(Path(a.home).expanduser())
    cfg = paths.cfg()
    if a.path:
        trace = capture_audio_path(cfg)
        print(json.dumps(trace, indent=1) if a.json else format_path(trace))
        return 0
    try:
        ledger = ReadOnlyLedger(paths.sessions_dir(cfg))
    except (OSError, ValueError) as exc:
        print(f"Cannot open the session ledger read-only: {exc}", file=sys.stderr)
        return 2
    try:
        try:
            sid = ledger.resolve(a.session)
        except KeyError as exc:
            print(str(exc).strip("'\""), file=sys.stderr)
            return 2
        result = check_session(ledger, sid, cfg=cfg, max_segments=None if a.all else DEFAULT_MAX_SEGMENTS)
    finally:
        ledger.close()
    if a.json:
        print(json.dumps(result, indent=1))
    else:
        print(format_check(result))
        print("Read-only run: nothing was written (no saved result, no audit line).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
