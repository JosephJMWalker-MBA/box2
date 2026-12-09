"""p1_install.py: every checkpoint fails closed, the window is enforced, and a rollback restores the files and
the installation metadata.

The tests build a small synthetic history shaped like the real one (deployed A <- Issue #14 B <- hotfix C), with
the real installer logic (tools/jetson/install_service.sh with the 5e74895 file lists), a hotfix bundle, pinned
manifests, and stand-ins for systemctl, journalctl, timedatectl and loginctl. A fake broadcast service reads the
installed box2_stream.py whenever it is "restarted", so status.json reports the code that would really run.
Nothing here touches the machine's own services.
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
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools" / "deploy" / "p1_install.py"
spec = importlib.util.spec_from_file_location("p1_install", SCRIPT)
p1 = importlib.util.module_from_spec(spec)
sys.modules["p1_install"] = p1  # dataclasses look the module up
spec.loader.exec_module(p1)

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "init.defaultBranch=main",
       "-c", "advice.detachedHead=false"]


def utc_for_new_york(day: str, hhmm: str) -> datetime:
    from zoneinfo import ZoneInfo
    local = datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("America/New_York"))
    return local.astimezone(timezone.utc)


AFTERNOON = utc_for_new_york("2026-12-09", "14:00")  # a Wednesday


def sh(cmd, cwd=None, env=None):
    res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if res.returncode != 0:
        raise AssertionError(f"{cmd} failed: {res.stdout}{res.stderr}")
    return res.stdout


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


STUB_PROGRAM = '''#!/usr/bin/env python3
import json, os, sys
VERSION = "{version}"
args = sys.argv[1:]
if args[:1] == ["preflight"]:
    fail = os.environ.get("P1_TEST_PREFLIGHT_FAIL") == VERSION
    results = [{{"status": "FAIL" if fail else "PASS", "check": "config", "detail": "stand-in"}}]
    if "--json" in args:
        print(json.dumps(results, indent=2))
    else:
        print("PASS  config")
        print("\\npreflight: " + ("FAIL (config)" if fail else "PASS") + " (read-only; nothing was changed)")
    sys.exit(1 if fail else 0)
sys.exit(0)
'''

STAGE_STUB = '''#!/usr/bin/env python3
import os, sys
how = os.environ.get("P1_TEST_STAGE", "")
if how == "fail":
    print("FAIL   5 stage   stand-in"); print("\\nFAIL: stage  Results: x"); sys.exit(1)
if how == "rc1":
    print("\\nNo FAIL.  Results: x"); sys.exit(1)
if how == "silent":
    sys.exit(0)
print("PASS   1 guards"); print("\\nNo FAIL.  Results: ~/box2-stage-evidence-20261209T190000Z/shareable/results.md")
print("Staged program (for the cutover, only when authorized): ~/box2-staging-20261209T190000Z/box2-stream")
'''

STUBS = {
    "systemctl": '''#!/bin/bash
S="$P1_TEST_STUB"
echo "$*" >> "$S/calls"
[ "$1" = "--user" ] && shift
case "$1" in
  is-active) f="$S/active-$2"; v=inactive; [ -f "$f" ] && v=$(cat "$f"); echo "$v"; [ "$v" = active ] ;;
  show) cat "$S/pid" 2>/dev/null || echo 0 ;;
  restart) if [ -f "$S/rc-restart" ]; then exit "$(cat "$S/rc-restart")"; fi
           [ "$2" = box2-stream.service ] && echo $(( $(cat "$S/pid") + 1 )) > "$S/pid"; exit 0 ;;
  *) exit 0 ;;
esac
''',
    "timedatectl": '#!/bin/bash\ncat "$P1_TEST_STUB/ntp" 2>/dev/null || echo yes\n',
    "journalctl": '#!/bin/bash\nif [ -f "$P1_TEST_STUB/journal" ]; then cat "$P1_TEST_STUB/journal"; '
                  'else echo "-- No entries --"; fi\n',
    "loginctl": "#!/bin/bash\nexit 0\n",
}


def synthetic_installer(runtime) -> str:
    """The real installer with the given RUNTIME_FILES and the 5e74895 reference list."""
    text = (REPO / "tools" / "jetson" / "install_service.sh").read_text()
    text = re.sub(r"RUNTIME_FILES=\(\s*.*?\)", "RUNTIME_FILES=(\n" + "".join(f"    {f}\n" for f in runtime) + ")",
                  text, count=1, flags=re.S)
    text = re.sub(r"for f in config\.json\.example.*?; do", "for f in " + " ".join(p1.REFERENCE_FILES) + "; do",
                  text, count=1, flags=re.S)
    return text


def write_version(root: Path, version: str, runtime) -> None:
    jet = root / "tools" / "jetson"
    for f in runtime:
        p = jet / f
        p.parent.mkdir(parents=True, exist_ok=True)
        if f == "box2_stream.py":
            p.write_text(STUB_PROGRAM.format(version=version))
        elif f in ("box2_control.py", "box2_capture.py", "box2_showstart.py"):
            p.write_text(f"# {f} {version}\n")
        else:
            p.write_text(f"# {f}\n")
    for f, body in (("config.json.example", '{"clip_dir": "/nonexistent"}\n'), ("ticker.json.example", "{}\n"),
                    ("jokes.json", "{}\n"), ("requirements.txt", "numpy\n"), ("requirements-optional.txt", "\n"),
                    ("box2-stream.service", "[Unit]\nDescription=stand-in\n"),
                    ("box2-console.service", "[Unit]\nDescription=console stand-in\n")):
        (jet / f).write_text(body)
    (jet / "install_service.sh").write_text(synthetic_installer(runtime))
    os.chmod(jet / "install_service.sh", 0o755)
    sd = root / "stage_director"
    sd.mkdir(exist_ok=True)
    for f in ("__init__.py", "core.py", "framing.py"):
        (sd / f).write_text(f"# stage_director/{f}\n")
    dep = root / "tools" / "deploy"
    dep.mkdir(parents=True, exist_ok=True)
    (dep / "owner_stage_and_collect.py").write_text(STAGE_STUB)


def manifest_text(root: Path, runtime) -> str:
    lines = ["# synthetic manifest"]
    for f in runtime:
        lines.append(f"{sha(root / 'tools' / 'jetson' / f)}  {f}")
    for f in sorted((root / "stage_director").glob("*.py")):
        lines.append(f"{sha(f)}  stage_director/{f.name}")
    lines.append(f"{sha(root / 'tools' / 'jetson' / 'box2-stream.service')}  {p1.UNIT_REL}")
    return "\n".join(lines) + "\n"


class World:
    """Built once per class: a product history, a tools checkout with the bundle and manifests, and a home
    folder with the deployed revision installed by its own installer."""

    def __init__(self, root: Path):
        self.root = root
        product, tools, home, stub, bindir = (root / n for n in ("product", "tools", "home", "stub", "bin"))
        for d in (product, tools, home, stub, bindir):
            d.mkdir()
        before_runtime = [f for f in p1.RUNTIME_FILES if f != "box2_showstart.py"]
        sh(GIT + ["init", "-q", str(product)])
        write_version(product, "before", before_runtime)
        (product / ".gitignore").write_text("__pycache__/\n")
        sh(GIT + ["add", "-A"], cwd=product)
        sh(GIT + ["commit", "-qm", "deployed"], cwd=product)
        self.a = sh(GIT + ["rev-parse", "HEAD"], cwd=product).strip()
        before_manifest = manifest_text(product, before_runtime)
        sh(GIT + ["checkout", "-qb", "p1-hotfix"], cwd=product)
        (product / "tools" / "jetson" / "box2_control.py").write_text("# box2_control.py issue14\n")
        sh(GIT + ["commit", "-qam", "issue 14"], cwd=product)
        self.b = sh(GIT + ["rev-parse", "HEAD"], cwd=product).strip()
        write_version(product, "after", list(p1.RUNTIME_FILES))
        sh(GIT + ["add", "-A"], cwd=product)
        sh(GIT + ["commit", "-qm", "p1 hotfix"], cwd=product)
        self.c = sh(GIT + ["rev-parse", "HEAD"], cwd=product).strip()
        after_manifest = manifest_text(product, list(p1.RUNTIME_FILES))
        bundle = root / "p1-hotfix.bundle"
        sh(GIT + ["bundle", "create", str(bundle), f"{self.a}..p1-hotfix"], cwd=product)
        sh(GIT + ["checkout", "-q", "main"], cwd=product)

        # The tools checkout: the deployed history plus the hotfix files, not the hotfix commits.
        sh(GIT + ["init", "-q", str(tools)])
        sh(GIT + ["fetch", "-q", str(product), "main"], cwd=tools)
        sh(GIT + ["checkout", "-qb", "tools", "FETCH_HEAD"], cwd=tools)
        docs = tools / "docs" / "hotfix" / "p1"
        docs.mkdir(parents=True)
        (docs / "expected-before-ab97b31.sha256").write_text(before_manifest)
        (docs / "expected-after-5e74895.sha256").write_text(after_manifest)
        shutil.copy2(bundle, docs / "p1-hotfix.bundle")
        sh(GIT + ["add", "-A"], cwd=tools)
        sh(GIT + ["commit", "-qm", "tools"], cwd=tools)
        self.before_sha = sha(docs / "expected-before-ab97b31.sha256")
        self.after_sha = sha(docs / "expected-after-5e74895.sha256")
        self.bundle_sha = sha(docs / "p1-hotfix.bundle")
        self.before_count = len([ln for ln in before_manifest.splitlines() if not ln.startswith("#")])
        self.after_count = len([ln for ln in after_manifest.splitlines() if not ln.startswith("#")])

        for name, body in STUBS.items():
            (bindir / name).write_text(body)
            os.chmod(bindir / name, 0o755)
        (stub / "pid").write_text("4242\n")
        (stub / "active-box2-stream.service").write_text("active\n")
        (stub / "journal").write_text("2026-12-07T21:46:00-0500 jetson box2[1]: live\n" * 3)
        # Production: the deployed revision, installed by its own installer.
        with self.env():
            sh(["bash", str(product / "tools" / "jetson" / "install_service.sh")], cwd=product, env=os.environ.copy())
        prod = home / "box2-stream"
        (prod / "state.json").write_text(json.dumps({"view": "standby"}))
        (prod / "audit.jsonl").write_text('{"event": "x"}\n')
        (prod / "clips").mkdir()
        (prod / "clips" / "seg_0001.ts").write_bytes(b"\0" * 1024)  # recordings: never archived or touched
        (home / "box2-p1-evidence-20261208T180000Z" / "shareable").mkdir(parents=True)

    @contextlib.contextmanager
    def env(self, **extra):
        values = {"HOME": str(self.root / "home"), "USER": "owner", "P1_TEST_STUB": str(self.root / "stub"),
                  "PATH": f"{self.root / 'bin'}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}"
                          f"{os.environ.get('PATH', '')}"}
        values.update(extra)
        with mock.patch.dict(os.environ, values):
            yield


class FakeService:
    """The broadcast: on each restart it 'loads' the installed box2_stream.py and reports what that code reports."""

    def __init__(self, world: "World"):
        self.w = world
        self.mono = 1000.0
        self.running = "before"
        self.seen = self.restarts()
        self.goes_live = True

    @property
    def prod(self) -> Path:
        return self.w.root / "home" / "box2-stream"

    def restarts(self) -> int:
        calls = self.w.root / "stub" / "calls"
        return sum(1 for ln in calls.read_text().splitlines() if ln.endswith("restart box2-stream.service")) \
            if calls.exists() else 0

    def tick(self) -> None:
        n = self.restarts()
        if n != self.seen:
            self.seen = n
            self.running = "after" if 'VERSION = "after"' in (self.prod / "box2_stream.py").read_text() else "before"
        st = {"state": "live" if self.goes_live else "starting", "since": "now", "restarts": 0}
        if self.running == "after":
            st.update(speed_60s=1.0, frame_clock={"rendered": 900, "repeated": 2, "resets": 0},
                      audio_health={"mic_chunks_dropped": 0, "mic_underruns": 0})
        p = self.prod / "status.json"
        p.write_text(json.dumps(st))
        now = time.time()
        os.utime(p, (now, now))

    def sleep(self, s: float) -> None:
        self.mono += s
        time.sleep(0.002)
        self.tick()

    def monotonic(self) -> float:
        return self.mono


class P1InstallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = Path(tempfile.mkdtemp(prefix="p1-install-template-"))
        cls.world_t = World(cls.template)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.template, ignore_errors=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="p1-install-"))
        root = self.tmp / "w"
        shutil.copytree(self.template, root, symlinks=True)
        self.w = World.__new__(World)
        self.w.__dict__.update(self.world_t.__dict__)
        self.w.root = root
        self.home = root / "home"
        self.prod = self.home / "box2-stream"
        self.rec = self.home / "box2-p1-install"
        self.svc = FakeService(self.w)
        self.svc.tick()  # status.json exists before any snapshot (the service writes it every second)
        self.clock = AFTERNOON
        self.paths = p1.Paths(home=self.home, tools=root / "tools", hotfix=self.home / "box2-p1-hotfix")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    # ------------------------------------------------------------------------------------- running
    def p1(self, *argv, **env):
        before, after = p1.Manifest(p1.BEFORE.rel, self.w.before_sha, self.w.before_count, "ab97b31"), \
            p1.Manifest(p1.AFTER.rel, self.w.after_sha, self.w.after_count, "5e74895")
        out = io.StringIO()
        self.svc.tick()
        with self.w.env(**env), \
                mock.patch.object(p1, "HOTFIX_COMMIT", self.w.c), mock.patch.object(p1, "ISSUE14_COMMIT", self.w.b), \
                mock.patch.object(p1, "DEPLOYED_COMMIT", self.w.a), \
                mock.patch.object(p1, "HOTFIX_CHAIN", (self.w.c, self.w.b, self.w.a)), \
                mock.patch.object(p1, "BUNDLE_SHA256", self.w.bundle_sha), \
                mock.patch.object(p1, "BEFORE", before), mock.patch.object(p1, "AFTER", after), \
                mock.patch.object(p1.Paths, "from_env", return_value=self.paths), \
                mock.patch.object(p1, "_now", lambda: self.clock), \
                mock.patch.object(p1, "_sleep", self.svc.sleep), \
                mock.patch.object(p1, "_monotonic", self.svc.monotonic), \
                mock.patch.object(p1.os, "geteuid", lambda: 1000), \
                contextlib.redirect_stdout(out):
            code = p1.main(list(argv))
        return code, out.getvalue()

    def ok(self, *argv, **env):
        code, out = self.p1(*argv, **env)
        self.assertEqual(code, 0, out)
        return out

    def state(self) -> str:
        return p1.Records(self.paths).state()

    def matches(self, label: str) -> bool:
        with mock.patch.object(p1, "BEFORE", p1.Manifest(p1.BEFORE.rel, self.w.before_sha, self.w.before_count,
                                                         "ab97b31")), \
                mock.patch.object(p1, "AFTER", p1.Manifest(p1.AFTER.rel, self.w.after_sha, self.w.after_count,
                                                           "5e74895")):
            return p1.production_matches(self.paths)[0] == label

    def restarts(self) -> int:
        return self.svc.restarts()

    def to_installed(self):
        self.ok("fetch-hotfix")
        (self.rec / "camera-presets-before.json").write_text("{}")
        self.ok("preserve")
        self.ok("stage")
        self.ok("install")

    def snapshot(self, *roots):
        out = {}
        for r in roots:
            for p in sorted(r.rglob("*")):
                st = p.lstat()
                out[str(p)] = (stat.S_IFMT(st.st_mode), st.st_mode & 0o7777, st.st_mtime_ns,
                               sha(p) if p.is_file() and not p.is_symlink() else None)
        return out

    # ------------------------------------------------------------------------------------- tests
    def test_manifest_problems_fail_closed(self):
        paths = self.paths
        m = paths.tools / p1.BEFORE.rel
        good = m.read_text()

        def load(text, count=None):
            m.write_text(text)
            pinned = hashlib.sha256(text.encode()).hexdigest()
            return p1.load_manifest(paths, p1.Manifest(p1.BEFORE.rel, pinned, count or self.w.before_count, "x"))

        with self.assertRaisesRegex(p1.Failed, "not the pinned"):
            p1.load_manifest(paths, p1.Manifest(p1.BEFORE.rel, "0" * 64, self.w.before_count, "x"))
        with self.assertRaisesRegex(p1.Failed, "lists no files"):
            load("# only a comment\n\n")
        with self.assertRaisesRegex(p1.Failed, "line 2 is not"):
            load("# header\nnot a manifest line\n")
        line = good.splitlines()[1]
        with self.assertRaisesRegex(p1.Failed, "twice"):
            load(f"{line}\n{line}\n", count=2)
        with self.assertRaisesRegex(p1.Failed, "lists 1 files, not"):
            load(f"{line}\n")
        m.unlink()
        with self.assertRaisesRegex(p1.Failed, "cannot be read"):
            load_missing = p1.load_manifest(paths, p1.BEFORE)  # noqa: F841
        # A file is verified only if it exists, is a regular file and matches.
        entries = [("a", hashlib.sha256(b"x").hexdigest()), ("b", hashlib.sha256(b"x").hexdigest()),
                   ("c", hashlib.sha256(b"x").hexdigest()), ("d", hashlib.sha256(b"x").hexdigest())]
        d = self.tmp / "files"
        d.mkdir()
        (d / "a").write_bytes(b"x")
        (d / "b").write_bytes(b"y")
        os.symlink(d / "a", d / "c")
        problems = p1.verify_files(entries, lambda rel: d / rel)
        self.assertEqual(problems, ["b: differs", "c: not a regular file", "d: missing"])

    def test_window_and_time_budget(self):
        cases = [("02:29", "rollback", False), ("02:30", "rollback", True), ("20:20", "rollback", True),
                 ("20:21", "rollback", False), ("21:00", "rollback", False), ("19:30", "install", True),
                 ("19:31", "install", False), ("19:40", "restart", True), ("19:41", "restart", False),
                 ("19:15", "stage", True), ("19:16", "stage", False), ("20:29", "preserve", True),
                 ("20:30", "preserve", False), ("01:00", "preserve", False)]
        with self.w.env(), mock.patch.object(p1.os, "geteuid", lambda: 1000):
            for hhmm, command, allowed in cases:
                with self.subTest(hhmm=hhmm, command=command), \
                        mock.patch.object(p1, "_now", lambda: utc_for_new_york("2026-12-09", hhmm)):
                    if allowed:
                        p1.guard(command)
                    else:
                        with self.assertRaises(p1.Refused):
                            p1.guard(command)
            with mock.patch.object(p1, "_now", lambda: AFTERNOON):
                (self.w.root / "stub" / "ntp").write_text("no\n")
                with self.assertRaisesRegex(p1.Refused, "not synchronized"):
                    p1.guard("rollback")
                (self.w.root / "stub" / "ntp").unlink()
                with mock.patch.object(p1.os, "geteuid", lambda: 0), self.assertRaisesRegex(p1.Refused, "root"):
                    p1.guard("rollback")
        # No override exists for any command.
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            p1.main(["rollback", "--allow-show-hours"])

    def test_diagnose_is_read_only_and_reports_readiness(self):
        roots = (self.home, self.w.root / "tools", self.w.root / "product")
        before = self.snapshot(*roots)
        code, out = self.p1("diagnose")
        self.assertEqual(code, 1, out)  # the hotfix folder does not exist yet
        self.assertIn("NOT READY", out)
        self.assertRegex(out, r"FAIL\s+hotfix\s+~/box2-p1-hotfix does not exist yet")
        self.assertFalse(self.rec.exists(), "diagnose must not create the records folder")
        self.svc.tick()
        self.assertEqual({k: v for k, v in self.snapshot(*roots).items() if not k.endswith("status.json")},
                         {k: v for k, v in before.items() if not k.endswith("status.json")})

        self.ok("fetch-hotfix")
        before = self.snapshot(*roots)
        out = self.ok("diagnose")
        for line in (r"PASS\s+hotfix", r"PASS\s+production\s+~/box2-stream matches ab97b31",
                     r"PASS\s+preflight\s+running revision", r"PASS\s+preflight 5e74895", r"PASS\s+broadcast",
                     r"PASS\s+metadata", r"PASS\s+time", r"INFO\s+show night\s+tonight is Wednesday"):
            self.assertRegex(out, line)
        self.assertIn("READY.", out)
        self.assertNotIn("NOT READY", out)
        self.assertEqual({k: v for k, v in self.snapshot(*roots).items() if not k.endswith("status.json")},
                         {k: v for k, v in before.items() if not k.endswith("status.json")})

        # Each condition below makes it NOT READY on its own.
        (self.prod / "box2_capture.py").write_text("# drifted\n")
        code, out = self.p1("diagnose")
        self.assertEqual(code, 1)
        self.assertIn("box2_capture.py: differs", out)
        (self.prod / "box2_capture.py").write_text("# box2_capture.py before\n")
        self.clock = utc_for_new_york("2026-12-09", "19:45")
        code, out = self.p1("diagnose")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"FAIL\s+time")
        self.clock = AFTERNOON
        (self.w.root / "stub" / "active-box2-stream.service").write_text("failed\n")
        code, out = self.p1("diagnose")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"FAIL\s+broadcast\s+service NOT active")
        (self.w.root / "stub" / "active-box2-stream.service").write_text("active\n")
        code, out = self.p1("diagnose", P1_TEST_PREFLIGHT_FAIL="after")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"FAIL\s+preflight 5e74895")
        (self.paths.hotfix / "stage_director" / "extra.py").write_text("# not in the hotfix\n")
        code, out = self.p1("diagnose")
        self.assertEqual(code, 1)
        self.assertIn("local changes or extra files", out)

    def test_full_procedure_then_rollback_restores_files_and_metadata(self):
        meta_before = (self.prod / "INSTALLED_FROM.txt").read_bytes()
        owner_before = {f: sha(self.prod / f) for f in p1.OWNER_FILES}
        self.ok("fetch-hotfix")
        code, out = self.p1("preserve")
        self.assertEqual(code, 1, out)  # no camera-preset record and no screenshot confirmation
        self.assertRegex(out, r"FAIL\s+camera presets")
        out = self.ok("preserve", "--presets-screenshot")
        archives = sorted(self.rec.glob("box2-stream-before-*.tar.gz"))
        self.assertEqual(len(archives), 2, "every preserve keeps its own archive")
        self.assertEqual(stat.S_IMODE(archives[-1].stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.rec.stat().st_mode), 0o700)
        import tarfile
        with tarfile.open(archives[-1]) as tar:
            names = tar.getnames()
        self.assertIn("box2-stream/config.json", names)
        self.assertIn("box2-stream/INSTALLED_FROM.txt", names)
        self.assertIn(".config/systemd/user/box2-stream.service", names)
        self.assertFalse([n for n in names if "/clips/" in n], "recordings are never archived")
        self.assertEqual(self.state(), "preserved")

        out = self.ok("stage")
        self.assertIn("box2-stage-evidence-20261209T190000Z", out)
        restarts = self.restarts()
        out = self.ok("install")
        self.assertTrue(self.matches("5e74895"))
        self.assertIn(self.w.c, (self.prod / "INSTALLED_FROM.txt").read_text().splitlines()[0])
        self.assertEqual(self.restarts(), restarts, "install must not restart the broadcast")
        self.assertEqual(self.svc.running, "before")
        for name in ("installer exit", "backup named", "installer preflight", "no restart", "files", "metadata",
                     "preflight", "backup verified", "owner files", "broadcast"):
            self.assertRegex(out, rf"PASS\s+{re.escape(name)}\s")

        out = self.ok("restart")
        self.assertEqual(self.svc.running, "after")
        self.assertRegex(out, r"PASS\s+broadcast\s+live for \d+ s; speed over the last 60 s 1.000")
        self.assertEqual(self.state(), "restarted")

        out = self.ok("rollback")
        self.assertTrue(self.matches("ab97b31"))
        self.assertFalse((self.prod / "box2_showstart.py").exists())
        self.assertEqual((self.prod / "INSTALLED_FROM.txt").read_bytes(), meta_before)
        self.assertEqual({f: sha(self.prod / f) for f in p1.OWNER_FILES}, owner_before)
        self.assertEqual(self.svc.running, "before")
        self.assertIn("run `box2-stream auto` yourself", out)  # a standby the old code would hold
        kept = list((self.prod / ".backup").glob("*-p1-rollback-replaced"))
        self.assertEqual(len(kept), 1)
        self.assertTrue((kept[0] / "box2_showstart.py").exists(), "what a rollback replaces is kept")
        self.assertIn(self.w.c, (kept[0] / "INSTALLED_FROM.txt").read_text())
        self.assertTrue((self.prod / "clips" / "seg_0001.ts").exists())
        self.assertEqual(self.state(), "rolled_back")
        log = [json.loads(ln) for ln in (self.rec / "checkpoints.jsonl").read_text().splitlines()]
        self.assertEqual([(r["command"], r["result"]) for r in log],
                         [("fetch-hotfix", "PASS"), ("preserve", "FAIL"), ("preserve", "PASS"), ("stage", "PASS"),
                          ("install", "STARTED"), ("install", "PASS"), ("restart", "PASS"),
                          ("rollback", "STARTED"), ("rollback", "PASS")])

    def test_checkpoints_run_in_order(self):
        for command, needs in (("install", "stage"), ("restart", "install"), ("rollback", "nothing to roll back"),
                               ("stage", "preserve")):
            code, out = self.p1(command)
            self.assertEqual(code, 2, out)
            self.assertIn("REFUSED", out)
            self.assertIn(needs, out)
        self.assertTrue(self.matches("ab97b31"))
        self.assertEqual(self.restarts(), 0)

    def test_stage_needs_exit_zero_and_no_fail_line(self):
        self.ok("fetch-hotfix")
        self.ok("preserve", "--presets-screenshot")
        for how in ("fail", "rc1", "silent"):
            code, out = self.p1("stage", P1_TEST_STAGE=how)
            self.assertEqual(code, 1, (how, out))
            self.assertEqual(self.state(), "preserved")
        self.ok("stage")
        self.assertEqual(self.state(), "staged")

    def test_preserve_fails_without_logs_or_evidence(self):
        self.ok("fetch-hotfix")
        (self.w.root / "stub" / "journal").unlink()
        code, out = self.p1("preserve", "--presets-screenshot")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"FAIL\s+journal")
        self.assertEqual(self.state(), "hotfix")
        (self.w.root / "stub" / "journal").write_text("line\n")
        shutil.rmtree(self.home / "box2-p1-evidence-20261208T180000Z")
        code, out = self.p1("preserve", "--presets-screenshot")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"FAIL\s+Dec 7 evidence")

    def test_failed_preflight_undoes_the_install_without_restarting(self):
        meta_before = (self.prod / "INSTALLED_FROM.txt").read_bytes()
        self.ok("fetch-hotfix")
        self.ok("preserve", "--presets-screenshot")
        self.ok("stage")
        code, out = self.p1("install", P1_TEST_PREFLIGHT_FAIL="after")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"FAIL\s+installer preflight")
        self.assertIn("UNDONE from the preserve archive", out)
        self.assertTrue(self.matches("ab97b31"))
        self.assertFalse((self.prod / "box2_showstart.py").exists())
        self.assertEqual((self.prod / "INSTALLED_FROM.txt").read_bytes(), meta_before)
        self.assertEqual(self.restarts(), 0)
        self.assertEqual(self.state(), "staged")

    def test_rollback_respects_the_window_including_metadata(self):
        self.to_installed()
        self.ok("restart")
        meta_hotfix = (self.prod / "INSTALLED_FROM.txt").read_bytes()
        restarts = self.restarts()
        for day, hhmm in (("2026-12-09", "20:21"), ("2026-12-09", "21:00"), ("2026-12-10", "01:59"),
                          ("2026-12-10", "02:29")):
            self.clock = utc_for_new_york(day, hhmm)
            code, out = self.p1("rollback")
            self.assertEqual(code, 2, out)
            self.assertIn("Nothing was changed", out)
            self.assertTrue(self.matches("5e74895"))
            self.assertEqual((self.prod / "INSTALLED_FROM.txt").read_bytes(), meta_hotfix)
            self.assertEqual(self.restarts(), restarts)
        self.clock = utc_for_new_york("2026-12-10", "02:30")
        self.ok("rollback")
        self.assertTrue(self.matches("ab97b31"))

    def test_rollback_without_restart_when_the_hotfix_never_ran(self):
        self.to_installed()
        out = self.ok("rollback")
        self.assertIn("not needed: the broadcast never ran the hotfix", out)
        self.assertEqual(self.restarts(), 0)
        self.assertTrue(self.matches("ab97b31"))

    def test_rollback_uses_only_a_verified_source(self):
        self.to_installed()
        self.ok("restart")
        archive = sorted(self.rec.glob("box2-stream-before-*.tar.gz"))[-1]
        archive.write_bytes(archive.read_bytes()[:-100])  # damaged: the recorded SHA-256 no longer matches
        out = self.ok("rollback")
        self.assertIn("from the installer's backup", out)
        self.assertTrue(self.matches("ab97b31"))

    def test_rollback_touches_nothing_without_a_verified_source(self):
        self.to_installed()
        self.ok("restart")
        archive = sorted(self.rec.glob("box2-stream-before-*.tar.gz"))[-1]
        archive.write_bytes(b"damaged")
        backup = Path(p1.recorded_backup(p1.Records(self.paths)))
        (backup / "box2_stream.py").write_text("# damaged\n")
        before = self.snapshot(self.prod / "stage_director")
        restarts = self.restarts()
        code, out = self.p1("rollback")
        self.assertEqual(code, 1, out)
        self.assertIn("nothing was touched", out)
        self.assertTrue(self.matches("5e74895"))
        self.assertEqual(self.snapshot(self.prod / "stage_director"), before)
        self.assertEqual(self.restarts(), restarts)

    def test_restart_failure_is_reported_not_rolled_back(self):
        self.to_installed()
        self.svc.goes_live = False
        code, out = self.p1("restart")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"FAIL\s+broadcast\s+state starting")
        self.assertIn("p1_install.py rollback", out)
        self.assertTrue(self.matches("5e74895"), "a failed restart is reported; the owner decides")
        self.assertEqual(self.state(), "restart_failed")
        self.svc.goes_live = True
        self.ok("rollback")
        self.assertTrue(self.matches("ab97b31"))

    def test_stage_and_install_refuse_when_settings_changed_since_preserve(self):
        self.ok("fetch-hotfix")
        self.ok("preserve", "--presets-screenshot")
        original = (self.prod / "ticker.json").read_bytes()
        (self.prod / "ticker.json").write_text('{"changed": true}\n')
        code, out = self.p1("stage")
        self.assertEqual(code, 2, out)
        self.assertIn("changed since preserve", out)
        (self.prod / "ticker.json").write_bytes(original)
        self.ok("stage")
        (self.prod / "ticker.json").write_text('{"changed": true}\n')
        code, out = self.p1("install")
        self.assertEqual(code, 2, out)
        self.assertIn("changed since preserve", out)
        self.assertTrue(self.matches("ab97b31"))

    def test_constants_match_the_installer_lists(self):
        runtime, refs = p1.installer_lists(self.paths.tools.parent / "product" / "tools" / "jetson" /
                                           "install_service.sh")
        self.assertNotIn("box2_showstart.py", runtime)  # the deployed revision's installer
        self.assertEqual(refs, p1.REFERENCE_FILES)
        self.assertEqual(len(p1.RUNTIME_FILES), 18)
        self.assertEqual(p1.BEFORE.count, 34)
        self.assertEqual(p1.AFTER.count, 35)
        real = REPO / p1.BEFORE.rel
        self.assertEqual(hashlib.sha256(real.read_bytes()).hexdigest(), p1.BEFORE.sha256)
        self.assertEqual(hashlib.sha256((REPO / p1.AFTER.rel).read_bytes()).hexdigest(), p1.AFTER.sha256)
        self.assertEqual(hashlib.sha256((REPO / p1.BUNDLE_REL).read_bytes()).hexdigest(), p1.BUNDLE_SHA256)
        real_paths = p1.Paths(home=self.home, tools=REPO, hotfix=self.home / "x")
        self.assertEqual(len(p1.load_manifest(real_paths, p1.BEFORE)), 34)
        self.assertEqual(len(p1.load_manifest(real_paths, p1.AFTER)), 35)


if __name__ == "__main__":
    unittest.main()
