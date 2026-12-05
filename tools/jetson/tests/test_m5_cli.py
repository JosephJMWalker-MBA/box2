"""M5b: the owner's commands through the real CLI (``box2_stream.py <command>``) in an isolated BOX2_HOME.

No camera, NVR, network or stream service is involved; these check what each command changes, what it
refuses, and what it prints.
"""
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

import box2_sessions as bs  # noqa: E402

STREAM = sup.JETSON / "box2_stream.py"


class CliTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))

    def cli(self, *args, ok=True):
        env = dict(os.environ, BOX2_HOME=str(self.home.paths.home))
        out = subprocess.run([sys.executable, str(STREAM), *args], capture_output=True, text=True, timeout=120,
                             env=env)
        if ok is not None:
            self.assertEqual(out.returncode == 0, ok, f"{args}: rc={out.returncode}\n{out.stdout}\n{out.stderr}")
        return out

    def mode(self):
        return json.loads(self.cli("mode").stdout)

    def recorded_session(self):
        """A finished private rehearsal with two media segments and one original ASR line."""
        store = self.home.store()
        clip = sup.make_media(self.home.root / "c.mp4", seconds=2)
        s = store.create_session(bs.KIND_PRIVATE_REHEARSAL, title="bit")
        store.mark_recording(s["id"])
        for seq in (0, 1):
            shutil.copyfile(clip, store.media_dir(s) / f"seg-{seq:05d}.mp4")
            store.add_segment(s["id"], seq, f"seg-{seq:05d}.mp4", seq * 2.0, 2.0)
        run = store.start_asr_run(s["id"], "fake", "m", {})
        store.add_observations(s["id"], 1, run, [{"start": 0.25, "end": 1.0, "text": " the airline food bit"}], 2.0)
        store.finish(s["id"], "test")
        return s["id"]

    def test_bare_rehearse_is_refused_and_changes_nothing(self):
        self.cli("on")
        before = self.home.paths.state.read_text()
        audit_before = len(self.home.audit_events())
        for args in (("rehearse",), ("rehearse", "5"), ("rehearse", "--private", "--public")):
            with self.subTest(args=args):
                out = self.cli(*args, ok=False)
                self.assertEqual(out.returncode, 2)
                self.assertIn("Nothing was changed" if len(args) < 3 else "not allowed", out.stderr)
                self.assertEqual(self.home.paths.state.read_text(), before)
        self.assertEqual(len(self.home.audit_events()), audit_before)
        self.assertEqual(self.mode()["mode"] in ("standby", "public_stage"), True)

    def test_private_rehearsal_cycle(self):
        self.cli("on")
        out = self.cli("rehearse", "--private", "15", "--title", "new closer")
        self.assertIn("ON THIS DEVICE ONLY", out.stdout)
        self.assertIn("does not look like it is running", out.stdout)
        m = self.mode()
        self.assertEqual((m["mode"], m["mode_label"], m["on_air"]["room_video"] if isinstance(m.get("on_air"), dict)
                          else False), ("private_rehearsal", "Private rehearsal", False))
        self.assertFalse(m["authorities"]["room_video"])
        self.assertFalse(m["authorities"]["room_audio"])
        self.assertTrue(m["authorities"]["session_capture"])
        self.assertEqual(m["session"]["title"], "new closer")
        self.assertFalse(m["recording"])
        self.assertIn("NOT RECORDING", self.cli("session").stdout)
        self.assertIn("house programming only", self.cli("session").stdout)
        refused = self.cli("rehearse", "--private", "5", ok=False)
        self.assertIn("already active", refused.stderr)
        out = self.cli("finish")
        self.assertIn("Standby (wall sign) is on air", out.stdout)
        self.assertEqual(self.mode()["mode"], "standby")
        self.assertIn("No active session", self.cli("session").stdout)
        listing = self.cli("sessions", "--all").stdout
        self.assertIn("failed", listing, "nothing was recorded without the service")
        self.assertNotIn("Private rehearsal", self.cli("sessions").stdout, "failed sessions hidden by default")

    def test_view_commands_end_a_private_rehearsal(self):
        self.cli("on")
        self.cli("rehearse", "--private", "15")
        out = self.cli("stage")
        self.assertIn("Private rehearsal", out.stdout)
        self.assertIn("NOTHING WAS RECORDED", out.stdout, "no service ran, so nothing was captured")
        self.assertEqual(self.mode()["mode"], "public_stage")
        self.assertNotIn("private_rehearsal", self.home.state())

    def test_public_rehearsal_and_recording_commands(self):
        self.cli("on")
        out = self.cli("rehearse", "--public", "5")
        self.assertIn("PUBLIC REHEARSAL", out.stdout)
        self.assertEqual(self.mode()["mode"], "public_rehearsal")
        self.cli("standby")
        self.assertIn("public mode", self.cli("record", "start", ok=False).stderr)
        self.cli("stage")
        self.assertIn("RECORDING public performance", self.cli("record", "start", "--title", "late").stdout)
        self.assertIn("NOTHING WAS RECORDED", self.cli("record", "stop").stdout)
        self.assertIn("STANDBY", self.cli("restore-standby").stdout)
        self.assertEqual(self.mode()["mode"], "standby")

    def test_archive_commands(self):
        sid = self.recorded_session()
        short = sid[-4:]
        self.assertIn(sid, self.cli("sessions").stdout)
        show = json.loads(self.cli("sessions", "show", short, "--json").stdout)
        self.assertEqual(len(show["segments"]), 2)
        srt = self.cli("transcript", "last", "--format", "srt").stdout
        self.assertIn("00:00:02,250 --> 00:00:03,000", srt)
        self.assertIn("the airline food bit", self.cli("transcript", sid).stdout)
        self.assertEqual(self.cli("transcript", sid, "--filtered").stdout.strip(), "", "no filtered layer yet")
        self.assertIn(sid, self.cli("search", "airline", "food").stdout)
        self.assertIn("Highlight #1", self.cli("highlight", sid, "0:02", "0:03.5", "closer").stdout)
        self.assertIn("closer", self.cli("highlights", sid).stdout)
        self.assertIn("unavailable", self.cli("transcribe", sid, ok=False).stdout, "engine is off in this config")
        dest = self.home.root / "exports"
        out = self.cli("export", sid, "--dest", str(dest))
        folder = dest / sid
        self.assertTrue((folder / "manifest.json").exists(), out.stdout)
        self.assertIn("OK", self.cli("verify-export", str(folder)).stdout)
        self.assertIn("Saved", self.cli("save", short, "--title", "keeper").stdout)
        self.assertIn("--confirm", self.cli("sessions", "delete", sid, ok=False).stderr)
        self.assertTrue((self.home.paths.sessions_dir(self.home.cfg) / sid).exists())
        self.cli("sessions", "delete", sid, "--confirm", sid)
        self.assertFalse((self.home.paths.sessions_dir(self.home.cfg) / sid).exists())
        self.assertIn("No session matches", self.cli("sessions", "show", sid, ok=False).stderr)
        audit = [a["command"] for a in self.home.audit_events() if a["event"] == "operator_command"]
        self.assertEqual(audit, ["highlight", "transcribe", "export", "save", "sessions-delete"])

    def test_preserve_and_import_report_plainly(self):
        self.assertIn("nothing between", self.cli("preserve", "5", ok=False).stderr)
        self.assertIn("Registered 0", self.cli("import-clips").stdout)

    def test_capture_selftest_touches_nothing_real(self):
        before = sorted(p.name for p in self.home.paths.home.iterdir())
        out = self.cli("capture-selftest", "--seconds", "5")
        self.assertIn("capture self-test: PASS", out.stdout)
        self.assertEqual(sorted(p.name for p in self.home.paths.home.iterdir()), before)
        self.assertFalse(self.home.paths.sessions_dir(self.home.cfg).exists())

    def test_preflight_reports_session_storage_and_model(self):
        out = self.cli("preflight", "--json", ok=None)
        rows = {r["check"]: r for r in json.loads(out.stdout)}
        self.assertEqual(rows["session-storage"]["status"], "PASS", rows["session-storage"])
        self.assertIn("created at first use", rows["session-storage"]["detail"])
        self.assertIn("private rehearsal on", rows["session-policy"]["detail"])
        self.assertIn("switched off", rows["session-asr"]["detail"])
        self.assertFalse(self.home.paths.sessions_dir(self.home.cfg).exists(), "preflight writes nothing")

    def test_mode_is_read_only_for_the_session_store(self):
        self.cli("on")
        self.mode()
        self.assertFalse((self.home.paths.sessions_dir(self.home.cfg) / "sessions.db").exists())


if __name__ == "__main__":
    unittest.main()
