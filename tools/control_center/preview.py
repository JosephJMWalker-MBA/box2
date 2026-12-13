"""Broadcast preview from media the broadcast already writes: no second encoder, no new stream.

The installed broadcast's FFmpeg writes what it sends to Twitch into a rolling folder of 15-second MPEG-TS
pieces (the clip ring; ``status.json`` names the folder as ``clip_buffer``). The preview uses the newest
*finished* piece, never the one being written:

* **a still**: one picture taken from the start of that piece, scaled to 640 pixels wide (JPEG);
* **a short clip**: the same piece copied into MP4 for the browser, without re-encoding (``-c copy``).

Cost limits, because the broadcast comes first: one FFmpeg at a time, at most one new still every 5 seconds,
at the lowest CPU and disk priority (``nice 19``, ``ionice idle``), one thread, killed after 10 seconds. A piece
is worked on once; repeated views reuse the result. Nothing runs unless a signed-in page asks for it.

What it shows is what Twitch received, about 15 to 30 seconds late. If the newest piece is older than
2 minutes, the broadcast is not writing and the preview says so instead of showing an old picture as current.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

STILL_EVERY_S = 5.0
STALE_AFTER_S = 120.0
SETTLED_S = 1.0          # a finished piece has not been touched for at least this long
MIN_BYTES = 1024
TIMEOUT_S = 10.0
CLIP_KEEP = 2            # MP4 copies kept on disk


class PreviewUnavailable(RuntimeError):
    """The preview cannot be made; the message says why, in owner language."""


@dataclass(frozen=True)
class Piece:
    path: Path
    mtime: float
    size: int


def _low_priority(argv: list) -> list:
    out = []
    if shutil.which("ionice"):
        out += ["ionice", "-c3"]
    if shutil.which("nice"):
        out += ["nice", "-n", "19"]
    return out + argv


class Preview:
    def __init__(self, ring_dir: Callable[[], Optional[str]], work: Path, ffmpeg: Optional[str] = None,
                 clock: Callable[[], float] = time.time, run: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        self._ring_dir = ring_dir
        self.work = work
        self.ffmpeg = ffmpeg if ffmpeg is not None else shutil.which("ffmpeg")
        self.clock = clock
        self._run = run
        self._lock = threading.Lock()
        self._still: Optional[Tuple[Piece, bytes]] = None
        self._still_at = -1e9
        self._clips: Dict[Path, Path] = {}
        self.extractions = 0

    # ------------------------------------------------------------------------------------------ finding
    def ring(self) -> Path:
        raw = self._ring_dir()
        if not raw or raw == "disabled":
            raise PreviewUnavailable("The broadcast's clip ring is off, so there is nothing to preview.")
        path = Path(str(raw))
        if not path.is_absolute() or path.name != "ring" or not path.is_dir():
            raise PreviewUnavailable("The broadcast has not reported its clip ring folder yet.")
        return path

    def newest_finished(self) -> Piece:
        ring = self.ring()
        pieces = []
        try:
            with os.scandir(ring) as it:
                for e in it:
                    if e.name.startswith("seg_") and e.name.endswith(".ts") and e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        pieces.append(Piece(Path(e.path), st.st_mtime, st.st_size))
        except OSError as exc:
            raise PreviewUnavailable(f"The clip ring cannot be read ({exc.__class__.__name__}).") from None
        if len(pieces) < 2:
            raise PreviewUnavailable("The broadcast has not finished a piece yet (about 15 seconds after it starts).")
        pieces.sort(key=lambda p: p.mtime)
        now = self.clock()
        finished = [p for p in pieces[:-1] if p.size >= MIN_BYTES and now - p.mtime >= SETTLED_S]
        if not finished:
            raise PreviewUnavailable("No finished piece yet.")
        newest = finished[-1]
        if now - pieces[-1].mtime > STALE_AFTER_S:
            raise PreviewUnavailable(f"The broadcast has not written anything for {int(now - pieces[-1].mtime)} s: "
                                     "it is not sending. The last picture is not shown as current.")
        return newest

    def info(self) -> Dict[str, object]:
        try:
            p = self.newest_finished()
        except PreviewUnavailable as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "age_s": round(self.clock() - p.mtime, 1), "piece": p.path.name,
                "message": f"What Twitch received about {int(self.clock() - p.mtime) + 15} s ago."}

    # ------------------------------------------------------------------------------------------ making
    def _ffmpeg(self, args: list) -> subprocess.CompletedProcess:
        if not self.ffmpeg:
            raise PreviewUnavailable("FFmpeg is not installed on this computer.")
        argv = _low_priority([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "1", *args])
        self.extractions += 1
        try:
            r = self._run(argv, capture_output=True, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise PreviewUnavailable("Making the preview took too long and was stopped.") from None
        if r.returncode != 0:
            raise PreviewUnavailable("FFmpeg could not read the newest piece.")
        return r

    def still(self) -> Tuple[bytes, float]:
        """JPEG bytes and the picture's age in seconds."""
        with self._lock:
            now = self.clock()
            if self._still is not None and now - self._still_at < STILL_EVERY_S:
                piece, data = self._still
                return data, now - piece.mtime
            piece = self.newest_finished()
            if self._still is not None and self._still[0] == piece:
                self._still_at = now
                return self._still[1], now - piece.mtime
            r = self._ffmpeg(["-i", str(piece.path), "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "5",
                              "-f", "image2", "-c:v", "mjpeg", "pipe:1"])
            if not r.stdout.startswith(b"\xff\xd8"):
                raise PreviewUnavailable("The newest piece had no picture.")
            self._still, self._still_at = (piece, r.stdout), now
            return r.stdout, now - piece.mtime

    def clip(self) -> Tuple[Path, float]:
        """An MP4 copy of the newest finished piece (no re-encoding) and its age in seconds."""
        with self._lock:
            piece = self.newest_finished()
            out = self._clips.get(piece.path)
            if out is not None and out.exists() and out.stat().st_mtime >= piece.mtime:
                return out, self.clock() - piece.mtime
            self.work.mkdir(mode=0o700, parents=True, exist_ok=True)
            out = self.work / f"preview-{piece.path.stem}-{int(piece.mtime)}.mp4"
            tmp = out.with_suffix(".part.mp4")
            self._ffmpeg(["-y", "-i", str(piece.path), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                          "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", "-f", "mp4", str(tmp)])
            os.chmod(tmp, 0o600)
            os.replace(tmp, out)
            self._clips[piece.path] = out
            for old in sorted(self.work.glob("preview-*.mp4"), key=lambda p: p.stat().st_mtime)[:-CLIP_KEEP]:
                old.unlink(missing_ok=True)
                self._clips = {k: v for k, v in self._clips.items() if v != old}
            return out, self.clock() - piece.mtime
