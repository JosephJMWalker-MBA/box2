"""L5 (Issue #11): the adaptive layouts inside the stream.

* With layouts off (the default) the stream is unchanged: the same plan, no layout stats, the legacy ChessHeat
  card as before.
* With layouts on, house programming is decorated and composed. Standby, private and private rehearsal get the
  same plan and the same segment: the operating mode is not an input.
* A live set or reading keeps the stage-first plan untouched.
* The between-sets composition is chosen only between sets on the public stage, and only when enabled.
* Chess & Chill asks for BOX 2's own instrumental beds, only in house programming and never over a program's
  own sound policy.
* The exterior picture-in-picture goes on the base canvas only for a composition that asks for it.
* Any failure leaves the plan and the frame as they were without layouts.
* In the real stream (fake cameras), private mode with layouts on still never shows a room pixel or opens the room
  camera, and the legacy self-play engine worker is not started.
"""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

try:
    from tools.jetson.tests import m5_support as sup  # noqa: F401  (puts tools/jetson on sys.path)
    from tools.jetson.tests import test_m2_authority_integration as m2
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore  # noqa: F401
    from tests import test_m2_authority_integration as m2  # type: ignore

import box2_authority as ba  # noqa: E402
import box2_layouts as L  # noqa: E402
import box2_presentation as pr  # noqa: E402
import box2_stream as bs  # noqa: E402

M = ba.OperatingMode
HOUSE_MODES = (M.STANDBY, M.PRIVATE, M.PRIVATE_REHEARSAL)
FX = Path(__file__).parent / "fixtures" / "chessheat"
W, H, TOP = 640, 360, 55


def install_feed(home):
    d = Path(home) / "chessheat"
    (d / "library").mkdir(parents=True, exist_ok=True)
    shutil.copy(FX / "real_attribution_startpos.json", d / "current.json")
    shutil.copy(FX / "real_paired_e2e4.json", d / "library" / "e2e4.json")
    shutil.copy(FX / "synthetic_studies.json", d / "studies.json")


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="box2-l5-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        install_feed(self.home)

    def runtime(self, enabled=True, rotation=(("chess_chill", 600), ("house_sign", 300)), **extra):
        cfg = {"layouts": dict({"enabled": enabled, "rotation": [list(r) for r in rotation]}, **extra)}
        return L.LayoutRuntime(self.home, cfg, W, H, TOP)

    def fake(self, mode, layouts=None, stage=None, program_audio=None):
        store = pr.MessageStore(self.home / "messages.json")
        if not store.load():
            store.add("House note", phases=["house"], end=4.1e9 - 1, now=1.7e9)
            store.add("Chill only line", phases=["house"], end=4.1e9 - 1, now=1.7e9, segments=["chess_chill"])
            store.add("Comedy plug", phases=["live"], end=4.1e9 - 1, now=1.7e9)
        f = SimpleNamespace(
            _plan=None, _plan_mono=-1e9, _plan_error_logged=False, current_mode=mode, schedule=ba.ShowSchedule(),
            ticker=bs.TickerOverlay(config_path=str(self.home / "none.json"), jokes_path=str(self.home / "none.json")),
            countdown_overlay=bs.ShowtimeCountdownOverlay(), presenter_messages=store, presentation_settings={},
            stats={}, program_runtime=bs.box2_profiles.ProgramRuntime(self.home), _program_audio=None,
            _is_performer_framed=False, _between_content=None, _layout_error_logged=False, cam2_overlay=None,
            authorities=SimpleNamespace(exterior_camera=False))
        if layouts is not None:
            f.layouts = layouts
        view = stage or pr.StageView("performing", "Jo Q", elapsed_s=60, allotted_s=600)
        f._stage_view = lambda: view
        f._apply_program = lambda program, mono: setattr(f, "_program_audio", program_audio)
        f._apply_layouts = lambda *a: bs.DirectorStream._apply_layouts(f, *a)
        return f

    def plan(self, f, mono=10.0):
        return bs.DirectorStream._update_plan(f, mono)


class PlanTests(Base):
    def test_layouts_off_leave_the_stream_unchanged(self):
        for mode in HOUSE_MODES + (M.PUBLIC_STAGE,):
            plain = self.fake(mode)
            off = self.fake(mode, layouts=self.runtime(enabled=False))
            self.assertEqual(self.plan(off).as_dict(), self.plan(plain).as_dict(), mode)
            self.assertNotIn("layout", off.stats)
            self.assertIsNone(off._program_audio)
            self.assertIsNone(off._between_content)
        self.assertNotIn("Chill only line", self.plan(self.fake(M.STANDBY)).messages,
                         "a segment line never shows without its segment")

    def test_house_modes_get_the_same_plan_and_segment(self):
        plans, segments, lines = [], [], []
        for mode in HOUSE_MODES:
            f = self.fake(mode, layouts=self.runtime())
            p = self.plan(f)
            self.assertEqual(p.phase, pr.HOUSE)
            plans.append(p.as_dict())
            lines.append(list(p.messages))
            segments.append((f.stats["layout"]["segment"], f.stats["layout"]["content"]))
        self.assertEqual(plans[1], plans[0], "private looks like standby")
        self.assertEqual(plans[2], plans[0], "a private rehearsal is invisible to viewers")
        self.assertEqual(segments, [segments[0]] * 3)
        self.assertEqual(segments[0][0], "chess_chill")
        self.assertEqual(lines, [lines[0]] * 3)
        self.assertEqual(lines[0][0], "CHESS & CHILL | White to move", "the ticker leads with the segment")

    def test_segment_lines_follow_the_segment_on_air(self):
        rt = self.runtime()
        f = self.fake(M.PRIVATE, layouts=rt)
        self.plan(f, 10.0)
        p = self.plan(f, 11.0)  # the segment chosen on the previous tick scopes the owner's lines
        self.assertIn("Chill only line", p.messages)
        self.assertIn("House note", p.messages)
        rt2 = self.runtime(rotation=(("house_sign", 300), ("chess_chill", 600)))
        f2 = self.fake(M.PRIVATE, layouts=rt2)
        self.plan(f2, 10.0)
        self.assertNotIn("Chill only line", self.plan(f2, 11.0).messages)

    def test_a_live_set_keeps_the_stage_first_plan(self):
        for mode in (M.PUBLIC_STAGE, M.PUBLIC_REHEARSAL):
            plain = self.plan(self.fake(mode))
            f = self.fake(mode, layouts=self.runtime(between_sets=True))
            p = self.plan(f)
            on = p.as_dict()
            self.assertEqual(on, plain.as_dict(), mode)
            self.assertEqual(list(p.messages), list(plain.messages))
            self.assertEqual(on["phase"], pr.LIVE)
            self.assertIsNone(f._between_content, "nothing is composed over a set")
            self.assertIsNone(f._program_audio, "the set's sound is the show's own")
            self.assertIn("Comedy plug", p.messages)
            self.assertNotIn("Chill only line", p.messages)

    def test_between_sets_only_when_enabled_and_between(self):
        between = pr.StageView("between", next_performer="Jo Q", promos=["Album out Friday"])
        f = self.fake(M.PUBLIC_STAGE, layouts=self.runtime(between_sets=True), stage=between)
        p = self.plan(f)
        self.assertEqual(p.phase, pr.BETWEEN)
        self.assertIsNotNone(f._between_content)
        self.assertEqual(f._between_content.composition, L.BETWEEN_SETS)
        off = self.fake(M.PUBLIC_STAGE, layouts=self.runtime(), stage=between)
        self.plan(off)
        self.assertIsNone(off._between_content, "between_sets is off by default")
        self.assertEqual(self.plan(off).as_dict(), self.plan(self.fake(M.PUBLIC_STAGE, stage=between)).as_dict(),
                         "the between-sets ticker is unchanged")

    def test_chess_and_chill_asks_for_beds_only_in_house_and_never_over_a_program(self):
        f = self.fake(M.PRIVATE, layouts=self.runtime())
        self.plan(f)
        self.assertEqual(f._program_audio, {"music": "beds"})
        self.assertEqual(bs.program_music_policy(f._program_audio), (1.0, True), "own instrumental beds only")
        sign = self.fake(M.PRIVATE, layouts=self.runtime(rotation=(("house_sign", 300),)))
        self.plan(sign)
        self.assertIsNone(sign._program_audio, "other segments keep the normal house music")
        own = self.fake(M.PRIVATE, layouts=self.runtime(), program_audio={"music": "silence"})
        self.plan(own)
        self.assertEqual(own._program_audio, {"music": "silence"}, "an existing policy always wins")

    def test_a_layout_failure_leaves_the_plan_as_without_layouts(self):
        rt = self.runtime()
        rt.update = mock.Mock(side_effect=RuntimeError("disk"))
        f = self.fake(M.PRIVATE, layouts=rt)
        with mock.patch.object(bs, "log") as log:
            p = self.plan(f)
            self.plan(f, 20.0)
        self.assertEqual(p.as_dict(), self.plan(self.fake(M.PRIVATE)).as_dict())
        self.assertTrue(f._layout_error_logged)
        self.assertEqual(len([c for c in log.call_args_list if "Layouts failed" in str(c)]), 1, "logged once")
        self.assertIsNone(f._between_content)
        self.assertIsNone(f._program_audio)


class FrameTests(Base):
    def house(self, segment_rotation, mode=M.PRIVATE):
        f = self.fake(mode, layouts=self.runtime(rotation=segment_rotation))
        self.plan(f)
        return f

    def test_the_exterior_pip_goes_on_the_base_only_when_the_composition_asks(self):
        self.assertTrue(bs.DirectorStream._layout_base_pip(self.fake(M.PRIVATE)), "no layouts: as before")
        self.assertTrue(bs.DirectorStream._layout_base_pip(self.house((("house_sign", 300),))))
        self.assertFalse(bs.DirectorStream._layout_base_pip(self.house((("chessheat_live", 300),))))
        live = self.fake(M.PUBLIC_STAGE, layouts=self.runtime(rotation=(("chessheat_live", 300),)))
        self.plan(live)
        self.assertTrue(bs.DirectorStream._layout_base_pip(live), "a set keeps its usual picture")

    def test_house_composition_replaces_the_canvas_and_live_frames_are_untouched(self):
        base = np.full((H, W, 3), 30, np.uint8)
        f = self.house((("chessheat_live", 300),))
        out = bs.DirectorStream._compose_house(f, base, 100.0, True)
        self.assertEqual(out.shape, base.shape)
        self.assertGreater(int(np.abs(out.astype(int) - 30).sum()), 0, "the board is drawn")
        live = self.fake(M.PUBLIC_STAGE, layouts=self.runtime(rotation=(("chessheat_live", 300),)))
        self.plan(live)
        self.assertIs(bs.DirectorStream._compose_house(live, base, 100.0, False), base)
        self.assertIs(bs.DirectorStream._compose_house(self.fake(M.PRIVATE), base, 100.0, True), base)

    def test_private_and_private_rehearsal_frames_are_identical(self):
        base = np.full((H, W, 3), 22, np.uint8)
        frames = []
        for mode in (M.PRIVATE, M.PRIVATE_REHEARSAL, M.STANDBY):
            f = self.house((("chessheat_live", 300),), mode)
            frames.append(bs.DirectorStream._compose_house(f, base.copy(), 100.0, True))
        self.assertTrue(np.array_equal(frames[0], frames[1]))
        self.assertTrue(np.array_equal(frames[0], frames[2]), "the same canvas gives the same frame in any mode")

    def test_a_composition_failure_shows_the_safe_canvas(self):
        base = np.full((H, W, 3), 22, np.uint8)
        f = self.house((("chessheat_live", 300),))
        with mock.patch.object(L.Composer, "render", side_effect=RuntimeError("boom")), \
                mock.patch.object(bs, "log"):
            out = bs.DirectorStream._compose_house(f, base, 100.0, True)
        self.assertTrue(np.array_equal(out, base))
        self.assertTrue(f._layout_error_logged)


class StreamTests(m2.AuthorityIntegrationBase):
    """The real DirectorStream with fake cameras (the M2 rig): red pixels are the room camera."""

    def cfg_layouts(self, **extra):
        install_feed(self.home)
        return self.cfg(layouts={"enabled": True, "rotation": [["chessheat_live", 300], ["house_sign", 300]]},
                        chessheat_enabled=True, **extra)

    def test_private_with_layouts_never_shows_the_room_and_starts_no_legacy_engine(self):
        self.write_state(desired="on", view="private")
        with mock.patch.object(self.bs.box2_chessheat, "ChessHeatLiveOverlay",
                               wraps=self.bs.box2_chessheat.ChessHeatLiveOverlay) as legacy:
            s = self.start(self.cfg_layouts())
        self.assertFalse(legacy.call_args.kwargs["start_worker"], "the ChessHeat feed replaces the self-play card")
        self.assertTrue(m2.wait_for(lambda: (s.stats.get("layout") or {}).get("segment") == "chessheat_live", 4.0),
                        s.stats.get("layout"))
        time.sleep(2.0)
        self.assertEqual(self.rig.room_opens(), [], "room camera opened in PRIVATE")
        self.assertEqual(self.rig.mic_opens, [], "room microphone opened in PRIVATE")
        frames = self.frames_after(0)
        self.assertGreaterEqual(len(frames), 20, "broadcast output must continue")
        self.assertTrue(all(red < 0.01 for red in frames), "room pixels reached the output in PRIVATE")
        self.assertLess(self.max_gap(), m2.MAX_GAP_S)
        lay = s.stats["layout"]
        self.assertEqual((lay["errors"], lay["feed"]["status"]), (0, "live"))

    def test_layouts_off_start_the_legacy_card_as_before(self):
        self.write_state(desired="on", view="private")
        with mock.patch.object(self.bs.box2_chessheat, "ChessHeatLiveOverlay",
                               wraps=self.bs.box2_chessheat.ChessHeatLiveOverlay) as legacy:
            s = self.start(self.cfg(chessheat_enabled=True))
        self.assertTrue(legacy.call_args.kwargs["start_worker"])
        time.sleep(1.5)
        self.assertNotIn("layout", s.stats)
        self.assertEqual(self.rig.room_opens(), [])

    def test_a_public_stage_keeps_the_room_picture_with_layouts_on(self):
        self.write_state(desired="on", view="stage")
        s = self.start(self.cfg_layouts(), exterior=False)
        self.assertTrue(m2.wait_for(lambda: any(r > 0.5 for r in self.frames_after(0)), 4.0),
                        "the stage picture is on air as before")
        time.sleep(1.0)
        late = self.frames_after(time.monotonic() - 0.8)
        self.assertTrue(late and all(r > 0.5 for r in late), "nothing is composed over the stage")
        self.assertEqual(s.current_mode.value, "public_stage")


if __name__ == "__main__":
    unittest.main()
