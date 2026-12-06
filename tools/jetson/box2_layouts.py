#!/usr/bin/env python3
"""BOX 2 adaptive broadcast layouts (Issue #11): compositions, house-programming rotation and the program guide.

What this module may change is only *how* the house broadcast is arranged. It never decides what the room
shows. Every composition is built from:

* ``base``: the canvas the stream has already produced under the authority kernel. In standby that is the
  wall sign. In private and private rehearsal it is the synthetic house card, the same for both. In a public
  mode it is the stage picture;
* ChessHeat content from ``box2_chessfeed``: only the records' own values, no analysis of its own;
* the exterior frame, only when the stream passes one. It does that only while the authority allows the
  exterior camera;
* owner-written guide lines, the schedule's own next show, and approved promotions.

Rules (tests in tests/test_l*_*.py):

* Rotation runs only in house programming. A live set or reading keeps the stage-first stream untouched, and
  nothing here can start, stop or interrupt one.
* The rotation and its timing never depend on the operating mode. Private and private rehearsal render
  identically, so a viewer cannot tell that a rehearsal started.
* A transition blends only frames of the same privacy class (room pixels or none). Leaving a mode with room
  pixels is always a cut, never a fade that carries them on.
* Any failure returns ``base``, which is already safe.
* Costs are bounded. Boards and panels are drawn when their content changes, not per frame. Each frame adds
  at most a few resizes, copies and, during a transition, one blend.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover - the stream and CI both have OpenCV
    cv2 = None

from PIL import Image, ImageDraw, ImageFont

try:
    import box2_chessfeed as cf
    import box2_presentation
except ImportError:  # pragma: no cover
    from tools.jetson import box2_chessfeed as cf, box2_presentation  # type: ignore

# --------------------------------------------------------------------------- catalog
STAGE_FIRST, HOUSE_SIGN, CHESS_FIRST, SPLIT_SCREEN, BETWEEN_SETS = (
    "stage_first", "house_sign", "chess_first", "split_screen", "between_sets")
COMPOSITIONS: Dict[str, str] = {
    STAGE_FIRST: "Stage first: the performer and captions fill the frame (every live set and reading)",
    HOUSE_SIGN: "House sign: the wall sign or house card, countdown and optional small ChessHeat card",
    CHESS_FIRST: "Chess first: a large readable board with a contextual panel",
    SPLIT_SCREEN: "Split screen: the house sign and a board side by side",
    BETWEEN_SETS: "Between sets: the stage picture with an approved-promotion panel",
}
SEGMENTS: Dict[str, Dict[str, Any]] = {
    "house_sign": {"label": "House sign", "composition": HOUSE_SIGN, "badge": "", "board_card": False,
                   "exterior": "base"},
    "chessheat_live": {"label": "ChessHeat Live", "composition": CHESS_FIRST, "badge": "CHESSHEAT LIVE",
                       "sign_inset": True, "exterior": "off"},
    "chess_chill": {"label": "Chess & Chill", "composition": SPLIT_SCREEN, "badge": "CHESS & CHILL",
                    "exterior": "off", "music": "chill", "position_s": 90},
    "position_study": {"label": "Position study", "composition": CHESS_FIRST, "badge": "POSITION STUDY",
                       "sign_inset": False, "exterior": "off"},
}
HOUSE_COMPOSITIONS = (HOUSE_SIGN, CHESS_FIRST, SPLIT_SCREEN)
EXTERIOR = ("off", "base", "inset")
FALLBACK = "house_sign"
DEFAULT_ROTATION: Tuple[Tuple[str, float], ...] = (
    ("house_sign", 300.0), ("chessheat_live", 240.0), ("chess_chill", 600.0), ("position_study", 180.0))
MIN_DWELL, MAX_DWELL = 30.0, 3600.0
MAX_ROTATION = 8
MAX_GUIDE, MAX_GUIDE_TEXT = 12, 80
MAX_HOLD_MIN = 720.0
STATE_FILE = "layout.json"

DEFAULTS: Dict[str, Any] = {
    "enabled": False,               # off until the owner turns it on: the stream is unchanged
    "rotation": [list(r) for r in DEFAULT_ROTATION],
    "transition": "crossfade",      # crossfade | cut
    "transition_s": 1.0,
    "between_sets": False,          # the between-sets promotion composition (public stage, nobody framed)
    "segments": {},                 # per-segment overrides of SEGMENTS (composition, exterior, badge...)
}


def settings(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """config.json ``layouts`` with defaults; anything invalid falls back to the default (never raises)."""
    raw = (cfg or {}).get("layouts") if isinstance(cfg, dict) else None
    s = json.loads(json.dumps(DEFAULTS))
    if not isinstance(raw, dict):
        return s
    s["enabled"] = raw.get("enabled") is True
    s["between_sets"] = raw.get("between_sets") is True
    if raw.get("transition") in ("crossfade", "cut"):
        s["transition"] = raw["transition"]
    if isinstance(raw.get("transition_s"), (int, float)) and 0 <= float(raw["transition_s"]) <= 5:
        s["transition_s"] = float(raw["transition_s"])
    try:
        s["rotation"] = [list(r) for r in parse_rotation(raw.get("rotation", s["rotation"]))]
    except ValueError:
        pass
    segs = raw.get("segments")
    if isinstance(segs, dict):
        for sid, over in segs.items():
            if sid in SEGMENTS and isinstance(over, dict):
                clean = {}
                if over.get("composition") in HOUSE_COMPOSITIONS:
                    clean["composition"] = over["composition"]
                if over.get("exterior") in EXTERIOR:
                    clean["exterior"] = over["exterior"]
                for k in ("board_card", "sign_inset"):
                    if isinstance(over.get(k), bool):
                        clean[k] = over[k]
                if isinstance(over.get("badge"), str):
                    try:
                        clean["badge"] = box2_presentation.safe_text(over["badge"], max_len=24).upper()
                    except ValueError:
                        pass
                if isinstance(over.get("position_s"), (int, float)) and 20 <= float(over["position_s"]) <= 900:
                    clean["position_s"] = float(over["position_s"])
                s["segments"][sid] = clean
    s["chessheat"] = cf.settings(raw)
    return s


def segment_spec(s: Dict[str, Any], sid: str) -> Dict[str, Any]:
    spec = dict(SEGMENTS[sid])
    spec.update((s.get("segments") or {}).get(sid) or {})
    return spec


def parse_rotation(raw: Any) -> List[Tuple[str, float]]:
    """``[["house_sign", 300], ...]`` or ``"house_sign=300,chess_chill=600"``: 1-8 known segments, 30-3600 s."""
    items: List[Tuple[Any, Any]] = []
    if isinstance(raw, str):
        for part in raw.replace(" ", ",").split(","):
            if not part:
                continue
            if "=" not in part:
                raise ValueError(f"{part!r}: write segment=seconds")
            k, v = part.split("=", 1)
            items.append((k, v))
    elif isinstance(raw, (list, tuple)):
        for r in raw:
            if not isinstance(r, (list, tuple)) or len(r) != 2:
                raise ValueError("each rotation entry is [segment, seconds]")
            items.append((r[0], r[1]))
    else:
        raise ValueError("the rotation is a list of [segment, seconds]")
    out = []
    for k, v in items:
        if k not in SEGMENTS:
            raise ValueError(f"unknown segment {str(k)[:20]!r}; segments: {', '.join(SEGMENTS)}")
        try:
            secs = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k}: the dwell is a number of seconds")
        if not MIN_DWELL <= secs <= MAX_DWELL:
            raise ValueError(f"{k}: the dwell is {MIN_DWELL:g}-{MAX_DWELL:g} seconds")
        out.append((k, secs))
    if not 1 <= len(out) <= MAX_ROTATION:
        raise ValueError(f"the rotation has 1-{MAX_ROTATION} entries")
    return out


# --------------------------------------------------------------------------- owner state (layout.json)
class LayoutStore:
    """layout.json (mode 600): the owner's hold, skip counter, rotation override and program guide. It holds no
    capture or visibility state: nothing in it can put the room on air."""

    def __init__(self, path: os.PathLike):
        self.path = Path(path)

    def load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(data, indent=1) + "\n")
        os.replace(tmp, self.path)

    # hold / release / skip
    def hold(self, segment: str, minutes: Optional[float], by: str, now: float) -> Dict[str, Any]:
        if segment not in SEGMENTS:
            raise ValueError(f"unknown segment {segment!r}; segments: {', '.join(SEGMENTS)}")
        if minutes is not None and not 1 <= float(minutes) <= MAX_HOLD_MIN:
            raise ValueError(f"a hold lasts 1-{MAX_HOLD_MIN:g} minutes (or until released)")
        d = self.load()
        d["hold"] = {"segment": segment, "until": None if minutes is None else now + float(minutes) * 60,
                     "by": by[:80], "at": now}
        self._save(d)
        return d["hold"]

    def release(self) -> bool:
        d = self.load()
        had = bool(d.get("hold"))
        d["hold"] = None
        self._save(d)
        return had

    def skip(self) -> int:
        d = self.load()
        d["skip"] = int(d.get("skip") or 0) + 1
        self._save(d)
        return d["skip"]

    def set_rotation(self, entries: Optional[Sequence[Tuple[str, float]]]) -> None:
        d = self.load()
        d["rotation"] = None if entries is None else [list(e) for e in parse_rotation(list(entries))]
        self._save(d)

    # program guide
    def guide_add(self, text: str, by: str, now: float, order: Optional[int] = None) -> Dict[str, Any]:
        clean = box2_presentation.safe_text(text, max_len=MAX_GUIDE_TEXT)
        d = self.load()
        rows = [r for r in (d.get("guide") or []) if isinstance(r, dict)]
        if len(rows) >= MAX_GUIDE:
            raise ValueError(f"the guide holds at most {MAX_GUIDE} lines; remove one first")
        gid = 1 + max([int(r["id"]) for r in rows if str(r.get("id", "")).isdigit()] or [0])
        row = {"id": str(gid), "text": clean, "order": int(order) if order is not None else 10 * gid,
               "by": by[:80], "at": now}
        rows.append(row)
        d["guide"] = rows
        self._save(d)
        return row

    def guide_remove(self, gid: str) -> bool:
        d = self.load()
        rows = [r for r in (d.get("guide") or []) if isinstance(r, dict)]
        keep = [r for r in rows if str(r.get("id")) != str(gid)]
        if len(keep) == len(rows):
            return False
        d["guide"] = keep
        self._save(d)
        return True

    def guide(self) -> List[Dict[str, Any]]:
        rows = [r for r in (self.load().get("guide") or []) if isinstance(r, dict) and r.get("id")]
        out = []
        for r in sorted(rows, key=lambda r: (int(r.get("order", 0) or 0), str(r["id"]))):
            try:  # a hand-edited file cannot bypass the rules
                out.append({"id": str(r["id"]), "text": box2_presentation.safe_text(r.get("text", ""),
                                                                                   max_len=MAX_GUIDE_TEXT),
                            "order": int(r.get("order", 0) or 0)})
            except (ValueError, TypeError):
                continue
        return out

    def effective(self, s: Dict[str, Any], now: float) -> Dict[str, Any]:
        """The rotation (owner override or config), the active hold (expired holds are ignored) and the skip
        counter."""
        d = self.load()
        try:
            rotation = parse_rotation(d["rotation"]) if d.get("rotation") else parse_rotation(s["rotation"])
        except (ValueError, KeyError):
            rotation = list(DEFAULT_ROTATION)
        hold = d.get("hold") if isinstance(d.get("hold"), dict) else None
        if hold and (hold.get("segment") not in SEGMENTS
                     or (hold.get("until") is not None and now >= float(hold["until"]))):
            hold = None
        return {"rotation": rotation, "hold": hold, "skip": int(d.get("skip") or 0),
                "overridden": bool(d.get("rotation"))}


# --------------------------------------------------------------------------- the sequencer
@dataclass
class Tick:
    segment: str
    since: float
    next_segment: Optional[str]
    ends: Optional[float]
    why: str                       # rotation | held | skipped | unavailable | fallback


class Sequencer:
    """Deterministic: the same sequence of (now, rotation, available, hold, skip) gives the same segments. The
    operating mode is not an input."""

    def __init__(self) -> None:
        self.current: Optional[str] = None
        self.index = -1
        self.since = 0.0
        self._skip: Optional[int] = None
        self._rotation: Tuple[Tuple[str, float], ...] = ()

    def _advance(self, rotation, available, now, why) -> str:
        n = len(rotation)
        for step in range(1, n + 1):
            i = (self.index + step) % n
            if available.get(rotation[i][0]):
                self.index, self.current, self.since = i, rotation[i][0], now
                return why
        self.index, self.current, self.since = -1, FALLBACK, now
        return "fallback"

    def _next(self, rotation, available) -> Optional[str]:
        n = len(rotation)
        for step in range(1, n + 1):
            i = (self.index + step) % n
            if available.get(rotation[i][0]):
                return rotation[i][0]
        return None

    def tick(self, now: float, rotation: Sequence[Tuple[str, float]], available: Dict[str, bool],
             hold: Optional[str] = None, skip: int = 0) -> Tick:
        rotation = tuple((str(a), float(b)) for a, b in rotation) or DEFAULT_ROTATION
        available = dict(available)
        available[FALLBACK] = True  # the house sign is always available
        if rotation != self._rotation:
            self._rotation = rotation
            idx = [i for i, (sid, _) in enumerate(rotation) if sid == self.current]
            self.index = idx[0] if idx else -1
        skipped = self._skip is not None and skip != self._skip
        self._skip = skip
        if hold and available.get(hold):
            if self.current != hold:
                self.current, self.since = hold, now
                idx = [i for i, (sid, _) in enumerate(rotation) if sid == hold]
                self.index = idx[0] if idx else self.index
            return Tick(hold, self.since, None, None, "held")
        why = "rotation"
        if self.current is None:
            why = self._advance(rotation, available, now, "rotation")
        elif skipped:
            why = self._advance(rotation, available, now, "skipped")
        elif not available.get(self.current):
            why = self._advance(rotation, available, now, "unavailable")
        else:
            dwell = rotation[self.index][1] if 0 <= self.index < len(rotation) else MIN_DWELL
            if now - self.since >= dwell:
                why = self._advance(rotation, available, now, "rotation")
        dwell = rotation[self.index][1] if 0 <= self.index < len(rotation) else MIN_DWELL
        nxt = self._next(rotation, available)
        return Tick(self.current, self.since, nxt if nxt != self.current else None, self.since + dwell, why)


# --------------------------------------------------------------------------- segment content
@dataclass
class BoardSpec:
    fen: "cf.Fen"
    heat: Dict[str, float] = field(default_factory=dict)
    scale: str = ""
    highlight: Tuple[str, ...] = ()
    synthetic: bool = False

    def key(self) -> Tuple[Any, ...]:
        return (self.fen.text, tuple(sorted(self.heat.items())), self.scale, self.highlight, self.synthetic)


@dataclass
class Content:
    segment: str
    composition: str
    available: bool
    reason: str = ""
    badge: str = ""
    title: str = ""
    panel: List[Tuple[str, str]] = field(default_factory=list)   # (style, text) for the contextual panel
    ticker: List[str] = field(default_factory=list)              # segment lines for the ticker (house only)
    board: Optional[BoardSpec] = None
    exterior: str = "off"
    sign_inset: bool = False
    board_card: bool = False
    music: str = "house"
    synthetic: bool = False

    def summary(self) -> Dict[str, Any]:
        return {"segment": self.segment, "composition": self.composition, "available": self.available,
                "reason": self.reason, "badge": self.badge, "synthetic": self.synthetic, "music": self.music}


def _pick_metric(rec: "cf.Record", metric: str) -> str:
    m = rec.metrics()
    if metric in m:
        return metric
    return next(iter(m), "")


def _record_panel(rec: "cf.Record", metric: str, role: str, heat: bool) -> List[Tuple[str, str]]:
    """Panel rows for a record: the colour's meaning and ChessHeat's caveat always come together; provenance
    detail that does not fit is the first to go ("extra" rows)."""
    d = cf.describe(rec, metric, role)
    rows: List[Tuple[str, str]] = []
    if rec.meta:
        rows.append(("title", d["title"]))
        if d.get("meta"):
            rows.append(("body", d["meta"]))
    rows.append(("big", d["side"]))
    if d.get("last_move"):
        rows.append(("body", d["last_move"]))
    if heat and d.get("layer"):
        rows.append(("body", d["layer"]))
        rows.append(("legend", rec.scale(metric)))
        rows.append(("caveat", d["caveat"]))
    if d.get("engine") and (heat or d.get("baseline")):
        rows.append(("small", d["engine"] + (f" | {d['baseline'].replace('Engine baseline: ', 'baseline ')}"
                                             if d.get("baseline") else "")))
    if rec.meta:
        rows.append(("small", d["meta_source"]))
    rows.append(("extra", d["kind"]))
    return rows


def segment_content(sid: str, s: Dict[str, Any], feed: "cf.FeedState", now: float, since: float) -> Content:
    """What a house segment would show now, or why it is unavailable (the rotation then skips it)."""
    spec = segment_spec(s, sid)
    ch = s.get("chessheat") or cf.DEFAULTS
    c = Content(sid, spec["composition"], True, badge=spec.get("badge", ""), title=spec["label"],
                exterior=spec.get("exterior", "off"), sign_inset=bool(spec.get("sign_inset")),
                board_card=bool(spec.get("board_card")), music=spec.get("music", "house"))
    if sid == "house_sign":
        if c.board_card and feed.status == cf.LIVE and feed.live is not None:
            rec = feed.live
            metric = _pick_metric(rec, ch["metric"])
            c.board = BoardSpec(rec.fen, rec.layer(metric, ch["role"]), rec.scale(metric),
                                _move_squares(rec.last_move), rec.synthetic)
            c.panel = [("badge", "CHESSHEAT LIVE"), ("small", rec.fen.side_label)]
            c.synthetic = rec.synthetic
        return c
    if sid == "chessheat_live":
        rec = feed.live
        if rec is None or feed.status not in (cf.LIVE, cf.STALE):
            c.available = False
            c.reason = {cf.OFF: "no ChessHeat feed folder", cf.MISSING: "no current ChessHeat record",
                        cf.INVALID: "the current ChessHeat record is invalid",
                cf.EXPIRED: "the ChessHeat record is too old to show"}.get(feed.status, "no ChessHeat record")
            return c
        metric = _pick_metric(rec, ch["metric"])
        heat = rec.layer(metric, ch["role"]) if metric else {}
        c.board = BoardSpec(rec.fen, heat, rec.scale(metric) if heat else "", _move_squares(rec.last_move),
                            rec.synthetic)
        c.synthetic = rec.synthetic
        live = feed.status == cf.LIVE
        if not live:
            c.badge = "CHESSHEAT"
        head = [("badge", "CHESSHEAT LIVE" if live else "CHESSHEAT: NOT LIVE")]
        if not live:
            mins = max(1, int(round((feed.age_s or 0) / 60)))
            head.append(("warn", f"Last ChessHeat update {mins} min ago"))
        c.panel = head + _record_panel(rec, metric, ch["role"], bool(heat))
        d = cf.describe(rec, metric, ch["role"])
        c.ticker = [f"{'CHESSHEAT LIVE' if live else 'CHESSHEAT (NOT LIVE)'} | {d['side']}"
                    + (f" | {d['last_move']}" if d.get("last_move") else "")]
        if heat:
            c.ticker.append(f"Colour: {d['layer']}, {d['engine']}. {cf.CAVEAT}.")
        return c
    if sid == "chess_chill":
        pool: List["cf.Record"] = []
        if feed.status == cf.LIVE and feed.live is not None:
            pool = [feed.live]
        elif feed.library:
            pool = list(feed.library)
        elif feed.status == cf.STALE and feed.live is not None:
            pool = [feed.live]
        if not pool:
            c.available = False
            c.reason = "no ChessHeat position to show"
            return c
        step = float(spec.get("position_s", 90))
        rec = pool[int(max(0.0, now - since) // step) % len(pool)]
        c.board = BoardSpec(rec.fen, {}, "", _move_squares(rec.last_move), rec.synthetic)
        c.synthetic = rec.synthetic
        c.panel = [("badge", "CHESS & CHILL"), ("big", rec.fen.side_label)]
        if rec.meta:
            c.panel.insert(1, ("title", rec.meta.get("title") or rec.schema_label))
            c.panel.append(("small", f"Source: {rec.meta['source']}"))
        c.ticker = [f"CHESS & CHILL | {rec.fen.side_label}"
                    + (f" | {rec.meta['title']}" if rec.meta.get("title") else "")]
        return c
    if sid == "position_study":
        if not feed.studies:
            c.available = False
            c.reason = "no validated position study"
            return c
        study = feed.studies[int(since // 60) % len(feed.studies)]
        reveal = now - since >= study.reveal_after_s
        c.board = BoardSpec(study.fen, {}, "", _move_squares(study.solution[0]) if reveal else (), study.synthetic)
        c.synthetic = study.synthetic
        c.panel = [("badge", "POSITION STUDY"), ("big", study.fen.side_label)]
        if study.prompt:
            c.panel.append(("title", study.prompt))
        if reveal:
            c.panel.append(("body", f"Solution: {study.solution_text()}"))
        else:
            left = int(math.ceil(study.reveal_after_s - (now - since)))
            c.panel.append(("body", f"Solution in {left // 60}:{left % 60:02d}"))
        c.panel.append(("small", f"Source: {study.source}"))
        c.ticker = [f"POSITION STUDY | {study.fen.side_label}" + (f" | {study.prompt}" if study.prompt else "")]
        return c
    raise ValueError(f"unknown segment {sid}")


def between_content(s: Dict[str, Any], stage: Any, performer_framed: bool, mode_public_stage: bool,
                    program_live: bool) -> Optional[Content]:
    """The between-sets composition, or None (stage first). Only on the public stage, with the owner's
    switch on, no live program (reading), no one framed on stage, no set timer running, and approved promotion
    content to show."""
    if not (s.get("between_sets") and mode_public_stage) or program_live or performer_framed:
        return None
    if stage is None or getattr(stage, "state", "") != "between":
        return None
    nxt = str(getattr(stage, "next_performer", "") or "")
    promos = [p for p in (getattr(stage, "promos", None) or []) if p][:4]
    if not nxt and not promos:
        return None
    panel: List[Tuple[str, str]] = [("badge", "BETWEEN SETS")]
    if nxt:
        panel += [("small", "UP NEXT"), ("big", nxt)]
    for p in promos:
        panel.append(("body", p))
    return Content("between_sets", BETWEEN_SETS, True, badge="BETWEEN SETS", title="Between sets", panel=panel)


def _move_squares(uci: str) -> Tuple[str, ...]:
    m = cf.UCI.match(uci or "")
    return (m.group(1), m.group(2)) if m else ()


# --------------------------------------------------------------------------- plan and guide
def guide_lines(store_guide: Sequence[Dict[str, Any]], tick: Optional[Tick], countdown_epoch: Optional[float],
                now: float, tz: Any) -> List[str]:
    """The program guide: the next live show (the schedule's own), what house programming comes next (the
    sequencer's own), then the owner's lines."""
    out: List[str] = []
    if countdown_epoch and countdown_epoch > now:
        out.append(f"NEXT LIVE SHOW: {box2_presentation.showtime_label(countdown_epoch, now, tz)}")
    if tick is not None and tick.next_segment and tick.why != "held":
        out.append(f"COMING UP: {SEGMENTS[tick.next_segment]['label'].upper()}")
    out.extend(f"GUIDE: {g['text']}" for g in store_guide)
    return out


def decorate_plan(plan: "box2_presentation.Plan", content: Optional[Content], guide: Sequence[str]
                  ) -> "box2_presentation.Plan":
    """House programming only: the segment's badge and lines lead the ticker, then the guide, then the plan's
    own messages. Live and between-sets plans are returned unchanged."""
    if plan.phase != box2_presentation.HOUSE or content is None or not content.available:
        return plan
    lines: List[str] = []
    for t in list(content.ticker) + list(guide):
        try:
            lines.append(box2_presentation.safe_text(t))
        except ValueError:
            continue
    msgs = list(dict.fromkeys(lines + [m for m in plan.messages if m != "BOX 2 LIVE"])) or plan.messages
    return box2_presentation.Plan(plan.phase, content.badge or plan.badge, msgs, plan.theme, plan.theme_note,
                                  plan.lower_third, plan.countdown_epoch, plan.palette, plan.profile, plan.captions)


# --------------------------------------------------------------------------- drawing
RGB = Tuple[int, int, int]
BG_TOP, BG_BOTTOM = (14, 16, 32), (30, 18, 44)
PANEL_BG = (22, 24, 44)
ACCENT: RGB = (240, 150, 64)
GOLD: RGB = (224, 165, 38)
TEXT: RGB = (246, 244, 236)
MUTED: RGB = (178, 182, 204)
WARN: RGB = (255, 128, 96)
LIGHT_SQ: RGB = (234, 214, 178)
DARK_SQ: RGB = (168, 122, 86)
FONT_FILES = {
    "bold": ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    "regular": ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
}
GLYPHS = {"k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟"}


@lru_cache(maxsize=64)
def font(kind: str, size: int) -> Tuple[Any, bool]:
    """(font, is_truetype). DejaVu has the chess glyphs; without it pieces are drawn as letters."""
    for path in FONT_FILES.get(kind, FONT_FILES["regular"]):
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size), "dejavu" in path.lower()
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size), False
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default(), False


def text_sizes(out_h: int) -> Dict[str, int]:
    """Text heights per style, scaled to the output: legible on a phone at a 360-line stream (secondary text
    stays at least ~9 pixels tall there)."""
    return {"badge": max(14, out_h // 26), "title": max(14, out_h // 28), "big": max(16, out_h // 20),
            "body": max(12, out_h // 34), "small": max(11, out_h // 40), "caveat": max(11, out_h // 40),
            "warn": max(12, out_h // 34), "legend": max(11, out_h // 40), "extra": max(11, out_h // 40)}


def heat_rgba(value: float, scale: str) -> Optional[Tuple[int, int, int, float]]:
    """The ChessHeat viewer's colours (viewer/app.js getColor / getRecurrenceColor)."""
    if scale == "regret":
        return (229, 62, 62, max(0.0, min(200.0, value)) / 200.0 * 0.8)
    if scale == "outcome":
        if value > 0:
            return (49, 130, 206, min(300.0, value) / 300.0 * 0.7)
        return (229, 62, 62, min(300.0, abs(value)) / 300.0 * 0.7)
    if scale == "count":
        return (128, 90, 213, 0.2 + min(15.0, value) / 15.0 * 0.6)
    if scale == "mate":
        return (221, 107, 32, 0.7) if value > 0 else None
    if scale == "recurrence":
        if value <= 0:
            return None
        frac = value if value <= 1 else min(10.0, value) / 10.0
        return (56, 161, 105, 0.2 + frac * 0.7)
    return None


LEGENDS = {"regret": "no tint 0 cp  ->  strong red 200+ cp regret", "outcome": "red: below 0 cp  |  blue: above",
           "count": "pale: few moves  ->  deep purple: 15+", "mate": "orange: a mate outcome",
           "recurrence": "pale: rare  ->  deep green: frequent"}


def _blend(base: RGB, rgba: Optional[Tuple[int, int, int, float]]) -> RGB:
    if not rgba:
        return base
    r, g, b, a = rgba
    return (int(base[0] * (1 - a) + r * a), int(base[1] * (1 - a) + g * a), int(base[2] * (1 - a) + b * a))


def render_board(spec: BoardSpec, size: int) -> np.ndarray:
    """A board image (BGR, ``size`` square) with coordinates; white at the bottom."""
    size = int(size)
    margin = max(10, size // 22)
    sq = (size - 2 * margin) // 8
    inner = sq * 8
    off = (size - inner) // 2
    img = Image.new("RGB", (size, size), (34, 30, 40))
    draw = ImageDraw.Draw(img)
    glyph_font, has_glyphs = font("regular", int(sq * 0.84))
    letter_font, _ = font("bold", int(sq * 0.5))
    coord_font, _ = font("bold", max(9, int(margin * 0.72)))
    hl = set(spec.highlight)
    for row in range(8):
        for col in range(8):
            name = f"{cf.FILES[col]}{8 - row}"
            base = LIGHT_SQ if (row + col) % 2 == 0 else DARK_SQ
            colour = base
            if name in spec.heat:
                colour = _blend(colour, heat_rgba(spec.heat[name], spec.scale))
            if name in hl:
                colour = _blend(colour, (247, 236, 90, 0.45))
            x0, y0 = off + col * sq, off + row * sq
            draw.rectangle([x0, y0, x0 + sq - 1, y0 + sq - 1], fill=colour)
            piece = spec.fen.board.get(name)
            if piece:
                white = piece.isupper()
                fill, stroke = ((250, 248, 240), (24, 20, 20)) if white else ((26, 22, 24), (236, 232, 222))
                cx, cy = x0 + sq / 2, y0 + sq / 2
                if has_glyphs:
                    draw.text((cx, cy + sq * 0.02), GLYPHS[piece.lower()], font=glyph_font, fill=fill, anchor="mm",
                              stroke_width=max(1, sq // 26), stroke_fill=stroke)
                else:
                    draw.ellipse([x0 + sq * 0.16, y0 + sq * 0.16, x0 + sq * 0.84, y0 + sq * 0.84], fill=fill,
                                 outline=stroke, width=max(1, sq // 20))
                    draw.text((cx, cy), piece.upper(), font=letter_font, fill=stroke, anchor="mm")
    for i in range(8):
        draw.text((off + i * sq + sq / 2, off + inner + margin / 2), cf.FILES[i], font=coord_font,
                  fill=(214, 208, 196), anchor="mm")
        draw.text((off - margin / 2, off + i * sq + sq / 2), str(8 - i), font=coord_font, fill=(214, 208, 196),
                  anchor="mm")
    if spec.synthetic:
        _synthetic_band(draw, size, size, cf.SYNTHETIC_WATERMARK)
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)


def _synthetic_band(draw: "ImageDraw.ImageDraw", w: int, h: int, text: str) -> None:
    f, _ = font("bold", max(10, h // 30))
    bh = max(16, h // 14)
    y = h // 2 - bh // 2
    draw.rectangle([0, y, w, y + bh], fill=(178, 24, 24))
    draw.text((w / 2, y + bh / 2), text, font=f, fill=(255, 255, 255), anchor="mm")


def _wrap(text: str, f: Any, width: int) -> List[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if f.getlength(trial) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


@dataclass
class PanelResult:
    image: np.ndarray
    drawn: List[str]
    overflow: bool
    min_text_px: int


def render_panel(rows: Sequence[Tuple[str, str]], w: int, h: int, out_h: int, scale: str = "") -> PanelResult:
    """The contextual panel (BGR). Optional rows (style "extra": the guide, record kind) are dropped first when
    space runs out; ``overflow`` reports that a required row did not fit (tests require it never does)."""
    res = _render_panel(rows, w, h, out_h)
    if res.overflow:
        required = [r for r in rows if r[0] != "extra"]
        fitted = list(required)
        for r in rows:  # keep as many optional rows as fit, in order
            if r[0] == "extra":
                trial = [x for x in rows if x in fitted or x is r]
                if not _render_panel(trial, w, h, out_h).overflow:
                    fitted = trial
        res = _render_panel(fitted, w, h, out_h)
    return res


def _render_panel(rows: Sequence[Tuple[str, str]], w: int, h: int, out_h: int) -> PanelResult:
    sizes = text_sizes(out_h)
    pad = max(10, w // 24)
    img = Image.new("RGB", (w, h), PANEL_BG)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, max(3, w // 120), h], fill=ACCENT)
    y = pad
    drawn: List[str] = []
    overflow = False
    smallest = 10 ** 6
    for style, text in rows:
        if style == "legend":
            sc = text
            if not sc:
                continue
            f, _ = font("regular", sizes["legend"])
            bar_h = max(8, sizes["legend"] // 2)
            need = bar_h + sizes["legend"] + pad // 2
            if y + need > h - pad:
                overflow = True
                break
            bw = w - 2 * pad
            for i in range(bw):
                v = {"regret": 200.0 * i / bw, "outcome": -300 + 600.0 * i / bw, "count": 15.0 * i / bw,
                     "mate": 1.0, "recurrence": i / bw}.get(sc, 0.0)
                c = _blend(LIGHT_SQ, heat_rgba(v, sc))
                draw.line([(pad + i, y), (pad + i, y + bar_h)], fill=c)
            y += bar_h + 4
            draw.text((pad, y), LEGENDS.get(sc, ""), font=f, fill=MUTED)
            smallest = min(smallest, sizes["legend"])
            y += sizes["legend"] + pad // 2
            drawn.append(f"[legend:{sc}]")
            continue
        kind = "bold" if style in ("badge", "title", "big", "warn") else "regular"
        f, _ = font(kind, sizes.get(style, sizes["body"]))
        colour = {"badge": ACCENT, "warn": WARN, "small": MUTED, "extra": MUTED, "caveat": GOLD}.get(style, TEXT)
        lines = _wrap(text, f, w - 2 * pad)
        line_h = int(sizes.get(style, sizes["body"]) * 1.25)
        if y + line_h * len(lines) > h - pad:
            overflow = True
            break
        for ln in lines:
            draw.text((pad, y), ln, font=f, fill=colour)
            y += line_h
        smallest = min(smallest, sizes.get(style, sizes["body"]))
        y += max(4, line_h // 4) if style in ("badge", "big", "title") else max(2, line_h // 8)
        drawn.append(text)
    return PanelResult(cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR), drawn, overflow,
                       smallest if smallest < 10 ** 6 else 0)


def _background(w: int, h: int) -> np.ndarray:
    ramp = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    top = np.array(BG_TOP[::-1], np.float32)
    bottom = np.array(BG_BOTTOM[::-1], np.float32)
    col = (top[None, :] * (1 - ramp) + bottom[None, :] * ramp).astype(np.uint8)
    return np.ascontiguousarray(np.broadcast_to(col[:, None, :], (h, w, 3)))


def _paste(dst: np.ndarray, src: np.ndarray, x: int, y: int) -> None:
    h, w = src.shape[:2]
    H, W = dst.shape[:2]
    x2, y2 = min(W, x + w), min(H, y + h)
    if x2 > x and y2 > y:
        dst[y:y2, x:x2] = src[:y2 - y, :x2 - x]


def _inset(img: np.ndarray, w: int, h: int, border: RGB = (90, 90, 110)) -> np.ndarray:
    small = cv2.resize(img, (max(2, w), max(2, h)), interpolation=cv2.INTER_AREA)
    cv2.rectangle(small, (0, 0), (small.shape[1] - 1, small.shape[0] - 1), border[::-1], max(1, h // 120))
    return small


@dataclass
class Geometry:
    board: Optional[Tuple[int, int, int]] = None          # x, y, size
    panel: Optional[Tuple[int, int, int, int]] = None     # x, y, w, h
    inset: Optional[Tuple[int, int, int, int]] = None     # the house canvas, scaled
    exterior: Optional[Tuple[int, int, int, int]] = None


def geometry(composition: str, out_w: int, out_h: int, top_h: int, sign_inset: bool, exterior: bool,
             board: bool) -> Geometry:
    """Where things go, as a pure function of the output size (tests check legibility from this)."""
    m = max(12, out_h // 45)
    ch = out_h - top_h
    g = Geometry()
    if composition == CHESS_FIRST:
        size = int(min(ch - 2 * m, out_w * 0.56))
        g.board = (m * 2, top_h + (ch - size) // 2, size)
        px = g.board[0] + size + m * 2
        pw = out_w - px - m * 2
        stack = 0
        if sign_inset:  # at most 30% of the picture height, right-aligned under the panel
            ih = int(min(ch * 0.30, pw * ch / out_w))
            iw = int(ih * out_w / ch)
            g.inset = (px + pw - iw, top_h + ch - m - ih, iw, ih)
            stack += ih + m
        if exterior:
            eh = int(ch * 0.2)
            ew = int(eh * 16 / 9)
            g.exterior = (px, top_h + ch - m - eh, ew, eh) if sign_inset and ew + m <= pw - (g.inset[2] if g.inset else 0) \
                else (px, top_h + ch - m - stack - eh, ew, eh)
            if g.exterior[1] < top_h + ch - m - stack:
                stack += eh + m
        g.panel = (px, top_h + m, pw, ch - 2 * m - stack)
    elif composition == SPLIT_SCREEN:
        half = out_w // 2
        size = int(min(ch - 2 * m, half - 3 * m))
        g.board = (half + (half - size) // 2, top_h + (ch - size) // 2, size)
        iw = half - 3 * m
        ih = int(iw * ch / out_w)
        g.inset = (2 * m, top_h + m, iw, ih)
        g.panel = (2 * m, top_h + 2 * m + ih, iw, max(0, ch - ih - 3 * m))
        if exterior:
            eh = int(ch * 0.18)
            ew = int(eh * 16 / 9)
            g.exterior = (2 * m + iw - ew, top_h + ch - m - eh, ew, eh)
            g.panel = (2 * m, g.panel[1], iw - ew - m, g.panel[3])
    elif composition == BETWEEN_SETS:
        iw = int(out_w * 0.64)
        ih = int(iw * ch / out_w)
        g.inset = (m, top_h + (ch - ih) // 2, iw, ih)
        g.panel = (iw + 2 * m, top_h + m, out_w - iw - 3 * m, ch - 2 * m)
    elif composition == HOUSE_SIGN and board:
        size = int(ch * 0.44)
        g.board = (out_w - size - 2 * m, top_h + m, size)
        g.panel = (out_w - size - 2 * m, top_h + m + size, size, max(0, int(out_h * 0.1)))
    return g


class Composer:
    """Composes house programming over the already-safe base canvas, with cached boards and panels and
    privacy-class-aware transitions."""

    def __init__(self, out_w: int, out_h: int, top_h: int, transition: str = "crossfade",
                 transition_s: float = 1.0):
        self.out_w, self.out_h, self.top_h = int(out_w), int(out_h), int(top_h)
        self.transition = transition if transition in ("crossfade", "cut") else "crossfade"
        self.transition_s = max(0.0, float(transition_s))
        self._bg = _background(self.out_w, self.out_h)
        self._board_cache: Dict[Any, np.ndarray] = {}
        self._panel_cache: Dict[Any, PanelResult] = {}
        self._last: Optional[np.ndarray] = None
        self._last_key: Optional[Tuple[str, str]] = None
        self._last_class: Optional[str] = None
        self._fade_from: Optional[np.ndarray] = None
        self._fade_start = 0.0
        self.last_panel: Optional[PanelResult] = None
        self.stats = {"board_renders": 0, "panel_renders": 0, "transitions": 0, "cuts": 0}

    def _board(self, spec: BoardSpec, size: int) -> np.ndarray:
        key = (spec.key(), size)
        img = self._board_cache.get(key)
        if img is None:
            if len(self._board_cache) > 8:
                self._board_cache.clear()
            img = render_board(spec, size)
            self._board_cache[key] = img
            self.stats["board_renders"] += 1
        return img

    def _panel(self, rows: Sequence[Tuple[str, str]], w: int, h: int, scale: str) -> PanelResult:
        key = (tuple(rows), w, h, scale)
        res = self._panel_cache.get(key)
        if res is None:
            if len(self._panel_cache) > 16:
                self._panel_cache.clear()
            res = render_panel(rows, w, h, self.out_h, scale)
            self._panel_cache[key] = res
            self.stats["panel_renders"] += 1
        self.last_panel = res
        return res

    def render(self, base: np.ndarray, content: Content, extra_rows: Sequence[Tuple[str, str]] = (),
               exterior: Optional[np.ndarray] = None) -> np.ndarray:
        """One composition, no transition. ``base`` must already be safe for the current mode."""
        comp = content.composition
        if comp == STAGE_FIRST or not content.available:
            return base
        show_ext = exterior is not None and content.exterior == "inset"
        g = geometry(comp, self.out_w, self.out_h, self.top_h, content.sign_inset, show_ext,
                     content.board is not None)
        if comp == HOUSE_SIGN:
            out = base.copy()
            if g.board and content.board is not None:
                bx, by, bs = g.board
                _paste(out, self._board(content.board, bs), bx, by)
                if g.panel and g.panel[3] > 0:
                    px, py, pw, ph = g.panel
                    _paste(out, self._panel(content.panel, pw, ph, content.board.scale).image, px, py)
            return out
        out = self._bg.copy()
        content_area = base[self.top_h:, :] if self.top_h < base.shape[0] else base
        if g.inset:
            x, y, w, h = g.inset
            _paste(out, _inset(content_area, w, h), x, y)
        if g.board and content.board is not None:
            bx, by, bs = g.board
            _paste(out, self._board(content.board, bs), bx, by)
        if g.panel and g.panel[2] > 0 and g.panel[3] > 0:
            px, py, pw, ph = g.panel
            rows = list(content.panel) + list(extra_rows)
            scale = content.board.scale if content.board is not None else ""
            _paste(out, self._panel(rows, pw, ph, scale).image, px, py)
        if show_ext and g.exterior:
            x, y, w, h = g.exterior
            _paste(out, _inset(exterior, w, h, (120, 160, 120)), x, y)
        return out

    def compose(self, base: np.ndarray, content: Optional[Content], now_mono: float, privacy_class: str,
                extra_rows: Sequence[Tuple[str, str]] = (), exterior: Optional[np.ndarray] = None) -> np.ndarray:
        """``privacy_class``: "room" while the base holds room-camera pixels (standby's wall sign, the stage),
        "none" otherwise (private, private rehearsal). A fade only ever blends frames of the same class."""
        if content is None or not content.available or content.composition == STAGE_FIRST:
            self._reset()
            return base
        frame = self.render(base, content, extra_rows, exterior)
        key = (content.segment, content.composition)
        if self._last_class is not None and privacy_class != self._last_class:
            self._fade_from = None  # a cut: never carry pixels across a privacy-class change
            self.stats["cuts"] += 1
        elif self._last_key is not None and key != self._last_key and self._last is not None:
            if self.transition == "crossfade" and self.transition_s > 0:
                self._fade_from, self._fade_start = self._last, now_mono
                self.stats["transitions"] += 1
            else:
                self._fade_from = None
                self.stats["cuts"] += 1
        out = frame
        if self._fade_from is not None:
            a = (now_mono - self._fade_start) / self.transition_s if self.transition_s > 0 else 1.0
            if a >= 1.0 or self._fade_from.shape != frame.shape:
                self._fade_from = None
            else:
                out = cv2.addWeighted(self._fade_from, 1.0 - a, frame, a, 0.0)
        self._last, self._last_key, self._last_class = out, key, privacy_class
        return out

    def _reset(self) -> None:
        self._last = self._fade_from = None
        self._last_key = self._last_class = None


# --------------------------------------------------------------------------- runtime (the stream's use)
class LayoutRuntime:
    """What the stream holds: settings, the feed, the owner's state, the sequencer and the composer."""

    def __init__(self, home: os.PathLike, cfg: Optional[Dict[str, Any]], out_w: int, out_h: int, top_h: int):
        self.home = Path(home)
        self.settings = settings(cfg)
        self.enabled = bool(self.settings["enabled"])
        self.feed = cf.ChessFeed(self.home, self.settings)
        self.store = LayoutStore(self.home / STATE_FILE)
        self.sequencer = Sequencer()
        self.composer = Composer(out_w, out_h, top_h, self.settings["transition"], self.settings["transition_s"])
        self.tick: Optional[Tick] = None
        self.content: Optional[Content] = None
        self.guide: List[str] = []
        self._next_state = 0.0
        self._state: Dict[str, Any] = {"rotation": list(DEFAULT_ROTATION), "hold": None, "skip": 0}
        self._guide_rows: List[Dict[str, Any]] = []
        self.errors = 0
        self.last_error = ""

    def update(self, now: float, countdown_epoch: Optional[float], tz: Any) -> Optional[Content]:
        """Once or twice a second: poll the feed and the owner's state, advance the rotation, build content."""
        if not self.enabled:
            return None
        if now >= self._next_state:
            self._next_state = now + 1.0
            self._state = self.store.effective(self.settings, now)
            self._guide_rows = self.store.guide()
        feed = self.feed.poll(now)
        avail = {}
        cache: Dict[str, Content] = {}
        for sid, _ in self._state["rotation"]:
            if sid not in cache:
                cache[sid] = segment_content(sid, self.settings, feed, now, now)
            avail[sid] = cache[sid].available
        hold = (self._state.get("hold") or {}).get("segment")
        if hold and hold not in cache:
            cache[hold] = segment_content(hold, self.settings, feed, now, now)
            avail[hold] = cache[hold].available
        self.tick = self.sequencer.tick(now, self._state["rotation"], avail, hold, self._state["skip"])
        self.content = segment_content(self.tick.segment, self.settings, feed, now, self.tick.since)
        self.guide = guide_lines(self._guide_rows, self.tick, countdown_epoch, now, tz)
        return self.content

    def compose(self, base: np.ndarray, now_mono: float, privacy_class: str,
                exterior: Optional[np.ndarray] = None) -> np.ndarray:
        """The house composition over ``base``; on any failure ``base`` itself (already safe), once logged by
        the caller through ``last_error``."""
        if not self.enabled or self.content is None:
            return base
        try:
            return self.composer.compose(base, self.content, now_mono, privacy_class, self.panel_extra(), exterior)
        except Exception as exc:  # noqa: BLE001 - the fallback is the safe canvas
            self.errors += 1
            self.last_error = f"{type(exc).__name__}: {exc}"[:200]
            return base

    def panel_extra(self) -> List[Tuple[str, str]]:
        return [("extra", g) for g in self.guide[:4]]

    def status(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"enabled": self.enabled}
        if not self.enabled:
            return d
        if self.tick is not None:
            d.update({"segment": self.tick.segment, "since": round(self.tick.since, 1), "why": self.tick.why,
                      "next": self.tick.next_segment, "ends": None if self.tick.ends is None else round(self.tick.ends, 1)})
        if self.content is not None:
            d["content"] = self.content.summary()
        d["hold"] = self._state.get("hold")
        d["rotation"] = [list(r) for r in self._state.get("rotation") or []]
        d["feed"] = self.feed.state.summary()
        d["errors"] = self.errors
        return d


# --------------------------------------------------------------------------- synthetic stand-ins (previews)
def synthetic_canvas(kind: str, out_w: int, out_h: int, top_h: int) -> np.ndarray:
    """Labelled stand-ins for previews and tests: no camera pixels. ``kind``: sign | private | stage |
    exterior."""
    img = Image.new("RGB", (out_w, out_h), (18, 18, 22))
    d = ImageDraw.Draw(img)
    big, _ = font("bold", max(14, out_h // 9))
    small, _ = font("bold", max(11, out_h // 36))
    mid_y = top_h + (out_h - top_h) // 2
    if kind == "sign":
        for y in range(top_h, out_h):  # a brick-ish wall
            shade = 46 + int(10 * math.sin(y / max(1, out_h / 60)))
            d.line([(0, y), (out_w, y)], fill=(shade + 14, shade - 6, shade - 12))
        bw, bh = int(out_w * 0.46), int((out_h - top_h) * 0.42)
        x0, y0 = (out_w - bw) // 2, mid_y - bh // 2
        d.rounded_rectangle([x0, y0, x0 + bw, y0 + bh], radius=bh // 10, fill=(24, 22, 30), outline=(250, 160, 70),
                            width=max(2, out_h // 180))
        d.text((out_w / 2, mid_y - bh * 0.08), "BOX 2", font=big, fill=(255, 176, 84), anchor="mm")
        d.text((out_w / 2, mid_y + bh * 0.28), "CANTON REFINERY", font=small, fill=(230, 230, 236), anchor="mm")
        label = "SYNTHETIC WALL-SIGN STAND-IN (NO CAMERA PIXELS)"
    elif kind == "private":
        for y in range(out_h):
            t = y / out_h
            d.line([(0, y), (out_w, y)], fill=(int(14 + 22 * t), int(10 + 12 * t), int(10 + 20 * t)))
        d.text((out_w / 2 - out_w * 0.08, mid_y), "BOX 2", font=big, fill=(240, 150, 64), anchor="mm")
        label = "SYNTHETIC HOUSE-CARD STAND-IN (NO CAMERA PIXELS)"
    elif kind == "stage":
        for y in range(top_h, out_h):
            t = (y - top_h) / max(1, out_h - top_h)
            d.line([(0, y), (out_w, y)], fill=(int(40 + 30 * t), int(30 + 20 * t), int(34 + 16 * t)))
        cx = out_w // 2
        d.ellipse([cx - out_h * 0.05, mid_y - out_h * 0.22, cx + out_h * 0.05, mid_y - out_h * 0.12], fill=(70, 66, 80))
        d.rectangle([cx - out_h * 0.08, mid_y - out_h * 0.12, cx + out_h * 0.08, out_h - out_h * 0.08], fill=(62, 58, 74))
        d.line([(cx + out_h * 0.16, mid_y - out_h * 0.06), (cx + out_h * 0.16, out_h - out_h * 0.06)],
               fill=(150, 150, 160), width=max(2, out_h // 200))
        label = "SYNTHETIC STAGE STAND-IN (NO CAMERA PIXELS)"
    else:
        d.rectangle([0, 0, out_w, out_h], fill=(44, 52, 46))
        for i in range(6):
            x = int(out_w * (0.08 + i * 0.15))
            d.line([(x, int(out_h * 0.55)), (x + int(out_w * 0.05), out_h)], fill=(200, 200, 160), width=max(2, out_h // 90))
        label = "SYNTHETIC EXTERIOR STAND-IN"
    d.rectangle([0, out_h - small.size * 2 if hasattr(small, "size") else out_h - 30, out_w, out_h], fill=(150, 20, 20))
    d.text((out_w / 2, out_h - (small.size if hasattr(small, "size") else 15)), label, font=small,
           fill=(255, 255, 255), anchor="mm")
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
