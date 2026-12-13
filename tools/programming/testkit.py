"""Synthetic program packages for tests, previews and benchmarks.

Neutral numbered test cards only: no real prompt, story, character or Picture This content is ever needed to
check the platform. Stories are labelled as test fixtures and point at example.org, never at a real outlet.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import cv2
import numpy as np

from .package import MANIFEST

COLORS = [(70, 40, 160), (40, 120, 60), (150, 90, 30), (30, 100, 150), (120, 50, 120), (60, 60, 60)]
TEST_DATE = "2026-12-18"


def card(text: str, sub: str = "", color=(60, 60, 60), size=(1280, 720)) -> np.ndarray:
    w, h = size
    img = np.full((h, w, 3), color, dtype=np.uint8)
    for x in range(0, w, 80):
        cv2.line(img, (x, 0), (x, h), tuple(min(255, c + 25) for c in color), 1)
    for y in range(0, h, 80):
        cv2.line(img, (0, y), (w, y), tuple(min(255, c + 25) for c in color), 1)
    font = cv2.FONT_HERSHEY_DUPLEX
    for txt, scale, y in ((text, 3.0, h // 2), (sub, 1.1, h // 2 + 90)):
        if not txt:
            continue
        (tw, _), _ = cv2.getTextSize(txt, font, scale, 4)
        cv2.putText(img, txt, ((w - tw) // 2, y), font, scale, (245, 245, 245), 4, cv2.LINE_AA)
    return img


def write_still(path: Path, img: np.ndarray) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = ".png" if path.suffix.lower() == ".png" else ".jpg"
    ok, buf = cv2.imencode(ext, img, [cv2.IMWRITE_JPEG_QUALITY, 85] if ext == ".jpg" else [])
    assert ok
    path.write_bytes(buf.tobytes())
    return hashlib.sha256(buf.tobytes()).hexdigest()


def write_video(path: Path, seconds: float = 2.0, real: bool = False) -> str:
    """A short MP4. ``real`` uses FFmpeg (a playable test pattern); otherwise a minimal MP4 header that only
    the loader's checks need (no decoder is involved in package verification)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if real and shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=size=640x360:rate=24:duration={seconds}", "-t", str(seconds),
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True)
    else:
        box = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
        path.write_bytes(box + b"\x00\x00\x00\x08free")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_wav(path: Path, seconds: float = 1.0, freq: float = 440.0, amp: float = 0.5, rate: int = 48000,
              channels: int = 2) -> str:
    """A test tone as a 16-bit PCM WAV (the prepared format by default)."""
    import wave
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(seconds * rate)) / rate
    mono = (amp * np.sin(2 * np.pi * freq * t) * 32767).astype("<i2")
    data = np.repeat(mono[:, None], channels, axis=1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sound(root: Path, rel: str, seconds: float = 1.0, freq: float = 440.0) -> Dict[str, Any]:
    return {"file": rel, "sha256": write_wav(root / rel, seconds, freq), "rights": "generated"}


def _asset(root: Path, rel: str, img_text: str, n: int, rights: str = "generated") -> Dict[str, Any]:
    sha = write_still(root / rel, card(img_text, "TEST CARD", COLORS[n % len(COLORS)]))
    return {"file": rel, "sha256": sha, "rights": rights}


def make_package(root: Path, date: str = TEST_DATE, roasts: int = 6, picture: int = 6, stories: int = 4,
                 roast_dwell: float = 30.0, picture_dwell: float = 20.0, improv_topics: int = 10,
                 video: bool = False, mutate: Optional[Any] = None) -> Path:
    """A complete four-segment package: Newsroom (prepared), Roasts (prepared, scoring), Picture This (blind,
    concealed, numbered cards) and Improv Arena. ``mutate(manifest)`` may change the manifest before writing."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    news: List[Dict[str, Any]] = []
    for k in range(1, stories + 1):
        if k % 2:
            news.append({
                "id": f"story-{k}", "kind": "reported", "headline_source": "verbatim",
                "headline": f"Test fixture headline {k}",
                "source": {"name": "Example Wire", "url": f"https://example.org/news/{k}", "published": "2026-12-17"},
                "verified": {"by": "Host", "at": "2026-12-18"},
                "summary": f"Fixture summary {k}: the facts as reported.",
                "commentary": [{"text": f"Observation {k} for the host only.", "kind": "observation"}],
                "visual": dict(_asset(root, f"news/{k:02d}.jpg", f"NEWS {k}", k), kind="satirical_illustration"),
            })
        else:
            news.append({"id": f"story-{k}", "kind": "satire", "headline": f"Satire fixture {k}",
                         "commentary": [{"text": f"Satire angle {k}.", "kind": "satire"}]})
    roast_items = [{"id": f"r{k:02d}", "kind": "image", "visual": _asset(root, f"roasts/{k:02d}.jpg", f"ROAST {k}", k)}
                   for k in range(1, roasts + 1)]
    if video and roast_items:
        sha = write_video(root / "roasts/clip.mp4")
        roast_items.append({"id": "r-clip", "kind": "video", "duration_s": 12,
                            "visual": {"file": "roasts/clip.mp4", "sha256": sha, "rights": "generated"}})
    pt_items = [{"id": f"{k:02d}", "kind": "image", "visual": _asset(root, f"pt/{k:02d}.jpg", f"PT {k}", k)}
                for k in range(1, picture + 1)]
    manifest: Dict[str, Any] = {
        "format": "box2-program-package", "version": 1, "id": f"friday-{date}", "date": date,
        "timezone": "America/New_York",
        "rights": {"cleared_by": "Owner", "cleared_at": date,
                   "statement": "Synthetic test cards made for Box 2 tests"},
        "segments": [
            {"id": "newsroom", "format": "newsroom", "title": "Yurrmom Newsroom", "mode": "prepared",
             "intro": {"text": "Yurrmom Newsroom"}, "closing": {"text": "That was the news"},
             "stories": news},
            {"id": "roasts", "format": "visual", "title": "Yurrmom Roasts", "mode": "prepared", "scoring": "shown",
             "advance": {"auto": True, "dwell_s": roast_dwell}, "items": roast_items},
            {"id": "picture-this", "format": "visual", "title": "Picture This", "mode": "blind", "concealed": True,
             "card_s": 3, "advance": {"auto": True, "dwell_s": picture_dwell}, "items": pt_items},
            {"id": "improv", "format": "improv", "title": "Improv Arena", "mode": "blind",
             "topics": improv_topics},
        ],
        "order": ["newsroom", "roasts", "picture-this", "improv"],
    }
    if mutate is not None:
        mutate(manifest)
    (root / MANIFEST).write_text(json.dumps(manifest, indent=1))
    return root


def friday_schedule() -> Dict[str, Any]:
    from .schedule import FRIDAY_DEFAULT
    return json.loads(json.dumps(FRIDAY_DEFAULT))
