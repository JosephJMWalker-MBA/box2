"""BOX2 privacy and authorization kernel (milestone M2).

Pure decisions, no hardware access, no third-party imports:

* ``ShowSchedule``: the owner-authorized nightly live-stage window in
  America/New_York, crossing midnight, DST-safe, with configurable weekdays
  and per-date exceptions.
* ``resolve_mode``: operator state + schedule + configuration -> exactly one
  ``OperatingMode``, with a reason.
* ``authorities_for``: the separate authorities that mode grants: broadcast
  output, room video and audio *on air*, face tracking, live captions (ASR),
  the broadcast ring recording, the exterior camera, and (M5) durable session
  capture and session transcription. Everything not granted is denied (fail
  closed).
* ``RehearsalGrant`` (M5): the explicit, time-bounded operator authorization
  for a PRIVATE_REHEARSAL. It permits local capture and transcription only;
  it never grants room video or audio on air.
* ``AuditLog``: append-only JSON Lines record of every authority-relevant event.
* ``privacy_weakening_settings``: configuration that relaxes a default
  privacy protection, so it is audited at start-up instead of changing silently.

``box2_stream.py`` enforces these decisions at every source: it does not open
the room camera, the room microphone, the ASR feed or the exterior camera
unless the matching authority is granted.

Owner decisions encoded here (Issue #10, 2026-12-05): keep the nightly
21:00-02:00 live stage, keep the parking-lot (exterior) camera on, and keep a
continuous broadcast. PRIVATE therefore keeps broadcasting house programming
while the room camera and microphone are not acquired at all.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python < 3.9 is not supported
    ZoneInfo = None  # type: ignore

DEFAULT_TZ = "America/New_York"
WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
OWNER_DECISION_REF = "Issue #10 owner decision 2026-12-05"


class OperatingMode(str, Enum):
    OFF = "off"                            # stream stopped
    PRIVATE = "private"                    # "private room": room not acquired; house programming on air
    STANDBY = "standby"                    # house programming; room camera framed on the wall sign
    PUBLIC_STAGE = "public_stage"          # live stage (nightly authorized window or manual stage)
    PUBLIC_REHEARSAL = "public_rehearsal"  # timed public rehearsal (`rehearse`)
    PRIVATE_REHEARSAL = "private_rehearsal"  # M5: explicit local capture; house programming on air


PUBLIC_MODES = (OperatingMode.PUBLIC_STAGE, OperatingMode.PUBLIC_REHEARSAL)
CAPTURE_MODES = (OperatingMode.PRIVATE_REHEARSAL,) + PUBLIC_MODES

MODE_LABELS = {
    OperatingMode.OFF: "Off (stream stopped)",
    OperatingMode.PRIVATE: "Private room",
    OperatingMode.STANDBY: "Standby",
    OperatingMode.PUBLIC_STAGE: "Public performance",
    OperatingMode.PUBLIC_REHEARSAL: "Public performance (timed rehearsal)",
    OperatingMode.PRIVATE_REHEARSAL: "Private rehearsal",
}


# --------------------------------------------------------------------------- schedule
def _parse_hhmm(value: Any, default: dtime) -> dtime:
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return dtime(int(value) % 24, 0)
    text = str(value).strip()
    hh, _, mm = text.partition(":")
    return dtime(int(hh) % 24, int(mm or 0))


@dataclass(frozen=True)
class ShowSchedule:
    """Nightly live-stage window. Weekday and exception keys refer to the local date the window starts."""

    tz_name: str = DEFAULT_TZ
    start: dtime = dtime(21, 0)
    end: dtime = dtime(2, 0)
    weekdays: frozenset = frozenset(range(7))  # Monday=0 .. Sunday=6; default: every night (current production)
    exceptions: Tuple[Tuple[str, bool], ...] = ()  # (YYYY-MM-DD, True=on / False=off)

    @property
    def tz(self):
        return ZoneInfo(self.tz_name)

    @classmethod
    def from_config(cls, cfg: Optional[Mapping[str, Any]]) -> "ShowSchedule":
        cfg = cfg or {}
        sched = cfg.get("show_schedule") or {}
        start = _parse_hhmm(sched.get("start", cfg.get("show_start_hour")), dtime(21, 0))
        end = _parse_hhmm(sched.get("end", cfg.get("show_end_hour")), dtime(2, 0))
        days = sched.get("weekdays")
        if days is None:
            weekdays = frozenset(range(7))
        else:
            weekdays = frozenset(WEEKDAY_NAMES.index(str(d).strip().lower()[:3]) for d in days)
        exc = []
        for key, val in (sched.get("exceptions") or {}).items():
            date.fromisoformat(str(key))  # validate
            on = val is True or str(val).strip().lower() in ("on", "live", "true", "yes")
            exc.append((str(key), on))
        return cls(tz_name=str(sched.get("timezone", DEFAULT_TZ)), start=start, end=end,
                   weekdays=weekdays, exceptions=tuple(sorted(exc)))

    def _exception(self, d: date) -> Optional[bool]:
        for key, on in self.exceptions:
            if key == d.isoformat():
                return on
        return None

    def scheduled_on(self, d: date) -> bool:
        exc = self._exception(d)
        if exc is not None:
            return exc
        return d.weekday() in self.weekdays

    def window_starting(self, d: date) -> Optional[Tuple[datetime, datetime]]:
        """UTC (start, end) of the window that starts on local date ``d``, or None."""
        if not self.scheduled_on(d):
            return None
        tz = self.tz
        start_local = datetime.combine(d, self.start).replace(tzinfo=tz)
        end_date = d if self.end > self.start else d + timedelta(days=1)
        # fold=0: a nonexistent local end (spring-forward gap) resolves to the instant the clock
        # jumps; an ambiguous one (fall-back hour) resolves to its first occurrence.
        end_local = datetime.combine(end_date, self.end).replace(tzinfo=tz)
        start_utc = start_local.astimezone(timezone.utc)
        end_utc = end_local.astimezone(timezone.utc)
        if end_utc <= start_utc:
            return None
        return start_utc, end_utc

    def current_window(self, now_utc: datetime) -> Optional[Tuple[datetime, datetime]]:
        now_utc = _as_utc(now_utc)
        local_day = now_utc.astimezone(self.tz).date()
        for d in (local_day, local_day - timedelta(days=1)):
            win = self.window_starting(d)
            if win and win[0] <= now_utc < win[1]:
                return win
        return None

    def is_live(self, now_utc: datetime) -> bool:
        return self.current_window(now_utc) is not None

    def next_window(self, now_utc: datetime, horizon_days: int = 400) -> Optional[Tuple[datetime, datetime]]:
        now_utc = _as_utc(now_utc)
        cur = self.current_window(now_utc)
        if cur:
            return cur
        local_day = now_utc.astimezone(self.tz).date()
        for i in range(horizon_days):
            win = self.window_starting(local_day + timedelta(days=i))
            if win and win[0] > now_utc:
                return win
        return None

    def seconds_until_live(self, now_utc: datetime) -> Optional[float]:
        win = self.next_window(now_utc)
        if win is None:
            return None
        return max(0.0, (win[0] - _as_utc(now_utc)).total_seconds())

    def describe(self) -> str:
        days = "every night" if len(self.weekdays) == 7 else ", ".join(
            WEEKDAY_NAMES[i].title() for i in sorted(self.weekdays))
        exc = f"; {len(self.exceptions)} date exception(s)" if self.exceptions else ""
        return f"{self.start:%H:%M}-{self.end:%H:%M} {self.tz_name}, {days}{exc}"


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timezone-aware datetime required")
    return value.astimezone(timezone.utc)


def localize_naive(value: datetime, tz_name: str = DEFAULT_TZ) -> datetime:
    """Interpret a naive datetime as wall-clock time in ``tz_name`` (legacy call sites and tests)."""
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc)
    return value.replace(tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc)


# --------------------------------------------------------------------------- policy and authorities
@dataclass(frozen=True)
class AuthorityPolicy:
    """Owner-controlled switches that shape the authorities. Read from config.json at start-up only."""

    nightly_live_stage: bool = True           # owner standing authorization (2026-12-05)
    exterior_camera: bool = True              # owner decision (2026-12-05): parking lot stays on
    exterior_camera_in_private: bool = True   # owner-run private mode; see decision 15 for guests
    standby_room_audio: bool = False          # legacy mute_mic_in_privacy=False
    local_recording: bool = True              # SSD ring of the broadcast composite
    live_captions: bool = True                # ASR on room speech during public stage modes
    operator_confirmation_required: bool = True  # never auto-pick a subject when two people are framed
    private_rehearsal: bool = True            # M5: allow explicitly authorized private rehearsals
    private_rehearsal_max_minutes: int = 240  # longest single private-rehearsal authorization
    public_session_capture: bool = True       # M5: a requested public session may be recorded durably
    session_transcription: bool = True        # M5: transcribe captured sessions on this device

    @classmethod
    def from_config(cls, cfg: Optional[Mapping[str, Any]]) -> "AuthorityPolicy":
        cfg = cfg or {}
        nightly = cfg.get("nightly_live_stage", True)
        if isinstance(nightly, Mapping):
            nightly = nightly.get("enabled", True)
        ext = cfg.get("exterior_camera", {})
        ext = ext if isinstance(ext, Mapping) else {"enabled": bool(ext)}
        rehearsal = cfg.get("private_rehearsal", {})
        rehearsal = rehearsal if isinstance(rehearsal, Mapping) else {"enabled": bool(rehearsal)}
        sessions = cfg.get("sessions", {})
        sessions = sessions if isinstance(sessions, Mapping) else {}
        return cls(
            nightly_live_stage=bool(nightly),
            exterior_camera=bool(ext.get("enabled", True)),
            exterior_camera_in_private=bool(ext.get("in_private", True)),
            standby_room_audio=not bool(cfg.get("mute_mic_in_privacy", True)),
            local_recording=bool(cfg.get("enable_clip_buffer", True)),
            live_captions=bool(cfg.get("live_captions_enabled", True)),
            operator_confirmation_required=bool(cfg.get("operator_confirmation_required", True)),
            private_rehearsal=bool(rehearsal.get("enabled", True)),
            private_rehearsal_max_minutes=max(1, int(rehearsal.get("max_minutes", 240))),
            public_session_capture=bool(sessions.get("public_capture", True)),
            session_transcription=bool(sessions.get("transcription", True)),
        )


@dataclass(frozen=True)
class Authorities:
    """What the current mode allows. room_video, room_audio and asr mean *on air* (the broadcast composite,
    the broadcast mix and live public captions). session_capture and session_transcription mean the
    durable local session store, which never feeds the broadcast."""
    broadcast_output: bool = False
    room_video: bool = False
    room_audio: bool = False
    face_tracking: bool = False
    asr: bool = False
    local_recording: bool = False
    exterior_camera: bool = False
    session_capture: bool = False
    session_transcription: bool = False

    def as_dict(self) -> Dict[str, bool]:
        return asdict(self)

    def diff(self, other: "Authorities") -> Dict[str, Tuple[bool, bool]]:
        a, b = self.as_dict(), other.as_dict()
        return {k: (a[k], b[k]) for k in a if a[k] != b[k]}


DENY_ALL = Authorities()


def authorities_for(mode: OperatingMode, policy: AuthorityPolicy) -> Authorities:
    """Map one operating mode to its separate authorities. Unknown input denies everything."""
    if mode == OperatingMode.PRIVATE:
        return Authorities(
            broadcast_output=True, room_video=False, room_audio=False, face_tracking=False, asr=False,
            local_recording=policy.local_recording,
            exterior_camera=policy.exterior_camera and policy.exterior_camera_in_private,
        )
    if mode == OperatingMode.STANDBY:
        return Authorities(
            broadcast_output=True, room_video=True, room_audio=policy.standby_room_audio, face_tracking=False,
            asr=False, local_recording=policy.local_recording, exterior_camera=policy.exterior_camera,
        )
    if mode in PUBLIC_MODES:
        return Authorities(
            broadcast_output=True, room_video=True, room_audio=True, face_tracking=True, asr=policy.live_captions,
            local_recording=policy.local_recording, exterior_camera=policy.exterior_camera,
            session_capture=policy.public_session_capture,
            session_transcription=policy.public_session_capture and policy.session_transcription,
        )
    if mode == OperatingMode.PRIVATE_REHEARSAL:
        # Local capture only. Nothing from the room is put on air: no room video or audio in the broadcast,
        # no live captions, no on-air face tracking. The ring keeps recording the (house-only) broadcast.
        return Authorities(
            broadcast_output=True, room_video=False, room_audio=False, face_tracking=False, asr=False,
            local_recording=policy.local_recording,
            exterior_camera=policy.exterior_camera and policy.exterior_camera_in_private,
            session_capture=policy.private_rehearsal,
            session_transcription=policy.private_rehearsal and policy.session_transcription,
        )
    return DENY_ALL


# --------------------------------------------------------------------------- mode resolution
@dataclass(frozen=True)
class ModeDecision:
    mode: OperatingMode
    reason: str
    authorization: str                      # who/what authorizes room capture in this mode
    window: Optional[Tuple[datetime, datetime]] = None   # authorized interval (UTC) for public modes
    view: str = "privacy"                   # legacy view name used by overlays: 'stage' | 'privacy'

    def as_dict(self) -> Dict[str, Any]:
        out = {"mode": self.mode.value, "reason": self.reason, "authorization": self.authorization, "view": self.view}
        if self.window:
            out["window_utc"] = [self.window[0].isoformat(), self.window[1].isoformat()]
        return out


PRIVATE_VIEWS = ("private",)
STANDBY_VIEWS = ("privacy", "standby", "brb")
REHEARSAL_SUBJECTS = ("owner", "guest")


@dataclass(frozen=True)
class RehearsalGrant:
    """Explicit, time-bounded operator authorization for one PRIVATE_REHEARSAL session (state key
    ``private_rehearsal``). It authorizes local capture and transcription of the room, never broadcast.

    ``subject`` is whose material is captured: ``owner`` (the owner's own material) or ``guest``, which
    needs ``consent_ref``, a reference to that person's explicit private-recording consent (private
    recording consent is default OFF for performers; docs/PRIVATE_REHEARSAL_BROADCAST_CONTINUITY.md).
    """

    session_id: str
    started_epoch: float
    until_epoch: float
    subject: str = "owner"
    consent_ref: str = ""
    authorized_by: str = ""
    origin: str = ""

    @classmethod
    def parse(cls, raw: Any) -> Tuple[Optional["RehearsalGrant"], Optional[str]]:
        if not isinstance(raw, Mapping):
            return None, "not an object"
        try:
            grant = cls(session_id=str(raw.get("session_id") or ""),
                        started_epoch=float(raw["started_epoch"]), until_epoch=float(raw["until_epoch"]),
                        subject=str(raw.get("subject") or "owner"), consent_ref=str(raw.get("consent_ref") or ""),
                        authorized_by=str(raw.get("authorized_by") or ""), origin=str(raw.get("origin") or ""))
        except (KeyError, TypeError, ValueError):
            return None, "missing or malformed times"
        return grant, None

    def problem(self, policy: "AuthorityPolicy") -> Optional[str]:
        """Why this grant cannot authorize capture (None when it can, ignoring expiry)."""
        if not policy.private_rehearsal:
            return "private rehearsal disabled in config.json"
        if not self.session_id:
            return "no session id"
        if not self.authorized_by:
            return "no authorizing operator"
        if self.subject not in REHEARSAL_SUBJECTS:
            return f"unknown subject {self.subject!r}"
        if self.subject == "guest" and not self.consent_ref.strip():
            return "guest recording without a consent reference"
        if self.until_epoch <= self.started_epoch:
            return "empty interval"
        if self.until_epoch - self.started_epoch > policy.private_rehearsal_max_minutes * 60 + 5:
            return f"longer than the {policy.private_rehearsal_max_minutes}-minute limit"
        return None

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def is_private_rehearsal_state(state: Mapping[str, Any]) -> bool:
    return state.get("private_rehearsal") is not None


def standby_released(state: Mapping[str, Any], now_utc: datetime) -> bool:
    """Issue #14: a house standby written with ``view_until`` (the next scheduled start) ends at that instant,
    and the schedule decides again. A standby without a bound, or with an unreadable one, holds (fail closed).
    Private, private rehearsal and the ticker privacy flag are checked before this and never end on it."""
    until = state.get("view_until")
    if until is None or isinstance(until, bool):
        return False
    try:
        return _as_utc(now_utc).timestamp() >= float(until)
    except (TypeError, ValueError):
        return False


def is_private_state(state: Mapping[str, Any]) -> bool:
    """True when the operator put the service in PRIVATE.

    `private` writes {"view": "privacy", "private": true}. Code from before M2 (a rollback) ignores the
    flag and reads "privacy" as its standby, so a rollback can never turn private into the live stage.
    The older {"view": "private"} form is still honoured.
    """
    return state.get("private") is True or str(state.get("view", "") or "") in PRIVATE_VIEWS
MANUAL_STAGE_HOLD = timedelta(hours=12)


def resolve_mode(
    state: Mapping[str, Any],
    now_utc: datetime,
    schedule: ShowSchedule,
    policy: AuthorityPolicy,
    ticker_privacy_forced: bool = False,
) -> ModeDecision:
    """Decide the single operating mode.

    Priority: off > private rehearsal (explicit grant) > private room > forced standby > standby > manual
    public stage or rehearsal > nightly window > standby.
    """
    now_utc = _as_utc(now_utc)
    desired = str(state.get("desired", "off"))
    view = str(state.get("view", "auto") or "auto")
    if desired not in ("on", "test"):
        return ModeDecision(OperatingMode.OFF, f"desired={desired}", "none")
    if state.get("private_rehearsal") is not None:
        # M5. The state also carries "private": true and view "privacy" so that older versions (rollback)
        # read it as private or standby, never as the live stage.
        grant, err = RehearsalGrant.parse(state.get("private_rehearsal"))
        err = err or grant.problem(policy)
        if err:
            return ModeDecision(OperatingMode.PRIVATE, f"private_rehearsal_refused: {err}", "operator")
        now_ts = now_utc.timestamp()
        if now_ts < grant.until_epoch:
            start = datetime.fromtimestamp(grant.started_epoch, timezone.utc)
            end = datetime.fromtimestamp(grant.until_epoch, timezone.utc)
            return ModeDecision(OperatingMode.PRIVATE_REHEARSAL, "operator_private_rehearsal",
                                f"operator {grant.authorized_by}; subject {grant.subject}"
                                + (f"; consent {grant.consent_ref}" if grant.subject == "guest" else ""),
                                window=(start, end), view="privacy")
        # Time is up: capture ends; return to standby (never straight to the public stage).
        return ModeDecision(OperatingMode.STANDBY, "private_rehearsal_ended", "owner_programming")
    if is_private_state(state):
        # Never expires on its own: only an explicit operator command leaves private mode.
        return ModeDecision(OperatingMode.PRIVATE, "operator_private", "operator")
    if ticker_privacy_forced:
        return ModeDecision(OperatingMode.STANDBY, "ticker_privacy_mode", "owner_programming")
    if view in STANDBY_VIEWS and not standby_released(state, now_utc):
        return ModeDecision(OperatingMode.STANDBY, "operator_standby", "owner_programming")

    until = state.get("view_until")
    expired = False
    if until is not None:
        try:
            expired = now_utc.timestamp() >= float(until)
        except (TypeError, ValueError):
            expired = True
    if view == "rehearse" and not expired:
        end = datetime.fromtimestamp(float(until), timezone.utc) if until is not None else now_utc + MANUAL_STAGE_HOLD
        return ModeDecision(OperatingMode.PUBLIC_REHEARSAL, "operator_rehearse_public", "operator",
                            window=(now_utc - timedelta(seconds=5), end), view="stage")
    if view == "stage" and not expired:
        return ModeDecision(OperatingMode.PUBLIC_STAGE, "operator_stage", "operator",
                            window=(now_utc - timedelta(seconds=5), now_utc + MANUAL_STAGE_HOLD), view="stage")

    if policy.nightly_live_stage:
        win = schedule.current_window(now_utc)
        if win:
            return ModeDecision(OperatingMode.PUBLIC_STAGE, "nightly_live_window",
                                f"owner_standing_authorization ({OWNER_DECISION_REF})", window=win, view="stage")
        return ModeDecision(OperatingMode.STANDBY, "outside_nightly_window", "owner_programming")
    return ModeDecision(OperatingMode.STANDBY, "nightly_live_stage_disabled", "owner_programming")


def ticker_privacy_forced(ticker: Optional[Mapping[str, Any]]) -> bool:
    if not isinstance(ticker, Mapping):
        return False
    placeholder = ticker.get("privacy_placeholder")
    return ticker.get("privacy_mode") is True or (isinstance(placeholder, Mapping) and placeholder.get("enabled") is True)


# --------------------------------------------------------------------------- audited settings
HOT_RELOAD_PRIVACY_KEYS = ("mute_mic_in_privacy", "gate_mic_offstage", "offstage_mic_scale")


def privacy_weakening_settings(cfg: Optional[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Configuration values that relax a default privacy protection (audited at start-up)."""
    cfg = cfg or {}
    found = []
    if cfg.get("mute_mic_in_privacy") is False:
        found.append({"key": "mute_mic_in_privacy", "value": False,
                      "effect": "room microphone acquired during standby (mixed at 0.12x)"})
    if cfg.get("gate_mic_offstage") is False:
        found.append({"key": "gate_mic_offstage", "value": False,
                      "effect": "room microphone on air during the live stage even when nobody is framed"})
    try:
        scale = float(cfg.get("offstage_mic_scale", 0.0))
    except (TypeError, ValueError):
        scale = 0.0
    if scale > 0.0:
        found.append({"key": "offstage_mic_scale", "value": scale,
                      "effect": "room microphone partly on air when nobody is framed"})
    if cfg.get("operator_confirmation_required") is False:
        found.append({"key": "operator_confirmation_required", "value": False,
                      "effect": "largest face is auto-selected when two people are framed"})
    return found


def ignored_ticker_privacy_keys(ticker: Optional[Mapping[str, Any]]) -> List[str]:
    """ticker.json keys that used to hot-reload privacy settings; they are now ignored."""
    if not isinstance(ticker, Mapping):
        return []
    mixer = ticker.get("audio_mixer")
    if not isinstance(mixer, Mapping):
        return []
    return [k for k in HOT_RELOAD_PRIVACY_KEYS if k in mixer]


# --------------------------------------------------------------------------- operator subject selection
SELECT_RULES = ("largest", "left", "right", "center")


def choose_subject(boxes: Iterable[Any], rule: str, frame_width: float) -> Optional[Any]:
    """Pick one candidate by an explicit operator rule (boxes need x, width, area, center_x)."""
    boxes = list(boxes)
    if not boxes or rule not in SELECT_RULES:
        return None
    if rule == "largest":
        return max(boxes, key=lambda b: b.area)
    if rule == "left":
        return min(boxes, key=lambda b: b.center_x)
    if rule == "right":
        return max(boxes, key=lambda b: b.center_x)
    return min(boxes, key=lambda b: abs(b.center_x - frame_width / 2.0))


# --------------------------------------------------------------------------- audit log
class AuditLog:
    """Append-only JSON Lines audit trail. Never raises into the caller."""

    def __init__(self, path: os.PathLike, tz_name: str = DEFAULT_TZ):
        self.path = Path(path)
        self.tz_name = tz_name
        self._lock = threading.Lock()

    def record(self, event: str, **details: Any) -> Optional[Dict[str, Any]]:
        now = datetime.now(timezone.utc)
        entry = {"ts_utc": now.isoformat(timespec="seconds"),
                 "ts_local": now.astimezone(ZoneInfo(self.tz_name)).isoformat(timespec="seconds"),
                 "event": event, **details}
        try:
            line = json.dumps(entry, default=str, sort_keys=False) + "\n"
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
                    fh.flush()
                    os.fsync(fh.fileno())
            return entry
        except Exception:
            return None

    def tail(self, n: int = 20) -> List[Dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-n:]
        except OSError:
            return []
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return out


# --------------------------------------------------------------------------- house authorization snapshot
def house_snapshot_fields(decision: ModeDecision, now_utc: datetime) -> Optional[Dict[str, Any]]:
    """BookingSnapshot fields for a public mode, bound to the authorized interval.

    These are the owner's own authorization for house programming (the nightly window or a
    manual stage/rehearse command); they are not a performer's consent. Guest performers'
    consent must come from the booking system (M7). Returns None outside public modes.
    """
    if decision.mode not in PUBLIC_MODES or not decision.window:
        return None
    start, end = decision.window
    now_utc = _as_utc(now_utc)
    if end <= now_utc:
        return None
    kind = "nightly" if decision.reason == "nightly_live_window" else decision.reason.replace("operator_", "manual-")
    return {
        "booking_id": f"house-{kind}-{start.strftime('%Y%m%dT%H%M')}",
        "revision": 1,
        "slot_start_utc": min(start, now_utc - timedelta(seconds=1)),
        "slot_end_utc": end,
        "issued_at_utc": now_utc - timedelta(seconds=1),
        "expires_at_utc": end,
        "stage_seconds": max(1, int((end - min(start, now_utc)).total_seconds())),
        "privacy_class": "public",
        "checked_in": True,
        "live_consent": True,
        "tracking_consent": True,
        "capture_verified": True,
    }


@dataclass
class AuthorityState:
    """Snapshot written to status.json so the owner can see exactly what is allowed right now."""

    decision: ModeDecision
    authorities: Authorities
    policy: AuthorityPolicy
    schedule: ShowSchedule
    nvr_ack_epoch: Optional[float] = None
    weakening: List[Dict[str, Any]] = field(default_factory=list)

    def as_status(self, now_utc: datetime) -> Dict[str, Any]:
        nxt = self.schedule.next_window(now_utc) if self.policy.nightly_live_stage else None
        out = {
            **self.decision.as_dict(),
            "authorities": self.authorities.as_dict(),
            "schedule": self.schedule.describe(),
            "nightly_live_stage": self.policy.nightly_live_stage,
            "next_live_window_local": ([nxt[0].astimezone(self.schedule.tz).isoformat(timespec="minutes"),
                                        nxt[1].astimezone(self.schedule.tz).isoformat(timespec="minutes")]
                                       if nxt else None),
            "privacy_weakening_settings": self.weakening,
        }
        out["mode_label"] = MODE_LABELS.get(self.decision.mode, self.decision.mode.value)
        out["on_air"] = ("nothing (stream stopped)" if self.decision.mode == OperatingMode.OFF else
                         "room camera and microphone" if self.authorities.room_video and self.authorities.room_audio else
                         "room camera (wall sign), house programming" if self.authorities.room_video else
                         "house programming only (no room picture or sound)")
        if self.decision.mode in (OperatingMode.PRIVATE, OperatingMode.PRIVATE_REHEARSAL):
            out["nvr_independent_recording"] = (
                f"owner acknowledged at {datetime.fromtimestamp(self.nvr_ack_epoch, timezone.utc).isoformat(timespec='seconds')}"
                if self.nvr_ack_epoch else
                "NOT acknowledged: the NVR, camera SD card or cloud may still record the room independently")
        return out
