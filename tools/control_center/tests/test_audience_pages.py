"""Audience page over HTTP: owner switch, host moderation, votes, King of the Heckle; nothing reaches the broadcast."""
from __future__ import annotations

import json
import re
import time
from zoneinfo import ZoneInfo

from tools.audience import participation as A

from .test_control_center import Base


class AudiencePageTests(Base):
    rev = "c74ccbb"

    def setUp(self):
        import shutil
        shutil.rmtree(self.root / "audience", ignore_errors=True)   # the server is shared by the class

    def page(self, path: str = "/audience") -> str:
        return self.c.page(path).decode()

    def feed(self, *texts: str) -> None:
        """What a chat adapter would do, with the broadcast public (the simulator's path)."""
        p = A.Participation(self.root, ZoneInfo("America/New_York"), lambda: {"public": True, "set_running": True})
        now = time.time()
        for i, t in enumerate(texts):
            p.ingest(A.ChatLine(f"viewer{i}", t, now + i))

    def test_waiting_feature_and_off_by_default(self):
        page = self.page()
        self.assertIn("Waiting for an integration", page)
        self.assertNotRegex(page, r"name='enabled' value='1' checked")
        connected = self.page("/connected")
        waiting = re.search(r"<h2><span class='badge b-waiting'>[^<]+</span> \d+</h2><ul>(.*?)</ul>", connected)
        self.assertIsNotNone(waiting)
        self.assertIn("<a href='/audience'>Audience participation", waiting.group(1))

    def test_switch_moderate_and_audit_without_texts(self):
        self.page()
        st, _, _ = self.c.post("/audience/config", enabled="1", f_topics="1", f_reactions="1")
        self.assertEqual(st, 303)
        self.assertIn("Participation on: reactions, topics", self.page())
        self.feed("!topic parking garages", "!private", "😂")
        page = self.page()
        self.assertIn("parking garages", page)
        self.assertNotIn("viewer0", page)
        state = json.loads((self.root / "audience" / "state.json").read_text())
        tid = state["topics"][0]["id"]
        st, _, _ = self.c.post("/audience/moderate", queue="topics", id=tid, approve="1")
        self.assertEqual(st, 303)
        self.assertIn("Approved: parking garages", self.page())
        events = [e for e in self.audit() if e.get("event") == "control_center_audience"]
        self.assertTrue(events)
        self.assertFalse(any("parking" in json.dumps(e) for e in events))

    def test_vote_and_round(self):
        self.page()
        self.c.post("/audience/config", enabled="1", f_polls="1", f_heckle="1")
        st, hdr, _ = self.c.post("/audience/poll", question="Which picture next?", o1="the boat", o2="the cake",
                                 o3="", o4="", seconds="60")
        self.assertEqual(st, 303)
        self.assertIn("Vote open: Which picture next?", self.page())
        self.feed("!2", "!2", "!1")
        self.c.post("/audience/poll/close")
        self.assertIn("Nothing was applied", self.page())
        st, _, _ = self.c.post("/audience/round", performer="Performer One", consent="")
        self.assertIn("Not saved", self.page())
        self.c.post("/audience/round", performer="Performer One", consent="opt-in card 7")
        self.feed("!heckle nice shoes")
        state = json.loads((self.root / "audience" / "state.json").read_text())
        hid = state["heckles"][0]["id"]
        self.c.post("/audience/round/show", id=hid)
        self.assertIn("Not saved: only an approved heckle", self.page())
        self.c.post("/audience/moderate", queue="heckles", id=hid, approve="1")
        self.c.post("/audience/round/show", id=hid)
        self.c.post("/audience/round/close")
        self.assertIn("Performer One", self.page())

    def test_refusals(self):
        self.page()
        st, _, _ = self.c.request("POST", "/audience/config", form={"enabled": "1"})
        self.assertIn(st, (400, 403))
        self.c.post("/audience/moderate", queue="secrets", id="0123456789", approve="1")
        self.assertIn("Not saved: unknown item", self.page())
