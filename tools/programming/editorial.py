"""Preview a local edition. Only explicit approval of its exact digest can populate the renderer cache."""
from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta
import json
import math
import os
from pathlib import Path
import tempfile
import time as wall

from tools.jetson import box2_editorial as feed
from . import text as T, ticker as K


def store(path, obj):
    data = json.dumps(obj, allow_nan=False, sort_keys=True).encode()
    if len(data) > feed.LIMIT:
        raise ValueError("edition too large")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def prepare(draft, *, include_jokes=False, messages=()):
    day = T.iso_date(draft["date"], "edition")
    start = datetime.combine(day, time(), feed.NY).timestamp()
    end = datetime.combine(day+timedelta(days=1), time(), feed.NY).timestamp()
    rows = []
    def add(text, source="", a=start, b=end):
        if not start <= a < b <= end:
            raise ValueError("outside edition window")
        rows.append(dict(line=T.line(text,"edition line"), source=source, starts=a, expires=b))

    for fact in draft.get("events", []):
        when = T.iso_date(fact["occurred"], "historical date")
        if (when.month,when.day) != (day.month,day.day) or when >= day:
            raise ValueError("historical event is not on this date")
        source = T.https_url(fact["source"],"source")
        if not fact.get("verified_by","").strip():
            raise ValueError("verify the source before review")
        add(f"ON THIS DAY {when.year} | "+fact["fact"], source)
        if include_jokes and fact.get("joke"):
            add(f"COMEDY | "+fact["joke"], source)
    for row in draft.get("announcements", []):
        kind = row["kind"]
        if kind not in ("music","project","booking") or (kind == "booking" and row.get("authorized") is not True):
            raise ValueError("unapproved announcement")
        add(kind.upper()+" | "+row["text"], b=float(row["expires"]))
    for msg in messages:
        # Accept only explicit ids, all-phase opt-ins. Never export a consent record or a private note.
        if str(msg["id"]) not in draft.get("message_ids", []):
            continue
        if K.kind_of(msg) not in ("promo","performer","announcement") or set(msg.get("phases",())) != set(K.PHASES):
            raise ValueError("not an all-phase promotion")
        if msg.get("segments") or msg.get("program_segments") or msg.get("profiles"):
            raise ValueError("scoped copy belongs to its segment")
        a = start if msg.get("start_epoch") is None else max(float(msg["start_epoch"]),start)
        b = min(float(msg["end_epoch"]),end)
        if not math.isfinite(a+b) or not K._active_rows([msg], a, K.TickerContext()):
            raise ValueError("promotion needs valid timing and consent")
        add(msg["text"], a=a, b=b)
        rows[-1]["message_review"] = feed.digest(msg)
    if len(rows) > 40:
        raise ValueError("too many lines")
    return dict(v=1,date=day.isoformat(),rows=rows)


def approve(folder, edition, receipt, now):
    if receipt != feed.digest(edition) or edition["date"] < datetime.fromtimestamp(now, feed.NY).date().isoformat():
        raise ValueError("expired or changed since owner review")
    store(Path(folder)/(edition["date"]+".json"), dict(edition=edition, owner_review=receipt))


def publish_guide(root, now):
    from .schedule import ProgramSchedule
    path = Path(root)/"editions"/"guide.json"
    try:
        schedule = ProgramSchedule.load(Path(root)/"program_schedule.json")
        _, upcoming = schedule.now_next(now)
        until = min(now+60,upcoming.start_epoch) if upcoming else now
        lines = schedule.guide_lines(now, max_lines=2) if upcoming else []
    except Exception:
        until, lines = now, []
    store(path, dict(at=now,until=until,date=datetime.fromtimestamp(now,feed.NY).date().isoformat(),lines=lines))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("draft", type=Path)
    ap.add_argument("--root",type=Path,default=Path.home()/"box2-programming")
    ap.add_argument("--include-jokes",action="store_true")
    ap.add_argument("--approve-preview")
    a = ap.parse_args(argv)
    draft = json.loads(a.draft.read_text())
    rows = K.TickerStore(a.root/"messages.json").load() if draft.get("message_ids") else []
    edition = prepare(draft,include_jokes=a.include_jokes,messages=rows)
    if a.approve_preview:
        approve(a.root/"editions",edition,a.approve_preview,wall.time())
        print("Saved reviewed edition",edition["date"])
    else:
        print(json.dumps(edition,indent=2))
        print("Review digest",feed.digest(edition))


if __name__ == "__main__":
    main()
