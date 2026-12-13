"""Dec 11 package converter: same timing, verified copies, rights, no fabricated news, Picture This numbers only."""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import stat
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tools.program_engine import testcards
from tools.program_engine.engine import Context
from tools.programming import convert_dec11 as C
from tools.programming import engine as E
from tools.programming import package as P
from tools.programming import runtime as R
from tools.programming import schedule, testkit

TZ = ZoneInfo("America/New_York")
TODAY = date(2026, 12, 13)
RIGHTS = dict(cleared_by="Owner", statement="AI-generated for Box 2; cleared for broadcast", rights="generated")


def reported(k, still=None):
    s = {"id": f"story-{k}", "kind": "reported", "headline_source": "verbatim",
         "headline": f"Test fixture headline {k}",
         "source": {"name": "Example Wire", "url": f"https://example.org/n/{k}", "published": "2026-12-10"},
         "verified": {"by": "Host", "at": "2026-12-11"}, "summary": f"Fixture facts {k}."}
    if still:
        s["still"] = still
    return s


class ConvertTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.src = testcards.make_package(self.base / "dec11", show_date="2026-12-11", items=5, item_s=60.0,
                                          reveal_s=3.0, news=3, size=(320, 180))
        self.out = self.base / "out"

    def tearDown(self):
        self._tmp.cleanup()

    def convert(self, **kw):
        args = dict(RIGHTS, today=TODAY)
        args.update(kw)
        return C.convert(self.src, self.out, **args)

    def manifest(self):
        return json.loads((self.src / "MANIFEST.json").read_text())

    def rewrite(self, fn):
        m = self.manifest()
        fn(m)
        (self.src / "MANIFEST.json").write_text(json.dumps(m))

    def refused(self, contains="", **kw):
        with self.assertRaises(P.PackageError) as cm:
            self.convert(**kw)
        self.assertFalse(self.out.exists())
        self.assertEqual([p.name for p in self.base.iterdir() if "incoming" in p.name], [])
        if contains:
            self.assertIn(contains, str(cm.exception))
        return str(cm.exception)

    # ----------------------------------------------------------------------------------- happy path
    def test_converts_three_segments_and_verifies(self):
        pkg, lines = self.convert()
        self.assertEqual(pkg.order, ("newsroom", "roasts", "picture-this"))
        self.assertEqual(pkg.date, date(2026, 12, 11))
        news = pkg.segments["newsroom"]
        self.assertEqual(news.format, "visual")
        self.assertTrue(all(i.label == P.LABEL_ILLUSTRATION and not i.text for i in news.items))
        self.assertIsNone(news.items[0].dwell_s)                     # advanced by hand
        ro = pkg.segments["roasts"]
        self.assertEqual((ro.mode, ro.concealed, ro.card_s, ro.item_count()), ("blind", False, 3.0, 5))
        self.assertTrue(all(i.label == P.LABEL_FICTIONAL and i.asset.generated for i in ro.items))
        self.assertEqual(P.load(self.out).fingerprint, pkg.fingerprint)
        self.assertTrue(any("not copied" in ln for ln in lines))

    def test_same_clock_as_the_dec11_video(self):
        pkg, _ = self.convert()
        for sid in ("roasts", "picture-this"):
            seg = pkg.segments[sid]
            starts, t = [], 0.0
            for it in seg.items:
                starts.append(t)
                t += seg.card_s + it.dwell_s
            src = next(s for s in self.manifest()["segments"] if s["id"] == sid)
            self.assertEqual(starts, [a["card_start_s"] for a in src["assets"]])
            self.assertEqual(t, src["duration_s"])

    def test_uneven_cards_keep_every_start_instant(self):
        def uneven(m):
            a = m["segments"][0]["assets"][1]
            a["reveal_s"] = a["card_start_s"] + 7.0
        self.rewrite(uneven)
        pkg, _ = self.convert()
        seg = pkg.segments["roasts"]
        self.assertEqual(seg.card_s, 3.0)                             # the median
        lengths = [seg.card_s + i.dwell_s for i in seg.items]
        self.assertEqual(lengths, [60.0] * 5)

    def test_through_the_runtime(self):
        self.convert(show_date=date(2026, 12, 18))
        rt = R.ProgramRuntime(self.base / "prog", lambda now: Context("public_stage", "stage"),
                              schedule.ProgramSchedule.from_dict(testkit.friday_schedule()))
        t0 = datetime(2026, 12, 18, 21, 15, tzinfo=TZ).timestamp()
        rt.load_package(self.out, t0 - 60)
        rt.command("start", "roasts", now=t0)
        show = rt.show()
        for offset, number, phase in ((1, 1, "card"), (4, 1, "item"), (61, 2, "card"), (64, 2, "item")):
            st, _ = rt.tick(now=t0 + offset)
            p = E.resolve(st, show, t0 + offset)
            self.assertEqual((p.number, p.phase), (number, phase), offset)

    # -------------------------------------------------------------------------------- concealment
    def test_picture_this_numbers_only(self):
        pkg, lines = self.convert()
        pt = pkg.segments["picture-this"]
        self.assertTrue(pt.concealed)
        self.assertEqual([i.id for i in pt.items], [f"PT-{n:02d}" for n in range(1, 6)])
        self.assertEqual([i.asset.file for i in pt.items], [f"pt/{n:02d}.jpg" for n in range(1, 6)])
        raw = json.loads((self.out / "PACKAGE.json").read_text())
        seg = next(s for s in raw["segments"] if s["id"] == "picture-this")
        self.assertEqual({k for i in seg["items"] for k in i}, {"id", "kind", "visual"})
        pt_lines = [ln for ln in lines if ln.lstrip().startswith(("01", "02")) and "picture" in ln.lower()]
        self.assertEqual(pt_lines, [])
        self.assertTrue(any("picture-this: 5 of 5 stills" in ln and "concealed" in ln for ln in lines))

    def test_concealed_errors_name_numbers_only(self):
        img = self.src / "media/pt/03.jpg"
        img.write_bytes(img.read_bytes() + b"x")
        msg = self.refused("picture-this prompt 03")
        self.assertNotIn("media/pt", msg)

    # --------------------------------------------------------------------------------- integrity
    def test_hash_mismatch_refused_and_nothing_left(self):
        img = self.src / "media/ro/02.jpg"
        img.write_bytes(img.read_bytes()[:-1] + b"\x00")
        self.refused("roasts prompt 02: SHA-256")

    def test_symlinked_still_refused(self):
        img = self.src / "media/ro/04.jpg"
        real = self.base / "elsewhere.jpg"
        real.write_bytes(img.read_bytes())
        img.unlink()
        img.symlink_to(real)
        self.refused("roasts prompt 04: not a regular file")

    def test_bad_manifest_refused(self):
        self.rewrite(lambda m: m["segments"][0]["assets"][0].update(punchline="x"))
        self.refused("fields not allowed")

    def test_output_must_be_new(self):
        self.out.mkdir()
        with self.assertRaises(P.PackageError):
            self.convert()
        self.assertEqual(list(self.out.iterdir()), [])

    def test_output_is_private(self):
        self.convert()
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
        for p in self.out.rglob("*"):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700 if p.is_dir() else 0o600, p)

    # ------------------------------------------------------------------------------------- rights
    def test_rights_required(self):
        self.refused("rights must be", rights="unknown")
        self.refused("licence", rights="licensed")
        self.refused("cleared_at", cleared_at=date(2026, 12, 20))
        pkg, _ = self.convert(rights="licensed", license_="Owner's own licence for Box 2")
        self.assertEqual(pkg.segments["roasts"].items[0].asset.license, "Owner's own licence for Box 2")

    # --------------------------------------------------------------------------------------- news
    def test_stories_pair_stills_with_verified_reports(self):
        stories = {"stories": [reported(1, still="NEWS-02"), {"id": "s2", "kind": "satire",
                                                              "headline": "Satire fixture"}]}
        pkg, lines = self.convert(stories=stories)
        news = pkg.segments["newsroom"]
        self.assertEqual(news.format, "newsroom")
        first = news.items[0]
        self.assertEqual(first.subtext, "Source: Example Wire, Dec 10, 2026")
        self.assertEqual(first.label, P.LABEL_ILLUSTRATION)
        self.assertEqual(first.asset.file, "news/02.jpg")
        self.assertEqual(news.items[1].label, P.LABEL_SATIRE)
        self.assertFalse((self.out / "news/01.jpg").exists())       # unused stills are not copied
        self.assertTrue(any("2 still(s) not used" in ln for ln in lines))

    def test_stories_follow_the_news_rules(self):
        bad = reported(1)
        bad["headline_source"] = "rewritten"
        self.refused("verbatim", stories={"stories": [bad]})
        self.refused("not one of the package's Newsroom stills", stories={"stories": [reported(1, "NEWS-09")]})
        self.refused("used twice", stories={"stories": [reported(1, "NEWS-01"), reported(2, "NEWS-01")]})
        late = reported(1)
        late["source"]["published"] = "2026-12-12"                   # after the show date
        self.refused("future", stories={"stories": [late]})
        self.refused("unexpected key", stories={"stories": [dict(reported(1), image="x.jpg")]})

    def test_without(self):
        pkg, _ = self.convert(without=["picture-this", "newsroom"])
        self.assertEqual(pkg.order, ("roasts",))
        self.assertFalse((self.out / "pt").exists())
        shutil.rmtree(self.out)
        self.refused("contradict", stories={"stories": [reported(1)]}, without=["newsroom"])

    def test_pick_keeps_chosen_numbers(self):
        pkg, lines = self.convert(pick=C.parse_pick(["roasts=1-2,4", "picture-this=5", "newsroom=3"]))
        self.assertEqual([i.id for i in pkg.segments["roasts"].items], ["RO-01", "RO-02", "RO-04"])
        self.assertEqual([i.id for i in pkg.segments["picture-this"].items], ["PT-05"])
        self.assertEqual([i.id for i in pkg.segments["newsroom"].items], ["NEWS-03"])
        self.assertFalse((self.out / "ro/03.jpg").exists())
        self.assertTrue(any("roasts: 3 of 5 stills, 3 min" in ln for ln in lines))

    def test_pick_refusals(self):
        for bad in (["roasts"], ["roasts=a"], ["roasts=3-1"], ["other=1"], ["roasts=0"]):
            with self.assertRaises(P.PackageError):
                C.parse_pick(bad)
        self.refused("no item numbered 09", pick={"roasts": [9]})
        self.refused("not being converted", pick={"roasts": [1]}, without=["roasts"])
        self.refused("contradict", pick={"newsroom": [1]}, stories={"stories": [reported(1)]})

    # ---------------------------------------------------------------------------------------- CLI
    def test_cli(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = C.main([str(self.src), str(self.out), "--cleared-by", "Owner", "--statement", "Cleared",
                         "--rights", "generated", "--cleared-at", "2026-12-12"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("package written to", out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = C.main([str(self.src), str(self.out), "--cleared-by", "Owner", "--statement", "Cleared",
                         "--rights", "generated"])
        self.assertEqual(rc, 2)
        self.assertIn("REFUSED", err.getvalue())


if __name__ == "__main__":
    unittest.main()
