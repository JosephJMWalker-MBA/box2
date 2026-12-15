"""Offline simulator for audience participation. No chat connection: messages come from a file.

    python3 -m tools.audience simulate CHAT.jsonl --root DIR --public [--set-running] [--enable FEATURES]
    python3 -m tools.audience status --root DIR

CHAT.jsonl holds one ``{"viewer": ..., "text": ..., "t": epoch}`` per line. The output counts what happened to
the messages; it never prints a viewer id.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Optional, Sequence
from zoneinfo import ZoneInfo

from tools.programming.runtime import default_root

from . import participation as A


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.audience", description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=str(default_root()))
    ap.add_argument("--tz", default="America/New_York")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("simulate", help="feed a file of chat messages through the rules (offline)")
    s.add_argument("chat")
    s.add_argument("--public", action="store_true", help="pretend the broadcast is public (default: not)")
    s.add_argument("--set-running", action="store_true")
    s.add_argument("--enable", default="", help=f"comma-separated: {','.join(A.FEATURES)} (default: none)")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    ctx = {"public": False, "set_running": False}
    try:
        p = A.Participation(Path(a.root), ZoneInfo(a.tz), lambda: ctx)
        if a.cmd == "status":
            print(json.dumps(p.status(), indent=1))
            return 0
        feats = [f for f in a.enable.split(",") if f.strip()]
        if feats:
            p.configure(True, feats, by="simulator")
        ctx.update(public=a.public, set_running=a.set_running)
        tally: Counter = Counter()
        for n, ln in enumerate(Path(a.chat).read_text().splitlines(), 1):
            if not ln.strip():
                continue
            try:
                r = json.loads(ln)
                line = A.ChatLine(str(r["viewer"]), str(r["text"]), float(r["t"]))
            except (ValueError, KeyError, TypeError):
                tally["unreadable line"] += 1
                continue
            o = p.ingest(line)
            tally[f"{o.kind}: {'accepted' if o.accepted else o.reason}"] += 1
        for k, v in sorted(tally.items()):
            print(f"{v:6d}  {k}")
        print(json.dumps(p.status(), indent=1))
        return 0
    except (A.AudienceError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
