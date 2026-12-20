"""One destination lifecycle, advanced by the existing stream supervisor.

This layer can publish the existing composite or discard it. It has no access to
the camera, microphone, stage schedule, user mode setters or capture session.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from .box2_helix import MAX_AGE, Sample, numeric, private_json
except ImportError:
    from box2_helix import MAX_AGE, Sample, numeric, private_json

EASTERN = ZoneInfo("America/New_York")
RETRY = (45, 120, 300)
WINDOW = 1800


@dataclass(frozen=True)
class Slot:
    start: int
    end: int
    profile: str
    phase: str


def slot(epoch):
    """One absolute key per session. Missing 02:10 springs to 03:10, as 02:00 springs to 03:00."""
    now = datetime.fromtimestamp(epoch, EASTERN)
    day = now.date()

    def point(d, h, m=0):
        return int(datetime.combine(d, time(h, m), EASTERN).timestamp())

    yesterday, tomorrow = day - timedelta(days=1), day + timedelta(days=1)
    if point(day, 2, 10) <= epoch < point(day, 20, 30):
        return Slot(point(day, 2, 10), point(day, 20, 30), "daytime", "house")
    opening, closing = (day, tomorrow) if epoch >= point(day, 20, 30) else (yesterday, day)
    phase = "pre" if epoch < point(opening, 21) else "post" if epoch >= point(closing, 2) else "window"
    return Slot(point(opening, 20, 30), point(closing, 2, 10), "comedy", phase)


@dataclass
class Book:
    session: int = 0
    closed: float = 0
    opened: float = 0
    attempts: list = field(default_factory=list)
    streams: dict = field(default_factory=dict)
    videos: dict = field(default_factory=dict)
    retry_at: float = 0
    version: int = 1

    @classmethod
    def load(cls, path):
        try:
            obj = private_json(path)
        except FileNotFoundError:
            return cls()
        if not isinstance(obj, dict) or set(obj) != set(asdict(cls())):
            raise ValueError("invalid delivery book")
        b = cls(**obj)
        numbers = [b.session, b.closed, b.opened, b.retry_at, *b.attempts]
        if (b.version != 1 or not isinstance(b.attempts, list) or len(b.attempts) > 4
                or any(type(v) not in (float, int) or not math.isfinite(v) or v < 0 for v in numbers)
                or b.attempts != sorted(b.attempts) or type(b.session) is not int
                or not all(isinstance(m, dict) and len(m) <= 24 and
                           all(numeric(k) and numeric(v) for k, v in m.items()) for m in (b.streams, b.videos))):
            raise ValueError("invalid delivery book")
        return b

    def save(self, path):
        # Persist an attempt BEFORE creating a publisher. A crash cannot grant a fresh retry budget.
        path = Path(path)
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".delivery-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(asdict(self), f, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, path)
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        finally:
            Path(name).unlink(missing_ok=True)

    def archive(self, mapping):
        # A successful lookup supersedes earlier IDs, including when a video
        # disappeared or a second archive made the association ambiguous.
        if mapping is not None:
            self.videos = {sid: mapping[sid] for sid in self.streams.values() if numeric(mapping.get(sid))}

    def pair(self, first, second):
        a, b = self.streams.get(str(first)), self.streams.get(str(second))
        va, vb = self.videos.get(a), self.videos.get(b)
        return bool(a and b and a != b and va and vb and va != vb)


class Cycle:
    """Single writer. No timers outside the parent loop, no action on repeated or stale samples."""
    def __init__(self, book, gap=100):
        if not 30 <= gap <= 300:
            raise ValueError("handoff gap out of range")
        self.book, self.gap = book, gap
        self.last, self.first, self.n = 0, 0, 0
        self.boot = True
        self.ready = False
        self.state = "pending"

    def _reset(self, at):
        self.last, self.first, self.n = at, 0, 0

    def decide(self, now, s: Sample, connected, allowed, *, metadata_ready=False):
        b, target = self.book, slot(now)
        if self.boot:
            self.boot = False
            if b.opened and not connected:
                b.closed, b.opened = max(now, b.closed), 0
                self._reset(now)
        if not allowed:
            self.state = "blocked"
            self._reset(now)
            if connected or b.opened:
                b.closed, b.opened = max(b.closed, now), 0
                return "disconnect"
            return "wait"
        if target.start < b.session or now < max(b.closed, b.opened, self.last):
            self.state = "clock_rollback"
            return "wait"
        if target.start > b.session:
            prior = b.session
            b.session, b.opened = target.start, 0
            self._reset(now)
            self.state = "handoff" if prior else "pending"
            if prior or connected:
                b.closed = now
                return "disconnect"
        if not connected and b.opened:
            # Local publisher exit. It cannot start again without new destination evidence.
            b.closed, b.opened = now, 0
            self._reset(now)
            self.state = "publisher_exited"
            return "wait"
        if not s.fresh(now) or s.state not in ("live", "offline") or s.at < self.last:
            self.state = "unknown"
            self._reset(max(self.last, min(s.at, now)))
            return "wait"
        new = s.at > self.last
        if s.state == "live":
            self._reset(s.at)
            if not connected:
                self.state = "await_disconnect"
            elif (not numeric(s.stream) or not b.opened or s.at < b.opened
                  or s.started < b.session - 5 or s.started > now + 5
                  or any(k != str(b.session) and v == s.stream for k, v in b.streams.items())):
                self.state = "identity_unverified"
            else:
                key = str(b.session)
                b.streams[key] = s.stream
                b.streams = dict(sorted(b.streams.items(), key=lambda kv: int(kv[0]))[-12:])
                b.videos = {k: v for k, v in b.videos.items() if k in b.streams.values()}
                self.state = "verified" if s.metadata else "metadata_mismatch"
            return "wait"
        if new:
            if not self.n or s.at - self.last > MAX_AGE:
                self.first, self.n = s.at, 0
            self.n += 1
            self.last = s.at
        if connected:
            self.state = "offline" if self.n else "pending"
            if (not new or self.n < 3 or s.at - self.first < 30 or s.at - b.opened < 60
                    or s.at < b.retry_at):
                return "wait"
            if sum(t > now - WINDOW for t in b.attempts) >= 4:
                self.state = "retry_limit"
                return "wait"
            self.state = "recovering"
            b.closed, b.opened = now, 0
            self._reset(now)
            return "disconnect"
        self.state = "await_disconnect"
        # Two *different* offline responses, after closing. A handoff must outlast reconnect protection.
        gap = self.gap if b.closed >= b.session and not any(t >= b.session for t in b.attempts) else 15
        if (self.n < 2 or s.at - self.first < 15 or self.first < b.closed
                or s.at < b.closed + gap or now >= target.end - 5):
            return "wait"
        b.attempts = [t for t in b.attempts if t > now - WINDOW]
        if len(b.attempts) >= 4:
            self.state = "retry_limit"
            return "wait"
        if now < b.retry_at:
            self.state = "backoff"
            return "wait"
        if not metadata_ready:
            self.state = "await_metadata"
            return "prepare"
        b.attempts.append(now)
        b.opened = now
        b.retry_at = now + RETRY[min(len(b.attempts)-1, len(RETRY)-1)]
        self.state = "pending"
        self._reset(now)
        return "connect"
