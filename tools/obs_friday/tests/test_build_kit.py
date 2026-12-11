"""Tests for the Box2 Friday OBS kit: the collection's safety rules, the control script's design rules, and the
fail-closed behaviour of build_kit.py, install.sh and week.sh.

These run without OBS. The real-OBS checks (schedule, cues, same picture on the Apple TV and program, camera
reconnect, audio only in stage scenes) are in offline_obs_test.py, which needs OBS and a virtual display.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
HERE = REPO / "tools" / "obs_friday"
spec = importlib.util.spec_from_file_location("box2_friday_build_kit", HERE / "build_kit.py")
bk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bk)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class CollectionRules(unittest.TestCase):
    """The scene collection itself: what can reach the program and the Apple TV."""

    @classmethod
    def setUpClass(cls):
        cls.coll = bk.build_collection()
        cls.by_name = {s["name"]: s for s in cls.coll["sources"]}
        cls.scenes = {n: s for n, s in cls.by_name.items() if s["id"] == "scene"}

    def items(self, scene):
        return [i["name"] for i in self.scenes[scene]["settings"]["items"]]

    def reachable(self, scene, seen=None):
        """Every source a scene can show, through nested scenes too."""
        seen = set() if seen is None else seen
        for name in self.items(scene):
            if name not in seen:
                seen.add(name)
                if name in self.scenes:
                    self.reachable(name, seen)
        return seen

    def test_all_scenes_present_in_order(self):
        self.assertEqual([s["name"] for s in self.coll["scene_order"]], bk.PROGRAM_SCENES + bk.HELPER_SCENES)
        self.assertEqual(set(self.scenes), set(bk.PROGRAM_SCENES + bk.HELPER_SCENES))
        self.assertEqual(self.coll["current_program_scene"], bk.SCENE_STANDBY)

    def test_camera_and_its_microphone_only_in_stage_scenes(self):
        for scene in self.scenes:
            with self.subTest(scene=scene):
                self.assertEqual(bk.CAMERA in self.reachable(scene), scene in bk.STAGE_SCENES)

    def test_apple_tv_display_never_shows_camera_music_or_operator(self):
        r = self.reachable(bk.STAGE_DISPLAY)
        for forbidden in (bk.CAMERA, bk.MUSIC, bk.OPERATOR, "Text · Operator Status", bk.FLAG_ARMED):
            self.assertNotIn(forbidden, r)
        self.assertEqual(self.items(bk.STAGE_DISPLAY)[0], "Color · Black")

    def test_privacy_scene_is_only_its_card_and_cuts_instantly(self):
        s = self.scenes[bk.SCENE_PRIVACY]
        self.assertEqual(self.reachable(bk.SCENE_PRIVACY), {"Card · Privacy"})
        self.assertEqual(s["private_settings"], {"transition": "Cut", "transition_duration": 0})
        self.assertEqual(s["hotkeys"]["OBSBasic.SelectScene"], [{"key": "OBS_KEY_P", "control": True, "alt": True}])

    def test_music_never_under_the_microphone(self):
        with_music = {s for s in self.scenes if bk.MUSIC in self.reachable(s)}
        self.assertEqual(with_music, {bk.SCENE_STANDBY, bk.SCENE_OPENING, bk.SCENE_INTERMISSION, bk.SCENE_CLOSING})
        self.assertFalse(with_music & bk.STAGE_SCENES)

    def test_one_source_per_segment_video_shared_by_program_and_apple_tv(self):
        for media, scene, prompt in ((bk.MEDIA_ROASTS, bk.SCENE_ROASTS, bk.PROMPT_ROASTS),
                                     (bk.MEDIA_PT, bk.SCENE_PT, bk.PROMPT_PT)):
            with self.subTest(media=media):
                self.assertEqual([s["name"] for s in self.coll["sources"]].count(media), 1)
                self.assertEqual({s for s in self.scenes if media in self.reachable(s)},
                                 {scene, prompt, bk.STAGE_DISPLAY})
                st = self.by_name[media]["settings"]
                self.assertTrue(st["restart_on_activate"] and st["close_when_inactive"] and st["clear_on_media_end"])
                self.assertFalse(st["looping"])

    def test_picture_this_is_read_from_the_blind_file(self):
        self.assertTrue(self.by_name[bk.MEDIA_PT]["settings"]["local_file"].endswith("/current/picture_this.blind"))
        self.assertNotIn(bk.MEDIA_PT, self.reachable(bk.SCENE_ROASTS))

    def test_newsroom_graphics_hidden_until_cued(self):
        self.assertEqual(self.items(bk.PROMPT_NEWS), [f"News {i:02d}" for i in range(1, bk.NEWS_SLOTS + 1)])
        self.assertTrue(all(not i["visible"] for i in self.scenes[bk.PROMPT_NEWS]["settings"]["items"]))
        self.assertEqual({s for s in self.scenes if bk.PROMPT_NEWS in self.items(s)}, {bk.SCENE_NEWSROOM, bk.STAGE_DISPLAY})

    def test_camera_settings(self):
        st = self.by_name[bk.CAMERA]["settings"]
        self.assertEqual(st["input"], bk.CAMERA_PLACEHOLDER)
        self.assertFalse(st["close_when_inactive"])
        self.assertIn("rtsp_transport=tcp", st["ffmpeg_options"])
        self.assertGreater(st["reconnect_delay_sec"], 0)
        self.assertEqual([f["id"] for f in self.by_name[bk.CAMERA]["filters"]], ["limiter_filter"])

    def test_no_credentials_stream_settings_or_global_audio(self):
        text = json.dumps(self.coll)
        self.assertIsNone(re.search(r"rtsp://[^\"]*@", text))
        for key in ("DesktopAudioDevice1", "DesktopAudioDevice2", "AuxAudioDevice1", "AuxAudioDevice2",
                    "AuxAudioDevice3", "AuxAudioDevice4", "stream_key", "\"key\": \"live_", "server_password"):
            self.assertNotIn(key, text)

    def test_operator_controls_are_native_item_hotkeys(self):
        op = self.scenes[bk.OPERATOR]
        ids = {i["name"]: i["id"] for i in op["settings"]["items"]}
        hk = op["hotkeys"]
        self.assertEqual(hk[f"libobs.show_scene_item.{ids[bk.FLAG_ARMED]}"], [{"key": "OBS_KEY_A", "control": True, "alt": True}])
        self.assertEqual(hk[f"libobs.hide_scene_item.{ids[bk.FLAG_ARMED]}"], [{"key": "OBS_KEY_D", "control": True, "alt": True}])
        for flag, key in bk.REQUEST_FLAGS:
            with self.subTest(flag=flag):
                self.assertEqual(hk[f"libobs.show_scene_item.{ids[flag]}"], [{"key": key, "control": True, "alt": True}])
        self.assertTrue(all(not i["visible"] for i in op["settings"]["items"] if i["name"].startswith("Flag · ")))
        keys = [b[0]["key"] for b in hk.values() if b] + ["OBS_KEY_P"]
        self.assertEqual(len(keys), len(set(keys)), "two controls share a key")

    def test_the_operator_scene_is_not_in_any_program_scene(self):
        for scene in bk.PROGRAM_SCENES:
            self.assertNotIn(bk.OPERATOR, self.reachable(scene))


class ControlScriptRules(unittest.TestCase):
    """box2_friday.lua: the design rule that avoids the UI/graphics-thread deadlock, and names in step."""

    @classmethod
    def setUpClass(cls):
        cls.lua = (HERE / "box2_friday.lua").read_text()
        cls.code = "\n".join(line.split("--", 1)[0] for line in cls.lua.splitlines())

    def test_no_callbacks_from_the_obs_ui_thread(self):
        # A timer that switches scenes waits on the UI thread; any Lua callback that the UI thread runs then
        # waits on the script lock held by the timer. Offline OBS froze this way. Keep the script timer-only.
        for forbidden in ("obs_hotkey_register", "obs_frontend_add_event_callback", "obs_frontend_add_save_callback",
                          "script_save", "signal_handler_connect"):
            self.assertNotIn(forbidden, self.code)
        self.assertIn("obs.timer_add(tick, 250)", self.code)

    def test_starts_disarmed(self):
        self.assertRegex(self.code, r"local disarm_requested = true")

    def test_names_match_the_collection(self):
        # Every scene the script switches to or reads (it never drives 7 Intermission or 8 Closing).
        used = [n for n in bk.PROGRAM_SCENES if n not in (bk.SCENE_INTERMISSION, bk.SCENE_CLOSING)]
        for name in used + [bk.PROMPT_NEWS, bk.OPERATOR, bk.MEDIA_ROASTS, bk.MEDIA_PT, bk.FLAG_ARMED,
                                         "Text · Countdown", "Text · Operator Status"] + [f for f, _ in bk.REQUEST_FLAGS
                                                                                          if "News 0" not in f]:
            with self.subTest(name=name):
                self.assertIn(f'"{name}"', self.lua)
        self.assertIn('"Flag · News %02d"', self.lua)
        self.assertIn(f"local NEWS_SLOTS = {bk.NEWS_SLOTS}", self.lua)

    def test_empty_newsroom_slots_are_refused(self):
        self.assertIn("no graphic in this week's set", self.lua)

    def test_lua_compiles(self):
        luac = shutil.which("luajit") or shutil.which("luac5.1") or shutil.which("luac")
        if luac is None:
            self.assertTrue(self.lua.strip().endswith("end"))  # no Lua compiler in this environment
            return
        args = [luac, "-bl", str(HERE / "box2_friday.lua")] if luac.endswith("luajit") else [luac, "-p", str(HERE / "box2_friday.lua")]
        self.assertEqual(subprocess.run(args, capture_output=True).returncode, 0)


class KitFiles(unittest.TestCase):
    """build_kit.py, install.sh and week.sh with stand-in media (random bytes; nothing is decoded)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="box2friday-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.inp = self.tmp / "in"
        (self.inp / "news").mkdir(parents=True)
        (self.inp / "roasts.mp4").write_bytes(os.urandom(4096))
        (self.inp / "pt.mp4").write_bytes(os.urandom(5000))
        from PIL import Image
        for i in range(6):
            Image.new("RGB", (320, 180), (20 * i, 40, 60)).save(self.inp / "news" / f"story {i}.jpg")

    def build(self, *extra, out=None, news=None):
        out = out or self.tmp / "kit"
        args = ["--out", str(out), "--roasts", str(self.inp / "roasts.mp4"), "--picture-this", str(self.inp / "pt.mp4"),
                "--news-dir", str(news or self.inp / "news"), "--week-label", "test week", *extra]
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            rc = bk.main(args)
        return rc, out, buf_err.getvalue()

    def sh(self, kit, script, *args):
        return subprocess.run(["bash", str(kit / script), *args], capture_output=True, text=True)

    def test_build_writes_a_complete_verified_kit(self):
        rc, kit, _ = self.build()
        self.assertEqual(rc, 0)
        cur = kit / "current"
        self.assertEqual(sha(cur / "picture_this.blind"), sha(self.inp / "pt.mp4"))
        self.assertEqual(sorted(p.name for p in (cur / "news").iterdir()), [f"{i:02d}.jpg" for i in range(1, 9)])
        self.assertEqual(sha(cur / "news" / "07.jpg"), sha(kit / "assets" / "cards" / "empty_slot.jpg"))
        self.assertEqual(sha(cur / "news" / "08.jpg"), sha(kit / "assets" / "cards" / "empty_slot.jpg"))
        sums = (cur / "SHA256SUMS").read_text().splitlines()
        self.assertEqual(len(sums), 10)
        for line in sums:
            digest, name = line.split("  ", 1)
            self.assertEqual(sha(cur / name), digest)
        self.assertIn("news/07.jpg <- (no graphic this week)", (cur / "WEEK.txt").read_text())
        self.assertGreater((kit / "music" / "bed.m4a").stat().st_size, 0)
        tpl = (kit / "obs" / "Box2_Friday.template.json").read_text()
        self.assertIn("__BOX2_FRIDAY__/current/picture_this.blind", tpl)
        self.assertEqual((kit / "obs" / "box2_friday.lua").read_bytes(), (HERE / "box2_friday.lua").read_bytes())

    def test_build_refuses_bad_input_and_writes_nothing(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        nine = self.tmp / "nine"
        nine.mkdir()
        for i in range(9):
            shutil.copyfile(next((self.inp / "news").iterdir()), nine / f"{i}.jpg")
        for news, label in ((empty, "no graphics"), (nine, "nine graphics")):
            with self.subTest(label):
                rc, out, err = self.build(out=self.tmp / f"kit-{label.replace(' ', '-')}", news=news)
                self.assertEqual(rc, 2)
                self.assertIn("Newsroom JPEGs", err)
                self.assertFalse(out.exists())
        (self.inp / "roasts.mp4").write_bytes(b"")
        rc, out, err = self.build(out=self.tmp / "kit-empty-video")
        self.assertEqual(rc, 2)
        self.assertFalse(out.exists())
        (self.inp / "roasts.mp4").write_bytes(os.urandom(4096))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            rc = bk.main(["--out", str(self.tmp / "kit-partial-args"), "--roasts", str(self.inp / "roasts.mp4")])
        self.assertEqual(rc, 2)
        self.assertIn("go together", err.getvalue())
        self.assertFalse((self.tmp / "kit-partial-args").exists())
        existing = self.tmp / "existing"
        existing.mkdir()
        (existing / "keep.txt").write_text("keep")
        rc, _, err = self.build(out=existing)
        self.assertEqual(rc, 2)
        self.assertEqual(os.listdir(existing), ["keep.txt"])

    def test_zip_keeps_media_uncompressed_under_one_folder(self):
        rc, kit, _ = self.build("--zip")
        self.assertEqual(rc, 0)
        with zipfile.ZipFile(kit.with_suffix(".zip")) as z:
            names = z.namelist()
            self.assertTrue(all(n.startswith("Box2Friday/") for n in names))
            self.assertIn("Box2Friday/current/picture_this.blind", names)
            self.assertEqual(z.getinfo("Box2Friday/current/picture_this.blind").compress_type, zipfile.ZIP_STORED)
            self.assertEqual(z.read("Box2Friday/current/picture_this.blind"), (self.inp / "pt.mp4").read_bytes())
            self.assertTrue(z.getinfo("Box2Friday/install.sh").external_attr >> 16 & 0o100)

    def test_install_writes_the_collection_once_and_fails_closed(self):
        _, kit, _ = self.build()
        r = self.sh(kit, "install.sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = kit / "obs" / "Box2_Friday.json"
        coll = json.loads(out.read_text())
        root = str(kit.resolve())
        self.assertEqual(coll["modules"]["scripts-tool"][0]["path"], f"{root}/obs/box2_friday.lua")
        self.assertNotIn("__BOX2_FRIDAY__", out.read_text())
        # Every file the collection names exists, so OBS shows no "Missing Files" window on the Mac.
        named = [v for src in coll["sources"] for k, v in src["settings"].items() if k in ("file", "local_file")]
        named.append(coll["modules"]["scripts-tool"][0]["path"])
        self.assertEqual(len(named), 5 + bk.NEWS_SLOTS + 3 + 1)
        for path in named:
            with self.subTest(path=path):
                self.assertTrue(Path(path).is_file() and Path(path).stat().st_size > 0)
        before = out.read_bytes()
        r = self.sh(kit, "install.sh")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("exists; nothing changed", r.stderr)
        with open(kit / "current" / "roasts.mp4", "ab") as f:
            f.write(b"x")
        r = self.sh(kit, "install.sh", "--force")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("differs from SHA256SUMS", r.stderr)
        self.assertEqual(out.read_bytes(), before)
        self.assertEqual(list((kit / "obs").glob("*.tmp.*")), [])

    def test_install_refuses_without_this_weeks_media(self):
        rc, kit, _ = self.build()
        shutil.rmtree(kit / "current")
        r = self.sh(kit, "install.sh")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("missing current/SHA256SUMS", r.stderr)
        self.assertFalse((kit / "obs" / "Box2_Friday.json").exists())

    def test_week_swaps_media_and_keeps_last_week(self):
        _, kit, _ = self.build()
        old = sha(kit / "current" / "roasts.mp4")
        news3 = self.tmp / "news3"
        news3.mkdir()
        for p in sorted((self.inp / "news").iterdir())[:3]:
            shutil.copyfile(p, news3 / p.name)
        (self.tmp / "r2.mp4").write_bytes(os.urandom(3000))
        r = self.sh(kit, "week.sh", "--roasts", str(self.tmp / "r2.mp4"), "--picture-this", str(self.inp / "pt.mp4"),
                    "--news", str(news3), "--label", "next week")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sha(kit / "current" / "roasts.mp4"), sha(self.tmp / "r2.mp4"))
        self.assertEqual(sha(kit / "current" / "news" / "04.jpg"), sha(kit / "assets" / "cards" / "empty_slot.jpg"))
        prev = list((kit / "previous").iterdir())
        self.assertEqual(len(prev), 1)
        self.assertEqual(sha(prev[0] / "roasts.mp4"), old)
        self.assertEqual(len((kit / "current" / "SHA256SUMS").read_text().splitlines()), 10)

    def test_week_failure_leaves_current_untouched(self):
        _, kit, _ = self.build()
        before = (kit / "current" / "SHA256SUMS").read_bytes()
        nine = self.tmp / "nine"
        nine.mkdir()
        for i in range(9):
            shutil.copyfile(next((self.inp / "news").iterdir()), nine / f"{i}.jpg")
        r = self.sh(kit, "week.sh", "--roasts", str(self.inp / "roasts.mp4"), "--picture-this", str(self.inp / "pt.mp4"),
                    "--news", str(nine))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("8 at most", r.stderr)
        self.assertEqual((kit / "current" / "SHA256SUMS").read_bytes(), before)
        self.assertFalse((kit / "current.new").exists())
        self.assertFalse((kit / "previous").exists())


if __name__ == "__main__":
    unittest.main()
