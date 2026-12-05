"""Tests for the M0 evidence tools: read-only behaviour, redaction and drift detection."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from pathlib import Path

M0_DIR = Path(__file__).resolve().parents[1]
REPO = M0_DIR.parents[1]
sys.path.insert(0, str(M0_DIR))

import drift_compare  # noqa: E402
import m0_antigravity_preserve  # noqa: E402
import m0_capture  # noqa: E402
from sanitize import sanitize  # noqa: E402

FAKE_SECRETS = {
    "password": "Sup3rSecretNvrPass",
    "stream_key": "live_123456789_AbCdEfGhIjKlMnOp",
    "token": "a1b2c3d4e5f6tokenvalue",
    "lan_ip": "192.168.77.42",
    "mac": "aa:bb:cc:11:22:33",
    "email": "owner@example.org",
}


def tree_digest(root: Path) -> dict[str, tuple[str, int, float]]:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            out[str(p.relative_to(root))] = (hashlib.sha256(p.read_bytes()).hexdigest(), st.st_mode, st.st_mtime)
    return out


class SanitizeTests(unittest.TestCase):
    def test_redacts_identifiers_and_secrets(self):
        text = (f"nvr {FAKE_SECRETS['lan_ip']} mac {FAKE_SECRETS['mac']} rtmp://live.twitch.tv/app/"
                f"{FAKE_SECRETS['stream_key']} token={FAKE_SECRETS['token']} {FAKE_SECRETS['email']} "
                f"/home/someone/box2-stream rtsp://admin:{FAKE_SECRETS['password']}@cam "
                f'"nvr_password": "{FAKE_SECRETS["password"]}" localhost 127.0.0.1')
        clean = sanitize(text)
        for value in FAKE_SECRETS.values():
            self.assertNotIn(value, clean)
        self.assertIn("127.0.0.1", clean)
        self.assertIn("/home/<user>/box2-stream", clean)

    def test_keeps_product_file_names(self):
        self.assertIn("box2_stream.py", sanitize("tools/jetson/box2_stream.py", extra_terms=["box2"]))
        self.assertIn("box2-stream", sanitize("/srv/box2-stream", extra_terms=["box2"]))
        self.assertIn("<redacted> login", sanitize("box2 login", extra_terms=["box2"]))


class AllowlistTests(unittest.TestCase):
    def test_mutating_commands_refused(self):
        refused = [
            ["systemctl", "--user", "restart", "box2-stream.service"],
            ["systemctl", "--user", "stop", "box2-stream.service"],
            ["systemctl", "start", "x"],
            ["systemctl", "--user", "daemon-reload"],
            ["journalctl", "--vacuum-time=1d"],
            ["git", "-C", "/x", "status"],                       # missing --no-optional-locks
            ["git", "--no-optional-locks", "-C", "/x", "checkout", "main"],
            ["git", "--no-optional-locks", "-C", "/x", "stash", "drop"],
            ["rm", "-rf", "/"],
            ["timeout", "5", "systemctl", "--user", "restart", "x"],
            ["python3", "-c", "import os; os.remove('x')"],
            ["ffmpeg", "-i", "rtsp://cam", "out.mp4"],
        ]
        for argv in refused:
            with self.subTest(argv=argv):
                with self.assertRaises(m0_capture.ReadOnlyViolation):
                    m0_capture.run_readonly(argv)

    def test_readonly_commands_allowed(self):
        for argv in (["systemctl", "--user", "status", "x"], ["git", "--no-optional-locks", "-C", "/x", "stash", "list"],
                     ["journalctl", "--user", "-u", "x", "--no-pager"], ["timeout", "3", "tegrastats", "--interval", "1000"],
                     ["df", "-h"], ["ffmpeg", "-hide_banner", "-version"]):
            with self.subTest(argv=argv):
                self.assertTrue(m0_capture._allowed(argv))


class CaptureSandboxTests(unittest.TestCase):
    """Run the capture against a fake Jetson home with stubbed system tools."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m0cap-"))
        self.home = self.tmp / "home"
        self.box2 = self.home / "box2-stream"
        self.stage = self.home / "stage-director" / "stage_director"
        self.clips = self.tmp / "ssd" / "box2-clips"
        self.bin = self.tmp / "bin"
        for d in (self.box2, self.stage, self.clips / "ring", self.clips / "saved", self.bin):
            d.mkdir(parents=True)
        # Deploy committed bytes (HEAD), so the drift test is independent of uncommitted edits.
        def committed(path):
            return subprocess.run(["git", "-C", str(REPO), "cat-file", "blob", f"HEAD:{path}"],
                                  capture_output=True, check=True).stdout
        for name in ("box2_stream.py", "box2_radio.py", "box2_captions.py", "config.json.example"):
            (self.box2 / name).write_bytes(committed(f"tools/jetson/{name}"))
        (self.box2 / "box2_radio.py").write_text("# locally modified on device\n")
        (self.box2 / "device_only_patch.py").write_text("print('hotfix')\n")
        (self.stage / "core.py").write_bytes(committed("stage_director/core.py"))
        cfg = {"nvr_user": "admin", "nvr_password": FAKE_SECRETS["password"], "twitch_key": FAKE_SECRETS["stream_key"],
               "twitch_server": "rtmp://live.twitch.tv/app", "nvr_mac": FAKE_SECRETS["mac"], "stream_mode": "director",
               "mute_mic_in_privacy": True}
        (self.box2 / "config.json").write_text(json.dumps(cfg))
        os.chmod(self.box2 / "config.json", 0o600)
        (self.box2 / "state.json").write_text(json.dumps({"desired": "on", "view": "auto"}))
        (self.box2 / "status.json").write_text(json.dumps({"state": "live", "nvr_ip": FAKE_SECRETS["lan_ip"],
                                                           "view": "privacy", "restarts": 4}))
        (self.box2 / "ticker.json").write_text(json.dumps({"privacy_mode": False,
                                                           "privacy_placeholder": {"show_cam2_in_privacy": True}}))
        for i in range(3):
            (self.clips / "ring" / f"seg_{i:04d}.ts").write_bytes(b"\x47" * 188)
        (self.clips / "saved" / "set.mp4").write_bytes(b"\x00" * 64)
        (self.clips / "captions.jsonl").write_text('{"start_epoch": 1.0, "text": "private joke text"}\n')
        (self.clips / "integrity.jsonl").write_text(json.dumps({"epoch": 2.0, "mic": FAKE_SECRETS["mac"]}) + "\n")
        (self.home / "stage_shadow_rehearsal.mp4").write_bytes(b"\x00" * 32)

        self.calls = self.tmp / "calls.log"
        journal = (f"2026-11-28T21:00:00 box2 python3[1]: problem: NVR {FAKE_SECRETS['lan_ip']} token="
                   f"{FAKE_SECRETS['token']} rtmp://live.twitch.tv/app/{FAKE_SECRETS['stream_key']}\\n"
                   "2026-11-28T21:00:05 box2 python3[1]: Stage Director view transition: privacy -> stage\\n")
        stub = textwrap.dedent(f"""\
            #!/bin/sh
            echo "$(basename "$0") $*" >> "{self.calls}"
            case "$(basename "$0")" in
              journalctl) printf '{journal}' ;;
              systemctl) echo "active (running) since today; contact {FAKE_SECRETS['email']}" ;;
              tegrastats) echo "RAM 3000/7600MB CPU [20%@1500]" ;;
              *) echo "stub output" ;;
            esac
            """)
        for name in ("systemctl", "journalctl", "loginctl", "timedatectl", "tegrastats", "df", "uname", "uptime",
                     "nproc", "free", "ffmpeg", "timeout"):
            p = self.bin / name
            p.write_text(stub)
            p.chmod(0o755)
        self.before = tree_digest(self.home), tree_digest(self.clips)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_capture(self):
        out = self.tmp / "evidence"
        env_path = os.environ["PATH"]
        os.environ["PATH"] = f"{self.bin}:{env_path}"
        try:
            rc = m0_capture.main(["--out", str(out), "--home", str(self.home), "--box2-dir", str(self.box2),
                                  "--stage-dir", str(self.home / "stage-director"), "--clip-dir", str(self.clips),
                                  "--tegrastats-seconds", "1"])
        finally:
            os.environ["PATH"] = env_path
        self.assertEqual(rc, 0)
        return out

    def test_capture_is_read_only_redacted_and_complete(self):
        out = self.run_capture()
        # 1. Nothing outside the output folder changed.
        self.assertEqual(self.before, (tree_digest(self.home), tree_digest(self.clips)))
        # 2. Only allowlisted, read-only verbs reached the stubs.
        calls = self.calls.read_text().splitlines()
        self.assertTrue(calls)
        for line in calls:
            prog, *args = line.split()
            if prog == "systemctl":
                self.assertIn(args[1], {"status", "show", "cat", "list-timers"}, line)
        # 3. No secret, identifier or private text in any output (folder and archive).
        blob = b"".join(p.read_bytes() for p in out.iterdir() if p.is_file())
        with tarfile.open(out.with_suffix(".tar.gz")) as tar:
            for member in tar.getmembers():
                if member.isfile():
                    blob += tar.extractfile(member).read()
        for value in list(FAKE_SECRETS.values()) + ["private joke text", "admin"]:
            self.assertNotIn(value.encode(), blob, value)
        # 4. Expected evidence files exist and are useful.
        for name in ("host.txt", "versions.txt", "deployed_sha256.txt", "services.txt", "runtime_state.json",
                     "config_shape.json", "ticker_privacy.json", "journal_excerpt.txt", "journal_counts.json",
                     "storage.txt", "recordings_inventory.txt", "SUMMARY.json", "MANIFEST.sha256"):
            self.assertTrue((out / name).exists(), name)
        shape = json.loads((out / "config_shape.json").read_text())
        self.assertEqual(shape["file_mode"], "-rw-------")
        self.assertEqual(shape["keys"]["nvr_password"], "<str, set>")
        self.assertIs(shape["keys"]["mute_mic_in_privacy"], True)
        summary = json.loads((out / "SUMMARY.json").read_text())
        self.assertEqual(summary["storage"]["ring_segments"], 3)
        self.assertEqual(summary["journal_pattern_counts"]["view transition"], 1)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o700)

    def test_drift_compare_finds_planted_changes(self):
        out = self.run_capture()
        deployed = drift_compare.parse_manifest((out / "deployed_sha256.txt").read_text())
        repo = drift_compare.repo_hashes("HEAD", REPO)
        result = drift_compare.compare(deployed, repo)
        self.assertIn("tools/jetson/box2_stream.py", result["identical"])
        self.assertIn("stage_director/core.py", result["identical"])
        self.assertEqual(result["differs"], ["tools/jetson/box2_radio.py"])
        self.assertEqual(result["deployed_only"], ["tools/jetson/device_only_patch.py"])
        self.assertIn("tools/jetson/box2_chessheat.py", result["repo_only"])


class AntigravityPreserveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m0ag-"))
        self.ws = self.tmp / "ws"
        (self.ws / "tools/jetson").mkdir(parents=True)
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}

        def g(*a):
            subprocess.run(["git", "-C", str(self.ws), *a], check=True, capture_output=True, env=env)
        g("init", "-q")
        (self.ws / "tools/jetson/box2_stream.py").write_text("v1\n")
        (self.ws / ".gitignore").write_text("config.json\n")
        g("add", ".")
        g("commit", "-q", "-m", "c1")
        (self.ws / "tools/jetson/box2_stream.py").write_text("v2 work in progress\n")
        g("stash", "push", "-q")
        (self.ws / "tools/jetson/box2_stream.py").write_text("v3 uncommitted fix\n")
        (self.ws / "tools/jetson/new_fix.py").write_text("untracked repair\n")
        (self.ws / "config.json").write_text(json.dumps({"twitch_key": FAKE_SECRETS["stream_key"]}))
        self.before = tree_digest(self.ws)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_preserves_everything_without_touching_workspace(self):
        out = self.tmp / "out"
        report = m0_antigravity_preserve.preserve(self.ws, out)
        self.assertEqual(report["errors"], [])
        self.assertEqual(self.before, tree_digest(self.ws), "workspace (including .git) must be unchanged")
        self.assertTrue((out / "private/antigravity-all-refs.bundle").stat().st_size > 0)
        self.assertIn(b"v3 uncommitted fix", (out / "private/uncommitted.patch").read_bytes())
        self.assertIn(b"v2 work in progress", (out / "private/stash-0.patch").read_bytes())
        with tarfile.open(out / "private/untracked-files.tar.gz") as tar:
            self.assertIn("tools/jetson/new_fix.py", tar.getnames())
            self.assertNotIn("config.json", tar.getnames())
        shareable = b"".join(p.read_bytes() for p in (out / "shareable").iterdir())
        self.assertNotIn(FAKE_SECRETS["stream_key"].encode(), shareable)
        self.assertIn(b"tools/jetson/new_fix.py", (out / "shareable/worktree_sha256.txt").read_bytes())
        verify = subprocess.run(["git", "bundle", "verify", str(out / "private/antigravity-all-refs.bundle")],
                                cwd=self.ws, capture_output=True)
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertEqual(stat.S_IMODE((out / "private").stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
