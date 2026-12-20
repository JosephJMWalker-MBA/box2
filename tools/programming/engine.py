"""Box2 programming engine: one shared program clock for every format (Newsroom, visual decks, Improv Arena).

Generalizes the Step-1 engine (``tools/program_engine``, kept as it is) from two fixed decks to any segment of a
program package. Pure: no files, network, display or clock of its own. One writer (the command layer)
changes the state with ``apply`` (host and authorized spoken commands) and ``tick`` (the clock and the
schedule). Every surface (the broadcast renderer, the performer display) calls ``resolve`` on the same state
and the same time and gets the same *intended* item. That is not proof that anything was shown: each surface
adds its own delay, measured separately (Issue #18 acceptance criteria).

Rules (from the Step-1 engine and the Friday OBS kit):

* nothing is scheduled until the host arms the show (1 to 240 minutes, standby or a public mode, the
  package's date); any other mode disarms it;
* a scheduled segment starts only from the segment expected before it, inside its window, while the stage is
  public and on air: a manual change is never undone by the schedule;
* leaving the public stage view hides and holds the program and disarms the show; nothing comes back by itself;
* items advance by themselves only in segments with ``advance.auto``; Improv Arena never does;
* a concealed segment's status and records carry numbers and times only, and ``resolve`` never returns a
  later item (no previews);
* performer notes exist only on the performer surface, only in prepared segments, never on air.

The engine grants nothing: the room camera and microphone, captions and recording stay with the authority
kernel. Scheduling and commands only choose what the program panel shows.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from tools.program_engine.engine import (ARMABLE_MODES, MAX_ARM_MINUTES, PREV_RESTART_S, CommandRefused, Context,
                                         Follower, PresentationGate)

from .package import Item, Package, Segment
from .topics import Topic

SCHEDULE_WINDOW_S = 120.0
NIGHT_SPLIT = dtime(12, 0)          # before noon belongs to the night before (as in schedule.py)
MAX_TICK_STEPS = 500
State = Dict[str, Any]
Record = Dict[str, Any]
COMMANDS = ("arm", "disarm", "start", "next", "prev", "goto", "hold", "resume", "hide", "show", "skip", "end",
            "score", "deeper", "topic", "laugh")
BROADCAST, PERFORMER = "broadcast", "performer"


@dataclass(frozen=True)
class Show:
    """A verified package plus the Improv Arena library it may draw from."""
    package: Package
    library: Mapping[str, Topic] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        return self.package.fingerprint


@dataclass(frozen=True)
class Step:
    """A scheduled change at ``at`` (epoch), made only if ``expected`` is the segment on the panel (running or
    complete; None: nothing). ``start`` starts ``segment``; ``pause`` clears the panel and keeps the segment
    as the one the next step expects (intermissions, sponsor breaks); ``end`` ends the program (After Hours)."""
    id: str
    at: float
    expected: Optional[str]
    segment: Optional[str]
    action: str = "start"


@dataclass(frozen=True)
class Presentation:
    visible: bool
    seq: int
    segment: Optional[str] = None
    format: Optional[str] = None
    title: str = ""
    item: Optional[str] = None
    number: Optional[int] = None
    count: Optional[int] = None
    role: Optional[str] = None          # intro, item, closing
    kind: Optional[str] = None          # card, image, video, text, story, headline, topic
    phase: Optional[str] = None         # card (numbered, before the reveal) or item
    asset: Optional[str] = None
    asset_sha256: Optional[str] = None
    text: str = ""
    subtext: str = ""
    label: str = ""
    concealed: bool = False
    changes_at: Optional[float] = None
    score: Optional[int] = None
    notes: Tuple[str, ...] = ()          # performer surface, prepared segments only


# ----------------------------------------------------------------------------------------------- state
def initial_state(generation: str) -> State:
    return {"v": 1, "generation": str(generation), "seq": 0, "package": None, "segment": None, "run": None,
            "index": 0, "clock": None, "hidden": False, "ended": False, "armed_until": None, "was_on_air": False,
            "fired": {}, "scores": {}, "angle": 0, "updated": None, "source": None, "last": None}


def _seg(state: State, show: Show) -> Optional[Segment]:
    sid = state.get("segment")
    return show.package.segments.get(sid) if sid else None


def _entries(state: State, show: Show) -> List[Tuple[str, Optional[Item], Optional[Topic]]]:
    """The run's ordered entries: (key, package item, topic). Improv runs are their drawn topics."""
    seg = _seg(state, show)
    if seg is None:
        return []
    if seg.format == "improv":
        ids = (state.get("run") or {}).get("topics") or []
        intro = [("intro", i, None) for i in seg.items if i.role == "intro"]
        closing = [("closing", i, None) for i in seg.items if i.role == "closing"]
        return intro + [(t, None, show.library.get(t)) for t in ids] + closing
    return [(i.id, i, None) for i in seg.items]


def elapsed(state: State, now: float) -> float:
    c = state.get("clock")
    if not c:
        return 0.0
    return c["elapsed_s"] + (max(0.0, now - c["anchor_epoch"]) if c["state"] == "playing" else 0.0)


def _length(seg: Segment, item: Optional[Item]) -> Optional[float]:
    """How long an entry stays before the engine moves on by itself (None: until a command)."""
    if item is None or item.dwell_s is None:
        return None
    card = seg.card_s if (seg.format == "visual" and item.role == "item") else 0.0
    return card + item.dwell_s


def _changed(state: State, now: float, source: str, last: str) -> None:
    state["seq"] += 1
    state["updated"] = round(now, 3)
    state["source"] = source
    state["last"] = last


def _rec(state: State, at: float, event: str, **fields) -> Record:
    rec = {"t": round(at, 3), "seq": state["seq"], "event": event, "segment": state.get("segment")}
    rec.update({k: v for k, v in fields.items() if v is not None})
    return rec


def _entry_fields(state: State, show: Show, index: int) -> Dict[str, Any]:
    ent = _entries(state, show)
    if not 0 <= index < len(ent):
        return {}
    key, item, topic = ent[index]
    if topic is not None or (item is None and key):
        return {"item": key, "role": "item", "number": _number(state, show, index), "kind": "topic"}
    return {"item": item.id, "role": item.role, "number": _number(state, show, index), "kind": item.kind}


def _number(state: State, show: Show, index: int) -> Optional[int]:
    ent = _entries(state, show)
    n = 0
    for k, (key, item, topic) in enumerate(ent):
        role = item.role if item is not None else "item"
        if role == "item":
            n += 1
        if k == index:
            return n if role == "item" else None
    return None


def _visible_now(state: State) -> bool:
    return state.get("segment") is not None and not state.get("hidden") and not state.get("ended")


def _end_item(state: State, show: Show, at: float, recs: List[Record], reason: str) -> None:
    if _visible_now(state):
        recs.append(_rec(state, at, "item_ended", reason=reason, **_entry_fields(state, show, state["index"])))


def _begin_item(state: State, show: Show, index: int, at: float, recs: List[Record], how: str,
                playing: bool = True) -> None:
    state.update(index=index, ended=False, angle=0,
                 clock={"state": "playing" if playing else "held", "elapsed_s": 0.0, "anchor_epoch": round(at, 3)})
    if _visible_now(state):
        recs.append(_rec(state, at, "item_started", how=how, **_entry_fields(state, show, index)))


def _start_segment(state: State, show: Show, sid: str, at: float, recs: List[Record], how: str,
                   number: Optional[int] = None, topics: Optional[Sequence[str]] = None,
                   seed: Optional[int] = None) -> None:
    seg = show.package.segments.get(sid)
    if seg is None:
        raise CommandRefused(f"no segment {sid!r} in this package")
    if seg.format == "improv":
        ids = list(topics or [])
        if not ids:
            raise CommandRefused("Improv Arena starts with its drawn topics (the command layer draws them)")
        unknown = [t for t in ids if t not in show.library]
        if unknown or len(set(ids)) != len(ids) or len(ids) > 50:
            raise CommandRefused("the drawn topics are not all in the library, or repeat")
        run = {"topics": ids, "seed": seed}
    else:
        run = {}
    _end_item(state, show, at, recs, "segment changed")
    if state.get("segment"):
        recs.append(_rec(state, at, "segment_ended", reason=how))
    state.update(segment=sid, run=run, hidden=False, ended=False, package=show.fingerprint)
    recs.append(_rec(state, at, "segment_started", how=how, format=seg.format, mode=seg.mode,
                     topics=len(run.get("topics", [])) or None, seed=seed))
    target = 0 if number is None else _index_of_number(state, show, number)    # no number: from the intro
    _begin_item(state, show, target, at, recs, how)


def _index_of_number(state: State, show: Show, number: int) -> int:
    ent = _entries(state, show)
    for k in range(len(ent)):
        if _number(state, show, k) == number:
            return k
    raise CommandRefused(f"there is no item {number}")


def _stop(state: State, show: Show, at: float, recs: List[Record], reason: str) -> None:
    _end_item(state, show, at, recs, reason)
    if state.get("segment"):
        recs.append(_rec(state, at, "segment_ended", reason=reason))
    state.update(segment=None, run=None, index=0, clock=None, hidden=False, ended=False, angle=0)


def _hold(state: State, now: float) -> None:
    c = state.get("clock")
    if c and c["state"] == "playing":
        c.update(state="held", elapsed_s=round(elapsed(state, now), 3), anchor_epoch=None)


def _next_segment(show: Show, sid: str) -> Optional[str]:
    order = list(show.package.order)
    if sid in order and order.index(sid) + 1 < len(order):
        return order[order.index(sid) + 1]
    return None


# -------------------------------------------------------------------------------------------- commands
def apply(state: State, show: Show, command: str, now: float, ctx: Context, source: str = "cli",
          arg: Any = None) -> Tuple[State, List[Record]]:
    """One command. Returns the new state and its records, or raises CommandRefused and changes nothing.
    ``arg``: arm minutes; start {"segment", "number", "topics", "seed"} or a segment id; goto/score an int."""
    if command not in COMMANDS:
        raise CommandRefused(f"unknown command {command!r}")
    s = copy.deepcopy(state)
    recs: List[Record] = []
    if s["package"] not in (None, show.fingerprint) and s["segment"] and command not in ("end", "hide", "disarm"):
        raise CommandRefused("the package changed during the show: end the program first")
    seg = _seg(s, show)

    # Standby still permits preparation. A private, stale or withdrawn view must
    # never queue an item that could appear when the public context returns.
    if (not ctx.presentable and ctx.mode != "standby"
            and command in ("start", "skip", "show", "resume", "next", "topic", "prev", "goto", "deeper")):
        raise CommandRefused("selection refused while the stage context is unavailable")

    def done(last: str, *extra: Record) -> Tuple[State, List[Record]]:
        # Revocation can be the very next tick after a manual start.
        if ctx.presentable and _visible_now(s):
            s["was_on_air"] = True
        _changed(s, now, source, last)
        out = recs + list(extra)
        for r in out:
            r["seq"] = s["seq"]
            r.setdefault("source", source)
        return s, out

    if command == "arm":
        minutes = MAX_ARM_MINUTES if arg is None else arg
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 1 <= minutes <= MAX_ARM_MINUTES:
            raise CommandRefused(f"arm: 1 to {MAX_ARM_MINUTES} minutes")
        if ctx.mode not in ARMABLE_MODES:
            raise CommandRefused(f"arm refused: the mode is {ctx.mode} (standby or a public mode needed)")
        local = datetime.fromtimestamp(now, show.package.tz)
        today = local.date() - timedelta(days=1) if local.time() < NIGHT_SPLIT else local.date()   # show night
        if today != show.package.date:
            raise CommandRefused(f"arm refused: this package is for {show.package.date.isoformat()}")
        s.update(armed_until=round(now + minutes * 60.0, 3), package=show.fingerprint)
        return done("arm", _rec(s, now, "armed", until=s["armed_until"]))
    if command == "disarm":
        if s["armed_until"] is None:
            raise CommandRefused("not armed")
        s["armed_until"] = None
        return done("disarm", _rec(s, now, "disarmed", reason="host"))
    if command == "start":
        spec = arg if isinstance(arg, Mapping) else {"segment": arg}
        sid = str(spec.get("segment") or "")
        number = spec.get("number")
        if number is not None and (isinstance(number, bool) or not isinstance(number, int)):
            raise CommandRefused("start: the item number is a whole number")
        _start_segment(s, show, sid, now, recs, "manual", number, spec.get("topics"), spec.get("seed"))
        return done(f"start {sid}")
    if command == "end":
        if not s["segment"]:
            raise CommandRefused("no program segment is running")
        _stop(s, show, now, recs, "host ended the program")
        s.update(armed_until=None)
        return done("end", _rec(s, now, "program_ended", how="manual"))
    if command == "skip":
        if not s["segment"]:
            raise CommandRefused("skip: no program segment is running")
        nxt = _next_segment(show, s["segment"])
        if nxt is None or show.package.segments[nxt].format == "improv":
            _stop(s, show, now, recs, "skipped")      # Improv Arena starts with a draw, never by itself
            return done("skip", _rec(s, now, "program_ended", how="skip"))
        _start_segment(s, show, nxt, now, recs, "skip")
        return done("skip")
    if seg is None:
        raise CommandRefused(f"{command}: no program segment is running")
    ent = _entries(s, show)
    if command == "hide":
        if s["hidden"]:
            raise CommandRefused("already hidden")
        _end_item(s, show, now, recs, "hidden")
        _hold(s, now)
        s["hidden"] = True
        return done("hide")
    if command == "show":
        if not s["hidden"]:
            raise CommandRefused("not hidden")
        s["hidden"] = False
        recs.append(_rec(s, now, "item_started", how="shown again", **_entry_fields(s, show, s["index"])))
        return done("show")
    if command == "hold":
        if not s["clock"] or s["clock"]["state"] != "playing":
            raise CommandRefused("already held")
        _hold(s, now)
        return done("hold", _rec(s, now, "held", elapsed_s=s["clock"]["elapsed_s"]))
    if command == "resume":
        if s["ended"]:
            raise CommandRefused("this segment has ended: skip, start or end")
        if s["clock"]["state"] == "playing" and not s["hidden"]:
            raise CommandRefused("already playing")
        if s["hidden"]:
            s["hidden"] = False
            recs.append(_rec(s, now, "item_started", how="resumed", **_entry_fields(s, show, s["index"])))
        s["clock"].update(state="playing", anchor_epoch=round(now, 3))
        return done("resume", _rec(s, now, "resumed", elapsed_s=s["clock"]["elapsed_s"]))
    if command in ("next", "topic"):
        if command == "topic" and seg.format != "improv":
            raise CommandRefused("topic: only in Improv Arena")
        if s["index"] + 1 >= len(ent):
            raise CommandRefused("next ignored: this is the last item" if seg.format != "improv" else
                                 f"all {len((s['run'] or {}).get('topics', []))} topics are done: end, or start a new draw")
        _end_item(s, show, now, recs, command)
        playing = s["clock"]["state"] == "playing" or s["hidden"]
        s["hidden"] = False
        _begin_item(s, show, s["index"] + 1, now, recs, command, playing)
        return done(command)
    if command == "prev":
        target = s["index"] if (elapsed(s, now) > PREV_RESTART_S or s["index"] == 0) else s["index"] - 1
        _end_item(s, show, now, recs, "prev")
        playing = s["clock"]["state"] == "playing" or s["hidden"]
        s["hidden"] = False
        _begin_item(s, show, target, now, recs, "prev", playing)
        return done("prev")
    if command == "goto":
        if isinstance(arg, bool) or not isinstance(arg, int):
            raise CommandRefused("goto: an item number")
        target = _index_of_number(s, show, arg)
        _end_item(s, show, now, recs, "goto")
        playing = s["clock"]["state"] == "playing" or s["hidden"]
        s["hidden"] = False
        _begin_item(s, show, target, now, recs, "goto", playing)
        return done(f"goto {arg}")
    if command == "score":
        if seg.scoring == "off":
            raise CommandRefused("scoring is off for this segment")
        if isinstance(arg, bool) or not isinstance(arg, int) or not -10 <= arg <= 10 or arg == 0:
            raise CommandRefused("score: a whole number from -10 to 10")
        key, item, _t = ent[s["index"]]
        if item is None or item.role != "item":
            raise CommandRefused("score: no character is showing")
        s["scores"][key] = int(s["scores"].get(key, 0)) + arg
        return done("score", _rec(s, now, "scored", item=key, delta=arg, total=s["scores"][key]))
    if command == "laugh":
        # Canned laughter is optional and off unless the package gives this segment laughter sounds. The
        # engine only records the request; the program audio plays it, and only in a gap in the speech.
        if not seg.sounds.get("laughter"):
            raise CommandRefused("laugh: this segment has no laughter sounds")
        if not ctx.presentable or s["hidden"] or s["ended"]:
            raise CommandRefused("laugh: the panel is not on air")
        return done("laugh", _rec(s, now, "laugh_requested"))
    if command == "deeper":
        key, _item, topic = ent[s["index"]]
        if seg.format != "improv" or not seg.angles or topic is None:
            raise CommandRefused("deeper: only on an Improv Arena topic")
        if s["angle"] >= len(topic.angles):
            raise CommandRefused("this topic has no further angles: stay on it, or next")
        s["angle"] += 1
        return done("deeper", _rec(s, now, "angle_shown", item=key, angle=s["angle"]))
    raise CommandRefused(f"{command}: not handled")


# ------------------------------------------------------------------------------------------------ tick
def schedule_steps(show: Show, occurrences: Sequence[Any]) -> List[Step]:
    """Turn the program schedule's occurrences for the package's night into engine steps.

    * a block running one of this package's segments starts it (Improv Arena never: it needs a draw);
    * an intermission or sponsor break clears the panel; the next segment still expects the one before it;
    * any other block after a segment (After Hours, an ad hoc set) ends the program, and so does the end of
      the last segment block when nothing follows it.
    """
    steps: List[Step] = []
    prev: Optional[str] = None
    last_end: Optional[Tuple[str, float]] = None
    for o in sorted(occurrences, key=lambda o: o.start_epoch):
        seg = getattr(o.block, "segment", None)
        kind = getattr(o.block, "kind", "")
        if seg and seg in show.package.segments and show.package.segments[seg].format != "improv":
            steps.append(Step(o.block.id, o.start_epoch, prev, seg, "start"))
            prev = seg
            last_end = (o.block.id, o.end_epoch)
        elif prev is not None and kind in ("intermission", "sponsor_break"):
            steps.append(Step(o.block.id, o.start_epoch, prev, None, "pause"))
        elif prev is not None:
            steps.append(Step(o.block.id, o.start_epoch, prev, None, "end"))
            prev, last_end = None, None
    if prev is not None and last_end is not None and last_end[1]:
        steps.append(Step(last_end[0] + "-end", last_end[1], prev, None, "end"))
    return steps


def _pending_start(steps: Sequence[Step], fired: Mapping[str, str], seg_id: str, at: float, window_s: float) -> bool:
    return any(st.action == "start" and st.segment == seg_id and st.id not in fired and at < st.at + window_s
               for st in steps)


def tick(state: State, show: Show, now: float, ctx: Context, steps: Sequence[Step] = (),
         window_s: float = SCHEDULE_WINDOW_S) -> Tuple[State, List[Record]]:
    """Called by the single writer a few times a second. Returns the same object if nothing changed."""
    s = copy.deepcopy(state)
    recs: List[Record] = []
    changed = False

    # 1. Leaving the public stage: hide, hold and disarm. Nothing comes back by itself.
    if ctx.presentable and _visible_now(s):
        if not s["was_on_air"]:
            s["was_on_air"] = True
    elif not ctx.presentable and (s["was_on_air"] or (_visible_now(s) and ctx.mode != "standby")):
        _end_item(s, show, now, recs, "presentation lost")
        _hold(s, now)
        was_armed = s["armed_until"] is not None
        s.update(hidden=True, was_on_air=False, armed_until=None)
        recs.append(_rec(s, now, "presentation_lost", mode=ctx.mode, view=ctx.view))
        if was_armed:
            recs.append(_rec(s, now, "disarmed", reason="presentation lost"))
        changed = True

    # 2. Arming ends at its limit or with a mode that cannot be armed.
    if s["armed_until"] is not None and (now >= s["armed_until"] or ctx.mode not in ARMABLE_MODES):
        reason = "expired" if now >= s["armed_until"] else f"mode {ctx.mode}"
        s["armed_until"] = None
        recs.append(_rec(s, now, "disarmed", reason=reason))
        changed = True
    armed = s["armed_until"] is not None and s["package"] == show.fingerprint

    # 3. Timed items move on by themselves (exact instants, whatever the tick lag).
    for _ in range(MAX_TICK_STEPS):
        seg = _seg(s, show)
        c = s.get("clock")
        if seg is None or not c or c["state"] != "playing" or s["ended"] or s["hidden"]:
            break
        ent = _entries(s, show)
        _key, item, _topic = ent[s["index"]]
        length = _length(seg, item)
        if length is None or elapsed(s, now) < length:
            break
        end_at = c["anchor_epoch"] + (length - c["elapsed_s"])
        changed = True
        if s["index"] + 1 < len(ent):
            _end_item(s, show, end_at, recs, "timed")
            _begin_item(s, show, s["index"] + 1, end_at, recs, "timed")
            continue
        _end_item(s, show, end_at, recs, "segment complete")
        nxt = _next_segment(show, seg.id)
        chain = (armed and ctx.presentable and nxt is not None and show.package.segments[nxt].format != "improv"
                 and not _pending_start(steps, s["fired"], nxt, end_at, window_s))
        if chain:
            _start_segment(s, show, nxt, end_at, recs, f"{seg.id} complete")
            continue
        s.update(ended=True, clock={"state": "held", "elapsed_s": length, "anchor_epoch": None})
        why = ("waiting for the next scheduled segment" if armed and nxt and _pending_start(
            steps, s["fired"], nxt, end_at, window_s) else "nothing follows" if armed else "not armed")
        recs.append(_rec(s, end_at, "segment_complete", reason=f"the panel clears: {why}"))
        break

    # 4. The schedule: armed only, from the expected segment only, while presentable, inside the window.
    armed = s["armed_until"] is not None and s["package"] == show.fingerprint
    if armed:
        for st in steps:
            if st.id in s["fired"]:
                continue
            if st.at <= now < st.at + window_s:
                if st.action != "start" and s["segment"] is None:
                    s["fired"][st.id] = "not needed"         # nothing on the panel to clear or end
                    changed = True
                elif s["segment"] == st.expected and st.action == "end":
                    _stop(s, show, now, recs, "scheduled end")
                    recs.append(_rec(s, now, "program_ended", how="scheduled", step=st.id))
                    s["fired"][st.id] = "fired"
                    changed = True
                elif s["segment"] == st.expected and st.action == "pause":
                    if not s["ended"]:
                        _end_item(s, show, now, recs, "scheduled break")
                        _hold(s, now)
                        s["ended"] = True
                        recs.append(_rec(s, now, "segment_paused", step=st.id))
                    s["fired"][st.id] = "fired"
                    changed = True
                elif s["segment"] == st.expected and ctx.presentable:
                    _start_segment(s, show, st.segment, now, recs, "scheduled")
                    s["fired"][st.id] = "fired"
                    changed = True
            elif now >= st.at + window_s:
                s["fired"][st.id] = "missed"
                recs.append(_rec(s, now, "schedule_missed", step=st.id,
                                 reason=f"on air was {s['segment'] or 'nothing'} (expected {st.expected or 'nothing'})"
                                 + ("" if ctx.presentable else f", mode {ctx.mode}, view {ctx.view}")))
                changed = True
    if changed:
        # A scheduled start can also lose authority before the next clock tick.
        if ctx.presentable and _visible_now(s):
            s["was_on_air"] = True
        _changed(s, now, "schedule", "tick")
        for r in recs:
            r["seq"] = s["seq"]
            r.setdefault("source", "schedule")
        return s, recs
    if s["was_on_air"] != state["was_on_air"]:
        return s, []
    return state, []


# --------------------------------------------------------------------------------------------- resolve
def resolve(state: State, show: Show, now: float, surface: str = BROADCAST) -> Presentation:
    """What the program intends to show at ``now`` on ``surface``. Never a later item."""
    seq = state["seq"]
    seg = _seg(state, show)
    off = Presentation(visible=False, seq=seq, segment=state.get("segment"))
    if seg is None or state["hidden"] or state["ended"] or state["package"] != show.fingerprint:
        return off
    ent = _entries(state, show)
    if not 0 <= state["index"] < len(ent):
        return off
    key, item, topic = ent[state["index"]]
    el = elapsed(state, now)
    playing = state["clock"]["state"] == "playing"
    number = _number(state, show, state["index"])
    count = len((state.get("run") or {}).get("topics", [])) if seg.format == "improv" else seg.item_count()
    base = dict(visible=True, seq=seq, segment=seg.id, format=seg.format, title=seg.title, number=number,
                count=count, concealed=seg.concealed)
    if topic is not None:
        angle = state.get("angle", 0)
        sub = topic.angles[angle - 1] if angle and angle <= len(topic.angles) else ""
        return Presentation(item=key, role="item", kind="topic", phase="item", text=topic.text, subtext=sub, **base)
    length = _length(seg, item)
    card_s = seg.card_s if (seg.format == "visual" and item.role == "item") else 0.0
    in_card = el < card_s
    nxt = card_s if in_card else length
    changes_at = round(now + (nxt - el), 3) if (playing and nxt is not None) else None
    score = state["scores"].get(key) if (seg.scoring == "shown" and item.role == "item") else None
    notes = item.notes if (surface == PERFORMER and seg.mode == "prepared" and not seg.concealed) else ()
    if in_card:
        return Presentation(item=item.id, role=item.role, kind="card", phase="card", changes_at=changes_at, **base)
    a = item.asset
    return Presentation(item=item.id, role=item.role, kind=item.kind, phase="item", asset=a.file if a else None,
                        asset_sha256=a.sha256 if a else None, text=item.text, subtext=item.subtext, label=item.label,
                        changes_at=changes_at, score=score, notes=notes, **base)


def status_lines(state: State, show: Show, now: float) -> List[str]:
    """Host-safe status: concealed segments show numbers and times only."""
    tz = show.package.tz
    armed = state.get("armed_until")
    lines = [("ARMED until " + datetime.fromtimestamp(armed, tz).strftime("%H:%M")) if armed else "NOT ARMED"]
    seg = _seg(state, show)
    if seg is None:
        lines.append("no program segment running")
    else:
        p = resolve(state, show, now)
        held = state["clock"] and state["clock"]["state"] != "playing"
        lines.append(f"{seg.title}: " + ("hidden" if state["hidden"] else "complete" if state["ended"] else
                                         f"{p.role} {p.number or ''} of {p.count}".replace("  ", " ")
                                         + (" (held)" if held else "")))
        if not seg.concealed and p.visible and p.text:
            lines.append(f"  showing: {p.text}")
        if p.changes_at:
            lines.append("  next change " + datetime.fromtimestamp(p.changes_at, tz).strftime("%H:%M:%S"))
    for step, result in sorted(state.get("fired", {}).items()):
        lines.append(f"scheduled {step}: {result}")
    return lines
