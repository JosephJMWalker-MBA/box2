"""The owner's consolidated evidence command, run against a fake Jetson home.

It must collect the M0 evidence, stage and check the new code and report every step, while the
production folder, the old stage-director folder, the systemd unit, the recordings and the service stay
exactly as they were, and no credential reaches the shareable bundle.
"""
from __future__ import annotations

import hashlib
import importlib.util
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

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools" / "deploy" / "owner_stage_and_collect.py"
INSTALLER = REPO / "tools" / "jetson" / "install_service.sh"
FAKE = {"nvr_password": "Nvr-Pass-STAGE-90817", "twitch_key": "live_998877665_StageKeyAbCdEf",
        "nvr_mac": "aa:bb:cc:44:55:66", "lan_ip": "192.168.77.91"}

spec = importlib.util.spec_from_file_location("owner_stage_and_collect", SCRIPT)
osc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(osc)


def digest(root: Path):
    out = {}
    if root.is_file():
        st = root.stat()
        return {".": (hashlib.sha256(root.read_bytes()).hexdigest(), st.st_mode, st.st_mtime)}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            out[str(p.relative_to(root))] = (hashlib.sha256(p.read_bytes()).hexdigest(), st.st_mode, st.st_mtime)
        elif p.is_dir():
            out[str(p.relative_to(root)) + "/"] = (None, p.stat().st_mode, None)
    return out


def env_with(path_first: Path, home: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("BOX2_HOME", "BOX2_STAGE_DIR")}
    env["PATH"] = f"{path_first}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', '')}"
    env["HOME"] = str(home)
    return env


class FakeJetson:
    def __init__(self, testcase):
        self.tmp = Path(tempfile.mkdtemp(prefix="box2-ownerstage-"))
        testcase.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.bin = self.tmp / "bin"
        self.clips = self.tmp / "ssd" / "box2-clips"
        for d in (self.home, self.bin, self.clips / "ring", self.clips / "saved"):
            d.mkdir(parents=True)
        self.calls = self.tmp / "calls.log"
        stub = textwrap.dedent(f"""\
            #!/bin/sh
            echo "$(basename "$0") $*" >> "{self.calls}"
            case "$(basename "$0")" in
              systemctl)
                case "$*" in
                  *" show "*) printf 'ActiveState=active\\nSubState=running\\nMainPID=4242\\nNRestarts=3\\nActiveEnterTimestamp=Sat 2026-12-05 08:00:00 EST\\nLoadState=loaded\\n' ;;
                  *) echo "active (running); nvr {FAKE['lan_ip']}" ;;
                esac ;;
              journalctl) echo "2026-12-05T08:00:00 box2 python3[1]: problem: NVR {FAKE['lan_ip']} key {FAKE['twitch_key']}" ;;
              tegrastats) echo "RAM 3000/7600MB CPU [20%@1500]" ;;
              *) echo "stub output" ;;
            esac
            """)
        for name in ("systemctl", "journalctl", "loginctl", "timedatectl", "tegrastats"):
            p = self.bin / name
            p.write_text(stub)
            p.chmod(0o755)
        self.env = env_with(self.bin, self.home)
        inst = subprocess.run(["bash", str(INSTALLER), "--prefix", str(self.home), "--no-systemd"],
                              capture_output=True, text=True, timeout=300, env=self.env)
        testcase.assertEqual(inst.returncode, 0, inst.stdout[-1500:] + inst.stderr[-1500:])
        self.prod = self.home / "box2-stream"
        cfg = json.loads((self.prod / "config.json.example").read_text())
        cfg.update(nvr_password=FAKE["nvr_password"], twitch_key=FAKE["twitch_key"], nvr_mac=FAKE["nvr_mac"],
                   clip_dir=str(self.clips), music_dir=str(self.tmp / "ssd" / "media"))
        (self.prod / "config.json").write_text(json.dumps(cfg, indent=1))
        os.chmod(self.prod / "config.json", 0o600)
        (self.prod / "state.json").write_text(json.dumps({"desired": "on", "view": "auto"}))
        (self.prod / "status.json").write_text(json.dumps({"state": "live", "nvr_ip": FAKE["lan_ip"]}))
        self.stage_old = self.home / "stage-director"
        (self.stage_old / "stage_director").mkdir(parents=True)
        (self.stage_old / "stage_director" / "core.py").write_text("# the old stage director\n")
        self.unit = self.home / ".config" / "systemd" / "user" / "box2-stream.service"
        self.unit.parent.mkdir(parents=True)
        shutil.copyfile(REPO / "tools" / "jetson" / "box2-stream.service", self.unit)
        for i in range(2):
            (self.clips / "ring" / f"seg_{i:04d}.ts").write_bytes(b"\x47" * 188 * 20)
        (self.clips / "saved" / "set.mp4").write_bytes(b"\x00" * 64)
        self.staging = self.tmp / "staging"
        self.out = self.home / "box2-stage-evidence-test"

    def protected(self):
        return {name: digest(p) for name, p in (("prod", self.prod), ("stage", self.stage_old),
                                                 ("unit", self.unit), ("clips", self.clips))}

    def run(self, *extra, base=True, as_owner=True):
        args = [sys.executable, str(SCRIPT)]
        if as_owner and os.geteuid() == 0:
            args.append("--test-allow-root")  # this test runs in a root container; the owner never does
        if base:
            args += ["--prod", str(self.prod), "--stage-dir-old", str(self.stage_old), "--clip-dir", str(self.clips),
                     "--unit", str(self.unit), "--staging", str(self.staging), "--out", str(self.out)]
        return subprocess.run(args + list(extra), capture_output=True, text=True, timeout=1200, env=self.env)


class AllowListTests(unittest.TestCase):
    def test_only_read_only_commands_are_allowed(self):
        staged = Path("/x/staging/box2-stream/box2_stream.py")
        ok = [["systemctl", "--user", "show", "box2-stream.service", "-p", "MainPID"],
              ["git", "--no-optional-locks", "-C", str(REPO), "rev-parse", "HEAD"],
              ["bash", str(INSTALLER), "--prefix", "/x/staging", "--no-systemd"],
              [sys.executable, str(osc.M0_CAPTURE), "--out", "/x/o"],
              [sys.executable, str(staged), "preflight", "--json"],
              [sys.executable, str(staged), "dry-run", "--seconds", "20", "--view", "private"]]
        bad = [["systemctl", "--user", "restart", "box2-stream.service"],
               ["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "stop", "box2-stream.service"],
               ["systemctl", "--user", "enable", "box2-console.service"], ["systemctl", "show", "x"],
               ["sudo", "systemctl", "--user", "show", "x"],
               ["bash", str(INSTALLER), "--prefix", "/x/staging", "--restart"],
               ["bash", str(INSTALLER), "--restart"], ["bash", "-c", "rm -rf /"],
               [sys.executable, str(staged), "on"], [sys.executable, str(staged), "run"],
               [sys.executable, str(staged), "private"], [sys.executable, str(staged), "record", "start"],
               [sys.executable, "/home/me/box2-stream/box2_stream.py", "preflight"],
               ["git", "--no-optional-locks", "-C", str(REPO), "checkout", "main"], ["rm", "-rf", "/"], []]
        for argv in ok:
            self.assertTrue(osc.allowed(argv, staged), argv)
        for argv in bad:
            self.assertFalse(osc.allowed(argv, staged), argv)

    def test_compare_separates_watched_files_from_differences(self):
        f = {"sha256": "a", "bytes": 1, "mode": "0o600"}
        g = {"sha256": "b", "bytes": 1, "mode": "0o600"}
        svc = {"ActiveState": "active", "MainPID": "7", "NRestarts": "0", "ActiveEnterTimestamp": "t"}
        before = {"prod": {"config.json": f, "ticker.json": f, "box2_stream.py": f}, "stage_director": {},
                  "unit": "u", "service": svc}
        after = {"prod": {"config.json": f, "ticker.json": g, "box2_stream.py": g, "new.py": f}, "stage_director": {},
                 "unit": "v", "service": dict(svc, MainPID="8")}
        d = osc.compare(before, after)
        self.assertEqual(d["watched_changed"], ["prod/ticker.json"])
        self.assertEqual(d["changed"], ["prod/box2_stream.py", "systemd unit"])
        self.assertEqual(d["added"], ["prod/new.py"])
        self.assertFalse(d["service_same"])
        self.assertIsNone(osc.compare(dict(before, service=None), before)["service_same"])

    def test_show_window(self):
        from datetime import datetime
        for hm, inside in (("20:29", False), ("20:30", True), ("23:59", True), ("02:29", True), ("02:30", False),
                           ("12:00", False)):
            h, m = map(int, hm.split(":"))
            self.assertEqual(osc.show_window(datetime(2026, 12, 5, h, m)), inside, hm)


class OwnerStageAndCollectTests(unittest.TestCase):
    def test_refusals_change_nothing(self):
        jet = FakeJetson(self)
        before = jet.protected()
        cases = [
            (("--pretend-local-time", "22:15"), "show hours"),
            (("--allow-show-hours", "--staging", str(jet.prod / "staging")), "inside the production folder"),
            (("--allow-show-hours", "--views", "stage,bogus"), "unknown --views"),
        ]
        for extra, text in cases:
            with self.subTest(text=text):
                out = jet.run(*extra)
                self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
                self.assertIn(text, out.stderr)
                self.assertIn("Nothing was changed", out.stderr)
                self.assertFalse(jet.out.exists())
                self.assertFalse(jet.staging.exists())
        if os.geteuid() == 0:
            out = jet.run("--allow-show-hours", as_owner=False)
            self.assertEqual(out.returncode, 2)
            self.assertIn("not as root", out.stderr)
            self.assertFalse(jet.out.exists())
        jet.out.mkdir()
        (jet.out / "old.txt").write_text("keep")
        out = jet.run("--allow-show-hours")
        self.assertEqual(out.returncode, 2)
        self.assertIn("not empty", out.stderr)
        self.assertEqual((jet.out / "old.txt").read_text(), "keep")
        self.assertEqual(jet.protected(), before)

    def test_full_run_collects_stages_checks_and_changes_nothing(self):
        jet = FakeJetson(self)
        before = jet.protected()
        out = jet.run("--allow-show-hours", "--dry-run-seconds", "6", "--views", "private,private-rehearsal")
        text = out.stdout + out.stderr
        self.assertEqual(out.returncode, 0, text[-4000:])

        # 1. Production, the old stage director, the unit and the recordings are byte-for-byte unchanged.
        self.assertEqual(jet.protected(), before)
        # 2. systemctl was only ever asked to show state.
        for line in jet.calls.read_text().splitlines():
            prog, *args = line.split()
            if prog == "systemctl":
                verbs = [a for a in args if not a.startswith("-")]
                self.assertIn(verbs[0], {"show", "status", "cat", "list-timers"}, line)
        # 3. Every step reported, with the expected dispositions.
        share = jet.out / "shareable"
        rows = json.loads((share / "results.json").read_text())["rows"]
        got = {r["check"]: r["disposition"] for r in rows}
        for check in ("guards", "snapshot", "backup", "m0-evidence", "stage", "preflight", "mode",
                      "dry-run private", "dry-run private-rehearsal", "capture-selftest", "production unchanged",
                      "service untouched", "commands run", "leak-scan"):
            self.assertEqual(got.get(check), "PASS", f"{check}: {rows}")
        md = (share / "results.md").read_text()
        self.assertIn("| 11 | leak-scan | **PASS** |", md)
        dry = osc.last_json((share / "dry-run-private-rehearsal.json").read_text().split("\n[stderr]")[0])
        self.assertEqual((dry["room_camera_opens"], dry["room_microphone_opens"]), (0, 0))
        self.assertEqual(dry["session"]["state"], "finished")
        # 4. The staged copy is complete and separate.
        self.assertTrue((jet.staging / "box2-stream" / "box2_stream.py").is_file())
        self.assertTrue((jet.staging / "box2-stream" / "box2_console.py").is_file())
        self.assertFalse((jet.staging / ".config").exists(), "no systemd unit installed for the staging copy")
        # 5. The private backup holds the production settings, not the recordings.
        backups = list((jet.out / "private").glob("box2-jetson-backup-*.tar.gz"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
        with tarfile.open(backups[0]) as tar:
            names = tar.getnames()
        self.assertIn("box2-stream/config.json", names)
        self.assertIn("box2-stream.service", names)
        self.assertIn("stage-director/stage_director/core.py", names)
        self.assertFalse(any("seg_0000.ts" in n for n in names))
        # 6. The shareable bundle is private to the owner and holds no credential or address.
        bundle = jet.out.parent / f"{jet.out.name}.tar.gz"
        self.assertEqual(stat.S_IMODE(bundle.stat().st_mode), 0o600)
        blob = b""
        with tarfile.open(bundle) as tar:
            for m in tar.getmembers():
                if m.isfile():
                    data = tar.extractfile(m).read()
                    blob += data
                    if m.name.endswith(".tar.gz"):
                        with tarfile.open(fileobj=__import__("io").BytesIO(data)) as inner:
                            blob += b"".join(inner.extractfile(x).read() for x in inner.getmembers() if x.isfile())
        self.assertIn(b"results.md", b"".join(m.encode() for m in tarfile.open(bundle).getnames()))
        for value in FAKE.values():
            self.assertNotIn(value.encode(), blob, value)
        self.assertFalse((jet.out / "work").exists(), "temporary files removed")
        self.assertNotIn(FAKE["nvr_password"], text)
        self.assertNotIn(FAKE["twitch_key"], text)

    def test_source_names_no_service_changing_command(self):
        src = SCRIPT.read_text()
        for word in ("restart", "daemon-reload", "enable", "disable", "start", "stop"):
            for line in src.splitlines():
                if "systemctl" in line and f'"{word}"' in line:
                    self.fail(f"systemctl {word} appears in the script: {line.strip()}")


if __name__ == "__main__":
    unittest.main()
