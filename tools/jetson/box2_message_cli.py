"""``box2-stream message ...``: the owner's broadcast ticker messages (Issue #11 V4).

    box2-stream message list
    box2-stream message add TEXT --hours N [--phase all|house|live|between] [--from "YYYY-MM-DD HH:MM"]
                                           [--until "YYYY-MM-DD HH:MM"] [--order N] [--profile ID]
                                           [--segment house_sign|chessheat_live|chess_chill|position_study]
    box2-stream message remove ID
    box2-stream message preview [--phase house|live|between] [--performer NAME] [--next NAME] [--png FILE]

Every message expires (``--hours`` or ``--until``; at most 90 days). Times are show-local (the schedule's time
zone, America/New_York by default). ``house`` is what runs in standby and private alike, so a house message
never reveals whether the room is in use. Text is checked before it is saved: printable characters, one line,
at most 140 characters, links only to the allowed domains. Adding and removing go through the shared command
gateway, the same path the website and the console use, and are audited without the text. ``--profile ID``
writes a message for one programming profile: it runs only while that program is live on the public stage.
``--segment ID`` writes a house line for one house-programming segment (layouts): it runs only in house
programming while that segment is on air.
"""
from __future__ import annotations

import argparse
from datetime import datetime
from typing import List

try:
    import box2_authority
    import box2_control
    import box2_gateway as gw
    import box2_presentation
except ImportError:  # pragma: no cover
    from tools.jetson import box2_authority, box2_control, box2_presentation  # type: ignore
    from tools.jetson import box2_gateway as gw  # type: ignore

CommandError = box2_control.CommandError


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CommandError(f"{self.prog}: {message}")


def parse_local(text: str, tz) -> float:
    try:
        dt = datetime.strptime(text.strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        raise CommandError(f'"{text}": use "YYYY-MM-DD HH:MM" (show-local time)')
    return box2_authority.localize_naive(dt, tz.key).timestamp()


def _run(c: "box2_control.Control", cid: str, args) -> int:
    res = gw.Gateway(c.paths).execute(gw.Principal.owner("cli", c.operator), cid, args)
    if not res.ok:
        raise CommandError(res.message)
    print(res.message)
    return 0


def main(argv: List[str], c: "box2_control.Control") -> int:
    sub = argv[0] if argv else "list"
    rest = argv[1:]
    tz = box2_authority.ShowSchedule.from_config(c.cfg).tz
    if sub == "list":
        return _run(c, "message.list", {})
    if sub == "remove":
        if len(rest) != 1:
            raise CommandError("usage: box2-stream message remove ID")
        return _run(c, "message.remove", {"id": rest[0]})
    if sub == "add":
        p = _Parser(prog="box2-stream message add", add_help=False)
        p.add_argument("text")
        p.add_argument("--phase", default="all")
        p.add_argument("--hours", type=float)
        p.add_argument("--from", dest="start", default="")
        p.add_argument("--until", default="")
        p.add_argument("--order", type=int)
        p.add_argument("--profile", default="")
        p.add_argument("--segment", default="")
        a = p.parse_args(rest)
        args = {"text": a.text, "phase": a.phase}
        if a.profile:
            args["profile"] = a.profile
        if a.segment:
            args["segment"] = a.segment
        if a.start:
            args["start_epoch"] = parse_local(a.start, tz)
        if a.until:
            args["end_epoch"] = parse_local(a.until, tz)
        if a.hours is not None:
            args["hours"] = a.hours
        if a.order is not None:
            args["order"] = a.order
        return _run(c, "message.add", args)
    raise CommandError("usage: box2-stream message list|add|remove|preview (see OWNER_COMMANDS.md)")


def preview_plan(c: "box2_control.Control", phase: str, performer: str = "", next_performer: str = "",
                 now: float = None, segment: str = None):
    """The plan the stream would show in ``phase`` now, with the owner's current messages and ticker files.
    ``segment``: the house-programming segment on air (layouts), whose own lines then run too."""
    import json
    import time as _time
    now = _time.time() if now is None else now
    if phase not in box2_presentation.PHASES:
        raise CommandError(f"--phase is one of {', '.join(box2_presentation.PHASES)}")
    mode = {"house": box2_authority.OperatingMode.STANDBY}.get(phase, box2_authority.OperatingMode.PUBLIC_STAGE)
    stage = box2_presentation.StageView()
    if phase == "live":
        stage = box2_presentation.StageView("performing", box2_presentation.display_name(performer or "Sample Comic"),
                                            elapsed_s=192, allotted_s=600,
                                            next_performer=box2_presentation.display_name(next_performer))
    elif phase == "between":
        stage = box2_presentation.StageView("between", next_performer=box2_presentation.display_name(next_performer))

    def read(name):
        try:
            return json.loads((c.paths.home / name).read_text())
        except (OSError, ValueError):
            return {}
    ticker, jokes = read("ticker.json"), read("jokes.json")
    pres = c.cfg.get("presentation") if isinstance(c.cfg.get("presentation"), dict) else {}
    store = gw.message_store(c.paths)
    sched = box2_authority.ShowSchedule.from_config(c.cfg)
    return box2_presentation.plan(now, mode, stage, ticker, jokes, store.active(now, phase, segment=segment), sched,
                                  settings=pres)
