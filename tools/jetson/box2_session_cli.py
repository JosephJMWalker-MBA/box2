"""Owner commands for rehearsals, recordings and the session archive (milestone M5).

Called by ``box2_stream.py`` (``box2-stream <command> ...``); every command goes through the shared
command layer in ``box2_control.py``, the same one the Director Console uses.

    rehearse --private [MINUTES] [--title T] [--guest-consent REF]
    rehearse --public [MINUTES]
    finish [--then standby|auto|private]      cancel        restore-standby
    save [SESSION] [--title T] [--note N]
    record start [--title T] | record stop
    session                                   the active session and its timers
    sessions [list] [--all] [--limit N] [--json]
    sessions show SESSION [--json] | restore SESSION | delete SESSION --confirm SESSION | purge
    transcript SESSION [--filtered] [--format txt|srt|vtt|jsonl]
    transcribe SESSION [--retry-failed]
    search WORDS...
    highlight SESSION START END [LABEL] [--note N] | highlight SESSION --remove ID
    export SESSION [--dest DIR] [--no-media] [--zip] [--include-reference] [--include-private]
    verify-export FOLDER
    reading SESSION attach FILE [--note N] | show | align | feedback [--json] | aligned [--format txt|srt] | remove
                                              reading practice against a source text (private; Issue #11)
    preserve MINUTES [--ending-minutes-ago N] [--title T] [--accept-unaudited]
    import-clips
    capture-selftest [--seconds N] [--keep] [--asr] [--speech]   offline check of the recorder on this machine
    audio-check SESSION [--json] [--all] [--no-save]   what the recorded audio contains, beside the transcript
    audio-path [--json]                       where the capture and the broadcast microphone take their audio

SESSION is a full id, a unique part of one (for example its last four characters), or "last".
Exit status: 0 done, 2 refused (nothing changed), 1 unexpected error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

try:
    import box2_acceptance
    import box2_archive
    import box2_audio_diag
    import box2_control
    import box2_reading
    import box2_sessions
    import box2_transcribe
except ImportError:  # pragma: no cover
    from tools.jetson import (box2_acceptance, box2_archive, box2_audio_diag, box2_control,  # type: ignore
                              box2_reading, box2_sessions, box2_transcribe)

COMMANDS = ("rehearse", "finish", "cancel", "save", "record", "restore-standby", "session", "sessions",
            "transcript", "transcribe", "search", "highlight", "highlights", "export", "verify-export",
            "preserve", "import-clips", "capture-selftest", "acceptance-report", "reading", "audio-check",
            "audio-path")
CommandError = box2_control.CommandError


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse exits 2 on usage errors: the same "refused" status
        raise CommandError(f"{self.prog}: {message}")


def resolve_id(store: "box2_sessions.SessionStore", text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise CommandError("Name a session (its id, a unique part of it, or \"last\").")
    if text in ("last", "latest"):
        # The newest session with something in it: cancelled ones and ones that recorded nothing are skipped.
        newest = store.list_sessions(states=(box2_sessions.REQUESTED, box2_sessions.RECORDING,
                                             box2_sessions.FINISHED, box2_sessions.SAVED), limit=1)
        if newest:
            return newest[0]["id"]
        raise CommandError("There are no recorded sessions yet (cancelled and failed ones are skipped; "
                           "\"box2-stream sessions --all\" lists them).")
    if store.get(text):
        return text
    matches = [s["id"] for s in store.list_sessions(limit=100000) if text in s["id"]]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise CommandError(f"No session matches {text!r}. List them with \"box2-stream sessions\".")
    raise CommandError(f"{text!r} matches {len(matches)} sessions; give more of the id.")


def _summary_line(s: Dict[str, Any]) -> str:
    title = f" \"{s['title']}\"" if s["title"] else ""
    flags = []
    if s.get("interrupted"):
        flags.append("interrupted")
    if s["state"] in box2_sessions.ACTIVE_STATES and s.get("remaining_s") is not None:
        flags.append(f"{box2_sessions.hms(s['remaining_s'])} left")
    return (f"{s['id']}  {s['kind_label']:<19} {s['state']:<9} {s['started_local'] or s['created_local']}  "
            f"{box2_sessions.hms(s['recorded_s'])} recorded, transcript {s['transcript_state']}{title}"
            + (f" ({', '.join(flags)})" if flags else ""))


def _print(obj: Any, as_json: bool, text: str) -> None:
    print(json.dumps(obj, indent=2, default=str) if as_json else text)


def main(argv: List[str], paths: Optional["box2_control.Paths"] = None, origin: str = "cli",
         operator: str = "owner") -> int:
    paths = paths or box2_control.Paths.from_home()
    control = box2_control.Control(paths, origin=origin, operator=operator)
    try:
        return _dispatch(argv, control)
    except CommandError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return exc.code
    except KeyError as exc:
        print(f"Refused: {str(exc).strip(chr(39))}", file=sys.stderr)
        return 2


def _dispatch(argv: List[str], c: "box2_control.Control") -> int:
    if not argv:
        raise CommandError("no command")
    cmd, rest = argv[0], argv[1:]
    if cmd == "rehearse":
        p = _Parser(prog="box2-stream rehearse", add_help=False)
        g = p.add_mutually_exclusive_group()
        g.add_argument("--private", action="store_true")
        g.add_argument("--public", action="store_true")
        p.add_argument("minutes", nargs="?", type=float)
        p.add_argument("--title", default="")
        p.add_argument("--guest-consent", default="")
        a = p.parse_args(rest)
        if not (a.private or a.public):
            raise CommandError(
                "say which rehearsal you mean: \"box2-stream rehearse --private [minutes]\" records on this device "
                "only and broadcasts nothing from the room; \"box2-stream rehearse --public [minutes]\" puts the "
                "stage camera and microphone ON AIR. Nothing was changed.")
        if a.public:
            if a.title or a.guest_consent:
                raise CommandError("--title and --guest-consent belong to a private rehearsal.")
            print(c.rehearse_public(a.minutes if a.minutes is not None else 120.0))
            return 0
        _, msg = c.rehearsal_start(a.minutes, title=a.title, guest_consent=a.guest_consent)
        print(msg)
        return 0
    if cmd == "finish":
        p = _Parser(prog="box2-stream finish", add_help=False)
        p.add_argument("--then", choices=("standby", "auto", "private"), default="standby")
        a = p.parse_args(rest)
        print(c.finish(then=a.then)[1])
        return 0
    if cmd == "cancel":
        print(c.cancel()[1])
        return 0
    if cmd == "restore-standby":
        print(c.restore_standby())
        return 0
    if cmd == "save":
        p = _Parser(prog="box2-stream save", add_help=False)
        p.add_argument("session", nargs="?")
        p.add_argument("--title")
        p.add_argument("--note")
        a = p.parse_args(rest)
        sid = resolve_id(c.store, a.session) if a.session else None
        print(c.save(sid, title=a.title, notes=a.note)[1])
        return 0
    if cmd == "record":
        p = _Parser(prog="box2-stream record", add_help=False)
        p.add_argument("action", choices=("start", "stop"))
        p.add_argument("--title", default="")
        a = p.parse_args(rest)
        print((c.record_start(a.title) if a.action == "start" else c.record_stop())[1])
        return 0
    if cmd == "session":
        st = c.status()
        s = st["session"]
        if not s:
            print(f"No active session. Mode: {st['mode_label']} ({st['reason']}). "
                  f"{st['disk_free_gb']} GB free for sessions.")
            return 0
        rec = "RECORDING" if st["recording"] else "NOT RECORDING (stream service not attached)"
        print(f"{s['kind_label'].upper()} {s['id']}: {rec}; {box2_sessions.hms(s['elapsed_s'])} elapsed"
              + (f", {box2_sessions.hms(s['remaining_s'])} left" if s.get("remaining_s") is not None else "")
              + f"; {box2_sessions.hms(s['recorded_s'])} in {s['segments']} segment(s); transcript "
              f"{s['transcript_state']}. On air: {'room' if st['authorities']['room_video'] else 'house programming only'}.")
        return 0
    if cmd == "sessions":
        return _sessions(rest, c)
    if cmd == "transcript":
        p = _Parser(prog="box2-stream transcript", add_help=False)
        p.add_argument("session")
        p.add_argument("--filtered", action="store_true", help="the filtered caption layer instead of the original")
        p.add_argument("--format", choices=("txt", "srt", "vtt", "jsonl"), default="txt")
        a = p.parse_args(rest)
        sid = resolve_id(c.store, a.session)
        layer = "filtered" if a.filtered else "original"
        if a.filtered and a.format == "jsonl":
            raise CommandError("jsonl is available for the original layer only.")
        sys.stdout.write(box2_archive.render_transcript(c.store, sid, layer, a.format))
        return 0
    if cmd == "transcribe":
        p = _Parser(prog="box2-stream transcribe", add_help=False)
        p.add_argument("session")
        p.add_argument("--retry-failed", action="store_true")
        a = p.parse_args(rest)
        sid = resolve_id(c.store, a.session)
        try:
            engine = box2_transcribe.engine_from_config(c.cfg)
        except box2_transcribe.TranscriptionUnavailable as exc:
            raise CommandError(str(exc))
        result = box2_transcribe.transcribe_session(c.store, sid, engine, retry_failed=a.retry_failed,
                                                    log=lambda m: print(m, file=sys.stderr))
        c.audit("transcribe", session_id=sid, result=result.get("state"))
        print(json.dumps(result))
        return 0 if result["state"] in ("complete", "none", "disabled") else 2
    if cmd == "search":
        if not rest:
            raise CommandError("usage: box2-stream search WORDS...")
        hits = c.store.search(" ".join(rest))
        if not hits:
            print("No matches in the original transcripts.")
        for h in hits:
            print(f"{h['session_id']}  {box2_sessions.hms(h['start_s'])}  {h['text'].strip()}"
                  + (f"   [{h['title']}]" if h["title"] else ""))
        return 0
    if cmd in ("highlight", "highlights"):
        return _highlight(cmd, rest, c)
    if cmd == "reading":
        return _reading(rest, c)
    if cmd == "export":
        p = _Parser(prog="box2-stream export", add_help=False)
        p.add_argument("session")
        p.add_argument("--dest")
        p.add_argument("--no-media", action="store_true")
        p.add_argument("--zip", action="store_true")
        p.add_argument("--include-reference", action="store_true",
                       help="also the reading source text and alignment (it may be protected text)")
        p.add_argument("--include-private", action="store_true", help="also the program's private fields")
        a = p.parse_args(rest)
        sid = resolve_id(c.store, a.session)
        dest = Path(a.dest).expanduser() if a.dest else c.paths.sessions_dir(c.cfg).parent / "box2-exports"
        out = box2_archive.export_session(c.store, sid, dest, include_media=not a.no_media, make_zip=a.zip,
                                          exported_by=c.operator, include_reference=a.include_reference,
                                          include_private_program=a.include_private)
        c.audit("export", session_id=sid, media=not a.no_media, zip=a.zip,
                **({"reference": True} if a.include_reference else {}),
                **({"private_program": True} if a.include_private else {}))
        print(f"Exported {sid} to {out} (format {box2_archive.EXPORT_FORMAT} v{box2_archive.EXPORT_VERSION}).")
        return 0
    if cmd == "acceptance-report":
        p = _Parser(prog="box2-stream acceptance-report", add_help=False)
        p.add_argument("--json", action="store_true")
        p.add_argument("--no-hash", action="store_true")
        p.add_argument("--limit", type=int, default=10)
        p.add_argument("--out", default="")
        a = p.parse_args(rest)
        report = box2_acceptance.collect(c.paths, c.cfg, verify_hashes=not a.no_hash, limit=max(1, min(a.limit, 100)))
        text = json.dumps(report, indent=1) if a.json else box2_acceptance.render(report)
        if a.out:
            out = Path(a.out).expanduser()
            if out.exists():
                raise CommandError(f"{out} exists; choose a new file name.")
            out.write_text(text)
            os.chmod(out, 0o600)
            print(f"Report written to {out} (mode 600).")
        else:
            print(text, end="")
        return box2_acceptance.worst(report)
    if cmd == "verify-export":
        if len(rest) != 1:
            raise CommandError("usage: box2-stream verify-export FOLDER")
        problems = box2_archive.verify_export(Path(rest[0]).expanduser())
        print("OK: every file matches SHA256SUMS and the recorded media hashes." if not problems
              else "\n".join(problems))
        return 0 if not problems else 2
    if cmd == "preserve":
        p = _Parser(prog="box2-stream preserve", add_help=False)
        p.add_argument("minutes", type=float)
        p.add_argument("--ending-minutes-ago", type=float, default=0.0)
        p.add_argument("--title", default="")
        p.add_argument("--accept-unaudited", action="store_true")
        a = p.parse_args(rest)
        if not 0 < a.minutes <= 720:
            raise CommandError("Choose 1 to 720 minutes (the ring keeps about 12 hours).")
        end = c.clock() - a.ending_minutes_ago * 60.0
        s = box2_archive.preserve_from_ring(c, since_epoch=end - a.minutes * 60.0, until_epoch=end, title=a.title,
                                            accept_unaudited=a.accept_unaudited)
        summary = c.store.summary(s)
        print(f"Preserved {s['id']}: {box2_sessions.hms(summary['recorded_s'])} of the broadcast in "
              f"{summary['segments']} segment(s). It no longer expires with the ring buffer.")
        return 0
    if cmd == "capture-selftest":
        p = _Parser(prog="box2-stream capture-selftest", add_help=False)
        p.add_argument("--seconds", type=float, default=8.0)
        p.add_argument("--keep", action="store_true")
        p.add_argument("--asr", action="store_true", help="also load the configured speech model (no network)")
        p.add_argument("--speech", action="store_true",
                       help="also record synthetic speech, silence and a source without audio, and check each")
        a = p.parse_args(rest)
        return capture_selftest(a.seconds, keep=a.keep, check_asr=a.asr, real_cfg=c.cfg, speech=a.speech)
    if cmd == "audio-check":
        p = _Parser(prog="box2-stream audio-check", add_help=False)
        p.add_argument("session")
        p.add_argument("--json", action="store_true")
        p.add_argument("--all", action="store_true", help=f"every segment (default: up to "
                                                          f"{box2_audio_diag.DEFAULT_MAX_SEGMENTS}, evenly spread)")
        p.add_argument("--no-save", action="store_true", help="do not keep the result beside the session")
        a = p.parse_args(rest)
        sid = resolve_id(c.store, a.session)
        if c.store.require(sid)["state"] in box2_sessions.ACTIVE_STATES:
            raise CommandError("Finish the session first: a segment still being written cannot be checked.")
        result = box2_audio_diag.check_session(c.store, sid, cfg=c.cfg,
                                               max_segments=None if a.all else box2_audio_diag.DEFAULT_MAX_SEGMENTS)
        if not a.no_save:
            box2_audio_diag.save_check(c.store, result)
        c.audit("audio_check", session_id=sid, verdict=result["verdict"], counts=result["counts"])
        _print(result, a.json, box2_audio_diag.format_check(result))
        return 0
    if cmd == "audio-path":
        p = _Parser(prog="box2-stream audio-path", add_help=False)
        p.add_argument("--json", action="store_true")
        a = p.parse_args(rest)
        path = box2_audio_diag.capture_audio_path(c.cfg)
        _print(path, a.json, box2_audio_diag.format_path(path))
        return 0
    if cmd == "import-clips":
        imported = box2_archive.import_saved_clips(c)
        print(f"Registered {len(imported)} saved clip(s) as sessions (the original files are unchanged).")
        for s in imported:
            print(f"  {s['id']}  {s['title']}")
        return 0
    raise CommandError(f"unknown command {cmd!r}")


SPEECH_TEXT = "Box two audio check. One. Two. Three. Four. Five."
SPEECH_WORDS = ("one", "two", "three", "four", "five")


def synthetic_sources(root: Path, ffmpeg: str, seconds: float = 6.0) -> Dict[str, Any]:
    """Synthetic FLV sources like the NVR's: a test tone, speech (ffmpeg flite, when built in), digital
    silence, and video with no audio stream. Returns {name: path or None} and the video codec used."""
    import subprocess
    encoders = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    filters = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    vcodec = "libx264" if " libx264 " in encoders else "flv"
    video = ["-f", "lavfi", "-i", f"testsrc=size=640x360:rate=15:duration={seconds:g}"]
    venc = ["-c:v", vcodec, "-g", "15", "-pix_fmt", "yuv420p"]
    aenc = ["-c:a", "aac", "-b:a", "64k", "-ar", "48000"]
    specs = {
        "tone": video + ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds:g}"] + venc + aenc,
        "silence": video + ["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=mono", "-shortest"] + venc + aenc,
        "no-audio": video + venc,
    }
    if " flite " in filters:
        # The speech repeats for the whole source, so every recorded segment holds some of it.
        specs["speech"] = video + ["-f", "lavfi", "-i", f"flite=text='{SPEECH_TEXT}',aloop=loop=-1:size=400000,"
                                   f"atrim=duration={seconds:g}", "-af", "aresample=48000"] + venc + aenc
    out: Dict[str, Any] = {"vcodec": vcodec, "speech_available": "speech" in specs}
    for name, args in specs.items():
        dest = root / f"{name}.flv"
        res = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args, "-f", "flv", str(dest)],
                             capture_output=True, text=True, timeout=120)
        out[name] = dest if res.returncode == 0 else None
        if res.returncode != 0:
            out[name + "_error"] = res.stderr.strip()[:200]
    return out


def capture_selftest(seconds: float = 8.0, keep: bool = False, check_asr: bool = False,
                     real_cfg: Optional[Dict[str, Any]] = None, out=print, speech: bool = False) -> int:
    """Record synthetic H.264/AAC FLV sources (like the NVR's) through the real recorder and controller in a
    throw-away folder. No camera, NVR, network, Twitch or real state file is touched.

    With ``speech``, also records synthetic speech, digital silence and a source without audio, and checks
    that the audio check tells them apart. With ``check_asr`` as well, the configured speech model (local files
    only) transcribes the synthetic speech and the silence: this separates the recognizer on this device from
    the room's audio source.
    """
    import shutil
    import subprocess
    import tempfile
    try:
        import box2_capture
    except ImportError:  # pragma: no cover
        from tools.jetson import box2_capture  # type: ignore
    root = Path(tempfile.mkdtemp(prefix="box2-capture-selftest-"))
    results: List[tuple] = []

    def report(ok: Optional[bool], name: str, detail: str) -> None:
        results.append((ok, name, detail))
        out(f"{'NOT RUN' if ok is None else 'PASS' if ok else 'FAIL'}  {name}: {detail}")

    ctl = None
    recorded: Dict[str, str] = {}
    store = None
    try:
        home = root / "home"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({
            "sessions": {"dir": str(root / "sessions"), "segment_seconds": 2, "min_free_gb_to_start": 0,
                         "stop_free_gb": 0, "asr_engine": "none"}, "clip_dir": str(root / "clips")}))
        paths = box2_control.Paths.from_home(home)
        ffmpeg = box2_capture._tool("ffmpeg")
        sources = synthetic_sources(root, ffmpeg)
        src = sources.get("tone")
        report(src is not None, "synthetic-source", f"{sources['vcodec']}+aac FLV" if src
               else sources.get("tone_error", "could not generate"))
        if src is None:
            return 1
        current = {"src": str(src)}
        box2_control.update_state(paths, desired="on", view="auto")
        ctl = box2_capture.CaptureController(paths, lambda: current["src"], cfg=paths.cfg(), poll_s=0.25,
                                             realtime_source=True, loop_source=True,
                                             transcribe_launcher=lambda sid: None, log=lambda m: None)
        ctl.start()
        control = box2_control.Control(paths, origin="selftest", operator="selftest")
        session, _ = control.rehearsal_start(minutes=5)
        sid = session["id"]
        time.sleep(max(4.0, seconds))
        recording = bool(ctl.status.get("recording"))
        report(recording, "recorder-running", "ffmpeg recorded the source" if recording else ctl.last_error or "not running")
        s, _ = control.finish()
        report(s["state"] == box2_sessions.FINISHED, "session-finished", f"state {s['state']} ({s['end_reason']})")
        decision = box2_control.current_decision(paths)[0]
        report(decision.mode.value == "standby", "returns-to-standby", decision.mode.value)
        store = control.store
        segs = store.segments(sid)
        total = sum(g["duration_s"] for g in segs)
        report(bool(segs) and abs(total - seconds) <= 4.0, "segments", f"{len(segs)} segment(s), {total:.1f} s recorded")
        bad = []
        for g in segs:
            path = store.segment_path(s, g)
            if box2_sessions.sha256_file(path) != g["sha256"]:
                bad.append(f"{path.name}: hash")
            probe = subprocess.run([box2_capture._tool("ffprobe"), "-v", "error", "-show_entries",
                                    "stream=codec_type", "-of", "csv=p=0", str(path)],
                                   capture_output=True, text=True, timeout=30).stdout.split()
            if sorted(probe) != ["audio", "video"]:
                bad.append(f"{path.name}: streams {probe}")
        report(bool(segs) and not bad, "segment-integrity", "every segment hashes and has video+audio" if not bad
               else "; ".join(bad))
        exported = box2_archive.export_session(store, sid, root / "export")
        problems = box2_archive.verify_export(exported)
        report(not problems, "portable-export", "verified" if not problems else "; ".join(problems))
        if speech:
            expect = {"speech": "signal", "silence": "silent_source", "no-audio": "no_audio_track"}
            for name, want in expect.items():
                if sources.get(name) is None:
                    report(None if name == "speech" else False, f"audio-{name}",
                           "ffmpeg here has no flite voice: synthetic speech cannot be made"
                           if name == "speech" else sources.get(name + "_error", "could not generate"))
                    continue
                current["src"] = str(sources[name])
                sess, _ = control.rehearsal_start(minutes=5)
                time.sleep(max(4.0, min(seconds, 6.0)))
                control.finish()
                recorded[name] = sess["id"]
                chk = box2_audio_diag.check_session(store, sess["id"], max_segments=None)
                got = [r["audio"] for r in chk["segments"]]
                mono = [r["mono"] for r in chk["segments"] if r["mono"]]
                peak = max((m["peak_dbfs"] for m in mono if m["peak_dbfs"] is not None), default=None)
                ok = bool(got) and all(g == want for g in got)
                report(ok, f"audio-{name}", f"{len(got)} segment(s) read as {sorted(set(got)) or 'nothing'}"
                       f" (expected {want}); loudest {peak if peak is not None else '-'} dBFS")
    except Exception as exc:
        report(False, "selftest", f"{exc.__class__.__name__}: {exc}")
    finally:
        if ctl is not None:
            ctl.stop("selftest done")
    if check_asr:
        try:
            engine = box2_transcribe.engine_from_config(real_cfg or {})
            if engine is None:
                report(False, "asr-model", "transcription engine switched off (sessions.asr_engine)")
            else:
                t0 = time.monotonic()
                engine.ensure_ready()
                report(True, "asr-model", f"{engine.model} loaded from {engine.model_dir} in {time.monotonic() - t0:.1f} s")
                if speech and store is not None:
                    _selftest_recognizer(store, engine, recorded, report)
        except Exception as exc:
            report(False, "asr-model", str(exc)[:300])
    if keep:
        out(f"Kept the self-test folder: {root}")
    else:
        shutil.rmtree(root, ignore_errors=True)
    failed = [r for r in results if r[0] is False]
    skipped = [r for r in results if r[0] is None]
    out(f"capture self-test: {'PASS' if not failed else 'FAIL'} ({sum(1 for r in results if r[0])}/{len(results)} checks"
        + (f", {len(skipped)} not run" if skipped else "") + ")")
    return 0 if not failed else 1


def _selftest_recognizer(store, engine, recorded: Dict[str, str], report) -> None:
    """The configured recognizer on synthetic speech (expects the counted words) and on silence (expects none)."""
    import re as _re
    for name in ("speech", "silence"):
        sid = recorded.get(name)
        if not sid:
            report(None, f"asr-{name}", "no synthetic recording to transcribe")
            continue
        if not store.require(sid)["transcribe"]:
            report(None, f"asr-{name}", "transcription is switched off for sessions (sessions.transcription)")
            continue
        result = box2_transcribe.transcribe_session(store, sid, engine)
        text = " ".join(o["text"] for o in store.observations(sid)).lower()
        heard = [w for w in SPEECH_WORDS if _re.search(rf"\b({w}|{SPEECH_WORDS.index(w) + 1})\b", text)]
        n = len(store.observations(sid))
        if name == "speech":
            report(n > 0 and len(heard) >= 3, "asr-speech",
                   f"{result['state']}: {n} observation(s); counted words heard: {', '.join(heard) or 'none'}")
        else:
            report(len(heard) == 0, "asr-silence", f"{result['state']}: {n} observation(s) on digital silence"
                   + ("" if not n else " (text: " + text[:80] + ")"))


def _reading(rest: List[str], c: "box2_control.Control") -> int:
    """Reading practice against a source text the owner supplies (private: kept with the session)."""
    usage = ("usage: box2-stream reading SESSION attach FILE [--note N] | show | align | feedback [--json] | "
             "aligned [--format txt|srt] | remove")
    if len(rest) < 2:
        raise CommandError(usage)
    sid = resolve_id(c.store, rest[0])
    op, args = rest[1], rest[2:]
    try:
        r = box2_reading.Reading(c.store, sid)
        if op == "attach":
            p = _Parser(prog="box2-stream reading attach", add_help=False)
            p.add_argument("file")
            p.add_argument("--note", default="")
            a = p.parse_args(args)
            src = Path(a.file).expanduser()
            if a.file == "-":
                text = sys.stdin.read(box2_reading.MAX_REFERENCE_CHARS * 4 + 1)
            else:
                try:
                    if src.stat().st_size > box2_reading.MAX_REFERENCE_CHARS * 4:
                        raise CommandError(f"{src} is too large for a source text")
                    text = src.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise CommandError(f"cannot read {src} as UTF-8 text ({type(exc).__name__})")
            meta = r.attach(text, a.note, by=f"{c.origin}:{c.operator}")
            c.audit("reading_attach", session_id=sid, words=meta["words"])
            a2 = r.align()
            print(f"Attached a source text of {meta['words']} words to {sid} (private; never on air). "
                  f"{round(100 * a2['coverage'])}% of it was recognized as read. {box2_reading.SOURCE_NOTE}")
            return 0
        if op == "remove":
            print("Source text removed." if r.remove() else "No source text was attached.")
            c.audit("reading_remove", session_id=sid)
            return 0
        if op == "align":
            a2 = r.align()
            print(f"Aligned: {round(100 * a2['coverage'])}% of {a2['ref_words']} source words recognized as read "
                  f"({a2['spoken_words']} words spoken). The original transcript is unchanged.")
            return 0
        if op == "feedback":
            p = _Parser(prog="box2-stream reading feedback", add_help=False)
            p.add_argument("--json", action="store_true")
            a = p.parse_args(args)
            fb = r.feedback()
            print(json.dumps(fb, indent=1) if a.json else box2_reading.feedback_text(fb))
            return 0
        if op == "aligned":
            p = _Parser(prog="box2-stream reading aligned", add_help=False)
            p.add_argument("--format", choices=("txt", "srt"), default="txt")
            a = p.parse_args(args)
            lines = r.aligned_lines()
            if not lines:
                raise CommandError("no source text is attached to this session")
            if a.format == "srt":
                print(box2_archive.to_srt(box2_reading.timed_only(lines)), end="")
            else:
                print(f"# {box2_reading.ALIGNED_NOTE}")
                for ln in lines:
                    when = box2_sessions.hms(ln["start_s"]) if ln["start_s"] is not None else "  --  "
                    flag = "" if ln["matched"] == ln["words"] else f"   [{ln['words'] - ln['matched']} word(s) not heard]"
                    print(f"{when}  {ln['text']}{flag}")
            return 0
        if op == "show":
            ref = r.reference()
            s = c.store.require(sid)
            prog = (json.loads(s["provenance_json"] or "{}").get("program") or {})
            print(f"Session {sid}: {s['title'] or box2_sessions.KIND_LABELS.get(s['kind'], s['kind'])}")
            if prog:
                print(f"Program: {prog.get('label')} (details entered by the operator; BOX2 verified none of them)")
            print(f"Spoken: {len(c.store.observations(sid))} recognized passage(s). {box2_reading.SPOKEN_NOTE}")
            if ref is None:
                print("Source text: none attached (box2-stream reading SESSION attach FILE).")
            else:
                m = ref[1]
                print(f"Source text: {m['words']} words, attached {m['entered_utc']}"
                      + (f" ({m['note']})" if m.get("note") else "") + f". {box2_reading.SOURCE_NOTE}")
            return 0
    except box2_reading.ReadingError as exc:
        raise CommandError(str(exc))
    raise CommandError(usage)


def _sessions(rest: List[str], c: "box2_control.Control") -> int:
    sub = rest[0] if rest and not rest[0].startswith("-") else "list"
    args = rest[1:] if rest and not rest[0].startswith("-") else rest
    store = c.store
    if sub == "list":
        p = _Parser(prog="box2-stream sessions", add_help=False)
        p.add_argument("--all", action="store_true", help="include cancelled and failed sessions")
        p.add_argument("--limit", type=int, default=30)
        p.add_argument("--json", action="store_true")
        a = p.parse_args(args)
        rows = store.list_sessions(limit=a.limit)
        if not a.all:
            rows = [s for s in rows if s["state"] not in (box2_sessions.CANCELLED, box2_sessions.FAILED)]
        summaries = [store.summary(s) for s in rows]
        _print(summaries, a.json, "\n".join(_summary_line(s) for s in summaries) or "No sessions yet.")
        return 0
    if sub == "show":
        p = _Parser(prog="box2-stream sessions show", add_help=False)
        p.add_argument("session")
        p.add_argument("--json", action="store_true")
        a = p.parse_args(args)
        sid = resolve_id(store, a.session)
        s = store.require(sid)
        out = {"summary": store.summary(s), "segments": [
            {k: g[k] for k in ("seq", "run", "start_offset_s", "duration_s", "bytes", "status", "asr_status", "asr_error")}
            for g in store.segments(sid)],
            "highlights": store.highlights(sid), "events": store.events(sid)[-30:],
            "provenance": json.loads(s["provenance_json"] or "{}"), "authority": json.loads(s["authority_json"] or "{}"),
            "media_dir": s["media_dir"], "transcript_error": s["transcript_error"]}
        text = [_summary_line(out["summary"]), f"  media: {s['media_dir']}"]
        for g in out["segments"]:
            text.append(f"  segment {g['seq']:>4} run {g['run']} at {box2_sessions.hms(g['start_offset_s'])} "
                        f"{g['duration_s']:.1f}s {g['status']} asr={g['asr_status']}"
                        + (f" ({g['asr_error'][:80]})" if g["asr_error"] else ""))
        for h in out["highlights"]:
            text.append(f"  highlight #{h['id']} {box2_sessions.hms(h['start_s'])}-{box2_sessions.hms(h['end_s'])} "
                        f"{h['label']}")
        if s["transcript_error"]:
            text.append(f"  transcript: {s['transcript_error']}")
        _print(out, a.json, "\n".join(text))
        return 0
    if sub == "restore":
        if len(args) != 1:
            raise CommandError("usage: box2-stream sessions restore SESSION")
        sid = resolve_id(store, args[0])
        try:
            store.restore(sid)
        except ValueError as exc:
            raise CommandError(str(exc))
        c.audit("sessions-restore", session_id=sid)
        print(f"Restored {sid}; it is a finished session again.")
        return 0
    if sub == "delete":
        p = _Parser(prog="box2-stream sessions delete", add_help=False)
        p.add_argument("session")
        p.add_argument("--confirm", default="")
        a = p.parse_args(args)
        sid = resolve_id(store, a.session)
        if a.confirm != sid:
            raise CommandError(f"Deleting removes the media and every transcript layer of {sid} for good. "
                               f"To confirm, run: box2-stream sessions delete {sid} --confirm {sid}")
        try:
            store.delete_session(sid, "owner delete")
        except ValueError as exc:
            raise CommandError(str(exc))
        c.audit("sessions-delete", session_id=sid)
        print(f"Deleted {sid}.")
        return 0
    if sub == "purge":
        hours = box2_control.session_settings(c.cfg)["cancelled_retention_hours"]
        purged = store.purge_cancelled(hours * 3600.0)
        if purged:
            c.audit("sessions-purge", sessions=purged)
        print(f"Removed {len(purged)} cancelled session(s) older than {hours:g} hours.")
        return 0
    raise CommandError(f"unknown sessions command {sub!r} (list, show, restore, delete, purge)")


def _highlight(cmd: str, rest: List[str], c: "box2_control.Control") -> int:
    store = c.store
    if cmd == "highlights":
        if len(rest) != 1:
            raise CommandError("usage: box2-stream highlights SESSION")
        sid = resolve_id(store, rest[0])
        for h in store.highlights(sid):
            print(f"#{h['id']} {box2_sessions.hms(h['start_s'])}-{box2_sessions.hms(h['end_s'])} {h['label']}"
                  + (f": {h['note']}" if h["note"] else ""))
        return 0
    p = _Parser(prog="box2-stream highlight", add_help=False)
    p.add_argument("session")
    p.add_argument("start", nargs="?")
    p.add_argument("end", nargs="?")
    p.add_argument("label", nargs="?", default="")
    p.add_argument("--note", default="")
    p.add_argument("--remove", type=int)
    a = p.parse_args(rest)
    sid = resolve_id(store, a.session)
    if a.remove is not None:
        if not store.remove_highlight(sid, a.remove):
            raise CommandError(f"{sid} has no highlight #{a.remove}.")
        c.audit("highlight-remove", session_id=sid, highlight=a.remove)
        print(f"Removed highlight #{a.remove}.")
        return 0
    if a.start is None or a.end is None:
        raise CommandError("usage: box2-stream highlight SESSION START END [LABEL] (times like 1:15 or 75)")
    try:
        start, end = box2_sessions.parse_offset(a.start), box2_sessions.parse_offset(a.end)
    except ValueError as exc:
        raise CommandError(str(exc))
    hid = store.add_highlight(sid, start, end, a.label, a.note, origin=c.origin)
    c.audit("highlight", session_id=sid, highlight=hid)
    print(f"Highlight #{hid} {box2_sessions.hms(min(start, end))}-{box2_sessions.hms(max(start, end))} saved on {sid}.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
