"""Box2 programming console: an authenticated web page for the weekly program (offline candidate).

What it does, all through the modules the CLI already uses:

* **Ticker**: list, add, expire and remove lines; preview the rotation and exactly what ``apply`` would write;
  adopt lines from the evergreen proposal; apply and restore (``ticker.py``; the deployed ticker reads its
  file within 2 s, no restart).
* **Packages**: check and load the weekly packages placed in ``<root>/incoming``, and convert a Dec 11 package
  (``weekly.check``, ``runtime.load_package``, ``convert_dec11``). No uploads: files arrive by ``scp``.
* **Schedule**: the recurring blocks and their times (``program_schedule.json``), validated before saving.
* **Control**: arm, start, next, previous, hold, resume, skip, hide, show, end, laughter and highlights
  (``runtime.command``). The engine still refuses anything the authority context does not allow.
* **Exports**: the night's program intervals and the private material export (``ledger.export``).
* **Screens**: the stage-display endpoints' health, read from the display server on this machine.

Concealment: the console is the owner's, and the owner is the performer. It never shows a blind segment's
items (only numbers and counts), and never a concealed segment's pictures, text or file names. There is no
picture preview of a package.

Security (the Director Console's design, standard library only):
* one owner password, an scrypt hash in ``<root>/console_auth.json`` (mode 600), set with
  ``python3 -m tools.programming.console password``; the Director Console's ``console_auth.json`` has the same
  format and can be used with ``--password-file``; changing it signs everyone out;
* server-side sessions (random token, HttpOnly, SameSite=Strict, Secure over TLS), 30 minutes idle and 12
  hours absolute; a CSRF token on every form plus an Origin or Referer check; a double-submit login token;
* login rate limits per address and overall; Host header allow-list; 64 KB request bodies; no script at all
  (CSP ``script-src 'none'``); frame denial; no-store;
* binds to 127.0.0.1. Listening on the network needs ``--allow-lan`` and TLS, or ``--insecure-lan`` as
  well, and the owner's approval.

It runs nothing on its own and grants nothing: no camera, microphone, caption, recording or public-stage
authority. It changes the deployed system only through ``ticker apply`` and ``restore``, which the owner
presses.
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
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from tools.program_engine.engine import CommandRefused

from . import convert_dec11 as CV
from . import engine as E
from . import ledger as L
from . import package as P
from . import runtime as R
from . import schedule as S
from . import text as T
from . import ticker as TK
from . import weekly as W

COOKIE = "box2_program"
LOGIN_COOKIE = "box2_program_login"
MAX_BODY = 64 * 1024
MIN_PASSWORD = 10
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
IDLE_S, ABSOLUTE_S = 30 * 60.0, 12 * 3600.0
NAME = re.compile(r"[a-z0-9][a-z0-9._\\-]{0,63}")
NIGHT = re.compile(r"\d{4}-\d{2}-\d{2}")
EXPORT_NAME = re.compile(r"[a-z0-9][a-z0-9._\\-]{0,120}\.json")
CSS = """
body{font:16px/1.45 system-ui,sans-serif;margin:0;background:#111;color:#eee}
header{background:#222;padding:.6rem 1rem;display:flex;flex-wrap:wrap;gap:.8rem;align-items:center}
header a,header button{color:#9cf;background:none;border:0;font:inherit;cursor:pointer;padding:0}
main{padding:1rem;max-width:62rem}
h1{font-size:1.3rem}h2{font-size:1.1rem;margin-top:1.6rem}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #333;padding:.3rem;text-align:left;vertical-align:top}
input,select,button,textarea{font:inherit;padding:.35rem;margin:.15rem 0;background:#1c1c1c;color:#eee;border:1px solid #555;border-radius:4px}
button{cursor:pointer;background:#24406a;border-color:#3a63a0}
button.danger{background:#6a2424;border-color:#a03a3a}
form.inline{display:inline}
.flash{padding:.5rem;border-radius:4px;margin:.4rem 0;white-space:pre-wrap}
.ok{background:#173d1f}.err{background:#4a1a1a}.note{color:#aaa}
pre{background:#1a1a1a;padding:.6rem;overflow:auto;white-space:pre-wrap}
.grid{display:flex;flex-wrap:wrap;gap:.4rem}
label{display:block;margin:.3rem 0}
"""
SECURITY_HEADERS = (
    ("Content-Security-Policy", "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
                                "frame-ancestors 'none'; base-uri 'none'; script-src 'none'"),
    ("X-Frame-Options", "DENY"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "same-origin"),
    ("Cache-Control", "no-store"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
)


def esc(v: Any) -> str:
    return html.escape("" if v is None else str(v), quote=True)


# ------------------------------------------------------------------------------------------------ password
def _scrypt(password: str, salt: bytes, params: Dict[str, int]) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=params["n"], r=params["r"], p=params["p"],
                          dklen=params["dklen"], maxmem=64 * 1024 * 1024)


def set_password(path: Path, password: str) -> None:
    """Writes the same record format as the Director Console (``box2_console.set_password``)."""
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"use at least {MIN_PASSWORD} characters")
    salt = secrets.token_bytes(16)
    rec = {"version": 1, "scheme": "scrypt", **SCRYPT, "salt": salt.hex(),
           "hash": _scrypt(password, salt, SCRYPT).hex(), "set_epoch": time.time()}
    _write_private_json(Path(path), rec)


def _write_private_json(path: Path, data: Any) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


class PasswordFile:
    def __init__(self, path: Path):
        self.path = Path(path)

    def signature(self) -> Optional[Tuple[int, int]]:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _record(self) -> Optional[Dict[str, Any]]:
        try:
            rec = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None
        ok = isinstance(rec, dict) and rec.get("scheme") == "scrypt" and rec.get("hash") and rec.get("salt")
        return rec if ok else None

    def configured(self) -> bool:
        return self._record() is not None

    def verify(self, password: str) -> bool:
        rec = self._record()
        if rec is None:
            return False
        try:
            params = {k: int(rec[k]) for k in ("n", "r", "p", "dklen")}
            got = _scrypt(password[:1024], bytes.fromhex(rec["salt"]), params)
            return hmac.compare_digest(got, bytes.fromhex(rec["hash"]))
        except (KeyError, ValueError, TypeError):
            return False


# ------------------------------------------------------------------------------------- sessions and limits
@dataclass
class WebSession:
    csrf: str
    created: float
    last: float
    auth_sig: Any
    flash: List[Tuple[str, str]] = field(default_factory=list)


class Sessions:
    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self._s: Dict[str, WebSession] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _k(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def create(self, auth_sig: Any) -> Tuple[str, WebSession]:
        token, now = secrets.token_urlsafe(32), self.clock()
        ws = WebSession(secrets.token_urlsafe(24), now, now, auth_sig)
        with self._lock:
            self._s[self._k(token)] = ws
        return token, ws

    def get(self, token: Optional[str], auth_sig: Any) -> Optional[WebSession]:
        if not token or len(token) > 200:
            return None
        now = self.clock()
        with self._lock:
            k = self._k(token)
            ws = self._s.get(k)
            if ws is None:
                return None
            if ws.auth_sig != auth_sig or now - ws.last > IDLE_S or now - ws.created > ABSOLUTE_S:
                del self._s[k]
                return None
            ws.last = now
            return ws

    def destroy(self, token: Optional[str]) -> None:
        if token:
            with self._lock:
                self._s.pop(self._k(token), None)


class LoginLimiter:
    def __init__(self, clock: Callable[[], float], per_address: int = 5, total: int = 20, window_s: float = 900.0):
        self.clock, self.per_address, self.total, self.window_s = clock, per_address, total, window_s
        self._fails: Dict[str, deque] = {}
        self._all: deque = deque()
        self._lock = threading.Lock()

    def _prune(self, q: deque, now: float) -> None:
        while q and now - q[0] > self.window_s:
            q.popleft()

    def retry_after(self, addr: str) -> int:
        now = self.clock()
        with self._lock:
            q = self._fails.get(addr, deque())
            self._prune(q, now)
            self._prune(self._all, now)
            waits = []
            if len(q) >= self.per_address:
                waits.append(self.window_s - (now - q[0]))
            if len(self._all) >= self.total:
                waits.append(self.window_s - (now - self._all[0]))
            return int(max(waits) + 1) if waits else 0

    def failed(self, addr: str) -> None:
        now = self.clock()
        with self._lock:
            self._fails.setdefault(addr, deque()).append(now)
            self._all.append(now)

    def succeeded(self, addr: str) -> None:
        with self._lock:
            self._fails.pop(addr, None)


# --------------------------------------------------------------------------------------- request / response
@dataclass
class Request:
    method: str
    path: str
    query: Dict[str, str]
    headers: Dict[str, str]
    body: bytes = b""
    client: str = "127.0.0.1"

    def cookie(self, name: str) -> Optional[str]:
        for part in self.headers.get("cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return None

    def form(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for k, v in urllib.parse.parse_qsl(self.body.decode("utf-8", "replace"), keep_blank_values=True):
            out[k] = (out[k] + "\n" + v) if k in out else v
        return out


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    ctype: str = "text/html; charset=utf-8"
    headers: List[Tuple[str, str]] = field(default_factory=list)

    @classmethod
    def redirect(cls, to: str, headers: Sequence[Tuple[str, str]] = ()) -> "Response":
        return cls(303, b"", "text/plain", [("Location", to), *headers])

    @classmethod
    def text(cls, status: int, text: str) -> "Response":
        return cls(status, text.encode(), "text/plain; charset=utf-8")


# ----------------------------------------------------------------------------------------------- settings
@dataclass
class Settings:
    root: Path
    home: Path
    port: int = 8770
    bind: str = "127.0.0.1"
    tls: bool = False
    password_file: Optional[Path] = None
    display_port: int = 8766
    captions: Optional[Path] = None
    timezone: str = "America/New_York"
    ticker_file: Optional[Path] = None     # the Control Center passes the installed folder's ticker.json

    @property
    def auth_path(self) -> Path:
        return self.password_file or (self.root / "console_auth.json")

    @property
    def incoming(self) -> Path:
        return self.root / "incoming"

    @property
    def exports(self) -> Path:
        return self.root / "exports"

    @property
    def schedule_path(self) -> Path:
        return self.root / "program_schedule.json"

    @property
    def ticker_path(self) -> Path:
        return self.ticker_file or (self.home / "box2-stream" / "ticker.json")

    @property
    def captions_path(self) -> Path:
        return self.captions or (self.home / "clips" / "captions.jsonl")


# -------------------------------------------------------------------------------------------------- the app
class ConsoleApp:
    def __init__(self, settings: Settings, clock: Callable[[], float] = time.time,
                 context: Optional[Callable[[float], Any]] = None):
        self.s = settings
        self.clock = clock
        self.tz = ZoneInfo(settings.timezone)
        self.passwords = PasswordFile(settings.auth_path)
        self.sessions = Sessions(clock)
        self.limiter = LoginLimiter(clock)
        self.context = context or R.FileContext(settings.root / "context.json")
        self.checks: Dict[str, Tuple[bool, List[str]]] = {}
        self.store = TK.TickerStore(settings.root / "messages.json")

    # ------------------------------------------------------------------------------------------- helpers
    def runtime(self) -> R.ProgramRuntime:
        sched, _ = self.schedule()
        return R.ProgramRuntime(self.s.root, self.context, sched)

    def _show_schedule(self) -> Any:
        try:
            from tools.jetson import box2_authority
            cfg = self.s.home / "box2-stream" / "config.json"
            return box2_authority.ShowSchedule.from_config(json.loads(cfg.read_text()) if cfg.exists() else {})
        except Exception:
            return None

    def schedule(self) -> Tuple[Optional[S.ProgramSchedule], str]:
        if not self.s.schedule_path.exists():
            return None, "no program_schedule.json: nothing starts on its own (the Friday default is only a check)"
        try:
            return S.ProgramSchedule.load(self.s.schedule_path, self._show_schedule()), ""
        except T.ContentError as exc:
            return None, f"the program schedule is not used: {exc}"

    def origins(self) -> List[str]:
        scheme = "https" if self.s.tls else "http"
        hosts = ["127.0.0.1", "localhost", "[::1]"]
        if self.s.bind not in ("127.0.0.1", "localhost", "::1"):
            hosts.append(f"[{self.s.bind}]" if ":" in self.s.bind else self.s.bind)
        return [f"{scheme}://{h}:{self.s.port}" for h in hosts]

    def host_allowed(self, host: str) -> bool:
        return any(host == o.split("://", 1)[1] for o in self.origins())

    def same_origin(self, req: Request) -> bool:
        origin = req.headers.get("origin")
        if origin:
            return origin in self.origins()
        ref = req.headers.get("referer", "")
        return any(ref == o or ref.startswith(o + "/") for o in self.origins())

    def cookie(self, name: str, value: str, max_age: Optional[int] = None) -> Tuple[str, str]:
        c = f"{name}={value}; Path=/; HttpOnly; SameSite=Strict"
        if self.s.tls:
            c += "; Secure"
        if max_age is not None:
            c += f"; Max-Age={max_age}"
        return ("Set-Cookie", c)

    def flash(self, ws: WebSession, kind: str, text: str) -> None:
        ws.flash.append((kind, text))
        del ws.flash[:-6]

    # -------------------------------------------------------------------------------------------- entry
    def handle(self, req: Request) -> Response:
        if not self.host_allowed(req.headers.get("host", "")):
            return Response.text(421, "unknown host\n")
        if len(req.body) > MAX_BODY:
            return Response.text(413, "too large\n")
        if req.path == "/console.css":
            return Response(200, CSS.encode(), "text/css; charset=utf-8")
        if not self.passwords.configured():
            return Response.text(503, "Set the console password first: python3 -m tools.programming.console password\n")
        if req.path == "/login":
            return self.login(req) if req.method == "POST" else self.login_page(req)
        token = req.cookie(COOKIE)
        ws = self.sessions.get(token, self.passwords.signature())
        if ws is None:
            return Response.redirect("/login")
        if req.method == "POST":
            if not self.same_origin(req):
                return Response.text(403, "cross-site request refused\n")
            form = req.form()
            if not hmac.compare_digest(form.get("csrf", ""), ws.csrf):
                return Response.text(403, "the form expired: reload the page\n")
            if req.path == "/logout":
                self.sessions.destroy(token)
                return Response.redirect("/login", [self.cookie(COOKIE, "", 0)])
            return self.post(req.path, form, ws)
        return self.get(req, ws)

    def get(self, req: Request, ws: WebSession) -> Response:
        routes = {"/": self.overview, "/control": self.control_page, "/ticker": self.ticker_page,
                  "/packages": self.packages_page, "/schedule": self.schedule_page, "/exports": self.exports_page}
        if req.path in routes:
            return routes[req.path](ws)
        if req.path == "/exports/night":
            return self.night_page(ws, req.query.get("n", ""))
        if req.path == "/exports/file":
            return self.export_file(req.query.get("name", ""))
        return Response.text(404, "not found\n")

    def post(self, path: str, form: Dict[str, str], ws: WebSession) -> Response:
        handlers: Dict[str, Callable[[Dict[str, str], WebSession], str]] = {
            "/control": self.do_control, "/ticker/add": self.do_ticker_add, "/ticker/remove": self.do_ticker_remove,
            "/ticker/expire": self.do_ticker_expire, "/ticker/adopt": self.do_ticker_adopt,
            "/ticker/apply": self.do_ticker_apply, "/ticker/restore": self.do_ticker_restore,
            "/packages/check": self.do_check, "/packages/load": self.do_load, "/packages/convert": self.do_convert,
            "/schedule/save": self.do_schedule_save, "/schedule/default": self.do_schedule_default,
            "/exports/make": self.do_export}
        fn = handlers.get(path)
        if fn is None:
            return Response.text(404, "not found\n")
        try:
            back = fn(form, ws)
        except (CommandRefused, T.ContentError, ValueError, OSError) as exc:
            self.flash(ws, "err", f"refused: {exc}")
            back = form.get("back", "/")
        return Response.redirect(back if back.startswith("/") and not back.startswith("//") else "/")

    # -------------------------------------------------------------------------------------------- login
    def login_page(self, req: Request, message: str = "", status: int = 200) -> Response:
        tok = secrets.token_urlsafe(18)
        body = (f"<h1>Box2 programming console</h1>{self._msg('err', message) if message else ''}"
                f"<form method='post' action='/login'><input type='hidden' name='lt' value='{tok}'>"
                "<label>Password <input type='password' name='password' autocomplete='current-password' required "
                "autofocus></label><button>Sign in</button></form>")
        return Response(status, self._doc("Sign in", body, None).encode(), headers=[self.cookie(LOGIN_COOKIE, tok)])

    def login(self, req: Request) -> Response:
        if not self.same_origin(req):
            return Response.text(403, "cross-site request refused\n")
        form = req.form()
        if not (form.get("lt") and hmac.compare_digest(form.get("lt", ""), req.cookie(LOGIN_COOKIE) or "")):
            return self.login_page(req, "The sign-in form expired. Try again.", 400)
        wait = self.limiter.retry_after(req.client)
        if wait:
            r = self.login_page(req, f"Too many attempts. Try again in {wait} s.", 429)
            r.headers.append(("Retry-After", str(wait)))
            return r
        if not self.passwords.verify(form.get("password", "")):
            self.limiter.failed(req.client)
            return self.login_page(req, "Wrong password.", 401)
        self.limiter.succeeded(req.client)
        token, _ = self.sessions.create(self.passwords.signature())
        return Response.redirect("/", [self.cookie(COOKIE, token), self.cookie(LOGIN_COOKIE, "", 0)])

    # ------------------------------------------------------------------------------------------- layout
    @staticmethod
    def _msg(kind: str, text: str) -> str:
        return f"<div class='flash {kind}' role='status'>{esc(text)}</div>"

    def _doc(self, title: str, body: str, ws: Optional[WebSession]) -> str:
        nav = ""
        if ws is not None:
            links = "".join(f"<a href='{h}'>{t}</a>" for h, t in (
                ("/", "Overview"), ("/control", "Control"), ("/ticker", "Ticker"), ("/packages", "Packages"),
                ("/schedule", "Schedule"), ("/exports", "Exports")))
            nav = (f"<header><nav class='grid'>{links}</nav>"
                   f"<form class='inline' method='post' action='/logout'>{self._csrf(ws)}<button>Sign out</button>"
                   "</form></header>")
            flashes = "".join(self._msg(k, t) for k, t in ws.flash)
            ws.flash.clear()
            body = flashes + body
        return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width, initial-scale=1'>"
                f"<title>{esc(title)} - Box2 programming</title><link rel='stylesheet' href='/console.css'></head>"
                f"<body>{nav}<main><h1>{esc(title)}</h1>{body}</main></body></html>")

    def page(self, title: str, body: str, ws: WebSession) -> Response:
        return Response(200, self._doc(title, body, ws).encode())

    @staticmethod
    def _csrf(ws: WebSession) -> str:
        return f"<input type='hidden' name='csrf' value='{esc(ws.csrf)}'>"

    def _button(self, ws: WebSession, action: str, label: str, fields: Dict[str, Any] = None, cls: str = "",
                back: str = "") -> str:
        hidden = "".join(f"<input type='hidden' name='{esc(k)}' value='{esc(v)}'>" for k, v in (fields or {}).items())
        if back:
            hidden += f"<input type='hidden' name='back' value='{esc(back)}'>"
        return (f"<form class='inline' method='post' action='{esc(action)}'>{self._csrf(ws)}{hidden}"
                f"<button class='{cls}'>{esc(label)}</button></form>")

    @staticmethod
    def _pre(lines: Iterable[str]) -> str:
        return "<pre>" + esc("\n".join(lines)) + "</pre>"

    def _when(self, epoch: Optional[float]) -> str:
        return datetime.fromtimestamp(float(epoch), self.tz).strftime("%a %b %d %H:%M") if epoch else ""

    # ----------------------------------------------------------------------------------------- overview
    def _status(self) -> List[str]:
        try:
            return self.runtime().status(self.clock())
        except (CommandRefused, T.ContentError) as exc:
            ctx = self.context(self.clock())
            return [f"context: mode {ctx.mode}, view {ctx.view}", str(exc)]

    def screens(self) -> List[str]:
        keyfile = self.s.root / "display.key"
        try:
            key = keyfile.read_text().strip()
        except OSError:
            return ["stage display: not set up on this machine"]
        req = urllib.request.Request(f"http://127.0.0.1:{self.s.display_port}/health",
                                     headers={"X-Display-Key": key})
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            h = json.loads(opener.open(req, timeout=0.5).read())
        except (OSError, ValueError):
            return ["stage display server: not running"]
        out = [f"stage display: picture {'up' if h.get('visible') else 'black'} (version {h.get('version')})"]
        for e in h.get("endpoints", []):
            lat = e.get("latency") or {}
            extra = (f", delay median {lat['p50_ms']:.0f} ms, p95 {lat['p95_ms']:.0f} ms (software, not the glass)"
                     if lat.get("n") else "")
            out.append(f"  {e.get('name')} ({e.get('kind')}): {e.get('status')}{extra}")
        return out

    def overview(self, ws: WebSession) -> Response:
        sched, note = self.schedule()
        guide = sched.guide_lines(self.clock()) if sched else [note]
        try:
            pkg_lines = P.summary_lines(self.runtime().show().package)
        except (CommandRefused, T.ContentError) as exc:
            pkg_lines = [str(exc)]
        body = (f"<h2>Program</h2>{self._pre(self._status())}<h2>Package</h2>{self._pre(pkg_lines)}"
                f"<h2>Coming up</h2>{self._pre(guide)}<h2>Stage screens</h2>{self._pre(self.screens())}")
        return self.page("Overview", body, ws)

    # ------------------------------------------------------------------------------------------ control
    def control_page(self, ws: WebSession) -> Response:
        try:
            show = self.runtime().show()
            segs = [(sid, show.package.segments[sid].title) for sid in show.package.order]
        except (CommandRefused, T.ContentError):
            segs = []
        opts = "".join(f"<option value='{esc(s)}'>{esc(t)}</option>" for s, t in segs)
        simple = "".join(self._button(ws, "/control", label, {"cmd": cmd}, back="/control") for cmd, label in (
            ("next", "Next"), ("prev", "Previous"), ("hold", "Hold"), ("resume", "Resume"), ("skip", "Skip"),
            ("hide", "Hide"), ("show", "Show"), ("deeper", "Go deeper"), ("topic", "New topic"),
            ("laugh", "Laughter"), ("end", "End segment")))
        f = self._csrf(ws) + "<input type='hidden' name='back' value='/control'>"
        body = (f"{self._pre(self._status())}"
                f"<h2>Arm</h2><form method='post' action='/control'>{f}<input type='hidden' name='cmd' value='arm'>"
                "<label>Minutes <input type='number' name='arg' min='1' max='600' value='180'></label>"
                "<button>Arm</button></form>"
                + self._button(ws, "/control", "Disarm", {"cmd": "disarm"}, "danger", "/control") +
                f"<h2>Start a segment</h2><form method='post' action='/control'>{f}"
                f"<input type='hidden' name='cmd' value='start'><select name='segment' aria-label='Segment to start'>{opts}</select>"
                "<label>From number (optional) <input type='number' name='number' min='1' max='500'></label>"
                "<button>Start</button></form>"
                f"<h2>During a segment</h2><div class='grid'>{simple}</div>"
                f"<form method='post' action='/control'>{f}<input type='hidden' name='cmd' value='goto'>"
                "<label>Go to number <input type='number' name='arg' min='1' max='500' required></label>"
                "<button>Go</button></form>"
                f"<form method='post' action='/control'>{f}<input type='hidden' name='cmd' value='score'>"
                "<label>Score <input type='number' name='arg' min='0' max='10' required></label><button>Score</button></form>"
                f"<h2>Highlight</h2><form method='post' action='/control'>{f}<input type='hidden' name='cmd' value='highlight'>"
                f"<label>Note (optional) <input name='note' maxlength='{L.MAX_NOTE}'></label><button>Mark</button></form>")
        return self.page("Control", body, ws)

    def do_control(self, form: Dict[str, str], ws: WebSession) -> str:
        cmd = form.get("cmd", "")
        rt = self.runtime()
        now = self.clock()
        if cmd == "highlight":
            rt.highlight(form.get("note", "")[:L.MAX_NOTE], source="console", now=now)
            self.flash(ws, "ok", "highlight marked")
            return "/control"
        if cmd not in E.COMMANDS:
            raise ValueError("unknown command")
        arg: Any = None
        if cmd == "start":
            arg = {"segment": form.get("segment", "")}
            if form.get("number", "").strip():
                arg["number"] = int(form["number"])
        elif cmd in ("arm", "goto", "score"):
            raw = form.get("arg", "").strip()
            arg = int(raw) if raw else None
            if cmd != "arm" and arg is None:
                raise ValueError(f"{cmd}: a number is needed")
        _, recs = rt.command(cmd, arg, source="console", now=now)
        events = ", ".join(sorted({str(r.get("event")) for r in recs})) or "no change"
        self.flash(ws, "ok", f"{cmd}: {events}")
        return "/control"

    # ------------------------------------------------------------------------------------------- ticker
    def _guide(self, now: float) -> List[str]:
        sched, _ = self.schedule()
        return sched.guide_lines(now) if sched else []

    def ticker_page(self, ws: WebSession) -> Response:
        now = self.clock()
        rows = self.store.load()
        trs = []
        for r in rows:
            end = r.get("end_epoch")
            state = ("expired" if end is not None and now >= float(end) else
                     "scheduled" if r.get("start_epoch") and now < float(r["start_epoch"]) else "active")
            acts = (self._button(ws, "/ticker/expire", "Expire now", {"id": r["id"]}, back="/ticker")
                    if state != "expired" and TK.kind_of(r) != "evergreen" else "")
            acts += self._button(ws, "/ticker/remove", "Remove", {"id": r["id"]}, "danger", "/ticker")
            trs.append(f"<tr><td>{esc(r['id'])}</td><td>{esc(TK.kind_of(r))}</td><td>{state}</td>"
                       f"<td>{esc(self._when(end) or 'no expiry')}</td><td>{esc(r.get('text'))}</td><td>{acts}</td></tr>")
        table = ("<table><tr><th>#</th><th>Kind</th><th>State</th><th>Until</th><th>Text</th><th></th></tr>"
                 + "".join(trs) + "</table>") if trs else "<p class='note'>No lines yet.</p>"
        guide = self._guide(now)
        house = TK.compose(rows, now, TK.TickerContext(phase=TK.HOUSE, guide=guide))
        live = TK.compose(rows, now, TK.TickerContext(phase=TK.LIVE, guide=guide))
        legacy = TK.legacy_lines(rows, now, guide)
        try:
            proposal, deferred = TK.load_proposal()
        except T.ContentError as exc:
            proposal, deferred = [], {}
            self.flash(ws, "err", f"proposal file refused: {exc}")
        adopted = {str(r.get("proposal_key")) for r in rows if r.get("proposal_key")}
        prop_rows = "".join(
            f"<tr><td><input type='checkbox' name='key' value='{esc(p.key)}' aria-label='adopt {esc(p.key)}'"
            f"{' disabled' if p.key in adopted else ''}></td><td>{esc(p.key)}</td><td>{esc(p.text)}</td>"
            f"<td>{esc('; '.join(p.confirm))}</td><td>{'adopted' if p.key in adopted else ''}</td></tr>"
            for p in proposal)
        deferred_list = "".join(f"<li>{esc(k)}: until {esc(v)}</li>" for k, v in deferred.items())
        kinds = "".join(f"<option>{k}</option>" for k in TK.KINDS if k != "performer")
        f = self._csrf(ws) + "<input type='hidden' name='back' value='/ticker'>"
        body = (f"<h2>Lines</h2>{table}"
                f"<h2>Add a line</h2><form method='post' action='/ticker/add'>{f}"
                f"<label>Kind <select name='kind'>{kinds}</select></label>"
                f"<label>Text <input name='text' maxlength='140' size='60' required></label>"
                "<label>Until (YYYY-MM-DD HH:MM, needed for announcements and promos) <input name='until'></label>"
                "<label>Sponsor: every N lines <input type='number' name='every' min='2' max='20'></label>"
                "<button>Add</button></form>"
                "<p class='note'>Performer lines need the performer's opt-in reference: use the terminal "
                "(<code>ticker performer</code>).</p>"
                f"<h2>Preview</h2><p>Between sets:</p>{self._pre(f'{i}. {t}' for i, t in enumerate(house, 1))}"
                f"<p>During sets:</p>{self._pre(f'{i}. {t}' for i, t in enumerate(live, 1))}"
                f"<p>What Apply writes into the deployed ticker:</p>{self._pre(f'{i}. {t}' for i, t in enumerate(legacy, 1))}"
                f"<form method='post' action='/ticker/apply'>{f}"
                "<label><input type='checkbox' name='confirm' value='yes'> These lines are true and ready to go "
                "on air</label><button>Apply to the broadcast ticker</button></form>"
                + self._button(ws, "/ticker/restore", "Restore the previous ticker", {}, "danger", "/ticker") +
                f"<h2>Evergreen proposal</h2><form method='post' action='/ticker/adopt'>{f}"
                "<table><tr><th></th><th>Key</th><th>Line</th><th>Adopting confirms</th><th></th></tr>"
                f"{prop_rows}</table><button>Adopt the ticked lines</button></form>"
                f"<p class='note'>Deferred until they are true:</p><ul>{deferred_list}</ul>")
        return self.page("Ticker", body, ws)

    def _local(self, text: str) -> float:
        try:
            return datetime.strptime(text.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=self.tz).timestamp()
        except ValueError:
            raise ValueError("write the time as YYYY-MM-DD HH:MM") from None

    def do_ticker_add(self, form: Dict[str, str], ws: WebSession) -> str:
        kind = form.get("kind", "")
        if kind not in TK.KINDS or kind == "performer":
            raise ValueError("choose a kind")
        end = self._local(form["until"]) if form.get("until", "").strip() else None
        every = int(form["every"]) if form.get("every", "").strip() else None
        self.s.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        row = self.store.add_entry(kind, form.get("text", ""), end=end, every=every if kind == "sponsor" else None,
                                   now=self.clock())
        self.flash(ws, "ok", f"added {row['kind']} line {row['id']}. Nothing is on air until you press Apply.")
        return "/ticker"

    def do_ticker_remove(self, form: Dict[str, str], ws: WebSession) -> str:
        self.flash(ws, "ok", "removed" if self.store.remove(form.get("id", "")) else "no such line")
        return "/ticker"

    def do_ticker_expire(self, form: Dict[str, str], ws: WebSession) -> str:
        self.flash(ws, "ok", "expired" if self.store.expire(form.get("id", ""), self.clock()) else "no such line")
        return "/ticker"

    def do_ticker_adopt(self, form: Dict[str, str], ws: WebSession) -> str:
        keys = [k for k in form.get("key", "").split("\n") if k]
        if not keys:
            raise ValueError("tick at least one line")
        self.s.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        out = TK.adopt(self.store, keys, now=self.clock())
        self.flash(ws, "ok", "; ".join(f"{k}: {o}" for k, o in out) + ". Nothing is on air until you press Apply.")
        return "/ticker"

    def do_ticker_apply(self, form: Dict[str, str], ws: WebSession) -> str:
        if form.get("confirm") != "yes":
            raise ValueError("tick the box to confirm the lines are true and ready")
        now = self.clock()
        res = TK.apply_legacy(self.s.ticker_path, TK.legacy_lines(self.store.load(), now, self._guide(now)),
                              self.s.root / "ticker-backups", self.s.home, now=now)
        self.flash(ws, "ok", (f"wrote {len(res.lines)} lines; the broadcast shows them within 2 s"
                              if res.changed else "unchanged: the ticker already has these lines"))
        return "/ticker"

    def do_ticker_restore(self, form: Dict[str, str], ws: WebSession) -> str:
        src = TK.restore_legacy(self.s.ticker_path, self.s.root / "ticker-backups", self.s.home)
        self.flash(ws, "ok", f"restored the ticker lines from {Path(src).name}")
        return "/ticker"

    # ----------------------------------------------------------------------------------------- packages
    def _incoming(self) -> List[Tuple[str, str]]:
        out = []
        try:
            entries = sorted(self.s.incoming.iterdir())
        except OSError:
            return out
        for p in entries:
            if p.is_symlink() or not p.is_dir() or not NAME.fullmatch(p.name):
                continue
            kind = ("package" if (p / P.MANIFEST).is_file() else
                    "dec11" if (p / "MANIFEST.json").is_file() else "")
            if kind:
                out.append((p.name, kind))
        return out

    def _folder(self, name: str) -> Path:
        if not NAME.fullmatch(name or ""):
            raise ValueError("choose a folder")
        p = self.s.incoming / name
        if p.is_symlink() or not p.is_dir():
            raise ValueError("no such folder in incoming")
        return p

    def packages_page(self, ws: WebSession) -> Response:
        try:
            active = self.runtime().show().package
            active_line = f"{active.id} for {active.date.isoformat()} (fingerprint {active.fingerprint[:12]})"
        except (CommandRefused, T.ContentError) as exc:
            active_line = str(exc)
        rows = []
        dec11 = []
        for name, kind in self._incoming():
            if kind == "dec11":
                dec11.append(name)
                rows.append(f"<tr><td>{esc(name)}</td><td>Dec 11 format: convert it below</td><td></td></tr>")
                continue
            ready, lines = self.checks.get(name, (None, []))
            state = "not checked" if ready is None else "READY" if ready else "NOT READY"
            acts = self._button(ws, "/packages/check", "Check", {"name": name}, back="/packages")
            if ready:
                acts += self._button(ws, "/packages/load", "Load", {"name": name}, back="/packages")
            detail = self._pre(lines) if lines else ""
            rows.append(f"<tr><td>{esc(name)}</td><td>{state}{detail}</td><td>{acts}</td></tr>")
        table = ("<table><tr><th>Folder</th><th>Check</th><th></th></tr>" + "".join(rows) + "</table>"
                 if rows else f"<p class='note'>No packages in {esc(self.s.incoming)}. Copy a checked package folder "
                              "there (see docs/runbooks/WEEKLY_PROGRAMMING.md).</p>")
        f = self._csrf(ws) + "<input type='hidden' name='back' value='/packages'>"
        src = "".join(f"<option>{esc(n)}</option>" for n in dec11)
        rights = "".join(f"<option>{r}</option>" for r in P.RIGHTS)
        convert = (f"<h2>Convert a Dec 11 package</h2><form method='post' action='/packages/convert'>{f}"
                   f"<label>Source <select name='source'>{src}</select></label>"
                   "<label>New folder name <input name='output' pattern='[a-z0-9][a-z0-9._\\-]{0,63}' required></label>"
                   "<label>Rights cleared by <input name='cleared_by' maxlength='80' required></label>"
                   "<label>Rights statement <input name='statement' maxlength='300' size='60' required></label>"
                   f"<label>Rights <select name='rights'>{rights}</select></label>"
                   "<label>Licence (for licensed media) <input name='license' maxlength='200'></label>"
                   "<label>Show date (YYYY-MM-DD, optional) <input name='date'></label>"
                   "<label>Pick (optional, e.g. roasts=1-6) <input name='pick' maxlength='200'></label>"
                   "<button>Convert</button></form>") if dec11 else ""
        body = (f"<p>Active package: {esc(active_line)}</p><h2>Incoming</h2>{table}{convert}"
                "<p class='note'>Blind segments are listed by number only. There is no picture preview here: the "
                "curator checks pictures with <code>weekly preview</code> on their own computer.</p>")
        return self.page("Packages", body, ws)

    def do_check(self, form: Dict[str, str], ws: WebSession) -> str:
        name = form.get("name", "")
        sched, _ = self.schedule()
        self.checks[name] = W.check(self._folder(name), sched)
        return "/packages"

    def do_load(self, form: Dict[str, str], ws: WebSession) -> str:
        lines = self.runtime().load_package(self._folder(form.get("name", "")), self.clock())
        self.flash(ws, "ok", "loaded:\n" + "\n".join(lines))
        return "/packages"

    def do_convert(self, form: Dict[str, str], ws: WebSession) -> str:
        src = self._folder(form.get("source", ""))
        out_name = form.get("output", "")
        if not NAME.fullmatch(out_name):
            raise ValueError("the new folder name is lowercase letters, digits, '.', '_' and '-'")
        pick = CV.parse_pick([p for p in re.split(r"[\s;]+", form.get("pick", "")) if p]) if form.get("pick") else None
        show_date = date.fromisoformat(form["date"]) if form.get("date", "").strip() else None
        _, report = CV.convert(src, self.s.incoming / out_name, cleared_by=form.get("cleared_by", ""),
                               statement=form.get("statement", ""), rights=form.get("rights", ""),
                               license_=form.get("license", ""), show_date=show_date, pick=pick)
        self.flash(ws, "ok", "\n".join(report))
        return "/packages"

    # ----------------------------------------------------------------------------------------- schedule
    def schedule_page(self, ws: WebSession) -> Response:
        sched, note = self.schedule()
        f = self._csrf(ws) + "<input type='hidden' name='back' value='/schedule'>"
        if not self.s.schedule_path.exists():
            body = (f"<p>{esc(note)}</p>"
                    + self._button(ws, "/schedule/default", "Create the Friday schedule (8:50 PM to After Hours)",
                                   back="/schedule"))
            return self.page("Schedule", body, ws)
        try:
            data = json.loads(self.s.schedule_path.read_text())
        except (OSError, ValueError):
            data = {}
        rows = []
        for i, b in enumerate(data.get("blocks") or []):
            rows.append(
                f"<tr><td>{esc(b.get('id'))}</td><td><input name='title_{i}' value='{esc(b.get('title'))}' "
                f"maxlength='48' aria-label='title'></td><td>{esc(b.get('kind', 'segment'))}"
                f"{(' / ' + esc(b.get('segment'))) if b.get('segment') else ''}</td>"
                f"<td><input name='days_{i}' value='{esc(','.join(b.get('weekdays') or []))}' size='14' "
                "aria-label='weekdays'></td>"
                f"<td><input name='start_{i}' value='{esc(b.get('start'))}' size='5' aria-label='start'></td>"
                f"<td><input name='end_{i}' value='{esc(b.get('end') or '')}' size='5' aria-label='end'></td>"
                f"<td><label><input type='checkbox' name='drop_{i}' value='1'> remove</label></td></tr>")
        notes: List[str] = []
        try:
            active = self.runtime().show().package
            ok, lines = W.check(active.root, sched) if sched else (False, [])
            notes = lines[len(P.summary_lines(active)):-1] if ok else lines
        except (CommandRefused, T.ContentError):
            notes = ["no package loaded: segment lengths are compared with their slots once one is loaded"]
        guide = sched.guide_lines(self.clock()) if sched else [note]
        body = (f"<form method='post' action='/schedule/save'>{f}<table><tr><th>Block</th><th>Title</th>"
                "<th>Kind</th><th>Weekdays</th><th>Start</th><th>End</th><th></th></tr>" + "".join(rows) +
                "</table><h2>Add a block</h2><label>Id <input name='new_id' pattern='[a-z0-9][a-z0-9\\-]{0,31}'></label>"
                "<label>Title <input name='new_title' maxlength='48'></label>"
                "<label>Kind <select name='new_kind'>" + "".join(f"<option>{k}</option>" for k in S.KINDS if k != "adhoc")
                + "</select></label><label>Package segment (for a segment block) <input name='new_segment'></label>"
                "<label>Weekdays <input name='new_days' placeholder='fri'></label>"
                "<label>Start <input name='new_start' placeholder='21:00'></label>"
                "<label>End <input name='new_end' placeholder='21:15'></label>"
                "<button>Save the schedule</button></form>"
                f"<h2>Coming up</h2>{self._pre(guide)}<h2>Segment lengths</h2>{self._pre(notes or ['-'])}"
                "<p class='note'>The schedule says what should be on. It grants nothing: the show must be armed "
                "and the stage public before anything starts.</p>")
        return self.page("Schedule", body, ws)

    def _save_schedule(self, data: Dict[str, Any]) -> None:
        S.ProgramSchedule.from_dict(data, self._show_schedule())          # refuse before writing anything
        path = self.s.schedule_path
        if path.exists():
            stamp = datetime.fromtimestamp(self.clock(), self.tz).strftime("%Y%m%dT%H%M%S")
            _write_private_json(self.s.root / "schedule-backups" / f"program_schedule-{stamp}.json",
                                json.loads(path.read_text()))
        _write_private_json(path, data)

    def do_schedule_default(self, form: Dict[str, str], ws: WebSession) -> str:
        if self.s.schedule_path.exists():
            raise ValueError("a schedule exists already")
        self._save_schedule(json.loads(json.dumps(S.FRIDAY_DEFAULT)))
        self.flash(ws, "ok", "created the Friday schedule")
        return "/schedule"

    def do_schedule_save(self, form: Dict[str, str], ws: WebSession) -> str:
        data = json.loads(self.s.schedule_path.read_text())
        blocks = []
        for i, b in enumerate(data.get("blocks") or []):
            if form.get(f"drop_{i}") == "1":
                continue
            b = dict(b)
            b["title"] = form.get(f"title_{i}", b.get("title"))
            b["weekdays"] = [d.strip() for d in form.get(f"days_{i}", "").split(",") if d.strip()]
            b["start"] = form.get(f"start_{i}", b.get("start")).strip()
            b["end"] = form.get(f"end_{i}", "").strip() or None
            blocks.append(b)
        if form.get("new_id", "").strip():
            nb: Dict[str, Any] = {"id": form["new_id"].strip(), "title": form.get("new_title", "").strip(),
                                  "kind": form.get("new_kind", "segment"),
                                  "weekdays": [d.strip() for d in form.get("new_days", "").split(",") if d.strip()],
                                  "start": form.get("new_start", "").strip(), "end": form.get("new_end", "").strip() or None}
            if form.get("new_segment", "").strip():
                nb["segment"] = form["new_segment"].strip()
            blocks.append(nb)
        data["blocks"] = blocks
        self._save_schedule(data)
        self.flash(ws, "ok", "schedule saved (the previous one is in schedule-backups)")
        return "/schedule"

    # ------------------------------------------------------------------------------------------ exports
    def _nights(self) -> List[str]:
        try:
            return sorted((p.stem for p in (self.s.root / "ledger").glob("*.jsonl") if NIGHT.fullmatch(p.stem)),
                          reverse=True)
        except OSError:
            return []

    def exports_page(self, ws: WebSession) -> Response:
        nights = "".join(f"<li><a href='/exports/night?n={esc(n)}'>{esc(n)}</a></li>" for n in self._nights())
        try:
            files = sorted(p.name for p in self.s.exports.glob("*.json") if EXPORT_NAME.fullmatch(p.name))
        except OSError:
            files = []
        links = "".join(f"<li><a href='/exports/file?name={urllib.parse.quote(n)}'>{esc(n)}</a></li>" for n in files)
        body = (f"<h2>Nights</h2><ul>{nights or '<li>none yet</li>'}</ul>"
                f"<h2>Export files</h2><ul>{links or '<li>none yet</li>'}</ul>"
                "<p class='note'>Exports stay on this machine (mode 600). Times show when material was performed "
                "on this broadcast; they do not establish authorship, a first performance or copyright.</p>")
        return self.page("Exports", body, ws)

    def night_page(self, ws: WebSession, night: str) -> Response:
        if not NIGHT.fullmatch(night) or night not in self._nights():
            return Response.text(404, "no such night\n")
        recs = L.read(self.s.root / "ledger" / f"{night}.jsonl")
        rows = []
        for iv in L.intervals(recs):
            rows.append(f"<tr><td>{esc(datetime.fromtimestamp(iv['start'], self.tz).strftime('%H:%M:%S'))}</td>"
                        f"<td>{iv['end'] - iv['start']:.0f} s</td><td>{esc(iv['segment'])}</td>"
                        f"<td>{esc(iv['number'] if iv['number'] is not None else '-')}</td><td>{esc(iv['kind'] or '')}</td>"
                        f"<td>{len(iv['highlights'])}</td><td>{len(iv['commands'])}</td></tr>")
        sessions = sorted({str(r["session"]) for r in recs if r.get("session")})
        opts = "".join(f"<option>{esc(s)}</option>" for s in sessions)
        f = self._csrf(ws) + f"<input type='hidden' name='back' value='/exports/night?n={esc(night)}'>"
        body = ("<table><tr><th>From</th><th>For</th><th>Segment</th><th>No.</th><th>Kind</th><th>Highlights</th>"
                "<th>Commands</th></tr>" + "".join(rows) + "</table>"
                f"<h2>Make the material export</h2><form method='post' action='/exports/make'>{f}"
                f"<input type='hidden' name='night' value='{esc(night)}'><label>Session <select name='session'>{opts}"
                "</select></label><label>Performer's archival consent reference (leave empty for times only) "
                "<input name='consent' maxlength='120' size='50'></label><button>Make export</button></form>")
        return self.page(f"Night of {night}", body, ws)

    def do_export(self, form: Dict[str, str], ws: WebSession) -> str:
        night, session = form.get("night", ""), form.get("session", "")
        if not NIGHT.fullmatch(night) or night not in self._nights() or not NAME.fullmatch(session):
            raise ValueError("choose a night and a session")
        recs = L.read(self.s.root / "ledger" / f"{night}.jsonl")
        mine = [r for r in recs if r.get("session") == session]
        pkg_id = next((r.get("package") for r in mine if r.get("package")), None)
        show = self.runtime().show()
        if pkg_id is not None and pkg_id != show.package.id:
            raise ValueError(f"that night used package {pkg_id}; load it before exporting")
        ivs = L.intervals(mine)
        caps = L.read_captions(self.s.captions_path, ivs[0]["start"], ivs[-1]["end"]) \
            if ivs and self.s.captions_path.exists() else []
        consent = form.get("consent", "").strip()
        data = L.export(recs, show, caps, session=session, consent=consent)
        name = f"{night}-{session}{'-words' if data['words_included'] else ''}.json"
        L.write_private(self.s.exports / name, data)
        self.flash(ws, "ok", f"wrote {name}: {len(data['entries'])} entries, "
                             f"{'words included' if data['words_included'] else 'times only'}")
        return f"/exports/night?n={night}"

    def export_file(self, name: str) -> Response:
        if not EXPORT_NAME.fullmatch(name):
            return Response.text(404, "not found\n")
        p = self.s.exports / name
        if p.is_symlink() or not p.is_file():
            return Response.text(404, "not found\n")
        return Response(200, p.read_bytes(), "application/json",
                        [("Content-Disposition", f"attachment; filename=\"{name}\"")])


# ---------------------------------------------------------------------------------------------------- server
def make_handler(app: ConsoleApp):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "box2-programming"
        sys_version = ""

        def log_message(self, *a):        # no request logs: cookies and forms stay out of the journal
            pass

        def _serve(self, method: str) -> None:
            url = urllib.parse.urlsplit(self.path)
            n = int(self.headers.get("Content-Length", "0") or 0)
            if n > MAX_BODY:
                return self._write(Response.text(413, "too large\n"))
            body = self.rfile.read(n) if n else b""
            req = Request(method, url.path, dict(urllib.parse.parse_qsl(url.query)),
                          {k.lower(): v for k, v in self.headers.items()}, body, self.client_address[0])
            try:
                resp = app.handle(req)
            except Exception:                 # never show a traceback to the browser
                resp = Response.text(500, "internal error\n")
            self._write(resp)

        def _write(self, r: Response) -> None:
            self.send_response(r.status)
            self.send_header("Content-Type", r.ctype)
            self.send_header("Content-Length", str(len(r.body)))
            for k, v in SECURITY_HEADERS:
                self.send_header(k, v)
            if app.s.tls:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            for k, v in r.headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(r.body)

        def do_GET(self):
            self._serve("GET")

        def do_POST(self):
            self._serve("POST")

    return Handler


def serve(app: ConsoleApp, tls_cert: Optional[str] = None, tls_key: Optional[str] = None) -> http.server.ThreadingHTTPServer:
    fam = http.server.ThreadingHTTPServer
    srv = fam((app.s.bind, app.s.port), make_handler(app))
    srv.daemon_threads = True
    if tls_cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(tls_cert, tls_key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    if app.s.port == 0:
        app.s.port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.console",
                                 description="Box2 programming console (offline candidate)")
    ap.add_argument("--root", default=str(R.default_root()))
    ap.add_argument("--home", default=os.environ.get("BOX2_HOME_DIR", str(Path.home())))
    ap.add_argument("--password-file", help="e.g. the Director Console's console_auth.json (same format)")
    ap.add_argument("cmd", nargs="?", default="serve", choices=("serve", "password"))
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--allow-lan", action="store_true")
    ap.add_argument("--insecure-lan", action="store_true", help="with --allow-lan: serve the network without TLS")
    ap.add_argument("--tls-cert")
    ap.add_argument("--tls-key")
    ap.add_argument("--display-port", type=int, default=8766)
    ap.add_argument("--captions", help="captions.jsonl for exports (default: ~/clips/captions.jsonl)")
    a = ap.parse_args(argv)
    st = Settings(Path(a.root), Path(a.home), a.port, a.bind, bool(a.tls_cert),
                  Path(a.password_file) if a.password_file else None, a.display_port,
                  Path(a.captions) if a.captions else None)
    if a.cmd == "password":
        p1 = getpass.getpass("New console password: ")
        if p1 != getpass.getpass("Again: "):
            print("refused: the two entries differ", file=sys.stderr)
            return 2
        try:
            set_password(st.auth_path, p1)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        print(f"password set in {st.auth_path} (mode 600); every browser is signed out")
        return 0
    try:
        loopback = ipaddress.ip_address(a.bind).is_loopback
    except ValueError:
        loopback = a.bind == "localhost"
    if not loopback:
        if not a.allow_lan:
            print("refused: serving the console on the network needs --allow-lan (and the owner's approval)",
                  file=sys.stderr)
            return 2
        if not a.tls_cert and not a.insecure_lan:
            print("refused: on the network the console needs TLS (--tls-cert and --tls-key) or --insecure-lan",
                  file=sys.stderr)
            return 2
    if not PasswordFile(st.auth_path).configured():
        print("refused: set the password first: python3 -m tools.programming.console password", file=sys.stderr)
        return 2
    serve(ConsoleApp(st), a.tls_cert, a.tls_key)
    print(f"programming console on {'https' if a.tls_cert else 'http'}://{a.bind}:{a.port}/ (Ctrl-C stops it)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
