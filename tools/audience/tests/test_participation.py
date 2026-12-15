"""Audience participation: input never becomes authority; real counts only; host moderation; disclosed laughter.

Synthetic chat only; a fake clock and a fake stage hub."""
import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.audience import participation as A
from tools.audience.__main__ import main as cli

NY = ZoneInfo("America/New_York")
T0 = 1_797_120_000.0            # a Sunday evening (21:20 New York)


class FakeHub:
    def __init__(self):
        self.calls = []

    def audience(self, kind, now, source="audience", minutes=0.0):
        self.calls.append((kind, source, minutes))
        return "queued for the host"


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ctx = {"public": True, "set_running": True}
        self.hub = FakeHub()
        self.clock = Clock()
        self.labels = True
        self.p = self.make()
        self.p.configure(True, list(A.FEATURES), by="owner")

    def make(self):
        return A.Participation(self.root, NY, lambda: self.ctx, hub=self.hub, clock=self.clock,
                               disclosure_available=lambda: self.labels)

    def tearDown(self):
        self.tmp.cleanup()

    def say(self, viewer, text, dt=0.0):
        return self.p.ingest(A.ChatLine(viewer, text, self.clock.t + dt))


class AuthorityTests(Base):
    def test_off_or_not_public_drops_everything_and_stores_nothing(self):
        for ctx in ({"public": False}, {}, None):
            self.ctx = ctx
            self.p.context = lambda: self.ctx
            self.assertEqual(self.say("v1", "😂").kind, "dropped")
            self.assertEqual(self.say("v1", "!topic grocery stores").kind, "dropped")
        self.p.context = lambda: (_ for _ in ()).throw(RuntimeError("kernel unreachable"))
        self.assertEqual(self.say("v1", "😂").kind, "dropped")
        self.assertFalse(any(self.root.glob("audience/*.jsonl")))
        self.p.context = lambda: {"public": True}
        self.p.configure(False, list(A.FEATURES), by="owner")
        self.assertEqual(self.say("v1", "😂").kind, "dropped")

    def test_control_commands_are_refused_and_never_forwarded(self):
        for cmd in ("!private", "!record", "!mic on", "!stop", "!camera left", "!public", "!extend 10", "!next"):
            o = self.say("v1", cmd)
            self.assertEqual((o.kind, o.accepted), ("refused", False), cmd)
        self.assertEqual(self.hub.calls, [])
        self.assertEqual(self.p.counts["refused_control"], 8)

    def test_module_has_no_way_to_reach_authority(self):
        src = Path(A.__file__).read_text()
        for name in ("box2_kernel", "box2_control", "set_mode", "recording", "box2_stream", "subprocess",
                     "urllib", "socket"):
            self.assertNotIn(f"import {name}", src)
        self.assertNotIn("from tools.jetson", src)


class ReactionTests(Base):
    def test_real_counts_rate_limit_and_private_log(self):
        self.assertTrue(self.say("v1", "😂").accepted)
        self.assertTrue(self.say("v1", "😂😂😂", 0.5).kind == "reaction")
        self.assertFalse(self.say("v1", "😂", 0.5).accepted, "one viewer, 3 s")
        self.assertTrue(self.say("v2", "!lol", 1).accepted)
        self.assertTrue(self.say("v3", "🔥 🔥", 1).accepted)
        self.assertEqual(self.say("v4", "😂 lol that was great").kind, "ignored")
        self.assertEqual(self.say("v4", "😂🔥").kind, "ignored", "mixed emoji are not one reaction")
        ov = self.p.overlay(self.clock.t + 2)
        self.assertEqual(ov["reactions"], {"laugh": 2, "fire": 1})
        log = self.p.reactions_path(T0)
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)
        rows = [json.loads(x) for x in log.read_text().splitlines()]
        self.assertEqual([r["kind"] for r in rows], ["laugh", "laugh", "fire"])
        self.assertTrue(all(set(r) == {"t", "kind"} for r in rows), "the log holds a viewer id")
        self.assertNotIn("v1", log.read_text())

    def test_overlay_shows_nothing_when_off_or_private(self):
        self.say("v1", "😂")
        self.ctx = {"public": False}
        self.assertEqual(self.p.overlay(), {"show": False})


class ModerationTests(Base):
    def test_topics_wait_for_the_host(self):
        o = self.say("v1", "!topic airport security lines")
        self.assertTrue(o.accepted)
        self.assertEqual(self.p.approved_topics(), [], "a suggestion reached the show without the host")
        refused = [self.say(f"w{i}", t) for i, t in enumerate(
            ("!topic call me at 555-123-4567", "!topic see example.com", "!topic @someone is lame",
             "!topic " + "x" * 61, "!topic "))]
        self.assertFalse(any(r.accepted for r in refused))
        self.assertFalse(self.say("v1", "!topic another one", 5).accepted, "one per minute per viewer")
        self.assertFalse(self.say("v2", "!topic Airport security lines").accepted, "duplicate")
        item = self.p.state["topics"][0]
        self.p.moderate("topics", item["id"], True, by="host")
        self.assertEqual(self.p.approved_topics(), [{"id": item["id"], "text": "airport security lines",
                                                     "origin": "audience"}])
        with self.assertRaises(A.AudienceError):
            self.p.moderate("topics", item["id"], True, by="host")
        state = (self.root / "audience" / "state.json")
        self.assertEqual(stat.S_IMODE(os.stat(state).st_mode), 0o600)
        self.assertNotIn("v1", state.read_text())


class PollTests(Base):
    def test_one_vote_per_viewer_and_the_result_is_advice(self):
        with self.assertRaises(A.AudienceError):
            self.p.open_poll("Next?", ["only one"], 60, by="host")
        with self.assertRaises(A.AudienceError):
            self.p.open_poll("Next?", ["a", "b"], 5, by="host")
        self.p.open_poll("Which picture next?", ["the boat", "the cake"], 60, by="host")
        self.say("v1", "!1")
        self.say("v1", "!2")                        # changed their mind: still one vote
        self.say("v2", "!vote 2")
        self.say("v3", "!1")
        self.assertFalse(self.say("v4", "!3").accepted)
        self.assertEqual(self.p.state["poll"]["counts"], [1, 2])
        res = self.p.close_poll()
        self.assertEqual(res["result"]["leaders"], ["the cake"])
        self.assertFalse(res["result"]["applied"])
        self.assertEqual(self.say("v5", "!1").kind, "ignored")

    def test_poll_survives_a_restart_and_voters_are_forgotten_when_it_closes(self):
        self.p.open_poll("Which?", ["a", "b"], 60, by="host")
        self.say("v1", "!1")
        again = self.make()                         # the chat process restarted, or the Control Center reads it
        again.ingest(A.ChatLine("v1", "!2", self.clock.t + 1))
        self.assertEqual(again.state["poll"]["counts"], [0, 1], "a restart gave a viewer a second vote")
        state_file = self.root / "audience" / "state.json"
        self.assertNotIn("v1", state_file.read_text())
        self.p.close_poll()                         # another process closes it: the lock and a fresh read
        saved = json.loads(state_file.read_text())["poll"]
        self.assertNotIn("voters", saved)
        self.assertNotIn("salt", saved)
        self.assertEqual(saved["counts"], [0, 1])

    def test_two_writers_do_not_lose_each_others_changes(self):
        other = self.make()
        self.say("v1", "!topic first idea")
        other.ingest(A.ChatLine("v2", "!topic second idea", self.clock.t))
        self.p.moderate("topics", self.p._fresh()["topics"][0]["id"], True, by="host")
        texts = {x["text"]: x["status"] for x in other._fresh()["topics"]}
        self.assertEqual(texts, {"first idea": "approved", "second idea": "pending"})


class ExtensionTests(Base):
    def test_enough_distinct_viewers_queue_one_request_for_the_host(self):
        for i in range(A.EXTENSION_VIEWERS - 1):
            self.say("same", "!more", i)            # one viewer asking repeatedly is one viewer
        self.assertEqual(self.hub.calls, [])
        for i in range(A.EXTENSION_VIEWERS):
            self.say(f"v{i}", "!more", 10 + i)
        self.assertEqual(self.hub.calls, [("extension_request", "audience", 1.0)])
        for i in range(10):
            self.say(f"x{i}", "!more", 20 + i)
        self.assertEqual(len(self.hub.calls), 1, "the host is asked at most every 2 minutes")
        self.ctx = {"public": True, "set_running": False}
        self.assertFalse(self.say("y", "!more", 400).accepted)


class HeckleTests(Base):
    def test_round_needs_consent_moderation_and_counts_real_crowns(self):
        self.assertEqual(self.say("v1", "!heckle you look like a lamp").kind, "ignored")
        with self.assertRaises(A.AudienceError):
            self.p.open_round("Performer One", "", by="host")
        self.p.open_round("Performer One", "opt-in card 7", by="host")
        self.assertTrue(self.say("v1", "!heckle you look like a lamp").accepted)
        hid = self.p.state["heckles"][0]["id"]
        with self.assertRaises(A.AudienceError):
            self.p.show_heckle(hid)                 # not approved yet
        self.p.moderate("heckles", hid, True, by="host")
        self.clock.t += 5
        self.p.show_heckle(hid)
        for i in range(3):
            self.say(f"c{i}", "👑", 2 + i)
        self.say("late", "👑", A.CROWN_WINDOW_S + 5)
        rnd = self.p.close_round()
        self.assertEqual(rnd["crowns"], 3)
        self.assertEqual(self.p.leaderboard(), [{"performer": "Performer One", "crowns": 3, "comebacks": 1}])


class LaughTrackTests(Base):
    def test_only_host_or_performer_and_always_labelled(self):
        with self.assertRaises(A.AudienceError):
            self.p.request_laugh("audience")
        with self.assertRaises(A.AudienceError):
            self.p.request_laugh("chat")
        self.labels = False
        with self.assertRaises(A.AudienceError):
            self.p.request_laugh("host")            # no label, no laugh track
        self.labels = True
        cue = self.p.request_laugh("host", 3)
        self.assertEqual(cue["label"], A.LAUGH_LABEL)
        self.assertEqual(self.p.laugh_label(self.clock.t + 3.5), A.LAUGH_LABEL)
        self.assertIsNone(self.p.laugh_label(self.clock.t + 5))
        self.assertEqual(self.p.overlay(self.clock.t + 1)["label"], A.LAUGH_LABEL)
        with self.assertRaises(A.AudienceError):
            self.p.request_laugh("performer")       # one every 15 s
        self.clock.t += A.LAUGH_EVERY_S
        self.p.request_laugh("performer", 2)
        self.ctx = {"public": False}
        self.clock.t += A.LAUGH_EVERY_S
        with self.assertRaises(A.AudienceError):
            self.p.request_laugh("host")

    def test_laughter_is_never_a_reaction(self):
        self.p.request_laugh("host", 3)
        self.assertFalse(self.p.reactions_path(T0).exists(), "Box 2's laughter was logged as a reaction")


class CliTests(Base):
    def test_simulate(self):
        chat = self.root / "chat.jsonl"
        chat.write_text("\n".join(json.dumps(x) for x in (
            {"viewer": "a", "text": "😂", "t": T0}, {"viewer": "b", "text": "!private", "t": T0 + 1},
            {"viewer": "c", "text": "!topic weddings", "t": T0 + 2}, "not json")) + "\n")
        root = self.root / "sim"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli(["--root", str(root), "simulate", str(chat), "--public",
                                  "--enable", "reactions,topics"]), 0)
            self.assertEqual(cli(["--root", str(root), "status"]), 0)
        self.assertTrue((root / "audience" / "state.json").exists())
        text = out.getvalue()
        self.assertIn("refused: audience messages cannot control Box 2", text)
        self.assertIn("unreadable line", text)
        for viewer in ('"a"', '"b"', '"c"'):
            self.assertNotIn(viewer, text)


if __name__ == "__main__":
    unittest.main()


class ManifestTests(unittest.TestCase):
    def test_manifest_matches_the_files(self):
        import hashlib
        folder = Path(A.__file__).resolve().parent
        for line in (folder / "MANIFEST.sha256").read_text().splitlines():
            digest, _, name = line.partition("  ")
            self.assertEqual(hashlib.sha256((folder / name).read_bytes()).hexdigest(), digest, name)


class RealStageHubTests(unittest.TestCase):
    """The audience rules wired to the real stage hub (fake stage devices): requests queue, nothing extends."""

    def test_viewer_requests_reach_the_host_queue_and_change_nothing_else(self):
        import tempfile
        from zoneinfo import ZoneInfo
        from tools.stage_events.tests.test_hub import STANDING, Venue
        v = Venue()
        v.run(1, [])
        v.cmd("authorize", minutes=5)
        v.run(3, [STANDING])
        before_expiry = v.d.cur.expires_at
        before = v.hub.status(v.t)
        with tempfile.TemporaryDirectory() as tmp:
            p = A.Participation(Path(tmp), ZoneInfo("America/New_York"),
                                lambda: {"public": True, "set_running": True}, hub=v.hub)
            p.configure(True, ["extensions", "reactions"], by="owner")
            t0 = 1_800_000_000.0
            results = [p.ingest(A.ChatLine(f"viewer{i}", "!more", t0 + i)) for i in range(A.EXTENSION_VIEWERS)]
            p.ingest(A.ChatLine("viewer9", "!private", t0 + 10))
            p.ingest(A.ChatLine("viewer9", "\U0001F602", t0 + 11))
        self.assertIn("host: queued for the host", results[-1].reason)
        reqs = v.hub.take_requests()
        self.assertEqual([(r.source, r.kind, r.minutes) for r in reqs], [("audience", "extension_request", 1.0)])
        self.assertEqual(v.d.cur.expires_at, before_expiry, "an audience request extended the set by itself")
        after = v.hub.status(v.t)
        for key in ("microphone", "occupancy", "set", "composition"):
            self.assertEqual(before[key], after[key], key)

