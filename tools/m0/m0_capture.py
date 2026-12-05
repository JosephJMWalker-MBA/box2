#!/usr/bin/env python3
"""BOX2 M0 read-only evidence capture (run by the owner on the Jetson).

What it does
  Collects the facts the Phase 0 audit could not reach: what is deployed,
  how the service is running, storage and recording inventory, recent logs
  and telemetry, and installed versions. Everything shareable is redacted.

What it never does
  * never starts, stops, restarts, enables or reloads any service
  * never moves a camera, logs in to the NVR, or touches the network
  * never reads secret values (config.json is inspected for key names only)
  * never writes anywhere except the output folder it creates
  * never copies recordings, captions text, jokes or clip contents

Every external command goes through ``run_readonly``, which refuses anything
not on a small allowlist of read-only verbs.

Usage (on the Jetson, as the service user):
    python3 m0_capture.py                      # writes ~/box2-m0-evidence-<UTC>
    python3 m0_capture.py --out /path/to/dir   # choose the folder
Then share only the generated .tar.gz (or the folder) after a quick look.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sanitize import sanitize  # noqa: E402

DEFAULT_SINCE = "2026-11-27"
JOURNAL_PATTERNS = (
    "problem:", "ffmpeg:", "P2 shot", "FAIL-CLOSED", "state:", "view transition",
    "restarting", "Traceback", "Error", "renewed NVR", "recovered", "rollover",
)
SECRET_KEY_HINTS = ("password", "passwd", "secret", "token", "key", "credential", "user")
# Non-secret config values that matter for privacy and operations.
CONFIG_VALUE_ALLOWLIST = {
    "stream_mode", "enable_clip_buffer", "clip_segment_seconds", "clip_segment_wrap",
    "live_captions_enabled", "asr_model", "show_start_hour", "show_end_hour",
    "nvr_channel", "nvr_stream", "mute_mic_in_privacy", "gate_mic_offstage",
    "offstage_mic_scale", "dj_mode", "stage_dj_mode", "ad_interval_minutes",
    "scheduled_refresh_hours", "vod_refresh_hours", "output_width", "output_height",
    "output_fps", "enable_live_optical_shot_moves", "reacquire_confirm_frames",
    "privacy_preset_id", "stage_resting_preset_id", "nightly_live_stage",
    "show_schedule", "exterior_camera", "operator_confirmation_required",
}
TICKER_PRIVACY_PATHS = (
    ("privacy_mode",),
    ("privacy_placeholder", "enabled"),
    ("privacy_placeholder", "show_cam2_in_privacy"),
    ("privacy_placeholder", "style"),
    ("audio_mixer", "mute_mic_in_privacy"),
    ("audio_mixer", "gate_mic_offstage"),
    ("audio_mixer", "offstage_mic_scale"),
    ("camera_feed_wall", "enabled"),
)
SERVICE_UNITS = ("box2-stream.service", "box2-spotify-connect.service")


class ReadOnlyViolation(RuntimeError):
    pass


def _allowed(argv: list[str]) -> bool:
    """Allowlist of read-only commands. Anything else is refused."""
    if not argv:
        return False
    prog = os.path.basename(argv[0])
    args = argv[1:]
    if prog == "systemctl":
        verbs = [a for a in args if not a.startswith("-")]
        return "--user" in args and bool(verbs) and verbs[0] in {
            "status", "cat", "show", "list-units", "list-timers", "is-active", "is-enabled",
        }
    if prog == "journalctl":
        bad = ("--vacuum", "--rotate", "--flush", "--sync", "--relinquish", "--setup-keys", "--update-catalog")
        return not any(a.startswith(bad) for a in args)
    if prog == "git":
        if "--no-optional-locks" not in args:
            return False
        rest = list(args)
        rest.remove("--no-optional-locks")
        if rest[:1] == ["-C"]:
            rest = rest[2:]
        if not rest:
            return False
        if rest[0] == "stash":
            return rest[1:2] == ["list"]
        return rest[0] in {"status", "log", "rev-parse", "diff", "describe"} and "--output" not in " ".join(rest)
    if prog == "loginctl":
        return bool(args) and args[0] in {"show-user", "list-sessions"}
    if prog == "timedatectl":
        return not args or args[0] in {"status", "show"}
    if prog in {"df", "uname", "uptime", "nproc", "free", "lsblk", "findmnt"}:
        return True
    if prog in {"ffmpeg", "ffprobe"}:
        return args == ["-hide_banner", "-version"] or args == ["-version"]
    if prog == "timeout":
        return len(args) >= 2 and _allowed(args[1:])
    if prog == "tegrastats":
        return all(a in {"--interval", "1000"} for a in args)
    if prog in {"python3", sys.executable, os.path.basename(sys.executable)}:
        return len(args) == 2 and args[0] == "-c" and args[1] == _PY_VERSIONS_SNIPPET
    return False


_PY_VERSIONS_SNIPPET = (
    "import importlib,json,sys\n"
    "out={'python':sys.version.split()[0]}\n"
    "for m in ('numpy','cv2','PIL','faster_whisper','ctranslate2','chess','dbus'):\n"
    "    try:\n"
    "        mod=importlib.import_module(m); out[m]=str(getattr(mod,'__version__','present'))\n"
    "    except Exception as e:\n"
    "        out[m]='missing ('+type(e).__name__+')'\n"
    "try:\n"
    "    import cv2; out['cv2_has_CascadeClassifier']=hasattr(cv2,'CascadeClassifier')\n"
    "except Exception: pass\n"
    "print(json.dumps(out))"
)


def run_readonly(argv: list[str], timeout: float = 30.0) -> str:
    if not _allowed(argv):
        raise ReadOnlyViolation(f"refused non-allowlisted command: {argv[:3]}")
    exe = shutil.which(argv[0]) if not os.path.isabs(argv[0]) else argv[0]
    if exe is None:
        return f"[not installed: {argv[0]}]"
    try:
        res = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL)
        text = res.stdout + (("\n[stderr]\n" + res.stderr) if res.stderr.strip() else "")
        if res.returncode not in (0, 3):  # systemctl status returns 3 for inactive units
            text += f"\n[exit {res.returncode}]"
        return text
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return partial + f"\n[timed out after {timeout:.0f}s]"
    except OSError as exc:
        return f"[could not run {argv[0]}: {type(exc).__name__}]"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Capture:
    def __init__(self, args):
        self.args = args
        self.home = Path(args.home).expanduser()
        self.box2_dir = Path(args.box2_dir).expanduser()
        self.stage_dir = Path(args.stage_dir).expanduser()
        self.clip_dir = Path(args.clip_dir).expanduser()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.out = Path(args.out).expanduser() if args.out else self.home / f"box2-m0-evidence-{stamp}"
        self.errors: list[str] = []
        self.summary: dict = {"captured_utc": stamp, "tool": "tools/m0/m0_capture.py"}

    # -- output helpers -------------------------------------------------
    def write(self, name: str, text: str) -> None:
        (self.out / name).write_text(sanitize(text if text.endswith("\n") else text + "\n"))

    def step(self, name, fn):
        try:
            fn()
        except ReadOnlyViolation:
            raise
        except Exception as exc:  # keep going: partial evidence beats none
            self.errors.append(f"{name}: {type(exc).__name__}: {exc}")

    # -- steps ------------------------------------------------------------
    def host(self):
        parts = []
        for argv in (["uname", "-a"], ["uptime"], ["nproc"], ["free", "-h"], ["timedatectl", "status"]):
            parts.append(f"$ {' '.join(argv)}\n{run_readonly(argv)}")
        for f in ("/etc/nv_tegra_release", "/etc/os-release"):
            p = Path(f)
            if p.exists():
                parts.append(f"--- {f}\n{p.read_text(errors='replace')}")
        parts.append(f"--- process TZ env: {os.environ.get('TZ', '(unset)')}")
        parts.append(f"--- local time now: {datetime.now().astimezone().isoformat()}")
        self.write("host.txt", "\n".join(parts))

    def versions(self):
        py = run_readonly([sys.executable, "-c", _PY_VERSIONS_SNIPPET])
        ff = run_readonly(["ffmpeg", "-hide_banner", "-version"]).splitlines()[:1]
        tools = {}
        for name in ("stockfish", "go-librespot", "pactl", "pw-cli", "firefox"):
            p = shutil.which(name)
            candidates = [p] if p else []
            candidates += [str(self.home / ".local/bin" / name), str(self.box2_dir / "bin" / name)]
            found = next((c for c in candidates if c and Path(c).is_file()), None)
            tools[name] = {"present": bool(found), "sha256": sha256_file(Path(found)) if found else None}
        self.write("versions.txt", f"python modules: {py}\nffmpeg: {ff}\ntools: {json.dumps(tools, indent=1)}")
        try:
            self.summary["python_modules"] = json.loads(py.strip().splitlines()[0])
        except Exception:
            self.summary["python_modules"] = "unparsed"

    def deployed(self):
        lines, listing = [], []
        if self.box2_dir.is_dir():
            for p in sorted(self.box2_dir.iterdir()):
                st = p.lstat()
                listing.append(f"{stat.filemode(st.st_mode)} {st.st_size:>12} "
                               f"{datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()} box2-stream/{p.name}")
                if p.is_file() and (p.suffix == ".py" or p.name.endswith(".example") or p.name in ("jokes.json",)):
                    lines.append(f"{sha256_file(p)}  tools/jetson/{p.name}")
            packaged = self.box2_dir / "stage_director"
            if packaged.is_dir():
                for p in sorted(packaged.rglob("*.py")):
                    lines.append(f"{sha256_file(p)}  stage_director/{p.relative_to(packaged).as_posix()}  [box2-stream copy]")
        legacy = self.stage_dir / "stage_director"
        if legacy.is_dir():
            for p in sorted(legacy.rglob("*.py")):
                lines.append(f"{sha256_file(p)}  stage_director/{p.relative_to(legacy).as_posix()}")
        header = ("# Deployed file hashes, mapped to repository paths for tools/m0/drift_compare.py\n"
                  "# box2-stream/X -> tools/jetson/X ; stage-director/stage_director/Y -> stage_director/Y\n")
        # Hashes and repo-relative paths only: written unsanitized so paths stay exact for drift_compare.
        (self.out / "deployed_sha256.txt").write_text(header + "\n".join(lines) + "\n")
        self.write("deployed_listing.txt", "\n".join(listing) or "(box2-stream folder not found)")
        self.summary["deployed_files_hashed"] = len(lines)

    def git_state(self):
        parts = []
        for d in (self.box2_dir, self.stage_dir):
            if (d / ".git").exists():
                for sub in (["status", "--porcelain=v1", "-b"], ["log", "--oneline", "-10"], ["stash", "list"],
                            ["rev-parse", "HEAD"], ["diff", "--stat"]):
                    argv = ["git", "--no-optional-locks", "-C", str(d), *sub]
                    parts.append(f"$ git -C {d.name} {' '.join(sub)}\n{run_readonly(argv)}")
            else:
                parts.append(f"{d.name}: not a git checkout")
        self.write("git_state.txt", "\n".join(parts))

    def services(self):
        parts = []
        for unit in SERVICE_UNITS:
            parts.append(f"$ systemctl --user status {unit}\n"
                         f"{run_readonly(['systemctl', '--user', 'status', unit, '--no-pager', '-n', '0'])}")
            parts.append(f"$ systemctl --user show {unit}\n" + run_readonly(
                ["systemctl", "--user", "show", unit, "-p",
                 "ActiveState,SubState,NRestarts,ExecMainStartTimestamp,FragmentPath,UnitFileState"]))
            parts.append(f"$ systemctl --user cat {unit}\n{run_readonly(['systemctl', '--user', 'cat', unit])}")
        parts.append("$ systemctl --user list-timers\n" + run_readonly(["systemctl", "--user", "list-timers", "--no-pager"]))
        user = os.environ.get("USER", "")
        if user:
            parts.append("$ loginctl show-user -p Linger\n" + run_readonly(["loginctl", "show-user", user, "-p", "Linger"]))
        self.write("services.txt", "\n".join(parts))

    def runtime_state(self):
        out = {}
        for name in ("status.json", "state.json"):
            p = self.box2_dir / name
            if p.exists():
                try:
                    out[name] = json.loads(p.read_text())
                except ValueError:
                    out[name] = "unparseable"
        self.write("runtime_state.json", json.dumps(out, indent=1, default=str))
        st = out.get("status.json") if isinstance(out.get("status.json"), dict) else {}
        self.summary["service_state"] = {k: st.get(k) for k in ("state", "view", "restarts", "fps", "updated")}
        sd = out.get("state.json") if isinstance(out.get("state.json"), dict) else {}
        self.summary["desired"] = {k: sd.get(k) for k in ("desired", "view", "view_until", "cadence")}

    def config_shape(self):
        p = self.box2_dir / "config.json"
        if not p.exists():
            self.write("config_shape.json", json.dumps({"config.json": "missing"}))
            return
        mode = stat.filemode(p.stat().st_mode)
        data = json.loads(p.read_text())
        shape = {}
        for key, value in sorted(data.items()):
            lowered = key.lower()
            if key in CONFIG_VALUE_ALLOWLIST and not any(h in lowered for h in ("password", "secret", "token")):
                shape[key] = value
            elif any(h in lowered for h in SECRET_KEY_HINTS):
                shape[key] = f"<{type(value).__name__}, {'set' if value else 'empty'}>"
            else:
                shape[key] = f"<{type(value).__name__}>"
        self.write("config_shape.json", json.dumps({"file_mode": mode, "keys": shape}, indent=1, default=str))
        self.summary["config_mode"] = mode

    def ticker_privacy(self):
        p = self.box2_dir / "ticker.json"
        if not p.exists():
            self.write("ticker_privacy.json", json.dumps({"ticker.json": "missing"}))
            return
        data = json.loads(p.read_text())
        found = {}
        for path in TICKER_PRIVACY_PATHS:
            cur = data
            for part in path:
                cur = cur.get(part) if isinstance(cur, dict) else None
            found[".".join(path)] = cur
        found["top_level_keys"] = sorted(data.keys()) if isinstance(data, dict) else []
        self.write("ticker_privacy.json", json.dumps(found, indent=1, default=str))

    def journal(self):
        raw = run_readonly(["journalctl", "--user", "-u", "box2-stream.service", "--since", self.args.since,
                            "--no-pager", "-o", "short-iso"], timeout=120)
        lines = raw.splitlines()
        counts = {pat: sum(1 for ln in lines if pat in ln) for pat in JOURNAL_PATTERNS}
        keep = [ln for ln in lines if any(pat in ln for pat in JOURNAL_PATTERNS)][-400:]
        self.write("journal_counts.json", json.dumps({"since": self.args.since, "total_lines": len(lines),
                                                       "pattern_counts": counts}, indent=1))
        self.write("journal_excerpt.txt", "\n".join(keep) or "(no matching journal lines)")
        self.summary["journal_pattern_counts"] = counts

    def storage(self):
        parts = [run_readonly(["df", "-h"])]
        info = {}
        ring = self.clip_dir / "ring"
        if ring.is_dir():
            segs = sorted(ring.glob("seg_*.ts"), key=lambda p: p.stat().st_mtime)
            info["ring_segments"] = len(segs)
            info["ring_bytes"] = sum(p.stat().st_size for p in segs)
            if segs:
                info["ring_oldest_utc"] = datetime.fromtimestamp(segs[0].stat().st_mtime, timezone.utc).isoformat()
                info["ring_newest_utc"] = datetime.fromtimestamp(segs[-1].stat().st_mtime, timezone.utc).isoformat()
        saved = self.clip_dir / "saved"
        if saved.is_dir():
            files = [p for p in saved.rglob("*") if p.is_file()]
            info["saved_files"] = len(files)
            info["saved_bytes"] = sum(p.stat().st_size for p in files)
            info["saved_by_extension"] = {}
            for p in files:
                info["saved_by_extension"][p.suffix or "(none)"] = info["saved_by_extension"].get(p.suffix or "(none)", 0) + 1
        for name in ("captions.jsonl", "sets.jsonl", "integrity.jsonl"):
            p = self.clip_dir / name
            if p.exists():
                first = last = None
                n = 0
                with p.open(errors="replace") as fh:
                    for ln in fh:
                        n += 1
                        if first is None:
                            first = ln
                        last = ln
                info[name] = {"lines": n, "bytes": p.stat().st_size,
                              "first_epoch": _epoch_of(first), "last_epoch": _epoch_of(last)}
        self.write("storage.txt", "\n".join(parts) + "\n" + json.dumps(info, indent=1))
        self.summary["storage"] = info

    def telemetry(self):
        p = self.clip_dir / "integrity.jsonl"
        if p.exists():
            with p.open(errors="replace") as fh:
                tail = fh.readlines()[-50:]
            self.write("integrity_tail.jsonl", "".join(tail))
        if shutil.which("tegrastats"):
            secs = max(1, int(self.args.tegrastats_seconds))
            self.write("tegrastats.txt", run_readonly(["timeout", str(secs), "tegrastats", "--interval", "1000"],
                                                      timeout=secs + 5))

    def recordings(self):
        rows = []
        for base in (self.home, self.box2_dir):
            if base.is_dir():
                for p in sorted(base.iterdir()):
                    if p.is_file() and p.suffix.lower() in (".mp4", ".mkv", ".ts", ".mov", ".wav", ".flac"):
                        st = p.stat()
                        rows.append(f"{st.st_size:>14} {datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()} "
                                    f"{base.name}/{p.name}")
        self.write("recordings_inventory.txt", "\n".join(rows) or "(no top-level media files found)")
        self.summary["top_level_media_files"] = len(rows)

    def run(self) -> Path:
        self.out.mkdir(parents=True, exist_ok=False)
        os.chmod(self.out, 0o700)
        for name, fn in (("host", self.host), ("versions", self.versions), ("deployed", self.deployed),
                         ("git_state", self.git_state), ("services", self.services),
                         ("runtime_state", self.runtime_state), ("config_shape", self.config_shape),
                         ("ticker_privacy", self.ticker_privacy), ("journal", self.journal),
                         ("storage", self.storage), ("telemetry", self.telemetry), ("recordings", self.recordings)):
            self.step(name, fn)
        self.summary["errors"] = self.errors
        self.write("SUMMARY.json", json.dumps(self.summary, indent=1, default=str))
        manifest = [f"{sha256_file(p)}  {p.name}" for p in sorted(self.out.iterdir()) if p.is_file()]
        (self.out / "MANIFEST.sha256").write_text("\n".join(manifest) + "\n")
        archive = self.out.with_suffix(".tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(self.out, arcname=self.out.name)
        os.chmod(archive, 0o600)
        return archive


def _epoch_of(line):
    if not line:
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    for key in ("start_epoch", "epoch", "ts", "time", "end_epoch"):
        if isinstance(obj, dict) and isinstance(obj.get(key), (int, float)):
            return obj[key]
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", help="output folder (default ~/box2-m0-evidence-<UTC>)")
    ap.add_argument("--home", default="~")
    ap.add_argument("--box2-dir", default="~/box2-stream")
    ap.add_argument("--stage-dir", default="~/stage-director")
    ap.add_argument("--clip-dir", default="/mnt/ssd/box2-clips")
    ap.add_argument("--since", default=DEFAULT_SINCE, help="journal start date (default %(default)s)")
    ap.add_argument("--tegrastats-seconds", type=int, default=10)
    args = ap.parse_args(argv)
    started = time.monotonic()
    archive = Capture(args).run()
    print(f"M0 evidence written to {archive} ({time.monotonic() - started:.1f}s).")
    print("It is redacted, but please skim it before sharing. Nothing on this machine was changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
