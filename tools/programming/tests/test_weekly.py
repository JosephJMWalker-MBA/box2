"""Weekly content workflow: step-by-step building, refusals leave nothing behind, schedule fit, concealment."""
from __future__ import annotations

import contextlib
import io
import json
import stat
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from tools.programming import package as P
from tools.programming import testkit
from tools.programming import weekly as W

SHOW = date(2026, 12, 18)          # a Friday
SECRET_NAME = "zz-descriptive-source-name"


class WeeklyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.src = self.base / "downloads"
        self.folder = self.base / "week"

    def tearDown(self):
        self._tmp.cleanup()

    def stills(self, prefix, n, ext=".png"):
        out = []
        for k in range(1, n + 1):
            p = self.src / f"{prefix}-{k}{ext}"
            testkit.write_still(p, testkit.card(f"{prefix.upper()} {k}", "TEST CARD", size=(320, 180)))
            out.append(p)
        return out

    def manifest(self):
        return json.loads((self.folder / P.MANIFEST).read_text())

    def build(self, roasts=6, pt=6, dwell=117):
        W.new(self.folder, SHOW)
        W.add_story(self.folder, "Test fixture headline", "reported", source="Example Wire",
                    url="https://example.org/a", published="2026-12-17", verified_by="Host",
                    verified_at="2026-12-18", summary="The facts.", comments=["Host-only angle"],
                    image=self.stills("news", 1)[0], rights="generated")
        W.add_story(self.folder, "Satire fixture", "satire")
        W.add_images(self.folder, "roasts", self.stills("roast", roasts), "generated")
        W.add_images(self.folder, "picture-this", self.stills(SECRET_NAME, pt), "generated", shuffle=True)
        W.set_timing(self.folder, "roasts", dwell=dwell, card=3)
        W.set_timing(self.folder, "picture-this", dwell=dwell, card=3)
        W.clear_rights(self.folder, "Owner", "Generated for Box 2; cleared for broadcast", at=SHOW)

    # ---------------------------------------------------------------------------------- the flow
    def test_a_week_from_scratch_is_ready(self):
        self.build(roasts=15, pt=15, dwell=117)
        ready, lines = W.check(self.folder)
        self.assertTrue(ready, lines)
        self.assertIn("READY: the package loads with every check the show runs", lines)
        self.assertIn("roasts: 30.0 min in its 30-min slot", lines)
        pkg = P.load(self.folder)
        story = pkg.segments["newsroom"].items[0]
        self.assertEqual(story.subtext, "Source: Example Wire, Dec 17, 2026")
        self.assertEqual(story.label, P.LABEL_ILLUSTRATION)
        self.assertEqual(pkg.segments["newsroom"].items[1].label, P.LABEL_SATIRE)
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        for f in self.folder.rglob("*"):
            if f.is_file():
                self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f)

    def test_not_ready_until_rights_are_cleared(self):
        W.new(self.folder, SHOW, without=["newsroom", "picture-this", "improv"])
        W.add_images(self.folder, "roasts", self.stills("roast", 2), "generated")
        ready, lines = W.check(self.folder)
        self.assertFalse(ready)
        self.assertIn("NOT READY", lines[0])

    def test_schedule_notes(self):
        self.build(roasts=6, pt=6, dwell=60)
        _, lines = W.check(self.folder)
        self.assertTrue(any("roasts runs 6.3 min" in ln and "short of its 30-min slot" in ln for ln in lines))
        self.assertTrue(any(ln.startswith("newsroom: advanced by hand") for ln in lines))
        W.set_timing(self.folder, "roasts", dwell=600)
        _, lines = W.check(self.folder)
        self.assertTrue(any("longer than its 30-min slot" in ln for ln in lines))

    def test_a_night_without_slots(self):
        self.build()
        data = self.manifest()
        data["date"] = "2026-12-19"                                    # a Saturday
        (self.folder / P.MANIFEST).write_text(json.dumps(data))
        _, lines = W.check(self.folder)
        self.assertTrue(any("has no segments on 2026-12-19 (Saturday)" in ln for ln in lines))

    # ------------------------------------------------------------------------------- concealment
    def test_picture_this_names_never_kept_or_printed(self):
        out, err = io.StringIO(), io.StringIO()
        W.new(self.folder, SHOW)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = W.main(["images", str(self.folder), "picture-this", *map(str, self.stills(SECRET_NAME, 3)),
                         "--rights", "generated", "--shuffle"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "added 3 item(s) to picture-this: numbers 01 to 03")
        self.assertNotIn(SECRET_NAME, (self.folder / P.MANIFEST).read_text())
        self.assertEqual(sorted(p.name for p in (self.folder / "picture-this").iterdir()),
                         ["01.png", "02.png", "03.png"])
        bad = self.src / f"{SECRET_NAME}-bad.png"
        bad.write_bytes(b"not an image")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = W.main(["images", str(self.folder), "picture-this", str(bad), "--rights", "generated"])
        self.assertEqual(rc, 2)
        self.assertNotIn(SECRET_NAME, err.getvalue())

    def test_preview_never_decodes_concealed_pictures(self):
        self.build()
        import cv2
        real = cv2.imread
        read = []

        def spy(path, *a):
            read.append(path)
            return real(path, *a)

        with mock.patch.object(cv2, "imread", side_effect=spy):
            sheet = W.preview(self.folder, self.base / "contact.jpg")
        self.assertTrue(sheet.exists())
        self.assertEqual(stat.S_IMODE(sheet.stat().st_mode), 0o600)
        self.assertTrue(any("/roasts/" in p for p in read))
        self.assertFalse(any("/picture-this/" in p for p in read))

    # ---------------------------------------------------------------------------------- refusals
    def test_refused_change_leaves_the_folder_as_it_was(self):
        W.new(self.folder, SHOW)
        before = (self.folder / P.MANIFEST).read_text()
        with self.assertRaises(P.PackageError):
            W.add_story(self.folder, "Rewritten headline", "reported", source="Example Wire",
                        url="http://example.org/not-https", published="2026-12-17", verified_by="Host",
                        image=self.stills("news", 1)[0], rights="generated")
        self.assertEqual((self.folder / P.MANIFEST).read_text(), before)
        self.assertFalse((self.folder / "news").exists() and any((self.folder / "news").iterdir()))
        with self.assertRaises(P.PackageError):
            W.add_story(self.folder, "Future story", "reported", source="Example Wire",
                        url="https://example.org/b", published="2026-12-25", verified_by="Host")
        with self.assertRaises(P.PackageError):
            W.add_images(self.folder, "newsroom", self.stills("x", 1), "generated")
        with self.assertRaises(P.PackageError):
            W.add_images(self.folder, "roasts", self.stills("y", 1), "licensed")   # no licence named
        self.assertEqual((self.folder / P.MANIFEST).read_text(), before)

    def test_links_and_bad_files_refused(self):
        W.new(self.folder, SHOW)
        real = self.stills("roast", 1)[0]
        link = self.src / "link.png"
        link.symlink_to(real)
        with self.assertRaises(P.PackageError):
            W.add_images(self.folder, "roasts", [link], "generated")
        with self.assertRaises(P.PackageError):
            W.new(self.folder, SHOW)                                  # not empty

    def test_timing_rules_and_remove(self):
        self.build()
        with self.assertRaises(P.PackageError):
            W.set_timing(self.folder, "improv", dwell=60)
        W.set_timing(self.folder, "improv", topics=12)
        self.assertEqual(P.load(self.folder).segments["improv"].topics, 12)
        W.set_timing(self.folder, "roasts", manual=True)
        self.assertIsNone(P.load(self.folder).segments["roasts"].items[0].dwell_s)
        W.remove_item(self.folder, "roasts", 2)
        self.assertFalse((self.folder / "roasts/02.png").exists())
        self.assertEqual([i.id for i in P.load(self.folder).segments["roasts"].items],
                         ["01", "03", "04", "05", "06"])
        with self.assertRaises(P.PackageError):
            W.remove_item(self.folder, "roasts", 2)

    def test_sounds_are_prepared_and_replaced(self):
        self.build()
        src = self.src / "sting.wav"
        testkit.write_wav(src, 0.5, 500, rate=44100, channels=1)            # not yet the prepared format
        rel = W.add_sound(self.folder, "roasts", "intro", src, "generated")
        self.assertEqual(rel, "sounds/roasts/01.wav")
        rel2 = W.add_sound(self.folder, "roasts", "intro", src, "generated")
        self.assertFalse((self.folder / rel).exists())                       # the replaced sting is removed
        W.add_sound(self.folder, "roasts", "laughter", src, "generated")
        W.add_sound(self.folder, "picture-this", "intro", src, "generated")
        seg = P.load(self.folder).segments["roasts"]
        self.assertEqual(seg.sounds["intro"].file, rel2)
        self.assertEqual(len(seg.sounds["laughter"]), 1)
        self.assertTrue(P.load(self.folder).segments["picture-this"].sounds["intro"].file.endswith("/01.wav"))
        before = (self.folder / P.MANIFEST).read_text()
        bad = self.src / "not-audio.png"
        bad.write_bytes(b"\x89PNG\r\n\x1a\nnot audio")
        with self.assertRaises(P.PackageError):
            W.add_sound(self.folder, "roasts", "closing", bad, "generated")
        self.assertEqual((self.folder / P.MANIFEST).read_text(), before)
        self.assertEqual(sorted(p.name for p in (self.folder / "sounds/roasts").iterdir()), ["02.wav", "03.wav"])

    def test_video_with_its_sound_track(self):
        import subprocess
        self.build()
        vid = self.src / "clip.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=160x90:rate=10:duration=2", "-f", "lavfi", "-i", "sine=frequency=330:duration=2",
                        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(vid)], check=True)
        nums = W.add_images(self.folder, "roasts", [vid], "generated", video_duration=2.0, with_sound=True)
        item = P.load(self.folder).segments["roasts"].items[-1]
        self.assertEqual((item.kind, item.sound.file), ("video", f"roasts/{nums[0]:02d}.wav"))
        W.remove_item(self.folder, "roasts", nums[0])
        self.assertFalse((self.folder / f"roasts/{nums[0]:02d}.wav").exists())

    def test_cli_check_exit_codes(self):
        self.build()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(W.main(["check", str(self.folder)]), 0)
        self.assertIn("READY", out.getvalue())
        (self.folder / "roasts/01.png").write_bytes(b"\x89PNG\r\n\x1a\nchanged")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(W.main(["check", str(self.folder)]), 2)
        self.assertIn("NOT READY", out.getvalue())


if __name__ == "__main__":
    unittest.main()
