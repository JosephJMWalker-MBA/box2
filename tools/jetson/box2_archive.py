"""BOX2 retrospective preservation, legacy clip import and portable export (milestone M5).

* ``preserve_from_ring``: copy a time window of the broadcast ring buffer (what was on air) into a
  durable session before the ring overwrites it. The ring only ever holds the broadcast output, and in
  PRIVATE or PRIVATE_REHEARSAL that output contains no room picture or sound, so preserving it never
  creates footage of a private session. The audit log is checked to show which modes were on air;
  windows with no audit coverage (before M2 was installed) need an explicit owner confirmation.
* ``import_saved_clips``: register clips already saved by ``box2_stream.py clip`` as sessions, by
  reference: the original files are never moved, renamed or changed.
* ``export_session``: the portable export, format ``box2-session-export`` version 1 (see
  ``docs/design/SESSION_EXPORT_FORMAT.md``). Media files are copied byte for byte (their SHA-256 match
  the ledger). Original ASR and the filtered captions are separate files. A Big Joke importer, when
  its contract is agreed, reads this format; nothing here depends on Big Joke.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

try:
    import box2_authority
    import box2_capture
    import box2_control
    import box2_reading
    import box2_sessions
except ImportError:  # pragma: no cover
    from tools.jetson import box2_authority, box2_capture, box2_control, box2_reading, box2_sessions  # type: ignore

EXPORT_FORMAT = "box2-session-export"
EXPORT_VERSION = 1
EVIDENCE_NOTE = ("Timestamps record when this device captured or preserved the media. They do not establish "
                 "authorship, a first performance, copyright, or that material was taken from anyone.")
LIVE_CAPTIONS_SOURCE = "live captions log (filtered at the time, not original ASR)"
SRT_IMPORT_SOURCE = "saved clip .srt (filtered live captions, not original ASR)"
FRAG_MP4 = ["-movflags", "+frag_keyframe+empty_moov+default_base_moof"]


def _tool(name: str) -> str:
    default = f"/usr/bin/{name}"
    return default if os.path.exists(default) else (shutil.which(name) or default)


# --------------------------------------------------------------------------- timed text
def _ts(seconds: float, sep: str = ",") -> str:
    ms = int(round(max(0.0, float(seconds)) * 1000))
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_srt(lines: List[Dict[str, Any]]) -> str:
    out = []
    for i, ln in enumerate(lines, 1):
        out.append(f"{i}\n{_ts(ln['start_s'])} --> {_ts(max(ln['end_s'], ln['start_s'] + 0.2))}\n{ln['text'].strip()}\n")
    return "\n".join(out)


def to_vtt(lines: List[Dict[str, Any]]) -> str:
    body = [f"{_ts(ln['start_s'], '.')} --> {_ts(max(ln['end_s'], ln['start_s'] + 0.2), '.')}\n{ln['text'].strip()}\n"
            for ln in lines]
    return "WEBVTT\n\n" + "\n".join(body)


def to_txt(lines: List[Dict[str, Any]]) -> str:
    return "".join(f"[{box2_sessions.hms(ln['start_s'])}] {ln['text'].strip()}\n" for ln in lines)


def parse_srt(text: str) -> List[Dict[str, Any]]:
    pat = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")
    out = []
    for block in re.split(r"\n\s*\n", text.strip()):
        rows = [r for r in block.splitlines() if r.strip()]
        for i, row in enumerate(rows):
            m = pat.search(row)
            if m:
                g = [int(x) for x in m.groups()]
                start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0
                end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000.0
                txt = " ".join(rows[i + 1:]).strip()
                if txt:
                    out.append({"start_s": start, "end_s": end, "text": txt})
                break
    return out


def transcript_lines(store: "box2_sessions.SessionStore", session_id: str, layer: str = "original") -> List[Dict[str, Any]]:
    if layer == "original":
        return [{"start_s": o["start_s"], "end_s": o["end_s"], "text": o["text"]} for o in store.observations(session_id)]
    if layer == "filtered":
        return [{"start_s": c["start_s"], "end_s": c["end_s"], "text": c["text"]} for c in store.caption_lines(session_id)]
    raise ValueError("layer must be original or filtered")


def render_transcript(store, session_id: str, layer: str = "original", fmt: str = "txt") -> str:
    if layer == "original" and fmt == "jsonl":
        return "".join(json.dumps(_observation_record(o), ensure_ascii=False) + "\n" for o in store.observations(session_id))
    lines = transcript_lines(store, session_id, layer)
    return {"txt": to_txt, "srt": to_srt, "vtt": to_vtt}[fmt](lines)


def _observation_record(o: Dict[str, Any]) -> Dict[str, Any]:
    return {"start_s": round(o["start_s"], 3), "end_s": round(o["end_s"], 3), "text": o["text"],
            "segment": o["seq"], "asr_run": o["run_id"], "avg_logprob": o["avg_logprob"],
            "no_speech_prob": o["no_speech_prob"], "words": json.loads(o["words_json"]) if o["words_json"] else None}


# --------------------------------------------------------------------------- audit coverage
def audit_modes(audit_path: Path, start: float, end: float) -> Tuple[bool, List[Dict[str, Any]]]:
    """(covered, intervals) for [start, end] from the audit log's service_start and mode_change records.
    ``covered`` means a record at or before ``start`` shows the mode in force when the window began;
    any part of the window before the first record is reported as unknown."""
    events = []
    try:
        lines = Path(audit_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            e = json.loads(line)
            if e.get("event") not in ("service_start", "mode_change"):
                continue
            ts = datetime.fromisoformat(e["ts_utc"]).timestamp()
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        events.append((ts, str(e.get("mode")), str(e.get("reason", ""))))
    events.sort()
    covered = any(ts <= start for ts, _, _ in events)
    spans: List[Tuple[str, str, float, float]] = []
    current: Optional[Tuple[str, str, float]] = None if covered else ("unknown (no audit record)", "", start)
    for ts, mode, reason in events:
        if ts <= start:
            current = (mode, reason, start)
            continue
        if ts > end:
            break
        if current and ts > current[2]:
            spans.append((current[0], current[1], current[2], ts))
        current = (mode, reason, ts)
    if current:
        spans.append((current[0], current[1], current[2], end))
    return covered, [{"mode": m, "reason": r, "from_local": box2_sessions.local_time(a),
                      "to_local": box2_sessions.local_time(b)} for m, r, a, b in spans]


# --------------------------------------------------------------------------- preserve from the ring
def ring_segments(ring_dir: Path, start: float, end: float, seg_seconds: float) -> List[Tuple[float, Path]]:
    items = []
    for p in Path(ring_dir).glob("seg_*.ts"):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size > 1024 and st.st_mtime - seg_seconds <= end + 1 and st.st_mtime >= start - 1:
            items.append((st.st_mtime, p))
    items.sort()
    return items


def preserve_from_ring(control: "box2_control.Control", minutes: Optional[float] = None,
                       since_epoch: Optional[float] = None, until_epoch: Optional[float] = None, title: str = "",
                       accept_unaudited: bool = False, ffmpeg: Optional[str] = None,
                       ffprobe: Optional[str] = None) -> Dict[str, Any]:
    paths, cfg, store = control.paths, control.cfg, control.store
    now = control.clock()
    end = float(until_epoch if until_epoch is not None else now)
    start = float(since_epoch if since_epoch is not None else end - float(minutes or 10) * 60.0)
    if end <= start:
        raise box2_control.CommandError("The window is empty.")
    seg_seconds = float(cfg.get("clip_segment_seconds", 15))
    ring_dir = paths.clip_base(cfg) / "ring"
    segs = ring_segments(ring_dir, start, end, seg_seconds)
    if not segs:
        raise box2_control.CommandError(f"The ring buffer has nothing between {box2_sessions.local_time(start)} and "
                                        f"{box2_sessions.local_time(end)} (it keeps about 12 hours).")
    covered, modes = audit_modes(paths.audit, start, end)
    if not covered and not accept_unaudited:
        raise box2_control.CommandError(
            "The audit log does not cover this window (it starts later), so this device cannot show which mode was "
            "on air. If you know the broadcast in that window was authorized, run again with --accept-unaudited; "
            "that confirmation is recorded.")
    free = box2_control.disk_free_gb(paths.sessions_dir(cfg))
    need_gb = sum(p.stat().st_size for _, p in segs) / 1e9 + box2_control.session_settings(cfg)["stop_free_gb"]
    if free < need_gb:
        raise box2_control.CommandError(f"Not enough disk: {free:.1f} GB free, {need_gb:.1f} GB needed.")
    first_start = segs[0][0] - seg_seconds
    policy = box2_authority.AuthorityPolicy.from_config(cfg)
    session = store.create_session(
        box2_sessions.KIND_PRESERVED_BROADCAST, title=title, authorized_by=control.operator, origin=control.origin,
        transcribe=policy.session_transcription, now=now,
        provenance={"source": "broadcast ring buffer (the on-air picture and sound, with overlays)",
                    "window_local": [box2_sessions.local_time(start), box2_sessions.local_time(end)],
                    "audit_coverage": covered, "owner_confirmed_unaudited": bool(accept_unaudited and not covered),
                    "modes_on_air": modes, "ring_files": [p.name for _, p in segs]})
    sid = session["id"]
    store.update(sid, started_epoch=first_start, state=box2_sessions.RECORDING)
    media = store.media_dir(session)
    ffmpeg = ffmpeg or _tool("ffmpeg")
    try:
        for i, (mtime, src) in enumerate(segs):
            out = media / f"seg-{i:05d}.mp4"
            res = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-map", "0",
                                  "-c", "copy", "-bsf:a", "aac_adtstoasc", *FRAG_MP4, str(out)],
                                 capture_output=True, text=True, timeout=120)
            if res.returncode != 0:
                store.event(sid, "preserve_segment_failed", {"file": src.name, "error": res.stderr.strip()[:300]})
                continue
            dur = box2_capture.probe_duration(out, ffprobe) or seg_seconds
            store.add_segment(sid, i, out.name, (mtime - seg_seconds) - first_start, dur)
    except BaseException:
        store.finish(sid, "preservation interrupted")
        raise
    caps = _live_captions(paths.clip_base(cfg) / "captions.jsonl", start, end, first_start)
    if caps:
        store.add_caption_lines(sid, caps, LIVE_CAPTIONS_SOURCE)
    s = store.finish(sid, "preserved from the broadcast ring")
    control.audit("preserve", session_id=sid, window_local=[box2_sessions.local_time(start),
                                                            box2_sessions.local_time(end)],
                  audit_coverage=covered, accept_unaudited=bool(accept_unaudited))
    return s


def _live_captions(log_path: Path, start: float, end: float, base: float) -> List[Dict[str, Any]]:
    out = []
    try:
        for line in Path(log_path).read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
                s, t = float(e["start_epoch"]), float(e["end_epoch"])
            except (ValueError, KeyError, TypeError):
                continue
            if t >= start and s <= end and str(e.get("text", "")).strip():
                out.append({"start_s": max(0.0, s - base), "end_s": max(0.0, t - base), "text": str(e["text"])})
    except OSError:
        pass
    return out


# --------------------------------------------------------------------------- legacy clips
def import_saved_clips(control: "box2_control.Control", ffprobe: Optional[str] = None) -> List[Dict[str, Any]]:
    """Register every clip in <clip_dir>/saved as a session, by reference. Originals are not touched."""
    paths, store = control.paths, control.store
    saved_dir = paths.clip_base(control.cfg) / "saved"
    known = set()
    for s in store.list_sessions(kinds=[box2_sessions.KIND_IMPORTED_CLIP], limit=100000):
        known.add(json.loads(s["provenance_json"] or "{}").get("original_path"))
    imported = []
    policy = box2_authority.AuthorityPolicy.from_config(control.cfg)
    for mp4 in sorted(saved_dir.glob("*.mp4")):
        real = str(mp4.resolve())
        if real in known:
            continue
        st = mp4.stat()
        dur = box2_capture.probe_duration(mp4, ffprobe) or 0.0
        session = store.create_session(
            box2_sessions.KIND_IMPORTED_CLIP, title=mp4.stem, authorized_by=control.operator, origin=control.origin,
            transcribe=policy.session_transcription,
            provenance={"original_path": real, "original_mtime_local": box2_sessions.local_time(st.st_mtime),
                        "source": "clip saved earlier from the broadcast ring (on-air composite)",
                        "note": "referenced in place; never moved or modified"})
        sid = session["id"]
        store.update(sid, started_epoch=st.st_mtime - dur, state=box2_sessions.RECORDING)
        store.add_segment(sid, 0, real, 0.0, dur, external=True)
        srt = mp4.with_suffix(".srt")
        if srt.exists():
            store.add_caption_lines(sid, parse_srt(srt.read_text(encoding="utf-8", errors="replace")), SRT_IMPORT_SOURCE)
        store.finish(sid, "imported saved clip")
        imported.append(store.require(sid))
    if imported:
        control.audit("import-clips", count=len(imported))
    return imported


# --------------------------------------------------------------------------- portable export
def program_for_export(provenance: Dict[str, Any], include_private: bool = False) -> Dict[str, Any]:
    """The session's program record for an export: private fields (notes, rights references) are withheld unless
    the owner asks for them; every value stays labelled as entered by the operator."""
    prog = provenance.get("program") if isinstance(provenance.get("program"), dict) else None
    if not prog:
        return provenance
    meta = {}
    for k, v in (prog.get("metadata") or {}).items():
        public = bool((v or {}).get("public")) if isinstance(v, dict) else False
        if public or include_private:
            meta[k] = v
        else:
            meta[k] = {"value": None, "public": False, "withheld": "private field (export with private details)"}
    return dict(provenance, program=dict(prog, metadata=meta))


def export_session(store: "box2_sessions.SessionStore", session_id: str, dest_dir: os.PathLike,
                   include_media: bool = True, make_zip: bool = False, exported_by: str = "owner",
                   include_reference: bool = False, include_private_program: bool = False) -> Path:
    """``include_reference``: also the reading source text and its alignment (it may be protected text: off by
    default). ``include_private_program``: the program's private fields (notes, rights references)."""
    s = store.require(session_id)
    if s["state"] in box2_sessions.ACTIVE_STATES:
        raise box2_control.CommandError("Finish the session before exporting it.")
    dest_dir = Path(dest_dir).expanduser()
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / session_id
    n = 2
    while out.exists() or out.with_suffix(".zip").exists():  # never overwrite an earlier export
        out = dest_dir / f"{session_id}-{n}"
        n += 1
    out.mkdir()
    files: Dict[str, str] = {}

    def write(name: str, text: str) -> None:
        (out / name).write_text(text, encoding="utf-8")

    obs = store.observations(session_id)
    write("transcript.original.jsonl", "".join(json.dumps(_observation_record(o), ensure_ascii=False) + "\n" for o in obs))
    orig = transcript_lines(store, session_id, "original")
    write("transcript.original.txt", to_txt(orig))
    write("transcript.original.srt", to_srt(orig))
    write("transcript.original.vtt", to_vtt(orig))
    caps = store.caption_lines(session_id)
    write("captions.filtered.srt", to_srt([{"start_s": c["start_s"], "end_s": c["end_s"], "text": c["text"]} for c in caps]))
    write("highlights.json", json.dumps([{"start_s": h["start_s"], "end_s": h["end_s"], "label": h["label"],
                                          "note": h["note"], "created_local": box2_sessions.local_time(h["created_epoch"])}
                                         for h in store.highlights(session_id)], indent=1))
    write("events.json", json.dumps(store.events(session_id), indent=1, default=str))
    media = []
    for g in store.segments(session_id):
        src = store.segment_path(s, g)
        entry = {"seq": g["seq"], "start_offset_s": round(g["start_offset_s"], 3), "duration_s": round(g["duration_s"], 3),
                 "bytes": g["bytes"], "sha256": g["sha256"], "status": g["status"], "file": None}
        if include_media and src.exists():
            (out / "media").mkdir(exist_ok=True)
            dst = out / "media" / f"seg-{g['seq']:05d}{src.suffix}"
            shutil.copyfile(src, dst)
            entry["file"] = f"media/{dst.name}"
        media.append(entry)
    caption_sources = sorted({c["source"] for c in caps})
    provenance = json.loads(s["provenance_json"] or "{}")
    reading_layer: Dict[str, Any] = {}
    reading = box2_reading.Reading(store, session_id)
    try:
        ref = reading.reference()
    except box2_reading.ReadingError:
        ref = None
    if ref is not None or provenance.get("program"):
        fb = reading.feedback()
        write("reading.feedback.json", json.dumps(fb, indent=1))
        reading_layer = {"feedback": "reading.feedback.json", "source_text_attached": ref is not None,
                         "source_text_included": False, "note": box2_reading.SOURCE_NOTE}
        if ref is not None and include_reference:
            a = reading.ensure_alignment()
            lines = box2_reading.aligned_lines(ref[0], a)
            write("reading.source.txt", ref[0])
            write("reading.alignment.json", json.dumps(a, indent=1))
            write("reading.aligned.srt", to_srt(box2_reading.timed_only(lines)))
            reading_layer.update(source_text_included=True, source="reading.source.txt",
                                 source_record={k: ref[1].get(k) for k in ("sha256", "words", "note", "entered_utc")},
                                 alignment="reading.alignment.json", aligned_captions="reading.aligned.srt",
                                 aligned_note=box2_reading.ALIGNED_NOTE)
    manifest = {
        "format": EXPORT_FORMAT, "version": EXPORT_VERSION,
        "exported_at_utc": box2_sessions.utc_iso(time.time()), "exported_by": exported_by,
        "session": {
            "id": s["id"], "kind": s["kind"], "kind_label": box2_sessions.KIND_LABELS.get(s["kind"]),
            "privacy": s["privacy"], "title": s["title"], "notes": s["notes"], "state": s["state"],
            "subject": s["subject"], "consent_ref_recorded": bool(s["consent_ref"]), "authorized_by": s["authorized_by"],
            "origin": s["origin"], "created_utc": box2_sessions.utc_iso(s["created_epoch"]),
            "started_utc": box2_sessions.utc_iso(s["started_epoch"]), "ended_utc": box2_sessions.utc_iso(s["ended_epoch"]),
            "started_local": box2_sessions.local_time(s["started_epoch"]), "timezone": box2_sessions.LOCAL_TZ,
            "end_reason": s["end_reason"], "interrupted": bool(s["interrupted"]),
            "transcript_state": s["transcript_state"],
            "authority": json.loads(s["authority_json"] or "{}"),
            "provenance": program_for_export(provenance, include_private_program),
        },
        "time_base": "seconds from session start (started_utc); media offsets and transcript times share it",
        "media": media,
        "layers": {
            "original_asr": {"files": ["transcript.original.jsonl", "transcript.original.txt", "transcript.original.srt",
                                       "transcript.original.vtt"], "observations": len(obs),
                             "runs": [{"engine": r["engine"], "model": r["model"], "params": json.loads(r["params_json"])}
                                      for r in store.asr_runs(session_id)]},
            "filtered_captions": {"file": "captions.filtered.srt", "lines": len(caps), "sources": caption_sources},
            "highlights": {"file": "highlights.json"},
            **({"reading": reading_layer} if reading_layer else {}),
        },
        "evidence_note": EVIDENCE_NOTE,
    }
    write("manifest.json", json.dumps(manifest, indent=1, ensure_ascii=False))
    for p in sorted(out.rglob("*")):
        if p.is_file():
            files[str(p.relative_to(out))] = box2_sessions.sha256_file(p)
    write("SHA256SUMS", "".join(f"{h}  {name}\n" for name, h in sorted(files.items())))
    if make_zip:
        zpath = out.with_suffix(".zip")
        with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(out.rglob("*")):
                if p.is_file():
                    zf.write(p, arcname=f"{out.name}/{p.relative_to(out)}")
        shutil.rmtree(out)
        return zpath
    return out


EXPORTERS = {"portable": export_session}  # an optional Big Joke adapter registers here once its contract exists


def verify_export(folder: os.PathLike) -> List[str]:
    """Problems found in an export folder (empty list = every file matches SHA256SUMS and the ledger hashes)."""
    folder = Path(folder)
    problems = []
    sums = {}
    for line in (folder / "SHA256SUMS").read_text().splitlines():
        h, _, name = line.partition("  ")
        sums[name] = h
    for name, h in sums.items():
        p = folder / name
        if not p.exists():
            problems.append(f"missing {name}")
        elif box2_sessions.sha256_file(p) != h:
            problems.append(f"changed {name}")
    manifest = json.loads((folder / "manifest.json").read_text())
    for m in manifest["media"]:
        if m["file"] and m["sha256"] and box2_sessions.sha256_file(folder / m["file"]) != m["sha256"]:
            problems.append(f"media {m['file']} differs from the recorded hash")
    return problems
