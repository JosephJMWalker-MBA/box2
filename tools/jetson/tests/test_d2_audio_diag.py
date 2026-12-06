"""D2 (Issue #11): audio-path diagnostics for captured sessions.

Checks that the audio check tells apart a file with no audio track, digital silence, audio too quiet for the
transcriber, signal the recognizer found no speech in, observations the caption filter dropped, and recognized
speech; that it only reads (original observations, media and the ledger are unchanged); that the capture and
broadcast microphone paths are described from configuration without opening anything; and that the CLI, the
console and the acceptance report show it. The self-test records synthetic speech (ffmpeg's flite voice),
digital silence and a source without audio through the real recorder.
"""
import io
import json
import math
import os
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

try:
    from tools.jetson.tests import m5_support as sup
    from tools.jetson.tests.test_m5_console import ConsoleTestBase
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore
    from tests.test_m5_console import ConsoleTestBase  # type: ignore

import numpy as np  # noqa: E402

import box2_acceptance  # noqa: E402
import box2_audio_diag as diag  # noqa: E402
import box2_session_cli  # noqa: E402
import box2_sessions as bs  # noqa: E402
import box2_transcribe  # noqa: E402

FFMPEG = sup.FFMPEG
SECRET_TEXT = "private words nobody else hears"


def media(path, audio="tone", seconds=2.0, volume_db=-6.0):
    """A short MP4 segment like the recorder's: test pattern plus the chosen audio."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=10:duration={seconds}"]
    if audio == "tone":
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=300:sample_rate=48000:duration={seconds}",
                "-af", f"volume={volume_db}dB"]
    elif audio == "silence":
        cmd += ["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=mono", "-t", str(seconds)]
    elif audio == "speech":
        cmd += ["-f", "lavfi", "-i", f"flite=text='{box2_session_cli.SPEECH_TEXT}',aloop=loop=-1:size=400000,"
                f"atrim=duration={seconds}", "-af", "aresample=48000"]
    elif audio == "stereo-right-only":
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=300:sample_rate=48000:duration={seconds}",
                "-af", "pan=stereo|c0=0*c0|c1=c0"]
    cmd += ["-c:v", "mpeg4", "-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "64k"]
    cmd.append(str(path))
    subprocess.run(cmd, check=True, timeout=60)
    return path


def has_flite():
    out = subprocess.run([FFMPEG, "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return " flite " in out


class LevelTests(unittest.TestCase):
    def test_levels_of_silence_tone_and_quiet_tone(self):
        t = np.arange(16000 * 3) / 16000.0
        silent = diag.levels(np.zeros(16000 * 3, dtype=np.float32))
        self.assertEqual(silent["zero_pct"], 100.0)
        self.assertLessEqual(silent["peak_dbfs"], diag.SILENCE_PEAK_DB)
        loud = diag.levels((0.5 * np.sin(2 * math.pi * 300 * t)).astype(np.float32))
        self.assertAlmostEqual(loud["peak_dbfs"], -6.0, delta=0.2)
        self.assertAlmostEqual(loud["rms_dbfs"], -9.0, delta=0.2)
        self.assertEqual(loud["active_pct"], 100.0)
        self.assertEqual(loud["quiet_windows"], 0)
        quiet = diag.levels((0.003 * np.sin(2 * math.pi * 300 * t)).astype(np.float32))
        self.assertEqual((quiet["windows"], quiet["quiet_windows"]), (1, 1))

    def test_quiet_test_is_the_transcribers_own(self):
        """A window the check calls quiet is exactly one the transcriber leaves without gain."""
        t = np.arange(16000 * 2) / 16000.0
        for amp in (0.001, 0.004, 0.0059, 0.0061, 0.02, 0.3):
            x = (amp * np.sin(2 * math.pi * 300 * t)).astype(np.float32)
            untouched = np.array_equal(box2_transcribe.normalize_windows(x), x)
            self.assertEqual(diag.levels(x)["quiet_windows"] == 1, untouched, amp)

    def test_verdict_table(self):
        v = diag.verdict
        self.assertEqual(v("no_audio_track", "no_audio", 0, 0), "no_audio_track")
        self.assertEqual(v("silent_source", "done", 0, 0), "silent_source")
        self.assertEqual(v("too_quiet", "done", 0, 0), "too_quiet")
        self.assertEqual(v("signal", "done", 0, 0), "signal_no_speech")
        self.assertEqual(v("signal", "done", 3, 0), "recognized_but_filtered")
        self.assertEqual(v("signal", "done", 3, 2), "speech_recognized")
        self.assertEqual(v("signal", "pending", 0, 0), "not_transcribed")
        self.assertEqual(v("signal", "failed", 0, 0), "not_transcribed")
        self.assertEqual(v("too_quiet", "done", 2, 1), "speech_recognized", "what was heard wins")
        self.assertEqual(v("media_missing", "done", 0, 0), "media_missing")
        self.assertEqual(set(diag.PRIORITY), set(diag.VERDICTS))


class SessionBase(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.store = self.home.store()

    def session(self, specs):
        """specs: list of (audio, asr_status, observations, filtered_lines)."""
        s = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL, title="check")
        self.store.mark_recording(s["id"])
        run = self.store.start_asr_run(s["id"], "fake", "tiny", {"vad_filter": True, "word_timestamps": False})
        for seq, (audio, status, n_obs, n_lines) in enumerate(specs):
            name = f"seg-{seq:05d}.mp4"
            if audio != "missing":
                kw = {"volume_db": -32.0} if audio == "quiet" else {}  # the sine is -18 dBFS: about -50 dBFS
                media(self.store.media_dir(s) / name, audio=None if audio == "none" else
                      ("tone" if audio == "quiet" else audio), **kw)
            self.store.add_segment(s["id"], seq, name, seq * 2.0, 2.0)
            ids = self.store.add_observations(s["id"], seq, run, [
                {"start": 0.1 * i, "end": 0.1 * i + 0.1, "text": SECRET_TEXT} for i in range(n_obs)], seq * 2.0)
            self.store.add_caption_lines(s["id"], [{"observation_id": i, "start_s": 0, "end_s": 1, "text": SECRET_TEXT}
                                                   for i in ids[:n_lines]], "test")
            self.store.set_segment_asr(s["id"], seq, status)
        self.store.finish_asr_run(run)
        self.store.finish(s["id"], "operator ended the session")
        return s["id"]


class SessionCheckTests(SessionBase):
    def test_each_case_is_told_apart(self):
        sid = self.session([("tone", "done", 2, 2), ("tone", "done", 1, 0), ("tone", "done", 0, 0),
                            ("quiet", "done", 0, 0), ("silence", "done", 0, 0), ("none", "no_audio", 0, 0),
                            ("tone", "pending", 0, 0), ("missing", "done", 0, 0)])
        before = (self.store.observations(sid), self.store.caption_lines(sid), self.store.segments(sid))
        r = diag.check_session(self.store, sid, cfg=self.home.cfg)
        self.assertEqual([x["verdict"] for x in r["segments"]],
                         ["speech_recognized", "recognized_but_filtered", "signal_no_speech", "too_quiet",
                          "silent_source", "no_audio_track", "not_transcribed", "media_missing"])
        self.assertEqual(r["verdict"], "speech_recognized")
        self.assertEqual((r["observations_total"], r["filtered_lines_total"]), (3, 2))
        self.assertEqual(r["last_asr_run"], {"engine": "fake", "model": "tiny", "vad_filter": True,
                                             "word_timestamps": False})
        self.assertEqual(len(r["next"]), 7, "one next step per non-recognized verdict")
        self.assertEqual((self.store.observations(sid), self.store.caption_lines(sid), self.store.segments(sid)),
                         before, "the check only reads")
        self.assertNotIn(SECRET_TEXT, json.dumps(r))

    def test_ran_with_no_observations_is_not_reported_as_speech(self):
        sid = self.session([("silence", "done", 0, 0), ("silence", "done", 0, 0)])
        s = self.store.require(sid)
        self.assertEqual(self.store.refresh_transcript_state(sid), "complete")
        r = diag.check_session(self.store, sid)
        self.assertEqual(r["verdict"], "silent_source")
        self.assertIn("Silent audio track. 2 segment(s) checked: 2 silent audio track.", r["summary"])
        self.assertIn("NO speech recognized", diag.speech_status(self.store.summary(self.store.require(sid)), 0))
        self.assertIn("speech recognized: 4", diag.speech_status({"transcript_state": "complete"}, 4))
        self.assertEqual(s["transcript_state"], "complete", "the ledger still says the recognizer ran")

    def test_stereo_with_one_silent_channel_is_reported_per_channel(self):
        sid = self.session([("stereo-right-only", "done", 0, 0)])
        r = diag.check_session(self.store, sid)
        row = r["segments"][0]
        self.assertEqual(row["streams"][0]["channels"], 2)
        self.assertLessEqual(row["channels"][0]["peak_dbfs"], diag.SILENCE_PEAK_DB)
        self.assertGreater(row["channels"][1]["peak_dbfs"], -30)
        self.assertEqual(row["verdict"], "signal_no_speech")
        self.assertIn("channel 1: peak", diag.format_check(r))

    def test_long_sessions_are_sampled_evenly(self):
        sid = self.session([("silence", "done", 0, 0)] * 5)
        r = diag.check_session(self.store, sid, max_segments=3)
        self.assertEqual([x["seq"] for x in r["segments"]], [0, 2, 4])
        self.assertIn("3 of 5 segments checked", r["summary"])

    def test_saved_result_is_private_and_holds_no_text(self):
        sid = self.session([("tone", "done", 1, 1)])
        path = diag.save_check(self.store, diag.check_session(self.store, sid))
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct(path.parent.stat().st_mode & 0o777), "0o700")
        self.assertNotIn(SECRET_TEXT, path.read_text())
        self.assertEqual(diag.load_check(self.store, sid)["verdict"], "speech_recognized")
        self.store.delete_session(sid, "test")
        self.assertFalse(path.exists(), "deleting the session removes its derived check")


def tree(root):
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in Path(root).rglob("*") if p.is_file()}


class StandaloneTests(SessionBase):
    """Run from a checkout against another home (as on the Jetson before any install): nothing is written."""

    def run_main(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = diag.main(["--home", str(self.home.paths.home), *argv])
        return rc, out.getvalue()

    def test_writes_nothing_and_reports_the_verdict(self):
        sid = self.session([("silence", "done", 0, 0), ("tone", "done", 0, 0)])
        before = tree(self.home.root)
        rc, text = self.run_main("last")
        self.assertEqual(rc, 0, text)
        self.assertIn("Verdict: Signal, no speech recognized.", text)
        self.assertIn("nothing was written", text)
        self.assertEqual(tree(self.home.root), before, "no saved result, no audit line, no ledger side files")
        rc, data = self.run_main(sid[-4:], "--json", "--all")
        self.assertEqual(json.loads(data)["counts"], {"silent_source": 1, "signal_no_speech": 1})
        rc, path = self.run_main("--path")
        self.assertIn("Session recorder source", path)
        self.assertEqual(tree(self.home.root), before)

    def test_an_unknown_session_is_refused(self):
        self.session([("silence", "done", 0, 0)])
        rc, _ = self.run_main("nope")
        self.assertEqual(rc, 2)


class PathTraceTests(unittest.TestCase):
    CARDS_USB = " 0 [tegrahda       ]: tegra-hda - tegra-hda\n 2 [StageMic       ]: USB-Audio - StageMic Receiver\n"
    CARDS_NONE = " 0 [tegrahda       ]: tegra-hda - tegra-hda\n"

    def test_usb_microphone_connected_means_the_capture_records_another_source(self):
        p = diag.capture_audio_path({"nvr_channel": 0, "sessions": {"source_stream": "main"}}, alsa_cards=self.CARDS_USB)
        self.assertTrue(p["broadcast_microphone"]["usb_now"]["present"])
        self.assertIs(p["same_source_now"], False)
        self.assertIn("does not record the USB microphone", " ".join(p["notes"]))
        self.assertIn("NVR channel 0, 'main' stream", p["capture"]["source"])
        self.assertIn("-map 0:a:0?", p["capture"]["audio_map"])

    def test_no_usb_microphone_means_both_use_the_nvr_channel(self):
        p = diag.capture_audio_path({"nvr_channel": 2}, alsa_cards=self.CARDS_NONE)
        self.assertIs(p["same_source_now"], True)
        self.assertIn("NVR channel 2 audio", " ".join(p["notes"]))

    def test_without_alsa_information_nothing_is_claimed(self):
        p = diag.capture_audio_path({}, alsa_cards=None, discover=lambda *_: None)
        if p["broadcast_microphone"]["usb_now"] is None:
            self.assertIsNone(p["same_source_now"])
        text = diag.format_path(diag.capture_audio_path({"stage_mic_enabled": False}, alsa_cards=self.CARDS_NONE))
        self.assertIn("DISABLED", text)
        self.assertIn("nothing was opened", text)


class CliTests(SessionBase):
    def run_cli(self, *argv, rc=0):
        out = io.StringIO()
        with redirect_stdout(out):
            code = box2_session_cli.main(list(argv), paths=self.home.paths)
        self.assertEqual(code, rc, out.getvalue())
        return out.getvalue()

    def test_audio_check_and_audio_path_commands(self):
        sid = self.session([("silence", "done", 0, 0)])
        text = self.run_cli("audio-check", "last")
        self.assertIn("Verdict: Silent audio track.", text)
        self.assertIn("This check only reads.", text)
        self.assertIn("Session recorder source: NVR channel", text)
        data = json.loads(self.run_cli("audio-check", sid[-4:], "--json", "--no-save"))
        self.assertEqual(data["verdict"], "silent_source")
        self.assertIsNotNone(diag.load_check(self.store, sid))
        audit = self.home.paths.audit.read_text()
        self.assertIn("audio_check", audit)
        self.assertNotIn(SECRET_TEXT, audit)
        path = json.loads(self.run_cli("audio-path", "--json"))
        self.assertIn("capture", path)

    def test_an_active_session_is_refused(self):
        s = self.store.create_session(bs.KIND_PRIVATE_REHEARSAL)
        self.store.mark_recording(s["id"])
        self.run_cli("audio-check", s["id"], rc=2)

    def test_acceptance_a4_points_to_the_audio_check(self):
        sid = self.session([("silence", "done", 0, 0)])
        self.store.refresh_transcript_state(sid)
        report = box2_acceptance.collect(self.home.paths, self.home.cfg)
        a4 = next(c for c in report["checks"] if c["id"] == "A4")
        self.assertEqual(a4["disposition"], "FAIL")
        self.assertIn(f"box2-stream audio-check {sid}", a4["evidence"])


class FakeEngine:
    """Hears the synthetic speech (any real signal) as the counted words; hears nothing in silence."""
    name, model, params, model_dir = "fake", "fake-model", {"vad_filter": True}, "/nowhere"

    def ensure_ready(self):
        pass

    def transcribe_pcm(self, audio):
        if audio.size and float(np.max(np.abs(audio))) > 0.05:
            return [{"start": 0.0, "end": 1.0, "text": " One. Two. Three. Four. Five.", "avg_logprob": -0.2,
                     "no_speech_prob": 0.01}]
        return []


class SelftestTests(unittest.TestCase):
    def test_flite_is_available_for_synthetic_speech(self):
        self.assertTrue(has_flite(), "ffmpeg needs its flite voice (Ubuntu's ffmpeg package has it)")

    def test_speech_silence_and_no_audio_through_the_real_recorder_and_recognizer(self):
        lines = []
        with mock.patch.object(box2_transcribe, "engine_from_config", return_value=FakeEngine()):
            rc = box2_session_cli.capture_selftest(5.0, check_asr=True, real_cfg={}, out=lines.append, speech=True)
        text = "\n".join(lines)
        self.assertEqual(rc, 0, text)
        for name in ("audio-speech", "audio-silence", "audio-no-audio", "asr-model", "asr-speech", "asr-silence"):
            self.assertIn(f"PASS  {name}:", text)
        self.assertIn("counted words heard: one, two, three, four, five", text)
        self.assertIn("0 observation(s) on digital silence", text)
        self.assertNotIn("NOT RUN", text)

    def test_a_recognizer_that_hears_nothing_fails_the_speech_check(self):
        class Deaf(FakeEngine):
            def transcribe_pcm(self, audio):
                return []
        lines = []
        with mock.patch.object(box2_transcribe, "engine_from_config", return_value=Deaf()):
            rc = box2_session_cli.capture_selftest(5.0, check_asr=True, real_cfg={}, out=lines.append, speech=True)
        text = "\n".join(lines)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL  asr-speech: complete: 0 observation(s)", text)
        self.assertIn("PASS  audio-speech:", text, "the audio itself was fine: the recognizer is what failed")


class ConsoleAudioTests(ConsoleTestBase):
    def test_session_page_separates_ran_from_recognized_and_runs_the_check(self):
        store = self.home.store()
        s = store.create_session(bs.KIND_PRIVATE_REHEARSAL, title="quiet one")
        store.mark_recording(s["id"])
        media(store.media_dir(s) / "seg-00000.mp4", audio="silence")
        store.add_segment(s["id"], 0, "seg-00000.mp4", 0.0, 2.0)
        run = store.start_asr_run(s["id"], "fake", "m", {})
        store.set_segment_asr(s["id"], 0, "done")
        store.finish_asr_run(run)
        store.finish(s["id"], "operator ended the session")
        store.refresh_transcript_state(s["id"])
        self.login()
        _, page = self.request("GET", f"/sessions/{s['id']}")
        self.assertIn(b"recognizer ran, NO speech recognized", page)
        self.assertIn(b"Check the recorded audio", page)
        resp, body = self.post(f"/sessions/{s['id']}/audio-check", accept_json=True)
        self.assertEqual(resp.status, 200, body)
        self.assertIn("Silent audio track", json.loads(body)["message"])
        _, page = self.request("GET", f"/sessions/{s['id']}")
        self.assertIn(b"table class=\"audio\"", page)
        self.assertIn(b"Silent audio track", page)
        self.assertIn(b"Check again", page)
        self.assertIn("audio_check", self.home.paths.audit.read_text())


if __name__ == "__main__":
    unittest.main()
