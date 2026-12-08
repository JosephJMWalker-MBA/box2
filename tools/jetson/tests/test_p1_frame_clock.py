"""P1 broadcast reliability: the render loop keeps the encoder on the wall clock.

Production reported 29.54 of 30 fps on Dec 6 (the broadcast losing about 54 s per hour) and choppy audio
and Twitch buffering during the Dec 7 set. The render loop slept ``interval - elapsed`` after each frame, so
every slow frame was lost for good; the real-time audio mixer then backed up behind the video until the
stage-microphone queue overflowed. These tests pin the replacement: an absolute frame schedule that repeats
the last picture after a slow frame (bounded) and restarts after a long stall, plus the delivery counters
that make the problem visible in ``status.json``.
"""
import importlib.util
import os
import random
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
STREAM = REPO / "tools" / "jetson" / "box2_stream.py"


def load_stream_module(home):
    os.environ["BOX2_HOME"] = str(home)
    try:
        spec = importlib.util.spec_from_file_location(f"box2_stream_p1_{int(time.monotonic() * 1e6)}", STREAM)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        os.environ.pop("BOX2_HOME", None)


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def simulate(clock_factory, render_costs, interval):
    """Run a render loop on a fake clock. Returns (wall seconds, frames handed to the encoder)."""
    clock = FakeClock()
    fc = clock_factory(clock)
    start = clock.t
    written = 0
    for cost in render_costs:
        loop_start = clock.t
        clock.t += cost
        written += 1 + fc.after_frame(clock.t - loop_start)
        clock.t += fc.sleep_s()
    return clock.t - start, written


def simulate_old(render_costs, interval, oversleep=0.0):
    """The deployed loop: sleep(interval - elapsed) after each frame."""
    t, written = 0.0, 0
    for cost in render_costs:
        t += cost
        written += 1
        need = interval - cost
        if need > 0.002:
            t += need + oversleep
    return t, written


class FrameClockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Path(tempfile.mkdtemp(prefix="box2-p1fc-"))
        cls.bs = load_stream_module(cls.home)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, True)

    def make(self, interval, **kw):
        return lambda clock: self.bs.FrameClock(interval, clock=clock, **kw)

    def test_on_time_frames_are_never_repeated(self):
        interval = 0.1
        wall, written = simulate(self.make(interval), [0.03] * 1000, interval)
        self.assertAlmostEqual(wall, 100.0, delta=interval)
        self.assertEqual(written, 1000)

    def test_slow_frames_are_made_up_and_the_old_loop_falls_behind(self):
        # Every tenth frame takes 2.5 slots (a heavy detection or overlay frame); the rest 0.4 of a slot.
        interval = 1.0 / 15
        costs = [interval * (2.5 if i % 10 == 9 else 0.4) for i in range(3000)]
        wall, written = simulate(self.make(interval), costs, interval)
        media = written * interval
        self.assertLess(abs(wall - media), 2 * interval, (wall, media))  # on the wall clock
        old_wall, old_written = simulate_old(costs, interval)
        old_speed = old_written * interval / old_wall
        self.assertLess(old_speed, 0.9)  # the deployed loop: 13% behind real time under the same load

    def test_the_deployed_loop_loses_time_even_without_slow_frames(self):
        # A 1 ms oversleep per frame at 15 fps is 1.5% slow: the 29.54-of-30 fps seen in production.
        interval = 1.0 / 15
        t, n = simulate_old([0.02] * 900, interval, oversleep=0.001)
        self.assertAlmostEqual(n * interval / t, 0.985, delta=0.002)

    def test_random_overruns_stay_on_the_wall_clock(self):
        rng = random.Random(7)
        interval = 0.1
        costs = [rng.choice((0.02, 0.05, 0.09, 0.14, 0.31)) for _ in range(5000)]
        wall, written = simulate(self.make(interval), costs, interval)
        self.assertLess(abs(wall - written * interval), 2 * interval)

    def test_a_long_stall_restarts_the_schedule_instead_of_a_burst(self):
        clock = FakeClock()
        fc = self.bs.FrameClock(0.1, clock=clock)
        fc.after_frame(0.01)
        clock.t += 3.0  # the whole process stalled; the audio mixer skipped this time too
        self.assertEqual(fc.after_frame(3.0), 0)
        self.assertEqual(fc.resets, 1)
        clock.t += fc.sleep_s()
        self.assertEqual(fc.after_frame(0.01), 0)

    def test_repeats_are_bounded_per_frame(self):
        clock = FakeClock()
        fc = self.bs.FrameClock(0.1, clock=clock, max_repeats=4)
        fc.after_frame(0.0)
        clock.t += 0.95  # one frame took 9.5 slots, under the 1 s catch-up limit
        self.assertEqual(fc.after_frame(0.95), 4)  # at most 4 repeats at once
        self.assertEqual(fc.after_frame(0.0), 2)  # the rest follows with the next frame
        self.assertEqual(fc.after_frame(0.0), 0)  # back on schedule
        snap = fc.snapshot()
        self.assertEqual((snap["rendered"], snap["repeated"], snap["overruns"], snap["resets"]), (4, 6, 1, 0))
        self.assertGreater(fc.sleep_s(), 0.0)

    def test_watchdog_names_the_stalled_side(self):
        # Dec 6: three "no new video for 20 s" restarts, and the journal could not say which side stopped.
        now = time.monotonic()
        detail = self.bs.DirectorStream.stall_detail
        blocked = detail(SimpleNamespace(write_blocked_since=now - 25.0, last_write_done=now - 25.0))
        self.assertIn("encoder input blocked 25 s", blocked)
        hung = detail(SimpleNamespace(write_blocked_since=None, last_write_done=now - 21.0))
        self.assertIn("renderer wrote no frame for 21 s", hung)

    def test_speed_window_from_progress_lines(self):
        obj = SimpleNamespace(stats={})
        note = self.bs.DirectorStream._note_speed
        for i in range(70):
            media = i * 0.985
            note(obj, f"00:{int(media // 60):02d}:{media % 60:09.6f}", now_mono=500.0 + i)
        self.assertAlmostEqual(obj.stats["speed_60s"], 0.985, delta=0.001)


class MixerCounterTests(unittest.TestCase):
    """The mixer counts what a listener hears as choppy audio."""

    def test_overflowing_microphone_queue_is_counted(self):
        home = Path(tempfile.mkdtemp(prefix="box2-p1mx-"))
        self.addCleanup(shutil.rmtree, home, True)
        bs = load_stream_module(home)
        chunk = b"\x01\x00" * (bs.BroadcastAudioMixer.CHUNK_FRAMES * 2)

        class FakeProc:
            def __init__(self):
                self.left = 12
                self.stdout = self

            def read(self, n):
                if self.left <= 0:
                    mixer._stop_event.set()
                    return b""
                self.left -= 1
                return chunk

            def poll(self):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

            def wait(self, timeout=None):
                return 0

        with mock.patch.object(bs.subprocess, "Popen", side_effect=OSError("blocked")):
            mixer = bs.BroadcastAudioMixer(cfg={"radio_control_enabled": False, "stage_mic_enabled": False,
                                                "music_dir": str(home / "m"), "ads_dir": str(home / "a"),
                                                "stage_beds_dir": str(home / "b")},
                                           authority_getter=lambda: SimpleNamespace(room_audio=True, asr=False),
                                           ip=None, cam0_url_getter=lambda: str(home / "mic.flv"))
        try:
            mixer.stage_mic_enabled = True
            self.assertEqual(mixer.audio_policy.authorized_nvr_channel, 0)
            with mock.patch.object(bs, "verify_audio_provenance",
                                   return_value=SimpleNamespace(authorized=True, status_code="AUTHORIZED",
                                                                source_id="t", reason="t")), \
                    mock.patch.object(bs.subprocess, "Popen", return_value=FakeProc()), \
                    mock.patch.object(bs.time, "sleep"):
                mixer._stop_event.clear()
                mixer._mic_reader_worker()
            # 12 chunks into a 5-chunk queue that nobody drains: 7 discarded, and counted.
            self.assertEqual(mixer.audio_health["mic_chunks_dropped"], 7)
        finally:
            mixer.stop()


class BenchToolTests(unittest.TestCase):
    """The offline bench runs the real stream: slow frames no longer slow the broadcast down."""

    def test_real_stream_keeps_real_time_with_slow_frames(self):
        import json
        import subprocess
        import sys
        bench = REPO / "tools" / "m0" / "p1_av_bench.py"
        res = subprocess.run([sys.executable, str(bench), "--checkout", str(REPO), "--seconds", "28", "--warmup", "8",
                              "--heavy-every", "5", "--heavy-ms", "250", "--label", "ci"],
                             capture_output=True, text=True, timeout=600)
        self.assertEqual(res.returncode, 0, res.stdout[-1500:] + res.stderr[-1500:])
        report = json.loads(res.stdout[res.stdout.index("{"):])
        # Every fifth frame overruns its 100 ms slot by ~200 ms. The deployed loop ran at ~0.7 of real time
        # under this load; the frame clock repeats pictures and stays on time.
        self.assertGreater(report["speed"], 0.97, report)
        self.assertGreater(report["frame_clock"].get("repeated", 0), 0, report)
        self.assertEqual(report["frame_clock"].get("resets", 0), 0, report)
        # The P1 failure: the backed-up mixer let the microphone queue overflow and threw speech away (the
        # deployed loop: 181-377 chunks discarded, 11-31 gaps in the output). None may be discarded here.
        self.assertEqual(report["mic_chunks_dropped"], 0, report)
        # The bench's synthetic microphone is a Python thread; on a shared 2-CPU runner it was once late by
        # one 50 ms chunk (GitHub Actions run 48153948574: one underrun, one 40 ms gap in 28 s, nothing
        # discarded). Allow that single chunk of scheduling jitter, never a second gap or a longer one.
        self.assertLessEqual(report["output"]["gap_runs"], 1, report)
        self.assertLessEqual(report["output"]["gap_windows_10ms"], 6, report)


if __name__ == "__main__":
    unittest.main()
