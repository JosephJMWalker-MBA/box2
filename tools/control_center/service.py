"""Keeping the Control Center running: systemd readiness and watchdog, and ``doctor`` (read-only checks).

**Watchdog.** Under systemd (``Type=notify``, ``WatchdogSec=60``) the Control Center tells systemd when it is
ready and then, every 20 seconds, only if its own health page answers on 127.0.0.1 within 5 seconds. If the
server hangs, the messages stop and systemd restarts it. Started by hand (no ``NOTIFY_SOCKET``), all of this
does nothing. Only the Control Center's own unit is affected; the broadcast service is never touched.

**doctor.** ``python3 -m tools.control_center doctor`` checks, without changing anything: the installed
broadcast folder, the password, the checkout's file manifest, the user service (installed, enabled, running,
the same unit as the checkout's), lingering (so it runs while nobody is logged in), and whether it answers.
Each problem comes with the command that fixes it.
"""
from __future__ import annotations

import hashlib
import os
import socket
import ssl
import subprocess
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence

UNIT = "box2-control-center.service"
UNIT_SOURCE = Path(__file__).resolve().parent / "systemd" / UNIT
PING_EVERY_S = 20.0


# ------------------------------------------------------------------------------------------------ sd_notify
def notify(message: str, env: Optional[dict] = None) -> bool:
    """Sends one sd_notify message; False (and nothing else) when not run by systemd."""
    addr = (env if env is not None else os.environ).get("NOTIFY_SOCKET", "")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(message.encode())
        return True
    except OSError:
        return False


def healthy(port: int, timeout: float = 5.0, tls: bool = False) -> bool:
    """Whether this computer's own Control Center answers its liveness page (no sign-in, no data)."""
    scheme = "https" if tls else "http"
    handlers: list = [urllib.request.ProxyHandler({})]
    if tls:     # its own certificate, on 127.0.0.1: only liveness is checked, nothing secret is sent
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    try:
        opener = urllib.request.build_opener(*handlers)
        with opener.open(urllib.request.Request(f"{scheme}://127.0.0.1:{port}/healthz",
                                                headers={"Host": "localhost"}), timeout=timeout) as r:
            return r.status == 200 and r.read(16) == b"ok"
    except Exception:
        return False


class Watchdog:
    def __init__(self, port: int, env: Optional[dict] = None, check: Optional[Callable[[], bool]] = None,
                 every_s: float = PING_EVERY_S):
        self.env = env if env is not None else dict(os.environ)
        self.check = check or (lambda: healthy(port))
        self.every_s = every_s
        self._stop = threading.Event()
        self.pings = 0
        self.missed = 0

    def ready(self, status: str) -> None:
        notify(f"READY=1\nSTATUS={status}", self.env)

    def tick(self) -> bool:
        if self.check():
            if notify("WATCHDOG=1", self.env):
                self.pings += 1
            return True
        self.missed += 1
        notify(f"STATUS=health check failed {self.missed} time(s)", self.env)
        return False

    def start(self) -> None:
        if not self.env.get("WATCHDOG_USEC") and not self.env.get("NOTIFY_SOCKET"):
            return

        def loop() -> None:
            while not self._stop.wait(self.every_s):
                self.tick()
        threading.Thread(target=loop, name="cc-watchdog", daemon=True).start()

    def stop(self) -> None:
        notify("STOPPING=1", self.env)
        self._stop.set()


# ------------------------------------------------------------------------------------------------ doctor
@dataclass
class Check:
    name: str
    ok: Optional[bool]          # None: could not tell
    detail: str
    fix: str = ""


def _run(argv: Sequence[str], timeout: float = 5.0) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def doctor(*, code: Path, password_ok: bool, port: int, home: Path,
           run: Callable[[Sequence[str]], subprocess.CompletedProcess] = _run,
           answers: Callable[[int], bool] = healthy, load_error: str = "") -> List[Check]:
    checks: List[Check] = []
    checks.append(Check("Installed broadcast folder", not load_error,
                        load_error or f"{code} loads", "" if not load_error else
                        "Point --code (and the service's ExecStart) at the installed folder, usually ~/box2-stream."))
    checks.append(Check("Owner password", password_ok, "set" if password_ok else "not set",
                        "" if password_ok else "box2-stream console-password"))
    manifest = Path(__file__).resolve().parent / "MANIFEST.sha256"
    bad = []
    try:
        for line in manifest.read_text().splitlines():
            digest, _, name = line.partition("  ")
            p = manifest.parent / name
            if not p.is_file() or _sha(p) != digest:
                bad.append(name)
        checks.append(Check("Control Center files", not bad, "all match MANIFEST.sha256" if not bad else
                            f"changed or missing: {', '.join(bad[:5])}",
                            "" if not bad else "git -C ~/box2-programming-src status (then pull or restore)"))
    except OSError:
        checks.append(Check("Control Center files", None, "MANIFEST.sha256 not found"))
    unit_file = home / ".config" / "systemd" / "user" / UNIT
    if not unit_file.is_file():
        checks.append(Check("User service", False, "not installed",
                            "python3 -m tools.control_center service-install (prints each step first)"))
    else:
        same = unit_file.read_bytes() == UNIT_SOURCE.read_bytes()
        checks.append(Check("User service file", same, "matches the checkout" if same else
                            "differs from the checkout's version",
                            "" if same else "python3 -m tools.control_center service-install"))
        enabled = run(["systemctl", "--user", "is-enabled", UNIT]).stdout.strip()
        checks.append(Check("Starts with the Jetson", enabled == "enabled", enabled or "unknown",
                            "" if enabled == "enabled" else f"systemctl --user enable {UNIT}"))
        active = run(["systemctl", "--user", "is-active", UNIT]).stdout.strip()
        checks.append(Check("Running", active == "active", active or "unknown",
                            "" if active == "active" else
                            f"systemctl --user restart {UNIT}; then journalctl --user -u {UNIT} -n 30"))
    user = os.environ.get("USER") or home.name
    linger = run(["loginctl", "show-user", user, "--property=Linger"]).stdout.strip()
    if linger:
        on = linger.endswith("=yes")
        checks.append(Check("Runs while nobody is logged in", on, linger,
                            "" if on else f"loginctl enable-linger {user}"))
    else:
        checks.append(Check("Runs while nobody is logged in", None, "could not ask loginctl"))
    up = answers(port)
    checks.append(Check(f"Answers on 127.0.0.1:{port}", up, "yes" if up else "no answer",
                        "" if up else f"systemctl --user status {UNIT}"))
    return checks


def format_checks(checks: Sequence[Check]) -> str:
    lines = []
    for c in checks:
        mark = {True: "PASS", False: "FAIL", None: "UNKNOWN"}[c.ok]
        lines.append(f"{mark:<8}{c.name}: {c.detail}")
        if c.fix and c.ok is not True:
            lines.append(f"        fix: {c.fix}")
    return "\n".join(lines)


def install_steps(home: Path) -> List[List[str]]:
    """The owner-run steps that install or update the Control Center's own user service (nothing else)."""
    dest = home / ".config" / "systemd" / "user"
    return [["mkdir", "-p", str(dest)],
            ["install", "-m", "644", str(UNIT_SOURCE), str(dest / UNIT)],
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", UNIT],
            ["systemctl", "--user", "restart", UNIT]]
