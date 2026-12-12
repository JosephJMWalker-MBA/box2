"""Issue #14 capture: read-only, redacted; authority at the start and broadcast availability apart."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

M0_DIR = Path(__file__).resolve().parents[1]
REPO = M0_DIR.parents[1]
sys.path.insert(0, str(M0_DIR))

import i14_incident_capture as cap  # noqa: E402

SECRET_EMAIL = "performer.private@example.org"
SECRET_KEY = "live_123456789_AbCdEfGhIjKlMnOp"


def tree_digest(root: Path) -> dict:
    return {str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def audit(ts_utc, ts_local, event, **kw):
    return json.dumps({"ts_utc": ts_utc, "ts_local": ts_local, "event": event, **kw})


class IncidentCaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="box2-i14-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.box2 = self.tmp / "box2-stream"
        self.box2.mkdir()
        shutil.copy(REPO / "tools" / "jetson" / "box2_authority.py", self.box2)
        (self.box2 / "config.json").write_text(json.dumps({
            "twitch_key": SECRET_KEY, "nvr_password": "Sup3rSecretNvrPass",
            "show_schedule": {"timezone": "America/New_York", "start": "21:00", "end": "02:00"},
            "nightly_live_stage": {"enabled": True}}))
        (self.box2 / "state.json").write_text(json.dumps({"desired": "on", "view": "privacy",
                                                           "set": "2026-12-06 19:12:05"}))
        (self.box2 / "ticker.json").write_text(json.dumps({"seasonal_theme": "black_friday",
                                                           "privacy_placeholder": {"enabled": False}}))
        (self.box2 / "status.json").write_text(json.dumps({
            "state": "live", "operating_mode": "standby", "view": "privacy", "frame": 99,
            "last_error": f"rtmp://live.twitch.tv/app/{SECRET_KEY} failed",
            "authority": {"mode": "standby", "reason": "operator_standby"}}))
        lines = [
            audit("2026-12-06T23:30:00+00:00", "2026-12-06T18:30:00-05:00", "mode_change", previous="private_rehearsal",
                  mode="standby", reason="private_rehearsal_ended"),
            audit("2026-12-07T00:12:05+00:00", "2026-12-06T19:12:05-05:00", "operator_command", command="standby",
                  origin="console", operator="owner"),
            audit("2026-12-07T00:12:05+00:00", "2026-12-06T19:12:05-05:00", "mode_change", previous="standby",
                  previous_reason="private_rehearsal_ended", mode="standby", reason="operator_standby"),
            audit("2026-12-07T01:40:00+00:00", "2026-12-06T20:40:00-05:00", "private_rehearsal_expired",
                  session_id="20261206-200000-pr-ab12", then="standby", subject="Jane Performer",
                  consent_ref=f"signed form, {SECRET_EMAIL}"),
            audit("2026-12-07T02:30:00+00:00", "2026-12-06T21:30:00-05:00", "operator_command", command="theme",
                  note=f"contact {SECRET_EMAIL}"),
        ]
        (self.box2 / "audit.jsonl").write_text("\n".join(lines) + "\n")
        self.out = self.tmp / "evidence"

    def run_capture(self, *extra):
        before = tree_digest(self.box2)
        archive = Path(cap.Capture(argparse.Namespace(
            box2_dir=str(self.box2), date="2026-12-06", start="20:00", end="22:00", show_start="21:00",
            incident="21:02:38", lookback_hours=36, out=str(self.out))).run())
        self.assertEqual(tree_digest(self.box2), before, "the capture changed a BOX 2 file")
        self.assertFalse((self.box2 / "__pycache__").exists(), "bytecode written next to BOX 2's code")
        return archive

    def test_names_the_first_failed_transition_and_the_owner_action(self):
        archive = self.run_capture()
        summary = (self.out / "summary.md").read_text()
        self.assertIn("Mode in effect at the scheduled start 21:00: **standby** (operator_standby), "
                      "since 2026-12-06T19:12:05-05:00", summary)
        self.assertIn("No mode change was recorded in the 10 minutes after the start", summary)
        self.assertIn("operator_command standby origin=console", summary)
        self.assertIn("private_rehearsal_expired", summary)
        self.assertIn("deployed kernel with today's state at 2026-12-06T21:02:38-05:00: standby (operator_standby); "
                      "window open: True", summary)
        with tarfile.open(archive) as tar:
            self.assertIn(f"{self.out.name}/summary.md", tar.getnames())

    def test_redacts_names_consent_contacts_and_credentials(self):
        self.run_capture()
        blob = "\n".join(p.read_text() for p in self.out.iterdir() if p.is_file())
        for secret in (SECRET_EMAIL, "Jane Performer", SECRET_KEY, "Sup3rSecretNvrPass", "signed form"):
            self.assertNotIn(secret, blob)
        timeline = [json.loads(x) for x in (self.out / "timeline.jsonl").read_text().splitlines() if x.strip()]
        expired = [r for r in timeline if r["event"] == "private_rehearsal_expired"][0]
        self.assertEqual(expired["_fields_removed"], ["consent_ref", "subject"])
        state = json.loads((self.out / "state.json").read_text())
        self.assertEqual((state["desired"], state["view"], state["view_until_local"]), ("on", "privacy", None))

    def test_refuses_to_reuse_an_existing_folder(self):
        self.out.mkdir()
        with self.assertRaises(FileExistsError):
            self.run_capture()


# Sanitized records from the Dec 11, 2026 capture (box2-i14-evidence-20261212T171548Z): timestamps, modes,
# reasons and commands as recorded; host, process id and addresses replaced.
DEC11_AUDIT = [
    audit("2026-12-11T20:38:46+00:00", "2026-12-11T15:38:46-05:00", "service_start", mode="standby",
          reason="outside_nightly_window", view="privacy"),
    audit("2026-12-12T02:00:00+00:00", "2026-12-11T21:00:00-05:00", "mode_change", previous="standby",
          previous_reason="outside_nightly_window", mode="public_stage", reason="nightly_live_window", view="stage"),
    audit("2026-12-12T02:00:00+00:00", "2026-12-11T21:00:00-05:00", "authority_change", mode="public_stage",
          changes={"room_audio": {"from": False, "to": True}}),
    audit("2026-12-12T02:00:00+00:00", "2026-12-11T21:00:00-05:00", "director_armed", mode="public_stage",
          reason="nightly_live_window"),
    audit("2026-12-12T02:02:17+00:00", "2026-12-11T21:02:17-05:00", "operator_command", command="on", origin="cli",
          operator="owner"),
    audit("2026-12-12T02:02:19+00:00", "2026-12-11T21:02:19-05:00", "operator_command", command="auto", origin="cli",
          operator="owner"),
]
DEC11_JOURNAL = "\n".join([
    "2026-12-11T15:38:46-05:00 host python3[1]: 2026-12-11 15:38:46 streaming (Stage Director live) from NVR at <IPv4>",
    "2026-12-11T21:00:00-05:00 host python3[1]: 2026-12-11 21:00:00 Authority: standby -> public_stage "
    "(nightly_live_window)",
    "2026-12-11T21:00:00-05:00 host python3[1]: 2026-12-11 21:00:00 Stage Director view transition: privacy -> stage",
])


class Dec11RegressionTests(unittest.TestCase):
    """The Dec 11 summary said the authority 'did not request the public stage' although the audit and the
    journal both show standby -> public_stage at 21:00:00 exactly. A change stamped at the start instant is
    the transition, and broadcast availability is reported separately from authority."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="box2-i14-dec11-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.box2 = self.tmp / "box2-stream"
        self.box2.mkdir()
        shutil.copy(REPO / "tools" / "jetson" / "box2_authority.py", self.box2)
        (self.box2 / "config.json").write_text(json.dumps({"twitch_key": SECRET_KEY}))
        (self.box2 / "state.json").write_text(json.dumps({"desired": "on", "view": "auto",
                                                           "set": "2026-12-11 21:02:19"}))
        (self.box2 / "ticker.json").write_text(json.dumps({"seasonal_theme": "black_friday"}))
        (self.box2 / "status.json").write_text(json.dumps({
            "state": "live", "since": "2026-12-11 15:38:53", "restarts": 0, "operating_mode": "standby",
            "view": "privacy", "authority": {"mode": "standby", "reason": "outside_nightly_window"}}))
        (self.box2 / "audit.jsonl").write_text("\n".join(DEC11_AUDIT) + "\n")
        self.out = self.tmp / "evidence"

    def run_capture(self):
        def fake_readonly(cmd, timeout=None):
            return DEC11_JOURNAL if cmd[:1] == ["journalctl"] and "box2-stream.service" in cmd else ""
        real = cap.run_readonly
        cap.run_readonly = fake_readonly
        try:
            cap.Capture(argparse.Namespace(box2_dir=str(self.box2), date="2026-12-11", start="15:30", end="22:30",
                                           show_start="21:00", incident="", lookback_hours=36,
                                           out=str(self.out))).run()
        finally:
            cap.run_readonly = real
        return (self.out / "summary.md").read_text(), json.loads((self.out / "facts.json").read_text())

    def test_a_transition_at_the_start_instant_is_reported_as_on_time(self):
        summary, facts = self.run_capture()
        self.assertIn("**Authority transition: ON TIME.** standby -> public_stage (nightly_live_window) at "
                      "2026-12-11T21:00:00-05:00, 0 s before the scheduled start.", summary)
        self.assertNotIn("did not request the public stage", summary)
        self.assertNotIn("failed transition", summary)
        self.assertEqual(facts["authority_at_start"]["result"], "on_time")

    def test_owner_commands_after_the_start_changed_nothing(self):
        summary, _ = self.run_capture()
        self.assertIn("Owner commands in the 10 minutes after the start: 2026-12-11T21:02:17-05:00 on, "
                      "2026-12-11T21:02:19-05:00 auto; no mode change followed them.", summary)

    def test_broadcast_availability_is_a_separate_finding_with_its_limits(self):
        summary, facts = self.run_capture()
        b = facts["broadcast_at_start"]
        self.assertEqual(b["stage_view_at_local"], "2026-12-11T21:00:00-05:00")
        self.assertTrue(b["running_across_start"])
        self.assertIn("## Broadcast availability (a separate question from authority)", summary)
        self.assertIn("running since 2026-12-11T15:38:53-05:00 with 0 restarts, so it was running across the start",
                      summary)
        self.assertIn("what Twitch viewers received (the VOD at the start time)", summary)

    def test_late_and_never_public_are_told_apart(self):
        start = cap.datetime(2026, 12, 12, 2, 0, tzinfo=cap.timezone.utc)
        late = [json.loads(DEC11_AUDIT[0]) | {"event": "mode_change", "mode": "standby"},
                {"ts_utc": "2026-12-12T02:00:40+00:00", "ts_local": "2026-12-11T21:00:40-05:00",
                 "event": "mode_change", "previous": "standby", "mode": "public_stage", "reason": "nightly_live_window"}]
        self.assertEqual((cap.authority_at_start(late, start)["result"], cap.authority_at_start(late, start)["delay_s"]),
                         ("late", 40.0))
        self.assertEqual(cap.authority_at_start(late[:1], start)["result"], "not_public")
        b = cap.broadcast_at_start([], {"state": "live", "since": "2026-12-11 21:05:00", "restarts": 0},
                                   start.astimezone(cap._zone()))
        self.assertFalse(b["running_across_start"])
        self.assertIsNone(b["stage_view_at_local"])


if __name__ == "__main__":
    unittest.main()
