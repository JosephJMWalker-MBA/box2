import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from tools.programming import performer_cues as cues


class CueRules(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"cue.json"
        self.p = SimpleNamespace(visible=True,concealed=False,segment="segment",item="intro")
        self.obj = dict(version=1, package="show",starts=100,expires=200,
                        cards=[dict(segment="segment",item="intro",recall="First line", next="Next thought",
                                    set="Order",history="Prompt",instruction="Look up",reminder="Time")])
        self.path.write_text(json.dumps(self.obj))
        self.path.chmod(0o600)

    def card(self,now=110,package="show"):
        return cues.card(self.path,now,package,self.p,125,True)

    def test_current_card_only(self):
        self.assertEqual(len(self.card()["lines"]),6)
        self.assertEqual(self.card()["timer"],"02:05")
        self.assertTrue(self.card()["held"])
        self.assertIsNone(self.card(200))
        self.assertIsNone(self.card(99))
        self.assertIsNone(self.card(package="old"))
        self.p.item="next"
        self.assertIsNone(self.card())
        self.p.item="intro"
        self.p.concealed=True
        self.assertIsNone(self.card())
        self.p.concealed=False
        self.p.visible=False
        self.assertIsNone(self.card())

    def test_reject_link_unprotected_duplicate_or_corrupt(self):
        self.path.chmod(0o644)
        self.assertIsNone(self.card())
        self.path.chmod(0o600)
        alt = self.path.with_suffix(".other")
        self.path.rename(alt)
        self.path.symlink_to(alt)
        self.assertIsNone(self.card())
        self.path.unlink()
        alt.rename(self.path)
        self.obj["cards"] *= 2
        self.path.write_text(json.dumps(self.obj))
        self.assertIsNone(self.card())
        self.path.write_text("[")
        self.assertIsNone(self.card())
