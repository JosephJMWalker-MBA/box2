"""The audio-master clock candidate, simulated with a virtual clock (offline; proves nothing about the Jetson).

The simulation is a render loop at 10 frames/s and a mixer writing 50 ms chunks on its own wall schedule, both on
one virtual clock. It measures what the hotfix's counters measure: video and audio media written, repeats,
resets, and the writer offset (audio written minus video written). It does not model FFmpeg's input
scheduler, which is where the Jetson's rate loss is suspected to arise; the offline bench covers that.
"""
from __future__ import annotations

import random
import unittest

from tools.p1_candidate.av_clock import AudioMasterClock, mixer_step

CHUNK = 0.05
FPS = 10.0


class World:
    """A virtual clock, a mixer and a render loop. Hotfix behaviour: ref_s None and the 0.25 s resync."""

    def __init__(self, render_s=0.03, audio_master=True, mixer_bound=1.0, audio_start_s=0.0):
        self.t = 0.0
        self.render_s = render_s
        self.audio_master = audio_master
        self.mixer_bound = mixer_bound
        self.clock = AudioMasterClock(1.0 / FPS, clock=lambda: self.t)
        self.samples = 0                 # audio frames written (48 kHz)
        self.next_tick = audio_start_s   # the mixer's first chunk is due here
        self.resyncs = 0
        self.mixer_paused_until = -1.0   # the mixer thread is stalled until then
        self.offsets = []

    def ref_s(self):
        return self.samples / 48000.0 if self.audio_master else None

    def run_mixer_until(self, t_end):
        """The mixer thread up to t_end: it acts when a chunk is due and it is not stalled; writes are instant,
        so after a stall it handles every overdue chunk at the moment the stall ends (catch-up or resync)."""
        while True:
            now = max(self.next_tick, self.mixer_paused_until)
            if now > t_end:
                return
            action, self.next_tick = mixer_step(now, self.next_tick, CHUNK, self.mixer_bound)
            if action == "resync":
                self.resyncs += 1
            self.samples += int(CHUNK * 48000)

    def run(self, seconds, events=()):
        """events: (t, kind, duration): 'pause' stalls the mixer, 'render' makes one pass slow."""
        events = sorted(events)
        end = self.t + seconds
        while self.t < end:
            cost = self.render_s
            while events and events[0][0] <= self.t:
                _, kind, dur = events.pop(0)
                if kind == "pause":
                    self.mixer_paused_until = self.t + dur
                elif kind == "render":
                    cost = dur
            self.t += cost
            self.run_mixer_until(self.t)
            self.clock.after_frame(cost, ref_s=self.ref_s())
            self.offsets.append((self.t, self.samples / 48000.0 - self.clock.video_s()))
            wait = self.clock.sleep_s()
            if wait > 0:
                self.t += wait
                self.run_mixer_until(self.t)
        return self

    def offset_ms(self):
        return 1000.0 * self.offsets[-1][1]


class AudioMasterClockTests(unittest.TestCase):
    def test_steady_state_keeps_pace_and_offset(self):
        w = World().run(60)
        self.assertLess(abs(w.offset_ms()), 120)
        self.assertAlmostEqual(w.clock.video_s(), w.t, delta=0.25)
        self.assertEqual(w.clock.resets, 0)
        self.assertGreater(w.clock.audio_paced, 500)
        self.assertEqual(w.clock.wall_fallbacks, 0)

    def test_slow_render_is_filled_with_repeats_not_lost(self):
        w = World(render_s=0.18).run(60)          # 5.5 passes/s on a 10 frame/s output
        self.assertAlmostEqual(w.clock.video_s(), w.t, delta=0.3)
        self.assertGreater(w.clock.repeated, 200)
        self.assertLess(abs(w.offset_ms()), 150)

    def test_hotfix_leaves_a_fixed_offset_after_a_mixer_stall_the_candidate_does_not(self):
        # 600 ms mixer stall at 10 s. Hotfix: the mixer drops it (bound 0.25 s), the video clock does not.
        hotfix = World(audio_master=False, mixer_bound=0.25).run(40, [(10.0, "pause", 0.6)])
        cand = World(audio_master=True, mixer_bound=1.0).run(40, [(10.0, "pause", 0.6)])
        self.assertEqual(hotfix.resyncs, 1)
        self.assertLess(hotfix.offset_ms(), -500)                   # audio stays ~600 ms behind the video
        self.assertEqual(cand.resyncs, 0)                            # caught up, not dropped
        self.assertLess(abs(cand.offset_ms()), 120)

    def test_a_stall_beyond_the_bound_is_dropped_and_the_video_follows_the_audio(self):
        cand = World(audio_master=True, mixer_bound=1.0).run(40, [(10.0, "pause", 1.5)])
        self.assertEqual(cand.resyncs, 1)
        self.assertLess(abs(cand.offset_ms()), 120)                  # the video waited for the audio
        hotfix = World(audio_master=False, mixer_bound=0.25).run(40, [(10.0, "pause", 1.5)])
        self.assertLess(hotfix.offset_ms(), -1300)

    def test_a_late_audio_start_is_absorbed(self):
        # The mixer starts 700 ms after the video (a start-up stall before monitoring).
        cand = World(audio_master=True, audio_start_s=0.7).run(30)
        self.assertLess(abs(cand.offset_ms()), 120)

    def test_dead_audio_falls_back_to_the_wall_clock_and_never_freezes(self):
        w = World(audio_master=True).run(10)
        w.mixer_paused_until = w.t + 30.0                            # the audio stops for 30 s
        rendered = w.clock.rendered
        w.run(20)
        self.assertGreater(w.clock.wall_fallbacks, 150)
        self.assertGreater(w.clock.rendered - rendered, 100)         # pictures kept coming
        self.assertAlmostEqual(w.clock.video_s(), w.t, delta=1.5)

    def test_video_far_ahead_waits_at_most_the_bound(self):
        c = AudioMasterClock(0.1, clock=lambda: 100.0)
        for _ in range(40):                                          # 4 s of video written, audio at 0.5 s
            c.rendered += 1
        c.rendered -= 1
        c.after_frame(0.01, ref_s=0.5)
        self.assertEqual(c.lead_capped, 1)
        self.assertAlmostEqual(c.sleep_s(), 1.0)

    def test_repeats_are_bounded_per_pass(self):
        c = AudioMasterClock(0.1, clock=lambda: 0.0)
        self.assertEqual(c.after_frame(0.01, ref_s=3.0), 4)          # 2.9 s behind: at most 4 at a time
        self.assertEqual(c.repeated, 4)

    def test_counter_reset_is_not_followed_until_it_advances(self):
        t = [0.0]
        c = AudioMasterClock(0.1, clock=lambda: t[0])
        c.after_frame(0.0, ref_s=5.0)
        t[0] = 0.1
        c.after_frame(0.0, ref_s=0.0)                                # new encoder run: counter back to 0
        self.assertEqual(c.wall_fallbacks, 1)
        t[0] = 0.2
        c.after_frame(0.0, ref_s=0.05)
        self.assertEqual(c.audio_paced, 2)

    def test_without_a_reference_it_is_the_hotfix_schedule(self):
        # The wall-clock path must equal hotfix 5e74895's FrameClock.after_frame (copied below, unchanged).
        def hotfix_after_frame(st, now, interval=0.1, max_catchup_s=1.0, max_repeats=4):
            if st["next_due"] is None:
                st["next_due"] = now
            st["next_due"] += interval
            behind = now - st["next_due"]
            if behind > max_catchup_s:
                st["resets"] += 1
                st["next_due"] = now
                return 0
            if behind < interval:
                return 0
            repeats = min(max_repeats, int(behind // interval))
            st["next_due"] += repeats * interval
            return repeats

        rng = random.Random(7)
        t = [0.0]
        c = AudioMasterClock(0.1, clock=lambda: t[0])
        ref = {"next_due": None, "resets": 0}
        for _ in range(5000):
            t[0] += rng.choice((0.02, 0.05, 0.1, 0.15, 0.35, 0.9, 1.6)) * rng.random() * 2
            self.assertEqual(c.after_frame(0.0), hotfix_after_frame(ref, t[0]))
            self.assertAlmostEqual(c.next_due, ref["next_due"])
        self.assertEqual(c.resets, ref["resets"])
        self.assertGreater(c.resets, 0)
        self.assertEqual((c.audio_paced, c.wall_fallbacks), (0, 0))


class MixerStepTests(unittest.TestCase):
    def test_wait_write_catch_up_and_resync(self):
        self.assertEqual(mixer_step(0.99, 1.0, 0.05), ("wait", 1.0))
        self.assertEqual(mixer_step(1.0, 1.0, 0.05), ("write", 1.05))
        self.assertEqual(mixer_step(1.9, 1.0, 0.05), ("write", 1.05))        # 0.85 s late: caught up
        action, nt = mixer_step(2.2, 1.0, 0.05)
        self.assertEqual((action, round(nt, 2)), ("resync", 2.25))          # 1.15 s late: dropped
        self.assertEqual(mixer_step(1.4, 1.0, 0.05, max_catchup_s=0.25)[0], "resync")  # the hotfix bound


if __name__ == "__main__":
    unittest.main()
