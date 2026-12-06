"""Reading practice: a reference text, its alignment to what was spoken, and private feedback (Issue #11 Oration).

Three layers, kept apart and labelled wherever they are shown:

* **Spoken** - the original speech recognition (``asr_observations``): immutable, machine-recognized, may be wrong.
* **Source text** - a reference the owner pastes or loads (a passage, a speech draft). BOX2 never fetches, completes
  or verifies it, never puts it on air, and stores it privately with the session (``reading/``, mode 600). It may
  be protected text: it leaves this device only in an export the owner asks to include it in.
* **Alignment** - derived: which source words were read, skipped, changed or added, with times from the spoken
  layer. Recomputing it never changes the original transcript.

Feedback (pace, pauses, filler words, coverage, overall time against a target) is computed from the spoken layer
and the alignment. It is a private rehearsal aid: positions and counts, no judgement of the speaker.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import box2_sessions
except ImportError:  # pragma: no cover
    from tools.jetson import box2_sessions  # type: ignore

READING_DIR = "reading"
MAX_REFERENCE_CHARS = 200_000
MAX_REFERENCE_WORDS = 25_000
FILLERS = ("um", "umm", "uh", "uhh", "er", "erm", "ah", "hmm", "mm")
PAUSE_S = 1.5
LONG_PAUSE_S = 4.0
ALIGNMENT_VERSION = 1
SOURCE_NOTE = "Entered by the operator. BOX2 did not fetch, complete or verify this text and never puts it on air."
SPOKEN_NOTE = "Machine speech recognition of the recording (original layer, unchanged); it can mishear words."
ALIGNED_NOTE = ("Derived: source-text words timed by aligning them to the original speech recognition. Untimed words "
                "were not recognized as read; the original transcript is unchanged.")

_TOKEN = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)


class ReadingError(ValueError):
    pass


def normalize(token: str) -> str:
    t = unicodedata.normalize("NFKC", token).casefold().replace("’", "'")
    return "".join(ch for ch in t if ch.isalnum() or ch == "'").strip("'")


def tokenize(text: str) -> List[Tuple[str, str, int, int]]:
    """(as written, normalized, start char, end char) for each word of ``text``."""
    out = []
    for m in _TOKEN.finditer(text):
        n = normalize(m.group(0))
        if n:
            out.append((m.group(0), n, m.start(), m.end()))
    return out


def spoken_words(store: "box2_sessions.SessionStore", session_id: str) -> List[Dict[str, Any]]:
    """The original recognition as timed words (session seconds). Word times come from the recognizer where it gave
    them; otherwise an observation's words are spread evenly over its span (marked ``estimated``)."""
    offsets = {g["seq"]: float(g["start_offset_s"]) for g in store.segments(session_id)}
    out: List[Dict[str, Any]] = []
    for o in store.observations(session_id):
        words = None
        if o.get("words_json"):
            try:
                words = json.loads(o["words_json"])
            except ValueError:
                words = None
        if words:
            base = offsets.get(o["seq"], 0.0)
            for w in words:
                for tok in tokenize(str(w.get("word", ""))):
                    out.append({"w": tok[0], "n": tok[1], "start": base + float(w.get("start", 0.0)),
                                "end": base + float(w.get("end", 0.0)), "obs": o["id"], "estimated": False})
            continue
        toks = tokenize(o["text"])
        span = max(0.0, float(o["end_s"]) - float(o["start_s"]))
        for i, tok in enumerate(toks):
            a = float(o["start_s"]) + span * i / max(1, len(toks))
            b = float(o["start_s"]) + span * (i + 1) / max(1, len(toks))
            out.append({"w": tok[0], "n": tok[1], "start": a, "end": b, "obs": o["id"], "estimated": True})
    out.sort(key=lambda w: (w["start"], w["obs"]))
    return out


# --------------------------------------------------------------------------- the private reading folder
class Reading:
    """``<session media>/reading/``: reference.txt, reference.json, alignment.json (all mode 600)."""

    def __init__(self, store: "box2_sessions.SessionStore", session_id: str):
        self.store = store
        self.session = store.require(session_id)
        self.session_id = session_id
        self.dir = store.media_dir(self.session) / READING_DIR

    def _write(self, name: str, text: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        path = self.dir / name
        tmp = path.with_suffix(path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def attach(self, text: str, note: str = "", by: str = "owner", now: Optional[float] = None) -> Dict[str, Any]:
        if self.session["state"] in box2_sessions.ACTIVE_STATES:
            raise ReadingError("finish the session before attaching its source text")
        text = unicodedata.normalize("NFC", str(text)).replace("\r\n", "\n").replace("\r", "\n")
        text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
        if len(text) > MAX_REFERENCE_CHARS:
            raise ReadingError(f"the source text is longer than {MAX_REFERENCE_CHARS} characters")
        words = tokenize(text)
        if not words:
            raise ReadingError("the source text has no words")
        if len(words) > MAX_REFERENCE_WORDS:
            raise ReadingError(f"the source text has more than {MAX_REFERENCE_WORDS} words")
        now = time.time() if now is None else now
        meta = {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "chars": len(text), "words": len(words),
                "note": str(note or "")[:200], "entered_by": str(by)[:80],
                "entered_utc": box2_sessions.utc_iso(now), "source_note": SOURCE_NOTE}
        self._write("reference.txt", text)
        self._write("reference.json", json.dumps(meta, indent=1, ensure_ascii=False))
        try:
            (self.dir / "alignment.json").unlink()
        except OSError:
            pass
        self.store.event(self.session_id, "reading_reference_attached", {"words": len(words), "sha256": meta["sha256"]})
        return meta

    def remove(self) -> bool:
        had = False
        for name in ("reference.txt", "reference.json", "alignment.json"):
            try:
                (self.dir / name).unlink()
                had = True
            except OSError:
                pass
        if had:
            self.store.event(self.session_id, "reading_reference_removed", {})
        return had

    def reference(self) -> Optional[Tuple[str, Dict[str, Any]]]:
        try:
            text = (self.dir / "reference.txt").read_text(encoding="utf-8")
            meta = json.loads((self.dir / "reference.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != meta.get("sha256"):
            raise ReadingError("the stored source text does not match its record; attach it again")
        return text, meta

    def alignment(self) -> Optional[Dict[str, Any]]:
        try:
            a = json.loads((self.dir / "alignment.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        ref = self.reference()
        if a.get("version") != ALIGNMENT_VERSION or not ref or a.get("reference_sha256") != ref[1]["sha256"] \
                or a.get("observations") != len(self.store.observations(self.session_id)):
            return None  # stale: the source text or the transcript changed since
        return a

    def align(self, now: Optional[float] = None) -> Dict[str, Any]:
        ref = self.reference()
        if ref is None:
            raise ReadingError("no source text is attached to this session")
        text, meta = ref
        a = align(tokenize(text), spoken_words(self.store, self.session_id))
        a.update(version=ALIGNMENT_VERSION, reference_sha256=meta["sha256"],
                 observations=len(self.store.observations(self.session_id)),
                 asr_runs=[{"engine": r["engine"], "model": r["model"]} for r in self.store.asr_runs(self.session_id)],
                 computed_utc=box2_sessions.utc_iso(time.time() if now is None else now), note=ALIGNED_NOTE)
        self._write("alignment.json", json.dumps(a, indent=1))
        self.store.event(self.session_id, "reading_aligned", {"coverage": a["coverage"]})
        return a

    def ensure_alignment(self) -> Optional[Dict[str, Any]]:
        if self.reference() is None:
            return None
        return self.alignment() or self.align()

    def feedback(self) -> Dict[str, Any]:
        return feedback(spoken_words(self.store, self.session_id), self.ensure_alignment(),
                        target_minutes(self.session))

    def aligned_lines(self, words_per_line: int = 10) -> List[Dict[str, Any]]:
        ref = self.reference()
        a = self.ensure_alignment()
        if ref is None or a is None:
            return []
        return aligned_lines(ref[0], a, words_per_line)


# --------------------------------------------------------------------------- alignment and feedback
def align(ref: Sequence[Tuple[str, str, int, int]], spoken: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Word alignment of the source text to the spoken words (filler words left out of the comparison).

    ``ops``: match / skipped (in the source, not heard) / added (heard, not in the source) / changed, each with
    source word positions [i, j), spoken word positions [k, l) and session times. ``ref_times``: per source word,
    the [start, end] of the spoken word matched to it, or None."""
    sp = [i for i, w in enumerate(spoken) if w["n"] not in FILLERS]
    a_seq = [t[1] for t in ref]
    b_seq = [spoken[i]["n"] for i in sp]
    sm = difflib.SequenceMatcher(None, a_seq, b_seq, autojunk=False)
    ops: List[Dict[str, Any]] = []
    ref_times: List[Optional[List[float]]] = [None] * len(ref)
    matched = 0
    last_t = spoken[sp[0]]["start"] if sp else 0.0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        k1, k2 = (sp[j1], sp[j2 - 1] + 1) if j2 > j1 else (None, None)
        start = spoken[sp[j1]]["start"] if j2 > j1 else last_t
        end = spoken[sp[j2 - 1]]["end"] if j2 > j1 else last_t
        op = {"equal": "match", "delete": "skipped", "insert": "added", "replace": "changed"}[tag]
        ops.append({"op": op, "ref": [i1, i2], "spoken": [k1, k2] if k1 is not None else None,
                    "start_s": round(start, 2), "end_s": round(end, 2)})
        if tag == "equal":
            matched += i2 - i1
            for n in range(i2 - i1):
                w = spoken[sp[j1 + n]]
                ref_times[i1 + n] = [round(w["start"], 2), round(w["end"], 2)]
        if j2 > j1:
            last_t = end
    return {"ops": ops, "ref_times": ref_times, "ref_words": len(ref), "spoken_words": len(b_seq),
            "matched": matched, "coverage": round(matched / len(ref), 4) if ref else 0.0}


def target_minutes(session: Dict[str, Any]) -> Optional[float]:
    try:
        prog = json.loads(session.get("provenance_json") or "{}").get("program") or {}
        v = ((prog.get("metadata") or {}).get("target_minutes") or {}).get("value")
        return float(v) if v else None
    except (TypeError, ValueError, AttributeError):
        return None


def feedback(spoken: Sequence[Dict[str, Any]], alignment: Optional[Dict[str, Any]] = None,
             target_min: Optional[float] = None) -> Dict[str, Any]:
    """Private practice feedback from the spoken layer (and the alignment, if there is a source text)."""
    fillers: Dict[str, int] = {}
    for w in spoken:
        if w["n"] in FILLERS:
            fillers[w["n"]] = fillers.get(w["n"], 0) + 1
    words = [w for w in spoken if w["n"] not in FILLERS]
    out: Dict[str, Any] = {"words_spoken": len(words), "fillers": dict(sorted(fillers.items())),
                           "filler_count": sum(fillers.values()), "speaking_s": 0.0, "words_per_minute": None,
                           "pauses": {"count": 0, "long": 0, "longest_s": 0.0, "at_s": []},
                           "estimated_timing": any(w.get("estimated") for w in spoken)}
    if words:
        span = max(0.0, words[-1]["end"] - words[0]["start"])
        out["speaking_s"] = round(span, 1)
        out["started_s"], out["ended_s"] = round(words[0]["start"], 1), round(words[-1]["end"], 1)
        if span >= 5.0:
            out["words_per_minute"] = round(len(words) / (span / 60.0))
        gaps = [(b["start"] - a["end"], a["end"]) for a, b in zip(spoken, spoken[1:]) if b["start"] - a["end"] >= PAUSE_S]
        out["pauses"] = {"count": len(gaps), "long": sum(1 for g, _ in gaps if g >= LONG_PAUSE_S),
                         "longest_s": round(max((g for g, _ in gaps), default=0.0), 1),
                         "at_s": [round(t, 1) for g, t in sorted(gaps, reverse=True)[:5]]}
    if target_min:
        out["target_s"] = round(target_min * 60.0)
        out["versus_target_s"] = round(out["speaking_s"] - target_min * 60.0)
    if alignment:
        ops = alignment.get("ops") or []
        skipped = [o for o in ops if o["op"] == "skipped"]
        changed = [o for o in ops if o["op"] == "changed"]
        added = [o for o in ops if o["op"] == "added"]
        out["reference"] = {
            "coverage": alignment.get("coverage"), "words": alignment.get("ref_words"),
            "matched": alignment.get("matched"),
            "skipped": {"passages": len(skipped), "words": sum(o["ref"][1] - o["ref"][0] for o in skipped),
                        "at": [{"ref": o["ref"], "near_s": o["start_s"]} for o in skipped[:10]]},
            "changed": {"passages": len(changed), "words": sum(o["ref"][1] - o["ref"][0] for o in changed),
                        "at": [{"ref": o["ref"], "start_s": o["start_s"]} for o in changed[:10]]},
            "added": {"passages": len(added),
                      "words": sum((o["spoken"][1] - o["spoken"][0]) if o.get("spoken") else 0 for o in added)},
        }
    out["note"] = ("Private practice aid from machine speech recognition; it can mishear words, so treat skipped or "
                   "changed passages as places to check, not as mistakes.")
    return out


def aligned_lines(text: str, alignment: Dict[str, Any], words_per_line: int = 10) -> List[Dict[str, Any]]:
    """The source text in lines (sentence ends or ``words_per_line``), each timed by its matched words; a line with
    no matched word has no time (``start_s`` None)."""
    toks = tokenize(text)
    times = alignment.get("ref_times") or []
    lines: List[Dict[str, Any]] = []
    start = 0
    for i, tok in enumerate(toks):
        tail = text[tok[3]:toks[i + 1][2]] if i + 1 < len(toks) else ""
        if i + 1 - start >= words_per_line or i + 1 == len(toks) or re.search(r"[.!?;:]|\n", tail):
            span = [t for t in times[start:i + 1] if t]
            lines.append({"ref": [start, i + 1], "text": text[toks[start][2]:tok[3]].replace("\n", " "),
                          "start_s": span[0][0] if span else None, "end_s": span[-1][1] if span else None,
                          "matched": len(span), "words": i + 1 - start})
            start = i + 1
    return lines


def timed_only(lines: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"start_s": ln["start_s"], "end_s": max(ln["end_s"], ln["start_s"] + 0.5), "text": ln["text"]}
            for ln in lines if ln["start_s"] is not None]


def feedback_text(fb: Dict[str, Any]) -> str:
    """The feedback for a terminal or the console, in plain words."""
    out = []
    if fb["words_spoken"]:
        out.append(f"Spoke {fb['words_spoken']} words over {box2_sessions.hms(fb['speaking_s'])}"
                   + (f" ({fb['words_per_minute']} words a minute)" if fb.get("words_per_minute") else "") + ".")
    else:
        out.append("No recognized speech yet (is the transcript finished?).")
    if fb.get("target_s"):
        d = fb["versus_target_s"]
        out.append(f"Target {box2_sessions.hms(fb['target_s'])}: "
                   + ("on time." if abs(d) < 15 else f"{box2_sessions.hms(abs(d))} {'over' if d > 0 else 'under'}."))
    p = fb["pauses"]
    if p["count"]:
        out.append(f"Pauses of {PAUSE_S:g} s or more: {p['count']} ({p['long']} of {LONG_PAUSE_S:g} s or more); "
                   f"longest {p['longest_s']} s at " + ", ".join(box2_sessions.hms(t) for t in p["at_s"][:3]) + ".")
    if fb["filler_count"]:
        out.append("Filler words: " + ", ".join(f"{k} x{v}" for k, v in fb["fillers"].items()) + ".")
    r = fb.get("reference")
    if r:
        out.append(f"Source text: {round(100 * (r['coverage'] or 0))}% of {r['words']} words recognized as read; "
                   f"{r['skipped']['passages']} passage(s) not heard ({r['skipped']['words']} words), "
                   f"{r['changed']['passages']} read differently, {r['added']['words']} word(s) added.")
        if r["skipped"]["at"]:
            out.append("Check near: " + ", ".join(box2_sessions.hms(x["near_s"]) for x in r["skipped"]["at"][:5]) + ".")
    if fb.get("estimated_timing"):
        out.append("Some times are estimated (the recognizer gave no word times).")
    out.append(fb["note"])
    return "\n".join(out)
