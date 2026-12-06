"""O5 (Issue #11): a preview for every programming profile from synthetic fixtures.

For each built-in spoken-word profile (tests/fixtures/program_previews.json) the draft is chosen and described
through the shared gateway, exactly as the CLI, console and website do, and the off-air preview plan is checked:

* the profile's own badge, lower third, ticker, sound, cue and framing policy;
* every word on screen was typed by the operator or is the profile's own fixed wording (nothing invented);
* private fields never reach the preview, the plan or the public summary;
* each profile renders a distinct still (the renderer the stream uses for overlays), and stand-up keeps the
  comedy presentation;
* a profile added in config.json (no code) previews with its own look.

Set BOX2_PREVIEW_OUT=DIR to keep the stills and a contact sheet (evidence for the owner); otherwise they are
written to a temporary folder and removed.
"""
import json
import os
import re
import unittest
from pathlib import Path

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_gateway as gw  # noqa: E402
import box2_profile_cli  # noqa: E402
import box2_profiles  # noqa: E402
import box2_stream  # noqa: E402

import cv2  # noqa: E402
import numpy as np  # noqa: E402

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "program_previews.json").read_text())
PROFILES = sorted(k for k in FIXTURES if not k.startswith("_"))
NEWS_WORDS = {"REPORTED", "BY", "COMMENTARY", "UNVERIFIED", "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG",
              "SEP", "OCT", "NOV", "DEC"}
CUSTOM = {"programming": {"profiles": {"story_hour": {
    "extends": "literary", "label": "Library story hour", "badge": "STORY HOUR",
    "description": "Picture books read aloud for families.",
    "palette": {"matte": "#1d2a1a", "rule": "#e0a526", "accent": "#e0a526", "text": "#fff8e6",
                "ticker_bg": "#24331f", "ticker_text": "#ffe9b0", "badge_bg": "#2f4428", "badge_text": "#fff1c9"},
    "music": {"live": "restrained", "ads": False}}}}}


def words(text):
    return {w.upper() for w in re.findall(r"[A-Za-z0-9']+", str(text))}


def template_words(spec):
    """The fixed wording of a profile's templates (placeholders removed)."""
    out = words(spec.get("label", "")) | words(spec.get("badge", ""))
    for group in ("ticker", "lower_third"):
        for item in json.dumps(spec.get(group, [])).split('"'):
            out |= words(box2_profiles.PLACEHOLDER.sub(" ", item))
    return out


class Previews:
    """One isolated home per profile; the draft goes through the gateway as the owner's CLI."""

    def __init__(self, testcase, cfg=None):
        self.home = sup.Home(sup.tmpdir(testcase), **(cfg or {}))
        self.c = self.home.control()
        self.gateway = gw.Gateway(self.c.paths)
        self.owner = gw.Principal.owner("cli", "owner")
        self.t = testcase

    def run(self, cid, args):
        res = self.gateway.execute(self.owner, cid, args)
        self.t.assertTrue(res.ok, f"{cid}: {res.message}")
        return res.message

    def draft(self, pid, fixture):
        self.run("profile.select", {"profile": pid})
        self.run("profile.set", {"values": json.dumps(fixture.get("metadata", {}))})
        for item in fixture.get("news", []):
            self.run("profile.news.add", {k: item.get(k, "") for k in ("headline", "kind", "source", "date", "url")})
        return box2_profile_cli.preview_plan(self.c)


def out_dir(testcase):
    keep = os.environ.get("BOX2_PREVIEW_OUT")
    if keep:
        d = Path(keep).expanduser()
        d.mkdir(parents=True, exist_ok=True)
        return d
    return Path(sup.tmpdir(testcase))


class ProfilePreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rendered = {}

    def test_every_selectable_spoken_profile_has_a_fixture(self):
        catalog = box2_profiles.load_catalog({})
        selectable = {p for p in catalog.ids() if catalog.get(p).available and not catalog.get(p).legacy}
        self.assertEqual(selectable, set(PROFILES), "a new built-in profile needs a preview fixture")

    def check_profile(self, pid):
        fx = FIXTURES[pid]
        box = Previews(self)
        plan, view = box.draft(pid, fx)
        spec = box2_profiles.BUILTIN_PROFILES[pid]
        catalog = box.c.catalog()
        prof = catalog.get(pid)
        self.assertEqual(plan.badge, spec["badge"])
        self.assertEqual(plan.profile, pid)
        lower = " / ".join(view.lower_lines)
        for s in fx["expect_lower"]:
            self.assertIn(s, lower)
        ticker = "\n".join(plan.messages)
        for s in fx["expect_ticker"]:
            self.assertIn(s, ticker)
        self.assertEqual(view.music_live, fx["sound"])
        self.assertFalse(view.ads, "no sponsor breaks under spoken word")
        self.assertEqual(view.stage_cues, fx["cues"])
        self.assertEqual(view.framing, fx["framing"])
        self.assertEqual(view.show_elapsed, fx.get("elapsed", False))
        # Nothing invented: every word shown was typed, or is the profile's fixed wording or a news label.
        public = {k: v for k, v in fx["metadata"].items() if prof.field(k) and prof.field(k).public}
        typed = set().union(*(words(v) for v in public.values())) if public else set()
        for n in fx.get("news", []):
            typed |= words(n.get("headline")) | words(n.get("source")) | words(n.get("date", "").replace("-", " "))
        allowed = typed | template_words(spec) | NEWS_WORDS | {str(d) for d in range(1, 32)}
        shown = words(ticker) | words(plan.badge)
        for line in view.lower_lines:  # a long line is cut with "...": its last word may be a typed word's start
            m = re.search(r"([A-Za-z0-9']+)(?:\.\.\.|\u2026)$", line)
            if m and any(w.startswith(m.group(1).upper()) for w in allowed):
                line = line[:m.start()]
            shown |= words(line)
        self.assertEqual(shown - allowed, set(), f"{pid}: words on screen nobody typed")
        # Private fields never reach the preview, the plan or the public summary.
        everything = json.dumps({"plan": vars(plan), "view": view.as_dict(), "lower": view.lower_lines},
                                default=str)
        for k, v in fx["metadata"].items():
            if not (prof.field(k) and prof.field(k).public):
                self.assertNotIn(str(v), everything, f"{pid}: private field {k} reached the preview")
        self.assertFalse(box.c.program_summary("public"), "a draft is never on air")
        frame = box2_stream.render_presentation_preview(plan)
        self.assertEqual(frame.shape, (720, 1280, 3))
        path = out_dir(self) / f"preview_{pid}.png"
        if path.exists():
            path.unlink()
        self.assertTrue(cv2.imwrite(str(path), frame))
        self.rendered[pid] = (frame, prof.palette)
        return frame

    def test_scripture(self):
        self.check_profile("scripture")

    def test_literary(self):
        self.check_profile("literary")

    def test_book_club(self):
        self.check_profile("book_club")

    def test_speech_practice(self):
        self.check_profile("speech_practice")

    def test_public_address(self):
        self.check_profile("public_address")

    def test_news(self):
        self.check_profile("news")

    def test_zz_each_profile_looks_different_and_contact_sheet(self):
        for pid in PROFILES:
            if pid not in self.rendered:
                self.check_profile(pid)
        frames = [self.rendered[p][0] for p in PROFILES]
        palettes = [json.dumps(self.rendered[p][1], sort_keys=True, default=str) for p in PROFILES]
        self.assertEqual(len(set(palettes)), len(PROFILES), "every profile has its own colours")
        for i in range(len(frames)):
            for j in range(i + 1, len(frames)):
                diff = float(np.mean(np.abs(frames[i].astype(np.int16) - frames[j].astype(np.int16))))
                self.assertGreater(diff, 1.0, f"{PROFILES[i]} and {PROFILES[j]} previews look alike")
        tiles = [cv2.resize(f, (640, 360), interpolation=cv2.INTER_AREA) for f in frames]
        for t, pid in zip(tiles, PROFILES):
            cv2.putText(t, pid, (12, 350), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)
        while len(tiles) % 3:
            tiles.append(np.zeros_like(tiles[0]))
        sheet = np.vstack([np.hstack(tiles[k:k + 3]) for k in range(0, len(tiles), 3)])
        self.assertTrue(cv2.imwrite(str(out_dir(self) / "previews_contact_sheet.jpg"), sheet,
                                    [cv2.IMWRITE_JPEG_QUALITY, 82]))

    def test_stand_up_keeps_the_comedy_presentation(self):
        box = Previews(self)
        box.run("profile.select", {"profile": "standup"})
        self.assertEqual(box2_profile_cli.preview_plan(box.c), (None, None))

    def test_a_profile_added_in_configuration_previews_with_its_own_look(self):
        box = Previews(self, cfg=CUSTOM)
        self.assertIn("story_hour", box.c.catalog().ids())
        plan, view = box.draft("story_hour", {"metadata": {"work_title": "The Quiet Owl", "author": "C. Example",
                                                           "rights": "permission_on_file"}})
        self.assertEqual(plan.badge, "STORY HOUR")
        self.assertIn("NOW READING: The Quiet Owl by C. Example", plan.messages)
        self.assertEqual(view.music_live, "restrained")
        self.assertFalse(view.stage_cues, "inherited from literary: no comedy cues")
        lit = box.c.catalog().get("literary")
        self.assertNotEqual(box.c.catalog().get("story_hour").palette, lit.palette)
        frame = box2_stream.render_presentation_preview(plan)
        cv2.imwrite(str(out_dir(self) / "preview_config_story_hour.png"), frame)


if __name__ == "__main__":
    unittest.main()
