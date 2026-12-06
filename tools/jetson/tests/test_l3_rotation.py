"""L3 (Issue #11): house-programming rotation, the mode-aware ticker and the program guide.

* The sequencer is deterministic, follows the configured dwell, skips unavailable segments, advances at once
  when the segment on air becomes unavailable, honours a manual hold and the skip counter, and falls back
  to the house sign.
* The operating mode is not an input: standby, private and private rehearsal get the same rotation, the same
  ticker and the same guide.
* The ticker leads with the segment's own lines in house programming only; live and between-sets tickers are
  unchanged.
* Owner messages can be scoped to a segment; the guide is owner-written and broadcast-safe.
* layout.json is private (mode 600) and holds no capture or visibility state.
"""
import inspect
import json
import os
import shutil
import stat
import time
import unittest
from pathlib import Path

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_authority as ba  # noqa: E402
import box2_chessfeed as cf  # noqa: E402
import box2_layouts as L  # noqa: E402
import box2_presentation as bp  # noqa: E402

FX = Path(__file__).parent / "fixtures" / "chessheat"
ROT = [("house_sign", 300.0), ("chessheat_live", 240.0), ("chess_chill", 600.0), ("position_study", 180.0)]
ALL = {sid: True for sid, _ in ROT}
T0 = 1_800_000_000.0
HOUSE_MODES = (ba.OperatingMode.STANDBY, ba.OperatingMode.PRIVATE, ba.OperatingMode.PRIVATE_REHEARSAL)


def run(seq, times, rotation=ROT, available=ALL, hold=None, skip=0):
    return [seq.tick(t, rotation, available, hold, skip).segment for t in times]


class SequencerTests(unittest.TestCase):
    def test_dwell_order_and_determinism(self):
        times = [T0 + s for s in (0, 299, 300, 539, 540, 1139, 1140, 1319, 1320)]
        expect = ["house_sign", "house_sign", "chessheat_live", "chessheat_live", "chess_chill", "chess_chill",
                  "position_study", "position_study", "house_sign"]
        self.assertEqual(run(L.Sequencer(), times), expect)
        self.assertEqual(run(L.Sequencer(), times), expect, "same inputs, same programme")

    def test_unavailable_segments_are_skipped(self):
        avail = dict(ALL, chessheat_live=False, position_study=False)
        times = [T0, T0 + 300, T0 + 900, T0 + 1200]
        self.assertEqual(run(L.Sequencer(), times, available=avail),
                         ["house_sign", "chess_chill", "house_sign", "chess_chill"])

    def test_segment_going_unavailable_advances_at_once(self):
        seq = L.Sequencer()
        self.assertEqual(seq.tick(T0, ROT, ALL).segment, "house_sign")
        self.assertEqual(seq.tick(T0 + 300, ROT, ALL).segment, "chessheat_live")
        t = seq.tick(T0 + 310, ROT, dict(ALL, chessheat_live=False))  # the feed went stale mid-segment
        self.assertEqual((t.segment, t.why, t.since), ("chess_chill", "unavailable", T0 + 310))

    def test_nothing_available_falls_back_to_the_house_sign(self):
        rot = [("chessheat_live", 60.0), ("position_study", 60.0)]
        t = L.Sequencer().tick(T0, rot, {"chessheat_live": False, "position_study": False})
        self.assertEqual((t.segment, t.why), ("house_sign", "fallback"))

    def test_hold_and_release(self):
        seq = L.Sequencer()
        seq.tick(T0, ROT, ALL)
        t = seq.tick(T0 + 10, ROT, ALL, hold="chess_chill")
        self.assertEqual((t.segment, t.why, t.next_segment), ("chess_chill", "held", None))
        self.assertEqual(seq.tick(T0 + 5000, ROT, ALL, hold="chess_chill").segment, "chess_chill",
                         "a hold outlasts the dwell")
        # an unavailable held segment does not take the air; the rotation continues
        self.assertEqual(seq.tick(T0 + 5001, ROT, dict(ALL, chess_chill=False), hold="chess_chill").segment,
                         "position_study")
        # released: the rotation resumes after the held entry
        seq2 = L.Sequencer()
        seq2.tick(T0, ROT, ALL)
        seq2.tick(T0 + 10, ROT, ALL, hold="chess_chill")
        self.assertEqual(seq2.tick(T0 + 20, ROT, ALL).segment, "chess_chill")
        self.assertEqual(seq2.tick(T0 + 620, ROT, ALL).segment, "position_study")

    def test_skip_counter(self):
        seq = L.Sequencer()
        self.assertEqual(seq.tick(T0, ROT, ALL, skip=4).segment, "house_sign", "the first counter seen is not a skip")
        t = seq.tick(T0 + 5, ROT, ALL, skip=5)
        self.assertEqual((t.segment, t.why), ("chessheat_live", "skipped"))
        self.assertEqual(seq.tick(T0 + 6, ROT, ALL, skip=5).segment, "chessheat_live")

    def test_rotation_change_keeps_the_segment_on_air(self):
        seq = L.Sequencer()
        seq.tick(T0, ROT, ALL)
        seq.tick(T0 + 300, ROT, ALL)
        new = [("chessheat_live", 60.0), ("house_sign", 60.0)]
        self.assertEqual(seq.tick(T0 + 310, new, ALL).segment, "chessheat_live")
        self.assertEqual(seq.tick(T0 + 360, new, ALL).segment, "house_sign")

    def test_next_and_ends(self):
        t = L.Sequencer().tick(T0, ROT, ALL)
        self.assertEqual((t.next_segment, t.ends), ("chessheat_live", T0 + 300))

    def test_the_mode_is_not_an_input(self):
        for fn in (L.Sequencer.tick, L.segment_content, L.LayoutRuntime.update, L.LayoutRuntime.compose,
                   L.guide_lines, L.decorate_plan):
            params = set(inspect.signature(fn).parameters)
            self.assertFalse({"mode", "operating_mode", "authorities"} & params, fn.__qualname__)


class RotationParsingTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(L.parse_rotation("house_sign=300, chess_chill=600"),
                         [("house_sign", 300.0), ("chess_chill", 600.0)])
        for bad in ("house_sign", "nope=60", "house_sign=5", "house_sign=99999", "house_sign=abc", "",
                    ",".join(["house_sign=60"] * 9), [["house_sign"]], 7):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    L.parse_rotation(bad)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = L.LayoutStore(Path(sup.tmpdir(self)) / L.STATE_FILE)
        self.s = L.settings({"layouts": {"enabled": True}})

    def test_private_file_and_no_authority_state(self):
        self.store.hold("chess_chill", 30, "cli:owner", T0)
        self.store.guide_add("Open mic Sun-Sat 9 PM", "cli:owner", T0)
        mode = stat.S_IMODE(os.stat(self.store.path).st_mode)
        self.assertEqual(mode, 0o600)
        data = json.loads(self.store.path.read_text())
        self.assertEqual(set(data), {"hold", "guide"})
        text = json.dumps(data).lower()
        for word in ("mode", "public", "record", "capture", "camera", "stream"):
            self.assertNotIn(f'"{word}', text)

    def test_hold_expiry_and_release(self):
        self.store.hold("chess_chill", 30, "cli:owner", T0)
        self.assertEqual(self.store.effective(self.s, T0 + 60)["hold"]["segment"], "chess_chill")
        self.assertIsNone(self.store.effective(self.s, T0 + 1801)["hold"], "an expired hold is ignored")
        self.store.hold("chess_chill", None, "cli:owner", T0)
        self.assertEqual(self.store.effective(self.s, T0 + 10 ** 6)["hold"]["segment"], "chess_chill")
        self.assertTrue(self.store.release())
        self.assertIsNone(self.store.effective(self.s, T0)["hold"])
        for bad in (("nope", 10), ("chess_chill", 0.5), ("chess_chill", 721)):
            with self.assertRaises(ValueError):
                self.store.hold(bad[0], bad[1], "x", T0)

    def test_rotation_override_and_skip(self):
        self.assertFalse(self.store.effective(self.s, T0)["overridden"])
        self.store.set_rotation([("chess_chill", 120)])
        eff = self.store.effective(self.s, T0)
        self.assertEqual((eff["rotation"], eff["overridden"]), ([("chess_chill", 120.0)], True))
        self.store.set_rotation(None)
        self.assertEqual(self.store.effective(self.s, T0)["rotation"], ROT)
        self.assertEqual(self.store.skip(), 1)
        self.assertEqual(self.store.skip(), 2)
        with self.assertRaises(ValueError):
            self.store.set_rotation([("chess_chill", 5)])

    def test_guide_is_broadcast_safe(self):
        row = self.store.guide_add("Open mic “Sun–Sat” 9 PM: box2.yurrmom.com", "cli:owner", T0)
        self.assertEqual(row["text"], 'Open mic "Sun-Sat" 9 PM: box2.yurrmom.com')
        with self.assertRaises(ValueError):
            self.store.guide_add("see evil.example", "cli:owner", T0)
        with self.assertRaises(ValueError):
            self.store.guide_add("x" * 81, "cli:owner", T0)
        for i in range(L.MAX_GUIDE - 1):
            self.store.guide_add(f"line {i}", "cli:owner", T0)
        with self.assertRaises(ValueError):
            self.store.guide_add("one too many", "cli:owner", T0)
        self.assertTrue(self.store.guide_remove("1"))
        self.assertFalse(self.store.guide_remove("1"))

    def test_hand_edited_guide_is_rechecked(self):
        self.store.path.write_text(json.dumps({"guide": [{"id": "1", "text": "visit evil.example", "order": 1},
                                                         {"id": "2", "text": "Fridays 9 PM", "order": 2}]}))
        self.assertEqual([g["text"] for g in self.store.guide()], ["Fridays 9 PM"])


class TickerTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.tmpdir(self)
        d = Path(self.home) / "chessheat"
        d.mkdir()
        shutil.copy(FX / "real_attribution_startpos.json", d / "current.json")
        self.feed = cf.ChessFeed(self.home).poll(force=True)
        self.s = L.settings({"layouts": {"enabled": True}})
        self.sched = ba.ShowSchedule.from_config({})

    def plan(self, mode, stage=None, messages=()):
        now = time.time()
        return bp.plan(now, mode, stage, {"messages": ["Book stage time at box2.yurrmom.com"]}, {"jokes": []},
                       list(messages), self.sched)

    def test_house_ticker_leads_with_the_segment(self):
        now = time.time()
        c = L.segment_content("chessheat_live", self.s, self.feed, now, now)
        guide = L.guide_lines([{"text": "Fridays 9 PM"}], L.Tick("chessheat_live", now, "chess_chill", None, "rotation"),
                              now + 3600, now, self.sched.tz)
        p = L.decorate_plan(self.plan(ba.OperatingMode.STANDBY), c, guide)
        self.assertEqual(p.badge, "CHESSHEAT LIVE")
        self.assertTrue(p.messages[0].startswith("CHESSHEAT LIVE | White to move"))
        self.assertIn(cf.CAVEAT, p.messages[1])
        self.assertIn("NEXT LIVE SHOW: ", " ".join(p.messages))
        self.assertIn("COMING UP: CHESS & CHILL", p.messages)
        self.assertIn("GUIDE: Fridays 9 PM", p.messages)
        self.assertIn("Book stage time at box2.yurrmom.com", p.messages, "the house messages still run")
        for m in p.messages:
            self.assertEqual(m, bp.safe_text(m), "every ticker line is broadcast-safe")

    def test_live_and_between_tickers_are_unchanged(self):
        now = time.time()
        c = L.segment_content("chessheat_live", self.s, self.feed, now, now)
        for stage in (bp.StageView("performing", "Ana", 30, 600), bp.StageView("between", next_performer="Bo")):
            p = self.plan(ba.OperatingMode.PUBLIC_STAGE, stage)
            self.assertIs(L.decorate_plan(p, c, ["GUIDE: x"]), p)

    def test_house_modes_get_the_same_ticker(self):
        now = time.time()
        c = L.segment_content("chessheat_live", self.s, self.feed, now, now)
        plans = [L.decorate_plan(self.plan(m), c, ["GUIDE: x"]) for m in HOUSE_MODES]
        for p in plans[1:]:
            self.assertEqual((p.badge, p.messages, p.phase), (plans[0].badge, plans[0].messages, plans[0].phase))

    def test_held_segment_has_no_coming_up_line(self):
        now = time.time()
        g = L.guide_lines([], L.Tick("chess_chill", now, None, None, "held"), None, now, self.sched.tz)
        self.assertEqual(g, [])

    def test_unavailable_content_leaves_the_plan(self):
        p = self.plan(ba.OperatingMode.PRIVATE)
        c = L.Content("chessheat_live", L.CHESS_FIRST, False, "no feed")
        self.assertIs(L.decorate_plan(p, c, ["GUIDE: x"]), p)


class SegmentMessageTests(unittest.TestCase):
    def test_segment_scoped_messages(self):
        store = bp.MessageStore(Path(sup.tmpdir(self)) / "messages.json")
        store.add("Chess night Thursday", segments=("chess_chill",), now=T0)
        store.add("Always on", now=T0)
        self.assertEqual(store.active(T0, bp.HOUSE, segment="chess_chill"), ["Chess night Thursday", "Always on"])
        self.assertEqual(store.active(T0, bp.HOUSE, segment="house_sign"), ["Always on"])
        self.assertEqual(store.active(T0, bp.HOUSE), ["Always on"], "layouts off: scoped lines never show")
        self.assertEqual(store.active(T0, bp.LIVE, segment="chess_chill"), ["Always on"],
                         "segment lines never run under a set")


class RuntimeRotationTests(unittest.TestCase):
    def test_runtime_rotates_and_reacts_to_a_stale_feed(self):
        home = Path(sup.tmpdir(self))
        d = home / "chessheat"
        d.mkdir()
        cur = d / "current.json"
        shutil.copy(FX / "real_attribution_startpos.json", cur)
        now = time.time()
        os.utime(cur, (now, now))
        cfg = {"layouts": {"enabled": True, "rotation": [["house_sign", 60], ["chessheat_live", 300]],
                           "chessheat": {"stale_after_s": 120, "drop_after_s": 300, "poll_s": 1}}}
        rt = L.LayoutRuntime(home, cfg, 640, 360, 55)
        tz = ba.ShowSchedule.from_config({}).tz
        self.assertEqual(rt.update(now, None, tz).segment, "house_sign")
        c = rt.update(now + 61, None, tz)
        self.assertEqual((c.segment, c.badge), ("chessheat_live", "CHESSHEAT LIVE"))
        c = rt.update(now + 130, None, tz)  # 130 s since the record was written: stale, never "live"
        self.assertEqual((c.segment, c.badge), ("chessheat_live", "CHESSHEAT"))
        self.assertEqual(rt.update(now + 301, None, tz).segment, "house_sign", "expired: off the air at once")
        st = rt.status()
        self.assertEqual(st["feed"]["status"], "expired")
        self.assertEqual(st["segment"], "house_sign")
        rt.store.hold("chessheat_live", 10, "cli:owner", now)
        self.assertEqual(rt.update(now + 303, None, tz).segment, "house_sign",
                         "a hold cannot put an expired record on air")


if __name__ == "__main__":
    unittest.main()
