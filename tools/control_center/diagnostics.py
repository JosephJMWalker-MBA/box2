"""A downloadable diagnostic report (zip) for troubleshooting, made only from allow-listed, scrubbed data.

Contents:

* ``report.txt``: a readable summary (versions, what the installed broadcast supports, live status, the
  Jetson's resources over the last hour, recent requested-versus-observed changes, recent activity);
* ``snapshot.json``: the live snapshot every page uses (already allow-listed: no stream key, NVR address,
  device ids or captions);
* ``capabilities.json``, ``history.csv`` (last 6 hours of numbers), ``changes.json``, ``activity.jsonl``
  (the last 200 audit entries, fields allow-listed, without client addresses or argument values);
* ``service.txt``: ``systemctl --user status`` of the Control Center's own unit, if it has one.

Never included: passwords, keys, the stream key, the NVR's address or password, captions or transcripts,
recordings, package media, Picture This details, client addresses. Every text part is passed through the
same scrubber again before it is written, and the report is built in memory and never stored on the Jetson.
"""
from __future__ import annotations

import csv
import io
import json
import platform
import shutil
import subprocess
import zipfile
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Sequence

ACTIVITY_FIELDS = ("ts_local", "event", "origin", "action", "command", "ok", "exit", "seconds", "status", "refused")


def _run(argv: Sequence[str], timeout: float = 5.0) -> str:
    try:
        r = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as exc:
        return f"not available ({exc.__class__.__name__})"


def activity(lines: Iterable[str], scrub: Callable[[str], str], n: int = 200) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for line in reversed(list(lines)[-2000:]):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        out.append({k: (scrub(str(e[k]))[:120] if isinstance(e[k], str) else e[k])
                    for k in ACTIVITY_FIELDS if k in e and isinstance(e[k], (str, int, float, bool))})
        if len(out) >= n:
            break
    return list(reversed(out))


def history_csv(rows: Sequence[Dict[str, Any]], fields: Sequence[str]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["time", *fields, "stream_ok"])
    for r in rows:
        w.writerow([datetime.fromtimestamp(float(r["t"])).isoformat(timespec="seconds"),
                    *[r.get(f, "") for f in fields], r.get("stream_ok", "")])
    return buf.getvalue()


def build(*, scrub: Callable[[str], str], revision: str, capabilities: List[Dict[str, Any]],
          snapshot: Dict[str, Any], history_rows: Sequence[Dict[str, Any]], history_fields: Sequence[str],
          changes: List[Dict[str, Any]], audit_lines: Iterable[str], cc_settings: Dict[str, Any],
          now_text: str, unit: str = "box2-control-center.service",
          run: Callable[[Sequence[str]], str] = _run) -> bytes:
    acts = activity(audit_lines, scrub)
    ffmpeg = shutil.which("ffmpeg")
    versions = {
        "installed_broadcast": revision,
        "python": platform.python_version(),
        "platform": platform.platform(terse=True),
        "ffmpeg": run([ffmpeg, "-version"]).splitlines()[0] if ffmpeg else "not installed",
    }
    hour = [r for r in history_rows if r.get("t", 0) >= (history_rows[-1]["t"] - 3600 if history_rows else 0)]

    def stat(key: str) -> str:
        vals = [float(r[key]) for r in hour if isinstance(r.get(key), (int, float))]
        return f"{min(vals):g} to {max(vals):g} (latest {vals[-1]:g})" if vals else "no samples"
    g = lambda d, *ks: _dig(d, ks)
    lines = [
        "Box2 Control Center diagnostic report",
        f"Made: {now_text}",
        "",
        "Versions",
        *[f"  {k}: {v}" for k, v in versions.items()],
        "",
        "What the installed broadcast supports",
        *[f"  {c.get('name')}: {'yes' if c.get('available') else 'not in this version'}" for c in capabilities],
        "",
        "Live status",
        f"  On air: {g(snapshot, 'air', 'on_air_text')}",
        f"  Mode: {g(snapshot, 'air', 'mode_label')}",
        f"  Stream: {g(snapshot, 'stream', 'health_text')} (report age {g(snapshot, 'stream', 'age_s')} s)",
        f"  Microphone: {g(snapshot, 'stream', 'mic_text')}",
        f"  Music: {g(snapshot, 'stream', 'music_text')}",
        f"  Program: {g(snapshot, 'program', 'short')}",
        f"  Stage screens: {g(snapshot, 'screens', 'short')}",
        "",
        "Jetson, last hour",
        *[f"  {k}: {stat(k)}" for k in history_fields],
        f"  broadcast reported in time: {sum(1 for r in hour if r.get('stream_ok'))} of {len(hour)} samples",
        "",
        "Recent changes (requested, then observed)",
        *([f"  #{c['id']} {c['label']}: {c['state']}; asked for {c['target']}, broadcast reported {c['observed']}"
           for c in changes] or ["  none"]),
        "",
        "Control Center settings",
        *[f"  {k}: {v}" for k, v in cc_settings.items()],
        "",
        f"Recent activity: {len(acts)} entries in activity.jsonl",
    ]
    service = run(["systemctl", "--user", "--no-pager", "--lines=20", "status", unit])
    parts = {
        "report.txt": "\n".join(lines) + "\n",
        "snapshot.json": json.dumps(snapshot, indent=1, default=str),
        "capabilities.json": json.dumps(capabilities, indent=1),
        "history.csv": history_csv(history_rows, history_fields),
        "changes.json": json.dumps(changes, indent=1, default=str),
        "activity.jsonl": "".join(json.dumps(a) + "\n" for a in acts),
        "versions.json": json.dumps(versions, indent=1),
        "service.txt": service,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, scrub(text))
    return buf.getvalue()


def _dig(d: Any, keys: Sequence[str]) -> Any:
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return "unknown" if d in (None, "") else d
