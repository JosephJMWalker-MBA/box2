"""Box2 Control Center: one signed-in page for running the venue, hosted on the Jetson (offline candidate).

It brings together what today takes the Director Console, the programming console and Terminal commands:

* **Broadcast**: the installed Director Console's own status, room and schedule controls, public-stage
  confirmations, rehearsals, public recording and (in versions that have it) the show card;
* **Camera**: who the camera follows, what it is framing and why, the configured presets (read only);
* **Sound**: microphone level and gate, music on/off/automatic, next track, volumes, on-stage music, local
  sources, captions;
* **Programming**: show control, ticker, weekly packages (with uploads), schedule (programming console pages);
* **Recordings and exports**: sessions, transcripts, clips, the program-event material export;
* **Stage screens**: pairing, keys, health;
* **System**: installed version and what it supports, service and stream health, the Jetson's load, recent
  activity.

Rules it keeps:

* It decides nothing about what is on air. Room camera, room microphone and public-stage authority stay with the
  installed command layer and its authority kernel (the Director Console's own code). Programming grants nothing.
* Every control runs the installed version's own code or command, with a fixed argument list
  (:mod:`tools.control_center.actions`); a control the installed version lacks is shown as not available.
* A change is shown as *requested*, then *confirmed* only when the running broadcast reports it.
* No restarts, installs, rollbacks, camera presets or network changes: those follow their own procedures.
* Blind segments stay concealed: numbers and counts only, no picture previews, no member names in uploads.

Security is the Director Console's design: the same owner password file (scrypt), server-side sessions
(30 minutes idle, 12 hours at most), a CSRF token on every change plus an Origin check, login rate limits, a
Host allow-list, no-store, a strict content security policy, and every change written to the audit log. It
binds to 127.0.0.1; the office reaches it through an SSH tunnel, or on the network only with TLS and the
owner's approval.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import re
import secrets
import socket
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from tools.programming import console as K
from tools.programming import endpoints as EP
from tools.programming import package as P

from . import actions as A
from . import changes as CH
from . import diagnostics as DG
from . import features as FT
from . import history as HS
from . import live as LV
from . import preview as PV
from . import quick as QK
from . import uploads as U
from . import audience_pages as AP
from . import maintenance_pages as MP
from . import review_pages as RP
from . import workspace_pages as WP
from .director import DirectorBridge
from .installed import Installed, capability_report, scrub

esc = K.esc
STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = {"cc.css": "text/css; charset=utf-8", "cc.js": "text/javascript; charset=utf-8"}
COOKIE = "box2_control"
LOGIN_COOKIE = "box2_control_login"
MAX_BODY = 64 * 1024
SECURITY_HEADERS = (
    ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "media-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; "
                                "base-uri 'none'"),
    ("X-Frame-Options", "DENY"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cache-Control", "no-store"),
)
NAV: Tuple[Tuple[str, Tuple[Tuple[str, str], ...]], ...] = (
    ("On air", (("/", "Overview"), ("/broadcast", "Broadcast"), ("/camera", "Camera"), ("/audio", "Sound"))),
    ("Programming", (("/control", "Show control"), ("/workspace", "Production workspace"), ("/ticker", "Ticker"),
                     ("/packages", "Media and packages"), ("/schedule", "Schedule"), ("/audience", "Audience"))),
    ("After the show", (("/sessions", "Recordings"), ("/exports", "Material exports"), ("/review", "Material review"))),
    ("Venue", (("/screens", "Stage screens"), ("/maintenance", "Maintenance"), ("/system", "System"),
               ("/performance", "Performance"), ("/connected", "What's connected"))),
)
AREAS = (
    ("/broadcast", "Broadcast", "Standby, private room, nightly schedule, going public, rehearsals, recording."),
    ("/camera", "Camera", "Who the camera follows, what it frames and why, the NVR check."),
    ("/audio", "Sound", "Microphone, music, volumes, on-stage music and captions."),
    ("/control", "Show control", "Arm the show and run Newsroom, Roasts, Picture This and Improv Arena."),
    ("/ticker", "Ticker", "Announcements, sponsorships, promotions and the old ticker list."),
    ("/workspace", "Production workspace", "Prepare next week's show: stories, pictures, videos, sounds, breaks, "
                                           "templates and private rehearsal."),
    ("/packages", "Media and packages", "Upload, check and load this week's media."),
    ("/schedule", "Schedule", "The Friday format and the nightly show window."),
    ("/audience", "Audience", "Reactions, topic suggestions, votes, extension requests and King of the Heckle: "
                              "you approve everything."),
    ("/sessions", "Recordings", "Sessions, transcripts, highlights and exports."),
    ("/exports", "Material exports", "Clips and the night's material for later mining."),
    ("/review", "Material review", "Go through the night's suggested moments, keep the best, download them for "
                                  "Big Joke."),
    ("/screens", "Stage screens", "Pair the Apple TV and other stage screens; their health."),
    ("/maintenance", "Maintenance", "Plan a closure, put the broadcast in the safe hold, give the closed nights to the "
                                    "booking site, return to the schedule."),
    ("/system", "System", "Installed version, stream health, the Jetson's load and recent activity."),
    ("/performance", "Performance", "The Jetson's load and the broadcast's frame rate over the last day; "
                                    "the diagnostic report."),
    ("/connected", "What's connected", "Which controls act on the broadcast now, which are saved only, and which "
                                       "wait for an integration."),
)
TITLES = {"Control": "Show control", "Packages": "Media and packages", "Exports": "Material exports",
          "Status": "Broadcast", "Sessions": "Recordings"}
PROG_GET = ("/control", "/ticker", "/packages", "/schedule", "/exports", "/exports/night", "/exports/file")
PROG_POST = ("/control", "/ticker/add", "/ticker/remove", "/ticker/expire", "/ticker/adopt", "/ticker/apply",
             "/ticker/restore", "/packages/check", "/packages/load", "/packages/convert", "/schedule/save",
             "/schedule/default", "/exports/make")
AREA_BACK = {"audio": "/audio", "camera": "/camera", "ticker": "/ticker", "recordings": "/exports",
             "system": "/system"}
PAGE_PATHS = {p for _, items in NAV for p, _ in items} | {"/clips", "/quick"}
# Director Console buttons offered as quick controls: their own code decides and confirms them.
DASH_LABELS = {"standby": "Standby", "private": "Private room", "auto": "Nightly schedule",
               "restore-standby": "End everything, standby"}


# ------------------------------------------------------------------------------------------- request/response
@dataclass
class Request:
    method: str
    path: str
    query: Dict[str, List[str]]
    headers: Dict[str, str]
    body: bytes = b""
    client: str = "127.0.0.1"

    def q(self, name: str, default: str = "") -> str:
        return (self.query.get(name) or [default])[0]

    def cookie(self, name: str) -> Optional[str]:
        for part in self.headers.get("cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return None

    def form(self) -> Dict[str, str]:
        if self.headers.get("content-type", "").startswith("application/json"):
            try:
                data = json.loads(self.body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return {}
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        out: Dict[str, str] = {}
        for k, v in urllib.parse.parse_qsl(self.body.decode("utf-8", "replace"), keep_blank_values=True,
                                           max_num_fields=200):
            out[k] = (out[k] + "\n" + v) if k in out else v     # repeated fields (ticked boxes), as K1 reads them
        return out

    def wants_json(self) -> bool:
        return "application/json" in self.headers.get("accept", "")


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
    def redirect(cls, to: str, headers: Sequence[Tuple[str, str]] = ()) -> "Response":
        return cls(303, b"", "text/plain; charset=utf-8", [("Location", to), *headers])

    @classmethod
    def text(cls, status: int, text: str) -> "Response":
        return cls(status, text.encode("utf-8"), "text/plain; charset=utf-8")

    @classmethod
    def json(cls, value: Any, status: int = 200) -> "Response":
        return cls(status, json.dumps(value, default=str).encode("utf-8"), "application/json")


def convert(r: Any) -> Response:
    """The Director Console's and the programming console's responses, as one type."""
    if isinstance(r, Response):
        return r
    if hasattr(r, "content_type"):
        return Response(r.status, r.body, r.content_type, list(r.headers), getattr(r, "file", None),
                        getattr(r, "file_range", None), getattr(r, "cleanup", None))
    return Response(r.status, r.body, r.ctype, list(r.headers))


def safe_back(back: str, default: str) -> str:
    if not back or not back.startswith("/") or back.startswith("//") or "\\" in back or len(back) > 300:
        return default
    return back


# ----------------------------------------------------------------------------------------------- settings
@dataclass
class Settings:
    root: Path                              # the programming folder (packages, schedule, ticker lines, screens)
    home: Path                              # the owner's home folder (default caption log location)
    bind: str = "127.0.0.1"
    port: int = 8780
    tls_cert: str = ""
    tls_key: str = ""
    insecure_lan: bool = False
    allowed_hosts: Tuple[str, ...] = ()
    password_file: Optional[Path] = None    # default: the Director Console's console_auth.json
    display_port: int = 8766
    upload_max_mb: int = 2048
    timezone: str = "America/New_York"
    captions: Optional[Path] = None

    @property
    def tls(self) -> bool:
        return bool(self.tls_cert and self.tls_key)

    def loopback(self) -> bool:
        try:
            return ipaddress.ip_address(self.bind).is_loopback
        except ValueError:
            return self.bind == "localhost"

    def startup_problem(self, allow_lan: bool) -> Optional[str]:
        if self.loopback():
            return None
        if not allow_lan:
            return ("refused: the Control Center listens on this Jetson only (127.0.0.1). Reach it from the office "
                    "through an SSH tunnel; listening on the network needs --allow-lan, TLS and the owner's approval.")
        if not self.tls and not self.insecure_lan:
            return "refused: on the network the Control Center needs TLS (--tls-cert and --tls-key) or --insecure-lan"
        if self.tls and not (Path(self.tls_cert).expanduser().is_file() and Path(self.tls_key).expanduser().is_file()):
            return "refused: --tls-cert or --tls-key is not a readable file"
        return None


# --------------------------------------------------------------------------------------- programming pages
class ProgrammingPart(K.ConsoleApp):
    """The programming console's pages and actions, drawn inside the Control Center."""

    def __init__(self, cc: "ControlCenter", settings: K.Settings, clock: Callable[[], float]):
        super().__init__(settings, clock)
        self.cc = cc

    def page(self, title: str, body: str, ws: K.WebSession) -> K.Response:
        title = TITLES.get(title, title)
        body = body + self.cc.extras(title, ws)
        return K.Response(200, self.cc.render_doc(title, body, ws, heading=True).encode())

    def _show_schedule(self) -> Any:
        """The installed version's show window, not the repository's."""
        try:
            return self.cc.inst.authority_mod.ShowSchedule.from_config(self.cc.paths.cfg())
        except Exception:
            return None


# ------------------------------------------------------------------------------------------------ the app
class ControlCenter:
    def __init__(self, settings: Settings, inst: Installed, clock: Callable[[], float] = time.time):
        self.s, self.inst, self.clock = settings, inst, clock
        self.tz = ZoneInfo(settings.timezone)
        self.paths = inst.paths()
        self.passwords = K.PasswordFile(settings.password_file or self.paths.console_secret)
        self.sessions = K.Sessions(clock)
        self.limiter = K.LoginLimiter(clock)
        self.audit_log = inst.authority_mod.AuditLog(self.paths.audit)
        self.local = threading.local()
        self.upload_lock = threading.Lock()
        self.director = DirectorBridge(
            inst, lambda t, b, ws, fl: self.render_doc(TITLES.get(t, t), b, ws, fl, installed_js=True), clock)
        self.prog = ProgrammingPart(self, K.Settings(
            root=settings.root, home=settings.home, port=settings.port, bind=settings.bind, tls=settings.tls,
            password_file=settings.password_file or self.paths.console_secret, display_port=settings.display_port,
            captions=settings.captions, timezone=settings.timezone, ticker_file=self.paths.ticker), clock)
        self.registry = EP.EndpointRegistry(settings.root / EP.ENDPOINTS_FILE, legacy_key=self._display_key())
        self.pairing = EP.Pairing(settings.root, self.registry, clock)
        self.changes = CH.ChangeTracker(LV.get_path, clock)
        self.live = LV.Live(inst, self.director.status, self.prog._status, self.screen_health, clock, tz=self.tz,
                            after=self._after_snapshot)
        self.quick = QK.QuickControls(settings.root / "control_center.json")
        # File times are wall-clock times, so the preview always uses the real clock.
        self.preview = PV.Preview(self._ring_dir, settings.root / "preview")
        self.cpu = HS.CpuMeter()
        self.history = HS.History(settings.root / "control_center_history.jsonl", self._history_sample, clock)
        self.started = clock()
        self.workspace = WP.Pages(self)
        self.review = RP.Pages(self)
        self.audience_pages = AP.Pages(self)
        self.maintenance = MP.Pages(self)

    # ------------------------------------------------------------------------------------------ derived state
    def _after_snapshot(self, snap: Dict[str, Any]) -> None:
        self.changes.observe(snap, bool(LV.get_path(snap, "stream.fresh")))
        snap["changes"] = self.changes.recent(8)

    def _ring_dir(self) -> Optional[str]:
        v = self.inst.read_json("status.json").get("clip_buffer")
        return v if isinstance(v, str) else None

    def _history_sample(self) -> Dict[str, Any]:
        snap = self.live.snapshot()
        sysx = snap.get("system") or {}
        return {"cpu_pct": self.cpu.read(), "mem_used_pct": sysx.get("mem_used_pct"), "temp_c": sysx.get("temp_c"),
                "load1": sysx.get("load1"), "disk_free_gb": sysx.get("disk_free_gb"),
                "stream_fps": LV.get_path(snap, "stream.fps") if LV.get_path(snap, "stream.fresh") else None,
                "stream_ok": bool(LV.get_path(snap, "stream.fresh")), "cc_rss_mb": HS.own_rss_mb()}

    def scrub_report(self, text: str) -> str:
        """The installed scrubber, plus this Jetson's folders and host name (a report may be shared)."""
        out = scrub(text)
        names = {str(self.inst.code): "<installed folder>", str(self.inst.state): "<installed state folder>",
                 str(self.s.root): "<programming folder>", str(self.s.home): "~"}
        for path in sorted(names, key=len, reverse=True):       # the longest first: they can nest
            if len(path.rstrip("/")) > 1:
                out = out.replace(path.rstrip("/"), names[path])
        host = socket.gethostname()
        if host and host not in ("localhost",) and len(host) > 2:
            out = re.sub(re.escape(host), "this-jetson", out, flags=re.IGNORECASE)
        return out

    def features(self, snap: Optional[Dict[str, Any]] = None) -> List[FT.Feature]:
        snap = snap if snap is not None else self._safe_snapshot()
        try:
            now = self.clock()
            rows = self.prog.store.load()
            saved = K.TK.legacy_lines(rows, now, self.prog._guide(now)) if rows else []
        except Exception:
            rows, saved = [], []
        tk = self._ticker_json()
        on_air = [str(m) for m in tk.get("messages") or []] if tk else None
        screens = snap.get("screens") or {}
        up = None if not screens else (bool(screens.get("running")) if "running" in screens else None)
        return FT.catalog(has=self.inst.has, ticker=FT.ticker_state(saved, on_air, bool(rows)), screens_up=up,
                          preview_ok=bool(self.preview.info().get("ok")),
                          show_card=LV.get_path(snap, "air.show_text") is not None)

    def feature_strip(self, path: str) -> str:
        if path in ("/", "/connected", "/login"):
            return ""
        try:
            items = [f for f in self.features() if f.page == path]
        except Exception:
            return ""
        if not items:
            return ""
        lis = "".join(f"<li>{FT.badge(f.state, esc)} {esc(f.name)}</li>" for f in items)
        return (f"<details class='states'><summary>What on this page acts on the broadcast "
                f"({esc(', '.join(sorted({FT.LABELS[f.state].lower() for f in items})))})</summary><ul>{lis}</ul>"
                "<p class='muted'><a href='/connected'>Everything, with reasons</a></p></details>")

    # ------------------------------------------------------------------------------------------ helpers
    def _display_key(self) -> Optional[str]:
        try:
            return (self.s.root / "display.key").read_text().strip() or None
        except OSError:
            return None

    def audit(self, event: str, **fields: Any) -> None:
        self.audit_log.record(event, origin="control_center", **fields)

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
            return True                      # an address literal cannot be a DNS-rebinding attack
        except ValueError:
            pass
        local = {"localhost", socket.gethostname().lower(), socket.gethostname().lower() + ".local"}
        return name in local or name in self.s.allowed_hosts

    @staticmethod
    def same_origin(req: Request) -> bool:
        host = req.headers.get("host", "")
        for header in ("origin", "referer"):
            value = req.headers.get(header)
            if value:
                parsed = urllib.parse.urlsplit(value)
                return parsed.netloc.lower() == host.lower() and parsed.scheme in ("http", "https")
        return True                          # stripped by privacy settings: the CSRF token still applies

    def cookie(self, name: str, value: str, max_age: Optional[int] = None, path: str = "/") -> Tuple[str, str]:
        c = f"{name}={value}; Path={path}; HttpOnly; SameSite=Strict"
        if self.s.tls:
            c += "; Secure"
        if max_age is not None:
            c += f"; Max-Age={max_age}"
        return ("Set-Cookie", c)

    def flash(self, ws: K.WebSession, kind: str, text: str) -> None:
        ws.flash.append((kind, text))
        del ws.flash[:-6]

    def when(self, epoch: Any) -> str:
        try:
            return datetime.fromtimestamp(float(epoch), self.tz).strftime("%a %b %d %I:%M %p").replace(" 0", " ")
        except (TypeError, ValueError, OverflowError, OSError):
            return "unknown"

    # ------------------------------------------------------------------------------------------ entry
    def session_for(self, req: Request) -> Tuple[Optional[str], Optional[K.WebSession]]:
        token = req.cookie(COOKIE)
        return token, self.sessions.get(token, self.passwords.signature())

    def handle(self, req: Request) -> Response:
        if not self.host_allowed(req.headers.get("host", "")):
            return Response.text(400, "Unknown host name. Use this device's address.")
        path = req.path
        if path == "/healthz":                      # liveness only (the service watchdog); says nothing else
            return Response(200, b"ok", "text/plain; charset=utf-8")
        if path.startswith("/static/"):
            return self.static(path[len("/static/"):])
        if path == "/favicon.ico":
            return Response(204)
        if not self.passwords.configured():
            body = ("<h1>Box2 Control Center</h1><p class='warn'>No owner password is set. On the Jetson run "
                    "<code>box2-stream console-password</code> (the Director Console's password; the Control "
                    "Center uses the same one), then reload this page.</p>")
            return Response(503, self.render_doc("Sign in", body, None).encode())
        if path == "/login":
            return self.login(req) if req.method == "POST" else self.login_page()
        token, ws = self.session_for(req)
        if ws is None:
            if req.wants_json() or path.startswith("/api/") or req.method != "GET":
                return Response.json({"ok": False, "message": "Sign in again."}, 401)
            return Response.redirect("/login")
        self.local.path = path
        if req.method == "POST":
            if not self.same_origin(req):
                return Response.text(403, "Request refused: it did not come from this Control Center.")
            form = req.form()
            supplied = req.headers.get("x-csrf-token") or form.get("csrf", "")
            if not hmac.compare_digest(supplied.encode(), ws.csrf.encode()):
                return Response.text(403, "Request refused: the page was out of date. Reload and try again.")
            if path == "/logout":
                self.sessions.destroy(token)
                self.audit("control_center_logout", client=req.client)
                return Response.redirect("/login", [self.cookie(COOKIE, "", 0)])
            return self.post(req, ws, token, form)
        if req.method != "GET":
            return Response.text(405, "Method not allowed")
        return self.get(req, ws)

    def static(self, name: str) -> Response:
        if name == "installed/console.js":
            p = self.inst.code / "console" / "console.js"
            return Response(200, p.read_bytes(), "text/javascript; charset=utf-8") if p.is_file() else \
                Response.text(404, "Not found")
        if name not in STATIC_FILES:
            return Response.text(404, "Not found")
        return Response(200, (STATIC / name).read_bytes(), STATIC_FILES[name])

    # ------------------------------------------------------------------------------------------ login
    def login_page(self, message: str = "", status: int = 200) -> Response:
        nonce = secrets.token_urlsafe(24)
        body = ("<h1>Box2 Control Center</h1>"
                + (f"<p class='warn' role='alert'>{esc(message)}</p>" if message else "")
                + "<form method='post' action='/login' class='card login'>"
                f"<input type='hidden' name='login_csrf' value='{esc(nonce)}'>"
                "<label for='password'>Owner password (the Director Console's)</label>"
                "<input id='password' name='password' type='password' autocomplete='current-password' required "
                "maxlength='1024' autofocus><button type='submit' class='primary'>Sign in</button></form>")
        return Response(status, self.render_doc("Sign in", body, None).encode(),
                        headers=[self.cookie(LOGIN_COOKIE, nonce, 600, "/login")])

    def login(self, req: Request) -> Response:
        wait = self.limiter.retry_after(req.client)
        if wait:
            self.audit("control_center_login_locked", client=req.client)
            r = self.login_page(f"Too many failed sign-ins. Try again in {wait // 60 + 1} minutes.", 429)
            r.headers.append(("Retry-After", str(wait)))
            return r
        form = req.form()
        nonce = req.cookie(LOGIN_COOKIE) or ""
        if not (self.same_origin(req) and nonce and
                hmac.compare_digest(nonce.encode(), form.get("login_csrf", "").encode())):
            return self.login_page("The sign-in page was out of date. Try again.", 403)
        if not self.passwords.verify(form.get("password", "")):
            self.limiter.failed(req.client)
            self.audit("control_center_login_failed", client=req.client)
            return self.login_page("Wrong password.", 401)
        self.limiter.succeeded(req.client)
        token, _ = self.sessions.create(self.passwords.signature())
        self.audit("control_center_login", client=req.client)
        return Response.redirect("/", [self.cookie(COOKIE, token), self.cookie(LOGIN_COOKIE, "", 0, "/login")])

    # ------------------------------------------------------------------------------------------ routing
    def get(self, req: Request, ws: K.WebSession) -> Response:
        path = req.path
        pages = {"/": self.overview, "/camera": self.camera_page, "/audio": self.audio_page,
                 "/screens": self.screens_page, "/system": self.system_page, "/clips": self.clips_page,
                 "/connected": self.connected_page, "/quick": self.quick_page}
        if path in pages:
            return pages[path](ws)
        if path == "/performance":
            return self.performance_page(ws, req.q("range", "1h"))
        if path == "/api/live":
            return Response.json(self.live.snapshot())
        if path == "/api/preview":
            return Response.json(self.preview.info())
        if path == "/preview.jpg":
            return self.preview_still()
        if path == "/preview.mp4":
            return self.preview_clip(req)
        if path == "/diagnostics.zip":
            return self.diagnostics(req)
        if path == "/api/status":                   # the installed console.js polls this on the Broadcast page
            return Response.json(self.director.status())
        if path == "/broadcast":
            return convert(self.director.dashboard(ws))
        if self.director.has_route("GET", path):
            return convert(self.director.get(ws, path, req.query, req.headers, req.client))
        if path in WP.GET_PATHS:
            return self.workspace.get(req, ws)
        if path in RP.GET_PATHS:
            return self.review.get(req, ws)
        if path in AP.GET_PATHS:
            return self.audience_pages.get(req, ws)
        if path in MP.GET_PATHS:
            return self.maintenance.get(req, ws)
        if path in PROG_GET:
            kreq = K.Request("GET", path, {k: v[0] for k, v in req.query.items() if v}, req.headers, b"", req.client)
            return convert(self.prog.get(kreq, ws))
        return Response.text(404, "Not found")

    def post(self, req: Request, ws: K.WebSession, token: Optional[str], form: Dict[str, str]) -> Response:
        path = req.path
        if path.startswith("/act/"):
            return self.do_action(path[len("/act/"):], form, ws, req)
        if path.startswith("/screens/"):
            return self.screens_post(path, form, ws, req)
        if path == "/quick/save":
            return self.quick_save(form, ws, req)
        if path in WP.POST_PATHS:
            return self.workspace.post(req, ws, form)
        if path in RP.POST_PATHS:
            return self.review.post(req, ws, form)
        if path in AP.POST_PATHS:
            return self.audience_pages.post(req, ws, form)
        if path in MP.POST_PATHS:
            return self.maintenance.post(req, ws, form)
        if self.director.has_route("POST", path):
            resp = convert(self.director.post(ws, token, path, req.headers, req.body, req.client, form))
            self.audit("control_center_console", action=path[:80], status=resp.status, client=req.client)
            name = path[len("/action/"):] if path.startswith("/action/") else ""
            if name in DASH_LABELS and resp.status < 400:
                self.changes.requested(f"{DASH_LABELS[name]} (the Director Console confirms it on Broadcast)", None)
            return resp
        if path in PROG_POST:
            before = len(ws.flash)
            resp = convert(self.prog.post(path, form, ws))
            ok = not any(k == "err" for k, _ in ws.flash[before:])
            self.audit("control_center_programming", action=path, ok=ok, client=req.client)
            return resp
        return Response.text(404, "Not found")

    def reply(self, req: Request, ws: K.WebSession, ok: bool, message: str, back: str,
              expect: Optional[Dict[str, Any]] = None, extra: Optional[Dict[str, Any]] = None) -> Response:
        if req.wants_json():
            return Response.json({"ok": ok, "message": message, "expect": expect, **(extra or {})}, 200 if ok else 409)
        self.flash(ws, "ok" if ok else "error", message)
        return Response.redirect(back)

    # ------------------------------------------------------------------------------------------ actions
    def do_action(self, name: str, form: Dict[str, str], ws: K.WebSession, req: Request) -> Response:
        action = A.ACTIONS.get(name)
        back = safe_back(form.get("back", ""), AREA_BACK.get(action.area, "/") if action else "/")
        try:
            argv = A.prepare(name, form, self.inst)
        except A.ActionError as exc:
            self.audit("control_center_command", action=name, ok=False, refused=str(exc)[:200], client=req.client)
            return self.reply(req, ws, False, str(exc), back)
        before = self.live.snapshot() if action.expect else {}
        result = self.inst.run(argv)
        self.audit("control_center_command", action=name, argv=argv, ok=result.ok, exit=result.code,
                   seconds=round(result.seconds, 2), client=req.client,
                   **{k: form.get(k, "")[:40] for k in action.audit_fields})
        expect = None
        if result.ok and action.expect:
            expect = dict(action.expect(form))
            expect["from"] = LV.get_path(before, expect["field"])
            expect["label"] = action.label
        message = result.message()
        if result.ok and expect is None:
            message += " (requested; this version does not report it back)" if action.area == "audio" else ""
        extra = None
        if result.ok:
            change = self.changes.requested(action.label, expect)
            extra = {"change": change.id}
        return self.reply(req, ws, result.ok, f"{action.label}: {message}", back, expect, extra)

    # ------------------------------------------------------------------------------------------ layout
    def render_doc(self, title: str, body: str, ws: Optional[K.WebSession], flash: Optional[List[Tuple[str, str]]] = None,
                   heading: bool = False, installed_js: bool = False) -> str:
        current = getattr(self.local, "path", "")
        if flash is None and ws is not None:
            flash = list(ws.flash)
            ws.flash.clear()
        notes = "".join(f"<p class='flash {'error' if k in ('err', 'error') else 'ok'}' role='status'>{esc(t)}</p>"
                        for k, t in (flash or []))
        head = (f"<meta name='csrf' content='{esc(ws.csrf)}'>" if ws is not None else "")
        scripts = "<script src='/static/cc.js' defer></script>" if ws is not None else ""
        if installed_js and ws is not None and (self.inst.code / "console" / "console.js").is_file():
            scripts = "<script src='/static/installed/console.js' defer></script>" + scripts
        if ws is None:
            return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
                    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
                    f"<title>{esc(title)} - Box2 Control Center</title><link rel='stylesheet' href='/static/cc.css'>"
                    f"</head><body class='bare'><main id='main'>{notes}{body}</main></body></html>")
        nav = []
        for group, items in NAV:
            links = "".join(
                f"<li><a href='{p}'{' aria-current=page' if self._is_current(p, current) else ''}>{esc(t)}</a></li>"
                for p, t in items)
            nav.append(f"<h2>{esc(group)}</h2><ul>{links}</ul>")
        sidebar = ("<nav class='side' aria-label='Control Center'><p class='brand'>BOX 2 Control</p>" + "".join(nav)
                   + f"<form method='post' action='/logout'><input type='hidden' name='csrf' value='{esc(ws.csrf)}'>"
                   "<button type='submit' class='link'>Sign out</button></form></nav>")
        snap = self._safe_snapshot()
        return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width, initial-scale=1'>"
                f"<title>{esc(title)} - Box2 Control Center</title>{head}"
                f"<link rel='stylesheet' href='/static/cc.css'>{scripts}</head>"
                f"<body{' data-installed-js' if installed_js else ''}"
                f"{'' if LV.get_path(snap, 'stream.fresh') else ' class=stream-old'}>"
                "<a class='skip' href='#main'>Skip to content</a><div class='layout'>" + sidebar +
                f"<div class='content'>{self.live_bar(snap)}<main id='main'>{notes}"
                + (f"<h1>{esc(title)}</h1>" if heading else "") + self.feature_strip(current) + body +
                "</main></div></div><div id='toasts' class='toasts' aria-live='polite'></div></body></html>")

    @staticmethod
    def _is_current(p: str, current: str) -> bool:
        return current == p or (p != "/" and current.startswith(p + "/"))

    def _safe_snapshot(self) -> Dict[str, Any]:
        try:
            return self.live.snapshot()
        except Exception:
            return {}

    def live_bar(self, snap: Dict[str, Any]) -> str:
        g = lambda path: LV.get_path(snap, path)
        air_class = g("air.air_class") or "off"

        def item(label: str, path: str, cls_path: str = "", prefix: str = "") -> str:
            cls = f" data-live-class='{cls_path}' data-class-prefix='{prefix}'" if cls_path else ""
            start = f"{prefix}{g(cls_path) or ''}" if cls_path else "v"
            return (f"<li><span class='k'>{esc(label)}</span> <span class='{esc(start)}' data-live='{path}'"
                    f"{cls}>{esc(_fmt(g(path)))}</span></li>")
        return ("<header class='livebar' aria-label='Live status'>"
                f"<p class='onair air-{esc(air_class)}' data-live='air.on_air_short' data-live-class='air.air_class' "
                f"data-class-prefix='onair air-'>{esc(_fmt(g('air.on_air_short')))}</p><ul>"
                + item("Local encoder", "stream.encoder_text", "stream.health_class", "v ")
                + item("Twitch reports", "stream.platform_text", "stream.platform_class", "v ")
                + item("Mic", "stream.mic_text") + item("Music", "stream.music_text")
                + item("Recording", "air.recording_short") + item("Program", "program.short")
                + item("Screens", "screens.short")
                + "</ul><p class='fresh' id='live-fresh'>Updated <span data-live='meta.fresh_text'>"
                f"{esc(_fmt(g('meta.fresh_text')))}</span></p><p class='fresh lost' id='live-lost' role='alert' hidden>"
                "No answer from the Jetson: everything on this page may be out of date.</p></header>")

    # ------------------------------------------------------------------------------------------ widgets
    def form(self, ws: K.WebSession, action: str, inner: str, cls: str = "", confirm: str = "",
             async_: bool = False, back: str = "") -> str:
        attrs = (f" class='{cls}'" if cls else "") + (f" data-confirm='{esc(confirm)}'" if confirm else "")
        attrs += " data-async" if async_ else ""
        hidden = f"<input type='hidden' name='csrf' value='{esc(ws.csrf)}'>"
        if back:
            hidden += f"<input type='hidden' name='back' value='{esc(back)}'>"
        return f"<form method='post' action='{esc(action)}'{attrs}>{hidden}{inner}</form>"

    def act(self, ws: K.WebSession, name: str, label: str, fields: Optional[Dict[str, Any]] = None,
            cls: str = "", confirm: str = "") -> str:
        """A one-button production control, or a note that the installed version does not have it."""
        if not self.inst.has(A.ACTIONS[name].needs):
            return f"<span class='na' title='not in the installed version'>{esc(label)}: not available</span>"
        hidden = "".join(f"<input type='hidden' name='{esc(k)}' value='{esc(v)}'>" for k, v in (fields or {}).items())
        return self.form(ws, f"/act/{name}", hidden + f"<button type='submit' class='{cls}'>{esc(label)}</button>",
                         "inline", confirm, async_=True)

    def dash_button(self, ws: K.WebSession, action: str, label: str, cls: str = "", confirm: str = "") -> str:
        """A Director Console action (its own code decides and confirms)."""
        return self.form(ws, f"/action/{action}", f"<button type='submit' class='{cls}'>{esc(label)}</button>",
                         "inline", confirm)

    @staticmethod
    def fact(label: str, value: Any, path: str = "") -> str:
        live = f" data-live='{path}'" if path else ""
        return f"<dt>{esc(label)}</dt><dd{live}>{esc(_fmt(value))}</dd>"

    # ------------------------------------------------------------------------------------------ overview
    def overview(self, ws: K.WebSession) -> Response:
        snap = self.live.snapshot()
        g = lambda p: LV.get_path(snap, p)

        def tile(title: str, path: str, cls_path: str = "", href: str = "") -> str:
            cls = f" data-live-class='{cls_path}' data-class-prefix='tile '" if cls_path else ""
            link = f"<a href='{href}'>{esc(title)}</a>" if href else esc(title)
            return (f"<section class='tile {esc(g(cls_path) or '') if cls_path else ''}'{cls}><h2>{link}</h2>"
                    f"<p data-live='{path}'>{esc(_fmt(g(path)))}</p></section>")
        tiles = (tile("Local encoder", "stream.encoder_text", "stream.health_class", "/system")
                 + tile("Publisher process", "stream.publisher_text", href="/system")
                 + tile("Twitch reports", "stream.platform_text", "stream.platform_class", "/system")
                 + (tile("Show", "air.show_text", href="/broadcast") if g("air.show_text") is not None else "")
                 + tile("Stage microphone", "stream.mic_text", href="/audio")
                 + tile("Music", "stream.music_text", href="/audio")
                 + tile("Recording", "air.recording_text", href="/sessions")
                 + tile("Program", "program.short", href="/control")
                 + tile("Stage screens", "screens.short", href="/screens")
                 + tile("Jetson", "system.short", href="/system"))
        status = (f"<section class='status air-{esc(g('air.air_class') or 'off')}' data-live-class='air.air_class' "
                  "data-class-prefix='status air-'>"
                  f"<p class='onair' data-live='air.on_air_text'>{esc(_fmt(g('air.on_air_text')))}</p>"
                  f"<h1 data-live='air.mode_label'>{esc(_fmt(g('air.mode_label')))}</h1>"
                  f"<p class='muted' data-live='air.reason'>{esc(_fmt(g('air.reason')))}</p></section>")
        quick = ("<section class='card'><h2>Quick controls</h2><div class='buttons'>"
                 + "".join(self.quick_button(ws, q) for q in self.quick.chosen())
                 + "</div><p class='muted'>Putting the stage on air, rehearsals and the show card are on "
                 "<a href='/broadcast'>Broadcast</a>, with their confirmations. "
                 "<a href='/quick'>Choose these buttons</a>.</p></section>")
        areas = "".join(f"<li><a href='{p}'>{esc(t)}</a><span class='muted'>{esc(d)}</span></li>" for p, t, d in AREAS)
        body = (status + self.maintenance.notice() + f"<div class='tiles'>{tiles}</div>"
                + "<div class='two'>" + self.preview_card() + quick + "</div>"
                + self.changes_card(snap.get("changes") or [])
                + f"<section class='card'><h2>Everything else</h2><ul class='areas'>{areas}</ul></section>")
        return self.page("Overview", body, ws)

    # ------------------------------------------------------------------------------------------ preview
    def preview_card(self) -> str:
        info = self.preview.info()
        media = ("<img id='preview-img' src='" + ("/preview.jpg" if info.get("ok") else "data:,") + "' width='640' "
                 "height='360' alt='The broadcast as Twitch received it, about 15 to 30 seconds ago' "
                 f"data-refresh='5'{'' if info.get('ok') else ' hidden'}>")
        return ("<section class='card preview' aria-labelledby='pv-h'><h2 id='pv-h'>Broadcast preview "
                f"{FT.badge(FT.READONLY, esc)}</h2>{media}"
                f"<p id='preview-note' class='muted' role='status'>{esc(info.get('message'))}</p>"
                "<details><summary>Play the last finished 15 seconds (with sound)</summary>"
                "<video controls preload='none' width='640' src='/preview.mp4'>Your browser cannot play it; "
                "<a href='/preview.mp4'>download it</a>.</video></details>"
                "<p class='muted'>Made from the broadcast's own clip ring: no second encoder. One picture every "
                "5 seconds at most, at the lowest priority, and only while this page is open and visible.</p>"
                "</section>")

    def preview_still(self) -> Response:
        try:
            data, age = self.preview.still()
        except PV.PreviewUnavailable as exc:
            return Response.text(503, str(exc))
        return Response(200, data, "image/jpeg", [("X-Preview-Age", f"{age:.0f}")])

    def preview_clip(self, req: Request) -> Response:
        try:
            path, _ = self.preview.clip()
        except PV.PreviewUnavailable as exc:
            return Response.text(503, str(exc))
        size = path.stat().st_size
        rng = _byte_range(req.headers.get("range", ""), size)
        if rng is None:
            return Response(200, b"", "video/mp4", [("Accept-Ranges", "bytes")], file=path, file_range=(0, size - 1))
        if rng == "bad":
            return Response(416, b"", "text/plain; charset=utf-8", [("Content-Range", f"bytes */{size}")])
        start, end = rng
        return Response(206, b"", "video/mp4", [("Accept-Ranges", "bytes"),
                                                ("Content-Range", f"bytes {start}-{end}/{size}")],
                        file=path, file_range=(start, end))

    # ------------------------------------------------------------------------------------------ changes
    @staticmethod
    def changes_card(items: Sequence[Dict[str, Any]]) -> str:
        rows = "".join(ControlCenter.change_row(c) for c in items) or \
            "<tr><td colspan='4'>Nothing asked for since the Control Center started.</td></tr>"
        return ("<section class='card'><h2>Requested and confirmed</h2>"
                "<p class='muted'>Each change you ask for here, then what the running broadcast reported. "
                "<em>Confirmed</em> means the broadcast's own status shows it.</p>"
                "<table class='changes'><thead><tr><th scope='col'>Asked</th><th scope='col'>Change</th>"
                "<th scope='col'>Outcome</th><th scope='col'>The broadcast reports</th></tr></thead>"
                f"<tbody id='changes-body' data-changes>{rows}</tbody></table></section>")

    @staticmethod
    def change_row(c: Dict[str, Any]) -> str:
        when = datetime.fromtimestamp(float(c.get("requested_at") or 0)).strftime("%H:%M:%S")
        state = str(c.get("state"))
        observed = "-" if state == CH.NOT_REPORTED else _fmt(c.get("observed"))
        return (f"<tr><td>{esc(when)}</td><td>{esc(c.get('label'))}</td>"
                f"<td><span class='st st-{esc(state.replace(' ', '-'))}'>{esc(state)}</span></td>"
                f"<td>{esc(observed)}</td></tr>")

    # ------------------------------------------------------------------------------------------ quick
    def quick_button(self, ws: K.WebSession, q: QK.QuickItem) -> str:
        if q.kind == "dash":
            return self.dash_button(ws, q.name, q.label, q.cls, q.confirm)
        return self.act(ws, q.name, q.label, dict(q.fields), q.cls, q.confirm)

    def quick_page(self, ws: K.WebSession) -> Response:
        chosen = [q.id for q in self.quick.chosen()]
        rows = []
        for i, q in enumerate(QK.CATALOG):
            avail = True if q.kind == "dash" else self.inst.has(A.ACTIONS[q.name].needs)
            pos = chosen.index(q.id) + 1 if q.id in chosen else ""
            cid = f"q{i}"
            rows.append(f"<tr><td><input type='checkbox' id='{cid}' name='item' value='{esc(q.id)}'"
                        f"{' checked' if q.id in chosen else ''}{'' if avail else ' disabled'}></td>"
                        f"<td><label for='{cid}'>{esc(QK.describe(q, avail))}</label></td>"
                        f"<td><input type='number' name='pos:{esc(q.id)}' min='1' max='{QK.MAX_ITEMS}' value='{pos}' "
                        f"aria-label='Position of {esc(q.label)}' class='narrow'></td></tr>")
        body = (f"<p>Choose up to {QK.MAX_ITEMS} buttons for the Overview, and their order (1 comes first). "
                "Only controls that already exist elsewhere are offered, with the same checks. Putting the stage "
                "on air is never a quick control.</p>"
                + self.form(ws, "/quick/save",
                            "<table><thead><tr><th scope='col'>Show</th><th scope='col'>Control</th>"
                            "<th scope='col'>Position</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
                            "<div class='buttons'><button type='submit' class='primary'>Save</button></div>")
                + self.form(ws, "/quick/save", "<input type='hidden' name='reset' value='yes'>"
                            "<button type='submit'>Back to the usual six</button>"))
        return self.page("Quick controls", body, ws, heading=True)

    def quick_save(self, form: Dict[str, str], ws: K.WebSession, req: Request) -> Response:
        try:
            ids = list(QK.DEFAULT) if form.get("reset") == "yes" else QK.parse_form(form)
            saved = self.quick.save(ids)
            ok, msg = True, f"Saved {len(saved)} quick control(s)."
        except QK.QuickError as exc:
            ok, msg = False, f"Not saved: {exc}"
        self.audit("control_center_quick", ok=ok, count=len(form.get("item", "").split()), client=req.client)
        return self.reply(req, ws, ok, msg, "/" if ok else "/quick")

    # ------------------------------------------------------------------------------------------ connected
    def connected_page(self, ws: K.WebSession) -> Response:
        feats = self.features()
        counts = FT.summary(feats)
        order = (FT.LIVE, FT.SAVED, FT.WAITING, FT.READONLY, FT.UNAVAILABLE)
        sections = []
        for st in order:
            items = [f for f in feats if f.state == st]
            if not items:
                continue
            lis = "".join(f"<li><a href='{esc(f.page)}'>{esc(f.name)}</a>: {esc(f.note)}</li>" for f in items)
            sections.append(f"<section class='card'><h2>{FT.badge(st, esc)} {len(items)}</h2><ul>{lis}</ul></section>")
        legend = ("<dl class='facts'>"
                  "<dt>" + FT.badge(FT.LIVE, esc) + "</dt><dd>Acts on the running broadcast or the room now; the "
                  "page shows what the broadcast reports back.</dd>"
                  "<dt>" + FT.badge(FT.SAVED, esc) + "</dt><dd>Kept on the Jetson. Nothing goes on air until a "
                  "separate step.</dd>"
                  "<dt>" + FT.badge(FT.WAITING, esc) + "</dt><dd>Built and tested offline; not connected to the "
                  "broadcast. The reason names what holds it.</dd>"
                  "<dt>" + FT.badge(FT.READONLY, esc) + "</dt><dd>Shows information; changes nothing.</dd>"
                  "<dt>" + FT.badge(FT.UNAVAILABLE, esc) + "</dt><dd>Not in the installed version, or waiting for "
                  "a named issue.</dd></dl>")
        intro = (f"<p>{counts.get(FT.LIVE, 0)} live, {counts.get(FT.SAVED, 0)} saved but not on air, "
                 f"{counts.get(FT.WAITING, 0)} awaiting integration, {counts.get(FT.READONLY, 0)} read only, "
                 f"{counts.get(FT.UNAVAILABLE, 0)} not available.</p>")
        body = intro + "".join(sections) + f"<section class='card'><h2>What the labels mean</h2>{legend}</section>"
        return self.page("What's connected", body, ws, heading=True)

    # ------------------------------------------------------------------------------------------ performance
    RANGES = {"1h": 3600.0, "6h": 6 * 3600.0, "24h": 24 * 3600.0}

    def performance_page(self, ws: K.WebSession, rng: str) -> Response:
        rng = rng if rng in self.RANGES else "1h"
        span = self.RANGES[rng]
        rows = self.history.rows(span)
        end = self.clock()
        tabs = " ".join(f"<a href='/performance?range={k}'{' aria-current=page' if k == rng else ''}>"
                        f"last {k.replace('h', ' hour' if k == '1h' else ' hours')}</a>" for k in self.RANGES)
        charts = "".join(HS.svg_chart(rows, k, end - span, end, esc) for k in HS.FIELDS)
        ok = sum(1 for r in rows if r.get("stream_ok"))
        table_rows = []
        for k, (label, unit) in HS.FIELDS.items():
            s = HS.summary(rows, k)
            cell = (lambda v, u=unit: HS.with_unit(v, u)) if s else (lambda v: "-")
            table_rows.append(f"<tr><th scope='row'>{esc(label)}</th><td>{esc(cell(s['min']) if s else '-')}</td>"
                              f"<td>{esc(cell(s['max']) if s else '-')}</td><td>{esc(cell(s['latest']) if s else '-')}"
                              "</td></tr>")
        table = ("<table><thead><tr><th scope='col'>Measure</th><th scope='col'>Lowest</th><th scope='col'>Highest</th>"
                 "<th scope='col'>Latest</th></tr></thead><tbody>" + "".join(table_rows) + "</tbody></table>")
        note = (f"<p>{len(rows)} sample{'' if len(rows) == 1 else 's'} (one every {int(self.history.interval_s)} s). "
                f"The broadcast reported in time in "
                f"{ok} of them.</p>" if rows else
                "<p class='muted'>No samples yet: the Control Center records one every 10 seconds while it runs.</p>")
        own = ("<p class='muted'>The Control Center's own cost: one sample every 10 seconds (a few small file reads), "
               "the live status at most once a second, and the preview at most one picture every 5 seconds at the "
               "lowest priority. Its memory is in the last chart. These numbers come from the Jetson's own counters; "
               "they are not the P1 acceptance measurements.</p>")
        diag = ("<section class='card'><h2>Diagnostic report</h2><p>A zip for troubleshooting: versions, what the "
                "installed broadcast supports, live status, these numbers (last 6 hours), recent changes and "
                "activity. No passwords, keys, addresses, captions, recordings or media; this Jetson's name and home "
                "folder are replaced. It is made when you press the link and not kept.</p>"
                "<p><a class='button' href='/diagnostics.zip' download>Download the diagnostic report</a></p></section>")
        body = (f"<nav class='tabs' aria-label='Time range'>{tabs}</nav>" + note
                + f"<section class='card'><h2>Summary</h2>{table}</section>"
                + f"<section class='card charts'><h2>Over time</h2>{charts}{own}</section>" + diag)
        return self.page("Performance", body, ws, heading=True)

    def diagnostics(self, req: Request) -> Response:
        now = self.clock()
        try:
            audit_lines = self.paths.audit.read_text(errors="replace").splitlines()[-2000:]
        except OSError:
            audit_lines = []
        settings = {"listening": f"{self.s.bind}:{self.s.port}", "tls": self.s.tls, "upload_max_mb": self.s.upload_max_mb,
                    "running_for_h": round((now - self.started) / 3600, 2), "history_errors": self.history.errors,
                    "preview_extractions": self.preview.extractions,
                    "quick_controls": [q.id for q in self.quick.chosen()]}
        data = DG.build(scrub=self.scrub_report, revision=str(self.inst.revision),
                        capabilities=capability_report(self.inst), snapshot=self.live.snapshot(),
                        history_rows=self.history.rows(6 * 3600), history_fields=list(HS.FIELDS),
                        changes=self.changes.recent(30), audit_lines=audit_lines, cc_settings=settings,
                        now_text=datetime.fromtimestamp(now, self.tz).strftime("%Y-%m-%d %H:%M %Z"))
        self.audit("control_center_diagnostics", client=req.client, bytes=len(data))
        name = datetime.fromtimestamp(now, self.tz).strftime("box2-diagnostics-%Y%m%d-%H%M.zip")
        return Response(200, data, "application/zip", [("Content-Disposition", f"attachment; filename={name}")])

    def page(self, title: str, body: str, ws: K.WebSession, heading: bool = False) -> Response:
        return Response(200, self.render_doc(title, body, ws, heading=heading).encode())

    # ------------------------------------------------------------------------------------------ camera
    def camera_page(self, ws: K.WebSession) -> Response:
        snap = self.live.snapshot()
        g = lambda p: LV.get_path(snap, p)
        cfg = self.paths.cfg()
        sel = (g("requested.subject_select") or {}) if isinstance(g("requested.subject_select"), dict) else {}
        options = "".join(f"<option value='{k}'{' selected' if sel.get('rule') == k else ''}>{esc(v)}</option>"
                          for k, v in A.SELECT_RULES.items())
        follow = (self.form(ws, "/act/camera.select",
                            f"<label for='rule'>When more than one person is on stage, follow</label>"
                            f"<select id='rule' name='rule'>{options}</select>"
                            "<button type='submit'>Send</button>", async_=True)
                  if self.inst.has("select") else "<p class='na'>Not available in the installed version.</p>")
        last = (f"<p class='muted'>Last sent: {esc(A.SELECT_RULES.get(sel.get('rule'), sel.get('rule')))} at "
                f"{esc(self.when(sel.get('epoch')))}. It applies to the next ambiguous moment on stage, within 2 "
                "minutes.</p>" if sel.get("rule") else "")
        facts = ("<dl class='facts'>"
                 + self.fact("Room camera on air", g("air.authorities.room_video"), "air.authorities.room_video")
                 + self.fact("Shot", g("stream.shot"), "stream.shot")
                 + self.fact("Why", g("stream.shot_reason"), "stream.shot_reason")
                 + self.fact("Optical zoom", g("stream.optical_zoom_pos"), "stream.optical_zoom_pos")
                 + self.fact("View", g("stream.view"), "stream.view")
                 + self.fact("Broadcast status age (s)", g("stream.age_s"), "stream.age_s") + "</dl>")
        presets = ("<dl class='facts'>"
                   + self.fact("Stage resting preset", cfg.get("stage_resting_preset_id", 16))
                   + self.fact("Privacy preset", cfg.get("privacy_preset_id", 17)) + "</dl>"
                   "<p class='muted'>Read only. The broadcast moves to these presets by itself. Editing presets, manual "
                   "moves and calibration are not here: camera preset control waits for Issue #11, and this page "
                   "never writes presets 17 and 18 or the calibration.</p>")
        nvr_form = ""
        if self.inst.has("nvr-ack"):
            nvr_form = self.form(ws, "/act/nvr.ack",
                                 "<label class='check'><input type='checkbox' name='confirm' value='yes' required> "
                                 f"{esc(A.ACTIONS['nvr.ack'].confirm)}</label>"
                                 "<button type='submit'>Record this check</button>", async_=True)
        nvr = (f"<p>{esc(g('air.nvr_independent_recording') or 'The broadcast has not reported this.')}</p>" + nvr_form)
        occupancy = ("<p class='muted'>Stage occupancy (microphone only while someone is on the stage) is a candidate, "
                     "not installed. It waits for the P1 broadcast fix to be accepted.</p>")
        body = (f"<section class='card'><h2>What the camera is doing</h2>{facts}</section>"
                f"<section class='card'><h2>Who the camera follows</h2>{follow}{last}</section>"
                f"<section class='card'><h2>Presets</h2>{presets}</section>"
                f"<section class='card'><h2>Room recording devices</h2>{nvr}</section>"
                f"<section class='card'><h2>Stage occupancy</h2>{occupancy}</section>")
        return self.page("Camera", body, ws, heading=True)

    # ------------------------------------------------------------------------------------------ sound
    def _ticker_json(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.paths.ticker.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def audio_page(self, ws: K.WebSession) -> Response:
        snap = self.live.snapshot()
        g = lambda p: LV.get_path(snap, p)
        req_music = g("requested.music") if isinstance(g("requested.music"), dict) else {}
        mixer = self._ticker_json().get("audio_mixer") or {}
        mixer = mixer if isinstance(mixer, dict) else {}

        def pct(key: str, default: float) -> int:
            for src in (req_music, mixer):
                try:
                    return int(round(float(src[key]) * 100))
                except (KeyError, TypeError, ValueError):
                    continue
            return int(round(default * 100))
        mic = ("<dl class='facts'>"
               + self.fact("Room microphone on air", g("air.authorities.room_audio"), "air.authorities.room_audio")
               + self.fact("Level and gate", g("stream.mic_text"), "stream.mic_text")
               + self.fact("Microphone check", g("stream.mic_authority"), "stream.mic_authority")
               + self.fact("Voice ducking the music", g("stream.voice_ducking"), "stream.voice_ducking") + "</dl>"
               "<p class='muted'>The microphone goes on air only through the broadcast mode (Broadcast page) and its "
               "own checks. Nothing on this page opens it.</p>")
        music_facts = ("<dl class='facts'>"
                       + self.fact("You asked for", g("requested.music_mode_text"), "requested.music_mode_text")
                       + self.fact("The broadcast reports", g("stream.music_mode"), "stream.music_mode")
                       + self.fact("Playing", g("stream.music_playing"), "stream.music_playing")
                       + self.fact("Track", g("stream.music_track"), "stream.music_track")
                       + self.fact("Source", g("stream.effective_dj_mode"), "stream.effective_dj_mode")
                       + self.fact("Music during sets", g("stream.music_onstage_mode"), "stream.music_onstage_mode")
                       + "</dl>")
        buttons = ("<div class='buttons'>" + self.act(ws, "music.on", "On") + self.act(ws, "music.off", "Off")
                   + self.act(ws, "music.auto", "Automatic") + self.act(ws, "music.next", "Next track") + "</div>")

        def slider(name: str, label: str, key: str, default: float, need: str) -> str:
            if not self.inst.has(need):
                return f"<p class='na'>{esc(label)}: not available in the installed version.</p>"
            v = pct(key, default)
            sid = name.replace(".", "-")
            return self.form(ws, f"/act/{name}",
                             f"<label for='{sid}'>{esc(label)}: <output id='{sid}-out' for='{sid}'>{v}</output>%</label>"
                             f"<input id='{sid}' type='range' name='value' min='0' max='100' step='1' value='{v}' "
                             f"data-out='{sid}-out'><button type='submit'>Set</button>", async_=True)
        volumes = (slider("music.volume", "Between sets", "idle_volume", 0.34, "music")
                   + slider("music.onstage-volume", "Under a set", "onstage_volume", 0.18, "music-onstage"))
        cur_mode = req_music.get("onstage_mode") or mixer.get("onstage_mode") or ""
        onstage = (self.form(ws, "/act/music.onstage-mode",
                             "<label for='om'>Music during sets</label><select id='om' name='mode'>"
                             + "".join(f"<option value='{k}'{' selected' if k == cur_mode else ''}>{esc(v)}</option>"
                                       for k, v in A.ONSTAGE_MODES.items())
                             + "</select><button type='submit'>Set</button>", async_=True)
                   if self.inst.has("music-onstage") else "")
        source = (self.form(ws, "/act/music.source",
                            "<label for='src'>Play from</label><select id='src' name='source'>"
                            + "".join(f"<option value='{k}'>{esc(v)}</option>" for k, v in A.LOCAL_SOURCES.items())
                            + "</select><button type='submit'>Switch</button>", async_=True)
                  + "<p class='muted'>Only local, cleared music is offered here. Spotify and Suno are not "
                    "(broadcast rights, Issue #19).</p>") if self.inst.has("dj-local") else ""
        captions = ("<dl class='facts'>"
                    + self.fact("Captions on", g("stream.captions_enabled"), "stream.captions_enabled")
                    + self.fact("Engine", g("stream.captions_engine"), "stream.captions_engine") + "</dl>"
                    "<div class='buttons'>" + self.act(ws, "captions.on", "Captions on")
                    + self.act(ws, "captions.off", "Captions off") + "</div>")
        effects = ("<p class='muted'>Program sound (introductions, transitions, video sound, laughter and the "
                   "spoken topic announcement) is cued from <a href='/control'>Show control</a>. It reaches the "
                   "broadcast only once the broadcast integration (Issue #22) is installed; until then it is "
                   "recorded in the program log only. Program sound always ducks under the stage microphone.</p>")
        body = (f"<section class='card'><h2>Stage microphone</h2>{mic}</section>"
                f"<section class='card'><h2>Music</h2>{music_facts}{buttons}{volumes}{onstage}{source}</section>"
                f"<section class='card'><h2>Captions</h2>{captions}</section>"
                f"<section class='card'><h2>Sound effects and program sound</h2>{effects}</section>")
        return self.page("Sound", body, ws, heading=True)

    # ------------------------------------------------------------------------------------------ screens
    def screen_health(self) -> Dict[str, Any]:
        eps = [dict(e, status="unknown") for e in self.registry.listing()]
        key = self._display_key()
        if not key:
            return {"running": False, "endpoints": eps,
                    "note": "The stage-screen server has not been started on this Jetson yet."}
        req = urllib.request.Request(f"http://127.0.0.1:{self.s.display_port}/health", headers={"X-Display-Key": key})
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            h = json.loads(opener.open(req, timeout=0.5).read())
        except (OSError, ValueError):
            return {"running": False, "endpoints": eps, "note": "The stage-screen server is not running."}
        h = h if isinstance(h, dict) else {}
        h["running"] = True
        return h

    def screens_page(self, ws: K.WebSession, issued: Optional[Tuple[str, str]] = None) -> Response:
        h = self.screen_health()
        win = self.pairing.window()
        rows = []
        for e in h.get("endpoints") or []:
            lat = e.get("latency") or {}
            delay = (f"median {lat['p50_ms']:.0f} ms, 95% {lat['p95_ms']:.0f} ms" if lat.get("n") else "-")
            seen = f"{e['last_seen_s']:.0f} s ago" if isinstance(e.get("last_seen_s"), (int, float)) else "-"
            revoke = ("" if e.get("name") == "default" else self.form(
                ws, "/screens/revoke", f"<input type='hidden' name='name' value='{esc(e.get('name'))}'>"
                "<button type='submit' class='danger'>Revoke</button>", "inline",
                confirm=f"Revoke {e.get('name')}? Its key stops working at once."))
            rows.append(f"<tr><td>{esc(e.get('name'))}</td><td>{esc(e.get('kind'))}</td><td>{esc(e.get('status'))}</td>"
                        f"<td>{esc(seen)}</td><td>{esc(delay)}</td><td>{revoke}</td></tr>")
        table = ("<table><tr><th>Screen</th><th>Kind</th><th>Now</th><th>Last seen</th><th>Delay (software)</th>"
                 "<th></th></tr>" + "".join(rows) + "</table>") if rows else "<p>No stage screens yet.</p>"
        server = ("<p>Server: running. Picture " + ("up" if h.get("visible") else "black (nothing to show)")
                  + f", version {esc(h.get('version'))}.</p>") if h.get("running") else f"<p class='warn'>{esc(h.get('note'))}</p>"
        kinds = "".join(f"<option>{k}</option>" for k in EP.ENDPOINT_KINDS)
        if win.get("open"):
            waiting = "".join(f"<li>{esc(w['kind'])}: {esc(w['label'] or 'no label')}, {int(w['age_s'])} s ago</li>"
                              for w in win.get("waiting", []))
            pairing = (f"<p class='ok'>Pairing is open for {int(win['left_s'] // 60) + 1} more minutes. "
                       f"{len(win.get('waiting', []))} screen(s) waiting.</p>"
                       + (f"<ul>{waiting}</ul>" if waiting else "")
                       + self.form(ws, "/screens/approve",
                                   "<label for='code'>Code shown on the screen</label>"
                                   "<input id='code' name='code' inputmode='numeric' pattern='[0-9]{6}' maxlength='6' "
                                   "autocomplete='off' required>"
                                   "<label for='pname'>Name it</label><input id='pname' name='name' "
                                   "pattern='[a-z0-9][a-z0-9\\-]{0,31}' placeholder='stage-tv' required>"
                                   f"<label for='pkind'>Kind</label><select id='pkind' name='kind'>{kinds}</select>"
                                   "<button type='submit' class='primary'>Pair this screen</button>")
                       + self.form(ws, "/screens/close", "<button type='submit'>Close pairing</button>"))
        else:
            pairing = ("<p>Pairing is closed: no screen can ask to be paired.</p>"
                       + self.form(ws, "/screens/open", "<button type='submit' class='primary'>Open pairing for 10 "
                                                       "minutes</button>"))
        issued_html = ""
        if issued:
            issued_html = (f"<section class='card warn-box'><h2>Key for {esc(issued[0])}</h2><p>Shown only now. "
                           f"Enter it on the device, then leave this page.</p><p><code class='key'>{esc(issued[1])}"
                           "</code></p></section>")
        manual = self.form(ws, "/screens/add",
                           "<label for='mname'>Name</label><input id='mname' name='name' "
                           "pattern='[a-z0-9][a-z0-9\\-]{0,31}' required>"
                           f"<label for='mkind'>Kind</label><select id='mkind' name='kind'>{kinds}</select>"
                           "<button type='submit'>Issue a key</button>")
        body = (issued_html
                + f"<section class='card'><h2>Screens</h2>{server}{table}</section>"
                f"<section class='card'><h2>Pair a screen</h2>{pairing}<p class='muted'>Open the Box2 Stage app on the "
                "Apple TV (or a browser screen), enter this Jetson's stage-screen address, and type the six digits it "
                "shows here. Codes are never listed here, so a code you did not read on the screen cannot be "
                "approved by mistake.</p></section>"
                f"<section class='card'><h2>Add a screen by hand</h2>{manual}<p class='muted'>For a screen that cannot "
                "pair (for example a Linux HDMI kiosk): the key is shown once.</p></section>"
                "<section class='card'><h2>Before the Apple TV can connect</h2><p class='muted'>The stage-screen "
                "server listens on this Jetson only until it is started with <code>--allow-lan</code>, which exposes "
                "it on the venue network and needs the owner's approval. What a screen shows is what it reports; "
                "only a camera pointed at the glass measures what the performer actually sees.</p></section>")
        return self.page("Stage screens", body, ws, heading=True)

    def screens_post(self, path: str, form: Dict[str, str], ws: K.WebSession, req: Request) -> Response:
        name = form.get("name", "").strip()
        kind = form.get("kind", "other")
        try:
            if path == "/screens/open":
                self.pairing.open()
                msg = "Pairing is open for 10 minutes."
            elif path == "/screens/close":
                n = self.pairing.close()
                msg = f"Pairing closed ({n} waiting request(s) refused)."
            elif path == "/screens/approve":
                code = re.sub(r"\s", "", form.get("code", ""))
                if kind not in EP.ENDPOINT_KINDS:
                    raise EP.EndpointError("choose a kind")
                self.pairing.approve(code, name, kind)
                msg = f"Paired {name}. The screen collects its key within 2 minutes."
            elif path == "/screens/add":
                key = self.registry.add(name, kind)
                self.audit("control_center_screens", action="add", name=name, kind=kind, client=req.client)
                return self.screens_page(ws, issued=(name, key))
            elif path == "/screens/revoke":
                msg = f"Revoked {name}." if self.registry.revoke(name) else "No such screen."
            else:
                return Response.text(404, "Not found")
            ok = True
        except (EP.EndpointError, EP.PairingError) as exc:
            ok, msg = False, str(exc)
        self.audit("control_center_screens", action=path.rsplit("/", 1)[-1], name=name[:32], ok=ok,
                   client=req.client)
        return self.reply(req, ws, ok, msg, "/screens")

    # ------------------------------------------------------------------------------------------ system
    def system_page(self, ws: K.WebSession) -> Response:
        snap = self.live.snapshot()
        g = lambda p: LV.get_path(snap, p)
        caps = "".join(f"<li>{esc(c['name'])} ({c['kind']}): {'yes' if c['available'] else 'not in this version'}</li>"
                       for c in capability_report(self.inst))
        sysx = snap.get("system") or {}
        jetson = ("<dl class='facts'>"
                  + self.fact("Load (1 min)", sysx.get("load1"), "system.load1")
                  + self.fact("Cores", sysx.get("cpus"))
                  + self.fact("Memory used (%)", sysx.get("mem_used_pct"), "system.mem_used_pct")
                  + self.fact("Hottest sensor (°C)", sysx.get("temp_c"), "system.temp_c")
                  + self.fact("Free disk (GB)", sysx.get("disk_free_gb"), "system.disk_free_gb")
                  + self.fact("Up for (h)", round(sysx["uptime_s"] / 3600, 1) if sysx.get("uptime_s") else None)
                  + "</dl>")
        stream = ("<dl class='facts'>"
                  + self.fact("Stream service", "running" if g("air.service_running") else "NOT running")
                  + self.fact("State", g("stream.state"), "stream.state")
                  + self.fact("Since", g("stream.since"))
                  + self.fact("Frames per second", g("stream.fps"), "stream.fps")
                  + self.fact("Restarts", g("stream.restarts"), "stream.restarts")
                  + self.fact("Last problem", g("stream.last_error") or "none", "stream.last_error")
                  + self.fact("Status age (s)", g("stream.age_s"), "stream.age_s") + "</dl>")
        installed = ("<dl class='facts'>" + self.fact("Folder", str(self.inst.code))
                     + self.fact("Version", self.inst.revision) + "</dl>"
                     f"<details><summary>What this version supports</summary><ul>{caps}</ul></details>")
        cc = ("<dl class='facts'>" + self.fact("Listening on", f"{self.s.bind}:{self.s.port}")
              + self.fact("Encrypted (TLS)", self.s.tls) + self.fact("Programming folder", str(self.s.root))
              + self.fact("Signed-in browsers", len(self.sessions._s)) + "</dl>")
        rows = []
        for e in self._activity(25):
            rows.append(f"<tr><td>{esc(str(e.get('ts_local', ''))[:19].replace('T', ' '))}</td>"
                        f"<td>{esc(e.get('event'))}</td><td>{esc(e.get('origin', ''))}</td>"
                        f"<td>{esc(e.get('action') or e.get('command') or '')}</td>"
                        f"<td>{esc({True: 'ok', False: 'refused'}.get(e.get('ok'), ''))}</td></tr>")
        activity = ("<table><tr><th>When</th><th>Event</th><th>From</th><th>What</th><th></th></tr>" + "".join(rows)
                    + "</table>") if rows else "<p>No activity recorded yet.</p>"
        not_here = ("<ul><li>Restarts, installs and rollbacks follow the guarded installer and its runbook "
                    "(<code>p1_install.py</code>), inside its time limits.</li>"
                    "<li>Camera presets, manual moves and calibration wait for Issue #11.</li>"
                    "<li>Network exposure (other devices reaching the Jetson) needs the owner's approval.</li></ul>")
        body = (f"<section class='card'><h2>Broadcast</h2>{stream}</section>"
                f"<section class='card'><h2>Jetson</h2>{jetson}</section>"
                f"<section class='card'><h2>Installed broadcast software</h2>{installed}</section>"
                f"<section class='card'><h2>Control Center</h2>{cc}</section>"
                f"<section class='card'><h2>Recent activity</h2>{activity}</section>"
                f"<section class='card'><h2>Not on this page, on purpose</h2>{not_here}</section>")
        return self.page("System", body, ws, heading=True)

    def _activity(self, n: int) -> List[Dict[str, Any]]:
        """The last ``n`` audit entries, fields allow-listed (no client addresses, no argument values)."""
        try:
            lines = self.paths.audit.read_text(errors="replace").splitlines()[-400:]
        except OSError:
            return []
        out = []
        for line in reversed(lines):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                out.append({k: scrub(str(e[k]))[:80] if isinstance(e.get(k), str) else e.get(k)
                            for k in ("ts_local", "event", "origin", "action", "command", "ok") if k in e})
            if len(out) >= n:
                break
        return out

    # ------------------------------------------------------------------------------------------ clips
    def clips_page(self, ws: K.WebSession) -> Response:
        if not self.inst.has("clips"):
            return self.page("Clips", "<p class='na'>Not available in the installed version.</p>", ws, heading=True)
        r = self.inst.run(["clips"], timeout=60)
        try:
            data = json.loads(r.out) if r.ok else {}
        except ValueError:
            data = {}
        if not data:
            body = f"<p class='warn'>Could not list the clips: {esc(r.message())}</p>"
            return self.page("Clips", body, ws, heading=True)
        saved = "".join(f"<tr><td>{esc(Path(str(c.get('file', ''))).name)}</td><td>{esc(c.get('size_mb'))} MB</td>"
                        f"<td>{esc(c.get('created'))}</td></tr>" for c in reversed(data.get("saved_clips") or []))
        sets = "".join(f"<li>{esc(self.when(s.get('start_epoch')))} to {esc(self.when(s.get('end_epoch')))}</li>"
                       for s in (data.get("recent_onstage_sets") or []) if isinstance(s, dict))
        body = (f"<p>The last {esc(data.get('approx_ring_history_minutes'))} minutes of the broadcast can be saved "
                "as a clip.</p>" + self.clip_controls(ws)
                + "<h2>Saved clips</h2>" + ("<table><tr><th>File</th><th>Size</th><th>Saved</th></tr>" + saved + "</table>"
                                             if saved else "<p>None yet.</p>")
                + "<h2>Recent sets</h2>" + (f"<ul>{sets}</ul>" if sets else "<p>None recorded.</p>")
                + "<p class='muted'>Clips stay on this Jetson. A clip shows that material was performed on this "
                  "broadcast at that time; it does not establish authorship or a first performance.</p>")
        return self.page("Clips", body, ws, heading=True)

    def clip_controls(self, ws: K.WebSession) -> str:
        if not self.inst.has("clip"):
            return ""
        label = ("<label for='{id}'>Label (optional)</label><input id='{id}' name='label' maxlength='40' "
                 "pattern='[A-Za-z0-9][A-Za-z0-9 _\\-]{{0,39}}'>")
        return ("<div class='buttons'>" + (self.act(ws, "clip.mark-set", "Mark the start of a set")
                                          if self.inst.has("mark-set") else "") + "</div>"
                + self.form(ws, "/act/clip.last-set", label.format(id="ls-label")
                            + "<button type='submit'>Save the last set</button>", async_=True)
                + self.form(ws, "/act/clip.minutes", "<label for='cm'>Minutes</label><input id='cm' name='minutes' "
                            "type='number' min='1' max='60' value='5' required>" + label.format(id="cm-label")
                            + "<button type='submit'>Save the last few minutes</button>", async_=True))

    # ------------------------------------------------------------------------------------------ extras
    def extras(self, title: str, ws: K.WebSession) -> str:
        """Production sections added to the programming pages."""
        if title == "Ticker":
            return self.ticker_extras(ws)
        if title == "Media and packages":
            return self.upload_section(ws)
        if title == "Schedule":
            return self.schedule_extras()
        if title == "Material exports":
            return ("<h2>Clips</h2>" + self.clip_controls(ws)
                    + "<p><a href='/clips'>List the saved clips and recent sets</a></p>")
        return ""

    def ticker_extras(self, ws: K.WebSession) -> str:
        tk = self._ticker_json()
        msgs = [str(m) for m in (tk.get("messages") or []) if str(m).strip()]
        theme = str(tk.get("seasonal_theme") or "classic")
        on_air = "".join(f"<li>{esc(m)}</li>" for m in msgs) or "<li>none</li>"
        theme_form = ""
        if self.inst.has("theme"):
            opts = "".join(f"<option value='{k}'{' selected' if k == theme else ''}>{esc(v)}</option>"
                           for k, v in A.THEMES.items())
            theme_form = self.form(ws, "/act/ticker.theme", f"<label for='theme'>Broadcast theme</label>"
                                   f"<select id='theme' name='theme'>{opts}</select><button type='submit'>Set</button>",
                                   async_=True)
        jokes = A.legacy_jokes(self.inst)
        rows = "".join(
            f"<li>{esc(j)} " + self.act(ws, "ticker.joke-remove", "Remove", {"n": i, "digest": A.joke_digest(j)},
                                        "link", confirm="Remove this line from the old ticker list?") + "</li>"
            for i, j in enumerate(jokes, 1))
        return (f"<h2>On the broadcast now</h2><p>Theme: {esc(A.THEMES.get(theme, theme))}</p><ol>{on_air}</ol>"
                + theme_form
                + "<h2>Old ticker list</h2><p class='muted'>The lines the broadcast rotates between messages "
                  "(<code>jokes.json</code>). Removing one takes effect within 2 seconds.</p>"
                + (f"<ol>{rows}</ol>" if rows else "<p>Empty.</p>"))

    def upload_section(self, ws: K.WebSession) -> str:
        return ("<h2>Upload a package</h2>"
                f"<form id='upload' class='card' data-upload='/upload' data-max-mb='{self.s.upload_max_mb}'>"
                "<label for='up-file'>Package (.zip)</label><input id='up-file' type='file' accept='.zip,application/zip' "
                "required><label for='up-name'>Folder name</label><input id='up-name' name='name' "
                "pattern='[a-z0-9][a-z0-9._\\-]{0,63}' placeholder='friday-2026-12-18' required>"
                "<progress id='up-progress' max='100' value='0' hidden></progress>"
                "<button type='submit' class='primary'>Upload</button>"
                f"<p class='muted'>Up to {self.s.upload_max_mb} MB. The zip is checked and unpacked into incoming; it "
                "is not loaded and nothing goes on air until you check and load it above. File names inside the zip "
                "are never shown here. Uploading needs this page's script; without it, copy the folder with "
                "<code>scp</code>.</p></form>")

    def schedule_extras(self) -> str:
        try:
            st = self.director.status()
        except Exception as exc:
            return f"<h2>Nightly show window</h2><p class='warn'>Unknown: {esc(scrub(str(exc))[:200])}</p>"
        from_window = st.get("next_live_window_local")
        try:
            from_text = self.inst.console_mod.window_text(from_window)
        except Exception:
            from_text = str(from_window or "-")
        return ("<h2>Nightly show window</h2>"
                f"<p>{esc(st.get('schedule'))}. Next live window: {esc(from_text)}.</p>"
                "<p class='muted'>Set by the broadcast's own configuration; this page does not change it.</p>"
                "<h2>Bookings</h2><p class='muted'>Not connected. Performer bookings are kept by the website's "
                "admin pages, not on this Jetson; this page shows none rather than guessing. Connecting the two "
                "needs the website's outbound link and the owner's approval.</p>")

    # ------------------------------------------------------------------------------------------ uploads
    def authorize_put(self, req: Request) -> Tuple[Optional[K.WebSession], Optional[Response]]:
        if not self.host_allowed(req.headers.get("host", "")):
            return None, Response.text(400, "Unknown host name.")
        if not self.passwords.configured():
            return None, Response.json({"ok": False, "message": "No owner password is set."}, 503)
        _, ws = self.session_for(req)
        if ws is None:
            return None, Response.json({"ok": False, "message": "Sign in again."}, 401)
        if not req.headers.get("origin") or not self.same_origin(req):
            return None, Response.json({"ok": False, "message": "Refused: not from this Control Center."}, 403)
        if not hmac.compare_digest(req.headers.get("x-csrf-token", "").encode(), ws.csrf.encode()):
            return None, Response.json({"ok": False, "message": "The page was out of date. Reload and try again."}, 403)
        return ws, None

    @property
    def incoming(self) -> Path:
        return self.s.root / "incoming"

    def finish_upload(self, ws: K.WebSession, name: str, zip_path: Path, client: str) -> Response:
        markers = (P.MANIFEST, "MANIFEST.json")
        try:
            _, report = U.extract(zip_path, self.incoming, name, markers, self.s.upload_max_mb * 4 * 1024 * 1024)
            ok, msg = True, " ".join(report)
        except U.UploadError as exc:
            ok, msg = False, f"Upload refused: {exc}"
        self.audit("control_center_upload", name=name[:64], ok=ok, client=client)
        if ok:
            self.flash(ws, "ok", msg)
        return Response.json({"ok": ok, "message": msg, "refresh": ok}, 200 if ok else 409)


def _byte_range(header: str, size: int) -> Any:
    """None for a whole-file request, (start, end) for one satisfiable range, "bad" otherwise."""
    if not header:
        return None
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not m or size <= 0 or (not m.group(1) and not m.group(2)):
        return "bad"
    if not m.group(1):
        n = int(m.group(2))
        return (max(0, size - n), size - 1) if n > 0 else "bad"
    start = int(m.group(1))
    end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
    return (start, end) if start <= end else "bad"


def _fmt(v: Any) -> str:
    if v is True:
        return "yes"
    if v is False:
        return "no"
    if v is None or v == "":
        return "unknown"
    if isinstance(v, float):
        return f"{v:.1f}"
    return str(v)
