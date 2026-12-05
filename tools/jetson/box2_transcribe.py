#!/usr/bin/env python3
"""BOX2 session transcription worker (milestone M5).

Transcribes the media segments of a captured session on this device and stores the engine's output
unchanged as *original ASR observations*. The filtered caption text (the public-caption filter) is
derived into a separate layer and never replaces the original.

Runs as its own low-priority process, started by the stream service as segments complete, or by
the owner (``box2_stream.py transcribe <session>``) to retry. A missing engine or model, a damaged
segment or a crash never touches the media: the segment is marked ``failed`` or the session
``unavailable`` with the reason, and can be retried.

The model is loaded from local files only (``sessions.asr_allow_download`` false by default), so a
transcription never makes an unexpected network request.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

try:
    import box2_sessions
except ImportError:  # pragma: no cover - package-style import in tests
    from tools.jetson import box2_sessions  # type: ignore

DEFAULT_MODEL_DIR = Path("/mnt/ssd/models/box2-asr")
CAPTION_FILTER_SOURCE = "filter:v1 (public caption filter)"


class TranscriptionUnavailable(RuntimeError):
    """The engine or its model cannot be used on this device right now."""


def _tool(name: str) -> str:
    default = f"/usr/bin/{name}"
    return default if os.path.exists(default) else (shutil.which(name) or default)


# --------------------------------------------------------------------------- engines
class FasterWhisperEngine:
    """faster-whisper on the CPU. Output is stored exactly as produced (no text filtering)."""

    name = "faster-whisper"

    def __init__(self, model: str = "base.en", model_dir: os.PathLike = DEFAULT_MODEL_DIR, threads: int = 2,
                 beam_size: int = 1, word_timestamps: bool = False, allow_download: bool = False,
                 language: str = "en"):
        self.model = model
        self.model_dir = Path(model_dir)
        self.threads = max(1, int(threads))
        self.params = {"language": language, "beam_size": int(beam_size), "best_of": 1, "temperature": 0.0,
                       "vad_filter": True, "vad_parameters": {"threshold": 0.28, "min_silence_duration_ms": 320},
                       "condition_on_previous_text": False, "word_timestamps": bool(word_timestamps),
                       "compute_type": "int8", "cpu_threads": self.threads,
                       "input_normalization": "per-30s window gain (same as live captions)",
                       "local_files_only": not allow_download}
        try:
            import faster_whisper  # noqa: F401
            self.params["engine_version"] = getattr(faster_whisper, "__version__", "unknown")
        except Exception:
            pass
        self._allow_download = bool(allow_download)
        self._model = None

    def model_files_present(self) -> bool:
        """Whether the model is on disk (no loading, no network): a local folder, or the download cache."""
        local = Path(self.model).expanduser()
        if (local / "model.bin").is_file():
            return True
        cache = self.model_dir / f"models--Systran--faster-whisper-{self.model}"
        return any(cache.glob("snapshots/*/model.bin"))

    def ensure_ready(self) -> None:
        if self._model is not None:
            return
        try:
            from faster_whisper import WhisperModel
        except Exception as exc:
            raise TranscriptionUnavailable(f"faster-whisper is not installed ({exc.__class__.__name__}); "
                                           "install requirements-optional.txt") from exc
        try:
            self._model = WhisperModel(self.model, device="cpu", compute_type="int8", cpu_threads=self.threads,
                                       download_root=str(self.model_dir), local_files_only=not self._allow_download)
        except Exception as exc:
            raise TranscriptionUnavailable(f"ASR model {self.model!r} could not be loaded from {self.model_dir} "
                                           f"({exc.__class__.__name__}: {str(exc)[:160]})") from exc

    def transcribe_pcm(self, audio) -> List[Dict[str, Any]]:
        self.ensure_ready()
        p = self.params
        segments, _info = self._model.transcribe(
            normalize_windows(audio), language=p["language"], beam_size=p["beam_size"], best_of=p["best_of"],
            temperature=p["temperature"], vad_filter=p["vad_filter"], vad_parameters=p["vad_parameters"],
            condition_on_previous_text=p["condition_on_previous_text"], word_timestamps=p["word_timestamps"])
        out = []
        for seg in segments:
            item = {"start": float(seg.start), "end": float(seg.end), "text": str(seg.text),
                    "avg_logprob": float(getattr(seg, "avg_logprob", 0.0)),
                    "no_speech_prob": float(getattr(seg, "no_speech_prob", 0.0))}
            words = getattr(seg, "words", None)
            if words:
                item["words"] = [{"start": float(w.start), "end": float(w.end), "word": str(w.word),
                                  "probability": float(getattr(w, "probability", 0.0))} for w in words]
            out.append(item)
        return out


def normalize_windows(audio):
    """Gain-normalize quiet stage speech per 30 s window (identical approach to the live caption engine)."""
    import numpy as np
    if audio.size == 0:
        return audio
    out = np.empty_like(audio)
    win = 16000 * 30
    for start in range(0, audio.size, win):
        chunk = audio[start:start + win]
        rms = float(np.sqrt(np.mean(np.square(chunk, dtype=np.float64)))) if chunk.size else 0.0
        rms_db = 20.0 * math.log10(max(rms, 1e-6))
        peak = float(np.max(np.abs(chunk))) if chunk.size else 0.0
        if peak < 0.006 or rms_db < -58.0:
            out[start:start + win] = chunk
            continue
        p98 = float(np.percentile(np.abs(chunk), 98.5))
        gain = min(14.0, max(1.0, 0.62 / max(p98, peak * 0.7, 0.015)))
        out[start:start + win] = np.clip(chunk * gain, -1.0, 1.0)
    return out.astype("float32")


def engine_from_config(cfg: Dict[str, Any]):
    sess = cfg.get("sessions", {}) if isinstance(cfg.get("sessions"), dict) else {}
    engine = str(sess.get("asr_engine", "faster-whisper")).lower()
    if engine in ("none", "off", "disabled"):
        return None
    if engine != "faster-whisper":
        raise TranscriptionUnavailable(f"unknown ASR engine {engine!r}")
    return FasterWhisperEngine(
        model=str(sess.get("asr_model", cfg.get("asr_model", "base.en"))),
        model_dir=Path(str(sess.get("asr_model_dir", cfg.get("asr_model_dir", DEFAULT_MODEL_DIR)))).expanduser(),
        threads=int(sess.get("asr_threads", 2)), beam_size=int(sess.get("asr_beam_size", 1)),
        word_timestamps=bool(sess.get("asr_word_timestamps", False)),
        allow_download=bool(sess.get("asr_allow_download", False)))


# --------------------------------------------------------------------------- media
def has_audio(path: os.PathLike, ffprobe: Optional[str] = None) -> bool:
    ffprobe = ffprobe or _tool("ffprobe")
    res = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise RuntimeError(f"cannot read media: {res.stderr.strip()[:200]}")
    return bool(res.stdout.strip())


def extract_pcm16k(path: os.PathLike, ffmpeg: Optional[str] = None, ffprobe: Optional[str] = None):
    """Mono 16 kHz float32 samples, or None when the file has no audio stream."""
    import numpy as np
    if not has_audio(path, ffprobe):
        return None
    ffmpeg = ffmpeg or _tool("ffmpeg")
    res = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path), "-vn",
                          "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"], capture_output=True, timeout=600)
    if res.returncode != 0:
        raise RuntimeError(f"audio decode failed: {res.stderr.decode(errors='replace').strip()[:200]}")
    return np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0


# --------------------------------------------------------------------------- filtered layer
def filtered_caption_lines(observations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The public-caption filter applied to original observations (a derived, rebuildable layer)."""
    try:
        import box2_captions
    except ImportError:  # pragma: no cover
        from tools.jetson import box2_captions  # type: ignore
    lines = []
    for ob in observations:
        if (ob.get("no_speech_prob") or 0.0) >= 0.62 or (ob.get("avg_logprob") or 0.0) <= -1.25:
            continue
        text = box2_captions.clean_caption_text(ob.get("text", ""))
        if text and not box2_captions.is_whisper_hallucination(text):
            lines.append({"observation_id": ob.get("id"), "start_s": ob["start_s"], "end_s": ob["end_s"], "text": text})
    return lines


# --------------------------------------------------------------------------- worker
def transcribe_session(store: "box2_sessions.SessionStore", session_id: str, engine, *,
                       retry_failed: bool = False, follow: bool = False, idle_timeout_s: float = 30.0,
                       poll_s: float = 2.0, stop_event: Optional[threading.Event] = None,
                       ffmpeg: Optional[str] = None, ffprobe: Optional[str] = None,
                       log: Callable[[str], None] = lambda m: None) -> Dict[str, Any]:
    """Transcribe every pending segment of one session. With ``follow``, keep waiting for new segments
    while the session is still recording (up to ``idle_timeout_s`` without new work)."""
    session = store.require(session_id)
    done = failed = no_audio = 0
    if not session["transcribe"]:
        return {"session": session_id, "state": "disabled", "done": 0, "failed": 0, "no_audio": 0}
    if engine is None:
        # "unavailable" (not "disabled") so the segments stay pending and a later run can transcribe them.
        reason = "transcription engine switched off in config.json (sessions.asr_engine)"
        store.update(session_id, transcript_state="unavailable", transcript_error=reason)
        return {"session": session_id, "state": "unavailable", "error": reason, "done": 0, "failed": 0, "no_audio": 0}
    run_id = None
    idle_since = time.monotonic()
    first_pass_retry = retry_failed
    while not (stop_event and stop_event.is_set()):
        pending = store.pending_asr_segments(session_id, retry_failed=first_pass_retry)
        first_pass_retry = False
        if not pending:
            s = store.require(session_id)
            if follow and s["state"] in box2_sessions.ACTIVE_STATES and time.monotonic() - idle_since < idle_timeout_s:
                time.sleep(poll_s)
                continue
            break
        try:
            engine.ensure_ready()
        except TranscriptionUnavailable as exc:
            store.update(session_id, transcript_state="unavailable", transcript_error=str(exc)[:500])
            store.event(session_id, "transcription_unavailable", {"reason": str(exc)[:500]})
            log(f"transcription unavailable for {session_id}: {exc}")
            return {"session": session_id, "state": "unavailable", "error": str(exc), "done": done,
                    "failed": failed, "no_audio": no_audio}
        if run_id is None:
            run_id = store.start_asr_run(session_id, engine.name, engine.model, engine.params)
            store.update(session_id, transcript_state="running", transcript_error="")
        for seg in pending:
            if stop_event and stop_event.is_set():
                break
            store.set_segment_asr(session_id, seg["seq"], "running")
            path = store.segment_path(session, seg)
            try:
                audio = extract_pcm16k(path, ffmpeg, ffprobe)
                if audio is None:
                    store.set_segment_asr(session_id, seg["seq"], "no_audio", attempt=True)
                    no_audio += 1
                    continue
                obs = engine.transcribe_pcm(audio)
                ids = store.add_observations(session_id, seg["seq"], run_id, obs, offset_s=float(seg["start_offset_s"]))
                stored = [{"id": i, "start_s": float(seg["start_offset_s"]) + float(o["start"]),
                           "end_s": float(seg["start_offset_s"]) + float(o["end"]), "text": o.get("text", ""),
                           "avg_logprob": o.get("avg_logprob"), "no_speech_prob": o.get("no_speech_prob")}
                          for i, o in zip(ids, obs)]
                store.add_caption_lines(session_id, filtered_caption_lines(stored), CAPTION_FILTER_SOURCE)
                store.set_segment_asr(session_id, seg["seq"], "done", attempt=True)
                done += 1
            except Exception as exc:  # one bad segment never stops the rest
                msg = f"{exc.__class__.__name__}: {str(exc)[:300]}"
                store.set_segment_asr(session_id, seg["seq"], "failed", error=msg, attempt=True)
                store.event(session_id, "transcription_failed", {"seq": seg["seq"], "error": msg})
                log(f"transcription failed for {session_id} segment {seg['seq']}: {msg}")
                failed += 1
        idle_since = time.monotonic()
    if run_id is not None:
        store.finish_asr_run(run_id)
    state = store.refresh_transcript_state(session_id)
    return {"session": session_id, "state": state, "done": done, "failed": failed, "no_audio": no_audio}


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Transcribe one BOX2 session on this device.")
    ap.add_argument("--db", required=True)
    ap.add_argument("--sessions-dir", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--session", required=True)
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--follow", action="store_true", help="keep going while the session is recording")
    args = ap.parse_args(argv)
    try:
        os.nice(10)  # never compete with the broadcast encoder
    except OSError:
        pass
    store = box2_sessions.SessionStore(args.db, args.sessions_dir)
    cfg = _read_json(Path(args.config))
    try:
        engine = engine_from_config(cfg)
    except TranscriptionUnavailable as exc:
        store.update(args.session, transcript_state="unavailable", transcript_error=str(exc))
        print(json.dumps({"session": args.session, "state": "unavailable", "error": str(exc)}))
        return 3
    result = transcribe_session(store, args.session, engine, retry_failed=args.retry_failed, follow=args.follow,
                                log=lambda m: print(m, file=sys.stderr, flush=True))
    print(json.dumps(result))
    return 0 if result["state"] in ("complete", "disabled", "none", "pending", "running") else 3


if __name__ == "__main__":
    sys.exit(main())
