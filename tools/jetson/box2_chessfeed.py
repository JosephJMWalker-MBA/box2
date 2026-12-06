#!/usr/bin/env python3
"""BOX 2 ChessHeat feed (Issue #11 layouts): what the broadcast may show from ChessHeat, and nothing else.

ChessHeat (github.com/JosephJMWalker-MBA/ChessHeat) is a separate research system. Its CLI writes typed JSON
*viewer records* (``chessheat.cli --output FILE``):

* attribution records: ``fen``, ``root_side``, engine provenance, ``baseline_observation`` and per-square
  ``attributions`` with each square's ``implicated_moves`` (outcome and regret, typed cp or mate);
* recurrence records (``"layer": "recurrence"``): per-square principal-variation recurrence with provenance;
* paired transition records: ``source_fen``, ``transition_move``, ``resulting_fen`` and both sides' records.

This module reads those files as they are. It runs no engine and computes no chess: the only arithmetic is the
ChessHeat viewer's own display aggregation (``viewer/app.js`` ``calculateMetric``: filter a square's implicated
moves by role, then count, min, max or mean). Rules:

* Side to move comes only from the FEN's own field. A paired record whose stated sides disagree with its FENs
  is rejected.
* An engine baseline is shown only as the record states it (type, value, perspective) with the record's engine
  name and search budget. A record without engine provenance shows no evaluation and no colour.
* Squares without evidence stay uncoloured (ChessHeat: "missing evidence != zero").
* A move history is not shown. The only move shown is a paired record's own ``transition_move``, after checking
  it against both FENs (and replaying it with python-chess when that is installed).
* A study's solution is shown only when the owner recorded who validated it and its source; with python-chess
  installed the moves are also replayed and a study whose solution is illegal is rejected.
* Every colour carries ChessHeat's own caveat: an inspection layer, not a validated heat model.
* Synthetic fixtures (``"box2_synthetic": true``) are watermarked on screen; real ChessHeat output never has
  that key.

Freshness: ``current.json`` in the feed folder is the live position (ChessHeat, or the owner's bridge, rewrites
it). It is *live* only while its modification time is within ``stale_after_s``; then it is *stale* (shown, never
called live) until ``drop_after_s``, after which it is not shown at all. ``library/*.json`` holds archived
records and ``studies.json`` validated position studies. If the folder is missing or unreadable the broadcast
carries on without chess (local operation never depends on the feed).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:  # optional: legality checks only (never analysis)
    import chess  # type: ignore
    HAS_CHESS = True
except ImportError:  # the CI and the Jetson may not have it; structural checks still apply
    chess = None
    HAS_CHESS = False

FILES = "abcdefgh"
SQUARES = tuple(f + r for r in "87654321" for f in FILES)
PIECES = frozenset("pnbrqkPNBRQK")
UCI = re.compile(r"^([a-h][1-8])([a-h][1-8])([qrbn]?)$")
MAX_RECORD_BYTES = 2_000_000
MAX_LIBRARY = 64
MAX_STUDIES = 50
MAX_SOLUTION_PLIES = 16
LIVE_FILE = "current.json"
LIBRARY_DIR = "library"
STUDIES_FILE = "studies.json"
SYNTHETIC_KEY = "box2_synthetic"
CAVEAT = "ChessHeat research inspection layer, not a validated heat model"
SYNTHETIC_WATERMARK = "SYNTHETIC TEST DATA - NOT CHESSHEAT OUTPUT"

ROLES = ("all", "origin", "destination", "capture")
# metric -> (label, colour scale): the ChessHeat viewer's metrics and its colour families
METRICS: Dict[str, Tuple[str, str]] = {
    "mean_cp_regret": ("Mean CP regret", "regret"),
    "min_cp_regret": ("Minimum CP regret", "regret"),
    "max_cp_regret": ("Maximum CP regret", "regret"),
    "mean_cp": ("Mean CP outcome", "outcome"),
    "best_cp": ("Best CP outcome", "outcome"),
    "worst_cp": ("Worst CP outcome", "outcome"),
    "move_count": ("Legal moves touching the square", "count"),
    "mate_count": ("Moves with a mate outcome", "mate"),
}
RECURRENCE_METRICS: Dict[str, Tuple[str, str]] = {
    "line_fraction": ("Principal-variation line fraction", "recurrence"),
    "distinct_line_count": ("Distinct principal-variation lines", "recurrence"),
    "visit_count": ("Principal-variation visits", "recurrence"),
}
ROLE_WORDS = {"all": "all roles", "origin": "as origin", "destination": "as destination", "capture": "as capture"}

DEFAULTS: Dict[str, Any] = {
    "dir": "chessheat",
    "stale_after_s": 120.0,
    "drop_after_s": 1800.0,
    "poll_s": 5.0,
    "metric": "mean_cp_regret",
    "role": "all",
}


class FeedError(ValueError):
    """A file that is not a usable ChessHeat record, study or sidecar (it is never shown)."""


# --------------------------------------------------------------------------- FEN (structure only)
@dataclass(frozen=True)
class Fen:
    text: str
    board: Dict[str, str]            # square -> piece letter
    side: str                        # "white" | "black", from the FEN's side-to-move field only
    castling: str
    ep: str
    halfmove: int
    fullmove: int
    legal_checked: bool = False      # True only when python-chess confirmed the position is valid

    @property
    def side_label(self) -> str:
        return "White to move" if self.side == "white" else "Black to move"


def parse_fen(text: Any) -> Fen:
    """A structurally sound FEN, or FeedError. Parseable is not legal: ``legal_checked`` says whether
    python-chess also accepted the position (it is never claimed on screen either way)."""
    if not isinstance(text, str) or len(text) > 100:
        raise FeedError("the FEN is missing or too long")
    parts = text.strip().split()
    if len(parts) != 6:
        raise FeedError("a FEN has six fields")
    placement, side, castling, ep, half, full = parts
    ranks = placement.split("/")
    if len(ranks) != 8:
        raise FeedError("a FEN board has eight ranks")
    board: Dict[str, str] = {}
    for i, row in enumerate(ranks):
        rank, f = 8 - i, 0
        for ch in row:
            if ch.isdigit():
                n = int(ch)
                if not 1 <= n <= 8:
                    raise FeedError("bad empty-square count")
                f += n
            elif ch in PIECES:
                if f >= 8:
                    raise FeedError("a rank has more than eight squares")
                board[f"{FILES[f]}{rank}"] = ch
                f += 1
            else:
                raise FeedError(f"unknown piece {ch!r}")
            if f > 8:
                raise FeedError("a rank has more than eight squares")
        if f != 8:
            raise FeedError("a rank does not have eight squares")
    pieces = list(board.values())
    if pieces.count("K") != 1 or pieces.count("k") != 1:
        raise FeedError("each side needs exactly one king")
    if any(p in "pP" and sq[1] in "18" for sq, p in board.items()):
        raise FeedError("a pawn on the first or last rank")
    for upper in (True, False):
        own = [p for p in pieces if p.isupper() == upper]
        if len(own) > 16 or sum(1 for p in own if p in "pP") > 8:
            raise FeedError("too many pieces for one side")
    if side not in ("w", "b"):
        raise FeedError("the side to move is w or b")
    if castling != "-" and (not set(castling) <= set("KQkq") or len(set(castling)) != len(castling)):
        raise FeedError("bad castling field")
    if ep != "-":
        if not re.fullmatch(r"[a-h][36]", ep) or ep[1] != ("6" if side == "w" else "3"):
            raise FeedError("bad en-passant field")
    try:
        halfmove, fullmove = int(half), int(full)
    except ValueError:
        raise FeedError("bad move counters")
    if halfmove < 0 or fullmove < 1:
        raise FeedError("bad move counters")
    checked = False
    if HAS_CHESS:
        try:
            if not chess.Board(text).is_valid():
                raise FeedError("python-chess rejects the position")
            checked = True
        except ValueError:
            raise FeedError("python-chess rejects the FEN")
    return Fen(text.strip(), board, "white" if side == "w" else "black", castling, ep, halfmove, fullmove, checked)


# --------------------------------------------------------------------------- records
@dataclass(frozen=True)
class Baseline:
    type: str        # "cp" | "mate"
    value: int
    perspective: str  # "white" | "black"

    def text(self) -> str:
        who = "White's" if self.perspective == "white" else "Black's"
        if self.type == "cp":
            return f"{self.value:+d} cp ({who} perspective)"
        return f"mate {self.value:+d} ({who} perspective)"


@dataclass(frozen=True)
class Engine:
    name: str
    budget_type: str = ""
    budget_value: Optional[int] = None

    def text(self) -> str:
        if self.budget_type and self.budget_value is not None:
            return f"{self.name}, {self.budget_value:,} {self.budget_type}"
        return self.name


@dataclass
class Record:
    kind: str                                  # attribution | recurrence | paired | analysis
    fen: Fen                                   # the position shown (a paired record: the resulting position)
    engine: Optional[Engine]
    baseline: Optional[Baseline]
    attributions: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    recurrence: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    last_move: str = ""                        # paired records only: the record's own transition_move (UCI)
    transition_checked: bool = False           # python-chess replayed source_fen + move == resulting_fen
    synthetic: bool = False
    synthetic_note: str = ""
    name: str = ""
    sha256: str = ""
    mtime: float = 0.0
    meta: Dict[str, str] = field(default_factory=dict)  # verified position metadata (sidecar), else empty

    @property
    def schema_label(self) -> str:
        return {"attribution": "ChessHeat attribution record", "recurrence": "ChessHeat recurrence record",
                "paired": "ChessHeat paired transition record", "analysis": "ChessHeat analysis record"}[self.kind]

    def metrics(self) -> Dict[str, Tuple[str, str]]:
        if self.engine is None:
            return {}
        if self.kind == "recurrence":
            return dict(RECURRENCE_METRICS)
        if self.kind in ("attribution", "paired") and self.attributions:
            return dict(METRICS)
        return {}

    def layer(self, metric: str, role: str = "all") -> Dict[str, float]:
        """Per-square values exactly as the ChessHeat viewer computes them; squares without evidence are absent."""
        if metric not in self.metrics() or role not in ROLES:
            return {}
        out: Dict[str, float] = {}
        if self.kind == "recurrence":
            for sq, rec in self.recurrence.items():
                block = rec.get("overall") if role == "all" else (rec.get("by_role") or {}).get(role)
                v = (block or {}).get(metric) if isinstance(block, dict) else None
                if _finite(v):
                    out[sq] = float(v)
            return out
        for sq, attr in self.attributions.items():
            moves = attr.get("implicated_moves")
            if isinstance(moves, list):
                v = _viewer_metric([m for m in moves if role == "all" or role in (m.get("roles") or [])], metric)
            elif role == "all":  # summary fields only (no implicated moves in the record)
                v = attr.get({"mean_cp": "mean_cp_outcome", "best_cp": "best_outcome_cp",
                              "worst_cp": "worst_outcome_cp", "mate_count": "mate_outcomes"}.get(metric, metric))
            else:
                v = None
            if _finite(v):
                out[sq] = float(v)
        return out

    def layer_label(self, metric: str, role: str = "all") -> str:
        label, _ = self.metrics().get(metric, ("", ""))
        if not label:
            return ""
        return f"{label} by square ({ROLE_WORDS.get(role, role)})"

    def scale(self, metric: str) -> str:
        return self.metrics().get(metric, ("", ""))[1]


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _viewer_metric(moves: List[Dict[str, Any]], metric: str) -> Optional[float]:
    """viewer/app.js calculateMetric, line for line."""
    if not moves:
        return None
    if metric == "move_count":
        return float(len(moves))
    if metric == "mate_count":
        return float(sum(1 for m in moves if (m.get("outcome") or {}).get("type") == "mate"))
    outcomes = [m["outcome"]["value"] for m in moves
                if isinstance(m.get("outcome"), dict) and m["outcome"].get("type") == "cp"
                and _finite(m["outcome"].get("value"))]
    regrets = [m["regret"]["value"] for m in moves
               if isinstance(m.get("regret"), dict) and m["regret"].get("type") == "cp"
               and _finite(m["regret"].get("value"))]
    vals = regrets if "regret" in metric else outcomes
    if not vals:
        return None
    if metric in ("best_cp", "max_cp_regret"):
        return float(max(vals))
    if metric in ("worst_cp", "min_cp_regret"):
        return float(min(vals))
    return float(sum(vals)) / len(vals)


def _side_word(v: Any) -> Optional[str]:
    return v if v in ("white", "black") else None


def _engine(rec: Dict[str, Any]) -> Optional[Engine]:
    name = rec.get("engine_name")
    if not isinstance(name, str) or not name.strip() or len(name) > 40:
        return None
    btype = rec.get("search_budget_type")
    bval = rec.get("search_budget_value")
    btype = btype if isinstance(btype, str) and re.fullmatch(r"[a-z_]{1,20}", btype) else ""
    bval = int(bval) if _finite(bval) and float(bval).is_integer() and bval >= 0 else None
    return Engine(re.sub(r"[^\w .+-]", "", name.strip()), btype, bval)


def _baseline(obs: Any) -> Optional[Baseline]:
    if not isinstance(obs, dict):
        return None
    t, v, p = obs.get("type"), obs.get("value"), _side_word(obs.get("perspective"))
    if t not in ("cp", "mate") or not _finite(v) or not float(v).is_integer() or p is None:
        return None
    return Baseline(t, int(v), p)


def _squares(block: Any, what: str) -> Dict[str, Dict[str, Any]]:
    if not isinstance(block, dict):
        raise FeedError(f"{what} is not an object")
    out = {}
    for sq, v in block.items():
        if sq not in SQUARES or not isinstance(v, dict):
            raise FeedError(f"{what} has a bad square {str(sq)[:8]!r}")
        out[sq] = v
    return out


def _check_transition(src: Fen, move: str, dst: Fen) -> bool:
    """The move agrees with both FENs (always), and replays exactly with python-chess (when installed)."""
    m = UCI.match(move)
    if not m:
        raise FeedError("transition_move is not a UCI move")
    frm, to = m.group(1), m.group(2)
    piece = src.board.get(frm)
    if piece is None or piece.isupper() != (src.side == "white"):
        raise FeedError("transition_move does not start on a piece of the side to move")
    moved = dst.board.get(to)
    if frm in dst.board or moved is None or moved.isupper() != (src.side == "white"):
        raise FeedError("transition_move does not match the resulting position")
    if dst.side == src.side:
        raise FeedError("the side to move did not change")
    if HAS_CHESS:
        board = chess.Board(src.text)
        try:
            mv = chess.Move.from_uci(move)
        except ValueError:
            raise FeedError("transition_move is not a UCI move")
        if mv not in board.legal_moves:
            raise FeedError("transition_move is not legal in source_fen")
        board.push(mv)
        if board.fen() != dst.text:
            raise FeedError("source_fen + transition_move != resulting_fen")
        return True
    return False


def parse_record(data: Any, name: str = "") -> Record:
    """A ChessHeat viewer record as written by the ChessHeat CLI, or FeedError."""
    if not isinstance(data, dict):
        raise FeedError("not a JSON object")
    synthetic = data.get(SYNTHETIC_KEY) is True
    note = str(data.get("box2_synthetic_note") or "")[:120] if synthetic else ""
    if "transition_move" in data:
        before, after = data.get("before_record"), data.get("after_record")
        if not isinstance(before, dict) or not isinstance(after, dict):
            raise FeedError("a paired record needs before_record and after_record")
        src, dst = parse_fen(data.get("source_fen")), parse_fen(data.get("resulting_fen"))
        if _side_word(data.get("before_side_to_move")) != src.side or _side_word(data.get("after_side_to_move")) != dst.side:
            raise FeedError("the record's side to move disagrees with its FEN")
        move = str(data.get("transition_move") or "")
        checked = _check_transition(src, move, dst)
        if before.get("fen") not in (None, src.text) or after.get("fen") not in (None, dst.text):
            raise FeedError("the nested records are for other positions")
        attrs = _squares(data.get("after_attributions") or {}, "after_attributions")
        return Record("paired", dst, _engine(after), _baseline(after.get("baseline_observation")), attrs,
                      last_move=move, transition_checked=checked, synthetic=synthetic, synthetic_note=note, name=name)
    fen = parse_fen(data.get("fen"))
    root = _side_word(data.get("root_side"))
    if root is not None and root != fen.side:
        raise FeedError("root_side disagrees with the FEN's side to move")
    engine = _engine(data)
    if data.get("layer") == "recurrence":
        rec = _squares(data.get("recurrence") or {}, "recurrence")
        attrs = _squares(data.get("attributions") or {}, "attributions")
        return Record("recurrence", fen, engine, _baseline(data.get("baseline_observation")), attrs, rec,
                      synthetic=synthetic, synthetic_note=note, name=name)
    if "attributions" in data:
        return Record("attribution", fen, engine, _baseline(data.get("baseline_observation")),
                      _squares(data["attributions"], "attributions"), synthetic=synthetic, synthetic_note=note,
                      name=name)
    if "move_observations" in data:
        return Record("analysis", fen, engine, _baseline(data.get("baseline_observation")), synthetic=synthetic,
                      synthetic_note=note, name=name)
    raise FeedError("not a ChessHeat viewer record (attribution, recurrence, paired or analysis)")


_TURN_CLAIM = re.compile(r"\b(white|black)\s+to\s+(move|play)\b", re.I)
META_FIELDS = {"title": 60, "event": 60, "players": 60, "source": 60, "verified_by": 40, "verified_at": 10}


def parse_meta(data: Any) -> Dict[str, str]:
    """Verified position metadata (``NAME.meta.json``): shown only with ``source`` and ``verified_by``."""
    if not isinstance(data, dict):
        raise FeedError("metadata is not an object")
    out = {}
    for k, limit in META_FIELDS.items():
        v = data.get(k)
        if v is None:
            continue
        if not isinstance(v, str) or len(v.strip()) > limit or re.search(r"[<>{}\\]|https?://", v):
            raise FeedError(f"metadata {k} is not plain text up to {limit} characters")
        out[k] = " ".join(v.split())
    if not (out.get("source") and out.get("verified_by")):
        return {}
    if out.get("verified_at") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", out["verified_at"]):
        raise FeedError("verified_at is YYYY-MM-DD")
    return out


def _read_json(path: Path) -> Tuple[Any, str]:
    st = path.stat()
    if st.st_size > MAX_RECORD_BYTES:
        raise FeedError(f"{path.name} is larger than {MAX_RECORD_BYTES // 1000} kB")
    raw = path.read_bytes()
    try:
        return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()
    except (UnicodeDecodeError, ValueError):
        raise FeedError(f"{path.name} is not JSON")


def load_record(path: os.PathLike) -> Record:
    path = Path(path)
    data, digest = _read_json(path)
    rec = parse_record(data, path.name)
    rec.sha256 = digest
    rec.mtime = path.stat().st_mtime
    side = path.with_name(path.name[:-5] + ".meta.json") if path.name.endswith(".json") else None
    if side is not None and side.is_file():
        meta_data, _ = _read_json(side)
        rec.meta = parse_meta(meta_data)
        for v in rec.meta.values():  # the turn label comes only from the FEN
            claim = _TURN_CLAIM.search(v)
            if claim and claim.group(1).lower() != rec.fen.side:
                raise FeedError(f"{side.name} claims a side to move the FEN contradicts")
    return rec


# --------------------------------------------------------------------------- studies
@dataclass(frozen=True)
class Study:
    id: str
    fen: Fen
    prompt: str
    solution: Tuple[str, ...]
    source: str
    reveal_after_s: float
    checked: bool                  # python-chess replayed the solution
    synthetic: bool = False

    def solution_text(self) -> str:
        return "  ".join(f"{m[:2]}-{m[2:4]}{('=' + m[4].upper()) if len(m) > 4 else ''}" for m in self.solution)


def parse_studies(data: Any) -> Tuple[List[Study], List[str]]:
    """Validated studies only. A study without a recorded validator and source, with a malformed or (with
    python-chess) illegal solution, or whose prompt claims a side to move the FEN contradicts, is left out."""
    rows = data.get("studies") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise FeedError("studies.json needs a studies list")
    out: List[Study] = []
    problems: List[str] = []
    for i, row in enumerate(rows[:MAX_STUDIES]):
        sid = str((row or {}).get("id") or f"#{i + 1}")[:24] if isinstance(row, dict) else f"#{i + 1}"
        try:
            if not isinstance(row, dict):
                raise FeedError("not an object")
            fen = parse_fen(row.get("fen"))
            prompt = " ".join(str(row.get("prompt") or "").split())
            if len(prompt) > 90 or re.search(r"[<>{}\\]|https?://", prompt):
                raise FeedError("the prompt is not plain text up to 90 characters")
            claim = _TURN_CLAIM.search(prompt)
            if claim and claim.group(1).lower() != fen.side:
                raise FeedError("the prompt's side to move contradicts the FEN")
            sol = row.get("solution")
            if (not isinstance(sol, list) or not 1 <= len(sol) <= MAX_SOLUTION_PLIES
                    or not all(isinstance(m, str) and UCI.match(m) for m in sol)):
                raise FeedError("the solution is a list of UCI moves")
            source = " ".join(str(row.get("source") or "").split())[:60]
            validated = " ".join(str(row.get("validated_by") or "").split())[:40]
            if not source or not validated:
                raise FeedError("a study needs source and validated_by")
            checked = False
            if HAS_CHESS:
                board = chess.Board(fen.text)
                for m in sol:
                    mv = chess.Move.from_uci(m)
                    if mv not in board.legal_moves:
                        raise FeedError(f"solution move {m} is illegal")
                    board.push(mv)
                checked = True
            else:
                frm = UCI.match(sol[0]).group(1)
                piece = fen.board.get(frm)
                if piece is None or piece.isupper() != (fen.side == "white"):
                    raise FeedError("the first solution move does not start on a piece of the side to move")
            reveal = row.get("reveal_after_s", 60)
            reveal = float(reveal) if _finite(reveal) and 10 <= float(reveal) <= 900 else 60.0
            out.append(Study(sid, fen, prompt, tuple(sol), source, reveal, checked, row.get(SYNTHETIC_KEY) is True))
        except FeedError as exc:
            problems.append(f"study {sid}: {exc}")
    return out, problems


# --------------------------------------------------------------------------- the feed folder
LIVE, STALE, EXPIRED, MISSING, INVALID, OFF = "live", "stale", "expired", "missing", "invalid", "off"


@dataclass
class FeedState:
    status: str = OFF                          # live | stale | expired | missing | invalid | off (no folder)
    live: Optional[Record] = None              # the current record while live or stale
    age_s: Optional[float] = None
    library: List[Record] = field(default_factory=list)
    studies: List[Study] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    checked_at: float = 0.0

    def summary(self) -> Dict[str, Any]:
        d = {"status": self.status, "age_s": None if self.age_s is None else round(self.age_s, 1),
             "library": len(self.library), "studies": len(self.studies), "problems": self.problems[:6],
             "python_chess": HAS_CHESS}
        if self.live is not None:
            d["record"] = {"kind": self.live.kind, "name": self.live.name, "sha256": self.live.sha256[:12],
                           "synthetic": self.live.synthetic}
        return d


def settings(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    s = dict(DEFAULTS)
    raw = (cfg or {}).get("chessheat") if isinstance(cfg, dict) else None
    if isinstance(raw, dict):
        for k in ("stale_after_s", "drop_after_s", "poll_s"):
            if _finite(raw.get(k)) and float(raw[k]) > 0:
                s[k] = float(raw[k])
        if isinstance(raw.get("dir"), str) and raw["dir"].strip():
            s["dir"] = raw["dir"].strip()
        if raw.get("metric") in METRICS or raw.get("metric") in RECURRENCE_METRICS:
            s["metric"] = raw["metric"]
        if raw.get("role") in ROLES:
            s["role"] = raw["role"]
    s["drop_after_s"] = max(s["drop_after_s"], s["stale_after_s"])
    return s


class ChessFeed:
    """Polls the feed folder at most every ``poll_s``; parsed files are cached by (name, mtime, size)."""

    def __init__(self, root: os.PathLike, cfg: Optional[Dict[str, Any]] = None):
        self.settings = settings(cfg)
        d = Path(self.settings["dir"]).expanduser()
        self.root = d if d.is_absolute() else Path(root) / d
        self.state = FeedState()
        self._cache: Dict[str, Tuple[Tuple[float, int], Any]] = {}
        self._next = 0.0

    def _cached(self, path: Path, loader) -> Any:
        st = path.stat()
        key = (st.st_mtime, st.st_size)
        hit = self._cache.get(str(path))
        if hit and hit[0] == key:
            if isinstance(hit[1], FeedError):
                raise hit[1]
            return hit[1]
        try:
            val = loader(path)
        except FeedError as exc:
            self._cache[str(path)] = (key, exc)
            raise
        self._cache[str(path)] = (key, val)
        return val

    def poll(self, now: Optional[float] = None, force: bool = False) -> FeedState:
        now = time.time() if now is None else now
        if not force and now < self._next:
            return self.state
        self._next = now + self.settings["poll_s"]
        st = FeedState(checked_at=now)
        if not self.root.is_dir():
            self.state = st
            return st
        live = self.root / LIVE_FILE
        st.status = MISSING
        try:
            if live.is_file():
                rec = self._cached(live, load_record)
                age = now - rec.mtime
                st.age_s = age
                if age < -30:  # a clock that disagrees is not "live"
                    st.status = STALE
                    st.live = rec
                    st.problems.append("current.json is dated in the future")
                elif age <= self.settings["stale_after_s"]:
                    st.status, st.live = LIVE, rec
                elif age <= self.settings["drop_after_s"]:
                    st.status, st.live = STALE, rec
                else:
                    st.status = EXPIRED  # too old to show at all
        except (OSError, FeedError) as exc:
            st.status = INVALID
            st.problems.append(f"current.json: {exc}")
        lib = self.root / LIBRARY_DIR
        if lib.is_dir():
            for p in sorted(x for x in lib.glob("*.json") if not x.name.endswith(".meta.json"))[:MAX_LIBRARY]:
                try:
                    st.library.append(self._cached(p, load_record))
                except (OSError, FeedError) as exc:
                    st.problems.append(f"library/{p.name}: {exc}")
        studies = self.root / STUDIES_FILE
        if studies.is_file():
            try:
                found, problems = self._cached(studies, lambda p: parse_studies(_read_json(p)[0]))
                st.studies = list(found)
                st.problems.extend(problems)
            except (OSError, FeedError) as exc:
                st.problems.append(f"studies.json: {exc}")
        self.state = st
        return st


def describe(rec: Record, metric: str = "mean_cp_regret", role: str = "all") -> Dict[str, Any]:
    """The words the broadcast may show for a record: every value is the record's own."""
    title = rec.meta.get("title") or rec.schema_label
    lines = {"title": title, "side": rec.fen.side_label, "kind": rec.schema_label}
    if rec.meta:
        bits = [rec.meta.get(k) for k in ("players", "event") if rec.meta.get(k)]
        lines["meta"] = " | ".join(bits) if bits else ""
        lines["meta_source"] = f"Source: {rec.meta['source']}"
    if rec.last_move:
        m = rec.last_move
        lines["last_move"] = f"Last move: {m[:2]}-{m[2:4]}{('=' + m[4].upper()) if len(m) > 4 else ''}"
    if rec.engine is not None:
        lines["engine"] = rec.engine.text()
        if rec.baseline is not None:
            lines["baseline"] = f"Engine baseline: {rec.baseline.text()}"
        label = rec.layer_label(metric, role)
        if label:
            lines["layer"] = label
            lines["caveat"] = CAVEAT
    if rec.synthetic:
        lines["synthetic"] = SYNTHETIC_WATERMARK
    return lines
