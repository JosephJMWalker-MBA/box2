"""``box2-stream lineup|timer|cue ...``: the stage manager from the command line (Issue #11 V5).

    box2-stream lineup [status]                 the set timer, the line-up counts and the cue state
    box2-stream lineup list                     tonight's line-up
    box2-stream lineup add [NAME] [--minutes N] a walk-up (NAME only if they agreed to it on air)
    box2-stream lineup checkin REF              a booking reference or a walk-up reference (w1, w2, ...)
    box2-stream lineup start                    call up the next checked-in performer (arms the timer)
    box2-stream lineup advance                  end this set, arm the next performer
    box2-stream lineup noshow                   the next performer is a no-show
    box2-stream lineup remove REF               take someone out of the line-up (ends their set if running)
    box2-stream timer start|stop                start (or resume) / stop the set timer now
    box2-stream timer extend MINUTES            1 to 10 minutes more (a set is at most an hour)
    box2-stream cue clear                       switch the light and sound cues off now
    box2-stream cue test light|chime [SECONDS] --confirm
                                                one bounded test of the configured light or chime, off air,
                                                outside show hours (ISSUE11_PHYSICAL_VALIDATION.md P5)

Every command goes through the shared gateway (the same path as the console, the website and chat) to the
stage manager inside the stream service. ``box2-stream stage`` is unchanged: it still puts the stage on air.
"""
from __future__ import annotations

import argparse
import json
from typing import List

try:
    import box2_control
    import box2_gateway as gw
    import box2_presentation
except ImportError:  # pragma: no cover
    from tools.jetson import box2_control, box2_presentation  # type: ignore
    from tools.jetson import box2_gateway as gw  # type: ignore

CommandError = box2_control.CommandError


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CommandError(f"{self.prog}: {message}")


def _run(c: "box2_control.Control", cid: str, args=None) -> int:
    res = gw.Gateway(c.paths).execute(gw.Principal.owner("cli", c.operator), cid, args or {})
    if not res.ok:
        raise CommandError(res.message)
    print(res.message)
    return 0


def status_text(c: "box2_control.Control") -> str:
    if not box2_control.service_alive(c.paths):
        return "The stream service is not running: no stage manager."
    sm = box2_control.read_json(c.paths.status).get("stage_manager") or {}
    if not sm:
        return "The stream service has not reported a stage manager yet."
    mm = box2_presentation.mmss
    timer = sm.get("timer")
    if timer == "running":
        head = f"Set running {mm(sm.get('elapsed_s'))} of {mm(sm.get('allotted_s'))} ({sm.get('state')})"
    elif timer == "armed":
        a = sm.get("auto_start") or {}
        head = (f"Armed: {sm.get('current')}; starts on stage presence {'yes' if a.get('presence') else 'no'} and "
                f"speech {'yes' if a.get('speech') else 'no'} (mic {'authorized' if a.get('mic') else 'NOT authorized: use timer start'})")
    elif timer == "stopped":
        head = f"Set ended at {mm(sm.get('elapsed_s'))} ({sm.get('ended_reason') or 'stopped'})"
    else:
        head = "No set."
    q = sm.get("queue") or {}
    cue = sm.get("cue") or {}
    lines = [head + (" [restored after a restart]" if sm.get("restored") else ""),
             "Line-up: " + (", ".join(f"{v} {k.replace('_', ' ')}" for k, v in sorted(q.items())) or "empty")
             + f"; next {sm.get('next') or 'nobody'}.",
             f"Cues: light {'ON' if cue.get('light') else 'off'} ({cue.get('reason') or '-'}), chimes {cue.get('chimes', 0)}, "
             f"actuator {cue.get('actuator', '?')}" + (f", FAULT {cue['fault']}" if cue.get("fault") else "") + "."]
    lu = box2_control.read_json(c.paths.status).get("lineup") or {}
    if lu.get("present"):
        lines.append(f"Website line-up: {lu.get('sets', 0)} set(s), {lu.get('checked_in', 0)} checked in, "
                     f"{lu.get('promoted', 0)} promoted" + ("" if lu.get("fresh") else
                                                            " (STALE: names and links are off until the link is back)") + ".")
    return "\n".join(lines)


def main(command: str, argv: List[str], c: "box2_control.Control") -> int:
    sub = argv[0] if argv else "status"
    rest = argv[1:]
    if command == "cue":
        if sub == "clear" and not rest:
            return _run(c, "cue.clear")
        if sub == "test" and rest and rest[0] in ("light", "chime") and "--confirm" in rest:
            nums = [x for x in rest[1:] if x != "--confirm"]
            args = {"kind": rest[0]}
            if nums:
                try:
                    args["seconds"] = float(nums[0])
                except ValueError:
                    raise CommandError("seconds must be a number from 1 to 5")
            return _run(c, "cue.test", args)
        raise CommandError("usage: box2-stream cue clear | cue test light|chime [SECONDS] --confirm "
                           "(the test may switch the real spotlight or chime: see ISSUE11_PHYSICAL_VALIDATION.md)")
    if command == "timer":
        if sub in ("start", "stop") and not rest:
            return _run(c, f"timer.{sub}")
        if sub == "extend" and len(rest) == 1:
            try:
                return _run(c, "timer.extend", {"minutes": float(rest[0])})
            except ValueError:
                raise CommandError("minutes must be a number")
        raise CommandError("usage: box2-stream timer start|stop|extend MINUTES")
    # lineup
    if sub == "status":
        if "--json" in rest:
            print(json.dumps(box2_control.read_json(c.paths.status).get("stage_manager") or {}, indent=1))
        else:
            print(status_text(c))
        return 0
    if sub in ("list", "start", "advance", "noshow") and not rest:
        return _run(c, f"stage.{sub}")
    if sub in ("checkin", "remove") and len(rest) == 1:
        return _run(c, f"stage.{sub}", {"booking": rest[0]})
    if sub == "add":
        p = _Parser(prog="box2-stream lineup add", add_help=False)
        p.add_argument("name", nargs="?", default="")
        p.add_argument("--minutes", type=float)
        p.add_argument("--ref", default="")
        a = p.parse_args(rest)
        args = {"name": a.name, "ref": a.ref}
        if a.minutes is not None:
            args["minutes"] = a.minutes
        return _run(c, "stage.add", {k: v for k, v in args.items() if v not in ("", None)})
    raise CommandError("usage: box2-stream lineup status|list|add|checkin|start|advance|noshow|remove "
                       "(see OWNER_COMMANDS.md)")
