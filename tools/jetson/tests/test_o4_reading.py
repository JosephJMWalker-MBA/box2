"""O4 (Issue #11 Oration): reading practice - spoken (original ASR) vs source text vs alignment, private feedback,
timed exports that withhold private details and the source text unless the owner asks.

Synthetic sessions only (no camera, microphone, recognizer or network). The source text below is invented for the
test; BOX2 never fetches or completes a source text.
"""
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_archive  # noqa: E402
import box2_reading as br  # noqa: E402
import box2_sessions as bs  # noqa: E402

STREAM = sup.JETSON / "box2_stream.py"
SOURCE = ("The lantern by the river burns all night. We carry the water up the hill at dawn. "
          "Nobody counts the steps; everybody remembers the view.")
PRIVATE_NOTE = "remember to breathe before the hill line"


def words(*items):
    return [{"word": w, "start": a, "end": b} for w, a, b in items]


def program(target="1"):
    return {"profile": "speech_practice", "label": "Speech practice", "category": "oration",
            "metadata": {"speaker": {"value": "Test Speaker", "public": True},
                         "target_minutes": {"value": target, "public": True},
                         "notes": {"value": PRIVATE_NOTE, "public": False}},
            "news": [], "entered_by": "cli:owner", "metadata_note": "entered by the operator"}


def make_session(store, *, with_words=True, prog=True, finish=True, title="reading"):
    """Two segments (0 s and 30 s). Segment 0 reads sentence 1 with a filler; segment 1 reads sentence 2 with one
    word dropped and one added; sentence 3 is never read."""
    s = store.create_session(bs.KIND_PRIVATE_REHEARSAL, title=title,
                             provenance={"program": program()} if prog else None)
    store.mark_recording(s["id"])
    store.add_segment(s["id"], 0, "seg-00000.mp4", 0.0, 30.0)
    store.add_segment(s["id"], 1, "seg-00001.mp4", 30.0, 30.0)
    run = store.start_asr_run(s["id"], "fake", "m", {})
    first = {"start": 1.0, "end": 6.0, "text": " The lantern by the river, um, burns all night."}
    if with_words:
        first["words"] = words((" The", 1.0, 1.3), (" lantern", 1.3, 1.9), (" by", 1.9, 2.1), (" the", 2.1, 2.3),
                               (" river,", 2.3, 2.9), (" um,", 3.1, 3.4), (" burns", 5.5, 5.8), (" all", 5.8, 6.0),
                               (" night.", 6.0, 6.4))
    store.add_observations(s["id"], 0, run, [first], 0.0)
    second = {"start": 2.0, "end": 6.0, "text": " We carry water really up the hill at dawn."}
    if with_words:
        second["words"] = words((" We", 2.0, 2.2), (" carry", 2.2, 2.6), (" water", 2.6, 3.0), (" really", 3.0, 3.4),
                                (" up", 3.4, 3.6), (" the", 3.6, 3.7), (" hill", 3.7, 4.0), (" at", 4.0, 4.2),
                                (" dawn.", 4.2, 4.8))
    store.add_observations(s["id"], 1, run, [second], 30.0)
    store.finish_asr_run(run)
    if finish:
        store.finish(s["id"], "test")
    return s["id"]


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.store = self.home.store()

    def test_normalize_matches_case_punctuation_and_curly_apostrophes(self):
        self.assertEqual(br.normalize("Don’t"), br.normalize("don't"))
        self.assertEqual([t[1] for t in br.tokenize("River, RIVER... river!")], ["river"] * 3)
        self.assertEqual(br.tokenize("— … ;"), [])

    def test_spoken_words_use_segment_offsets_and_mark_estimates(self):
        sid = make_session(self.store)
        sp = br.spoken_words(self.store, sid)
        self.assertFalse(any(w["estimated"] for w in sp))
        dawn = [w for w in sp if w["n"] == "dawn"][0]
        self.assertAlmostEqual(dawn["start"], 34.2)  # 30 s segment offset + 4.2 s word time
        sid2 = make_session(self.store, with_words=False)
        sp2 = br.spoken_words(self.store, sid2)
        self.assertTrue(all(w["estimated"] for w in sp2))
        self.assertTrue(all(32.0 <= w["start"] <= 36.0 for w in sp2 if w["obs"] == sp2[-1]["obs"]))

    def test_align_reports_skipped_changed_added_and_times(self):
        sid = make_session(self.store)
        a = br.align(br.tokenize(SOURCE), br.spoken_words(self.store, sid))
        self.assertEqual(a["ref_words"], 25)
        ops = {o["op"] for o in a["ops"]}
        self.assertEqual(ops, {"match", "skipped", "added"})
        self.assertEqual(a["matched"], 16)   # 8 + 8 (the second "the" was dropped)
        self.assertEqual(a["coverage"], round(16 / 25, 4))
        self.assertEqual(a["ref_times"][0], [1.0, 1.3])
        hill = [i for i, t in enumerate(br.tokenize(SOURCE)) if t[1] == "hill"][0]
        self.assertEqual(a["ref_times"][hill], [33.7, 34.0])
        tail = br.tokenize(SOURCE)[-1]
        self.assertEqual(tail[1], "view")
        self.assertIsNone(a["ref_times"][-1])
        added = [o for o in a["ops"] if o["op"] == "added"]
        self.assertEqual(len(added), 1)
        self.assertEqual(a["spoken_words"], 17)  # the filler is left out of the comparison

    def test_changed_word_is_reported_as_changed(self):
        ref = br.tokenize("carry the water")
        sp = [{"w": w, "n": w, "start": i, "end": i + 0.5, "obs": 1, "estimated": False}
              for i, w in enumerate(["carry", "a", "water"])]
        a = br.align(ref, sp)
        self.assertEqual([o["op"] for o in a["ops"]], ["match", "changed", "match"])

    def test_feedback_counts_fillers_pauses_and_target(self):
        sid = make_session(self.store)
        fb = br.Reading(self.store, sid).feedback()
        self.assertEqual(fb["fillers"], {"um": 1})
        self.assertEqual(fb["filler_count"], 1)
        self.assertEqual(fb["words_spoken"], 17)
        self.assertGreaterEqual(fb["pauses"]["count"], 2)  # 3.4 -> 5.5 and the gap between segments
        self.assertGreaterEqual(fb["pauses"]["long"], 1)
        self.assertEqual(fb["target_s"], 60)
        self.assertFalse(fb["estimated_timing"])
        self.assertEqual(fb["reference"] if "reference" in fb else None, None)  # no source text attached yet
        text = br.feedback_text(fb)
        self.assertIn("Target 1:00", text)
        self.assertIn("um x1", text)
        self.assertIn("not as mistakes", text)

    def test_feedback_without_speech_is_honest(self):
        fb = br.feedback([], None, None)
        self.assertEqual(fb["words_spoken"], 0)
        self.assertIn("No recognized speech", br.feedback_text(fb))

    def test_aligned_lines_split_on_sentences_and_untimed_lines_are_not_exported(self):
        sid = make_session(self.store)
        a = br.align(br.tokenize(SOURCE), br.spoken_words(self.store, sid))
        lines = br.aligned_lines(SOURCE, a)
        self.assertEqual([ln["text"] for ln in lines][:2], ["The lantern by the river burns all night",
                                                             "We carry the water up the hill at dawn"])
        self.assertEqual(lines[0]["start_s"], 1.0)
        self.assertEqual(lines[1]["matched"], lines[1]["words"] - 1)
        self.assertTrue(all(ln["start_s"] is None for ln in lines[2:]))
        timed = br.timed_only(lines)
        self.assertEqual(len(timed), 2)
        self.assertFalse(any("view" in t["text"] for t in timed))


class ReadingFolderTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.store = self.home.store()

    def test_attach_is_private_hashed_and_recorded_without_the_text(self):
        sid = make_session(self.store)
        r = br.Reading(self.store, sid)
        meta = r.attach(SOURCE, note="draft 3", by="cli:owner")
        self.assertEqual(meta["words"], 25)
        self.assertEqual(mode(r.dir), 0o700)
        for name in ("reference.txt", "reference.json"):
            self.assertEqual(mode(r.dir / name), 0o600, name)
        self.assertEqual(r.reference()[0], SOURCE)
        self.assertTrue(str(r.dir).startswith(str(self.store.media_dir(self.store.require(sid)))))
        ev = [e for e in self.store.events(sid) if e["event"] == "reading_reference_attached"]
        self.assertEqual(len(ev), 1)
        self.assertNotIn("lantern", json.dumps(self.store.events(sid)))
        a = r.align()
        self.assertEqual(mode(r.dir / "alignment.json"), 0o600)
        self.assertNotIn("lantern", (r.dir / "alignment.json").read_text())  # positions and times, not the text

    def test_attach_is_refused_while_the_session_is_active(self):
        sid = make_session(self.store, finish=False)
        with self.assertRaisesRegex(br.ReadingError, "finish the session"):
            br.Reading(self.store, sid).attach(SOURCE)
        self.assertFalse((self.store.media_dir(self.store.require(sid)) / br.READING_DIR).exists())

    def test_attach_rejects_empty_and_oversized_text_and_strips_control_characters(self):
        sid = make_session(self.store)
        r = br.Reading(self.store, sid)
        for bad in ("", "  ;; -- ", "x " * (br.MAX_REFERENCE_WORDS + 1), "y" * (br.MAX_REFERENCE_CHARS + 1)):
            with self.subTest(n=len(bad)):
                with self.assertRaises(br.ReadingError):
                    r.attach(bad)
        r.attach("one\x00 two\x1b[31m three\r\nfour")
        self.assertEqual(r.reference()[0], "one two[31m three\nfour")

    def test_original_asr_is_never_changed_by_alignment(self):
        sid = make_session(self.store)
        before = self.store.observations(sid)
        r = br.Reading(self.store, sid)
        r.attach(SOURCE)
        r.align()
        r.feedback()
        r.aligned_lines()
        r.remove()
        self.assertEqual(self.store.observations(sid), before)
        with self.store.connect() as db:
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("UPDATE asr_observations SET text = 'corrected' WHERE session_id = ?", (sid,))

    def test_alignment_goes_stale_when_the_source_or_transcript_changes(self):
        sid = make_session(self.store)
        r = br.Reading(self.store, sid)
        r.attach(SOURCE)
        first = r.align()
        self.assertIsNotNone(r.alignment())
        r.attach(SOURCE + " One more line.")
        self.assertFalse((r.dir / "alignment.json").exists())
        self.assertIsNone(r.alignment())
        second = r.ensure_alignment()
        self.assertEqual(second["ref_words"], first["ref_words"] + 3)
        run = self.store.start_asr_run(sid, "fake", "m2", {})
        self.store.add_observations(sid, 1, run, [{"start": 10.0, "end": 14.0,
                                                    "text": " Nobody counts the steps"}], 30.0)
        self.assertIsNone(r.alignment())  # the transcript changed: recompute rather than reuse
        self.assertGreater(r.ensure_alignment()["matched"], second["matched"])

    def test_a_tampered_source_text_is_refused(self):
        sid = make_session(self.store)
        r = br.Reading(self.store, sid)
        r.attach(SOURCE)
        (r.dir / "reference.txt").write_text(SOURCE.replace("river", "ocean"))
        with self.assertRaisesRegex(br.ReadingError, "does not match"):
            r.reference()

    def test_feedback_with_source_reports_coverage_and_where_to_check(self):
        sid = make_session(self.store)
        r = br.Reading(self.store, sid)
        r.attach(SOURCE)
        fb = r.feedback()
        ref = fb["reference"]
        self.assertEqual(ref["words"], 25)
        self.assertEqual(ref["matched"], 16)
        self.assertEqual(ref["skipped"]["words"], 9)
        self.assertEqual(ref["added"]["words"], 1)
        text = br.feedback_text(fb)
        self.assertIn("64% of 25 words recognized as read", text)
        self.assertIn("Check near", text)

    def test_remove_and_delete_session_remove_the_reading_folder(self):
        sid = make_session(self.store)
        r = br.Reading(self.store, sid)
        r.attach(SOURCE)
        r.align()
        self.assertTrue(r.remove())
        self.assertIsNone(r.reference())
        self.assertFalse(r.remove())
        r.attach(SOURCE)
        folder = r.dir
        self.store.delete_session(sid, "test")
        self.assertFalse(folder.exists())


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.store = self.home.store()
        self.dest = self.home.root / "exports"

    def files_text(self, out):
        return "\n".join(p.read_text(errors="replace") for p in Path(out).rglob("*") if p.is_file())

    def test_default_export_withholds_source_text_and_private_fields(self):
        sid = make_session(self.store)
        br.Reading(self.store, sid).attach(SOURCE)
        out = box2_archive.export_session(self.store, sid, self.dest)
        self.assertEqual(box2_archive.verify_export(out), [])
        names = {p.name for p in out.iterdir()}
        self.assertIn("reading.feedback.json", names)
        self.assertFalse(names & {"reading.source.txt", "reading.alignment.json", "reading.aligned.srt"})
        manifest = json.loads((out / "manifest.json").read_text())
        layer = manifest["layers"]["reading"]
        self.assertTrue(layer["source_text_attached"])
        self.assertFalse(layer["source_text_included"])
        meta = manifest["session"]["provenance"]["program"]["metadata"]
        self.assertIsNone(meta["notes"]["value"])
        self.assertEqual(meta["speaker"]["value"], "Test Speaker")
        everything = self.files_text(out)
        self.assertNotIn(PRIVATE_NOTE, everything)
        self.assertNotIn("everybody remembers the view", everything)
        self.assertIn("lantern", everything)  # the spoken layer (original ASR) is the session's own transcript
        fb = json.loads((out / "reading.feedback.json").read_text())
        self.assertEqual(fb["reference"]["matched"], 16)

    def test_opt_in_export_includes_source_alignment_timed_captions_and_private_fields(self):
        sid = make_session(self.store)
        br.Reading(self.store, sid).attach(SOURCE, note="draft 3")
        out = box2_archive.export_session(self.store, sid, self.dest, include_reference=True,
                                          include_private_program=True)
        self.assertEqual(box2_archive.verify_export(out), [])
        self.assertEqual((out / "reading.source.txt").read_text(), SOURCE)
        srt = (out / "reading.aligned.srt").read_text()
        self.assertIn("00:00:01,000 --> ", srt)
        self.assertIn("We carry the water up the hill at dawn", srt)  # the source wording, timed by the spoken
        self.assertNotIn("view", srt)  # never read, so never given a time
        manifest = json.loads((out / "manifest.json").read_text())
        layer = manifest["layers"]["reading"]
        self.assertTrue(layer["source_text_included"])
        self.assertEqual(layer["source_record"]["note"], "draft 3")
        self.assertIn("did not fetch", layer["note"])
        self.assertEqual(manifest["session"]["provenance"]["program"]["metadata"]["notes"]["value"], PRIVATE_NOTE)
        self.assertEqual(json.loads((out / "transcript.original.jsonl").read_text().splitlines()[1])["text"].strip(),
                         "We carry water really up the hill at dawn.")  # the original layer is not corrected

    def test_comedy_session_without_program_or_source_has_no_reading_layer(self):
        sid = make_session(self.store, prog=False)
        out = box2_archive.export_session(self.store, sid, self.dest, make_zip=False)
        manifest = json.loads((out / "manifest.json").read_text())
        self.assertNotIn("reading", manifest["layers"])
        self.assertFalse(any(p.name.startswith("reading.") for p in out.iterdir()))
        self.assertEqual(box2_archive.verify_export(out), [])


class CliTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))
        self.store = self.home.store()
        self.src = self.home.root / "source.txt"
        self.src.write_text(SOURCE)

    def cli(self, *args, ok=True, stdin=None):
        env = dict(os.environ, BOX2_HOME=str(self.home.paths.home))
        out = subprocess.run([sys.executable, str(STREAM), *args], capture_output=True, text=True, timeout=120,
                             env=env, input=stdin)
        if ok is not None:
            self.assertEqual(out.returncode == 0, ok, f"{args}: rc={out.returncode}\n{out.stdout}\n{out.stderr}")
        return out

    def test_reading_commands_end_to_end(self):
        sid = make_session(self.store)
        out = self.cli("reading", sid, "attach", str(self.src), "--note", "draft 3")
        self.assertIn("25 words", out.stdout)
        self.assertIn("64% of it was recognized as read", out.stdout)
        self.assertIn("never on air", out.stdout)
        show = self.cli("reading", sid, "show").stdout
        self.assertIn("Program: Speech practice", show)
        self.assertIn("Spoken: 2 recognized passage(s)", show)
        self.assertIn("(draft 3)", show)
        fb = self.cli("reading", sid, "feedback").stdout
        self.assertIn("Filler words: um x1", fb)
        self.assertEqual(json.loads(self.cli("reading", sid, "feedback", "--json").stdout)["reference"]["matched"], 16)
        aligned = self.cli("reading", sid, "aligned").stdout
        self.assertIn("0:01  The lantern by the river burns all night", aligned)
        self.assertIn("[1 word(s) not heard]", aligned)
        self.assertIn("  --    Nobody counts the steps", aligned)
        srt = self.cli("reading", sid, "aligned", "--format", "srt").stdout
        self.assertIn("00:00:30,", srt.replace("00:00:32,", "00:00:30,"))
        self.assertEqual(srt.count(" --> "), 2)
        self.assertIn("Aligned: 64%", self.cli("reading", sid, "align").stdout)
        self.assertIn("Source text removed.", self.cli("reading", sid, "remove").stdout)
        self.assertIn("none attached", self.cli("reading", sid, "show").stdout)
        audit = self.home.paths.audit.read_text()
        self.assertIn("reading_attach", audit)
        self.assertNotIn("lantern", audit)
        self.assertNotIn("draft 3", audit)

    def test_attach_from_stdin_and_refusals(self):
        sid = make_session(self.store)
        self.assertIn("25 words", self.cli("reading", sid, "attach", "-", stdin=SOURCE).stdout)
        active = make_session(self.store, finish=False, title="live")
        out = self.cli("reading", active, "attach", str(self.src), ok=False)
        self.assertIn("finish the session", out.stderr + out.stdout)
        out = self.cli("reading", sid, "attach", str(self.home.root / "missing.txt"), ok=False)
        self.assertIn("cannot read", out.stderr + out.stdout)
        out = self.cli("reading", sid, "frobnicate", ok=False)
        self.assertIn("usage: box2-stream reading", out.stderr + out.stdout)
        blank = make_session(self.store, title="blank")
        out = self.cli("reading", blank, "aligned", ok=False)
        self.assertIn("no source text", out.stderr + out.stdout)

    def test_export_flags(self):
        sid = make_session(self.store)
        self.cli("reading", sid, "attach", str(self.src))
        dest = self.home.root / "x"
        self.cli("export", sid, "--dest", str(dest), "--no-media")
        self.cli("export", sid, "--dest", str(dest), "--no-media", "--include-reference", "--include-private")
        first, second = sorted(dest.iterdir())
        self.assertFalse((first / "reading.source.txt").exists())
        self.assertTrue((second / "reading.source.txt").exists())
        self.assertIn(PRIVATE_NOTE, (second / "manifest.json").read_text())
        self.assertNotIn(PRIVATE_NOTE, (first / "manifest.json").read_text())
        exports = [e for e in self.home.audit_events() if e.get("command") == "export"]
        self.assertEqual(len(exports), 2)
        flagged = [e for e in exports if e.get("reference")]
        self.assertEqual(len(flagged), 1)
        self.assertTrue(flagged[0].get("private_program"))
        self.assertNotIn(PRIVATE_NOTE, self.home.paths.audit.read_text())


try:
    from tools.jetson.tests.test_m5_console import ConsoleTestBase
except ImportError:  # run from tools/jetson
    from tests.test_m5_console import ConsoleTestBase  # type: ignore


class ConsoleReadingTests(ConsoleTestBase):
    def setUp(self):
        super().setUp()
        self.sid = make_session(self.app.store)
        self.login()

    def page(self):
        resp, data = self.request("GET", f"/sessions/{self.sid}")
        self.assertEqual(resp.status, 200)
        return data.decode()

    def test_reading_card_labels_layers_and_attaches_a_pasted_source(self):
        page = self.page()
        self.assertIn('id="reading"', page)
        self.assertIn("Speech practice", page)
        self.assertIn("BOX2 verified none of them", page)
        self.assertIn("(private)", page)  # the private note is labelled, on this signed-in page only
        self.assertIn("Spoken</b>: Machine speech recognition", page)
        self.assertIn("none attached", page)
        self.assertIn("um x1", page)  # spoken-only feedback before any source text
        resp, _ = self.post(f"/sessions/{self.sid}/reading-attach", {"source": SOURCE, "note": "draft <3>"})
        self.assertEqual(resp.status, 303)
        self.assertTrue(resp.getheader("Location").endswith("#reading"))
        page = self.page()
        self.assertIn("64% recognized as read", page)
        self.assertIn("25 words", page)
        self.assertIn("(draft &lt;3&gt;)", page)
        self.assertNotIn("draft <3>", page)
        self.assertIn("Aligned reading", page)
        self.assertIn('data-seek="1.00">0:01</a> The lantern by the river burns all night', page)
        self.assertIn("not heard</span> Nobody counts the steps", page)
        resp, data = self.request("GET", f"/sessions/{self.sid}/transcript?layer=aligned&format=srt")
        self.assertEqual(resp.status, 200)
        self.assertIn(b"We carry the water up the hill at dawn", data)
        self.assertNotIn(b"view", data)
        resp, data = self.request("GET", f"/sessions/{self.sid}/transcript?layer=aligned&format=txt")
        self.assertIn(b"--\tNobody counts the steps", data)
        self.post(f"/sessions/{self.sid}/reading-remove")
        self.assertIn("none attached", self.page())
        resp, _ = self.request("GET", f"/sessions/{self.sid}/transcript?layer=aligned&format=srt")
        self.assertEqual(resp.status, 404)
        audit = self.home.paths.audit.read_text()
        self.assertEqual([a["command"] for a in self.home.audit_events() if a["event"] == "operator_command"],
                         ["reading_attach", "reading_download", "reading_download", "reading_remove"])
        self.assertNotIn("lantern", audit)
        self.assertNotIn("draft", audit)

    def test_attach_needs_csrf_and_refuses_empty_text(self):
        resp, _ = self.post(f"/sessions/{self.sid}/reading-attach", {"source": SOURCE}, csrf=False)
        self.assertIn(resp.status, (400, 403))
        resp, data = self.post(f"/sessions/{self.sid}/reading-attach", {"source": "  "}, accept_json=True)
        self.assertEqual(resp.status, 409)
        self.assertIn("no words", json.loads(data)["message"])
        self.assertIsNone(box2_reading_ref(self.app.store, self.sid))

    def test_export_form_controls_media_source_text_and_private_details(self):
        self.post(f"/sessions/{self.sid}/reading-attach", {"source": SOURCE})
        page = self.page()
        self.assertIn('name="reference" value="1"', page)
        self.assertIn('name="private" value="1"', page)

        def export(query):
            resp, data = self.request("GET", f"/sessions/{self.sid}/export.zip?{query}")
            self.assertEqual(resp.status, 200, data[:200])
            zf = zipfile.ZipFile(io.BytesIO(data))
            names = [n.split("/", 1)[1] for n in zf.namelist()]
            return names, json.loads(zf.read(f"{self.sid}/manifest.json"))
        names, manifest = export("form=1")  # nothing ticked
        self.assertNotIn("reading.source.txt", names)
        self.assertIn("reading.feedback.json", names)
        self.assertIsNone(manifest["session"]["provenance"]["program"]["metadata"]["notes"]["value"])
        names, manifest = export("form=1&media=1&reference=1&private=1")
        self.assertIn("reading.source.txt", names)
        self.assertIn("reading.aligned.srt", names)
        self.assertEqual(manifest["session"]["provenance"]["program"]["metadata"]["notes"]["value"], PRIVATE_NOTE)
        names, _ = export("")  # the old link: media, no source text
        self.assertNotIn("reading.source.txt", names)
        exports = [a for a in self.home.audit_events() if a.get("command") == "export"]
        self.assertEqual([bool(a.get("reference")) for a in exports], [False, True, False])
        self.assertEqual([bool(a.get("private_program")) for a in exports], [False, True, False])

    def test_no_reading_card_while_recording(self):
        live = make_session(self.app.store, finish=False, title="live")
        resp, data = self.request("GET", f"/sessions/{live}")
        self.assertNotIn(b'id="reading"', data)
        resp, data = self.post(f"/sessions/{live}/reading-attach", {"source": SOURCE}, accept_json=True)
        self.assertEqual(resp.status, 409)


def box2_reading_ref(store, sid):
    return br.Reading(store, sid).reference()


if __name__ == "__main__":
    unittest.main()
