#!/usr/bin/env python3
"""BOX 2 adaptive layouts, the model (Issue #11): the segment catalog, settings, the owner's layout.json, the
house-programming sequencer, segment content and the program guide.

Pure Python: no numpy, OpenCV or PIL, so the command gateway, the Director Console and the website link can use
it without loading the video stack. The drawing (boards, panels, the composer) is in ``box2_layouts``, which
re-exports everything here. The rules are in that module's docstring.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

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
        s["chessheat"] = cf.settings(None)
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
            c.panel = [("small", f"CHESSHEAT LIVE | {rec.fen.side_label}")]
            if c.board.heat:
                c.panel.append(("caveat", cf.CAVEAT))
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
