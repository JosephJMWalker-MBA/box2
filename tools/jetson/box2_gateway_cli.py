"""``box2-stream gateway ...``: the owner's controls for the shared command gateway (Issue #11 V2).

    box2-stream gateway [status] [--json]          sources, pauses, grants, configuration problems
    box2-stream gateway off [--source S] [--command C]   pause every remote source (or one source / command)
    box2-stream gateway on  [--source S] [--command C]   resume
    box2-stream gateway grant SUBJECT CAPABILITY [--hours N] [--note TEXT]
    box2-stream gateway revoke SUBJECT [CAPABILITY]
    box2-stream gateway grants [--all]
    box2-stream gateway capabilities               what each capability allows (sensitive ones marked)
    box2-stream gateway try SUBJECT [--roles R,R] TEXT_OR_COMMAND   would it be allowed? (nothing is executed)

The pause works through state.json, needs neither the website nor chat, survives a restart and never affects
the CLI or the Director Console.
"""
from __future__ import annotations

import argparse
import json
import time
from typing import List

try:
    import box2_control
    import box2_gateway as gw
except ImportError:  # pragma: no cover
    from tools.jetson import box2_control, box2_gateway as gw  # type: ignore

CommandError = box2_control.CommandError


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CommandError(f"{self.prog}: {message}")


def _when(epoch) -> str:
    return "never" if epoch is None else time.strftime("%Y-%m-%d %H:%M", time.localtime(float(epoch)))


def _pause(c: "box2_control.Control", off: bool, source: str, command: str) -> str:
    if source and source not in gw.REMOTE_SOURCES:
        raise CommandError(f"--source is one of {', '.join(sorted(gw.REMOTE_SOURCES))} (the CLI and console "
                           "are never paused)")

    def apply(st):
        g = dict(st.get("gateway") or {})
        so, co = set(g.get("sources_off") or ()), set(g.get("commands_off") or ())
        if source:
            (so.add if off else so.discard)(source)
        elif command:
            (co.add if off else co.discard)(command)
        else:
            g["remote"] = "off" if off else "on"
            if not off:
                so.clear()
        g.update(sources_off=sorted(so), commands_off=sorted(co), seq=int(g.get("seq", 0) or 0) + 1,
                 epoch=time.time(), by=c.operator)
        st["gateway"] = g
    box2_control.mutate_state(c.paths, apply)
    what = f"source {source}" if source else (f"command {command}" if command else "all remote sources")
    c.audit("gateway-" + ("off" if off else "on"), target=what)
    return (f"Paused {what}." if off else f"Resumed {what}.") + " The CLI and the Director Console are unaffected."


def main(argv: List[str], c: "box2_control.Control") -> int:
    sub = argv[0] if argv and not argv[0].startswith("-") else "status"
    rest = argv[1:] if argv and not argv[0].startswith("-") else argv
    g = gw.Gateway(c.paths)
    now = time.time()
    if sub == "status":
        d = gw.describe(g, now)
        if "--json" in rest:
            print(json.dumps(d, indent=1))
            return 0
        print("Remote commands: " + ("PAUSED (box2-stream gateway on)" if d["remote_paused"] else "not paused")
              + (f"; paused sources: {', '.join(d['sources_paused'])}" if d["sources_paused"] else "")
              + (f"; paused commands: {', '.join(d['commands_paused'])}" if d["commands_paused"] else ""))
        for name, s in sorted(d["sources"].items()):
            print(f"  {name:<9} {'enabled' if s['enabled'] else 'off'}; default capabilities: "
                  f"{', '.join(s['capabilities']) or 'none'}")
        print("  twitch roles: " + "; ".join(f"{k}: {', '.join(v) or 'none'}" for k, v in d["twitch_roles"].items()))
        print(f"Owner grants: {len(d['grants'])}" + ("" if d["grants"] else " (none)"))
        for r in d["grants"]:
            print(f"  #{r['id']} {r['subject']} {r['capability']} until {_when(r['expires_epoch'])} {r['note']}")
        for p in d["problems"]:
            print(f"WARNING: {p}")
        return 0
    if sub in ("off", "on"):
        p = _Parser(prog=f"box2-stream gateway {sub}", add_help=False)
        p.add_argument("--source", default="")
        p.add_argument("--command", default="")
        a = p.parse_args(rest)
        print(_pause(c, sub == "off", a.source, a.command))
        return 0
    if sub == "grant":
        p = _Parser(prog="box2-stream gateway grant", add_help=False)
        p.add_argument("subject")
        p.add_argument("capability")
        p.add_argument("--hours", type=float, default=None)
        p.add_argument("--note", default="")
        a = p.parse_args(rest)
        if a.hours is not None and not 0 < a.hours <= 24 * 366:
            raise CommandError("--hours must be between 0 and 8784")
        try:
            gid = g.ledger.grant(a.subject, a.capability, c.operator, now,
                                 None if a.hours is None else now + a.hours * 3600, a.note)
        except gw.GatewayError as exc:
            raise CommandError(str(exc))
        c.audit("gateway-grant", subject=a.subject, capability=a.capability, grant=gid, hours=a.hours)
        warn = " SENSITIVE: this lets that account change what the room shows or records." \
            if a.capability in gw.SENSITIVE else ""
        print(f"Grant #{gid}: {a.subject} may use {a.capability} until {_when(None if a.hours is None else now + a.hours * 3600)}."
              f"{warn} Revoke: box2-stream gateway revoke {a.subject} {a.capability}")
        return 0
    if sub == "revoke":
        if not 1 <= len(rest) <= 2:
            raise CommandError("usage: box2-stream gateway revoke SUBJECT [CAPABILITY]")
        n = g.ledger.revoke(rest[0], rest[1] if len(rest) == 2 else None, c.operator, now)
        c.audit("gateway-revoke", subject=rest[0], capability=rest[1] if len(rest) == 2 else "all", revoked=n)
        print(f"Revoked {n} grant(s) for {rest[0]}. It takes effect on the next command.")
        return 0
    if sub == "grants":
        rows = g.ledger.grants(now, include_inactive="--all" in rest)
        if not rows:
            print("No grants.")
        for r in rows:
            state = "active" if r["active"] else ("revoked" if r["revoked_epoch"] else "expired")
            print(f"#{r['id']} {r['subject']} {r['capability']} {state}; granted {_when(r['granted_epoch'])} by "
                  f"{r['granted_by']}; until {_when(r['expires_epoch'])} {r['note']}")
        return 0
    if sub == "capabilities":
        for k, v in gw.CAPABILITIES.items():
            print(f"{k:<16} {'SENSITIVE ' if k in gw.SENSITIVE else ''}{v}")
        return 0
    if sub == "try":
        p = _Parser(prog="box2-stream gateway try", add_help=False)
        p.add_argument("subject")
        p.add_argument("--roles", default="")
        p.add_argument("text", nargs="+")
        a = p.parse_args(rest)
        text = " ".join(a.text)
        src = a.subject.split(":", 1)[0]
        principal = gw.Principal(src, a.subject, frozenset(r for r in a.roles.split(",") if r))
        parsed = gw.parse_chat(text) if text.startswith("!") else (text, {})
        if parsed is None:
            print("Not a command: chat would ignore it (no reply).")
            return 0
        dry = gw.Gateway(c.paths)
        res = dry._decide(principal, parsed[0], dry.registry.get(parsed[0]), parsed[1], now)
        if res is None:
            print(f"ALLOWED: {parsed[0]} (nothing was executed).")
        else:
            print(f"REFUSED ({res.reason}): {res.message or 'no reply'}")
        return 0
    raise CommandError(f"unknown gateway command {sub!r}: status, off, on, grant, revoke, grants, capabilities, try")
