"""Material review pages over HTTP: suggestions with reasons, decisions kept apart, blind prompts by number only,
the Big Joke download, refusals. Synthetic export only."""
from __future__ import annotations

import json
import re
from pathlib import Path

from tools.programming import review as R
from tools.programming.tests import test_review as TR

from .test_control_center import Base

HIDDEN = "HIDDEN-PROMPT-TEXT"
NAME = "2026-12-13-set-1-words.json"


def export_with_segments(consent: str = "consent form 12") -> dict:
    exp = TR.make_export(consent)
    exp["segments"] = [{"id": "roasts", "title": "Yurrmom Roasts", "format": "visual", "mode": "prepared"},
                       {"id": "picture-this", "title": "Picture This", "format": "visual", "mode": "blind"}]
    for e in exp["entries"]:
        if e["segment"] == "picture-this":
            e["prompt"] = {"origin": "generated", "kind": "still", "text": HIDDEN, "asset": "media/pt-3.png"}
        else:
            e["prompt"] = {"origin": "generated", "kind": "still", "text": "Mother number one",
                           "label": "FICTIONAL - AI-GENERATED"}
    return exp


class ReviewPageTests(Base):
    rev = "c74ccbb"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ex = cls.root / "exports"
        ex.mkdir(parents=True, exist_ok=True)
        cls.export = export_with_segments()
        (ex / NAME).write_text(json.dumps(cls.export))
        (ex / "2026-12-13-set-1.json").write_text(json.dumps(export_with_segments("")))
        cls.original = (ex / NAME).read_bytes()

    def page(self, path: str) -> str:
        return self.c.page(path).decode()

    def ids(self) -> list:
        return [c["id"] for c in R.candidates(self.export)]

    def test_listed_and_saved_only(self):
        page = self.page("/review")
        self.assertIn(NAME, page)
        self.assertIn("Nothing here changes the broadcast", page)
        connected = self.page("/connected")
        saved = re.search(r"<h2><span class='badge b-saved'>Saved, not on air</span> \d+</h2><ul>(.*?)</ul>", connected)
        self.assertIn("<a href='/review'>Material review", saved.group(1))

    def test_suggestions_show_reasons_words_and_hide_blind_prompts(self):
        page = self.page(f"/review/file?name={NAME}")
        self.assertIn("Roasts score", page)
        self.assertIn("highlight marker", page)
        self.assertIn("objection sustained", page)
        self.assertIn("Mother number one", page)
        self.assertIn("picture-this #3", page)
        self.assertIn("shown blind; listed by number only", page)
        self.assertNotIn(HIDDEN, page)
        self.assertNotIn("pt-3.png", page)
        self.assertNotIn("HA HA HA", page, "Box 2's own laughter became a suggestion")
        times_only = self.page("/review/file?name=2026-12-13-set-1.json")
        self.assertIn("times only", times_only)
        self.assertNotIn("objection sustained", times_only)

    def test_decide_keeps_export_unchanged_and_download_has_only_approved(self):
        first, second = self.ids()[:2]
        self.page(f"/review/file?name={NAME}")
        st, hdr, _ = self.c.post("/review/decide", name=NAME, id=first, status="approved", note="opener",
                                 tags="roast, chair", transcription="She brought her own chair.")
        self.assertEqual(st, 303)
        self.assertIn(f"#{first}", hdr["location"])
        self.c.post("/review/decide", name=NAME, id=second, status="set_aside")
        self.assertEqual((self.root / "exports" / NAME).read_bytes(), self.original)
        approved = self.page(f"/review/file?name={NAME}&show=approved")
        self.assertIn("She brought her own chair.", approved)
        st, hdr, body = self.c.request("GET", f"/review/bigjoke?name={NAME}")
        self.assertEqual(st, 200)
        self.assertIn("attachment", hdr["content-disposition"])
        data = json.loads(body)
        self.assertEqual(R.validate_bigjoke(data), [])
        self.assertEqual([i["id"] for i in data["items"]], [first])
        set_aside = self.page(f"/review/file?name={NAME}&show=set_aside")
        self.assertIn(second, set_aside, "a set-aside moment disappeared")
        events = [e for e in self.audit() if e.get("event") == "control_center_review"]
        self.assertTrue(any(e.get("action") == "bigjoke" and e.get("ok") for e in events))
        self.assertFalse(any("chair" in json.dumps(e) for e in events), "the owner's words went into the audit log")

    def test_add_moment_by_time(self):
        start = TR.T0 + 29
        from datetime import datetime
        tz = self.server_tz()
        hhmmss = lambda t: datetime.fromtimestamp(t, tz).strftime("%H:%M:%S")
        self.page(f"/review/file?name={NAME}")
        st, hdr, _ = self.c.post("/review/add", name=NAME, **{"from": hhmmss(start), "to": hhmmss(start + 14)})
        self.assertEqual(st, 303)
        page = self.page(f"/review/file?name={NAME}")
        self.assertIn("you chose it", page)

    def server_tz(self):
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/New_York")

    def test_refusals(self):
        self.page("/review")
        for form in ({"name": "../secret.json", "id": self.ids()[0], "status": "approved"},
                     {"name": NAME, "id": "c-000000000000", "status": "approved"},
                     {"name": NAME, "id": self.ids()[0], "status": "published"},
                     {"name": NAME, "from": "25:00", "to": "26:00"}):
            path = "/review/add" if "from" in form else "/review/decide"
            st, hdr, _ = self.c.post(path, **form)
            self.assertEqual(st, 303)
            self.assertIn("Not saved", self.page(hdr["location"].split("#")[0]))
        st, _, _ = self.c.request("POST", "/review/decide", form={"name": NAME, "id": self.ids()[0],
                                                                    "status": "approved"})
        self.assertIn(st, (400, 403), "a decision without the form token was accepted")
        st, hdr, _ = self.c.request("GET", "/review/bigjoke?name=nothing.json")
        self.assertEqual(st, 303)
        st, hdr, _ = self.c.request("GET", "/review/file?name=..%2Fx.json")
        self.assertEqual(st, 303)
