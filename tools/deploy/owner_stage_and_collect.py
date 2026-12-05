#!/usr/bin/env python3
"""BOX2 owner command: collect the M0 evidence and run the staged preflight of this commit, changing nothing.

Run it on the Jetson from a fresh clone of the reviewed commit, outside show hours:

    python3 ~/box2-deploy/tools/deploy/owner_stage_and_collect.py

Steps (each is reported PASS, FAIL, BLOCKED or NOT RUN, with the command and the evidence):

   1 guards     refuse as root, during show hours (20:30-02:30 New York) or with overlapping folders
   2 snapshot   hash every production program and settings file, the systemd unit and the service state
   3 backup     private .tar.gz of the production folder, the old stage-director folder and the unit
                (recordings are excluded and not touched)
   4 m0         the M0 read-only evidence capture (tools/m0/m0_capture.py)
   5 stage      install this commit into a NEW staging folder (install_service.sh --prefix --no-systemd)
   6 preflight  the staged code checks the production settings (read-only)
   7 mode       the staged code reports the mode it would run in now (read-only)
   8 dry-run    private, private-rehearsal, standby and stage views on a synthetic picture (temporary folder)
   9 selftest   the session recorder on a synthetic camera (temporary folder)
  10 unchanged  hash again: production files, the unit and the service must be exactly as before
  11 leak-scan  no credential from config.json appears in the shareable evidence

It never starts, stops, restarts, enables or reloads a service; never writes into the production folder;
never contacts the NVR, the cameras or Twitch; never reads or moves recordings. Output:

    ~/box2-stage-evidence-<UTC>/private/   the backup (it contains config.json: keep it private)
    ~/box2-stage-evidence-<UTC>.tar.gz     the redacted evidence to share (results.md inside)
    ~/box2-staging-<UTC>/box2-stream/      the staged program (used by the cutover step, if authorized)

Exit status: 0 no FAIL, 1 at least one FAIL, 2 refused before anything was done.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools" / "m0"))
from sanitize import sanitize  # noqa: E402

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python < 3.9
    ZoneInfo = None  # type: ignore

INSTALLER = REPO / "tools" / "jetson" / "install_service.sh"
M0_CAPTURE = REPO / "tools" / "m0" / "m0_capture.py"
UNIT_NAME = "box2-stream.service"
VIEWS = ("private", "private-rehearsal", "privacy", "stage")
STAGED_READONLY = ("preflight", "mode", "dry-run", "capture-selftest")
# Written by the running service or by the owner's own commands (theme, joke, mode commands) while this runs:
# listed when they change, not required to be equal. This command never writes them (the sandbox test hashes all).
WATCHED = {"state.json", "status.json", "capture_status.json", "audit.jsonl", ".state.lock", "ticker.json",
           "jokes.json"}
# Recordings and media fall back into these folders when there is no SSD: never hashed, copied or touched.
SKIP_DIRS = {"__pycache__", "sessions", "clips", "music", "ads", "stage-beds"}
SECRET_KEYS = ("password", "twitch_key", "stream_key", "token", "secret", "api_key", "apikey", "nvr_mac", "nvr_user")
PASS, FAIL, BLOCKED, NOT_RUN = "PASS", "FAIL", "BLOCKED", "NOT RUN"


class Refused(RuntimeError):
    pass


# --------------------------------------------------------------------------- the only commands it runs
def allowed(argv: List[str], staged_prog: Optional[Path]) -> bool:
    """Every external command passes this allow-list; anything else is refused before it runs."""
    if not argv:
        return False
    prog, args = os.path.basename(argv[0]), argv[1:]
    if prog == "systemctl":
        verbs = [a for a in args if not a.startswith("-")]
        return "--user" in args and verbs[:1] == ["show"]
    if prog == "git":
        return args[:1] == ["--no-optional-locks"] and len(args) >= 4 and args[1] == "-C" and \
            args[3] in ("rev-parse", "status", "log")
    if prog == "bash":
        return (len(args) == 4 and args[0] == str(INSTALLER) and args[1] == "--prefix" and args[3] == "--no-systemd")
    if argv[0] == sys.executable:
        if args[:1] == [str(M0_CAPTURE)]:
            return True
        return (staged_prog is not None and args[:1] == [str(staged_prog)] and len(args) >= 2
                and args[1] in STAGED_READONLY)
    return False


class Runner:
    def __init__(self, staged_prog: Optional[Path] = None):
        self.staged_prog = staged_prog
        self.log: List[str] = []

    def run(self, argv: List[str], env: Optional[Dict[str, str]] = None, timeout: float = 600) -> Tuple[int, str, str]:
        if not allowed(argv, self.staged_prog):
            raise Refused(f"refused a command outside the read-only allow-list: {argv[:3]}")
        self.log.append(" ".join(argv))
        try:
            res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env,
                                 stdin=subprocess.DEVNULL)
            return res.returncode, res.stdout, res.stderr
        except FileNotFoundError:
            return 127, "", f"{argv[0]}: not installed"
        except subprocess.TimeoutExpired:
            return 124, "", f"timed out after {timeout:.0f}s"


# --------------------------------------------------------------------------- snapshots
def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def tree(root: Path) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.is_symlink() or not p.is_file():
                continue
            rel = str(p.relative_to(root))
            st = p.stat()
            out[rel] = {"sha256": sha256(p), "bytes": st.st_size, "mode": oct(st.st_mode & 0o777)}
    return out


def service_state(runner: Runner) -> Optional[Dict[str, str]]:
    if not shutil.which("systemctl"):
        return None
    rc, out, _ = runner.run(["systemctl", "--user", "show", UNIT_NAME, "-p", "ActiveState", "-p", "SubState",
                             "-p", "MainPID", "-p", "NRestarts", "-p", "ActiveEnterTimestamp", "-p", "LoadState"],
                            timeout=30)
    if rc != 0:
        return None
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def snapshot(args, runner: Runner) -> Dict[str, Any]:
    unit = Path(args.unit)
    return {"taken_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "prod": tree(Path(args.prod)), "stage_director": tree(Path(args.stage_dir_old)),
            "unit": sha256(unit) if unit.is_file() else None, "service": service_state(runner)}


def compare(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    diff: Dict[str, Any] = {"changed": [], "added": [], "removed": [], "watched_changed": []}
    for area in ("prod", "stage_director"):
        b, a = before[area], after[area]
        for rel in sorted(set(b) | set(a)):
            name = f"{area}/{rel}"
            watched = area == "prod" and rel in WATCHED
            if rel not in a:
                diff["watched_changed" if watched else "removed"].append(name)
            elif rel not in b:
                diff["watched_changed" if watched else "added"].append(name)
            elif a[rel] != b[rel]:
                diff["watched_changed" if watched else "changed"].append(name)
    if before["unit"] != after["unit"]:
        diff["changed"].append("systemd unit")
    sb, sa = before["service"], after["service"]
    diff["service_before"], diff["service_after"] = sb, sa
    diff["service_same"] = None if (sb is None or sa is None) else all(
        sb.get(k) == sa.get(k) for k in ("ActiveState", "MainPID", "NRestarts", "ActiveEnterTimestamp"))
    return diff


# --------------------------------------------------------------------------- helpers
def secrets_of(prod: Path) -> List[str]:
    """Credential values from the production config, held in memory only, to redact and to scan for."""
    try:
        cfg = json.loads((prod / "config.json").read_text())
    except (OSError, ValueError):
        return []
    found: List[str] = []

    def walk(obj, key=""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, str(k).lower())
        elif isinstance(obj, list):
            for v in obj:
                walk(v, key)
        elif isinstance(obj, str) and len(obj) >= 6 and any(s in key for s in SECRET_KEYS):
            found.append(obj)
    walk(cfg)
    return sorted(set(found), key=len, reverse=True)


def show_window(now_local: datetime) -> bool:
    """True from 20:30 to 02:30 New York time: the live window with half an hour either side."""
    minutes = now_local.hour * 60 + now_local.minute
    return minutes >= 20 * 60 + 30 or minutes < 2 * 60 + 30


def last_json(text: str) -> Optional[Dict[str, Any]]:
    start = text.rfind("\n{")
    start = 0 if text.startswith("{") and start < 0 else start + 1
    try:
        data = json.loads(text[start:])
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def load() -> str:
    try:
        return "load %.2f %.2f %.2f" % os.getloadavg()
    except OSError:
        return "load n/a"


class Report:
    def __init__(self, share: Path, terms: List[str]):
        self.share, self.terms, self.rows = share, terms, []

    def add(self, step: str, check: str, disposition: str, command: str, evidence: str) -> str:
        self.rows.append({"step": step, "check": check, "disposition": disposition,
                          "command": sanitize(command, self.terms), "evidence": sanitize(evidence, self.terms)})
        print(f"  {disposition:8s} {check}: {sanitize(evidence, self.terms)[:160]}", flush=True)
        return disposition

    def write(self, name: str, text: str) -> Path:
        p = self.share / name
        p.write_text(sanitize(text, self.terms))
        return p


# --------------------------------------------------------------------------- the run
def main(argv: Optional[List[str]] = None) -> int:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    home = Path.home()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prod", default=str(home / "box2-stream"), help="production folder (read only)")
    ap.add_argument("--stage-dir-old", default=str(home / "stage-director"), help="old stage-director folder")
    ap.add_argument("--clip-dir", default="/mnt/ssd/box2-clips", help="recordings folder (listed by M0, never read)")
    ap.add_argument("--unit", default=str(home / ".config" / "systemd" / "user" / UNIT_NAME))
    ap.add_argument("--staging", default=str(home / f"box2-staging-{stamp}"), help="NEW folder for the staged code")
    ap.add_argument("--out", default=str(home / f"box2-stage-evidence-{stamp}"), help="NEW evidence folder")
    ap.add_argument("--skip-backup", action="store_true", help="you already have a current private backup")
    ap.add_argument("--skip-m0", action="store_true")
    ap.add_argument("--skip-dry-run", action="store_true")
    ap.add_argument("--dry-run-seconds", type=int, default=20)
    ap.add_argument("--views", default=",".join(VIEWS))
    ap.add_argument("--asr", action="store_true", help="the self-test also loads the speech model (from disk)")
    ap.add_argument("--allow-show-hours", action="store_true")
    ap.add_argument("--pretend-local-time", help=argparse.SUPPRESS)  # tests: HH:MM New York time
    ap.add_argument("--test-allow-root", action="store_true", help=argparse.SUPPRESS)  # tests in root containers
    args = ap.parse_args(argv)

    prod, out, staging = Path(args.prod).expanduser(), Path(args.out).expanduser(), Path(args.staging).expanduser()
    args.prod, args.stage_dir_old, args.unit = str(prod), str(Path(args.stage_dir_old).expanduser()), \
        str(Path(args.unit).expanduser())
    views = [v for v in args.views.split(",") if v]

    # ---- 1. guards: refuse before anything is written --------------------------------------------
    try:
        if hasattr(os, "geteuid") and os.geteuid() == 0 and not args.test_allow_root:
            raise Refused("run it as the user that runs the stream service, not as root or with sudo")
        if not (prod / "box2_stream.py").is_file():
            raise Refused(f"{prod} has no box2_stream.py; pass --prod with the production folder")
        for label, p in (("--out", out), ("--staging", staging), ("this checkout", REPO)):
            r = p.resolve()
            if r == prod.resolve() or prod.resolve() in r.parents:
                raise Refused(f"{label} ({p}) is inside the production folder")
        for label, p in (("--out", out), ("--staging", staging)):
            if p.exists() and any(p.iterdir()):
                raise Refused(f"{label} ({p}) exists and is not empty; this command only writes new folders")
        if bad := [v for v in views if v not in VIEWS]:
            raise Refused(f"unknown --views {bad}; choose from {', '.join(VIEWS)}")
        tz = ZoneInfo("America/New_York") if ZoneInfo else timezone.utc
        now_local = datetime.now(tz)
        if args.pretend_local_time:
            h, m = (int(x) for x in args.pretend_local_time.split(":"))
            now_local = now_local.replace(hour=h, minute=m)
        if show_window(now_local) and not args.allow_show_hours:
            raise Refused(f"it is {now_local:%H:%M} in New York, inside show hours (20:30-02:30). The dry runs use "
                          "about one CPU core next to the live stream. Run it in the daytime, or add "
                          "--allow-show-hours if nobody is performing")
        free = shutil.disk_usage(out.parent if out.parent.exists() else home).free / 1e9
        if free < 2.0:
            raise Refused(f"only {free:.1f} GB free for {out}; 2 GB are needed")
    except Refused as exc:
        print(f"Refused: {exc}. Nothing was changed.", file=sys.stderr)
        return 2

    old_umask = os.umask(0o077)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    private, share, work = out / "private", out / "shareable", out / "work"
    for d in (private, share, work):
        d.mkdir(exist_ok=True)
    terms = secrets_of(prod)
    report = Report(share, terms)
    runner = Runner(staging / "box2-stream" / "box2_stream.py")
    print(f"BOX2 staged evidence run {stamp}\n  production {prod} (read only)\n  staging    {staging}\n"
          f"  evidence   {out}", flush=True)

    rc, head, _ = runner.run(["git", "--no-optional-locks", "-C", str(REPO), "rev-parse", "HEAD"])
    commit = head.strip() if rc == 0 else "unknown"
    rc, dirty, _ = runner.run(["git", "--no-optional-locks", "-C", str(REPO), "status", "--porcelain"])
    report.add("1", "guards", PASS, "checks before writing anything",
               f"not the superuser; production folder found; new folders outside it; {now_local:%a %H:%M} New York; "
               f"{free:.1f} GB free; commit {commit[:12]}"
               + ("" if rc == 0 and not dirty.strip() else " (checkout has local changes)"))

    # ---- 2. snapshot --------------------------------------------------------------------------------
    before = snapshot(args, runner)
    report.write("snapshot_before.json", json.dumps({k: before[k] for k in ("taken_utc", "unit", "service")} |
                                                     {"prod_files": len(before["prod"]),
                                                      "stage_director_files": len(before["stage_director"])}, indent=1))
    report.write("prod_sha256.txt", "".join(f"{v['sha256']}  {k}\n" for k, v in sorted(before["prod"].items())))
    svc = before["service"]
    report.add("2", "snapshot", PASS, "sha256 of every production file; systemctl --user show " + UNIT_NAME,
               f"{len(before['prod'])} production files, {len(before['stage_director'])} stage-director files, unit "
               f"{'found' if before['unit'] else 'absent'}; service "
               + (f"{svc.get('ActiveState')}/{svc.get('SubState')} restarts={svc.get('NRestarts')}" if svc
                  else "state not readable (systemctl unavailable)"))

    # ---- 3. backup ----------------------------------------------------------------------------------
    if args.skip_backup:
        report.add("3", "backup", NOT_RUN, "--skip-backup", "skipped at the owner's request")
    else:
        backup = private / f"box2-jetson-backup-{stamp}.tar.gz"
        items = [p for p in (prod, Path(args.stage_dir_old), Path(args.unit), home / ".config" / "go-librespot")
                 if p.exists()]

        def keep(info: tarfile.TarInfo) -> Optional[tarfile.TarInfo]:
            parts = Path(info.name).parts
            return None if any(x in SKIP_DIRS for x in parts[1:]) else info
        try:
            with tarfile.open(backup, "w:gz") as tar:
                for p in items:
                    tar.add(str(p), arcname=p.name, filter=keep)
            os.chmod(backup, 0o600)
            with tarfile.open(backup, "r:gz") as tar:
                names = set(tar.getnames())
            missing = [k for k in before["prod"] if f"{prod.name}/{k}" not in names and k not in WATCHED]
            ok = not missing and (f"{prod.name}/config.json" in names or not (prod / "config.json").exists())
            report.add("3", "backup", PASS if ok else FAIL, "tar of " + ", ".join(p.name for p in items),
                       f"{backup.name}: {backup.stat().st_size / 1e6:.1f} MB, {len(names)} entries, sha256 "
                       f"{sha256(backup)[:16]}…, mode 600; recordings not included (left in place)"
                       + (f"; MISSING {missing[:5]}" if missing else ""))
        except OSError as exc:
            report.add("3", "backup", FAIL, "tar", f"{type(exc).__name__}: {exc}")

    # ---- 4. M0 ---------------------------------------------------------------------------------------
    if args.skip_m0:
        report.add("4", "m0-evidence", NOT_RUN, "--skip-m0", "skipped at the owner's request")
    else:
        m0_out = work / "m0"
        cmd = [sys.executable, str(M0_CAPTURE), "--out", str(m0_out), "--home", str(home), "--box2-dir", str(prod),
               "--stage-dir", args.stage_dir_old, "--clip-dir", args.clip_dir]
        rc, so, se = runner.run(cmd, timeout=900)
        tgz = m0_out.with_suffix(".tar.gz")
        if rc == 0 and tgz.exists():
            shutil.copy2(tgz, share / "m0-evidence.tar.gz")
            report.add("4", "m0-evidence", PASS, "python3 tools/m0/m0_capture.py", f"{tgz.name} (redacted by M0)")
        else:
            report.add("4", "m0-evidence", FAIL, "python3 tools/m0/m0_capture.py", f"exit {rc}: {(se or so)[-400:]}")

    # ---- 5. stage ------------------------------------------------------------------------------------
    rc, so, se = runner.run(["bash", str(INSTALLER), "--prefix", str(staging), "--no-systemd"], timeout=900)
    report.write("install.txt", so + ("\n[stderr]\n" + se if se.strip() else ""))
    staged = staging / "box2-stream" / "box2_stream.py"
    staged_ok = rc == 0 and staged.is_file()
    report.add("5", "stage", PASS if staged_ok else FAIL,
               "tools/jetson/install_service.sh --prefix STAGING --no-systemd",
               f"exit {rc}; staged program {'present' if staged.is_file() else 'MISSING'}; no systemd unit touched")
    env = dict(os.environ, BOX2_HOME=str(prod), TMPDIR=str(work))

    # ---- 6. preflight --------------------------------------------------------------------------------
    if staged_ok:
        rc, so, se = runner.run([sys.executable, str(staged), "preflight", "--json"], env=env, timeout=300)
        report.write("preflight.json", so)
        try:
            rows = json.loads(so)
            fails = [r["check"] for r in rows if r.get("status") == "FAIL"]
            warns = [f"{r['check']}: {r.get('detail', '')}" for r in rows if r.get("status") == "WARN"]
            report.add("6", "preflight", PASS if not fails else FAIL,
                       "BOX2_HOME=PROD python3 STAGING/box2_stream.py preflight --json",
                       (f"FAIL {fails}; " if fails else "no FAIL; ") + f"{len(warns)} WARN"
                       + (": " + " | ".join(warns)[:600] if warns else ""))
        except (ValueError, KeyError, TypeError):
            report.add("6", "preflight", FAIL, "preflight --json", f"exit {rc}; unreadable output {(se or so)[-300:]}")
        rc, so, se = runner.run([sys.executable, str(staged), "mode"], env=env, timeout=120)
        report.write("mode.json", so)
        m = last_json(so) or {}
        report.add("7", "mode", PASS if rc == 0 and m.get("mode") else FAIL,
                   "BOX2_HOME=PROD python3 STAGING/box2_stream.py mode",
                   f"would run in {m.get('mode')} ({m.get('reason')}); allowed: "
                   + ", ".join(k for k, v in (m.get("authorities") or {}).items() if v))
    else:
        for step, check in (("6", "preflight"), ("7", "mode")):
            report.add(step, check, BLOCKED, "-", "the staged install failed (step 5)")

    # ---- 8. dry runs ---------------------------------------------------------------------------------
    for view in views:
        check = f"dry-run {view}"
        if args.skip_dry_run:
            report.add("8", check, NOT_RUN, "--skip-dry-run", "skipped at the owner's request")
            continue
        if not staged_ok:
            report.add("8", check, BLOCKED, "-", "the staged install failed (step 5)")
            continue
        load_before = load()
        rc, so, se = runner.run([sys.executable, str(staged), "dry-run", "--seconds", str(args.dry_run_seconds),
                                 "--view", view], env=env, timeout=args.dry_run_seconds * 4 + 240)
        report.write(f"dry-run-{view}.json", so + ("\n[stderr]\n" + se[-3000:] if se.strip() else ""))
        r = last_json(so) or {}
        detail = (f"result {r.get('result')}; mode {r.get('operating_mode')}; room camera opens "
                  f"{r.get('room_camera_opens')}, microphone opens {r.get('room_microphone_opens')}; output "
                  f"{(r.get('output') or {}).get('duration_s')} s")
        if r.get("session"):
            detail += f"; session {r['session'].get('state')} with {r['session'].get('segments')} segment(s)"
        detail += f"; {load_before} before, {load()} after"
        ok = r.get("result") == "PASS"
        if view in ("private", "private-rehearsal") and (r.get("room_camera_opens") or r.get("room_microphone_opens")):
            ok = False
        report.add("8", check, PASS if ok else FAIL,
                   f"BOX2_HOME=PROD python3 STAGING/box2_stream.py dry-run --seconds {args.dry_run_seconds} "
                   f"--view {view}", detail if r else f"exit {rc}: {(se or so)[-400:]}")

    # ---- 9. capture self-test ------------------------------------------------------------------------
    if staged_ok:
        cmd = [sys.executable, str(staged), "capture-selftest", "--seconds", "8"] + (["--asr"] if args.asr else [])
        rc, so, se = runner.run(cmd, env=env, timeout=600)
        report.write("capture-selftest.txt", so + ("\n[stderr]\n" + se[-3000:] if se.strip() else ""))
        report.add("9", "capture-selftest" + (" --asr" if args.asr else ""), PASS if rc == 0 else FAIL,
                   "BOX2_HOME=PROD python3 STAGING/box2_stream.py " + " ".join(cmd[2:]),
                   " | ".join(x.strip() for x in so.splitlines() if x.strip())[-600:] or f"exit {rc}")
    else:
        report.add("9", "capture-selftest", BLOCKED, "-", "the staged install failed (step 5)")

    # ---- 10. unchanged -------------------------------------------------------------------------------
    after = snapshot(args, runner)
    diff = compare(before, after)
    report.write("snapshot_compare.json", json.dumps(diff, indent=1))
    changed = diff["changed"] + diff["added"] + diff["removed"]
    report.add("10", "production unchanged", PASS if not changed else FAIL, "sha256 of every production file again",
               ("identical: " if not changed else f"DIFFERENT: {changed[:8]}; ")
               + f"{len(after['prod'])} files"
               + (f"; changed by the running service or your own commands (allowed): {diff['watched_changed']}"
                  if diff["watched_changed"] else ""))
    if diff["service_same"] is None:
        report.add("10", "service untouched", BLOCKED, "systemctl --user show " + UNIT_NAME,
                   "systemctl is not available here, so the service state could not be compared")
    else:
        report.add("10", "service untouched", PASS if diff["service_same"] else FAIL,
                   "systemctl --user show " + UNIT_NAME + " (before and after)",
                   "same main process, restart count and start time" if diff["service_same"] else
                   f"the service changed during the run (this command never restarts it; check the journal): "
                   f"{diff['service_before']} -> {diff['service_after']}")
    report.add("10", "commands run", PASS, "allow-list", "; ".join(runner.log))

    # ---- 11. leak scan and bundle --------------------------------------------------------------------
    shutil.rmtree(work, ignore_errors=True)

    def write_results() -> None:
        lines = ["# BOX2 staged evidence", "",
                 f"- Run: {stamp} (UTC), {now_local:%Y-%m-%d %H:%M} New York", f"- Commit: `{commit}`",
                 "- Production folder: read only. No service was started, stopped, restarted, enabled or reloaded.",
                 "- Recordings: not read, moved or included.", "",
                 "| Step | Check | Disposition | Command or method | Evidence |", "|---|---|---|---|---|"]
        for r in report.rows:
            lines.append(f"| {r['step']} | {r['check']} | **{r['disposition']}** | `{r['command']}` | "
                         f"{r['evidence'].replace('|', '/')} |")
        report.write("results.md", "\n".join(lines) + "\n")
        report.write("results.json", json.dumps({"stamp": stamp, "commit": commit, "rows": report.rows}, indent=1))

    def scan(files: List[Path]) -> List[str]:
        found = []
        for p in files:
            data = p.read_bytes()
            if p.name.endswith(".tar.gz"):
                try:
                    with tarfile.open(p) as t:
                        data += b"".join(t.extractfile(x).read() for x in t.getmembers() if x.isfile())
                except (OSError, tarfile.TarError):
                    found.append(f"{p.name} (unreadable archive)")
            found += [p.name for s_ in terms if s_.encode() in data]
        return sorted(set(found))

    write_results()
    leaks = scan([p for p in sorted(share.rglob("*")) if p.is_file()])
    bundle = out.parent / f"{out.name}.tar.gz"
    method = "every credential value from config.json searched in every shareable file and archive"
    if leaks:
        report.add("11", "leak-scan", FAIL, method, f"FOUND in {leaks}; no bundle made; do not share {share}")
    else:
        report.add("11", "leak-scan", PASS, method, f"none of {len(terms)} credential value(s) found; "
                   f"bundle {bundle.name}")
    write_results()
    leaks += scan([share / "results.md", share / "results.json"])
    if not leaks:
        with tarfile.open(bundle, "w:gz") as tar:
            tar.add(str(share), arcname=out.name)
        os.chmod(bundle, 0o600)
    os.umask(old_umask)

    fails = [r["check"] for r in report.rows if r["disposition"] == FAIL]
    print(f"\n{'FAIL: ' + ', '.join(fails) if fails else 'No FAIL.'}  Results: {share / 'results.md'}")
    if not leaks:
        print(f"Share this file (redacted): {bundle}")
    if not args.skip_backup:
        print(f"Keep this private (contains config.json): {private}")
    print(f"Staged program (for the cutover, only when authorized): {staging / 'box2-stream'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
