"""Read a bounded local day edition. No credentials, model, private cue path or network."""
from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
SPONSOR = "THANKS TO OUR SPONSOR YURRMOM.COM"
HOUSE = "BOX 2 | CANTON REFINERY"
LIMIT = 32768


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def checked_text(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 140 or not value.isascii() or not value.isprintable():
        raise ValueError("invalid public text")
    return value


def load(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or info.st_nlink != 1 or info.st_size > LIMIT):
            raise ValueError("unsafe cache")
        return json.loads(f.read(LIMIT+1))


def active_messages(path):
    """Recheck the exact opt-in rows locally. A withdrawn, edited or unreadable row vanishes."""
    try:
        rows = load(path)["messages"]
        if not isinstance(rows, list):
            return set()
        return {digest(row) for row in rows if isinstance(row, dict)}
    except Exception:
        return set()


def lines(folder, now):
    """An expired or corrupt cache cannot resurrect old copy, even if the publisher dies."""
    today = datetime.fromtimestamp(now, NY).date().isoformat()
    root = Path(folder)
    pool = []
    try:
        obj = load(root/(today+".json"))
        body = obj["edition"]
        if obj["owner_review"] != digest(body) or body["date"] != today or body["v"] != 1:
            raise ValueError()
        if not isinstance(body["rows"], list) or len(body["rows"]) > 40:
            raise ValueError()
        allowed = None
        for row in body["rows"]:
            if "message_review" in row:
                if allowed is None:
                    allowed = active_messages(root.parent / "messages.json")
                if row["message_review"] not in allowed:
                    continue
            a, b = row["starts"], row["expires"]
            if not all(type(n) in (int, float) and math.isfinite(n) for n in (a,b)):
                raise ValueError()
            if a <= now < b:
                pool.append(checked_text(row["line"]))
    except Exception:
        pool = []
    guide = []
    try:
        info = load(root/"guide.json")
        if (0 <= now-info["at"] < 60 and now < info["until"] and info["date"] == today
                and isinstance(info["lines"], list)):
            guide = [checked_text(x) for x in info["lines"][:2]]
    except Exception:
        pass
    # Move through the pool every ten minutes. No identical non-sponsor line twice per roll.
    if pool:
        offset = (int(now//600)*3) % len(pool)
        pool = pool[offset:] + pool[:offset]
    unique = {SPONSOR.casefold()}
    out = []
    for line in guide + pool + [HOUSE]:
        key = " ".join(line.casefold().split())
        if key not in unique:
            unique.add(key)
            out.append(line)
        if len(out) >= 10:
            break
    return [line for start in range(0,len(out),5) for line in [SPONSOR] + out[start:start+5]]
