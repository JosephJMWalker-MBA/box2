"""Audience participation (offline prototype): reactions, topic suggestions, votes, time-extension interest,
King of the Heckle, and the disclosure of synthetic laughter.

Audience input is **input, never authority**. This module cannot change the mode, the recording, the microphone,
the camera or the show. Everything it accepts ends up as one of:

* a **count** (reactions, votes): real inputs only, never padded, shown only while there are some;
* an item in a **moderation queue** for the host (topics, heckles): nothing an audience member types reaches the
  stage screen or the broadcast until the host approves it;
* a **signal** to the stage hub (``StageHub.audience``): an extension request is queued for the host there and
  changes nothing by itself.

It listens only while the owner has switched participation on for the night *and* the broadcast is public. In
standby or the private room, input is dropped without being stored. Messages that look like control commands
(``!private``, ``!record``, ``!mic`` ...) are refused and only counted.

Privacy: for rate limits, viewer identities are kept only in memory, as a keyed hash with a key made at start-up
and never written. For one vote per viewer, an open poll keeps hashes under that poll's own random key; closing
the poll deletes the key and the hashes. Files hold times, kinds and approved or pending texts, never a viewer's
name. The reaction log (``<root>/audience/<night>.jsonl``, mode 600) is what the material review
reads; Box 2's own laughter is never written to it.

Nothing here connects to Twitch, Reddit, Facebook or the website: input comes from an adapter (later) or the
offline simulator (``python3 -m tools.audience simulate``).
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterator, List, Mapping, Optional, Tuple

from tools.programming import text as T
from tools.programming.runtime import night_of

# ------------------------------------------------------------------------------------------------ vocabulary
REACTIONS: Dict[str, Tuple[str, ...]] = {          # kind -> what counts as that reaction in chat
    "laugh": ("😂", "🤣", "!lol", "!laugh"),
    "fire": ("🔥", "!fire"),
    "clap": ("👏", "!clap"),
    "wow": ("😮", "😲", "!wow"),
    "crown": ("👑", "!crown"),                     # King of the Heckle: the best comeback
}
FEATURES = ("reactions", "topics", "polls", "extensions", "heckle")
# Anything that looks like a command for the venue rather than a reaction. Refused and counted, never forwarded.
CONTROL_WORDS = {"private", "public", "record", "rec", "recording", "stop", "start", "mic", "mute", "unmute",
                 "camera", "cam", "standby", "live", "end", "kill", "ban", "mode", "stream", "volume", "music",
                 "skip", "next", "hold", "show", "extend", "approve"}
REACTION_EVERY_S = 3.0          # one reaction per viewer per 3 s
TOPIC_EVERY_S = 60.0
HECKLE_EVERY_S = 30.0
MAX_SUGGESTION = 60
MAX_QUEUE = 50
EXTENSION_WINDOW_S = 60.0
EXTENSION_VIEWERS = 5           # distinct viewers asking within the window before the host is asked
EXTENSION_EVERY_S = 120.0       # the host is asked at most this often
CROWN_WINDOW_S = 20.0           # crowns after a heckle is shown count for that comeback
LAUGH_EVERY_S = 15.0
LAUGH_MAX_S = 6.0
LAUGH_LABEL = "LAUGH TRACK"
LAUGH_LABEL_AFTER_S = 1.0       # the label stays this long after the sound ends
POLL_MIN_S, POLL_MAX_S = 20, 300
TOKEN = re.compile(r"[0-9a-f]{10}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._'-]{0,39}")


class AudienceError(ValueError):
    pass


@dataclass(frozen=True)
class ChatLine:
    viewer: str          # an opaque platform id; never stored
    text: str
    t: float


@dataclass(frozen=True)
class Outcome:
    kind: str            # reaction, topic, heckle, vote, extension, refused, dropped, ignored
    accepted: bool
    reason: str = ""


def _now() -> float:
    return time.time()


# ------------------------------------------------------------------------------------------------ store
class Participation:
    """One night's audience participation. ``context()`` returns ``{"public": bool, "set_running": bool}`` from
    the real kernel and stage director (unknown is treated as not public). ``hub`` is the stage hub (optional)."""

    def __init__(self, root: Path, tz: Any, context: Callable[[], Mapping[str, Any]], *, hub: Any = None,
                 clock: Callable[[], float] = _now, disclosure_available: Callable[[], bool] = lambda: False):
        self.dir = Path(root) / "audience"
        self.tz = tz
        self.context = context
        self.hub = hub
        self.clock = clock
        self.disclosure_available = disclosure_available
        self._key = secrets.token_bytes(32)        # in memory only: viewer hashes cannot be linked across restarts
        self._lock = threading.RLock()
        self._last: Dict[Tuple[str, str], float] = {}
        self._recent: Deque[Tuple[float, str]] = deque(maxlen=5000)
        self._ext: Deque[Tuple[float, str]] = deque(maxlen=1000)
        self._ext_asked = -1e18
        self._laugh_last = -1e18
        self.counts: Dict[str, int] = {}
        self.state = self._load()

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """One writer at a time, across processes too (the chat adapter and the Control Center): the state is
        read fresh under the lock, and whatever the caller saves is saved before the lock is released."""
        with self._lock:
            self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.dir / ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.state = self._load()
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def _fresh(self) -> Dict[str, Any]:
        with self._lock:
            self.state = self._load()
            return self.state

    # -------------------------------------------------------------------------------------------- files
    @property
    def state_path(self) -> Path:
        return self.dir / "state.json"

    def _load(self) -> Dict[str, Any]:
        base = {"format": "box2-audience-state", "version": 1, "enabled": False, "features": [],
                "topics": [], "heckles": [], "poll": None, "round": None, "rounds": [], "laughs": []}
        try:
            d = json.loads(self.state_path.read_text())
        except OSError:
            return base
        except ValueError:
            raise AudienceError("audience/state.json is damaged; it was not changed") from None
        if d.get("format") != base["format"]:
            raise AudienceError("audience/state.json is not an audience state file")
        return {**base, **d}

    def _save(self) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.state_path.with_name(".state.json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(self.state, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, self.state_path)

    def reactions_path(self, t: float) -> Path:
        return self.dir / f"{night_of(t, self.tz).isoformat()}.jsonl"

    def _append_reaction(self, t: float, kind: str) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.reactions_path(t), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps({"t": round(t, 3), "kind": kind}) + "\n")

    # -------------------------------------------------------------------------------------------- helpers
    def _who(self, viewer: str) -> str:
        return hmac.new(self._key, viewer.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:16]

    def _count(self, key: str) -> None:
        self.counts[key] = self.counts.get(key, 0) + 1

    def _limited(self, who: str, what: str, every: float, t: float) -> bool:
        last = self._last.get((who, what))
        if last is not None and t - last < every:
            return True
        self._last[(who, what)] = t
        return False

    def _on(self, feature: str) -> bool:
        return bool(self.state["enabled"]) and feature in self.state["features"]

    def _public(self) -> Tuple[bool, bool]:
        try:
            c = self.context() or {}
        except Exception:
            return False, False
        return c.get("public") is True, c.get("set_running") is True

    @staticmethod
    def _id(text: str, t: float) -> str:
        return hashlib.sha256(f"{t:.6f}|{text}".encode()).hexdigest()[:10]

    @staticmethod
    def _reaction_kind(text: str) -> Optional[str]:
        """A command (``!lol``) or a message of nothing but one kind's emoji (``😂😂`` counts once)."""
        s = text.strip().lower()
        for kind, forms in REACTIONS.items():
            if s in forms:
                return kind
        chars = {ch for ch in s if not ch.isspace() and ch not in "\ufe0f\u200d"}
        if not chars:
            return None
        for kind, forms in REACTIONS.items():
            if chars <= {f for f in forms if not f.startswith("!")}:
                return kind
        return None

    # -------------------------------------------------------------------------------------------- input
    def ingest(self, line: ChatLine) -> Outcome:
        """One chat message. Returns what happened to it; nothing here can change the show."""
        with self._locked():
            public, set_running = self._public()
            if not self.state["enabled"] or not public:
                self._count("dropped")
                return Outcome("dropped", False, "participation is off or the broadcast is not public")
            text = (line.text or "").strip()[:300]
            who = self._who(line.viewer)
            t = float(line.t)
            word = text[1:].split(maxsplit=1)[0].lower() if text.startswith("!") and len(text) > 1 else ""
            if word in CONTROL_WORDS:
                self._count("refused_control")
                return Outcome("refused", False, "audience messages cannot control Box 2")
            kind = self._reaction_kind(text)
            if kind:
                if not self._on("reactions"):
                    return Outcome("ignored", False, "reactions are off")
                if self._limited(who, "reaction", REACTION_EVERY_S, t):
                    self._count("rate_limited")
                    return Outcome("reaction", False, "too soon")
                self._recent.append((t, kind))
                self._append_reaction(t, kind)
                self._count(f"reaction_{kind}")
                return Outcome("reaction", True)
            if word == "topic":
                return self._suggest("topics", "topic", who, text, t, TOPIC_EVERY_S)
            if word == "heckle":
                rnd = self.state["round"]
                if not self._on("heckle") or not rnd:
                    return Outcome("ignored", False, "no King of the Heckle round is open")
                return self._suggest("heckles", "heckle", who, text, t, HECKLE_EVERY_S)
            if word == "more":
                return self._more(who, t, set_running)
            m = re.fullmatch(r"!(?:vote\s+)?([1-4])", text.lower())
            if m:
                return self._vote(line.viewer, int(m.group(1)), t)
            self._count("ignored")
            return Outcome("ignored", False, "not a participation message")

    def _suggest(self, queue: str, kind: str, who: str, text: str, t: float, every: float) -> Outcome:
        if not self._on("topics" if kind == "topic" else "heckle"):
            return Outcome("ignored", False, f"{kind} suggestions are off")
        body = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
        try:
            body = T.line(body, kind, max_len=MAX_SUGGESTION, link_domains=())
        except T.ContentError as exc:
            self._count(f"{kind}_refused")
            return Outcome(kind, False, str(exc))
        if not body or "@" in body:
            self._count(f"{kind}_refused")
            return Outcome(kind, False, f"a {kind} is up to {MAX_SUGGESTION} characters, with no @names or links")
        if self._limited(who, kind, every, t):
            self._count("rate_limited")
            return Outcome(kind, False, "too soon")
        pending = [x for x in self.state[queue] if x["status"] == "pending"]
        if len(pending) >= MAX_QUEUE:
            return Outcome(kind, False, "the host's queue is full")
        if any(x["text"].lower() == body.lower() for x in pending):
            return Outcome(kind, False, "already suggested")
        self.state[queue].append({"id": self._id(body, t), "text": body, "t": round(t, 3), "status": "pending"})
        self._save()
        self._count(f"{kind}_queued")
        return Outcome(kind, True, "queued for the host")

    def _more(self, who: str, t: float, set_running: bool) -> Outcome:
        if not self._on("extensions"):
            return Outcome("ignored", False, "extension requests are off")
        if not set_running:
            return Outcome("extension", False, "no set is running")
        self._ext.append((t, who))
        viewers = {w for (x, w) in self._ext if t - x <= EXTENSION_WINDOW_S}
        self._count("extension_interest")
        if len(viewers) >= EXTENSION_VIEWERS and t - self._ext_asked >= EXTENSION_EVERY_S:
            self._ext_asked = t
            result = self.hub.audience("extension_request", t, source="audience", minutes=1.0) if self.hub \
                else "no stage hub"
            return Outcome("extension", True, f"{len(viewers)} viewers asked; host: {result}")
        return Outcome("extension", True, "noted")

    def _vote(self, viewer: str, option: int, t: float) -> Outcome:
        poll = self.state["poll"]
        if not self._on("polls") or not poll or poll.get("closed") or t > poll["ends"]:
            return Outcome("ignored", False, "no poll is open")
        if option > len(poll["options"]):
            return Outcome("vote", False, "no such option")
        # One vote per viewer, a later vote replacing it. Voters are kept as hashes under this poll's own key,
        # only while it is open: closing the poll deletes both, so votes cannot be linked to anyone afterwards.
        voter = hmac.new(bytes.fromhex(poll["salt"]), viewer.encode("utf-8", "replace"),
                         hashlib.sha256).hexdigest()[:16]
        poll.setdefault("voters", {})[voter] = option
        poll["counts"] = [sum(1 for v in poll["voters"].values() if v == i + 1) for i in range(len(poll["options"]))]
        self._save()
        return Outcome("vote", True)

    # -------------------------------------------------------------------------------------------- owner and host
    def configure(self, enabled: bool, features: List[str], by: str) -> None:
        bad = [f for f in features if f not in FEATURES]
        if bad:
            raise AudienceError(f"unknown feature: {', '.join(bad)}")
        with self._locked():
            self.state.update(enabled=bool(enabled), features=sorted(set(features)), configured_by=by[:40],
                              configured_at=round(self.clock(), 3))
            self._save()

    def moderate(self, queue: str, item_id: str, approve: bool, by: str) -> Dict[str, Any]:
        if queue not in ("topics", "heckles") or not TOKEN.fullmatch(item_id or ""):
            raise AudienceError("unknown item")
        with self._locked():
            for x in self.state[queue]:
                if x["id"] == item_id and x["status"] == "pending":
                    x.update(status="approved" if approve else "rejected", by=by[:40], at=round(self.clock(), 3))
                    self._save()
                    return dict(x)
        raise AudienceError("no such pending item")

    def approved_topics(self) -> List[Dict[str, Any]]:
        """For Improv Arena: approved suggestions, marked as the audience's, never as Box 2's or the performer's."""
        return [{"id": x["id"], "text": x["text"], "origin": "audience"} for x in self._fresh()["topics"]
                if x["status"] == "approved" and not x.get("used")]

    def open_poll(self, question: str, options: List[str], seconds: int, by: str) -> Dict[str, Any]:
        q = T.line(question, "question", max_len=80, link_domains=())
        opts = [T.line(o, "option", max_len=40, link_domains=()) for o in options if str(o).strip()]
        if not 2 <= len(opts) <= 4:
            raise AudienceError("a poll has 2 to 4 options")
        if not POLL_MIN_S <= int(seconds) <= POLL_MAX_S:
            raise AudienceError(f"a poll runs {POLL_MIN_S} to {POLL_MAX_S} seconds")
        with self._locked():
            if self.state["poll"] and not self.state["poll"].get("closed"):
                raise AudienceError("close the open poll first")
            now = self.clock()
            self.state["poll"] = {"question": q, "options": opts, "counts": [0] * len(opts), "opened": round(now, 3),
                                  "ends": round(now + int(seconds), 3), "by": by[:40], "closed": False,
                                  "salt": secrets.token_hex(16), "voters": {}}
            self._save()
            return dict(self.state["poll"])

    def close_poll(self) -> Dict[str, Any]:
        """The result is advice for the host: nothing is applied automatically, and a tie is the host's call."""
        with self._locked():
            poll = self.state["poll"]
            if not poll:
                raise AudienceError("no poll")
            poll["closed"] = True
            poll.pop("voters", None)
            poll.pop("salt", None)
            top = max(poll["counts"]) if poll["counts"] else 0
            leaders = [poll["options"][i] for i, c in enumerate(poll["counts"]) if c == top and top > 0]
            poll["result"] = {"leaders": leaders, "votes": sum(poll["counts"]), "applied": False,
                              "note": "advice for the host; nothing changes until the host acts"}
            self._save()
            return dict(poll)

    def open_round(self, performer: str, consent_ref: str, by: str) -> Dict[str, Any]:
        """King of the Heckle needs the performer's own opt-in for the round (a consent reference)."""
        if not LABEL.fullmatch(performer or ""):
            raise AudienceError("name the performer (letters, digits, spaces; up to 40)")
        consent = T.line(consent_ref, "consent reference", max_len=80, link_domains=()) if consent_ref.strip() else ""
        if not consent:
            raise AudienceError("King of the Heckle needs the performer's opt-in (a consent reference)")
        with self._locked():
            if self.state["round"]:
                raise AudienceError("close the open round first")
            self.state["round"] = {"performer": performer, "consent_ref": consent, "opened": round(self.clock(), 3),
                                   "by": by[:40], "shown": []}
            self._save()
            return dict(self.state["round"])

    def show_heckle(self, item_id: str) -> Dict[str, Any]:
        """Put an approved heckle on the performer's screen (through the program engine later; recorded here)."""
        with self._locked():
            rnd = self.state["round"]
            if not rnd:
                raise AudienceError("no round is open")
            for x in self.state["heckles"]:
                if x["id"] == item_id and x["status"] == "approved" and not x.get("shown_at"):
                    x["shown_at"] = round(self.clock(), 3)
                    rnd["shown"].append(item_id)
                    self._save()
                    return dict(x)
        raise AudienceError("only an approved heckle that was not shown yet")

    def close_round(self) -> Dict[str, Any]:
        """Crowns in the 20 s after each heckle count for that comeback. Real counts only."""
        with self._locked():
            rnd = self.state["round"]
            if not rnd:
                raise AudienceError("no round is open")
            shown = {x["id"]: x for x in self.state["heckles"] if x["id"] in rnd["shown"]}
            crowns = self._crowns()
            per = []
            for hid in rnd["shown"]:
                s = shown[hid]["shown_at"]
                per.append({"id": hid, "crowns": sum(1 for t in crowns if s <= t <= s + CROWN_WINDOW_S)})
            rnd.update(closed=round(self.clock(), 3), comebacks=per, crowns=sum(p["crowns"] for p in per))
            self.state["rounds"].append(rnd)
            self.state["round"] = None
            self._save()
            return dict(rnd)

    def _crowns(self) -> List[float]:
        """Crowns from the night's reaction log, so a restart during a round loses none."""
        rnd = self.state["round"] or {}
        out: List[float] = []
        try:
            lines = self.reactions_path(rnd.get("opened", self.clock())).read_text().splitlines()
        except OSError:
            return out
        for ln in lines:
            try:
                r = json.loads(ln)
                if r.get("kind") == "crown":
                    out.append(float(r["t"]))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        return out

    def leaderboard(self) -> List[Dict[str, Any]]:
        """Tonight's King of the Heckle table: crowns per performer's round, highest first."""
        rows = [{"performer": r["performer"], "crowns": r.get("crowns", 0), "comebacks": len(r.get("comebacks", []))}
                for r in self._fresh()["rounds"]]
        return sorted(rows, key=lambda r: -r["crowns"])

    # -------------------------------------------------------------------------------------------- laughter
    def request_laugh(self, source: str, seconds: float = 3.0) -> Dict[str, Any]:
        """Synthetic laughter: host or performer only, never the audience, and only with the on-screen label.

        Returns the cue for the program audio (``laugh_requested``) with the disclosure window, or raises."""
        if source not in ("host", "performer"):
            raise AudienceError("only the host or the performer can ask for a laugh track")
        if not self.disclosure_available():
            raise AudienceError("the laugh-track label cannot be shown, so no laugh track plays")
        s = float(seconds)
        if not 0.5 <= s <= LAUGH_MAX_S:
            raise AudienceError(f"a laugh track lasts 0.5 to {LAUGH_MAX_S:.0f} seconds")
        with self._locked():
            now = self.clock()
            public, _ = self._public()
            if not public:
                raise AudienceError("the broadcast is not public")
            if now - self._laugh_last < LAUGH_EVERY_S:
                raise AudienceError(f"at most one laugh track every {LAUGH_EVERY_S:.0f} seconds")
            self._laugh_last = now
            cue = {"event": "laugh_requested", "source": source, "t": round(now, 3), "seconds": s,
                   "label": LAUGH_LABEL, "label_until": round(now + s + LAUGH_LABEL_AFTER_S, 3)}
            self.state["laughs"] = (self.state["laughs"] + [cue])[-50:]
            self._save()
            return cue

    def laugh_label(self, now: Optional[float] = None) -> Optional[str]:
        """The disclosure the broadcast must show now, if a laugh track is (or just was) playing."""
        now = self.clock() if now is None else now
        for c in reversed(self.state["laughs"]):
            if c["t"] <= now <= c["label_until"]:
                return LAUGH_LABEL
        return None

    # -------------------------------------------------------------------------------------------- what to show
    def overlay(self, now: Optional[float] = None, window_s: float = 30.0) -> Dict[str, Any]:
        """What the broadcast could show: real counts only, nothing while there is nothing, no viewer names."""
        now = self.clock() if now is None else now
        public, _ = self._public()
        if not public or not self._fresh()["enabled"]:
            return {"show": False}
        counts: Dict[str, int] = {}
        for t, k in self._recent:
            if now - window_s <= t <= now:
                counts[k] = counts.get(k, 0) + 1
        out: Dict[str, Any] = {"show": True, "reactions": counts}
        poll = self.state["poll"]
        if poll and not poll.get("closed") and now <= poll["ends"]:
            out["poll"] = {"question": poll["question"], "options": poll["options"], "counts": poll["counts"],
                           "seconds_left": max(0, int(poll["ends"] - now))}
        label = self.laugh_label(now)
        if label:
            out["label"] = label
        return out

    def status(self) -> Dict[str, Any]:
        self._fresh()

        def pending(q: str) -> int:
            return sum(1 for x in self.state[q] if x["status"] == "pending")
        return {"enabled": self.state["enabled"], "features": list(self.state["features"]),
                "pending_topics": pending("topics"), "pending_heckles": pending("heckles"),
                "poll_open": bool(self.state["poll"] and not self.state["poll"].get("closed")),
                "round_open": bool(self.state["round"]), "counts": dict(self.counts)}
