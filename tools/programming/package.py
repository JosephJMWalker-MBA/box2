"""Box2 program packages: the weekly content for Newsroom, Roasts, Picture This, Improv Arena and later formats.

One folder per week (or per night) with ``PACKAGE.json`` and the files it names. Loading is fail-closed:
anything unexpected refuses the whole package, so a show never starts on content nobody checked.

What is checked:

* **Integrity.** Every file is a regular file inside the package (no links, no ``..``), of an allowed type,
  within its size limit, with the SHA-256 the manifest names. Stills must start like a JPEG or PNG; videos
  like an MP4. The package fingerprint covers the manifest and every file hash.
* **Publication rights.** The package carries the owner's clearance (who, when, what). Every asset states
  its rights: ``generated`` (made for Box 2 by its own tools), ``owned``, ``licensed`` (with the licence)
  or ``public_domain``. Anything else is refused. A news photograph from a source is accepted only as
  ``licensed``.
* **News is never fabricated.** A ``reported`` story carries the source's own headline (verbatim), the
  source's name, an https link and the publication date, and who verified it and when. Commentary is kept
  apart from the report and never drawn on air. A ``satire`` story has no source and always carries the
  SATIRE label on air.
* **Blind content stays blind.** In a concealed segment, ids and file names are numbers only; no notes,
  prompts or punchlines are accepted in any visual or improv segment.

Nothing here draws, plays or sends anything.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import text as T

MANIFEST = "PACKAGE.json"
FORMAT = "box2-program-package"
FORMATS = ("newsroom", "visual", "improv")
MODES = ("prepared", "blind")
ITEM_KINDS = ("image", "video", "text", "story")       # visual segments; story = image with a caption line
STILL_EXT = (".jpg", ".jpeg", ".png")
VIDEO_EXT = (".mp4",)
AUDIO_EXT = (".wav",)
MAX_STILL = 25 * 1024 * 1024
MAX_VIDEO = 400 * 1024 * 1024
MAX_AUDIO = 50 * 1024 * 1024
SOUND_ROLES = ("intro", "transition", "closing")     # one each; "laughter" is a list
MAX_LAUGHTER = 8
MAX_FILES = 400
MAX_ITEMS = 200
MAX_MANIFEST = 1024 * 1024
RIGHTS = ("generated", "owned", "licensed", "public_domain")
VISUAL_FORBIDDEN = {"notes", "note", "prompt", "prompts", "punchline", "punchlines", "jokes", "joke", "caption_hint",
                    "suggestion", "suggestions", "answer"}
CONCEALED_ID = re.compile(r"[A-Za-z]{0,6}-?\d{1,3}")
CONCEALED_FILE = re.compile(r"(?:[A-Za-z0-9_-]+/)*(card)?-?\d{1,3}\.(jpg|jpeg|png|mp4|wav)", re.IGNORECASE)
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_ITEM_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_SHA = re.compile(r"[0-9a-f]{64}")
DEFAULT_CARD_S = 3.0
DEFAULT_INTRO_S = 8.0
LABEL_FICTIONAL = "FICTIONAL - AI-GENERATED"
LABEL_SATIRE = "SATIRE - NOT A NEWS REPORT"
LABEL_ILLUSTRATION = "SATIRICAL ILLUSTRATION - AI-GENERATED"


class PackageError(T.ContentError):
    """The package is refused. Messages name fields and numbers, never concealed content."""


# --------------------------------------------------------------------------------------------- model
@dataclass(frozen=True)
class Asset:
    file: str
    sha256: str
    rights: str
    generated: bool
    kind: str                       # still, video or audio (48 kHz stereo 16-bit WAV, made by audio.prepare)
    license: str = ""


@dataclass(frozen=True)
class Item:
    id: str
    number: int
    kind: str                       # image, video, text, story, headline, topic, card
    role: str = "item"              # intro, item, closing
    asset: Optional[Asset] = None
    text: str = ""                  # on air: a headline, a prompt's words, a topic, a card title
    subtext: str = ""               # on air: "Source: NAME, Dec 17, 2026" / a story caption
    label: str = ""                 # on air: FICTIONAL / SATIRE / ILLUSTRATION labels
    dwell_s: Optional[float] = None  # None: manual (stays until a command)
    duration_s: Optional[float] = None  # a video's own length
    notes: Tuple[str, ...] = ()     # performer display only, prepared segments only (never on air)
    origin: str = "curated"         # reported, satire, generated, curated: for the material export
    meta: Mapping[str, Any] = field(default_factory=dict)   # export-only facts (source url, verification)
    sound: Optional[Asset] = None   # a video's sound track, prepared as WAV (played on the program clock)


@dataclass(frozen=True)
class Segment:
    id: str
    format: str
    title: str
    mode: str
    concealed: bool
    items: Tuple[Item, ...]
    card_s: float = 0.0             # a numbered card before each item is revealed (blind visual decks)
    scoring: str = "off"            # off, hidden, shown
    topics: int = 0                 # improv: how many topics a session draws
    angles: bool = False            # improv: "deeper" shows the topic's next angle
    tags: Tuple[str, ...] = ()      # improv: draw only topics with one of these tags (empty: any)
    sounds: Mapping[str, Any] = field(default_factory=dict)  # intro/transition/closing: Asset; laughter: tuple
    announce: bool = False          # improv: a synthetic voice announces each topic (prepared in advance)

    def item_count(self) -> int:
        return sum(1 for i in self.items if i.role == "item")


@dataclass(frozen=True)
class Package:
    root: Path
    id: str
    date: date
    tz: ZoneInfo
    segments: Dict[str, Segment]
    order: Tuple[str, ...]
    fingerprint: str
    hashes: Dict[str, str]
    rights: Mapping[str, str]

    def path(self, rel: str) -> Path:
        return self.root / rel


# ------------------------------------------------------------------------------------------- helpers
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _rel(rel: Any, what: str, exts: Sequence[str]) -> str:
    if not isinstance(rel, str) or not rel:
        raise PackageError(f"{what}: file name missing")
    p = PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts or "\\" in rel or not rel.lower().endswith(tuple(exts)):
        raise PackageError(f"{what}: file must be {'/'.join(exts)} inside the package")
    return rel


def _real(root: Path, rel: str, what: str, max_bytes: int) -> Path:
    path = root / rel
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise PackageError(f"{what}: file missing") from None
    if path.is_symlink() or not path.is_file():
        raise PackageError(f"{what}: not a regular file")
    for parent in PurePosixPath(rel).parents:
        if str(parent) != "." and (root / str(parent)).is_symlink():
            raise PackageError(f"{what}: a folder on its path is a link")
    if root.resolve() not in path.resolve().parents:
        raise PackageError(f"{what}: outside the package")
    if st.st_size <= 0 or st.st_size > max_bytes:
        raise PackageError(f"{what}: empty or larger than {max_bytes // (1024 * 1024)} MB")
    return path


def _magic_ok(path: Path, kind: str) -> bool:
    with path.open("rb") as f:
        head = f.read(12)
    if kind == "video":
        return head[4:8] == b"ftyp"
    if kind == "audio":
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    return head[:3] == b"\xff\xd8\xff" or head[:8] == b"\x89PNG\r\n\x1a\n"


def _num(v: Any, what: str, lo: float, hi: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= float(v) <= hi:
        raise PackageError(f"{what}: a number from {lo:g} to {hi:g}")
    return float(v)


def _keys(obj: Any, allowed: set, what: str) -> Mapping[str, Any]:
    if not isinstance(obj, Mapping):
        raise PackageError(f"{what}: not an object")
    extra = set(obj) - allowed
    if extra:
        raise PackageError(f"{what}: unexpected key(s) {', '.join(sorted(extra))}")
    return obj


# ---------------------------------------------------------------------------------------- the parser
class _Parser:
    def __init__(self, root: Path, data: Mapping[str, Any]):
        self.root = root
        self.data = data
        self.hashes: Dict[str, str] = {}

    def asset(self, raw: Any, what: str, concealed: bool) -> Asset:
        a = _keys(raw, {"file", "sha256", "rights", "license", "generated", "kind"}, what)
        kind = str(a.get("kind", "still"))
        if kind not in ("still", "video", "audio"):
            raise PackageError(f"{what}: kind is still, video or audio")
        exts = {"still": STILL_EXT, "video": VIDEO_EXT, "audio": AUDIO_EXT}[kind]
        rel = _rel(a.get("file"), what, exts)
        if concealed and not CONCEALED_FILE.fullmatch(rel):
            raise PackageError(f"{what}: in a concealed segment a file name is numbers only (e.g. pt/07.jpg)")
        sha = str(a.get("sha256", ""))
        if not _SHA.fullmatch(sha):
            raise PackageError(f"{what}: SHA-256 missing or malformed")
        rights = str(a.get("rights", ""))
        if rights not in RIGHTS:
            raise PackageError(f"{what}: rights must be one of {', '.join(RIGHTS)} (unknown rights are refused)")
        lic = str(a.get("license", "") or "")
        if rights == "licensed" and not lic.strip():
            raise PackageError(f"{what}: a licensed asset names its licence")
        path = _real(self.root, rel, what, {"still": MAX_STILL, "video": MAX_VIDEO, "audio": MAX_AUDIO}[kind])
        if not _magic_ok(path, kind):
            raise PackageError(f"{what}: not a real {({'still': 'JPEG or PNG', 'video': 'MP4', 'audio': 'WAV'})[kind]} "
                               "file")
        actual = sha256_file(path)
        if actual != sha:
            raise PackageError(f"{what}: SHA-256 does not match the file")
        if self.hashes.get(rel, actual) != actual:
            raise PackageError(f"{what}: named twice with different hashes")
        self.hashes[rel] = actual
        if len(self.hashes) > MAX_FILES:
            raise PackageError(f"more than {MAX_FILES} files")
        return Asset(rel, sha, rights, bool(a.get("generated", rights == "generated")), kind, lic)

    def card(self, raw: Any, what: str, role: str, number: int, concealed: bool, default_dwell: Optional[float]) -> Item:
        c = _keys(raw, {"text", "visual", "dwell_s"}, what)
        text = T.line(c.get("text"), f"{what} text", max_len=80)
        asset = self.asset(c["visual"], f"{what} visual", concealed) if c.get("visual") else None
        dwell = default_dwell if c.get("dwell_s") is None else _num(c["dwell_s"], f"{what} dwell_s", 2, 600)
        return Item(f"{role}", number, "card", role, asset, text, "", "", dwell, None, (), "curated")

    def segment(self, raw: Any, n: int, pkg_date: date) -> Segment:
        what = f"segment {n}"
        fmt = str(raw.get("format", "")) if isinstance(raw, Mapping) else ""
        if fmt not in FORMATS:
            raise PackageError(f"{what}: format must be one of {', '.join(FORMATS)}")
        common = {"id", "format", "title", "mode", "concealed", "intro", "closing", "advance", "sounds"}
        extra = {"newsroom": {"stories"}, "visual": {"items", "card_s", "scoring"},
                 "improv": {"topics", "tags", "angles", "announce"}}[fmt]
        s = _keys(raw, common | extra, what)
        sid = str(s.get("id", ""))
        if not _ID.fullmatch(sid):
            raise PackageError(f"{what}: id is lowercase letters, digits and '-'")
        what = f"segment {sid}"
        title = T.line(s.get("title"), f"{what} title", max_len=48)
        mode = str(s.get("mode", "prepared"))
        if mode not in MODES:
            raise PackageError(f"{what}: mode is prepared or blind")
        concealed = bool(s.get("concealed", False))
        if concealed and mode != "blind":
            raise PackageError(f"{what}: a concealed segment is blind")
        adv = _keys(s.get("advance") or {}, {"auto", "dwell_s"}, f"{what} advance")
        auto = bool(adv.get("auto", False))
        dwell = _num(adv.get("dwell_s", 60), f"{what} advance.dwell_s", 5, 1800) if auto else None
        if fmt == "improv" and auto:
            raise PackageError(f"{what}: Improv Arena has no advancement timer (a topic holds while it works)")
        items: List[Item] = []
        if s.get("intro"):
            items.append(self.card(s["intro"], f"{what} intro", "intro", 0, concealed,
                                   DEFAULT_INTRO_S if auto else None))
        if fmt == "newsroom":
            items.extend(self.stories(s.get("stories"), what, mode, pkg_date, dwell))
        elif fmt == "visual":
            items.extend(self.visual_items(s.get("items"), what, concealed, mode, dwell))
        if s.get("closing"):
            items.append(self.card(s["closing"], f"{what} closing", "closing", len(items) + 1, concealed,
                                   DEFAULT_INTRO_S if auto else None))
        card_s = _num(s.get("card_s", DEFAULT_CARD_S if concealed else 0.0), f"{what} card_s", 0, 30) \
            if fmt == "visual" else 0.0
        scoring = str(s.get("scoring", "off"))
        if scoring not in ("off", "hidden", "shown"):
            raise PackageError(f"{what}: scoring is off, hidden or shown")
        topics, tags = 0, ()
        if fmt == "improv":
            topics = int(_num(s.get("topics", 10), f"{what} topics", 1, 50))
            raw_tags = s.get("tags") or []
            if not isinstance(raw_tags, list) or not all(isinstance(t, str) and re.fullmatch(r"[a-z-]{1,20}", t)
                                                         for t in raw_tags):
                raise PackageError(f"{what}: tags is a list of lowercase words")
            tags = tuple(raw_tags)
        elif fmt != "improv" and not any(i.role == "item" for i in items):
            raise PackageError(f"{what}: no items")
        if len(items) > MAX_ITEMS:
            raise PackageError(f"{what}: more than {MAX_ITEMS} items")
        return Segment(sid, fmt, title, mode, concealed, tuple(items), card_s, scoring, topics,
                       bool(s.get("angles", fmt == "improv")), tags, self.sounds(s.get("sounds"), what, concealed),
                       bool(s.get("announce", False)) if fmt == "improv" else False)

    def sounds(self, raw: Any, what: str, concealed: bool) -> Mapping[str, Any]:
        """Program sounds for a segment: intro, transition and closing stings, and optional canned laughter.
        Each is a prepared WAV with its rights, like any other asset."""
        if not raw:
            return {}
        r = _keys(raw, set(SOUND_ROLES) | {"laughter"}, f"{what} sounds")
        out: Dict[str, Any] = {}
        for role in SOUND_ROLES:
            if r.get(role):
                out[role] = self.asset(dict(r[role], kind="audio"), f"{what} sound {role}", concealed)
        laughs = r.get("laughter") or []
        if not isinstance(laughs, list) or len(laughs) > MAX_LAUGHTER:
            raise PackageError(f"{what} sounds laughter: a list of at most {MAX_LAUGHTER} sounds")
        if laughs:
            out["laughter"] = tuple(self.asset(dict(x, kind="audio"), f"{what} laughter {k}", concealed)
                                    for k, x in enumerate(laughs, 1))
        return out

    def stories(self, raw: Any, what: str, mode: str, pkg_date: date, dwell: Optional[float]) -> List[Item]:
        if not isinstance(raw, list) or not raw:
            raise PackageError(f"{what}: stories missing")
        out, seen = [], set()
        for k, st in enumerate(raw, 1):
            w = f"{what} story {k}"
            s = _keys(st, {"id", "kind", "headline", "headline_source", "source", "verified", "summary",
                           "commentary", "visual", "dwell_s"}, w)
            sid = str(s.get("id", ""))
            if not _ITEM_ID.fullmatch(sid) or sid in seen:
                raise PackageError(f"{w}: id missing, malformed or repeated")
            seen.add(sid)
            kind = str(s.get("kind", "reported"))
            headline = T.line(s.get("headline"), f"{w} headline", max_len=140)
            notes: List[str] = []
            meta: Dict[str, Any] = {}
            if kind == "reported":
                if s.get("headline_source") != "verbatim":
                    raise PackageError(f"{w}: a reported story shows the source's own headline "
                                       "(headline_source: verbatim); a rewritten headline is not news")
                src = _keys(s.get("source"), {"name", "url", "published"}, f"{w} source")
                name = T.line(src.get("name"), f"{w} source name", max_len=48, link_domains=())
                url = T.https_url(src.get("url"), f"{w} source url")
                published = T.iso_date(src.get("published"), f"{w} published", not_after=pkg_date)
                ver = _keys(s.get("verified"), {"by", "at"}, f"{w} verified")
                by = T.line(ver.get("by"), f"{w} verified by", max_len=40, link_domains=())
                at = T.iso_date(ver.get("at"), f"{w} verified at", not_after=pkg_date)
                if at < published:
                    raise PackageError(f"{w}: verified before it was published")
                subtext = f"Source: {name}, {published.strftime('%b')} {published.day}, {published.year}"
                label, origin = "", "reported"
                meta = {"source_name": name, "source_url": url, "published": published.isoformat(),
                        "verified_by": by, "verified_at": at.isoformat()}
                summary = T.optional_line(s.get("summary"), f"{w} summary", max_len=280)
                if summary:
                    meta["summary"] = summary
                    notes.append("Facts: " + summary)
            elif kind == "satire":
                if s.get("source") or s.get("headline_source") or s.get("verified"):
                    raise PackageError(f"{w}: a satire story has no source: it is not presented as news")
                subtext, label, origin = "", LABEL_SATIRE, "satire"
            else:
                raise PackageError(f"{w}: kind is reported or satire")
            for c, com in enumerate(s.get("commentary") or [], 1):
                cm = _keys(com, {"text", "kind"}, f"{w} commentary {c}")
                if cm.get("kind", "observation") not in ("observation", "satire"):
                    raise PackageError(f"{w} commentary {c}: kind is observation or satire")
                notes.append(T.line(cm.get("text"), f"{w} commentary {c}", max_len=200))
            if mode == "blind":
                notes = []                       # blind: the performer meets the story on stage
            asset = None
            if s.get("visual"):
                v = s["visual"]
                vkind = str(v.get("kind", "")) if isinstance(v, Mapping) else ""
                if vkind not in ("satirical_illustration", "source_image", "graphic"):
                    raise PackageError(f"{w} visual: kind is satirical_illustration, source_image or graphic")
                asset = self.asset({k: x for k, x in v.items() if k != "kind"}, f"{w} visual", False)
                if vkind == "source_image" and asset.rights != "licensed":
                    raise PackageError(f"{w} visual: a source's image airs only when licensed")
                if vkind == "satirical_illustration":
                    if not asset.generated:
                        raise PackageError(f"{w} visual: a satirical illustration is generated for Box 2")
                    label = label or LABEL_ILLUSTRATION
            d = dwell if s.get("dwell_s") is None else _num(s["dwell_s"], f"{w} dwell_s", 5, 1800)
            out.append(Item(sid, k, "headline", "item", asset, headline, subtext, label, d, None, tuple(notes),
                            origin, meta))
        return out

    def visual_items(self, raw: Any, what: str, concealed: bool, mode: str, dwell: Optional[float]) -> List[Item]:
        if not isinstance(raw, list) or not raw:
            raise PackageError(f"{what}: items missing")
        out, seen = [], set()
        for k, it in enumerate(raw, 1):
            w = f"{what} item {k}"
            try:
                out.append(self.visual_item(it, w, k, concealed, dwell, seen))
            except PackageError:
                raise
            except T.ContentError as exc:
                # A concealed item's own words never reach the host, not even inside an error message.
                raise PackageError(f"{w}: text refused" + ("" if concealed else f" ({exc})")) from None
        return out

    def visual_item(self, it: Any, w: str, k: int, concealed: bool, dwell: Optional[float], seen: set) -> Item:
        if isinstance(it, Mapping) and VISUAL_FORBIDDEN & set(it):
            raise PackageError(f"{w}: notes, prompts and punchlines are never part of a visual deck")
        i = _keys(it, {"id", "kind", "visual", "text", "caption", "duration_s", "dwell_s", "label", "sound"}, w)
        iid = str(i.get("id", ""))
        pattern = CONCEALED_ID if concealed else _ITEM_ID
        if not pattern.fullmatch(iid) or iid in seen:
            raise PackageError(f"{w}: id missing, repeated or (concealed) not numbers only")
        seen.add(iid)
        kind = str(i.get("kind", "image"))
        if kind not in ITEM_KINDS:
            raise PackageError(f"{w}: kind is one of {', '.join(ITEM_KINDS)}")
        asset, text, sub, dur = None, "", "", None
        if kind in ("image", "story", "video"):
            v = dict(i.get("visual") or {})
            if kind == "video":
                v.setdefault("kind", "video")
                dur = _num(i.get("duration_s"), f"{w} duration_s", 1, 900)
            asset = self.asset(v, f"{w} visual", concealed)
        if kind in ("text", "story"):
            text = T.line(i.get("text"), f"{w} text", max_len=140)
        if kind == "story":
            sub = T.optional_line(i.get("caption"), f"{w} caption", max_len=100)
        label = T.optional_line(i.get("label"), f"{w} label", max_len=48)
        if asset and asset.generated and not label:
            label = LABEL_FICTIONAL
        d = dwell if i.get("dwell_s") is None else _num(i["dwell_s"], f"{w} dwell_s", 2, 1800)
        if kind == "video" and d is not None:
            d = max(d, dur)
        origin = "generated" if (asset and asset.generated) else "curated"
        sound = None
        if i.get("sound"):
            if kind != "video":
                raise PackageError(f"{w}: only a video item has a sound track")
            sound = self.asset(dict(i["sound"], kind="audio"), f"{w} sound", concealed)
        return Item(iid, k, kind, "item", asset, text, sub, label, d, dur, (), origin, sound=sound)


def _canonical(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def load(root: Path, manifest: Optional[bytes] = None) -> Package:
    """Load and verify a package folder. PackageError on anything unexpected. ``manifest`` replaces the folder's
    own manifest for this one load (the workspace's private rehearsal of an uncleared draft); nothing is written."""
    try:
        return _load(Path(root), manifest)
    except PackageError:
        raise
    except T.ContentError as exc:                 # the shared text rules: same refusal, one error type
        raise PackageError(str(exc)) from None


def _load(root: Path, manifest: Optional[bytes] = None) -> Package:
    mpath = root / MANIFEST
    try:
        raw = mpath.read_bytes() if manifest is None else manifest
    except OSError:
        raise PackageError(f"{MANIFEST} missing") from None
    if len(raw) > MAX_MANIFEST:
        raise PackageError(f"{MANIFEST} is larger than 1 MB")
    try:
        data = json.loads(raw)
    except ValueError:
        raise PackageError(f"{MANIFEST} is not valid JSON") from None
    d = _keys(data, {"format", "version", "id", "date", "timezone", "rights", "segments", "order"}, MANIFEST)
    if d.get("format") != FORMAT or d.get("version") != 1:
        raise PackageError(f"not a {FORMAT} version 1 package")
    pid = str(d.get("id", ""))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", pid):
        raise PackageError("id missing or malformed")
    pkg_date = T.iso_date(d.get("date"), "date")
    try:
        tz = ZoneInfo(str(d.get("timezone", "America/New_York")))
    except (ZoneInfoNotFoundError, ValueError):
        raise PackageError("timezone unknown") from None
    rights = _keys(d.get("rights"), {"cleared_by", "cleared_at", "statement"}, "rights")
    cleared = {"cleared_by": T.line(rights.get("cleared_by"), "rights cleared_by", max_len=40, link_domains=()),
               "cleared_at": T.iso_date(rights.get("cleared_at"), "rights cleared_at").isoformat(),
               "statement": T.line(rights.get("statement"), "rights statement", max_len=200)}
    p = _Parser(root, d)
    segs: Dict[str, Segment] = {}
    raw_segs = d.get("segments")
    if not isinstance(raw_segs, list) or not raw_segs:
        raise PackageError("segments missing")
    for n, s in enumerate(raw_segs, 1):
        seg = p.segment(s, n, pkg_date)
        if seg.id in segs:
            raise PackageError(f"segment {seg.id} named twice")
        segs[seg.id] = seg
    order = tuple(d.get("order") or [s.id for s in segs.values()])
    if any(o not in segs for o in order) or len(set(order)) != len(order):
        raise PackageError("order names only this package's segments, each once")
    fingerprint = hashlib.sha256(_canonical(data) + _canonical(sorted(p.hashes.items()))).hexdigest()
    return Package(root, pid, pkg_date, tz, segs, order, fingerprint, dict(p.hashes), cleared)


def summary_lines(pkg: Package) -> List[str]:
    """Host-safe summary: a concealed segment shows counts only."""
    lines = [f"package {pkg.id} for {pkg.date.isoformat()} ({pkg.tz.key}); fingerprint {pkg.fingerprint[:12]}",
             f"rights cleared by {pkg.rights['cleared_by']} on {pkg.rights['cleared_at']}"]
    for sid in pkg.order:
        s = pkg.segments[sid]
        kind = s.format + (f", {s.topics} topics" if s.format == "improv" else f", {s.item_count()} items")
        lines.append(f"  {s.id}: {s.title} ({kind}; {s.mode}{', concealed' if s.concealed else ''})")
        if not s.concealed and s.mode == "prepared":
            for it in s.items:
                if it.role == "item":
                    lines.append(f"    {it.number:02d} {it.text or it.kind}")
    return lines
