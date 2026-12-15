"""Box2 program scheduler: recurring segments, breaks and ad hoc performances.

The schedule says what *should* be on at a given instant. It grants nothing: not the room camera or
microphone, not captions, recording or the public stage. The authority kernel (``box2_authority``) alone
decides whether the room is on air, and the program engine runs a segment only when the host has armed
the show and the stage is public (``engine.py``). A block that needs the public stage is offered only on
nights the kernel's own ``ShowSchedule`` counts as show nights, so an override for an outside gig removes
the program with it.

Times are wall-clock times in the schedule's time zone, turned into real instants per night (DST-safe).
A night starts in the evening: times before ``NIGHT_SPLIT`` (noon) belong to the early morning after it,
so 00:30 on a Friday night is Saturday 00:30.

Owner-editable JSON (``program_schedule.json``)::

    {"format": "box2-program-schedule", "version": 1, "timezone": "America/New_York",
     "blocks": [{"id": "newsroom", "title": "Yurrmom Newsroom", "kind": "segment", "segment": "newsroom",
                 "weekdays": ["fri"], "start": "21:00", "end": "21:15"}, ...],
     "exceptions": [{"date": "2026-12-25", "action": "cancel"}],
     "adhoc": [{"id": "owner-set", "title": "Owner set", "date": "2026-12-16", "start": "21:30", "end": "22:00"}]}
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    import box2_authority
except ImportError:  # pragma: no cover
    from tools.jetson import box2_authority  # type: ignore

from .text import ContentError, line

FORMAT = "box2-program-schedule"
KINDS = ("opening", "segment", "intermission", "sponsor_break", "after_hours", "adhoc")
HOUSE_KINDS = ("opening",)            # may run before the public stage opens (house programming)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
NIGHT_SPLIT = dtime(12, 0)
MAX_BLOCKS = 40
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


class ScheduleError(ContentError):
    pass


def _hhmm(value: Any, what: str) -> dtime:
    m = _HHMM.fullmatch(str(value))
    if not m:
        raise ScheduleError(f"{what}: {value!r} is not HH:MM")
    return dtime(int(m.group(1)), int(m.group(2)))


def _night_instant(night: date, t: dtime, tz: ZoneInfo) -> datetime:
    """The real instant of wall-clock ``t`` during the night that starts on ``night``."""
    d = night + timedelta(days=1) if t < NIGHT_SPLIT else night
    local = datetime.combine(d, t).replace(tzinfo=tz)
    # A wall-clock time skipped by a spring-forward change does not exist: round-trip through UTC so
    # it lands on the first real instant after the gap, never before it.
    return local.astimezone(timezone.utc).astimezone(tz)


@dataclass(frozen=True)
class Block:
    id: str
    title: str
    kind: str
    start: dtime
    end: Optional[dtime]               # None: open-ended, until the next block or the end of the show night
    weekdays: frozenset = frozenset()
    segment: Optional[str] = None      # the package segment the engine runs (kind "segment")
    public: bool = True                # needs the public stage (and a show night) to be offered
    date: Optional[date] = None        # ad hoc: one night only

    def nights(self) -> str:
        return ",".join(WEEKDAYS[d] for d in sorted(self.weekdays)) if self.date is None else self.date.isoformat()


@dataclass(frozen=True)
class Occurrence:
    block: Block
    night: date
    start_epoch: float
    end_epoch: float

    def label(self, tz: ZoneInfo) -> str:
        t = datetime.fromtimestamp(self.start_epoch, tz)
        return f"{t.strftime('%I:%M %p').lstrip('0')} {self.block.title}"


@dataclass(frozen=True)
class ProgramSchedule:
    tz: ZoneInfo
    blocks: Tuple[Block, ...]
    cancelled: frozenset = frozenset()          # nights with no program at all
    show: Any = None                             # box2_authority.ShowSchedule (show nights and their windows)

    # ------------------------------------------------------------------------------------------ load
    @classmethod
    def from_dict(cls, data: Mapping[str, Any], show: Any = None) -> "ProgramSchedule":
        if not isinstance(data, Mapping) or data.get("format") != FORMAT or data.get("version") != 1:
            raise ScheduleError(f"not a {FORMAT} version 1 file")
        try:
            tz = ZoneInfo(str(data.get("timezone", box2_authority.DEFAULT_TZ)))
        except (ZoneInfoNotFoundError, ValueError):
            raise ScheduleError(f"timezone {data.get('timezone')!r} is unknown") from None
        raw_blocks = list(data.get("blocks") or [])
        raw_adhoc = list(data.get("adhoc") or [])
        if len(raw_blocks) + len(raw_adhoc) > MAX_BLOCKS:
            raise ScheduleError(f"at most {MAX_BLOCKS} blocks")
        blocks: List[Block] = []
        seen = set()
        for i, raw in enumerate(raw_blocks + raw_adhoc, 1):
            adhoc = i > len(raw_blocks)
            what = f"{'adhoc' if adhoc else 'block'} {i}"
            if not isinstance(raw, Mapping):
                raise ScheduleError(f"{what}: not an object")
            bid = str(raw.get("id", ""))
            if not _ID.fullmatch(bid) or bid in seen:
                raise ScheduleError(f"{what}: id must be unique, lowercase letters, digits and '-'")
            seen.add(bid)
            kind = "adhoc" if adhoc else str(raw.get("kind", "segment"))
            if kind not in KINDS:
                raise ScheduleError(f"{what}: kind must be one of {', '.join(KINDS)}")
            title = line(raw.get("title"), f"{what} title", max_len=48)
            start = _hhmm(raw.get("start"), f"{what} start")
            end = None if raw.get("end") in (None, "") else _hhmm(raw.get("end"), f"{what} end")
            segment = raw.get("segment")
            if segment is not None and not _ID.fullmatch(str(segment)):
                raise ScheduleError(f"{what}: segment must be a package segment id")
            if kind == "segment" and not segment:
                raise ScheduleError(f"{what}: a segment block names the package segment it runs")
            public = bool(raw.get("public", kind not in HOUSE_KINDS))
            if adhoc:
                try:
                    night = date.fromisoformat(str(raw.get("date")))
                except ValueError:
                    raise ScheduleError(f"{what}: date must be YYYY-MM-DD") from None
                days = frozenset()
            else:
                night = None
                names = raw.get("weekdays") or []
                if not names or any(str(n).lower()[:3] not in WEEKDAYS for n in names):
                    raise ScheduleError(f"{what}: weekdays are {', '.join(WEEKDAYS)}")
                days = frozenset(WEEKDAYS.index(str(n).lower()[:3]) for n in names)
            blocks.append(Block(bid, title, kind, start, end, days, str(segment) if segment else None, public, night))
        cancelled = set()
        for j, exc in enumerate(data.get("exceptions") or [], 1):
            if not isinstance(exc, Mapping) or exc.get("action") != "cancel":
                raise ScheduleError(f"exception {j}: only {{'date': ..., 'action': 'cancel'}} is supported")
            try:
                cancelled.add(date.fromisoformat(str(exc.get("date"))))
            except ValueError:
                raise ScheduleError(f"exception {j}: date must be YYYY-MM-DD") from None
        sched = cls(tz, tuple(blocks), frozenset(cancelled), show)
        sched._check_overlaps()
        return sched

    @classmethod
    def load(cls, path: Path, show: Any = None) -> "ProgramSchedule":
        """The schedule file, with the nights an owner maintenance plan closes (``maintenance/closed_nights.json``
        beside it) treated as cancelled. A closed-nights file that cannot be trusted stops the schedule (no
        program is announced or armed) rather than being ignored."""
        try:
            data = json.loads(Path(path).read_text())
        except OSError as exc:
            raise ScheduleError(f"{path}: cannot be read ({exc.strerror or exc})") from None
        except ValueError:
            raise ScheduleError(f"{path}: not valid JSON") from None
        sched = cls.from_dict(data, show)
        from tools.maintenance.plans import read_closed_nights
        try:
            closed = read_closed_nights(Path(path).parent)
        except ValueError as exc:
            raise ScheduleError(str(exc)) from None
        if closed:
            sched = replace(sched, cancelled=sched.cancelled | closed)
        return sched

    def _check_overlaps(self) -> None:
        # Two blocks of the same night may not overlap. Checked on a sample week plus every ad hoc night.
        base = date(2026, 1, 5)  # a Monday
        nights = [base + timedelta(days=i) for i in range(7)] + [b.date for b in self.blocks if b.date]
        for night in nights:
            occ = self._raw_occurrences(night)
            for a, b in zip(occ, occ[1:]):
                if b.start_epoch < a.end_epoch:
                    raise ScheduleError(f"{a.block.id} and {b.block.id} overlap on {night.isoformat()}")

    # --------------------------------------------------------------------------------------- queries
    def is_show_night(self, night: date) -> bool:
        if night in self.cancelled:
            return False
        if self.show is None:
            return True
        return bool(self.show.scheduled_on(night))

    def _night_end(self, night: date) -> datetime:
        if self.show is not None:
            win = self.show.window_starting(night)
            if win:
                return win[1].astimezone(self.tz)
        return _night_instant(night, dtime(2, 0), self.tz)

    def _raw_occurrences(self, night: date) -> List[Occurrence]:
        todays = [b for b in self.blocks
                  if (b.date == night) or (b.date is None and night.weekday() in b.weekdays)]
        starts = sorted((_night_instant(night, b.start, self.tz), b) for b in todays)
        out = []
        night_end = self._night_end(night)
        for k, (st, b) in enumerate(starts):
            if b.end is not None:
                en = _night_instant(night, b.end, self.tz)
            else:
                en = starts[k + 1][0] if k + 1 < len(starts) else night_end
            if en <= st:
                raise ScheduleError(f"{b.id}: ends before it starts on {night.isoformat()}")
            out.append(Occurrence(b, night, st.timestamp(), en.timestamp()))
        return out

    def occurrences(self, night: date) -> List[Occurrence]:
        """The night's blocks in order. Blocks that need the public stage appear only on show nights;
        nothing appears on a cancelled night."""
        if night in self.cancelled:
            return []
        show = self.is_show_night(night)
        return [o for o in self._raw_occurrences(night) if show or not o.block.public]

    def night_of(self, epoch: float) -> date:
        local = datetime.fromtimestamp(epoch, self.tz)
        return local.date() - timedelta(days=1) if local.time() < NIGHT_SPLIT else local.date()

    def between(self, t0: float, t1: float) -> List[Occurrence]:
        n0, n1 = self.night_of(t0) - timedelta(days=1), self.night_of(t1)
        out, n = [], n0
        while n <= n1:
            out.extend(o for o in self.occurrences(n) if o.end_epoch > t0 and o.start_epoch < t1)
            n += timedelta(days=1)
        return out

    def now_next(self, now: float, horizon_days: int = 8) -> Tuple[Optional[Occurrence], Optional[Occurrence]]:
        occ = self.between(now, now + horizon_days * 86400.0)
        current = next((o for o in occ if o.start_epoch <= now < o.end_epoch), None)
        upcoming = next((o for o in occ if o.start_epoch > now), None)
        return current, upcoming

    # ----------------------------------------------------------------------------------- guide lines
    def guide_lines(self, now: float, horizon_days: int = 7, max_lines: int = 3) -> List[str]:
        """House-safe ticker lines about upcoming programming: never "now", which only the engine's real
        state may say. "TONIGHT 9:15 PM: YURRMOM ROASTS" for the next blocks still to start tonight,
        then one line per later night with blocks."""
        lines: List[str] = []
        today = self.night_of(now)
        n = today
        while n <= today + timedelta(days=horizon_days) and len(lines) < max_lines:
            occ = [o for o in self.occurrences(n) if o.start_epoch > now and o.block.kind != "intermission"]
            if occ:
                if n == today:
                    first = occ[:2]
                    lines.append("TONIGHT: " + " | ".join(o.label(self.tz).upper() for o in first))
                else:
                    day = "TOMORROW" if n == today + timedelta(days=1) else n.strftime("%A").upper()
                    lines.append(_fit(f"{day} AT BOX 2: ", [o.label(self.tz).upper() for o in occ]))
            n += timedelta(days=1)
        out = []
        for text in lines[:max_lines]:
            try:
                out.append(line(text, "guide line"))
            except ContentError:
                continue
        return out


def _fit(prefix: str, parts: Sequence[str], max_len: int = 140) -> str:
    text = prefix
    for i, p in enumerate(parts):
        add = (" | " if i else "") + p
        if len(text) + len(add) > max_len:
            return text + (" | MORE" if len(text) + 7 <= max_len else "")
        text += add
    return text


FRIDAY_DEFAULT: Dict[str, Any] = {
    "format": FORMAT, "version": 1, "timezone": "America/New_York",
    "blocks": [
        {"id": "opening", "title": "Opening", "kind": "opening", "weekdays": ["fri"], "start": "20:50", "end": "21:00"},
        {"id": "newsroom", "title": "Yurrmom Newsroom", "kind": "segment", "segment": "newsroom",
         "weekdays": ["fri"], "start": "21:00", "end": "21:15"},
        {"id": "roasts", "title": "Yurrmom Roasts", "kind": "segment", "segment": "roasts",
         "weekdays": ["fri"], "start": "21:15", "end": "21:45"},
        {"id": "picture-this", "title": "Picture This", "kind": "segment", "segment": "picture-this",
         "weekdays": ["fri"], "start": "21:45", "end": "22:15"},
        {"id": "after-hours", "title": "After Hours", "kind": "after_hours", "weekdays": ["fri"], "start": "22:15",
         "end": None},
    ],
    "exceptions": [],
    "adhoc": [],
}
