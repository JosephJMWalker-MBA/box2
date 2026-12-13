"""Stage-screen endpoints and pairing (standard library only, so the Control Center can use it cheaply).

**Endpoints.** Each stage screen is a named endpoint with its own key (``display_endpoints.json``, mode 600).
Revoking a screen refuses its key at once, even mid-stream.

**Pairing** (protocol 1, ``docs/design/PERFORMER_DISPLAY_PROTOCOL.md``): typing a 32-character key with a TV
remote is error-prone, so a screen can ask to be paired instead.

1. The owner opens pairing in the Control Center for 10 minutes. Outside that window the display server
   refuses every pairing request, so the unauthenticated surface exists only while the owner wants it.
2. The screen sends ``POST /pair`` and shows the six-digit code it gets back. It keeps a secret poll token.
3. The owner types the code **they read on that screen** into the Control Center and names the screen. The
   console never lists the waiting codes: a request from some other device cannot be picked by mistake.
4. The screen's ``GET /pair/status`` (with its poll token) returns the new key once; the record is then gone.

Limits: at most 5 waiting requests, 3 per network address; a request lasts 10 minutes; an approved key waits
at most 2 minutes for its screen. Every compare is constant-time; the file is mode 600 under a lock.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

ENDPOINT_KINDS = ("browser", "tvos", "linux-hdmi", "other")
ENDPOINTS_FILE = "display_endpoints.json"
PAIRING_FILE = "display_pairing.json"
PAIR_WINDOW_S = 600.0
PAIR_TTL_S = 600.0
COLLECT_S = 120.0
MAX_PENDING = 5
MAX_PER_ADDRESS = 3
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
LABEL_RE = re.compile(r"[^A-Za-z0-9 ._()-]")


def _write_private(path: Path, data: Any) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)


class EndpointError(ValueError):
    pass


class EndpointRegistry:
    """Named display endpoints, each with its own key. The file is re-read when it changes, so ``revoke``
    takes effect without a restart. ``legacy_key`` (the Phase I ``display.key``) is the endpoint "default"."""

    def __init__(self, path: Optional[Path] = None, legacy_key: Optional[str] = None):
        self.path = Path(path) if path else None
        self.legacy_key = legacy_key
        self._mtime: Optional[int] = None
        self._rows: List[Dict[str, str]] = []

    def _load(self) -> List[Dict[str, str]]:
        if self.path is None:
            return []
        try:
            m = self.path.stat().st_mtime_ns
        except OSError:
            self._rows, self._mtime = [], None
            return self._rows
        if m != self._mtime:
            try:
                rows = json.loads(self.path.read_text()).get("endpoints", [])
                self._rows = [r for r in rows if isinstance(r, dict) and r.get("name") and r.get("key")]
            except (OSError, ValueError, AttributeError):
                self._rows = []                         # a damaged file admits nobody but the legacy key
            self._mtime = m
        return self._rows

    def _save(self, rows: List[Dict[str, str]]) -> None:
        assert self.path is not None
        _write_private(self.path, {"endpoints": rows})
        self._mtime = None

    def add(self, name: str, kind: str = "other") -> str:
        if not NAME_RE.fullmatch(name or "") or name == "default":
            raise EndpointError("a name is lowercase letters, digits and '-' (not 'default')")
        if kind not in ENDPOINT_KINDS:
            raise EndpointError(f"kind is one of {', '.join(ENDPOINT_KINDS)}")
        rows = list(self._load())
        if any(r["name"] == name for r in rows):
            raise EndpointError(f"{name} exists: revoke it first to issue a new key")
        key = secrets.token_urlsafe(24)
        rows.append({"name": name, "kind": kind, "key": key, "created": round(time.time(), 3)})
        self._save(rows)
        return key

    def revoke(self, name: str) -> bool:
        rows = list(self._load())
        keep = [r for r in rows if r["name"] != name]
        if len(keep) == len(rows):
            return False
        self._save(keep)
        return True

    def listing(self) -> List[Dict[str, Any]]:
        out = [{"name": r["name"], "kind": r.get("kind", "other"), "created": r.get("created")} for r in self._load()]
        if self.legacy_key:
            out.insert(0, {"name": "default", "kind": "browser", "created": None})
        return out

    def kind_of(self, name: str) -> str:
        return next((r.get("kind", "other") for r in self._load() if r["name"] == name),
                    "browser" if name == "default" else "other")

    def identify(self, key: str) -> Optional[str]:
        """The endpoint a key belongs to, or None. Every key is compared in constant time."""
        found = None
        for r in self._load():
            if secrets.compare_digest(str(key), str(r["key"])):
                found = r["name"]
        if self.legacy_key and secrets.compare_digest(str(key), self.legacy_key):
            found = found or "default"
        return found if key else None


class PairingError(ValueError):
    """Refused, with a reason a person can act on. ``code`` is a short machine word for clients."""

    def __init__(self, message: str, code: str = "refused"):
        super().__init__(message)
        self.code = code


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Pairing:
    """The pairing window and its waiting requests, shared by the display server and the Control Center."""

    def __init__(self, root: Path, registry: EndpointRegistry, clock: Callable[[], float] = time.time):
        self.root = Path(root)
        self.path = self.root / PAIRING_FILE
        self.registry = registry
        self.clock = clock

    @contextmanager
    def _locked(self) -> Iterator[Dict[str, Any]]:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = self.root / f".{PAIRING_FILE}.lock"
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                data = json.loads(self.path.read_text())
                data = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                data = {}
            data.setdefault("open_until", 0.0)
            data["requests"] = [r for r in data.get("requests", []) if isinstance(r, dict)]
            before = json.dumps(data, sort_keys=True)
            self._prune(data)
            yield data
            if json.dumps(data, sort_keys=True) != before or not self.path.exists():
                _write_private(self.path, data)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _prune(self, data: Dict[str, Any]) -> None:
        now = self.clock()
        data["requests"] = [r for r in data["requests"] if float(r.get("expires", 0)) > now]

    # ------------------------------------------------------------------------------------- the owner
    def open(self, seconds: float = PAIR_WINDOW_S) -> float:
        with self._locked() as data:
            data["open_until"] = round(self.clock() + max(30.0, min(float(seconds), 3600.0)), 3)
            return data["open_until"]

    def close(self) -> int:
        """Closes the window and drops every waiting request (approved keys not yet collected stay)."""
        with self._locked() as data:
            data["open_until"] = 0.0
            before = len(data["requests"])
            data["requests"] = [r for r in data["requests"] if r.get("state") == "approved"]
            return before - len(data["requests"])

    def window(self) -> Dict[str, Any]:
        with self._locked() as data:
            left = float(data["open_until"]) - self.clock()
            waiting = [{"kind": r.get("kind"), "label": r.get("label"), "address": r.get("address"),
                        "age_s": round(self.clock() - float(r.get("created", 0)))}
                       for r in data["requests"] if r.get("state") == "pending"]
            return {"open": left > 0, "left_s": max(0, int(left)), "waiting": waiting}

    def approve(self, code: str, name: str, kind: Optional[str] = None) -> str:
        """Pairs the waiting screen showing ``code`` as endpoint ``name``. ``kind``: the owner's choice, which
        replaces the kind the screen reported. Returns the endpoint name."""
        code = re.sub(r"\D", "", code or "")
        if len(code) != 6:
            raise PairingError("Type the six digits shown on the screen.", "bad_code")
        with self._locked() as data:
            match = None
            for r in data["requests"]:
                if r.get("state") == "pending" and secrets.compare_digest(str(r.get("code", "")), code):
                    match = r
            if match is None:
                raise PairingError("No screen is waiting with that code. Check the code on the screen; it "
                                   "lasts 10 minutes.", "no_match")
            try:
                key = self.registry.add(name, kind or match.get("kind", "other"))
            except EndpointError as exc:
                raise PairingError(str(exc), "bad_name")
            match.update(state="approved", endpoint=name, key=key, code="",
                         expires=round(self.clock() + COLLECT_S, 3))
            return name

    # ------------------------------------------------------------------------------------- the screen
    def request(self, kind: str, label: str, address: str) -> Dict[str, Any]:
        if kind not in ENDPOINT_KINDS:
            raise PairingError(f"kind is one of {', '.join(ENDPOINT_KINDS)}", "bad_kind")
        label = LABEL_RE.sub("", str(label or ""))[:40].strip() or kind
        with self._locked() as data:
            now = self.clock()
            if float(data["open_until"]) <= now:
                raise PairingError("Pairing is closed. Open it in the Control Center (Stage screens).",
                                   "pairing_closed")
            pending = [r for r in data["requests"] if r.get("state") == "pending"]
            if len(pending) >= MAX_PENDING:
                raise PairingError("Too many screens are waiting. Try again in a few minutes.", "busy")
            if sum(1 for r in pending if r.get("address") == address) >= MAX_PER_ADDRESS:
                raise PairingError("This device already has requests waiting.", "busy")
            used = {r.get("code") for r in data["requests"]}
            code = f"{secrets.randbelow(10 ** 6):06d}"
            while code in used:
                code = f"{secrets.randbelow(10 ** 6):06d}"
            rid, poll = secrets.token_urlsafe(12), secrets.token_urlsafe(24)
            data["requests"].append({"id": rid, "code": code, "kind": kind, "label": label,
                                     "address": str(address)[:64], "created": round(now, 3),
                                     "expires": round(now + PAIR_TTL_S, 3), "poll": _digest(poll),
                                     "state": "pending"})
            return {"id": rid, "code": code, "poll": poll, "expires_in": int(PAIR_TTL_S)}

    def status(self, rid: str, poll: str) -> Dict[str, Any]:
        """``pending``, ``approved`` (with the key, exactly once) or ``unknown`` (expired, refused, or a wrong
        token: the same answer, so it tells a guesser nothing)."""
        with self._locked() as data:
            for r in data["requests"]:
                if (secrets.compare_digest(str(r.get("id", "")), str(rid or ""))
                        and secrets.compare_digest(str(r.get("poll", "")), _digest(str(poll or "")))):
                    if r.get("state") == "approved":
                        data["requests"].remove(r)
                        return {"state": "approved", "key": r["key"], "endpoint": r.get("endpoint")}
                    return {"state": "pending", "expires_in": max(0, int(float(r["expires"]) - self.clock()))}
            return {"state": "unknown"}
