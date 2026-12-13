"""Shared text rules for programming content (ticker lines, titles, topics, headlines).

Reuses the broadcast rules already in the dev branch rather than defining new ones:

* ``box2_presentation.safe_text``: printable ASCII for the broadcast fonts, one line, a length limit and links
  only to allowed domains;
* ``box2_promo``'s contact-detail pattern (emails, phone numbers) and its social platforms.

Nothing here draws or stores anything.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional, Sequence

try:
    import box2_presentation
    import box2_promo
except ImportError:  # pragma: no cover - the normal path inside the repository
    from tools.jetson import box2_presentation, box2_promo  # type: ignore

DEFAULT_LINK_DOMAINS = tuple(box2_presentation.DEFAULT_LINK_DOMAINS)
CONTACT = box2_promo._CONTACT                       # emails and phone numbers: never on air
SOCIAL_PLATFORMS = tuple(sorted(set(box2_promo.SOCIAL_HOSTS.values())))
HANDLE = re.compile(r"@?([A-Za-z0-9_]{1,30})")
LIVE_CLAIM = box2_presentation.LIVE_CLAIM            # "NOW ON STAGE ..." only from real stage data


class ContentError(ValueError):
    """Content refused. The message names the field and the rule, never concealed content."""


def line(text: Any, what: str, max_len: int = box2_presentation.MAX_MESSAGE,
         link_domains: Sequence[str] = DEFAULT_LINK_DOMAINS, allow_live_claim: bool = False) -> str:
    """One broadcast-safe line, or ContentError."""
    try:
        s = box2_presentation.safe_text(text, max_len, link_domains=link_domains)
    except ValueError as exc:
        raise ContentError(f"{what}: {exc}") from None
    if CONTACT.search(s):
        raise ContentError(f"{what}: looks like an email address or phone number (never shown on air)")
    if not allow_live_claim and LIVE_CLAIM.match(s):
        raise ContentError(f"{what}: only the stage manager's real data may say who is on stage now")
    return s


def optional_line(text: Any, what: str, max_len: int = box2_presentation.MAX_MESSAGE) -> str:
    return "" if text in (None, "") else line(text, what, max_len)


def handle(platform: Any, value: Any, what: str) -> str:
    """'@name on Instagram'. Only known platforms, only the handle (no link)."""
    plat = str(platform or "").strip()
    match = {p.lower(): p for p in SOCIAL_PLATFORMS}.get(plat.lower())
    if not match:
        raise ContentError(f"{what}: platform must be one of {', '.join(SOCIAL_PLATFORMS)}")
    m = HANDLE.fullmatch(str(value or "").strip())
    if not m:
        raise ContentError(f"{what}: a handle is 1 to 30 letters, digits or '_' (a '.' would read as a web "
                           "address on air, which the ticker allows only for Box 2's own sites)")
    return f"@{m.group(1)} on {match}"


def iso_date(value: Any, what: str, not_after: Optional[date] = None) -> date:
    try:
        d = date.fromisoformat(str(value))
    except ValueError:
        raise ContentError(f"{what}: {value!r} is not a YYYY-MM-DD date") from None
    if not_after is not None and d > not_after:
        raise ContentError(f"{what}: {d.isoformat()} is in the future")
    return d


def https_url(value: Any, what: str) -> str:
    url = box2_promo.https_url(value)
    if not url:
        raise ContentError(f"{what}: must be a plain https link (no credentials, port or IP address)")
    return url
