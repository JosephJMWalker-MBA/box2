"""Control Center parts that need no installed folder: actions, uploads, live snapshot, scrubbing."""
from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from tools.control_center import actions as A
from tools.control_center import live as LV
from tools.control_center import uploads as U
from tools.control_center.installed import CLI_CAPS, Installed, detect_cli, scrub

ALL_CAPS = frozenset(CLI_CAPS)


def fake_installed(tmp: Path, caps=ALL_CAPS) -> Installed:
    return Installed(code=tmp, state=tmp, mods={}, revision="test", cli_caps=frozenset(caps), method_caps=frozenset())


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.inst = fake_installed(self.tmp)

    def test_fixed_argument_lists(self):
        self.assertEqual(A.prepare("music.on", {}, self.inst), ["music", "on"])
        self.assertEqual(A.prepare("music.volume", {"value": "55"}, self.inst), ["music", "vol", "0.55"])
        self.assertEqual(A.prepare("music.volume", {"value": "0.3"}, self.inst), ["music", "vol", "0.30"])
        self.assertEqual(A.prepare("music.onstage-mode", {"mode": "BED"}, self.inst), ["music", "bed"])
        self.assertEqual(A.prepare("camera.select", {"rule": "left"}, self.inst), ["select", "left"])
        self.assertEqual(A.prepare("clip.minutes", {"minutes": "5", "label": "big laugh"}, self.inst),
                         ["clip", "5m", "big_laugh"])
        self.assertEqual(A.prepare("clip.last-set", {}, self.inst), ["clip", "--last-set"])

    def test_refusals(self):
        bad = [("music.volume", {"value": "101"}), ("music.volume", {"value": "-1"}), ("music.volume", {"value": "x"}),
               ("music.source", {"source": "spotify"}), ("music.source", {"source": "suno"}),
               ("camera.select", {"rule": "everyone"}), ("ticker.theme", {"theme": "christmas"}),
               ("clip.minutes", {"minutes": "0"}), ("clip.minutes", {"minutes": "61"}),
               ("clip.minutes", {"minutes": "5", "label": "a;rm -rf"}), ("clip.minutes", {"minutes": "5", "label": "-x"}),
               ("nvr.ack", {}), ("nope", {})]
        for name, form in bad:
            with self.subTest(name=name, form=form):
                with self.assertRaises(A.ActionError):
                    A.prepare(name, form, self.inst)

    def test_not_offered_when_the_installed_version_lacks_it(self):
        inst = fake_installed(self.tmp, caps={"music"})
        self.assertEqual(A.prepare("music.on", {}, inst), ["music", "on"])
        with self.assertRaises(A.ActionError) as cm:
            A.prepare("captions.on", {}, inst)
        self.assertIn("not available in the installed version", str(cm.exception))
        self.assertFalse(A.available(inst)["captions.on"])

    def test_joke_removal_needs_the_line_it_was_shown(self):
        (self.tmp / "jokes.json").write_text(json.dumps({"jokes": ["first line", "second line"]}))
        good = {"n": "2", "digest": A.joke_digest("second line")}
        self.assertEqual(A.prepare("ticker.joke-remove", good, self.inst), ["joke", "remove", "2"])
        for form in ({"n": "1", "digest": A.joke_digest("second line")}, {"n": "3", "digest": "x"}, {"n": "a"}):
            with self.assertRaises(A.ActionError):
                A.prepare("ticker.joke-remove", form, self.inst)

    def test_no_action_reaches_authority_restarts_or_presets(self):
        allowed_first = {"music", "dj", "captions", "joke", "theme", "select", "nvr-ack", "mark-set", "clip"}
        form = {"value": "50", "mode": "bed", "source": "house", "rule": "left", "theme": "classic", "minutes": "5",
                "confirm": "yes"}
        seen = set()
        for name in A.ACTIONS:
            if name == "ticker.joke-remove":
                continue
            argv = A.prepare(name, form, self.inst)
            seen.add(argv[0])
            self.assertIn(argv[0], allowed_first, name)
            for word in argv:
                self.assertNotIn(word, ("spotify", "suno", "restart", "install", "preset", "private", "stage",
                                        "standby", "public", "run", "rollback"), name)
        self.assertEqual(seen, allowed_first - {"joke"})


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.incoming = self.tmp / "incoming"

    def zip(self, members, top="") -> Path:
        p = self.tmp / f"u{len(list(self.tmp.glob('*.zip')))}.zip"
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in members:
                z.writestr(top + name, data)
        return p

    def test_unpacks_a_package_atomically(self):
        z = self.zip([("PACKAGE.json", "{}"), ("roasts/01.jpg", b"x" * 10), ("secret-name-of-a-picture.png", b"y")],
                     top="week/")
        dest, report = U.extract(z, self.incoming, "friday-1", ("PACKAGE.json", "MANIFEST.json"), 10 ** 9)
        self.assertTrue((dest / "PACKAGE.json").is_file())
        self.assertTrue((dest / "roasts" / "01.jpg").is_file())
        self.assertNotIn("secret-name", " ".join(report))
        self.assertEqual(stat.S_IMODE(os.stat(dest / "PACKAGE.json").st_mode), 0o600)
        self.assertEqual([p.name for p in self.incoming.iterdir()], ["friday-1"])

    def test_refusals_leave_nothing(self):
        cases = {
            "traversal": [("PACKAGE.json", "{}"), ("../evil.json", "{}")],
            "absolute": [("PACKAGE.json", "{}"), ("/etc/evil.json", "{}")],
            "backslash": [("PACKAGE.json", "{}"), ("a\\b.json", "{}")],
            "type": [("PACKAGE.json", "{}"), ("run.sh", "echo")],
            "no manifest": [("a.json", "{}")],
            "empty": [("__MACOSX/._x", "")],
        }
        for label, members in cases.items():
            with self.subTest(label):
                with self.assertRaises(U.UploadError):
                    U.extract(self.zip(members), self.incoming, "pkg", ("PACKAGE.json",), 10 ** 9)
                self.assertEqual([p for p in self.incoming.iterdir()] if self.incoming.exists() else [], [])

    def test_link_members_are_refused(self):
        p = self.tmp / "link.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("PACKAGE.json", "{}")
            info = zipfile.ZipInfo("photo.jpg")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "/etc/passwd")
        with self.assertRaises(U.UploadError):
            U.extract(p, self.incoming, "pkg", ("PACKAGE.json",), 10 ** 9)

    def test_size_ratio_and_existing_folder(self):
        big = self.zip([("PACKAGE.json", "{}"), ("v.mp4", b"\0" * (3 << 20))])
        with self.assertRaises(U.UploadError):           # 3 MB of zeros compresses far more than 1000:1
            U.extract(big, self.incoming, "pkg", ("PACKAGE.json",), 10 ** 9)
        ok = self.zip([("PACKAGE.json", "{}"), ("a.json", "{}")])
        with self.assertRaises(U.UploadError):
            U.extract(ok, self.incoming, "pkg", ("PACKAGE.json",), 3)      # over the size limit
        U.extract(ok, self.incoming, "pkg", ("PACKAGE.json",), 10 ** 9)
        with self.assertRaises(U.UploadError):
            U.extract(ok, self.incoming, "pkg", ("PACKAGE.json",), 10 ** 9)  # nothing is overwritten
        with self.assertRaises(U.UploadError):
            U.extract(ok, self.incoming, "../x", ("PACKAGE.json",), 10 ** 9)

    def test_sweep_removes_only_old_leftovers(self):
        self.incoming.mkdir()
        old = self.incoming / ".upload-aa.zip"
        old.write_text("x")
        os.utime(old, (time.time() - 7200, time.time() - 7200))
        new = self.incoming / ".unpack-bb"
        new.mkdir()
        keep = self.incoming / "friday"
        keep.mkdir()
        self.assertEqual(U.sweep(self.incoming, 3600, time.time()), 1)
        self.assertEqual(sorted(p.name for p in self.incoming.iterdir()), [".unpack-bb", "friday"])


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.inst = fake_installed(self.tmp)
        self.calls = 0

    def make(self, now=None):
        def air():
            self.calls += 1
            return {"mode": "standby", "air_class": "private", "authorities": {}, "recording": False}
        return LV.Live(self.inst, air, lambda: ["context: mode standby", "segment roasts #3 showing"],
                       lambda: {"running": True, "endpoints": [{"status": "showing"}]},
                       clock=(lambda: now) if now else time.time)

    def test_allow_list_and_secrets(self):
        (self.tmp / "status.json").write_text(json.dumps({
            "state": "live", "fps": 10.0, "nvr_ip": "192.0.2.7", "last_caption": "a private joke", "mic_source_id": "usb-1",
            "last_error": "rtmp://live.twitch.tv/app/live_123456789abc failed", "mic_dbfs": -30.0, "mic_gated": False,
            "music_mode": "auto", "music_playing": True, "music_track": "Song"}))
        snap = self.make().snapshot()
        text = json.dumps(snap)
        for secret in ("192.0.2.7", "a private joke", "usb-1", "live_123456789abc"):
            self.assertNotIn(secret, text)
        self.assertEqual(snap["stream"]["health_text"], "live, 10.0 fps")
        self.assertEqual(snap["stream"]["mic_text"], "-30 dB, open")
        self.assertEqual(snap["stream"]["music_text"], "auto: Song")
        self.assertEqual(snap["program"]["short"], "segment roasts #3 showing")
        self.assertEqual(snap["screens"]["short"], "1 of 1 connected")
        self.assertEqual(snap["air"]["on_air_short"], "House programming")

    def test_output_scope_and_provider_freshness(self):
        p = self.tmp / "status.json"
        now = time.time()
        for age, delta, msg, expected in [(0, 0, "offline", "offline"), (0, 0, "live", "live"),
                                          (6, 1, "live", "unknown"), (0, 36, "live", "unknown"),
                                          (0, -1, "live", "unknown"), (0, 1, "sensitive", "unknown")]:
            p.write_text(json.dumps(dict(state="live", signal_integrity=dict(camera_source="sensitive",
                                         mic_source="sensitive", mic_verified=True),
                                         delivery=dict(checked=now-delta, platform=msg, reason="sensitive"))))
            os.utime(p, (now-age, now-age))
            out = self.make(now).snapshot()["stream"]
            self.assertEqual(out["platform_text"], expected)
            self.assertNotIn("sensitive", str(out))
            self.assertNotIn("live", out["encoder_text"])
            self.assertTrue(out["signal_integrity"]["mic_verified"])

    def test_stale_status_is_not_reported_as_current(self):
        p = self.tmp / "status.json"
        p.write_text(json.dumps({"state": "live", "fps": 10.0, "mic_dbfs": -20, "music_mode": "on"}))
        os.utime(p, (time.time() - 60, time.time() - 60))
        snap = self.make().snapshot()
        self.assertFalse(snap["stream"]["fresh"])
        self.assertEqual(snap["stream"]["health_class"], "bad")
        self.assertIn("no update for", snap["stream"]["health_text"])
        self.assertEqual(snap["stream"]["mic_text"], "unknown")
        self.assertEqual(snap["stream"]["music_text"], "unknown")

    def test_one_build_per_second_however_many_polls(self):
        live = self.make()
        for _ in range(50):
            live.snapshot()
        self.assertEqual(live.builds, 1)
        self.assertEqual(self.calls, 1)

    def test_a_broken_source_does_not_take_the_page_down(self):
        live = LV.Live(self.inst, lambda: 1 / 0, lambda: [], lambda: {}, ttl_s=0)
        snap = live.snapshot()
        self.assertEqual(snap["air"]["on_air_short"], "Unknown")
        self.assertIn("ZeroDivisionError", snap["air"]["error"])

    def test_get_path(self):
        self.assertEqual(LV.get_path({"a": {"b": 3}}, "a.b"), 3)
        self.assertIsNone(LV.get_path({"a": 1}, "a.b"))


class InstalledTests(unittest.TestCase):
    def test_scrub(self):
        s = scrub("rtmp://x/app/live_abcdef123 token=abc password: hunter2 Authorization: Bearer xyz")
        for secret in ("live_abcdef123", "abc ", "hunter2", "xyz"):
            self.assertNotIn(secret, s)

    def test_detect_cli_fails_closed(self):
        tmp = Path(tempfile.mkdtemp())
        p = tmp / "box2_stream.py"
        p.write_text("def _handle_music_cli(args): pass\n")
        self.assertEqual(detect_cli(p), frozenset())
        self.assertEqual(detect_cli(tmp / "missing.py"), frozenset())


if __name__ == "__main__":
    unittest.main()
