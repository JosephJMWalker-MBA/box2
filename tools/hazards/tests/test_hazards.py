"""H1: the real installer's ROLLBACK.sh neutralized and restored byte for byte. H2/H4: the off-peak runner's
window, deadline, priority and INCOMPLETE result."""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from tools.hazards import legacy_rollback as H1
from tools.hazards import offpeak as OP
from tools.hazards import window as W
from tools.jetson.tests.test_m1_install import INSTALLER, _env

MORNING = datetime(2026, 12, 16, 10, 0, tzinfo=W.NY).timestamp()
SHOWTIME = datetime(2026, 12, 16, 21, 0, tzinfo=W.NY).timestamp()
LATE = datetime(2026, 12, 17, 2, 15, tzinfo=W.NY).timestamp()
SYNCED = lambda: None
UNSYNCED = lambda: "the system clock is not synchronized (NTPSynchronized=no)"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def quiet(fn, *a, **k):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*a, **k)
    return rc, out.getvalue() + err.getvalue()


class LegacyRollbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Two real installs: the second leaves a genuine unguarded ROLLBACK.sh in .backup/<stamp>/."""
        cls.prefix = Path(tempfile.mkdtemp(prefix="box2-h1-"))
        cls.box2 = cls.prefix / "box2-stream"
        run = lambda: subprocess.run(["bash", str(INSTALLER), "--prefix", str(cls.prefix), "--no-systemd"],
                                     capture_output=True, text=True, timeout=300, env=_env())
        first = run()
        assert first.returncode == 0, first.stdout + first.stderr
        (cls.box2 / "box2_stream.py").write_text("# previous production version\n")
        time.sleep(1.1)
        second = run()
        assert second.returncode == 0, second.stdout + second.stderr
        cls.pristine = cls.prefix.parent / (cls.prefix.name + "-pristine")
        shutil.copytree(cls.prefix, cls.pristine, symlinks=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.prefix, ignore_errors=True)
        shutil.rmtree(cls.pristine, ignore_errors=True)

    def setUp(self):
        shutil.rmtree(self.prefix)
        shutil.copytree(self.pristine, self.prefix, symlinks=True)
        self.backup = next((self.box2 / ".backup").iterdir())
        self.script = self.backup / "ROLLBACK.sh"
        self.original = sha(self.script)
        self.mode = stat.S_IMODE(self.script.stat().st_mode)

    def h1(self, *args, now=MORNING, synced=SYNCED):
        return quiet(H1.main, ["--box2", str(self.box2), *args], now=lambda: now, synced=synced)

    def test_scan_finds_the_unguarded_script_and_changes_nothing(self):
        rc, out = self.h1("scan")
        self.assertEqual(rc, 1)
        self.assertIn("unguarded", out)
        self.assertEqual(sha(self.script), self.original)

    def test_refusals_change_nothing(self):
        for kw, msg in (({"now": SHOWTIME}, "20:30-02:30"), ({"now": LATE}, "20:30-02:30"),
                        ({"synced": UNSYNCED}, "not synchronized")):
            rc, out = self.h1("quarantine", "--yes", **kw)
            self.assertEqual(rc, 3)
            self.assertIn(msg, out)
        rc, out = self.h1("quarantine")
        self.assertEqual((rc, "--yes" in out), (3, True))
        self.assertEqual(sha(self.script), self.original)
        self.assertEqual(sorted(p.name for p in self.backup.iterdir() if p.name.startswith("ROLLBACK")),
                         ["ROLLBACK.sh"])

    def test_quarantine_refuses_to_run_and_restore_brings_back_the_exact_original(self):
        rc, out = self.h1("quarantine", "--yes")
        self.assertEqual(rc, 0, out)
        saved = self.backup / H1.SAVED
        self.assertEqual(sha(saved), self.original)
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o400)
        self.assertEqual(sha(self.script), H1.STUB_SHA)
        before = (self.box2 / "box2_stream.py").read_bytes()
        ran = subprocess.run(["bash", str(self.script)], capture_output=True, text=True, timeout=30)
        self.assertEqual(ran.returncode, 64)
        self.assertIn("p1_install.py rollback", ran.stderr)
        self.assertEqual((self.box2 / "box2_stream.py").read_bytes(), before, "the stub changed program files")
        self.assertEqual(self.h1("scan")[0], 0)
        self.assertEqual(self.h1("quarantine", "--yes")[0], 0)            # nothing left to do: no change
        self.assertEqual(sha(self.script), H1.STUB_SHA)
        rc, out = self.h1("restore", "--yes")
        self.assertEqual(rc, 0, out)
        self.assertEqual(sha(self.script), self.original)
        self.assertEqual(stat.S_IMODE(self.script.stat().st_mode), self.mode)
        self.assertFalse((self.backup / H1.SAVED).exists())
        self.assertFalse((self.backup / H1.RECORD).exists())
        # The restored original still works exactly as the installer wrote it.
        ran = subprocess.run(["bash", str(self.script)], capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual((self.box2 / "box2_stream.py").read_text(), "# previous production version\n")

    def test_restore_refuses_when_the_saved_original_changed(self):
        self.h1("quarantine", "--yes")
        saved = self.backup / H1.SAVED
        os.chmod(saved, 0o600)
        saved.write_text("tampered\n")
        rc, out = self.h1("restore", "--yes")
        self.assertEqual(rc, 2)
        self.assertIn("changed", out)
        self.assertEqual(sha(self.script), H1.STUB_SHA)

    def test_a_failure_part_way_undoes_everything(self):
        second = self.backup.parent / "20990101T000000Z"
        shutil.copytree(self.backup, second)
        real_replace = os.replace

        def failing(src, dst, *a, **k):
            if Path(dst).parent == second and Path(dst).name == "ROLLBACK.sh":
                raise OSError("disk full (simulated)")
            return real_replace(src, dst, *a, **k)
        with mock.patch("tools.hazards.legacy_rollback.os.replace", side_effect=failing):
            rc, out = self.h1("quarantine", "--yes")
        self.assertEqual(rc, 2, out)
        for d in (self.backup, second):
            self.assertEqual(sha(d / "ROLLBACK.sh"), self.original, d.name)
            self.assertEqual(sorted(p.name for p in d.iterdir() if "ROLLBACK" in p.name), ["ROLLBACK.sh"])

    def test_links_and_odd_folders_are_left_alone(self):
        odd = self.backup.parent / "odd"
        odd.mkdir()
        (odd / "ROLLBACK.sh").symlink_to(self.script)
        rc, out = self.h1("scan")
        self.assertIn("odd", out)
        self.h1("quarantine", "--yes")
        self.assertTrue((odd / "ROLLBACK.sh").is_symlink())
        self.assertFalse((odd / H1.SAVED).exists())


class WindowTests(unittest.TestCase):
    def test_window_edges(self):
        day = lambda h, m: datetime(2026, 12, 16, h, m, tzinfo=W.NY).timestamp()
        self.assertFalse(W.in_window(day(20, 29)))
        self.assertTrue(W.in_window(day(20, 30)))
        self.assertTrue(W.in_window(day(2, 29)))
        self.assertFalse(W.in_window(day(2, 30)))
        # DST: the spring-forward night and the fall-back night are inside the window the whole time.
        self.assertTrue(W.in_window(datetime(2027, 3, 14, 1, 59, tzinfo=W.NY).timestamp()))
        self.assertTrue(W.in_window(datetime(2027, 11, 7, 1, 30, fold=1, tzinfo=W.NY).timestamp()))


class OffpeakTests(unittest.TestCase):
    def op(self, *args, now=MORNING, synced=SYNCED):
        return quiet(OP.main, ["run", *args], now=lambda: now, synced=synced)

    def test_refusals(self):
        evening = datetime(2026, 12, 16, 20, 20, tzinfo=W.NY).timestamp()
        cases = (({"now": SHOWTIME}, [], "20:30-02:30"),
                 ({"synced": UNSYNCED}, [], "not synchronized"),
                 ({"now": evening}, [], "past today's deadline"),
                 ({}, ["--minutes", "700"], "past the deadline"))
        for kw, extra, msg in cases:
            rc, out = self.op(*extra, "--", "true", **kw)
            self.assertEqual(rc, 3, out)
            self.assertIn(msg, out)
            self.assertIn("Nothing was started", out)
        with self.assertRaises(SystemExit):
            quiet(OP.main, ["run", "--deadline", "21:00", "--", "true"], now=lambda: MORNING, synced=SYNCED)

    def test_exit_status_and_lowest_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nice.txt"
            rc, _ = self.op("--", "sh", "-c", f"nice > {out}; exit 7")
            self.assertEqual(rc, 7)
            self.assertEqual(out.read_text().strip(), "19")
            rc, log = self.op("--", "sh", "-c", "exit 75")            # a command's own 75 is not a deadline stop
            self.assertEqual(rc, 75)
            self.assertNotIn("INCOMPLETE", log)

    def test_the_deadline_stops_the_job_as_incomplete(self):
        t0 = time.time()
        rc, stopped = OP.run([sys.executable, "-c", "import time; time.sleep(30)"], time.time() + 1.0, time.time,
                             poll_s=0.1)
        self.assertEqual((rc, stopped), (OP.EXIT_INCOMPLETE, True))
        self.assertLess(time.time() - t0, 10)


class ManifestTests(unittest.TestCase):
    def test_manifest_matches_the_files(self):
        folder = Path(H1.__file__).resolve().parent
        names = []
        for line in (folder / "MANIFEST.sha256").read_text().splitlines():
            digest, _, name = line.partition("  ")
            names.append(name)
            self.assertEqual(sha(folder / name), digest, name)
        self.assertEqual(sorted(names), sorted(p.name for p in folder.glob("*.py")))


if __name__ == "__main__":
    unittest.main()
