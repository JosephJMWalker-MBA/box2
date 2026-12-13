"""Spoken program commands from the stage captions, with authorization and self-trigger protection.

The caption engine already turns the stage microphone into finished utterances. This module decides whether
one of them is a program command. It acts only when **all** of these hold for that utterance:

* it came from the stage microphone while the microphone was eligible: the kernel's public stage mode, room
  audio authorized, microphone provenance verified and the stage occupied (``tools.stage_occupancy``'s
  ``mic_eligible``: occupancy narrows, it never widens, and speech never establishes occupancy);
* the panel context is presentable (public mode, stage view);
* it starts with the wake phrase ("Box Two ...", within the first two words) and is short (a command,
  not a sentence that happens to contain one); "Shout out a topic" is the one phrase without it;
* it does not overlap a window when Box 2 itself was making sound (a synthetic announcement, a sound
  effect, a video's audio) plus a tail, and it does not repeat words Box 2 announced in the last 30 s;
* it is fresh (at most 5 s old), and the same command was not just given (2 s) and the rate is bounded.

Voice can move within the program (next, previous, hold, resume, hide, show, skip an item, deeper, score,
mark a highlight) and draw an Improv Arena topic. It can never arm, end, load or start a scheduled segment,
and never changes the kernel, the camera, the microphone, captions or recording.

The utterance text is never stored: a decision records the command and the reason only.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, List, Optional, Sequence, Tuple

from tools.program_engine.engine import Context
from tools.stage_occupancy.policy import Authority, mic_eligible

WAKE = ("box two", "box 2", "box to", "box too", "boxtwo", "box2")
FILLER = {"ok", "okay", "hey", "alright", "all", "right", "so", "um", "uh"}
MAX_WORDS = 7
FRESH_S = 5.0
SYNTH_TAIL_S = 1.5
ECHO_S = 30.0
REPEAT_S = 2.0
RATE_WINDOW_S = 60.0
RATE_MAX = 8
TOPIC_PHRASES = ("shout out a topic", "shout out another topic", "give me a topic", "new topic")

# spoken words -> (engine command, argument)
GRAMMAR: Tuple[Tuple[Tuple[str, ...], str, Any], ...] = (
    (("next", "next one", "next please", "go on"), "next", None),
    (("previous", "back", "go back", "last one"), "prev", None),
    (("hold", "hold it", "hold that", "stay", "stay here", "freeze"), "hold", None),
    (("resume", "continue", "keep going", "play"), "resume", None),
    (("hide", "hide it", "clear", "clear the screen", "blank"), "hide", None),
    (("show", "show it", "bring it back"), "show", None),
    (("skip", "skip it", "skip this one"), "next", None),
    (("deeper", "go deeper", "more", "dig deeper"), "deeper", None),
    (("score up", "plus one", "point", "give her a point", "give him a point", "give them a point"), "score", 1),
    (("score down", "minus one", "take a point"), "score", -1),
    (("mark", "mark that", "mark it", "highlight", "clip that", "save that"), "highlight", None),
    (("laughs", "laugh track", "cue the laughs"), "laugh", None),
)


def normalize(text: str) -> str:
    t = re.sub(r"[^a-z0-9 ]+", " ", str(text).lower())
    return re.sub(r"\s+", " ", t).strip()


@dataclass(frozen=True)
class Utterance:
    start_epoch: float
    end_epoch: float
    text: str
    source: str                     # the caption engine's input: must be "stage_mic"
    authority: Optional[Authority]  # the kernel's verdict at the utterance (None: unknown -> refused)
    occupancy: str                  # the occupancy state at the utterance ("occupied", "vacant", "unknown")


@dataclass(frozen=True)
class Decision:
    accepted: bool
    command: Optional[str]
    arg: Any
    reason: str

    def record(self, at: float) -> dict:
        rec = {"t": round(at, 3), "event": "voice_command" if self.accepted else "voice_refused",
               "source": "voice", "reason": self.reason}
        if self.command:
            rec["command"] = self.command
        if self.arg is not None:
            rec["arg"] = self.arg
        return rec


@dataclass
class VoiceGate:
    """Stateful filter (one per running show). Feed it utterances in order."""
    synthetic: Deque[Tuple[float, float, str]] = field(default_factory=lambda: deque(maxlen=64))
    accepted: Deque[Tuple[float, str]] = field(default_factory=lambda: deque(maxlen=64))

    # -------------------------------------------------------------------- Box 2's own sound
    def note_synthetic(self, start: float, end: float, text: str = "") -> None:
        """Register a window when Box 2 itself makes sound (announcement, sound effect, a clip's audio).
        A window that continues the latest one (same words, starting within 0.25 s of its end) extends it, so
        the program audio can report a playing sound block by block without flooding the history."""
        words = normalize(text)
        if self.synthetic:
            s0, e0, w0 = self.synthetic[-1]
            if w0 == words and s0 <= float(start) <= e0 + 0.25:
                self.synthetic[-1] = (s0, max(e0, float(end)), w0)
                return
        self.synthetic.append((float(start), float(end), words))

    def _self_sound(self, u: Utterance) -> Optional[str]:
        norm = normalize(u.text)
        for s, e, words in self.synthetic:
            if u.start_epoch <= e + SYNTH_TAIL_S and u.end_epoch >= s:
                return "overlaps Box 2's own sound"
            if words and u.start_epoch - e <= ECHO_S and u.start_epoch >= s and norm and (norm in words or words in norm):
                return "repeats words Box 2 announced"
        return None

    # -------------------------------------------------------------------------- parsing
    @staticmethod
    def parse(text: str) -> Optional[Tuple[str, Any]]:
        norm = normalize(text)
        if not norm:
            return None
        for phrase in TOPIC_PHRASES:
            if norm == phrase or norm.endswith(" " + phrase) and len(norm.split()) <= len(phrase.split()) + 2:
                return ("topic", None)
        words = norm.split()
        if len(words) > MAX_WORDS:
            return None
        for k in range(0, 3):                   # the wake phrase within the first two words (after fillers)
            if k and words[k - 1] not in FILLER:
                break
            rest = " ".join(words[k:])
            for w in WAKE:
                if rest == w or rest.startswith(w + " "):
                    tail = rest[len(w):].strip()
                    for phrases, cmd, arg in GRAMMAR:
                        if tail in phrases:
                            return (cmd, arg)
                    return None
        return None

    # --------------------------------------------------------------------------- decide
    def decide(self, u: Utterance, now: float, ctx: Context) -> Decision:
        parsed = self.parse(u.text)
        if parsed is None:
            return Decision(False, None, None, "not a command")
        cmd, arg = parsed
        if u.source != "stage_mic":
            return Decision(False, cmd, arg, f"not the stage microphone ({u.source})")
        if u.authority is None:
            return Decision(False, cmd, arg, "microphone authority unknown")
        mic = mic_eligible(u.authority, u.occupancy)
        if not mic.eligible:
            return Decision(False, cmd, arg, f"microphone not eligible: {mic.reason}")
        if not ctx.presentable:
            return Decision(False, cmd, arg, f"panel not presentable (mode {ctx.mode}, view {ctx.view})")
        if now - u.end_epoch > FRESH_S or u.end_epoch > now + 1.0:
            return Decision(False, cmd, arg, "stale utterance")
        why = self._self_sound(u)
        if why:
            return Decision(False, cmd, arg, why)
        key = f"{cmd}:{arg}"
        if any(k == key and u.end_epoch - t < REPEAT_S for t, k in self.accepted):
            return Decision(False, cmd, arg, "repeated within 2 s")
        if sum(1 for t, _ in self.accepted if u.end_epoch - t < RATE_WINDOW_S) >= RATE_MAX:
            return Decision(False, cmd, arg, "too many spoken commands this minute")
        self.accepted.append((u.end_epoch, key))
        return Decision(True, cmd, arg, "accepted")


def announcement(topic_text: str, number: Optional[int] = None) -> str:
    """The optional synthetic audience announcement for an Improv Arena topic. Whoever plays it must call
    ``VoiceGate.note_synthetic`` with its playing window and this text, so it can never trigger a command."""
    head = f"Topic {number}: " if number else "Your topic: "
    return head + str(topic_text).strip()


def run(gate: VoiceGate, runtime: Any, u: Utterance, now: float) -> Decision:
    """Decide and, when accepted, execute through the runtime (the single writer). Records go to the ledger."""
    ctx = runtime.context(now)
    d = gate.decide(u, now, ctx)
    if d.accepted:
        try:
            if d.command == "highlight":
                runtime.highlight("", source="voice", now=now)
            elif d.command == "topic":
                s = runtime.read_state() or {}
                seg = runtime.show().package.segments.get(s.get("segment") or "")
                if seg is not None and seg.format == "improv" and not s.get("hidden") and not s.get("ended"):
                    runtime.command("topic", source="voice", now=now)
                else:
                    improv = [x for x in runtime.show().package.order
                              if runtime.show().package.segments[x].format == "improv"]
                    visible = s.get("segment") and not s.get("hidden") and not s.get("ended")
                    if not improv or visible:
                        d = Decision(False, d.command, d.arg, "no Improv Arena to start here")
                    else:
                        runtime.command("start", {"segment": improv[0]}, source="voice", now=now)
            else:
                runtime.command(d.command, d.arg, source="voice", now=now)
        except Exception as exc:                     # CommandRefused and friends: recorded, never raised
            d = Decision(False, d.command, d.arg, f"refused by the engine: {exc}")
    if d.command is not None:
        _log(runtime, d, now)
    return d


def _log(runtime: Any, d: Decision, now: float) -> None:
    try:
        show = runtime.show()
        s = runtime.read_state() or {}
        from .runtime import night_of
        runtime.ledger.append(night_of(now, show.package.tz).isoformat(), [d.record(now)],
                              session=runtime.session(s, show.package), package=show.package.id)
    except Exception:
        pass
