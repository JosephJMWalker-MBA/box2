"""Program-event ledger and the material export (for post-show material mining and a future Big Joke import).

The ledger is an append-only JSON-lines file per show night (``~/box2-programming/ledger/<night>.jsonl``,
folder 700, file 600). Every engine record goes in with the session id and the package fingerprint, so a
night can be replayed: which segment and item were on the panel, from when to when, which commands the
performer or host gave, and the highlight markers.

The export joins those intervals with the stage captions (``captions.jsonl``: ``start_epoch``,
``end_epoch``, ``text``) and keeps two things apart:

* ``prompt``: what Box 2 put on the panel (a reported headline with its source, a satire line, a generated
  character, a curated image, a library topic), each with its origin;
* ``performer_words``: what the stage microphone's live captions heard while it was up: unedited automatic
  speech recognition, the performer's own material, never merged with the prompt.

By default the export carries only caption *times* (``transcript_refs``). The words are included only when
the owner passes a consent reference: archival use of a performance is a separate choice from the livestream
(AGENTS.md). Times record when something was performed on this broadcast; they do not establish
authorship, a first performance or copyright, and the export says so.

Nothing here sends anything anywhere: the export is a local file, mode 600.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from . import text as T

EXPORT_FORMAT = "box2-material-export"
NOTICE = ("Times record when material was performed on this Box 2 broadcast. They do not establish authorship, "
          "a first performance, copyright or theft.")
WORDS_ORIGIN = "live stage captions: unedited automatic speech recognition of the stage microphone"
CLOSING_EVENTS = {"item_ended", "segment_ended", "program_ended", "presentation_lost", "segment_paused"}
COMMAND_EVENTS = {"held", "resumed", "scored", "angle_shown", "armed", "disarmed", "laugh_requested"}
PROGRAM_AUDIO_EVENT = "program_audio"        # {start, end, kind}: Box 2's own sound was on air
MAX_NOTE = 120


class LedgerError(T.ContentError):
    pass


# ------------------------------------------------------------------------------------------------ write
class Ledger:
    """Append-only, one writer (the command layer holds the program lock)."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def path(self, night: str) -> Path:
        return self.folder / f"{night}.jsonl"

    def append(self, night: str, records: Iterable[Mapping[str, Any]], *, session: str, package: str) -> int:
        rows = [dict(r, session=session, package=package) for r in records]
        if not rows:
            return 0
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path(night), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            for r in rows:
                fh.write(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return len(rows)

    def highlight(self, night: str, at: float, *, session: str, package: str, note: str = "",
                  source: str = "host") -> Dict[str, Any]:
        clean = T.optional_line(note, "highlight note", max_len=MAX_NOTE)
        rec = {"t": round(at, 3), "event": "highlight", "source": source}
        if clean:
            rec["note"] = clean
        self.append(night, [rec], session=session, package=package)
        return rec


def read(path: Path) -> List[Dict[str, Any]]:
    """Every well-formed record, in time order (a torn last line is skipped, never guessed)."""
    out = []
    try:
        lines = Path(path).read_text().splitlines()
    except OSError as exc:
        raise LedgerError(f"{path}: cannot be read ({exc.strerror or exc})") from None
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("t"), (int, float)) and isinstance(r.get("event"), str):
            out.append(r)
    out.sort(key=lambda r: (r["t"], r.get("seq", 0)))
    return out


# ----------------------------------------------------------------------------------------------- export
def intervals(records: Sequence[Mapping[str, Any]], until: Optional[float] = None) -> List[Dict[str, Any]]:
    """Panel intervals: one item at a time; it closes at its own end, the next item's start or any record that
    takes the panel away. An interval still open at the end closes at ``until`` (or the last record)."""
    out: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    last_t = records[-1]["t"] if records else 0.0
    for r in records:
        ev = r["event"]
        if ev == "item_started":
            if cur:
                cur["end"] = r["t"]
                out.append(cur)
            cur = {"session": r.get("session"), "package": r.get("package"), "segment": r.get("segment"),
                   "item": r.get("item"), "number": r.get("number"), "role": r.get("role"), "kind": r.get("kind"),
                   "start": r["t"], "how": r.get("how"), "commands": [], "highlights": []}
        elif ev in CLOSING_EVENTS and cur:
            cur["end"] = r["t"]
            out.append(cur)
            cur = None
        elif cur and ev in COMMAND_EVENTS:
            cur["commands"].append({k: r[k] for k in ("t", "event", "source", "delta", "total", "angle")
                                    if k in r})
        elif ev == "highlight":
            target = cur if cur else (out[-1] if out and r["t"] - out[-1]["end"] <= 30 else None)
            if target is not None:                  # a marker just after an item belongs to that item
                target["highlights"].append({k: r[k] for k in ("t", "note", "source") if k in r})
    if cur:
        cur["end"] = max(cur["start"], until if until is not None else last_t)
        out.append(cur)
    return out


def read_captions(path: Path, t0: float, t1: float) -> List[Dict[str, Any]]:
    out = []
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError as exc:
        raise LedgerError(f"{path}: cannot be read ({exc.strerror or exc})") from None
    for ln in lines:
        try:
            c = json.loads(ln)
            s, e = float(c["start_epoch"]), float(c["end_epoch"])
        except (ValueError, KeyError, TypeError):
            continue
        if e >= t0 and s <= t1:
            out.append({"start_epoch": s, "end_epoch": e, "text": str(c.get("text", ""))})
    out.sort(key=lambda c: c["start_epoch"])
    return out


def _prompt(show: Any, segment: Optional[str], item: Optional[str]) -> Dict[str, Any]:
    """What Box 2 displayed, with its origin. Topics come from the library (no item in the package)."""
    if show is None or not segment:
        return {"origin": "unknown"}
    seg = show.package.segments.get(segment)
    if seg is None:
        return {"origin": "unknown"}
    for it in seg.items:
        if it.id == item:
            p: Dict[str, Any] = {"origin": "card" if it.role != "item" else it.origin, "kind": it.kind}
            if it.text:
                p["text"] = it.text
            if it.label:
                p["label"] = it.label
            if it.subtext:
                p["subtext"] = it.subtext
            if it.asset:
                p.update(asset=it.asset.file, asset_sha256=it.asset.sha256, rights=it.asset.rights)
            if it.origin == "reported":
                p["source"] = {k: it.meta[k] for k in ("source_name", "source_url", "published", "verified_by",
                                                       "verified_at", "summary") if k in it.meta}
            return p
    topic = getattr(show, "library", {}).get(item)
    if topic is not None:
        return {"origin": "library", "kind": "topic", "text": topic.text, "angles": list(topic.angles)}
    return {"origin": "unknown"}


def export(records: Sequence[Mapping[str, Any]], show: Any, captions: Sequence[Mapping[str, Any]], *,
           session: str, consent: str = "", until: Optional[float] = None) -> Dict[str, Any]:
    """The material export. ``consent`` (a reference to the performer's archival consent) includes the words."""
    words = bool(consent.strip())
    if words:
        consent = T.line(consent, "consent reference", max_len=120, link_domains=())
    recs = [r for r in records if r.get("session") in (None, session)]
    ivs = intervals(recs, until)
    caps = sorted(captions, key=lambda c: c["start_epoch"])
    sounds = [(float(r["start"]), float(r["end"]), str(r.get("kind", ""))) for r in recs
              if r.get("event") == PROGRAM_AUDIO_EVENT and "start" in r and "end" in r]

    def overlaps(c: Mapping[str, Any]) -> List[str]:
        """Program sounds playing during a caption: its words may include Box 2's own audio."""
        return sorted({k for s0, e0, k in sounds if c["start_epoch"] < e0 and c["end_epoch"] > s0})

    entries = []
    for iv in ivs:
        mine = [c for c in caps if iv["start"] <= (c["start_epoch"] + c["end_epoch"]) / 2.0 < iv["end"]]
        e = {k: iv[k] for k in ("segment", "item", "number", "role", "kind", "start", "end", "how")}
        e["start_iso"] = datetime.fromtimestamp(iv["start"]).astimezone().isoformat(timespec="seconds")
        e["end_iso"] = datetime.fromtimestamp(iv["end"]).astimezone().isoformat(timespec="seconds")
        e["prompt"] = _prompt(show, iv["segment"], iv["item"])
        e["commands"] = iv["commands"]
        e["highlights"] = iv["highlights"]
        e["transcript_refs"] = []
        for c in mine:
            ref = {"start_epoch": c["start_epoch"], "end_epoch": c["end_epoch"]}
            if overlaps(c):
                ref["program_audio"] = overlaps(c)
            e["transcript_refs"].append(ref)
        e["program_audio"] = [{"kind": k, "start": s0, "end": e0} for s0, e0, k in sounds
                              if s0 < iv["end"] and e0 > iv["start"]]
        if words:
            e["performer_words"] = []
            for c in mine:
                w = {"start_epoch": c["start_epoch"], "end_epoch": c["end_epoch"], "text": c["text"]}
                if overlaps(c):
                    w["program_audio"] = overlaps(c)       # may include Box 2's own sound, not the performer's
                e["performer_words"].append(w)
        entries.append(e)
    pkg = show.package if show is not None else None
    return {
        "format": EXPORT_FORMAT, "version": 1, "session": session,
        "package": {"id": pkg.id, "date": pkg.date.isoformat(), "fingerprint": pkg.fingerprint} if pkg else None,
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "notice": NOTICE,
        "words_included": words, "consent_ref": consent if words else None,
        "words_origin": WORDS_ORIGIN,
        "segments": [{"id": s.id, "title": s.title, "format": s.format, "mode": s.mode}
                     for s in (pkg.segments.values() if pkg else [])],
        "entries": entries,
    }


def write_private(path: Path, data: Mapping[str, Any]) -> Path:
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)
    return path


# -------------------------------------------------------------------------------------------------- CLI
def main(argv: Optional[Sequence[str]] = None) -> int:
    from . import package as P, topics as Tp
    from .engine import Show
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.ledger",
                                 description="Box2 program ledger: summary and local material export")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sm = sub.add_parser("summary")
    sm.add_argument("ledger")
    ex = sub.add_parser("export")
    ex.add_argument("ledger")
    ex.add_argument("--package", required=True)
    ex.add_argument("--captions", help="captions.jsonl (times only unless --consent is given)")
    ex.add_argument("--session", required=True)
    ex.add_argument("--consent", default="", help="where the performer's archival consent is recorded")
    ex.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        recs = read(Path(a.ledger))
        if a.cmd == "summary":
            for iv in intervals(recs):
                dur = iv["end"] - iv["start"]
                print(f"{datetime.fromtimestamp(iv['start']).strftime('%H:%M:%S')} {dur:7.1f}s  {iv['segment']:<14} "
                      f"#{iv['number'] if iv['number'] is not None else '-':<3} {iv['kind'] or ''} "
                      f"{len(iv['highlights'])} highlight(s)")
            return 0
        show = Show(P.load(Path(a.package)), Tp.load_library())
        ivs = intervals([r for r in recs if r.get("session") in (None, a.session)])
        caps = read_captions(Path(a.captions), ivs[0]["start"], ivs[-1]["end"]) if (a.captions and ivs) else []
        data = export(recs, show, caps, session=a.session, consent=a.consent)
        out = write_private(Path(a.out), data)
        print(f"wrote {len(data['entries'])} entries to {out} (mode 600; words "
              f"{'included' if data['words_included'] else 'not included: times only'})")
        return 0
    except T.ContentError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
