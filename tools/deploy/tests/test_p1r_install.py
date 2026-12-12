"""p1_install.py --target p1r: the P1 revision, installed on top of the show-start fix (c74ccbb) and rolled back
to it, through the same guarded, fail-closed checkpoints as the other tracks.

The synthetic history is shaped like the real one: deployed A <- show-start B <- hotfix C <- revision D, where B
adds box2_showstart.py and changes box2_stream.py, and C and D change box2_stream.py only. Production starts on
B, installed by its own installer, so INSTALLED_FROM.txt names B. The fake broadcast reports what each revision
really reports: B `show` only; C `show` and `frame_clock`; D those plus `p1_timing`. Nothing here touches the
machine's services.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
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
P1R_REF = "refs/heads/p1r-revision"
WINDOWS = ("TARGET", "HOTFIX_COMMIT", "HOTFIX_CHAIN", "BUNDLE_REL", "BUNDLE_SHA256", "BUNDLE_REF", "AFTER", "NEXT",
           "BEFORE")


def set_stream(product: Path, version: str) -> None:
    (product / "tools" / "jetson" / "box2_stream.py").write_text(base.STUB_PROGRAM.format(version=version))


def count(text: str) -> int:
    return len([ln for ln in text.splitlines() if not ln.startswith("#")])


class P1RWorld(base.World):
    def __init__(self, root: Path):  # noqa: D401 - a different history from the base World
        self.root = root
        product, tools, home, stub, bindir = (root / n for n in ("product", "tools", "home", "stub", "bin"))
        for d in (product, tools, home, stub, bindir):
            d.mkdir()
        runtime = list(p1.RUNTIME_FILES)
        before_runtime = [f for f in runtime if f != "box2_showstart.py"]
        sh(GIT + ["init", "-q", str(product)])
        base.write_version(product, "before", before_runtime)
        (product / ".gitignore").write_text("__pycache__/\n")
        sh(GIT + ["add", "-A"], cwd=product)
        sh(GIT + ["commit", "-qm", "deployed"], cwd=product)
        self.a = sh(GIT + ["rev-parse", "HEAD"], cwd=product).strip()
        ab_manifest = base.manifest_text(product, before_runtime)
        sh(GIT + ["checkout", "-qb", "p1r-revision"], cwd=product)
        base.write_version(product, "showstart", runtime)
        sh(GIT + ["add", "-A"], cwd=product)
        sh(GIT + ["commit", "-qm", "issue 14 show start"], cwd=product)
        self.b = sh(GIT + ["rev-parse", "HEAD"], cwd=product).strip()
        b_manifest = base.manifest_text(product, runtime)
        set_stream(product, "hotfix")
        sh(GIT + ["commit", "-qam", "p1 hotfix"], cwd=product)
        self.c = sh(GIT + ["rev-parse", "HEAD"], cwd=product).strip()
        set_stream(product, "p1r")
        sh(GIT + ["commit", "-qam", "p1 revision"], cwd=product)
        self.d = sh(GIT + ["rev-parse", "HEAD"], cwd=product).strip()
        d_manifest = base.manifest_text(product, runtime)
        bundle = root / "p1r-revision.bundle"
        sh(GIT + ["bundle", "create", str(bundle), f"{self.a}..p1r-revision"], cwd=product)

        sh(GIT + ["init", "-q", str(tools)])
        sh(GIT + ["fetch", "-q", str(product), "main"], cwd=tools)
        sh(GIT + ["checkout", "-qb", "tools", "FETCH_HEAD"], cwd=tools)
        docs = {n: tools / "docs" / "hotfix" / n for n in ("p1", "issue14", "p1r")}
        for d in docs.values():
            d.mkdir(parents=True)
        (docs["p1"] / "expected-before-ab97b31.sha256").write_text(ab_manifest)
        (docs["issue14"] / "expected-after-c74ccbb.sha256").write_text(b_manifest)
        (docs["p1r"] / "expected-after-p1r.sha256").write_text(d_manifest)
        shutil.copy2(bundle, docs["p1r"] / "p1r-revision.bundle")
        sh(GIT + ["add", "-A"], cwd=tools)
        sh(GIT + ["commit", "-qm", "tools"], cwd=tools)
        self.ab_sha, self.ab_count = sha(docs["p1"] / "expected-before-ab97b31.sha256"), count(ab_manifest)
        self.b_sha, self.b_count = sha(docs["issue14"] / "expected-after-c74ccbb.sha256"), count(b_manifest)
        self.d_sha, self.d_count = sha(docs["p1r"] / "expected-after-p1r.sha256"), count(d_manifest)
        self.bundle_sha = sha(docs["p1r"] / "p1r-revision.bundle")

        for name, body in base.STUBS.items():
            (bindir / name).write_text(body)
            os.chmod(bindir / name, 0o755)
        (stub / "pid").write_text("4242\n")
        (stub / "active-box2-stream.service").write_text("active\n")
        (stub / "journal").write_text("2026-12-13T14:00:00-0500 jetson box2[1]: live\n" * 3)
        # Production is the show-start fix, installed by its own installer (INSTALLED_FROM.txt names B).
        sh(GIT + ["checkout", "-q", self.b], cwd=product)
        with self.env():
            sh(["bash", str(product / "tools" / "jetson" / "install_service.sh")], cwd=product, env=os.environ.copy())
        sh(GIT + ["checkout", "-q", "main"], cwd=product)
        prod = home / "box2-stream"
        (prod / "state.json").write_text(json.dumps({"view": "standby"}))
        (prod / "audit.jsonl").write_text('{"event": "x"}\n')
        (prod / "clips").mkdir()
        (prod / "clips" / "seg_0001.ts").write_bytes(b"\0" * 1024)
        (home / "box2-p1-evidence-20261212T171329Z").mkdir()


class P1RService(base.FakeService):
    """B reports `show`; C adds `frame_clock`; D adds `p1_timing` too. C and D report `speed_60s`."""

    def __init__(self, world, code_reports=None):
        super().__init__(world)
        self.running = "showstart"
        self.code_reports = code_reports

    def tick(self) -> None:
        n = self.restarts()
        if n != self.seen:
            self.seen = n
            text = (self.prod / "box2_stream.py").read_text()
            self.running = next((v for v in ("p1r", "hotfix", "showstart", "before")
                                 if f'VERSION = "{v}"' in text), "before")
        st = {"state": "live" if self.goes_live else "starting", "since": "now", "restarts": 0}
        if self.running in ("showstart", "hotfix", "p1r"):
            st["show"] = {"window_open": False, "verified": False}
        if self.running in ("hotfix", "p1r"):
            st.update(speed_60s=1.0, frame_clock={"rendered": 900, "repeated": 2, "resets": 0, "mode": "audio"},
                      audio_health={"mic_chunks_dropped": 0, "mic_underruns": 0})
        if self.running == "p1r":
            st.update(self.code_reports if self.code_reports is not None else
                      {"p1_timing": {"startup": {"encoder_spawned": 0.05}, "counters": {}}})
        p = self.prod / "status.json"
        p.write_text(json.dumps(st))
        now = time.time()
        os.utime(p, (now, now))


class P1RInstallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = Path(tempfile.mkdtemp(prefix="p1r-install-template-"))
        cls.world_t = P1RWorld(cls.template)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.template, ignore_errors=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="p1r-install-"))
        root = self.tmp / "w"
        shutil.copytree(self.template, root, symlinks=True)
        self.w = P1RWorld.__new__(P1RWorld)
        self.w.__dict__.update(self.world_t.__dict__)
        self.w.root = root
        self.home = root / "home"
        self.prod = self.home / "box2-stream"
        self.rec = self.home / "box2-p1r-install"
        self.svc = P1RService(self.w)
        self.svc.tick()
        self.clock = base.AFTERNOON
        self.paths = p1.Paths(home=self.home, tools=root / "tools", hotfix=self.home / "box2-p1r-hotfix")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    # ------------------------------------------------------------------------------------------ helpers
    def ab_manifest(self) -> "p1.Manifest":
        return p1.Manifest(p1.BEFORE_AB97B31.rel, self.w.ab_sha, self.w.ab_count, "ab97b31")

    def c74_manifest(self) -> "p1.Manifest":
        return p1.Manifest(p1.TARGETS["show-start"].after.rel, self.w.b_sha, self.w.b_count, "c74ccbb")

    def target(self) -> "p1.Target":
        real = p1.TARGETS["p1r"]
        return p1.Target(real.name, real.title, self.w.d, (self.w.d, self.w.c, self.w.b, self.w.a), real.chain_text,
                         real.bundle_rel, self.w.bundle_sha, real.bundle_ref,
                         p1.Manifest(real.after.rel, self.w.d_sha, self.w.d_count, "P1R"),
                         real.records_dir, real.hotfix_dir, real.reports_speed, real.evidence_globs, real.runbook,
                         real.marker, self.c74_manifest(), self.w.b)

    def showstart_target(self) -> "p1.Target":
        real = p1.TARGETS["show-start"]
        return p1.Target(real.name, real.title, self.w.b, (self.w.b, self.w.a), real.chain_text, real.bundle_rel,
                         "0" * 64, real.bundle_ref, self.c74_manifest(), real.records_dir, real.hotfix_dir,
                         real.reports_speed, real.evidence_globs, real.runbook, real.marker)

    def run_tool(self, *argv, target="p1r", **env):
        out = io.StringIO()
        self.svc.tick()
        saved = {k: getattr(p1, k) for k in WINDOWS}
        try:
            with self.w.env(**env), \
                    mock.patch.dict(p1.TARGETS, {"p1r": self.target(), "show-start": self.showstart_target()}), \
                    mock.patch.object(p1, "DEPLOYED_COMMIT", self.w.a), \
                    mock.patch.object(p1, "BEFORE", self.ab_manifest()), \
                    mock.patch.object(p1, "BEFORE_AB97B31", self.ab_manifest()), \
                    mock.patch.object(p1.Paths, "from_env", return_value=self.paths), \
                    mock.patch.object(p1, "_now", lambda: self.clock), \
                    mock.patch.object(p1, "_sleep", self.svc.sleep), \
                    mock.patch.object(p1, "_monotonic", self.svc.monotonic), \
                    mock.patch.object(p1.os, "geteuid", lambda: 1000), \
                    contextlib.redirect_stdout(out):
                code = p1.main(list(argv) + ["--target", target])
        finally:
            for k, v in saved.items():        # the other tracks' tests in the same process keep their facts
                setattr(p1, k, v)
        return code, out.getvalue()

    def ok(self, *argv, **kw):
        code, out = self.run_tool(*argv, **kw)
        self.assertEqual(code, 0, out)
        return out

    def matches(self, label: str) -> bool:
        saved = {k: getattr(p1, k) for k in WINDOWS}
        try:
            with mock.patch.dict(p1.TARGETS, {"p1r": self.target()}), \
                    mock.patch.object(p1, "BEFORE_AB97B31", self.ab_manifest()):
                p1.TARGET, p1.AFTER, p1.BEFORE = self.target(), self.target().after, self.c74_manifest()
                return p1.production_matches(self.paths)[0] == label
        finally:
            for k, v in saved.items():
                setattr(p1, k, v)

    def prepare(self):
        self.ok("fetch-hotfix")
        self.ok("preserve", "--presets-screenshot")
        self.ok("stage")

    def put_production_on_ab97b31(self):
        product = self.w.root / "product"
        sh(GIT + ["checkout", "-q", self.w.a], cwd=product)
        (self.prod / "box2_showstart.py").unlink()
        with self.w.env():
            sh(["bash", str(product / "tools" / "jetson" / "install_service.sh")], cwd=product, env=os.environ.copy())
        sh(GIT + ["checkout", "-q", "main"], cwd=product)

    # ------------------------------------------------------------------------------------------ tests
    def test_install_on_the_show_start_fix_then_rollback_keeps_it(self):
        self.assertTrue(self.matches("c74ccbb"))
        meta_before = (self.prod / "INSTALLED_FROM.txt").read_bytes()
        self.assertIn(self.w.b, meta_before.decode())
        owner_before = {f: sha(self.prod / f) for f in p1.OWNER_FILES}
        showstart_before = sha(self.prod / "box2_showstart.py")
        out = self.ok("fetch-hotfix")
        self.assertIn("P1R <- 5e74895 <- c74ccbb <- ab97b31", out)
        self.ok("preserve", "--presets-screenshot")
        out = self.ok("stage")
        restarts = self.svc.restarts()
        out = self.ok("install")
        self.assertTrue(self.matches("P1R"))
        self.assertIn(self.w.d, (self.prod / "INSTALLED_FROM.txt").read_text().splitlines()[0])
        self.assertEqual(self.svc.restarts(), restarts, "install must not restart the broadcast")
        self.assertRegex(out, r"PASS\s+files\s+all \d+ files match P1R")

        out = self.ok("restart")
        self.assertEqual(self.svc.running, "p1r")
        self.assertRegex(out, r"PASS\s+broadcast\s+live for \d+ s; speed over the last 60 s 1.000")
        self.assertIn("The broadcast runs P1R", out)
        self.assertIn("P1_REVISION_QUALIFICATION.md, CP7", out)

        out = self.ok("rollback")
        self.assertTrue(self.matches("c74ccbb"))
        self.assertRegex(out, r"PASS\s+files\s+c74ccbb restored and verified: .*box2_showstart.py kept")
        self.assertEqual(sha(self.prod / "box2_showstart.py"), showstart_before)
        self.assertEqual((self.prod / "INSTALLED_FROM.txt").read_bytes(), meta_before)
        self.assertEqual({f: sha(self.prod / f) for f in p1.OWNER_FILES}, owner_before)
        self.assertEqual(self.svc.running, "showstart")
        self.assertTrue((self.prod / "clips" / "seg_0001.ts").exists())
        self.assertIn("Production is c74ccbb again", out)
        log = [json.loads(ln) for ln in (self.rec / "checkpoints.jsonl").read_text().splitlines()]
        self.assertEqual([(r["command"], r["result"]) for r in log],
                         [("fetch-hotfix", "PASS"), ("preserve", "PASS"), ("stage", "PASS"),
                          ("install", "STARTED"), ("install", "PASS"), ("restart", "PASS"),
                          ("rollback", "STARTED"), ("rollback", "PASS")])
        for other in ("box2-p1-install", "box2-showstart-install"):
            self.assertFalse((self.home / other / "checkpoints.jsonl").exists(),
                             f"the {other} records are never written by the p1r track")

    def test_production_on_ab97b31_is_refused_with_the_order_named(self):
        self.put_production_on_ab97b31()
        code, out = self.run_tool("diagnose")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"FAIL\s+production\s+~/box2-stream matches neither revision \(production is "
                              r"ab97b31: install the show-start fix first")
        before = {f: sha(self.prod / f) for f in ("box2_stream.py", "INSTALLED_FROM.txt")}
        self.ok("fetch-hotfix")
        code, out = self.run_tool("preserve", "--presets-screenshot")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"FAIL\s+production\s+does not match c74ccbb")
        for step in ("stage", "install"):
            code, out = self.run_tool(step)
            self.assertNotEqual(code, 0, out)
        self.assertFalse((self.prod / "box2_showstart.py").exists(), "nothing was installed")
        self.assertEqual({f: sha(self.prod / f) for f in before}, before)

    def test_restart_fails_unless_the_new_process_reports_the_revision_timing(self):
        self.prepare()
        self.ok("install")
        # The 5e74895 code reports the frame clock but no p1_timing: not the revision.
        self.svc.code_reports = {}
        code, out = self.run_tool("restart")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"FAIL\s+broadcast\s+.*P1 revision timing")
        self.svc.code_reports = None
        self.ok("restart")

    def test_install_and_rollback_respect_the_window_metadata_included(self):
        self.prepare()
        for hhmm in ("19:31", "21:00", "01:59"):
            self.clock = base.utc_for_new_york("2026-12-09", hhmm)
            code, out = self.run_tool("install")
            self.assertEqual(code, 2, out)
            self.assertIn("REFUSED", out)
            self.assertTrue(self.matches("c74ccbb"))
        self.clock = base.AFTERNOON
        self.ok("install")
        meta_installed = (self.prod / "INSTALLED_FROM.txt").read_bytes()
        for hhmm in ("20:21", "21:00", "02:29"):
            self.clock = base.utc_for_new_york("2026-12-09", hhmm)
            code, out = self.run_tool("rollback")
            self.assertEqual(code, 2, out)
            self.assertEqual((self.prod / "INSTALLED_FROM.txt").read_bytes(), meta_installed)
            self.assertTrue(self.matches("P1R"))
        self.clock = base.utc_for_new_york("2026-12-10", "02:30")
        self.ok("rollback")
        self.assertTrue(self.matches("c74ccbb"))

    def test_the_show_start_rollback_is_refused_while_the_revision_is_on_top(self):
        self.prepare()
        self.ok("install")
        ss = self.home / "box2-showstart-install"
        ss.mkdir(mode=0o700)
        (ss / "checkpoints.jsonl").write_text(json.dumps({"command": "restart", "result": "PASS",
                                                          "state": "restarted"}) + "\n")
        before = {f: sha(self.prod / f) for f in ("box2_stream.py", "box2_showstart.py", "INSTALLED_FROM.txt")}
        code, out = self.run_tool("rollback", target="show-start")
        self.assertEqual(code, 2, out)
        self.assertIn("the P1 revision is installed on top of the show-start fix", out)
        self.assertIn("rollback --target p1r", out)
        self.assertEqual({f: sha(self.prod / f) for f in before}, before)
        self.assertTrue(self.matches("P1R"))
        # Unreadable p1r records also refuse (fail closed).
        (self.rec / "checkpoints.jsonl").write_text("{damaged\n")
        code, out = self.run_tool("rollback", target="show-start")
        self.assertEqual(code, 2, out)
        self.assertIn("inconsistent on top of", out)

    def test_diagnose_reads_only_and_names_the_track(self):
        roots = (self.home, self.w.root / "tools", self.w.root / "product")

        def snap():
            return {k: v for k, v in base.P1InstallTest.snapshot(self, *roots).items() if not k.endswith("status.json")}
        before = snap()
        code, out = self.run_tool("diagnose")
        self.assertEqual(code, 1, out)                       # the worktree does not exist yet
        self.assertIn("--target p1r", out)
        self.assertRegex(out, r"PASS\s+production\s+~/box2-stream matches c74ccbb")
        self.assertRegex(out, r"PASS\s+metadata")
        self.assertFalse(self.rec.exists(), "diagnose must not create the records folder")
        self.assertEqual(snap(), before)


class RealP1RPinsTest(unittest.TestCase):
    """The pinned facts for the real p1r track match the files in the repository."""

    def test_bundle_manifests_and_chain(self):
        t = p1.TARGETS["p1r"]
        self.assertEqual(sha(REPO / t.bundle_rel), t.bundle_sha256)
        self.assertEqual(sha(REPO / t.after.rel), t.after.sha256)
        heads = sh(["git", "bundle", "list-heads", str(REPO / t.bundle_rel)]).split()
        self.assertEqual(heads, [t.commit, t.bundle_ref])
        self.assertEqual(t.chain, (t.commit, p1.HOTFIX_COMMIT, p1.ISSUE14_COMMIT, p1.DEPLOYED_COMMIT))
        self.assertIs(t.before, p1.TARGETS["show-start"].after)
        self.assertEqual(t.base_commit, p1.ISSUE14_COMMIT)
        real = p1.Paths(home=Path(tempfile.gettempdir()), tools=REPO, hotfix=Path("/nonexistent"))
        after = dict(p1.load_manifest(real, t.after))
        hotfix = dict(p1.load_manifest(real, p1.TARGETS["p1"].after))
        showstart = dict(p1.load_manifest(real, t.before))
        self.assertEqual(len(after), 35)
        self.assertEqual(sorted(k for k in after if after[k] != hotfix.get(k)), ["box2_stream.py"])
        self.assertEqual(sorted(k for k in after if after[k] != showstart.get(k)), ["box2_stream.py"])

    def test_the_bundle_commit_changes_only_box2_stream_py_on_5e74895(self):
        t = p1.TARGETS["p1r"]
        with tempfile.TemporaryDirectory(prefix="p1r-pins-") as tmp:
            clone = Path(tmp) / "c"
            # A shared clone holds ab97b31 (CI checks out the full history); the bundle needs it.
            sh(["git", "clone", "-q", "--no-checkout", "--shared", str(REPO), str(clone)])
            sh(["git", "fetch", "-q", str(REPO / t.bundle_rel), f"{t.bundle_ref}:{t.bundle_ref}"], cwd=clone)
            log = sh(["git", "log", "--format=%H", "-4", t.commit], cwd=clone).split()
            self.assertEqual(tuple(log), t.chain)
            changed = sh(["git", "diff", "--name-only", p1.HOTFIX_COMMIT, t.commit], cwd=clone).split()
            self.assertEqual([c for c in changed if not c.startswith(("tools/jetson/tests/", "tools/m0/"))],
                             ["tools/jetson/box2_stream.py"])

    def test_the_other_tracks_are_unchanged(self):
        t = p1.TARGETS["p1"]
        self.assertEqual((t.commit, t.after.label, t.records_dir, t.hotfix_dir, t.before),
                         (p1.HOTFIX_COMMIT, "5e74895", "box2-p1-install", "box2-p1-hotfix", None))
        s = p1.TARGETS["show-start"]
        self.assertEqual((s.commit, s.after.label, s.before, s.base_commit), (p1.ISSUE14_COMMIT, "c74ccbb", None, ""))


if __name__ == "__main__":
    unittest.main()
