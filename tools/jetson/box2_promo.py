"""Performer line-up and promotion on the Jetson (Issue #11 V6).

The website (box2.yurrmom.com, PHP) owns bookings and promotion consent. With each poll the Jetson's outbound
link (box2_link) receives tonight's line-up as a signed envelope (purpose "lineup", so it can never pass as a
command or a status). It is stored here in ``lineup.json`` (mode 600) and used for three things:

* the stage manager (box2_stage.sync_bookings): booked sets, lengths, check-ins made at the host desk and
  cancellations. Check-in binds the performer to the set timer and the ticker.
* the broadcast: an approved display name on the lower third and a short post-set bumper ("Thanks NAME ...").
  No third-party link is ever drawn on air; the bumper points to the public line-up page.
* chat (!comic !socials !tickets !next), and only in a public mode (the gateway checks the mode first).

Privacy rules, enforced again here whatever the website sends:

* only what the performer opted in to and the host approved: a display name, social links (https, known
  platforms only), a short next-show line and a ticket link the host checked. Never a legal name, email, phone,
  booking contact or teleprompter text: other keys are dropped, and text that looks like contact details is
  refused.
* current only: a promotion past its expiry is dropped; a line-up the website has not confirmed for
  ``FRESH_S`` (the link is down) still runs the stage manager, but without names or links, so a withdrawal can
  never be outrun by a stale copy for long; a line-up older than ``KEEP_S`` (yesterday's) is ignored.
* an older envelope never replaces a newer one (replay of an old line-up does nothing).
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import box2_control
    import box2_presentation
except ImportError:  # pragma: no cover
    from tools.jetson import box2_control, box2_presentation  # type: ignore

LINEUP_FILE = "lineup.json"
FRESH_S = 300.0          # names and links are used only while the website confirmed them within 5 minutes
KEEP_S = 12 * 3600.0     # older than this: not tonight's line-up; ignored entirely
MAX_ROWS = 40
MAX_BODY = 65536         # the signed line-up envelope (the link's open_envelope limit for this purpose)
LINEUP_PAGE = "box2.yurrmom.com/lineup"
SOCIAL_HOSTS = {"instagram.com": "Instagram", "tiktok.com": "TikTok", "youtube.com": "YouTube", "x.com": "X",
                "twitter.com": "X", "facebook.com": "Facebook", "threads.net": "Threads", "twitch.tv": "Twitch",
                "bsky.app": "Bluesky", "linktr.ee": "Linktree"}
_REF = re.compile(r"[A-Za-z0-9_-]{1,40}")
_CONTACT = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|(?:\d[\s().-]*){7,}", re.I)


# --------------------------------------------------------------------------- validation
def platform(host: str) -> Optional[str]:
    host = (host or "").lower()
    for domain, name in SOCIAL_HOSTS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return None


def https_url(value: Any, social: bool = False) -> str:
    """A plain https link ('' if not): no credentials, port or IP address, at most 200 characters; with
    ``social``, only the known platforms. The same rules as the website's promo_url."""
    if not isinstance(value, str):
        return ""
    url = value.strip()
    if not url or len(url) > 200 or re.search(r"[\s<>\"'\\\x00-\x1f\x7f]", url):
        return ""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() != "https" or not host or "." not in host or parts.username or parts.password or port:
        return ""
    try:
        ipaddress.ip_address(host.strip("[]"))
        return ""
    except ValueError:
        pass
    if social and platform(host) is None:
        return ""
    return url


def _text(value: Any, max_len: int) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        s = box2_presentation.safe_text(value, max_len, link_domains=())
    except ValueError:
        return ""
    return "" if _CONTACT.search(s) else s


def clean_row(raw: Any) -> Optional[Dict[str, Any]]:
    """One line-up row, keeping only the keys the Jetson uses. None if it is not a usable row."""
    if not isinstance(raw, dict) or not isinstance(raw.get("ref"), str) or not _REF.fullmatch(raw["ref"]):
        return None
    try:
        allotted = min(3600.0, max(60.0, float(raw.get("allotted_s", 600))))
        start = float(raw["start_epoch"]) if raw.get("start_epoch") is not None else None
    except (TypeError, ValueError):
        return None
    row: Dict[str, Any] = {"ref": raw["ref"], "allotted_s": allotted, "checked_in": raw.get("checked_in") is True,
                           "cancelled": raw.get("cancelled") is True, "start_epoch": start}
    name = _text(raw.get("name"), 40)
    if name and not row["cancelled"]:
        try:
            expires = float(raw["expires_epoch"])
        except (KeyError, TypeError, ValueError):
            return row  # a promotion without an expiry is not used
        socials = []
        for u in (raw.get("socials") or [])[:3] if isinstance(raw.get("socials"), list) else []:
            ok = https_url(u, social=True)
            if ok and ok not in socials:
                socials.append(ok)
        row["promo"] = {"name": name, "socials": socials, "next_show": _text(raw.get("next_show"), 80),
                        "ticket_url": https_url(raw.get("ticket_url")), "expires_epoch": expires}
    return row


def live_promo(row: Dict[str, Any], now: float) -> Optional[Dict[str, Any]]:
    p = row.get("promo")
    return p if p and float(p.get("expires_epoch", 0)) > now and not row.get("cancelled") else None


def promo_lines(row: Dict[str, Any], now: float, page: str = LINEUP_PAGE) -> List[str]:
    """The post-set bumper for the ticker: broadcast-safe, no third-party links (only the line-up page)."""
    p = live_promo(row, now)
    if not p:
        return []
    names = sorted({platform(urllib.parse.urlsplit(u).hostname or "") or "" for u in p["socials"]} - {""})
    lines = [f"Thanks {p['name']}! Follow on {', '.join(names)}: links at {page}" if names
             else f"Thanks {p['name']}!"]
    if p["next_show"]:
        lines.append(f"Catch {p['name']} next: {p['next_show']}" + (f" - tickets at {page}" if p["ticket_url"] else ""))
    out = []
    for line in lines:
        try:
            out.append(box2_presentation.safe_text(line))
        except ValueError:
            short = box2_presentation.safe_text(f"Thanks {p['name']}! More at {page}")
            out.append(short)
    return out


# --------------------------------------------------------------------------- the cache
class LineupCache:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.clock = clock

    def load(self) -> Dict[str, Any]:
        d = box2_control.read_json(self.path)
        return d if isinstance(d.get("rows"), list) else {}

    def store(self, body: Dict[str, Any], now: Optional[float] = None) -> Tuple[bool, str]:
        """Keep a verified line-up body. Refuses one that is not newer than what is stored."""
        now = self.clock() if now is None else now
        try:
            iat = float(body["iat"])
        except (KeyError, TypeError, ValueError):
            return False, "no issue time"
        prev = self.load()
        rows = [r for r in (clean_row(x) for x in (body.get("rows") or [])[:MAX_ROWS]) if r]
        digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]
        if prev:
            prev_iat = float(prev.get("iat", 0))
            # The website stamps whole seconds: a different line-up from the same second is newer news; an
            # older one, or the same one again (a replay), changes nothing.
            if iat < prev_iat or (iat == prev_iat and digest == prev.get("digest")):
                return False, "not newer than the stored line-up"
        box2_control.write_json_atomic(self.path, {"v": 1, "iat": iat, "received_epoch": now, "digest": digest,
                                                   "rows": rows}, mode=0o600)
        return True, f"{len(rows)} set(s)"

    def age(self, now: Optional[float] = None) -> Optional[float]:
        d = self.load()
        if not d:
            return None
        return (self.clock() if now is None else now) - float(d.get("iat", 0))

    def stage_rows(self, now: Optional[float] = None) -> Optional[List[Dict[str, Any]]]:
        """Rows for StageManager.sync_bookings. None: no usable line-up (do not sync). Names and promos only
        while the line-up is fresh and the promotion current."""
        now = self.clock() if now is None else now
        d = self.load()
        age = None if not d else now - float(d.get("iat", 0))
        if age is None or age > KEEP_S or age < -300:
            return None
        fresh = age <= FRESH_S
        out = []
        for r in d["rows"]:
            p = live_promo(r, now) if fresh else None
            out.append({"ref": r["ref"], "allotted_s": r["allotted_s"], "checked_in": r["checked_in"],
                        "cancelled": r["cancelled"], "name": p["name"] if p else "",
                        "promos": promo_lines(r, now) if p else []})
        return out

    def public_rows(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Rows whose promotion is live right now, from a fresh line-up only."""
        now = self.clock() if now is None else now
        age = self.age(now)
        if age is None or age > FRESH_S or age < -300:
            return []
        return [r for r in self.load()["rows"] if live_promo(r, now)]

    def summary(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = self.clock() if now is None else now
        d = self.load()
        if not d:
            return {"present": False}
        age = now - float(d.get("iat", 0))
        return {"present": True, "age_s": round(age, 1), "fresh": age <= FRESH_S, "sets": len(d["rows"]),
                "promoted": len(self.public_rows(now)), "checked_in": sum(1 for r in d["rows"] if r["checked_in"])}


def cache_for(paths: "box2_control.Paths", clock: Callable[[], float] = time.time) -> LineupCache:
    return LineupCache(paths.home / LINEUP_FILE, clock)


# --------------------------------------------------------------------------- chat
def info_provider(paths: "box2_control.Paths", clock: Callable[[], float] = time.time) -> Callable[[str, Any], Optional[str]]:
    """For box2_gateway.Gateway(info_provider=...): the answers to !comic !socials !tickets !next. The gateway
    calls it only in a public mode; None means "use the neutral answer". It never names anyone who is not
    promoted, and never says whether anyone is in the room otherwise."""
    cache = cache_for(paths, clock)

    def provide(kind: str, ctx: Any) -> Optional[str]:
        now = clock()
        if kind not in ("comic", "socials", "tickets", "next"):
            return None
        if not box2_control.service_alive(paths, now):
            return None
        sm = box2_control.read_json(paths.status).get("stage_manager") or {}
        rows = {r["ref"]: r for r in cache.public_rows(now)}
        if kind == "next":
            nxt = rows.get(str(sm.get("next") or ""))
            return f"Up next at BOX 2: {nxt['promo']['name']}." if nxt else None
        cur = rows.get(str(sm.get("current") or ""))
        if cur is None:
            return None
        p = cur["promo"]
        if kind == "comic":
            lead = {"running": "On stage now", "armed": "Coming up", "stopped": "Just performed"}.get(str(sm.get("timer")))
            return f"{lead}: {p['name']}. More: https://{LINEUP_PAGE}" if lead else None
        if kind == "socials":
            return f"{p['name']}: " + " ".join(p["socials"]) if p["socials"] else None
        # tickets
        if p["ticket_url"]:
            return f"{p['name']}" + (f" next: {p['next_show']}" if p["next_show"] else "") + f" - tickets: {p['ticket_url']}"
        return f"{p['name']} next: {p['next_show']}" if p["next_show"] else None

    return provide
