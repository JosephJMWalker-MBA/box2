"""Post-show material review: candidate moments, the owner's decisions, and the Big Joke export.

Input is a material export (``ledger.export``, format ``box2-material-export``): panel intervals joined with the
stage captions, with the performer's words only when the export was made with an archival consent reference.
This module never changes that file, the ledger or the captions.

* **Candidates** are *suggestions*, each with the reasons that produced it, found by fixed rules that a person can
  check: a highlight marker, a Roasts score, a pause after a line, audience reactions. They say nothing about
  whether something is funny or original. A caption heard while Box 2's own sound was playing (a sting, a video,
  canned laughter) never counts as a reason, and a requested canned laugh is never a signal.
* **Decisions** (approve, set aside, pending) and the owner's notes, tags and own typed transcription live in a
  separate review file. Setting aside never deletes anything; the owner's transcription is kept beside the
  automatic one and never replaces it.
* **Big Joke export** (``box2-big-joke-export`` v1, ``docs/design/BIG_JOKE_EXPORT.md``): approved items only, with
  the exact automatic words and times, the prompt Box 2 showed and its origin, the owner's own additions labelled as
  such, and the provenance notice. A local file (mode 600); nothing is sent anywhere or published.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import ledger as L
from . import text as T

REVIEW_FORMAT = "box2-material-review"
BIGJOKE_FORMAT = "box2-big-joke-export"
FINDER = "box2 review rules v1"
STATUSES = ("pending", "approved", "set_aside")
# Rule windows (seconds). Chosen to be easy to check by hand, not tuned on any performance.
HIGHLIGHT_BEFORE_S = 20.0       # a marker usually comes just after the moment
HIGHLIGHT_AFTER_S = 3.0
SCORE_BEFORE_S = 30.0           # a Roasts score is given after the lines it rewards
PAUSE_MIN_S = 1.2               # a silence after a line: a timing beat (or just a breath)
PAUSE_MAX_S = 8.0               # longer than this is a change of subject, not a beat
REACTION_WINDOW_S = 6.0
REACTIONS_MIN = 3               # at least this many audience reactions in the window after a line
MAX_NOTE = 300
MAX_TRANSCRIPTION = 4000
MAX_TAGS = 8
TAG = re.compile(r"[a-z0-9][a-z0-9 _-]{0,23}")
CANDIDATE_ID = re.compile(r"c-[0-9a-f]{12}")


class ReviewError(T.ContentError):
    pass


# ------------------------------------------------------------------------------------------------ helpers
def _iso(t: float) -> str:
    return datetime.fromtimestamp(float(t), timezone.utc).astimezone().isoformat(timespec="seconds")


def _plain(text: str) -> str:
    """The owner's typed text, without control characters (line breaks and tabs kept)."""
    return "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C").strip()


def blind_segments(export: Mapping[str, Any]) -> set:
    """Segments shown blind on stage: their prompts are listed by number only on the review pages."""
    return {str(s.get("id")) for s in export.get("segments") or [] if s.get("mode") == "blind"}


def _cid(session: str, start: float, end: float) -> str:
    return "c-" + hashlib.sha256(f"{session}|{start:.3f}|{end:.3f}".encode()).hexdigest()[:12]


def load_export(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise ReviewError(f"{Path(path).name}: not a readable export ({exc.__class__.__name__})") from None
    if not isinstance(data, dict) or data.get("format") != L.EXPORT_FORMAT or data.get("version") != 1:
        raise ReviewError(f"{Path(path).name}: not a {L.EXPORT_FORMAT} version 1 file")
    if not isinstance(data.get("entries"), list) or not isinstance(data.get("session"), str):
        raise ReviewError(f"{Path(path).name}: entries or session missing")
    return data


def _spans(entry: Mapping[str, Any], words: bool) -> List[Dict[str, Any]]:
    """The entry's caption spans, in time order: the words when the export has them, else times only."""
    src = entry.get("performer_words") if words else entry.get("transcript_refs")
    out = []
    for c in src or []:
        try:
            s = {"start_epoch": float(c["start_epoch"]), "end_epoch": float(c["end_epoch"])}
        except (KeyError, TypeError, ValueError):
            continue
        if words:
            s["text"] = str(c.get("text", ""))
        if c.get("program_audio"):
            s["program_audio"] = list(c["program_audio"])
        out.append(s)
    out.sort(key=lambda s: s["start_epoch"])
    return out


# ------------------------------------------------------------------------------------------------ candidates
def candidates(export: Mapping[str, Any], reactions: Sequence[Mapping[str, Any]] = ()) -> List[Dict[str, Any]]:
    """Suggested moments, each a run of consecutive caption spans inside one panel interval, with its reasons.

    ``reactions``: audience reactions ``{"t": epoch, "kind": ...}`` from the audience prototype's log (real
    viewers only; that module never records Box 2's own laughter as a reaction)."""
    words = bool(export.get("words_included"))
    session = str(export.get("session"))
    found: Dict[Tuple[int, int, int], Dict[str, Any]] = {}
    react_t = sorted(float(r["t"]) for r in reactions if isinstance(r, Mapping) and "t" in r)

    for ei, e in enumerate(export.get("entries") or []):
        spans = _spans(e, words)
        clean = [i for i, s in enumerate(spans) if not s.get("program_audio")]   # Box 2's own sound never counts
        if not clean:
            continue

        def add(i0: int, i1: int, reason: Dict[str, Any]) -> None:
            key = (ei, i0, i1)
            c = found.setdefault(key, {"entry": ei, "first": i0, "last": i1, "reasons": []})
            if reason not in c["reasons"]:
                c["reasons"].append(reason)

        def window(t0: float, t1: float) -> Optional[Tuple[int, int]]:
            idx = [i for i in clean if spans[i]["end_epoch"] >= t0 and spans[i]["start_epoch"] <= t1]
            return (idx[0], idx[-1]) if idx else None

        for h in e.get("highlights") or []:
            w = window(float(h["t"]) - HIGHLIGHT_BEFORE_S, float(h["t"]) + HIGHLIGHT_AFTER_S)
            if w:
                add(*w, {"rule": "highlight", "t": float(h["t"]), "by": str(h.get("source", "")),
                         **({"note": str(h["note"])} if h.get("note") else {})})
        for cmd in e.get("commands") or []:
            if cmd.get("event") == "scored":
                w = window(float(cmd["t"]) - SCORE_BEFORE_S, float(cmd["t"]))
                if w:
                    add(*w, {"rule": "score", "t": float(cmd["t"]),
                             **({"delta": cmd["delta"]} if "delta" in cmd else {})})
        clean_set = set(clean)
        for a, b in zip(clean, clean[1:]):
            if b != a + 1:
                continue                                  # Box 2's sound in between: not the performer's pause
            gap = spans[b]["start_epoch"] - spans[a]["end_epoch"]
            if PAUSE_MIN_S <= gap <= PAUSE_MAX_S:         # the line before the pause, with the one leading to it
                lead = a - 1 in clean_set and spans[a]["start_epoch"] - spans[a - 1]["end_epoch"] <= PAUSE_MAX_S
                add(a - 1 if lead else a, a, {"rule": "pause_after", "seconds": round(gap, 2)})
        for i in clean:
            t_end = spans[i]["end_epoch"]
            n = sum(1 for t in react_t if t_end <= t <= t_end + REACTION_WINDOW_S)
            if n >= REACTIONS_MIN:
                add(i, i, {"rule": "audience_reactions", "count": n, "window_s": REACTION_WINDOW_S})

    # A moment inside a larger one of the same item adds its reasons there instead of listing the lines twice.
    for key in sorted(found, key=lambda k: k[2] - k[1]):
        ei, i0, i1 = key
        outer = [k for k in found if k != key and k[0] == ei and k[1] <= i0 and i1 <= k[2]]
        if outer:
            target = found[min(outer, key=lambda k: k[2] - k[1])]
            for r in found.pop(key)["reasons"]:
                if r not in target["reasons"]:
                    target["reasons"].append(r)
    out = []
    for (ei, i0, i1), c in sorted(found.items()):
        e = export["entries"][ei]
        spans = _spans(e, words)[i0:i1 + 1]
        start, end = spans[0]["start_epoch"], spans[-1]["end_epoch"]
        rules = {r["rule"] for r in c["reasons"]}
        out.append({
            "id": _cid(session, start, end), "start": start, "end": end, "start_iso": _iso(start),
            "segment": e.get("segment"), "item": e.get("item"), "number": e.get("number"), "kind": e.get("kind"),
            "prompt": e.get("prompt") or {"origin": "unknown"},
            "spans": spans, "reasons": c["reasons"], "found_by": FINDER,
            # Only a person's signal (a marker, a score, viewers) makes it stronger than a pause, which may be a breath.
            "strength": "marked" if rules & {"highlight", "score"} else
                        ("audience" if "audience_reactions" in rules else "pause only"),
        })
    return out


def manual_candidate(export: Mapping[str, Any], start: float, end: float) -> Dict[str, Any]:
    """A moment the owner chose by time: the caption spans inside it, exactly as recorded."""
    if not (end > start and end - start <= 600):
        raise ReviewError("a moment is up to 10 minutes long and ends after it starts")
    words = bool(export.get("words_included"))
    for e in export.get("entries") or []:
        spans = [s for s in _spans(e, words) if s["end_epoch"] >= start and s["start_epoch"] <= end]
        if spans:
            s0, s1 = spans[0]["start_epoch"], spans[-1]["end_epoch"]
            return {"id": _cid(str(export.get("session")), s0, s1), "start": s0, "end": s1, "start_iso": _iso(s0),
                    "segment": e.get("segment"), "item": e.get("item"), "number": e.get("number"),
                    "kind": e.get("kind"), "prompt": e.get("prompt") or {"origin": "unknown"}, "spans": spans,
                    "reasons": [{"rule": "owner_chose"}], "found_by": "owner", "strength": "marked"}
    raise ReviewError("no caption falls in that time")


# ------------------------------------------------------------------------------------------------ decisions
class Review:
    """The owner's decisions for one export file: ``<root>/review/<export stem>.review.json`` (mode 600)."""

    def __init__(self, folder: Path, export_name: str):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.json", export_name):
            raise ReviewError("unknown export file")
        self.path = Path(folder) / (export_name[:-5] + ".review.json")
        self.export_name = export_name

    def load(self) -> Dict[str, Any]:
        try:
            d = json.loads(self.path.read_text())
        except OSError:
            return {"format": REVIEW_FORMAT, "version": 1, "export": self.export_name, "decisions": {}, "manual": []}
        except ValueError:
            raise ReviewError(f"{self.path.name} is damaged; it was not changed") from None
        if d.get("format") != REVIEW_FORMAT or not isinstance(d.get("decisions"), dict):
            raise ReviewError(f"{self.path.name} is not a review file")
        d.setdefault("manual", [])
        return d

    def _save(self, d: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(d, fh, indent=1, ensure_ascii=False, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, self.path)

    def decide(self, cid: str, status: str, *, by: str, note: str = "", tags: Sequence[str] = (),
               transcription: str = "", now: Optional[float] = None) -> Dict[str, Any]:
        if not CANDIDATE_ID.fullmatch(cid or ""):
            raise ReviewError("unknown candidate")
        if status not in STATUSES:
            raise ReviewError(f"a decision is one of {', '.join(STATUSES)}")
        by = T.line(by, "decided by", max_len=40, link_domains=())
        note = _plain(note)
        if len(note) > MAX_NOTE:
            raise ReviewError(f"a note is up to {MAX_NOTE} characters")
        transcription = _plain(transcription)
        if len(transcription) > MAX_TRANSCRIPTION:
            raise ReviewError(f"your own transcription is up to {MAX_TRANSCRIPTION} characters")
        clean_tags = []
        for t in tags:
            t = t.strip().lower()
            if t and not TAG.fullmatch(t):
                raise ReviewError("a tag is up to 24 lowercase letters, digits, spaces, '-' or '_'")
            if t and t not in clean_tags:
                clean_tags.append(t)
        if len(clean_tags) > MAX_TAGS:
            raise ReviewError(f"up to {MAX_TAGS} tags")
        d = self.load()
        rec = {"status": status, "by": by, "at": _iso(now if now is not None else datetime.now().timestamp())}
        if note:
            rec["note"] = note
        if clean_tags:
            rec["tags"] = clean_tags
        if transcription:
            rec["owner_transcription"] = transcription
        d["decisions"][cid] = rec
        self._save(d)
        return rec

    def add_manual(self, export: Mapping[str, Any], start: float, end: float) -> Dict[str, Any]:
        c = manual_candidate(export, start, end)
        d = self.load()
        if not any(m.get("start") == c["start"] and m.get("end") == c["end"] for m in d["manual"]):
            d["manual"].append({"start": c["start"], "end": c["end"]})
            self._save(d)
        return c

    def all_candidates(self, export: Mapping[str, Any], reactions: Sequence[Mapping[str, Any]] = ()
                       ) -> List[Dict[str, Any]]:
        """Rule candidates and the owner's own, each with its decision (pending when none)."""
        d = self.load()
        cands = {c["id"]: c for c in candidates(export, reactions)}
        for m in d["manual"]:
            try:
                c = manual_candidate(export, float(m["start"]), float(m["end"]))
            except (ReviewError, KeyError, TypeError, ValueError):
                continue
            if c["id"] in cands:                          # the same lines a rule found: note that the owner chose them
                if {"rule": "owner_chose"} not in cands[c["id"]]["reasons"]:
                    cands[c["id"]]["reasons"].append({"rule": "owner_chose"})
                cands[c["id"]]["strength"] = "marked"
            else:
                cands[c["id"]] = c
        out = sorted(cands.values(), key=lambda c: c["start"])
        for c in out:
            c["decision"] = d["decisions"].get(c["id"], {"status": "pending"})
        return out


# ------------------------------------------------------------------------------------------------ Big Joke
def bigjoke_export(export: Mapping[str, Any], review: Review, reactions: Sequence[Mapping[str, Any]] = (),
                   now: Optional[float] = None) -> Dict[str, Any]:
    """Approved items only, in the interoperable format. Words appear only if the export has them (consent)."""
    words = bool(export.get("words_included"))
    items = []
    for c in review.all_candidates(export, reactions):
        dec = c["decision"]
        if dec.get("status") != "approved":
            continue
        item: Dict[str, Any] = {
            "id": c["id"],
            "performed": {"start_epoch": c["start"], "end_epoch": c["end"], "start_iso": c["start_iso"],
                          "end_iso": _iso(c["end"])},
            "program": {"segment": c["segment"], "item": c["item"], "number": c["number"], "kind": c["kind"]},
            "prompt": c["prompt"],
            "material": {
                "origin": "performer",
                "words_included": words,
                "transcription": "automatic speech recognition, unedited" if words else None,
                "spans": c["spans"],
            },
            "found_by": c["found_by"], "reasons": c["reasons"],
            "review": {k: dec[k] for k in ("status", "by", "at") if k in dec},
        }
        owner = {k: dec[k] for k in ("note", "tags", "owner_transcription") if k in dec}
        if owner:
            item["owner_additions"] = dict(owner, origin="owner, typed in the review; not the automatic transcript")
        items.append(item)
    pkg = export.get("package") or {}
    return {
        "format": BIGJOKE_FORMAT, "version": 1,
        "created": _iso(now if now is not None else datetime.now().timestamp()),
        "source": {"venue": "Box 2", "export_format": L.EXPORT_FORMAT, "session": export.get("session"),
                   "package": pkg, "words_included": words, "consent_ref": export.get("consent_ref")},
        "notice": L.NOTICE,
        "words_origin": L.WORDS_ORIGIN if words else None,
        "prompt_origins": {"reported": "a real news headline, with its source", "satire": "Box 2's satire, labelled",
                           "generated": "made for Box 2 by its tools", "curated": "chosen by Box 2's curator",
                           "library": "Box 2's topic library", "card": "a Box 2 card", "unknown": "not recorded"},
        "items": items,
    }


def validate_bigjoke(data: Any) -> List[str]:
    """Problems with a Big Joke export (empty when valid): the checks a receiving tool can repeat."""
    p: List[str] = []
    if not isinstance(data, dict):
        return ["not an object"]
    if data.get("format") != BIGJOKE_FORMAT or data.get("version") != 1:
        p.append("format/version")
    if data.get("notice") != L.NOTICE:
        p.append("notice missing or changed")
    src = data.get("source")
    if not isinstance(src, dict) or not isinstance(src.get("words_included"), bool):
        p.append("source.words_included")
        return p
    words = src["words_included"]
    if words and not src.get("consent_ref"):
        p.append("words without a consent reference")
    if not isinstance(data.get("items"), list):
        return p + ["items"]
    seen = set()
    for n, it in enumerate(data["items"]):
        w = f"items[{n}]"
        if not isinstance(it, dict):
            p.append(w)
            continue
        if not CANDIDATE_ID.fullmatch(str(it.get("id", ""))) or it["id"] in seen:
            p.append(f"{w}.id")
        seen.add(it.get("id"))
        perf = it.get("performed") or {}
        if not (isinstance(perf.get("start_epoch"), (int, float)) and isinstance(perf.get("end_epoch"), (int, float))
                and perf["end_epoch"] >= perf["start_epoch"]):
            p.append(f"{w}.performed")
        mat = it.get("material") or {}
        if mat.get("origin") != "performer" or mat.get("words_included") is not words:
            p.append(f"{w}.material")
        for s in mat.get("spans") or []:
            if ("text" in s) != words:
                p.append(f"{w}.material.spans: words must appear exactly when words_included")
                break
        if (it.get("review") or {}).get("status") != "approved":
            p.append(f"{w}.review.status")
        if "prompt" not in it or "origin" not in (it.get("prompt") or {}):
            p.append(f"{w}.prompt.origin")
        add = it.get("owner_additions")
        if add is not None and not str(add.get("origin", "")).startswith("owner"):
            p.append(f"{w}.owner_additions.origin")
    return p


def write_private(path: Path, data: Mapping[str, Any]) -> Path:
    return L.write_private(path, data)


def read_reactions(path: Optional[Path], t0: float, t1: float) -> List[Dict[str, Any]]:
    """Audience reactions (JSON lines ``{"t", "kind"}``) between two times; none when the file is absent."""
    if path is None:
        return []
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            r = json.loads(ln)
            t = float(r["t"])
        except (ValueError, KeyError, TypeError):
            continue
        if t0 <= t <= t1:
            out.append({"t": t, "kind": str(r.get("kind", ""))})
    return out


# -------------------------------------------------------------------------------------------------- CLI
def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.review",
                                 description="Review a material export and write the Big Joke export (local only).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("candidates", help="list the suggested moments and their decisions")
    c.add_argument("export")
    c.add_argument("--reviews", help="review folder (default: <export folder>/../review)")
    c.add_argument("--reactions", help="audience reactions log (JSON lines)")
    b = sub.add_parser("bigjoke", help="write the Big Joke export of the approved moments")
    b.add_argument("export")
    b.add_argument("--reviews")
    b.add_argument("--reactions")
    b.add_argument("--out", required=True)
    v = sub.add_parser("validate", help="check a Big Joke export")
    v.add_argument("file")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "validate":
            problems = validate_bigjoke(json.loads(Path(a.file).read_text()))
            print("valid" if not problems else "invalid:\n  " + "\n  ".join(problems))
            return 0 if not problems else 1
        path = Path(a.export)
        export = load_export(path)
        rev = Review(Path(a.reviews) if a.reviews else path.parent.parent / "review", path.name)
        span = [e for e in export["entries"]]
        reactions = read_reactions(Path(a.reactions) if a.reactions else None,
                                   min((e["start"] for e in span), default=0.0),
                                   max((e["end"] for e in span), default=0.0) + REACTION_WINDOW_S)
        if a.cmd == "candidates":
            for cand in rev.all_candidates(export, reactions):
                rules = ", ".join(r["rule"] for r in cand["reasons"])
                print(f"{cand['id']}  {cand['start_iso']}  {cand['segment']} #{cand['number']}  "
                      f"{cand['strength']}  ({rules})  {cand['decision']['status']}")
            return 0
        data = bigjoke_export(export, rev, reactions)
        problems = validate_bigjoke(data)
        if problems:
            print("refused, the export would be invalid:\n  " + "\n  ".join(problems), file=sys.stderr)
            return 1
        write_private(Path(a.out), data)
        print(f"wrote {a.out}: {len(data['items'])} approved items, "
              f"{'words included' if data['source']['words_included'] else 'times only'}")
        return 0
    except (ReviewError, L.LedgerError, OSError, ValueError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
