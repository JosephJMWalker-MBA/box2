"""Synthetic test packages: neutral numbered cards and test patterns in the Dec 11 manifest format.

Used by the tests and the offline previews, so no real prompt (and no Picture This content) is ever
needed to check the engine.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

COLORS = [(70, 40, 160), (40, 120, 60), (150, 90, 30), (30, 100, 150), (120, 50, 120), (60, 60, 60)]


def _card(text: str, sub: str, color, size=(1280, 720)) -> np.ndarray:
    w, h = size
    img = np.full((h, w, 3), color, dtype=np.uint8)
    for x in range(0, w, 80):
        cv2.line(img, (x, 0), (x, h), tuple(min(255, c + 25) for c in color), 1)
    for y in range(0, h, 80):
        cv2.line(img, (0, y), (w, y), tuple(min(255, c + 25) for c in color), 1)
    font = cv2.FONT_HERSHEY_DUPLEX
    for txt, scale, y in ((text, 3.2, h // 2), (sub, 1.2, h // 2 + 90)):
        (tw, _), _ = cv2.getTextSize(txt, font, scale, 4)
        cv2.putText(img, txt, ((w - tw) // 2, y), font, scale, (245, 245, 245), 4, cv2.LINE_AA)
    return img


def _write(path: Path, img: np.ndarray) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    assert ok
    path.write_bytes(buf.tobytes())
    return hashlib.sha256(buf.tobytes()).hexdigest()


def make_package(folder: Path, show_date: str = "2026-12-18", items: int = 15, item_s: float = 120.0,
                 reveal_s: float = 3.0, news: int = 6, decks=("roasts", "picture-this"),
                 timezone: str = "America/New_York", size=(1280, 720), extra: Optional[dict] = None) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    prefix = {"roasts": ("RO", "ro"), "picture-this": ("PT", "pt")}
    segments = []
    for d in decks:
        idp, sub = prefix[d]
        assets = []
        for n in range(1, items + 1):
            card = f"media/{sub}/card{n:02d}.jpg"
            image = f"media/{sub}/{n:02d}.jpg"
            _write(folder / card, _card(f"TEST {n:02d}", "numbered card", (25, 25, 25), size))
            digest = _write(folder / image, _card(f"TEST {idp} {n:02d}", "test pattern, not a prompt",
                                                  COLORS[n % len(COLORS)], size))
            start = (n - 1) * item_s
            assets.append({"id": f"{idp}-{n:02d}", "card_start_s": start, "reveal_s": start + reveal_s,
                           "end_s": start + item_s, "card": card, "image": image, "image_sha256": digest})
        segments.append({"id": d, "duration_s": items * item_s, "prompt_count": items, "assets": assets,
                         "cue_phrase": f"box two, {d}", "file": f"{d}.mp4", "sha256": "0" * 64})
    newsroom = []
    for n in range(1, news + 1):
        f = f"media/news/NEWS-{n:02d}.jpg"
        newsroom.append({"id": f"NEWS-{n:02d}", "file": f, "kind": "fictional satirical illustration",
                         "topic": f"test topic {n:02d}", "cue": "manual reveal only",
                         "sha256": _write(folder / f, _card(f"NEWS {n:02d}", "test graphic", (90, 70, 30), size))})
    manifest = {"date": show_date, "timezone": timezone, "segments": segments, "newsroom": newsroom,
                "status": "synthetic test package"}
    if extra:
        manifest.update(extra)
    (folder / "MANIFEST.json").write_text(json.dumps(manifest, indent=1))
    return folder
