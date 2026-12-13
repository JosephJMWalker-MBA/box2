"""Program audio: intros, transitions, a video's sound, topic announcements and optional canned laughter.

An offline model and its preparation tools. It produces one stereo **program stem** in blocks; mixing that stem
into the broadcast (beside the existing music ducking in ``box2_stream``) is the gated renderer integration
(Issue #22), so nothing here plays on the Jetson yet.

Rules, in order of priority:

1. **Authority.** The stem is silent unless the panel context is presentable (a public mode and the stage
   view). When that is lost, every sound stops within one block (20 ms) and nothing queued plays later.
   Program audio never opens, routes or records the room microphone.
2. **The stage microphone comes first.** Speech on the microphone (the same -35 dBFS threshold as the music
   ducking) ducks every program sound quickly (50 ms) to -18 dB. The duck holds for 3 s after the last
   speech, so pauses for timing do not bring program sound back up, then recovers smoothly (1.5 s).
3. **Laughter only in a gap.** Canned laughter is optional (the package gives a segment laughter sounds, and
   the performer or host asks for it). It starts only after 0.6 s without speech, gives up after 4 s, and
   stops at once if the performer speaks over it.
4. **Announcements wait for a gap.** A topic announcement (prepared in advance with a synthetic voice) starts
   after 0.5 s without speech, gives up after 10 s, and dips the other program sounds while it speaks.
5. **A video's sound follows the program clock**: held means silent, resumed means it continues from the
   clock, and it is never ahead of the picture.
6. **Self-trigger prevention.** Every block in which Box 2 makes sound is reported to
   ``VoiceGate.note_synthetic`` (with the announcement's words), so the spoken-command gate refuses anything
   it might have heard from the loudspeaker. Each sound's window is also a ``program_audio`` ledger record, and
   the material export marks captions that overlap one.
7. **Fail safe.** A missing or unreadable sound is skipped and recorded; the mixer never raises into the
   broadcast loop. The stem is limited to a ceiling well below full scale.

Preparation (run before the show, never on air): ``prepare`` converts any sound or a video's sound track to the
one format the mixer reads (48 kHz, stereo, 16-bit WAV, loudness-normalised with FFmpeg's ``loudnorm``), and
``synthesize`` renders an announcement with FFmpeg's built-in Flite voice (in the Jetson's FFmpeg 8.0.1 build).
"""
from __future__ import annotations

import argparse
import hashlib
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from . import text as T

RATE = 48000
CHANNELS = 2
BLOCK = 960                       # 20 ms
MAX_PREP_S = 900.0


class AudioError(T.ContentError):
    pass


# ------------------------------------------------------------------------------------------ the clips
class WavClip:
    """A prepared WAV, memory-mapped (a 15-minute sound track costs no RAM until read). Strict: 48 kHz,
    stereo, 16-bit PCM, or AudioError."""

    def __init__(self, path: Path):
        self.path = Path(path)
        with self.path.open("rb") as f:
            head = f.read(12)
            if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                raise AudioError("not a WAV file")
            fmt, offset, size = None, None, None
            pos = 12
            while True:
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                cid, clen = hdr[:4], struct.unpack("<I", hdr[4:])[0]
                if cid == b"fmt ":
                    fmt = f.read(clen)
                elif cid == b"data":
                    offset, size = pos + 8, clen
                    break
                else:
                    f.seek(clen, 1)
                pos += 8 + clen + (clen & 1)
                f.seek(pos)
        if fmt is None or offset is None:
            raise AudioError("a WAV file without format or data")
        tag, ch, rate, _br, _align, bits = struct.unpack("<HHIIHH", fmt[:16])
        if (tag, ch, rate, bits) != (1, CHANNELS, RATE, 16):
            raise AudioError("not a prepared sound (48 kHz stereo 16-bit PCM): run audio prepare")
        frames = min(size, self.path.stat().st_size - offset) // 4
        self.frames = int(frames)
        self.duration_s = self.frames / RATE
        self._data = np.memmap(self.path, dtype="<i2", mode="r", offset=offset, shape=(self.frames, CHANNELS)) \
            if self.frames else np.zeros((0, CHANNELS), dtype="<i2")

    def read(self, start: int, n: int) -> np.ndarray:
        """``n`` frames from ``start`` as float32, zero outside the clip."""
        out = np.zeros((n, CHANNELS), dtype=np.float32)
        a, b = max(0, start), min(self.frames, start + n)
        if b > a:
            out[a - start:b - start] = self._data[a:b].astype(np.float32) / 32768.0
        return out


# ---------------------------------------------------------------------------------------- preparation
def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def prepare(src: Path, dst: Path, loudness: float = -24.0, true_peak: float = -2.0,
            max_s: float = MAX_PREP_S, ffmpeg: str = "ffmpeg") -> str:
    """Any sound, or a video's sound track, -> a prepared WAV (mode 600). Returns its SHA-256."""
    src, dst = Path(src), Path(dst)
    if not src.is_file() or src.is_symlink():
        raise AudioError("the sound to prepare is missing or not a regular file")
    if shutil.which(ffmpeg) is None:
        raise AudioError("FFmpeg is needed to prepare sounds")
    dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.wav")
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vn", "-map", "0:a:0",
           "-t", f"{max_s:g}", "-af", f"loudnorm=I={loudness:g}:TP={true_peak:g}:LRA=11",
           "-ar", str(RATE), "-ac", str(CHANNELS), "-c:a", "pcm_s16le", "-f", "wav", str(tmp)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=600)
        if r.returncode != 0:
            raise AudioError("FFmpeg could not read a sound track from that file")
        clip = WavClip(tmp)
        if clip.frames < RATE // 20:
            raise AudioError("the prepared sound is shorter than 50 ms")
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
    return _sha(dst)


def synthesize(text: str, dst: Path, voice: str = "slt", ffmpeg: str = "ffmpeg") -> str:
    """An announcement in FFmpeg's built-in Flite voice, prepared like any other sound."""
    words = T.line(text, "announcement", max_len=120, link_domains=())
    with tempfile.TemporaryDirectory() as td:
        tf = Path(td) / "text.txt"
        tf.write_text(words)
        raw = Path(td) / "raw.wav"
        r = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            f"flite=textfile={tf}:voice={voice}", str(raw)], capture_output=True, timeout=120)
        if r.returncode != 0 or not raw.exists():
            raise AudioError("this FFmpeg cannot synthesize speech (it needs --enable-libflite)")
        return prepare(raw, dst, ffmpeg=ffmpeg)


def announcement_file(cache: Path, text: str) -> Path:
    """Where a prepared announcement for these words lives (one file per distinct text)."""
    return Path(cache) / f"{hashlib.sha256(text.encode()).hexdigest()[:16]}.wav"


def prepare_announcements(texts: Sequence[str], cache: Path, synth: Callable[[str, Path], str] = synthesize) -> int:
    """Render every announcement ahead of the show. Returns how many were made (existing ones are kept)."""
    made = 0
    for t in dict.fromkeys(texts):
        p = announcement_file(cache, t)
        if not p.exists():
            synth(t, p)
            made += 1
    return made


# ------------------------------------------------------------------------------------------- the mixer
@dataclass(frozen=True)
class AudioConfig:
    level: float = 0.5                  # the program stem before ducking (the microphone stays louder)
    duck_gain: float = 0.125            # under speech: -18 dB
    voice_threshold_dbfs: float = -35.0  # the broadcast's music ducking threshold
    attack_tau: float = 0.05
    hold_s: float = 3.0                 # pauses shorter than this never bring program sound back up
    release_tau: float = 1.5
    laugh_gap_s: float = 0.6
    laugh_wait_s: float = 4.0
    announce_gap_s: float = 0.5
    announce_wait_s: float = 10.0
    announce_duck: float = 0.3          # other program sounds under an announcement
    ceiling: float = 0.6                # the stem's peak limit


@dataclass
class _Play:
    kind: str                           # intro, transition, closing, laughter, announcement
    clip: WavClip
    text: str
    start: float
    pos: int = 0


@dataclass
class _Request:
    kind: str
    path: Path
    text: str
    at: float


@dataclass
class ProgramAudio:
    """One per running show. Feed ``render`` consecutive blocks; collect ``drain_events`` for the ledger."""
    cfg: AudioConfig = field(default_factory=AudioConfig)
    open_clip: Callable[[Path], WavClip] = WavClip
    on_synthetic: Optional[Callable[[float, float, str], None]] = None
    gain: float = 1.0
    hold_until: float = -1e9
    last_voice: float = -1e9
    queue: List[_Request] = field(default_factory=list)
    playing: List[_Play] = field(default_factory=list)
    video: Optional[Tuple[str, Path, float]] = None     # (item key, sound file, position in seconds)
    events: List[Dict[str, Any]] = field(default_factory=list)
    _clips: Dict[Path, WavClip] = field(default_factory=dict)
    _video_open: Optional[Tuple[str, float]] = None
    _video_missing: Optional[str] = None

    # ---------------------------------------------------------------------------------- inputs
    def request(self, kind: str, path: Optional[Path], now: float, text: str = "") -> None:
        if kind not in ("intro", "transition", "closing", "laughter", "announcement"):
            raise ValueError(kind)
        if path is None:
            return
        self.queue.append(_Request(kind, Path(path), text, now))

    def set_video(self, key: Optional[str], path: Optional[Path], position_s: Optional[float]) -> None:
        """The current video item's sound and its program-clock position; None: no video sound now."""
        self.video = None if (key is None or path is None or position_s is None) else (key, Path(path), position_s)

    def _clip(self, path: Path) -> Optional[WavClip]:
        if path not in self._clips:
            try:
                self._clips[path] = self.open_clip(path)
            except (OSError, AudioError, ValueError):
                return None
        return self._clips[path]

    def _event(self, now: float, event: str, **f) -> None:
        self.events.append(dict({"t": round(now, 3), "event": event, "source": "program_audio"}, **f))

    def drain_events(self) -> List[Dict[str, Any]]:
        out, self.events = self.events, []
        return out

    # ------------------------------------------------------------------------------------- stop
    def _close(self, p: _Play, now: float, reason: str) -> None:
        self._event(now, "program_audio", kind=p.kind, start=round(p.start, 3), end=round(now, 3), reason=reason)

    def _close_video(self, now: float, reason: str) -> None:
        if self._video_open:
            key, start = self._video_open
            self._event(now, "program_audio", kind="video", item=key, start=round(start, 3), end=round(now, 3),
                        reason=reason)
            self._video_open = None

    def silence(self, now: float, reason: str) -> None:
        for p in self.playing:
            self._close(p, now, reason)
        for q in self.queue:
            self._event(now, "audio_skipped", kind=q.kind, reason=reason)
        self.playing, self.queue = [], []
        self._close_video(now, reason)

    # ----------------------------------------------------------------------------------- render
    def render(self, now: float, mic_dbfs: float, presentable: bool, frames: int = BLOCK) -> np.ndarray:
        """The program stem for [now, now + frames / RATE). Never raises for content problems."""
        dt = frames / RATE
        end = now + dt
        if not presentable:                                    # silent from this block on; nothing resumes
            if self.playing or self.queue or self._video_open:
                self.silence(now, "presentation lost")
            return np.zeros((frames, CHANNELS), dtype=np.float32)

        speaking = mic_dbfs >= self.cfg.voice_threshold_dbfs
        if speaking:
            self.hold_until = end + self.cfg.hold_s
            self.last_voice = end
            for p in [p for p in self.playing if p.kind == "laughter"]:
                self.playing.remove(p)                         # never laugh over the performer
                self._close(p, now, "the performer spoke")
        quiet_for = now - self.last_voice

        for q in list(self.queue):                             # start what may start now
            gap, wait = {"laughter": (self.cfg.laugh_gap_s, self.cfg.laugh_wait_s),
                         "announcement": (self.cfg.announce_gap_s, self.cfg.announce_wait_s)}.get(q.kind, (0.0, 5.0))
            if now - q.at > wait:
                self.queue.remove(q)
                self._event(now, "audio_skipped", kind=q.kind, reason="no gap in the speech" if gap else "late")
                continue
            if quiet_for < gap or speaking and gap:
                continue
            self.queue.remove(q)
            clip = self._clip(q.path)
            if clip is None:
                self._event(now, "audio_unavailable", kind=q.kind)
                continue
            if q.kind == "laughter":
                for p in [p for p in self.playing if p.kind == "laughter"]:
                    self.playing.remove(p)
                    self._close(p, now, "replaced")
            self.playing.append(_Play(q.kind, clip, q.text, now))

        target = self.cfg.duck_gain if now < self.hold_until else 1.0
        tau = self.cfg.attack_tau if target < self.gain else self.cfg.release_tau
        g0 = self.gain
        self.gain = g0 + (1.0 - math.exp(-dt / tau)) * (target - g0)
        ramp = np.linspace(g0, self.gain, frames, dtype=np.float32)[:, None]

        announcing = any(p.kind == "announcement" for p in self.playing)
        others = self.cfg.announce_duck if announcing else 1.0
        mix = np.zeros((frames, CHANNELS), dtype=np.float32)
        audible_text: Optional[str] = None
        for p in list(self.playing):
            block = p.clip.read(p.pos, frames)
            p.pos += frames
            mix += block * (1.0 if p.kind == "announcement" else others)
            if p.kind == "announcement":
                audible_text = p.text
            elif audible_text is None:
                audible_text = ""
            if p.pos >= p.clip.frames:
                self.playing.remove(p)
                self._close(p, now + (p.clip.frames - (p.pos - frames)) / RATE, "finished")

        if self.video is not None:
            key, path, pos_s = self.video
            clip = self._clip(path)
            if clip is None:
                if self._video_missing != key:             # reported once; the picture carries on silently
                    self._event(now, "audio_unavailable", kind="video", item=key)
                    self._video_missing = key
            elif 0 <= pos_s < clip.duration_s:
                if self._video_open and self._video_open[0] != key:
                    self._close_video(now, "next item")
                if not self._video_open:
                    self._video_open = (key, now)
                mix += clip.read(int(round(pos_s * RATE)), frames) * others
                audible_text = audible_text if audible_text is not None else ""
            else:
                self._close_video(now, "finished")
        else:
            self._close_video(now, "stopped")

        out = mix * self.cfg.level * ramp
        knee = 0.8 * self.cfg.ceiling
        over = np.abs(out) > knee
        if np.any(over):
            span = self.cfg.ceiling - knee
            out[over] = np.sign(out[over]) * (knee + span * np.tanh((np.abs(out[over]) - knee) / span))
        if audible_text is not None and self.on_synthetic is not None:
            try:
                self.on_synthetic(now, end, audible_text)
            except Exception:
                pass
        return out.astype(np.float32)


def apply_cues(audio: ProgramAudio, cues: Sequence[Tuple[str, Optional[Path], str]], now: float,
               announcements: Optional[Path]) -> None:
    """Queue the cues. An announcement plays only from its file prepared in advance (never synthesized on
    air); a missing one is recorded and skipped."""
    for kind, path, text in cues:
        if kind == "announcement":
            path = announcement_file(announcements, text) if announcements is not None else None
            if path is None or not path.exists():
                audio._event(now, "audio_unavailable", kind=kind)
                continue
        audio.request(kind, path, now, text)


# ------------------------------------------------------------------------------- from the engine's state
def cues_from_records(records: Sequence[Mapping[str, Any]], show: Any) -> List[Tuple[str, Optional[Path], str]]:
    """The one-shot sounds the engine's records call for: (kind, file, announcement text)."""
    out: List[Tuple[str, Optional[Path], str]] = []
    pkg = show.package
    starting = {r.get("segment") for r in records if r.get("event") == "segment_started"}
    for r in records:
        seg = pkg.segments.get(r.get("segment") or "")
        if seg is None:
            continue
        snd = seg.sounds
        ev = r.get("event")
        if ev == "segment_started" and snd.get("intro"):
            out.append(("intro", pkg.path(snd["intro"].file), ""))
        elif ev in ("segment_ended", "segment_complete") and snd.get("closing"):
            out.append(("closing", pkg.path(snd["closing"].file), ""))
        elif ev == "item_started" and r.get("role") == "item":
            if r.get("kind") == "topic" and seg.announce:
                topic = show.library.get(r.get("item"))
                if topic is not None:
                    out.append(("announcement", None, f"Your topic: {topic.text}"))
            elif snd.get("transition") and seg.id not in starting and r.get("how") not in ("shown again", "resumed"):
                out.append(("transition", pkg.path(snd["transition"].file), ""))
        elif ev == "laugh_requested" and snd.get("laughter"):
            laughs = snd["laughter"]
            pick = laughs[int(r.get("seq", 0)) % len(laughs)]
            out.append(("laughter", pkg.path(pick.file), ""))
    return out


def video_sound(state: Mapping[str, Any], show: Any, now: float) -> Tuple[Optional[str], Optional[Path], Optional[float]]:
    """The current video item's sound file and its program-clock position, or Nones (held, hidden, a card)."""
    from . import engine as E
    seg = show.package.segments.get(state.get("segment") or "")
    if seg is None or state.get("hidden") or state.get("ended") or not state.get("clock"):
        return None, None, None
    if state["clock"]["state"] != "playing" or state.get("package") != show.fingerprint:
        return None, None, None
    ent = E._entries(state, show)
    if not 0 <= state["index"] < len(ent):
        return None, None, None
    key, item, _t = ent[state["index"]]
    if item is None or item.kind != "video" or item.sound is None:
        return None, None, None
    pos = E.elapsed(state, now) - (seg.card_s if seg.format == "visual" else 0.0)
    return (key, show.package.path(item.sound.file), pos) if pos >= 0 else (None, None, None)


# ----------------------------------------------------------------------------------------------- CLI
def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.audio",
                                 description="Prepare program sounds (offline; never plays anything)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="a sound or a video's sound track -> a prepared WAV")
    p.add_argument("src", type=Path)
    p.add_argument("dst", type=Path)
    p = sub.add_parser("announce", help="render one announcement")
    p.add_argument("text")
    p.add_argument("dst", type=Path)
    p = sub.add_parser("topics", help="render 'Your topic: ...' for the whole Improv Arena library")
    p.add_argument("cache", type=Path)
    p.add_argument("--library", type=Path)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "prepare":
            print(f"prepared {a.dst} sha256 {prepare(a.src, a.dst)}")
        elif a.cmd == "announce":
            print(f"prepared {a.dst} sha256 {synthesize(a.text, a.dst)}")
        else:
            from . import topics as Tp
            lib = Tp.load_library(a.library) if a.library else Tp.load_library()
            n = prepare_announcements([f"Your topic: {t.text}" for t in lib.values()], a.cache)
            print(f"{n} announcement(s) rendered into {a.cache}")
    except T.ContentError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
