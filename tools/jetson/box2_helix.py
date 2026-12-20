"""Narrow Twitch adapter. Only the broadcaster's own authenticated response can establish loss.

Network calls belong on the delivery worker. A missing credential, bad response, 401, clock
skew, provider outage or rate limit is UNKNOWN. Never log requests, response bodies or keys.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import stat
import time
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlencode

LOGIN = "cantonrefinery"
POLL = 15
MAX_AGE = 35


@dataclass(frozen=True)
class Sample:
    at: float
    state: str = "unknown"
    reason: str = "unavailable"
    stream: str = ""
    started: float = 0
    metadata: bool = False

    def fresh(self, now):
        return 0 <= now - self.at <= MAX_AGE


def private_json(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(fd)
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077
                or s.st_nlink != 1 or s.st_size > 16384):
            raise ValueError("private owner file required")
        return json.loads(f.read(16385))


def request(host, method, path, headers, body):
    # Fixed hosts, system TLS verification, no redirects and no proxy/environment credentials.
    conn = http.client.HTTPSConnection(host, timeout=4)
    try:
        conn.request(method, path, body=body, headers=headers)
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read(131073)
    finally:
        conn.close()


def numeric(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,24}", value) is not None


def archive_ids(rows, uid, streams):
    """Return observed associations, never infer finalization from a video appearing."""
    hits = {}
    for v in rows:
        if (isinstance(v, dict) and v.get("user_id") == uid and v.get("type") == "archive"
                and v.get("stream_id") in streams and numeric(v.get("stream_id"))
                and numeric(v.get("id")) and v.get("viewable") == "public"):
            hits.setdefault(v["stream_id"], set()).add(v["id"])
    return {s: next(iter(ids)) for s, ids in hits.items() if len(ids) == 1}


class Helix:
    def __init__(self, home, call=request, clock=time.time):
        self.file = Path(home) / "delivery-oauth.json"
        self.call, self.clock = call, clock
        self.blocked_until = self.validate_at = 0
        self.identity = self.last = None
        self.scope = False
        self.reason = "unavailable"

    def _query(self, method, path, payload=None, *, validate=False):
        now = self.clock()
        if now < self.blocked_until:
            self.reason = "rate_limited"
            raise ValueError()
        cid, token, _ = self.identity
        headers = {"Authorization": "Bearer " + token, "Client-Id": cid}
        host = "id.twitch.tv" if validate else "api.twitch.tv"
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        self.reason = "provider_error"
        code, h, raw = self.call(host, method, path, headers, body)
        if code == 429 or h.get("ratelimit-remaining") == "0":
            self.blocked_until = now + 60
            if str(h.get("ratelimit-reset", "")).isdigit():
                self.blocked_until = max(now + POLL, int(h["ratelimit-reset"]) + 1)
            if code == 429:
                self.reason = "rate_limited"
                raise ValueError()
        if code in (401, 403):
            self.validate_at = 0
            self.reason = "authorization_required"
            raise ValueError()
        if code != (204 if method == "PATCH" else 200) or len(raw) > 131072:
            raise ValueError()
        self.reason = "stale_response"
        if (self.clock() - now > 10 or abs(parsedate_to_datetime(h["date"]).timestamp() - self.clock()) > 30
                or int(h.get("age", 0)) > 15):
            raise ValueError()
        self.reason = "invalid_response"
        return json.loads(raw) if method != "PATCH" else None

    def _authenticate(self):
        self.reason = "authorization_required"
        d = private_json(self.file)
        identity = (d["client_id"], d["access_token"], d["broadcaster_id"])
        if not numeric(identity[2]) or not all(re.fullmatch("[a-zA-Z0-9_-]{1,512}", v) for v in identity[:2]):
            raise ValueError()
        now = self.clock()
        if self.identity != identity or now >= self.validate_at or now < self.validate_at - 3500:
            self.identity = identity
            self.validate_at = 0
            self.scope = False
            info = self._query("GET", "/oauth2/validate", validate=True)
            self.reason = "authorization_required"
            if (info["client_id"] != identity[0] or info["user_id"] != identity[2]
                    or info["login"].lower() != LOGIN or int(info["expires_in"]) < 30):
                raise ValueError()
            self.scope = "channel:manage:broadcast" in (info.get("scopes") or [])
            self.validate_at = now + min(3500, int(info["expires_in"]) - 20)
        return identity[2]

    def poll(self, profile=None):
        now = self.clock()
        if self.last and 0 <= now - self.last.at < POLL:
            return self.last
        try:
            uid = self._authenticate()
            obj = self._query("GET", "/helix/streams?" + urlencode({"user_id": uid}))
            rows = obj["data"]
            if (not isinstance(rows, list) or len(rows) > 1 or obj.get("pagination") != {}
                    or obj.get("error") or self.clock() - now > 12):
                raise ValueError()
            if not rows:
                sample = Sample(now, "offline", "authenticated_empty")
            else:
                row = rows[0]
                start = datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))
                if (row["user_login"].lower() != LOGIN or row["user_id"] != uid or row["type"] != "live"
                        or not numeric(row["id"]) or not start.tzinfo or start.timestamp() > now + 5):
                    raise ValueError()
                matches = bool(profile and row.get("title") == profile["title"]
                               and row.get("game_id") == profile["game_id"])
                sample = Sample(now, "live", "get_streams", row["id"], start.timestamp(), matches)
        except Exception:
            sample = Sample(now, reason=self.reason)
        self.last = sample
        return sample

    def prepare(self, profile):
        # Invoked only on a separately enabled dual handoff after verified disconnect.
        try:
            uid = self._authenticate()
            if not self.scope or not valid_profile(profile):
                return False
            self._query("PATCH", "/helix/channels?broadcaster_id=" + uid,
                        {k: profile[k] for k in ("title", "game_id")})
            return True
        except Exception:
            return False

    def archives(self, streams):
        try:
            uid = self._authenticate()
            path = "/helix/videos?" + urlencode({"user_id": uid, "type": "archive", "first": 20})
            return archive_ids(self._query("GET", path)["data"], uid, streams)
        except Exception:
            return None


def valid_profile(p):
    return (isinstance(p, dict) and p.get("approved") is True and numeric(p.get("game_id"))
            and isinstance(p.get("title"), str) and 1 <= len(p["title"].strip()) <= 140
            and p["title"].isprintable())
