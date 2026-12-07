#!/usr/bin/env python3
"""BOX2 Director Console (milestone M5): authenticated, mobile-friendly local controls.

An independent process (``box2-stream console``): it keeps working when the stream service is
stopped, and every control goes through the same command layer as the CLI (``box2_control.py``),
so it is enforced by the same M2/M5 authority kernel. Standard library only; plain HTML, one CSS file
and one JavaScript file (no inline script, no framework, no build step).

Security (AGENTS.md, Security and privacy):

* one owner password, stored as an scrypt hash in ``console_auth.json`` (mode 600), set on the device
  with ``box2-stream console-password``; the console refuses to start without it;
* server-side sessions in memory: random 256-bit token in an HttpOnly, SameSite=Strict cookie (Secure
  over TLS); 30 minutes idle, 12 hours absolute; changing the password signs every browser out;
* CSRF token on every state-changing request plus an Origin/Referer check; login form protected by a
  double-submit token;
* login rate limiting per address and overall, with lockout;
* Host header allow-list (blocks DNS rebinding); request bodies capped; strict CSP without inline
  script; frame denial; no-store caching; no directory listing (fixed static allow-list);
* binds to 127.0.0.1 by default. Listening on the network needs TLS (``console.tls_cert`` and
  ``console.tls_key``) or an explicit ``console.allow_insecure_lan: true``.

Nothing here is reachable from the internet unless the owner forwards a port; do not do that.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import html
import http.server
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

try:
    import box2_archive
    import box2_audio_diag
    import box2_authority
    import box2_capture
    import box2_control
    import box2_gateway
    import box2_layout_model
    import box2_presentation
    import box2_profiles
    import box2_promo
    import box2_reading
    import box2_sessions
except ImportError:  # pragma: no cover
    from tools.jetson import (box2_archive, box2_audio_diag, box2_authority, box2_capture,  # type: ignore
                              box2_control, box2_gateway, box2_presentation, box2_profiles, box2_promo, box2_reading,
                              box2_sessions)
    from tools.jetson import box2_layout_model  # type: ignore

STATIC_DIR = CODE_DIR / "console"
STATIC_FILES = {"console.css": "text/css; charset=utf-8", "console.js": "text/javascript; charset=utf-8"}
COOKIE = "box2_console"
LOGIN_COOKIE = "box2_login"
MAX_BODY = 32 * 1024
READING_FORM_CHARS = 20_000  # a pasted source text; longer ones through the CLI (box2-stream reading attach)
MIN_PASSWORD = 10
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "media-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; "
                                "base-uri 'none'"),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cache-Control": "no-store",
}
SID_RE = box2_sessions.SESSION_ID_RE


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def window_text(window: Any) -> str:
    """['2026-12-05T21:00-05:00', '2026-12-06T02:00-05:00'] -> 'Sat Dec 5, 9:00 PM to 2:00 AM'."""
    from datetime import datetime
    try:
        a, b = (datetime.fromisoformat(str(x)) for x in window)
        fmt = lambda d: d.strftime("%I:%M %p").lstrip("0")
        return f"{a.strftime('%a %b')} {a.day}, {fmt(a)} to {fmt(b)}"
    except (TypeError, ValueError):
        return str(window or "-")


# --------------------------------------------------------------------------- configuration
@dataclass
class ConsoleSettings:
    bind: str = "127.0.0.1"
    port: int = 8765
    tls_cert: str = ""
    tls_key: str = ""
    allow_insecure_lan: bool = False
    idle_minutes: float = 30.0
    absolute_hours: float = 12.0
    operator: str = "owner"
    allowed_hosts: Tuple[str, ...] = ()
    max_failures_per_address: int = 5
    max_failures_total: int = 20
    lockout_minutes: float = 15.0

    @classmethod
    def from_config(cls, cfg: Dict[str, Any]) -> "ConsoleSettings":
        c = cfg.get("console", {}) if isinstance(cfg.get("console"), dict) else {}
        s = cls()
        s.bind = str(c.get("bind", s.bind))
        s.port = int(c.get("port", s.port))
        s.tls_cert = str(c.get("tls_cert", "") or "")
        s.tls_key = str(c.get("tls_key", "") or "")
        s.allow_insecure_lan = bool(c.get("allow_insecure_lan", False))
        s.idle_minutes = float(c.get("idle_minutes", s.idle_minutes))
        s.absolute_hours = float(c.get("absolute_hours", s.absolute_hours))
        s.operator = re.sub(r"[^A-Za-z0-9_.-]", "", str(c.get("operator", s.operator)))[:40] or "owner"
        s.allowed_hosts = tuple(str(h).lower() for h in c.get("allowed_hosts", []) if str(h).strip())
        return s

    @property
    def tls(self) -> bool:
        return bool(self.tls_cert and self.tls_key)

    def loopback_only(self) -> bool:
        try:
            return ipaddress.ip_address(self.bind).is_loopback
        except ValueError:
            return self.bind == "localhost"

    def startup_problem(self) -> Optional[str]:
        if not self.loopback_only() and not self.tls and not self.allow_insecure_lan:
            return (f"console.bind is {self.bind}, which other devices can reach, but no TLS certificate is set. "
                    "Set console.tls_cert and console.tls_key (see the owner command reference), or set "
                    "console.allow_insecure_lan to true to accept an unencrypted password on your network.")
        if self.tls and not (Path(self.tls_cert).expanduser().is_file() and Path(self.tls_key).expanduser().is_file()):
            return "console.tls_cert or console.tls_key does not point to a readable file."
        return None


# --------------------------------------------------------------------------- password
def _scrypt(password: str, salt: bytes, params: Dict[str, int]) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=params["n"], r=params["r"], p=params["p"],
                          dklen=params["dklen"], maxmem=64 * 1024 * 1024)


def set_password(path: os.PathLike, password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise box2_control.CommandError(f"Use at least {MIN_PASSWORD} characters.")
    salt = secrets.token_bytes(16)
    record = {"version": 1, "scheme": "scrypt", **SCRYPT, "salt": salt.hex(),
              "hash": _scrypt(password, salt, SCRYPT).hex(), "set_epoch": time.time()}
    box2_control.write_json_atomic(path, record, mode=0o600)


class PasswordFile:
    """The owner's password hash; reloaded when the file changes (which signs everyone out)."""

    def __init__(self, path: os.PathLike):
        self.path = Path(path)
        self._sig: Optional[Tuple[float, int]] = None
        self._record: Optional[Dict[str, Any]] = None

    def signature(self) -> Optional[Tuple[float, int]]:
        try:
            st = self.path.stat()
            return (st.st_mtime, st.st_size)
        except OSError:
            return None

    def load(self) -> Optional[Dict[str, Any]]:
        sig = self.signature()
        if sig != self._sig:
            self._sig = sig
            rec = box2_control.read_json(self.path) if sig else {}
            self._record = rec if rec.get("scheme") == "scrypt" and rec.get("hash") and rec.get("salt") else None
        return self._record

    def configured(self) -> bool:
        return self.load() is not None

    def verify(self, password: str) -> bool:
        rec = self.load()
        if rec is None:
            return False
        try:
            params = {k: int(rec[k]) for k in ("n", "r", "p", "dklen")}
            got = _scrypt(password[:1024], bytes.fromhex(rec["salt"]), params)
            return hmac.compare_digest(got, bytes.fromhex(rec["hash"]))
        except (KeyError, ValueError, TypeError):
            return False


# --------------------------------------------------------------------------- sessions and limits
@dataclass
class WebSession:
    operator: str
    csrf: str
    created: float
    last: float
    auth_sig: Any
    flash: List[Tuple[str, str]] = field(default_factory=list)


class SessionManager:
    def __init__(self, idle_s: float, absolute_s: float, clock: Callable[[], float]):
        self.idle_s, self.absolute_s, self.clock = idle_s, absolute_s, clock
        self._sessions: Dict[str, WebSession] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def create(self, operator: str, auth_sig: Any) -> Tuple[str, WebSession]:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        s = WebSession(operator=operator, csrf=secrets.token_urlsafe(24), created=now, last=now, auth_sig=auth_sig)
        with self._lock:
            self._sessions[self._key(token)] = s
        return token, s

    def get(self, token: Optional[str], auth_sig: Any) -> Optional[WebSession]:
        if not token or len(token) > 200:
            return None
        now = self.clock()
        with self._lock:
            k = self._key(token)
            s = self._sessions.get(k)
            if s is None:
                return None
            if s.auth_sig != auth_sig or now - s.last > self.idle_s or now - s.created > self.absolute_s:
                del self._sessions[k]
                return None
            s.last = now
            return s

    def destroy(self, token: Optional[str]) -> None:
        if token:
            with self._lock:
                self._sessions.pop(self._key(token), None)

    def count(self) -> int:
        return len(self._sessions)


class LoginLimiter:
    """Failed logins: at most N per address and M overall in the lockout window."""

    def __init__(self, per_address: int, total: int, window_s: float, clock: Callable[[], float]):
        self.per_address, self.total, self.window_s, self.clock = per_address, total, window_s, clock
        self._fails: Dict[str, deque] = {}
        self._all: deque = deque()
        self._lock = threading.Lock()

    def _prune(self, q: deque, now: float) -> None:
        while q and now - q[0] > self.window_s:
            q.popleft()

    def retry_after(self, address: str) -> int:
        now = self.clock()
        with self._lock:
            q = self._fails.get(address, deque())
            self._prune(q, now)
            self._prune(self._all, now)
            waits = []
            if len(q) >= self.per_address:
                waits.append(self.window_s - (now - q[0]))
            if len(self._all) >= self.total:
                waits.append(self.window_s - (now - self._all[0]))
            return int(max(waits) + 1) if waits else 0

    def failed(self, address: str) -> None:
        now = self.clock()
        with self._lock:
            self._fails.setdefault(address, deque()).append(now)
            self._all.append(now)

    def succeeded(self, address: str) -> None:
        with self._lock:
            self._fails.pop(address, None)


# --------------------------------------------------------------------------- responses
@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "text/html; charset=utf-8"
    headers: List[Tuple[str, str]] = field(default_factory=list)
    file: Optional[Path] = None
    file_range: Optional[Tuple[int, int]] = None
    cleanup: Optional[Path] = None

    @classmethod
    def redirect(cls, location: str, headers: Optional[List[Tuple[str, str]]] = None) -> "Response":
        return cls(303, b"", headers=[("Location", location)] + (headers or []))

    @classmethod
    def text(cls, status: int, text: str, content_type: str = "text/plain; charset=utf-8") -> "Response":
        return cls(status, text.encode("utf-8"), content_type)

    @classmethod
    def json(cls, value: Any, status: int = 200) -> "Response":
        return cls(status, json.dumps(value, default=str).encode("utf-8"), "application/json")


@dataclass
class Request:
    method: str
    path: str
    query: Dict[str, List[str]]
    headers: Dict[str, str]
    body: bytes
    client: str

    def q(self, name: str, default: str = "") -> str:
        return (self.query.get(name) or [default])[0]

    def cookie(self, name: str) -> Optional[str]:
        for part in self.headers.get("cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return None

    def form(self) -> Dict[str, str]:
        ctype = self.headers.get("content-type", "")
        if ctype.startswith("application/json"):
            try:
                data = json.loads(self.body.decode("utf-8") or "{}")
                return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
            except (ValueError, UnicodeDecodeError):
                return {}
        parsed = urllib.parse.parse_qs(self.body.decode("utf-8", errors="replace"), keep_blank_values=True,
                                       max_num_fields=50)
        return {k: v[0] for k, v in parsed.items()}

    def wants_json(self) -> bool:
        return "application/json" in self.headers.get("accept", "")


# --------------------------------------------------------------------------- the application
def on_air_line(mode: str, auths: Dict[str, Any]) -> Tuple[str, str]:
    """The console's top line: what the room puts on air, from the authority's separate video and audio flags.

    Standby puts the room camera on air framed on the wall sign, normally with no room sound. It must not read
    as the public stage (K1). The line may say more than is on air, never less.
    """
    if mode == "off":
        return "Stream off: nothing is broadcast.", "off"
    video, audio = bool(auths.get("room_video")), bool(auths.get("room_audio"))
    if mode == "standby":
        if video and audio:
            return ("ON AIR: room camera on the wall sign AND the room microphone, with house programming.",
                    "public")
        if video:
            return ("On air: room camera framed on the wall sign, with house programming. No room sound. "
                    "The stage is NOT on air.", "sign")
    if video and audio:
        return "ON AIR: stage camera and microphone (PUBLIC)", "public"
    if video:
        return "ON AIR: room camera (PUBLIC). No room sound.", "public"
    if audio:
        return "ON AIR: room microphone (PUBLIC). No room picture.", "public"
    return "On air: house programming only. Nothing from the room is broadcast.", "private"


class ConsoleApp:
    def __init__(self, paths: "box2_control.Paths", settings: Optional[ConsoleSettings] = None,
                 clock: Callable[[], float] = time.time, transcribe_launcher: Optional[Callable] = None,
                 control_wait_s: float = 8.0):
        self.paths = paths
        self.settings = settings or ConsoleSettings.from_config(paths.cfg())
        self.clock = clock
        self.password = PasswordFile(paths.console_secret)
        self.sessions = SessionManager(self.settings.idle_minutes * 60, self.settings.absolute_hours * 3600, clock)
        self.limiter = LoginLimiter(self.settings.max_failures_per_address, self.settings.max_failures_total,
                                    self.settings.lockout_minutes * 60, clock)
        self.control_wait_s = control_wait_s
        self.transcribe_launcher = transcribe_launcher
        self.preview_renderer: Callable[[], bytes] = self._render_program_preview
        self._preview_cache: Tuple[Any, bytes] = (None, b"")
        # Issue #11 layouts: house-segment stills, rendered one at a time in a child process (bounded on the Orin)
        self.layout_preview_renderer: Callable[[str, str], bytes] = self._render_layout_preview
        self._layout_previews: Dict[Tuple[str, str], Tuple[Any, bytes]] = {}
        self._layout_preview_lock = threading.Lock()
        self._store = None
        self.audit = box2_authority.AuditLog(paths.audit)
        # Issue #11 V2: the console's commands go through the shared gateway as a local owner principal; the
        # gateway acts through the same command layer the CLI uses.
        self.gateway = box2_gateway.Gateway(paths, clock=clock, control_factory=self._gateway_control,
                                            info_provider=box2_promo.info_provider(paths, clock))

    # ----- helpers -------------------------------------------------------------------------------
    @property
    def store(self) -> "box2_sessions.SessionStore":
        if self._store is None:
            self._store = box2_control.open_store(self.paths)
        return self._store

    def _gateway_control(self, p: "box2_gateway.Principal") -> "box2_control.Control":
        c = box2_control.Control(self.paths, origin="console", operator=p.subject, wait_s=self.control_wait_s)
        c._store = self.store
        return c

    def control(self, ws: WebSession) -> "box2_control.Control":
        c = box2_control.Control(self.paths, origin="console", operator=ws.operator, wait_s=self.control_wait_s)
        c._store = self.store
        return c

    def host_allowed(self, host_header: str) -> bool:
        host = host_header.strip().lower()
        if not host or len(host) > 255:
            return False
        if host.startswith("["):
            name = host[1:host.find("]")] if "]" in host else ""
        else:
            name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        try:
            ipaddress.ip_address(name)
            return True  # an address literal cannot be a rebinding attack
        except ValueError:
            pass
        local = {"localhost", socket.gethostname().lower(), socket.gethostname().lower() + ".local"}
        return name in local or name in self.settings.allowed_hosts

    def same_origin(self, req: Request) -> bool:
        host = req.headers.get("host", "")
        for header in ("origin", "referer"):
            value = req.headers.get(header)
            if value:
                parsed = urllib.parse.urlsplit(value)
                return parsed.netloc.lower() == host.lower() and parsed.scheme in ("http", "https")
        return True  # neither header (some privacy settings strip both): the CSRF token still applies

    def cookie_header(self, name: str, value: str, max_age: Optional[int] = None, path: str = "/") -> str:
        parts = [f"{name}={value}", f"Path={path}", "HttpOnly", "SameSite=Strict"]
        if self.settings.tls:
            parts.append("Secure")
        if max_age is not None:
            parts.append(f"Max-Age={max_age}")
        return "; ".join(parts)

    # ----- dispatch ------------------------------------------------------------------------------
    def handle(self, req: Request) -> Response:
        if not self.host_allowed(req.headers.get("host", "")):
            return Response.text(400, "Unknown host name. Use this device's address.")
        path = req.path
        if path.startswith("/static/"):
            return self.static(path[len("/static/"):])
        if path == "/login":
            return self.login_page(req) if req.method == "GET" else self.login(req)
        if path == "/favicon.ico":
            return Response(204)
        token = req.cookie(COOKIE)
        ws = self.sessions.get(token, self.password.signature())
        if ws is None:
            if req.wants_json() or path.startswith(("/api/", "/media/")) or req.method != "GET":
                return Response.json({"ok": False, "error": "Sign in again."}, 401)
            return Response.redirect("/login")
        if req.method == "POST":
            if not self.same_origin(req):
                return Response.text(403, "Request refused: it did not come from this console.")
            form = req.form()
            supplied = req.headers.get("x-csrf-token") or form.get("csrf", "")
            if not hmac.compare_digest(supplied.encode(), ws.csrf.encode()):
                return Response.text(403, "Request refused: the page was out of date. Reload and try again.")
            return self.post(req, ws, token, form)
        if req.method != "GET":
            return Response.text(405, "Method not allowed")
        return self.get(req, ws)

    def get(self, req: Request, ws: WebSession) -> Response:
        path = req.path
        if path == "/":
            return self.dashboard(ws)
        if path == "/api/status":
            return Response.json(self.status_payload())
        if path == "/sessions":
            return self.sessions_page(req, ws)
        if path == "/program/preview.png":
            return self.program_preview()
        m = re.fullmatch(r"/layout/preview/([a-z_]{1,32})\.png", path)
        if m:
            return self.layout_preview(m.group(1), req.q("room", "standby"))
        m = re.fullmatch(r"/sessions/([^/]+)", path)
        if m and SID_RE.match(m.group(1)):
            return self.session_page(m.group(1), ws)
        m = re.fullmatch(r"/sessions/([^/]+)/transcript", path)
        if m and SID_RE.match(m.group(1)):
            return self.transcript_download(m.group(1), req, ws)
        m = re.fullmatch(r"/sessions/([^/]+)/export\.zip", path)
        if m and SID_RE.match(m.group(1)):
            return self.export_download(m.group(1), req, ws)
        m = re.fullmatch(r"/media/([^/]+)/([0-9]{1,6})", path)
        if m and SID_RE.match(m.group(1)):
            return self.media(m.group(1), int(m.group(2)), req)
        return Response.text(404, "Not found")

    # ----- static --------------------------------------------------------------------------------
    def static(self, name: str) -> Response:
        if name not in STATIC_FILES:
            return Response.text(404, "Not found")
        resp = Response(200, (STATIC_DIR / name).read_bytes(), STATIC_FILES[name])
        return resp

    # ----- login ---------------------------------------------------------------------------------
    def login_page(self, req: Request, message: str = "", status: int = 200) -> Response:
        if not self.password.configured():
            body = ("<h1>Director Console</h1><p class=\"warn\">No console password is set. On the BOX2 device run "
                    "<code>box2-stream console-password</code>, then reload this page.</p>")
            return Response(503, self.page("Sign in", body, None).encode())
        nonce = secrets.token_urlsafe(24)
        body = (f"<h1>Director Console</h1>"
                + (f"<p class=\"warn\" role=\"alert\">{esc(message)}</p>" if message else "")
                + "<form method=\"post\" action=\"/login\" class=\"card\">"
                f"<input type=\"hidden\" name=\"login_csrf\" value=\"{esc(nonce)}\">"
                "<label for=\"password\">Owner password</label>"
                "<input id=\"password\" name=\"password\" type=\"password\" autocomplete=\"current-password\" required "
                "maxlength=\"1024\" autofocus>"
                "<button type=\"submit\" class=\"primary\">Sign in</button></form>")
        return Response(status, self.page("Sign in", body, None).encode(),
                        headers=[("Set-Cookie", self.cookie_header(LOGIN_COOKIE, nonce, 600, "/login"))])

    def login(self, req: Request) -> Response:
        if req.method != "POST":
            return Response.text(405, "Method not allowed")
        if not self.password.configured():
            return self.login_page(req)
        wait = self.limiter.retry_after(req.client)
        if wait:
            self.audit.record("console_login_locked", client=req.client)
            resp = self.login_page(req, f"Too many failed sign-ins. Try again in {wait // 60 + 1} minutes.", 429)
            resp.headers.append(("Retry-After", str(wait)))
            return resp
        form = req.form()
        nonce = req.cookie(LOGIN_COOKIE) or ""
        if not (self.same_origin(req) and nonce and hmac.compare_digest(nonce.encode(), form.get("login_csrf", "").encode())):
            return self.login_page(req, "The sign-in page was out of date. Try again.", 403)
        if not self.password.verify(form.get("password", "")):
            self.limiter.failed(req.client)
            self.audit.record("console_login_failed", client=req.client)
            return self.login_page(req, "Wrong password.", 401)
        self.limiter.succeeded(req.client)
        token, ws = self.sessions.create(self.settings.operator, self.password.signature())
        self.audit.record("console_login", client=req.client, operator=ws.operator)
        return Response.redirect("/", [("Set-Cookie", self.cookie_header(COOKIE, token)),
                                       ("Set-Cookie", self.cookie_header(LOGIN_COOKIE, "", 0, "/login"))])

    # ----- pages ---------------------------------------------------------------------------------
    def page(self, title: str, body: str, ws: Optional[WebSession], flash: Iterable[Tuple[str, str]] = ()) -> str:
        nav = ""
        if ws is not None:
            nav = ("<nav aria-label=\"Console\"><a href=\"/\">Status</a> <a href=\"/sessions\">Sessions</a>"
                   "<form method=\"post\" action=\"/logout\" class=\"inline\">"
                   f"<input type=\"hidden\" name=\"csrf\" value=\"{esc(ws.csrf)}\">"
                   "<button type=\"submit\" class=\"link\">Sign out</button></form></nav>")
        notes = "".join(f"<p class=\"flash {esc(kind)}\" role=\"status\">{esc(text)}</p>" for kind, text in flash)
        csrf_meta = f"<meta name=\"csrf\" content=\"{esc(ws.csrf)}\">" if ws else ""
        return ("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
                f"<title>{esc(title)} · BOX2</title>{csrf_meta}"
                "<link rel=\"stylesheet\" href=\"/static/console.css\">"
                "<script src=\"/static/console.js\" defer></script></head>"
                f"<body><header>{nav}</header><main id=\"main\">{notes}{body}</main></body></html>")

    def _take_flash(self, ws: WebSession) -> List[Tuple[str, str]]:
        flash, ws.flash = ws.flash, []
        return flash

    def status_payload(self) -> Dict[str, Any]:
        c = box2_control.Control(self.paths, origin="console")
        c._store = self.store
        st = c.status()
        st["now_epoch"] = self.clock()
        st["on_air_text"], st["air_class"] = on_air_line(st["mode"], st["authorities"])
        show = st.get("show") or {}
        st["show_text"] = " ".join(["SHOW: " + str(show.get("verdict", "?"))]
                                   + [b["text"] for b in show.get("blockers", [])]
                                   + ["Not verified: " + p for p in show.get("problems", [])])
        s = st.get("session")
        if st["recording"] and s:
            where = "on this device only (private)" if s.get("privacy") == "private" else "on this device"
            st["recording_text"] = f"Recording {where}"
        elif s:
            st["recording_text"] = "Session open but NOT recording (is the stream service running?)"
        else:
            st["recording_text"] = "Not recording"
        return st

    def dashboard(self, ws: WebSession) -> Response:
        st = self.status_payload()
        csrf = esc(ws.csrf)
        s = st.get("session")
        hidden = f"<input type=\"hidden\" name=\"csrf\" value=\"{csrf}\">"
        yes = lambda v: "yes" if v else "no"

        def button(action: str, label: str, cls: str = "", extra: str = "", confirm: str = "") -> str:
            data = f" data-confirm=\"{esc(confirm)}\"" if confirm else ""
            return (f"<form method=\"post\" action=\"/action/{action}\" class=\"inline\"{data}>{hidden}{extra}"
                    f"<button type=\"submit\" class=\"{cls}\">{esc(label)}</button></form>")

        status_html = (
            f"<section id=\"status\" class=\"status air-{esc(st['air_class'])}\" aria-live=\"polite\" "
            f"data-poll=\"/api/status\">"
            f"<p id=\"on-air\" class=\"onair\">{esc(st['on_air_text'])}</p>"
            f"<h1 id=\"mode-label\">{esc(st['mode_label'])}</h1>"
            f"<p id=\"mode-reason\" class=\"muted\">{esc(st['reason'])}</p>"
            "<dl class=\"facts\">"
            f"<dt>Room camera on air</dt><dd id=\"room-video\">{yes(st['authorities'].get('room_video'))}</dd>"
            f"<dt>Room microphone on air</dt><dd id=\"room-audio\">{yes(st['authorities'].get('room_audio'))}</dd>"
            f"<dt>Recording</dt><dd id=\"recording\">{esc(st['recording_text'])}</dd>"
            f"<dt>Transcription</dt><dd id=\"transcript\">{esc((s or {}).get('transcript_state', '-'))}</dd>"
            f"<dt>Stream service</dt><dd id=\"service\">{'running' if st['service_running'] else 'NOT running'}</dd>"
            f"<dt>Free for sessions</dt><dd id=\"disk\">{esc(st['disk_free_gb'])} GB</dd>"
            "</dl></section>")
        if s:
            timers = (f"<p class=\"timers\"><span>Elapsed <b id=\"elapsed\" data-seconds=\"{esc(s['elapsed_s'])}\">"
                      f"{esc(box2_sessions.hms(s['elapsed_s']))}</b></span>"
                      + (f" <span>Left <b id=\"remaining\" data-seconds=\"{esc(s['remaining_s'])}\">"
                         f"{esc(box2_sessions.hms(s['remaining_s']))}</b> (ends {esc(s['planned_end_local'])})</span>"
                         if s.get("remaining_s") is not None else "")
                      + f" <span>Recorded <b id=\"recorded\">{esc(box2_sessions.hms(s['recorded_s']))}</b></span></p>")
            then = ("<label for=\"then\">Afterwards</label><select id=\"then\" name=\"then\">"
                    "<option value=\"standby\">Standby (wall sign)</option><option value=\"auto\">Nightly schedule"
                    "</option><option value=\"private\">Private room</option></select>")
            controls = (button("finish", "Finish (recording is kept)", "primary", then if s["kind"] == "private_rehearsal" else "")
                        + button("cancel", "Cancel (discard)", "danger", confirm="Discard this session? It can be "
                                 "restored for 24 hours."))
            session_html = (f"<section id=\"active\" class=\"card\"><h2>{esc(s['kind_label'])}</h2>"
                            f"<p><a href=\"/sessions/{esc(s['id'])}\">{esc(s['id'])}</a>"
                            f"{(' · ' + esc(s['title'])) if s['title'] else ''}</p>{timers}{controls}</section>")
        else:
            minutes = esc(int(box2_control.session_settings(self.paths.cfg())["default_minutes"]))
            session_html = (
                "<section id=\"start\" class=\"card\"><h2>Private rehearsal</h2>"
                "<p class=\"muted\">Records the stage camera's picture and sound on this device only, with a transcript. "
                "Twitch keeps showing house programming; nothing from the room goes on air.</p>"
                f"<form method=\"post\" action=\"/action/rehearse-private\">{hidden}"
                f"<label for=\"minutes\">Minutes</label><input id=\"minutes\" name=\"minutes\" type=\"number\" "
                f"min=\"1\" max=\"240\" value=\"{minutes}\" inputmode=\"numeric\" required>"
                "<label for=\"title\">Title (optional)</label><input id=\"title\" name=\"title\" maxlength=\"200\">"
                "<details><summary>Recording someone else?</summary><label for=\"guest\">Their written consent "
                "(reference)</label><input id=\"guest\" name=\"guest_consent\" maxlength=\"200\" "
                "placeholder=\"e.g. signed form 12/05 #3\"></details>"
                "<button type=\"submit\" class=\"primary\">Start private rehearsal</button></form></section>")
        show = st.get("show") or {}
        fixes = "".join(f"<li>{esc(b['text'])} <span class=\"muted\">Fix: {esc(b['fix'])}</span></li>"
                        for b in show.get("blockers", []))
        fixes += "".join(f"<li>Not verified: {esc(p)}</li>" for p in show.get("problems", []))
        show_html = (
            "<section id=\"show\" class=\"card\"><h2>Show</h2>"
            f"<p id=\"show-verdict\" class=\"onair\">{esc(st.get('show_text', ''))}</p>"
            + (f"<ul>{fixes}</ul>" if fixes else "")
            + "<p class=\"muted\">LIVE means this device reports the stage on air. Always confirm on Twitch "
            "from a phone that is not on this network.</p><div class=\"buttons\">"
            + button("show-arm", "ARM tonight's show")
            + "</div>"
            f"<form method=\"post\" action=\"/action/show-start\">{hidden}"
            "<label class=\"check\"><input type=\"checkbox\" name=\"confirm_public\" value=\"yes\" required> "
            "Put the stage on air now (show window only)</label>"
            "<label class=\"check\"><input type=\"checkbox\" name=\"end_rehearsal\" value=\"yes\"> "
            "End a running private rehearsal first</label>"
            "<button type=\"submit\" class=\"danger\">START SHOW</button></form><div class=\"buttons\">"
            + button("show-hold", "SAFE HOLD (house card, no room camera or mic)", "primary")
            + button("show-end", "END show (standby until the next show)", "secondary",
                     confirm="End the show and put standby on air until the next scheduled show?")
            + "</div></section>")
        modes_html = (
            "<section id=\"modes\" class=\"card\"><h2>Room and schedule</h2><div class=\"buttons\">"
            + button("standby", "Standby (wall sign)")
            + button("private", "Private room (no camera or mic)")
            + button("auto", "Nightly schedule")
            + button("restore-standby", "End everything, standby", "secondary",
                     confirm="End any session (kept) and put standby on air?")
            + "</div><details class=\"public\"><summary>Go public (on air)</summary>"
            "<p class=\"warn\">These put the stage camera and microphone ON AIR to Twitch.</p>"
            f"<form method=\"post\" action=\"/action/stage\">{hidden}"
            "<label class=\"check\"><input type=\"checkbox\" name=\"confirm_public\" value=\"yes\" required> "
            "I want the stage on air now</label><button type=\"submit\" class=\"danger\">Public stage</button></form>"
            f"<form method=\"post\" action=\"/action/rehearse-public\">{hidden}"
            "<label for=\"pub-min\">Public rehearsal minutes</label><input id=\"pub-min\" name=\"minutes\" "
            "type=\"number\" min=\"1\" max=\"240\" value=\"30\" inputmode=\"numeric\">"
            "<label class=\"check\"><input type=\"checkbox\" name=\"confirm_public\" value=\"yes\" required> "
            "I want this rehearsal on air</label><button type=\"submit\" class=\"danger\">Public rehearsal</button></form>"
            + (button("record-start", "Record this public performance", "secondary") if st["public"] and not s else "")
            + (button("record-stop", "Stop public recording", "secondary") if s and s.get("kind") == "public_performance" else "")
            + "</details><div class=\"buttons\">"
            + (button("off", "Stream off", "secondary", confirm="Stop the Twitch stream completely?")
               if st["mode"] != "off" else
               button("on", "Stream on (house programming + nightly schedule)", "secondary",
                      "<input type=\"hidden\" name=\"confirm_public\" value=\"yes\">",
                      confirm="Start streaming? The nightly schedule puts the stage on air from 9 PM."))
            + "</div></section>")
        stage_html = self._stage_card(button, hidden)
        program_html = self._program_card(button, hidden, st)
        house_html = self._house_card(button, hidden)
        info_html = (f"<section class=\"card muted\"><p>Schedule: {esc(st['schedule'])}. Next live window: "
                     f"{esc(window_text(st.get('next_live_window_local')))}.</p>"
                     f"<p>{esc(st.get('nvr_independent_recording') or '')}</p>"
                     f"<p>Now: <span id=\"now\">{esc(st['now_local'])}</span></p></section>")
        body = (status_html + show_html + program_html + session_html + stage_html + modes_html + house_html
                + info_html)
        return Response(200, self.page("Status", body, ws, self._take_flash(ws)).encode())

    def _stage_card(self, button, hidden: str) -> str:
        """Issue #11 V5: the line-up, the set timer and the cues, from the stream service's own report."""
        sm = (box2_control.read_json(self.paths.status) or {}).get("stage_manager") or {}
        timer = sm.get("timer") or "idle"
        if timer == "running":
            line = (f"Set running: {box2_presentation.mmss(sm.get('elapsed_s'))} of "
                    f"{box2_presentation.mmss(sm.get('allotted_s'))}" + (f" · {sm['performer']}" if sm.get("performer") else ""))
        elif timer == "armed":
            line = f"Armed: {sm.get('current')} (starts when they are on stage and speaking)"
        elif timer == "stopped":
            line = f"Set ended at {box2_presentation.mmss(sm.get('elapsed_s'))} ({sm.get('ended_reason') or 'stopped'})"
        else:
            line = "No set running"
        q = sm.get("queue") or {}
        cue = sm.get("cue") or {}
        facts = (f"<p id=\"stage-line\">{esc(line)}</p><p class=\"muted\">Line-up: {esc(q.get('checked_in', 0))} checked in, "
                 f"{esc(q.get('waiting', 0))} waiting, {esc(q.get('done', 0))} done. Next: {esc(sm.get('next') or 'nobody')}. "
                 f"Cue light {'ON' if cue.get('light') else 'off'} ({esc(cue.get('actuator', '-'))})"
                 + (f"; fault: {esc(cue['fault'])}" if cue.get("fault") else "") + ".</p>")
        return (
            "<section id=\"stage\" class=\"card\"><h2>Stage</h2>" + facts + "<div class=\"buttons\">"
            + button("stage-start", "Call up next")
            + button("timer-start", "Start timer now", "secondary")
            + button("timer-stop", "Stop timer", "secondary")
            + button("stage-advance", "End set, next performer", "primary")
            + button("stage-noshow", "Next is a no-show", "secondary")
            + button("cue-clear", "Clear cues now", "danger")
            + "</div>"
            f"<form method=\"post\" action=\"/action/timer-extend\" class=\"inline\">{hidden}"
            "<label for=\"ext-min\">Extend (minutes)</label><input id=\"ext-min\" name=\"minutes\" type=\"number\" "
            "min=\"1\" max=\"10\" value=\"2\" inputmode=\"numeric\"><button type=\"submit\">Extend</button></form>"
            f"<form method=\"post\" action=\"/action/stage-checkin\" class=\"inline\">{hidden}"
            "<label for=\"booking\">Check in (booking or walk-up reference)</label><input id=\"booking\" "
            "name=\"booking\" maxlength=\"40\" required><button type=\"submit\">Check in</button></form>"
            "<details><summary>Add a walk-up</summary>"
            f"<form method=\"post\" action=\"/action/stage-add\">{hidden}"
            "<label for=\"walk-name\">Name on air (optional; leave empty if they did not agree)</label>"
            "<input id=\"walk-name\" name=\"name\" maxlength=\"40\"><label for=\"walk-min\">Minutes</label>"
            "<input id=\"walk-min\" name=\"minutes\" type=\"number\" min=\"1\" max=\"60\" value=\"10\" "
            "inputmode=\"numeric\"><button type=\"submit\">Add</button></form></details></section>")

    # ----- programming profiles (Issue #11 Oration) ------------------------------------------------
    def _program_card(self, button, hidden: str, st: Dict[str, Any]) -> str:
        """Choose a program, describe it, see what it would show, then begin it privately or on air."""
        c = box2_control.Control(self.paths, origin="console")
        try:
            catalog = c.catalog()
            data = c.program_store.load()
        except Exception as exc:  # a broken program file never breaks the dashboard
            return (f"<section id=\"program\" class=\"card\"><h2>Program</h2><p class=\"warn\">The program file "
                    f"could not be read ({esc(type(exc).__name__)}).</p></section>")
        live, draft = data.get("live"), data.get("draft")
        parts = ["<section id=\"program\" class=\"card\"><h2>Program</h2>"]
        if live:
            where = "ON AIR" if live.get("audience") == "public" else "private practice (not broadcast)"
            then = ("<label for=\"prog-then\">Afterwards</label><select id=\"prog-then\" name=\"then\">"
                    "<option value=\"stay\">Stay as we are</option><option value=\"standby\">Standby (wall sign)"
                    "</option><option value=\"private\">Private room</option></select>")
            parts.append(f"<p class=\"live\"><b>Live: {esc(live.get('label'))}</b>, {esc(where)}.</p>"
                         + button("profile-end", "End the program", "primary", then))
        options = "".join(
            f"<option value=\"{esc(pid)}\"{' selected' if draft and draft.get('profile') == pid else ''}>"
            f"{esc(catalog.profiles[pid].label)}</option>"
            for pid in catalog.ids() if catalog.profiles[pid].available)
        parts.append(f"<form method=\"post\" action=\"/action/profile-select\" class=\"inline\">{hidden}"
                     "<label for=\"prog-profile\">Programming profile</label>"
                     f"<select id=\"prog-profile\" name=\"profile\">{options}</select>"
                     "<button type=\"submit\">Choose</button></form>")
        p = catalog.get(draft.get("profile")) if draft else None
        if not draft or p is None:
            parts.append("<p class=\"muted\">Choosing a profile prepares a draft; nothing changes on air until you "
                         "begin it.</p></section>")
            return "".join(parts)
        meta = draft.get("metadata") or {}
        rows = []
        for f in p.fields:
            fid = f"pf-{esc(f.name)}"
            label = esc(f.label) + ("" if f.public else " <span class=\"muted\">(private: never on air)</span>")
            if f.name in p.required_public:
                label += " <span class=\"muted\">(needed to go public)</span>"
            value = str(meta.get(f.name, "") or "")
            if f.choices:
                opts = "<option value=\"\"></option>" + "".join(
                    f"<option value=\"{esc(ch)}\"{' selected' if value == ch else ''}>{esc(ch.replace('_', ' '))}</option>"
                    for ch in f.choices)
                ctl = f"<select id=\"{fid}\" name=\"f_{esc(f.name)}\">{opts}</select>"
            elif f.kind == "minutes":
                ctl = (f"<input id=\"{fid}\" name=\"f_{esc(f.name)}\" type=\"number\" min=\"1\" max=\"240\" "
                       f"inputmode=\"numeric\" value=\"{esc(value)}\">")
            elif f.max_len > 200:
                ctl = f"<textarea id=\"{fid}\" name=\"f_{esc(f.name)}\" maxlength=\"{f.max_len}\">{esc(value)}</textarea>"
            else:
                ctl = (f"<input id=\"{fid}\" name=\"f_{esc(f.name)}\" maxlength=\"{f.max_len}\" "
                       f"value=\"{esc(value)}\">")
            hint = f"<small class=\"muted\">{esc(f.help)}</small>" if f.help else ""
            rows.append(f"<label for=\"{fid}\">{label}</label>{ctl}{hint}")
        parts.append(f"<p class=\"muted\">{esc(p.description)}</p>"
                     f"<form method=\"post\" action=\"/action/profile-set\">{hidden}{''.join(rows)}"
                     "<button type=\"submit\">Save details</button></form>"
                     f"<p class=\"muted\">{esc(box2_profiles.METADATA_NOTE)}</p>")
        if p.news:
            items = "".join(
                f"<li>{esc(box2_profiles.news_line(n))} "
                + button("profile-news-remove", "Remove", "secondary",
                         f"<input type=\"hidden\" name=\"number\" value=\"{i}\">") + "</li>"
                for i, n in enumerate(draft.get("news") or [], 1))
            kinds = "".join(f"<option value=\"{k}\">{k}</option>" for k in box2_profiles.NEWS_KINDS)
            parts.append("<h3>News items</h3>" + (f"<ol>{items}</ol>" if items else "<p class=\"muted\">None yet.</p>")
                         + f"<form method=\"post\" action=\"/action/profile-news-add\">{hidden}"
                         "<label for=\"nw-h\">Headline</label><input id=\"nw-h\" name=\"headline\" maxlength=\"200\" "
                         "required><label for=\"nw-k\">Kind</label>"
                         f"<select id=\"nw-k\" name=\"kind\">{kinds}</select>"
                         "<label for=\"nw-s\">Source (reported items)</label><input id=\"nw-s\" name=\"source\" "
                         "maxlength=\"60\"><label for=\"nw-d\">Date reported</label><input id=\"nw-d\" "
                         "name=\"date\" type=\"date\"><label for=\"nw-u\">Link (optional)</label><input id=\"nw-u\" "
                         "name=\"url\" type=\"url\" maxlength=\"400\"><button type=\"submit\">Add item</button></form>")
        problems = box2_profiles.readiness(p, draft, "public")
        if p.legacy:
            parts.append("<p class=\"muted\">Stand-up uses the comedy presentation and the Stage card.</p>")
        else:
            rev = esc(draft.get("rev") or 0)
            parts.append("<figure class=\"preview\"><img src=\"/program/preview.png?rev=" + rev + "\" "
                         "alt=\"Preview of the on-air titles and ticker for this program\" width=\"640\" "
                         "height=\"360\" loading=\"lazy\"><figcaption class=\"muted\">Preview only: nothing goes on "
                         "air.</figcaption></figure>")
        parts.append("<p>" + ("Ready to go public." if not problems else
                              "Not ready to go public: " + esc("; ".join(problems)) + ".") + "</p>")
        if not live:
            minutes = esc(int(box2_control.session_settings(self.paths.cfg())["default_minutes"]))
            parts.append(
                f"<form method=\"post\" action=\"/action/profile-begin-private\">{hidden}"
                "<label for=\"pp-min\">Private practice minutes</label><input id=\"pp-min\" name=\"minutes\" "
                f"type=\"number\" min=\"1\" max=\"240\" value=\"{minutes}\" inputmode=\"numeric\">"
                "<button type=\"submit\" class=\"primary\">Begin private practice</button>"
                "<small class=\"muted\">Recorded on this device only; Twitch keeps showing house programming."
                "</small></form>")
            if not problems:
                on_air = bool(st.get("public"))
                parts.append(
                    "<details class=\"public\"><summary>Begin on air</summary>"
                    + ("" if on_air else "<p class=\"warn\">This puts the stage camera and microphone ON AIR to "
                       "Twitch.</p>")
                    + f"<form method=\"post\" action=\"/action/profile-begin-public\">{hidden}"
                    + ("" if on_air else
                       "<label for=\"pb-min\">As a timed public rehearsal (minutes, optional)</label><input "
                       "id=\"pb-min\" name=\"rehearsal_minutes\" type=\"number\" min=\"1\" max=\"240\" "
                       "inputmode=\"numeric\">")
                    + "<label class=\"check\"><input type=\"checkbox\" name=\"record\" value=\"yes\"> Also record it"
                    "</label><label class=\"check\"><input type=\"checkbox\" name=\"confirm_public\" value=\"yes\" "
                    "required> I want this program on air now</label><button type=\"submit\" class=\"danger\">"
                    "Begin on air</button></form></details>")
        parts.append(button("profile-clear", "Clear the draft", "secondary", confirm="Forget the draft details?")
                     + "</section>")
        return "".join(parts)

    def _render_program_preview(self) -> bytes:
        """A still of the draft, rendered by the stream code in a child process (the console never loads the
        video stack). Nothing goes on air."""
        work = Path(tempfile.mkdtemp(prefix="box2-preview-"))
        try:
            out = work / "preview.png"
            env = dict(os.environ, BOX2_HOME=str(self.paths.home))
            r = subprocess.run([sys.executable, str(CODE_DIR / "box2_stream.py"), "profile", "preview", "--png",
                                str(out)], capture_output=True, text=True, timeout=60, env=env)
            if r.returncode != 0 or not out.exists():
                raise box2_control.CommandError((r.stderr or r.stdout).strip()[-300:] or "the preview failed")
            return out.read_bytes()
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def program_preview(self) -> Response:
        try:
            draft = box2_control.Control(self.paths, origin="console").program_store.load().get("draft") or {}
        except Exception:
            draft = {}
        if not draft:
            return Response.text(404, "No program is selected.")
        key = (draft.get("profile"), draft.get("rev"), draft.get("updated_epoch"))
        if self._preview_cache[0] != key:
            try:
                self._preview_cache = (key, self.preview_renderer())
            except (box2_control.CommandError, OSError, ValueError) as exc:
                return Response.text(503, f"Preview unavailable: {exc}")
            except Exception as exc:  # subprocess timeout and the like
                return Response.text(503, f"Preview unavailable ({type(exc).__name__}).")
        return Response(200, self._preview_cache[1], "image/png")

    # ----- house programming: layouts, the program guide and ticker lines (Issue #11) --------------------------
    def _house_card(self, button, hidden: str) -> str:
        """What house programming shows between shows: the segment on air, hold / next / release, the rotation,
        previews, the program guide and the owner's ticker lines. Nothing here changes what the room shows."""
        L = box2_layout_model
        try:
            s = L.settings(self.paths.cfg())
            now = self.clock()
            eff = L.LayoutStore(self.paths.home / L.STATE_FILE).effective(s, now)
            guide = L.LayoutStore(self.paths.home / L.STATE_FILE).guide()
            feed = L.cf.ChessFeed(self.paths.home, s).poll(now, force=True)
            avail = {sid: L.segment_content(sid, s, feed, now, now) for sid in L.SEGMENTS}
            rows = box2_gateway.message_store(self.paths).load()
        except Exception as exc:  # a broken layout, feed or message file never breaks the dashboard
            return (f"<section id=\"house\" class=\"card\"><h2>House programming</h2><p class=\"warn\">The "
                    f"layout settings could not be read ({esc(type(exc).__name__)}).</p></section>")
        label = lambda sid: L.SEGMENTS.get(sid, {}).get("label", sid)
        live = (box2_control.read_json(self.paths.status) or {}).get("layout") if self._service_alive() else None
        parts = ["<section id=\"house\" class=\"card\"><h2>House programming</h2>"]
        if not s["enabled"]:
            parts.append("<p id=\"layout-line\">Layouts are <b>off</b> (config.json <code>layouts.enabled</code>): "
                         "the wall sign and the countdown as before. Changes here take effect once they are on.</p>")
        elif isinstance(live, dict) and live.get("segment"):
            nxt = live.get("next")
            parts.append(f"<p id=\"layout-line\">On air between shows: <b>{esc(label(live['segment']))}</b> "
                         f"({esc(live.get('why', ''))})" + (f"; next {esc(label(nxt))}" if nxt else "") + ".</p>")
        else:
            parts.append("<p id=\"layout-line\">Layouts are on; the stream service is not reporting a segment "
                         "(not running, or a set or reading is on air).</p>")
        parts.append("<p class=\"muted\">Only standby, private and private rehearsal (they look the same). A live "
                     "set or reading always keeps the stage picture.</p>")
        hold = eff.get("hold")
        if hold:
            until = "until released" if hold.get("until") is None else (
                "until " + self._clock(hold["until"]))
            parts.append(f"<p id=\"layout-hold\">Holding <b>{esc(label(hold['segment']))}</b> {esc(until)}.</p>")
        fs = f"ChessHeat feed: {feed.status}" + (f", {int(feed.age_s)} s old" if feed.age_s is not None else "")
        parts.append(f"<p id=\"layout-feed\" class=\"muted\">{esc(fs)}; library {len(feed.library)}; validated "
                     f"studies {len(feed.studies)}.</p>")
        held = (hold or {}).get("segment")
        opts = "".join(
            f"<option value=\"{esc(sid)}\"{' selected' if sid == held else ''}>{esc(label(sid))}"
            + ("" if c.available else f" (unavailable: {esc(c.reason)})") + "</option>" for sid, c in avail.items())
        parts.append(
            f"<form method=\"post\" action=\"/action/layout-hold\" class=\"inline\">{hidden}"
            f"<label for=\"lay-seg\">Hold a segment</label><select id=\"lay-seg\" name=\"segment\">{opts}</select>"
            "<label for=\"lay-min\">Minutes (empty: until released)</label><input id=\"lay-min\" name=\"minutes\" "
            f"type=\"number\" min=\"1\" max=\"{int(L.MAX_HOLD_MIN)}\" inputmode=\"numeric\">"
            "<button type=\"submit\">Hold</button></form><div class=\"buttons\">"
            + button("layout-next", "Next segment", "secondary")
            + (button("layout-release", "Release hold", "secondary") if hold else "") + "</div>")
        rot = ", ".join(f"{sid}={int(d)}" for sid, d in eff["rotation"])
        parts.append(
            "<details><summary>Rotation" + (" (your override)" if eff.get("overridden") else "") + "</summary>"
            f"<p class=\"muted\">Segment=seconds, {L.MIN_DWELL:g}-{L.MAX_DWELL:g} s each, in order. Unavailable "
            "segments are skipped; the wall sign fills in.</p>"
            f"<form method=\"post\" action=\"/action/layout-rotation\">{hidden}<label for=\"lay-rot\">Rotation"
            f"</label><input id=\"lay-rot\" name=\"spec\" maxlength=\"200\" value=\"{esc(rot)}\">"
            "<button type=\"submit\">Set rotation</button></form>"
            + (button("layout-rotation-default", "Back to config.json", "secondary") if eff.get("overridden") else "")
            + "</details>")
        figs = []
        for sid, c in avail.items():
            if not c.available:
                figs.append(f"<p class=\"muted\">{esc(label(sid))}: unavailable ({esc(c.reason)}).</p>")
                continue
            figs.append(f"<figure class=\"preview\"><img src=\"/layout/preview/{esc(sid)}.png?room=standby\" "
                        f"alt=\"Preview of {esc(label(sid))} in house programming\" width=\"640\" height=\"360\" "
                        f"loading=\"lazy\"><figcaption class=\"muted\">{esc(label(sid))} ({esc(c.composition)})"
                        + (", SYNTHETIC test data" if c.synthetic else "")
                        + f". <a href=\"/layout/preview/{esc(sid)}.png?room=private\">Private-room version</a>"
                        "</figcaption></figure>")
        parts.append("<details id=\"layout-previews\"><summary>Previews (nothing goes on air)</summary>"
                     + "".join(figs) + "<p class=\"muted\">The room is a labelled synthetic stand-in in every "
                     "still.</p></details>")
        items = "".join(
            f"<li>{esc(g['text'])} "
            + button("guide-remove", "Remove", "secondary", f"<input type=\"hidden\" name=\"id\" value=\"{esc(g['id'])}\">")
            + "</li>" for g in guide)
        parts.append(
            "<h3>Program guide</h3>" + (f"<ul id=\"guide\">{items}</ul>" if items else "<p class=\"muted\">Empty. "
            "The guide always shows the next live show from the schedule.</p>")
            + f"<form method=\"post\" action=\"/action/guide-add\" class=\"inline\">{hidden}"
            f"<label for=\"guide-text\">Guide line</label><input id=\"guide-text\" name=\"text\" "
            f"maxlength=\"{L.MAX_GUIDE_TEXT}\" required><button type=\"submit\">Add</button></form>")
        lines = []
        for r in sorted(rows, key=lambda r: (int(r.get("order", 0) or 0), str(r.get("id")))):
            end = r.get("end_epoch")
            if end is not None and now >= float(end):
                continue
            scope = ", ".join(r.get("phases") or [])
            if r.get("segments"):
                scope = "house: " + ", ".join(label(x) for x in r["segments"])
            if r.get("profiles"):
                scope += "; program " + ", ".join(r["profiles"])
            lines.append(f"<li>{esc(r.get('text', ''))} <small class=\"muted\">({esc(scope)}"
                         + (f"; until {esc(self._clock(end))}" if end else "") + ")</small> "
                         + button("message-remove", "Remove", "secondary",
                                  f"<input type=\"hidden\" name=\"id\" value=\"{esc(r.get('id'))}\">") + "</li>")
        phases = "".join(f"<option value=\"{p}\">{t}</option>" for p, t in (
            ("all", "Always"), ("house", "Between shows (house programming)"), ("live", "During sets"),
            ("between", "Between sets")))
        segs = "<option value=\"\">Any</option>" + "".join(
            f"<option value=\"{esc(sid)}\">{esc(label(sid))}</option>" for sid in L.SEGMENTS)
        parts.append(
            "<h3>Ticker lines</h3>" + (f"<ul id=\"ticker-lines\">{''.join(lines)}</ul>" if lines else
                                      "<p class=\"muted\">No owner lines.</p>")
            + f"<form method=\"post\" action=\"/action/message-add\">{hidden}"
            "<label for=\"msg-text\">Ticker line</label><input id=\"msg-text\" name=\"text\" maxlength=\"200\" "
            f"required><label for=\"msg-phase\">When</label><select id=\"msg-phase\" name=\"phase\">{phases}"
            "</select><label for=\"msg-seg\">Only during house segment</label><select id=\"msg-seg\" "
            f"name=\"segment\">{segs}</select><label for=\"msg-hours\">Hours (every line expires)</label>"
            "<input id=\"msg-hours\" name=\"hours\" type=\"number\" min=\"0.05\" max=\"2160\" step=\"any\" "
            "value=\"24\" inputmode=\"decimal\" required><button type=\"submit\">Add line</button></form>"
            "<p class=\"muted\">Lines never claim someone is on stage; the stream checks every line.</p></section>")
        return "".join(parts)

    def _service_alive(self) -> bool:
        try:
            return bool(box2_control.service_alive(self.paths, self.clock()))
        except Exception:
            return False

    def _clock(self, epoch: float) -> str:
        tz = box2_authority.ShowSchedule.from_config(self.paths.cfg()).tz
        return box2_gateway._fmt_local(datetime.fromtimestamp(float(epoch), timezone.utc).astimezone(tz))

    def _layout_signature(self) -> Tuple[Any, ...]:
        """What a house preview depends on: the owner's files, the ChessHeat folder and the minute."""
        L = box2_layout_model
        sig: List[Any] = [int(self.clock() // 60)]
        feed_dir = L.cf.ChessFeed(self.paths.home, L.settings(self.paths.cfg())).root
        for f in (self.paths.config, self.paths.home / L.STATE_FILE, self.paths.home / "messages.json",
                  feed_dir / "current.json", feed_dir / "studies.json", feed_dir / "library"):
            try:
                st = f.stat()
                sig.append((st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append(None)
        return tuple(sig)

    def _render_layout_preview(self, segment: str, room: str) -> bytes:
        """A still of one house segment, rendered by the stream code in a child process. Nothing goes on air."""
        work = Path(tempfile.mkdtemp(prefix="box2-layout-"))
        try:
            out = work / "preview.png"
            env = dict(os.environ, BOX2_HOME=str(self.paths.home))
            r = subprocess.run([sys.executable, str(CODE_DIR / "box2_stream.py"), "layout", "preview", segment,
                                "--png", str(out), "--room", room], capture_output=True, text=True, timeout=60,
                               env=env)
            if r.returncode != 0 or not out.exists():
                raise box2_control.CommandError((r.stderr or r.stdout).strip()[-300:] or "the preview failed")
            return out.read_bytes()
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def layout_preview(self, segment: str, room: str) -> Response:
        if segment not in box2_layout_model.SEGMENTS or room not in ("standby", "private"):
            return Response.text(404, "Not found")
        with self._layout_preview_lock:  # one render at a time
            try:
                key = self._layout_signature()
            except Exception:
                key = None
            cached = self._layout_previews.get((segment, room))
            if cached is None or cached[0] != key or key is None:
                try:
                    cached = (key, self.layout_preview_renderer(segment, room))
                except (box2_control.CommandError, OSError, ValueError) as exc:
                    return Response.text(503, f"Preview unavailable: {exc}")
                except Exception as exc:
                    return Response.text(503, f"Preview unavailable ({type(exc).__name__}).")
                self._layout_previews[(segment, room)] = cached
        return Response(200, cached[1], "image/png")

    def sessions_page(self, req: Request, ws: WebSession) -> Response:
        q = req.q("q").strip()[:200]
        show_all = req.q("all") == "1"
        parts = ["<h1>Sessions</h1><form method=\"get\" action=\"/sessions\" class=\"card search\" role=\"search\">"
                 f"<label for=\"q\">Search transcripts</label><input id=\"q\" name=\"q\" value=\"{esc(q)}\" "
                 "maxlength=\"200\"><button type=\"submit\">Search</button></form>"]
        if q:
            hits = self.store.search(q, limit=100)
            parts.append(f"<h2>{len(hits)} match(es)</h2><ul class=\"hits\">")
            for h in hits:
                parts.append(f"<li><a href=\"/sessions/{esc(h['session_id'])}#t={h['start_s']:.1f}\">"
                             f"{esc(h['title'] or h['session_id'])} at {esc(box2_sessions.hms(h['start_s']))}</a>"
                             f"<br><q>{esc(h['text'].strip())}</q></li>")
            parts.append("</ul>")
        rows = self.store.list_sessions(limit=200)
        if not show_all:
            rows = [s for s in rows if s["state"] not in (box2_sessions.CANCELLED, box2_sessions.FAILED)]
        parts.append("<ul class=\"sessions\">")
        for s in rows:
            sm = self.store.summary(s)
            parts.append(f"<li class=\"state-{esc(sm['state'])} privacy-{esc(sm['privacy'])}\">"
                         f"<a href=\"/sessions/{esc(sm['id'])}\"><b>{esc(sm['title'] or sm['kind_label'])}</b></a>"
                         f"<br><span class=\"muted\">{esc(sm['kind_label'])} · {esc(sm['started_local'] or sm['created_local'])}"
                         f" · {esc(box2_sessions.hms(sm['recorded_s']))} · {esc(sm['state'])} · transcript "
                         f"{esc(sm['transcript_state'])}</span></li>")
        parts.append("</ul>" if rows else "</ul><p>No sessions yet.</p>")
        parts.append(f"<p><a href=\"/sessions?all={'0' if show_all else '1'}\">"
                     f"{'Hide' if show_all else 'Show'} cancelled and failed sessions</a></p>")
        return Response(200, self.page("Sessions", "".join(parts), ws, self._take_flash(ws)).encode())

    def session_page(self, sid: str, ws: WebSession) -> Response:
        s = self.store.get(sid)
        if s is None:
            return Response.text(404, "No such session")
        sm = self.store.summary(s)
        csrf = esc(ws.csrf)
        hidden = f"<input type=\"hidden\" name=\"csrf\" value=\"{csrf}\">"
        segs = [g for g in self.store.segments(sid) if self.store.segment_path(s, g).exists()]
        seg_data = json.dumps([{"seq": g["seq"], "offset": round(g["start_offset_s"], 3),
                                "duration": round(g["duration_s"], 3)} for g in segs])
        player = ("<section class=\"card\"><video id=\"player\" controls preload=\"metadata\" playsinline "
                  f"data-sid=\"{esc(sid)}\" data-segments=\"{esc(seg_data)}\""
                  + (f" src=\"/media/{esc(sid)}/{segs[0]['seq']}\"" if segs else "") + "></video>"
                  "<p class=\"muted\">Session time <b id=\"session-time\">0:00</b>. Segments: "
                  + " ".join(f"<a href=\"/media/{esc(sid)}/{g['seq']}\" data-seek=\"{g['start_offset_s']:.2f}\">"
                             f"{esc(box2_sessions.hms(g['start_offset_s']))}</a>" for g in segs)
                  + "</p></section>") if segs else "<p class=\"warn\">No media for this session.</p>"
        orig = self.store.observations(sid)
        caps = self.store.caption_lines(sid)

        def lines(items: List[Dict[str, Any]]) -> str:
            return "".join(f"<li><a href=\"#t={x['start_s']:.1f}\" data-seek=\"{x['start_s']:.2f}\">"
                           f"{esc(box2_sessions.hms(x['start_s']))}</a> {esc(x['text'].strip())}</li>" for x in items)
        transcript = (
            "<section class=\"card\"><h2>Transcript</h2>"
            f"<p class=\"muted\">State: {esc(sm['transcript_state'])}"
            + (f" — {esc(s['transcript_error'])}" if s["transcript_error"] else "") + "</p>"
            f"<p id=\"speech-status\"><b>{esc(box2_audio_diag.speech_status(sm, len(orig)))}</b></p>"
            f"<details open><summary>Original speech recognition ({len(orig)} lines, unedited)</summary>"
            f"<ol class=\"transcript\">{lines(orig)}</ol></details>"
            f"<details><summary>Filtered captions ({len(caps)} lines)</summary>"
            f"<ol class=\"transcript\">{lines(caps)}</ol></details>"
            f"<p>Download: <a href=\"/sessions/{esc(sid)}/transcript?layer=original&amp;format=txt\">text</a> · "
            f"<a href=\"/sessions/{esc(sid)}/transcript?layer=original&amp;format=srt\">SRT</a> · "
            f"<a href=\"/sessions/{esc(sid)}/transcript?layer=original&amp;format=vtt\">VTT</a> · "
            f"<a href=\"/sessions/{esc(sid)}/transcript?layer=filtered&amp;format=srt\">filtered SRT</a></p>"
            + (f"<form method=\"post\" action=\"/sessions/{esc(sid)}/transcribe\" class=\"inline\">{hidden}"
               "<button type=\"submit\">Transcribe again (retry failed parts)</button></form>"
               if sm["state"] not in box2_sessions.ACTIVE_STATES and s["transcribe"] else "")
            + "</section>")
        hl_items = "".join(
            f"<li><a href=\"#t={h['start_s']:.1f}\" data-seek=\"{h['start_s']:.2f}\">{esc(box2_sessions.hms(h['start_s']))}"
            f"–{esc(box2_sessions.hms(h['end_s']))}</a> <b>{esc(h['label'])}</b> {esc(h['note'])}"
            f"<form method=\"post\" action=\"/sessions/{esc(sid)}/highlight-remove\" class=\"inline\">{hidden}"
            f"<input type=\"hidden\" name=\"id\" value=\"{h['id']}\"><button type=\"submit\" class=\"link\">remove"
            "</button></form></li>" for h in self.store.highlights(sid))
        highlights = (
            f"<section class=\"card\"><h2>Highlights</h2><ul>{hl_items}</ul>"
            f"<form method=\"post\" action=\"/sessions/{esc(sid)}/highlight\" class=\"grid\">{hidden}"
            "<label for=\"hs\">Start</label><input id=\"hs\" name=\"start\" placeholder=\"1:15\" required maxlength=\"12\">"
            "<label for=\"he\">End</label><input id=\"he\" name=\"end\" placeholder=\"1:40\" required maxlength=\"12\">"
            "<label for=\"hl\">Label</label><input id=\"hl\" name=\"label\" maxlength=\"120\">"
            "<label for=\"hn\">Note</label><input id=\"hn\" name=\"note\" maxlength=\"2000\">"
            "<button type=\"button\" class=\"secondary\" data-mark=\"hs\">Start = now</button>"
            "<button type=\"button\" class=\"secondary\" data-mark=\"he\">End = now</button>"
            "<button type=\"submit\">Add highlight</button></form></section>")
        manage = ["<section class=\"card\"><h2>Keep, export or remove</h2>"]
        if sm["state"] in (box2_sessions.FINISHED, box2_sessions.SAVED):
            manage.append(f"<form method=\"post\" action=\"/sessions/{esc(sid)}/save\">{hidden}"
                          f"<label for=\"st\">Title</label><input id=\"st\" name=\"title\" value=\"{esc(s['title'])}\" "
                          "maxlength=\"200\"><label for=\"sn\">Notes</label><textarea id=\"sn\" name=\"notes\" "
                          f"maxlength=\"4000\">{esc(s['notes'])}</textarea><button type=\"submit\" class=\"primary\">"
                          f"{'Update' if sm['state'] == 'saved' else 'Save (keep for good)'}</button></form>")
        if sm["state"] == box2_sessions.CANCELLED:
            manage.append(f"<form method=\"post\" action=\"/sessions/{esc(sid)}/restore\">{hidden}"
                          "<button type=\"submit\" class=\"primary\">Restore</button></form>")
        if sm["state"] not in box2_sessions.ACTIVE_STATES:
            manage.append(f"<form method=\"get\" action=\"/sessions/{esc(sid)}/export.zip\" class=\"export\">"
                          "<fieldset><legend>Download export (zip)</legend>"
                          "<label><input type=\"checkbox\" name=\"media\" value=\"1\" checked> media</label>"
                          "<label><input type=\"checkbox\" name=\"reference\" value=\"1\"> reading source text "
                          "(may be protected text)</label>"
                          "<label><input type=\"checkbox\" name=\"private\" value=\"1\"> the program's private "
                          "details</label><input type=\"hidden\" name=\"form\" value=\"1\">"
                          "<button type=\"submit\" class=\"button\">Download</button></fieldset></form>"
                          f"<form method=\"post\" action=\"/sessions/{esc(sid)}/delete\" "
                          f"data-confirm=\"Delete this session, its media and every transcript layer for good?\">"
                          f"{hidden}<label for=\"dc\">Type the last four characters ({esc(sid[-4:])}) to delete for good"
                          "</label><input id=\"dc\" name=\"confirm\" maxlength=\"8\" autocomplete=\"off\">"
                          "<button type=\"submit\" class=\"danger\">Delete</button></form>")
        manage.append("</section>")
        prov = json.loads(s["provenance_json"] or "{}")
        reading = self._reading_card(sid, s, sm, hidden, prov)
        audio = self._audio_card(sid, sm, hidden)
        about = (f"<section class=\"card muted\"><p>{esc(sm['kind_label'])} · {esc(sm['privacy'])} · {esc(sm['state'])}"
                 f"{' · interrupted' if sm['interrupted'] else ''} · started {esc(sm['started_local'])} · "
                 f"{esc(box2_sessions.hms(sm['recorded_s']))} recorded in {sm['segments']} segment(s)"
                 f"{(' · subject ' + esc(sm['subject'])) if sm['subject'] != 'owner' else ''}</p>"
                 + (f"<p>Source: {esc(prov.get('source'))}</p>" if prov.get("source") else "")
                 + f"<p>{esc(box2_archive.EVIDENCE_NOTE)}</p></section>")
        head = f"<h1>{esc(s['title'] or sm['kind_label'])}</h1><p class=\"muted\">{esc(sid)}</p>"
        body = head + player + transcript + audio + reading + highlights + "".join(manage) + about
        return Response(200, self.page(s["title"] or sid, body, ws, self._take_flash(ws)).encode())

    def _audio_card(self, sid: str, sm: Dict[str, Any], hidden: str) -> str:
        """Audio check (D2): what the recorded files contain, beside what the recognizer produced."""
        chk = box2_audio_diag.load_check(self.store, sid)
        out = ["<section class=\"card\" id=\"audio\"><details" + (" open" if chk and chk.get("verdict") !=
                                                                    "speech_recognized" else "")
               + "><summary><h2>Audio check</h2></summary>"
               "<p class=\"muted\">Measures each recorded segment (audio track, level, activity) and puts it beside "
               "what the recognizer produced. It only reads: the media and the original transcript are unchanged.</p>"]
        if chk:
            v = box2_audio_diag.VERDICTS.get(chk.get("verdict"), {})
            out.append(f"<p><b>{esc(chk.get('summary', ''))}</b></p><p>{esc(v.get('means', ''))}</p>")
            rows = []
            for r in chk.get("segments", [])[:60]:
                st = (r.get("streams") or [None])[0]
                mono = r.get("mono") or {}
                track = f"{st['codec']} {st['channels']} ch" if st else "none"
                rows.append(f"<tr><td>{int(r['seq'])}</td><td>{esc(track)}</td>"
                            f"<td>{esc(str(mono.get('peak_dbfs', '-')))}</td><td>{esc(str(mono.get('rms_dbfs', '-')))}</td>"
                            f"<td>{esc(str(mono.get('active_pct', '-')))}</td><td>{int(r['observations'])}</td>"
                            f"<td>{esc(box2_audio_diag.VERDICTS.get(r['verdict'], {}).get('label', r['verdict']))}</td></tr>")
            out.append("<div class=\"scroll\"><table class=\"audio\"><thead><tr><th>Seg</th><th>Track</th><th>Peak dBFS</th>"
                       "<th>RMS dBFS</th><th>Active %</th><th>Obs</th><th>Verdict</th></tr></thead><tbody>"
                       + "".join(rows) + "</tbody></table></div>")
            if chk.get("next"):
                out.append("<p>Next:</p><ul>" + "".join(f"<li>{esc(n)}</li>" for n in chk["next"]) + "</ul>")
            path = chk.get("capture_path") or {}
            if path:
                out.append("<p class=\"muted\">Capture source: " + esc(path["capture"]["source"]) + ". "
                           + " ".join(esc(n) for n in path.get("notes", [])) + "</p>")
            out.append(f"<p class=\"muted\">Checked {esc(box2_sessions.local_time(chk.get('checked_epoch')))}.</p>")
        if sm["state"] in box2_sessions.ACTIVE_STATES:
            out.append("<p class=\"muted\">Finish the session to check its audio.</p>")
        else:
            out.append(f"<form method=\"post\" action=\"/sessions/{esc(sid)}/audio-check\" class=\"inline\">{hidden}"
                       f"<button type=\"submit\">{'Check again' if chk else 'Check the recorded audio'}</button></form>")
        out.append("</details></section>")
        return "".join(out)

    def _reading_card(self, sid: str, s: Dict[str, Any], sm: Dict[str, Any], hidden: str,
                      prov: Dict[str, Any]) -> str:
        """Reading practice (private): the session's program details, the spoken / source / aligned layers, and
        practice feedback. Never shown anywhere but this authenticated page."""
        if sm["state"] in box2_sessions.ACTIVE_STATES:
            return ""
        r = box2_reading.Reading(self.store, sid)
        problem = ""
        try:
            ref = r.reference()
        except box2_reading.ReadingError as exc:
            ref, problem = None, str(exc)
        prog = prov.get("program") if isinstance(prov.get("program"), dict) else None
        has_speech = bool(self.store.observations(sid))
        out = [f"<section class=\"card\" id=\"reading\"><details{' open' if (prog or ref) else ''}>"
               "<summary><h2>Reading practice <span class=\"muted\">(private)</span></h2></summary>"]
        if prog:
            rows = []
            for k, v in sorted((prog.get("metadata") or {}).items()):
                if not isinstance(v, dict) or v.get("value") in (None, ""):
                    continue
                private = "" if v.get("public") else " <span class=\"muted\">(private)</span>"
                rows.append(f"<li>{esc(k)}: {esc(str(v['value']))}{private}</li>")
            for n in prog.get("news") or []:
                rows.append(f"<li>{esc(str(n.get('kind', '')).upper())}: {esc(str(n.get('headline', '')))}</li>")
            out.append(f"<p><b>Program</b>: {esc(str(prog.get('label') or prog.get('profile')))} "
                       "<span class=\"muted\">(details entered by the operator; BOX2 verified none of them)</span>"
                       f"</p><ul>{''.join(rows)}</ul>")
        out.append(f"<p class=\"muted\"><b>Spoken</b>: {esc(box2_reading.SPOKEN_NOTE)}</p>")
        if problem:
            out.append(f"<p class=\"warn\">{esc(problem)}</p>")
        if ref is not None:
            m = ref[1]
            out.append(f"<p><b>Source text</b>: {m['words']} words, attached {esc(str(m.get('entered_utc')))}"
                       + (f" ({esc(m['note'])})" if m.get("note") else "")
                       + f". <span class=\"muted\">{esc(box2_reading.SOURCE_NOTE)}</span></p>")
        else:
            out.append("<p><b>Source text</b>: none attached. Paste one below to see what was read, skipped or "
                       "changed.</p>")
        if has_speech or ref is not None:
            try:
                fb = r.feedback()
                lines = r.aligned_lines() if ref is not None else []
            except box2_reading.ReadingError as exc:
                fb, lines = None, []
                out.append(f"<p class=\"warn\">{esc(str(exc))}</p>")
            if fb is not None:
                out.append("<h3>Feedback</h3><ul class=\"feedback\">"
                           + "".join(f"<li>{esc(x)}</li>" for x in box2_reading.feedback_text(fb).splitlines())
                           + "</ul>")
            if lines:
                items = []
                for ln in lines:
                    when = (f"<a href=\"#t={ln['start_s']:.1f}\" data-seek=\"{ln['start_s']:.2f}\">"
                            f"{esc(box2_sessions.hms(ln['start_s']))}</a>") if ln["start_s"] is not None \
                        else "<span class=\"muted\">not heard</span>"
                    gap = "" if ln["matched"] == ln["words"] else \
                        f" <span class=\"muted\">({ln['words'] - ln['matched']} word(s) not heard)</span>"
                    items.append(f"<li>{when} {esc(ln['text'])}{gap}</li>")
                out.append(f"<h3>Aligned reading</h3><p class=\"muted\">{esc(box2_reading.ALIGNED_NOTE)}</p>"
                           f"<ol class=\"transcript\">{''.join(items)}</ol>"
                           f"<p>Download: <a href=\"/sessions/{esc(sid)}/transcript?layer=aligned&amp;format=srt\">"
                           f"aligned SRT</a> · <a href=\"/sessions/{esc(sid)}/transcript?layer=aligned&amp;format=txt\">"
                           "aligned text</a></p>")
        out.append(f"<form method=\"post\" action=\"/sessions/{esc(sid)}/reading-attach\" class=\"grid\">{hidden}"
                   "<label for=\"rsrc\">Source text (the passage or draft you read; it stays on this device)</label>"
                   f"<textarea id=\"rsrc\" name=\"source\" rows=\"5\" maxlength=\"{READING_FORM_CHARS}\" required>"
                   "</textarea><label for=\"rnote\">Note (edition, draft)</label>"
                   "<input id=\"rnote\" name=\"note\" maxlength=\"200\">"
                   f"<button type=\"submit\">{'Replace' if ref is not None else 'Attach'} source text</button></form>"
                   "<p class=\"muted\">Longer texts: box2-stream reading SESSION attach FILE.</p>")
        if ref is not None:
            out.append(f"<form method=\"post\" action=\"/sessions/{esc(sid)}/reading-remove\" class=\"inline\">"
                       f"{hidden}<button type=\"submit\" class=\"secondary\">Remove source text</button></form>")
        out.append("</details></section>")
        return "".join(out)

    # ----- downloads -----------------------------------------------------------------------------
    def media(self, sid: str, seq: int, req: Request) -> Response:
        s = self.store.get(sid)
        seg = next((g for g in self.store.segments(sid) if g["seq"] == seq), None) if s else None
        if seg is None:
            return Response.text(404, "Not found")
        path = self.store.segment_path(s, seg)
        try:
            size = path.stat().st_size
        except OSError:
            return Response.text(404, "Not found")
        ctype = "video/mp4" if path.suffix.lower() in (".mp4", ".m4v") else "application/octet-stream"
        rng = req.headers.get("range", "")
        headers = [("Accept-Ranges", "bytes")]
        if rng:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
            if not m or (not m.group(1) and not m.group(2)):
                return Response(416, b"", headers=[("Content-Range", f"bytes */{size}")])
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start, end = max(0, size - int(m.group(2))), size - 1
            if start >= size or start > end:
                return Response(416, b"", headers=[("Content-Range", f"bytes */{size}")])
            headers.append(("Content-Range", f"bytes {start}-{end}/{size}"))
            return Response(206, content_type=ctype, headers=headers, file=path, file_range=(start, end))
        return Response(200, content_type=ctype, headers=headers, file=path, file_range=(0, size - 1))

    def transcript_download(self, sid: str, req: Request, ws: WebSession) -> Response:
        if self.store.get(sid) is None:
            return Response.text(404, "Not found")
        layer = req.q("layer", "original")
        fmt = req.q("format", "txt")
        if layer == "aligned" and fmt in ("txt", "srt"):
            try:
                lines = box2_reading.Reading(self.store, sid).aligned_lines()
            except box2_reading.ReadingError as exc:
                return Response.text(409, str(exc))
            if not lines:
                return Response.text(404, "No source text is attached to this session.")
            text = box2_archive.to_srt(box2_reading.timed_only(lines)) if fmt == "srt" else (
                f"# {box2_reading.ALIGNED_NOTE}\n" + "".join(
                    f"{box2_sessions.hms(ln['start_s']) if ln['start_s'] is not None else '--'}\t{ln['text']}\n"
                    for ln in lines))
            self.audit.record("operator_command", command="reading_download", origin="console",
                              operator=ws.operator, session_id=sid, format=fmt)
            ctype = "application/x-subrip" if fmt == "srt" else "text/plain"
            return Response(200, text.encode("utf-8"), f"{ctype}; charset=utf-8", headers=[
                ("Content-Disposition", f"attachment; filename=\"{sid}.aligned.{fmt}\"")])
        if layer not in ("original", "filtered") or fmt not in ("txt", "srt", "vtt", "jsonl") or \
                (layer == "filtered" and fmt == "jsonl"):
            return Response.text(400, "Unknown layer or format")
        text = box2_archive.render_transcript(self.store, sid, layer, fmt)
        ctype = {"txt": "text/plain", "srt": "application/x-subrip", "vtt": "text/vtt", "jsonl": "application/x-ndjson"}[fmt]
        return Response(200, text.encode("utf-8"), f"{ctype}; charset=utf-8", headers=[
            ("Content-Disposition", f"attachment; filename=\"{sid}.{layer}.{fmt}\"")])

    def export_download(self, sid: str, req: Request, ws: WebSession) -> Response:
        s = self.store.get(sid)
        if s is None:
            return Response.text(404, "Not found")
        submitted = req.q("form", "") == "1"  # the export form: an unticked box is simply absent
        include_media = (req.q("media", "") == "1") if submitted else (req.q("media", "1") != "0")
        include_reference = req.q("reference", "") == "1"
        include_private = req.q("private", "") == "1"
        need_gb = (self.store.recorded_bytes(sid) / 1e9 if include_media else 0) + 0.5
        tmp_root = self.paths.sessions_dir(self.paths.cfg()) / ".export-tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        for stale in tmp_root.iterdir():  # left by a console that stopped mid-export: only this folder, never media
            try:
                if stale.is_dir() and not stale.is_symlink() and time.time() - stale.stat().st_mtime > 3600:
                    shutil.rmtree(stale, ignore_errors=True)
            except OSError:
                pass
        if box2_control.disk_free_gb(tmp_root) < need_gb:
            return Response.text(507, "Not enough free disk to build the export.")
        work = Path(tempfile.mkdtemp(dir=str(tmp_root)))
        try:
            z = box2_archive.export_session(self.store, sid, work, include_media=include_media, make_zip=True,
                                            exported_by=f"console:{ws.operator}", include_reference=include_reference,
                                            include_private_program=include_private)
        except box2_control.CommandError as exc:
            shutil.rmtree(work, ignore_errors=True)
            return Response.text(409, str(exc))
        self.audit.record("operator_command", command="export", origin="console", operator=ws.operator,
                          session_id=sid, media=include_media, **({"reference": True} if include_reference else {}),
                          **({"private_program": True} if include_private else {}))
        size = z.stat().st_size
        return Response(200, content_type="application/zip", file=z, file_range=(0, size - 1), cleanup=work,
                        headers=[("Content-Disposition", f"attachment; filename=\"{sid}.zip\"")])

    # ----- actions -------------------------------------------------------------------------------
    def post(self, req: Request, ws: WebSession, token: Optional[str], form: Dict[str, str]) -> Response:
        path = req.path
        if path == "/logout":
            self.sessions.destroy(token)
            self.audit.record("console_logout", operator=ws.operator)
            return Response.redirect("/login", [("Set-Cookie", self.cookie_header(COOKIE, "", 0))])
        m = re.fullmatch(r"/action/([a-z-]+)", path)
        back = "/"
        try:
            if m:
                message = self.action(m.group(1), form, ws)
            else:
                m = re.fullmatch(r"/sessions/([^/]+)/([a-z-]+)", path)
                if not (m and SID_RE.match(m.group(1))):
                    return Response.text(404, "Not found")
                back = f"/sessions/{m.group(1)}"
                message, back = self.session_action(m.group(1), m.group(2), form, ws, back)
            ok, text = True, message
        except box2_control.CommandError as exc:
            ok, text = False, str(exc)
        except (KeyError, ValueError) as exc:
            ok, text = False, str(exc).strip("'")
        if req.wants_json():
            return Response.json({"ok": ok, "message": text}, 200 if ok else 409)
        ws.flash.append(("ok" if ok else "error", text))
        return Response.redirect(back)

    CONSOLE_COMMANDS = {
        "rehearse-private": ("rehearse.private", ("minutes", "title", "guest_consent")),
        "finish": ("session.finish", ("then",)), "cancel": ("session.cancel", ()),
        "standby": ("view.standby", ()), "private": ("view.private", ()), "auto": ("view.auto", ()),
        "off": ("view.off", ()), "on": ("view.on", ()), "stage": ("view.stage", ()),
        "rehearse-public": ("rehearse.public", ("minutes",)), "restore-standby": ("restore-standby", ()),
        "record-start": ("record.start", ("title",)), "record-stop": ("record.stop", ()),
        # Issue #11 V5: the stage manager (line-up, set timer, cues) and V4 ticker messages
        "stage-add": ("stage.add", ("name", "minutes")), "stage-checkin": ("stage.checkin", ("booking",)),
        "stage-start": ("stage.start", ()), "stage-advance": ("stage.advance", ()),
        "stage-noshow": ("stage.noshow", ()), "timer-start": ("timer.start", ()), "timer-stop": ("timer.stop", ()),
        "timer-extend": ("timer.extend", ("minutes",)), "cue-clear": ("cue.clear", ()),
        # Issue #11 Oration and Programming Profiles
        "profile-select": ("profile.select", ("profile",)), "profile-clear": ("profile.clear", ()),
        "profile-news-add": ("profile.news.add", ("headline", "kind", "source", "date", "url")),
        "profile-news-remove": ("profile.news.remove", ("number",)),
        "profile-begin-private": ("profile.begin", ("minutes",)),
        "profile-begin-public": ("profile.begin", ("rehearsal_minutes", "record")),
        "profile-end": ("profile.end", ("then",)),
        # Issue #11 layouts: house programming, the program guide and the owner's ticker lines
        "layout-hold": ("layout.hold", ("segment", "minutes")), "layout-release": ("layout.release", ()),
        "layout-next": ("layout.next", ()), "layout-rotation": ("layout.rotation", ("spec",)),
        "layout-rotation-default": ("layout.rotation", ()),
        "guide-add": ("guide.add", ("text",)), "guide-remove": ("guide.remove", ("id",)),
        "message-add": ("message.add", ("text", "phase", "segment", "hours")),
        "message-remove": ("message.remove", ("id",)),
        # Issue #14: the owner's show controls (venue only: CLI and this console)
        "show-arm": ("show.arm", ()), "show-start": ("show.start", ("end_rehearsal",)),
        "show-hold": ("show.hold", ()), "show-end": ("show.end", ()),
    }
    FIXED_ARGS = {"profile-begin-private": {"audience": "private"}, "profile-begin-public": {"audience": "public"},
                  "layout-rotation-default": {"spec": "default"}}

    def action(self, name: str, form: Dict[str, str], ws: WebSession) -> str:
        if name == "profile-set":  # the draft's fields, each posted as f_NAME (empty clears it)
            values = {k[2:]: v[:2000] for k, v in form.items() if k.startswith("f_") and len(k) <= 40}
            if not values:
                raise box2_control.CommandError("Nothing to save.")
            cid, args = "profile.set", {"values": json.dumps(values)}
        elif name not in self.CONSOLE_COMMANDS:
            raise box2_control.CommandError(f"Unknown action {name!r}.")
        else:
            cid, fields = self.CONSOLE_COMMANDS[name]
            args = {k: form[k][:400] for k in fields if form.get(k, "").strip()}
            args.update(self.FIXED_ARGS.get(name, {}))
            if "record" in args:
                args["record"] = args["record"] == "yes"
            if "end_rehearsal" in args:
                args["end_rehearsal"] = args["end_rehearsal"] == "yes"
        args = self._numbers(args)
        return self._gateway_run(cid, args, form, ws)

    @staticmethod
    def _numbers(args: Dict[str, Any]) -> Dict[str, Any]:
        for k in ("minutes", "rehearsal_minutes", "hours"):
            if k in args:
                try:
                    args[k] = float(args[k])
                except ValueError:
                    raise box2_control.CommandError(f"{k.replace('_', ' ').capitalize()} must be a number.")
        return args

    def _gateway_run(self, cid: str, args: Dict[str, Any], form: Dict[str, str], ws: WebSession) -> str:
        if form.get("confirm_public") == "yes":
            args["confirm_public"] = True
        res = self.gateway.execute(box2_gateway.Principal("console", ws.operator), cid, args)
        if not res.ok:
            raise box2_control.CommandError(res.message)
        return res.message

    def session_action(self, sid: str, name: str, form: Dict[str, str], ws: WebSession, back: str) -> Tuple[str, str]:
        c = self.control(ws)
        store = self.store
        store.require(sid)
        if name == "save":
            return c.save(sid, title=form.get("title", "")[:200], notes=form.get("notes", "")[:4000])[1], back
        if name == "restore":
            store.restore(sid)
            c.audit("sessions-restore", session_id=sid)
            return "Restored.", back
        if name == "delete":
            if form.get("confirm", "").strip().lower() != sid[-4:]:
                raise box2_control.CommandError(f"Type {sid[-4:]} to confirm the deletion.")
            store.delete_session(sid, "owner delete (console)")
            c.audit("sessions-delete", session_id=sid)
            return f"Deleted {sid}.", "/sessions"
        if name == "highlight":
            start = box2_sessions.parse_offset(form.get("start", ""))
            end = box2_sessions.parse_offset(form.get("end", ""))
            hid = store.add_highlight(sid, start, end, form.get("label", "")[:120], form.get("note", "")[:2000],
                                      origin="console")
            c.audit("highlight", session_id=sid, highlight=hid)
            return f"Highlight #{hid} added.", back
        if name == "highlight-remove":
            hid = int(form.get("id", "0"))
            if not store.remove_highlight(sid, hid):
                raise box2_control.CommandError("No such highlight.")
            c.audit("highlight-remove", session_id=sid, highlight=hid)
            return "Highlight removed.", back
        if name == "reading-attach":
            r = box2_reading.Reading(store, sid)
            meta = r.attach(form.get("source", ""), form.get("note", "")[:200], by=f"console:{ws.operator}")
            c.audit("reading_attach", session_id=sid, words=meta["words"])
            a = r.align()
            return (f"Attached a source text of {meta['words']} words (private; never on air): "
                    f"{round(100 * a['coverage'])}% recognized as read.", back + "#reading")
        if name == "reading-remove":
            removed = box2_reading.Reading(store, sid).remove()
            c.audit("reading_remove", session_id=sid)
            return ("Source text removed." if removed else "No source text was attached."), back + "#reading"
        if name == "audio-check":
            s = store.require(sid)
            if s["state"] in box2_sessions.ACTIVE_STATES:
                raise box2_control.CommandError("Finish the session first.")
            result = box2_audio_diag.check_session(store, sid, cfg=self.paths.cfg())
            box2_audio_diag.save_check(store, result)
            c.audit("audio_check", session_id=sid, verdict=result["verdict"], counts=result["counts"])
            return result["summary"], back + "#audio"
        if name == "transcribe":
            s = store.require(sid)
            if s["state"] in box2_sessions.ACTIVE_STATES:
                raise box2_control.CommandError("Finish the session first.")
            launcher = self.transcribe_launcher or (lambda x: box2_capture.spawn_transcriber(
                self.paths, self.paths.sessions_dir(self.paths.cfg()), x, retry_failed=True, follow=False))
            launcher(sid)
            c.audit("transcribe", session_id=sid)
            return "Transcription started in the background; reload in a minute.", back
        raise box2_control.CommandError(f"Unknown action {name!r}.")


# --------------------------------------------------------------------------- HTTP adapter
class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "BOX2Console"

    def version_string(self):  # no Python version in the Server header
        return self.server_version
    sys_version = ""
    protocol_version = "HTTP/1.1"
    app: ConsoleApp = None  # set by make_server
    log_fn: Callable[[str], None] = staticmethod(lambda m: None)

    def _dispatch(self, method: str) -> None:
        head_only = method == "HEAD"
        method = "GET" if head_only else method
        parsed = urllib.parse.urlsplit(self.path)
        headers = {k.lower(): v for k, v in self.headers.items()}
        body = b""
        if method == "POST":
            # A refused body is never read, so the connection is closed rather than reused.
            if "transfer-encoding" in headers:
                self.close_connection = True
                return self._send(Response.text(411, "Length required"))
            try:
                length = int(headers.get("content-length", "0"))
            except ValueError:
                self.close_connection = True
                return self._send(Response.text(400, "Bad length"))
            if length > MAX_BODY or length < 0:
                self.close_connection = True
                return self._send(Response.text(413, "Request too large"))
            body = self.rfile.read(length)
        path = urllib.parse.unquote(parsed.path)
        if "\x00" in path or "/../" in path or path.endswith("/.."):
            return self._send(Response.text(404, "Not found"))
        req = Request(method, path, urllib.parse.parse_qs(parsed.query, max_num_fields=20), headers, body,
                      self.client_address[0])
        try:
            resp = self.app.handle(req)
        except Exception as exc:  # never show a traceback to the browser
            self.log_fn(f"console: error on {method} {parsed.path}: {exc.__class__.__name__}: {exc}")
            resp = Response.text(500, "Something went wrong; the console log has details.")
        self._send(resp, head_only=head_only)
        self.log_fn(f"console: {self.client_address[0]} {method} {parsed.path} {resp.status}")

    def do_GET(self):  # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self):  # noqa: N802
        self._dispatch("HEAD")

    def do_POST(self):  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self):  # noqa: N802
        self._send(Response.text(405, "Method not allowed"))

    do_DELETE = do_PATCH = do_OPTIONS = do_PUT

    def send_error(self, code, message=None, explain=None):  # malformed requests: same headers, no detail
        self.close_connection = True
        self._send(Response.text(int(code), "Bad request" if int(code) < 500 else "Server error"))

    def _send(self, resp: Response, head_only: bool = False) -> None:
        fh = None
        if resp.file is not None:
            try:
                fh = open(resp.file, "rb")
            except OSError:  # removed since the request was checked (a deleted session): nothing to send
                if resp.cleanup is not None:
                    shutil.rmtree(resp.cleanup, ignore_errors=True)
                return self._send(Response.text(404, "Not found"), head_only)
        try:
            if fh is not None:
                if resp.cleanup is not None:  # a temporary export: the open file stays readable once unlinked,
                    shutil.rmtree(resp.cleanup, ignore_errors=True)  # so nothing is left if the download stops
            self.send_response(resp.status)
            if self.close_connection:
                self.send_header("Connection", "close")
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            if self.app is not None and self.app.settings.tls:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            self.send_header("Content-Type", resp.content_type)
            for k, v in resp.headers:
                self.send_header(k, v)
            if resp.file is not None:
                start, end = resp.file_range
                length = max(0, end - start + 1)
                self.send_header("Content-Length", str(length))
                self.end_headers()
                if not head_only and length:
                    fh.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = fh.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            else:
                self.send_header("Content-Length", str(len(resp.body)))
                self.end_headers()
                if not head_only:
                    self.wfile.write(resp.body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if fh is not None:
                fh.close()
            if resp.cleanup is not None:
                shutil.rmtree(resp.cleanup, ignore_errors=True)

    def log_message(self, fmt, *args):  # the default would log query strings; _dispatch logs instead
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):  # a browser that hung up is not an error
        exc = sys.exc_info()[1]
        if not isinstance(exc, (BrokenPipeError, ConnectionResetError, ssl.SSLError, TimeoutError)):
            super().handle_error(request, client_address)


def make_server(app: ConsoleApp, host: Optional[str] = None, port: Optional[int] = None,
                log: Callable[[str], None] = lambda m: None) -> http.server.ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app, "log_fn": staticmethod(log)})
    srv = _Server((host or app.settings.bind, app.settings.port if port is None else port), handler)
    if app.settings.tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(Path(app.settings.tls_cert).expanduser()), str(Path(app.settings.tls_key).expanduser()))
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    return srv


# --------------------------------------------------------------------------- commands
def password_command(argv: List[str], paths: "box2_control.Paths") -> int:
    ap = argparse.ArgumentParser(prog="box2-stream console-password")
    ap.add_argument("--stdin", action="store_true", help="read the new password from standard input")
    a = ap.parse_args(argv)
    if a.stdin:
        pw = sys.stdin.readline().rstrip("\n")
    else:
        pw = getpass.getpass("New console password: ")
        if getpass.getpass("Repeat it: ") != pw:
            print("Refused: the two entries differ; nothing was changed.", file=sys.stderr)
            return 2
    try:
        set_password(paths.console_secret, pw)
    except box2_control.CommandError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    box2_authority.AuditLog(paths.audit).record("operator_command", command="console-password", origin="cli",
                                                operator="owner")
    print(f"Console password set ({paths.console_secret}, mode 600). Browsers signed in before are signed out.")
    return 0


def main(argv: List[str], paths: Optional["box2_control.Paths"] = None) -> int:
    ap = argparse.ArgumentParser(prog="box2-stream console", description="Run the Director Console.")
    ap.add_argument("--bind")
    ap.add_argument("--port", type=int)
    a = ap.parse_args(argv)
    paths = paths or box2_control.Paths.from_home()
    settings = ConsoleSettings.from_config(paths.cfg())
    if a.bind:
        settings.bind = a.bind
    if a.port is not None:
        settings.port = a.port
    problem = settings.startup_problem()
    if problem:
        print(f"Refused: {problem}", file=sys.stderr)
        return 2
    app = ConsoleApp(paths, settings)
    if not app.password.configured():
        print("Refused: no console password is set. Run \"box2-stream console-password\" first.", file=sys.stderr)
        return 2
    log = lambda m: print(time.strftime("%Y-%m-%d %H:%M:%S ") + m, flush=True)
    srv = make_server(app, log=log)
    scheme = "https" if settings.tls else "http"
    log(f"console: listening on {scheme}://{settings.bind}:{srv.server_address[1]}/"
        + ("" if settings.loopback_only() else (" (reachable on your network" +
                                                (")" if settings.tls else ", WITHOUT encryption)"))))
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
