"""O5: the programming-profiles runbook (docs/runbooks/PROGRAMMING_PROFILES.md) runs as written.

Same method as the owner command reference (test_owner_commands_doc): the program is installed into a temporary
home and every ``run`` block is executed in order as ``python3 ~/box2-stream/box2_stream.py ...``; ``refuses``
blocks must be refused (exit 2) and change nothing. A finished speech-practice session (id ...-7c21) with an
original transcript and the passage file the page attaches are seeded first. No camera, stream service or
network is involved.
"""
import json
import time
import unittest

try:
    from tools.jetson.tests import m5_support as sup
    from tools.jetson.tests import test_owner_commands_doc as doc
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore
    from tests import test_owner_commands_doc as doc  # type: ignore

import box2_control  # noqa: E402
import box2_profiles  # noqa: E402
import box2_sessions as bs  # noqa: E402

PAGE = doc.RUNBOOKS / "PROGRAMMING_PROFILES.md"
SESSION_ID = "20261206-203000-pr-7c21"
PASSAGE = ("Good evening. The library should open late because evenings are when people are free. "
           "Three numbers matter: hours, visitors and cost.")
PRIVATE_NOTE = "slow down on the numbers"


def seed(box):
    cfg = box.paths.cfg()
    store = bs.SessionStore(box.paths.sessions_dir(cfg) / "sessions.db", box.paths.sessions_dir(cfg))
    prog = {"profile": "speech_practice", "label": "Speech practice", "category": "oration",
            "metadata": {"topic": {"value": "Why the library should open late", "public": True},
                         "target_minutes": {"value": "1", "public": True},
                         "notes": {"value": PRIVATE_NOTE, "public": False}},
            "news": [], "entered_by": "cli:owner", "metadata_note": box2_profiles.METADATA_NOTE}
    s = store.create_session(bs.KIND_PRIVATE_REHEARSAL, session_id=SESSION_ID, title="Speech practice",
                             authorized_by="owner", origin="cli", provenance={"program": prog},
                             now=time.time() - 3600)
    store.mark_recording(s["id"])
    store.add_segment(s["id"], 0, "seg-00000.mp4", 0.0, 60.0)
    run = store.start_asr_run(s["id"], "faster-whisper", "base.en", {})
    store.add_observations(s["id"], 0, run, [
        {"start": 1.0, "end": 6.0, "text": " Good evening. Um, the library should open late"},
        {"start": 9.0, "end": 14.0, "text": " because evenings are when people are free."},
        {"start": 20.0, "end": 23.0, "text": " Three numbers matter."}], 0.0)
    store.finish_asr_run(run)
    store.finish(s["id"], "operator ended the session", now=time.time() - 3500)
    (box.root / "passage.txt").write_text(PASSAGE)
    return store


class ProgrammingRunbookTests(unittest.TestCase):
    def test_programming_profiles_runbook_runs_as_written(self):
        doc.OwnerCommandsDocTests.check_markers(self, PAGE)
        doc.OwnerCommandsDocTests.check_names(self, PAGE)
        box = doc.Sandbox(self)
        store = seed(box)
        ran, refused = doc.OwnerCommandsDocTests.execute(self, PAGE, box)
        self.assertGreaterEqual(ran, 30)
        self.assertEqual(refused, 2)
        # What the page said would happen, happened.
        self.assertTrue((box.root / "scripture-preview.png").stat().st_size > 1000, "the preview picture")
        program = json.loads((box.prog / "program.json").read_text())
        self.assertFalse(program.get("live"), "the page leaves no program live")
        self.assertFalse(program.get("draft"), "the page ends with profile clear")
        st = box2_control.read_state(box.paths)
        self.assertEqual((st.get("desired"), st.get("view")), ("on", "auto"))
        self.assertIsNone(box2_control.active_request(st), "the page leaves no session running")
        practice = [s for s in store.list_sessions(limit=50) if s["id"] != SESSION_ID]
        self.assertEqual(len(practice), 1, "begin private made one private rehearsal")
        self.assertEqual(practice[0]["kind"], bs.KIND_PRIVATE_REHEARSAL)
        self.assertEqual(json.loads(practice[0]["provenance_json"])["program"]["profile"], "speech_practice")
        exports = sorted((box.root / "box2-exports").iterdir())
        self.assertEqual([e.name for e in exports], [SESSION_ID, f"{SESSION_ID}-2"])
        self.assertFalse((exports[0] / "reading.source.txt").exists(), "the text stays out by default")
        self.assertNotIn(PRIVATE_NOTE, (exports[0] / "manifest.json").read_text())
        self.assertEqual((exports[1] / "reading.source.txt").read_text(), PASSAGE)
        self.assertIn(PRIVATE_NOTE, (exports[1] / "manifest.json").read_text())
        audit_text = box.paths.audit.read_text()
        audit = [json.loads(x) for x in audit_text.splitlines()]
        commands = [a.get("command") for a in audit]
        for c in ("program_begin", "program_end", "reading_attach", "export"):
            self.assertIn(c, commands)
        for secret in (PRIVATE_NOTE, "KJV, public domain in the US", "The library should open late because",
                       "Readings are free"):
            self.assertNotIn(secret, audit_text, "the audit records commands, never what was typed")
        messages = json.loads((box.prog / "messages.json").read_text())
        scoped = [m for m in messages.get("messages", messages if isinstance(messages, list) else [])
                  if "literary" in json.dumps(m)]
        self.assertEqual(len(scoped), 1, "the message written for the literary profile")


if __name__ == "__main__":
    unittest.main()
