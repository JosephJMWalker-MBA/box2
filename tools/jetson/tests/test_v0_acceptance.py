"""Issue #11 / V0: the read-only M5 physical acceptance report (``box2-stream acceptance-report``)."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_acceptance  # noqa: E402
import box2_sessions as bs  # noqa: E402

STREAM = sup.JETSON / "box2_stream.py"
SECRET_TITLE = "secret-title-airline"
SECRET_TEXT = "secret joke words about the airline"


def tree(root: Path):
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
        elif p.is_dir():
            out[str(p.relative_to(root)) + "/"] = oct(p.stat().st_mode & 0o777)
    return out


class AcceptanceReportTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))

    def cli(self, *args, rc=0):
        env = dict(os.environ, BOX2_HOME=str(self.home.paths.home))
        out = subprocess.run([sys.executable, str(STREAM), *args], capture_output=True, text=True, timeout=120, env=env)
        if rc is not None:
            self.assertEqual(out.returncode, rc, f"{args}: rc={out.returncode}\n{out.stdout}\n{out.stderr}")
        return out

    def drill_session(self):
        store = self.home.store()
        clip = sup.make_media(self.home.root / "c.mp4", seconds=2)
        s = store.create_session(bs.KIND_PRIVATE_REHEARSAL, title=SECRET_TITLE, subject="guest-name-private")
        store.mark_recording(s["id"])
        for seq in (0, 1):
            shutil.copyfile(clip, store.media_dir(s) / f"seg-{seq:05d}.mp4")
            store.add_segment(s["id"], seq, f"seg-{seq:05d}.mp4", seq * 2.0, 2.0)
        run = store.start_asr_run(s["id"], "fake", "m", {})
        for seq in (0, 1):
            store.add_observations(s["id"], seq, run, [{"start": 0.25, "end": 1.0, "text": SECRET_TEXT}], 2.0)
            store.set_segment_asr(s["id"], seq, "complete")
        store.finish_asr_run(run)
        store.refresh_transcript_state(s["id"])
        store.finish(s["id"], "operator ended the session")
        return s["id"]

    def checks(self, report):
        return {c["id"]: c["disposition"] for c in report["checks"]}

    def test_empty_home_is_not_run_and_never_creates_the_ledger(self):
        before = tree(self.home.root)
        out = self.cli("acceptance-report")
        self.assertIn("| A1 | Session ledger exists | NOT RUN |", out.stdout)
        self.assertEqual(tree(self.home.root), before, "nothing created")

    def test_completed_drill_passes_without_disclosing_private_text(self):
        sid = self.drill_session()
        self.cli("save", "last", "--title", SECRET_TITLE)
        self.cli("export", "last", "--no-media")
        before = tree(self.home.root)
        out = self.cli("acceptance-report", "--json")
        report = json.loads(out.stdout)
        self.assertEqual(tree(self.home.root), before, "read-only: every file and folder mode unchanged")
        c = self.checks(report)
        self.assertEqual([c[k] for k in ("A1", "A2", "A3", "A4", "A5", "A6", "A7")], ["PASS"] * 7, report["checks"])
        self.assertEqual(c["A8"], "NOT RUN", "the drill commands were not run through the CLI here")
        self.assertEqual(report["sessions"][0]["id"], sid)
        self.assertEqual(report["sessions"][0]["original_observations"], 2)
        for secret in (SECRET_TITLE, SECRET_TEXT, "guest-name-private"):
            self.assertNotIn(secret, out.stdout)
        md = self.cli("acceptance-report").stdout
        self.assertIn("| A4 | Transcript produced and kept apart from captions | PASS |", md)
        self.assertNotIn(SECRET_TEXT, md)

    def test_ledger_held_open_by_the_service_is_read_without_new_files(self):
        import sqlite3
        sid = self.drill_session()
        db = self.home.paths.sessions_dir(self.home.cfg) / "sessions.db"
        held = sqlite3.connect(str(db))  # like the running service: WAL files exist while it is open
        held.execute("PRAGMA journal_mode=WAL")
        held.execute("SELECT COUNT(*) FROM sessions").fetchone()
        self.addCleanup(held.close)
        self.assertTrue(Path(f"{db}-shm").exists())
        before = tree(self.home.root)
        report = box2_acceptance.collect(self.home.paths, self.home.cfg)
        self.assertEqual(report["sessions"][0]["id"], sid)
        self.assertEqual(tree(self.home.root), before)

    def test_changed_segment_fails_and_exits_1(self):
        sid = self.drill_session()
        store = self.home.store()
        seg = store.media_dir(store.require(sid)) / "seg-00001.mp4"
        with seg.open("ab") as fh:
            fh.write(b"tamper")
        out = self.cli("acceptance-report", "--json", rc=1)
        c = self.checks(json.loads(out.stdout))
        self.assertEqual(c["A5"], "FAIL")
        self.assertEqual(self.checks(json.loads(self.cli("acceptance-report", "--json", "--no-hash").stdout))["A5"],
                         "NOT RUN")

    def test_unavailable_transcript_is_not_run_with_the_next_step(self):
        store = self.home.store()
        clip = sup.make_media(self.home.root / "c.mp4", seconds=2)
        s = store.create_session(bs.KIND_PRIVATE_REHEARSAL)
        store.mark_recording(s["id"])
        shutil.copyfile(clip, store.media_dir(s) / "seg-00000.mp4")
        store.add_segment(s["id"], 0, "seg-00000.mp4", 0.0, 2.0)
        store.update(s["id"], transcript_state="unavailable")
        store.finish(s["id"], "operator ended the session")
        report = box2_acceptance.collect(self.home.paths, self.home.cfg)
        a4 = next(c for c in report["checks"] if c["id"] == "A4")
        self.assertEqual(a4["disposition"], "NOT RUN")
        self.assertIn("speech model", a4["evidence"])

    def test_out_file_is_private_and_never_overwritten(self):
        self.drill_session()
        out = self.home.root / "report.md"
        self.cli("acceptance-report", "--out", str(out))
        self.assertEqual(oct(out.stat().st_mode & 0o777), "0o600")
        self.assertIn("exists", self.cli("acceptance-report", "--out", str(out), rc=2).stderr)


if __name__ == "__main__":
    unittest.main()
