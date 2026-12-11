"""Box2 program engine: the weekly show package (load, verify, install).

A show package is the folder the media producer delivers each week: a MANIFEST.json (the Dec 11 format)
plus the stills it names. The Jetson needs only the stills: numbered cards, prompt images and Newsroom
graphics. Segment videos named in the manifest are not used and not copied.

Fail closed: anything unexpected refuses the whole package. Nothing here draws, plays or sends anything.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

MANIFEST = "MANIFEST.json"
LOCK = "files.sha256"            # written at install: every file the engine may read, with its SHA-256
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 200
TIMED_DECKS = ("roasts", "picture-this")          # the order they run in
CONCEALED_DECKS = ("picture-this",)                # the host must not see these before they air
ASSET_KEYS = {"id", "card", "card_start_s", "reveal_s", "end_s", "image", "image_sha256"}
SEGMENT_KEYS = {"id", "assets", "duration_s", "prompt_count", "cue_phrase", "file", "sha256", "probe",
                "title", "concealed"}
NEWS_KEYS = {"id", "file", "sha256", "topic", "kind", "source_status", "cue", "source", "date", "label"}
TOP_KEYS = {"date", "timezone", "segments", "newsroom", "status", "combined", "video_audio"}
TITLES = {"roasts": "Yurrmom Roasts", "picture-this": "Picture This"}
CONCEALED_ID = re.compile(r"[A-Za-z]{1,6}-?\d{1,3}")
CONCEALED_FILE = re.compile(r"(card)?-?\d{1,3}\.(jpg|jpeg|png)", re.IGNORECASE)


class PlanError(ValueError):
    """The package is refused. The message never contains a concealed deck's content."""


@dataclass(frozen=True)
class Item:
    id: str
    number: int
    card: str             # package-relative path
    image: str
    image_sha256: str
    card_start_s: float
    reveal_s: float
    end_s: float


@dataclass(frozen=True)
class Deck:
    id: str
    title: str
    concealed: bool
    duration_s: float
    items: Tuple[Item, ...]

    def index_at(self, position_s: float) -> Optional[int]:
        """The item showing at this position; None before 0 or at/after the end."""
        if position_s < 0 or position_s >= self.duration_s:
            return None
        lo, hi = 0, len(self.items) - 1
        while lo < hi:                      # last item whose card starts at or before the position
            mid = (lo + hi + 1) // 2
            if self.items[mid].card_start_s <= position_s:
                lo = mid
            else:
                hi = mid - 1
        return lo


@dataclass(frozen=True)
class Still:
    slot: int             # 1-based, in manifest order
    id: str
    file: str
    sha256: str
    label: str            # drawn on air with the still
    topic: str            # operator status only (never drawn)


@dataclass(frozen=True)
class ShowPlan:
    root: Path
    date: date
    tz: ZoneInfo
    decks: Dict[str, Deck]
    news: Tuple[Still, ...]
    fingerprint: str      # SHA-256 of the lock file: names this exact verified package
    hashes: Dict[str, str]  # every file the engine may read -> its verified SHA-256

    def path(self, rel: str) -> Path:
        return self.root / rel

    def local_instant(self, hhmm: str) -> float:
        """Epoch seconds of a wall-clock time on the show date in the show's time zone (DST-safe)."""
        h, m = (int(x) for x in hhmm.split(":"))
        return datetime.combine(self.date, dtime(h, m), tzinfo=self.tz).timestamp()


# --------------------------------------------------------------------------------------------- checks
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _safe_rel(rel, what: str) -> str:
    if not isinstance(rel, str) or not rel:
        raise PlanError(f"{what}: missing file name")
    p = PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts or "\\" in rel or not rel.lower().endswith((".jpg", ".jpeg", ".png")):
        raise PlanError(f"{what}: file name not allowed (must be a .jpg or .png inside the package)")
    return str(p)


def _real_file(root: Path, rel: str, what: str) -> Path:
    path = root / rel
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise PlanError(f"{what}: file missing") from None
    if path.is_symlink() or not path.is_file():
        raise PlanError(f"{what}: not a regular file")
    for parent in Path(rel).parents:
        if str(parent) != "." and (root / parent).is_symlink():
            raise PlanError(f"{what}: folder is a link")
    if root.resolve() not in path.resolve().parents:
        raise PlanError(f"{what}: outside the package")
    if st.st_size <= 0 or st.st_size > MAX_FILE_BYTES:
        raise PlanError(f"{what}: empty or too large")
    return path


def _num(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise PlanError(f"{what}: not a number")
    return float(v)


def _sha(v, what: str) -> str:
    if not isinstance(v, str) or len(v) != 64 or any(c not in "0123456789abcdef" for c in v):
        raise PlanError(f"{what}: SHA-256 missing or malformed")
    return v


def _deck(seg: dict) -> Deck:
    if not isinstance(seg, dict):
        raise PlanError("segment: not an object")
    did = seg.get("id")
    if did not in TIMED_DECKS:
        raise PlanError("segment: unknown id (expected roasts or picture-this)")
    extra = set(seg) - SEGMENT_KEYS
    if extra:
        raise PlanError(f"{did}: fields not allowed: {', '.join(sorted(extra))}")
    concealed = did in CONCEALED_DECKS or seg.get("concealed") is True
    duration = _num(seg.get("duration_s"), f"{did}: duration_s")
    assets = seg.get("assets")
    if not isinstance(assets, list) or not assets:
        raise PlanError(f"{did}: no prompts")
    if seg.get("prompt_count") is not None and seg.get("prompt_count") != len(assets):
        raise PlanError(f"{did}: prompt_count does not match the prompts listed")
    items: List[Item] = []
    seen = set()
    for n, a in enumerate(assets, start=1):
        what = f"{did} prompt {n:02d}"     # numbers only: safe for a concealed deck
        if not isinstance(a, dict):
            raise PlanError(f"{what}: not an object")
        extra = set(a) - ASSET_KEYS
        if extra:
            # Notes, captions, prompts or punchlines never travel with an on-air deck.
            raise PlanError(f"{what}: fields not allowed: {', '.join(sorted(extra))}")
        iid = a.get("id")
        if not isinstance(iid, str) or not iid or iid in seen:
            raise PlanError(f"{what}: id missing or repeated")
        if concealed:
            # A concealed deck's ids and file names are shown, logged and stored: they may hold numbers
            # only, never a description of the picture.
            names = [iid] + [PurePosixPath(str(a.get(k) or "")).name for k in ("card", "image")]
            if not (CONCEALED_ID.fullmatch(iid) and all(CONCEALED_FILE.fullmatch(n) for n in names[1:])):
                raise PlanError(f"{what}: a concealed deck's ids and file names must be numbers only")
        seen.add(iid)
        start, reveal, end = (_num(a.get(k), f"{what}: {k}") for k in ("card_start_s", "reveal_s", "end_s"))
        if not (start <= reveal < end):
            raise PlanError(f"{what}: timing must be card start <= reveal < end")
        expected_start = items[-1].end_s if items else 0.0
        if abs(start - expected_start) > 1e-6:
            raise PlanError(f"{what}: must start exactly when the previous prompt ends (no gaps or overlaps)")
        items.append(Item(id=iid, number=n, card=_safe_rel(a.get("card"), f"{what} card"),
                          image=_safe_rel(a.get("image"), f"{what} image"),
                          image_sha256=_sha(a.get("image_sha256"), f"{what} image"),
                          card_start_s=start, reveal_s=reveal, end_s=end))
    if abs(items[-1].end_s - duration) > 1e-6:
        raise PlanError(f"{did}: the last prompt must end at duration_s")
    return Deck(id=did, title=str(seg.get("title") or TITLES[did]), concealed=concealed,
                duration_s=duration, items=tuple(items))


def _still(slot: int, s: dict) -> Still:
    what = f"newsroom {slot:02d}"
    if not isinstance(s, dict):
        raise PlanError(f"{what}: not an object")
    extra = set(s) - NEWS_KEYS
    if extra:
        raise PlanError(f"{what}: fields not allowed: {', '.join(sorted(extra))}")
    kind = str(s.get("kind") or "").lower()
    if "illustration" in kind:
        if "fictional" not in kind and "satirical" not in kind:
            raise PlanError(f"{what}: an illustration must be marked fictional or satirical")
        label = "Illustration · fictional · AI-generated"
    elif kind in ("headline", "verified headline"):
        if not s.get("source") or not s.get("date"):
            raise PlanError(f"{what}: a headline needs its source and date")
        label = f"{s['source']} · {s['date']}"
    else:
        raise PlanError(f"{what}: kind must be a fictional illustration or a verified headline")
    if s.get("label"):
        label = str(s["label"])[:80]
    return Still(slot=slot, id=str(s.get("id") or f"NEWS-{slot:02d}"), file=_safe_rel(s.get("file"), what),
                 sha256=_sha(s.get("sha256"), what), label=label, topic=str(s.get("topic") or "")[:120])


def parse_manifest(manifest: dict) -> Tuple[date, ZoneInfo, Dict[str, Deck], Tuple[Still, ...]]:
    if not isinstance(manifest, dict):
        raise PlanError("MANIFEST.json: not an object")
    extra = set(manifest) - TOP_KEYS
    if extra:
        raise PlanError(f"MANIFEST.json: fields not allowed: {', '.join(sorted(extra))}")
    try:
        show_date = date.fromisoformat(str(manifest.get("date")))
        tz = ZoneInfo(str(manifest.get("timezone")))
    except Exception:
        raise PlanError("MANIFEST.json: date (YYYY-MM-DD) and timezone (e.g. America/New_York) required") from None
    segs = manifest.get("segments")
    if not isinstance(segs, list):
        raise PlanError("MANIFEST.json: segments must be a list")
    decks: Dict[str, Deck] = {}
    for seg in segs:
        d = _deck(seg)
        if d.id in decks:
            raise PlanError(f"{d.id}: listed twice")
        decks[d.id] = d
    news_raw = manifest.get("newsroom") or []
    if not isinstance(news_raw, list) or len(news_raw) > 8:
        raise PlanError("MANIFEST.json: newsroom must be a list of at most 8 graphics")
    news = tuple(_still(i, s) for i, s in enumerate(news_raw, start=1))
    if not decks and not news:
        raise PlanError("MANIFEST.json: nothing to show")
    return show_date, tz, decks, news


def referenced_files(decks: Dict[str, Deck], news: Iterable[Still]) -> Dict[str, Optional[str]]:
    """Every file the engine may read -> the SHA-256 the manifest promises (None: hashed at install)."""
    files: Dict[str, Optional[str]] = {}
    for d in decks.values():
        for it in d.items:
            files.setdefault(it.card, None)
            files[it.image] = it.image_sha256
    for s in news:
        files[s.file] = s.sha256
    return files


# ------------------------------------------------------------------------------------------- loading
def load_plan(root: Path) -> ShowPlan:
    """Load an installed package. Every file is checked against the lock written at install."""
    root = Path(root)
    lock_path = _real_file(root, LOCK, "lock") if (root / LOCK).exists() else None
    if lock_path is None:
        raise PlanError("not an installed package (files.sha256 missing): use install first")
    lock: Dict[str, str] = {}
    for line in lock_path.read_text().splitlines():
        digest, _, rel = line.partition("  ")
        lock[rel] = _sha(digest, "lock")
    manifest_path = root / MANIFEST
    if MANIFEST not in lock or sha256_file(_real_file(root, MANIFEST, "MANIFEST.json")) != lock[MANIFEST]:
        raise PlanError("MANIFEST.json changed since install")
    show_date, tz, decks, news = parse_manifest(json.loads(manifest_path.read_text()))
    for rel, promised in referenced_files(decks, news).items():
        if rel not in lock:
            raise PlanError("a file the manifest names is not in the lock")
        got = sha256_file(_real_file(root, rel, "package file"))
        if got != lock[rel] or (promised is not None and got != promised):
            raise PlanError("a package file changed since install")
    return ShowPlan(root=root, date=show_date, tz=tz, decks=decks, news=news,
                    fingerprint=sha256_file(lock_path), hashes=dict(lock))


def _decode_ok(path: Path) -> Tuple[int, int]:
    """Decode a still without showing it; returns its size. Refuses anything that is not a real image."""
    import cv2  # local import: the engine itself never decodes
    import numpy as np
    img = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None or img.shape[0] < 90 or img.shape[1] < 160:
        raise PlanError("a still is not a readable image of at least 160x90")
    return int(img.shape[1]), int(img.shape[0])


def install(source: Path, programs_root: Path, now: Optional[float] = None) -> Tuple[ShowPlan, List[str]]:
    """Verify a delivered package and make it current. Writes only under programs_root.

    Layout: programs_root/current (the verified package), programs_root/previous/current-<stamp> (the
    one before). Any failure removes the new copy and leaves current untouched.
    Returns the plan and a numbers-only summary (safe to show the host: no concealed content).
    """
    source, programs_root = Path(source), Path(programs_root)
    show_date, tz, decks, news = parse_manifest(json.loads(_real_file(source, MANIFEST, "MANIFEST.json").read_text()))
    files = referenced_files(decks, news)
    if len(files) + 1 > MAX_FILES:
        raise PlanError("too many files")
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now if now is not None else time.time()))
    programs_root.mkdir(parents=True, exist_ok=True)
    new = programs_root / f".incoming-{stamp}-{os.getpid()}"
    if new.exists():
        raise PlanError("an install is already in progress")
    try:
        new.mkdir()
        lock_lines = []
        for rel in [MANIFEST] + sorted(files):
            src = _real_file(source, rel, "package file")
            dst = new / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            digest = sha256_file(dst)
            if files.get(rel) is not None and digest != files[rel]:
                raise PlanError("a file does not match the SHA-256 in MANIFEST.json")
            if rel != MANIFEST:
                _decode_ok(dst)
            lock_lines.append(f"{digest}  {rel}")
        (new / LOCK).write_text("\n".join(lock_lines) + "\n")
        load_plan(new)                         # the same check the engine runs before every show
        cur = programs_root / "current"
        kept = None
        if cur.exists():
            (programs_root / "previous").mkdir(exist_ok=True)
            kept = programs_root / "previous" / f"current-{stamp}"
            n = 1
            while kept.exists():
                n += 1
                kept = programs_root / "previous" / f"current-{stamp}-{n}"
            os.rename(cur, kept)
        try:
            os.rename(new, cur)
        except BaseException:
            if kept is not None:
                os.rename(kept, cur)           # put last week's package back
            raise
    except BaseException:
        shutil.rmtree(new, ignore_errors=True)
        raise
    plan = load_plan(programs_root / "current")
    return plan, summary(plan)


def summary(plan: ShowPlan) -> List[str]:
    lines = [f"Show date {plan.date.isoformat()} ({plan.tz.key}); package {plan.fingerprint[:12]}"]
    for did in TIMED_DECKS:
        d = plan.decks.get(did)
        if d:
            lines.append(f"{d.title}: {len(d.items)} prompts, {d.duration_s / 60:.0f} min"
                         + (" (concealed: numbers only)" if d.concealed else ""))
    lines.append(f"Newsroom: {len(plan.news)} graphics")
    return lines
