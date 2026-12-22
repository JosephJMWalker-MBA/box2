"""Paired experiments on throwaway pinned worktrees. Never imported by the service."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from tools.integration import build
from tools.integration.tests import clock_probe


def patch(text, old, new):
    if text.count(old) != 1:
        raise ValueError(old)
    return text.replace(old, new)


def instrument(tree, variant):
    jetson = tree/"tools/jetson"
    shutil.copyfile(clock_probe.__file__, jetson/"clock_probe.py")
    stream = jetson/"box2_stream.py"
    bench = tree/"tools/m0/p1_av_bench.py"
    s = stream.read_text()
    # Only the diagnostic synthetic child imports this module.
    s += "\nimport clock_probe as cp\n"
    for old, extra in [
        ("self._mic_queue.append((now, gen, source_id, view, buf))", 'cp.mark("push", len(self._mic_queue))'),
        ('timing.add("mixer_tick_late", late)', 'cp.mark("late", late*1000)'),
        ('self.audio_health["mic_underruns"] += 1  # the microphone is live but its queue ran dry',
         'cp.mark("miss", len(self._mic_queue), late*1000)'),
        ('self.timing.add("scheduler_wake_late", late)', 'cp.mark("wake", late*1000)'),
        ('loop_start = time.monotonic()', 'render_start = cp.begin()'),
        ('t_render = time.monotonic()', 'cp.end("render", render_start)'),
        ('self._mic_queue.popleft()\n                return buf', None),
    ]:
        if extra is None:
            s = patch(s, old, 'cp.mark("age", (time.monotonic()-captured)*1000)\n                '+old)
        else:
            indent = s[:s.index(old)].split("\n")[-1]
            s = patch(s, old, old+"\n"+indent+extra)
    for statement, kind in [('self._poll_live_controls()', 'controls'),
                            ('mic_raw = self._take_mic_chunk(tick_t)', 'take_cost'),
                            ('os.write(self.write_fd, out_bytes)', 'audio'),
                            ('self.proc.stdin.write(payload)', 'video'),
                            ('self.proc.stdin.flush()', 'flush')]:
        count = 2 if kind == "video" else 1
        if s.count(statement) != count:
            raise ValueError(statement)
        lines = []
        for line in s.splitlines():
            if statement in line:
                pad = line[:line.index(statement)]
                lines.extend([pad+'started_probe = cp.begin()', line, pad+f'cp.end("{kind}", started_probe)'])
            else:
                lines.append(line)
        s = "\n".join(lines)+"\n"
    s = patch(s, 'mic_raw = self._take_mic_chunk(tick_t)',
              'mic_raw = self._take_mic_chunk(tick_t)\n                cp.mark("take", int(mic_raw is not None), len(self._mic_queue))')
    if "reps = frame_clock.after_frame(" not in s:
        s = patch(s, 'for _ in range(frame_clock.after_frame(t_written - loop_start, ref_s=ref_s)):',
                  'reps = frame_clock.after_frame(t_written - loop_start, ref_s=ref_s)\n                    for _ in range(reps):')
    s = patch(s, "self.stats['audio_health'] = health", """health['probe_serial'] = frame_clock.rendered
                cp.mark("frame", frame_clock.rendered, health['av_writer_offset_ms'], round(ref_s*1000),
                        round(video_s*1000), reps, round(frame_interval*1000), (t_render-loop_start)*1000,
                        (t_written-t_bytes)*1000, (time.monotonic()-t_written)*1000)
                self.stats['audio_health'] = health""")
    if variant in ("phase", "combined"):
        s = patch(s, 'next_tick = time.monotonic()', 'next_tick = time.monotonic() + self.CHUNK_SEC/2')
    if variant == "repeat":
        s = patch(s, 'behind = -lead', 'behind = -lead + self.interval/2')
    if variant in ("ticks", "combined"):
        s = patch(s, "behind = -lead", "behind = (round(-lead*48000)+round(self.interval*24000))/48000")
        # Only the audio-paced branch. Preserve the original wall fallback.
        old = "repeats = min(self.max_repeats, int(behind // self.interval))"
        s = patch(s, old+"\n            self.next_due",
                  "repeats = min(self.max_repeats, round(behind*48000) // round(self.interval*48000))"
                  "\n            self.next_due")
    stream.write_text(s)
    b = patch(bench.read_text(), 'import box2_stream as b2s', 'import box2_stream as b2s\n    import clock_probe as cp')
    b = patch(b, "chunk_t = next_t", 'chunk_t = next_t\n            cp.mark("producer_late", (now-next_t)*1000)')
    b = patch(b, 'time.sleep(args.warmup)', 'time.sleep(args.warmup)\n        cp.mark("boundary")')
    b = patch(b, 'off = (stream.stats.get("audio_health") or {}).get("av_writer_offset_ms")',
              '''snapshot = stream.stats.get("audio_health") or {}
            off = snapshot.get("av_writer_offset_ms")
            if off is not None:
                cp.mark("sample", snapshot["probe_serial"], off)''')
    b = patch(b, 'report["result"] = "DONE"', 'report["trace"] = list(cp.events.copy())\n        report["result"] = "DONE"')
    b = patch(b, 'report["output"].update(analyse_audio', 'report["whole"] = analyse_audio(out, 0)\n                report["output"].update(analyse_audio')
    b = patch(b, 'gaps = runs = 0', 'starts = []\n    gaps = runs = 0')
    b = patch(b, 'runs += 1', 'runs += 1\n                starts.append(w*10)')
    b = patch(b, 'return {"audio_s":', 'return {"starts_ms": starts[:10], "audio_s":')
    bench.write_text(b)
    for file in (bench, stream):
        compile(file.read_text(), str(file), "exec")


class Probe(unittest.TestCase):
    def run_case(self, variant, execute=True):
        with tempfile.TemporaryDirectory() as tmp:
            b = build.build_stack(["r1", "r2"], "p1r", Path(tmp))
            pin = json.loads((build.HERE/"EXPECTED.json").read_text())["r1,r2"]["p1r"]
            self.assertEqual((b.commit, b.changed), (pin["commit"], pin["changed"]))
            # Run the frozen #33 schedules with the independent receipt fix.
            # Keep construction, mirrored order and original assertions intact.
            from tools.integration.fresh import apply
            apply(b.worktree, legacy=True)
            instrument(b.worktree, variant)
            if not execute:
                return
            cmd = [sys.executable, "tools/m0/p1_av_bench.py", "--checkout", str(b.worktree),
                   "--seconds", "28", "--warmup", "8", "--heavy-every", "5",
                   "--heavy-ms", "250", "--label", "ci"]
            run = subprocess.run(cmd, cwd=b.worktree, capture_output=True, text=True, timeout=180)
            self.assertEqual(run.returncode, 0, run.stderr[-600:])
            r = json.loads(run.stdout[run.stdout.index("{"):])
            phases = clock_probe.summarize(r["trace"])
            for k,v in phases.items():
                print("G2-TRACE", variant, k, json.dumps(v, separators=(",", ":")))
            print("G2-MEDIA", variant, r["speed"], r["frame_clock"]["resets"], r["mic_chunks_dropped"],
                  r["writer_offset_sampled"], r["warmup_media_s"], r["whole"], r["output"]["gap_runs"])
            self.assertEqual(phases["steady"]["polls"], r["writer_offset_sampled"]["n"])
            self.assertGreater(r["whole"]["audio_s"], 0)
            self.assertGreater(r["speed"], 0.97)
            self.assertGreater(r["frame_clock"]["repeated"], 0)
            self.assertEqual(r["frame_clock"]["resets"], 0)
            self.assertEqual(r["output"]["gap_runs"], 0)
            if variant == "combined":
                self.assertEqual(phases["startup"]["misses"] + phases["steady"]["misses"], 0)
                self.assertEqual(r["mic_chunks_dropped"], 0)
                self.assertLessEqual(r["writer_offset_sampled"]["spread_ms"], 100)
                self.assertEqual(r["writer_offset_sampled"]["outside_150"], 0)

    def test_matched(self):
        for variant in ("baseline", "phase", "repeat", "ticks", "combined",
                        "combined", "ticks", "repeat", "phase", "baseline"):
            with self.subTest(variant=variant):
                self.run_case(variant)
