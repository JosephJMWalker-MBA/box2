"""Read-only M5 physical acceptance report (Issue #11: "obtain actual saved-session/transcript/export evidence
before declaring full acceptance").

The owner runs ``box2-stream acceptance-report`` on the Jetson after the rehearsal drill. It reads the session
ledger with a read-only SQLite connection (``mode=ro``), hashes the recorded segments, verifies export folders
and counts audit events. It never writes to the ledger, the sessions folder, the state files or the exports,
and it never prints titles, notes, subjects, consent references or transcript text: only identifiers that are
timestamps, states, counts, durations and hash results. The output can be pasted into the evidence record.

Each check has a disposition: PASS, FAIL or NOT RUN (with what to do to make it runnable).
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import box2_archive
    import box2_control
    import box2_sessions
except ImportError:  # pragma: no cover
    from tools.jetson import box2_archive, box2_control, box2_sessions  # type: ignore

PASS, FAIL, NOT_RUN = "PASS", "FAIL", "NOT RUN"
DONE_STATES = (box2_sessions.FINISHED, box2_sessions.SAVED)


def _ro(db: Path, scratch: Path) -> sqlite3.Connection:
    """Open the ledger without creating or changing any file next to it.

    - No ``-wal``/``-shm``: the last writer closed and checkpointed, so the file is complete; ``immutable=1``
      reads it without the shared-memory file a WAL reader would otherwise create.
    - ``-shm`` present: the service has the ledger open; a read-only reader uses the existing files.
    - ``-wal`` without ``-shm`` (a crash): read a private copy of both, so the original stays untouched.
    """
    wal, shm = Path(f"{db}-wal"), Path(f"{db}-shm")
    if not wal.exists() and not shm.exists():
        uri = f"file:{db}?mode=ro&immutable=1"
    elif shm.exists():
        uri = f"file:{db}?mode=ro"
    else:
        scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
        copy = scratch / "ledger-copy.db"
        copy.write_bytes(db.read_bytes())
        Path(f"{copy}-wal").write_bytes(wal.read_bytes())
        uri = f"file:{copy}"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _mode(p: Path) -> Optional[str]:
    try:
        return oct(stat.S_IMODE(p.stat().st_mode))
    except OSError:
        return None


def _local(epoch: Optional[float]) -> str:
    return box2_sessions.local_time(epoch) if epoch else ""


def _export_folders(exports: Path) -> List[Path]:
    if not exports.is_dir():
        return []
    return sorted([p for p in exports.iterdir() if p.is_dir() and (p / "manifest.json").is_file()],
                  key=lambda p: p.stat().st_mtime)


def collect(paths: "box2_control.Paths", cfg: Optional[Dict[str, Any]] = None, verify_hashes: bool = True,
            limit: int = 10, now: Optional[float] = None) -> Dict[str, Any]:
    cfg = cfg if cfg is not None else paths.cfg()
    now = time.time() if now is None else now
    sessions_dir = paths.sessions_dir(cfg)
    db = sessions_dir / "sessions.db"
    exports_dir = sessions_dir.parent / "box2-exports"
    checks: List[Dict[str, Any]] = []

    def check(cid: str, what: str, disposition: str, evidence: str) -> None:
        checks.append({"id": cid, "check": what, "disposition": disposition, "evidence": evidence})

    report: Dict[str, Any] = {"generated_local": _local(now), "sessions_dir_mode": _mode(sessions_dir),
                              "ledger_mode": _mode(db), "sessions": [], "exports": [], "checks": checks}
    if not db.is_file():
        check("A1", "Session ledger exists", FAIL if sessions_dir.exists() else NOT_RUN,
              f"no ledger at <sessions>/sessions.db (sessions folder {'exists' if sessions_dir.exists() else 'missing'}); "
              "run the private rehearsal drill first")
        return report
    modes_ok = report["ledger_mode"] == "0o600" and report["sessions_dir_mode"] == "0o700"
    check("A1", "Session ledger exists with private permissions", PASS if modes_ok else FAIL,
          f"ledger mode {report['ledger_mode']}, sessions folder mode {report['sessions_dir_mode']} "
          "(expected 0o600 and 0o700)")

    scratch_dir = tempfile.TemporaryDirectory(prefix="box2-acceptance-")
    conn = _ro(db, Path(scratch_dir.name))
    try:
        rows = conn.execute("SELECT * FROM sessions ORDER BY created_epoch DESC LIMIT ?", (int(limit),)).fetchall()
        by_state = {r["state"]: r["n"] for r in conn.execute("SELECT state, COUNT(*) n FROM sessions GROUP BY state")}
        by_kind = {r["kind"]: r["n"] for r in conn.execute("SELECT kind, COUNT(*) n FROM sessions GROUP BY kind")}
        report["counts_by_state"], report["counts_by_kind"] = by_state, by_kind
        for r in rows:
            segs = conn.execute("SELECT seq, path, external, duration_s, bytes, sha256, status, asr_status "
                                "FROM segments WHERE session_id=? ORDER BY seq", (r["id"],)).fetchall()
            obs = conn.execute("SELECT COUNT(*) FROM asr_observations WHERE session_id=?", (r["id"],)).fetchone()[0]
            caps = conn.execute("SELECT COUNT(*) FROM caption_lines WHERE session_id=?", (r["id"],)).fetchone()[0]
            runs = conn.execute("SELECT COUNT(*) FROM asr_runs WHERE session_id=?", (r["id"],)).fetchone()[0]
            ev = {e["event"]: e["n"] for e in conn.execute(
                "SELECT event, COUNT(*) n FROM events WHERE session_id=? GROUP BY event", (r["id"],))}
            hashed = missing = mismatched = 0
            media_dir = Path(r["media_dir"])
            if verify_hashes:
                for g in segs:
                    p = Path(g["path"]) if g["external"] else media_dir / g["path"]
                    if not p.is_file():
                        missing += 1
                    elif g["sha256"] and box2_sessions.sha256_file(p) != g["sha256"]:
                        mismatched += 1
                    else:
                        hashed += 1
            asr: Dict[str, int] = {}
            for g in segs:
                asr[g["asr_status"]] = asr.get(g["asr_status"], 0) + 1
            report["sessions"].append({
                "id": r["id"], "kind": r["kind"], "state": r["state"], "privacy": r["privacy"],
                "started_local": _local(r["started_epoch"]), "ended_local": _local(r["ended_epoch"]),
                "saved": bool(r["saved_epoch"]), "end_reason": r["end_reason"], "interrupted": bool(r["interrupted"]),
                "segments": len(segs), "recorded_s": round(sum(g["duration_s"] for g in segs), 1),
                "bytes": sum(g["bytes"] for g in segs), "segments_hashed_ok": hashed if verify_hashes else None,
                "segments_missing": missing, "segments_hash_mismatch": mismatched,
                "transcript_state": r["transcript_state"], "asr_runs": runs, "asr_status": asr,
                "original_observations": obs, "filtered_caption_lines": caps, "events": ev,
                "media_dir_mode": _mode(media_dir)})
    finally:
        conn.close()
        scratch_dir.cleanup()

    rehearsals = [s for s in report["sessions"] if s["kind"] == box2_sessions.KIND_PRIVATE_REHEARSAL]
    done = [s for s in rehearsals if s["state"] in DONE_STATES and s["segments"] > 0 and s["recorded_s"] > 0]
    if done:
        s = done[0]
        check("A2", "A private rehearsal finished with recorded media", PASS,
              f"{s['id']}: {s['state']}, {s['segments']} segment(s), {s['recorded_s']} s, "
              f"interrupted={s['interrupted']}, end: {s['end_reason'] or '-'}")
    else:
        check("A2", "A private rehearsal finished with recorded media", FAIL if rehearsals else NOT_RUN,
              f"{len(rehearsals)} private rehearsal(s) among the latest {limit}, none finished with media"
              if rehearsals else "no private rehearsal in the ledger: run DEPLOYMENT_M5.md Part D, step 10")
    saved = [s for s in report["sessions"] if s["saved"]]
    check("A3", "A session was saved by the owner", PASS if saved else NOT_RUN,
          f"{saved[0]['id']} saved" if saved else "no saved session: run box2-stream save last --title <words>")
    target = done[0] if done else None
    if target is None:
        check("A4", "Transcript produced and kept apart from captions", NOT_RUN, "needs A2")
        check("A5", "Recorded segments match their ledger hashes", NOT_RUN, "needs A2")
    else:
        ts = target["transcript_state"]
        if ts == "complete" and target["original_observations"] > 0:
            disp, note = PASS, ""
        elif ts in ("unavailable", "disabled", "pending"):
            disp, note = NOT_RUN, " (install the speech model: DEPLOYMENT_M5.md Part D, step 11, then transcribe last)"
        elif ts == "complete":
            disp, note = FAIL, (" (the recognizer ran but recognized no speech; this does not say why: run "
                                f"box2-stream audio-check {target['id']} and listen to the session privately)")
        else:
            disp, note = FAIL, ""
        check("A4", "Transcript produced and kept apart from captions", disp,
              f"{target['id']}: transcript {ts}, {target['asr_runs']} run(s), {target['original_observations']} "
              f"original observation(s), {target['filtered_caption_lines']} filtered line(s), segments by ASR status "
              f"{target['asr_status']}{note}")
        if not verify_hashes:
            check("A5", "Recorded segments match their ledger hashes", NOT_RUN, "run without --no-hash")
        else:
            bad = target["segments_missing"] + target["segments_hash_mismatch"]
            check("A5", "Recorded segments match their ledger hashes", PASS if bad == 0 else FAIL,
                  f"{target['segments_hashed_ok']} ok, {target['segments_missing']} missing, "
                  f"{target['segments_hash_mismatch']} changed")
        gaps = target["events"].get("capture_gap", 0)
        check("A6", "No capture gap in the drill session", PASS if gaps == 0 else FAIL,
              f"{gaps} capture_gap event(s); events {target['events']}")

    folders = _export_folders(exports_dir)
    known = {s["id"] for s in report["sessions"]}
    for f in folders[-limit:]:
        try:
            manifest = json.loads((f / "manifest.json").read_text())
            sid = (manifest.get("session") or {}).get("id") or manifest.get("session_id") or ""
            problems = box2_archive.verify_export(f)
            report["exports"].append({"folder": f.name, "session_id": sid, "media_files": len(manifest.get("media", [])),
                                      "verify": "OK" if not problems else f"{len(problems)} problem(s)",
                                      "in_recent_sessions": sid in known})
        except (OSError, ValueError, KeyError) as exc:
            report["exports"].append({"folder": f.name, "verify": f"unreadable: {exc.__class__.__name__}"})
    zips = sorted(p.name for p in exports_dir.glob("*.zip")) if exports_dir.is_dir() else []
    report["export_zips"] = len(zips)
    if report["exports"]:
        bad = [e for e in report["exports"] if e["verify"] != "OK"]
        check("A7", "Export folders verify against their checksums", PASS if not bad else FAIL,
              f"{len(report['exports'])} folder(s), {len(bad)} with problems; {len(zips)} zip file(s) not opened")
    else:
        check("A7", "Export folders verify against their checksums", NOT_RUN,
              f"no export folder in <sessions>/../box2-exports ({len(zips)} zip file(s)); "
              "run box2-stream export last --no-media")

    counts: Dict[str, int] = {}
    try:
        with paths.audit.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    a = json.loads(line)
                except ValueError:
                    continue
                if a.get("event") == "operator_command":
                    counts[str(a.get("command"))] = counts.get(str(a.get("command")), 0) + 1
    except OSError:
        pass
    report["operator_commands"] = counts
    try:
        decision = box2_control.current_decision(paths)[0]
        report["current_mode"] = decision.mode.value
        report["current_reason"] = decision.reason
    except Exception as exc:  # never fail the report on the mode readout
        report["current_mode"] = f"unknown ({exc.__class__.__name__})"
    drill = [k for k in ("rehearse", "finish", "save", "transcribe", "export") if counts.get(k)]
    check("A8", "Owner drill commands are in the audit log", PASS if {"rehearse", "finish"} <= set(drill) else NOT_RUN,
          f"commands seen: {drill or 'none'}; current mode {report['current_mode']}")
    return report


def render(report: Dict[str, Any]) -> str:
    out = ["# BOX2 M5 physical acceptance report", "",
           f"Generated {report['generated_local']}. Read-only: nothing was written, moved or deleted.",
           "No titles, notes, subjects or transcript text are included.", "",
           "| # | Check | Disposition | Evidence |", "|---|---|---|---|"]
    for c in report["checks"]:
        out.append(f"| {c['id']} | {c['check']} | {c['disposition']} | {c['evidence']} |")
    if report["sessions"]:
        out += ["", "## Latest sessions", "", "| Id | Kind | State | Segments | Seconds | Transcript | Hashes ok/missing/changed |",
                "|---|---|---|---|---|---|---|"]
        for s in report["sessions"]:
            out.append(f"| {s['id']} | {s['kind']} | {s['state']}{' (saved)' if s['saved'] else ''} | {s['segments']} | "
                       f"{s['recorded_s']} | {s['transcript_state']} | {s['segments_hashed_ok']}/{s['segments_missing']}/"
                       f"{s['segments_hash_mismatch']} |")
    if report.get("exports"):
        out += ["", "## Exports", ""] + [f"- {e['folder']}: {e['verify']}" for e in report["exports"]]
    return "\n".join(out) + "\n"


def worst(report: Dict[str, Any]) -> int:
    return 1 if any(c["disposition"] == FAIL for c in report["checks"]) else 0
