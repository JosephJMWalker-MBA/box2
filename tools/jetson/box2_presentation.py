"""BOX2 mode-aware broadcast presentation (Issue #11 V4).

One pure planner decides what the header badge, ticker, countdown and lower third say, from the operating mode
(the authority kernel), the stage manager's snapshot (V5: who checked in, the set timer) and the owner's
messages. The overlays draw what the plan says; they no longer decide on their own.

Phases:

* ``house``: STANDBY, PRIVATE, PRIVATE_REHEARSAL and OFF look exactly alike on air. The countdown runs to the
  next real show, and owner messages for ``house`` run in the ticker. Nothing says "on stage", "private",
  "rehearsal" or a performer's name, so the broadcast never reveals that the room is in private use.
* ``live``: a public mode with a checked-in performer's set running. The lower third shows their approved
  display name (only if they opted in; otherwise "ON STAGE") with the elapsed time and, if the owner
  chooses, the allotted time.
* ``between``: a public mode with nobody on stage: "BETWEEN SETS", the next performer if they opted in, promos.

Seasonal themes retire on their own (built-in windows, or ``seasonal_theme_until`` in ticker.json), and the
jokes and greeting of a retired theme leave with it. Owner messages have a validity window, an order and the
phases they run in; their text is made safe for the broadcast fonts and may link only to allowed domains.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import box2_authority
except ImportError:  # pragma: no cover
    from tools.jetson import box2_authority  # type: ignore

M = box2_authority.OperatingMode
HOUSE, LIVE, BETWEEN = "house", "live", "between"
PHASES = (HOUSE, LIVE, BETWEEN)
MAX_MESSAGE = 140
DEFAULT_LINK_DOMAINS = ("box2.yurrmom.com", "yurrmom.com", "twitch.tv")
# legacy ticker.json messages that claim something is happening on stage; only the stage manager may say that
LIVE_CLAIM = re.compile(r"^\s*(now on stage|on stage now|up next|live now|now live)\b", re.I)
THEME_WORDS = {"black_friday": ("black friday", "doorbuster", "cyber monday"),
               "thanksgiving": ("thanksgiving", "turkey", "harvest", "gobble")}


# --------------------------------------------------------------------------- safe text
_QUOTES = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
           "…": "...", " ": " ", "•": "*"}
_URL = re.compile(r"(?i)\b(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?:/[^\s]*)?")


def safe_text(text: Any, max_len: int = MAX_MESSAGE, link_domains: Sequence[str] = DEFAULT_LINK_DOMAINS) -> str:
    """Broadcast-safe text: printable ASCII (the ticker's fonts), one line, length-limited, and links only to
    allowed domains. Raises ValueError with a reason the owner can act on."""
    s = "".join(_QUOTES.get(ch, ch) for ch in str(text))
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        raise ValueError("the text is empty (after removing characters the broadcast fonts cannot show)")
    if len(s) > max_len:
        raise ValueError(f"the text is {len(s)} characters; at most {max_len}")
    allowed = {d.lower() for d in link_domains}
    for m in _URL.finditer(s):
        host = m.group(1).lower()
        if not any(host == d or host.endswith("." + d) for d in allowed):
            raise ValueError(f"links may only point to {', '.join(sorted(allowed))} ({host} is not allowed)")
    return s


def display_name(text: Any, max_len: int = 40) -> str:
    """A performer's approved display name for the lower third ('' if nothing printable is left)."""
    try:
        return safe_text(text, max_len, link_domains=())
    except ValueError:
        return ""


# --------------------------------------------------------------------------- themes
def thanksgiving(year: int) -> date:
    d = date(year, 11, 1)
    return d + timedelta(days=(3 - d.weekday()) % 7 + 21)


def theme_window(theme: str, year: int) -> Optional[Tuple[date, date]]:
    tg = thanksgiving(year)
    if theme == "thanksgiving":
        return date(year, 11, 1), tg + timedelta(days=3)
    if theme == "black_friday":
        return tg - timedelta(days=7), tg + timedelta(days=4)  # through Cyber Monday
    return None


def normalize_theme(raw: Any) -> str:
    t = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    return {"blackfriday": "black_friday", "bf": "black_friday", "tg": "thanksgiving", "none": "classic",
            "default": "classic", "standard": "classic", "": "classic"}.get(t, t)


def effective_theme(ticker: Dict[str, Any], today: date) -> Tuple[str, str]:
    """(theme to show, note). A theme past its window or its ``seasonal_theme_until`` retires to classic."""
    theme = normalize_theme(ticker.get("seasonal_theme", "classic"))
    if theme == "classic":
        return "classic", ""
    until = ticker.get("seasonal_theme_until")
    if until:
        try:
            end = date.fromisoformat(str(until))
        except ValueError:
            return "classic", f"seasonal_theme_until {until!r} is not a date: theme {theme} not shown"
        return (theme, "") if today <= end else ("classic", f"theme {theme} retired after {end.isoformat()}")
    win = theme_window(theme, today.year)
    if win is None:
        return theme, ""
    if win[0] <= today <= win[1]:
        return theme, ""
    return "classic", f"theme {theme} is outside its window ({win[0]:%b %d}-{win[1]:%b %d}); retired"


# --------------------------------------------------------------------------- owner messages
class MessageStore:
    """messages.json (mode 600): the owner's ticker messages with order, phases and validity windows."""

    def __init__(self, path: os.PathLike, link_domains: Sequence[str] = DEFAULT_LINK_DOMAINS):
        self.path = Path(path)
        self.link_domains = tuple(link_domains)

    def load(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text())
            rows = data.get("messages") if isinstance(data, dict) else None
            return [r for r in (rows or []) if isinstance(r, dict) and r.get("id")]
        except (OSError, ValueError):
            return []

    def _save(self, rows: List[Dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps({"messages": rows}, indent=1) + "\n")
        os.replace(tmp, self.path)

    def add(self, text: str, phases: Sequence[str] = (HOUSE, LIVE, BETWEEN), start: Optional[float] = None,
            end: Optional[float] = None, order: Optional[int] = None, created_by: str = "owner",
            now: Optional[float] = None, profiles: Sequence[str] = (), segments: Sequence[str] = ()
            ) -> Dict[str, Any]:
        now = time.time() if now is None else now
        clean = safe_text(text, link_domains=self.link_domains)
        phases = tuple(dict.fromkeys(phases))
        bad = [p for p in phases if p not in PHASES]
        if bad or not phases:
            raise ValueError(f"phases are {', '.join(PHASES)} (house is standby and private alike)")
        if end is not None and end <= (start if start is not None else now):
            raise ValueError("the message would end before it starts")
        rows = self.load()
        mid = 1 + max([int(r["id"]) for r in rows if str(r.get("id", "")).isdigit()] or [0])
        row = {"id": str(mid), "text": clean, "phases": list(phases), "start_epoch": start, "end_epoch": end,
               "order": int(order) if order is not None else 10 * mid, "created_by": created_by,
               "created_epoch": now}
        if profiles:  # programming profiles: shown only while one of these programs is live (stand-up: "standup")
            row["profiles"] = [str(x) for x in dict.fromkeys(profiles)][:8]
        if segments:  # house segments (box2_layouts): shown only while one of them is on air in house programming
            row["segments"] = [str(x) for x in dict.fromkeys(segments)][:8]
        rows.append(row)
        self._save(rows)
        return row

    def remove(self, mid: str) -> bool:
        rows = self.load()
        keep = [r for r in rows if str(r["id"]) != str(mid)]
        if len(keep) == len(rows):
            return False
        self._save(keep)
        return True

    def active(self, now: float, phase: str, profile: Optional[str] = None, scoped_only: bool = False,
               segment: Optional[str] = None) -> List[str]:
        """Messages for ``phase``. A message scoped to profiles runs only while one of them is the program
        (``profile`` None is the stand-up show); ``scoped_only`` leaves out unscoped messages (spoken-word
        programs show only what the owner wrote for them). A message scoped to house segments runs only in
        house programming while one of them is on air (``segment``; None: layouts off, never shown)."""
        out = []
        current = profile or "standup"
        for r in sorted(self.load(), key=lambda r: (int(r.get("order", 0) or 0), str(r["id"]))):
            if phase not in (r.get("phases") or ()):
                continue
            segs = r.get("segments")
            if segs and (phase != HOUSE or segment not in segs):
                continue
            scope = r.get("profiles")
            if scope:
                if current not in scope:
                    continue
            elif scoped_only:
                continue
            if r.get("start_epoch") is not None and now < float(r["start_epoch"]):
                continue
            if r.get("end_epoch") is not None and now >= float(r["end_epoch"]):
                continue
            try:  # stored text is re-checked: a hand-edited file cannot bypass the rules
                out.append(safe_text(r.get("text", ""), link_domains=self.link_domains))
            except ValueError:
                continue
        return out


# --------------------------------------------------------------------------- the plan
@dataclass
class StageView:
    """What the stage manager (V5) tells the presentation. Only opted-in, approved display data."""
    state: str = "idle"                     # idle | between | performing | wrapup
    performer: str = ""                     # approved display name of the checked-in performer on stage
    elapsed_s: Optional[float] = None
    allotted_s: Optional[float] = None
    next_performer: str = ""                # approved display name, only if they opted in
    promos: List[str] = field(default_factory=list)


@dataclass
class Plan:
    phase: str
    badge: str
    messages: List[str]
    theme: str
    theme_note: str = ""
    lower_third: Optional[Dict[str, Any]] = None
    countdown_epoch: Optional[float] = None
    palette: Optional[Dict[str, Tuple[int, int, int]]] = None   # programming profile colours (BGR); None: theme
    profile: str = ""                                            # live public program's profile ("": stand-up)
    captions: Optional[Dict[str, Any]] = None                    # caption style of the live public program

    def as_dict(self) -> Dict[str, Any]:
        d = {"phase": self.phase, "badge": self.badge, "theme": self.theme, "theme_note": self.theme_note,
             "messages": len(self.messages), "lower_third": bool(self.lower_third),
             "countdown_epoch": self.countdown_epoch}
        if self.profile:
            d["profile"] = self.profile
        return d


def showtime_label(target_epoch: float, now: float, tz, compact: bool = False) -> str:
    """"TONIGHT 9:00 PM EST" / "SAT 9:00 PM EST" (compact: "TONIGHT 9PM"), in the show's time zone."""
    if target_epoch <= now:
        return "NOW"  # inside the show window: the card says SHOWTIME, as it always has
    t = datetime.fromtimestamp(target_epoch, timezone.utc).astimezone(tz)
    n = datetime.fromtimestamp(now, timezone.utc).astimezone(tz)
    if t.date() == n.date():
        day = "TONIGHT" if t.hour >= 17 else "TODAY"
    elif t.date() == n.date() + timedelta(days=1):
        day = "TOMORROW"
    else:
        day = t.strftime("%a").upper()
    hour = t.strftime("%I").lstrip("0")
    if compact:
        return f"{day} {hour}{'' if t.minute == 0 else t.strftime(':%M')}{t.strftime('%p')}"
    return f"{day} {hour}:{t.strftime('%M %p')} {t.tzname()}"


def mmss(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"


def phase_for(mode: M, stage: StageView, program: Any = None) -> str:
    if mode not in box2_authority.PUBLIC_MODES:
        return HOUSE
    if program is not None:  # a live public program (box2_profiles.ProgramView) is the segment on air
        return LIVE
    return LIVE if stage.state in ("performing", "wrapup") else BETWEEN


def plan(now: float, mode: M, stage: Optional[StageView], ticker: Dict[str, Any], jokes: Dict[str, Any],
         messages: List[str], schedule: Optional["box2_authority.ShowSchedule"] = None,
         next_show_epoch: Optional[float] = None, settings: Optional[Dict[str, Any]] = None,
         program: Any = None) -> Plan:
    """``program``: the live public program (box2_profiles.ProgramView), or None for the stand-up show. It is
    used only in a public mode: in standby, private and private rehearsal the broadcast is the same house
    programming whatever program is drafted or practised."""
    stage = stage or StageView()
    settings = settings or {}
    if program is not None and mode in box2_authority.PUBLIC_MODES:
        return _program_plan(program, stage, ticker, jokes, messages)
    tz = schedule.tz if schedule else box2_authority.ZoneInfo(box2_authority.DEFAULT_TZ)
    today = datetime.fromtimestamp(now, timezone.utc).astimezone(tz).date()
    theme, note = effective_theme(ticker, today)
    configured = normalize_theme(ticker.get("seasonal_theme", "classic"))
    retired_words = THEME_WORDS.get(configured, ()) if theme == "classic" and configured != "classic" else ()
    phase = phase_for(mode, stage)

    def keep(text: str) -> bool:
        low = text.lower()
        return not any(w in low for w in retired_words)
    legacy = []
    for m in ticker.get("messages") or []:
        if not isinstance(m, str) or LIVE_CLAIM.match(m):
            continue  # "NOW ON STAGE ..." only from the stage manager's real data
        try:
            legacy.append(safe_text(m))
        except ValueError:
            continue
    legacy = [m for m in legacy if keep(m)]
    joke_list = [j for j in (jokes.get("jokes") or []) if isinstance(j, str) and keep(j)]
    greeting = str(jokes.get("seasonal_greeting") or "").strip()
    lead: List[str] = []
    if phase == LIVE:
        if stage.performer:  # only an approved, opted-in name; otherwise the timer runs without a name
            lead.append(f"NOW ON STAGE: {stage.performer}")
        if stage.next_performer:
            lead.append(f"UP NEXT: {stage.next_performer}")
    elif phase == BETWEEN:
        if stage.next_performer:
            lead.append(f"UP NEXT: {stage.next_performer}")
        lead.extend(p for p in stage.promos if p)
    body = list(messages) + legacy
    woven: List[str] = []
    for i in range(max(len(body), len(joke_list))):
        if i < len(body):
            woven.append(body[i])
        if i < len(joke_list) and phase != LIVE:  # no joke spotlight scrolling under someone's set
            woven.append(joke_list[i])
    if greeting and theme != "classic" and keep(greeting) and phase != LIVE:
        woven.insert(0, greeting)
    msgs = lead + woven or ["BOX 2 LIVE"]
    if phase == HOUSE:
        default = {"black_friday": "BLACK FRIDAY | STANDBY", "thanksgiving": "HAPPY THANKSGIVING | STANDBY"}
        badge = str((ticker.get("privacy_placeholder") or {}).get("badge_label") or default.get(theme, "STAGE STANDBY"))
        if not keep(badge):
            badge = "STAGE STANDBY"
    elif phase == LIVE:
        badge = "LIVE COMEDY"
    else:
        badge = "BETWEEN SETS"
    lower = None
    if phase == LIVE:
        allotted = stage.allotted_s if settings.get("show_allotted", True) else None
        lower = {"name": stage.performer, "elapsed": mmss(stage.elapsed_s), "allotted": mmss(allotted),
                 "over": bool(allotted and stage.elapsed_s is not None and stage.elapsed_s > allotted)}
    countdown = None
    if phase == HOUSE:
        if next_show_epoch is not None:
            countdown = float(next_show_epoch)
        elif schedule is not None:
            win = schedule.next_window(datetime.fromtimestamp(now, timezone.utc))
            countdown = win[0].timestamp() if win else None
    return Plan(phase, badge, msgs, theme, note, lower, countdown)


def _program_plan(program: Any, stage: StageView, ticker: Dict[str, Any], jokes: Dict[str, Any],
                  messages: List[str]) -> Plan:
    """A live public program: its badge, palette, lower third and ticker. Only what the profile includes runs
    in the ticker (spoken-word profiles: their own lines and the owner messages written for them; no jokes,
    venue lines or performer promos), and there is no seasonal decoration and no over-time colour."""
    include = getattr(program, "ticker_include", frozenset())
    msgs: List[str] = list(program.ticker)
    if "owner_messages" in include or "scoped_messages" in include:
        msgs.extend(messages)
    if "venue_lines" in include:
        for m in ticker.get("messages") or []:
            if isinstance(m, str) and not LIVE_CLAIM.match(m):
                try:
                    msgs.append(safe_text(m))
                except ValueError:
                    continue
    if "jokes" in include:
        msgs.extend(j for j in (jokes.get("jokes") or []) if isinstance(j, str))
    if "promos" in include:
        msgs.extend(p for p in stage.promos if p)
    msgs = list(dict.fromkeys(m for m in msgs if m)) or [program.badge]
    lower = {"lines": list(program.lower_lines)[:2], "elapsed": "", "allotted": "", "over": False,
             "palette": program.palette, "fade": float(getattr(program, "fade", 1.0))}
    if program.show_elapsed and program.elapsed_s is not None:
        lower["elapsed"] = mmss(program.elapsed_s)
        lower["allotted"] = mmss(program.target_s) if program.target_s else ""
    return Plan(LIVE, program.badge, msgs, "classic", "", lower, None, program.palette, program.profile_id,
                dict(program.captions or {}))


# --------------------------------------------------------------------------- layout and the lower third
Rect = Tuple[int, int, int, int]  # x1, y1, x2, y2


def intersects(a: Optional[Rect], b: Optional[Rect]) -> bool:
    return bool(a and b and a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])


def caption_band(out_w: int, out_h: int, font_size: int, bottom_margin: int, lines: int = 2) -> Rect:
    """The region live captions may use (LiveCaptionOverlay: centred, bottom, at most ``lines`` lines)."""
    line_h = int(round(font_size * 1.18))
    gap = int(round(font_size * 0.24))
    pad_y = int(round(font_size * 0.38))
    h = lines * line_h + (lines - 1) * gap + 2 * pad_y
    w = min(out_w, int(round(font_size * 0.62 * 2 + 34 * font_size * 0.62)))
    x1 = (out_w - w) // 2
    return (x1, out_h - bottom_margin - h, x1 + w, out_h - bottom_margin)


def lower_third_rect(out_w: int, out_h: int, top_h: int, captions: Rect,
                     avoid: Sequence[Optional[Rect]] = ()) -> Optional[Rect]:
    """Bottom-left, just above the caption band; None if it cannot be placed without overlapping anything."""
    s = out_h / 720.0
    w, h = int(round(430 * s)), int(round(72 * s))
    x1 = int(round(24 * s))
    y2 = captions[1] - int(round(12 * s))
    r = (x1, y2 - h, x1 + w, y2)
    if r[1] <= top_h or any(intersects(r, a) for a in list(avoid) + [captions, (0, 0, out_w, top_h)]):
        return None
    return r


class LowerThird:
    """Name and set timer, drawn in the rect the layout gives (cached per text; under 1 ms per frame)."""

    def __init__(self):
        self._key = None
        self._img = None

    def draw(self, frame, lower: Optional[Dict[str, Any]], rect: Optional[Rect]) -> bool:
        if not lower or not rect:
            return False
        if "lines" in lower:
            return self._draw_program(frame, lower, rect)
        import cv2
        import numpy as np
        x1, y1, x2, y2 = rect
        w, h = x2 - x1, y2 - y1
        timer = lower["elapsed"] + (f" / {lower['allotted']}" if lower.get("allotted") else "")
        key = (lower["name"], timer, lower.get("over"), w, h)
        if key != self._key:
            img = np.zeros((h, w, 3), np.uint8)
            img[:] = (18, 16, 22)
            cv2.rectangle(img, (0, 0), (max(3, w // 90), h), (40, 190, 250), -1)
            s = h / 72.0
            cv2.putText(img, (lower["name"] or "ON STAGE")[:40], (int(18 * s), int(30 * s)), cv2.FONT_HERSHEY_DUPLEX, 0.78 * s,
                        (240, 240, 244), 1, cv2.LINE_AA)
            cv2.putText(img, timer, (int(18 * s), int(60 * s)), cv2.FONT_HERSHEY_DUPLEX, 0.66 * s,
                        (60, 170, 255) if lower.get("over") else (190, 200, 210), 1, cv2.LINE_AA)
            self._img, self._key = img, key
        roi = frame[y1:y2, x1:x2]
        if roi.shape[:2] != self._img.shape[:2]:
            return False
        frame[y1:y2, x1:x2] = (roi.astype(np.float32) * 0.15 + self._img.astype(np.float32) * 0.85).astype(np.uint8)
        return True

    def _draw_program(self, frame, lower: Dict[str, Any], rect: Rect) -> bool:
        """A programming profile's lower third: one or two lines in the profile's colours, an optional elapsed
        timer at the right (never an over-time colour), faded in over the profile's transition."""
        import cv2
        import numpy as np
        x1, y1, x2, y2 = rect
        w, h = x2 - x1, y2 - y1
        pal = lower.get("palette") or {}
        lines = [str(x) for x in (lower.get("lines") or [])][:2]
        timer = lower.get("elapsed") or ""
        if timer and lower.get("allotted"):
            timer += f" / {lower['allotted']}"
        key = ("program", tuple(lines), timer, tuple(sorted(pal.items())), w, h)
        if key != self._key:
            img = np.zeros((h, w, 3), np.uint8)
            img[:] = pal.get("matte", (18, 16, 22))
            cv2.rectangle(img, (0, 0), (max(3, w // 90), h), pal.get("accent", (40, 190, 250)), -1)
            s = h / 72.0
            font = cv2.FONT_HERSHEY_DUPLEX
            x0 = int(18 * s)
            right = w - int(12 * s)
            if timer:
                (tw, _), _ = cv2.getTextSize(timer, font, 0.58 * s, 1)
                cv2.putText(img, timer, (right - tw, int(60 * s)), font, 0.58 * s, pal.get("text", (190, 200, 210)),
                            1, cv2.LINE_AA)
                right -= tw + int(14 * s)
            rows = [(lines[0], int(30 * s), 0.74 * s, pal.get("text", (240, 240, 244)))] if lines else []
            if len(lines) > 1:
                rows.append((lines[1], int(60 * s), 0.60 * s, pal.get("ticker_text", (200, 205, 215))))
            elif lines:
                rows = [(lines[0], int(44 * s), 0.74 * s, pal.get("text", (240, 240, 244)))]
            for text, y, scale, color in rows:
                avail = (right if y > 45 * s else w - int(12 * s)) - x0
                (tw, _), _ = cv2.getTextSize(text, font, scale, 1)
                if tw > avail > 0:  # shrink to fit, never below 70%; then cut with "..."
                    scale = max(scale * 0.7, scale * avail / tw)
                    if cv2.getTextSize(text, font, scale, 1)[0][0] > avail:
                        while len(text) > 1 and cv2.getTextSize(text + "...", font, scale, 1)[0][0] > avail:
                            text = text[:-1]
                        text = text.rstrip() + "..."
                cv2.putText(img, text, (x0, y), font, scale, color, 1, cv2.LINE_AA)
            self._img, self._key = img, key
        roi = frame[y1:y2, x1:x2]
        if roi.shape[:2] != self._img.shape[:2]:
            return False
        a = 0.85 * max(0.0, min(1.0, float(lower.get("fade", 1.0))))
        frame[y1:y2, x1:x2] = (roi.astype(np.float32) * (1.0 - a) + self._img.astype(np.float32) * a).astype(np.uint8)
        return True
