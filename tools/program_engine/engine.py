"""Box2 program engine: the shared program clock and its rules.

Pure: no files, no network, no display and no clock of its own. Every function takes the time it should
use. The state is a small JSON-safe dict (the accepted Issue #18 `prompt` block, extended); one writer
(the command layer) changes it with `apply` and `tick`. Every surface that shows the program (the
broadcast renderer, a stage display) calls `resolve` on the same state and the same time, so all of them
work from the same *intended* picture, with no second video clock.

The shared clock says what should be showing and when. It is not evidence that anything was shown.
Each surface adds its own transport and display delay (the encoder and Twitch for the broadcast; the
network, the receiver and the panel for a stage display). Simultaneous presentation is accepted only by
the physical Issue #18 criteria: stage-display sync, encoder composition sync, and Twitch delivery
latency measured separately.

Rules carried over from the Friday OBS kit (tools/obs_friday, the reference implementation):
  * nothing is scheduled until the show is armed; arming lasts at most 4 hours;
  * a scheduled change happens only from the segment expected before it, inside its window, so a
    manual change is never undone by the schedule;
  * when a timed deck ends, the next segment follows (armed only); after the last one the program
    returns to the normal autonomous programming;
  * leaving the public stage hides and holds the program and disarms the show; nothing comes back by
    itself (Issue #18 revocation rule).
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .plan import TIMED_DECKS, Deck, ShowPlan

SEGMENTS = ("idle", "newsroom") + TIMED_DECKS
NEXT_SEGMENT = {"newsroom": "roasts", "roasts": "picture-this", "picture-this": "idle"}
PUBLIC_MODES = frozenset({"public_stage", "public_rehearsal"})
ARMABLE_MODES = frozenset({"standby"}) | PUBLIC_MODES     # any other mode disarms (unknown ones too)
STAGE_VIEW = "stage"
MAX_ARM_MINUTES = 240
PREV_RESTART_S = 5.0          # "previous" more than 5 s into a prompt restarts it; otherwise goes back one

State = Dict[str, Any]
Record = Dict[str, Any]


class CommandRefused(ValueError):
    """The command was not applied. The message is safe to show the host (numbers only)."""


@dataclass(frozen=True)
class Context:
    """What the authority kernel and the renderer say right now. The engine never changes either."""
    mode: str            # operating mode: off, private, standby, public_stage, public_rehearsal, ...
    view: str            # on-air view: stage, privacy, private, ...

    @property
    def presentable(self) -> bool:
        return self.mode in PUBLIC_MODES and self.view == STAGE_VIEW


@dataclass(frozen=True)
class Schedule:
    newsroom: str = "21:00"
    roasts: str = "21:15"
    window_s: float = 120.0

    def __post_init__(self) -> None:
        def minutes(hhmm: str) -> int:
            m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", str(hhmm))
            if not m:
                raise CommandRefused(f"schedule: {hhmm!r} is not HH:MM")
            return int(m.group(1)) * 60 + int(m.group(2))
        if not minutes(self.newsroom) < minutes(self.roasts):
            raise CommandRefused("schedule: the Newsroom must start before the Roasts")
        if isinstance(self.window_s, bool) or not 10 <= self.window_s <= 600:
            raise CommandRefused("schedule: the window must be 10 to 600 seconds")

    def steps(self, plan: ShowPlan) -> List[Tuple[str, float, str, str]]:
        """(id, epoch, expected segment, new segment), on the show date in its time zone."""
        a, b = plan.local_instant(self.newsroom), plan.local_instant(self.roasts)
        steps = [("newsroom", a, "idle", "newsroom")]
        if "roasts" in plan.decks:
            steps.append(("roasts", b, "newsroom", "roasts"))
        return steps


@dataclass(frozen=True)
class Presentation:
    """What a surface shows at one instant. `asset` is package-relative; nothing else is ever named."""
    visible: bool
    seq: int
    segment: str
    deck: Optional[str] = None
    item: Optional[str] = None
    number: Optional[int] = None
    count: Optional[int] = None
    phase: Optional[str] = None          # card, image or still
    asset: Optional[str] = None
    asset_sha256: Optional[str] = None
    label: Optional[str] = None
    concealed: bool = False
    changes_at: Optional[float] = None   # next instant the picture changes by itself (None: only on command)


# ----------------------------------------------------------------------------------------------- state
def initial_state(generation: str) -> State:
    """A fresh state. `generation` (random, from the caller) lets followers tell a new store from a
    stale write of the old one."""
    return {"v": 1, "generation": str(generation), "seq": 0, "plan": None, "segment": "idle",
            "timeline": None, "hidden": False, "news": 0, "armed_until": None, "was_on_air": False,
            "fired": {}, "source": None, "updated": None, "last": None}


def position(state: State, now: float) -> Optional[float]:
    tl = state.get("timeline")
    if not tl:
        return None
    if tl["state"] == "playing":
        return tl["position_s"] + max(0.0, now - tl["anchor_epoch"])
    return tl["position_s"]


def _deck(state: State, plan: ShowPlan) -> Optional[Deck]:
    return plan.decks.get(state["segment"]) if state["segment"] in TIMED_DECKS else None


def _changed(state: State, now: float, source: str, last: str) -> State:
    state["seq"] += 1
    state["updated"] = round(now, 3)
    state["source"] = source
    state["last"] = last
    return state


def _rec(state: State, now: float, event: str, **fields) -> Record:
    rec = {"t": round(now, 3), "seq": state["seq"], "event": event, "segment": state["segment"]}
    rec.update({k: v for k, v in fields.items() if v is not None})
    return rec


def _start_deck(state: State, plan: ShowPlan, deck_id: str, anchor: float, number: int = 1) -> None:
    deck = plan.decks.get(deck_id)
    if deck is None:
        raise CommandRefused(f"no {deck_id} deck in this week's package")
    if not 1 <= number <= len(deck.items):
        raise CommandRefused(f"{deck.title}: there is no prompt {number}")
    state.update(segment=deck_id, hidden=False, news=0, plan=plan.fingerprint,
                 timeline={"state": "playing", "position_s": deck.items[number - 1].card_start_s,
                           "anchor_epoch": round(anchor, 3)})


def _end(state: State) -> None:
    state.update(segment="idle", timeline=None, hidden=False, news=0, armed_until=None, was_on_air=False)


def _hold(state: State, now: float) -> None:
    tl = state["timeline"]
    if tl and tl["state"] == "playing":
        tl.update(state="paused", position_s=round(position(state, now), 3), anchor_epoch=None)


# -------------------------------------------------------------------------------------------- commands
COMMANDS = ("arm", "disarm", "start", "hold", "resume", "next", "prev", "skip", "hide", "news", "end")


def apply(state: State, plan: ShowPlan, command: str, now: float, ctx: Context, source: str = "cli",
          arg: Any = None) -> Tuple[State, List[Record]]:
    """One command from the host (CLI, console or, later, a spoken cue). Returns the new state and its
    records, or raises CommandRefused and changes nothing."""
    if command not in COMMANDS:
        raise CommandRefused(f"unknown command {command!r}")
    s = copy.deepcopy(state)
    deck = _deck(s, plan)
    if s["plan"] not in (None, plan.fingerprint) and s["segment"] != "idle" and command not in ("end", "hide", "disarm"):
        raise CommandRefused("this week's package changed during the show: end the program first")

    if command == "arm":
        minutes = MAX_ARM_MINUTES if arg is None else arg
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 1 <= minutes <= MAX_ARM_MINUTES:
            raise CommandRefused(f"arm: 1 to {MAX_ARM_MINUTES} minutes")
        if ctx.mode not in ARMABLE_MODES:
            raise CommandRefused(f"arm refused: the mode is {ctx.mode} (standby or a public mode needed)")
        today = datetime.fromtimestamp(now, plan.tz).date()
        if today != plan.date:
            raise CommandRefused(f"arm refused: this package is for {plan.date.isoformat()}, today is {today.isoformat()}")
        s.update(armed_until=round(now + minutes * 60.0, 3), plan=plan.fingerprint)
        _changed(s, now, source, "arm")
        return s, [_rec(s, now, "armed", until=s["armed_until"], source=source)]

    if command == "disarm":
        if s["armed_until"] is None:
            raise CommandRefused("not armed")
        s["armed_until"] = None
        _changed(s, now, source, "disarm")
        return s, [_rec(s, now, "disarmed", reason="host", source=source)]

    if command == "start":
        if arg not in ("newsroom",) + TIMED_DECKS:
            raise CommandRefused("start: newsroom, roasts or picture-this")
        if arg == "newsroom":
            s.update(segment="newsroom", timeline=None, hidden=False, news=0, plan=plan.fingerprint)
        else:
            _start_deck(s, plan, arg, now)
        _changed(s, now, source, f"start {arg}")
        return s, [_rec(s, now, "segment_started", how="manual", source=source)]

    if command == "end":
        if s["segment"] == "idle":
            raise CommandRefused("no program segment is running")
        _end(s)
        _changed(s, now, source, "end")
        return s, [_rec(s, now, "program_ended", how="manual", source=source)]

    if command == "skip":
        if s["segment"] == "idle":
            raise CommandRefused("skip: no program segment is running")
        nxt = NEXT_SEGMENT[s["segment"]]
        if nxt == "idle":
            _end(s)
        elif nxt in plan.decks:
            _start_deck(s, plan, nxt, now)
        else:
            _end(s)
        _changed(s, now, source, "skip")
        return s, [_rec(s, now, "segment_started" if s["segment"] != "idle" else "program_ended",
                        how="skip", source=source)]

    if command == "news":
        n = 0 if arg in (None, "clear") else arg
        if isinstance(n, bool) or not isinstance(n, int):
            raise CommandRefused("news: a graphic number, or clear")
        if s["segment"] != "newsroom":
            raise CommandRefused("news graphics are shown only during the Newsroom")
        if n and not 1 <= n <= len(plan.news):
            raise CommandRefused(f"news {n:02d} ignored: no graphic {n:02d} in this week's set")
        s.update(news=n, hidden=False if n else s["hidden"])
        _changed(s, now, source, f"news {n}")
        still = plan.news[n - 1] if n else None
        return s, [_rec(s, now, "news_shown" if n else "news_cleared", item=still.id if still else None,
                        number=n or None, source=source)]

    if command == "hide":
        if s["segment"] == "idle":
            raise CommandRefused("nothing to hide: no program segment is running")
        _hold(s, now)
        s.update(hidden=True, news=0)
        _changed(s, now, source, "hide")
        return s, [_rec(s, now, "hidden", reason="host", position_s=position(s, now), source=source)]

    # The rest act on a timed deck.
    if deck is None or not s["timeline"]:
        raise CommandRefused(f"{command}: no timed deck is running")
    pos = position(s, now)
    tl = s["timeline"]
    if command == "hold":
        if tl["state"] != "playing":
            raise CommandRefused("already held")
        _hold(s, now)
        _changed(s, now, source, "hold")
        return s, [_rec(s, now, "held", deck=deck.id, position_s=tl["position_s"], source=source)]
    if command == "resume":
        if pos >= deck.duration_s:
            raise CommandRefused(f"{deck.title} has ended: skip or end")
        if tl["state"] == "playing" and not s["hidden"]:
            raise CommandRefused("already playing")
        tl.update(state="playing", position_s=round(pos, 3), anchor_epoch=round(now, 3))
        s["hidden"] = False
        _changed(s, now, source, "resume")
        return s, [_rec(s, now, "resumed", deck=deck.id, position_s=tl["position_s"], source=source)]
    # next / prev
    i = deck.index_at(min(pos, deck.duration_s - 1e-6))
    if command == "next":
        if i + 1 >= len(deck.items):
            raise CommandRefused("next ignored: this is the last prompt")
        target = deck.items[i + 1]
    else:
        cur = deck.items[i]
        target = cur if pos - cur.card_start_s > PREV_RESTART_S or i == 0 else deck.items[i - 1]
    tl["position_s"] = target.card_start_s
    if tl["state"] == "playing":
        tl["anchor_epoch"] = round(now, 3)
    _changed(s, now, source, command)
    return s, [_rec(s, now, "moved", deck=deck.id, item=target.id, number=target.number, how=command,
                    source=source)]


# ------------------------------------------------------------------------------------------------ tick
def tick(state: State, plan: ShowPlan, schedule: Schedule, now: float, ctx: Context) -> Tuple[State, List[Record]]:
    """Called by the single writer a few times a second. Returns the same state object if nothing changed."""
    s = copy.deepcopy(state)
    recs: List[Record] = []

    def changed(last: str) -> None:
        _changed(s, now, "schedule", last)

    # 1. Leaving the public stage: hide, hold and disarm. Nothing comes back by itself.
    if ctx.presentable and s["segment"] != "idle" and not s["hidden"]:
        if not s["was_on_air"]:
            s["was_on_air"] = True       # bookkeeping only: no new seq
    elif s["was_on_air"] and not ctx.presentable:
        _hold(s, now)
        s.update(hidden=True, news=0, was_on_air=False, armed_until=None)
        changed("presentation lost")
        recs.append(_rec(s, now, "presentation_lost", mode=ctx.mode, view=ctx.view,
                         position_s=position(s, now)))

    # 2. Arming ends at its time limit or with any mode that cannot be armed.
    if s["armed_until"] is not None and (now >= s["armed_until"] or ctx.mode not in ARMABLE_MODES):
        reason = "expired" if now >= s["armed_until"] else f"mode {ctx.mode}"
        s["armed_until"] = None
        changed("disarmed")
        recs.append(_rec(s, now, "disarmed", reason=reason))
    armed = s["armed_until"] is not None and s["plan"] == plan.fingerprint

    # 3. A timed deck reached its end.
    deck = _deck(s, plan)
    tl = s["timeline"]
    if deck and tl and tl["state"] == "playing" and position(s, now) >= deck.duration_s:
        end_at = tl["anchor_epoch"] + (deck.duration_s - tl["position_s"])     # exact, whatever the tick lag
        nxt = NEXT_SEGMENT[deck.id]
        if armed and ctx.presentable and nxt in plan.decks:
            _start_deck(s, plan, nxt, end_at)
            changed(f"{deck.id} ended")
            recs.append(_rec(s, now, "segment_started", how=f"{deck.id} ended", at=round(end_at, 3)))
        elif armed and ctx.presentable:
            _end(s)
            changed(f"{deck.id} ended")
            recs.append(_rec(s, now, "program_ended", how=f"{deck.id} ended", at=round(end_at, 3)))
        else:
            tl.update(state="paused", position_s=deck.duration_s, anchor_epoch=None)
            changed(f"{deck.id} ended")
            recs.append(_rec(s, now, "deck_ended", deck=deck.id, at=round(end_at, 3),
                             reason="not armed: the panel is cleared and nothing follows"))

    # 4. The schedule: only armed, only from the expected segment, only while presentable.
    armed = s["armed_until"] is not None and s["plan"] == plan.fingerprint
    if armed:
        for step_id, at, expected, new in schedule.steps(plan):
            if step_id in s["fired"]:
                continue
            if at <= now < at + schedule.window_s:
                if s["segment"] == expected and ctx.presentable:
                    if new == "newsroom":
                        s.update(segment="newsroom", timeline=None, hidden=False, news=0)
                    else:
                        _start_deck(s, plan, new, now)
                    s["fired"][step_id] = "fired"
                    changed(f"scheduled {step_id}")
                    recs.append(_rec(s, now, "segment_started", how="scheduled", step=step_id))
            elif now >= at + schedule.window_s:
                s["fired"][step_id] = "missed"
                changed(f"missed {step_id}")
                recs.append(_rec(s, now, "schedule_missed", step=step_id,
                                 reason=f"on air was {s['segment']} (expected {expected})"
                                 + ("" if ctx.presentable else f", mode {ctx.mode}, view {ctx.view}")))
    return (s, recs) if (recs or s["was_on_air"] != state["was_on_air"]) else (state, [])


# --------------------------------------------------------------------------------------------- resolve
def resolve(state: State, plan: ShowPlan, now: float) -> Presentation:
    """What the program intends to show at `now` (not what a surface has displayed). Called
    independently by every surface."""
    seq, seg = state["seq"], state["segment"]
    off = Presentation(visible=False, seq=seq, segment=seg)
    if seg == "idle" or state["hidden"] or state["plan"] != plan.fingerprint:
        return off
    if seg == "newsroom":
        n = state["news"]
        if not n or n > len(plan.news):
            return off
        st = plan.news[n - 1]
        return Presentation(visible=True, seq=seq, segment=seg, item=st.id, number=n, count=len(plan.news),
                            phase="still", asset=st.file, asset_sha256=plan.hashes.get(st.file), label=st.label)
    deck = plan.decks.get(seg)
    pos = position(state, now)
    if deck is None or pos is None:
        return off
    i = deck.index_at(pos)
    if i is None:
        return off
    it = deck.items[i]
    card = pos < it.reveal_s
    playing = state["timeline"]["state"] == "playing"
    nxt = it.reveal_s if card else it.end_s
    changes_at = round(now + (nxt - pos), 3) if playing else None
    asset = it.card if card else it.image
    label = None if card else (f"{deck.title.upper()} · {it.number:02d}"
                               + ("" if deck.concealed else " · fictional · AI-generated"))
    return Presentation(visible=True, seq=seq, segment=seg, deck=deck.id, item=it.id, number=it.number,
                        count=len(deck.items), phase="card" if card else "image", asset=asset,
                        asset_sha256=plan.hashes.get(asset), label=label, concealed=deck.concealed,
                        changes_at=changes_at)


def timeline_changes(state: State, plan: ShowPlan, t0: float, t1: float) -> List[Record]:
    """Every picture change of a playing deck in (t0, t1], at its exact scheduled instant (for
    prompts.jsonl). The renderer's acknowledgement records when the first broadcast frame showed it."""
    deck, tl = _deck(state, plan), state.get("timeline")
    if not deck or not tl or tl["state"] != "playing" or state["hidden"] or t1 <= t0:
        return []
    out = []
    for it in deck.items:
        for phase, at_pos in (("card", it.card_start_s), ("image", it.reveal_s)):
            if at_pos < tl["position_s"]:
                continue
            at = tl["anchor_epoch"] + (at_pos - tl["position_s"])
            if t0 < at <= t1:
                out.append({"t": round(at, 3), "seq": state["seq"], "event": "shown", "segment": deck.id,
                            "deck": deck.id, "item": it.id, "number": it.number, "phase": phase})
    end_at = tl["anchor_epoch"] + (deck.duration_s - tl["position_s"])
    if t0 < end_at <= t1:
        out.append({"t": round(end_at, 3), "seq": state["seq"], "event": "cleared", "segment": deck.id,
                    "deck": deck.id})
    return out


# ------------------------------------------------------------------------------------ surface helpers
class Follower:
    """A surface's guard: take a state only if it is newer than the last one taken."""

    def __init__(self) -> None:
        self.generation: Optional[str] = None
        self.seq = -1

    def accept(self, state: State) -> bool:
        gen, seq = state.get("generation"), state.get("seq")
        if not isinstance(seq, int):
            return False
        if gen != self.generation:
            self.generation, self.seq = gen, seq
            return True
        if seq <= self.seq:
            return False            # stale or out of order
        self.seq = seq
        return True


class PresentationGate:
    """The renderer's per-frame rule, independent of the command layer's reaction time: the panel is
    drawn only in a public mode on the stage view. Once a showing is interrupted, that `seq` is
    suppressed for good: a new command is needed to bring anything back."""

    def __init__(self) -> None:
        self.suppressed_seq: Optional[int] = None
        self.showing_seq: Optional[int] = None

    def update(self, p: Presentation, ctx: Context) -> Tuple[bool, bool]:
        """Returns (draw it, lost just now)."""
        if p.seq == self.suppressed_seq:
            return False, False
        show = p.visible and ctx.presentable
        lost = False
        if self.showing_seq == p.seq and p.visible and not ctx.presentable:
            self.suppressed_seq, lost = p.seq, True
        self.showing_seq = p.seq if show else (None if not p.visible else self.showing_seq)
        return show, lost


def status_lines(state: State, plan: ShowPlan, now: float) -> List[str]:
    """Host-safe status: a concealed deck appears as numbers and times only."""
    p = resolve(state, plan, now)
    armed = state["armed_until"]
    lines = [("ARMED until " + datetime.fromtimestamp(armed, plan.tz).strftime("%H:%M")) if armed else "NOT ARMED",
             f"segment: {state['segment']}" + (" (hidden)" if state["hidden"] else "")]
    if p.visible and p.deck:
        lines.append(f"{plan.decks[p.deck].title}: prompt {p.number:02d} of {p.count} ({p.phase})"
                     + ("" if p.changes_at is None else
                        f", next change {datetime.fromtimestamp(p.changes_at, plan.tz).strftime('%H:%M:%S')}"))
    elif p.visible:
        lines.append(f"Newsroom graphic {p.number:02d}: {plan.news[p.number - 1].topic}")
    for step, result in sorted(state["fired"].items()):
        lines.append(f"scheduled {step}: {result}")
    return lines
