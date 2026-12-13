"""Program packages: fail-closed integrity, publication rights, news rules and concealment."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from tools.programming import package as P
from tools.programming import testkit


class PackageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.n = 0

    def tearDown(self):
        self._tmp.cleanup()

    def make(self, mutate=None, **kw):
        self.n += 1
        return testkit.make_package(self.base / f"p{self.n}", mutate=mutate, **kw)

    def refused(self, mutate=None, contains="", root=None, **kw):
        root = root or self.make(mutate, **kw)
        with self.assertRaises(P.PackageError) as cm:
            P.load(root)
        if contains:
            self.assertIn(contains, str(cm.exception))
        return str(cm.exception)

    @staticmethod
    def seg(m, sid):
        return next(s for s in m["segments"] if s["id"] == sid)

    # ----------------------------------------------------------------------------------- happy path
    def test_loads_and_fingerprints(self):
        root = self.make(video=True)
        a = P.load(root)
        self.assertEqual(a.order, ("newsroom", "roasts", "picture-this", "improv"))
        self.assertEqual(a.segments["roasts"].item_count(), 7)
        self.assertEqual(a.segments["picture-this"].card_s, 3.0)
        self.assertTrue(a.segments["picture-this"].concealed)
        self.assertEqual(P.load(root).fingerprint, a.fingerprint)          # deterministic
        (root / "roasts/01.jpg").write_bytes((root / "roasts/02.jpg").read_bytes())
        self.refused(root=root, contains="SHA-256 does not match")

    def test_summary_hides_concealed_content(self):
        pkg = P.load(self.make())
        text = "\n".join(P.summary_lines(pkg))
        self.assertIn("picture-this: Picture This (visual, 6 items; blind, concealed)", text)
        self.assertNotIn("pt/", text)
        self.assertIn("Test fixture headline 1", text)

    # ------------------------------------------------------------------------------------ integrity
    def test_missing_link_traversal_and_fake_files(self):
        self.refused(lambda m: self.seg(m, "roasts")["items"][0]["visual"].update(file="roasts/99.jpg"),
                     "file missing")
        self.refused(lambda m: self.seg(m, "roasts")["items"][0]["visual"].update(file="../x.jpg"),
                     "inside the package")
        root = self.make()
        os.remove(root / "roasts/01.jpg")
        os.symlink(root / "roasts/02.jpg", root / "roasts/01.jpg")
        self.refused(root=root, contains="not a regular file")
        root = self.make()
        (root / "roasts/03.jpg").write_bytes(b"GIF89a" + b"\0" * 100)
        m = json.loads((root / P.MANIFEST).read_text())
        import hashlib
        self.seg(m, "roasts")["items"][2]["visual"]["sha256"] = hashlib.sha256(
            (root / "roasts/03.jpg").read_bytes()).hexdigest()
        (root / P.MANIFEST).write_text(json.dumps(m))
        self.refused(root=root, contains="not a real JPEG or PNG")

    def test_unknown_keys_and_formats(self):
        self.refused(lambda m: m.update(extra=1), "unexpected key")
        self.refused(lambda m: m.update(version=2), "version 1")
        self.refused(lambda m: self.seg(m, "roasts").update(format="slideshow"), "format must be one of")
        self.refused(lambda m: m.update(order=["roasts", "roasts"]), "each once")

    # ----------------------------------------------------------------------------------------- rights
    def test_rights_required(self):
        self.refused(lambda m: m.pop("rights"), "rights")
        self.refused(lambda m: self.seg(m, "roasts")["items"][0]["visual"].update(rights="found online"),
                     "unknown rights are refused")
        self.refused(lambda m: self.seg(m, "roasts")["items"][0]["visual"].update(rights="licensed"),
                     "names its licence")
        ok = self.make(lambda m: self.seg(m, "roasts")["items"][0]["visual"].update(
            rights="licensed", license="Stock licence 123"))
        P.load(ok)

    # ------------------------------------------------------------------------------------------- news
    def test_reported_story_rules(self):
        def story(m):
            return self.seg(m, "newsroom")["stories"][0]
        self.refused(lambda m: story(m).update(headline_source="rewritten"), "a rewritten headline is not news")
        self.refused(lambda m: story(m).pop("source"), "source")
        self.refused(lambda m: story(m)["source"].update(url="http://example.org/x"), "https")
        self.refused(lambda m: story(m)["source"].update(published="2026-12-19"), "in the future")
        self.refused(lambda m: story(m)["verified"].update(at="2026-12-16"), "verified before it was published")
        self.refused(lambda m: story(m).pop("verified"), "verified")

    def test_satire_never_carries_a_source(self):
        self.refused(lambda m: self.seg(m, "newsroom")["stories"][1].update(
            source={"name": "X", "url": "https://example.org", "published": "2026-12-17"}), "not presented as news")
        pkg = P.load(self.make())
        sat = pkg.segments["newsroom"].items[2]
        self.assertEqual((sat.origin, sat.label, sat.subtext), ("satire", P.LABEL_SATIRE, ""))
        rep = pkg.segments["newsroom"].items[1]
        self.assertEqual(rep.origin, "reported")
        self.assertEqual(rep.label, P.LABEL_ILLUSTRATION)
        self.assertEqual(rep.meta["source_url"], "https://example.org/news/1")
        self.assertEqual(rep.notes[0], "Facts: Fixture summary 1: the facts as reported.")

    def test_source_image_needs_licence_and_illustration_must_be_generated(self):
        self.refused(lambda m: self.seg(m, "newsroom")["stories"][0]["visual"].update(kind="source_image"),
                     "only when licensed")
        self.refused(lambda m: self.seg(m, "newsroom")["stories"][0]["visual"].update(rights="owned"),
                     "generated for Box 2")

    def test_blind_newsroom_drops_notes(self):
        pkg = P.load(self.make(lambda m: self.seg(m, "newsroom").update(mode="blind")))
        self.assertTrue(all(i.notes == () for i in pkg.segments["newsroom"].items))

    # ------------------------------------------------------------------------------------ concealment
    def test_concealed_rules(self):
        self.refused(lambda m: self.seg(m, "picture-this").update(mode="prepared"), "a concealed segment is blind")
        self.refused(lambda m: self.seg(m, "picture-this")["items"][0].update(id="flying-cow"), "numbers only")
        self.refused(lambda m: self.seg(m, "picture-this")["items"][0].update(prompt="anything"),
                     "never part of a visual deck")
        self.refused(lambda m: self.seg(m, "roasts")["items"][0].update(punchline="anything"),
                     "never part of a visual deck")
        root = self.make()
        os.rename(root / "pt/01.jpg", root / "pt/cow.jpg")
        m = json.loads((root / P.MANIFEST).read_text())
        self.seg(m, "picture-this")["items"][0]["visual"]["file"] = "pt/cow.jpg"
        (root / P.MANIFEST).write_text(json.dumps(m))
        self.refused(root=root, contains="numbers only")

    def test_concealed_text_never_echoed_in_errors(self):
        def bad(m):
            self.seg(m, "picture-this")["items"][0] = {"id": "01", "kind": "text",
                                                      "text": "SECRET see https://evil.example.com/x"}
        msg = self.refused(bad, "text refused")
        self.assertNotIn("SECRET", msg)
        self.assertNotIn("evil", msg)

    def test_generated_assets_are_labelled(self):
        pkg = P.load(self.make())
        self.assertTrue(all(i.label == P.LABEL_FICTIONAL for i in pkg.segments["roasts"].items))

    # -------------------------------------------------------------------------------------- improv
    def test_improv_has_no_timer_and_bounded_topics(self):
        self.refused(lambda m: self.seg(m, "improv").update(advance={"auto": True, "dwell_s": 60}),
                     "no advancement timer")
        self.refused(lambda m: self.seg(m, "improv").update(topics=51), "topics")
        self.refused(lambda m: self.seg(m, "improv").update(tags="home"), "tags")
        pkg = P.load(self.make(lambda m: self.seg(m, "improv").update(tags=["home", "food"])))
        self.assertEqual(pkg.segments["improv"].tags, ("home", "food"))
        self.assertEqual(pkg.segments["improv"].topics, 10)

    def test_timing_bounds(self):
        self.refused(lambda m: self.seg(m, "roasts").update(advance={"auto": True, "dwell_s": 2}), "dwell_s")
        self.refused(lambda m: self.seg(m, "picture-this").update(card_s=31), "card_s")


if __name__ == "__main__":
    unittest.main()
