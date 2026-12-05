"""Redaction helpers shared by the M0 evidence tools.

Everything an M0 tool writes to its *shareable* output passes through
``sanitize``. The goal is that an owner can hand the shareable folder to a
reviewer without leaking LAN addresses, hardware identifiers, credentials,
stream keys, e-mail addresses or the local account name.

This is defence in depth, not a guarantee: the tools also avoid *reading*
secret values in the first place (config.json values are never loaded into
the output, only key names and types).
"""
from __future__ import annotations

import getpass
import os
import re
import socket

_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_MAC = re.compile(r"(?i)(?<![0-9a-f:])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f:])")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_STREAM_KEY = re.compile(r"\blive_[A-Za-z0-9_]{8,}")
_URL_SECRETS = re.compile(r"(?i)\b(token|password|passwd|pwd|user|key|secret|auth)=([^&\s\"']+)")
_JSON_SECRETS = re.compile(
    r"(?i)(\"(?:[a-z_]*?(?:password|passwd|secret|token|twitch_key|stream_key|api_key|apikey|credential)[a-z_]*)\"\s*:\s*)\"(?!<)[^\"]*\""
)
_RTMP = re.compile(r"(?i)rtmps?://\S+")
_RTSP_CRED = re.compile(r"(?i)rtsp://[^@\s/]+@")
_HOME_USER = re.compile(r"/(home|Users)/([^/\s:'\"]+)")

_KEEP_IPS = {"127.0.0.1", "0.0.0.0", "255.255.255.255"}


def _local_names() -> list[str]:
    names = []
    try:
        names.append(getpass.getuser())
    except Exception:
        pass
    try:
        host = socket.gethostname()
        if host:
            names.append(host)
            names.append(host.split(".")[0])
    except Exception:
        pass
    extra = os.environ.get("BOX2_M0_EXTRA_REDACT", "")
    names.extend(x for x in extra.split(",") if x.strip())
    # Longest first so "host.local" is replaced before "host".
    return sorted({n for n in names if len(n) >= 3}, key=len, reverse=True)


def sanitize(text: str, extra_terms: list[str] | None = None) -> str:
    """Return ``text`` with identifying and secret material replaced."""
    if not text:
        return text
    out = _RTMP.sub("<rtmp-url>", text)
    out = _RTSP_CRED.sub("rtsp://<hidden>@", out)
    out = _URL_SECRETS.sub(lambda m: f"{m.group(1)}=<hidden>", out)
    out = _JSON_SECRETS.sub(lambda m: f"{m.group(1)}\"<hidden>\"", out)
    out = _STREAM_KEY.sub("<stream-key>", out)
    out = _EMAIL.sub("<email>", out)
    out = _MAC.sub("<MAC>", out)
    out = _IPV4.sub(lambda m: m.group(0) if m.group(0) in _KEEP_IPS else "<IPv4>", out)
    out = _HOME_USER.sub(lambda m: f"/{m.group(1)}/<user>", out)
    for term in list(extra_terms or []) + _local_names():
        if term:
            out = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(term)}(?![A-Za-z0-9_-])", "<redacted>", out)
    return out
