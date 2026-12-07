"""BOX2 deterministic command layer (milestone M5).

The owner's commands live here once, and the CLI (``box2_stream.py <command>``), the Director Console
and the capture controller all use them. There is no second control path. Every command:

* changes ``state.json`` under a file lock (atomic write, fsync);
* is written to ``audit.jsonl`` with its origin (``cli`` or ``console``) and operator;
* is enforced by the stream service through the M2/M5 authority kernel within half a second.

Private rehearsal is stored as ``{"view": "privacy", "private": true, "private_rehearsal": {...}}``:
the M5 service reads the grant; an M2 service (rollback) reads ``private`` and captures nothing; a
pre-M2 service reads ``privacy`` as standby. No older version can read it as the public stage.
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

try:
    import box2_authority
    import box2_profiles
    import box2_sessions
    import box2_showstart
except ImportError:  # pragma: no cover - package-style import
    from tools.jetson import box2_authority, box2_profiles, box2_sessions, box2_showstart  # type: ignore

M = box2_authority.OperatingMode
SSD_ROOT = Path("/mnt/ssd")
STATUS_STALE_S = 15.0       # status.json older than this: the stream service is not running
HEARTBEAT_STALE_S = 10.0    # capture heartbeat older than this: no recorder is attached


class CommandError(Exception):
    """A refused command. The message is meant for the owner."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- files
def read_json(path: os.PathLike) -> Dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def write_json_atomic(path: os.PathLike, value: Any, mode: int = 0o644) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(value, indent=1, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class Paths:
    home: Path
    config: Path
    state: Path
    status: Path
    audit: Path
    ticker: Path
    capture_status: Path
    console_secret: Path

    @classmethod
    def from_home(cls, home: Optional[os.PathLike] = None) -> "Paths":
        home = Path(home or os.environ.get("BOX2_HOME") or CODE_DIR).expanduser()
        return cls(home=home, config=home / "config.json", state=home / "state.json", status=home / "status.json",
                   audit=home / "audit.jsonl", ticker=home / "ticker.json",
                   capture_status=home / "capture_status.json", console_secret=home / "console_auth.json")

    def cfg(self) -> Dict[str, Any]:
        return read_json(self.config)

    def sessions_dir(self, cfg: Optional[Dict[str, Any]] = None) -> Path:
        sess = (cfg if cfg is not None else self.cfg()).get("sessions", {})
        sess = sess if isinstance(sess, dict) else {}
        if sess.get("dir"):
            return Path(str(sess["dir"])).expanduser()
        return (SSD_ROOT / "box2-sessions") if SSD_ROOT.exists() else (self.home / "sessions")

    def clip_base(self, cfg: Optional[Dict[str, Any]] = None) -> Path:
        cfg = cfg if cfg is not None else self.cfg()
        if cfg.get("clip_dir"):
            return Path(str(cfg["clip_dir"])).expanduser()
        return (SSD_ROOT / "box2-clips") if SSD_ROOT.exists() else (self.home / "clips")


def session_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    sess = cfg.get("sessions", {}) if isinstance(cfg.get("sessions"), dict) else {}
    rehearsal = cfg.get("private_rehearsal", {}) if isinstance(cfg.get("private_rehearsal"), dict) else {}
    return {
        "segment_seconds": max(2, int(sess.get("segment_seconds", 60))),
        "min_free_gb_to_start": float(sess.get("min_free_gb_to_start", 4.0)),
        "stop_free_gb": float(sess.get("stop_free_gb", 1.5)),
        "cancelled_retention_hours": float(sess.get("cancelled_retention_hours", 24.0)),
        "source_stream": str(sess.get("source_stream", cfg.get("nvr_stream", "sub"))),
        "audio_bitrate": str(sess.get("audio_bitrate", "128k")),
        "default_minutes": float(rehearsal.get("default_minutes", 60)),
        "public_autorecord": bool(sess.get("public_autorecord", False)),
    }


def disk_free_gb(path: os.PathLike) -> float:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free / 1e9
    except OSError:
        return 0.0


@contextmanager
def state_lock(paths: Paths) -> Iterator[None]:
    paths.home.mkdir(parents=True, exist_ok=True)
    with open(paths.home / ".state.lock", "a+") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def read_state(paths: Paths) -> Dict[str, Any]:
    return read_json(paths.state)


def mutate_state(paths: Paths, fn: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]) -> Dict[str, Any]:
    """Read-modify-write state.json under the lock. ``fn`` edits the dict in place or returns a new one."""
    with state_lock(paths):
        cur = read_state(paths)
        new = fn(cur)
        cur = new if isinstance(new, dict) else cur
        cur = {k: v for k, v in cur.items() if v is not None}
        cur["set"] = time.strftime("%Y-%m-%d %H:%M:%S")
        write_json_atomic(paths.state, cur)
        return cur


def update_state(paths: Paths, **updates: Any) -> Dict[str, Any]:
    def apply(cur):
        for k, v in updates.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
    return mutate_state(paths, apply)


def current_decision(paths: Paths, now_utc: Optional[datetime] = None, state: Optional[Dict[str, Any]] = None,
                     cfg: Optional[Dict[str, Any]] = None, ticker: Optional[Dict[str, Any]] = None):
    cfg = cfg if cfg is not None else paths.cfg()
    schedule = box2_authority.ShowSchedule.from_config(cfg)
    policy = box2_authority.AuthorityPolicy.from_config(cfg)
    st = state if state is not None else read_state(paths)
    tk = ticker if ticker is not None else read_json(paths.ticker)
    decision = box2_authority.resolve_mode(st, now_utc or datetime.now(timezone.utc), schedule, policy,
                                           ticker_privacy_forced=box2_authority.ticker_privacy_forced(tk))
    return decision, box2_authority.authorities_for(decision.mode, policy), schedule, policy


def active_request(state: Dict[str, Any]) -> Optional[Tuple[str, str, Dict[str, Any]]]:
    """(kind, session_id, raw request) of the capture the operator asked for, or None."""
    g = state.get("private_rehearsal")
    if g is not None:
        sid = str(g.get("session_id") or "") if isinstance(g, dict) else ""
        return box2_sessions.KIND_PRIVATE_REHEARSAL, sid, g if isinstance(g, dict) else {}
    r = state.get("public_recording")
    if isinstance(r, dict) and r.get("session_id"):
        return box2_sessions.KIND_PUBLIC_PERFORMANCE, str(r["session_id"]), r
    return None


def open_store(paths: Paths, cfg: Optional[Dict[str, Any]] = None) -> "box2_sessions.SessionStore":
    d = paths.sessions_dir(cfg)
    return box2_sessions.SessionStore(d / "sessions.db", d)


def service_alive(paths: Paths, now: Optional[float] = None) -> bool:
    try:
        age = (now or time.time()) - paths.status.stat().st_mtime
    except OSError:
        return False
    return age <= STATUS_STALE_S and read_json(paths.status).get("state") not in ("off", None)


def capture_alive(paths: Paths, now: Optional[float] = None) -> bool:
    cap = read_json(paths.capture_status)
    return (now or time.time()) - float(cap.get("updated_epoch") or 0) <= HEARTBEAT_STALE_S


def house_standby_until(paths: Paths, now_epoch: float, cfg: Optional[Dict[str, Any]] = None) -> Optional[float]:
    """Issue #14: the end of a house standby written now = the next scheduled start (None: holds)."""
    cfg = cfg if cfg is not None else paths.cfg()
    return box2_showstart.standby_bound(box2_authority.ShowSchedule.from_config(cfg),
                                        box2_authority.AuthorityPolicy.from_config(cfg),
                                        datetime.fromtimestamp(now_epoch, timezone.utc))


def read_status_with_age(paths: Paths, now_epoch: float) -> Tuple[Dict[str, Any], Optional[float]]:
    try:
        age = now_epoch - paths.status.stat().st_mtime
    except OSError:
        return {}, None
    return read_json(paths.status), age


# --------------------------------------------------------------------------- command layer
VIEW_MESSAGES = {
    "on": "Going live (uninterrupted broadcast + nightly stage schedule): streaming to Twitch.",
    "test": "Twitch bandwidth test: the Orin streams to Twitch without going live.",
    "off": "Stream off.",
    "standby": ('STANDBY: house programming on air; the room camera stays on, framed on the BOX 2 wall sign '
                '(preset 17), with the parking-lot picture-in-picture. For no room camera or microphone at all, '
                'run "box2-stream private". Run "box2-stream auto" to resume the schedule.'),
    "private": ('PRIVATE: the room camera and microphone are not acquired and nothing from the room goes on air or '
                'into the SSD ring. House programming (music, ticker, countdown, parking lot) stays on air. '
                'Private mode never ends on a timer: run "box2-stream auto" (or stage/rehearse) to leave it.'),
    "stage": ('PUBLIC STAGE: stage camera (preset 16), Stage Director and stage mic ON AIR. '
              'Run "box2-stream auto" to resume the schedule.'),
}
VIEW_ALIASES = {"done": "auto", "privacy": "standby", "brb": "standby"}


class Control:
    """The owner's commands. ``origin`` is 'cli' or 'console'; ``operator`` names who acted."""

    def __init__(self, paths: Optional[Paths] = None, origin: str = "cli", operator: str = "owner",
                 clock: Callable[[], float] = time.time, wait_s: float = 8.0):
        self.paths = paths or Paths.from_home()
        self.origin = origin
        self.operator = operator
        self.clock = clock
        self.wait_s = wait_s
        self._store = None

    @property
    def cfg(self) -> Dict[str, Any]:
        return self.paths.cfg()

    @property
    def store(self) -> "box2_sessions.SessionStore":
        if self._store is None:
            self._store = open_store(self.paths)
        return self._store

    def audit(self, command: str, **details: Any) -> None:
        box2_authority.AuditLog(self.paths.audit).record("operator_command", command=command, origin=self.origin,
                                                         operator=self.operator, **details)

    @staticmethod
    def ended_note(s: Dict[str, Any], label: str = "Session") -> str:
        """One line on how a session ended; says plainly when nothing was recorded."""
        if s.get("state") == box2_sessions.FAILED:
            return f"{label} {s['id']} ended: NOTHING WAS RECORDED ({s.get('end_reason') or 'no media'})."
        return f"{label} {s['id']} finished (recording kept; transcript {s.get('transcript_state', '?')})."

    def _live_desired(self, st: Dict[str, Any]) -> str:
        cur = st.get("desired", "off")
        return cur if cur in ("on", "test") else "on"

    # ----- views ---------------------------------------------------------------------------------
    def set_view(self, command: str, extra: Optional[Dict[str, Any]] = None, quiet_audit: bool = False,
                 audit_as: Optional[str] = None) -> str:
        """auto/done, standby/privacy/brb, private, stage, on/test/off. Ends any private rehearsal first
        (its recording is finished and kept)."""
        command = VIEW_ALIASES.get(command, command)
        if command not in ("auto", "standby", "private", "stage", "on", "test", "off"):
            raise CommandError(f"unknown view command {command!r}")
        ended = self._end_rehearsal_for_view_change(command)
        st = read_state(self.paths)
        desired = command if command in ("on", "test", "off") else self._live_desired(st)
        view = {"auto": "auto", "on": "auto", "test": "auto", "off": "auto", "standby": "privacy",
                "private": "privacy", "stage": "stage"}[command]
        updates: Dict[str, Any] = {"desired": desired, "view": view, "view_until": None,
                                   "private": True if command == "private" else None, "private_rehearsal": None}
        if command == "standby":
            updates["view_until"] = house_standby_until(self.paths, self.clock())
        updates.update(extra or {})
        update_state(self.paths, **updates)
        if not quiet_audit:
            self.audit(audit_as or command, **({"ended_session": ended["id"]} if ended else {}))
        if command == "auto":
            decision, auths, schedule, _ = current_decision(self.paths)
            msg = (f'Auto schedule ON (live stage {schedule.describe()}; standby otherwise). '
                   f'Now: {describe_mode(decision, auths)}.')
        elif command == "standby":
            msg = self._standby_message(updates.get("view_until"))
        else:
            msg = VIEW_MESSAGES[command]
        if ended:
            msg = self.ended_note(ended, "Private rehearsal") + " " + msg
        note = self.sync_program(f"operator changed mode ({command})")
        return msg + (f" {note}" if note else "")

    def rehearse_public(self, minutes: float) -> str:
        ended = self._end_rehearsal_for_view_change("rehearse")
        until_ts = self.clock() + max(5.0, minutes * 60.0)
        st = read_state(self.paths)
        update_state(self.paths, desired=self._live_desired(st), view="rehearse", view_until=until_ts,
                     manual_set_start_epoch=self.clock(), private=None, private_rehearsal=None)
        self.audit("rehearse", public=True, minutes=minutes, until_epoch=round(until_ts, 1),
                   **({"ended_session": ended["id"]} if ended else {}))
        until_str = box2_sessions.local_time(until_ts, "%I:%M %p").lstrip("0")
        self.sync_program("operator started a public rehearsal")
        return ((self.ended_note(ended, "Private rehearsal") + " " if ended else "") +
                f'PUBLIC REHEARSAL until {until_str}: the stage camera and microphone are ON AIR to Twitch '
                '(background music quiet). For a rehearsal that is NOT broadcast, use '
                '"box2-stream rehearse --private". Run "box2-stream done" when finished.')

    def _end_rehearsal_for_view_change(self, command: str) -> Optional[Dict[str, Any]]:
        st = read_state(self.paths)
        req = active_request(st)
        if not req or req[0] != box2_sessions.KIND_PRIVATE_REHEARSAL:
            return None
        sid = req[1]
        update_state(self.paths, private_rehearsal=None)
        return self._await_or_finish(sid, reason=f"operator changed mode ({command})") or {"id": sid}

    # ----- private rehearsal ---------------------------------------------------------------------
    def rehearsal_start(self, minutes: Optional[float] = None, title: str = "", guest_consent: str = "",
                        program: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], str]:
        cfg = self.cfg
        settings = session_settings(cfg)
        policy = box2_authority.AuthorityPolicy.from_config(cfg)
        if not policy.private_rehearsal:
            raise CommandError("Private rehearsal is switched off in config.json (private_rehearsal.enabled).")
        st = read_state(self.paths)
        if st.get("desired") not in ("on", "test"):
            raise CommandError("The stream is off. Private rehearsal records while the stream service keeps house "
                               "programming on air. Run \"box2-stream on\" first (it follows the nightly schedule; "
                               "the rehearsal itself is never broadcast).")
        req = active_request(st)
        if req:
            raise CommandError(f"A session is already active ({req[1]}). Finish or cancel it first.")
        minutes = float(minutes if minutes is not None else settings["default_minutes"])
        if not 1 <= minutes <= policy.private_rehearsal_max_minutes:
            raise CommandError(f"Choose 1 to {policy.private_rehearsal_max_minutes} minutes "
                               "(private_rehearsal.max_minutes in config.json).")
        sdir = self.paths.sessions_dir(cfg)
        free = disk_free_gb(sdir)
        if free < settings["min_free_gb_to_start"]:
            raise CommandError(f"Only {free:.1f} GB free for sessions in {sdir}; at least "
                               f"{settings['min_free_gb_to_start']:.1f} GB is needed to start. Nothing was recorded.")
        subject, consent = ("guest", guest_consent.strip()) if guest_consent.strip() else ("owner", "")
        now = self.clock()
        until = now + minutes * 60.0
        session = self.store.create_session(
            box2_sessions.KIND_PRIVATE_REHEARSAL, title=title, subject=subject, consent_ref=consent,
            authorized_by=self.operator, origin=self.origin, planned_end_epoch=until,
            transcribe=policy.session_transcription, now=now,
            authority={"mode": M.PRIVATE_REHEARSAL.value, "grant_minutes": minutes, "broadcast": "house programming only"},
            provenance={"program": program} if program else None)
        grant = {"session_id": session["id"], "started_epoch": now, "until_epoch": until, "subject": subject,
                 "consent_ref": consent, "authorized_by": self.operator, "origin": self.origin}
        update_state(self.paths, desired=st.get("desired"), view="privacy", private=True, view_until=None,
                     private_rehearsal=grant)
        self.audit("rehearse", private=True, session_id=session["id"], minutes=minutes, subject=subject,
                   **({"consent_ref": consent} if consent else {}))
        self.sync_program("operator started a private rehearsal")  # a public program leaves the air
        until_str = box2_sessions.local_time(until, "%I:%M %p").lstrip("0")
        msg = (f"PRIVATE REHEARSAL {session['id']} until {until_str}: the stage camera's picture and sound are "
               "recorded ON THIS DEVICE ONLY" + (" and transcribed" if policy.session_transcription else "") +
               ". Nothing from the room goes on air; Twitch keeps showing house programming. "
               "Finish: \"box2-stream finish\"; cancel: \"box2-stream cancel\".")
        if not service_alive(self.paths):
            msg += (" WARNING: the stream service does not look like it is running, so recording has not started; "
                    "it starts when the service runs.")
        return session, msg

    def _await_or_finish(self, session_id: str, reason: str) -> Dict[str, Any]:
        """After a request ends: let the running recorder finalize; if no recorder is attached, finalize here."""
        deadline = time.monotonic() + (self.wait_s if capture_alive(self.paths) else 0.0)
        while True:
            s = self.store.get(session_id)
            if s is None or s["state"] not in box2_sessions.ACTIVE_STATES:
                return s or {}
            if time.monotonic() >= deadline:
                return self.store.finish(session_id, reason)
            time.sleep(0.2)

    def finish(self, then: str = "standby") -> Tuple[Dict[str, Any], str]:
        if then not in ("standby", "auto", "private"):
            raise CommandError("--then must be standby, auto or private")
        st = read_state(self.paths)
        req = active_request(st)
        if not req:
            orphans = self.store.active_sessions()
            if not orphans:
                raise CommandError("No private rehearsal or recording is active.")
            s = self.store.finish(orphans[0]["id"], "operator finish (no active request)")
            self.audit("finish", session_id=s["id"])
            return s, f"Session {s['id']} closed."
        kind, sid, _ = req
        if kind == box2_sessions.KIND_PRIVATE_REHEARSAL:
            view = {"standby": "privacy", "auto": "auto", "private": "privacy"}[then]
            update_state(self.paths, private_rehearsal=None, view=view,
                         view_until=house_standby_until(self.paths, self.clock()) if then == "standby" else None,
                         private=True if then == "private" else None)
        else:
            update_state(self.paths, public_recording=None)
        s = self._await_or_finish(sid, "operator finish")
        self.audit("finish", session_id=sid, then=then if kind == box2_sessions.KIND_PRIVATE_REHEARSAL else None)
        pnote = self.sync_program("session finished")
        pnote = f" {pnote}" if pnote else ""
        summary = self.store.summary(s)
        after = {"standby": "Standby (wall sign) is on air until the next scheduled show.",
                 "auto": "Following the nightly schedule.",
                 "private": "Private room: no room camera or microphone."}[then] \
            if kind == box2_sessions.KIND_PRIVATE_REHEARSAL else "The public stage continues."
        if s["state"] == box2_sessions.FAILED:
            return s, (f"{self.ended_note(s, 'Session')} {after} "
                       f"\"box2-stream sessions show {sid}\" lists what happened.{pnote}")
        return s, (f"Finished {sid}: {box2_sessions.hms(summary['recorded_s'])} recorded in {summary['segments']} "
                   f"segment(s); transcript {summary['transcript_state']}. {after} "
                   f"Keep it with \"box2-stream save {sid}\".{pnote}")

    def cancel(self) -> Tuple[Dict[str, Any], str]:
        st = read_state(self.paths)
        req = active_request(st)
        if not req:
            raise CommandError("No private rehearsal or recording is active.")
        kind, sid, _ = req
        if kind == box2_sessions.KIND_PRIVATE_REHEARSAL:
            update_state(self.paths, private_rehearsal=None, view="privacy", private=None,
                         view_until=house_standby_until(self.paths, self.clock()))
        else:
            update_state(self.paths, public_recording=None)
        self._await_or_finish(sid, "operator cancel")
        s = self.store.cancel(sid)
        pnote = self.sync_program("session cancelled")
        hours = session_settings(self.cfg)["cancelled_retention_hours"]
        self.audit("cancel", session_id=sid)
        return s, (f"Cancelled {sid}. Its media is removed after {hours:g} hours; until then "
                   f"\"box2-stream sessions restore {sid}\" brings it back." + (f" {pnote}" if pnote else ""))

    def save(self, session_id: Optional[str] = None, title: Optional[str] = None,
             notes: Optional[str] = None) -> Tuple[Dict[str, Any], str]:
        sid = session_id or self._latest_closed()
        try:
            s = self.store.save(sid, title=title, notes=notes)
        except (KeyError, ValueError) as exc:
            raise CommandError(str(exc).strip("'"))
        self.audit("save", session_id=sid)
        return s, f"Saved {sid}" + (f" as \"{s['title']}\"" if s["title"] else "") + ". It is kept until you delete it."

    def _latest_closed(self) -> str:
        for s in self.store.list_sessions(limit=20):
            if s["state"] in (box2_sessions.FINISHED, box2_sessions.SAVED):
                return s["id"]
        raise CommandError("No finished session to save.")

    # ----- public recording ----------------------------------------------------------------------
    def record_start(self, title: str = "", program: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], str]:
        decision, auths, _, policy = current_decision(self.paths)
        if decision.mode not in box2_authority.PUBLIC_MODES:
            raise CommandError(f"Recording a public performance needs a public mode; now: "
                               f"{box2_authority.MODE_LABELS.get(decision.mode)}. For a rehearsal that is not "
                               "broadcast, use \"box2-stream rehearse --private\".")
        if not auths.session_capture:
            raise CommandError("Public session capture is switched off in config.json (sessions.public_capture).")
        st = read_state(self.paths)
        if active_request(st):
            raise CommandError("A session is already active. Finish it first.")
        sdir = self.paths.sessions_dir()
        settings = session_settings(self.cfg)
        free = disk_free_gb(sdir)
        if free < settings["min_free_gb_to_start"]:
            raise CommandError(f"Only {free:.1f} GB free for sessions; nothing was recorded.")
        now = self.clock()
        session = self.store.create_session(
            box2_sessions.KIND_PUBLIC_PERFORMANCE, title=title, authorized_by=self.operator, origin=self.origin,
            transcribe=policy.session_transcription, now=now,
            authority={"mode": decision.mode.value, "reason": decision.reason, "authorization": decision.authorization},
            provenance={"program": program} if program else None)
        update_state(self.paths, public_recording={"session_id": session["id"], "started_epoch": now,
                                                   "authorized_by": self.operator, "origin": self.origin})
        self.audit("record_start", session_id=session["id"])
        return session, (f"RECORDING public performance {session['id']} (the stage camera's own picture "
                         "and sound, without overlays, on this device). It stops with \"box2-stream record stop\" or when the public mode ends.")

    def record_stop(self) -> Tuple[Dict[str, Any], str]:
        st = read_state(self.paths)
        req = active_request(st)
        if not req or req[0] != box2_sessions.KIND_PUBLIC_PERFORMANCE:
            raise CommandError("No public recording is active.")
        return self.finish()

    def restore_standby(self) -> str:
        st = read_state(self.paths)
        notes = []
        req = active_request(st)
        if req:
            if req[0] == box2_sessions.KIND_PUBLIC_PERFORMANCE:
                update_state(self.paths, public_recording=None)
            else:
                update_state(self.paths, private_rehearsal=None)
            s = self._await_or_finish(req[1], "restore standby") or {"id": req[1]}
            notes.append(self.ended_note(s))
        msg = self.set_view("standby", quiet_audit=True)
        self.audit("restore-standby", **({"ended_session": req[1]} if req else {}))
        return " ".join(notes + [msg])

    # ----- Issue #14: owner show controls (ARM / START SHOW / SAFE HOLD / END) ------------------------
    def _standby_message(self, until: Optional[float]) -> str:
        sched = box2_authority.ShowSchedule.from_config(self.cfg)
        end = (f"until the next scheduled show ({box2_showstart.local_hm(sched, until)}); the show then starts "
               "on its own" if until is not None else "with no end (the nightly live stage is switched off)")
        return (f"STANDBY {end}. House programming on air; the room camera stays on, framed on the BOX 2 wall "
                "sign (preset 17). To hold through the show with no room camera or microphone: "
                "\"box2-stream show hold\". To start the show now: \"box2-stream show start\".")

    def _now_utc(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), timezone.utc)

    def show_preflight(self, state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Read-only: will the scheduled show start, and is the stage verified on air from this device?"""
        cfg = self.cfg
        st = state if state is not None else read_state(self.paths)
        status, age = read_status_with_age(self.paths, self.clock())
        return box2_showstart.preflight(
            st, self._now_utc(), box2_authority.ShowSchedule.from_config(cfg),
            box2_authority.AuthorityPolicy.from_config(cfg),
            box2_authority.ticker_privacy_forced(read_json(self.paths.ticker)), status=status, status_age_s=age)

    def show_deadline_s(self) -> float:
        sec = self.cfg.get("show_start", {})
        sec = sec if isinstance(sec, dict) else {}
        try:
            return min(120.0, max(5.0, float(sec.get("deadline_s", box2_showstart.START_DEADLINE_S))))
        except (TypeError, ValueError):
            return box2_showstart.START_DEADLINE_S

    def verify_on_air(self, deadline_s: Optional[float] = None, sleep: Optional[Callable[[float], None]] = None,
                      want_public: bool = True) -> Dict[str, Any]:
        """Wait (bounded) until the stream itself reports the requested picture. Never reports success from
        the requested mode alone. ``want_public=False`` checks that no room picture or sound is on air."""
        sleep = sleep or time.sleep
        deadline = self.clock() + (self.show_deadline_s() if deadline_s is None else deadline_s)
        first_frame: Optional[int] = None
        result: Dict[str, Any] = {"verified": False, "problems": ["not checked"]}
        while True:
            status, age = read_status_with_age(self.paths, self.clock())
            if want_public:
                frame = status.get("frame") if isinstance(status.get("frame"), int) else None
                result = box2_showstart.verify_output(status, age, prev_frame=first_frame)
                if first_frame is None and frame is not None:
                    first_frame = frame
                    if result["verified"]:
                        result = {"verified": False, "problems": ["waiting for the encoder to advance"]}
            else:
                auths = ((status.get("authority") or {}).get("authorities") or {})
                fresh = age is not None and age <= box2_showstart.STATUS_FRESH_S
                ok = fresh and status.get("view") == "privacy" and not auths.get("room_video") and not auths.get("room_audio")
                result = {"verified": bool(ok), "problems": [] if ok else
                          ["the stream has not yet reported the private house card (or its status is stale)"]}
            if result["verified"] or self.clock() >= deadline:
                return result
            sleep(1.0)

    def _audit_show(self, command: str, **details: Any) -> None:
        self.audit(command, **details)

    def show_arm(self) -> str:
        """Before the show: make sure nothing the operator left behind holds the scheduled start. Changes only
        a leftover standby (gives it an end at the next start) or a stopped stream (turns it on in standby).
        Never touches private (SAFE HOLD), a private rehearsal, the ticker privacy flag or the config."""
        cfg = self.cfg
        st = read_state(self.paths)
        schedule = box2_authority.ShowSchedule.from_config(cfg)
        policy = box2_authority.AuthorityPolicy.from_config(cfg)
        pf = self.show_preflight(st)
        if pf["phase"] == "open":
            raise CommandError("The show window is open now: use \"box2-stream show start\". Nothing was changed.")
        if pf["phase"] == "none":
            raise CommandError("No scheduled show (nightly_live_stage is off or no window is scheduled). "
                               "Nothing was changed.")
        codes = {b["code"] for b in pf["blockers"]}
        changed = []
        bound = box2_showstart.standby_bound(schedule, policy, self._now_utc())
        if "stream_off" in codes:
            update_state(self.paths, desired="on", view="privacy", view_until=bound, private=None)
            changed.append("stream turned on in standby (wall sign) until the show")
        elif codes & {"standby_no_end", "standby_held"} and bound is not None:
            update_state(self.paths, view_until=bound)
            changed.append(f"standby now ends at the show start ({box2_showstart.local_hm(schedule, bound)})")
        pf = self.show_preflight()
        self._audit_show("show_arm", changed=changed, verdict=pf["verdict"],
                         blockers=[b["code"] for b in pf["blockers"]])
        lines = ([f"ARM: {c}." for c in changed] or ["ARM: nothing needed changing."]) + \
            box2_showstart.preflight_lines(pf)
        return "\n".join(lines)

    def show_start(self, end_rehearsal: bool = False, verify: bool = True,
                   sleep: Optional[Callable[[float], None]] = None) -> str:
        """START SHOW inside the scheduled window: back to the schedule (clears standby or SAFE HOLD), then
        verify the stage is actually on air. Refuses, changing nothing, when policy does not allow it."""
        cfg = self.cfg
        now_utc = self._now_utc()
        schedule = box2_authority.ShowSchedule.from_config(cfg)
        policy = box2_authority.AuthorityPolicy.from_config(cfg)
        tk_forced = box2_authority.ticker_privacy_forced(read_json(self.paths.ticker))
        st = read_state(self.paths)
        win = schedule.current_window(now_utc)
        if not policy.nightly_live_stage:
            raise CommandError("The nightly live stage is switched off in config.json. Nothing was changed. "
                               "To put the stage on air by hand: \"box2-stream stage\".")
        if not win:
            nxt = box2_showstart.next_start_after(schedule, now_utc)
            raise CommandError("No show window is open now (next: "
                               f"{box2_showstart.local_hm(schedule, nxt.timestamp() if nxt else None)}). "
                               "Nothing was changed. To open the stage early: \"box2-stream stage\".")
        if tk_forced:
            raise CommandError("ticker.json has the privacy flag on; it is never overridden. Nothing was changed.")
        g = st.get("private_rehearsal")
        if isinstance(g, dict):
            try:
                active = now_utc.timestamp() < float(g.get("until_epoch"))
            except (TypeError, ValueError):
                active = False
            if active and not end_rehearsal:
                raise CommandError(
                    "A private rehearsal is running until "
                    f"{box2_showstart.local_hm(schedule, float(g.get('until_epoch')))}. Nothing was changed. "
                    "To end it (its recording is kept) and start the show: \"box2-stream show start --end-rehearsal\".")
        before = box2_authority.resolve_mode(st, now_utc, schedule, policy, tk_forced)
        already = (before.mode in box2_authority.PUBLIC_MODES and before.reason == "nightly_live_window"
                   and str(st.get("desired")) == "on" and not st.get("private") and g is None)
        if already:
            note = "START SHOW: the schedule already has the stage on air (no change)."
        else:
            if str(st.get("desired")) == "test":
                update_state(self.paths, desired="on")
            self.set_view("auto", audit_as="show_start")
            note = "START SHOW: back on the nightly schedule; the public stage is requested."
        after = box2_authority.resolve_mode(read_state(self.paths), now_utc, schedule, policy, tk_forced)
        if after.mode not in box2_authority.PUBLIC_MODES:
            self._audit_show("show_start_result", verified=False, reason=after.reason)
            return f"{note} NOT STARTED: the authority decides {after.mode.value} ({after.reason})."
        if not verify:
            return note + " Not verified yet: watch the Show card or run \"box2-stream show status\", and check Twitch."
        res = self.verify_on_air(sleep=sleep)
        self._audit_show("show_start_result", verified=res["verified"], problems=res["problems"],
                         already=already)
        if res["verified"]:
            return (f"{note} VERIFIED on this device: stage view on air, stream live, encoder advancing. "
                    "Confirm on Twitch from a phone that is not on this network.")
        return (f"{note} NOT VERIFIED within {self.show_deadline_s():.0f} s: " + "; ".join(res["problems"]) +
                ". The stream keeps trying. For a neutral card with house audio: \"box2-stream show hold\".")

    def show_hold(self, verify: bool = True, sleep: Optional[Callable[[float], None]] = None) -> str:
        """SAFE HOLD: the private house card with house audio; no room camera or microphone. Never ends on a
        timer. Ends a private rehearsal first (its recording is kept)."""
        msg = self.set_view("private", audit_as="show_hold")
        if not verify:
            return "SAFE HOLD: " + msg
        res = self.verify_on_air(sleep=sleep, want_public=False, deadline_s=min(15.0, self.show_deadline_s()))
        self._audit_show("show_hold_result", verified=res["verified"])
        return "SAFE HOLD: " + msg + (" VERIFIED: the stream reports the private house card." if res["verified"]
                                      else " NOT VERIFIED: " + "; ".join(res["problems"]) +
                                      ". If in doubt, stop the stream: \"box2-stream off\".")

    def show_end(self) -> str:
        """END the show: standby (wall sign) until the next scheduled show."""
        return "END: " + self.set_view("standby", audit_as="show_end")

    # ----- status --------------------------------------------------------------------------------
    def status(self, create_store: bool = True) -> Dict[str, Any]:
        """Everything the console and ``mode`` show. ``create_store=False`` never creates the sessions
        folder or database (read-only use, e.g. during a staged preflight)."""
        now = self.clock()
        cfg = self.cfg
        st = read_state(self.paths)
        decision, auths, schedule, policy = current_decision(self.paths, state=st, cfg=cfg)
        auth_state = box2_authority.AuthorityState(
            decision=decision, authorities=auths, policy=policy, schedule=schedule,
            nvr_ack_epoch=st.get("nvr_ack_epoch")).as_status(datetime.now(timezone.utc))
        cap = read_json(self.paths.capture_status)
        cap_fresh = now - float(cap.get("updated_epoch") or 0) <= HEARTBEAT_STALE_S
        req = active_request(st)
        sdir = self.paths.sessions_dir(cfg)
        store = self.store if (create_store or (sdir / "sessions.db").exists()) else None
        session = None
        if req:
            s = store.get(req[1]) if store else None
            session = store.summary(s, now) if s else {"id": req[1], "state": "unknown"}
        recent = [store.summary(s, now) for s in store.list_sessions(limit=5)] if store else []
        return {
            "mode": decision.mode.value, "mode_label": box2_authority.MODE_LABELS.get(decision.mode),
            "reason": decision.reason, "authorization": decision.authorization,
            "public": decision.mode in box2_authority.PUBLIC_MODES,
            "on_air": auth_state.get("on_air"), "authorities": auths.as_dict(),
            "schedule": schedule.describe(), "next_live_window_local": auth_state.get("next_live_window_local"),
            "window_end_local": (box2_sessions.local_time(decision.window[1].timestamp())
                                 if decision.window else None),
            "nvr_independent_recording": auth_state.get("nvr_independent_recording"),
            "service_running": service_alive(self.paths, now),
            "recording": bool(cap_fresh and cap.get("recording")),
            "capture": cap if cap_fresh else {"note": "no recorder attached (stream service not running?)"},
            "session": session, "recent_sessions": recent,
            "disk_free_gb": round(disk_free_gb(sdir), 1), "sessions_dir": str(sdir),
            "now_local": box2_sessions.local_time(now),
            "program": self.program_summary(),
            "show": self.show_preflight(st),
        }

    # ----- programming profiles (Issue #11 Oration) -----------------------------------------------
    @property
    def program_store(self) -> "box2_profiles.ProgramStore":
        return box2_profiles.ProgramStore(self.paths.home)

    def catalog(self) -> "box2_profiles.Catalog":
        return box2_profiles.load_catalog(self.cfg)

    def link_domains(self) -> Tuple[str, ...]:
        pres = self.cfg.get("presentation") if isinstance(self.cfg.get("presentation"), dict) else {}
        return tuple(pres.get("link_domains") or box2_profiles.box2_presentation.DEFAULT_LINK_DOMAINS)

    def program_summary(self, audience_for: str = "owner") -> Dict[str, Any]:
        try:
            return box2_profiles.summary(self.catalog(), self.program_store.load(), audience_for)
        except Exception:  # a broken program file never breaks the status page
            return {}

    def _program_ended(self, ended: Dict[str, Any], reason: str) -> str:
        self.audit("program_end", program=ended.get("id"), profile=ended.get("profile"),
                   audience=ended.get("audience"), session_id=ended.get("session_id") or None, reason=reason)
        where = "on air" if ended.get("audience") == "public" else "private practice"
        return f"Program ended ({ended.get('label')}, {where}); its details left the broadcast."

    def sync_program(self, reason: str) -> str:
        """End a live program the room no longer supports: a public program when the mode is not public; a
        private program when its private rehearsal is no longer active. Returns a note ('' if nothing ended)."""
        try:
            live = self.program_store.load().get("live")
        except Exception:
            return ""
        if not live:
            return ""
        st = read_state(self.paths)
        if live.get("audience") == "public":
            decision = current_decision(self.paths, state=st)[0]
            if decision.mode in box2_authority.PUBLIC_MODES:
                return ""
        else:
            req = active_request(st)
            if req and req[0] == box2_sessions.KIND_PRIVATE_REHEARSAL and (
                    not live.get("session_id") or req[1] == live.get("session_id")):
                return ""
        ended = box2_profiles.end(self.program_store, reason, now=self.clock(), program_id=live.get("id"))
        return self._program_ended(ended, reason) if ended else ""

    def program_begin(self, audience: str, minutes: Optional[float] = None, guest_consent: str = "",
                      rehearsal_minutes: Optional[float] = None, record: bool = False) -> str:
        """Begin the drafted program. Private: a private rehearsal (recorded here only) carrying the program;
        nothing changes on air. Public: the stage on air if it is not already (or a timed public rehearsal),
        then the program's presentation. The caller (the gateway) has checked the grants this needs."""
        catalog, store = self.catalog(), self.program_store
        data = store.load()
        draft = data.get("draft")
        if not draft:
            raise CommandError("No profile is selected: \"box2-stream profile select ID\" first.")
        profile = catalog.get(draft.get("profile"))
        if profile is None:
            raise CommandError(f"The selected profile {draft.get('profile')!r} is no longer configured; select again.")
        problems = box2_profiles.readiness(profile, draft, audience)
        if problems:
            raise CommandError("Not ready: " + "; ".join(problems) + ".")
        if data.get("live"):
            raise CommandError(f"A program is already live ({data['live'].get('label')}); end it first.")
        by = f"{self.origin}:{self.operator}"
        snap = box2_profiles.snapshot(profile, draft, catalog)
        if audience == "private":
            try:
                live = box2_profiles.begin(store, catalog, "private", by, now=self.clock(), origin=self.origin)
            except box2_profiles.ProfileError as exc:
                raise CommandError(str(exc))
            try:
                session, msg = self.rehearsal_start(minutes, title=box2_profiles.session_title(profile, draft),
                                                    guest_consent=guest_consent, program=dict(snap, program_id=live["id"]))
            except BaseException:
                box2_profiles.end(store, "private rehearsal did not start", now=self.clock(), program_id=live["id"])
                raise
            box2_profiles.attach_session(store, live["id"], session["id"])
            self.audit("program_begin", program=live["id"], profile=profile.id, audience="private",
                       session_id=session["id"])
            return f"{profile.label}: private practice. " + msg
        decision = current_decision(self.paths)[0]
        notes = []
        if decision.mode not in box2_authority.PUBLIC_MODES:
            notes.append(self.rehearse_public(rehearsal_minutes) if rehearsal_minutes else self.set_view("stage"))
        try:
            live = box2_profiles.begin(store, catalog, "public", by, now=self.clock(), origin=self.origin)
        except box2_profiles.ProfileError as exc:
            raise CommandError(f"The stage is on air, but the program did not begin: {exc}")
        self.audit("program_begin", program=live["id"], profile=profile.id, audience="public",
                   **({"rehearsal_minutes": rehearsal_minutes} if rehearsal_minutes else {}))
        notes.append(f"{profile.label} is on air: its titles, ticker, colours and sound replace the comedy "
                     "presentation until the program ends or the room leaves the public stage.")
        if record:
            try:
                session, rmsg = self.record_start(box2_profiles.session_title(profile, draft),
                                                  program=dict(snap, program_id=live["id"]))
                box2_profiles.attach_session(store, live["id"], session["id"])
                notes.append(rmsg)
            except CommandError as exc:
                notes.append(f"Not recording: {exc}")
        return " ".join(notes)

    def program_end(self, then: str = "stay") -> str:
        """End the live program. Private practice: finishes the rehearsal (kept). Public: the presentation
        returns to the stand-up show; ``then`` standby or private also takes the stage off air."""
        if then not in ("stay", "standby", "private"):
            raise CommandError("--then must be stay, standby or private")
        live = self.program_store.load().get("live")
        if not live:
            raise CommandError("No program is live.")
        if live.get("audience") == "private":
            req = active_request(read_state(self.paths))
            if req and req[0] == box2_sessions.KIND_PRIVATE_REHEARSAL:
                _, msg = self.finish(then="private" if then == "private" else "standby")
                return msg
            ended = box2_profiles.end(self.program_store, "operator ended the program", now=self.clock(),
                                      program_id=live.get("id"))
            return self._program_ended(ended, "operator ended the program") if ended else "No program is live."
        ended = box2_profiles.end(self.program_store, "operator ended the program", now=self.clock(),
                                  program_id=live.get("id"))
        msg = self._program_ended(ended, "operator ended the program") if ended else "No program is live."
        if then in ("standby", "private"):
            msg += " " + self.set_view(then)
        return msg


def describe_mode(decision, auths) -> str:
    on = [k.replace("_", " ") for k, v in auths.as_dict().items() if v]
    off = [k.replace("_", " ") for k, v in auths.as_dict().items() if not v]
    label = box2_authority.MODE_LABELS.get(decision.mode, decision.mode.value)
    return (f"{label.upper()} ({decision.reason}); allowed: {', '.join(on) or 'nothing'}; "
            f"not allowed: {', '.join(off) or 'nothing'}")
