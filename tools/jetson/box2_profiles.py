"""BOX2 programming profiles (Issue #11: Oration and Programming Profiles, owner approval 2026-12-06).

A *profile* is a kind of program: stand-up comedy (the default), a Scripture reading, a literary reading, a book
club, speech practice, a public address, news. It says how a program looks and sounds on air and what is written
down about it. It never says whether the room is on air.

Kept apart on purpose:

* **The catalog.** Built-in profiles, overridden or extended in config.json ``programming.profiles``. A new kind
  of program is configuration (``"extends": "literary"`` plus what differs), not code.
* **The program** (``program.json``, mode 600). A *draft* (profile and metadata; never on air) and, once begun,
  the *live* program. A public program is shown only while the authority kernel says the room is public. It ends
  when the room leaves the public stage, and its metadata leaves the broadcast with it. A private program
  (practice) is attached to its private-rehearsal session and is never shown on air.
* **The authority kernel**, unchanged. Choosing, describing or beginning a profile grants nothing: not the room
  camera or microphone, not captions, recording or transcription. Beginning a public program needs the grant that
  puts the stage on air; beginning private practice needs the private-capture grant (box2_gateway).

What a profile controls, in a public mode only:

* the badge, palette, lower third and ticker;
* the caption style (captions appear only where the kernel authorizes them; a profile can switch them off, never on);
* the music (standard, restrained or silence) and whether sponsor breaks may play;
* whether the stage manager's light and chime cues may run (off by default outside comedy);
* the framing cadence, and a camera preset *role* the owner has verified (``camera_preset_roles``).

Metadata is what the operator typed, nothing else. BOX2 never looks up, completes or guesses a title, author,
verse, translation, headline, source or name; a field left empty is not shown. Public fields are checked for the
broadcast fonts and allowed links. Private fields (notes, rights references) stay in the program file and the
session record on the Jetson.
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import re
import secrets
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterator, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlparse

try:
    import box2_presentation
except ImportError:  # pragma: no cover
    from tools.jetson import box2_presentation  # type: ignore

DEFAULT_PROFILE = "standup"
PROFILE_ID = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
AUDIENCES = ("private", "public")
CATEGORIES = ("comedy", "oration", "music", "commercial", "other")
MUSIC_POLICIES = ("standard", "restrained", "silence")
FRAMINGS = ("dynamic", "steady", "still")
TICKER_SOURCES = ("owner_messages", "scoped_messages", "venue_lines", "jokes", "promos")
FIELD_KINDS = ("text", "choice", "date", "url", "minutes")
RIGHTS_VERIFIED = ("public_domain", "own_work", "permission_on_file", "licensed_for_streaming")
RIGHTS_CHOICES = RIGHTS_VERIFIED + ("unverified",)
RIGHTS_LABELS = {"public_domain": "public domain", "own_work": "the speaker's own work",
                 "permission_on_file": "permission on file", "licensed_for_streaming": "licensed for streaming",
                 "unverified": "not verified"}
NEWS_KINDS = ("reported", "commentary", "unverified")
MAX_NEWS = 8
MAX_LOWER_LINES = 2
MAX_PARTS = 4
MAX_ALTERNATIVES = 4
MAX_TICKER_ITEMS = 6
LOWER_LINE_MAX = 48
SEP = " - "
METADATA_NOTE = ("Entered by the operator. BOX2 did not look up, complete or verify any title, author, reference, "
                 "translation, headline, source or name.")


class ProfileError(ValueError):
    """A refused profile operation; the message is meant for the owner."""


# --------------------------------------------------------------------------- fields
@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "text"           # text | choice | date | url | minutes
    public: bool = True          # may appear on air while the program is public
    max_len: int = 80
    choices: Tuple[str, ...] = ()
    help: str = ""

    def as_dict(self) -> Dict[str, Any]:
        d = {"name": self.name, "label": self.label, "kind": self.kind, "public": self.public, "max_len": self.max_len}
        if self.choices:
            d["choices"] = list(self.choices)
        if self.help:
            d["help"] = self.help
        return d


FIELD_LIBRARY: Dict[str, Field] = {f.name: f for f in (
    Field("speaker", "Name on air (only with their agreement)", max_len=40,
          help="Leave empty if the person did not agree to be named on air."),
    Field("speaker_role", "Role or title on air", max_len=40),
    Field("title", "Title", max_len=80),
    Field("book", "Book (e.g. John)", max_len=40),
    Field("chapter", "Chapter", max_len=12),
    Field("verses", "Verses (e.g. 16-21)", max_len=20),
    Field("translation", "Translation or edition (e.g. KJV)", max_len=40),
    Field("work_title", "Work", max_len=80),
    Field("author", "Author", max_len=60),
    Field("translator", "Translator", max_len=60),
    Field("section", "Chapter or section", max_len=40),
    Field("event", "Event", max_len=60),
    Field("topic", "Topic", max_len=80),
    Field("segment", "Segment title", max_len=60),
    Field("attribution", "Attribution notice, as the rights holder requires it", max_len=140,
          help="Shown in the ticker exactly as typed."),
    Field("target_minutes", "Target length (minutes)", kind="minutes", max_len=6),
    Field("rights", "Rights for a public reading", kind="choice", public=False, choices=RIGHTS_CHOICES,
          help="Public domain, your own work, permission on file, or licensed for streaming. Needed before a "
               "public reading; private practice needs nothing."),
    Field("rights_note", "Rights reference (licence, permission, where it is filed)", public=False, max_len=200),
    Field("notes", "Private notes", public=False, max_len=2000),
)}


# --------------------------------------------------------------------------- built-in profiles
_ORATION: Dict[str, Any] = {
    "category": "oration",
    "ticker_include": ["scoped_messages"],
    "music": {"live": "silence", "ads": False},
    "captions": {"enabled": True, "font_scale": 1.0, "fade_after_silence_s": 3.5},
    "stage": {"cues": False, "show_elapsed": False},
    "camera": {"framing": "still", "preset_role": "stage"},
    "transition": {"fade_s": 0.8},
    "default_audience": "public",
}

BUILTIN_PROFILES: Dict[str, Dict[str, Any]] = {
    "standup": {
        "label": "Stand-up comedy", "category": "comedy", "badge": "LIVE COMEDY",
        "description": "The nightly show: the stage manager's line-up, set timer and cues, the comedy ticker and music.",
        "fields": ["title", "notes"], "ticker_include": list(TICKER_SOURCES),
        "music": {"live": "standard", "ads": True}, "stage": {"cues": True, "show_elapsed": True},
        "camera": {"framing": "dynamic", "preset_role": "stage"}, "default_audience": "public",
    },
    "scripture": dict(_ORATION, **{
        "label": "Scripture reading", "badge": "SCRIPTURE READING",
        "description": "A reading with book, chapter, verses and translation; silence under the voice.",
        "fields": ["speaker", "book", "chapter", "verses", "translation", "attribution", "rights", "rights_note",
                   "notes"],
        "required_public": ["book"], "rights_required": True,
        "lower_third": [[["{speaker}"]],
                        [["{book} {chapter}:{verses}", "{book} {chapter}", "{book}"], ["{translation}"]]],
        "ticker": [["NOW READING: {book} {chapter}:{verses} ({translation})", "NOW READING: {book} {chapter}:{verses}",
                    "NOW READING: {book} {chapter} ({translation})", "NOW READING: {book} {chapter}"],
                   ["{attribution}"]],
        "palette": {"matte": "#141a2a", "rule": "#c9a24a", "accent": "#c9a24a", "text": "#f3ead3",
                    "ticker_bg": "#1b2036", "ticker_text": "#e8d9a8", "badge_bg": "#232a44", "badge_text": "#f0dca0"},
    }),
    "literary": dict(_ORATION, **{
        "label": "Literary reading", "badge": "LITERARY READING",
        "description": "Prose or verse read aloud, with work, author and section; silence under the voice.",
        "fields": ["speaker", "work_title", "author", "translator", "section", "attribution", "rights",
                   "rights_note", "notes"],
        "required_public": ["work_title"], "rights_required": True,
        "lower_third": [[["{speaker}"]], [["{work_title}"], ["{author}"], ["{section}"]]],
        "ticker": [["NOW READING: {work_title} by {author}", "NOW READING: {work_title}"],
                   ["TRANSLATED BY {translator}"], ["{attribution}"]],
        "palette": {"matte": "#2a1418", "rule": "#b5651d", "accent": "#b5651d", "text": "#f2e6d9",
                    "ticker_bg": "#331a1f", "ticker_text": "#f0d2b4", "badge_bg": "#40202a", "badge_text": "#f5dcc3"},
    }),
    "book_club": dict(_ORATION, **{
        "label": "Book club discussion", "badge": "BOOK CLUB",
        "description": "A discussion of a book; the host and the reading range on air.",
        "fields": ["speaker", "work_title", "author", "section", "event", "attribution", "rights", "rights_note",
                   "notes"],
        "required_public": ["work_title"], "rights_required": False,
        "lower_third": [[["{work_title}"], ["{author}"]], [["HOST: {speaker}"], ["{section}"]]],
        "ticker": [["BOOK CLUB: {work_title} by {author}, {section}", "BOOK CLUB: {work_title} by {author}",
                    "BOOK CLUB: {work_title}"], ["{event}"], ["{attribution}"]],
        "camera": {"framing": "steady", "preset_role": "stage"},
        "palette": {"matte": "#12261e", "rule": "#7fb685", "accent": "#7fb685", "text": "#e8f1e4",
                    "ticker_bg": "#173025", "ticker_text": "#cfe6cf", "badge_bg": "#1d3a2d", "badge_text": "#d9f0d9"},
    }),
    "speech_practice": dict(_ORATION, **{
        "label": "Speech practice", "badge": "SPEECH PRACTICE",
        "description": "Rehearsing a talk: topic and event, an elapsed timer, private feedback afterwards.",
        "fields": ["speaker", "topic", "event", "target_minutes", "notes"],
        "lower_third": [[["{speaker}"]], [["{topic}"], ["{event}"]]],
        "ticker": [["SPEECH PRACTICE: {topic}", "SPEECH PRACTICE"], ["{event}"]],
        "stage": {"cues": False, "show_elapsed": True},
        "camera": {"framing": "steady", "preset_role": "stage"},
        "default_audience": "private",
        "palette": {"matte": "#1a1f26", "rule": "#3ba7a0", "accent": "#3ba7a0", "text": "#e6eef0",
                    "ticker_bg": "#1f2730", "ticker_text": "#bfe3e0", "badge_bg": "#22303a", "badge_text": "#c8f0ec"},
    }),
    "public_address": dict(_ORATION, **{
        "label": "Public address", "badge": "PUBLIC ADDRESS",
        "description": "An address or announcement: speaker, title and event.",
        "fields": ["speaker", "speaker_role", "title", "event", "topic", "attribution", "notes"],
        "lower_third": [[["{speaker}"], ["{speaker_role}"]], [["{title}"], ["{event}"]]],
        "ticker": [["{title}"], ["{event}"], ["{topic}"], ["{attribution}"]],
        "palette": {"matte": "#0f1b2d", "rule": "#b22234", "accent": "#d7e3f4", "text": "#ffffff",
                    "ticker_bg": "#13233a", "ticker_text": "#e6eefa", "badge_bg": "#1b2f4d", "badge_text": "#ffffff"},
    }),
    "news": dict(_ORATION, **{
        "label": "News", "badge": "BOX 2 NEWS",
        "description": "Owner-entered items, each labelled reported (with its source and date), commentary or "
                       "unverified. Nothing is fetched or published automatically.",
        "fields": ["speaker", "segment", "notes"], "news": True,
        "lower_third": [[["{speaker}"]], [["{segment}", "BOX 2 NEWS"]]],
        "ticker": [["{segment}"]],
        "music": {"live": "restrained", "ads": False},
        "palette": {"matte": "#121417", "rule": "#c8102e", "accent": "#c8102e", "text": "#ffffff",
                    "ticker_bg": "#1a1d22", "ticker_text": "#ffffff", "badge_bg": "#c8102e", "badge_text": "#ffffff"},
    }),
    # On the roadmap; not selectable until their prerequisites exist.
    "piano": {
        "label": "Piano", "category": "music", "available": False,
        "unavailable_reason": "needs explicit instrument-audio source and permissions, which are not modelled yet",
        "fields": ["title", "notes"],
    },
    "product_review": {
        "label": "Product review", "category": "commercial", "available": False,
        "unavailable_reason": "coordinated with the commercial layer in Issue #12 (assets, disclosures, verdicts)",
        "fields": ["title", "notes"],
    },
}

NEUTRAL_PALETTE = {"matte": "#16181d", "rule": "#8a8f9c", "accent": "#8a8f9c", "text": "#e6e8ee",
                   "ticker_bg": "#1d2027", "ticker_text": "#e6e8ee", "badge_bg": "#262a33", "badge_text": "#f0f2f6"}
PALETTE_KEYS = tuple(NEUTRAL_PALETTE)


def hex_to_bgr(text: str) -> Tuple[int, int, int]:
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(text).strip())
    if not m:
        raise ProfileError(f"{text!r} is not a colour (#RRGGBB)")
    v = m.group(1)
    return (int(v[4:6], 16), int(v[2:4], 16), int(v[0:2], 16))


# --------------------------------------------------------------------------- profiles
Template = Tuple[str, ...]           # alternatives: the first whose fields are all filled is used
Line = Tuple[Template, ...]          # parts, joined by SEP


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    category: str
    description: str = ""
    available: bool = True
    unavailable_reason: str = ""
    legacy: bool = False             # stand-up: the existing presentation path, byte for byte
    badge: str = ""
    fields: Tuple[Field, ...] = ()
    required_public: Tuple[str, ...] = ()
    rights_required: bool = False
    lower_third: Tuple[Line, ...] = ()
    ticker: Tuple[Template, ...] = ()
    ticker_include: FrozenSet[str] = frozenset()
    news: bool = False
    palette: Optional[Dict[str, Tuple[int, int, int]]] = None
    music_live: str = "standard"
    ads: bool = True
    captions_enabled: bool = True
    caption_font_scale: float = 1.0
    caption_fade_s: Optional[float] = None
    stage_cues: bool = True
    show_elapsed: bool = False
    camera_role: str = "stage"
    framing: str = "dynamic"
    fade_s: float = 0.0
    default_audience: str = "public"
    source: str = "built-in"

    def field(self, name: str) -> Optional[Field]:
        for f in self.fields:
            if f.name == name:
                return f
        return None

    @property
    def public_fields(self) -> Tuple[str, ...]:
        return tuple(f.name for f in self.fields if f.public)

    def as_dict(self) -> Dict[str, Any]:
        """For ``profile list --json``, the console and the website: what it is, never anyone's metadata."""
        return {"id": self.id, "label": self.label, "category": self.category, "description": self.description,
                "available": self.available, "unavailable_reason": self.unavailable_reason, "badge": self.badge,
                "fields": [f.as_dict() for f in self.fields], "required_public": list(self.required_public),
                "rights_required": self.rights_required, "news": self.news, "music_live": self.music_live,
                "ads": self.ads, "captions": self.captions_enabled, "stage_cues": self.stage_cues,
                "show_elapsed": self.show_elapsed, "framing": self.framing, "camera_role": self.camera_role,
                "default_audience": self.default_audience, "source": self.source}


def _merge(base: Dict[str, Any], over: Mapping[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _text(v: Any, max_len: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(v)).strip()[:max_len]


def _bool(spec: Mapping[str, Any], key: str, default: bool, problems: List[str], where: str) -> bool:
    v = spec.get(key, default)
    if not isinstance(v, bool):
        problems.append(f"{where}.{key} must be true or false: using {default}")
        return default
    return v


def _num(spec: Mapping[str, Any], key: str, default: float, lo: float, hi: float, problems: List[str],
         where: str) -> float:
    v = spec.get(key, default)
    try:
        n = float(v)
    except (TypeError, ValueError):
        problems.append(f"{where}.{key} is not a number: using {default}")
        return default
    if not lo <= n <= hi:
        problems.append(f"{where}.{key} {n:g} is outside {lo:g}..{hi:g}: clamped")
        n = min(hi, max(lo, n))
    return n


def _choice(spec: Mapping[str, Any], key: str, default: str, choices: Sequence[str], problems: List[str],
            where: str) -> str:
    v = spec.get(key, default)
    if v not in choices:
        problems.append(f"{where}.{key} {v!r} is not one of {', '.join(choices)}: using {default}")
        return default
    return str(v)


def _fields(raw: Any, problems: List[str], where: str) -> Tuple[Field, ...]:
    out: List[Field] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            f = FIELD_LIBRARY.get(item)
            if f is None:
                problems.append(f"{where}.fields: unknown field {item!r} (define it as an object): skipped")
                continue
        elif isinstance(item, Mapping):
            name = str(item.get("name", ""))
            if not FIELD_NAME.match(name):
                problems.append(f"{where}.fields: a field needs a name of lower-case letters, digits and _: skipped")
                continue
            base = FIELD_LIBRARY.get(name)
            kind = item.get("kind", base.kind if base else "text")
            if kind not in FIELD_KINDS:
                problems.append(f"{where}.fields.{name}: kind {kind!r} is not one of {', '.join(FIELD_KINDS)}: skipped")
                continue
            choices = tuple(str(c) for c in item.get("choices", base.choices if base else ()) if isinstance(c, str))
            if kind == "choice" and not choices:
                problems.append(f"{where}.fields.{name}: a choice needs choices: skipped")
                continue
            try:
                max_len = int(item.get("max_len", base.max_len if base else 80))
            except (TypeError, ValueError):
                max_len = 80
            f = Field(name, _text(item.get("label", base.label if base else name), 80) or name, kind,
                      bool(item.get("public", base.public if base else True)), max(1, min(2000, max_len)), choices,
                      _text(item.get("help", base.help if base else ""), 200))
        else:
            problems.append(f"{where}.fields: {item!r} is neither a field name nor an object: skipped")
            continue
        if any(x.name == f.name for x in out):
            continue
        out.append(f)
    return tuple(out)


def _template(raw: Any, public: Sequence[str], problems: List[str], where: str) -> Optional[Template]:
    alts = [raw] if isinstance(raw, str) else (raw if isinstance(raw, list) else [])
    out: List[str] = []
    for a in alts[:MAX_ALTERNATIVES]:
        if not isinstance(a, str) or not a.strip():
            continue
        rest = PLACEHOLDER.sub("", a)
        if "{" in rest or "}" in rest:
            problems.append(f"{where}: {a!r} has a brace that is not a {{field}}: skipped")
            continue
        bad = [n for n in PLACEHOLDER.findall(a) if n not in public]
        if bad:
            problems.append(f"{where}: {a!r} uses {', '.join(bad)}, which is not a public field of this "
                            "profile: skipped")
            continue
        out.append(a)
    return tuple(out) or None


def _build(pid: str, spec: Mapping[str, Any], source: str, problems: List[str]) -> Profile:
    where = f"programming.profiles.{pid}"
    label = _text(spec.get("label", ""), 40)
    if not label:
        raise ProfileError("a profile needs a label")
    category = _choice(spec, "category", "other", CATEGORIES, problems, where)
    available = _bool(spec, "available", True, problems, where)
    if pid == DEFAULT_PROFILE and not available:
        problems.append(f"{where}.available: the default profile cannot be switched off: kept")
        available = True
    flds = _fields(spec.get("fields", []), problems, where)
    rights_required = _bool(spec, "rights_required", False, problems, where)
    if rights_required:
        for name in ("rights", "rights_note"):
            if not any(f.name == name for f in flds):
                flds = flds + (FIELD_LIBRARY[name],)
    public = [f.name for f in flds if f.public]
    req = tuple(n for n in (spec.get("required_public") or []) if isinstance(n, str))
    unknown = [n for n in req if n not in [f.name for f in flds]]
    if unknown:
        problems.append(f"{where}.required_public names {', '.join(unknown)}, not fields: ignored")
        req = tuple(n for n in req if n not in unknown)
    lines: List[Line] = []
    for i, line in enumerate((spec.get("lower_third") or [])[:MAX_LOWER_LINES]):
        parts = []
        for j, part in enumerate((line if isinstance(line, list) else [])[:MAX_PARTS]):
            t = _template(part, public, problems, f"{where}.lower_third[{i}][{j}]")
            if t:
                parts.append(t)
        if parts:
            lines.append(tuple(parts))
    ticker: List[Template] = []
    for i, item in enumerate((spec.get("ticker") or [])[:MAX_TICKER_ITEMS]):
        t = _template(item, public, problems, f"{where}.ticker[{i}]")
        if t:
            ticker.append(t)
    inc = spec.get("ticker_include", [])
    inc = [x for x in (inc if isinstance(inc, list) else []) if isinstance(x, str)]
    bad = [x for x in inc if x not in TICKER_SOURCES]
    if bad:
        problems.append(f"{where}.ticker_include: unknown {', '.join(bad)} (one of {', '.join(TICKER_SOURCES)})")
    palette = None
    if spec.get("palette") is not None:
        raw = spec.get("palette")
        palette = {}
        merged = dict(NEUTRAL_PALETTE)
        if isinstance(raw, Mapping):
            for k, v in raw.items():
                if k not in PALETTE_KEYS:
                    problems.append(f"{where}.palette.{k} is not a palette key ({', '.join(PALETTE_KEYS)})")
                    continue
                merged[k] = v
        for k, v in merged.items():
            try:
                palette[k] = hex_to_bgr(v)
            except ProfileError as exc:
                problems.append(f"{where}.palette.{k}: {exc}: neutral colour used")
                palette[k] = hex_to_bgr(NEUTRAL_PALETTE[k])
    music = spec.get("music") if isinstance(spec.get("music"), Mapping) else {}
    caps = spec.get("captions") if isinstance(spec.get("captions"), Mapping) else {}
    stage = spec.get("stage") if isinstance(spec.get("stage"), Mapping) else {}
    cam = spec.get("camera") if isinstance(spec.get("camera"), Mapping) else {}
    trans = spec.get("transition") if isinstance(spec.get("transition"), Mapping) else {}
    role = str(cam.get("preset_role", "stage"))
    if not FIELD_NAME.match(role):
        problems.append(f"{where}.camera.preset_role {role!r} is not a role name: stage used")
        role = "stage"
    fade = caps.get("fade_after_silence_s")
    badge_raw = spec.get("badge") or label.upper()
    try:
        badge = box2_presentation.safe_text(badge_raw, 28, link_domains=())
    except ValueError as exc:
        problems.append(f"{where}.badge: {exc}: the label is used")
        badge = box2_presentation.safe_text(label.upper()[:28] or "LIVE", 28, link_domains=())
    return Profile(
        id=pid, label=label, category=category, description=_text(spec.get("description", ""), 200),
        available=available, unavailable_reason=_text(spec.get("unavailable_reason", ""), 200),
        legacy=(pid == DEFAULT_PROFILE), badge=badge, fields=flds, required_public=req,
        rights_required=rights_required, lower_third=tuple(lines), ticker=tuple(ticker),
        ticker_include=frozenset(x for x in inc if x in TICKER_SOURCES),
        news=_bool(spec, "news", False, problems, where), palette=palette,
        music_live=_choice(music, "live", "standard", MUSIC_POLICIES, problems, f"{where}.music"),
        ads=_bool(music, "ads", True, problems, f"{where}.music"),
        captions_enabled=_bool(caps, "enabled", True, problems, f"{where}.captions"),
        caption_font_scale=_num(caps, "font_scale", 1.0, 0.8, 1.4, problems, f"{where}.captions"),
        caption_fade_s=(_num(caps, "fade_after_silence_s", 2.5, 0.8, 8.0, problems, f"{where}.captions")
                        if fade is not None else None),
        stage_cues=_bool(stage, "cues", True, problems, f"{where}.stage"),
        show_elapsed=_bool(stage, "show_elapsed", False, problems, f"{where}.stage"),
        camera_role=role, framing=_choice(cam, "framing", "dynamic", FRAMINGS, problems, f"{where}.camera"),
        fade_s=_num(trans, "fade_s", 0.0, 0.0, 3.0, problems, f"{where}.transition"),
        default_audience=_choice(spec, "default_audience", "public", AUDIENCES, problems, where),
        source=source)


@dataclass
class Catalog:
    profiles: Dict[str, Profile]
    default: str = DEFAULT_PROFILE
    problems: List[str] = field(default_factory=list)
    camera_roles: Dict[str, int] = field(default_factory=dict)
    fingerprint: str = ""

    def get(self, pid: Optional[str]) -> Optional[Profile]:
        return self.profiles.get(str(pid or ""))

    def require(self, pid: str) -> Profile:
        p = self.get(pid)
        if p is None:
            raise ProfileError(f"there is no profile {pid!r}; profiles: {', '.join(self.ids())}")
        return p

    def ids(self) -> List[str]:
        return sorted(self.profiles, key=lambda i: (i != self.default, i))

    def camera_preset(self, role: str, stage_preset: int) -> Tuple[int, str]:
        """The preset for a role: the owner-verified mapping, or the stage preset (with why)."""
        if role in ("", "stage"):
            return stage_preset, "stage"
        if role in self.camera_roles:
            return self.camera_roles[role], role
        return stage_preset, f"role {role!r} has no verified preset (camera_preset_roles): stage used"


def _camera_roles(cfg: Mapping[str, Any], problems: List[str]) -> Dict[str, int]:
    """config.json ``camera_preset_roles``: role -> preset, set by the owner after the read-only preset probe
    (runbook A3). A role may never use the standby, legacy-standby or candidate preset."""
    raw = cfg.get("camera_preset_roles")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        problems.append("camera_preset_roles is not an object: no roles")
        return {}
    reserved = {}
    for key, default in (("privacy_preset_id", 17), ("standby_candidate_preset_id", 18)):
        try:
            reserved[int(cfg.get(key, default))] = key
        except (TypeError, ValueError):
            pass
    out: Dict[str, int] = {}
    for role, v in raw.items():
        if not FIELD_NAME.match(str(role)) or role == "stage":
            problems.append(f"camera_preset_roles.{role}: not a role name (stage is always stage_resting_preset_id)")
            continue
        try:
            n = int(v)
        except (TypeError, ValueError):
            problems.append(f"camera_preset_roles.{role}: {v!r} is not a preset number")
            continue
        if not 1 <= n <= 64:
            problems.append(f"camera_preset_roles.{role}: preset {n} is outside 1..64")
            continue
        if n in reserved:
            problems.append(f"camera_preset_roles.{role}: preset {n} is the {reserved[n]}; a stage role never uses it")
            continue
        out[str(role)] = n
    return out


def load_catalog(cfg: Optional[Mapping[str, Any]]) -> Catalog:
    """Built-in profiles, then config.json ``programming.profiles``: an entry with a built-in id changes only what
    it names; a new id needs ``"extends": "<profile>"`` (or a complete definition). Problems are reported, never
    fatal: a broken profile is left out, the default always exists."""
    cfg = cfg or {}
    raw = cfg.get("programming") if isinstance(cfg.get("programming"), Mapping) else {}
    over = raw.get("profiles") if isinstance(raw.get("profiles"), Mapping) else {}
    problems: List[str] = []
    resolved: Dict[str, Dict[str, Any]] = {pid: copy.deepcopy(s) for pid, s in BUILTIN_PROFILES.items()}
    sources = {pid: "built-in" for pid in resolved}
    pending: Dict[str, Mapping[str, Any]] = {}
    for pid, spec in over.items():
        if not isinstance(spec, Mapping) or not PROFILE_ID.match(str(pid)):
            problems.append(f"programming.profiles.{pid}: needs an id of 2-32 lower-case letters, digits and _ "
                            "and an object: not loaded")
            continue
        if pid in BUILTIN_PROFILES:
            if "extends" in spec:
                problems.append(f"programming.profiles.{pid}: a built-in profile cannot extend another: "
                                "\"extends\" ignored")
            resolved[pid] = _merge(resolved[pid], {k: v for k, v in spec.items() if k != "extends"})
            sources[pid] = "built-in + config"
        else:
            pending[pid] = spec
    for _ in range(len(pending) + 1):
        moved = False
        for pid, spec in list(pending.items()):
            base_id = spec.get("extends")
            if base_id is not None and base_id not in resolved:
                continue
            base = copy.deepcopy(resolved[base_id]) if base_id is not None else {}
            resolved[pid] = _merge(base, {k: v for k, v in spec.items() if k != "extends"})
            sources[pid] = "config" + (f" (extends {base_id})" if base_id else "")
            del pending[pid]
            moved = True
        if not moved:
            break
    for pid, spec in pending.items():
        problems.append(f"programming.profiles.{pid}: extends {spec.get('extends')!r}, which does not exist: not loaded")
    profiles: Dict[str, Profile] = {}
    for pid, spec in resolved.items():
        try:
            profiles[pid] = _build(pid, spec, sources[pid], problems)
        except ProfileError as exc:
            problems.append(f"programming.profiles.{pid}: {exc}: not loaded")
    default = str(raw.get("default", DEFAULT_PROFILE))
    if default != DEFAULT_PROFILE:
        problems.append(f"programming.default {default!r}: the nightly show stays stand-up; set a program with "
                        "\"profile begin\" instead")
        default = DEFAULT_PROFILE
    fp = hashlib.sha256(json.dumps(resolved, sort_keys=True, default=str).encode()).hexdigest()[:12]
    return Catalog(profiles, default, problems, _camera_roles(cfg, problems), fp)


# --------------------------------------------------------------------------- metadata
def _clean_private(v: str, max_len: int) -> str:
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", v).replace("\r", "")
    if len(text) > max_len:
        raise ProfileError(f"at most {max_len} characters")
    return text.strip()


def _parse_date(text: str, today: date) -> str:
    try:
        d = date.fromisoformat(text.strip())
    except ValueError:
        raise ProfileError(f"{text!r} is not a date (YYYY-MM-DD)")
    if d > today + timedelta(days=1):
        raise ProfileError(f"{d.isoformat()} is in the future")
    return d.isoformat()


def _parse_url(text: str) -> str:
    u = urlparse(text.strip())
    if u.scheme not in ("http", "https") or not u.hostname or len(text) > 400 or any(c.isspace() for c in text.strip()):
        raise ProfileError(f"{text!r} is not a web address (https://...)")
    return text.strip()


def validate_value(profile: Profile, name: str, value: Any, link_domains: Sequence[str] = (),
                   today: Optional[date] = None) -> str:
    """The cleaned value to store, or '' to clear the field. Raises ProfileError with a reason."""
    f = profile.field(name)
    if f is None:
        raise ProfileError(f"{profile.label} has no field {name!r}; its fields: {', '.join(x.name for x in profile.fields)}")
    v = "" if value is None else str(value)
    if not v.strip():
        return ""
    today = today or date.today()
    try:
        if f.kind == "choice":
            v = v.strip().lower().replace(" ", "_").replace("-", "_")
            if v not in f.choices:
                raise ProfileError(f"choose one of {', '.join(f.choices)}")
            return v
        if f.kind == "date":
            return _parse_date(v, today)
        if f.kind == "url":
            return _parse_url(v)
        if f.kind == "minutes":
            try:
                n = float(v)
            except ValueError:
                raise ProfileError("a number of minutes")
            if not 1 <= n <= 240:
                raise ProfileError("between 1 and 240 minutes")
            return f"{n:g}"
        if f.public:
            try:
                return box2_presentation.safe_text(v, f.max_len, link_domains=link_domains)
            except ValueError as exc:
                raise ProfileError(str(exc))
        return _clean_private(v, f.max_len)
    except ProfileError as exc:
        raise ProfileError(f"{f.label}: {exc}")


def validate_news(item: Mapping[str, Any], today: Optional[date] = None) -> Dict[str, Any]:
    """One news item, as typed. Reported items carry their source and the date the source published them;
    commentary and unverified claims are labelled as such on air. Nothing is looked up."""
    today = today or date.today()
    kind = str(item.get("kind", "")).strip().lower()
    if kind not in NEWS_KINDS:
        raise ProfileError(f"news kind must be one of {', '.join(NEWS_KINDS)}")
    try:
        headline = box2_presentation.safe_text(item.get("headline", ""), 110, link_domains=())
    except ValueError as exc:
        raise ProfileError(f"headline: {exc} (no links in a headline)")
    source = ""
    if str(item.get("source", "") or "").strip():
        try:
            source = box2_presentation.safe_text(item.get("source"), 40, link_domains=())
        except ValueError as exc:
            raise ProfileError(f"source: {exc}")
    published = _parse_date(str(item["date"]), today) if str(item.get("date", "") or "").strip() else ""
    url = _parse_url(str(item["url"])) if str(item.get("url", "") or "").strip() else ""
    if kind == "reported" and (not source or not published):
        raise ProfileError("a reported item needs its source and the date the source published it "
                           "(otherwise mark it commentary or unverified)")
    return {"headline": headline, "kind": kind, "source": source, "date": published, "url": url}


def news_line(item: Mapping[str, Any], link_domains: Sequence[str] = ()) -> str:
    kind = item.get("kind")
    if kind == "reported":
        d = date.fromisoformat(item["date"])
        text = f"REPORTED BY {item['source']}, {d:%b} {d.day}: {item['headline']}"
        host = (urlparse(item.get("url") or "").hostname or "").lower()
        allowed = {x.lower() for x in link_domains}
        if host and any(host == a or host.endswith("." + a) for a in allowed):
            text += f" ({host})"
        return _fit(text, 140)
    label = "COMMENTARY" if kind == "commentary" else "UNVERIFIED"
    return _fit(f"{label}: {item['headline']}", 140)


# --------------------------------------------------------------------------- rendering
def _ascii_line(text: Any) -> str:
    """The broadcast fonts' character set, one line (as box2_presentation.safe_text, without its checks)."""
    s = "".join(box2_presentation._QUOTES.get(ch, ch) for ch in str(text))
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _fit(text: str, max_len: int) -> str:
    s = _ascii_line(text)
    return s if len(s) <= max_len else s[:max_len - 3].rstrip() + "..."


def render_template(t: Template, values: Mapping[str, str], max_len: int = 140) -> str:
    for alt in t:
        names = PLACEHOLDER.findall(alt)
        if all(str(values.get(n, "") or "").strip() for n in names):
            return _fit(PLACEHOLDER.sub(lambda m: str(values[m.group(1)]).strip(), alt), max_len)
    return ""


def public_values(profile: Profile, metadata: Mapping[str, Any],
                  link_domains: Sequence[str] = ()) -> Dict[str, str]:
    """Only the profile's public fields, re-checked as they are read: a private field can never reach a template,
    and a hand-edited program file cannot put unchecked text on air."""
    out: Dict[str, str] = {}
    for f in profile.fields:
        v = str(metadata.get(f.name, "") or "")
        if not f.public or not v.strip():
            continue
        try:
            out[f.name] = validate_value(profile, f.name, v, link_domains)
        except ProfileError:
            continue
    return out


def lower_lines(profile: Profile, metadata: Mapping[str, Any], link_domains: Sequence[str] = ()) -> List[str]:
    vals = public_values(profile, metadata, link_domains)
    out = []
    for line in profile.lower_third:
        parts = [render_template(p, vals, LOWER_LINE_MAX) for p in line]
        text = SEP.join(p for p in parts if p)
        if text:
            out.append(_fit(text, LOWER_LINE_MAX))
    return out or [profile.label.upper()]


def ticker_lines(profile: Profile, metadata: Mapping[str, Any], news: Sequence[Mapping[str, Any]] = (),
                 link_domains: Sequence[str] = ()) -> List[str]:
    vals = public_values(profile, metadata, link_domains)
    out = [render_template(t, vals) for t in profile.ticker]
    out = [x for x in out if x]
    if profile.news:
        out.extend(news_line(n, link_domains) for n in list(news)[:MAX_NEWS])
    return list(dict.fromkeys(out))


@dataclass
class ProgramView:
    """What the presentation shows for a live public program (only public fields)."""
    profile_id: str
    label: str
    badge: str
    lower_lines: List[str]
    ticker: List[str]
    ticker_include: FrozenSet[str]
    palette: Optional[Dict[str, Tuple[int, int, int]]]
    show_elapsed: bool = False
    elapsed_s: Optional[float] = None
    target_s: Optional[float] = None
    captions: Dict[str, Any] = field(default_factory=dict)
    music_live: str = "standard"
    ads: bool = True
    stage_cues: bool = True
    framing: str = "dynamic"
    camera_role: str = "stage"
    fade: float = 1.0
    program_id: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {"profile": self.profile_id, "label": self.label, "music": self.music_live, "ads": self.ads,
                "stage_cues": self.stage_cues, "framing": self.framing, "camera_role": self.camera_role,
                "captions": dict(self.captions)}


def program_messages(store: Any, now: float, view: Optional["ProgramView"]) -> List[str]:
    """The owner messages a live program's ticker runs: none unless the profile includes owner messages; a
    profile with ``scoped_messages`` only (spoken word) gets just the messages written for it."""
    if view is None:
        return store.active(now, box2_presentation.LIVE)
    include = view.ticker_include
    if "owner_messages" not in include and "scoped_messages" not in include:
        return []
    return store.active(now, box2_presentation.LIVE, profile=view.profile_id,
                        scoped_only="owner_messages" not in include)


def view_for(profile: Profile, metadata: Mapping[str, Any], news: Sequence[Mapping[str, Any]], began_epoch: float,
             now: float, link_domains: Sequence[str] = (), program_id: str = "") -> ProgramView:
    target = None
    try:
        if metadata.get("target_minutes"):
            target = float(metadata["target_minutes"]) * 60.0
    except (TypeError, ValueError):
        target = None
    since = max(0.0, now - float(began_epoch))
    caps: Dict[str, Any] = {"enabled": profile.captions_enabled, "font_scale": profile.caption_font_scale}
    if profile.caption_fade_s is not None:
        caps["fade_after_silence_s"] = profile.caption_fade_s
    return ProgramView(
        profile_id=profile.id, label=profile.label, badge=profile.badge,
        lower_lines=lower_lines(profile, metadata, link_domains), ticker=ticker_lines(profile, metadata, news, link_domains),
        ticker_include=profile.ticker_include, palette=profile.palette, show_elapsed=profile.show_elapsed,
        elapsed_s=since if profile.show_elapsed else None, target_s=target if profile.show_elapsed else None,
        captions=caps, music_live=profile.music_live, ads=profile.ads, stage_cues=profile.stage_cues,
        framing=profile.framing, camera_role=profile.camera_role,
        fade=1.0 if profile.fade_s <= 0 else min(1.0, since / profile.fade_s), program_id=program_id)


NEUTRAL_VIEW_LABEL = "Program"


def public_view(catalog: Catalog, live: Optional[Mapping[str, Any]], now: float,
                link_domains: Sequence[str] = ()) -> Optional[ProgramView]:
    """The live *public* program as the presentation shows it, or None (stand-up: the existing presentation).

    The caller shows it only in a public mode. A live program whose profile is no longer in the catalog (the
    configuration changed under it) is shown neutrally: no metadata, no music, no cues, rather than as comedy."""
    if not live or live.get("audience") != "public":
        return None
    p = catalog.get(live.get("profile"))
    if p is not None and p.legacy:
        return None
    if p is None or not p.available:
        return ProgramView(str(live.get("profile") or "?"), NEUTRAL_VIEW_LABEL, "LIVE", [], [], frozenset(),
                           hex_palette(NEUTRAL_PALETTE), music_live="silence", ads=False, stage_cues=False,
                           framing="still", program_id=str(live.get("id") or ""))
    return view_for(p, live.get("metadata") or {}, live.get("news") or [], float(live.get("began_epoch") or now),
                    now, link_domains, str(live.get("id") or ""))


def hex_palette(colors: Mapping[str, str]) -> Dict[str, Tuple[int, int, int]]:
    return {k: hex_to_bgr(v) for k, v in colors.items()}


# --------------------------------------------------------------------------- the program file
def _write_private(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(value, indent=1, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class ProgramStore:
    """program.json (mode 600): ``{"draft": ..., "live": ..., "ended": [...]}``. The draft is never on air.
    ``ended`` keeps the last few programs without their metadata (the session record keeps that)."""

    def __init__(self, home: os.PathLike):
        self.home = Path(home)
        self.path = self.home / "program.json"
        self._cache: Tuple[Optional[float], Dict[str, Any]] = (None, {})

    def load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        out = {"draft": data.get("draft") if isinstance(data.get("draft"), dict) else None,
               "live": data.get("live") if isinstance(data.get("live"), dict) else None,
               "ended": [e for e in (data.get("ended") or []) if isinstance(e, dict)][-10:]}
        return out

    def load_cached(self) -> Dict[str, Any]:
        """For the stream service's 2 Hz presentation: re-read only when the file changed."""
        try:
            m = self.path.stat().st_mtime_ns
        except OSError:
            m = None
        if m is None:
            self._cache = (None, self.load())
        elif self._cache[0] != m:
            self._cache = (m, self.load())
        return self._cache[1]

    @contextmanager
    def locked(self) -> Iterator[Dict[str, Any]]:
        self.home.mkdir(parents=True, exist_ok=True)
        with open(self.home / ".program.lock", "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                data = self.load()
                yield data
                _write_private(self.path, data)
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _program_id(now: float) -> str:
    return "pg-" + datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def select(store: ProgramStore, catalog: Catalog, pid: str, by: str, now: Optional[float] = None) -> Dict[str, Any]:
    """Make ``pid`` the draft. Values for fields the new profile also has are kept; the rest are dropped."""
    now = time.time() if now is None else now
    p = catalog.require(pid)
    if not p.available:
        raise ProfileError(f"{p.label} is not available yet: {p.unavailable_reason}")
    with store.locked() as data:
        old = data.get("draft") or {}
        meta = {k: v for k, v in (old.get("metadata") or {}).items() if p.field(k) is not None}
        news = list(old.get("news") or []) if p.news else []
        data["draft"] = {"profile": p.id, "metadata": meta, "news": news, "updated_epoch": now, "by": by[:80],
                         "rev": int(old.get("rev") or 0) + 1}
        return copy.deepcopy(data["draft"])


def _draft_profile(data: Mapping[str, Any], catalog: Catalog) -> Tuple[Dict[str, Any], Profile]:
    d = data.get("draft")
    if not d:
        raise ProfileError("no profile is selected: choose one first (profile select)")
    p = catalog.get(d.get("profile"))
    if p is None:
        raise ProfileError(f"the selected profile {d.get('profile')!r} is no longer in the catalog: select again")
    return d, p


def set_fields(store: ProgramStore, catalog: Catalog, updates: Mapping[str, Any], by: str,
               link_domains: Sequence[str] = (), now: Optional[float] = None,
               today: Optional[date] = None) -> Dict[str, Any]:
    """Set (or, with an empty value, clear) draft fields. All are checked before any is stored."""
    now = time.time() if now is None else now
    with store.locked() as data:
        d, p = _draft_profile(data, catalog)
        clean = {k: validate_value(p, k, v, link_domains, today) for k, v in updates.items()}
        meta = dict(d.get("metadata") or {})
        for k, v in clean.items():
            if v:
                meta[k] = v
            else:
                meta.pop(k, None)
        d.update(metadata=meta, updated_epoch=now, by=by[:80], rev=int(d.get("rev") or 0) + 1)
        return copy.deepcopy(d)


def add_news(store: ProgramStore, catalog: Catalog, item: Mapping[str, Any], by: str, now: Optional[float] = None,
             today: Optional[date] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    with store.locked() as data:
        d, p = _draft_profile(data, catalog)
        if not p.news:
            raise ProfileError(f"{p.label} has no news items; select the news profile")
        news = list(d.get("news") or [])
        if len(news) >= MAX_NEWS:
            raise ProfileError(f"at most {MAX_NEWS} news items; remove one first")
        clean = validate_news(item, today)
        clean.update(entered_epoch=now, entered_by=by[:80])
        news.append(clean)
        d.update(news=news, updated_epoch=now, by=by[:80], rev=int(d.get("rev") or 0) + 1)
        return copy.deepcopy(d)


def remove_news(store: ProgramStore, catalog: Catalog, number: int, by: str, now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    with store.locked() as data:
        d, _ = _draft_profile(data, catalog)
        news = list(d.get("news") or [])
        if not 1 <= int(number) <= len(news):
            raise ProfileError(f"there is no news item {number}")
        news.pop(int(number) - 1)
        d.update(news=news, updated_epoch=now, by=by[:80], rev=int(d.get("rev") or 0) + 1)
        return copy.deepcopy(d)


def clear_draft(store: ProgramStore) -> bool:
    with store.locked() as data:
        had = data.get("draft") is not None
        data["draft"] = None
        return had


def readiness(profile: Profile, draft: Mapping[str, Any], audience: str) -> List[str]:
    """Why this draft cannot begin for ``audience`` (empty: it can). Private practice needs nothing but an
    available profile; a public program needs its required fields and, for readings, verified rights."""
    problems: List[str] = []
    if not profile.available:
        problems.append(f"{profile.label} is not available yet: {profile.unavailable_reason}")
    if audience not in AUDIENCES:
        problems.append(f"audience must be one of {', '.join(AUDIENCES)}")
        return problems
    if audience == "private":
        return problems
    meta = draft.get("metadata") or {}
    for name in profile.required_public:
        if not str(meta.get(name, "") or "").strip():
            f = profile.field(name)
            problems.append(f"{f.label if f else name} is needed before going public")
    if profile.rights_required and meta.get("rights") not in RIGHTS_VERIFIED:
        problems.append("the rights for a public reading are not verified: set rights to public_domain, own_work, "
                        "permission_on_file or licensed_for_streaming once you have checked them (private practice "
                        "needs nothing)")
    return problems


def snapshot(profile: Profile, draft: Mapping[str, Any], catalog: Catalog) -> Dict[str, Any]:
    """What a session records about its program: every field marked public or private, the news items with
    their labels, who entered them, and that BOX2 verified none of it."""
    meta = draft.get("metadata") or {}
    return {
        "profile": profile.id, "label": profile.label, "category": profile.category,
        "catalog": catalog.fingerprint,
        "metadata": {k: {"value": v, "public": bool(profile.field(k) and profile.field(k).public)}
                     for k, v in sorted(meta.items())},
        "news": [dict(n) for n in draft.get("news") or []],
        "entered_by": draft.get("by", ""), "entered_utc": _utc(draft.get("updated_epoch")),
        "metadata_note": METADATA_NOTE,
    }


def _utc(epoch: Any) -> Optional[str]:
    try:
        return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat()
    except (TypeError, ValueError):
        return None


def session_title(profile: Profile, draft: Mapping[str, Any]) -> str:
    """A private session title from the draft ("Scripture reading: John 3:16-21 - KJV")."""
    meta = draft.get("metadata") or {}
    lines = [ln for ln in lower_lines(profile, meta) if ln != profile.label.upper()]
    detail = (lines[-1] if lines else "") or str(meta.get("title") or meta.get("topic") or "")
    return (f"{profile.label}: {detail}" if detail else profile.label)[:200]


def begin(store: ProgramStore, catalog: Catalog, audience: str, by: str, now: Optional[float] = None,
          session_id: str = "", origin: str = "") -> Dict[str, Any]:
    """Make the draft live. The caller has already checked the authority grants and changed the mode."""
    now = time.time() if now is None else now
    with store.locked() as data:
        d, p = _draft_profile(data, catalog)
        problems = readiness(p, d, audience)
        if problems:
            raise ProfileError("Not ready: " + "; ".join(problems) + ".")
        if data.get("live"):
            lv = data["live"]
            raise ProfileError(f"a program is already live ({lv.get('label')}, {lv.get('audience')}); end it first")
        live = {"id": _program_id(now), "profile": p.id, "label": p.label, "audience": audience,
                "metadata": copy.deepcopy(d.get("metadata") or {}), "news": copy.deepcopy(d.get("news") or []),
                "began_epoch": now, "by": by[:80], "origin": origin[:40], "session_id": session_id,
                "catalog": catalog.fingerprint}
        data["live"] = live
        return copy.deepcopy(live)


def attach_session(store: ProgramStore, program_id: str, session_id: str) -> None:
    with store.locked() as data:
        lv = data.get("live")
        if lv and lv.get("id") == program_id:
            lv["session_id"] = session_id


def end(store: ProgramStore, reason: str, now: Optional[float] = None, audience: Optional[str] = None,
        program_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """End the live program (only if it matches ``audience`` / ``program_id`` when given). Its metadata leaves the
    program file; what ended, when and why is kept without it. Returns the ended program or None."""
    now = time.time() if now is None else now
    with store.locked() as data:
        lv = data.get("live")
        if not lv or (audience and lv.get("audience") != audience) or (program_id and lv.get("id") != program_id):
            return None
        data["live"] = None
        ended = data.get("ended") or []
        ended.append({"id": lv.get("id"), "profile": lv.get("profile"), "audience": lv.get("audience"),
                      "began_epoch": lv.get("began_epoch"), "ended_epoch": now, "reason": str(reason)[:120],
                      "session_id": lv.get("session_id", "")})
        data["ended"] = ended[-10:]
        return lv


def summary(catalog: Catalog, data: Mapping[str, Any], audience_for: str = "owner") -> Dict[str, Any]:
    """Status for the console (``owner``: draft and live, with metadata) or the website (``public``: the live
    public program's profile only, never a draft, private practice or any metadata)."""
    lv = data.get("live")
    if audience_for == "public":
        if lv and lv.get("audience") == "public":
            p = catalog.get(lv.get("profile"))
            return {"profile": lv.get("profile"), "label": p.label if p else NEUTRAL_VIEW_LABEL}
        return {}
    d = data.get("draft")
    out: Dict[str, Any] = {"draft": None, "live": None}
    if d:
        p = catalog.get(d.get("profile"))
        out["draft"] = {"profile": d.get("profile"), "label": p.label if p else d.get("profile"),
                        "metadata": dict(d.get("metadata") or {}), "news": list(d.get("news") or []),
                        "ready_private": not (readiness(p, d, "private") if p else ["missing"]),
                        "ready_public": not (readiness(p, d, "public") if p else ["missing"]),
                        "problems_public": readiness(p, d, "public") if p else ["profile missing from the catalog"]}
    if lv:
        out["live"] = {k: lv.get(k) for k in ("id", "profile", "label", "audience", "began_epoch", "session_id", "by")}
    return out


# --------------------------------------------------------------------------- the stream service's side
CLEAR_GRACE_S = 10.0
_PUBLIC_MODES = frozenset(box2_presentation.box2_authority.PUBLIC_MODES)
_PRIVATE_REHEARSAL = box2_presentation.box2_authority.OperatingMode.PRIVATE_REHEARSAL


class ProgramRuntime:
    """What the stream service shows of the program file, and the backstop that ends a program the room no
    longer supports (the command layer ends it first; this covers a timed rehearsal or the nightly schedule
    ending on its own, and a service restart).

    ``tick(mode)`` returns the live public program's view only in a public mode, else None. A public program
    ends when the room leaves the public stage (at once if it began before the change; otherwise after
    ``CLEAR_GRACE_S``, so a program whose mode change the service has not seen yet is never cut); private
    practice ends ``CLEAR_GRACE_S`` after the private rehearsal is gone."""

    def __init__(self, home: os.PathLike, config_path: Optional[os.PathLike] = None,
                 on_end: Optional[Callable[[Dict[str, Any], str], None]] = None,
                 clock: Callable[[], float] = time.time, grace_s: float = CLEAR_GRACE_S):
        self.store = ProgramStore(home)
        self.config_path = Path(config_path) if config_path else Path(home) / "config.json"
        self.on_end = on_end
        self.clock = clock
        self.grace_s = grace_s
        self._cfg_key: Any = object()
        self._catalog: Optional[Catalog] = None
        self._link_domains: Tuple[str, ...] = ()
        self._prev_public: Optional[bool] = None
        self._left_public: Optional[float] = None
        self._left_private: Optional[float] = None
        self.view: Optional[ProgramView] = None

    def catalog(self) -> Catalog:
        try:
            st = self.config_path.stat()
            key: Any = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if key != self._cfg_key or self._catalog is None:
            try:
                cfg = json.loads(self.config_path.read_text()) if key else {}
            except (OSError, ValueError):
                cfg = {}
            cfg = cfg if isinstance(cfg, dict) else {}
            self._catalog = load_catalog(cfg)
            pres = cfg.get("presentation") if isinstance(cfg.get("presentation"), dict) else {}
            self._link_domains = tuple(pres.get("link_domains") or box2_presentation.DEFAULT_LINK_DOMAINS)
            self._cfg_key = key
        return self._catalog

    def tick(self, mode: Any, now: Optional[float] = None) -> Optional[ProgramView]:
        now = self.clock() if now is None else now
        public = mode in _PUBLIC_MODES
        private = mode == _PRIVATE_REHEARSAL
        if public:
            self._left_public = None
        elif self._left_public is None:
            self._left_public = now
        if private:
            self._left_private = None
        elif self._left_private is None:
            self._left_private = now
        just_left = self._prev_public is True and not public
        self._prev_public = public
        catalog = self.catalog()
        try:
            live = self.store.load_cached().get("live")
        except Exception:
            live = None
        if live:
            began = float(live.get("began_epoch") or 0.0)
            settled = now - began >= self.grace_s
            reason = ""
            if live.get("audience") == "public" and not public:
                if (just_left and began < now) or (settled and now - (self._left_public or now) >= self.grace_s):
                    reason = "the room left the public stage"
            elif live.get("audience") == "private" and not private:
                if settled and now - (self._left_private or now) >= self.grace_s:
                    reason = "the private rehearsal ended"
            if reason:
                ended = end(self.store, reason, now=now, program_id=live.get("id"))
                if ended and self.on_end:
                    try:
                        self.on_end(ended, reason)
                    except Exception:
                        pass
                live = None
        self.view = public_view(catalog, live, now, self._link_domains) if (live and public) else None
        return self.view

    def audio_policy(self) -> Optional[Dict[str, Any]]:
        v = self.view
        return {"music": v.music_live, "ads": v.ads} if v is not None else None

    def camera_preset(self, stage_preset: int) -> Tuple[int, str]:
        """The stage preset, or the live program's camera role preset where the owner verified one
        (config.json camera_preset_roles, after the read-only preset probe)."""
        v = self.view
        if v is None or self._catalog is None:
            return stage_preset, "stage"
        return self._catalog.camera_preset(v.camera_role or "stage", stage_preset)
