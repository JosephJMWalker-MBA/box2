"""Program engine: shared clock, schedule, controls, revocation and concealment (fake clock)."""
from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from tools.program_engine import engine as E
from tools.program_engine import plan as P
from tools.program_engine.display import RecordingDisplay, StageDisplayDriver
from tools.program_engine.testcards import make_package

PUBLIC = E.Context("public_stage", "stage")
STANDBY = E.Context("standby", "standby")
PRIVATE = E.Context("private", "private")
OFF_VIEW = E.Context("public_stage", "privacy")      # public mode, but the stage is not on air


class EngineBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        src = make_package(Path(cls.tmp.name) / "src", show_date="2026-12-18", items=15, news=6)
        cls.plan, _ = P.install(src, Path(cls.tmp.name) / "programs")
        cls.t2100 = cls.plan.local_instant("21:00")
        cls.sched = E.Schedule()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def fresh(self):
        return E.initial_state("gen-1")

    def do(self, s, cmd, now, ctx=PUBLIC, arg=None, source="cli"):
        return E.apply(s, self.plan, cmd, now, ctx, source, arg)[0]

    def see(self, s, now):
        return E.resolve(s, self.plan, now)


class TimelineTests(EngineBase):
    def test_item_and_phase_at_the_boundaries(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="roasts")
        expect = [(0, "RO-01", "card"), (2.999, "RO-01", "card"), (3.0, "RO-01", "image"),
                  (119.999, "RO-01", "image"), (120.0, "RO-02", "card"), (123.0, "RO-02", "image"),
                  (1680.0, "RO-15", "card"), (1799.999, "RO-15", "image")]
        for dt, item, phase in expect:
            p = self.see(s, t0 + dt)
            self.assertEqual((p.visible, p.item, p.phase), (True, item, phase), dt)
            self.assertEqual(p.asset, f"media/ro/{'card' if phase == 'card' else ''}{item[-2:]}.jpg")
            self.assertEqual(p.asset_sha256, self.plan.hashes[p.asset])
        self.assertFalse(self.see(s, t0 + 1800.0).visible)
        self.assertEqual(self.see(s, t0 + 10).changes_at, round(t0 + 120.0, 3))
        self.assertEqual(self.see(s, t0 + 1).changes_at, round(t0 + 3.0, 3))

    def test_every_surface_computes_the_same_picture(self):
        """The renderer and a stage display resolve independently from the same state and time."""
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="picture-this")
        stored = json.loads(json.dumps(s))          # what a second process would read from state.json
        for k in range(0, 1800 * 4, 7):
            now = t0 + k / 4.0
            self.assertEqual(self.see(s, now), E.resolve(stored, self.plan, now))

    def test_never_shows_a_later_item(self):
        """No advance preview: the only asset ever returned is the current item's card or image."""
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="picture-this")
        deck = self.plan.decks["picture-this"]
        for k in range(0, 1800 * 2):
            pos = k / 2.0
            p = self.see(s, t0 + pos)
            it = deck.items[int(pos // 120)]
            self.assertIn(p.asset, (it.card, it.image))
            self.assertEqual(p.asset, it.card if pos % 120 < 3 else it.image)

    def test_hold_resume_next_prev(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="roasts")
        s = self.do(s, "hold", t0 + 130)                       # RO-02, 10 s in
        self.assertEqual(self.see(s, t0 + 900).item, "RO-02")   # held: time does not move it
        self.assertIsNone(self.see(s, t0 + 900).changes_at)
        with self.assertRaises(E.CommandRefused):
            self.do(s, "hold", t0 + 900)
        s = self.do(s, "resume", t0 + 900)
        self.assertEqual(E.position(s, t0 + 910), 140.0)
        s = self.do(s, "next", t0 + 910)
        self.assertEqual((self.see(s, t0 + 910).item, self.see(s, t0 + 910).phase), ("RO-03", "card"))
        s = self.do(s, "prev", t0 + 912)                       # 2 s in: back one
        self.assertEqual(self.see(s, t0 + 912).item, "RO-02")
        s = self.do(s, "prev", t0 + 920)                       # 8 s in: restart this one
        self.assertEqual((self.see(s, t0 + 920).item, E.position(s, t0 + 920)), ("RO-02", 120.0))
        s = self.do(s, "start", t0 + 1000, arg="roasts")
        s = self.do(s, "prev", t0 + 1001)                      # first prompt: restarts it
        self.assertEqual(E.position(s, t0 + 1001), 0.0)
        s = E.apply(s, self.plan, "start", t0 + 1002, PUBLIC, "cli", "roasts")[0]
        s["timeline"]["position_s"] = 1700.0
        with self.assertRaises(E.CommandRefused) as cm:
            self.do(s, "next", t0 + 1003)
        self.assertIn("last prompt", str(cm.exception))

    def test_hide_holds_and_resume_brings_it_back_where_it_was(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="roasts")
        s = self.do(s, "hide", t0 + 250)
        self.assertFalse(self.see(s, t0 + 260).visible)
        s = self.do(s, "resume", t0 + 400)
        self.assertEqual((self.see(s, t0 + 400).item, E.position(s, t0 + 400)), ("RO-03", 250.0))

    def test_skip_and_end(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="newsroom")
        s = self.do(s, "skip", t0 + 1)
        self.assertEqual((s["segment"], self.see(s, t0 + 1).item), ("roasts", "RO-01"))
        s = self.do(s, "skip", t0 + 2)
        self.assertEqual((s["segment"], self.see(s, t0 + 2).item), ("picture-this", "PT-01"))
        s = self.do(s, "skip", t0 + 3)
        self.assertEqual(s["segment"], "idle")
        with self.assertRaises(E.CommandRefused):
            self.do(s, "skip", t0 + 4)
        s = self.do(self.do(s, "start", t0 + 5, arg="roasts"), "end", t0 + 6)
        self.assertEqual((s["segment"], s["timeline"], self.see(s, t0 + 6).visible), ("idle", None, False))

    def test_newsroom_graphics(self):
        t0 = self.t2100
        s = self.fresh()
        with self.assertRaises(E.CommandRefused):
            self.do(s, "news", t0, arg=2)                     # only during the Newsroom
        s = self.do(s, "start", t0, arg="newsroom")
        self.assertFalse(self.see(s, t0).visible)              # camera only until a graphic is cued
        s = self.do(s, "news", t0 + 60, arg=3)
        p = self.see(s, t0 + 61)
        self.assertEqual((p.visible, p.item, p.phase, p.changes_at), (True, "NEWS-03", "still", None))
        self.assertEqual(p.label, "Illustration · fictional · AI-generated")
        with self.assertRaises(E.CommandRefused) as cm:
            self.do(s, "news", t0 + 62, arg=7)                 # only 6 this week
        self.assertIn("no graphic 07", str(cm.exception))
        s = self.do(s, "news", t0 + 63, arg="clear")
        self.assertFalse(self.see(s, t0 + 63).visible)
        s = self.do(self.do(s, "news", t0 + 64, arg=1), "start", t0 + 65, arg="roasts")
        self.assertEqual(s["news"], 0)

    def test_timeline_changes_are_exact(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0 + 0.123, arg="roasts")
        recs = E.timeline_changes(s, self.plan, t0, t0 + 1800.5)
        self.assertEqual(len(recs), 31)                        # 15 cards, 15 images, cleared
        self.assertEqual(recs[0]["t"], round(t0 + 0.123, 3))
        rec7 = [r for r in recs if r.get("item") == "RO-07" and r.get("phase") == "image"][0]
        self.assertEqual(rec7["t"], round(t0 + 0.123 + 6 * 120 + 3, 3))
        self.assertEqual(recs[-1]["event"], "cleared")
        self.assertEqual(E.timeline_changes(s, self.plan, t0 + 10, t0 + 100), [])


class ScheduleTests(EngineBase):
    def run_show(self, ctx_at, start, stop, s=None, step=0.25, commands=()):
        """Tick at 4 Hz from `start` to `stop`; ctx_at(t) gives the context; commands: (t, cmd, arg)."""
        s = s or self.fresh()
        recs, pending = [], sorted(commands)
        n = int(round((stop - start) / step))
        for k in range(n + 1):
            now = start + k * step
            while pending and pending[0][0] <= now:
                _, cmd, arg = pending.pop(0)
                s, r = E.apply(s, self.plan, cmd, now, ctx_at(now), "cli", arg)
                recs += r
            s, r = E.tick(s, self.plan, self.sched, now, ctx_at(now))
            recs += r
        return s, recs

    def test_a_whole_friday(self):
        t = self.plan.local_instant
        ctx = lambda now: STANDBY if now < t("21:00") + 5 else PUBLIC          # the show starts 5 s late
        s, recs = self.run_show(ctx, t("20:45"), t("22:20"),
                                commands=[(t("20:45"), "arm", 240), (t("21:05"), "news", 3), (t("21:08"), "news", "clear")])
        started = [(r["t"], r.get("how"), r["segment"]) for r in recs if r["event"] in ("segment_started", "program_ended")]
        roasts_at = t("21:15")
        self.assertEqual(started, [
            (round(t("21:00") + 5, 3), "scheduled", "newsroom"),
            (round(roasts_at, 3), "scheduled", "roasts"),
            (round(roasts_at + 1800, 3), "roasts ended", "picture-this"),
            (round(roasts_at + 3600, 3), "picture-this ended", "idle"),
        ])
        self.assertEqual(s["segment"], "idle")                                 # back to autonomous programming
        self.assertIsNone(s["armed_until"])
        self.assertFalse(self.see(s, t("22:20")).visible)
        self.assertEqual(s["fired"], {"newsroom": "fired", "roasts": "fired"})

    def test_nothing_happens_unarmed(self):
        t = self.plan.local_instant
        s, recs = self.run_show(lambda now: PUBLIC, t("20:55"), t("21:20"))
        self.assertEqual((s["segment"], recs), ("idle", []))

    def test_a_manual_change_is_never_undone(self):
        t = self.plan.local_instant
        s, recs = self.run_show(lambda now: PUBLIC, t("20:59"), t("21:18"),
                                commands=[(t("20:59"), "arm", 60), (t("21:10"), "start", "roasts")])
        self.assertEqual(s["segment"], "roasts")
        self.assertEqual(self.see(s, t("21:18")).item, "RO-05")                # still timed from 21:10
        self.assertEqual(s["fired"], {"newsroom": "fired", "roasts": "missed"})
        missed = [r for r in recs if r["event"] == "schedule_missed"][0]
        self.assertIn("on air was roasts (expected newsroom)", missed["reason"])

    def test_a_late_show_misses_its_steps_and_starts_nothing_by_itself(self):
        t = self.plan.local_instant
        ctx = lambda now: STANDBY if now < t("21:16") else PUBLIC
        s, recs = self.run_show(ctx, t("20:50"), t("21:20"), commands=[(t("20:50"), "arm", 60)])
        self.assertEqual(s["segment"], "idle")
        self.assertEqual(s["fired"], {"newsroom": "missed", "roasts": "missed"})

    def test_the_next_deck_starts_at_the_exact_end_whatever_the_tick_lag(self):
        t0 = self.t2100
        s = self.do(self.do(self.fresh(), "arm", t0, PUBLIC, 120), "start", t0 + 0.4, arg="roasts")
        s, recs = E.tick(s, self.plan, self.sched, t0 + 0.4 + 1800 + 1.7, PUBLIC)    # 1.7 s late
        self.assertEqual(recs[0]["at"], round(t0 + 1800.4, 3))
        self.assertEqual(s["timeline"]["anchor_epoch"], round(t0 + 1800.4, 3))
        p = self.see(s, t0 + 1800.4 + 3.0)
        self.assertEqual((p.item, p.phase), ("PT-01", "image"))                   # on the shared clock

    def test_deck_end_unarmed_clears_the_panel_and_starts_nothing(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="roasts")
        s, recs = E.tick(s, self.plan, self.sched, t0 + 1801, PUBLIC)
        self.assertEqual(s["segment"], "roasts")
        self.assertFalse(self.see(s, t0 + 1801).visible)
        self.assertEqual(recs[0]["event"], "deck_ended")
        self.assertEqual(E.tick(s, self.plan, self.sched, t0 + 1900, PUBLIC)[1], [])

    def test_arming_rules(self):
        t = self.plan.local_instant
        s = self.fresh()
        for minutes in (0, 241, True, "60"):
            with self.assertRaises(E.CommandRefused):
                self.do(s, "arm", t("20:45"), STANDBY, minutes)
        with self.assertRaises(E.CommandRefused):
            self.do(s, "arm", t("20:45"), PRIVATE, 60)
        with self.assertRaises(E.CommandRefused) as cm:
            self.do(s, "arm", t("20:45") - 86400, STANDBY, 60)  # last week's package
        self.assertIn("this package is for 2026-12-18", str(cm.exception))
        s = self.do(s, "arm", t("20:45"), STANDBY, 30)
        s, _ = E.tick(s, self.plan, self.sched, t("21:00"), PUBLIC)        # standby -> public keeps it armed
        self.assertIsNotNone(s["armed_until"])
        s, recs = E.tick(s, self.plan, self.sched, t("21:15"), PUBLIC)     # 30 minutes later
        self.assertIsNone(s["armed_until"])
        self.assertIn({"event": "disarmed", "reason": "expired"},
                      [{k: r[k] for k in ("event", "reason") if k in r} for r in recs])
        s = self.do(s, "arm", t("21:20"), PUBLIC, 60)
        s, recs = E.tick(s, self.plan, self.sched, t("21:21"), E.Context("off", "private"))
        self.assertIsNone(s["armed_until"])

    def test_schedule_validation(self):
        for bad in (dict(newsroom="9pm"), dict(newsroom="21:15", roasts="21:00"), dict(window_s=5),
                    dict(roasts="24:00")):
            with self.assertRaises(E.CommandRefused):
                E.Schedule(**bad)


class RevocationTests(EngineBase):
    def test_leaving_the_stage_hides_holds_and_disarms_with_no_automatic_return(self):
        t0 = self.t2100
        s = self.do(self.do(self.fresh(), "arm", t0, PUBLIC, 120), "start", t0, arg="roasts")
        s, _ = E.tick(s, self.plan, self.sched, t0 + 1, PUBLIC)
        s, recs = E.tick(s, self.plan, self.sched, t0 + 250, OFF_VIEW)      # privacy cut during RO-03
        self.assertEqual(recs[0]["event"], "presentation_lost")
        self.assertTrue(s["hidden"])
        self.assertIsNone(s["armed_until"])
        self.assertEqual(s["timeline"]["state"], "paused")
        for later in (300, 900, 2000):                                     # back on stage: still hidden
            s, _ = E.tick(s, self.plan, self.sched, t0 + later, PUBLIC)
            self.assertFalse(self.see(s, t0 + later).visible)
        s = self.do(s, "resume", t0 + 2000)
        self.assertEqual((self.see(s, t0 + 2000).item, E.position(s, t0 + 2000)), ("RO-03", 250.0))

    def test_the_renderer_gate_hides_at_once_and_never_brings_a_showing_back(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="roasts")
        gate = E.PresentationGate()
        p = self.see(s, t0 + 1)
        self.assertEqual(gate.update(p, PUBLIC), (True, False))
        self.assertEqual(gate.update(p, OFF_VIEW), (False, True))           # this very frame
        self.assertEqual(gate.update(p, PRIVATE), (False, False))
        self.assertEqual(gate.update(self.see(s, t0 + 200), PUBLIC), (False, False))   # same seq: stays off
        s = self.do(s, "next", t0 + 201)                                         # a new command
        self.assertEqual(gate.update(self.see(s, t0 + 201), PUBLIC), (True, False))

    def test_never_shown_in_standby_or_private(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="roasts")
        gate = E.PresentationGate()
        for ctx in (STANDBY, PRIVATE, OFF_VIEW, E.Context("private_rehearsal", "stage"),
                    E.Context("something_new", "stage")):
            self.assertEqual(gate.update(self.see(s, t0 + 1), ctx)[0], False, ctx)
        self.assertEqual(gate.update(self.see(s, t0 + 1), PUBLIC)[0], True)  # never shown before: allowed

    def test_followers_ignore_stale_and_out_of_order_states(self):
        f = E.Follower()
        s1 = self.do(self.fresh(), "start", self.t2100, arg="roasts")
        s2 = self.do(s1, "hold", self.t2100 + 5)
        self.assertTrue(f.accept(s2))
        self.assertFalse(f.accept(s1))
        self.assertFalse(f.accept(s2))
        fresh = dict(E.initial_state("gen-2"), seq=0)
        self.assertTrue(f.accept(fresh))                                   # a new store is taken
        self.assertFalse(f.accept({"seq": "x"}))

    def test_a_changed_package_shows_nothing_until_the_program_ends(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="roasts")
        s["plan"] = "0" * 64
        self.assertFalse(self.see(s, t0 + 1).visible)
        for cmd in ("next", "resume", "arm", "start"):
            with self.assertRaises(E.CommandRefused):
                self.do(s, cmd, t0 + 2, arg="roasts" if cmd == "start" else None)
        self.assertEqual(self.do(s, "end", t0 + 3)["segment"], "idle")

    def test_stage_display_follows_the_same_clock_and_gate(self):
        t0 = self.t2100
        s = self.do(self.fresh(), "start", t0, arg="picture-this")
        disp = RecordingDisplay()
        drv = StageDisplayDriver(disp, self.plan)
        acks = [drv.poll(s, t0 + k / 4.0, PUBLIC) for k in range(0, 4 * 250)]
        self.assertEqual(disp.calls, [("show", "PT-01", "card"), ("show", "PT-01", "image"),
                                      ("show", "PT-02", "card"), ("show", "PT-02", "image"),
                                      ("show", "PT-03", "card"), ("show", "PT-03", "image")])
        shown = [a for a in acks if a]
        self.assertEqual([a["t"] for a in shown][:3], [round(t0, 3), round(t0 + 3, 3), round(t0 + 120, 3)])
        self.assertEqual({a["event"] for a in shown}, {"stage_requested"})    # a request, not proof of display
        drv.poll(s, t0 + 251, OFF_VIEW)
        drv.poll(s, t0 + 252, PUBLIC)
        self.assertEqual(disp.calls[-1], ("clear", None, None))               # and it stays clear
        s2 = self.do(s, "hold", t0 + 253)
        drv.poll(s, t0 + 254, PUBLIC)                                          # stale state ignored
        drv.poll(s2, t0 + 254, PUBLIC)
        self.assertEqual(disp.calls[-1], ("show", "PT-03", "image"))


class ConcealmentAndPurityTests(EngineBase):
    PATH = re.compile(r"media/|\.jpe?g|\.png", re.I)

    def test_records_and_status_of_a_concealed_deck_hold_numbers_only(self):
        t0 = self.t2100
        s, recs = E.apply(self.fresh(), self.plan, "start", t0, PUBLIC, "cli", "picture-this")
        for cmd in ("next", "hold", "resume", "prev", "hide"):
            s, r = E.apply(s, self.plan, cmd, t0 + 10, PUBLIC)
            recs += r
        recs += E.timeline_changes(self.do(s, "resume", t0 + 11), self.plan, t0, t0 + 2000)
        text = json.dumps(recs) + "\n".join(E.status_lines(s, self.plan, t0 + 12))
        self.assertIsNone(self.PATH.search(text))
        for r in recs:
            self.assertLessEqual(set(r), {"t", "seq", "event", "segment", "deck", "item", "number", "phase",
                                           "how", "source", "position_s", "reason", "at", "until", "step",
                                           "mode", "view"})
            if "item" in r:
                self.assertRegex(r["item"], r"^PT-\d\d$")
        self.assertEqual(self.see(self.do(s, "resume", t0 + 13), t0 + 20).label, "PICTURE THIS · 01")

    def test_the_display_interface_names_no_transport(self):
        import ast
        from tools.program_engine import display
        tree = ast.parse(Path(display.__file__).read_text())
        imported = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | \
                   {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertEqual(imported, {"__future__", "typing", "engine", "plan"})
        self.assertEqual(sorted(m for m in vars(display.StageDisplay) if not m.startswith("_")), ["clear", "show"])

    def test_the_engine_is_pure(self):
        src = (Path(E.__file__)).read_text()
        for forbidden in ("open(", "socket", "urllib", "requests", "subprocess", "time.time", "time.monotonic",
                          "import cv2", "import numpy", "captions", "from .display", "from .layout", "write_"):
            self.assertNotIn(forbidden, src, forbidden)


if __name__ == "__main__":
    unittest.main()
