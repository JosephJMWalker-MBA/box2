"""P1 revision candidate (offline only): the audio written to the encoder is the broadcast's master clock.

Status: a candidate, developed and tested offline. It is not deployed, not integrated into
``tools/jetson/box2_stream.py`` and not proven to be the fix for the Jetson's 5 passes per second. On a
development machine an audio stall reproduces that rate under FFmpeg 7 and later, and this design removes it
there; the Jetson's own records have not yet shown such a stall (Dec 11: no resync or write stall during the
monitored interval; the counters before monitoring are not known).

Two parts, each a drop-in for code in hotfix ``5e74895``:

* ``AudioMasterClock`` replaces ``FrameClock`` (same counters, same ``after_frame``/``sleep_s``/``snapshot``,
  plus an optional ``ref_s``). The hotfix schedules video on the wall clock and lets the mixer schedule audio
  on its own; when the mixer drops time, the two drift apart and stay apart. Here, while the audio written
  keeps advancing, the next video deadline is where that audio will meet the video already written: video
  behind the audio repeats its last picture, video ahead of it waits. If the audio stops advancing for
  ``max_catchup_s`` (the encoder is not taking it, or the mixer stopped), it falls back to the hotfix's
  wall-clock schedule, so a dead audio path can never freeze the picture.
* ``mixer_step`` replaces the mixer's pacing test. The hotfix drops the missed audio time after any stall
  over 0.25 s while the video clock catches up stalls under 1 s, so a 0.25-1 s stall leaves sound and picture
  apart. Here both use one bound: a stall up to ``max_catchup_s`` is caught up (the missed chunks are written
  at once), a longer one is dropped and counted, as before.

Integration (for a later, approved step; one file): in the render loop pass
``ref_s=audio_health["samples_written"] / 48000.0`` to ``after_frame``, and in ``_mixer_loop`` use
``mixer_step`` for the ``next_tick`` test. Nothing else changes: the same encoder command, the same counters.
"""
from __future__ import annotations

import time
from typing import Callable, Dict, Optional, Tuple

DEFAULT_MAX_CATCHUP_S = 1.0


class AudioMasterClock:
    """Frame schedule that follows the audio already written to the encoder, with a wall-clock fallback."""

    def __init__(self, interval: float, max_catchup_s: float = DEFAULT_MAX_CATCHUP_S, max_repeats: int = 4,
                 max_lead_s: Optional[float] = None, clock: Callable[[], float] = time.monotonic):
        if interval <= 0:
            raise ValueError("interval must be positive")
        self.interval = float(interval)
        self.max_catchup_s = float(max_catchup_s)
        self.max_repeats = int(max_repeats)
        # Video ahead of the audio by more than this waits only this long: a picture never freezes for longer
        # than the bound because the audio fell behind.
        self.max_lead_s = float(max_catchup_s if max_lead_s is None else max_lead_s)
        self.clock = clock
        self.next_due: Optional[float] = None
        self.rendered = 0
        self.repeated = 0
        self.resets = 0
        self.overruns = 0
        self.worst_render_ms = 0.0
        self.audio_paced = 0       # frames scheduled from the audio
        self.wall_fallbacks = 0    # frames scheduled from the wall clock because the audio had stopped
        self.lead_capped = 0       # frames whose wait was cut to max_lead_s
        self._ref_s: Optional[float] = None
        self._ref_at: Optional[float] = None

    # -- the media written so far
    def video_s(self) -> float:
        return (self.rendered + self.repeated) * self.interval

    def _audio_advancing(self, ref_s: float, now: float) -> bool:
        if self._ref_s is None or ref_s != self._ref_s:
            if self._ref_s is not None and ref_s < self._ref_s:
                # The audio counter went back: a new encoder run. Follow it only once it advances again.
                self._ref_s, self._ref_at = ref_s, now - self.max_catchup_s - 1.0
                return False
            self._ref_s, self._ref_at = ref_s, now
        return now - (self._ref_at if self._ref_at is not None else now) <= self.max_catchup_s

    def after_frame(self, render_s: float = 0.0, ref_s: Optional[float] = None) -> int:
        """Call after a rendered frame was written. Returns how many repeats of it to write now."""
        now = self.clock()
        self.rendered += 1
        if render_s > self.interval:
            self.overruns += 1
        self.worst_render_ms = max(self.worst_render_ms, render_s * 1000.0)

        if ref_s is not None and self._audio_advancing(float(ref_s), now):
            lead = self.video_s() - float(ref_s)          # > 0: the video is ahead of the audio written
            if lead > self.max_lead_s:
                self.lead_capped += 1
                lead = self.max_lead_s
            self.audio_paced += 1
            self.next_due = now + lead
            behind = -lead
            if behind < self.interval:
                return 0
            repeats = min(self.max_repeats, int(behind // self.interval))
            self.next_due += repeats * self.interval
            self.repeated += repeats
            return repeats

        if ref_s is not None:
            self.wall_fallbacks += 1
        # The hotfix's wall-clock schedule, unchanged.
        if self.next_due is None:
            self.next_due = now
        self.next_due += self.interval
        behind = now - self.next_due
        if behind > self.max_catchup_s:
            self.resets += 1
            self.next_due = now
            return 0
        if behind < self.interval:
            return 0
        repeats = min(self.max_repeats, int(behind // self.interval))
        self.next_due += repeats * self.interval
        self.repeated += repeats
        return repeats

    def sleep_s(self) -> float:
        """Seconds to wait before rendering the next frame (0 when it is already due)."""
        if self.next_due is None:
            return 0.0
        return max(0.0, self.next_due - self.clock())

    def snapshot(self) -> Dict[str, float]:
        return {"rendered": self.rendered, "repeated": self.repeated, "resets": self.resets,
                "overruns": self.overruns, "worst_render_ms": round(self.worst_render_ms, 1),
                "audio_paced": self.audio_paced, "wall_fallbacks": self.wall_fallbacks,
                "lead_capped": self.lead_capped}


def mixer_step(now: float, next_tick: float, chunk_s: float,
               max_catchup_s: float = DEFAULT_MAX_CATCHUP_S) -> Tuple[str, float]:
    """The mixer's pacing decision for one loop turn, with the same stall bound as the video clock.

    Returns ``(action, next_tick)``:
      * ``"wait"``: not due yet; sleep until ``next_tick`` (unchanged);
      * ``"write"``: write one chunk now; a stall up to ``max_catchup_s`` is caught up chunk by chunk;
      * ``"resync"``: the stall was longer: its audio time is dropped (count ``mixer_resyncs``), then write.
    """
    if now < next_tick:
        return "wait", next_tick
    next_tick += chunk_s
    if now - next_tick > max_catchup_s:
        return "resync", now + chunk_s
    return "write", next_tick
