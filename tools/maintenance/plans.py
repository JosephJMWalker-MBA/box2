"""Owner-authorized maintenance (offline candidate).

A maintenance **plan** closes Box 2 between two instants. It does three things, and nothing else:

1. **Closed nights.** Every show night whose window overlaps the plan is written to
   ``<root>/maintenance/closed_nights.json``. The program schedule treats those nights as cancelled (no program is
   announced, armed or run), and the same file is the booking exclusion list for the website. It holds dates,
   instants and the fixed public text "Closed for maintenance"; never the owner's private reason.
2. **Safe hold.** When the owner begins the plan, the broadcast goes to production's own SAFE HOLD (the private
   house card: no room camera or microphone), through the installed Director Console's ``show-hold`` action. The
   safe hold never ends by itself.
3. **Restoration.** When the work is done, the owner confirms the room checks and returns the broadcast to the
   nightly schedule with production's ``auto``. Nothing here returns to the schedule automatically: leaving the
   private house card is an owner decision, as it always has been.

Nothing here changes production code, ``config.json``, the cameras, their presets or the NVR. Until a plan is
begun, the nightly schedule still goes live at its time: closed nights stop the *program*, not the broadcast.

States: ``planned`` -> ``holding`` -> ``restored``; ``planned`` or ``holding`` -> ``cancelled``. Each change is
recorded in ``<root>/maintenance/audit.jsonl`` (who, when, which plan; never the reason). Files are mode 600.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import threading
from contextlib import contextmanager
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from zoneinfo import ZoneInfo

FORMAT = "box2-maintenance-plans"
CLOSED_FORMAT = "box2-closed-nights"
CLOSED_FILE = "closed_nights.json"
PUBLIC_TEXT = "Closed for maintenance"
STATES = ("planned", "holding", "restored", "cancelled")
OPEN_STATES = ("planned", "holding")
KINDS = ("safe_hold",)
MAX_DAYS = 14
MAX_AHEAD_DAYS = 365
MAX_REASON = 200
MAX_PLANS = 200
# Room checks the owner confirms before the broadcast returns to the schedule.
RESTORE_CHECKS = (
    ("room_clear", "Nobody who is not part of the show is in the room or in any camera's view."),
    ("cameras_untouched", "The cameras were not moved, re-aimed or re-calibrated (or the change was checked)."),
    ("nvr_checked", "The NVR, SD cards and cloud still do not record the room."),
)

Windows = Callable[[date], Optional[Tuple[datetime, datetime]]]


class MaintenanceError(ValueError):
    pass


def default_windows(tz: ZoneInfo, start: dtime = dtime(21, 0), end: dtime = dtime(2, 0)) -> Windows:
    """Every night 21:00-02:00 local, crossing midnight (production's default when no schedule is readable)."""
    def win(d: date) -> Optional[Tuple[datetime, datetime]]:
        s = datetime.combine(d, start).replace(tzinfo=tz)
        e = datetime.combine(d + timedelta(days=1) if end <= start else d, end).replace(tzinfo=tz)
        return s.astimezone(timezone.utc), e.astimezone(timezone.utc)
    return win


def windows_from_show_schedule(show: Any) -> Windows:
    """Production's ``ShowSchedule.window_starting`` (weekdays, exceptions, DST) as a window function."""
    return lambda d: show.window_starting(d)


def _plain(text: str, max_len: int, what: str) -> str:
    s = " ".join(str(text or "").split())
    if any(ord(c) < 32 for c in s):
        raise MaintenanceError(f"{what}: control characters are not allowed")
    if len(s) > max_len:
        raise MaintenanceError(f"{what}: at most {max_len} characters")
    return s


def _note(text: str, max_len: int = 300) -> str:
    """Production's answer, recorded as it came, shortened and without control characters (never refused: the
    broadcast has already acted when this is written)."""
    s = " ".join("".join(c if ord(c) >= 32 else " " for c in str(text or "")).split())
    return s if len(s) <= max_len else s[:max_len - 1] + "…"


class Maintenance:
    def __init__(self, root: Path, tz: Any, windows: Optional[Windows] = None,
                 clock: Callable[[], float] = lambda: datetime.now(timezone.utc).timestamp()):
        self.dir = Path(root) / "maintenance"
        self.tz = tz if isinstance(tz, ZoneInfo) else ZoneInfo(str(tz))
        self.windows = windows or default_windows(self.tz)
        self.clock = clock
        self._lock = threading.RLock()

    # -------------------------------------------------------------------------------------------- files
    @property
    def plans_path(self) -> Path:
        return self.dir / "plans.json"

    @property
    def closed_path(self) -> Path:
        return self.dir / CLOSED_FILE

    @property
    def audit_path(self) -> Path:
        return self.dir / "audit.jsonl"

    def _load(self) -> Dict[str, Any]:
        try:
            d = json.loads(self.plans_path.read_text())
        except FileNotFoundError:
            return {"format": FORMAT, "version": 1, "plans": []}
        except OSError as exc:
            raise MaintenanceError(f"maintenance/plans.json cannot be read ({exc.strerror})") from None
        except ValueError:
            raise MaintenanceError("maintenance/plans.json is damaged; nothing was changed") from None
        if not isinstance(d, dict) or d.get("format") != FORMAT or not isinstance(d.get("plans"), list):
            raise MaintenanceError("maintenance/plans.json is not a maintenance plan file")
        return d

    def _write(self, path: Path, data: Any) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_name("." + path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)

    def _audit(self, event: str, **fields: Any) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.audit_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps({"t": round(self.clock(), 3), "event": event, **fields}) + "\n")

    @contextmanager
    def _locked(self) -> Iterator[Dict[str, Any]]:
        """One writer at a time, across processes; the closed-night list is rewritten with every change."""
        with self._lock:
            self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.dir / ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                data = self._load()
                yield data
                self._write(self.plans_path, data)
                self._write(self.closed_path, self._closed(data["plans"]))
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    # -------------------------------------------------------------------------------------------- reading
    def plans(self) -> List[Dict[str, Any]]:
        return list(self._load()["plans"])

    def get(self, plan_id: str) -> Dict[str, Any]:
        for p in self.plans():
            if p["id"] == plan_id:
                return p
        raise MaintenanceError("no such maintenance plan")

    def nights(self, start: float, end: float) -> List[Dict[str, Any]]:
        """Show nights whose window overlaps [start, end): the nights the plan closes."""
        out = []
        d = datetime.fromtimestamp(start, self.tz).date() - timedelta(days=1)
        last = datetime.fromtimestamp(end, self.tz).date()
        while d <= last:
            win = self.windows(d)
            if win and win[0].timestamp() < end and win[1].timestamp() > start:
                out.append({"night": d.isoformat(), "from": win[0].astimezone(self.tz).isoformat(),
                            "until": win[1].astimezone(self.tz).isoformat()})
            d += timedelta(days=1)
        return out

    def _closed(self, plans: List[Dict[str, Any]]) -> Dict[str, Any]:
        nights: Dict[str, Dict[str, Any]] = {}
        for p in plans:
            if p["state"] in OPEN_STATES:
                for n in p["nights"]:
                    nights.setdefault(n["night"], {**n, "text": PUBLIC_TEXT})
        return {"format": CLOSED_FORMAT, "version": 1, "timezone": str(self.tz),
                "generated": datetime.fromtimestamp(self.clock(), self.tz).isoformat(timespec="seconds"),
                "nights": [nights[k] for k in sorted(nights)]}

    def closed_nights(self) -> List[str]:
        return [n["night"] for n in self._closed(self.plans())["nights"]]

    def active(self) -> Optional[Dict[str, Any]]:
        """The plan in safe hold, if any."""
        for p in self.plans():
            if p["state"] == "holding":
                return p
        return None

    def attention(self, now: Optional[float] = None, soon_s: float = 12 * 3600) -> List[Dict[str, Any]]:
        """What the owner should see on the overview: a plan beginning soon that is not begun, a plan holding,
        and a plan past its end that has not been restored."""
        now = self.clock() if now is None else now
        out = []
        for p in self.plans():
            if p["state"] == "planned" and now >= p["start"] - soon_s:
                late = now >= p["start"]
                first = p["nights"][0]["from"] if p["nights"] else None
                out.append({"id": p["id"], "kind": "begin_late" if late else "begin_soon", "start": p["start"],
                            "first_show": first})
            elif p["state"] == "holding":
                out.append({"id": p["id"], "kind": "restore_due" if now >= p["end"] else "holding",
                            "end": p["end"]})
        return out

    # -------------------------------------------------------------------------------------------- changes
    def plan(self, start: float, end: float, reason: str, by: str, kind: str = "safe_hold") -> Dict[str, Any]:
        now = self.clock()
        if kind not in KINDS:
            raise MaintenanceError("the only kind of maintenance is the safe hold")
        if not end > start:
            raise MaintenanceError("the end must be after the start")
        if end - start > MAX_DAYS * 86400:
            raise MaintenanceError(f"a plan lasts at most {MAX_DAYS} days")
        if end <= now:
            raise MaintenanceError("the end is already past")
        if start > now + MAX_AHEAD_DAYS * 86400:
            raise MaintenanceError(f"a plan starts within {MAX_AHEAD_DAYS} days")
        why = _plain(reason, MAX_REASON, "reason")
        with self._locked() as data:
            plans = data["plans"]
            if sum(1 for p in plans if p["state"] in OPEN_STATES) >= MAX_PLANS:
                raise MaintenanceError("too many open plans")
            for p in plans:
                if p["state"] in OPEN_STATES and p["start"] < end and start < p["end"]:
                    raise MaintenanceError("it overlaps another open maintenance plan")
            pid = "m-" + hashlib.sha256(f"{start:.3f}|{end:.3f}|{now:.6f}".encode()).hexdigest()[:10]
            p = {"id": pid, "kind": kind, "start": round(start, 3), "end": round(end, 3), "reason": why,
                 "nights": self.nights(start, end), "state": "planned", "created": round(now, 3),
                 "by": by[:40], "history": [{"state": "planned", "t": round(now, 3), "by": by[:40]}]}
            plans.append(p)
        self._audit("maintenance_planned", plan=pid, by=by[:40], start=p["start"], end=p["end"],
                    nights=[n["night"] for n in p["nights"]])
        return p

    def _move(self, plan_id: str, frm: Tuple[str, ...], to: str, by: str, **extra: Any) -> Dict[str, Any]:
        with self._locked() as data:
            for p in data["plans"]:
                if p["id"] == plan_id:
                    if p["state"] not in frm:
                        raise MaintenanceError(f"this plan is {p['state']}; it cannot become {to}")
                    now = round(self.clock(), 3)
                    p["state"] = to
                    p["history"].append({"state": to, "t": now, "by": by[:40], **extra})
                    out = dict(p)
                    break
            else:
                raise MaintenanceError("no such maintenance plan")
        self._audit(f"maintenance_{to}", plan=plan_id, by=by[:40], **extra)
        return out

    def can_begin(self, plan_id: str) -> None:
        """Every reason ``begin`` could refuse, checked *before* the broadcast is asked for anything."""
        p = self.get(plan_id)
        if p["state"] != "planned":
            raise MaintenanceError(f"only a planned maintenance can begin; this one is {p['state']}")
        if self.active() is not None:
            raise MaintenanceError("another plan is already holding")

    def can_restore(self, plan_id: str, checks: Dict[str, bool]) -> None:
        state = self.get(plan_id)["state"]
        if state != "holding":
            raise MaintenanceError(f"only a plan in the safe hold returns to the schedule; this one is {state}")
        if not all(checks.get(k) for k, _ in RESTORE_CHECKS):
            raise MaintenanceError("confirm every room check first")

    def begin(self, plan_id: str, by: str, hold_result: str) -> Dict[str, Any]:
        """Record that production accepted the safe hold for this plan (``hold_result``: its answer, shortened)."""
        self.can_begin(plan_id)
        return self._move(plan_id, ("planned",), "holding", by, hold=_note(hold_result))

    def restore(self, plan_id: str, by: str, checks: Dict[str, bool], schedule_result: str) -> Dict[str, Any]:
        self.can_restore(plan_id, checks)
        return self._move(plan_id, ("holding",), "restored", by, checks=sorted(k for k, _ in RESTORE_CHECKS),
                          schedule=_note(schedule_result))

    def cancel(self, plan_id: str, by: str) -> Dict[str, Any]:
        """A planned plan is withdrawn. A holding plan is closed in the files, but the broadcast stays in the safe
        hold: leaving it is a separate owner action (restore, or production's own controls)."""
        return self._move(plan_id, OPEN_STATES, "cancelled", by)


def read_closed_nights(folder: Path) -> Optional[frozenset]:
    """For the program schedule: the closed nights in ``<folder>/maintenance/closed_nights.json``. None when there
    is no file; raises ``ValueError`` when the file exists but cannot be trusted (callers fail closed)."""
    path = Path(folder) / "maintenance" / CLOSED_FILE
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise ValueError(f"{path} cannot be read; no program is announced until it is fixed") from None
    if not isinstance(data, dict) or data.get("format") != CLOSED_FORMAT or not isinstance(data.get("nights"), list):
        raise ValueError(f"{path} is not a closed-nights file")
    out = set()
    for n in data["nights"]:
        try:
            out.add(date.fromisoformat(str(n["night"])))
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{path}: a night is not a date") from None
    return frozenset(out)
