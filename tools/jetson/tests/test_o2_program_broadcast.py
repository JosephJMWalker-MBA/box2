"""Issue #11 Oration / O2: a live program in the stream service.

What the broadcast shows (only on the public stage; standby, private and private rehearsal look the same with or
without a program), the backstop that ends a program the room no longer supports, the program's sound policy in
the mixer (spoken word: silence or a quiet instrumental bed, no sponsor breaks), performer cues off outside
comedy, caption style that can only narrow, the framing cadence, and the owner-verified camera role.
"""
import json
import tempfile
import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    from tools.jetson.tests import m5_support as sup  # noqa: F401  (puts tools/jetson on sys.path)
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore  # noqa: F401

import box2_authority as ba  # noqa: E402
import box2_presentation as pr  # noqa: E402
import box2_profiles as bp  # noqa: E402
import box2_stage as st  # noqa: E402
import box2_stream as bs  # noqa: E402
from stage_director.cinematography import ShotVocabularyConfig  # noqa: E402

M = ba.OperatingMode
HOUSE_MODES = (M.STANDBY, M.PRIVATE, M.PRIVATE_REHEARSAL)
T0 = 1_800_000_000.0


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="box2-o2-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.clock = Clock()
        self.ended = []
        self.rt = bp.ProgramRuntime(self.home, on_end=lambda e, r: self.ended.append((e, r)), clock=self.clock)
        self.store = bp.ProgramStore(self.home)

    def config(self, cfg):
        (self.home / "config.json").write_text(json.dumps(cfg))

    def begin(self, profile="scripture", audience="public", at=None, **meta):
        cat = self.rt.catalog()
        bp.select(self.store, cat, profile, "test", now=self.clock())
        values = {"speaker": "Ruth Example", "book": "John", "chapter": "3", "verses": "16-21",
                  "translation": "KJV", "rights": "public_domain", "notes": "PRIVATE-NOTE"} if profile == "scripture" else {}
        values.update(meta)
        if values:
            bp.set_fields(self.store, cat, values, "test", now=self.clock())
        return bp.begin(self.store, cat, audience, "test", now=self.clock() if at is None else at)

    def live(self):
        return self.store.load()["live"]


class RuntimeTests(Base):
    def test_the_program_shows_only_on_the_public_stage(self):
        self.begin()
        for mode in HOUSE_MODES + (M.OFF,):
            self.assertIsNone(self.rt.tick(mode), mode)
        self.assertIsNotNone(self.live(), "a moment off the stage does not end it (grace)")
        for mode in (M.PUBLIC_STAGE, M.PUBLIC_REHEARSAL):
            v = self.rt.tick(mode)
            self.assertEqual((v.profile_id, v.music_live, v.ads, v.stage_cues), ("scripture", "silence", False, False))
            self.assertNotIn("PRIVATE-NOTE", json.dumps(v.as_dict()) + " ".join(v.lower_lines + v.ticker))
        self.assertEqual(self.rt.audio_policy(), {"music": "silence", "ads": False})

    def test_leaving_the_public_stage_ends_the_program_at_once(self):
        self.rt.tick(M.PUBLIC_STAGE)
        self.begin()
        self.clock.t += 30
        self.assertIsNotNone(self.rt.tick(M.PUBLIC_STAGE))
        self.clock.t += 0.5
        self.assertIsNone(self.rt.tick(M.STANDBY))
        self.assertIsNone(self.live())
        (ended, reason), = self.ended
        self.assertEqual((ended["profile"], reason), ("scripture", "the room left the public stage"))
        data = self.store.load()
        self.assertNotIn("metadata", json.dumps(data["ended"]))
        self.assertIsNone(self.rt.audio_policy())

    def test_a_program_the_service_has_not_seen_on_air_yet_is_not_cut(self):
        self.rt.tick(M.STANDBY)
        self.begin()  # the command layer put the stage on air; the service still reads standby
        for _ in range(9):
            self.clock.t += 1.0
            self.assertIsNone(self.rt.tick(M.STANDBY))
        self.assertIsNotNone(self.live(), "within the grace period")
        self.clock.t += 1.0
        self.assertIsNotNone(self.rt.tick(M.PUBLIC_STAGE))
        self.assertIsNotNone(self.live())

    def test_a_stale_program_after_a_restart_is_cleared(self):
        self.begin(at=T0 - 3600)
        rt = bp.ProgramRuntime(self.home, on_end=lambda e, r: self.ended.append((e, r)), clock=self.clock)
        self.assertIsNone(rt.tick(M.STANDBY))
        self.assertIsNotNone(self.live())
        self.clock.t += bp.CLEAR_GRACE_S
        rt.tick(M.STANDBY)
        self.assertIsNone(self.live())
        self.assertEqual(len(self.ended), 1)

    def test_private_practice_ends_when_its_rehearsal_is_gone(self):
        self.begin("speech_practice", "private")
        self.rt.tick(M.PRIVATE_REHEARSAL)
        self.clock.t += 60
        self.assertIsNone(self.rt.tick(M.PRIVATE_REHEARSAL), "private practice never shows on air")
        self.assertIsNotNone(self.live())
        self.clock.t += 1
        self.rt.tick(M.STANDBY)  # the rehearsal timed out
        self.assertIsNotNone(self.live())
        self.clock.t += bp.CLEAR_GRACE_S
        self.rt.tick(M.STANDBY)
        self.assertIsNone(self.live())
        self.assertEqual(self.ended[-1][1], "the private rehearsal ended")

    def test_stand_up_keeps_the_comedy_presentation(self):
        self.begin("standup")
        self.assertIsNone(self.rt.tick(M.PUBLIC_STAGE))
        self.assertIsNotNone(self.live())
        self.assertIsNone(self.rt.audio_policy(), "the show's own mixing")

    def test_configuration_changes_are_picked_up_and_a_vanished_profile_is_neutral(self):
        self.config({"programming": {"profiles": {"scripture": {"badge": "EVENING READING"}}}})
        self.begin()
        self.assertEqual(self.rt.tick(M.PUBLIC_STAGE).badge, "EVENING READING")
        self.config({"programming": {"profiles": {"scripture": {"available": False,
                                                                "unavailable_reason": "paused by the owner"}}}})
        v = self.rt.tick(M.PUBLIC_STAGE)
        self.assertEqual((v.label, v.lower_lines, v.ticker, v.music_live, v.stage_cues),
                         (bp.NEUTRAL_VIEW_LABEL, [], [], "silence", False))

    def test_camera_roles_apply_only_where_the_owner_verified_a_preset(self):
        self.config({"programming": {"profiles": {"scripture": {"camera": {"preset_role": "lectern"}}}}})
        self.begin()
        self.rt.tick(M.PUBLIC_STAGE)
        self.assertEqual(self.rt.camera_preset(16)[0], 16, "no verified preset: the stage preset")
        self.assertIn("no verified preset", self.rt.camera_preset(16)[1])
        self.config({"programming": {"profiles": {"scripture": {"camera": {"preset_role": "lectern"}}}},
                     "camera_preset_roles": {"lectern": 17}})
        self.rt.tick(M.PUBLIC_STAGE)
        self.assertEqual(self.rt.camera_preset(16)[0], 16, "the standby preset is never a stage role")
        self.assertTrue(any("camera_preset_roles.lectern" in p for p in self.rt.catalog().problems))
        self.config({"programming": {"profiles": {"scripture": {"camera": {"preset_role": "lectern"}}}},
                     "camera_preset_roles": {"lectern": 21}})
        self.rt.tick(M.PUBLIC_STAGE)
        self.assertEqual(self.rt.camera_preset(16), (21, "lectern"))
        self.rt.tick(M.STANDBY)
        self.assertEqual(self.rt.camera_preset(16)[0], 16, "no live view: the stage preset")


class PlanTests(Base):
    def fake(self, mode):
        store = pr.MessageStore(self.home / "messages.json")
        if not store.load():
            store.add("House note", phases=["house"], end=4.1e9 - 1, now=1.7e9)
            store.add("Comedy plug", phases=["live"], end=4.1e9 - 1, now=1.7e9)
            store.add("Reading night: thank you", phases=["live"], end=4.1e9 - 1, now=1.7e9, profiles=["scripture"])
        applied = []
        fake = SimpleNamespace(
            _plan=None, _plan_mono=-1e9, _plan_error_logged=False, current_mode=mode, schedule=ba.ShowSchedule(),
            ticker=bs.TickerOverlay(config_path=str(self.home / "none.json"), jokes_path=str(self.home / "none.json")),
            countdown_overlay=bs.ShowtimeCountdownOverlay(), presenter_messages=store, presentation_settings={},
            stats={}, program_runtime=self.rt, applied=applied)
        fake.ticker.jokes_data = {"jokes": ["A comedy joke"]}
        fake._stage_view = lambda: pr.StageView("performing", "Jo Q", elapsed_s=60, allotted_s=600)
        fake._apply_program = lambda program, mono: applied.append(program)
        return fake

    def test_house_programming_is_identical_with_or_without_a_program(self):
        for mode in HOUSE_MODES:
            without = bs.DirectorStream._update_plan(self.fake(mode), 10.0).as_dict()
            self.begin(at=self.clock())
            with_prog = bs.DirectorStream._update_plan(self.fake(mode), 10.0).as_dict()
            self.assertEqual(with_prog, without, mode)
            bp.end(self.store, "test")

    def test_a_reading_replaces_the_comedy_presentation_on_the_stage(self):
        self.begin()
        f = self.fake(M.PUBLIC_STAGE)
        p = bs.DirectorStream._update_plan(f, 10.0)
        self.assertEqual((p.phase, p.badge, p.profile), (pr.LIVE, "SCRIPTURE READING", "scripture"))
        self.assertEqual(p.lower_third["lines"], ["Ruth Example", "John 3:16-21 - KJV"])
        self.assertIn("NOW READING: John 3:16-21 (KJV)", p.messages)
        self.assertIn("Reading night: thank you", p.messages, "owner messages written for this program")
        for absent in ("Comedy plug", "A comedy joke", "Jo Q"):
            self.assertNotIn(absent, " ".join(p.messages) + json.dumps(p.lower_third), absent)
        self.assertEqual(f.applied[-1].profile_id, "scripture")
        self.assertEqual(f.stats["presentation"]["profile"], "scripture")

    def test_the_comedy_show_never_shows_program_messages(self):
        p = bs.DirectorStream._update_plan(self.fake(M.PUBLIC_STAGE), 10.0)
        self.assertIn("Comedy plug", p.messages)
        self.assertNotIn("Reading night: thank you", p.messages)

    def test_a_failing_program_file_falls_back_to_neutral_and_silence(self):
        self.begin()
        f = self.fake(M.PUBLIC_STAGE)
        bs.DirectorStream._update_plan(f, 10.0)
        f.program_runtime = SimpleNamespace(tick=lambda *a: (_ for _ in ()).throw(RuntimeError("disk")),
                                            view=self.rt.view)
        f._plan_mono = -1e9
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            p = bs.DirectorStream._update_plan(f, 20.0)
        self.assertEqual((p.phase, p.badge), (pr.HOUSE, "STAGE STANDBY"))
        self.assertEqual(f._program_audio, {"music": "silence", "ads": False})


class MixerPolicyTests(unittest.TestCase):
    def test_music_policy_only_lowers(self):
        self.assertEqual(bs.program_music_policy(None), (1.0, False))
        self.assertEqual(bs.program_music_policy({"music": "standard", "ads": True}), (1.0, False))
        self.assertEqual(bs.program_music_policy({"music": "restrained"}, 0.05), (0.05, True))
        self.assertEqual(bs.program_music_policy({"music": "silence"}), (0.0, True))
        self.assertEqual(bs.program_music_policy({"music": "loud"}), (1.0, False), "unknown: the show's own")

    def test_no_sponsor_breaks_when_a_program_says_so(self):
        self.assertTrue(bs.program_allows_ads(None))
        self.assertTrue(bs.program_allows_ads({"music": "standard", "ads": True}))
        self.assertFalse(bs.program_allows_ads({"music": "silence", "ads": False}))

    def test_the_cap_moves_over_about_a_second(self):
        cap, steps = 1.0, 0
        while cap > 0.0:
            cap = bs.program_cap_step(cap, 0.0, 0.05)
            steps += 1
        self.assertEqual(steps, 20, "one second of 50 ms chunks to silence")
        self.assertEqual(bs.program_cap_step(0.0, 0.05, 0.05), 0.05)
        self.assertAlmostEqual(bs.program_cap_step(0.05, 1.0, 0.05), 0.10)

    def test_the_mixer_constructor_takes_the_program_policy(self):
        import inspect
        self.assertIn("program_audio_getter", inspect.signature(bs.BroadcastAudioMixer.__init__).parameters)


class FramingTests(unittest.TestCase):
    def test_framing_cadence(self):
        base = ShotVocabularyConfig()
        self.assertIs(bs.shot_config_for(base, "dynamic"), base)
        steady = bs.shot_config_for(base, "steady")
        self.assertGreaterEqual(steady.min_medium_dwell_seconds, 45.0)
        self.assertTrue(steady.enable_live_optical_shot_moves)
        still = bs.shot_config_for(base, "still")
        self.assertFalse(still.enable_live_optical_shot_moves, "a still program makes no live optical moves")
        self.assertGreater(still.min_medium_dwell_seconds, 1e6)
        self.assertEqual(still.optical_zoom_wide_pos, base.optical_zoom_wide_pos)

    def test_the_still_director_never_asks_for_a_closer_shot(self):
        from stage_director.cinematography import ShotDirector
        d = ShotDirector(config=bs.shot_config_for(ShotVocabularyConfig(), "still"), canvas_width=1920)
        from stage_director.geometry import BoundingBox
        moves = []
        for i in range(600):
            dv = d.step(monotonic_seconds=i * 0.5, tracking_state="tracking",
                        face_box=BoundingBox(900, 300, 120, 150), is_speaking=True, recent_speech_age_s=0.1,
                        utterance_just_committed=(i % 7 == 0))
            moves.append((dv.shot.value, dv.request_optical_move))
        self.assertFalse(any(m for _, m in moves), "no optical move in five minutes")
        self.assertNotIn("closeup", {s for s, _ in moves})

    def test_switching_to_still_returns_the_zoom_to_rest_once(self):
        calls = []
        f = SimpleNamespace(_program_framing="dynamic", _base_shot_cfg=ShotVocabularyConfig(),
                            shot_director=SimpleNamespace(config=None, reset=lambda **k: calls.append("reset")),
                            _active_optical_zoom_pos=14, ip=None, current_view_mode="stage")
        with unittest.mock.patch.object(bs, "log", lambda *a: None):
            bs.DirectorStream._apply_program_framing(f, "still", 5.0)
            bs.DirectorStream._apply_program_framing(f, "still", 6.0)
        self.assertEqual(f._active_optical_zoom_pos, 5)
        self.assertFalse(f.shot_director.config.enable_live_optical_shot_moves)
        self.assertEqual(calls, ["reset"], "applied once per change")
        with unittest.mock.patch.object(bs, "log", lambda *a: None):
            bs.DirectorStream._apply_program_framing(f, "dynamic", 7.0)
        self.assertIs(f.shot_director.config, f._base_shot_cfg)


class CueTests(unittest.TestCase):
    def rig(self):
        self.mono = Clock(1000.0)
        s = st.settings({"stage": {}})
        self.act = st.FakeActuator(self.mono)
        self.worker = st.CueWorker(self.act, self.mono, brightness=s["brightness"], volume=s["chime_volume"])
        self.m = st.StageManager(s, self.worker, mono=self.mono, wall=Clock(), audit=lambda *a, **k: None)
        return s

    def run_for(self, seconds, present=True, dbfs=-20.0):
        for _ in range(int(seconds * 10)):
            self.mono.t += 0.1
            self.m.tick(self.mono.t, True, present, dbfs, True)
            self.worker.step(self.mono.t)

    def test_no_cues_chimes_or_automatic_start_while_a_spoken_word_program_is_live(self):
        self.rig()
        for i, n in enumerate(("Reader", "Next")):
            self.m.apply("add", {"name": n, "minutes": 3})
            self.m.apply("checkin", {"booking": f"w{i + 1}"})
        self.m.apply("start", {})
        self.m.set_program_cues(False)
        self.run_for(20)
        self.assertEqual(self.m.timer, "armed", "no automatic comedy set start")
        self.m.apply("timer_start", {})
        self.run_for(240)
        self.assertEqual([e for e in self.act.events if e[1] in ("light", "chime")], [],
                         "no wrap-up light or chime in oration")
        self.assertIn("program", self.m.snapshot()["cue"].get("reason", "") + self.m._cue_reason)
        self.m.set_program_cues(True)
        self.run_for(30)
        self.assertTrue(any(e[1] == "chime" for e in self.act.events), "cues return with the comedy show")


class CaptionStyleTests(unittest.TestCase):
    def overlay(self, live_captions=None):
        import box2_captions as bc
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        cfg = d / "ticker.json"
        cfg.write_text(json.dumps({"live_captions": live_captions or {}}))
        engine = SimpleNamespace(enabled=True)
        return bc.LiveCaptionOverlay(engine, config_path=str(cfg), state_path=str(d / "state.json"),
                                     base_w=1280, base_h=720)

    def test_a_program_can_restyle_or_switch_off_captions_never_switch_them_on(self):
        o = self.overlay()
        o._reload_config_if_needed(100.0)
        base_font, base_fade = o.font_size, o.fade_after_silence_s
        o.set_program_style({"enabled": True, "font_scale": 1.2, "fade_after_silence_s": 3.5})
        o._reload_config_if_needed(100.1)
        self.assertEqual(o.font_size, round(base_font * 1.2))
        self.assertEqual(o.fade_after_silence_s, 3.5)
        self.assertTrue(o.enabled)
        o.set_program_style({"enabled": False})
        o._reload_config_if_needed(100.2)
        self.assertFalse(o.enabled)
        self.assertFalse(o.engine.enabled)
        o.set_program_style(None)
        o._reload_config_if_needed(100.3)
        self.assertEqual((o.font_size, o.fade_after_silence_s, o.enabled), (base_font, base_fade, True))
        off = self.overlay({"enabled": False})
        off.set_program_style({"enabled": True, "font_scale": 1.2})
        off._reload_config_if_needed(100.0)
        self.assertFalse(off.enabled, "the owner's switch wins")


class PreflightTests(unittest.TestCase):
    def test_preflight_lists_profiles_and_ignored_configuration(self):
        rows = bs._profiles_preflight({"camera_preset_roles": {"lectern": 17, "podium": 22},
                                       "programming": {"profiles": {"poetry": {"extends": "nope"}}}})
        self.assertEqual(rows[0][0], "INFO")
        self.assertIn("podium=22", rows[0][2])
        self.assertNotIn("piano", rows[0][2], "unavailable profiles are not listed as available")
        warns = " ".join(r[2] for r in rows if r[0] == "WARN")
        self.assertIn("privacy_preset_id", warns, "preset 17 is never a stage role")
        self.assertIn("poetry", warns)
        self.assertEqual(bs._profiles_preflight({})[1:], [], "the defaults need nothing")


try:
    from tools.jetson.tests.test_m2_authority_integration import AuthorityIntegrationBase, wait_for
except ImportError:  # run from tools/jetson
    from tests.test_m2_authority_integration import AuthorityIntegrationBase, wait_for  # type: ignore


class ServiceTests(AuthorityIntegrationBase):
    """The real stream service on fake camera, microphone and encoder (the M2 rig)."""

    def test_a_live_reading_in_the_running_service(self):
        store = bp.ProgramStore(self.home)
        cat = bp.load_catalog({})
        bp.select(store, cat, "scripture", "test")
        bp.set_fields(store, cat, {"speaker": "Ruth Example", "book": "John", "chapter": "3", "verses": "16-21",
                                   "rights": "public_domain", "notes": "PRIVATE-NOTE"}, "test")
        self.write_state(desired="on", view="stage")
        bp.begin(store, cat, "public", "test")
        s = self.start(self.cfg())
        self.assertTrue(wait_for(lambda: (s.stats.get("program") or {}).get("profile") == "scripture", 6.0),
                        s.stats.get("program"))
        self.assertEqual(s.stats["presentation"].get("profile"), "scripture")
        self.assertEqual(s._program_audio, {"music": "silence", "ads": False})
        self.assertFalse(s.stage_manager._program_cues, "no performer cues during a reading")
        self.assertEqual(s._program_framing, "still")
        self.assertTrue(wait_for(lambda: s.audio_mixer.stats.get("program_music_cap") == 0.0, 4.0),
                        s.audio_mixer.stats.get("program_music_cap"))
        self.assertNotIn("PRIVATE-NOTE", json.dumps(s.stats, default=str))
        self.write_state(view="private")
        self.assertTrue(wait_for(lambda: store.load()["live"] is None, 3.0), "the program leaves with the stage")
        self.assertTrue(wait_for(lambda: s.stats.get("program") is None and s._program_audio is None, 3.0))
        self.assertTrue(s.stage_manager._program_cues)
        ends = [e for e in self.audit() if e["event"] == "program_end"]
        self.assertEqual((ends[-1]["by"], ends[-1]["reason"]), ("stream service", "the room left the public stage"))
        self.assertNotIn("PRIVATE-NOTE", (self.home / "audit.jsonl").read_text())


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
