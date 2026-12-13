"""Program audio: preparation, microphone priority, gaps for laughter and announcements, the program clock,
authority loss, self-trigger windows, the package format and the export marks."""
from __future__ import annotations

import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from tools.program_engine.engine import CommandRefused, Context
from tools.programming import audio as A
from tools.programming import engine as E
from tools.programming import ledger as L
from tools.programming import package as P
from tools.programming import testkit
from tools.programming import topics as Tp
from tools.programming import voice as V
from tools.stage_occupancy.policy import Authority

TZ = ZoneInfo("America/New_York")
PUB = Context("public_stage", "stage")
OFF = Context("private_rehearsal", "privacy")
SPEECH, QUIET = -20.0, -60.0
DT = A.BLOCK / A.RATE


def at(h, m, s=0):
    return datetime(2026, 12, 18, h, m, s, tzinfo=TZ).timestamp()


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def tone(self, name, seconds=1.0, freq=440.0, amp=0.5, **kw):
        p = self.base / name
        testkit.write_wav(p, seconds, freq, amp, **kw)
        return p

    @staticmethod
    def rms(block):
        return float(np.sqrt(np.mean(np.square(block)))) if block.size else 0.0


class ClipAndPrepTests(_Base):
    def test_clip_is_strict_and_zero_padded(self):
        c = A.WavClip(self.tone("ok.wav", 0.5))
        self.assertEqual(c.frames, 24000)
        tail = c.read(c.frames - 10, 20)
        self.assertTrue(np.any(tail[:10]) and not np.any(tail[10:]))
        for kw in ({"rate": 44100}, {"channels": 1}):
            with self.assertRaises(A.AudioError):
                A.WavClip(self.tone(f"bad{len(kw)}{list(kw)[0]}.wav", 0.2, **kw))
        junk = self.base / "junk.wav"
        junk.write_bytes(b"RIFF0000WAVEjunk")
        with self.assertRaises(A.AudioError):
            A.WavClip(junk)

    def test_prepare_with_ffmpeg(self):
        src = self.tone("src.wav", 1.0, rate=44100, channels=1)
        dst = self.base / "out" / "prepared.wav"
        sha = A.prepare(src, dst)
        clip = A.WavClip(dst)
        self.assertAlmostEqual(clip.duration_s, 1.0, delta=0.05)
        self.assertEqual(stat.S_IMODE(dst.stat().st_mode), 0o600)
        self.assertEqual(sha, P.sha256_file(dst))

    def test_prepare_takes_a_videos_sound_track_and_refuses_silent_video(self):
        vid = self.base / "clip.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=160x90:rate=10:duration=1", "-f", "lavfi", "-i", "sine=frequency=330:duration=1",
                        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(vid)], check=True)
        A.prepare(vid, self.base / "track.wav")
        self.assertGreater(A.WavClip(self.base / "track.wav").frames, 0)
        mute = self.base / "mute.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=160x90:rate=10:duration=1", "-c:v", "libx264", "-preset", "ultrafast",
                        str(mute)], check=True)
        with self.assertRaises(A.AudioError):
            A.prepare(mute, self.base / "none.wav")
        self.assertFalse((self.base / "none.wav").exists())

    def test_announcements_rendered_in_advance(self):
        self.assertIsNotNone(shutil.which("ffmpeg"))
        cache = self.base / "announce"
        n = A.prepare_announcements(["Your topic: airports", "Your topic: airports", "Your topic: dentists"], cache)
        self.assertEqual(n, 2)
        clip = A.WavClip(A.announcement_file(cache, "Your topic: airports"))
        self.assertGreater(clip.duration_s, 0.5)
        self.assertEqual(A.prepare_announcements(["Your topic: airports"], cache), 0)
        with self.assertRaises(Exception):
            A.synthesize("call 330-555-0100 now", self.base / "x.wav")   # the on-air text rules apply


class MixerTests(_Base):
    def setUp(self):
        super().setUp()
        self.windows = []
        self.audio = A.ProgramAudio(on_synthetic=lambda s, e, t: self.windows.append((s, e, t)))
        self.t = 1000.0

    def run_blocks(self, seconds, mic=QUIET, presentable=True):
        out = []
        for _ in range(int(round(seconds / DT))):
            out.append(self.audio.render(self.t, mic, presentable))
            self.t += DT
        return out

    def events(self, name):
        return [e for e in self.audio.events if e["event"] == name]

    def test_sting_plays_and_is_recorded(self):
        self.audio.request("intro", self.tone("intro.wav", 0.5), self.t)
        blocks = self.run_blocks(0.7)
        self.assertGreater(self.rms(blocks[1]), 0.1)
        self.assertEqual(self.rms(blocks[-1]), 0.0)
        ev = self.events("program_audio")
        self.assertEqual((ev[0]["kind"], ev[0]["reason"]), ("intro", "finished"))
        self.assertAlmostEqual(ev[0]["end"] - ev[0]["start"], 0.5, delta=0.03)

    def test_microphone_ducks_fast_and_pauses_do_not_bring_it_back(self):
        self.audio.set_video("v", self.tone("long.wav", 20.0), 0.0)
        pos = 0.0
        levels = []
        script = [(1.0, QUIET), (1.0, SPEECH), (2.5, QUIET), (0.5, SPEECH), (9.0, QUIET)]
        for seconds, mic in script:
            for _ in range(int(round(seconds / DT))):
                self.audio.set_video("v", self.base / "long.wav", pos)
                levels.append((self.t, self.rms(self.audio.render(self.t, mic, True))))
                self.t += DT
                pos += DT
        full = levels[40][1]
        speech_start = levels[50][0]
        after_attack = [lv for t, lv in levels if speech_start + 0.15 <= t < speech_start + 1.0]
        self.assertTrue(all(lv < 0.25 * full for lv in after_attack))             # -12 dB within 150 ms
        pause = [lv for t, lv in levels if speech_start + 1.0 <= t < speech_start + 3.5]
        self.assertTrue(all(lv < 0.25 * full for lv in pause))                    # a 2.5 s pause: no rise
        last_speech_end = speech_start + 4.0
        held = [lv for t, lv in levels if last_speech_end <= t < last_speech_end + 2.9]
        self.assertTrue(all(lv < 0.25 * full for lv in held))                     # held 3 s after speech
        recovered = [lv for t, lv in levels if t >= last_speech_end + 3.0 + 4.0]
        self.assertTrue(recovered and recovered[-1] > 0.9 * full)                 # then smooth recovery
        steps = np.diff([lv for t, lv in levels if t >= last_speech_end])
        self.assertLess(float(np.max(np.abs(steps))), 0.1 * full + 1e-9)

    def test_laughter_waits_for_a_gap_and_stops_when_the_performer_speaks(self):
        laugh = self.tone("laugh.wav", 3.0, 700)
        self.audio.request("laughter", laugh, self.t)
        speaking = self.run_blocks(1.0, SPEECH)
        self.assertTrue(all(self.rms(b) == 0 for b in speaking))
        gap = self.run_blocks(0.5)
        self.assertTrue(all(self.rms(b) == 0 for b in gap))                       # under 0.6 s of quiet
        later = self.run_blocks(0.5)
        self.assertGreater(self.rms(later[-1]), 0.0)
        interrupted = self.run_blocks(0.04, SPEECH)
        self.assertEqual(self.rms(interrupted[-1]), 0.0)                          # stops at once
        ev = self.events("program_audio")
        self.assertEqual(ev[-1]["reason"], "the performer spoke")
        self.audio.request("laughter", laugh, self.t)
        self.run_blocks(5.0, SPEECH)
        self.assertEqual(self.events("audio_skipped")[-1]["reason"], "no gap in the speech")

    def test_announcement_dips_others_and_blocks_its_own_words(self):
        gate = V.VoiceGate()
        self.audio.on_synthetic = gate.note_synthetic
        bed = self.tone("bed.wav", 10.0, 200)
        self.audio.request("intro", bed, self.t)
        before = self.run_blocks(0.5)
        speech = A.synthesize("Your topic: airports", self.base / "ann.wav")
        self.assertTrue(speech)
        start = self.t
        self.audio.request("announcement", self.base / "ann.wav", self.t, "Your topic: airports")
        during = self.run_blocks(0.6)
        self.assertLess(len(gate.synthetic), 4)                                   # merged, not one per block
        self.assertTrue(any(w[2] == V.normalize("Your topic: airports") for w in gate.synthetic))
        u = V.Utterance(start + 0.1, start + 0.5, "box two next", "stage_mic",
                        Authority("public_stage", True, True), "occupied")
        d = gate.decide(u, start + 0.6, PUB)
        self.assertFalse(d.accepted)
        self.assertIn("Box 2's own sound", d.reason)
        echo = V.Utterance(start + 20, start + 21, "airports", "stage_mic", Authority("public_stage", True, True),
                           "occupied")
        self.assertEqual(gate._self_sound(echo), "repeats words Box 2 announced")
        self.assertGreater(self.rms(before[-1]), 0)
        self.assertTrue(during)

    def test_authority_loss_silences_and_nothing_resumes(self):
        self.audio.request("intro", self.tone("a.wav", 5.0), self.t)
        self.audio.request("laughter", self.tone("b.wav", 1.0), self.t)
        self.run_blocks(0.3)
        cut = self.run_blocks(0.02, presentable=False)
        self.assertEqual(self.rms(cut[0]), 0.0)
        reasons = {e.get("reason") for e in self.audio.events if e["event"] in ("program_audio", "audio_skipped")}
        self.assertIn("presentation lost", reasons)
        back = self.run_blocks(1.0)
        self.assertTrue(all(self.rms(b) == 0 for b in back))

    def test_video_sound_follows_the_program_clock(self):
        clip_path = self.tone("v.wav", 5.0, 300)
        clip = A.WavClip(clip_path)
        self.audio.set_video("v1", clip_path, 2.0)
        out = self.audio.render(self.t, QUIET, True)
        expect = clip.read(int(2.0 * A.RATE), A.BLOCK) * self.audio.cfg.level
        self.assertTrue(np.allclose(out, expect, atol=1e-3))
        self.audio.set_video(None, None, None)                                    # held
        self.assertEqual(self.rms(self.audio.render(self.t + DT, QUIET, True)), 0.0)
        self.assertEqual(self.events("program_audio")[-1]["kind"], "video")
        self.audio.set_video("v1", clip_path, 2.02)                               # resumed where it was
        out = self.audio.render(self.t + 5, QUIET, True)
        expect = clip.read(int(round(2.02 * A.RATE)), A.BLOCK) * self.audio.cfg.level
        self.assertTrue(np.allclose(out, expect, atol=1e-3))

    def test_missing_sounds_never_raise(self):
        self.audio.request("intro", self.base / "missing.wav", self.t)
        self.audio.set_video("v", self.base / "missing2.wav", 1.0)
        blocks = self.run_blocks(0.2)
        self.assertTrue(all(self.rms(b) == 0 for b in blocks))
        self.assertEqual(len(self.events("audio_unavailable")), 2)

    def test_ceiling(self):
        loud = [self.tone(f"l{k}.wav", 1.0, 100 + k, amp=1.0) for k in range(3)]
        for p in loud:
            self.audio.request("intro", p, self.t)
        self.audio.set_video("v", self.tone("lv.wav", 2.0, 90, amp=1.0), 0.0)
        peak = max(float(np.max(np.abs(b))) for b in self.run_blocks(0.5))
        self.assertLessEqual(peak, self.audio.cfg.ceiling + 1e-6)

    def test_render_cost(self):
        for k in range(3):
            self.audio.request("intro", self.tone(f"c{k}.wav", 30.0, 200 + k), self.t)
        self.audio.set_video("v", self.tone("cv.wav", 30.0), 0.0)
        t0 = time.perf_counter()
        self.run_blocks(10.0)
        per_block_ms = (time.perf_counter() - t0) * 1000 / (10.0 / DT)
        self.assertLess(per_block_ms, 5.0, f"{per_block_ms:.3f} ms per 20 ms block")


class PackageAndEngineTests(_Base):
    def make(self, mutate):
        return testkit.make_package(self.base / "pkg", mutate=mutate)

    def show(self, root):
        return E.Show(P.load(root), Tp.load_library())

    def with_sounds(self, m):
        root = self.base / "pkg"
        seg = next(s for s in m["segments"] if s["id"] == "roasts")
        seg["sounds"] = {"intro": testkit.sound(root, "sounds/intro.wav", 0.3),
                         "transition": testkit.sound(root, "sounds/next.wav", 0.2),
                         "laughter": [testkit.sound(root, "sounds/laugh1.wav", 1.0),
                                      testkit.sound(root, "sounds/laugh2.wav", 1.0)]}
        vid = testkit.write_video(root / "roasts/clip.mp4")
        seg["items"].append({"id": "r-clip", "kind": "video", "duration_s": 10,
                             "visual": {"file": "roasts/clip.mp4", "sha256": vid, "rights": "generated"},
                             "sound": testkit.sound(root, "roasts/clip.wav", 10.0)})
        imp = next(s for s in m["segments"] if s["id"] == "improv")
        imp["announce"] = True

    def test_package_sounds(self):
        show = self.show(self.make(self.with_sounds))
        seg = show.package.segments["roasts"]
        self.assertEqual(sorted(seg.sounds), ["intro", "laughter", "transition"])
        self.assertEqual(seg.items[-1].sound.kind, "audio")
        self.assertTrue(show.package.segments["improv"].announce)

    def test_package_sound_rules(self):
        def on_image(m):
            self.with_sounds(m)
            seg = next(s for s in m["segments"] if s["id"] == "roasts")
            seg["items"][0]["sound"] = testkit.sound(self.base / "pkg", "roasts/bad.wav")
        with self.assertRaises(P.PackageError):
            P.load(self.make(on_image))
        shutil.rmtree(self.base / "pkg")

        def not_wav(m):
            seg = next(s for s in m["segments"] if s["id"] == "roasts")
            seg["sounds"] = {"intro": {"file": "roasts/01.jpg", "sha256": "0" * 64, "rights": "generated"}}
        with self.assertRaises(P.PackageError):
            P.load(self.make(not_wav))
        shutil.rmtree(self.base / "pkg")

        def named(m):
            seg = next(s for s in m["segments"] if s["id"] == "picture-this")
            seg["sounds"] = {"intro": testkit.sound(self.base / "pkg", "pt/descriptive-name.wav")}
        with self.assertRaises(P.PackageError) as cm:
            P.load(self.make(named))
        self.assertIn("numbers only", str(cm.exception))

    def test_cues_laugh_command_and_video_position(self):
        show = self.show(self.make(self.with_sounds))
        s = E.initial_state(show.fingerprint[:16])
        s, recs = E.apply(s, show, "start", at(21, 15), PUB, arg="roasts")
        cues = A.cues_from_records(recs, show)
        self.assertEqual([c[0] for c in cues], ["intro"])                         # no transition on the first
        s, recs = E.apply(s, show, "next", at(21, 15, 5), PUB)
        self.assertEqual([c[0] for c in A.cues_from_records(recs, show)], ["transition"])
        s, recs = E.apply(s, show, "laugh", at(21, 15, 6), PUB)
        self.assertEqual([c[0] for c in A.cues_from_records(recs, show)], ["laughter"])
        with self.assertRaises(CommandRefused):
            E.apply(s, show, "laugh", at(21, 15, 7), OFF)
        count = show.package.segments["roasts"].item_count()
        s, _ = E.apply(s, show, "goto", at(21, 16), PUB, arg=count)
        key, path, pos = A.video_sound(s, show, at(21, 16) + 5.0)
        self.assertEqual(key, "r-clip")
        self.assertAlmostEqual(pos, 5.0 - show.package.segments["roasts"].card_s, places=3)
        s, _ = E.apply(s, show, "hold", at(21, 16, 6), PUB)
        self.assertEqual(A.video_sound(s, show, at(21, 16, 9)), (None, None, None))
        s2, _ = E.apply(E.initial_state(show.fingerprint[:16]), show, "start", at(21, 15), PUB, arg="newsroom")
        with self.assertRaises(CommandRefused):
            E.apply(s2, show, "laugh", at(21, 15, 1), PUB)                       # no laughter sounds there

    def test_topic_announcement_cue_uses_the_prepared_file_only(self):
        show = self.show(self.make(self.with_sounds))
        s = E.initial_state(show.fingerprint[:16])
        topics = list(show.library)[:3]
        s, recs = E.apply(s, show, "start", at(22, 0), PUB, arg={"segment": "improv", "topics": topics})
        cues = A.cues_from_records(recs, show)
        self.assertEqual(cues, [("announcement", None, f"Your topic: {show.library[topics[0]].text}")])
        audio = A.ProgramAudio()
        A.apply_cues(audio, cues, 1.0, self.base / "empty-cache")
        self.assertEqual(audio.drain_events()[0]["event"], "audio_unavailable")
        cache = self.base / "cache"
        A.prepare_announcements([cues[0][2]], cache)
        A.apply_cues(audio, cues, 1.0, cache)
        self.assertEqual(len(audio.queue), 1)

    def test_export_marks_captions_over_program_audio(self):
        recs = [{"t": 100.0, "event": "item_started", "segment": "roasts", "item": "r01", "number": 1,
                 "role": "item", "kind": "image", "session": "s"},
                {"t": 103.0, "event": "program_audio", "kind": "laughter", "start": 103.0, "end": 105.0,
                 "session": "s"},
                {"t": 120.0, "event": "item_ended", "segment": "roasts", "session": "s"}]
        caps = [{"start_epoch": 101.0, "end_epoch": 102.0, "text": "a"},
                {"start_epoch": 104.0, "end_epoch": 106.0, "text": "b"}]
        out = L.export(recs, None, caps, session="s", consent="ref-1")
        refs = out["entries"][0]["transcript_refs"]
        self.assertNotIn("program_audio", refs[0])
        self.assertEqual(refs[1]["program_audio"], ["laughter"])
        self.assertEqual(out["entries"][0]["performer_words"][1]["program_audio"], ["laughter"])


if __name__ == "__main__":
    unittest.main()
