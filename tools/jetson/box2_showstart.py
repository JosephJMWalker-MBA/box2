"""Issue #14: show start readiness, output verification and truthful show-time wording.

Pure functions (no I/O). The control layer, the CLI, the Director Console and the stream use them.

* ``next_start_after``: the next scheduled start strictly after an instant. A house standby is written with
  this as its end (``view_until``), so the scheduled show starts unless the owner holds it. Private (SAFE
  HOLD), a private rehearsal and the ticker privacy flag never end on it.
* ``preflight``: what the authority kernel will decide at the next start, with the current state, and why.
  It changes nothing and invents nothing: a blocker is reported with the command that clears it.
* ``verify_output``: whether this device is actually putting the stage on air, from the stream's own
  status (not from the mode that was requested). Twitch itself is checked by a person (the runbook).
* ``countdown_words`` and ``effective_seasonal_theme``: the countdown never says SHOWTIME when the stage is
  not on air, and an expired seasonal theme is not shown.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

try:
    import box2_authority as A
except ImportError:  # pragma: no cover - imported as a package
    from tools.jetson import box2_authority as A  # type: ignore

STATUS_FRESH_S = 10.0          # status.json is rewritten every second while the stream runs
START_DEADLINE_S = 30.0        # a requested public stage must be verified on air within this time
PUBLIC_MODE_VALUES = tuple(m.value for m in A.PUBLIC_MODES)

READY, BLOCKED, LIVE, STARTING, DELAYED, NOT_VERIFIED, NO_SHOW = (
    "READY", "BLOCKED", "LIVE", "STARTING", "DELAYED", "NOT VERIFIED", "NO SHOW SCHEDULED")


# --------------------------------------------------------------------------- schedule helpers
def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def next_start_after(schedule: "A.ShowSchedule", now_utc: datetime, horizon_days: int = 400) -> Optional[datetime]:
    """UTC start of the first scheduled window that begins strictly after ``now_utc`` (DST-safe)."""
    now_utc = _utc(now_utc)
    day = now_utc.astimezone(schedule.tz).date()
    for i in range(horizon_days):
        win = schedule.window_starting(day + timedelta(days=i))
        if win and win[0] > now_utc:
            return win[0]
    return None


def standby_bound(schedule: "A.ShowSchedule", policy: "A.AuthorityPolicy", now_utc: datetime) -> Optional[float]:
    """``view_until`` for a house standby written now: the next scheduled start, or None (holds) when the
    nightly live stage is switched off."""
    if not policy.nightly_live_stage:
        return None
    nxt = next_start_after(schedule, now_utc)
    return nxt.timestamp() if nxt else None


def local_hm(schedule: "A.ShowSchedule", epoch: Optional[float]) -> str:
    if epoch is None:
        return "?"
    t = datetime.fromtimestamp(float(epoch), timezone.utc).astimezone(schedule.tz)
    return t.strftime("%a %b %d %I:%M %p %Z").replace(" 0", " ")


# --------------------------------------------------------------------------- preflight
def _grant(state: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    g = state.get("private_rehearsal")
    return g if isinstance(g, dict) else None


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def simulate_until(state: Mapping[str, Any], at_utc: datetime, schedule: "A.ShowSchedule",
                   policy: "A.AuthorityPolicy") -> Dict[str, Any]:
    """The state as the services will have left it at ``at_utc`` without anyone acting: a private rehearsal
    grant that has ended by then has been cleared by the capture service to a house standby bounded at the
    next start after its end (exactly what ``box2_capture`` writes)."""
    st = dict(state)
    g = _grant(st)
    until = _num(g.get("until_epoch")) if g else None
    if g is not None and until is not None and until <= _utc(at_utc).timestamp():
        st.pop("private_rehearsal", None)
        st.pop("private", None)
        st["view"] = "privacy"
        b = standby_bound(schedule, policy, datetime.fromtimestamp(until, timezone.utc))
        if b is None:
            st.pop("view_until", None)
        else:
            st["view_until"] = b
    return st


BLOCKER_TEXT = {
    "stream_off": ("The stream is OFF.", "box2-stream show arm  (turns the stream on; standby until the show)"),
    "bandwidth_test": ("The stream is in Twitch bandwidth-test mode: viewers see nothing.",
                       "box2-stream on"),
    "schedule_disabled": ("The nightly live stage is switched off in config.json (nightly_live_stage).",
                          "owner decision: config.json; or open the stage by hand with box2-stream show start"),
    "ticker_privacy": ("ticker.json has the privacy flag on (privacy_mode or privacy_placeholder.enabled).",
                       "owner decision: turn the ticker privacy flag off; nothing overrides it"),
    "safe_hold": ("SAFE HOLD (private) is on. It never ends on a timer.",
                  "at showtime: box2-stream show start   (or now: box2-stream show end = standby until the show)"),
    "standby_no_end": ("Standby has no end time (set before this fix, or unreadable). It would hold the show.",
                       "box2-stream show arm"),
    "standby_held": ("Standby is held past the scheduled start.", "box2-stream show arm"),
    "rehearsal_past_start": ("A private rehearsal is authorized past the scheduled start. Nothing goes public "
                             "while it runs, and afterwards standby holds until the next night.",
                             "when it is over: box2-stream show start"),
    "rehearsal_refused": ("A private rehearsal request was refused; the room stays private.",
                          "box2-stream show start (at showtime)"),
    "rehearsal_not_cleared": ("An ended private rehearsal is still in state.json (the capture service has not "
                              "cleared it: is the stream service running?).", "box2-stream show start (at showtime)"),
    "stream_service_down": ("The stream service is not writing status.json.",
                            "systemctl --user status box2-stream   (a restart is an owner decision)"),
    "stream_recovering": ("The stream service is recovering from an error.",
                          "journalctl --user -u box2-stream -n 50"),
}


def _blocker(code: str, detail: str = "") -> Dict[str, str]:
    text, fix = BLOCKER_TEXT[code]
    return {"code": code, "text": text + (f" {detail}" if detail else ""), "fix": fix}


def _decision_blockers(decision: "A.ModeDecision", st: Mapping[str, Any], start: Optional[datetime],
                       schedule: "A.ShowSchedule") -> List[Dict[str, str]]:
    r = decision.reason
    out: List[Dict[str, str]] = []
    if decision.mode == A.OperatingMode.OFF:
        out.append(_blocker("stream_off"))
    elif r == "operator_private":
        out.append(_blocker("safe_hold"))
    elif r == "operator_standby":
        until = _num(st.get("view_until"))
        if until is None:
            out.append(_blocker("standby_no_end"))
        else:
            out.append(_blocker("standby_held", f"Standby ends {local_hm(schedule, until)}."))
    elif r == "operator_private_rehearsal":
        g = _grant(st) or {}
        out.append(_blocker("rehearsal_past_start", f"It ends {local_hm(schedule, _num(g.get('until_epoch')))}."))
    elif r.startswith("private_rehearsal_refused"):
        out.append(_blocker("rehearsal_refused", r))
    elif r == "private_rehearsal_ended":
        out.append(_blocker("rehearsal_not_cleared"))
    elif r == "ticker_privacy_mode":
        out.append(_blocker("ticker_privacy"))
    elif r == "nightly_live_stage_disabled":
        out.append(_blocker("schedule_disabled"))
    return out


def service_blockers(status: Optional[Mapping[str, Any]], status_age_s: Optional[float]) -> List[Dict[str, str]]:
    if not status or status_age_s is None or status_age_s > STATUS_FRESH_S or status.get("state") in (None, "off", "stopped"):
        age = "missing" if status_age_s is None else f"{status_age_s:.0f} s old"
        return [_blocker("stream_service_down", f"(status.json {age})")]
    if status.get("state") == "recovering":
        return [_blocker("stream_recovering", str(status.get("last_error") or ""))]
    if status.get("state") == "testing":
        return [_blocker("bandwidth_test")]
    return []


def verify_output(status: Optional[Mapping[str, Any]], status_age_s: Optional[float],
                  prev_frame: Optional[int] = None) -> Dict[str, Any]:
    """Is the public stage actually on air from this device? Uses only what the stream reports it is doing.

    ``prev_frame``: an earlier ``frame`` count; when given, the encoder must have advanced since."""
    problems: List[str] = []
    st = status or {}
    if not status or status_age_s is None or status_age_s > STATUS_FRESH_S:
        problems.append("stream status is stale or missing (service down or hung)")
    else:
        if st.get("state") != "live":
            problems.append(f"stream state is {st.get('state')!r}, not 'live'"
                            + (f" ({st.get('last_error')})" if st.get("last_error") else ""))
        if st.get("operating_mode") not in PUBLIC_MODE_VALUES:
            reason = (st.get("authority") or {}).get("reason")
            problems.append(f"operating mode on the device is {st.get('operating_mode')!r} ({reason})")
        if st.get("view") != "stage":
            problems.append(f"on-air view is {st.get('view')!r}, not the stage")
        show = st.get("show") if isinstance(st.get("show"), dict) else {}
        if show and show.get("room_frames") is False:
            problems.append("the stage camera is not delivering pictures (house card on air)")
        ptz = st.get("ptz") if isinstance(st.get("ptz"), dict) else {}
        if ptz and ptz.get("target") == "stage" and ptz.get("ok") is False:
            problems.append("the camera did not confirm the stage preset")
        frame = st.get("frame")
        if prev_frame is not None and isinstance(frame, int) and frame <= prev_frame:
            problems.append("the encoder is not advancing (no new frames sent)")
    return {"verified": not problems, "problems": problems}


def preflight(state: Mapping[str, Any], now_utc: datetime, schedule: "A.ShowSchedule",
              policy: "A.AuthorityPolicy", ticker_privacy_forced: bool,
              status: Optional[Mapping[str, Any]] = None, status_age_s: Optional[float] = None) -> Dict[str, Any]:
    """Read-only answer to "will the show start, and is it on air?"."""
    now_utc = _utc(now_utc)
    now_dec = A.resolve_mode(state, now_utc, schedule, policy, ticker_privacy_forced)
    cur = schedule.current_window(now_utc) if policy.nightly_live_stage else None
    nxt = cur or (next_start_after(schedule, now_utc) and schedule.next_window(now_utc))
    out: Dict[str, Any] = {
        "now_mode": now_dec.mode.value, "now_reason": now_dec.reason,
        "phase": "open" if cur else ("scheduled" if (nxt and policy.nightly_live_stage) else "none"),
        "window_local": ([w.astimezone(schedule.tz).isoformat(timespec="minutes") for w in nxt] if nxt else None),
        "blockers": [], "problems": [],
    }
    svc = service_blockers(status, status_age_s)
    if cur:
        if now_dec.mode in A.PUBLIC_MODES:
            v = verify_output(status, status_age_s)
            out["problems"] = v["problems"]
            out["verdict"] = LIVE if v["verified"] else NOT_VERIFIED
        else:
            out["blockers"] = _decision_blockers(now_dec, state, cur[0], schedule) + svc
            out["verdict"] = DELAYED
        return out
    if out["phase"] == "none":
        out["blockers"] = _decision_blockers(now_dec, state, None, schedule)
        out["verdict"] = NO_SHOW
        return out
    start = nxt[0]
    at = start + timedelta(seconds=1)
    sim = simulate_until(state, at, schedule, policy)
    pred = A.resolve_mode(sim, at, schedule, policy, ticker_privacy_forced)
    out["at_start_mode"], out["at_start_reason"] = pred.mode.value, pred.reason
    blockers = [] if pred.mode in A.PUBLIC_MODES else _decision_blockers(pred, sim, start, schedule)
    if pred.mode not in A.PUBLIC_MODES and not blockers:
        blockers = [{"code": "not_public", "text": f"At the start the mode would be {pred.mode.value} "
                                                   f"({pred.reason}).", "fix": "box2-stream show status"}]
    if str(state.get("desired")) == "test":
        blockers.append(_blocker("bandwidth_test"))
    elif now_dec.mode != A.OperatingMode.OFF:
        blockers += [b for b in svc if b["code"] != "bandwidth_test"]
    out["blockers"] = blockers
    out["verdict"] = READY if not blockers else BLOCKED
    return out


def preflight_lines(pf: Mapping[str, Any]) -> List[str]:
    lines = [f"SHOW: {pf['verdict']}"]
    if pf.get("window_local"):
        lines.append(f"  window: {pf['window_local'][0]} to {pf['window_local'][1]}"
                     + ("  (open now)" if pf.get("phase") == "open" else ""))
    lines.append(f"  now: {pf['now_mode']} ({pf['now_reason']})")
    if pf.get("at_start_mode"):
        lines.append(f"  at the start: {pf['at_start_mode']} ({pf['at_start_reason']})")
    for b in pf.get("blockers", []):
        lines.append(f"  BLOCKER {b['code']}: {b['text']}")
        lines.append(f"    fix: {b['fix']}")
    for p in pf.get("problems", []):
        lines.append(f"  NOT VERIFIED: {p}")
    if pf["verdict"] == LIVE:
        lines.append("  This device is putting the stage on air. Confirm on Twitch from a phone (not this network).")
    return lines


# --------------------------------------------------------------------------- truthful wording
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


def effective_seasonal_theme(theme: str, today: date) -> str:
    """A seasonal theme outside its window is shown as classic (Black Friday ended Dec 1 in 2026)."""
    win = theme_window(theme, today.year)
    if win is None or win[0] <= today <= win[1]:
        return theme
    return "classic"


def countdown_words(rem_sec: int, start_hour: int = 21, start_minute: int = 0) -> Tuple[str, str]:
    """(big text, sub line) for the standby countdown card. The card is only drawn while the stage is NOT on
    air, so at or after the start it says the show is delayed, never SHOWTIME."""
    if rem_sec <= 0:
        return "SHOW DELAYED", "PLEASE STAND BY  •  CANTON REFINERY"
    h12 = (start_hour % 12) or 12
    ampm = "PM" if start_hour >= 12 else "AM"
    return "", f"SCHEDULED {h12}:{start_minute:02d} {ampm} ET  •  CANTON REFINERY"


THEME_WORDS = {"black_friday": ("black friday", "cyber monday"), "thanksgiving": ("thanksgiving",)}


def mentions_retired_theme(text: str, today: date) -> bool:
    """True when ``text`` names a seasonal theme that is outside its window today (e.g. a hand-set
    "BLACK FRIDAY | STANDBY" badge in December)."""
    low = str(text or "").lower()
    return any(w in low for theme, words in THEME_WORDS.items() for w in words
               if effective_seasonal_theme(theme, today) == "classic")
