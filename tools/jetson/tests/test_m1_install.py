"""M1: reproducible installation, read-only preflight, local dry run, production off-switches.

Every test here runs in temporary folders. Nothing touches a camera, a microphone, the NVR,
Twitch, Spotify, PipeWire, systemd or the network.
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
JETSON = REPO / "tools" / "jetson"
STREAM = JETSON / "box2_stream.py"
INSTALLER = JETSON / "install_service.sh"

FAKE_PASSWORD = "Pw-preflight-9f3e1c"
FAKE_TWITCH_KEY = "live_000000000_preflightKeyAbc123"


def _env(**extra):
    env = dict(os.environ)
    # The installer calls `python3`: make it the interpreter running these tests.
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env.pop("BOX2_STAGE_DIR", None)
    env.update(extra)
    return env


def _snapshot(folder):
    """(relative path -> (mode, sha256)) for every file under folder."""
    out = {}
    for path in sorted(Path(folder).rglob("*")):
        if path.is_file():
            out[str(path.relative_to(folder))] = (stat.S_IMODE(path.stat().st_mode),
                                                  hashlib.sha256(path.read_bytes()).hexdigest())
    return out


def _real_config(home, clip_dir):
    cfg = json.loads((JETSON / "config.json.example").read_text())
    cfg.update(nvr_mac="02:00:5e:00:53:01", nvr_password=FAKE_PASSWORD, twitch_key=FAKE_TWITCH_KEY,
               clip_dir=str(clip_dir), music_dir=str(Path(home) / "music"))
    path = Path(home) / "config.json"
    path.write_text(json.dumps(cfg, indent=1))
    return path


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="box2-preflight-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        (self.home / "clips").mkdir()

    def _preflight(self, *args):
        return subprocess.run([sys.executable, str(STREAM), "preflight", *args], capture_output=True,
                              text=True, timeout=120, env=_env(BOX2_HOME=str(self.home)))

    def test_preflight_is_read_only_and_never_prints_credentials(self):
        cfg = _real_config(self.home, self.home / "clips")
        os.chmod(cfg, 0o644)
        (self.home / "ticker.json").write_text("{}")
        before = _snapshot(self.home)
        proc = self._preflight("--json")
        after = _snapshot(self.home)
        self.assertEqual(before, after, "preflight changed files")
        for secret in (FAKE_PASSWORD, FAKE_TWITCH_KEY, "02:00:5e:00:53:01"):
            self.assertNotIn(secret, proc.stdout + proc.stderr)
        results = {r["check"]: r for r in json.loads(proc.stdout)}
        self.assertEqual(results["config-keys"]["status"], "PASS")
        self.assertEqual(results["config.json-permissions"]["status"], "WARN")
        self.assertEqual(results["stage_director"]["status"], "PASS")
        self.assertEqual(results["clip-storage"]["status"] in ("PASS", "WARN"), True)
        self.assertFalse((self.home / "status.json").exists())
        self.assertFalse((self.home / "state.json").exists())

    def test_preflight_fails_on_template_placeholders(self):
        shutil.copy(JETSON / "config.json.example", self.home / "config.json")
        proc = self._preflight()
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("FAIL  config-keys", proc.stdout)
        self.assertIn("placeholder/empty", proc.stdout)
        self.assertNotIn("YOUR_NVR_PASSWORD_HERE", proc.stdout)

    def test_preflight_reports_missing_config(self):
        proc = self._preflight()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("FAIL  config.json", proc.stdout)


class InstallerSandboxTests(unittest.TestCase):
    def setUp(self):
        self.prefix = Path(tempfile.mkdtemp(prefix="box2-install-"))
        self.addCleanup(shutil.rmtree, self.prefix, True)
        self.target = self.prefix / "box2-stream"

    def _install(self, *args):
        return subprocess.run(["bash", str(INSTALLER), "--prefix", str(self.prefix), "--no-systemd", *args],
                              capture_output=True, text=True, timeout=300, env=_env())

    def test_dry_run_changes_nothing(self):
        proc = self._install("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(list(self.prefix.iterdir()), [])
        self.assertIn("+ install -m 0644", proc.stdout)

    def test_fresh_install_then_upgrade_keeps_owner_files_and_writes_exact_rollback(self):
        first = self._install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("nothing to back up (fresh install)", first.stdout)
        self.assertIn("The running stream was NOT restarted", first.stdout)
        self.assertNotIn("Roll back", first.stdout)
        for name in ("box2_stream.py", "box2_radio.py", "box2_captions.py", "box2_chessheat.py",
                     "box2_control.py", "box2_sessions.py", "box2_capture.py", "box2_showstart.py", "box2_transcribe.py",
                     "box2_archive.py", "box2_session_cli.py", "box2_console.py", "console/console.css",
                     "console/console.js", "box2-console.service", "stage_director/__init__.py", "stage_director/core.py", "INSTALLED_FROM.txt"):
            self.assertTrue((self.target / name).is_file(), name)
        self.assertFalse((self.target / "stage_director" / "tests").exists())
        self.assertEqual(stat.S_IMODE((self.target / "config.json").stat().st_mode), 0o600)
        # The service's own preflight ran against the installed copy (template config -> FAIL is expected).
        self.assertIn("preflight reported problems", first.stdout)

        # Owner edits are never overwritten; replaced program files are backed up with an exact rollback.
        (self.target / "config.json").write_text('{"owner": "edited"}')
        (self.target / "ticker.json").write_text('{"owner": "ticker"}')
        installed_stream = (self.target / "box2_stream.py").read_bytes()
        (self.target / "box2_stream.py").write_text("# previous production version\n")
        time.sleep(1.1)  # distinct backup stamp
        second = self._install()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual((self.target / "config.json").read_text(), '{"owner": "edited"}')
        self.assertEqual((self.target / "ticker.json").read_text(), '{"owner": "ticker"}')
        self.assertEqual((self.target / "box2_stream.py").read_bytes(), installed_stream)
        backups = sorted((self.target / ".backup").iterdir())
        self.assertEqual(len(backups), 1)
        rollback = backups[0] / "ROLLBACK.sh"
        self.assertTrue(rollback.is_file())
        self.assertIn("Roll back the program files with: bash", second.stdout)

        restored = subprocess.run(["bash", str(rollback)], capture_output=True, text=True, timeout=60)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual((self.target / "box2_stream.py").read_text(), "# previous production version\n")
        self.assertEqual((self.target / "config.json").read_text(), '{"owner": "edited"}')

    def test_installed_copy_runs_preflight_and_detects_drift(self):
        self.assertEqual(self._install().returncode, 0)
        _real_config(self.target, self.prefix / "clips")
        (self.prefix / "clips").mkdir()
        env = _env(BOX2_HOME=str(self.target))
        ok = subprocess.run([sys.executable, str(self.target / "box2_stream.py"), "preflight", "--json"],
                            capture_output=True, text=True, timeout=120, env=env)
        results = {r["check"]: r for r in json.loads(ok.stdout)}
        self.assertEqual(results["installed-files"]["status"], "PASS", results["installed-files"])
        self.assertEqual(results["stage_director"]["status"], "PASS")
        self.assertIn("box2-stream", results["stage_director"]["detail"])  # the installed copy, not the repo

        with open(self.target / "stage_director" / "core.py", "a") as fh:
            fh.write("\n# local edit\n")
        drift = subprocess.run([sys.executable, str(self.target / "box2_stream.py"), "preflight", "--json"],
                               capture_output=True, text=True, timeout=120, env=env)
        results = {r["check"]: r for r in json.loads(drift.stdout)}
        self.assertEqual(results["installed-files"]["status"], "WARN")
        self.assertIn("stage_director/core.py", results["installed-files"]["detail"])


class DryRunTests(unittest.TestCase):
    def test_dry_run_produces_local_audio_video_and_leaves_home_untouched(self):
        home = Path(tempfile.mkdtemp(prefix="box2-dryhome-"))
        self.addCleanup(shutil.rmtree, home, True)
        _real_config(home, home / "production-clips-must-not-be-used")
        (home / "state.json").write_text(json.dumps({"desired": "off", "view": "auto"}))
        before = _snapshot(home)
        proc = subprocess.run([sys.executable, str(STREAM), "dry-run", "--seconds", "6", "--view", "privacy"],
                              capture_output=True, text=True, timeout=240,
                              env=_env(BOX2_HOME=str(home), TMPDIR=str(home.parent)))
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out[-3000:])
        report = json.loads(proc.stdout[proc.stdout.index("{\n"):])
        self.assertEqual(report["result"], "PASS", report)
        kinds = {s["codec_type"] for s in report["output"]["streams"]}
        self.assertEqual(kinds, {"video", "audio"})
        self.assertGreaterEqual(report["output"]["duration_s"], 3.0)
        self.assertEqual(report["network"], "none (local files only)")
        self.assertIn("removed", report["work_dir"])
        self.assertEqual(_snapshot(home), before, "dry run changed the BOX2_HOME it was started from")
        self.assertFalse((home / "production-clips-must-not-be-used").exists())
        for secret in (FAKE_PASSWORD, FAKE_TWITCH_KEY):
            self.assertNotIn(secret, out)


    def test_private_rehearsal_dry_run_records_locally_and_keeps_room_off_air(self):
        home = Path(tempfile.mkdtemp(prefix="box2-dryhome-"))
        self.addCleanup(shutil.rmtree, home, True)
        cfg_path = _real_config(home, home / "production-clips-must-not-be-used")
        cfg = json.loads(cfg_path.read_text())
        cfg["sessions"] = {"dir": str(home / "production-sessions-must-not-be-used"), "asr_engine": "faster-whisper"}
        cfg_path.write_text(json.dumps(cfg, indent=1))
        (home / "state.json").write_text(json.dumps({"desired": "on", "view": "auto"}))
        before = _snapshot(home)
        proc = subprocess.run([sys.executable, str(STREAM), "dry-run", "--seconds", "10", "--view", "private-rehearsal"],
                              capture_output=True, text=True, timeout=240,
                              env=_env(BOX2_HOME=str(home), TMPDIR=str(home.parent)))
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out[-3000:])
        report = json.loads(proc.stdout[proc.stdout.index("{\n"):])
        self.assertEqual(report["result"], "PASS", report)
        self.assertEqual(report["operating_mode"], "private_rehearsal")
        self.assertEqual((report["room_camera_opens"], report["room_microphone_opens"]), (0, 0))
        self.assertEqual(report["views_seen"], ["privacy"], "only house programming went to the broadcast")
        self.assertEqual(report["session"]["state"], "finished")
        self.assertGreaterEqual(report["session"]["segments"], 1)
        self.assertEqual(_snapshot(home), before, "dry run changed the BOX2_HOME it was started from")
        self.assertFalse((home / "production-sessions-must-not-be-used").exists())
        for secret in (FAKE_PASSWORD, FAKE_TWITCH_KEY):
            self.assertNotIn(secret, out)


class OffSwitchTests(unittest.TestCase):
    """radio_control_enabled / stage_mic_enabled keep the mixer away from production devices."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(JETSON))
        import box2_stream  # noqa: E402
        cls.bs = box2_stream

    def test_disabled_mixer_never_controls_radio_or_opens_mic(self):
        bs = self.bs
        empty = Path(tempfile.mkdtemp(prefix="box2-music-"))
        self.addCleanup(shutil.rmtree, empty, True)
        cfg = {"radio_control_enabled": False, "stage_mic_enabled": False,
               "music_dir": str(empty), "ads_dir": str(empty), "stage_beds_dir": str(empty)}
        popen_calls = []

        def fake_popen(cmd, *a, **k):
            popen_calls.append(cmd)
            raise OSError("blocked in test")

        with mock.patch.object(bs.box2_radio, "MprisRadioController") as ctrl, \
                mock.patch.object(bs.box2_radio, "ensure_pipewire_dj_bus") as bus, \
                mock.patch.object(bs.box2_radio, "discover_desktop_env") as env_probe, \
                mock.patch.object(bs.subprocess, "Popen", side_effect=fake_popen):
            mixer = bs.BroadcastAudioMixer(cfg=cfg, ip=None, cam0_url_getter=lambda: "/nonexistent.flv",
                                           view_getter=lambda: "privacy", policy_getter=lambda: "auto",
                                           ticker_path=str(empty / "ticker.json"))
            drained = threading.Event()
            read_fd = os.dup(mixer.read_fd)
            mixer.close_fd("read_fd")

            def drain():
                try:
                    while not drained.is_set():
                        if not os.read(read_fd, 65536):
                            break
                except OSError:
                    pass
                finally:
                    os.close(read_fd)
            threading.Thread(target=drain, daemon=True).start()
            time.sleep(2.0)
            drained.set()
            mixer.stop()
        ctrl.assert_not_called()
        bus.assert_not_called()
        env_probe.assert_not_called()
        mic_like = [c for c in popen_calls if "-vn" in c or "alsa" in c or "/nonexistent.flv" in c]
        self.assertEqual(mic_like, [], popen_calls)


if __name__ == "__main__":
    unittest.main()
