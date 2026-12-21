"""#27 offline only. Exercise explicit starts with synthetic inputs and fake devices.

One caller supplies a coherent, authenticated snapshot on each new frame. No raw
utterance, recognizer, queue writes, capture, command gateway or device wiring.
Only the returned decision describes eligibility for this tick. Never feed it
back to a renderer. The StageHub underneath is deliberately private.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
import re

from stage_director.core import BookingSnapshot, Mode, StageDirector as BookingDirector
from tools.jetson.box2_authority import (OWNER_DECISION_REF, Authorities, AuthorityPolicy, AuthorityState,
                                         ModeDecision, OperatingMode, ShowSchedule, authorities_for)
from tools.jetson.box2_stage import Entry
from tools.occupancy_integration.gate import OccupancyGate
from tools.stage_occupancy.policy import (INSIDE, OCCUPIED, VACANT, Authority, FloorCalibration,
                                          Observation, OccupancyPolicy)

from .actuators import FakeAlarm, FakeLight, FakePresets, FakeRouter, Recorder
from .director import COMMANDERS, GRACE, GRACE_S, MAX_SET_S, StageDirector
from .hub import StageHub

# Proposed bounds for this simulation. No change to the kernel or live config.
MAX_AGE_S = 1.0
MAX_ATTEMPTS = 3
GO_S = 1.0
WRAP_WARNING_S = 15
SHOW = ShowSchedule(weekdays=frozenset({0, 2, 3, 4, 5, 6}))
DENIED = Authority("off", False, False)


@dataclass(frozen=True, kw_only=True)
class FloorFrame(Observation):
    """Mock capture metadata from one designated floor source, never a poll counter."""
    source_id: str                 # pinned opaque identity including capture generation
    frame_id: int


@dataclass(frozen=True)
class ExtensionReservation:
    """Synthetic queue receipt for one exact increment inside the original reservation."""
    ref: str
    revision: int
    request_seq: int
    start_utc: datetime
    end_utc: datetime
    confirmed: bool = False


@dataclass(frozen=True)
class Evidence:
    """Trusted fixture boundary. No field comes from a spoken command."""
    booking: BookingSnapshot
    entry: Entry                    # V5 queue row, only opaque ref/source/state/duration used
    kernel: AuthorityState
    sampled_at: float               # monotonic, including source and queue verdicts
    authenticated: bool = False
    assigned_by: str = ""           # host/owner assignment, including confirmed walk-ups
    assigned_at: float | None = None  # time of operator confirmation, not snapshot refresh
    conflict_free: bool = False
    hold_clear: bool = False        # isolation or unknown hold always wins
    verified_mic: bool = False
    local_listening: bool = False   # separate permission to evaluate an introduction
    successor_waiting: bool | None = None
    setup_s: int | None = None       # explicitly booked, including explicit zero
    turnover_s: int | None = None
    extension: ExtensionReservation | None = None
    permission_end_utc: datetime | None = None  # explicit non-renewable authority limit


@dataclass(frozen=True)
class Event:
    """Mocked, ordered input after validation by a trusted local adapter.

    'introduction' represents an intentional "Hello Box2, my name is …".
    Neither an ASR transcript nor a name is accepted here.
    """
    kind: str                       # introduction | manual | extend | stop | cancel
    ref: str
    revision: int
    seq: int
    issued_at: float                # monotonic
    origin: str                     # local_phrase | owner | host
    authenticated: bool = False
    alias_match: bool = False
    confident: bool = False
    extra_s: int = 0


@dataclass
class Journal:
    """Simulated trusted checkpoint across restarts. No live state restoration."""
    through: datetime | None = None  # exclusive slot end already taken or cancelled
    last_seq: int = 0
    must_clear: bool = False
    cleared_at: float | None = None
    last_frame: tuple[str, str, int, float] | None = None
    epoch_utc: datetime | None = None  # synthetic clock domain, never a restored timer
    last_tick: float = 0.
    clock_fault: bool = False


@dataclass(frozen=True)
class Decision:
    phase: str                      # disabled | eligible | ready | active | wrap | ended
    reason: str
    mic: bool = False
    captions: bool = False
    elapsed_s: float = 0
    cue: str = "clear"
    started: bool = False           # edge, never a queued or repeatable GO
    handoff_pending: bool = False
    remaining_s: float = 0           # allotted time, capped by the hard slot fence
    slot_left_s: float = 0          # gross reservation, including protected turnover
    shortened: bool = False
    end_utc: datetime | None = None  # effective performance deadline, excludes grace
    illumination_on: bool = False    # inherited fake stage light
    indicator: str = "clear"         # independent acknowledgement: go | wrap | clear


def _number(value):
    return type(value) in (int, float) and abs(value) < 1e15 and isfinite(value)


class PerformerSessions:
    """One synthetic venue. UTC is anchored once to the injected monotonic clock."""

    def __init__(self, epoch: datetime, floor: FloorCalibration, journal: Journal,
                 *, source_id: str, enabled: bool = False, max_set_s: int = int(MAX_SET_S)):
        if epoch.utcoffset() != timedelta(0):
            raise ValueError("a UTC show clock is required")
        if not isinstance(source_id, str) or not source_id.strip() or not isinstance(floor, FloorCalibration):
            raise ValueError("one calibrated floor source is required")
        if type(max_set_s) is not int or not 60 <= max_set_s <= MAX_SET_S:
            raise ValueError("the offline limit must be 60–3600 whole seconds")
        self._max_set_s = max_set_s
        self.epoch, self._floor, self._journal = epoch, floor, journal
        self._source_id = source_id
        self._enabled = enabled is True
        if self._enabled and isinstance(journal, Journal):
            if journal == Journal():  # only a pristine journal can acquire a clock domain
                journal.epoch_utc = epoch
            else:
                journal.must_clear = True  # a new process never inherits readiness
        self._now = 0.
        self.recorder = Recorder(lambda: self._now)
        self.indications = Recorder(lambda: self._now)
        self._indicator = "clear"
        self._reset()

    def _indicate(self, state, until=None):
        """Record an immediate fake acknowledgement with an exclusive expiry."""
        if state != self._indicator:
            self.indications.add(state, until)
            self._indicator = state

    def _reset(self):
        self._authority = DENIED
        self._booking = BookingDirector()
        self._bound = None
        self._indicate("clear")
        self._offer = None
        self._hard_stop = None
        self._ready_since = None
        self._listening_since = None
        self._snapshot = None
        self._assignment = None
        self._attempts = 0
        self._last_sample = 0.
        gate = OccupancyGate(OccupancyPolicy([self._floor]), lambda _: self._authority)
        d = StageDirector(light=FakeLight(self.recorder), alarm=FakeAlarm(self.recorder),
                          presets=FakePresets(self.recorder), router=FakeRouter(self.recorder),
                          mono=lambda: self._now, wall=lambda: self.epoch.timestamp() + self._now,
                          authority=lambda _: self._authority)
        self._hub = StageHub(gate, d)

    def _command(self, op, principal, **args):
        d = self._hub.director
        return d.command(op, principal=principal, seq=d.last_seq + 1, issued_at=d.wall(), **args).ok

    def _end(self, reason, *, waiting=False):
        d = self._hub.director
        if d.cur is not None:
            self._command("stop", "owner")
        self._booking.stop()
        self._reset()
        return Decision("ended", reason, handoff_pending=waiting is True)

    def restart(self):
        """Drop all transient state. The caller retains only the synthetic journal."""
        if isinstance(self._journal, Journal):
            self._journal.must_clear = True
        return self._end("restart")

    def _check(self, e, utc):
        if (not isinstance(e, Evidence) or e.authenticated is not True or
                not _number(e.sampled_at) or e.sampled_at < self._last_sample
                or not 0 <= self._now - e.sampled_at < MAX_AGE_S):
            return "missing or stale evidence"
        if (not _number(e.assigned_at) or not 0 <= e.assigned_at <= e.sampled_at
                or e.assigned_by not in COMMANDERS or e.conflict_free is not True
                or e.hold_clear is not True or e.verified_mic is not True):
            return "assignment, queue, isolation or source denied"
        k, b, entry = e.kernel, e.booking, e.entry
        if not isinstance(k, AuthorityState) or not isinstance(b, BookingSnapshot) or not isinstance(entry, Entry):
            return "unknown authority or booking"
        a, mode = k.authorities, k.decision
        if (not isinstance(mode, ModeDecision) or not isinstance(a, Authorities)
                or mode.mode is not OperatingMode.PUBLIC_STAGE or mode.view != "stage"
                or not isinstance(k.policy, AuthorityPolicy) or not isinstance(k.schedule, ShowSchedule)
                or k.weakening != [] or not (
                    (mode.reason == "nightly_live_window" and k.policy.nightly_live_stage is True
                     and mode.authorization == f"owner_standing_authorization ({OWNER_DECISION_REF})")
                    or (mode.reason == "operator_stage" and mode.authorization == "operator"))
                or not mode.window or not mode.window[0] <= utc < mode.window[1]
                or not SHOW.is_live(utc) or not k.schedule.is_live(utc)
                or any(x is not True for x in (a.broadcast_output, a.room_audio, a.room_video, a.face_tracking))
                or (a.asr is True and authorities_for(mode.mode, k.policy).asr is not True)):
            return "outside public authority"
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", b.booking_id)
                or type(b.revision) is not int or type(b.stage_seconds) is not int
                or not 60 <= b.stage_seconds <= self._max_set_s
                or entry.source not in ("booking", "walkup") or entry.state != "checked_in"
                or entry.ref != b.booking_id or entry.allotted_s != b.stage_seconds
                or any(x is not True for x in (b.checked_in, b.live_consent, b.tracking_consent, b.capture_verified))):
            return "check-in, consent or assignment denied"
        if (any(type(x) is not int or x < 0 for x in (e.setup_s, e.turnover_s))
                or e.setup_s + b.stage_seconds + e.turnover_s > (b.slot_end_utc - b.slot_start_utc).total_seconds()):
            return "insufficient or unknown reserved capacity"
        key = (b.booking_id, b.slot_start_utc, b.slot_end_utc, b.stage_seconds, entry.source,
               e.setup_s, e.turnover_s)
        if self._bound is not None and key != self._bound:
            return "assignment changed"
        assignment = (e.assigned_by, e.assigned_at)
        if self._assignment != assignment:
            self._offer = None
            if self._hub.director.cur is not None:
                return "assignment replaced"
            self._ready_since = self._listening_since = None
            self._assignment = assignment
        if e.permission_end_utc is not None and (not isinstance(e.permission_end_utc, datetime)
                                                 or e.permission_end_utc.utcoffset() != timedelta(0)):
            return "invalid permission deadline"
        if b.issued_at_utc > self.epoch + timedelta(seconds=e.sampled_at):
            return "snapshot issued after evidence was sampled"
        prior = self._snapshot
        if prior is not None:
            if b.revision == prior.revision and b != prior:
                return "conflicting revision"
            renewing = b.expires_at_utc > prior.expires_at_utc
            if (b.issued_at_utc < prior.issued_at_utc
                    or (renewing and b.issued_at_utc == prior.issued_at_utc)):
                return "stale issuance"
        if self._hub.director.cur is None:
            if self._journal.through is not None and b.slot_start_utc < self._journal.through:
                return "slot consumed"
        # Reuse the original booking/revision/expiry gate, never its media or clock outputs.
        result = self._booking.refresh(b, utc)
        if result.mode != Mode.ARMED:
            return result.reason
        if utc < b.slot_start_utc:
            return "slot not started"
        self._last_sample = e.sampled_at
        self._snapshot = b
        self._bound = key
        self._authority = Authority(mode.mode.value, a.room_audio, e.verified_mic)
        return ""

    def _consume(self, event):
        """Burn trusted sequence numbers even for premature or refused attempts."""
        if (not isinstance(event, Event) or event.authenticated is not True
                or type(event.seq) is not int or event.seq <= self._journal.last_seq
                or event.origin not in (*COMMANDERS, "local_phrase")):
            return None
        self._journal.last_seq = event.seq
        if (type(event.revision) is not int or not _number(event.issued_at)
                or not 0 <= self._now - event.issued_at <= MAX_AGE_S):
            return None
        return event

    def _cutoff(self, e, utc):
        """Non-renewable fences only. Snapshot freshness is checked separately on every step."""
        end = min(e.booking.slot_end_utc - timedelta(seconds=e.turnover_s),
                  e.kernel.decision.window[1], e.kernel.schedule.current_window(utc)[1],
                  SHOW.current_window(utc)[1])
        if e.permission_end_utc is not None:
            end = min(end, e.permission_end_utc)
        cutoff = (end - self.epoch).total_seconds()
        return min(cutoff, self._hard_stop) if self._hard_stop is not None else cutoff

    def _start(self, e, event, deadline):
        if event is None or event.issued_at < self._ready_since:
            return False
        if event.origin == "local_phrase" and event.kind == "introduction":
            if (self._listening_since is None or event.issued_at < self._listening_since
                    or self._attempts >= MAX_ATTEMPTS):
                return False
            self._attempts += 1
            if event.confident is not True or event.alias_match is not True:
                return False
        elif event.kind != "manual" or event.origin not in COMMANDERS:
            return False
        # Never park the director in AUTHORIZED. Its ordinary stage_entered
        # behavior must not start a set. Dispatch the operator's prior assignment
        # only after the confirmed event, with occupancy already established.
        b = e.booking
        if not self._command("authorize", e.assigned_by, minutes=b.stage_seconds / 60, ref=b.booking_id):
            return False
        # authorize validates the booked 1–60 minutes. Narrow the private
        # authorized set BEFORE start emits any timer, even for sub-minute remnants.
        c = self._hub.director.cur
        c.minutes = (deadline - self._now) / 60
        self._journal.through = b.slot_end_utc
        self._journal.must_clear = True
        if not self._command("start", e.assigned_by):
            self._command("cancel", e.assigned_by)
            return False
        c.expires_at = deadline  # avoid roundoff in the seconds → minutes → seconds conversion
        self.recorder.add("go")
        return True

    def _extend(self, e, event):
        c = self._hub.director.cur
        if (e.successor_waiting is not False or event.origin not in COMMANDERS
                or type(event.extra_s) is not int or not 30 <= event.extra_s <= 1800
                or event.issued_at < c.started_at):
            return False
        start = max(c.expires_at, self._now)
        end = start + event.extra_s
        r = e.extension
        if (end > self._hard_stop or not isinstance(r, ExtensionReservation) or r.confirmed is not True
                or r.ref != e.booking.booking_id or type(r.revision) is not int or r.revision != e.booking.revision
                or type(r.request_seq) is not int or r.request_seq != event.seq
                or r.start_utc != self.epoch + timedelta(seconds=start)
                or r.end_utc != self.epoch + timedelta(seconds=end)):
            return False
        if not self._command("extend", event.origin, minutes=event.extra_s / 60):
            return False
        c.expires_at = end
        c.last_remaining = None
        return True

    def _clock(self, t):
        j = self._journal
        if not self._enabled or not isinstance(j, Journal) or j.clock_fault:
            return Decision("disabled", "offline opt-in and trusted clock required")
        if (not _number(t) or not _number(j.last_tick) or t < max(self._now, j.last_tick)
                or j.epoch_utc != self.epoch):
            j.clock_fault = True
            return self._end("clock fault")
        self._now = j.last_tick = t
        return None

    def _lapse(self, *, polling):
        """Check the old inputs before any replacement can hide a missing interval."""
        if self._snapshot is None:
            return ""
        if self._now >= (self._snapshot.expires_at_utc - self.epoch).total_seconds():
            return "authorization lease expired"
        captured = self._hub.gate.policy.last_usable_t
        if captured is None:
            return "missing floor evidence"
        deadline = min(captured, self._last_sample) + MAX_AGE_S
        # At the exact sampling boundary a distinct fresh step may arrive first.
        # A clock tick with no replacement expires then. Lease expiry always wins.
        if self._now > deadline or (polling and self._now == deadline):
            return "floor or authority evidence expired"
        return ""

    def watchdog(self, t: float, *, kill=False) -> Decision | None:
        """Synthetic timer input only. None means no decision, never permission.

        This never ingests an observation, refreshes authority or issues a grant.
        A real independent cutoff remains unimplemented.
        """
        fault = self._clock(t)
        if fault is not None:
            return fault
        if kill is not False:
            return self._end("operator kill")
        problem = self._lapse(polling=True)
        if problem:
            return self._end(problem)
        if self._hard_stop is not None and t >= self._hard_stop:
            return self._end("reservation or authority limit")
        d = self._hub.director
        c = d.cur
        if c is not None:
            if t >= c.expires_at + GRACE_S:
                return self._end("grace exhausted")
            if self._indicator == "go" and t >= c.started_at + GO_S:
                self._indicate("clear")
            if t >= c.expires_at and d.phase != GRACE:
                d.step(t)  # drop fake illumination, never enter enforcement
        return None

    def step(self, t: float, evidence: Evidence | None, observation: Observation | None,
             event: Event | None = None, *, kill=False) -> Decision:
        """Single-threaded replay. No callbacks from audio, tracking, ASR or transport."""
        fault = self._clock(t)
        if fault is not None:
            return fault
        event = self._consume(event)
        if kill is not False:
            return self._end("operator kill")
        try:
            utc = self.epoch + timedelta(seconds=t)
            problem = self._lapse(polling=False) or self._check(evidence, utc)
            if problem:
                handoff = (problem == "slot_has_ended" and self._hub.director.cur is not None
                           and evidence.successor_waiting is True)
                return self._end(problem, waiting=handoff)
            return self._advance(evidence, utc, observation, event)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
            return self._end("invalid evidence")

    def _advance(self, e, utc, obs, event):
        now, hub, b = self._now, self._hub, e.booking
        d, policy = hub.director, hub.gate.policy
        if event and (event.ref != b.booking_id or event.revision != b.revision):
            event = None
        if event and event.origin in COMMANDERS and event.kind in ("stop", "cancel"):
            self._journal.through = b.slot_end_utc
            return self._end(event.kind)

        cutoff = self._cutoff(e, utc)
        if now >= cutoff:
            return self._end("reservation or authority limit", waiting=d.cur is not None and e.successor_waiting)

        # Check for a missing interval BEFORE a new observation could mask it.
        if d.cur and not hub.mic(now).eligible:
            return self._end("occupancy expired")
        if (not isinstance(obs, FloorFrame) or obs.source_id != self._source_id
                or obs.view_id != self._floor.view_id or obs.in_transition is not False
                or type(obs.frame_id) is not int or obs.frame_id < 0
                or not _number(obs.t) or obs.t < 0 or not 0 <= now - obs.t < MAX_AGE_S
                or len(obs.persons) > 1):
            return self._end("missing, moving or ambiguous floor evidence")
        last = self._journal.last_frame
        if last and (last[:2] != (obs.source_id, obs.view_id) or obs.frame_id <= last[2] or obs.t <= last[3]):
            return self._end("replayed or mismatched floor frame")
        # Burn the identity even if the payload fails. Only the occupancy
        # policy records the last usable capture, never this replay fence.
        self._journal.last_frame = (obs.source_id, obs.view_id, obs.frame_id, obs.t)
        for p in obs.persons:
            if (not all(_number(x) and 0 <= x <= 1 for x in (p.x, p.y, p.w, p.h, p.confidence))
                    or p.w <= 0 or p.h <= 0 or p.x + p.w > 1 or p.y + p.h > 1
                    or p.confidence < policy.config.min_confidence):
                return self._end("invalid body evidence")
        running = d.cur is not None
        occupied = policy.state == OCCUPIED
        hub.gate.observe(obs)
        if policy.state == VACANT:
            if occupied or self._journal.must_clear:
                self._journal.cleared_at = now
                self._journal.must_clear = False
            if running:
                return self._end("confirmed exit")
        on_floor = policy.classify(obs) == INSIDE and hub.mic(now).eligible
        self._hard_stop = cutoff  # preserve a narrowed fence even during preparation
        if not running:
            preview = self._prepare(e, event, utc, on_floor, cutoff)
            if preview is not None:
                return preview
            self._hard_stop = min(cutoff, now + self._max_set_s)
        return self._progress(e, event, utc, on_floor, started=not running)

    def _prepare(self, e, event, utc, on_floor, cutoff):
        """Return a preview or, only on confirmed start, hand off to the single Director clock."""
        b, now = e.booking, self._now
        cleared = self._journal.cleared_at
        if (not on_floor or self._journal.must_clear
                or (cleared is not None and e.assigned_at <= cleared)
                or utc < b.slot_start_utc + timedelta(seconds=e.setup_s)):
            self._offer = self._ready_since = self._listening_since = None
            return Decision("eligible", "awaiting setup, clear floor, fresh assignment or entry")
        if self._ready_since is None:
            self._ready_since = now
        if e.local_listening is not True or e.kernel.authorities.asr is not True:
            self._listening_since = None
        elif self._listening_since is None:
            self._listening_since = now

        deadline = min(now + b.stage_seconds, cutoff)
        remaining = deadline - now
        if remaining < GO_S:
            return self._end("insufficient time for GO")
        shortened = deadline < now + b.stage_seconds
        # Show the exact shortened end first. A trigger on that tick is
        # consumed, never queued. A changed deadline or revision needs a new preview.
        if shortened:
            offer = (b.revision, deadline)
            if not self._offer or self._offer[0] != offer:
                self._offer = (offer, now)
            if event and event.issued_at <= self._offer[1]:
                event = None
        else:
            self._offer = None
        if self._start(e, event, deadline):
            return None
        return Decision("ready", "shortened set" if shortened else "awaiting confirmed start",
                        cue="shortened" if shortened else "clear", shortened=shortened,
                        remaining_s=remaining, slot_left_s=(b.slot_end_utc - utc).total_seconds(),
                        end_utc=self.epoch + timedelta(seconds=deadline))

    def _progress(self, e, event, utc, on_floor, *, started):
        now, hub = self._now, self._hub
        d, c = hub.director, hub.director.cur
        c.expires_at = min(c.expires_at, self._hard_stop)
        # Never run the director's enforcement path. No alarm or preset commands.
        if now >= c.expires_at + GRACE_S:
            return self._end("grace exhausted", waiting=e.successor_waiting)
        reason = "confirmed start" if started else "running"
        if event and event.kind == "extend" and on_floor:
            # At exact expiry a reserved increment can still continue the set
            # without a spurious illumination off/on pair. In grace, extend from now.
            if now > c.expires_at and d.phase != GRACE:
                hub.tick(now)
            reason = "extended" if self._extend(e, event) else "extension refused"
        hub.tick(now)

        remaining = max(0., c.expires_at - now)
        wrapping = d.phase == GRACE
        if not on_floor:
            self._indicate("clear")
            cue = "clear"
        elif wrapping:
            self._indicate("wrap", min(self._hard_stop, c.expires_at + GRACE_S))
            cue = "wrap"
        else:
            if started:
                self._indicate("go", now + GO_S)
            elif now >= c.started_at + GO_S:
                self._indicate("clear")
            cue = "wrap_soon" if remaining <= WRAP_WARNING_S else "timer"
        return Decision("wrap" if wrapping else "active", reason, mic=on_floor,
                        captions=on_floor and e.kernel.authorities.asr is True,
                        elapsed_s=now - c.started_at, cue=cue, started=started, remaining_s=remaining,
                        slot_left_s=(e.booking.slot_end_utc - utc).total_seconds(),
                        shortened=c.expires_at < c.started_at + e.booking.stage_seconds,
                        end_utc=self.epoch + timedelta(seconds=c.expires_at),
                        illumination_on=d.light_on, indicator=self._indicator)
