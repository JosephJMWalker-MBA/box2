"""BOX2 durable session capture (milestone M5).

``SessionRecorder`` copies the stage camera's own video stream (no re-encode) and its microphone
(AAC) into fragmented-MP4 segments in the session's folder. A fragmented MP4 stays readable even if
power is lost mid-segment, and plays in a phone browser.

``CaptureController`` runs inside the stream service. Every half second it asks the authority kernel
whether capture is allowed (``session_capture``) and whether the operator requested a session (a
private-rehearsal grant or a public recording), then starts, keeps or stops the recorder accordingly:

* no request, or not authorized: the recorder is stopped (graceful, then forced), the session is
  finalized and the media kept;
* the source drops: the session stays open, the gap is logged, and the recorder reconnects with
  back-off while the authorization lasts;
* free disk below ``sessions.stop_free_gb``: recording stops, what was recorded is kept, and a private
  rehearsal falls back to the private room (nothing captured), so the room is never captured unrecorded
  elsewhere and the owner sees why;
* a grant's time is up: the session is finished and the mode returns to standby;
* the service restarts during an authorized session: the same session resumes (new run, gap logged).

Finished segments are transcribed by ``box2_transcribe.py`` in a separate low-priority process.
"""
from __future__ import annotations

import csv
import io
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

try:
    import box2_authority
    import box2_control
    import box2_sessions
except ImportError:  # pragma: no cover
    from tools.jetson import box2_authority, box2_control, box2_sessions  # type: ignore

M = box2_authority.OperatingMode
SEGMENT_PATTERN = "seg-%05d.mp4"
ORPHAN_GRACE_S = 30.0  # an active session with no request and no sign of life for this long is closed


def _tool(name: str) -> str:
    default = f"/usr/bin/{name}"
    return default if os.path.exists(default) else (shutil.which(name) or default)


def scrub(text: str, secrets) -> str:
    for s in secrets or ():
        if s:
            text = text.replace(str(s), "<hidden>")
    return text


def probe_duration(path: os.PathLike, ffprobe: Optional[str] = None) -> Optional[float]:
    ffprobe = ffprobe or _tool("ffprobe")
    try:
        res = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of",
                              "default=nw=1:nk=1", str(path)], capture_output=True, text=True, timeout=30)
        return float(res.stdout.strip()) if res.returncode == 0 and res.stdout.strip() not in ("", "N/A") else None
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


class SessionRecorder:
    """One ffmpeg run writing segments for one session."""

    def __init__(self, media_dir: os.PathLike, source_url: str, run: int, first_seq: int, segment_seconds: int,
                 ffmpeg: Optional[str] = None, realtime: bool = False, loop_source: bool = False,
                 audio_bitrate: str = "128k", secrets=()):
        self.media_dir = Path(media_dir)
        self.source_url = source_url
        self.run = int(run)
        self.first_seq = int(first_seq)
        self.segment_seconds = int(segment_seconds)
        self.ffmpeg = ffmpeg or _tool("ffmpeg")
        self.realtime = realtime
        self.loop_source = loop_source
        self.audio_bitrate = audio_bitrate
        self.secrets = list(secrets)
        self.list_path = self.media_dir / f"run{self.run:02d}.csv"
        self.proc: Optional[subprocess.Popen] = None
        self.started_wall = 0.0
        self._consumed = 0
        self._errors: List[str] = []
        self._err_thread: Optional[threading.Thread] = None

    def command(self) -> List[str]:
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
        if self.source_url.startswith(("http://", "https://", "rtsp://", "rtmp://")):
            cmd += ["-rw_timeout", "15000000"]
        if self.loop_source:
            cmd += ["-stream_loop", "-1"]
        if self.realtime:
            cmd += ["-re"]
        cmd += ["-i", self.source_url, "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy",
                "-c:a", "aac", "-b:a", self.audio_bitrate, "-ar", "48000",
                "-f", "segment", "-segment_time", str(self.segment_seconds), "-reset_timestamps", "1",
                "-segment_start_number", str(self.first_seq), "-segment_format", "mp4",
                "-segment_format_options", "movflags=+frag_keyframe+empty_moov+default_base_moof",
                "-segment_list", str(self.list_path), "-segment_list_type", "csv",
                str(self.media_dir / SEGMENT_PATTERN)]
        return cmd

    def start(self) -> None:
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.started_wall = time.time()
        self.proc = subprocess.Popen(self.command(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, start_new_session=True)
        self._err_thread = threading.Thread(target=self._read_errors, daemon=True)
        self._err_thread.start()

    def _read_errors(self) -> None:
        try:
            for raw in iter(self.proc.stderr.readline, b""):
                line = scrub(raw.decode(errors="replace").strip(), self.secrets + [self.source_url])
                if line:
                    self._errors = (self._errors + [line])[-20:]
        except (OSError, ValueError):
            pass

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def returncode(self) -> Optional[int]:
        return None if self.proc is None else self.proc.poll()

    def last_error(self) -> str:
        return self._errors[-1] if self._errors else ""

    def errors(self) -> List[str]:
        return list(self._errors)

    def new_segments(self) -> List[Dict[str, Any]]:
        """Segments ffmpeg has finished since the last call: {file, seq, start, end}."""
        try:
            text = self.list_path.read_text()
        except OSError:
            return []
        rows = [r for r in csv.reader(io.StringIO(text)) if len(r) >= 3]
        out = []
        for r in rows[self._consumed:]:
            try:
                name, start, end = r[0], float(r[1]), float(r[2])
                seq = int(Path(name).stem.split("-")[-1])
            except (ValueError, IndexError):
                continue
            out.append({"file": Path(name).name, "seq": seq, "start": start, "end": end})
        self._consumed = len(rows)
        return out

    def stop(self, timeout: float = 8.0) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            try:
                self.proc.stdin.write(b"q")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGTERM)
                    self.proc.wait(timeout=3)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        os.killpg(self.proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        if self._err_thread is not None:
            self._err_thread.join(timeout=2)
        try:
            self.proc.stderr.close()
        except (OSError, ValueError):
            pass


def spawn_transcriber(paths: "box2_control.Paths", sessions_dir: Path, session_id: str, retry_failed: bool = False,
                      follow: bool = True) -> subprocess.Popen:
    """Default transcription launcher: a separate, low-priority process."""
    cmd = [sys.executable, str(CODE_DIR / "box2_transcribe.py"), "--db", str(sessions_dir / "sessions.db"),
           "--sessions-dir", str(sessions_dir), "--config", str(paths.config), "--session", session_id]
    cmd += (["--follow"] if follow else []) + (["--retry-failed"] if retry_failed else [])
    log_path = sessions_dir / session_id / "transcribe.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as log_fh:
        return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log_fh, stderr=log_fh, start_new_session=True)


class CaptureController:
    """Reconciles operator requests, authorities and the recorder. Runs in the stream service."""

    BACKOFF_S = (2.0, 4.0, 8.0, 15.0)

    def __init__(self, paths: "box2_control.Paths", source_factory: Callable[[], str], *,
                 cfg: Optional[Dict[str, Any]] = None, ffmpeg: Optional[str] = None, ffprobe: Optional[str] = None,
                 poll_s: float = 0.5, realtime_source: bool = False, loop_source: bool = False,
                 transcribe_launcher: Optional[Callable[[str], Any]] = None,
                 disk_free_fn: Callable[[Path], float] = box2_control.disk_free_gb,
                 log: Callable[[str], None] = lambda m: print(m, flush=True), secrets=()):
        self.paths = paths
        self.cfg = cfg if cfg is not None else paths.cfg()
        self.settings = box2_control.session_settings(self.cfg)
        self.sessions_dir = paths.sessions_dir(self.cfg)
        self.store = box2_sessions.SessionStore(self.sessions_dir / "sessions.db", self.sessions_dir)
        self.source_factory = source_factory
        self.ffmpeg = ffmpeg or _tool("ffmpeg")
        self.ffprobe = ffprobe or _tool("ffprobe")
        self.poll_s = poll_s
        self.realtime_source = realtime_source
        self.loop_source = loop_source
        self.transcribe_launcher = transcribe_launcher or (
            lambda sid: spawn_transcriber(self.paths, self.sessions_dir, sid))
        self.disk_free_fn = disk_free_fn
        self.log = log
        self.secrets = list(secrets)
        self.audit = box2_authority.AuditLog(paths.audit)
        self.recorder: Optional[SessionRecorder] = None
        self.recorder_session: Optional[str] = None
        self.active_session: Optional[str] = None   # the session this controller is recording (or retrying)
        self._run_base: Optional[float] = None     # session offset of this run's stream time 0
        self._run_first_start: Optional[float] = None
        self._run_wall_offset = 0.0
        self._failures = 0
        self._next_start = 0.0
        self._transcribers: Dict[str, Any] = {}
        self._deferred: List[str] = []             # sessions waiting for the one transcription slot
        self._next_purge = 0.0
        self._last_launch: Dict[str, float] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_error = ""
        self.status: Dict[str, Any] = {}
        self.recorder_starts = 0

    # ----- lifecycle -----------------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="box2-capture", daemon=True)
        self._thread.start()

    def stop(self, reason: str = "service stopped") -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=15)
        # A service stop is an interruption, not an end: the request stays, so a restart resumes.
        sid = self.active_session
        self._stop_recorder()
        if sid:
            self.store.event(sid, "capture_interrupted", {"reason": reason})
        self.active_session = None
        self._write_status(None, recording=False)

    def close_active(self, reason: str) -> Optional[Dict[str, Any]]:
        """Stop the loop and finalize the session being recorded as a clean end (used by the dry run)."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=15)
        sid = self.active_session
        self._close_session(sid, reason, time.time())
        self._write_status(None, recording=False)
        return self.store.get(sid) if sid else None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:  # never let capture bookkeeping take down the stream
                self.last_error = f"{exc.__class__.__name__}: {exc}"
                self.log(f"capture: error: {self.last_error}")
            self._stop.wait(self.poll_s)

    # ----- one reconciliation step ---------------------------------------------------------------
    def poll_once(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        st = box2_control.read_state(self.paths)
        decision, auths, _, policy = box2_control.current_decision(self.paths, state=st, cfg=self.cfg)
        req = box2_control.active_request(st)
        authorized = False
        if req and auths.session_capture:
            kind, sid, _ = req
            authorized = ((kind == box2_sessions.KIND_PRIVATE_REHEARSAL and decision.mode == M.PRIVATE_REHEARSAL)
                          or (kind == box2_sessions.KIND_PUBLIC_PERFORMANCE and decision.mode in box2_authority.PUBLIC_MODES))
        target = req[1] if (req and authorized) else None
        if self.active_session and self.active_session != target:
            reason = ("replaced by a newer session" if target else self._end_reason(req, decision))
            self._close_session(self.active_session, reason, now)
        if req and not authorized:
            self._handle_unauthorized_request(req, decision, now)
        elif req and authorized:
            self._ensure_recording(req, decision, policy, now)
        self._close_orphans(req, now)
        self._tend_transcription(now)
        self._purge_cancelled(now)
        self._write_status(req[1] if (req and authorized) else None, recording=self.recorder is not None
                           and self.recorder.running)

    def _end_reason(self, req, decision) -> str:
        if not req:
            return "operator ended the session"
        if decision.reason == "private_rehearsal_ended":
            return "time up"
        if decision.mode == M.OFF:
            return "stream turned off"
        return f"capture not authorized in {decision.mode.value} ({decision.reason})"

    def _handle_unauthorized_request(self, req, decision, now) -> None:
        kind, sid, raw = req
        session = self.store.get(sid) if sid else None
        if kind == box2_sessions.KIND_PRIVATE_REHEARSAL:
            if decision.reason == "private_rehearsal_ended":
                if session and session["state"] in box2_sessions.ACTIVE_STATES:
                    self._finish(sid, "time up", now)
                self._clear_request(kind, sid, standby=True, now=now)
                self.audit.record("private_rehearsal_expired", session_id=sid, then="standby")
                self.log(f"capture: private rehearsal {sid} time is up; recording kept; standby")
            elif decision.reason.startswith("private_rehearsal_refused"):
                if session and session["state"] in box2_sessions.ACTIVE_STATES:
                    self._finish(sid, decision.reason, now)
                self._clear_request(kind, sid, standby=False)  # stays PRIVATE (nothing captured)
                self.audit.record("private_rehearsal_refused", session_id=sid, reason=decision.reason)
            elif decision.mode == M.OFF:
                if session and session["state"] in box2_sessions.ACTIVE_STATES:
                    self._finish(sid, "stream turned off", now)
                self._clear_request(kind, sid, standby=True, now=now)
        else:
            if session and session["state"] in box2_sessions.ACTIVE_STATES:
                self._finish(sid, self._end_reason(req, decision), now)
            self._clear_request(kind, sid, standby=False)
            self.audit.record("public_recording_ended", session_id=sid, mode=decision.mode.value,
                              reason=decision.reason)

    def _clear_request(self, kind: str, sid: str, standby: bool, now: Optional[float] = None) -> None:
        # Issue #14: the standby after a private rehearsal ends at the next scheduled start (computed now, so
        # a rehearsal that ends inside tonight's window holds until tomorrow's start: never straight to public).
        bound = (box2_control.house_standby_until(self.paths, time.time() if now is None else now, cfg=self.cfg)
                 if standby else None)

        def apply(cur):
            if kind == box2_sessions.KIND_PRIVATE_REHEARSAL:
                g = cur.get("private_rehearsal")
                if isinstance(g, dict) and str(g.get("session_id")) != sid:
                    return  # a newer request replaced it
                cur.pop("private_rehearsal", None)
                if standby:
                    cur["view"] = "privacy"
                    cur.pop("private", None)
                    if bound is None:
                        cur.pop("view_until", None)
                    else:
                        cur["view_until"] = bound
                else:
                    cur["private"] = True
            else:
                r = cur.get("public_recording")
                if isinstance(r, dict) and str(r.get("session_id")) == sid:
                    cur.pop("public_recording", None)
        box2_control.mutate_state(self.paths, apply)

    def _ensure_recording(self, req, decision, policy, now) -> None:
        kind, sid, raw = req
        if not box2_sessions.SESSION_ID_RE.match(sid or ""):
            # Only a hand-edited state.json gets here: fail closed (nothing captured) and say why.
            self._clear_request(kind, sid, standby=False)
            self.audit.record("capture_request_refused", reason="malformed session id", kind=kind)
            self.last_error = "capture request refused: malformed session id in state.json"
            return
        session = self.store.get(sid)
        if session is None:
            session = self.store.create_session(
                kind, session_id=sid,
                subject=str(raw.get("subject", "owner")), consent_ref=str(raw.get("consent_ref", "")),
                authorized_by=str(raw.get("authorized_by", "")), origin=str(raw.get("origin", "state")),
                planned_end_epoch=raw.get("until_epoch"), transcribe=policy.session_transcription,
                authority={"mode": decision.mode.value, "note": "created by the capture controller"})
            sid = session["id"]
        if session["state"] in box2_sessions.DONE_STATES:
            self._clear_request(kind, sid, standby=(kind == box2_sessions.KIND_PRIVATE_REHEARSAL))
            return
        self.active_session = sid
        free = self.disk_free_fn(self.sessions_dir)
        if free < self.settings["stop_free_gb"]:
            msg = f"disk low: {free:.2f} GB free (stop below {self.settings['stop_free_gb']:.2f} GB)"
            self.store.event(sid, "disk_low", {"free_gb": round(free, 2)})
            self._close_session(sid, msg, now)
            self.audit.record("capture_stopped_disk_low", session_id=sid, free_gb=round(free, 2))
            self._clear_request(kind, sid, standby=False)  # private rehearsal -> private room
            self.last_error = msg
            self.log(f"capture: {msg}; session {sid} kept")
            return
        if self.recorder is not None and self.recorder.running:
            self._ingest(sid, now)
            self.store.heartbeat(sid, now)
            self._failures = 0 if now - self.recorder.started_wall > 30 else self._failures
            return
        if self.recorder is not None:  # it exited on its own: a gap
            rc = self.recorder.returncode
            err = self.recorder.last_error()
            self._stop_recorder()
            self._failures += 1
            self.last_error = err or f"recorder exited ({rc})"
            self.store.event(sid, "capture_gap", {"returncode": rc, "error": err[:300]})
            if "No space left" in err:
                self._close_session(sid, "disk full", now)
                self._clear_request(kind, sid, standby=False)
                self.audit.record("capture_stopped_disk_full", session_id=sid)
                return
            self._next_start = now + self.BACKOFF_S[min(self._failures - 1, len(self.BACKOFF_S) - 1)]
            self.log(f"capture: source interrupted for {sid} ({self.last_error}); retrying")
        if now < self._next_start:
            return
        self._start_run(session, now)

    def _start_run(self, session: Dict[str, Any], now: float) -> None:
        sid = session["id"]
        try:
            url = self.source_factory()
        except Exception as exc:
            self._failures += 1
            self.last_error = f"source unavailable: {scrub(str(exc), self.secrets)[:200]}"
            self._next_start = now + self.BACKOFF_S[min(self._failures - 1, len(self.BACKOFF_S) - 1)]
            self.store.event(sid, "source_unavailable", {"error": self.last_error})
            return
        runs = [e for e in self.store.events(sid) if e["event"] == "run_started"]
        run = len(runs) + 1
        rec = SessionRecorder(self.store.media_dir(session), url, run=run, first_seq=self.store.next_seq(sid),
                              segment_seconds=self.settings["segment_seconds"], ffmpeg=self.ffmpeg,
                              realtime=self.realtime_source, loop_source=self.loop_source,
                              audio_bitrate=self.settings["audio_bitrate"], secrets=self.secrets)
        try:
            rec.start()
        except OSError as exc:
            self._failures += 1
            self.last_error = f"recorder could not start: {exc}"
            self._next_start = now + self.BACKOFF_S[min(self._failures - 1, len(self.BACKOFF_S) - 1)]
            return
        self.recorder, self.recorder_session = rec, sid
        self.recorder_starts += 1
        self._run_base, self._run_first_start = None, None
        if session["state"] == box2_sessions.REQUESTED:
            self.store.mark_recording(sid, now)
        started = self.store.require(sid)["started_epoch"] or now
        self._run_wall_offset = max(0.0, now - started)
        self.store.event(sid, "run_started", {"run": run, "offset_s": round(self._run_wall_offset, 2)})
        if run > 1:
            self.store.event(sid, "capture_resumed", {"run": run})
        self.audit.record("capture_started", session_id=sid, run=run, kind=session["kind"])
        self.log(f"capture: recording {session['kind']} {sid} (run {run})")

    def _ingest(self, sid: str, now: float) -> None:
        if self.recorder is None:
            return
        batch = self.recorder.new_segments()
        if not batch:
            return
        if self._run_first_start is None:
            # The newest segment in the first batch has just been closed, so its end is about "now":
            # anchor the run's stream time there (never before the moment the run started).
            self._run_first_start = batch[0]["start"]
            started = self.store.require(sid)["started_epoch"] or now
            span = batch[-1]["end"] - batch[0]["start"]
            self._run_base = max(self._run_wall_offset, (now - started) - span)
        for seg in batch:
            offset = self._run_base + (seg["start"] - self._run_first_start)
            path = self.recorder.media_dir / seg["file"]
            dur = max(0.0, seg["end"] - seg["start"])
            self.store.add_segment(sid, seg["seq"], seg["file"], offset, dur, run=self.recorder.run)
            self._maybe_transcribe(sid, now)

    def _index_unlisted(self, sid: str) -> None:
        """After an abrupt stop, index a last segment ffmpeg wrote but never listed (fragmented MP4 is
        readable up to the last complete fragment)."""
        session = self.store.require(sid)
        known = {g["path"] for g in self.store.segments(sid)}
        for path in sorted(Path(session["media_dir"]).glob("seg-*.mp4")):
            if path.name in known or path.stat().st_size < 1024:
                continue
            dur = probe_duration(path, self.ffprobe)
            segs = self.store.segments(sid)
            offset = (segs[-1]["start_offset_s"] + segs[-1]["duration_s"]) if segs else 0.0
            try:
                seq = int(path.stem.split("-")[-1])
            except ValueError:
                continue
            self.store.add_segment(sid, seq, path.name, offset, dur or 0.0, run=self.recorder.run if self.recorder else 0,
                                   status="complete" if dur else "partial")
            self.store.event(sid, "segment_recovered", {"file": path.name, "duration_s": dur})

    def _stop_recorder(self) -> None:
        rec, sid = self.recorder, self.recorder_session
        if rec is None:
            return
        rec.stop()
        try:
            self._ingest(sid, time.time())
            self._index_unlisted(sid)
        finally:
            self.recorder, self.recorder_session = None, None

    def _close_session(self, sid: Optional[str], reason: str, now: float) -> None:
        """Stop the recorder (if any) and finalize the session this controller was working on."""
        self._stop_recorder()
        if sid:
            self._finish(sid, reason, now)
        if sid == self.active_session:
            self.active_session = None
            self._failures, self._next_start = 0, 0.0

    def _finish(self, sid: str, reason: str, now: float) -> None:
        s = self.store.get(sid)
        if s is None or s["state"] not in box2_sessions.ACTIVE_STATES:
            return
        self.store.finish(sid, reason, now=now)
        self.audit.record("capture_finished", session_id=sid, reason=reason)
        self._maybe_transcribe(sid, now, force=True)

    def _close_orphans(self, req, now: float) -> None:
        """Sessions left 'recording' with no request and no recorder (e.g. power loss) are finalized."""
        active_sid = req[1] if req else None
        for s in self.store.active_sessions():
            if s["id"] in (active_sid, self.recorder_session, self.active_session):
                continue
            last_alive = s["heartbeat_epoch"] if s["heartbeat_epoch"] is not None else s["created_epoch"]
            if now - float(last_alive) < ORPHAN_GRACE_S:
                continue  # just created by a command that has not written its request yet
            self._index_unlisted_for(s)
            self.store.finish(s["id"], "interrupted (no active request after restart)", now=now, interrupted=True)
            self.audit.record("capture_finished", session_id=s["id"], reason="interrupted")

    def _index_unlisted_for(self, session: Dict[str, Any]) -> None:
        saved, self.recorder = self.recorder, None
        try:
            self._index_unlisted(session["id"])
        finally:
            self.recorder = saved

    # ----- transcription -------------------------------------------------------------------------
    def _maybe_transcribe(self, sid: str, now: float, force: bool = False) -> None:
        s = self.store.get(sid)
        if not s or not s["transcribe"] or s["transcript_state"] == "unavailable":
            return
        proc = self._transcribers.get(sid)
        if proc is not None and getattr(proc, "poll", lambda: None)() is None:
            return
        if not self.store.pending_asr_segments(sid):
            return
        if not force and now - self._last_launch.get(sid, 0.0) < 20.0:
            return
        if any(getattr(p, "poll", lambda: None)() is None for k, p in self._transcribers.items() if k != sid):
            # One transcription at a time: the speech model shares the CPU with the broadcast encoder.
            if sid not in self._deferred:
                self._deferred.append(sid)
            return
        if sid in self._deferred:
            self._deferred.remove(sid)
        self._last_launch[sid] = now
        try:
            self._transcribers[sid] = self.transcribe_launcher(sid)
        except Exception as exc:
            self.store.event(sid, "transcription_launch_failed", {"error": str(exc)[:300]})

    def _tend_transcription(self, now: float) -> None:
        for sid in list(self._transcribers):
            proc = self._transcribers[sid]
            if getattr(proc, "poll", lambda: 0)() is not None:
                del self._transcribers[sid]
                self.store.refresh_transcript_state(sid)
                if self.store.pending_asr_segments(sid):
                    self._maybe_transcribe(sid, now)
        if self._deferred and not any(getattr(p, "poll", lambda: None)() is None for p in self._transcribers.values()):
            nxt = self._deferred[0]
            self._maybe_transcribe(nxt, now, force=True)
            if nxt in self._deferred:
                self._deferred.remove(nxt)  # nothing left to transcribe there (or it cannot run): next one

    def _purge_cancelled(self, now: float) -> None:
        """Cancelled sessions are removed once their retention has passed (checked hourly)."""
        if now < self._next_purge:
            return
        self._next_purge = now + 3600.0
        hours = self.settings["cancelled_retention_hours"]
        purged = self.store.purge_cancelled(hours * 3600.0, now=now)
        if purged:
            self.audit.record("sessions_purged", sessions=purged, retention_hours=hours)
            self.log(f"capture: removed {len(purged)} cancelled session(s) older than {hours:g} hours")

    # ----- status --------------------------------------------------------------------------------
    def _write_status(self, sid: Optional[str], recording: bool) -> None:
        now = time.time()
        out: Dict[str, Any] = {"updated_epoch": now, "recording": bool(recording), "session_id": sid,
                               "last_error": self.last_error, "recorder_starts": self.recorder_starts,
                               "disk_free_gb": round(self.disk_free_fn(self.sessions_dir), 2)}
        if sid:
            s = self.store.get(sid)
            if s:
                summ = self.store.summary(s, now)
                out.update({k: summ[k] for k in ("kind", "state", "recorded_s", "segments", "bytes", "elapsed_s",
                                                 "remaining_s", "transcript_state", "segments_by_asr_status")})
        self.status = out
        try:
            box2_control.write_json_atomic(self.paths.capture_status, out)
        except OSError:
            pass
