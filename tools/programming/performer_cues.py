"""Private, expiring cards for the named stage browser only. No package or broadcast writer."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import stat

LABELS = (("recall", "Recall"), ("next", "Up next"), ("set", "Set list"), ("history", "History"),
          ("instruction", "Direction"), ("reminder", "Reminder"))


def read(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
                or st.st_nlink != 1 or st.st_size > 32768):
            raise ValueError("private cue file required")
        return json.loads(f.read(32769))


def card(path, now, package, presentation, elapsed, held):
    """Select only explicitly authored prompts, never peek into the next package item."""
    if not presentation.visible or presentation.concealed:
        return None
    try:
        obj = read(path)
        if not package or obj["package"] != package or obj["version"] != 1:
            return None
        a,b = obj["starts"],obj["expires"]
        if not (a <= now < b and b-a <= 6*3600 and math.isfinite(elapsed) and elapsed >= 0):
            return None
        matches = [c for c in obj["cards"] if c["segment"] == presentation.segment
                   and c["item"] == presentation.item]
        if len(matches) != 1:
            return None
        cue = matches[0]
        lines = []
        for key,label in LABELS:
            if key not in cue:
                continue
            v = cue[key]
            if not isinstance(v,str) or not v.isprintable() or not 1 <= len(v.strip()) <= 88:
                return None
            lines.append([label,v.strip()])
        seconds = int(elapsed)
        return dict(timer=f"{seconds//60:02}:{seconds%60:02}", held=bool(held), lines=lines)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return None
