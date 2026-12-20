import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tools.jetson import box2_editorial as F
from tools.programming import editorial as E, ticker as K


class Editorial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = datetime(2026,12,20,5,tzinfo=F.NY).timestamp()
        self.draft = json.loads((Path(E.__file__).parent/"content"/"history_dec20.json").read_text())
        self.fact = self.draft["events"][0]

    def test_opting_in_requires_new_review(self):
        self.fact["joke"] = "A prepared observation"
        facts = E.prepare(self.draft)
        both = E.prepare(self.draft,include_jokes=True)
        self.assertEqual(len(facts["rows"]),1)
        self.assertNotIn("observation",str(facts))
        with self.assertRaises(ValueError):
            E.approve(self.root,both,F.digest(facts),self.now)
        self.assertEqual(F.lines(self.root,self.now),[F.SPONSOR,F.HOUSE])
        E.approve(self.root,both,F.digest(both),self.now)
        lines = F.lines(self.root,self.now)
        self.assertEqual(lines[0],F.SPONSOR)
        self.assertTrue(any(x.startswith("ON THIS DAY 1951") for x in lines))
        self.assertTrue(any(x.startswith("COMEDY |") for x in lines))
        self.assertNotIn("https",str(lines))
        self.assertEqual(F.lines(self.root,self.now+86400),[F.SPONSOR,F.HOUSE])

    def test_source_date_and_contact(self):
        for key, bad in [("source","http://example.org"), ("verified_by",""), ("occurred","1951-12-19"),
                         ("fact","Send to me@example.org")]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                E.prepare(dict(self.draft,events=[dict(self.fact,**{key:bad})]))

    def test_expiring_performer_and_no_consent_info(self):
        self.draft["message_ids"] = ["3"]
        msg = dict(kind="performer",id="3",phases=list(K.PHASES),text="A guest performer",
                   start_epoch=self.now,end_epoch=self.now+30)
        with self.assertRaises(ValueError):
            E.prepare(self.draft,messages=[msg])
        msg["consent_ref"]="sensitive-reference"
        edition = E.prepare(self.draft,messages=[msg])
        self.assertNotIn("sensitive-reference",str(edition))
        editions = self.root/"editions"
        E.approve(editions,edition,F.digest(edition),self.now)
        path = self.root/"messages.json"
        self.assertNotIn(msg["text"],F.lines(editions,self.now))
        E.store(path,dict(messages=[msg]))
        self.assertIn(msg["text"],F.lines(editions,self.now))
        self.assertNotIn(msg["text"],F.lines(editions,self.now+30))
        for change in (dict(consent_ref=""),dict(end_epoch=self.now),dict(text="Edited")):
            E.store(path,dict(messages=[dict(msg,**change)]))
            self.assertNotIn(msg["text"],F.lines(editions,self.now))
        E.store(path,dict(messages=[]))
        self.assertNotIn(msg["text"],F.lines(editions,self.now))
        with self.assertRaises(ValueError):
            E.prepare(dict(self.draft,announcements=[dict(kind="booking",text="Book now",expires=self.now+60)]))

    def test_short_lived_guide(self):
        E.store(self.root/"guide.json", dict(at=self.now,until=self.now+31,date=self.draft["date"],
                                            lines=["COMING UP | CHESS"]))
        for delta, expected in [(-1,False),(5,True),(31,False)]:
            self.assertEqual("COMING UP | CHESS" in F.lines(self.root,self.now+delta),expected)
