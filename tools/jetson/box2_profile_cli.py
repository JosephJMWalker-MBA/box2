"""``box2-stream profile ...``: programming profiles (Issue #11 Oration and Programming Profiles).

    box2-stream profile list                       the profiles (stand-up is the default)
    box2-stream profile fields [ID]                what a profile asks for (public fields can go on air)
    box2-stream profile select ID                  choose what to prepare: a draft; nothing goes on air
    box2-stream profile set FIELD=VALUE ...        describe it (an empty VALUE clears that field)
    box2-stream profile news add "HEADLINE" --kind reported|commentary|unverified [--source S --date YYYY-MM-DD]
                                                   [--url URL]
    box2-stream profile news remove N
    box2-stream profile show                       the draft, the live program and what is still missing
    box2-stream profile preview [--png FILE]       what the draft would show on air (nothing goes on air)
    box2-stream profile clear                      forget the draft
    box2-stream profile begin private [--minutes N] [--guest-consent TEXT]
    box2-stream profile begin public [--rehearsal-minutes N] [--record]
    box2-stream profile end [--then stay|standby|private]

Choosing a profile changes what the broadcast looks and sounds like while that program is live on the public
stage; it never decides whether the room is on air, recorded or transcribed. ``begin private`` starts a private
rehearsal (recorded on this device only; house programming stays on air). ``begin public`` puts the stage on
air if it is not already (with ``--rehearsal-minutes``, a timed public rehearsal) and shows the program's
titles, ticker and colours; ``--record`` also records it. The program's details leave the broadcast when it
ends or the room leaves the public stage. Every command goes through the shared command gateway, the same path
as the Director Console and the website, and is audited without the values entered.
"""
from __future__ import annotations

import argparse
import json
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    import box2_authority
    import box2_control
    import box2_gateway as gw
    import box2_presentation
    import box2_profiles
except ImportError:  # pragma: no cover
    from tools.jetson import box2_authority, box2_control, box2_presentation, box2_profiles  # type: ignore
    from tools.jetson import box2_gateway as gw  # type: ignore

CommandError = box2_control.CommandError
USAGE = ("usage: box2-stream profile list|fields|select|set|news|show|preview|clear|begin|end "
         "(see OWNER_COMMANDS.md)")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CommandError(f"{self.prog}: {message}")


def _run(c: "box2_control.Control", cid: str, args: Dict[str, Any]) -> int:
    res = gw.Gateway(c.paths).execute(gw.Principal.owner("cli", c.operator), cid, args)
    if not res.ok:
        raise CommandError(res.message)
    print(res.message)
    return 0


def fields_text(catalog: "box2_profiles.Catalog", pid: str) -> str:
    p = catalog.require(pid)
    out = [f"{p.label} ({p.id}): {p.description}".rstrip(": ")]
    if not p.available:
        out.append(f"Not available yet: {p.unavailable_reason}")
    for f in p.fields:
        req = " required to go public;" if f.name in p.required_public else ""
        kind = f"one of {', '.join(f.choices)}" if f.choices else f.kind
        out.append(f"  {f.name:<14} {f.label} ({'on air' if f.public else 'private'};{req} {kind})"
                   + (f" - {f.help}" if f.help else ""))
    if p.rights_required:
        out.append("  A public reading needs rights set to a verified value; private practice needs nothing.")
    if p.news:
        out.append("  News items: box2-stream profile news add \"HEADLINE\" --kind reported --source AP --date "
                   "YYYY-MM-DD (or --kind commentary / unverified).")
    out.append(box2_profiles.METADATA_NOTE)
    return "\n".join(out)


def parse_assignments(items: List[str]) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise CommandError(f'"{item}": use FIELD=VALUE (quote values with spaces: speaker="Ruth Example")')
        k, v = item.split("=", 1)
        k = k.strip()
        if not k:
            raise CommandError(f'"{item}": the field name is missing')
        values[k] = v
    if not values:
        raise CommandError("usage: box2-stream profile set FIELD=VALUE [FIELD=VALUE ...]")
    return values


def preview_plan(c: "box2_control.Control", now: Optional[float] = None
                 ) -> Tuple[Optional["box2_presentation.Plan"], Optional["box2_profiles.ProgramView"]]:
    """The plan the stream would show if the draft began on the public stage now (with the owner messages
    written for it). Stand-up: (None, None), the comedy presentation (``message preview --phase live``)."""
    now = time.time() if now is None else now
    catalog = c.catalog()
    draft = c.program_store.load().get("draft")
    if not draft:
        raise CommandError("No profile is selected: box2-stream profile select ID")
    p = catalog.get(draft.get("profile"))
    if p is None:
        raise CommandError(f"The selected profile {draft.get('profile')!r} is no longer configured; select again.")
    if p.legacy:
        return None, None
    view = box2_profiles.view_for(p, draft.get("metadata") or {}, draft.get("news") or [], now - 192.0, now,
                                  c.link_domains())

    def read(name):
        try:
            return json.loads((c.paths.home / name).read_text())
        except (OSError, ValueError):
            return {}
    pres = c.cfg.get("presentation") if isinstance(c.cfg.get("presentation"), dict) else {}
    msgs = box2_profiles.program_messages(gw.message_store(c.paths), now, view)
    plan = box2_presentation.plan(now, box2_authority.OperatingMode.PUBLIC_STAGE, box2_presentation.StageView(),
                                  read("ticker.json"), read("jokes.json"), msgs,
                                  box2_authority.ShowSchedule.from_config(c.cfg), settings=pres, program=view)
    return plan, view


def main(argv: List[str], c: "box2_control.Control") -> int:
    """Everything but ``preview --png`` (box2_stream renders the still)."""
    sub = argv[0] if argv else "show"
    rest = argv[1:]
    if sub == "list":
        return _run(c, "profile.list", {})
    if sub == "fields":
        draft = c.program_store.load().get("draft") or {}
        pid = rest[0] if rest else draft.get("profile")
        if not pid:
            raise CommandError("usage: box2-stream profile fields ID (or select a profile first)")
        try:
            print(fields_text(c.catalog(), pid))
        except box2_profiles.ProfileError as exc:
            raise CommandError(str(exc))
        return 0
    if sub == "show":
        return _run(c, "profile.show", {})
    if sub == "select":
        if len(rest) != 1:
            raise CommandError("usage: box2-stream profile select ID (box2-stream profile list)")
        return _run(c, "profile.select", {"profile": rest[0]})
    if sub == "set":
        return _run(c, "profile.set", {"values": json.dumps(parse_assignments(rest))})
    if sub == "clear":
        return _run(c, "profile.clear", {})
    if sub == "news":
        op = rest[0] if rest else ""
        if op == "remove" and len(rest) == 2:
            return _run(c, "profile.news.remove", {"number": rest[1]})
        if op == "add":
            p = _Parser(prog="box2-stream profile news add", add_help=False)
            p.add_argument("headline")
            p.add_argument("--kind", required=True, choices=box2_profiles.NEWS_KINDS)
            p.add_argument("--source", default="")
            p.add_argument("--date", default="")
            p.add_argument("--url", default="")
            a = p.parse_args(rest[1:])
            return _run(c, "profile.news.add", {"headline": a.headline, "kind": a.kind, "source": a.source,
                                                "date": a.date, "url": a.url})
        raise CommandError('usage: box2-stream profile news add "HEADLINE" --kind KIND ... | news remove N')
    if sub == "begin":
        if not rest or rest[0] not in box2_profiles.AUDIENCES:
            raise CommandError("usage: box2-stream profile begin private [--minutes N] | "
                               "begin public [--rehearsal-minutes N] [--record]")
        p = _Parser(prog=f"box2-stream profile begin {rest[0]}", add_help=False)
        args: Dict[str, Any] = {"audience": rest[0]}
        if rest[0] == "private":
            p.add_argument("--minutes", type=float)
            p.add_argument("--guest-consent", default="")
            a = p.parse_args(rest[1:])
            if a.minutes is not None:
                args["minutes"] = a.minutes
            if a.guest_consent:
                args["guest_consent"] = a.guest_consent
        else:
            p.add_argument("--rehearsal-minutes", type=float)
            p.add_argument("--record", action="store_true")
            a = p.parse_args(rest[1:])
            if a.rehearsal_minutes is not None:
                args["rehearsal_minutes"] = a.rehearsal_minutes
            if a.record:
                args["record"] = True
        return _run(c, "profile.begin", args)
    if sub == "end":
        p = _Parser(prog="box2-stream profile end", add_help=False)
        p.add_argument("--then", default="stay", choices=("stay", "standby", "private"))
        a = p.parse_args(rest)
        return _run(c, "profile.end", {"then": a.then})
    raise CommandError(USAGE)


def preview_text(plan: "box2_presentation.Plan", view: "box2_profiles.ProgramView") -> str:
    lines = [f"{view.label}: badge \"{plan.badge}\" (preview only; nothing goes on air)",
             "Lower third: " + " / ".join(view.lower_lines)]
    if view.show_elapsed:
        lines.append("Timer: elapsed" + (f" of {box2_presentation.mmss(view.target_s)}" if view.target_s else ""))
    lines.append("Ticker, in order:")
    lines += [f"  * {m}" for m in plan.messages]
    cap = view.captions or {}
    lines.append(f"Sound: {view.music_live}{'' if view.ads else ', no sponsor breaks'}. Performer cues: "
                 f"{'on' if view.stage_cues else 'off'}. Framing: {view.framing}. Captions: "
                 + ("shown when captions are authorized and on" if cap.get("enabled") else "off for this profile"))
    return "\n".join(lines)
