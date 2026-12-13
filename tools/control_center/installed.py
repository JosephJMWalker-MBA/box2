"""The installed Box2 programs the Control Center drives (normally ``~/box2-stream``).

The Control Center never carries its own copy of the broadcast logic. It loads the command layer from the
installed folder, so it always matches the version that is running (``ab97b31`` today, the show-start fix or
the P1 revision later), and it only offers what that version supports:

* **In-process**: ``box2_control`` (modes, sessions, recording, status), ``box2_sessions`` and the Director
  Console (``box2_console``), exactly as the Director Console itself uses them.
* **Commands**: the controls that only exist as ``box2-stream`` commands (music, captions, ticker jokes, theme,
  subject selection, set marker, clips) run as the installed ``box2_stream.py`` with a fixed argument list from
  :mod:`tools.control_center.actions`. No shell, no free-form arguments.

Capabilities are read from the installed files: a control whose command or method is missing is shown as
not available, never faked.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, FrozenSet, List, Optional, Sequence

MODULES = ("box2_authority", "box2_sessions", "box2_control", "box2_capture", "box2_archive", "box2_console")
REQUIRED_FILES = ("box2_stream.py", "box2_control.py", "box2_console.py", "box2_sessions.py", "box2_authority.py")

# A command is offered only when every snippet is in the installed box2_stream.py. Fails closed: a version that
# renamed or removed a command simply shows it as not available.
CLI_CAPS: Dict[str, Sequence[str]] = {
    "music": ("def _handle_music_cli", "sub in ('on', 'play', 'start')", "sub in ('off', 'stop', 'mute')",
              "sub == 'auto'", "sub in ('next', 'skip')", "sub in ('vol', 'volume')"),
    "music-onstage": ("sub in ('undertone', 'bed', 'walkup')", "sub in ('onstage-vol', 'undertone-vol')"),
    "dj-local": ("def _handle_dj_cli", "sub in ('suno', 'spotify', 'house', 'beds')"),
    "captions": ("def _handle_captions_cli", "sub in ('on', 'enable', 'start')", "sub in ('off', 'disable', 'stop')"),
    "jokes": ("def _handle_joke_cli", "sub in ('remove', 'rm', 'del')"),
    "theme": ("def _handle_theme_cli", "def normalize_seasonal_theme"),
    "select": ("command == 'select'", "box2_authority.SELECT_RULES"),
    "nvr-ack": ("command == 'nvr-ack'",),
    "mark-set": ("command == 'mark-set'",),
    "clip": ("command == 'clip'", "def parse_duration_seconds", "'--last-set'"),
    "clips": ("command == 'clips'", "def _handle_clips_list"),
}
# Methods of the installed command layer that newer versions add.
METHOD_CAPS = {"show-start": ("show_preflight", "show_arm")}

_SECRETS = [
    (re.compile(r"rtmps?://\S+", re.I), "rtmp://[redacted]"),
    (re.compile(r"\blive_[A-Za-z0-9_]{6,}"), "[redacted]"),
    (re.compile(r"(?i)\b(token|password|passwd|secret|key|stream_key)(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"),
     r"\1\2[redacted]"),
    (re.compile(r"(?i)(authorization:\s*)\S+(\s+\S+)?"), r"\1[redacted]"),
]


def scrub(text: str) -> str:
    """Removes stream keys, tokens and passwords from text before it is shown or logged."""
    out = str(text or "")
    for pattern, repl in _SECRETS:
        out = pattern.sub(repl, out)
    return out


class InstallError(RuntimeError):
    """The installed Box2 folder is missing, incomplete or shadowed by another copy."""


@dataclass
class CommandResult:
    ok: bool
    code: int
    out: str
    err: str
    seconds: float

    def message(self) -> str:
        text = (self.out or "").strip()
        if not self.ok:
            text = ((self.err or "").strip().splitlines() or [text or f"exit {self.code}"])[-1]
        return text[:1200] or ("Done." if self.ok else f"Failed (exit {self.code}).")


@dataclass
class Installed:
    code: Path                       # the installed program folder (box2_stream.py and friends)
    state: Path                      # where its state lives: $BOX2_HOME, or the program folder
    mods: Dict[str, ModuleType]
    revision: str
    cli_caps: FrozenSet[str]
    method_caps: FrozenSet[str]
    python: str = sys.executable
    env: Dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------------------------------------ modules
    @property
    def control_mod(self) -> ModuleType:
        return self.mods["box2_control"]

    @property
    def console_mod(self) -> ModuleType:
        return self.mods["box2_console"]

    @property
    def sessions_mod(self) -> ModuleType:
        return self.mods["box2_sessions"]

    @property
    def authority_mod(self) -> ModuleType:
        return self.mods["box2_authority"]

    def paths(self) -> Any:
        return self.control_mod.Paths.from_home(self.state)

    def has(self, cap: str) -> bool:
        return cap in self.cli_caps or cap in self.method_caps

    # ------------------------------------------------------------------------------------------ files
    def read_json(self, name: str) -> Dict[str, Any]:
        try:
            data = json.loads((self.state / name).read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def file_age_s(self, name: str, now: Optional[float] = None) -> Optional[float]:
        try:
            return max(0.0, (now if now is not None else time.time()) - (self.state / name).stat().st_mtime)
        except OSError:
            return None

    # ------------------------------------------------------------------------------------------ commands
    def run(self, argv: Sequence[str], timeout: float = 90.0) -> CommandResult:
        """Runs ``box2_stream.py ARGV`` from the installed folder, exactly as the owner would type it."""
        if not argv or not all(isinstance(a, str) and a and "\x00" not in a for a in argv):
            raise ValueError("refused: empty or malformed command")
        cmd = [self.python, str(self.code / "box2_stream.py"), *argv]
        env = dict(os.environ)
        env.update(self.env)
        t0 = time.monotonic()
        try:
            p = subprocess.run(cmd, cwd=str(self.code), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return CommandResult(False, -1, "", f"The command did not finish within {timeout:.0f} s.",
                                 time.monotonic() - t0)
        return CommandResult(p.returncode == 0, p.returncode, scrub(p.stdout)[-8000:], scrub(p.stderr)[-4000:],
                             time.monotonic() - t0)


def detect_cli(stream_py: Path) -> FrozenSet[str]:
    try:
        src = stream_py.read_text(errors="replace")
    except OSError:
        return frozenset()
    return frozenset(cap for cap, needles in CLI_CAPS.items() if all(n in src for n in needles))


def installed_revision(code: Path) -> str:
    """The first line of ``INSTALLED_FROM.txt`` (written by the guarded installer), if there is one."""
    try:
        first = (code / "INSTALLED_FROM.txt").read_text(errors="replace").splitlines()[0]
    except (OSError, IndexError):
        return "not recorded (no INSTALLED_FROM.txt)"
    return scrub(first)[:160]


def load(code: os.PathLike, state: Optional[os.PathLike] = None, env: Optional[Dict[str, str]] = None) -> Installed:
    """Loads the installed command layer from ``code``. Refuses if another copy is already imported."""
    code = Path(code).expanduser().resolve()
    missing = [n for n in REQUIRED_FILES if not (code / n).is_file()]
    if missing:
        raise InstallError(f"{code} is not an installed Box2 folder (missing {', '.join(missing)})")
    for name in MODULES:
        mod = sys.modules.get(name)
        if mod is not None and Path(getattr(mod, "__file__", "") or "").resolve().parent != code:
            raise InstallError(f"another copy of {name} is already loaded ({getattr(mod, '__file__', '?')}); "
                               "run the Control Center in its own process")
    if str(code) not in sys.path:
        sys.path.insert(0, str(code))
    mods: Dict[str, ModuleType] = {}
    for name in MODULES:
        if (code / f"{name}.py").is_file():
            mods[name] = importlib.import_module(name)
    for name, mod in mods.items():
        if Path(mod.__file__).resolve().parent != code:
            raise InstallError(f"{name} was loaded from {mod.__file__}, not from {code}")
    for name in ("box2_control", "box2_console", "box2_sessions", "box2_authority"):
        if name not in mods:
            raise InstallError(f"{name}.py could not be loaded from {code}")
    state_dir = Path(state or (env or {}).get("BOX2_HOME") or os.environ.get("BOX2_HOME") or code).expanduser()
    control = mods["box2_control"].Control
    methods = frozenset(cap for cap, names in METHOD_CAPS.items() if all(hasattr(control, n) for n in names))
    run_env = dict(env or {})
    run_env["BOX2_HOME"] = str(state_dir)      # the commands must use the same state as the pages
    return Installed(code=code, state=state_dir, mods=mods, revision=installed_revision(code),
                     cli_caps=detect_cli(code / "box2_stream.py"), method_caps=methods, env=run_env)


def capability_report(inst: Installed) -> List[Dict[str, Any]]:
    return ([{"name": c, "available": c in inst.cli_caps, "kind": "command"} for c in sorted(CLI_CAPS)]
            + [{"name": c, "available": c in inst.method_caps, "kind": "method"} for c in sorted(METHOD_CAPS)])
