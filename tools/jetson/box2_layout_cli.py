"""``box2-stream layout ...`` and ``box2-stream guide ...``: house-programming layouts (Issue #11).

    box2-stream layout status                      layouts, the segment on air, rotation, hold, ChessHeat feed
    box2-stream layout preview SEGMENT             what a segment would show now (text; nothing goes on air)
    box2-stream layout preview SEGMENT --png FILE  and a still (synthetic stand-ins for the room, ticker included)
    box2-stream layout previews --dir DIR          stills of every composition plus a contact sheet
    box2-stream layout hold SEGMENT [--minutes N]  hold one segment (until released, or for N minutes)
    box2-stream layout release                     release the hold
    box2-stream layout next                        move to the next available segment
    box2-stream layout rotation SEG=SECONDS,...    set the rotation ("default": back to config.json)
    box2-stream guide list | add TEXT [--order N] | remove ID

Segments: house_sign, chessheat_live, chess_chill, position_study. Layouts apply to house programming only
(standby, private and private rehearsal, which look the same). A live set or reading always keeps the
stage-first picture, and nothing here changes what the room shows. Every change goes through the shared
command gateway and is audited (guide text is not written to the audit).
"""
from __future__ import annotations

import argparse
from typing import List

try:
    import box2_control
    import box2_gateway as gw
except ImportError:  # pragma: no cover
    from tools.jetson import box2_control  # type: ignore
    from tools.jetson import box2_gateway as gw  # type: ignore

CommandError = box2_control.CommandError
USAGE = ("usage: box2-stream layout status|preview SEGMENT [--png FILE]|previews --dir DIR|hold SEGMENT "
         "[--minutes N]|release|next|rotation SPEC; box2-stream guide list|add TEXT|remove ID")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CommandError(f"{self.prog}: {message}")


def _run(c: "box2_control.Control", cid: str, args) -> int:
    res = gw.Gateway(c.paths).execute(gw.Principal.owner("cli", c.operator), cid, args)
    if not res.ok:
        raise CommandError(res.message)
    print(res.message)
    return 0


def main(command: str, argv: List[str], c: "box2_control.Control") -> int:
    """``command`` is "layout" or "guide". ``layout preview --png`` and ``layout previews`` are rendered by
    box2_stream (they need the ticker renderer); everything else is here."""
    sub = argv[0] if argv else ("status" if command == "layout" else "list")
    rest = argv[1:]
    if command == "guide":
        if sub == "list":
            return _run(c, "guide.list", {})
        if sub == "remove":
            if len(rest) != 1:
                raise CommandError("usage: box2-stream guide remove ID")
            return _run(c, "guide.remove", {"id": rest[0]})
        if sub == "add":
            p = _Parser(prog="box2-stream guide add", add_help=False)
            p.add_argument("text")
            p.add_argument("--order", type=int)
            a = p.parse_args(rest)
            args = {"text": a.text}
            if a.order is not None:
                args["order"] = a.order
            return _run(c, "guide.add", args)
        raise CommandError(USAGE)
    if sub == "status":
        return _run(c, "layout.status", {})
    if sub == "preview":
        if len(rest) != 1:
            raise CommandError("usage: box2-stream layout preview SEGMENT [--png FILE]")
        return _run(c, "layout.preview", {"segment": rest[0]})
    if sub == "hold":
        p = _Parser(prog="box2-stream layout hold", add_help=False)
        p.add_argument("segment")
        p.add_argument("--minutes", type=float)
        a = p.parse_args(rest)
        args = {"segment": a.segment}
        if a.minutes is not None:
            args["minutes"] = a.minutes
        return _run(c, "layout.hold", args)
    if sub == "release":
        return _run(c, "layout.release", {})
    if sub in ("next", "skip"):
        return _run(c, "layout.next", {})
    if sub == "rotation":
        if len(rest) != 1:
            raise CommandError("usage: box2-stream layout rotation house_sign=300,chess_chill=600 (or default)")
        return _run(c, "layout.rotation", {"spec": rest[0]})
    raise CommandError(USAGE)
