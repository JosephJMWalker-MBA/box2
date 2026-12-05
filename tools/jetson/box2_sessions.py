"""BOX2 durable session ledger (milestone M5).

One SQLite database plus one folder per session, kept apart from the broadcast ring buffer so that
nothing here expires with the ring. Standard library only.

Layers, kept separate on purpose:

* ``segments``: the media files of a session, with their offset from the session start, size and
  SHA-256.
* ``asr_observations``: the original speech-recognition output, exactly as the engine produced it,
  with engine, model and parameters (``asr_runs``). Rows cannot be changed; they can only be removed
  together with their whole session (``delete_session``). SQLite triggers enforce this.
* ``caption_lines``: derived, filtered text (the same filter the public captions use). Rebuildable.
* ``highlights``: the owner's own marks and notes. A separate layer; never changes the transcript.
* ``events``: what happened to the session (start, gaps, disk, interruptions, transcription errors).

A performance timestamp records *when* a set was captured on this device. It is not proof of
authorship, of a first performance or of copyright (AGENTS.md, Evidence).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

SCHEMA_VERSION = 1
LOCAL_TZ = "America/New_York"

KIND_PRIVATE_REHEARSAL = "private_rehearsal"
KIND_PUBLIC_PERFORMANCE = "public_performance"
KIND_PRESERVED_BROADCAST = "preserved_broadcast"
KIND_IMPORTED_CLIP = "imported_clip"
KINDS = (KIND_PRIVATE_REHEARSAL, KIND_PUBLIC_PERFORMANCE, KIND_PRESERVED_BROADCAST, KIND_IMPORTED_CLIP)
KIND_CODES = {KIND_PRIVATE_REHEARSAL: "pr", KIND_PUBLIC_PERFORMANCE: "pp",
              KIND_PRESERVED_BROADCAST: "pb", KIND_IMPORTED_CLIP: "ic"}
KIND_LABELS = {KIND_PRIVATE_REHEARSAL: "Private rehearsal", KIND_PUBLIC_PERFORMANCE: "Public performance",
               KIND_PRESERVED_BROADCAST: "Preserved broadcast", KIND_IMPORTED_CLIP: "Imported clip"}

# Session states. "requested": waiting for the stream service to start the recorder.
REQUESTED, RECORDING, FINISHED, SAVED, CANCELLED, FAILED = (
    "requested", "recording", "finished", "saved", "cancelled", "failed")
ACTIVE_STATES = (REQUESTED, RECORDING)
DONE_STATES = (FINISHED, SAVED, CANCELLED, FAILED)

SESSION_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z]{2}-[0-9a-f]{4,8}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    privacy TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT 'owner',
    consent_ref TEXT NOT NULL DEFAULT '',
    authorized_by TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT '',
    created_epoch REAL NOT NULL,
    started_epoch REAL,
    ended_epoch REAL,
    planned_end_epoch REAL,
    end_reason TEXT NOT NULL DEFAULT '',
    interrupted INTEGER NOT NULL DEFAULT 0,
    heartbeat_epoch REAL,
    media_dir TEXT NOT NULL,
    transcribe INTEGER NOT NULL DEFAULT 1,
    transcript_state TEXT NOT NULL DEFAULT 'pending',
    transcript_error TEXT NOT NULL DEFAULT '',
    saved_epoch REAL,
    cancelled_epoch REAL,
    authority_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS segments (
    session_id TEXT NOT NULL REFERENCES sessions(id),
    seq INTEGER NOT NULL,
    run INTEGER NOT NULL DEFAULT 1,
    path TEXT NOT NULL,
    external INTEGER NOT NULL DEFAULT 0,
    start_offset_s REAL NOT NULL,
    duration_s REAL NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'complete',
    asr_status TEXT NOT NULL DEFAULT 'pending',
    asr_attempts INTEGER NOT NULL DEFAULT 0,
    asr_error TEXT NOT NULL DEFAULT '',
    created_epoch REAL NOT NULL,
    PRIMARY KEY (session_id, seq)
);
CREATE TABLE IF NOT EXISTS asr_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    engine TEXT NOT NULL,
    model TEXT NOT NULL,
    params_json TEXT NOT NULL,
    started_epoch REAL NOT NULL,
    finished_epoch REAL
);
CREATE TABLE IF NOT EXISTS asr_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    run_id INTEGER NOT NULL,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    text TEXT NOT NULL,
    avg_logprob REAL,
    no_speech_prob REAL,
    words_json TEXT,
    created_epoch REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS asr_obs_session ON asr_observations(session_id, start_s);
CREATE TABLE IF NOT EXISTS purge_allow (session_id TEXT PRIMARY KEY);
CREATE TRIGGER IF NOT EXISTS asr_observations_no_update BEFORE UPDATE ON asr_observations
BEGIN SELECT RAISE(ABORT, 'original ASR observations are immutable'); END;
CREATE TRIGGER IF NOT EXISTS asr_observations_no_delete BEFORE DELETE ON asr_observations
WHEN NOT EXISTS (SELECT 1 FROM purge_allow WHERE session_id = OLD.session_id)
BEGIN SELECT RAISE(ABORT, 'original ASR observations are deleted only with their session'); END;
CREATE TABLE IF NOT EXISTS caption_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    observation_id INTEGER,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    created_epoch REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS caption_session ON caption_lines(session_id, start_s);
CREATE TABLE IF NOT EXISTS highlights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT '',
    created_epoch REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    ts_epoch REAL NOT NULL,
    event TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_session ON events(session_id, ts_epoch);
"""

_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS asr_fts USING fts5(text, content='asr_observations', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS asr_fts_insert AFTER INSERT ON asr_observations
BEGIN INSERT INTO asr_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS asr_fts_delete AFTER DELETE ON asr_observations
BEGIN INSERT INTO asr_fts(asr_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
"""


# --------------------------------------------------------------------------- time helpers
def local_time(epoch: Optional[float], fmt: str = "%Y-%m-%d %H:%M:%S %Z") -> str:
    if epoch is None:
        return ""
    dt = datetime.fromtimestamp(float(epoch), timezone.utc)
    if ZoneInfo is not None:
        dt = dt.astimezone(ZoneInfo(LOCAL_TZ))
    return dt.strftime(fmt)


def utc_iso(epoch: Optional[float]) -> Optional[str]:
    if epoch is None:
        return None
    return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat(timespec="seconds")


def hms(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:d}:{s:02d}"


def parse_offset(text: str) -> float:
    """'75', '1:15', '0:01:15' or '1:15.5' -> seconds."""
    text = str(text).strip()
    if not text:
        raise ValueError("empty time")
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"bad time {text!r}")
    total = 0.0
    for part in parts:
        total = total * 60 + float(part)
    if total < 0:
        raise ValueError("negative time")
    return total


def sha256_file(path: os.PathLike, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def new_session_id(kind: str, now: Optional[float] = None) -> str:
    now = time.time() if now is None else now
    stamp = local_time(now, "%Y%m%d-%H%M%S")
    return f"{stamp}-{KIND_CODES[kind]}-{secrets.token_hex(2)}"


def fts_query(text: str) -> str:
    """User text -> a safe FTS5 query: every word quoted (no operators), all words required."""
    words = re.findall(r"[\w']+", str(text), flags=re.UNICODE)
    return " ".join('"' + w.replace('"', '') + '"' for w in words[:12])


# --------------------------------------------------------------------------- store
class SessionStore:
    """Thread-safe SQLite ledger. Every connection uses WAL and a busy timeout, so the stream service,
    the CLI and the console can use it at the same time."""

    def __init__(self, db_path: os.PathLike, sessions_dir: os.PathLike):
        self.db_path = Path(db_path)
        self.sessions_dir = Path(sessions_dir)
        self._lock = threading.RLock()
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.sessions_dir, 0o700)
        except OSError:
            pass
        self.fts = False
        with self._lock:
            db = self._open()
            try:  # executescript manages its own transactions, so schema setup runs outside connect()
                db.executescript(_SCHEMA)
                try:
                    db.executescript(_FTS)
                    self.fts = True
                except sqlite3.OperationalError:
                    self.fts = False  # SQLite built without FTS5: search falls back to LIKE
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            finally:
                db.close()
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """One short write transaction (BEGIN IMMEDIATE ... COMMIT), rolled back on any error."""
        with self._lock:
            db = self._open()
            try:
                db.execute("BEGIN IMMEDIATE")
                yield db
                db.execute("COMMIT")
            except BaseException:
                try:
                    db.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                db.close()

    # ----- sessions ------------------------------------------------------------------------------
    def create_session(self, kind: str, *, title: str = "", subject: str = "owner", consent_ref: str = "",
                       authorized_by: str = "", origin: str = "", planned_end_epoch: Optional[float] = None,
                       transcribe: bool = True, authority: Optional[Dict[str, Any]] = None,
                       provenance: Optional[Dict[str, Any]] = None, state: str = REQUESTED,
                       session_id: Optional[str] = None, now: Optional[float] = None) -> Dict[str, Any]:
        if kind not in KINDS:
            raise ValueError(f"unknown session kind {kind!r}")
        now = time.time() if now is None else now
        sid = session_id or new_session_id(kind, now)
        if not SESSION_ID_RE.match(sid):
            raise ValueError(f"bad session id {sid!r}")
        media_dir = self.sessions_dir / sid / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(media_dir.parent, 0o700)
        privacy = "private" if kind == KIND_PRIVATE_REHEARSAL else "public"
        with self.connect() as db:
            db.execute(
                "INSERT INTO sessions (id, kind, state, privacy, title, subject, consent_ref, authorized_by, origin,"
                " created_epoch, planned_end_epoch, media_dir, transcribe, transcript_state, authority_json,"
                " provenance_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, kind, state, privacy, title[:200], subject, consent_ref[:200], authorized_by[:80], origin[:40],
                 now, planned_end_epoch, str(media_dir), 1 if transcribe else 0,
                 "pending" if transcribe else "disabled", json.dumps(authority or {}, default=str),
                 json.dumps(provenance or {}, default=str)))
            self._event(db, sid, "created", {"kind": kind, "origin": origin, "authorized_by": authorized_by}, now)
        return self.get(sid)

    def get(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as db:
            row = db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return dict(row) if row else None

    def require(self, session_id: str) -> Dict[str, Any]:
        s = self.get(session_id)
        if s is None:
            raise KeyError(f"no session {session_id}")
        return s

    def list_sessions(self, states: Optional[Sequence[str]] = None, kinds: Optional[Sequence[str]] = None,
                      limit: int = 50) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM sessions", []
        cond = []
        if states:
            cond.append("state IN (%s)" % ",".join("?" * len(states)))
            args += list(states)
        if kinds:
            cond.append("kind IN (%s)" % ",".join("?" * len(kinds)))
            args += list(kinds)
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY created_epoch DESC LIMIT ?"
        args.append(int(limit))
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, args).fetchall()]

    def active_sessions(self) -> List[Dict[str, Any]]:
        return self.list_sessions(states=ACTIVE_STATES, limit=20)

    def latest(self, kinds: Optional[Sequence[str]] = None) -> Optional[Dict[str, Any]]:
        rows = self.list_sessions(kinds=kinds, limit=1)
        return rows[0] if rows else None

    def update(self, session_id: str, **fields: Any) -> None:
        allowed = {"state", "title", "notes", "started_epoch", "ended_epoch", "end_reason", "interrupted",
                   "heartbeat_epoch", "transcript_state", "transcript_error", "saved_epoch", "cancelled_epoch",
                   "planned_end_epoch"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"cannot update {sorted(bad)}")
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self.connect() as db:
            db.execute(f"UPDATE sessions SET {cols} WHERE id = ?", (*fields.values(), session_id))

    def event(self, session_id: str, event: str, detail: Optional[Dict[str, Any]] = None,
              now: Optional[float] = None) -> None:
        with self.connect() as db:
            self._event(db, session_id, event, detail or {}, now)

    @staticmethod
    def _event(db, session_id, event, detail, now=None):
        db.execute("INSERT INTO events (session_id, ts_epoch, event, detail_json) VALUES (?,?,?,?)",
                   (session_id, time.time() if now is None else now, event, json.dumps(detail, default=str)))

    def events(self, session_id: str) -> List[Dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT ts_epoch, event, detail_json FROM events WHERE session_id = ? ORDER BY id",
                              (session_id,)).fetchall()
        return [{"ts_epoch": r["ts_epoch"], "event": r["event"], "detail": json.loads(r["detail_json"] or "{}")}
                for r in rows]

    def media_dir(self, session: Dict[str, Any]) -> Path:
        return Path(session["media_dir"])

    # ----- lifecycle -----------------------------------------------------------------------------
    def mark_recording(self, session_id: str, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        s = self.require(session_id)
        fields = {"state": RECORDING, "heartbeat_epoch": now}
        if s["started_epoch"] is None:
            fields["started_epoch"] = now
        self.update(session_id, **fields)

    def heartbeat(self, session_id: str, now: Optional[float] = None) -> None:
        self.update(session_id, heartbeat_epoch=time.time() if now is None else now)

    def finish(self, session_id: str, reason: str, now: Optional[float] = None, interrupted: bool = False) -> Dict[str, Any]:
        """Close a session (idempotent). Cancelled or failed sessions keep their state."""
        now = time.time() if now is None else now
        s = self.require(session_id)
        fields: Dict[str, Any] = {}
        if s["state"] in ACTIVE_STATES:
            fields["state"] = FINISHED if self.segments(session_id) else FAILED
            if fields["state"] == FAILED and not reason.startswith("no media"):
                reason = f"no media recorded ({reason})"
        if s["ended_epoch"] is None:
            fields["ended_epoch"] = now
        if not s["end_reason"]:
            fields["end_reason"] = reason
        gaps = any(e["event"] in ("capture_gap", "capture_interrupted") for e in self.events(session_id))
        if (interrupted or gaps) and not s["interrupted"]:
            fields["interrupted"] = 1
        if fields:
            self.update(session_id, **fields)
            self.event(session_id, "finished", {"reason": reason, "interrupted": interrupted}, now)
        self.refresh_transcript_state(session_id)
        return self.require(session_id)

    def save(self, session_id: str, title: Optional[str] = None, notes: Optional[str] = None,
             now: Optional[float] = None) -> Dict[str, Any]:
        s = self.require(session_id)
        if s["state"] in ACTIVE_STATES:
            raise ValueError("finish the session before saving it")
        if s["state"] == FAILED:
            raise ValueError("this session has no media to save")
        fields: Dict[str, Any] = {"state": SAVED, "saved_epoch": time.time() if now is None else now,
                                  "cancelled_epoch": None}
        if title is not None:
            fields["title"] = title[:200]
        if notes is not None:
            fields["notes"] = notes[:4000]
        self.update(session_id, **fields)
        self.event(session_id, "saved", {"title": fields.get("title")})
        return self.require(session_id)

    def cancel(self, session_id: str, reason: str = "operator cancel", now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        s = self.require(session_id)
        if s["state"] == SAVED:
            raise ValueError("a saved session cannot be cancelled; delete it explicitly if you must")
        self.update(session_id, state=CANCELLED, cancelled_epoch=now,
                    ended_epoch=s["ended_epoch"] or now, end_reason=s["end_reason"] or reason)
        self.event(session_id, "cancelled", {"reason": reason}, now)
        return self.require(session_id)

    def restore(self, session_id: str) -> Dict[str, Any]:
        s = self.require(session_id)
        if s["state"] != CANCELLED:
            raise ValueError("only a cancelled session can be restored")
        if not self.segments(session_id):
            raise ValueError("its media has already been removed")
        self.update(session_id, state=FINISHED, cancelled_epoch=None)
        self.event(session_id, "restored", {})
        return self.require(session_id)

    def delete_session(self, session_id: str, reason: str) -> None:
        """Remove a session, its media and every layer. Irreversible; callers must confirm first."""
        s = self.require(session_id)
        if s["state"] in ACTIVE_STATES:
            raise ValueError("finish or cancel the session first")
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO purge_allow (session_id) VALUES (?)", (session_id,))
            db.execute("DELETE FROM asr_observations WHERE session_id = ?", (session_id,))
            for table in ("caption_lines", "highlights", "segments", "asr_runs", "events"):
                db.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))
            db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            db.execute("DELETE FROM purge_allow WHERE session_id = ?", (session_id,))
        own_dir = self.sessions_dir / session_id
        if own_dir.is_dir() and own_dir.resolve().parent == self.sessions_dir.resolve():
            shutil.rmtree(own_dir, ignore_errors=True)

    def purge_cancelled(self, older_than_s: float, now: Optional[float] = None) -> List[str]:
        now = time.time() if now is None else now
        purged = []
        for s in self.list_sessions(states=[CANCELLED], limit=1000):
            if s["cancelled_epoch"] is not None and now - float(s["cancelled_epoch"]) >= older_than_s:
                self.delete_session(s["id"], reason="cancelled retention elapsed")
                purged.append(s["id"])
        return purged

    # ----- segments ------------------------------------------------------------------------------
    def add_segment(self, session_id: str, seq: int, path: str, start_offset_s: float, duration_s: float,
                    run: int = 1, external: bool = False, status: str = "complete",
                    compute_hash: bool = True, asr_status: str = "pending") -> None:
        s = self.require(session_id)
        full = Path(path) if external else Path(s["media_dir"]) / path
        size = full.stat().st_size if full.exists() else 0
        digest = sha256_file(full) if (compute_hash and full.exists()) else ""
        if not s["transcribe"]:
            asr_status = "skipped"
        with self.connect() as db:
            db.execute(
                "INSERT INTO segments (session_id, seq, run, path, external, start_offset_s, duration_s, bytes, sha256,"
                " status, asr_status, created_epoch) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(session_id, seq) DO UPDATE SET duration_s = excluded.duration_s,"
                " bytes = excluded.bytes, sha256 = excluded.sha256, status = excluded.status",
                (session_id, int(seq), int(run), str(path), 1 if external else 0, float(start_offset_s),
                 float(duration_s), int(size), digest, status, asr_status, time.time()))

    def segments(self, session_id: str) -> List[Dict[str, Any]]:
        with self.connect() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM segments WHERE session_id = ? ORDER BY seq", (session_id,)).fetchall()]

    def segment_path(self, session: Dict[str, Any], segment: Dict[str, Any]) -> Path:
        return Path(segment["path"]) if segment["external"] else Path(session["media_dir"]) / segment["path"]

    def next_seq(self, session_id: str) -> int:
        with self.connect() as db:
            row = db.execute("SELECT MAX(seq) AS m FROM segments WHERE session_id = ?", (session_id,)).fetchone()
        return (row["m"] + 1) if row and row["m"] is not None else 0

    def recorded_seconds(self, session_id: str) -> float:
        with self.connect() as db:
            row = db.execute("SELECT SUM(duration_s) AS d, SUM(bytes) AS b FROM segments WHERE session_id = ?",
                             (session_id,)).fetchone()
        return float(row["d"] or 0.0)

    def recorded_bytes(self, session_id: str) -> int:
        with self.connect() as db:
            row = db.execute("SELECT SUM(bytes) AS b FROM segments WHERE session_id = ?", (session_id,)).fetchone()
        return int(row["b"] or 0)

    def set_segment_asr(self, session_id: str, seq: int, status: str, error: str = "", attempt: bool = False) -> None:
        with self.connect() as db:
            db.execute("UPDATE segments SET asr_status = ?, asr_error = ?, asr_attempts = asr_attempts + ?"
                       " WHERE session_id = ? AND seq = ?", (status, error[:500], 1 if attempt else 0, session_id, seq))

    def pending_asr_segments(self, session_id: str, retry_failed: bool = False) -> List[Dict[str, Any]]:
        """Segments still to transcribe, in order. ``retry_failed`` adds failed ones (an owner's retry)."""
        states = ("pending", "running", "failed") if retry_failed else ("pending", "running")
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM segments WHERE session_id = ? AND asr_status IN (%s) ORDER BY seq" % ",".join("?" * len(states)),
                (session_id, *states)).fetchall()
        return [dict(r) for r in rows]

    # ----- ASR layers ----------------------------------------------------------------------------
    def start_asr_run(self, session_id: str, engine: str, model: str, params: Dict[str, Any]) -> int:
        with self.connect() as db:
            cur = db.execute("INSERT INTO asr_runs (session_id, engine, model, params_json, started_epoch)"
                             " VALUES (?,?,?,?,?)", (session_id, engine, model, json.dumps(params, sort_keys=True),
                                                     time.time()))
            return int(cur.lastrowid)

    def finish_asr_run(self, run_id: int) -> None:
        with self.connect() as db:
            db.execute("UPDATE asr_runs SET finished_epoch = ? WHERE id = ?", (time.time(), run_id))

    def asr_runs(self, session_id: str) -> List[Dict[str, Any]]:
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM asr_runs WHERE session_id = ? ORDER BY id",
                                                (session_id,)).fetchall()]

    def add_observations(self, session_id: str, seq: int, run_id: int, observations: Iterable[Dict[str, Any]],
                         offset_s: float) -> List[int]:
        ids = []
        now = time.time()
        with self.connect() as db:
            for ob in observations:
                cur = db.execute(
                    "INSERT INTO asr_observations (session_id, seq, run_id, start_s, end_s, text, avg_logprob,"
                    " no_speech_prob, words_json, created_epoch) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (session_id, int(seq), int(run_id), offset_s + float(ob["start"]), offset_s + float(ob["end"]),
                     str(ob.get("text", "")), ob.get("avg_logprob"), ob.get("no_speech_prob"),
                     json.dumps(ob["words"]) if ob.get("words") else None, now))
                ids.append(int(cur.lastrowid))
        return ids

    def observations(self, session_id: str) -> List[Dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM asr_observations WHERE session_id = ? ORDER BY start_s, id",
                              (session_id,)).fetchall()
        return [dict(r) for r in rows]

    def add_caption_lines(self, session_id: str, lines: Iterable[Dict[str, Any]], source: str) -> int:
        n = 0
        now = time.time()
        with self.connect() as db:
            for ln in lines:
                db.execute("INSERT INTO caption_lines (session_id, observation_id, start_s, end_s, text, source,"
                           " created_epoch) VALUES (?,?,?,?,?,?,?)",
                           (session_id, ln.get("observation_id"), float(ln["start_s"]), float(ln["end_s"]),
                            str(ln["text"]), source, now))
                n += 1
        return n

    def caption_lines(self, session_id: str) -> List[Dict[str, Any]]:
        with self.connect() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM caption_lines WHERE session_id = ? ORDER BY start_s, id", (session_id,)).fetchall()]

    def refresh_transcript_state(self, session_id: str) -> str:
        s = self.require(session_id)
        segs = self.segments(session_id)
        statuses = [g["asr_status"] for g in segs]
        active = s["state"] in ACTIVE_STATES
        if not s["transcribe"]:
            state = "disabled"
        elif s["transcript_state"] == "unavailable" and any(x in ("pending", "failed") for x in statuses):
            state = "unavailable"  # kept until a transcription worker runs with a working engine
        elif not segs:
            state = "pending" if active else "none"
        elif active or any(x in ("pending", "running") for x in statuses):
            state = "running" if "running" in statuses else "pending"
        elif "failed" in statuses:
            state = "failed" if all(x == "failed" for x in statuses) else "partial"
        else:
            state = "complete"
        if state != s["transcript_state"]:
            self.update(session_id, transcript_state=state)
        return state

    # ----- highlights ----------------------------------------------------------------------------
    def add_highlight(self, session_id: str, start_s: float, end_s: float, label: str = "", note: str = "",
                      origin: str = "") -> int:
        self.require(session_id)
        if end_s < start_s:
            start_s, end_s = end_s, start_s
        with self.connect() as db:
            cur = db.execute("INSERT INTO highlights (session_id, start_s, end_s, label, note, origin, created_epoch)"
                             " VALUES (?,?,?,?,?,?,?)", (session_id, float(start_s), float(end_s), label[:120],
                                                         note[:2000], origin[:40], time.time()))
            self._event(db, session_id, "highlight_added", {"id": cur.lastrowid, "start_s": start_s, "end_s": end_s})
            return int(cur.lastrowid)

    def remove_highlight(self, session_id: str, highlight_id: int) -> bool:
        with self.connect() as db:
            cur = db.execute("DELETE FROM highlights WHERE session_id = ? AND id = ?", (session_id, int(highlight_id)))
            if cur.rowcount:
                self._event(db, session_id, "highlight_removed", {"id": int(highlight_id)})
            return bool(cur.rowcount)

    def highlights(self, session_id: str) -> List[Dict[str, Any]]:
        with self.connect() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM highlights WHERE session_id = ? ORDER BY start_s, id", (session_id,)).fetchall()]

    # ----- search --------------------------------------------------------------------------------
    def search(self, text: str, limit: int = 50) -> List[Dict[str, Any]]:
        """Search the original ASR text of every session that is not cancelled."""
        text = str(text or "").strip()
        if not text:
            return []
        with self.connect() as db:
            if self.fts and fts_query(text):
                rows = db.execute(
                    "SELECT o.id, o.session_id, o.start_s, o.end_s, o.text, s.title, s.kind, s.created_epoch"
                    " FROM asr_fts f JOIN asr_observations o ON o.id = f.rowid JOIN sessions s ON s.id = o.session_id"
                    " WHERE asr_fts MATCH ? AND s.state != 'cancelled' ORDER BY s.created_epoch DESC, o.start_s LIMIT ?",
                    (fts_query(text), int(limit))).fetchall()
            else:
                like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                rows = db.execute(
                    "SELECT o.id, o.session_id, o.start_s, o.end_s, o.text, s.title, s.kind, s.created_epoch"
                    " FROM asr_observations o JOIN sessions s ON s.id = o.session_id"
                    " WHERE o.text LIKE ? ESCAPE '\\' AND s.state != 'cancelled'"
                    " ORDER BY s.created_epoch DESC, o.start_s LIMIT ?", (like, int(limit))).fetchall()
        return [dict(r) for r in rows]

    # ----- summaries -----------------------------------------------------------------------------
    def summary(self, session: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        segs = self.segments(session["id"])
        recorded = sum(g["duration_s"] for g in segs)
        started = session["started_epoch"]
        elapsed = ((session["ended_epoch"] or now) - started) if started else 0.0
        remaining = (session["planned_end_epoch"] - now) if (session["planned_end_epoch"] and session["state"] in ACTIVE_STATES) else None
        counts: Dict[str, int] = {}
        for g in segs:
            counts[g["asr_status"]] = counts.get(g["asr_status"], 0) + 1
        return {
            "id": session["id"], "kind": session["kind"], "kind_label": KIND_LABELS.get(session["kind"], session["kind"]),
            "privacy": session["privacy"], "state": session["state"], "title": session["title"],
            "subject": session["subject"], "authorized_by": session["authorized_by"],
            "created_local": local_time(session["created_epoch"]), "started_local": local_time(started),
            "ended_local": local_time(session["ended_epoch"]), "elapsed_s": round(max(0.0, elapsed), 1),
            "remaining_s": round(max(0.0, remaining), 1) if remaining is not None else None,
            "planned_end_local": local_time(session["planned_end_epoch"]),
            "recorded_s": round(recorded, 1), "segments": len(segs), "bytes": sum(g["bytes"] for g in segs),
            "transcript_state": session["transcript_state"], "transcript_error": session["transcript_error"],
            "segments_by_asr_status": counts, "end_reason": session["end_reason"],
            "interrupted": bool(session["interrupted"]),
        }
