"""Video items as timestamped stills: no second continuous video decoder on the Jetson.

A program video (a short generated clip, a fictional commercial) is turned into numbered JPEG frames once,
before the show (``prepare``), in a cache folder named by the video's SHA-256. On air, the panel picks the
frame for the program clock's position (``FrameSequence.frame_at``): one small JPEG decode when the frame
changes, at most ``fps`` times a second, instead of a decoder running beside the broadcast encoder.

Phase I plays a video's picture only. Its sound is not mixed into the broadcast: the stage microphone keeps
absolute priority, and mixing program audio is a separate, later decision (Issue #19).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

DEFAULT_FPS = 10
DEFAULT_HEIGHT = 540
INDEX = "frames.json"


class MediaError(ValueError):
    pass


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def prepare(video: Path, cache_root: Path, fps: int = DEFAULT_FPS, height: int = DEFAULT_HEIGHT,
            expected_sha256: Optional[str] = None) -> Path:
    """Extract the frames (idempotent). Refuses a file whose hash differs from the package's."""
    if not shutil.which("ffmpeg"):
        raise MediaError("ffmpeg is needed to prepare video items")
    sha = _sha(video)
    if expected_sha256 and sha != expected_sha256:
        raise MediaError("the video does not match its package hash")
    out = Path(cache_root) / sha
    idx = out / INDEX
    if idx.exists():
        return out
    tmp = Path(cache_root) / f".{sha}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(mode=0o700, parents=True)
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(video), "-an", "-vf",
                    f"fps={int(fps)},scale=-2:{int(height)}", "-q:v", "4", str(tmp / "%05d.jpg")],
                   check=True, timeout=600)
    n = len(list(tmp.glob("*.jpg")))
    if n == 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise MediaError("no frames could be read from the video")
    (tmp / INDEX).write_text(json.dumps({"fps": int(fps), "frames": n, "sha256": sha}))
    os.replace(tmp, out)
    return out


class FrameSequence:
    def __init__(self, folder: Path):
        meta = json.loads((Path(folder) / INDEX).read_text())
        self.folder = Path(folder)
        self.fps = int(meta["fps"])
        self.count = int(meta["frames"])

    def index_at(self, t: float) -> int:
        return min(self.count - 1, max(0, int(t * self.fps)))

    def frame_at(self, t: float) -> Optional[np.ndarray]:
        return _read(str(self.folder / f"{self.index_at(t) + 1:05d}.jpg"))


@lru_cache(maxsize=32)
def _read(path: str) -> Optional[np.ndarray]:
    return cv2.imread(path, cv2.IMREAD_COLOR)


def frame_source(package_root: Path, cache_root: Path, hashes: dict):
    """A ``video_frame(path, t)`` for ``PanelRenderer``: only prepared videos of this package; anything
    else returns None, and the panel is then not drawn."""
    seqs = {}

    def video_frame(path: Path, t: float) -> Optional[np.ndarray]:
        rel = str(Path(path).relative_to(package_root))
        sha = hashes.get(rel)
        if not sha:
            return None
        if sha not in seqs:
            folder = Path(cache_root) / sha
            if not (folder / INDEX).exists():
                return None
            seqs[sha] = FrameSequence(folder)
        return seqs[sha].frame_at(t)
    return video_frame
