"""BOX2 shared command gateway (Issue #11 V2).

Every way of asking the Jetson to do something passes through one policy here:

    the local CLI and Director Console   (source "cli" / "console": the owner, at the Jetson or on its LAN)
    the website admin at box2.yurrmom.com (source "website": signed envelopes fetched by the Jetson, V3)
    Twitch broadcaster / moderators / chat (source "twitch": chat adapter, V6)
    future conversational controls        (source "agent": signed envelopes, like the website)
    the simulator used by tests and drills (source "simulator")

The gateway decides; ``box2_control.Control`` (the M5 command layer) acts; the stream service enforces through
the authority kernel. There is no second authority engine: the website and chat only *ask*.

Policy, in order (each layer can only narrow the one above):

1. **Invariants (code).** Only registered commands exist: there is no shell, PTZ, configuration, firmware or
   deletion command for any remote source. Sensitive capabilities (public visibility, starting the stream,
   resuming the schedule, private or public capture) are never given by a role or a source default: only by an
   explicit, named, owner grant (``box2-stream gateway grant``), which can expire and be revoked. Commands that
   raise exposure need ``confirm_public`` from every source but the CLI.
2. **Master switch and kill switch.** Remote sources ship off (``gateway.sources.<s>.enabled``), and
   ``box2-stream gateway off`` stops all remote sources at once through state.json. Local sources (CLI, console)
   are never blocked by either: the venue works without the website, chat or an agent.
3. **Operating mode.** Per command (e.g. queue advancement only in a public mode).
4. **Command.** Enabled per command (``gateway.commands.<id>.enabled``), argument validation, rate limits.
5. **Capability.** What this principal holds: local owner = everything; remote = source defaults and role
   defaults (never sensitive) plus owner grants.

Signed envelopes (website, agent) add: HMAC-SHA256 over the exact body bytes, per-direction derived keys, key
id with revocation, issue time and expiry (at most ``MAX_TTL_S``), audience, and a nonce ledger so a command is
executed at most once. Every decision on a remote source, and every refusal, is written to the audit log.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, FrozenSet, Iterable, List, Optional, Tuple

try:
    import box2_authority
    import box2_control
    import box2_presentation
    import box2_profiles
    import box2_stage
    import box2_layout_model as box2_layouts
    import box2_showstart
except ImportError:  # pragma: no cover
    from tools.jetson import box2_authority, box2_control, box2_presentation, box2_profiles, box2_stage  # type: ignore
    from tools.jetson import box2_layout_model as box2_layouts  # type: ignore
    from tools.jetson import box2_showstart  # type: ignore

M = box2_authority.OperatingMode

# --------------------------------------------------------------------------- capabilities
CAPABILITIES: Dict[str, str] = {
    "status.read": "read the operating mode, on-air state and next show (no session titles or text)",
    "view.safe": "standby, private room, restore standby (reduce what the room shows)",
    "stream.off": "stop the stream",
    "capture.stop": "finish or cancel a rehearsal or recording (kept or cancelled, never deleted)",
    "cue.clear": "clear performer cues (light and sound) at once",
    "stage.manage": "performer queue: check-in, advance, no-show (V5)",
    "timer.control": "performance timer: arm, start, stop, extend (V5)",
    "message.post": "owner messages on the broadcast ticker (V4)",
    "promo.control": "show or hide a performer's approved promotion (V6)",
    "public.read": "public read-only chat commands (!time !schedule !next !comic !socials !tickets)",
    "profile.manage": ("programming profiles: choose and describe a program, preview it, begin or end it (beginning "
                       "also needs the grant for what it starts; a profile never puts the room on air by itself)"),
    "layout.manage": ("house-programming layouts: hold, skip or rotate segments, edit the program guide, preview "
                      "(house programming only; it never changes what the room shows and never interrupts a set)"),
    # sensitive: only through an explicit owner grant, never a role or a source default
    "view.public": "put the stage on air (stage, public rehearsal)",
    "view.auto": "resume the nightly schedule (puts the stage on air during show hours)",
    "stream.on": "start the stream",
    "capture.private": "start a private rehearsal recording",
    "capture.public": "start recording a public performance",
}
SENSITIVE: FrozenSet[str] = frozenset({"view.public", "view.auto", "stream.on", "capture.private", "capture.public"})
LOCAL_SOURCES = frozenset({"cli", "console"})
REMOTE_SOURCES = frozenset({"website", "twitch", "agent", "simulator"})
ROLES = ("viewer", "subscriber", "vip", "moderator", "broadcaster")
WILDCARD_GRANT_SOURCES = frozenset({"website", "agent"})  # "website:*" = any authenticated website admin

DEFAULT_SOURCE_CAPS: Dict[str, Tuple[str, ...]] = {
    "website": ("status.read", "view.safe", "capture.stop", "cue.clear"),
    "agent": ("status.read",),
    "simulator": ("status.read", "public.read"),
    "twitch": (),
}
DEFAULT_ROLE_CAPS: Dict[str, Tuple[str, ...]] = {  # Twitch roles; sensitive capabilities are removed whatever is set
    "viewer": ("public.read",), "subscriber": ("public.read",), "vip": ("public.read",),
    "moderator": ("public.read", "status.read", "cue.clear"),
    "broadcaster": ("public.read", "status.read", "cue.clear"),
}
MAX_TTL_S = 120.0
CLOCK_SKEW_S = 30.0
CHAT_STALE_S = 30.0


class GatewayError(Exception):
    pass


@dataclass(frozen=True)
class Principal:
    source: str
    subject: str
    roles: FrozenSet[str] = frozenset()
    display: str = ""

    @property
    def local(self) -> bool:
        return self.source in LOCAL_SOURCES

    def as_audit(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"source": self.source, "subject": self.subject}
        if self.display and self.source == "twitch":  # public chat names, so the owner can recognise who asked
            d["display"] = clean_text(self.display, 40)
        if self.roles:
            d["roles"] = sorted(self.roles)
        return d

    @classmethod
    def owner(cls, source: str = "cli", operator: str = "owner") -> "Principal":
        if source not in LOCAL_SOURCES:
            raise GatewayError(f"{source} is not a local source")
        return cls(source, operator)


@dataclass
class Result:
    ok: bool
    message: str
    reason: str = "accepted"
    command: str = ""
    data: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "message": self.message, "reason": self.reason, "command": self.command,
                **({"data": self.data} if self.data else {})}


# --------------------------------------------------------------------------- arguments
@dataclass(frozen=True)
class Arg:
    kind: str                  # int | float | str | bool | choice
    required: bool = False
    lo: float = 0
    hi: float = 0
    max_len: int = 200
    choices: Tuple[str, ...] = ()
    audit: bool = True         # False: never written to the audit log (titles, consent references, text)


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_text(value: Any, max_len: int) -> str:
    text = _CONTROL.sub("", str(value)).replace("\r", " ").replace("\n", " ").strip()
    return text[:max_len]


def validate_args(spec: Dict[str, Arg], args: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    unknown = set(args) - set(spec) - {"confirm_public"}
    if unknown:
        raise ValueError(f"unknown argument(s): {', '.join(sorted(unknown))}")
    out: Dict[str, Any] = {}
    for name, a in spec.items():
        if name not in args or args[name] in (None, ""):
            if a.required:
                raise ValueError(f"{name} is required")
            continue
        v = args[name]
        if a.kind in ("int", "float"):
            if isinstance(v, bool):
                raise ValueError(f"{name} must be a number")
            try:
                num = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{name} must be a number")
            if num != num or not a.lo <= num <= a.hi:
                raise ValueError(f"{name} must be between {a.lo:g} and {a.hi:g}")
            out[name] = int(num) if a.kind == "int" else num
        elif a.kind == "bool":
            if not isinstance(v, bool):
                raise ValueError(f"{name} must be true or false")
            out[name] = v
        elif a.kind == "choice":
            if str(v) not in a.choices:
                raise ValueError(f"{name} must be one of {', '.join(a.choices)}")
            out[name] = str(v)
        else:
            out[name] = clean_text(v, a.max_len)
    out["confirm_public"] = args.get("confirm_public") is True or args.get("confirm_public") == "yes"
    return out


# --------------------------------------------------------------------------- house-programming layouts (Issue #11)
def _layout_store(ctx: Ctx) -> "box2_layouts.LayoutStore":
    return box2_layouts.LayoutStore(ctx.gateway.paths.home / box2_layouts.STATE_FILE)


def _layout_settings(ctx: Ctx) -> Dict[str, Any]:
    return box2_layouts.settings(ctx.control.cfg)


def _layout_off_note(s: Dict[str, Any]) -> str:
    return "" if s["enabled"] else " (layouts are off in config.json: this takes effect once they are enabled)"


def _layout_live(ctx: Ctx) -> Optional[Dict[str, Any]]:
    """What the running stream reports (status.json "layout"), or None when it is not running."""
    if not box2_control.service_alive(ctx.gateway.paths, ctx.now):
        return None
    live = box2_control.read_json(ctx.gateway.paths.status).get("layout")
    return live if isinstance(live, dict) else None


def _layout_status(ctx: Ctx, args: Dict[str, Any]) -> str:
    s = _layout_settings(ctx)
    store = _layout_store(ctx)
    eff = store.effective(s, ctx.now)
    feed = box2_layouts.cf.ChessFeed(ctx.gateway.paths.home, s).poll(ctx.now, force=True)
    lines = [f"Layouts: {'ON' if s['enabled'] else 'OFF (config.json layouts.enabled)'}; house programming only, "
             "never during a set or reading."]
    live = _layout_live(ctx)
    if live and live.get("enabled") and live.get("segment"):
        seg = box2_layouts.SEGMENTS.get(live["segment"], {}).get("label", live["segment"])
        nxt = live.get("next")
        lines.append(f"On air in house programming: {seg} ({live.get('why', '')})"
                     + (f"; next {box2_layouts.SEGMENTS.get(nxt, {}).get('label', nxt)}" if nxt else ""))
    elif s["enabled"]:
        lines.append("The stream service is not reporting a segment (not running, or in a live segment).")
    rot = ", ".join(f"{box2_layouts.SEGMENTS[sid]['label']} {int(d)} s" for sid, d in eff["rotation"])
    lines.append(f"Rotation{' (owner override)' if eff['overridden'] else ''}: {rot}")
    hold = eff["hold"]
    if hold:
        until = ("until released" if hold.get("until") is None else
                 f"until {_fmt_local(datetime.fromtimestamp(hold['until'], timezone.utc).astimezone(box2_authority.ShowSchedule.from_config(ctx.control.cfg).tz))}")
        lines.append(f"Hold: {box2_layouts.SEGMENTS[hold['segment']]['label']} {until}")
    lines.append(f"ChessHeat feed: {feed.status}" + (f", {int(feed.age_s)} s old" if feed.age_s is not None else "")
                 + f"; library {len(feed.library)}; validated studies {len(feed.studies)}")
    for sid in box2_layouts.SEGMENTS:
        c = box2_layouts.segment_content(sid, s, feed, ctx.now, ctx.now)
        lines.append(f"  {sid}: {box2_layouts.SEGMENTS[sid]['label']} -> {c.composition}"
                     + ("" if c.available else f" (unavailable: {c.reason})"))
    for p in feed.problems[:4]:
        lines.append(f"  feed problem: {p}")
    return "\n".join(lines)


def _layout_hold(ctx: Ctx, args: Dict[str, Any]) -> str:
    s = _layout_settings(ctx)
    by = f"{ctx.principal.source}:{ctx.principal.subject}"
    h = _layout_store(ctx).hold(args["segment"], args.get("minutes"), by, ctx.now)
    label = box2_layouts.SEGMENTS[h["segment"]]["label"]
    c = box2_layouts.segment_content(h["segment"], s, box2_layouts.cf.ChessFeed(ctx.gateway.paths.home, s).poll(
        ctx.now, force=True), ctx.now, ctx.now)
    avail = "" if c.available else f" It is unavailable now ({c.reason}); the rotation continues until it is."
    dur = "until released" if h["until"] is None else f"for {args['minutes']:g} min"
    return f"Holding {label} in house programming {dur}.{avail}{_layout_off_note(s)}"


def _layout_release(ctx: Ctx, args: Dict[str, Any]) -> str:
    had = _layout_store(ctx).release()
    return "Hold released; the rotation continues." if had else "There was no hold."


def _layout_next(ctx: Ctx, args: Dict[str, Any]) -> str:
    _layout_store(ctx).skip()
    return "House programming moves to the next available segment." + _layout_off_note(_layout_settings(ctx))


def _layout_rotation(ctx: Ctx, args: Dict[str, Any]) -> str:
    spec = (args.get("spec") or "").strip()
    store = _layout_store(ctx)
    if spec in ("", "default"):
        store.set_rotation(None)
        return "Rotation back to config.json."
    entries = box2_layouts.parse_rotation(spec)
    store.set_rotation(entries)
    return "Rotation set: " + ", ".join(f"{box2_layouts.SEGMENTS[a]['label']} {int(b)} s" for a, b in entries)


def _layout_preview(ctx: Ctx, args: Dict[str, Any]) -> str:
    s = _layout_settings(ctx)
    feed = box2_layouts.cf.ChessFeed(ctx.gateway.paths.home, s).poll(ctx.now, force=True)
    c = box2_layouts.segment_content(args["segment"], s, feed, ctx.now, ctx.now)
    head = (f"{box2_layouts.SEGMENTS[c.segment]['label']}: {c.composition}"
            + (f", badge {c.badge}" if c.badge else "") + (" [SYNTHETIC DATA]" if c.synthetic else ""))
    if not c.available:
        return f"{head}\nUnavailable: {c.reason} (the rotation skips it)."
    out = [head, "Panel:"] + [f"  {t}" for st, t in c.panel if st != "legend"]
    if c.ticker:
        out += ["Ticker leads with:"] + [f"  * {t}" for t in c.ticker]
    out.append("Nothing was put on air. The same in standby, private and private rehearsal.")
    return "\n".join(out)


def _guide_list(ctx: Ctx, args: Dict[str, Any]) -> str:
    rows = _layout_store(ctx).guide()
    return "\n".join(f"#{r['id']} [order {r['order']}] {r['text']}" for r in rows) if rows else "The program guide is empty."


def _guide_add(ctx: Ctx, args: Dict[str, Any]) -> str:
    row = _layout_store(ctx).guide_add(args["text"], f"{ctx.principal.source}:{ctx.principal.subject}", ctx.now,
                                       args.get("order"))
    return f"Guide line {row['id']} added: {row['text']}"


def _guide_remove(ctx: Ctx, args: Dict[str, Any]) -> str:
    if not _layout_store(ctx).guide_remove(args["id"]):
        raise ValueError(f"there is no guide line {args['id']}")
    return f"Guide line {args['id']} removed."


# --------------------------------------------------------------------------- registry
@dataclass
class Ctx:
    gateway: "Gateway"
    principal: Principal
    control: "box2_control.Control"
    decision: Any
    now: float
    caps: FrozenSet[str] = frozenset()


@dataclass(frozen=True)
class CommandSpec:
    id: str
    capability: str
    handler: Callable[[Ctx, Dict[str, Any]], str]
    args: Dict[str, Arg] = field(default_factory=dict)
    modes: Optional[FrozenSet[M]] = None      # None: any mode
    confirm: str = ""                         # "non_cli": confirm_public from every source but the CLI;
                                              # "remote": from remote sources (the console's schedule button)
    public: bool = False                      # public read-only: no audit on success, chat cooldowns
    summary: str = ""


class Registry:
    def __init__(self) -> None:
        self._specs: Dict[str, CommandSpec] = {}

    def add(self, spec: CommandSpec) -> None:
        if spec.capability not in CAPABILITIES:
            raise GatewayError(f"unknown capability {spec.capability}")
        if spec.capability in SENSITIVE and spec.public:
            raise GatewayError("a public command cannot need a sensitive capability")
        self._specs[spec.id] = spec

    def get(self, cid: str) -> Optional[CommandSpec]:
        return self._specs.get(cid)

    def ids(self) -> List[str]:
        return sorted(self._specs)


def _status_handler(ctx: Ctx, args: Dict[str, Any]) -> str:
    st = ctx.control.status(create_store=False)
    if ctx.principal.source == "twitch":
        # Replies are posted in public chat: say only whether the stage is live, never private, rehearsal,
        # recording or service details (the same line in every non-public mode).
        if st.get("public"):
            return "The stage is live now."
        return f"House programming is on; the stage is not live. Next live window {st.get('next_live_window_local') or 'not scheduled'}."
    nxt = st.get("next_live_window_local") or "none scheduled"
    return (f"{st['mode_label']} ({'on air' if st.get('public') else 'room not on air'}); "
            f"service {'running' if st['service_running'] else 'NOT running'}; "
            f"recording {'yes' if st['recording'] else 'no'}; next live window {nxt}.")


def _view(name: str) -> Callable[[Ctx, Dict[str, Any]], str]:
    return lambda ctx, args: ctx.control.set_view(name)


def _rehearse_private(ctx: Ctx, args: Dict[str, Any]) -> str:
    default = box2_control.session_settings(ctx.control.cfg)["default_minutes"]
    return ctx.control.rehearsal_start(args.get("minutes", default), title=args.get("title", ""),
                                       guest_consent=args.get("guest_consent", ""))[1]


def _local_time(ctx: Ctx) -> Tuple[datetime, Any]:
    sched = box2_authority.ShowSchedule.from_config(ctx.control.cfg)
    return datetime.fromtimestamp(ctx.now, timezone.utc).astimezone(sched.tz), sched


def _fmt_local(dt: datetime) -> str:
    return f"{dt:%a %b} {dt.day}, {dt.strftime('%I:%M %p').lstrip('0')} {dt.tzname()}"


def _public_time(ctx: Ctx, args: Dict[str, Any]) -> str:
    local, _ = _local_time(ctx)
    return f"It is {local.strftime('%I:%M %p').lstrip('0')} {local.tzname()} at BOX 2."


def _public_schedule(ctx: Ctx, args: Dict[str, Any]) -> str:
    provider = ctx.gateway.info_provider
    info = provider("schedule", ctx) if provider else None
    if info:
        return str(info)
    _, sched = _local_time(ctx)
    win = sched.next_window(datetime.fromtimestamp(ctx.now, timezone.utc))
    if not win:
        return "No live shows are scheduled right now."
    return f"Live comedy nights {sched.describe()}. Next: {_fmt_local(win[0].astimezone(sched.tz))}."


def _public_next(ctx: Ctx, args: Dict[str, Any]) -> str:
    provider = ctx.gateway.info_provider
    if ctx.decision is not None and ctx.decision.mode in box2_authority.PUBLIC_MODES and provider:
        info = provider("next", ctx)
        if info:
            return str(info)
    _, sched = _local_time(ctx)
    now = datetime.fromtimestamp(ctx.now, timezone.utc)
    win = sched.next_window(now)
    if win and win[0] <= now:
        return "The show is on now."
    return f"Next show: {_fmt_local(win[0].astimezone(sched.tz))}." if win else "No show is scheduled."


def _public_info(kind: str) -> Callable[[Ctx, Dict[str, Any]], str]:
    def handler(ctx: Ctx, args: Dict[str, Any]) -> str:
        # Only in a public mode, and only what the performer opted in to (V6 provider). Otherwise the same neutral
        # line in every mode, so the reply never discloses whether anyone is in the room.
        provider = ctx.gateway.info_provider
        if ctx.decision is not None and ctx.decision.mode in box2_authority.PUBLIC_MODES and provider:
            info = provider(kind, ctx)
            if info:
                return str(info)
        return {"comic": "No performer info is posted right now.",
                "socials": "No performer links are posted right now.",
                "tickets": "No ticket links are posted right now."}[kind]
    return handler


def message_store(paths: "box2_control.Paths") -> "box2_presentation.MessageStore":
    """The owner's ticker messages (V4); allowed link domains from config.json "presentation"."""
    cfg = paths.cfg()
    pres = cfg.get("presentation") if isinstance(cfg.get("presentation"), dict) else {}
    return box2_presentation.MessageStore(paths.home / "messages.json",
                                          link_domains=pres.get("link_domains") or box2_presentation.DEFAULT_LINK_DOMAINS)


MESSAGE_MAX_DAYS = 90


def _message_add(ctx: Ctx, args: Dict[str, Any]) -> str:
    phase = args.get("phase", "all")
    phases = box2_presentation.PHASES if phase == "all" else (phase,)
    start = args.get("start_epoch")
    if start is not None and not ctx.now - 86400 <= start <= ctx.now + MESSAGE_MAX_DAYS * 86400:
        raise ValueError("the start must be within the next 90 days")
    begin = start if start is not None else ctx.now
    end = args.get("end_epoch")
    if end is None and args.get("hours") is not None:
        end = begin + float(args["hours"]) * 3600
    if end is None:
        raise ValueError("give an end (hours or end_epoch): every message expires")
    if end - begin > MESSAGE_MAX_DAYS * 86400:
        raise ValueError("a message may run for at most 90 days")
    by = f"{ctx.principal.source}:{ctx.principal.subject}"
    segments: Tuple[str, ...] = ()
    if args.get("segment"):  # house segments (layouts): house programming only
        if phase not in ("all", box2_presentation.HOUSE):
            raise ValueError("a segment line runs only in house programming (phase house)")
        if args.get("profile"):
            raise ValueError("a line is for a house segment or for a program, not both")
        phases = (box2_presentation.HOUSE,)
        segments = (args["segment"],)
    scope: Tuple[str, ...] = ()
    if args.get("profile"):  # shown only while that program is live (programming profiles)
        try:
            scope = (ctx.control.catalog().require(args["profile"]).id,)
        except box2_profiles.ProfileError as exc:
            raise ValueError(str(exc))
    row = message_store(ctx.gateway.paths).add(args["text"], phases, start=start, end=end, order=args.get("order"),
                                               created_by=by[:80], now=ctx.now, profiles=scope,
                                               segments=segments)
    tz = box2_authority.ShowSchedule.from_config(ctx.control.cfg).tz
    until = _fmt_local(datetime.fromtimestamp(end, timezone.utc).astimezone(tz))
    only = f"; only during {scope[0]}" if scope else ""
    if segments:
        only = f"; only during {box2_layouts.SEGMENTS[segments[0]]['label']} in house programming"
        phase = box2_presentation.HOUSE
    return f"Message {row['id']} added ({phase}{only}, order {row['order']}, until {until}): {row['text']}"


def _message_remove(ctx: Ctx, args: Dict[str, Any]) -> str:
    if not message_store(ctx.gateway.paths).remove(args["id"]):
        raise ValueError(f"there is no message {args['id']}")
    return f"Message {args['id']} removed."


def _message_list(ctx: Ctx, args: Dict[str, Any]) -> str:
    rows = message_store(ctx.gateway.paths).load()
    if not rows:
        return "No owner messages."
    out = []
    for r in sorted(rows, key=lambda r: (int(r.get("order", 0) or 0), str(r["id"]))):
        end = r.get("end_epoch")
        start = r.get("start_epoch")
        state = ("expired" if end is not None and ctx.now >= float(end) else
                 "scheduled" if start is not None and ctx.now < float(start) else "active")
        scope = f"; only during {','.join(r['profiles'])}" if r.get("profiles") else ""
        if r.get("segments"):
            scope += f"; only during house segment {','.join(r['segments'])}"
        out.append(f"#{r['id']} [{state}; {','.join(r.get('phases') or [])}{scope}; order {r.get('order')}] "
                   f"{r.get('text', '')}")
    return "\n".join(out)


def _stage_op(op: str) -> Callable[[Ctx, Dict[str, Any]], str]:
    """A stage-manager op, run inside the stream service (box2_stage inbox). Chat replies say only "Done."."""
    def handler(ctx: Ctx, args: Dict[str, Any]) -> str:
        if op == "list" and ctx.principal.source == "twitch":
            raise ValueError("the line-up is not posted in chat")
        a = {k: v for k, v in args.items() if k != "confirm_public"}
        try:
            r = box2_stage.request(ctx.gateway.paths, op, a, by=f"{ctx.principal.source}:{ctx.principal.subject}")
        except box2_control.CommandError as exc:
            if op == "cue_clear":
                raise ValueError(f"{exc} No cue can be on from it; if the spotlight is lit, switch it off in the "
                                 "camera app.")
            raise
        if not r.get("ok"):
            raise ValueError(str(r.get("message", "refused")))
        return "Done." if ctx.principal.source == "twitch" else str(r.get("message", ""))
    return handler


def _cue_test(ctx: Ctx, args: Dict[str, Any]) -> str:
    """The owner's physical cue test (V7): only at the venue (CLI or console), off air, outside show hours."""
    if not ctx.principal.local:
        raise ValueError("a cue test runs only from the CLI or the Director Console at the venue")
    _, sched = _local_time(ctx)
    now = datetime.fromtimestamp(ctx.now, timezone.utc)
    until = sched.seconds_until_live(now)
    if sched.is_live(now) or (until is not None and until < 1800):
        raise ValueError("not during show hours or the 30 minutes before them")
    return _stage_op("cue_test")(ctx, args)


def _finish(ctx: Ctx, args: Dict[str, Any]) -> str:
    then = args.get("then", "standby")
    if then == "auto" and "view.auto" not in ctx.caps:
        # "finish, then the schedule" can put the stage on air: it needs the same grant as resuming the schedule.
        raise box2_control.CommandError("not permitted: finishing into the nightly schedule needs view.auto; "
                                        "finish into standby or private")
    return ctx.control.finish(then=then)[1]


# --------------------------------------------------------------------------- programming profiles
def _who(ctx: Ctx) -> str:
    return f"{ctx.principal.source}:{ctx.principal.subject}"[:80]


def _pdone(ctx: Ctx, message: str) -> str:
    """Chat replies are public: they never describe a program."""
    return "Done." if ctx.principal.source == "twitch" else message


def _profile_list(ctx: Ctx, args: Dict[str, Any]) -> str:
    cat = ctx.control.catalog()
    rows = []
    for pid in cat.ids():
        p = cat.profiles[pid]
        rows.append(f"{pid}: {p.label}" + ("" if p.available else f" (not yet: {p.unavailable_reason})"))
    return "\n".join(rows)


def _profile_show(ctx: Ctx, args: Dict[str, Any]) -> str:
    cat = ctx.control.catalog()
    data = ctx.control.program_store.load()
    out = []
    lv = data.get("live")
    if lv:
        out.append(f"LIVE: {lv.get('label')} ({'on air' if lv.get('audience') == 'public' else 'private practice'})"
                   + (f", session {lv['session_id']}" if lv.get("session_id") else ""))
    d = data.get("draft")
    if not d:
        out.append("No profile selected.")
        return "\n".join(out)
    p = cat.get(d.get("profile"))
    out.append(f"Draft: {p.label if p else d.get('profile')} (not on air)")
    for f in (p.fields if p else ()):
        v = (d.get("metadata") or {}).get(f.name)
        if v:
            if not f.public and not ctx.principal.local:  # private notes never leave the Jetson
                out.append(f"  {f.name} = (set; private, shown only on the Jetson)")
            else:
                out.append(f"  {f.name} = {v}" + ("" if f.public else "   [private]"))
    for i, n in enumerate(d.get("news") or [], 1):
        out.append(f"  news {i}: {box2_profiles.news_line(n)}")
    if p:
        problems = box2_profiles.readiness(p, d, "public")
        out.append("Ready to go public." if not problems else "Not ready to go public: " + "; ".join(problems) + ".")
    return "\n".join(out)


def _profile_call(fn: Callable[..., Any]) -> Any:
    try:
        return fn()
    except box2_profiles.ProfileError as exc:
        raise ValueError(str(exc))


def _profile_select(ctx: Ctx, args: Dict[str, Any]) -> str:
    c = ctx.control
    d = _profile_call(lambda: box2_profiles.select(c.program_store, c.catalog(), args["profile"], _who(ctx), now=ctx.now))
    p = c.catalog().require(d["profile"])
    kept = f"; kept {', '.join(sorted(d['metadata']))}" if d["metadata"] else ""
    return _pdone(ctx, f"Selected {p.label} (draft, not on air{kept}). Fields: "
                       + ", ".join(f.name for f in p.fields) + ".")


def _profile_set(ctx: Ctx, args: Dict[str, Any]) -> str:
    c = ctx.control
    if "values" in args:
        try:
            values = json.loads(args["values"])
        except ValueError:
            raise ValueError("values must be a JSON object of field: value")
        if not isinstance(values, dict) or not values:
            raise ValueError("values must be a JSON object of field: value")
    else:
        if "field" not in args:
            raise ValueError("give field and value, or values")
        values = {args["field"]: args.get("value", "")}
    if not ctx.principal.local:  # private notes are typed only at the venue: they never pass through a website
        draft = c.program_store.load().get("draft") or {}
        prof = c.catalog().get(draft.get("profile"))
        for name in values:
            f = prof.field(name) if prof else None
            if f is not None and not f.public and not f.choices:
                raise ValueError(f"{name} is private: enter it on the Jetson (CLI or Director Console), so it never "
                                 "passes through the website or chat")
    d = _profile_call(lambda: box2_profiles.set_fields(c.program_store, c.catalog(), values, _who(ctx),
                                                        link_domains=c.link_domains(), now=ctx.now))
    return _pdone(ctx, f"Saved {', '.join(sorted(values))} (draft, not on air; {len(d['metadata'])} field(s) set).")


def _profile_news_add(ctx: Ctx, args: Dict[str, Any]) -> str:
    c = ctx.control
    item = {k: args.get(k, "") for k in ("headline", "kind", "source", "date", "url")}
    d = _profile_call(lambda: box2_profiles.add_news(c.program_store, c.catalog(), item, _who(ctx), now=ctx.now))
    return _pdone(ctx, f"News item {len(d['news'])} added: {box2_profiles.news_line(d['news'][-1])}")


def _profile_news_remove(ctx: Ctx, args: Dict[str, Any]) -> str:
    c = ctx.control
    _profile_call(lambda: box2_profiles.remove_news(c.program_store, c.catalog(), args["number"], _who(ctx), now=ctx.now))
    return _pdone(ctx, f"News item {args['number']} removed.")


def _profile_clear(ctx: Ctx, args: Dict[str, Any]) -> str:
    had = box2_profiles.clear_draft(ctx.control.program_store)
    return _pdone(ctx, "Draft cleared." if had else "No draft to clear.")


def _profile_preview(ctx: Ctx, args: Dict[str, Any]) -> str:
    """The draft as it would look on air, as text (the CLI and console also render a still). Nothing goes on air."""
    c = ctx.control
    cat = c.catalog()
    d = c.program_store.load().get("draft")
    if not d:
        raise ValueError("no profile is selected")
    p = cat.require(d["profile"])
    if p.legacy:
        return "Stand-up uses the comedy presentation (box2-stream message preview --phase live)."
    v = box2_profiles.view_for(p, d.get("metadata") or {}, d.get("news") or [], ctx.now, ctx.now, c.link_domains())
    lines = [f"Badge: {v.badge}", "Lower third: " + " / ".join(v.lower_lines), "Ticker:"]
    lines += [f"  * {t}" for t in v.ticker] or ["  (only owner messages written for this profile)"]
    lines.append(f"Sound: {v.music_live}{'' if v.ads else ', no sponsor breaks'}; cues "
                 f"{'on' if v.stage_cues else 'off'}; framing {v.framing}; captions "
                 f"{'as authorized' if v.captions.get('enabled') else 'off'}.")
    return "\n".join(lines)


def _profile_begin(ctx: Ctx, args: Dict[str, Any]) -> str:
    audience = args["audience"]
    if audience == "private":
        if "capture.private" not in ctx.caps:
            raise box2_control.CommandError("not permitted: private practice records the room; it needs capture.private")
        return ctx.control.program_begin("private", minutes=args.get("minutes"),
                                         guest_consent=args.get("guest_consent", ""))
    public_now = ctx.decision is not None and ctx.decision.mode in box2_authority.PUBLIC_MODES
    if not public_now:
        if "view.public" not in ctx.caps:
            raise box2_control.CommandError("not permitted: beginning a public program puts the stage on air; it needs "
                                            "view.public")
        if ctx.principal.source != "cli" and not args.get("confirm_public"):
            raise box2_control.CommandError("Tick the confirmation: this puts the stage on air.")
        if not ctx.principal.local and not ctx.gateway.rate.allow(("sens", ctx.principal.subject), 1, 15.0):
            raise box2_control.CommandError("too many requests; wait 15 seconds")
    if args.get("record") and "capture.public" not in ctx.caps:
        raise box2_control.CommandError("not permitted: recording needs capture.public")
    return ctx.control.program_begin("public", rehearsal_minutes=args.get("rehearsal_minutes"),
                                     record=bool(args.get("record")))


def _profile_end(ctx: Ctx, args: Dict[str, Any]) -> str:
    live = ctx.control.program_store.load().get("live")
    if live and live.get("audience") == "private" and "capture.stop" not in ctx.caps:
        raise box2_control.CommandError("not permitted: ending private practice finishes its recording (capture.stop)")
    if args.get("then", "stay") != "stay" and "view.safe" not in ctx.caps:
        raise box2_control.CommandError("not permitted: --then standby/private changes the view (view.safe)")
    return _pdone(ctx, ctx.control.program_end(args.get("then", "stay")))


# --------------------------------------------------------------------------- Issue #14: owner show controls
def _venue_only(ctx: Ctx, what: str) -> None:
    """ARM / START SHOW / SAFE HOLD / END stay with the owner at the venue: the CLI and the Director Console.
    They work without the website, Twitch or an agent, and none of those can use them."""
    if not ctx.principal.local:
        raise box2_control.CommandError(f"not permitted: {what} is an owner control at the venue (CLI or Director "
                                        "Console) only")


def _show_status(ctx: Ctx, args: Dict[str, Any]) -> str:
    return "\n".join(box2_showstart.preflight_lines(ctx.control.show_preflight()))


def _show_arm(ctx: Ctx, args: Dict[str, Any]) -> str:
    _venue_only(ctx, "ARM")
    return ctx.control.show_arm()


def _show_start(ctx: Ctx, args: Dict[str, Any]) -> str:
    _venue_only(ctx, "START SHOW")
    if args.get("end_rehearsal") and "capture.stop" not in ctx.caps:
        raise box2_control.CommandError("not permitted: ending a private rehearsal needs capture.stop")
    return ctx.control.show_start(end_rehearsal=bool(args.get("end_rehearsal")),
                                  verify=ctx.principal.source == "cli")


def _show_hold(ctx: Ctx, args: Dict[str, Any]) -> str:
    _venue_only(ctx, "SAFE HOLD")
    out = ctx.control.show_hold(verify=ctx.principal.source == "cli")
    return out if ctx.principal.source == "cli" else out + " The Show card confirms what the stream reports."


def _show_end(ctx: Ctx, args: Dict[str, Any]) -> str:
    _venue_only(ctx, "END")
    return ctx.control.show_end()


PUBLIC_ONLY = frozenset(box2_authority.PUBLIC_MODES)


def default_registry() -> Registry:
    r = Registry()
    add = r.add
    add(CommandSpec("status", "status.read", _status_handler, summary="mode, on-air state, next show"))
    add(CommandSpec("view.standby", "view.safe", _view("standby"), summary="standby (wall sign)"))
    add(CommandSpec("view.private", "view.safe", _view("private"), summary="private room"))
    add(CommandSpec("restore-standby", "view.safe", lambda c, a: c.control.restore_standby(),
                    summary="end any session and put standby on air"))
    add(CommandSpec("view.off", "stream.off", _view("off"), summary="stop the stream"))
    add(CommandSpec("view.auto", "view.auto", _view("auto"), confirm="remote", summary="resume the schedule"))
    add(CommandSpec("view.on", "stream.on", _view("on"), confirm="non_cli", summary="start the stream"))
    add(CommandSpec("view.stage", "view.public", _view("stage"), confirm="non_cli", summary="stage on air"))
    add(CommandSpec("show.status", "status.read", _show_status, summary="will the show start; is it verified on air"))
    add(CommandSpec("show.arm", "view.auto", _show_arm, summary="before the show: clear a leftover standby"))
    add(CommandSpec("show.start", "view.public", _show_start, args={"end_rehearsal": Arg("bool")},
                    confirm="non_cli", summary="START SHOW in the show window, verified on air"))
    add(CommandSpec("show.hold", "view.safe", _show_hold, summary="SAFE HOLD: house card, no room camera or mic"))
    add(CommandSpec("show.end", "view.safe", _show_end, summary="END: standby until the next scheduled show"))
    add(CommandSpec("rehearse.public", "view.public",
                    lambda c, a: c.control.rehearse_public(a.get("minutes", 30)),
                    args={"minutes": Arg("float", lo=1, hi=240)}, confirm="non_cli",
                    summary="timed public rehearsal"))
    add(CommandSpec("rehearse.private", "capture.private", _rehearse_private,
                    args={"minutes": Arg("float", lo=1, hi=24 * 60), "title": Arg("str", max_len=200, audit=False),
                          "guest_consent": Arg("str", max_len=200, audit=False)},
                    summary="private rehearsal, recorded on the Jetson only"))
    add(CommandSpec("session.finish", "capture.stop", _finish,
                    args={"then": Arg("choice", choices=("standby", "auto", "private"))},
                    summary="finish the rehearsal or recording (kept)"))
    add(CommandSpec("session.cancel", "capture.stop", lambda c, a: c.control.cancel()[1],
                    summary="cancel the rehearsal or recording (restorable for 24 h)"))
    add(CommandSpec("record.start", "capture.public", lambda c, a: c.control.record_start(a.get("title", ""))[1],
                    args={"title": Arg("str", max_len=200, audit=False)}, modes=PUBLIC_ONLY,
                    summary="record the public performance"))
    add(CommandSpec("record.stop", "capture.stop", lambda c, a: c.control.record_stop()[1],
                    summary="stop recording the public performance"))
    add(CommandSpec("stage.list", "stage.manage", _stage_op("list"), summary="tonight's line-up (not in chat)"))
    add(CommandSpec("stage.add", "stage.manage", _stage_op("add"),
                    args={"name": Arg("str", max_len=60, audit=False), "minutes": Arg("float", lo=1, hi=60),
                          "ref": Arg("str", max_len=40)},
                    summary="add a walk-up performer (name optional; shown on air only if given)"))
    add(CommandSpec("stage.checkin", "stage.manage", _stage_op("checkin"),
                    args={"booking": Arg("str", required=True, max_len=40)}, summary="check a performer in"))
    add(CommandSpec("stage.start", "stage.manage", _stage_op("start"),
                    summary="call up the next checked-in performer (arms the timer)"))
    add(CommandSpec("stage.advance", "stage.manage", _stage_op("advance"),
                    summary="end this set, arm the next performer"))
    add(CommandSpec("stage.noshow", "stage.manage", _stage_op("noshow"), summary="the next performer is a no-show"))
    add(CommandSpec("stage.remove", "stage.manage", _stage_op("remove"),
                    args={"booking": Arg("str", required=True, max_len=40)}, summary="take a performer out of the line-up"))
    add(CommandSpec("timer.arm", "timer.control", _stage_op("arm"), summary="arm the timer for the next performer"))
    add(CommandSpec("timer.start", "timer.control", _stage_op("timer_start"),
                    summary="start (or resume) the set timer now"))
    add(CommandSpec("timer.stop", "timer.control", _stage_op("timer_stop"), summary="stop the set timer; cues clear"))
    add(CommandSpec("timer.extend", "timer.control", _stage_op("timer_extend"),
                    args={"minutes": Arg("float", required=True, lo=1, hi=10)}, summary="give the set more time"))
    add(CommandSpec("cue.clear", "cue.clear", _stage_op("cue_clear"), summary="switch the light and sound cues off now"))
    add(CommandSpec("cue.test", "stage.manage", _cue_test, modes=frozenset({M.STANDBY, M.PRIVATE}),
                    args={"kind": Arg("choice", choices=("light", "chime"), required=True),
                          "seconds": Arg("float", lo=1, hi=5)},
                    summary="one bounded light pulse or chime, off air and outside show hours (CLI/console only)"))
    add(CommandSpec("message.add", "message.post", _message_add,
                    args={"text": Arg("str", required=True, max_len=200, audit=False),
                          "phase": Arg("choice", choices=("all",) + box2_presentation.PHASES),
                          "hours": Arg("float", lo=0.05, hi=MESSAGE_MAX_DAYS * 24),
                          "start_epoch": Arg("float", lo=1.6e9, hi=4.1e9),
                          "end_epoch": Arg("float", lo=1.6e9, hi=4.1e9),
                          "order": Arg("int", lo=0, hi=100000), "profile": Arg("str", max_len=32),
                          "segment": Arg("choice", choices=tuple(box2_layouts.SEGMENTS))},
                    summary="add an owner message to the broadcast ticker (it always expires; with profile, "
                            "only while that program is live; with segment, only during that house segment)"))
    add(CommandSpec("message.remove", "message.post", _message_remove,
                    args={"id": Arg("str", required=True, max_len=12)}, summary="remove an owner message"))
    add(CommandSpec("message.list", "message.post", _message_list, summary="list owner messages"))
    # Issue #11 Oration and Programming Profiles
    add(CommandSpec("profile.list", "status.read", _profile_list, summary="the programming profiles"))
    add(CommandSpec("profile.show", "profile.manage", _profile_show, summary="the draft and live program"))
    add(CommandSpec("profile.select", "profile.manage", _profile_select,
                    args={"profile": Arg("str", required=True, max_len=32)},
                    summary="choose the program to prepare (a draft; nothing goes on air)"))
    add(CommandSpec("profile.set", "profile.manage", _profile_set,
                    args={"field": Arg("str", max_len=32), "value": Arg("str", max_len=2000, audit=False),
                          "values": Arg("str", max_len=8000, audit=False)},
                    summary="describe the program (title, speaker, reference, rights...; draft only)"))
    add(CommandSpec("profile.news.add", "profile.manage", _profile_news_add,
                    args={"headline": Arg("str", required=True, max_len=200, audit=False),
                          "kind": Arg("choice", required=True, choices=box2_profiles.NEWS_KINDS),
                          "source": Arg("str", max_len=60, audit=False), "date": Arg("str", max_len=10),
                          "url": Arg("str", max_len=400, audit=False)},
                    summary="add a news item: reported (source and date), commentary or unverified"))
    add(CommandSpec("profile.news.remove", "profile.manage", _profile_news_remove,
                    args={"number": Arg("int", required=True, lo=1, hi=box2_profiles.MAX_NEWS)},
                    summary="remove a news item"))
    add(CommandSpec("profile.clear", "profile.manage", _profile_clear, summary="clear the draft"))
    add(CommandSpec("profile.preview", "profile.manage", _profile_preview,
                    summary="what the draft would show on air (nothing goes on air)"))
    add(CommandSpec("profile.begin", "profile.manage", _profile_begin,
                    args={"audience": Arg("choice", required=True, choices=box2_profiles.AUDIENCES),
                          "minutes": Arg("float", lo=1, hi=24 * 60), "rehearsal_minutes": Arg("float", lo=1, hi=240),
                          "record": Arg("bool"), "guest_consent": Arg("str", max_len=200, audit=False)},
                    summary="begin the program: private practice (needs capture.private) or on air "
                            "(needs view.public unless the stage is already public)"))
    add(CommandSpec("profile.end", "profile.manage", _profile_end,
                    args={"then": Arg("choice", choices=("stay", "standby", "private"))},
                    summary="end the program (its details leave the broadcast)"))
    # Issue #11 adaptive layouts: house programming only (never a set or reading, never what the room shows)
    seg_choice = tuple(box2_layouts.SEGMENTS)
    add(CommandSpec("layout.status", "status.read", _layout_status, summary="house-programming layouts and the ChessHeat feed"))
    add(CommandSpec("layout.preview", "layout.manage", _layout_preview,
                    args={"segment": Arg("choice", required=True, choices=seg_choice)},
                    summary="what a house segment would show now (nothing goes on air)"))
    add(CommandSpec("layout.hold", "layout.manage", _layout_hold,
                    args={"segment": Arg("choice", required=True, choices=seg_choice),
                          "minutes": Arg("float", lo=1, hi=box2_layouts.MAX_HOLD_MIN)},
                    summary="hold one house segment (until released, or for minutes)"))
    add(CommandSpec("layout.release", "layout.manage", _layout_release, summary="release the hold"))
    add(CommandSpec("layout.next", "layout.manage", _layout_next, summary="move house programming to the next segment"))
    add(CommandSpec("layout.rotation", "layout.manage", _layout_rotation,
                    args={"spec": Arg("str", max_len=200)},
                    summary="set the rotation (segment=seconds,...) or 'default'"))
    add(CommandSpec("guide.list", "layout.manage", _guide_list, summary="the program guide"))
    add(CommandSpec("guide.add", "layout.manage", _guide_add,
                    args={"text": Arg("str", required=True, max_len=box2_layouts.MAX_GUIDE_TEXT, audit=False),
                          "order": Arg("int", lo=0, hi=100000)},
                    summary="add a program-guide line (house programming)"))
    add(CommandSpec("guide.remove", "layout.manage", _guide_remove,
                    args={"id": Arg("str", required=True, max_len=12)}, summary="remove a program-guide line"))
    for cid, h in (("public.time", _public_time), ("public.schedule", _public_schedule), ("public.next", _public_next),
                   ("public.comic", _public_info("comic")), ("public.socials", _public_info("socials")),
                   ("public.tickets", _public_info("tickets"))):
        add(CommandSpec(cid, "public.read", h, public=True, summary=f"!{cid.split('.')[1]}"))
    return r


# --------------------------------------------------------------------------- chat grammar
PUBLIC_CHAT = {"!time": "public.time", "!schedule": "public.schedule", "!next": "public.next",
               "!comic": "public.comic", "!socials": "public.socials", "!tickets": "public.tickets"}
# "!b2 <word>" for privileged chat commands, so they never collide with other bots' commands.
PRIVILEGED_CHAT = {"status": ("status", None), "standby": ("view.standby", None), "private": ("view.private", None),
                   "finish": ("session.finish", None), "cancel": ("session.cancel", None),
                   "stop-recording": ("record.stop", None), "off": ("view.off", None),
                   "stage": ("view.stage", None), "auto": ("view.auto", None),
                   "clear": ("cue.clear", None), "advance": ("stage.advance", None),
                   "noshow": ("stage.noshow", None), "extend": ("timer.extend", "minutes"),
                   "start": ("timer.start", None), "stop": ("timer.stop", None),
                   "profile": ("profile.select", "profile"), "endprogram": ("profile.end", None)}
_CHAT = re.compile(r"^(![a-z0-9]+)(?:\s+(.*))?$")


def parse_chat(text: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """A chat line to (command id, args), or None (not a command: no reply, nothing logged).

    Strict: one command per line, lower-case, known words only; "!b2 stage confirm" is how chat confirms a
    command that puts the room on air (and only an owner grant makes it possible at all).
    """
    m = _CHAT.match(clean_text(text, 200).lower())
    if not m:
        return None
    word, rest = m.group(1), (m.group(2) or "").split()
    if word in PUBLIC_CHAT:
        return PUBLIC_CHAT[word], {}
    if word != "!b2" or not rest or rest[0] not in PRIVILEGED_CHAT:
        return None
    cid, argname = PRIVILEGED_CHAT[rest[0]]
    args: Dict[str, Any] = {}
    extra = rest[1:]
    if extra and extra[-1] == "confirm":
        args["confirm_public"] = True
        extra = extra[:-1]
    if argname and extra:
        args[argname] = extra[0]
    elif extra:
        return None
    return cid, args


# --------------------------------------------------------------------------- persistent ledger
class Ledger:
    """gateway.db (mode 600): owner grants and the nonce ledger for signed envelopes."""

    def __init__(self, path: os.PathLike):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _db(self) -> sqlite3.Connection:
        new = not self.path.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if new:
            fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        db = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        db.execute("PRAGMA busy_timeout=10000")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS nonces (id TEXT PRIMARY KEY, source TEXT, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS grants (
                id INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT NOT NULL, capability TEXT NOT NULL,
                granted_epoch REAL NOT NULL, expires_epoch REAL, granted_by TEXT NOT NULL, note TEXT DEFAULT '',
                revoked_epoch REAL, revoked_by TEXT);
            CREATE INDEX IF NOT EXISTS grants_subject ON grants(subject);
        """)
        return db

    def remember_nonce(self, nonce: str, source: str, expires: float, now: float) -> bool:
        """True the first time a nonce is seen; False for a replay. Expired entries are pruned."""
        with self._lock:
            db = self._db()
            try:
                db.execute("DELETE FROM nonces WHERE expires < ?", (now - 3600,))
                try:
                    db.execute("INSERT INTO nonces (id, source, expires) VALUES (?, ?, ?)", (nonce, source, expires))
                    return True
                except sqlite3.IntegrityError:
                    return False
            finally:
                db.close()

    def grant(self, subject: str, capability: str, granted_by: str, now: float, expires: Optional[float] = None,
              note: str = "") -> int:
        check_subject(subject)
        if capability not in CAPABILITIES:
            raise GatewayError(f"unknown capability {capability!r}: {', '.join(sorted(CAPABILITIES))}")
        if capability in SENSITIVE and subject.endswith(":*") and subject.split(":")[0] not in WILDCARD_GRANT_SOURCES:
            raise GatewayError("a sensitive capability needs a named account, not a wildcard")
        with self._lock:
            db = self._db()
            try:
                cur = db.execute("INSERT INTO grants (subject, capability, granted_epoch, expires_epoch, granted_by, "
                                 "note) VALUES (?, ?, ?, ?, ?, ?)", (subject, capability, now, expires, granted_by,
                                                                     clean_text(note, 200)))
                return int(cur.lastrowid)
            finally:
                db.close()

    def revoke(self, subject: str, capability: Optional[str], revoked_by: str, now: float) -> int:
        with self._lock:
            db = self._db()
            try:
                q = "UPDATE grants SET revoked_epoch=?, revoked_by=? WHERE subject=? AND revoked_epoch IS NULL"
                params: List[Any] = [now, revoked_by, subject]
                if capability:
                    q += " AND capability=?"
                    params.append(capability)
                return db.execute(q, params).rowcount
            finally:
                db.close()

    def grants(self, now: float, include_inactive: bool = False) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        with self._lock:
            db = self._db()
            try:
                db.row_factory = sqlite3.Row
                rows = [dict(r) for r in db.execute("SELECT * FROM grants ORDER BY id")]
            finally:
                db.close()
        for r in rows:
            r["active"] = r["revoked_epoch"] is None and (r["expires_epoch"] is None or r["expires_epoch"] > now)
        return rows if include_inactive else [r for r in rows if r["active"]]

    def capabilities_for(self, subject: str, now: float) -> FrozenSet[str]:
        source = subject.split(":", 1)[0]
        names = {subject, f"{source}:*"}
        return frozenset(r["capability"] for r in self.grants(now) if r["subject"] in names)


_SUBJECT = re.compile(r"^(website|twitch|agent|simulator):([A-Za-z0-9_.@-]{1,64}|\*)$")


def check_subject(subject: str) -> None:
    if not _SUBJECT.match(subject or ""):
        raise GatewayError("a subject is SOURCE:NAME, SOURCE one of website, twitch, agent, simulator "
                           "(twitch:NUMERIC_USER_ID; website:ADMIN or website:*)")


# --------------------------------------------------------------------------- rate limiting
class RateLimiter:
    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self._hits: Dict[Tuple[str, ...], Deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: Tuple[str, ...], count: int, window_s: float) -> bool:
        now = self.clock()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= now - window_s:
                q.popleft()
            if len(q) >= count:
                return False
            q.append(now)
            return True


# --------------------------------------------------------------------------- configuration
@dataclass
class GatewayConfig:
    sources: Dict[str, Dict[str, Any]]
    role_caps: Dict[str, FrozenSet[str]]
    commands_off: FrozenSet[str]
    problems: List[str]

    @classmethod
    def from_config(cls, cfg: Dict[str, Any]) -> "GatewayConfig":
        problems: List[str] = []
        raw = cfg.get("gateway", {})
        if not isinstance(raw, dict):
            return cls({}, {}, frozenset(), ["gateway is not an object: every remote source is off"])
        sources: Dict[str, Dict[str, Any]] = {}
        for name in sorted(REMOTE_SOURCES):
            s = (raw.get("sources") or {}).get(name, {}) if isinstance(raw.get("sources", {}), dict) else {}
            if not isinstance(s, dict):
                problems.append(f"gateway.sources.{name} is not an object: off")
                s = {}
            caps = s.get("capabilities", list(DEFAULT_SOURCE_CAPS.get(name, ())))
            caps = caps if isinstance(caps, list) else []
            bad = sorted(c for c in caps if c in SENSITIVE)
            if bad:
                problems.append(f"gateway.sources.{name}.capabilities lists {', '.join(bad)}: ignored "
                                "(sensitive capabilities need \"box2-stream gateway grant\")")
            unknown = sorted(c for c in caps if c not in CAPABILITIES)
            if unknown:
                problems.append(f"gateway.sources.{name}.capabilities: unknown {', '.join(map(str, unknown))}")
            sources[name] = {"enabled": s.get("enabled") is True,
                             "capabilities": frozenset(c for c in caps if c in CAPABILITIES and c not in SENSITIVE)}
        role_caps: Dict[str, FrozenSet[str]] = {}
        roles_raw = ((raw.get("sources") or {}).get("twitch") or {}).get("roles", {}) \
            if isinstance(raw.get("sources", {}), dict) else {}
        roles_raw = roles_raw if isinstance(roles_raw, dict) else {}
        for role in ROLES:
            caps = roles_raw.get(role, list(DEFAULT_ROLE_CAPS[role]))
            caps = caps if isinstance(caps, list) else []
            bad = sorted(c for c in caps if c in SENSITIVE)
            if bad:
                problems.append(f"gateway twitch role {role} lists {', '.join(bad)}: ignored (a role never grants "
                                "capture, public visibility or private recording)")
            role_caps[role] = frozenset(c for c in caps if c in CAPABILITIES and c not in SENSITIVE)
        cmds = raw.get("commands", {}) if isinstance(raw.get("commands", {}), dict) else {}
        off = frozenset(k for k, v in cmds.items() if isinstance(v, dict) and v.get("enabled") is False)
        return cls(sources, role_caps, off, problems)


def kill_switch(state: Dict[str, Any]) -> Dict[str, Any]:
    ks = state.get("gateway") if isinstance(state.get("gateway"), dict) else {}
    return {"remote": ks.get("remote", "on") != "off",
            "sources_off": frozenset(ks.get("sources_off") or ()),
            "commands_off": frozenset(ks.get("commands_off") or ())}


# --------------------------------------------------------------------------- envelopes
def derive_key(secret: bytes, purpose: str) -> bytes:
    """Per-direction keys from one shared secret: a status the Jetson signed can never pass as a command."""
    return hmac.new(secret, b"box2-link/v1/" + purpose.encode(), hashlib.sha256).digest()


def new_secret() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


def decode_secret(text: str) -> bytes:
    text = str(text).strip()
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if len(raw) < 32:
        raise GatewayError("a link secret must be at least 32 bytes")
    return raw


def seal(secret: bytes, kid: str, purpose: str, body: Dict[str, Any]) -> Dict[str, str]:
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True)
    sig = hmac.new(derive_key(secret, purpose), raw.encode(), hashlib.sha256).hexdigest()
    return {"kid": kid, "body": raw, "sig": sig}


class EnvelopeRejected(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def open_envelope(env: Any, keys: Dict[str, bytes], purpose: str, *, now: float, ledger: Optional[Ledger] = None,
                  audience: str = "box2-jetson", revoked: Iterable[str] = (), max_body: int = 16384) -> Dict[str, Any]:
    """Verify and parse. Raises EnvelopeRejected(reason) for: format, key, signature, audience, expired, replay."""
    if not isinstance(env, dict) or not all(isinstance(env.get(k), str) for k in ("kid", "body", "sig")):
        raise EnvelopeRejected("format", "not an envelope")
    if len(env["body"]) > max_body:
        raise EnvelopeRejected("format", "envelope too large")
    kid = env["kid"]
    if kid in set(revoked) or kid not in keys:
        raise EnvelopeRejected("key", f"key {kid!r} unknown or revoked")
    want = hmac.new(derive_key(keys[kid], purpose), env["body"].encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, env["sig"].lower()):
        raise EnvelopeRejected("signature", "signature does not verify")
    try:
        body = json.loads(env["body"])
    except ValueError:
        raise EnvelopeRejected("format", "body is not JSON")
    if not isinstance(body, dict):
        raise EnvelopeRejected("format", "body is not an object")
    if body.get("aud") != audience or body.get("typ") != purpose:
        raise EnvelopeRejected("audience", "addressed to someone else")
    try:
        iat, exp = float(body["iat"]), float(body["exp"])
        nonce = str(body["id"])
    except (KeyError, TypeError, ValueError):
        raise EnvelopeRejected("format", "missing id, iat or exp")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", nonce):
        raise EnvelopeRejected("format", "bad id")
    if exp <= now or iat > now + CLOCK_SKEW_S or exp - iat > MAX_TTL_S or exp < iat:
        raise EnvelopeRejected("expired", "expired, not yet valid, or valid for too long")
    if ledger is not None and not ledger.remember_nonce(f"{purpose}:{nonce}", str(body.get("src", "")), exp, now):
        raise EnvelopeRejected("replay", "already used")
    return body


# --------------------------------------------------------------------------- the gateway
class Gateway:
    def __init__(self, paths: "box2_control.Paths", registry: Optional[Registry] = None,
                 clock: Callable[[], float] = time.time,
                 info_provider: Optional[Callable[[str, Ctx], Optional[str]]] = None,
                 control_factory: Optional[Callable[[Principal], "box2_control.Control"]] = None):
        self.paths = paths
        self.registry = registry or default_registry()
        self.clock = clock
        self.info_provider = info_provider
        self.ledger = Ledger(paths.home / "gateway.db")
        self.rate = RateLimiter(clock)
        self.audit_log = box2_authority.AuditLog(paths.audit)
        self._control_factory = control_factory

    # ----- who may do what
    def config(self) -> GatewayConfig:
        return GatewayConfig.from_config(self.paths.cfg())

    def capabilities(self, p: Principal, gcfg: Optional[GatewayConfig] = None) -> FrozenSet[str]:
        if p.local:
            return frozenset(CAPABILITIES)
        gcfg = gcfg or self.config()
        src = gcfg.sources.get(p.source) or {}
        caps = set(src.get("capabilities") or ())
        if p.source == "twitch":
            for role in p.roles:
                caps |= gcfg.role_caps.get(role, frozenset())
        caps = {c for c in caps if c not in SENSITIVE}  # invariant, whatever the configuration says
        try:
            caps |= self.ledger.capabilities_for(p.subject, self.clock())
        except sqlite3.Error:
            pass
        return frozenset(caps)

    def control(self, p: Principal) -> "box2_control.Control":
        if self._control_factory:
            return self._control_factory(p)
        return box2_control.Control(self.paths, origin=p.source, operator=p.subject)

    # ----- the one entry point
    def execute(self, p: Principal, command_id: str, args: Optional[Dict[str, Any]] = None, *,
                envelope_id: str = "") -> Result:
        now = self.clock()
        spec = self.registry.get(command_id)
        res = self._decide(p, command_id, spec, args or {}, now)
        if res is None:
            assert spec is not None
            clean = validate_args(spec.args, args or {})
            decision = None
            try:
                decision = box2_control.current_decision(self.paths)[0]
            except Exception:
                pass
            ctx = Ctx(self, p, self.control(p), decision, now, self.capabilities(p))
            try:
                res = Result(True, spec.handler(ctx, clean), "accepted", command_id)
            except box2_control.CommandError as exc:
                res = Result(False, str(exc), "refused_by_command", command_id)
            except (KeyError, ValueError) as exc:
                res = Result(False, str(exc).strip("'"), "refused_by_command", command_id)
        self._audit(p, command_id, spec, args or {}, res, envelope_id)
        return res

    def _decide(self, p: Principal, cid: str, spec: Optional[CommandSpec], args: Dict[str, Any],
                now: float) -> Optional[Result]:
        refuse = lambda reason, msg: Result(False, msg, reason, cid)
        if spec is None:
            return refuse("unknown_command", f"{cid!r} is not a BOX2 command")
        if p.source not in LOCAL_SOURCES | REMOTE_SOURCES:
            return refuse("source", "unknown source")
        gcfg = self.config()
        if not p.local:
            try:
                check_subject(p.subject)
            except GatewayError as exc:
                return refuse("principal", str(exc))
            ks = kill_switch(box2_control.read_state(self.paths))
            if not (gcfg.sources.get(p.source) or {}).get("enabled"):
                return refuse("source_disabled", f"commands from {p.source} are switched off on the Jetson")
            if not ks["remote"] or p.source in ks["sources_off"]:
                return refuse("kill_switch", "remote commands are paused by the owner (box2-stream gateway on)")
            if cid in ks["commands_off"] or cid in gcfg.commands_off:
                return refuse("command_disabled", f"{cid} is switched off")
        if spec.capability not in self.capabilities(p, gcfg):
            return refuse("capability", f"not permitted: {cid} needs {spec.capability}"
                          + (" (an owner grant)" if spec.capability in SENSITIVE else ""))
        try:
            clean = validate_args(spec.args, args)
        except ValueError as exc:
            return refuse("args", str(exc))
        needs_confirm = (spec.confirm == "non_cli" and p.source != "cli") or (spec.confirm == "remote" and not p.local)
        if needs_confirm and not clean["confirm_public"]:
            return refuse("confirm", "Tick the confirmation: this puts the stage on air.")
        if spec.modes is not None:
            try:
                mode = box2_control.current_decision(self.paths)[0].mode
            except Exception:
                mode = None
            if mode not in spec.modes:
                return refuse("mode", f"{cid} is not available in the current mode")
        if not p.local:
            if spec.public:
                if not (self.rate.allow(("pub", p.subject, cid), 1, 30.0) and self.rate.allow(("pub*", cid), 1, 5.0)):
                    return refuse("rate", "")  # chat cooldown: no reply
            elif spec.capability in SENSITIVE:
                if not self.rate.allow(("sens", p.subject), 1, 15.0):
                    return refuse("rate", "too many requests; wait 15 seconds")
            elif not self.rate.allow(("priv", p.subject), 10, 60.0):
                return refuse("rate", "too many requests; wait a minute")
        return None

    def _audit(self, p: Principal, cid: str, spec: Optional[CommandSpec], args: Dict[str, Any], res: Result,
               envelope_id: str) -> None:
        if spec is not None and spec.public and res.ok:
            return  # public read-only commands are not logged when answered
        if res.reason == "rate" and spec is not None and spec.public:
            return  # nor chat cooldowns
        safe: Dict[str, Any] = {}
        if spec is not None and res.ok:  # values only once validated; never free text
            for k, v in (args or {}).items():
                a = spec.args.get(k)
                if k == "confirm_public" or (a is not None and a.audit and a.kind != "str"):
                    safe[k] = v
        elif args:
            safe = {"names": sorted(str(k)[:40] for k in args)[:10]}
        self.audit_log.record("gateway_command", **p.as_audit(), command=cid, ok=res.ok, reason=res.reason,
                              **({"args": safe} if safe else {}), **({"envelope": envelope_id} if envelope_id else {}))

    # ----- adapters
    def chat(self, p: Principal, text: str, sent_epoch: Optional[float] = None) -> Optional[Result]:
        """A chat line from a platform adapter. None: not a command, or stale (never queued or replayed)."""
        parsed = parse_chat(text)
        if parsed is None:
            return None
        if sent_epoch is not None and self.clock() - sent_epoch > CHAT_STALE_S:
            self._audit(p, parsed[0], self.registry.get(parsed[0]), {}, Result(False, "", "stale", parsed[0]), "")
            return None
        return self.execute(p, parsed[0], parsed[1])

    def execute_envelope(self, env: Dict[str, Any], keys: Dict[str, bytes], *, revoked: Iterable[str] = (),
                         purpose: str = "command") -> Result:
        """A signed command from the website link or an agent."""
        now = self.clock()
        try:
            body = open_envelope(env, keys, purpose, now=now, ledger=self.ledger, revoked=revoked)
        except EnvelopeRejected as exc:
            self.audit_log.record("gateway_command", source="link", subject="unverified", command="?", ok=False,
                                  reason=exc.reason)
            return Result(False, str(exc), exc.reason)
        src = str(body.get("src", ""))
        if src not in ("website", "agent"):
            return Result(False, "envelopes come from the website or an agent", "source")
        p = Principal(src, f"{src}:{body.get('sub', '')}")
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        return self.execute(p, str(body.get("cmd", "")), args, envelope_id=str(body.get("id")))


def describe(gw: Gateway, now: Optional[float] = None) -> Dict[str, Any]:
    """What ``box2-stream gateway`` prints: sources, kill switch, grants, problems. No secrets."""
    now = gw.clock() if now is None else now
    gcfg = gw.config()
    ks = kill_switch(box2_control.read_state(gw.paths))
    return {"remote_paused": not ks["remote"], "sources_paused": sorted(ks["sources_off"]),
            "commands_paused": sorted(ks["commands_off"] | gcfg.commands_off),
            "sources": {k: {"enabled": v["enabled"], "capabilities": sorted(v["capabilities"])}
                        for k, v in gcfg.sources.items()},
            "twitch_roles": {k: sorted(v) for k, v in gcfg.role_caps.items()},
            "grants": [{k: r[k] for k in ("id", "subject", "capability", "expires_epoch", "granted_by", "note")}
                       for r in gw.ledger.grants(now)],
            "problems": gcfg.problems, "commands": gw.registry.ids()}
