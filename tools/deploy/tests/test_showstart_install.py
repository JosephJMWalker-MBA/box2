"""p1_install.py --target show-start: the Issue #14 fix alone (c74ccbb on ab97b31), through the same guarded,
fail-closed checkpoints as the P1 hotfix, with its own records, worktree, bundle and manifests.

The synthetic history is shaped like the real one: deployed A <- show-start B, where B adds box2_showstart.py
and changes box2_stream.py, and the installed file lists equal the P1 hotfix's (as install_service.sh is the
same at c74ccbb and 5e74895). The fake broadcast reports what each revision really reports: ab97b31 neither
`show` nor `frame_clock`, c74ccbb `show` only, and no `speed_60s`. Nothing here touches the machine's services.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tools.deploy.tests import test_p1_install as base

p1 = base.p1
GIT, sh, sha = base.GIT, base.sh, base.sha
REPO = base.REPO
SHOW_REF = "refs/heads/i14-hotfix-ab97b31"


class ShowStartWorld(base.World):
    def __init__(self, root: Path):  # noqa: D401 - a different history from the base World
        self.root = root
        product, tools, home, stub, bindir = (root / n for n in ("product", "tools", "home", "stub", "bin"))
        for d in (product, tools, home, stub, bindir):
            d.mkdir()
        before_runtime = [f for f in p1.RUNTIME_FILES if f != "box2_showstart.py"]
        sh(GIT + ["init", "-q", str(product)])
        base.write_version(product, "before", before_runtime)
        (product / ".gitignore").write_text("__pycache__/\n")
        sh(GIT + ["add", "-A"], cwd=product)
        sh(GIT + ["commit", "-qm", "deployed"], cwd=product)
        self.a = sh(GIT + ["rev-parse", "HEAD"], cwd=product).strip()
        before_manifest = base.manifest_text(product, before_runtime)
        sh(GIT + ["checkout", "-qb", "i14-hotfix-ab97b31"], cwd=product)
        base.write_version(product, "showstart", list(p1.RUNTIME_FILES))
        sh(GIT + ["add", "-A"], cwd=product)
        sh(GIT + ["commit", "-qm", "issue 14 show start"], cwd=product)
        self.b = sh(GIT + ["rev-parse", "HEAD"], cwd=product).strip()
        after_manifest = base.manifest_text(product, list(p1.RUNTIME_FILES))
        bundle = root / "issue14-hotfix.bundle"
        sh(GIT + ["bundle", "create", str(bundle), f"{self.a}..i14-hotfix-ab97b31"], cwd=product)
        sh(GIT + ["checkout", "-q", "main"], cwd=product)

        sh(GIT + ["init", "-q", str(tools)])
        sh(GIT + ["fetch", "-q", str(product), "main"], cwd=tools)
        sh(GIT + ["checkout", "-qb", "tools", "FETCH_HEAD"], cwd=tools)
        p1docs, i14docs = tools / "docs" / "hotfix" / "p1", tools / "docs" / "hotfix" / "issue14"
        p1docs.mkdir(parents=True)
        i14docs.mkdir(parents=True)
        (p1docs / "expected-before-ab97b31.sha256").write_text(before_manifest)
        (i14docs / "expected-after-c74ccbb.sha256").write_text(after_manifest)
        shutil.copy2(bundle, i14docs / "issue14-hotfix.bundle")
        sh(GIT + ["add", "-A"], cwd=tools)
        sh(GIT + ["commit", "-qm", "tools"], cwd=tools)
        self.before_sha = sha(p1docs / "expected-before-ab97b31.sha256")
        self.after_sha = sha(i14docs / "expected-after-c74ccbb.sha256")
        self.bundle_sha = sha(i14docs / "issue14-hotfix.bundle")
        self.before_count = len([ln for ln in before_manifest.splitlines() if not ln.startswith("#")])
        self.after_count = len([ln for ln in after_manifest.splitlines() if not ln.startswith("#")])

        for name, body in base.STUBS.items():
            (bindir / name).write_text(body)
            os.chmod(bindir / name, 0o755)
        (stub / "pid").write_text("4242\n")
        (stub / "active-box2-stream.service").write_text("active\n")
        (stub / "journal").write_text("2026-12-11T21:00:00-0500 jetson box2[1]: live\n" * 3)
        with self.env():
            sh(["bash", str(product / "tools" / "jetson" / "install_service.sh")], cwd=product, env=os.environ.copy())
        prod = home / "box2-stream"
        (prod / "state.json").write_text(json.dumps({"view": "standby"}))
        (prod / "audit.jsonl").write_text('{"event": "x"}\n')
        (prod / "clips").mkdir()
        (prod / "clips" / "seg_0001.ts").write_bytes(b"\0" * 1024)
        (home / "box2-i14-evidence-20261212T171548Z").mkdir()


class ShowStartService(base.FakeService):
    """c74ccbb reports `show` (the show-start watch), never `frame_clock` or `speed_60s`."""

    def __init__(self, world, code_reports=None):
        super().__init__(world)
        self.code_reports = code_reports

    def tick(self) -> None:
        n = self.restarts()
        if n != self.seen:
            self.seen = n
            text = (self.prod / "box2_stream.py").read_text()
            self.running = "showstart" if 'VERSION = "showstart"' in text else "before"
        st = {"state": "live" if self.goes_live else "starting", "since": "now", "restarts": 0}
        if self.running == "showstart":
            st.update(self.code_reports or {"show": {"window_open": False, "verified": False}})
        p = self.prod / "status.json"
        p.write_text(json.dumps(st))
        now = time.time()
        os.utime(p, (now, now))


class ShowStartInstallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = Path(tempfile.mkdtemp(prefix="showstart-install-template-"))
        cls.world_t = ShowStartWorld(cls.template)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.template, ignore_errors=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="showstart-install-"))
        root = self.tmp / "w"
        shutil.copytree(self.template, root, symlinks=True)
        self.w = ShowStartWorld.__new__(ShowStartWorld)
        self.w.__dict__.update(self.world_t.__dict__)
        self.w.root = root
        self.home = root / "home"
        self.prod = self.home / "box2-stream"
        self.rec = self.home / "box2-showstart-install"
        self.svc = ShowStartService(self.w)
        self.svc.tick()
        self.clock = base.AFTERNOON
        self.paths = p1.Paths(home=self.home, tools=root / "tools", hotfix=self.home / "box2-showstart-hotfix")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def target(self) -> "p1.Target":
        real = p1.TARGETS["show-start"]
        return p1.Target(real.name, real.title, self.w.b, (self.w.b, self.w.a), real.chain_text, real.bundle_rel,
                         self.w.bundle_sha, real.bundle_ref,
                         p1.Manifest(real.after.rel, self.w.after_sha, self.w.after_count, "c74ccbb"),
                         real.records_dir, real.hotfix_dir, real.reports_speed, real.evidence_globs, real.runbook,
                         real.marker)

    def run_tool(self, *argv, **env):
        before = p1.Manifest(p1.BEFORE.rel, self.w.before_sha, self.w.before_count, "ab97b31")
        out = io.StringIO()
        self.svc.tick()
        saved = {k: getattr(p1, k) for k in ("TARGET", "HOTFIX_COMMIT", "HOTFIX_CHAIN", "BUNDLE_REL",
                                              "BUNDLE_SHA256", "BUNDLE_REF", "AFTER", "NEXT")}
        try:
            with self.w.env(**env), \
                    mock.patch.dict(p1.TARGETS, {"show-start": self.target()}), \
                    mock.patch.object(p1, "DEPLOYED_COMMIT", self.w.a), \
                    mock.patch.object(p1, "BEFORE", before), \
                    mock.patch.object(p1.Paths, "from_env", return_value=self.paths), \
                    mock.patch.object(p1, "_now", lambda: self.clock), \
                    mock.patch.object(p1, "_sleep", self.svc.sleep), \
                    mock.patch.object(p1, "_monotonic", self.svc.monotonic), \
                    mock.patch.object(p1.os, "geteuid", lambda: 1000), \
                    contextlib.redirect_stdout(out):
                code = p1.main(list(argv) + ["--target", "show-start"])
        finally:
            for k, v in saved.items():        # the P1 tests in the same process keep their pinned facts
                setattr(p1, k, v)
        return code, out.getvalue()

    def ok(self, *argv, **env):
        code, out = self.run_tool(*argv, **env)
        self.assertEqual(code, 0, out)
        return out

    def matches(self, label: str) -> bool:
        saved = {k: getattr(p1, k) for k in ("TARGET", "AFTER")}
        try:
            with mock.patch.object(p1, "BEFORE", p1.Manifest(p1.BEFORE.rel, self.w.before_sha,
                                                             self.w.before_count, "ab97b31")):
                p1.TARGET, p1.AFTER = self.target(), self.target().after
                return p1.production_matches(self.paths)[0] == label
        finally:
            for k, v in saved.items():
                setattr(p1, k, v)

    def state(self) -> str:
        return [json.loads(ln) for ln in (self.rec / "checkpoints.jsonl").read_text().splitlines()][-1].get(
            "state") or ""

    # ------------------------------------------------------------------------------------------ tests
    def test_full_procedure_then_rollback_with_its_own_records(self):
        meta_before = (self.prod / "INSTALLED_FROM.txt").read_bytes()
        owner_before = {f: sha(self.prod / f) for f in p1.OWNER_FILES}
        out = self.ok("fetch-hotfix")
        self.assertIn("c74ccbb <- ab97b31", out)
        self.assertIn("SHOW_START_INSTALL.md, CP2", out)               # the next step names the track's runbook
        code, out = self.run_tool("preserve")
        self.assertEqual(code, 1, out)                                 # no preset record, no screenshot
        self.assertRegex(out, r"FAIL\s+camera presets")
        self.assertRegex(out, r"PASS\s+evidence\s+~/box2-i14-evidence-")
        self.ok("preserve", "--presets-screenshot")
        self.ok("stage")
        restarts = self.svc.restarts()
        out = self.ok("install")
        self.assertTrue(self.matches("c74ccbb"))
        self.assertIn(self.w.b, (self.prod / "INSTALLED_FROM.txt").read_text().splitlines()[0])
        self.assertEqual(self.svc.restarts(), restarts, "install must not restart the broadcast")
        self.assertRegex(out, r"PASS\s+files\s+all \d+ files match c74ccbb")

        out = self.ok("restart")
        self.assertEqual(self.svc.running, "showstart")
        self.assertRegex(out, r"PASS\s+broadcast\s+live for \d+ s on the show-start fix")
        self.assertIn("The broadcast runs c74ccbb", out)

        out = self.ok("rollback")
        self.assertTrue(self.matches("ab97b31"))
        self.assertFalse((self.prod / "box2_showstart.py").exists())
        self.assertEqual((self.prod / "INSTALLED_FROM.txt").read_bytes(), meta_before)
        self.assertEqual({f: sha(self.prod / f) for f in p1.OWNER_FILES}, owner_before)
        self.assertEqual(self.svc.running, "before")
        self.assertTrue((self.prod / "clips" / "seg_0001.ts").exists())
        log = [json.loads(ln) for ln in (self.rec / "checkpoints.jsonl").read_text().splitlines()]
        self.assertEqual([(r["command"], r["result"]) for r in log],
                         [("fetch-hotfix", "PASS"), ("preserve", "FAIL"), ("preserve", "PASS"), ("stage", "PASS"),
                          ("install", "STARTED"), ("install", "PASS"), ("restart", "PASS"),
                          ("rollback", "STARTED"), ("rollback", "PASS")])
        self.assertFalse((self.home / "box2-p1-install" / "checkpoints.jsonl").exists(),
                         "the P1 records are never written by the show-start track")

    def test_restart_fails_if_the_new_process_is_not_the_show_start_code(self):
        self.ok("fetch-hotfix")
        self.ok("preserve", "--presets-screenshot")
        self.ok("stage")
        self.ok("install")
        # A process that reports the frame clock is the P1 code, not c74ccbb; one with no `show` is ab97b31.
        for reports in ({"show": {}, "frame_clock": {"rendered": 1}}, {}):
            with self.subTest(reports=sorted(reports)):
                self.svc.code_reports = reports or {"other": 1}
                code, out = self.run_tool("restart")
                self.assertEqual(code, 1, out)
                self.assertRegex(out, r"FAIL\s+broadcast")
        self.svc.code_reports = None
        self.ok("restart")

    def test_rollback_and_install_respect_the_window(self):
        self.ok("fetch-hotfix")
        self.ok("preserve", "--presets-screenshot")
        self.ok("stage")
        for hhmm in ("19:31", "21:00", "01:59"):
            self.clock = base.utc_for_new_york("2026-12-09", hhmm)
            code, out = self.run_tool("install")
            self.assertEqual(code, 2, out)
            self.assertIn("REFUSED", out)
        self.clock = base.AFTERNOON
        self.ok("install")
        meta_installed = (self.prod / "INSTALLED_FROM.txt").read_bytes()
        for hhmm in ("20:21", "21:00", "02:29"):
            self.clock = base.utc_for_new_york("2026-12-09", hhmm)
            code, out = self.run_tool("rollback")
            self.assertEqual(code, 2, out)
            self.assertEqual((self.prod / "INSTALLED_FROM.txt").read_bytes(), meta_installed)
            self.assertTrue(self.matches("c74ccbb"))
        self.clock = base.utc_for_new_york("2026-12-10", "02:30")
        self.ok("rollback")
        self.assertTrue(self.matches("ab97b31"))

    def test_a_p1_worktree_or_missing_capture_is_refused(self):
        # The P1 hotfix checked out where the show-start worktree belongs: wrong commit, refused.
        sh(GIT + ["worktree", "add", "--detach", str(self.home / "box2-showstart-hotfix"), self.w.a],
           cwd=self.w.root / "product")
        code, out = self.run_tool("fetch-hotfix")
        self.assertEqual(code, 1, out)
        self.assertIn("not", out)
        shutil.rmtree(self.home / "box2-showstart-hotfix")
        subprocess.run(GIT + ["worktree", "prune"], cwd=self.w.root / "product", capture_output=True)
        self.ok("fetch-hotfix")
        shutil.rmtree(self.home / "box2-i14-evidence-20261212T171548Z")
        code, out = self.run_tool("preserve", "--presets-screenshot")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"FAIL\s+evidence\s+no capture folder")

    def test_the_presets_record_kept_for_p1_is_accepted_and_named(self):
        p1rec = self.home / "box2-p1-install"
        p1rec.mkdir(mode=0o700)
        (p1rec / "camera-presets-before.json").write_text("{}")
        self.ok("fetch-hotfix")
        out = self.ok("preserve")
        self.assertRegex(out, r"PASS\s+camera presets\s+~/box2-p1-install/camera-presets-before.json")

    def test_diagnose_reads_only_and_names_the_track(self):
        roots = (self.home, self.w.root / "tools", self.w.root / "product")
        def snap():
            return {k: v for k, v in base.P1InstallTest.snapshot(self, *roots).items() if not k.endswith("status.json")}
        before = snap()
        code, out = self.run_tool("diagnose")
        self.assertEqual(code, 1, out)                       # the worktree does not exist yet
        self.assertIn("--target show-start", out)
        self.assertIn("not the show-start fix", out)        # ab97b31 is running: no `show` block
        self.assertFalse(self.rec.exists(), "diagnose must not create the records folder")
        self.assertEqual(snap(), before)


class RealShowStartPinsTest(unittest.TestCase):
    """The pinned facts for the real show-start track match the files in the repository."""

    def test_bundle_manifest_and_chain(self):
        t = p1.TARGETS["show-start"]
        self.assertEqual(sha(REPO / t.bundle_rel), t.bundle_sha256)
        self.assertEqual(sha(REPO / t.after.rel), t.after.sha256)
        heads = sh(["git", "bundle", "list-heads", str(REPO / t.bundle_rel)]).split()
        self.assertEqual(heads, [t.commit, t.bundle_ref])
        self.assertEqual(t.chain, (p1.ISSUE14_COMMIT, p1.DEPLOYED_COMMIT))
        real = p1.Paths(home=Path(tempfile.gettempdir()), tools=REPO, hotfix=Path("/nonexistent"))
        after = dict(p1.load_manifest(real, t.after))
        hotfix = dict(p1.load_manifest(real, p1.TARGETS["p1"].after))
        self.assertEqual(len(after), 35)
        self.assertEqual(sorted(k for k in after if after[k] != hotfix.get(k)), ["box2_stream.py"])

    def test_the_default_track_is_unchanged(self):
        t = p1.TARGETS["p1"]
        self.assertEqual((t.commit, t.after.label, t.records_dir, t.hotfix_dir),
                         (p1.HOTFIX_COMMIT, "5e74895", "box2-p1-install", "box2-p1-hotfix"))
        self.assertEqual(p1.next_steps(t)["new"], "CP1  python3 ~/box2-p1/tools/deploy/p1_install.py fetch-hotfix")


if __name__ == "__main__":
    unittest.main()
