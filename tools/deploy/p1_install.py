#!/usr/bin/env python3
"""P1 install day on the Jetson: one guarded, fail-closed command per checkpoint (owner-run).

    python3 ~/box2-p1/tools/deploy/p1_install.py diagnose       # CP0  read-only: writes nothing, changes nothing
    python3 ~/box2-p1/tools/deploy/p1_install.py fetch-hotfix   # CP1  ~/box2-p1-hotfix at exactly 5e74895
    python3 ~/box2-p1/tools/deploy/p1_install.py preserve       # CP3  private archive, logs, hashes, metadata
    python3 ~/box2-p1/tools/deploy/p1_install.py stage          # CP4  staged dry run (owner_stage_and_collect.py)
    python3 ~/box2-p1/tools/deploy/p1_install.py install        # CP5  install without restart, verify, else undo
    python3 ~/box2-p1/tools/deploy/p1_install.py restart        # CP6  restart onto the hotfix and verify
    python3 ~/box2-p1/tools/deploy/p1_install.py rollback       # R    restore ab97b31 files and metadata

Three tracks (``--target``): ``p1`` (5e74895 on ab97b31, the default), ``show-start`` (c74ccbb on ab97b31, Issue
#14 alone) and ``p1r`` (the P1 revision on c74ccbb: install the show-start fix first; its rollback restores
c74ccbb, so the show-start fix stays when the revision is undone).
    python3 ~/box2-p1/tools/deploy/p1_install.py checkpoints    #      read-only: the recorded checkpoints

The procedure and what each result means: docs/runbooks/P1_INSTALL_DAY.md.

Fail-closed rules, in every command:

* Every external command's exit status is checked; output that should name something (a backup folder, a
  PASS line) must name it. Missing evidence is a failure, never a pass.
* A manifest is used only if its SHA-256 equals the value pinned here, it parses completely and it holds
  exactly the expected number of distinct entries (34 before, 35 after). A file counts as verified only if
  it exists, is a regular file and hashes to its entry. Anything else is listed by name.
* Production changes (install, restart, rollback) refuse as root, without a synchronized clock, during
  20:30-02:30 New York, or later in the afternoon than the time each needs to finish with room for the
  smoke test and a rollback. There is no override.
* Checkpoints run in order. Each result is appended to ``~/box2-p1-install/checkpoints.jsonl``.
* ``install`` never restarts the broadcast. If anything after the installer fails verification, it restores
  the previous program files and metadata from the verified archive and stops. The running broadcast never
  loaded the new code, so no restart is needed.
* ``rollback`` restores the program files, the unit and ``INSTALLED_FROM.txt`` (installation metadata) only
  from a source it has verified first, keeps a copy of everything it replaces, and verifies the result
  before it restarts anything.

Never touched: ``config.json`` (camera presets and calibration live there), ``ticker.json``, ``jokes.json``,
``state.json``, recordings, the cameras and the NVR.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

sys.dont_write_bytecode = True

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python < 3.9
    ZoneInfo = None  # type: ignore

# ------------------------------------------------------------------------------------------ pinned facts
HOTFIX_COMMIT = "5e748955cfe61cf96d85abe5da11cd3367fa49af"
ISSUE14_COMMIT = "c74ccbb9f8e02ee087bfe5c71c14305d806ac9c5"
DEPLOYED_COMMIT = "ab97b31448896e100c8026aa7f90961a50d60d55"
HOTFIX_CHAIN = (HOTFIX_COMMIT, ISSUE14_COMMIT, DEPLOYED_COMMIT)
BUNDLE_REL = "docs/hotfix/p1/p1-hotfix.bundle"
BUNDLE_SHA256 = "200b10de99d95b082e85759f054d858ae44911662faff072b1ff20d7a7c69c4a"
BUNDLE_REF = "p1-hotfix"


@dataclass(frozen=True)
class Manifest:
    rel: str
    sha256: str
    count: int
    label: str


BEFORE = Manifest("docs/hotfix/p1/expected-before-ab97b31.sha256",
                  "e776f9a24e8c1587c0d7cd60884c56e21f2987028cb7384068f042e513529548", 34, "ab97b31")
AFTER = Manifest("docs/hotfix/p1/expected-after-5e74895.sha256",
                 "944e994cf72df4c0446827aa0f84145ac906b1568807d014265c07fd69bcc889", 35, "5e74895")


BEFORE_AB97B31 = BEFORE


@dataclass(frozen=True)
class Target:
    """One install track: it starts from ``before`` (ab97b31 unless set) and rolls back to it; each keeps its own
    records and worktree."""
    name: str
    title: str
    commit: str
    chain: Tuple[str, ...]
    chain_text: str
    bundle_rel: str
    bundle_sha256: str
    bundle_ref: str
    after: Manifest
    records_dir: str
    hotfix_dir: str
    reports_speed: bool          # the new code writes speed_60s to status.json
    evidence_globs: Tuple[str, ...]
    runbook: str
    marker: str                  # what status.json shows when the new code is running
    before: Optional[Manifest] = None     # what production must be, and what rollback restores (None: ab97b31)
    base_commit: str = ""                 # INSTALLED_FROM.txt before the install ("": ab97b31)


TARGETS = {
    "p1": Target("p1", "the P1 hotfix", HOTFIX_COMMIT, HOTFIX_CHAIN, "5e74895 <- c74ccbb <- ab97b31", BUNDLE_REL,
                 BUNDLE_SHA256, BUNDLE_REF, AFTER, "box2-p1-install", "box2-p1-hotfix", True,
                 ("box2-p1-evidence-*/shareable",), "P1_INSTALL_DAY.md", "frame clock"),
    # Issue #14 alone: c74ccbb is ab97b31 plus the show-start fix. Its 35 installed files equal 5e74895's except
    # box2_stream.py, so the same installer and file lists apply. It reports `show`, never `frame_clock`.
    "show-start": Target("show-start", "the show-start fix", ISSUE14_COMMIT, (ISSUE14_COMMIT, DEPLOYED_COMMIT),
                         "c74ccbb <- ab97b31", "docs/hotfix/issue14/issue14-hotfix.bundle",
                         "24793e8a1e8a98afd906da883d6adac45b6a83bc3451abdeff8bed83b17878ff",
                         "refs/heads/i14-hotfix-ab97b31",
                         Manifest("docs/hotfix/issue14/expected-after-c74ccbb.sha256",
                                  "d08019efac252330954e7c8d52b4819f951a338b3b2ddb071660efd17d001a3b", 35, "c74ccbb"),
                         "box2-showstart-install", "box2-showstart-hotfix", False,
                         ("box2-i14-evidence-*", "box2-p1-evidence-*/shareable"), "SHOW_START_INSTALL.md",
                         "show-start status"),
}
# The P1 revision (Dec 12 approval: offline only; installing it needs separate owner approval). One commit on
# 5e74895 that changes box2_stream.py only. It starts from c74ccbb, the show-start fix installed on its own,
# and its rollback restores c74ccbb: undoing the revision keeps the show-start fix. (The show-start track's own
# rollback, to ab97b31, applies only while the revision is not installed: both change box2_stream.py.)
P1R_COMMIT = "5feca6fdc24ee82201aac515e7783862063078f2"   # the candidate carried in docs/hotfix/p1r
TARGETS["p1r"] = Target("p1r", "the P1 revision", P1R_COMMIT, (P1R_COMMIT, HOTFIX_COMMIT, ISSUE14_COMMIT,
                                                               DEPLOYED_COMMIT),
                        "P1R <- 5e74895 <- c74ccbb <- ab97b31", "docs/hotfix/p1r/p1r-revision.bundle",
                        "92b678889ce28529c934546ce222c22d72b9df3f989d1f16cb16dc4f1494be5b", "refs/heads/p1r-revision",
                        Manifest("docs/hotfix/p1r/expected-after-p1r.sha256",
                                 "a061def5c793ab42471832cfc16b6dfe3666d632f11fa0486aafd46ad30e552e", 35, "P1R"),
                        "box2-p1r-install", "box2-p1r-hotfix", True,
                        ("box2-p1-evidence-*/shareable", "box2-p1-evidence-*"), "P1_REVISION_QUALIFICATION.md",
                        "P1 revision timing", TARGETS["show-start"].after, ISSUE14_COMMIT)
TARGET = TARGETS["p1"]


def select_target(name: str) -> Target:
    """Point the pinned facts at one install track (the default, p1, leaves them exactly as they were)."""
    global TARGET, HOTFIX_COMMIT, HOTFIX_CHAIN, BUNDLE_REL, BUNDLE_SHA256, BUNDLE_REF, AFTER, NEXT, BEFORE
    TARGET = TARGETS[name]
    HOTFIX_COMMIT, HOTFIX_CHAIN = TARGET.commit, TARGET.chain
    BUNDLE_REL, BUNDLE_SHA256, BUNDLE_REF = TARGET.bundle_rel, TARGET.bundle_sha256, TARGET.bundle_ref
    AFTER = TARGET.after
    if TARGET.before is not None:          # p1 and show-start keep BEFORE exactly as it was (tests patch it)
        BEFORE = TARGET.before
    NEXT = next_steps(TARGET)
    return TARGET


def new_code_running(st: Dict[str, Any]) -> bool:
    """Whether status.json was written by the target's code (each revision reports a block the others lack)."""
    if TARGET.name == "p1":
        return isinstance(st.get("frame_clock"), dict)
    if TARGET.name == "p1r":
        return isinstance(st.get("p1_timing"), dict) and isinstance(st.get("frame_clock"), dict)
    return isinstance(st.get("show"), dict) and not isinstance(st.get("frame_clock"), dict)


def earlier_code_running(st: Dict[str, Any]) -> bool:
    """Whether status.json was written by the track's starting revision (p1 keeps its original test: no frame
    clock; p1r starts from c74ccbb, which reports `show` and no frame clock)."""
    if TARGET.name == "p1":
        return not isinstance(st.get("frame_clock"), dict)
    if TARGET.name == "p1r":
        return isinstance(st.get("show"), dict) and not isinstance(st.get("frame_clock"), dict)
    return not isinstance(st.get("show"), dict) and not isinstance(st.get("frame_clock"), dict)


def before_has_showstart() -> bool:
    """Whether the starting revision ships box2_showstart.py (c74ccbb does; ab97b31 does not)."""
    return TARGET.before is not None and TARGET.before.label != BEFORE_AB97B31.label


def tool_cmd(command: str) -> str:
    extra = "" if TARGET.name == "p1" else f" --target {TARGET.name}"
    return f"python3 ~/box2-p1/tools/deploy/p1_install.py {command}{extra}"
UNIT_NAME = "box2-stream.service"
CONSOLE_UNIT = "box2-console.service"
UNIT_REL = f"../.config/systemd/user/{UNIT_NAME}"
# What tools/jetson/install_service.sh at 5e74895 writes. `diagnose` and `install` check the hotfix's installer
# still says exactly this, so a restore covers everything the installer can have changed.
RUNTIME_FILES = ("box2_stream.py", "box2_authority.py", "box2_radio.py", "box2_chessheat.py", "box2_captions.py",
                 "box2_control.py", "box2_sessions.py", "box2_capture.py", "box2_showstart.py", "box2_transcribe.py",
                 "box2_archive.py", "box2_session_cli.py", "box2_console.py", "console/console.css",
                 "console/console.js", "sync_yurrmom_previews.py", "generate_stage_beds.py",
                 "generate_warmup_tracks.py")
REFERENCE_FILES = ("config.json.example", "ticker.json.example", "requirements.txt", "requirements-optional.txt",
                   "box2-stream.service", "box2-console.service")
OWNER_FILES = ("config.json", "ticker.json", "jokes.json")
METADATA = "INSTALLED_FROM.txt"
SKIP_DIRS = {"__pycache__", "sessions", "clips", "music", "ads", "stage-beds"}  # recordings and media stay put
MAX_ARCHIVED_FILE = 512 * 1024 * 1024
JOURNAL_SINCE = "2026-11-26"

# Times in America/New_York, minutes after midnight.
WINDOW_START, WINDOW_END = 20 * 60 + 30, 2 * 60 + 30   # 30 minutes clear of the 9 PM - 2 AM show on each side
LATEST_START = {  # the last minute each production command may start, so that it, the smoke test and a
    "stage": 19 * 60 + 15,      # rollback all finish before 20:30
    "install": 19 * 60 + 30,
    "restart": 19 * 60 + 40,
    "rollback": 20 * 60 + 20,
}
SHOW_WEEKDAYS = {6, 0, 2, 3, 4, 5}  # Sun, Mon, Wed-Sat (Tuesday is reserved); config may override
SPEED_RANGE = (0.99, 1.01)
RESTART_TIMEOUT_S = 300.0
LIVE_HOLD_S = 75.0           # speed_60s needs a full minute of the new encoder
ROLLBACK_LIVE_HOLD_S = 30.0
STATUS_FRESH_S = 10.0

PASS, FAIL, WARN, INFO = "PASS", "FAIL", "WARN", "INFO"

# Seams for the tests (never changed by any command-line option).
_now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
_sleep: Callable[[float], None] = time.sleep
_monotonic: Callable[[], float] = time.monotonic


class Refused(Exception):
    """Refused before any change."""


class Failed(Exception):
    """A check failed."""


# ------------------------------------------------------------------------------------------ paths
@dataclass
class Paths:
    home: Path
    tools: Path
    hotfix: Path

    @property
    def box2(self) -> Path:
        return self.home / "box2-stream"

    @property
    def unit_dir(self) -> Path:
        return self.home / ".config" / "systemd" / "user"

    @property
    def unit(self) -> Path:
        return self.unit_dir / UNIT_NAME

    @property
    def records(self) -> Path:
        return self.home / TARGET.records_dir

    @property
    def checkpoints(self) -> Path:
        return self.records / "checkpoints.jsonl"

    def manifest(self, m: Manifest) -> Path:
        return self.tools / m.rel

    @classmethod
    def from_env(cls, hotfix: Optional[str] = None) -> "Paths":
        home = Path(os.environ.get("HOME") or pwd.getpwuid(os.getuid()).pw_dir)
        return cls(home=home, tools=Path(__file__).resolve().parents[2],
                   hotfix=Path(hotfix).expanduser() if hotfix else home / TARGET.hotfix_dir)


def short(p: Path, home: Path) -> str:
    try:
        return "~/" + str(p.relative_to(home))
    except ValueError:
        return str(p)


# ------------------------------------------------------------------------------------------ results
@dataclass
class Check:
    status: str
    name: str
    detail: str
    data: Dict[str, Any] = field(default_factory=dict)


def show(checks: Iterable[Check]) -> None:
    for c in checks:
        print(f"{c.status:<5} {c.name:<18} {c.detail}")


# ------------------------------------------------------------------------------------------ helpers
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run(cmd: List[str], timeout: float = 60.0, cwd: Optional[Path] = None,
        env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    """Never raises: a missing program is 127, a timeout 124."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env,
                           stdin=subprocess.DEVNULL, errors="replace")
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"{cmd[0]}: timed out after {timeout:.0f} s"
    except OSError as exc:
        return 126, "", f"{cmd[0]}: {exc}"
    return p.returncode, p.stdout, p.stderr


def run_logged(cmd: List[str], log: Path, cwd: Path, env: Dict[str, str], timeout: float) -> Tuple[int, str]:
    """Run, show every line and keep it in a private log. Returns the program's own exit status (no pipe)."""
    lines: List[str] = []
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        try:
            proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, errors="replace")
        except OSError as exc:
            out.write(f"could not start {cmd[0]}: {exc}\n")
            return 127, ""
        deadline = _monotonic() + timeout
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                lines.append(line)
                out.write(line)
                out.flush()
                sys.stdout.write("    | " + line)
                sys.stdout.flush()
                if _monotonic() > deadline:
                    proc.kill()
                    out.write(f"\nkilled: still running after {timeout:.0f} s\n")
                    proc.wait()
                    return 124, "".join(lines)
            rc = proc.wait(timeout=max(1.0, deadline - _monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return 124, "".join(lines)
        finally:
            proc.stdout.close()
    return rc, "".join(lines)


def ny_now() -> datetime:
    if ZoneInfo is None:
        raise Refused("Python has no zoneinfo: cannot tell New York time")
    return _now().astimezone(ZoneInfo("America/New_York"))


def hm(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{(h - 1) % 12 + 1}:{m:02d} {'AM' if h < 12 else 'PM'}"


def window_state(latest: Optional[int]) -> Tuple[bool, str, int]:
    """(allowed, explanation, New York minute)."""
    t = ny_now()
    m = t.hour * 60 + t.minute
    if m >= WINDOW_START or m < WINDOW_END:
        return False, (f"{t:%H:%M} New York is inside the protected window {hm(WINDOW_START)}-{hm(WINDOW_END)} "
                       f"(the show runs 9:00 PM-2:00 AM). Nothing is changed in that window; try again after "
                       f"{hm(WINDOW_END)}."), m
    if latest is not None and m > latest:
        return False, (f"{t:%H:%M} New York is later than {hm(latest)}, the last start that still leaves time for "
                       f"the smoke test and a rollback before {hm(WINDOW_START)}. Do it on another day, after "
                       f"{hm(WINDOW_END)}."), m
    left = f"; latest start {hm(latest)}" if latest is not None else ""
    return True, f"{t:%H:%M} New York, outside {hm(WINDOW_START)}-{hm(WINDOW_END)}{left}", m


def clock_synchronized() -> Tuple[bool, str]:
    rc, out, err = run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], timeout=10)
    if rc != 0:
        return False, f"cannot confirm the clock is synchronized (timedatectl exit {rc}: {err.strip()[:80]})"
    if out.strip() != "yes":
        return False, f"the system clock is not synchronized (NTPSynchronized={out.strip() or 'empty'})"
    return True, "NTP synchronized"


def guard(command: str) -> None:
    """Every production command: not root, a synchronized clock, outside the window, early enough."""
    if os.geteuid() == 0:
        raise Refused("run as the owner's own account, not root or sudo (the service is a user service)")
    ok, why = clock_synchronized()
    if not ok:
        raise Refused(why + "; the show-window guard depends on the clock")
    ok, why, _ = window_state(LATEST_START.get(command))
    if not ok:
        raise Refused(why)


# ------------------------------------------------------------------------------------------ manifests
_LINE = re.compile(r"([0-9a-f]{64})  (\S(?:.*\S)?)")


def load_manifest(paths: Paths, m: Manifest) -> List[Tuple[str, str]]:
    """[(relative path, sha256)], or Failed. Fails on a missing, altered, empty, malformed or short manifest."""
    path = paths.manifest(m)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise Failed(f"manifest {m.rel} cannot be read ({exc.strerror or exc})")
    digest = sha256_bytes(data)
    if digest != m.sha256:
        raise Failed(f"manifest {m.rel} has SHA-256 {digest[:12]}..., not the pinned {m.sha256[:12]}...: "
                     "it was altered or is the wrong file")
    entries: List[Tuple[str, str]] = []
    for n, line in enumerate(data.decode("utf-8", "strict").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        hit = _LINE.fullmatch(line)
        if not hit:
            raise Failed(f"manifest {m.rel} line {n} is not '<sha256>  <path>'")
        entries.append((hit.group(2), hit.group(1)))
    if not entries:
        raise Failed(f"manifest {m.rel} lists no files")
    if len({p for p, _ in entries}) != len(entries):
        raise Failed(f"manifest {m.rel} lists a file twice")
    if len(entries) != m.count:
        raise Failed(f"manifest {m.rel} lists {len(entries)} files, not {m.count}")
    return entries


def production_path(paths: Paths, rel: str) -> Path:
    return paths.unit if rel == UNIT_REL else paths.box2 / rel


def verify_files(entries: List[Tuple[str, str]], locate: Callable[[str], Path]) -> List[str]:
    """Problems, one per file that is missing, not a regular file or different. Empty means all verified."""
    problems = []
    for rel, digest in entries:
        p = locate(rel)
        if p.is_symlink() or not p.is_file():
            problems.append(f"{rel}: {'missing' if not p.exists() else 'not a regular file'}")
            continue
        try:
            if sha256_file(p) != digest:
                problems.append(f"{rel}: differs")
        except OSError as exc:
            problems.append(f"{rel}: unreadable ({exc.strerror})")
    return problems


def production_matches(paths: Paths) -> Tuple[Optional[str], Dict[str, List[str]]]:
    """('ab97b31' | '5e74895' | None, problems per manifest)."""
    found: Dict[str, List[str]] = {}
    for m in (BEFORE, AFTER):
        entries = load_manifest(paths, m)
        found[m.label] = verify_files(entries, lambda rel: production_path(paths, rel))
    if not found[BEFORE.label] and (before_has_showstart() or not (paths.box2 / "box2_showstart.py").exists()):
        return BEFORE.label, found
    if not found[AFTER.label]:
        return AFTER.label, found
    return None, found


def hotfix_source(paths: Paths, rel: str) -> Path:
    if rel == UNIT_REL:
        return paths.hotfix / "tools" / "jetson" / UNIT_NAME
    if rel.startswith("stage_director/"):
        return paths.hotfix / rel
    return paths.hotfix / "tools" / "jetson" / rel


def installer_lists(installer: Path) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    text = installer.read_text()
    runtime = re.search(r"RUNTIME_FILES=\(\s*(.*?)\)", text, re.S)
    refs = re.search(r"for f in (config\.json\.example.*?); do", text, re.S)
    if not runtime or not refs:
        raise Failed(f"cannot read the file lists in {installer.name}")
    return tuple(runtime.group(1).split()), tuple(w for w in refs.group(1).split() if w != "\\")


def git(paths_dir: Path, *args: str, timeout: float = 60.0) -> Tuple[int, str, str]:
    return run(["git", "--no-optional-locks", "-C", str(paths_dir), *args], timeout=timeout)


def check_hotfix(paths: Paths) -> Check:
    """The installer will copy exactly the target's files: HEAD, a clean tree, the sources and the lists."""
    name, where = "hotfix", short(paths.hotfix, paths.home)
    if not (paths.hotfix / ".git").exists():
        return Check(FAIL, name, f"{where} does not exist yet: run `{tool_cmd('fetch-hotfix')}` (CP1)")
    rc, head, err = git(paths.hotfix, "rev-parse", "HEAD")
    if rc != 0 or head.strip() != HOTFIX_COMMIT:
        return Check(FAIL, name, f"{where} is at {head.strip()[:12] or err.strip()[:60]}, not {HOTFIX_COMMIT[:12]}")
    rc, chain, _ = git(paths.hotfix, "log", f"-{len(HOTFIX_CHAIN)}", "--format=%H")
    if rc != 0 or tuple(chain.split()) != HOTFIX_CHAIN:
        return Check(FAIL, name, f"{where}: history is not {TARGET.chain_text}")
    rc, dirty, err = git(paths.hotfix, "status", "--porcelain", "--untracked-files=all")
    if rc != 0:
        return Check(FAIL, name, f"{where}: git status failed ({err.strip()[:60]})")
    dirty_lines = [ln for ln in dirty.splitlines() if ln.strip() and "__pycache__/" not in ln]
    if dirty_lines:
        return Check(FAIL, name, f"{where} has local changes or extra files ({len(dirty_lines)}), e.g. "
                     f"{dirty_lines[0].strip()[:60]}: the installer would copy them")
    try:
        entries = load_manifest(paths, AFTER)
    except Failed as exc:
        return Check(FAIL, name, str(exc))
    problems = verify_files(entries, lambda rel: hotfix_source(paths, rel))
    if problems:
        return Check(FAIL, name, f"{where}: {len(problems)} source files do not match the {AFTER.label} manifest: "
                     + "; ".join(problems[:5]))
    staged = sorted(str(p.relative_to(paths.hotfix)) for p in (paths.hotfix / "stage_director").rglob("*.py")
                    if "tests" not in p.relative_to(paths.hotfix).parts and "__pycache__" not in p.parts)
    expected = sorted(rel for rel, _ in entries if rel.startswith("stage_director/"))
    if staged != expected:
        return Check(FAIL, name, f"{where}: stage_director holds {len(staged)} files, the manifest {len(expected)}")
    try:
        runtime, refs = installer_lists(paths.hotfix / "tools" / "jetson" / "install_service.sh")
    except (OSError, Failed) as exc:
        return Check(FAIL, name, f"{where}: installer unreadable ({exc})")
    if runtime != RUNTIME_FILES or refs != REFERENCE_FILES:
        return Check(FAIL, name, f"{where}: the installer's file lists are not the ones this tool restores")
    return Check(PASS, name, f"{where} at {HOTFIX_COMMIT[:12]} ({TARGET.chain_text}), clean; "
                 f"all {len(entries)} source files match the {AFTER.label} manifest")


# ------------------------------------------------------------------------------------------ service
def systemctl(*args: str, timeout: float = 30.0) -> Tuple[int, str, str]:
    return run(["systemctl", "--user", *args], timeout=timeout)


def is_active(unit: str) -> bool:
    rc, out, _ = systemctl("is-active", unit, timeout=10)
    return rc == 0 and out.strip() == "active"


def main_pid(unit: str = UNIT_NAME) -> Optional[int]:
    rc, out, _ = systemctl("show", "-p", "MainPID", "--value", unit, timeout=10)
    try:
        pid = int(out.strip()) if rc == 0 else 0
    except ValueError:
        return None
    return pid or None


def read_status(paths: Paths) -> Tuple[Dict[str, Any], Optional[float], Optional[float]]:
    """(status.json, its age in s, its mtime)."""
    p = paths.box2 / "status.json"
    try:
        mtime = p.stat().st_mtime
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}, None, None
    return (data if isinstance(data, dict) else {}), max(0.0, time.time() - mtime), mtime


def read_json_object(p: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def installed_from(paths: Paths) -> Optional[str]:
    try:
        first = (paths.box2 / METADATA).read_text().splitlines()[0]
    except (OSError, IndexError):
        return None
    hit = re.search(r"from ([0-9a-f]{7,40})", first)
    return hit.group(1) if hit else "unknown"


# ------------------------------------------------------------------------------------------ records
class Records:
    """Append-only checkpoint log. Reading it never creates anything."""

    def __init__(self, paths: Paths):
        self.paths = paths

    def load(self) -> List[Dict[str, Any]]:
        try:
            text = self.paths.checkpoints.read_text()
        except FileNotFoundError:
            return []
        out = []
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                raise Failed(f"{self.paths.checkpoints} line {n} is damaged: stop and send the file")
        return out

    def state(self) -> str:
        state = "new"
        for rec in self.load():
            state = rec.get("state") or state
        return state

    def last(self, command: str, result: Optional[str] = PASS) -> Optional[Dict[str, Any]]:
        for rec in reversed(self.load()):
            if rec.get("command") == command and (result is None or rec.get("result") == result):
                return rec
        return None

    def ensure_dir(self) -> None:
        self.paths.records.mkdir(mode=0o700, exist_ok=True)
        os.chmod(self.paths.records, 0o700)

    def append(self, command: str, result: str, state: Optional[str], details: Dict[str, Any]) -> None:
        self.ensure_dir()
        t = _now()
        rec = {"command": command, "result": result, "state": state,
               "utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "new_york": t.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M") if ZoneInfo else None,
               **details}
        fd = os.open(self.paths.checkpoints, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())


class Lock:
    def __init__(self, paths: Paths):
        self.paths = paths
        self.f = None

    def __enter__(self):
        Records(self.paths).ensure_dir()
        self.f = open(self.paths.records / ".lock", "w")
        self.others = []
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # The other track's lock too, if that track has records: the two never run at once.
            for t in TARGETS.values():
                other = self.paths.home / t.records_dir
                if other != self.paths.records and other.is_dir():
                    f = open(other / ".lock", "a")
                    self.others.append(f)
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.__exit__()
            raise Refused("another p1_install.py command is running")
        return self

    def __exit__(self, *exc):
        for f in getattr(self, "others", []):
            try:
                fcntl.flock(f, fcntl.LOCK_UN)
            except OSError:
                pass
            f.close()
        self.others = []
        if self.f:
            try:
                fcntl.flock(self.f, fcntl.LOCK_UN)
            except OSError:
                pass
            self.f.close()
            self.f = None


def next_steps(t: "Target") -> Dict[str, str]:
    if t.name == "p1":
        return {
            "new": "CP1  python3 ~/box2-p1/tools/deploy/p1_install.py fetch-hotfix",
            "hotfix": "CP2  the Dec 7 evidence and the camera presets (P1_INSTALL_DAY.md, CP2), then CP3 preserve",
            "preserved": "CP4  python3 ~/box2-p1/tools/deploy/p1_install.py stage",
            "staged": "CP5  python3 ~/box2-p1/tools/deploy/p1_install.py install",
            "installed": "CP6  python3 ~/box2-p1/tools/deploy/p1_install.py restart   (now: do not leave it installed "
                         "but not running)",
            "restarted": "CP7  the smoke test (P1_INSTALL_DAY.md, CP7)",
            "restart_failed": "R    python3 ~/box2-p1/tools/deploy/p1_install.py rollback   (or send the output)",
            "rolled_back": "send the output; the hotfix is not installed",
            "inconsistent": "STOP: production files are not in a verified state. Do not restart anything. Send the "
                            "output and ~/box2-p1-install/checkpoints.jsonl",
        }
    cmd = "python3 ~/box2-p1/tools/deploy/p1_install.py {} --target " + t.name
    return {
        "new": "CP1  " + cmd.format("fetch-hotfix"),
        "hotfix": f"CP2  the captures and the camera presets ({t.runbook}, CP2), then CP3 preserve",
        "preserved": "CP4  " + cmd.format("stage"),
        "staged": "CP5  " + cmd.format("install"),
        "installed": "CP6  " + cmd.format("restart") + "   (now: do not leave it installed but not running)",
        "restarted": (f"CP7  the qualification checks in {t.runbook}, CP7 (smoke test, level bound, encoded sync)"
                      if t.name == "p1r" else
                      f"CP7  the checks in {t.runbook}, CP7; the proof is the next show night's automatic start"),
        "restart_failed": "R    " + cmd.format("rollback") + "   (or send the output)",
        "rolled_back": f"send the output; {t.title} is not installed",
        "inconsistent": "STOP: production files are not in a verified state. Do not restart anything. Send the output "
                        f"and ~/{t.records_dir}/checkpoints.jsonl",
    }


NEXT = next_steps(TARGET)


# ------------------------------------------------------------------------------------------ CP0 diagnose
def tree_size(base: Path) -> int:
    total = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return total


def preflight(code: Path, paths: Paths) -> Tuple[Optional[bool], str]:
    """The program's own read-only preflight against the production settings, writing no bytecode."""
    env = dict(os.environ, BOX2_HOME=str(paths.box2), PYTHONDONTWRITEBYTECODE="1")
    rc, out, err = run([sys.executable, str(code), "preflight", "--json"], timeout=120, env=env, cwd=paths.home)
    start = re.search(r"^\[", out, re.M)
    try:
        results = json.loads(out[start.start():]) if start else None
        fails = [r.get("check") for r in results if r.get("status") == "FAIL"]
        if not results:
            raise ValueError("empty")
    except (ValueError, AttributeError, TypeError):
        return False, f"no readable result (exit {rc}; {err.strip()[:80]})"
    if rc != 0 or fails:
        return False, f"FAIL: {', '.join(map(str, fails)) or f'exit {rc}'}"
    return True, f"PASS ({len(results)} checks)"


def evidence_folders(paths: Paths) -> List[Path]:
    found: List[Path] = []
    for g in TARGET.evidence_globs:
        found += [p for p in paths.home.glob(g) if p.is_dir()]
    return sorted(found, key=lambda p: (p.name if p.name != "shareable" else p.parent.name))


def presets_record(paths: Paths) -> Optional[Path]:
    """The camera-preset probe record: this track's own, else (show start) the one kept for P1."""
    for d in [paths.records] + [paths.home / t.records_dir for t in TARGETS.values() if t is not TARGET]:
        p = d / "camera-presets-before.json"
        if p.is_file():
            return p
    return None


def diagnose_checks(paths: Paths) -> Tuple[List[Check], str]:
    checks: List[Check] = []
    add = checks.append
    records = Records(paths)
    try:
        state = records.state()
    except Failed as exc:
        add(Check(FAIL, "checkpoints", str(exc)))
        state = "inconsistent"
    pre = state in ("new", "hotfix", "preserved", "staged", "rolled_back")

    add(Check(FAIL if os.geteuid() == 0 else PASS, "account",
              "running as root: use the owner's own account" if os.geteuid() == 0 else "the owner's account, not root"))
    ok, why = clock_synchronized()
    add(Check(PASS if ok else FAIL, "clock", why))
    try:
        allowed, why, minute = window_state(LATEST_START["install"])
        add(Check(PASS if allowed else FAIL, "time", why + (
            f"; stage by {hm(LATEST_START['stage'])}, restart by {hm(LATEST_START['restart'])}, "
            f"rollback by {hm(LATEST_START['rollback'])}" if allowed else "")))
        t = ny_now()
        night = t.weekday() if minute >= WINDOW_END else (t.weekday() - 1) % 7
        name = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")[night]
        add(Check(INFO, "show night", f"tonight is {name}: " + (
            "a show night by the default schedule" if night in SHOW_WEEKDAYS else
            "NOT a show night by the default schedule (Tuesday is reserved): the five-hour test needs a show "
            "night") + "; `box2-stream show status` reads the real schedule"))
    except Refused as exc:
        add(Check(FAIL, "time", str(exc)))

    # The tools themselves.
    bundle = paths.tools / BUNDLE_REL
    try:
        for m in (BEFORE, AFTER):
            load_manifest(paths, m)
        if not bundle.is_file() or sha256_file(bundle) != BUNDLE_SHA256:
            raise Failed(f"{BUNDLE_REL} is missing or does not match its pinned SHA-256")
        rc, head, _ = git(paths.tools, "rev-parse", "--short=12", "HEAD")
        add(Check(PASS, "tools", f"{short(paths.tools, paths.home)} at {head.strip() if rc == 0 else '?'}; both "
                  f"manifests ({BEFORE.count} and {AFTER.count} entries) and the hotfix bundle match their pinned "
                  "SHA-256"))
    except (Failed, OSError) as exc:
        add(Check(FAIL, "tools", str(exc)))
    missing = [p for p in ("git", "tar", "ffmpeg", "ffprobe", "journalctl", "systemctl", "timedatectl")
               if shutil.which(p) is None]
    add(Check(FAIL if missing else PASS, "programs", f"missing: {', '.join(missing)}" if missing else
              f"git, tar, ffmpeg, ffprobe, journalctl, systemctl, timedatectl; Python {sys.version.split()[0]}"))

    add(check_hotfix(paths) if pre else Check(INFO, "hotfix", "already installed (see production)"))

    # Production files and metadata.
    if not paths.box2.is_dir():
        add(Check(FAIL, "production", f"{short(paths.box2, paths.home)} does not exist"))
    else:
        try:
            which, problems = production_matches(paths)
            if which == BEFORE.label:
                add(Check(PASS if pre else FAIL, "production", f"~/box2-stream matches {BEFORE.label}: all {BEFORE.count} "
                          "files, the unit included" + ("" if pre else " (but the records say the hotfix is "
                                                        "installed)")))
            elif which == AFTER.label:
                add(Check(FAIL if pre else PASS, "production", f"~/box2-stream matches the hotfix {AFTER.label}: all "
                          f"{AFTER.count} files" + (" (already installed, but not by this tool's records)" if pre
                                                    else "")))
            else:
                bad = problems[BEFORE.label]
                hint = ""
                if before_has_showstart():
                    try:              # only a hint: an unreadable ab97b31 list must not hide the real FAIL
                        on_ab = verify_files(load_manifest(paths, BEFORE_AB97B31),
                                             lambda rel: production_path(paths, rel))
                    except Failed:
                        on_ab = ["unknown"]
                    if not on_ab and not (paths.box2 / "box2_showstart.py").exists():
                        hint = (" (production is ab97b31: install the show-start fix first, "
                                "`p1_install.py diagnose --target show-start`)")
                add(Check(FAIL, "production", f"~/box2-stream matches neither revision{hint}; against {BEFORE.label} "
                          f"{len(bad)} of {BEFORE.count} differ: " + "; ".join(bad[:6])))
        except Failed as exc:
            add(Check(FAIL, "production", str(exc)))
        rev = installed_from(paths)
        expect = (TARGET.base_commit or DEPLOYED_COMMIT) if pre else HOTFIX_COMMIT
        add(Check(PASS if rev and (expect.startswith(rev) or rev.startswith(expect[:7])) else WARN,
                  "metadata", f"{METADATA} names {rev or 'nothing (missing)'}; expected {expect[:12]}"))
        bad_owner = [f for f in OWNER_FILES if read_json_object(paths.box2 / f) is None]
        cfg_mode = (paths.box2 / "config.json").stat().st_mode & 0o777 if (paths.box2 / "config.json").exists() else 0
        add(Check(FAIL if bad_owner else PASS, "owner files",
                  f"missing or not valid JSON: {', '.join(bad_owner)}" if bad_owner else
                  f"config.json (mode {cfg_mode:o}), ticker.json and jokes.json present and readable; never "
                  "changed by this tool"))
        try:
            ok, why = preflight(paths.box2 / "box2_stream.py", paths)
            add(Check(PASS if ok else FAIL, "preflight", f"running revision against production settings: {why}"))
        except OSError as exc:
            add(Check(FAIL, "preflight", str(exc)))
        if pre and (paths.hotfix / "tools" / "jetson" / "box2_stream.py").exists():
            ok, why = preflight(paths.hotfix / "tools" / "jetson" / "box2_stream.py", paths)
            add(Check(PASS if ok else FAIL, f"preflight {AFTER.label}", f"hotfix against production settings: {why}"))
        size = tree_size(paths.box2)
        free = shutil.disk_usage(paths.home).free
        need = 3 * size + (1 << 30)
        add(Check(PASS if free >= need else FAIL, "disk", f"{free / 2**30:.1f} GiB free in the home folder; the "
                  f"archive and staging need about {need / 2**30:.1f} GiB (program and settings: "
                  f"{size / 2**20:.0f} MiB)"))
        backups = sorted((paths.box2 / ".backup").glob("*")) if (paths.box2 / ".backup").is_dir() else []
        add(Check(INFO, "earlier backups", f"{len(backups)} in ~/box2-stream/.backup (kept; archived by CP3)"))

    # The running broadcast.
    active = is_active(UNIT_NAME)
    st, age, _ = read_status(paths)
    live = active and st.get("state") == "live" and age is not None and age <= STATUS_FRESH_S
    add(Check(PASS if live else FAIL, "broadcast",
              f"service {'active' if active else 'NOT active'}; state {st.get('state') or 'unknown'}; status "
              f"{'%.0f s old' % age if age is not None else 'missing'}"
              + ("" if live else ": the change starts only from a live, healthy broadcast")))
    hotfix_running = new_code_running(st)
    add(Check(INFO, "running code", f"{TARGET.title} ({TARGET.marker} reported)" if hotfix_running else
              f"not {TARGET.title} (no {TARGET.marker} reported)"))
    add(Check(INFO, "console", f"{CONSOLE_UNIT} {'active: restarted with the stream at CP6' if is_active(CONSOLE_UNIT) else 'not active (left alone)'}"))

    evidence = evidence_folders(paths)
    add(Check(INFO if evidence else WARN, "Dec 7 evidence" if TARGET.name == "p1" else "evidence",
              f"captured: {short(evidence[-1].parent, paths.home)}" if evidence else
              "not captured yet (CP2; CP3 preserve requires it)"))
    add(Check(INFO, "records", f"{short(paths.records, paths.home)}: state '{state}'"
              + (f", {len(records.load())} checkpoints" if paths.checkpoints.exists() else " (nothing recorded yet)")))
    return checks, state


def cmd_diagnose(paths: Paths, args) -> int:
    t = None
    try:
        t = ny_now()
    except Refused:
        pass
    print(f"P1 install diagnostic (read-only: writes nothing, changes nothing)"
          + (f", {t:%Y-%m-%d %H:%M} New York" if t else ""))
    checks, state = diagnose_checks(paths)
    fails = [c for c in checks if c.status == FAIL]
    if args.json:
        print(json.dumps({"verdict": "NOT READY" if fails else "READY", "state": state,
                          "checks": [c.__dict__ for c in checks]}, indent=1))
    else:
        show(checks)
        print()
        if fails:
            print(f"NOT READY: {len(fails)} FAIL ({', '.join(c.name for c in fails)}). Fix or send this output; "
                  "do not go on.")
        else:
            print("READY.")
        print(f"Next: {NEXT.get(state, '?')}")
    return 1 if fails else 0


# ------------------------------------------------------------------------------------------ CP1 fetch-hotfix
def cmd_fetch_hotfix(paths: Paths, args) -> int:
    if os.geteuid() == 0:
        raise Refused("run as the owner's own account, not root")
    with Lock(paths):
        records = Records(paths)
        if paths.hotfix.exists():
            c = check_hotfix(paths)
            show([c])
            records.append("fetch-hotfix", c.status, "hotfix" if c.status == PASS and records.state() == "new" else
                           None, {"hotfix": str(paths.hotfix), "detail": c.detail})
            if c.status != PASS:
                print(f"\n{short(paths.hotfix, paths.home)} exists but is not the verified hotfix. It is not changed "
                      "or removed by this tool. Send this output.")
                return 1
            print(f"\nPASS. Next: {NEXT['hotfix']}")
            return 0
        bundle = paths.tools / BUNDLE_REL
        if not bundle.is_file() or sha256_file(bundle) != BUNDLE_SHA256:
            raise Failed(f"{BUNDLE_REL} is missing or does not match its pinned SHA-256")
        steps = [("bundle verify", ["bundle", "verify", str(bundle)]),
                 ("fetch", ["fetch", "--no-tags", str(bundle), BUNDLE_REF])]
        for label, a in steps:
            rc, out, err = git(paths.tools, *a, timeout=300)
            if rc != 0:
                raise Failed(f"git {label} failed (exit {rc}): {(err or out).strip()[:200]}")
        rc, fetched, _ = git(paths.tools, "rev-parse", "FETCH_HEAD")
        if rc != 0 or fetched.strip() != HOTFIX_COMMIT:
            raise Failed(f"the bundle's {BUNDLE_REF} is {fetched.strip()[:12]}, not {HOTFIX_COMMIT[:12]}")
        rc, out, err = git(paths.tools, "worktree", "add", "--detach", str(paths.hotfix), HOTFIX_COMMIT, timeout=300)
        if rc != 0:
            raise Failed(f"git worktree add failed (exit {rc}): {(err or out).strip()[:200]}")
        c = check_hotfix(paths)
        show([c])
        records.append("fetch-hotfix", c.status, "hotfix" if c.status == PASS and records.state() == "new" else None,
                       {"hotfix": str(paths.hotfix), "detail": c.detail})
        if c.status != PASS:
            return 1
        print(f"\nPASS. Nothing in production was changed. Next: {NEXT['hotfix']}")
        return 0


# ------------------------------------------------------------------------------------------ CP3 preserve
def archive_inputs(paths: Paths) -> List[Tuple[str, Path]]:
    """(name in the archive, path): ~/box2-stream without recordings, media and bytecode, and the user units."""
    out: List[Tuple[str, Path]] = []
    for prefix, base in (("box2-stream", paths.box2), (".config/systemd/user", paths.unit_dir)):
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            rel = Path(dirpath).relative_to(base)
            keep = []
            for d in sorted(dirnames):
                if d in SKIP_DIRS:
                    continue
                if os.path.islink(os.path.join(dirpath, d)):
                    out.append((str(Path(prefix) / rel / d), Path(dirpath) / d))
                else:
                    keep.append(d)
            dirnames[:] = keep
            for f in sorted(filenames):
                out.append((str(Path(prefix) / rel / f), Path(dirpath) / f))
    return out


def make_archive(paths: Paths, dest: Path) -> Dict[str, Any]:
    """Write a private .tar.gz; return {member: sha256} for regular files, links and skipped files."""
    hashes: Dict[str, str] = {}
    links: List[str] = []
    skipped: List[str] = []
    partial = dest.with_name(dest.name + ".partial")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for arc, path in archive_inputs(paths):
            try:
                st = os.lstat(path)
                if os.path.islink(path):
                    tar.add(str(path), arcname=arc, recursive=False)
                    links.append(arc)
                    continue
                if not os.path.isfile(path):
                    skipped.append(f"{arc} (not a regular file)")
                    continue
                if st.st_size > MAX_ARCHIVED_FILE:
                    skipped.append(f"{arc} ({st.st_size / 2**20:.0f} MiB, over the limit)")
                    continue
                data = Path(path).read_bytes()
            except FileNotFoundError:
                skipped.append(f"{arc} (vanished while archiving)")
                continue
            info = tarfile.TarInfo(arc)
            info.size, info.mode, info.mtime = len(data), st.st_mode & 0o7777, st.st_mtime
            info.uid, info.gid = st.st_uid, st.st_gid
            tar.addfile(info, io.BytesIO(data))
            hashes[arc] = sha256_bytes(data)
    os.replace(partial, dest)
    return {"hashes": hashes, "links": links, "skipped": skipped}


def archive_hashes(archive: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    with tarfile.open(archive, "r:gz") as tar:
        for m in tar:
            if m.isfile():
                f = tar.extractfile(m)
                if f is None:
                    raise Failed(f"cannot read {m.name} from the archive")
                out[m.name] = sha256_bytes(f.read())
    return out


def archive_name(rel: str) -> str:
    return f".config/systemd/user/{UNIT_NAME}" if rel == UNIT_REL else f"box2-stream/{rel}"


def cmd_preserve(paths: Paths, args) -> int:
    guard("preserve")
    with Lock(paths):
        records = Records(paths)
        state = records.state()
        if state not in ("new", "hotfix", "preserved", "staged", "rolled_back"):
            raise Refused(f"the records say the hotfix is installed (state '{state}'); preserve runs before CP5")
        checks: List[Check] = []
        Records(paths).ensure_dir()
        stamp = new_stamp(paths)
        rec = paths.records
        details: Dict[str, Any] = {"stamp": stamp}

        # Dec 7 evidence and the camera presets must already be kept (CP2).
        evidence = evidence_folders(paths)
        checks.append(Check(PASS if evidence else FAIL, "Dec 7 evidence" if TARGET.name == "p1" else "evidence",
                            f"{short(evidence[-1].parent if evidence[-1].name == 'shareable' else evidence[-1], paths.home)}"
                            if evidence else "no capture folder (" + ", ".join("~/" + g.split("/")[0] for g in
                                                                               TARGET.evidence_globs)
                            + "): run the CP2 capture first"))
        presets = presets_record(paths)
        probe = read_json_object(presets) if presets is not None else None
        if probe is not None:
            checks.append(Check(PASS, "camera presets", f"{short(presets, paths.home)} recorded"))
        elif args.presets_screenshot:
            checks.append(Check(PASS, "camera presets", "the probe was not recorded; you confirmed the Reolink "
                                "preset-list screenshot (--presets-screenshot)"))
        else:
            checks.append(Check(FAIL, "camera presets", "no camera-presets-before.json: run the CP2 probe, or take "
                                "the Reolink screenshot and add --presets-screenshot"))

        # Production as it is now.
        which, problems = production_matches(paths)
        details["production"] = which
        checks.append(Check(PASS if which == BEFORE.label else FAIL, "production",
                            f"matches {BEFORE.label} (all {BEFORE.count} files)" if which == BEFORE.label else
                            f"does not match {BEFORE.label}: " + "; ".join(problems[BEFORE.label][:6]) +
                            " (archived anyway; the install will refuse)"))

        # The archive: made, then reopened and every member hashed again.
        dest = rec / f"box2-stream-before-{stamp}.tar.gz"
        made = make_archive(paths, dest)
        recheck = archive_hashes(dest)
        names = set(recheck)
        need = {archive_name(r) for r, _ in load_manifest(paths, BEFORE)} | {f"box2-stream/{f}" for f in OWNER_FILES}
        meta_exists = (paths.box2 / METADATA).is_file()
        if meta_exists:
            need.add(f"box2-stream/{METADATA}")
        problems_a = [n for n in sorted(need - names)]
        mismatched = [n for n, h in made["hashes"].items() if recheck.get(n) != h]
        ok_archive = (recheck and not problems_a and not mismatched and len(recheck) == len(made["hashes"]))
        archive_sha = sha256_file(dest)
        details.update(archive=str(dest), archive_sha256=archive_sha, archive_files=len(recheck),
                       archive_skipped=made["skipped"])
        checks.append(Check(PASS if ok_archive else FAIL, "archive",
                            f"{short(dest, paths.home)}: {len(recheck)} files, every one read back and matching"
                            + (f"; skipped {len(made['skipped'])}: {'; '.join(made['skipped'][:3])}" if made["skipped"]
                               else "") if ok_archive else
                            f"{short(dest, paths.home)} incomplete: missing {problems_a[:5]}, differing {mismatched[:5]}"))
        if which == BEFORE.label and ok_archive:
            manifest_ok = all(recheck.get(archive_name(r)) == h for r, h in load_manifest(paths, BEFORE))
            if not manifest_ok:
                checks.append(Check(FAIL, "archive", f"the archived program files do not match {BEFORE.label}"))

        # Hash lists: owner files and every archived file.
        owner = {f: made["hashes"].get(f"box2-stream/{f}") for f in OWNER_FILES}
        details["owner_files"] = owner
        write_private(rec / f"owner-files-{stamp}.sha256",
                      "".join(f"{h}  {f}\n" for f, h in owner.items() if h))
        write_private(rec / f"all-files-before-{stamp}.sha256",
                      "".join(f"{h}  {n}\n" for n, h in sorted(made["hashes"].items())))
        checks.append(Check(PASS if all(owner.values()) else FAIL, "owner files",
                            "hashes of config.json, ticker.json, jokes.json recorded" if all(owner.values()) else
                            f"missing: {[f for f, h in owner.items() if not h]}"))

        # Installation metadata, kept separately as well (a second restore source).
        if meta_exists:
            meta_copy = rec / f"INSTALLED_FROM.before-{stamp}.txt"
            data = (paths.box2 / METADATA).read_bytes()
            write_private(meta_copy, data)
            details.update(metadata_copy=str(meta_copy), metadata_sha256=sha256_bytes(data))
            ok_meta = made["hashes"].get(f"box2-stream/{METADATA}") == sha256_bytes(data) == sha256_file(meta_copy)
            checks.append(Check(PASS if ok_meta else FAIL, "metadata",
                                f"{METADATA} kept ({installed_from(paths)}) in the archive and as "
                                f"{short(meta_copy, paths.home)}" if ok_meta else f"{METADATA} changed while copying"))
        else:
            details.update(metadata_copy=None, metadata_sha256=None)
            checks.append(Check(WARN, "metadata", f"there was no {METADATA}; a rollback removes the one the install "
                                "writes"))

        # The production logs, in full (private).
        journal = rec / f"journal-since-{JOURNAL_SINCE}-{stamp}.txt"
        fd = os.open(journal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            try:
                p = subprocess.run(["journalctl", "--user", "-u", UNIT_NAME, "-u", CONSOLE_UNIT, "--since",
                                    JOURNAL_SINCE, "--no-pager", "-o", "short-iso"], stdout=out,
                                   stderr=subprocess.PIPE, text=True, timeout=900, stdin=subprocess.DEVNULL)
                rc, err = p.returncode, p.stderr
            except (OSError, subprocess.TimeoutExpired) as exc:
                rc, err = 1, str(exc)
        lines = [ln for ln in journal.read_text(errors="replace").splitlines() if ln.strip()
                 and not ln.startswith("-- No entries --")]
        details.update(journal=str(journal), journal_lines=len(lines))
        checks.append(Check(PASS if rc == 0 and lines else FAIL, "journal",
                            f"{short(journal, paths.home)}: {len(lines)} lines" if rc == 0 and lines else
                            f"journalctl exit {rc}, {len(lines)} lines: {err.strip()[:120]}"))

        show(checks)
        failed = [c for c in checks if c.status == FAIL]
        records.append("preserve", FAIL if failed else PASS, None if failed else "preserved", details)
        if failed:
            print(f"\nFAIL: {', '.join(c.name for c in failed)}. Everything above was kept; production was not "
                  "changed. Do not go on: fix or send this output.")
            return 1
        print(f"\nPASS. Production was not changed. Next: {NEXT['preserved']}")
        return 0


def new_stamp(paths: Paths) -> str:
    """A UTC stamp no record or backup name uses yet (records are never overwritten)."""
    base = _now().strftime("%Y%m%dT%H%M%SZ")
    taken: List[str] = []
    for d in (paths.records, paths.box2 / ".backup"):
        if d.is_dir():
            taken += [p.name for p in d.iterdir()]
    stamp, n = base, 1
    while any(stamp in name for name in taken):
        n += 1
        stamp = f"{base}-{n}"
    return stamp


def write_private(path: Path, data) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb" if isinstance(data, bytes) else "w") as f:
        f.write(data)


# ------------------------------------------------------------------------------------------ CP4 stage
def cmd_stage(paths: Paths, args) -> int:
    guard("stage")
    with Lock(paths):
        records = Records(paths)
        state = records.state()
        if state not in ("preserved", "staged"):
            raise Refused(f"stage runs after a passing preserve (CP3); the records say '{state}'")
        if owner_hashes(paths) != (records.last("preserve") or {}).get("owner_files"):
            raise Refused("config.json, ticker.json or jokes.json changed since preserve: run preserve again, so "
                          "the archive holds the current settings")
        c = check_hotfix(paths)
        if c.status != PASS:
            raise Refused(c.detail)
        stamp = new_stamp(paths)
        log = paths.records / f"stage-{stamp}.log"
        script = paths.hotfix / "tools" / "deploy" / "owner_stage_and_collect.py"
        rc, out = run_logged([sys.executable, str(script)], log, cwd=paths.home, env=dict(os.environ),
                             timeout=3600)
        no_fail = "No FAIL." in out
        has_fail = re.search(r"^FAIL", out, re.M) is not None
        folders = sorted(set(re.findall(r"(box2-(?:stage-evidence|staging)-\d{8}T\d{6}Z)", out)))
        ok = rc == 0 and no_fail and not has_fail
        checks = [Check(PASS if ok else FAIL, "stage",
                        f"owner_stage_and_collect.py exit {rc}; "
                        + ("'No FAIL.' printed" if no_fail else "'No FAIL.' NOT printed")
                        + ("; a FAIL line was printed" if has_fail else "") + f"; log {short(log, paths.home)}")]
        which, _ = production_matches(paths)
        checks.append(Check(PASS if which == BEFORE.label else FAIL, "production unchanged",
                            f"still {BEFORE.label} (all {BEFORE.count} files)" if which == BEFORE.label else "production changed during "
                            "staging"))
        show(checks)
        failed = any(x.status == FAIL for x in checks)
        records.append("stage", FAIL if failed else PASS, None if failed else "staged",
                       {"exit": rc, "log": str(log), "folders": folders})
        if failed:
            print("\nFAIL. Production was not changed. Do not install. Send the redacted .tar.gz it names and "
                  f"{short(log, paths.home)}.")
            return 1
        print(f"\nPASS. Keep the private folders it names: {', '.join(folders) or '(see the log)'}.\n"
              f"Next: {NEXT['staged']}")
        return 0


# ------------------------------------------------------------------------------------------ restore
class Source:
    """A verified place to restore the starting revision's program files (ab97b31, or c74ccbb for p1r) and the
    metadata from."""

    def __init__(self, label: str, files: Dict[str, Tuple[bytes, int, float]],
                 stage_director: Dict[str, Tuple[bytes, int, float]], metadata: Optional[bytes]):
        self.label, self.files, self.stage_director, self.metadata = label, files, stage_director, metadata


def archive_source(paths: Paths, preserve: Dict[str, Any]) -> Source:
    if not preserve.get("archive"):
        raise Failed("no passing preserve (CP3) is recorded")
    archive = Path(preserve["archive"])
    if not archive.is_file():
        raise Failed(f"archive {archive} is missing")
    if sha256_file(archive) != preserve.get("archive_sha256"):
        raise Failed("the archive's SHA-256 is not the one recorded at preserve")
    files: Dict[str, Tuple[bytes, int, float]] = {}
    sd: Dict[str, Tuple[bytes, int, float]] = {}
    meta = None
    wanted = {f"box2-stream/{f}": f for f in RUNTIME_FILES + REFERENCE_FILES}
    with tarfile.open(archive, "r:gz") as tar:
        for m in tar:
            if not m.isfile():
                continue
            f = tar.extractfile(m)
            data = f.read() if f else None
            if data is None:
                raise Failed(f"cannot read {m.name}")
            item = (data, m.mode & 0o7777, float(m.mtime))
            if m.name in wanted:
                files[wanted[m.name]] = item
            elif m.name.startswith("box2-stream/stage_director/"):
                sd[m.name[len("box2-stream/"):]] = item
            elif m.name == f".config/systemd/user/{UNIT_NAME}":
                files[UNIT_REL] = item
            elif m.name == f"box2-stream/{METADATA}":
                meta = data
    return verified_source(paths, "the preserve archive", files, sd, meta, preserve)


def backup_source(paths: Paths, backup: Optional[Path], preserve: Dict[str, Any]) -> Source:
    if backup is None:
        raise Failed("no installer backup folder is recorded")
    b = backup
    if not b.is_dir():
        raise Failed(f"installer backup {b} is missing")

    def item(p: Path) -> Tuple[bytes, int, float]:
        st = p.stat()
        return p.read_bytes(), st.st_mode & 0o7777, st.st_mtime

    files = {f: item(b / f) for f in RUNTIME_FILES if (b / f).is_file()}
    if (b / UNIT_NAME).is_file():
        files[UNIT_REL] = item(b / UNIT_NAME)
    sd = {str(p.relative_to(b)): item(p) for p in (b / "stage_director").rglob("*")
          if p.is_file() and "__pycache__" not in p.parts} if (b / "stage_director").is_dir() else {}
    meta = None
    if preserve.get("metadata_copy"):
        mp = Path(preserve["metadata_copy"])
        meta = mp.read_bytes() if mp.is_file() else None
    return verified_source(paths, "the installer's backup", files, sd, meta, preserve)


def verified_source(paths: Paths, label: str, files, sd, meta, preserve) -> Source:
    problems = []
    for rel, digest in load_manifest(paths, BEFORE):
        data = sd.get(rel, (None,))[0] if rel.startswith("stage_director/") else files.get(rel, (None,))[0]
        if data is None:
            problems.append(f"{rel}: missing")
        elif sha256_bytes(data) != digest:
            problems.append(f"{rel}: differs")
    if "box2_showstart.py" in files and not before_has_showstart():
        problems.append("box2_showstart.py: present (it did not exist in ab97b31)")
    want_meta = preserve.get("metadata_sha256")
    if want_meta and (meta is None or sha256_bytes(meta) != want_meta):
        problems.append(f"{METADATA}: missing or not the copy recorded at preserve")
    if problems:
        raise Failed(f"{label} does not hold the verified {BEFORE.label} files: " + "; ".join(problems[:6]))
    return Source(label, files, sd, meta if want_meta else None)


def place(target: Path, data: bytes, mode: int, mtime: float) -> None:
    """Atomic per file: a temporary file beside the target, then rename over it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.p1-restore")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode or 0o644)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode or 0o644)
    os.utime(tmp, (mtime, mtime))
    os.replace(tmp, target)


def restore(paths: Paths, src: Source, keep: Path) -> List[str]:
    """Put back everything the installer can write, from a verified source. Keeps what it replaces in `keep`.
    Owner files, state, recordings and the cameras are never touched. Returns what it did."""
    done: List[str] = []
    keep.mkdir(parents=True, exist_ok=False)
    os.chmod(keep, 0o700)

    def keep_copy(p: Path, rel: str) -> None:
        if p.is_file():
            dst = keep / rel.replace("../", "")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)

    for rel in RUNTIME_FILES + REFERENCE_FILES + (UNIT_REL,):
        target = production_path(paths, rel)
        keep_copy(target, rel)
        if rel in src.files:
            data, mode, mtime = src.files[rel]
            place(target, data, mode, mtime)
            done.append(f"restored {rel}")
        elif rel in REFERENCE_FILES:
            continue  # not in the installer's backup; identical in both revisions
        elif target.exists():
            target.unlink()
            done.append(f"removed {rel} (added by the install; copy kept)")
    # stage_director: build the old one beside it, then swap the folders.
    new = paths.box2 / "stage_director.p1-restore"
    if new.exists():
        shutil.rmtree(new)
    for rel, (data, mode, mtime) in sorted(src.stage_director.items()):
        p = paths.box2 / rel.replace("stage_director/", "stage_director.p1-restore/", 1)
        p.parent.mkdir(parents=True, exist_ok=True)
        place(p, data, mode, mtime)
    current = paths.box2 / "stage_director"
    if current.exists():
        os.rename(current, keep / "stage_director")
    os.rename(new, current)
    leftover = paths.box2 / "stage_director.new"  # an installer stopped half-way leaves this
    if leftover.exists():
        os.rename(leftover, keep / "stage_director.new")
        done.append("moved aside stage_director.new (left by the installer)")
    done.append(f"restored stage_director ({len(src.stage_director)} files)")
    meta = paths.box2 / METADATA
    keep_copy(meta, METADATA)
    if src.metadata is not None:
        place(meta, src.metadata, 0o644, time.time())
        done.append(f"restored {METADATA}")
    elif meta.exists():
        meta.unlink()
        done.append(f"removed {METADATA} (there was none before; copy kept)")
    return done


def verify_restored(paths: Paths, src: Source) -> List[str]:
    problems = verify_files(load_manifest(paths, BEFORE), lambda rel: production_path(paths, rel))
    if (paths.box2 / "box2_showstart.py").exists() and not before_has_showstart():
        problems.append("box2_showstart.py: still present")
    meta = paths.box2 / METADATA
    if src.metadata is not None:
        if not meta.is_file() or meta.read_bytes() != src.metadata:
            problems.append(f"{METADATA}: not the pre-install copy")
    elif meta.exists():
        problems.append(f"{METADATA}: present, but there was none before")
    return problems


def recorded_backup(records: Records) -> Optional[Path]:
    for rec in reversed(records.load()):
        if rec.get("command") == "install" and rec.get("backup"):
            return Path(rec["backup"])
    return None


def restore_verified(paths: Paths, records: Records, why: str,
                     backup: Optional[Path]) -> Tuple[bool, List[str], str]:
    """Restore from the preserve archive, else from the installer's backup; each is verified before it is used,
    and nothing is touched unless one verifies."""
    preserve = records.last("preserve") or {}
    sources: List[Source] = []
    errors: List[str] = []
    for make in (lambda: archive_source(paths, preserve), lambda: backup_source(paths, backup, preserve)):
        try:
            sources.append(make())
            break
        except (Failed, OSError, tarfile.TarError, KeyError) as exc:
            errors.append(str(exc))
    if not sources:
        return False, errors, "no verified source: nothing was touched"
    src = sources[0]
    keep = paths.box2 / ".backup" / f"{new_stamp(paths)}-p1-{why}-replaced"
    done = restore(paths, src, keep)
    problems = verify_restored(paths, src)
    return (not problems), errors + done + problems, (f"from {src.label}; replaced files kept in "
                                                      f"{short(keep, paths.home)}")


# ------------------------------------------------------------------------------------------ CP5 install
def owner_hashes(paths: Paths) -> Dict[str, Optional[str]]:
    return {f: (sha256_file(paths.box2 / f) if (paths.box2 / f).is_file() else None) for f in OWNER_FILES}


def verify_backup(paths: Paths, backup: Path) -> List[str]:
    def locate(rel: str) -> Path:
        return backup / UNIT_NAME if rel == UNIT_REL else backup / rel
    problems = verify_files(load_manifest(paths, BEFORE), locate)
    if not (backup / "ROLLBACK.sh").is_file():
        problems.append("ROLLBACK.sh: missing")
    return problems


def cmd_install(paths: Paths, args) -> int:
    guard("install")
    with Lock(paths):
        records = Records(paths)
        state = records.state()
        if state != "staged":
            raise Refused(f"install runs after a passing stage (CP4); the records say '{state}'")
        preserve = records.last("preserve")
        c = check_hotfix(paths)
        if c.status != PASS:
            raise Refused(c.detail)
        which, problems = production_matches(paths)
        if which != BEFORE.label:
            raise Refused(f"production is not {BEFORE.label}: " + "; ".join(problems[BEFORE.label][:6]))
        try:
            archive_source(paths, preserve or {})
        except (Failed, OSError, tarfile.TarError) as exc:
            raise Refused(f"the preserve archive cannot be used to undo the install ({exc}): run preserve again")
        before_owner = owner_hashes(paths)
        if before_owner != (preserve or {}).get("owner_files"):
            raise Refused("config.json, ticker.json or jokes.json changed since preserve: run preserve again, so "
                          "the archive holds the current settings")
        st, age, _ = read_status(paths)
        if not (is_active(UNIT_NAME) and st.get("state") == "live" and age is not None and age <= STATUS_FRESH_S):
            raise Refused("the broadcast is not live and healthy now: the install starts only from a live broadcast")
        pid_before = main_pid()

        stamp = new_stamp(paths)
        log = paths.records / f"install-{stamp}.log"
        env = dict(os.environ)
        env.setdefault("USER", pwd.getpwuid(os.getuid()).pw_name)
        print(f"Running the {AFTER.label} installer WITHOUT --restart (the broadcast keeps running the old code):")
        records.append("install", "STARTED", None, {"log": str(log)})
        rc, out = run_logged(["bash", str(paths.hotfix / "tools" / "jetson" / "install_service.sh")], log,
                             cwd=paths.hotfix, env=env, timeout=1800)

        checks: List[Check] = [Check(PASS if rc == 0 else FAIL, "installer exit", f"{rc} (log {short(log, paths.home)})")]
        backup_m = re.findall(r"^  backup: (\S+)$", out, re.M)
        rollback_m = re.findall(r"^Roll back the program files with: bash (\S+)/ROLLBACK\.sh$", out, re.M)
        backup = Path(backup_m[-1]) if backup_m else None
        ok_b = (backup is not None and len(backup_m) == 1 and rollback_m == [str(backup)] and backup.is_dir()
                and backup.resolve().parent == (paths.box2 / ".backup").resolve())
        checks.append(Check(PASS if ok_b else FAIL, "backup named",
                            f"{short(backup, paths.home)}" if ok_b else "the installer did not name one backup folder "
                            "and its ROLLBACK.sh"))
        pf_pass = re.search(r"^preflight: PASS", out, re.M) is not None
        pf_problem = "preflight reported problems" in out or re.search(r"^preflight: FAIL", out, re.M) is not None
        checks.append(Check(PASS if pf_pass and not pf_problem else FAIL, "installer preflight",
                            "'preflight: PASS'" if pf_pass and not pf_problem else
                            "the installer's preflight did not pass (the installer itself does not stop on this)"))
        checks.append(Check(PASS if "The running stream was NOT restarted." in out else FAIL, "no restart",
                            "the installer did not restart the broadcast" if "NOT restarted" in out else
                            "the installer did not confirm it left the broadcast running"))
        if rc == 0:
            problems_after = verify_files(load_manifest(paths, AFTER), lambda rel: production_path(paths, rel))
            checks.append(Check(PASS if not problems_after else FAIL, "files",
                                f"all {AFTER.count} files match {AFTER.label}, the unit included" if not problems_after else
                                f"{len(problems_after)} differ: " + "; ".join(problems_after[:6])))
            rev = installed_from(paths)
            checks.append(Check(PASS if rev == HOTFIX_COMMIT else FAIL, "metadata",
                                f"{METADATA} names {rev}" if rev else f"{METADATA} missing"))
            ok_pf, why = preflight(paths.box2 / "box2_stream.py", paths)
            checks.append(Check(PASS if ok_pf else FAIL, "preflight", f"installed code, production settings: {why}"))
            if ok_b:
                bp = verify_backup(paths, backup)
                checks.append(Check(PASS if not bp else FAIL, "backup verified",
                                    f"holds all {BEFORE.count} {BEFORE.label} files and ROLLBACK.sh" if not bp else
                                    "; ".join(bp[:6])))
        owner_after = owner_hashes(paths)
        checks.append(Check(PASS if owner_after == before_owner else FAIL, "owner files",
                            "config.json, ticker.json, jokes.json byte-identical" if owner_after == before_owner else
                            "an owner file changed during the install"))
        pid_after = main_pid()
        checks.append(Check(PASS if pid_after and pid_after == pid_before else FAIL, "broadcast",
                            "still the same running process (not restarted)" if pid_after == pid_before else
                            f"the service process changed ({pid_before} -> {pid_after})"))
        print()
        show(checks)
        failed = [x for x in checks if x.status == FAIL]
        details = {"log": str(log), "exit": rc, "backup": str(backup) if backup else None,
                   "checks": {x.name: x.status for x in checks}}
        if not failed:
            records.append("install", PASS, "installed", details)
            print(f"\nPASS. The files are installed; the broadcast still runs the earlier code.\nNext, now: "
                  f"{NEXT['installed']}")
            return 0
        meta_now = (paths.box2 / METADATA).read_bytes() if (paths.box2 / METADATA).is_file() else None
        untouched = (production_matches(paths)[0] == BEFORE.label and
                     (sha256_bytes(meta_now) if meta_now is not None else None) == (preserve or {}).get("metadata_sha256"))
        if untouched:
            records.append("install", FAIL, "staged", {**details, "undone": "nothing to undo"})
            print(f"\nFAIL: {', '.join(x.name for x in failed)}. The installer changed no program file: production "
                  f"is still {BEFORE.label} (all {BEFORE.count} files and {METADATA} verified). Send this output and the log.")
            return 1
        print(f"\nFAIL: {', '.join(x.name for x in failed)}. Undoing the install now (no restart is needed: the "
              "running broadcast never loaded the new files)...")
        ok, lines, how = restore_verified(paths, records, "install-undo", backup if ok_b else None)
        for ln in lines:
            print(f"    {ln}")
        if ok:
            records.append("install", FAIL, "staged", {**details, "undone": how})
            print(f"\nUNDONE {how}. Production is {BEFORE.label} again (all {BEFORE.count} files and {METADATA} verified). "
                  "Send this output and the log; do not try again until it is understood.")
        else:
            records.append("install", FAIL, "inconsistent", {**details, "undo_problems": lines[:20]})
            print(f"\nTHE UNDO DID NOT VERIFY ({how}). {NEXT['inconsistent']}")
        return 1


# ------------------------------------------------------------------------------------------ CP6 restart
def wait_live(paths: Paths, old_pid: Optional[int], t0: float, hotfix: bool, hold_s: float,
              timeout_s: float) -> Tuple[bool, str, Dict[str, Any]]:
    """Poll until the restarted service is live on the expected code for hold_s (and, on the hotfix, at real
    time). Returns (ok, why, last status)."""
    deadline = _monotonic() + timeout_s
    live_since: Optional[float] = None
    why = "no status yet"
    st: Dict[str, Any] = {}
    while _monotonic() < deadline:
        _sleep(5.0)
        active = is_active(UNIT_NAME)
        pid = main_pid()
        st, age, mtime = read_status(paths)
        fresh = mtime is not None and mtime > t0 and age is not None and age <= STATUS_FRESH_S
        code_ok = new_code_running(st) if hotfix else earlier_code_running(st)
        if not active:
            why, live_since = "service not active", None
            continue
        if not pid or pid == old_pid:
            why, live_since = "the old process is still running", None
            continue
        if not fresh:
            why, live_since = "status.json not written by the new process", None
            continue
        if not code_ok:
            why = (f"the new process does not report the {TARGET.marker} (not {TARGET.title})" if hotfix else
                   f"the new process reports the {TARGET.marker} (still {TARGET.title})")
            live_since = None
            continue
        if st.get("state") != "live":
            why, live_since = f"state {st.get('state')}", None
            continue
        live_since = live_since if live_since is not None else _monotonic()
        held = _monotonic() - live_since
        if held < hold_s:
            why = f"live for {held:.0f} s"
            continue
        if not hotfix:
            return True, f"live for {held:.0f} s on the earlier code", st
        if not TARGET.reports_speed:
            return True, (f"live for {held:.0f} s on {TARGET.title} (this code does not report its speed; the "
                          f"checks in {TARGET.runbook} CP7 cover it)"), st
        speed = st.get("speed_60s")
        if isinstance(speed, (int, float)) and SPEED_RANGE[0] <= speed <= SPEED_RANGE[1]:
            return True, f"live for {held:.0f} s; speed over the last 60 s {speed:.3f}", st
        why = f"speed over the last 60 s is {speed!r}, not {SPEED_RANGE[0]}-{SPEED_RANGE[1]}"
    return False, why, st


def cmd_restart(paths: Paths, args) -> int:
    guard("restart")
    with Lock(paths):
        records = Records(paths)
        state = records.state()
        if state not in ("installed", "restart_failed"):
            raise Refused(f"restart runs after a passing install (CP5); the records say '{state}'")
        problems = verify_files(load_manifest(paths, AFTER), lambda rel: production_path(paths, rel))
        if problems or installed_from(paths) != HOTFIX_COMMIT:
            raise Refused(f"the installed files no longer match {AFTER.label}: " + "; ".join(problems[:6] or [METADATA]))
        console = is_active(CONSOLE_UNIT)
        old_pid = main_pid()
        checks: List[Check] = []
        t0 = time.time()
        for label, a in (("daemon-reload", ("daemon-reload",)), ("restart", ("restart", UNIT_NAME))):
            rc, out, err = systemctl(*a, timeout=120)
            checks.append(Check(PASS if rc == 0 else FAIL, label, f"exit {rc} {err.strip()[:100]}".strip()))
            if rc != 0:
                break
        if all(c.status == PASS for c in checks):
            print("Restarted; waiting for the broadcast to be live on the hotfix at real time (up to 5 minutes)...")
            ok, why, st = wait_live(paths, old_pid, t0, hotfix=True, hold_s=LIVE_HOLD_S, timeout_s=RESTART_TIMEOUT_S)
            checks.append(Check(PASS if ok else FAIL, "broadcast", why))
            if ok:
                fc, ah = st.get("frame_clock") or {}, st.get("audio_health") or {}
                checks.append(Check(INFO, "counters", f"frames rendered {fc.get('rendered')}, repeated "
                                    f"{fc.get('repeated')}, resets {fc.get('resets')}; mic discards "
                                    f"{ah.get('mic_chunks_dropped')}, underruns {ah.get('mic_underruns')}"))
        if console and all(c.status != FAIL for c in checks):
            rc, _, err = systemctl("restart", CONSOLE_UNIT, timeout=120)
            _sleep(5.0)
            ok = rc == 0 and is_active(CONSOLE_UNIT)
            checks.append(Check(PASS if ok else FAIL, "console", "restarted on the same version, active" if ok else
                                f"restart exit {rc}, not active: {err.strip()[:80]}"))
        else:
            checks.append(Check(INFO, "console", "was not active: left alone" if not console else "not restarted"))
        show(checks)
        failed = [c for c in checks if c.status == FAIL]
        records.append("restart", FAIL if failed else PASS, "restart_failed" if failed else "restarted",
                       {"console_was_active": console, "checks": {c.name: c.status for c in checks}})
        if failed:
            print(f"\nFAIL: {', '.join(c.name for c in failed)}. The hotfix is installed and may be running but did "
                  f"not verify. Watch the channel. Before {hm(LATEST_START['rollback'])}:\n"
                  f"    {tool_cmd('rollback')}\n"
                  "After that time, leave it until 2:30 AM and send this output.")
            return 1
        print(f"\nPASS. The broadcast runs {AFTER.label}. Next: {NEXT['restarted']}")
        return 0


# ------------------------------------------------------------------------------------------ R rollback
def standby_advice(paths: Paths) -> str:
    state = read_json_object(paths.box2 / "state.json") or {}
    view = state.get("view")
    if state.get("private_rehearsal") or view == "private":
        return ("state.json holds a PRIVATE view: the room stays off air. Do NOT run `box2-stream auto` unless you "
                "mean to end privacy.")
    if view in ("standby", "privacy", "brb"):
        return ("state.json holds a standby written by the Issue #14 code, which the earlier code treats as holding: "
                "to let the 9 PM show start on schedule, run `box2-stream auto` yourself before 8:30 PM.")
    return f"state.json view is {view!r}: no action needed for the schedule."


def stacked_on_this_track(paths: Paths) -> None:
    """Refuse to undo a track while another one is installed on top of it (the P1 revision starts from the
    show-start fix): undo the top one first, so each rollback restores the revision it verified."""
    for t in TARGETS.values():
        if t is TARGET or t.before is None or t.before.label != TARGET.after.label:
            continue
        st = "new"
        try:
            for line in (paths.home / t.records_dir / "checkpoints.jsonl").read_text().splitlines():
                if line.strip():
                    st = json.loads(line).get("state") or st
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):
            st = "inconsistent"           # unreadable records: fail closed
        if st in ("staged", "installed", "restarted", "restart_failed", "inconsistent"):
            raise Refused(f"{t.title} is {st} on top of {TARGET.title} (~/{t.records_dir}): roll it back first with "
                          f"`p1_install.py rollback --target {t.name}`")


def cmd_rollback(paths: Paths, args) -> int:
    guard("rollback")
    with Lock(paths):
        records = Records(paths)
        state = records.state()
        if state not in ("installed", "restarted", "restart_failed", "inconsistent"):
            raise Refused(f"nothing to roll back: the records say '{state}'")
        stacked_on_this_track(paths)
        st, _, _ = read_status(paths)
        hotfix_running = isinstance(st.get("frame_clock"), dict) or state in ("restarted", "restart_failed")
        console = is_active(CONSOLE_UNIT)
        records.append("rollback", "STARTED", None, {"hotfix_running": hotfix_running})
        ok, lines, how = restore_verified(paths, records, "rollback", recorded_backup(records))
        for ln in lines:
            print(f"    {ln}")
        checks = [Check(PASS if ok else FAIL, "files", (f"{BEFORE.label} restored and verified: all {BEFORE.count} files, "
                                                        + ("box2_showstart.py kept" if before_has_showstart() else
                                                           "box2_showstart.py removed")
                                                        + f", {METADATA} restored; {how}")
                        if ok else f"did not verify; {how}")]
        if not ok:
            show(checks)
            records.append("rollback", FAIL, "inconsistent" if "nothing was touched" not in how else None,
                           {"problems": lines[:20]})
            print(f"\nFAIL. Nothing was restarted. {NEXT['inconsistent'] if 'nothing was touched' not in how else 'Production was not touched. Send this output.'}")
            return 1
        rc, _, err = systemctl("daemon-reload", timeout=120)
        checks.append(Check(PASS if rc == 0 else FAIL, "daemon-reload", f"exit {rc} {err.strip()[:80]}".strip()))
        if hotfix_running and rc == 0:
            old_pid, t0 = main_pid(), time.time()
            rc, _, err = systemctl("restart", UNIT_NAME, timeout=120)
            checks.append(Check(PASS if rc == 0 else FAIL, "restart", f"exit {rc} {err.strip()[:80]}".strip()))
            if rc == 0:
                ok_live, why, _ = wait_live(paths, old_pid, t0, hotfix=False, hold_s=ROLLBACK_LIVE_HOLD_S,
                                            timeout_s=RESTART_TIMEOUT_S)
                checks.append(Check(PASS if ok_live else FAIL, "broadcast", why))
            if console:
                rc, _, err = systemctl("restart", CONSOLE_UNIT, timeout=120)
                checks.append(Check(PASS if rc == 0 else FAIL, "console", f"restart exit {rc}"))
        elif not hotfix_running:
            checks.append(Check(INFO, "restart", "not needed: the broadcast never ran the hotfix"))
        checks.append(Check(INFO, "schedule", standby_advice(paths)))
        _, _, minute = window_state(None)
        checks.append(Check(PASS if WINDOW_END <= minute < WINDOW_START else FAIL, "finished",
                            f"at {hm(minute)} New York"))
        show(checks)
        failed = [c for c in checks if c.status == FAIL]
        records.append("rollback", FAIL if failed else PASS, "rolled_back", {"checks": {c.name: c.status
                                                                                       for c in checks}})
        if failed:
            print(f"\nFAIL: {', '.join(c.name for c in failed)}. The {BEFORE.label} files are back and verified. Send "
                  "this output.")
            return 1
        print(f"\nPASS. Production is {BEFORE.label} again, with its metadata. Check with:\n"
              "    python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status")
        return 0


def cmd_checkpoints(paths: Paths, args) -> int:
    records = Records(paths)
    recs = records.load()
    if not recs:
        print("No checkpoints recorded yet.")
    for r in recs:
        print(f"{r.get('new_york') or r.get('utc')}  {r.get('command'):<13} {r.get('result'):<8} "
              f"state {r.get('state') or '(unchanged)'}")
    state = records.state()
    print(f"\nState: {state}. Next: {NEXT.get(state, '?')}")
    return 0


COMMANDS = {"diagnose": cmd_diagnose, "fetch-hotfix": cmd_fetch_hotfix, "preserve": cmd_preserve,
            "stage": cmd_stage, "install": cmd_install, "restart": cmd_restart, "rollback": cmd_rollback,
            "checkpoints": cmd_checkpoints}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="P1 install day: guarded, fail-closed checkpoints (see the module doc)")
    ap.add_argument("command", choices=tuple(COMMANDS))
    ap.add_argument("--target", choices=tuple(TARGETS), default="p1",
                    help="the install track: p1 (5e74895, the default) or show-start (c74ccbb, Issue #14 alone)")
    ap.add_argument("--json", action="store_true", help="diagnose: print the checks as JSON")
    ap.add_argument("--presets-screenshot", action="store_true",
                    help="preserve: the camera-probe record is missing and you took the Reolink preset screenshot")
    args = ap.parse_args(argv)
    if args.target != TARGET.name:      # the default track keeps its pinned facts exactly as loaded
        select_target(args.target)
    paths = Paths.from_env()
    try:
        return COMMANDS[args.command](paths, args)
    except Refused as exc:
        print(f"REFUSED: {exc}\nNothing was changed.")
        return 2
    except Failed as exc:
        print(f"FAIL: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
