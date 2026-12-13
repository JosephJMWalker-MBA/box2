"""Improv Arena: the curated topic library and the session draw.

A session draws a fixed number of topics (10 by default) at random from the library, leaving out the ones
used recently, with a recorded seed so the draw can be replayed exactly. Nothing advances on a timer: a
topic holds as long as the material is developing. Each topic may carry a few *angles* (narrower
sub-subjects, never jokes) that the performer can ask for with "deeper" when they want to stay on it.
"""
from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import text as T

FORMAT = "box2-improv-topics"
DEFAULT_LIBRARY = Path(__file__).resolve().parent / "content" / "improv_topics.json"
DEFAULT_TOPICS = 10
MAX_ANGLES = 6
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")


class TopicError(T.ContentError):
    pass


@dataclass(frozen=True)
class Topic:
    id: str
    text: str
    tags: Tuple[str, ...]
    angles: Tuple[str, ...]


def load_library(path: Path = DEFAULT_LIBRARY) -> Dict[str, Topic]:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        raise TopicError(f"{Path(path).name}: cannot be read as JSON") from None
    if not isinstance(data, dict) or data.get("format") != FORMAT or data.get("version") != 1:
        raise TopicError(f"not a {FORMAT} version 1 file")
    out: Dict[str, Topic] = {}
    for n, raw in enumerate(data.get("topics") or [], 1):
        if not isinstance(raw, dict) or set(raw) - {"id", "text", "tags", "angles"}:
            raise TopicError(f"topic {n}: only id, text, tags and angles")
        tid = str(raw.get("id", ""))
        if not _ID.fullmatch(tid) or tid in out:
            raise TopicError(f"topic {n}: id missing, malformed or repeated")
        text = T.line(raw.get("text"), f"topic {tid}", max_len=80, link_domains=())
        angles = tuple(T.line(a, f"topic {tid} angle", max_len=80, link_domains=())
                       for a in (raw.get("angles") or [])[:MAX_ANGLES])
        tags = tuple(str(t).lower() for t in (raw.get("tags") or []) if re.fullmatch(r"[a-z-]{1,20}", str(t).lower()))
        out[tid] = Topic(tid, text, tags, angles)
    if not out:
        raise TopicError("the library has no topics")
    return out


def draw(library: Dict[str, Topic], n: int, seed: int, recent: Sequence[str] = (),
         tags: Optional[Iterable[str]] = None) -> List[str]:
    """``n`` topic ids: random (seeded), never repeated within the session, recent ones only if the library
    runs short (least recently used first)."""
    if not 1 <= n <= 50:
        raise TopicError("a session draws 1 to 50 topics")
    want = set(t.lower() for t in tags) if tags else None
    pool = [t for t in sorted(library) if want is None or want & set(library[t].tags)]
    if not pool:
        raise TopicError("no topic has those tags")
    recent_set = set(recent)
    fresh = [t for t in pool if t not in recent_set]
    rng = random.Random(seed)
    picked = rng.sample(fresh, min(n, len(fresh)))
    if len(picked) < n:
        older = [t for t in recent if t in pool and t not in picked]      # oldest first
        picked += older[: n - len(picked)]
    return picked


def update_history(path: Path, used: Sequence[str], keep: int = 300) -> List[str]:
    """Append used topic ids (most recent last) and keep the last ``keep``."""
    try:
        old = json.loads(Path(path).read_text()).get("used", [])
    except (OSError, ValueError, AttributeError):
        old = []
    seq = [t for t in old if isinstance(t, str) and t not in used] + list(used)
    seq = seq[-keep:]
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(json.dumps({"used": seq}) + "\n")
    tmp.replace(path)
    return seq


def read_history(path: Path) -> List[str]:
    try:
        return [t for t in json.loads(Path(path).read_text()).get("used", []) if isinstance(t, str)]
    except (OSError, ValueError, AttributeError):
        return []
