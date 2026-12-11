"""Weekly package: load, verify and install (fail closed)."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from tools.program_engine import plan as P
from tools.program_engine.testcards import make_package


class PackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.pristine = make_package(Path(cls.tmp.name) / "pristine", items=4, news=3)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(dir=self.tmp.name))
        self.src = self.work / "src"
        shutil.copytree(self.pristine, self.src)
        self.root = self.work / "programs"

    def manifest(self):
        return json.loads((self.src / "MANIFEST.json").read_text())

    def write_manifest(self, m):
        (self.src / "MANIFEST.json").write_text(json.dumps(m))

    def refused(self, contains=None):
        with self.assertRaises(P.PlanError) as cm:
            P.install(self.src, self.root)
        msg = str(cm.exception)
        if contains:
            self.assertIn(contains, msg)
        self.assertNotIn("media/", msg)                  # never names a file (concealed decks)
        self.assertFalse((self.root / "current").exists())
        self.assertEqual([p.name for p in self.root.glob(".incoming*")], [])
        return msg

    # --------------------------------------------------------------------------------------- accepted
    def test_install_and_load(self):
        plan, summary = P.install(self.src, self.root)
        self.assertEqual(sorted(plan.decks), ["picture-this", "roasts"])
        self.assertTrue(plan.decks["picture-this"].concealed)
        self.assertFalse(plan.decks["roasts"].concealed)
        self.assertEqual(len(plan.news), 3)
        self.assertEqual(plan.news[0].label, "Illustration · fictional · AI-generated")
        self.assertIn("Picture This: 4 prompts, 8 min (concealed: numbers only)", summary)
        self.assertFalse(any(f.suffix == ".mp4" for f in (self.root / "current").rglob("*")))
        again = P.load_plan(self.root / "current")
        self.assertEqual(again.fingerprint, plan.fingerprint)
        for rel, digest in plan.hashes.items():
            self.assertEqual(P.sha256_file(self.root / "current" / rel), digest)

    def test_second_install_keeps_last_week(self):
        P.install(self.src, self.root, now=1000)
        first = (self.root / "current" / P.LOCK).read_text()
        P.install(self.src, self.root, now=2000)
        kept = list((self.root / "previous").iterdir())
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0] / P.LOCK).read_text(), first)

    def test_failed_install_leaves_current_untouched(self):
        P.install(self.src, self.root, now=1000)
        before = (self.root / "current" / P.LOCK).read_text()
        (self.src / "media/ro/02.jpg").write_bytes(b"\xff\xd8 changed")
        with self.assertRaises(P.PlanError):
            P.install(self.src, self.root, now=2000)
        self.assertEqual((self.root / "current" / P.LOCK).read_text(), before)
        self.assertFalse((self.root / "previous").exists())
        self.assertEqual([p.name for p in self.root.glob(".incoming*")], [])

    def test_tampering_after_install_is_refused_at_load(self):
        P.install(self.src, self.root)
        img = self.root / "current" / "media/pt/03.jpg"
        img.write_bytes(img.read_bytes() + b"x")
        with self.assertRaises(P.PlanError) as cm:
            P.load_plan(self.root / "current")
        self.assertNotIn("media/", str(cm.exception))
        card = self.root / "current" / "media/pt/card03.jpg"   # cards have no manifest hash: the lock covers them
        img.write_bytes(img.read_bytes()[:-1])
        P.load_plan(self.root / "current")
        card.write_bytes(card.read_bytes() + b"x")
        with self.assertRaises(P.PlanError):
            P.load_plan(self.root / "current")

    def test_show_times_are_zoned_instants(self):
        plan, _ = P.install(self.src, self.root)
        self.assertEqual(datetime.fromtimestamp(plan.local_instant("21:00"), timezone.utc).hour, 2)  # EST: 02:00Z
        for day, utc_hour in (("2027-03-12", 2), ("2027-03-19", 1)):                   # DST from Mar 14
            m = self.manifest()
            m["date"] = day
            self.write_manifest(m)
            p, _ = P.install(self.src, self.root)
            self.assertEqual(datetime.fromtimestamp(p.local_instant("21:00"), timezone.utc).hour, utc_hour)

    # ---------------------------------------------------------------------------------------- refused
    def test_hash_mismatch(self):
        (self.src / "media/pt/02.jpg").write_bytes((self.src / "media/pt/01.jpg").read_bytes())
        self.refused("SHA-256")

    def test_missing_file(self):
        (self.src / "media/ro/card03.jpg").unlink()
        self.refused("missing")

    def test_symlinked_file_or_folder(self):
        target = self.work / "elsewhere.jpg"
        shutil.copy(self.src / "media/ro/01.jpg", target)
        (self.src / "media/ro/01.jpg").unlink()
        os.symlink(target, self.src / "media/ro/01.jpg")
        self.refused("regular file")
        shutil.rmtree(self.src)
        shutil.copytree(self.pristine, self.src)
        shutil.move(str(self.src / "media/news"), str(self.work / "news"))
        os.symlink(self.work / "news", self.src / "media/news")
        self.refused()

    def test_path_outside_the_package(self):
        m = self.manifest()
        m["newsroom"][0]["file"] = "../elsewhere.jpg"
        self.write_manifest(m)
        self.refused("not allowed")

    def test_notes_or_punchlines_never_travel_with_a_deck(self):
        for key in ("notes", "punchline", "prompt", "caption"):
            m = json.loads((self.pristine / "MANIFEST.json").read_text())
            m["segments"][1]["assets"][2][key] = "anything"
            self.write_manifest(m)
            msg = self.refused("fields not allowed")
            self.assertIn("picture-this prompt 03", msg)
            self.assertNotIn("anything", msg)

    def test_timing_must_be_contiguous_and_complete(self):
        cases = [
            lambda m: m["segments"][0]["assets"][1].update(card_start_s=121.0),     # gap
            lambda m: m["segments"][0]["assets"][1].update(card_start_s=119.0),     # overlap
            lambda m: m["segments"][0].update(duration_s=500.0),                   # last end != duration
            lambda m: m["segments"][0]["assets"][0].update(reveal_s=120.0),         # reveal not before end
            lambda m: m["segments"][0]["assets"][1].update(id="RO-01"),             # repeated id
            lambda m: m["segments"][0].update(prompt_count=5),
            lambda m: m["segments"][0]["assets"][0].update(card_start_s="0"),
        ]
        for change in cases:
            m = json.loads((self.pristine / "MANIFEST.json").read_text())
            change(m)
            self.write_manifest(m)
            self.refused()

    def test_concealed_names_must_be_numbers(self):
        for key, value in (("id", "PT-03-giraffe"), ("image", "media/pt/giraffe.jpg"), ("card", "media/pt/zoo1.jpg")):
            m = json.loads((self.pristine / "MANIFEST.json").read_text())
            m["segments"][1]["assets"][2][key] = value
            self.write_manifest(m)
            msg = self.refused("numbers only")
            self.assertNotIn("giraffe", msg)
            self.assertNotIn("zoo", msg)

    def test_newsroom_labels(self):
        for change, needle in ((dict(kind="illustration"), "fictional"), (dict(kind="headline"), "source and date"),
                               (dict(kind="photo"), "kind")):
            m = json.loads((self.pristine / "MANIFEST.json").read_text())
            m["newsroom"][0].update(change)
            self.write_manifest(m)
            self.refused(needle)
        m = json.loads((self.pristine / "MANIFEST.json").read_text())
        m["newsroom"][0].update(kind="headline", source="Example Wire", date="2026-12-18")
        self.write_manifest(m)
        plan, _ = P.install(self.src, self.root)
        self.assertEqual(plan.news[0].label, "Example Wire · 2026-12-18")

    def test_not_an_image(self):
        bad = self.src / "media/news/NEWS-02.jpg"
        bad.write_bytes(b"plain text, not a picture")
        m = self.manifest()
        m["newsroom"][1]["sha256"] = P.sha256_file(bad)
        self.write_manifest(m)
        self.refused("readable image")

    def test_unknown_fields_and_segments(self):
        for change in (lambda m: m.update(upload_to="anywhere"), lambda m: m["segments"][0].update(id="music"),
                       lambda m: m.update(date="Friday"), lambda m: m.update(segments=[], newsroom=[])):
            m = json.loads((self.pristine / "MANIFEST.json").read_text())
            change(m)
            self.write_manifest(m)
            self.refused()


if __name__ == "__main__":
    unittest.main()
