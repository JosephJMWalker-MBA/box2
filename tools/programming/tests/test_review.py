"""Post-show review: suggestions with reasons, owner decisions kept apart, the Big Joke export and its checks.

Synthetic ledger records and captions only. The export goes through the real ``ledger.export``."""
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from tools.programming import ledger as L
from tools.programming import review as R

T0 = 1_797_000_000.0          # an arbitrary evening; only differences matter


def records():
    s, p = "set-1", "pkg-test"
    base = {"session": s, "package": p}
    return [dict(base, t=T0, event="item_started", segment="roasts", item="r-1", number=1, role="item",
                 kind="still", how="auto"),
            dict(base, t=T0 + 50, event="scored", source="host", delta=1, total=1),
            dict(base, t=T0 + 60, event="item_ended"),
            dict(base, t=T0 + 60, event="item_started", segment="picture-this", item="pt-3", number=3,
                 role="item", kind="still", how="performer"),
            dict(base, t=T0 + 64, event="program_audio", start=T0 + 64, end=T0 + 70, kind="laugh"),
            dict(base, t=T0 + 69, event="laugh_requested", source="host"),
            dict(base, t=T0 + 95, event="highlight", source="performer", note="the umbrella"),
            dict(base, t=T0 + 120, event="item_ended")]


def captions():
    def c(a, b, text):
        return {"start_epoch": T0 + a, "end_epoch": T0 + b, "text": text}
    return [c(2, 6, "Welcome to the roast"), c(8, 12, "she brought her own chair"),
            c(30, 36, "and the chair brought a lawyer"), c(38.5, 42, "objection sustained"),
            c(61, 63, "what am I looking at"), c(65, 68, "HA HA HA"),          # Box 2's laugh playing
            c(80, 85, "so the umbrella is the landlord"), c(86, 90, "rent is due when it rains")]


def make_export(consent="consent form 12"):
    return json.loads(json.dumps(L.export(records(), None, captions(), session="set-1", consent=consent)))


class CandidateTests(unittest.TestCase):
    def test_reasons_are_recorded_and_strength_follows_a_persons_signal(self):
        cands = R.candidates(make_export())
        by_rule = {}
        for c in cands:
            for r in c["reasons"]:
                by_rule.setdefault(r["rule"], []).append(c)
            self.assertEqual(c["found_by"], R.FINDER)
            self.assertRegex(c["id"], R.CANDIDATE_ID.pattern)
        self.assertIn("score", by_rule)
        self.assertIn("highlight", by_rule)
        self.assertIn("pause_after", by_rule)
        score = by_rule["score"][0]
        self.assertEqual(score["strength"], "marked")
        self.assertEqual(score["segment"], "roasts")
        hl = by_rule["highlight"][0]
        self.assertEqual(hl["reasons"][0]["note"], "the umbrella")
        self.assertEqual([s["text"] for s in hl["spans"]],
                         ["so the umbrella is the landlord", "rent is due when it rains"])
        self.assertIn("pause_after", {r["rule"] for r in score["reasons"]}, "a pause inside it was listed twice")
        self.assertFalse([c for c in cands if c["start"] == T0 + 30 and c is not score])
        self.assertEqual([s["text"] for s in score["spans"]], ["and the chair brought a lawyer", "objection sustained"])
        pause_only = [c for c in cands if {r["rule"] for r in c["reasons"]} == {"pause_after"}]
        self.assertTrue(all(c["strength"] == "pause only" for c in pause_only))

    def test_box2s_own_sound_and_requested_laughter_never_count(self):
        cands = R.candidates(make_export())
        for c in cands:
            for s in c["spans"]:
                self.assertNotIn("program_audio", s, "a caption heard over Box 2's sound became a suggestion")
                self.assertNotEqual(s.get("text"), "HA HA HA")
            self.assertNotIn("laugh_requested", {r["rule"] for r in c["reasons"]})
        # the pause around the laugh is not the performer's pause
        self.assertFalse(any(c["start"] == T0 + 61 and {r["rule"] for r in c["reasons"]} == {"pause_after"}
                             for c in cands))

    def test_exact_words_and_times_are_kept_unchanged(self):
        exp = make_export()
        cap = {(c["start_epoch"], c["end_epoch"]): c["text"] for c in captions()}
        for c in R.candidates(exp):
            for s in c["spans"]:
                self.assertEqual(s["text"], cap[(s["start_epoch"], s["end_epoch"])])

    def test_times_only_export_has_no_words(self):
        cands = R.candidates(make_export(consent=""))
        self.assertTrue(cands)
        for c in cands:
            for s in c["spans"]:
                self.assertNotIn("text", s)

    def test_audience_reactions_need_several_viewers(self):
        exp = make_export()
        end = T0 + 12
        few = [{"t": end + 1, "kind": "laugh"}, {"t": end + 2, "kind": "laugh"}]
        many = few + [{"t": end + 3, "kind": "fire"}]
        self.assertFalse(any("audience_reactions" in {r["rule"] for r in c["reasons"]}
                             for c in R.candidates(exp, few)))
        hits = [c for c in R.candidates(exp, many) if "audience_reactions" in {r["rule"] for r in c["reasons"]}]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["strength"], "audience")
        self.assertEqual([s["text"] for s in hits[0]["spans"]], ["she brought her own chair"])

    def test_ids_are_stable(self):
        a = [c["id"] for c in R.candidates(make_export())]
        b = [c["id"] for c in R.candidates(make_export())]
        self.assertEqual(a, b)

    def test_manual_moment(self):
        exp = make_export()
        c = R.manual_candidate(exp, T0 + 29, T0 + 43)
        self.assertEqual([s["text"] for s in c["spans"]], ["and the chair brought a lawyer", "objection sustained"])
        self.assertEqual(c["found_by"], "owner")
        with self.assertRaises(R.ReviewError):
            R.manual_candidate(exp, T0 + 200, T0 + 210)
        with self.assertRaises(R.ReviewError):
            R.manual_candidate(exp, T0 + 10, T0 + 5)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "review"
        self.exp = make_export()
        self.export_bytes = json.dumps(self.exp, sort_keys=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_decisions_are_kept_apart_and_nothing_is_deleted(self):
        rev = R.Review(self.dir, "2026-12-13-set-1-words.json")
        cands = rev.all_candidates(self.exp)
        first, second = cands[0]["id"], cands[1]["id"]
        rev.decide(first, "approved", by="owner", note="keep", tags=["Roast", "chair"],
                   transcription="She brought her own chair.")
        rev.decide(second, "set_aside", by="owner")
        again = {c["id"]: c for c in rev.all_candidates(self.exp)}
        self.assertEqual(len(again), len(cands), "setting aside removed a candidate")
        self.assertEqual(again[second]["decision"]["status"], "set_aside")
        d = again[first]["decision"]
        self.assertEqual(d["tags"], ["roast", "chair"])
        self.assertEqual(d["owner_transcription"], "She brought her own chair.")
        self.assertNotIn("She brought", json.dumps(again[first]["spans"]), "the owner's text replaced the transcript")
        self.assertEqual(stat.S_IMODE(os.stat(rev.path).st_mode), 0o600)
        self.assertEqual(json.dumps(self.exp, sort_keys=True), self.export_bytes, "the export was changed")

    def test_refusals(self):
        rev = R.Review(self.dir, "x.json")
        cid = rev.all_candidates(self.exp)[0]["id"]
        for args in ((cid, "published"), ("c-nothex", "approved")):
            with self.assertRaises(R.ReviewError):
                rev.decide(*args, by="owner")
        with self.assertRaises(R.ReviewError):
            rev.decide(cid, "approved", by="owner", note="x" * (R.MAX_NOTE + 1))
        with self.assertRaises(R.ReviewError):
            rev.decide(cid, "approved", by="owner", tags=["<script>"])
        with self.assertRaises(R.ReviewError):
            R.Review(self.dir, "../escape.json")
        rec = rev.decide(cid, "approved", by="owner", note="a\x00b\x1b[31m\nc")
        self.assertEqual(rec["note"], "ab[31m\nc")

    def test_damaged_review_file_is_left_alone(self):
        rev = R.Review(self.dir, "x.json")
        self.dir.mkdir(parents=True)
        rev.path.write_text("{not json")
        with self.assertRaises(R.ReviewError):
            rev.decide(rev_id := R.candidates(self.exp)[0]["id"], "approved", by="owner")
        self.assertEqual(rev.path.read_text(), "{not json")
        self.assertTrue(rev_id)

    def test_manual_moments_persist(self):
        rev = R.Review(self.dir, "x.json")
        c = rev.add_manual(self.exp, T0 + 29, T0 + 43)
        rev.add_manual(self.exp, T0 + 29, T0 + 43)
        self.assertEqual(len(rev.load()["manual"]), 1)
        self.assertIn(c["id"], {x["id"] for x in rev.all_candidates(self.exp)})


class BigJokeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _approved(self, consent="consent form 12"):
        exp = make_export(consent)
        rev = R.Review(self.dir, "e.json")
        cands = rev.all_candidates(exp)
        rev.decide(cands[0]["id"], "approved", by="owner", note="opener", transcription="typed by me")
        rev.decide(cands[1]["id"], "set_aside", by="owner")
        return exp, rev, cands

    def test_only_approved_items_with_words_and_provenance(self):
        exp, rev, cands = self._approved()
        data = R.bigjoke_export(exp, rev)
        self.assertEqual(R.validate_bigjoke(data), [])
        self.assertEqual([i["id"] for i in data["items"]], [cands[0]["id"]])
        it = data["items"][0]
        self.assertEqual(it["material"]["origin"], "performer")
        self.assertEqual(it["material"]["transcription"], "automatic speech recognition, unedited")
        self.assertTrue(all("text" in s for s in it["material"]["spans"]))
        self.assertTrue(it["owner_additions"]["origin"].startswith("owner"))
        self.assertEqual(it["owner_additions"]["owner_transcription"], "typed by me")
        self.assertEqual(data["notice"], L.NOTICE)
        self.assertEqual(data["source"]["consent_ref"], "consent form 12")
        self.assertIn("prompt", it)
        self.assertIn("origin", it["prompt"])

    def test_times_only_has_no_words(self):
        exp, rev, _ = self._approved(consent="")
        data = R.bigjoke_export(exp, rev)
        self.assertEqual(R.validate_bigjoke(data), [])
        self.assertFalse(data["source"]["words_included"])
        self.assertNotIn("text", json.dumps(data["items"][0]["material"]["spans"]))

    def test_validator_catches_what_a_receiver_should_refuse(self):
        exp, rev, _ = self._approved()
        good = R.bigjoke_export(exp, rev)

        def broken(f):
            d = json.loads(json.dumps(good))
            f(d)
            return R.validate_bigjoke(d)
        self.assertTrue(broken(lambda d: d.update(notice="proof of authorship")))
        self.assertTrue(broken(lambda d: d["source"].update(consent_ref=None)))
        self.assertTrue(broken(lambda d: d["items"][0]["review"].update(status="pending")))
        self.assertTrue(broken(lambda d: d["items"][0]["material"].update(origin="generated")))
        self.assertTrue(broken(lambda d: d["items"][0]["material"]["spans"][0].pop("text")))
        self.assertTrue(broken(lambda d: d["items"][0]["owner_additions"].update(origin="performer")))
        self.assertTrue(broken(lambda d: d["items"].append(d["items"][0])))

    def test_schema_file_matches_the_format(self):
        schema = json.loads((Path(__file__).resolve().parents[3] / "docs" / "design" /
                             "big_joke_export.schema.json").read_text())
        self.assertEqual(schema["properties"]["format"]["const"], R.BIGJOKE_FORMAT)
        self.assertEqual(schema["properties"]["notice"]["const"], L.NOTICE)

    def test_cli(self):
        exp, rev, _ = self._approved()
        ex_dir = self.dir / "exports"
        ex_dir.mkdir()
        (ex_dir / "e.json").write_text(json.dumps(exp))
        out = self.dir / "bj.json"
        self.assertEqual(R.main(["bigjoke", str(ex_dir / "e.json"), "--reviews", str(self.dir), "--out",
                                 str(out)]), 0)
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o600)
        self.assertEqual(R.main(["validate", str(out)]), 0)
        self.assertEqual(R.main(["candidates", str(ex_dir / "e.json"), "--reviews", str(self.dir)]), 0)
        (self.dir / "bad.json").write_text("{}")
        self.assertEqual(R.main(["candidates", str(self.dir / "bad.json")]), 1)


if __name__ == "__main__":
    unittest.main()
