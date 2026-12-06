"""Issue #11 / V1: the read-only camera capability probe (``box2-stream camera-probe``) and the standby preflight.

A fake NVR answers like a Reolink RLC-823A behind an NVR (fields from Reolink's HTTP API) and carries a serial
number, MAC, IP address, user name and preset names that must never reach the output. No network is used.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from tools.jetson.tests import m5_support as sup
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore

import box2_camera_probe as probe  # noqa: E402

SERIAL, MAC, IP, USER = "192700012345678", "ec:71:db:12:34:56", "192.168.50.77", "owner-admin-name"
PRESET_NAME = "secret-preset-name"


def fake_nvr(missing=(), fail=()):
    sent = []

    def call(cmd, body):
        sent.append((cmd, body))
        if cmd in fail:
            raise OSError("timed out")
        if cmd in missing:
            return {"cmd": cmd, "code": 1, "error": {"detail": "not support", "rspCode": -9}}
        values = {
            "GetDevInfo": {"value": {"DevInfo": {"model": "RLN8-410", "firmVer": "v3.3.0.282", "hardVer": "H3MB18",
                                                 "channelNum": 8, "serial": SERIAL, "name": "BOX2-NVR",
                                                 "detail": f"IPC {IP} {MAC}"}}},
            "GetChannelstatus": {"value": {"count": 2, "status": [{"channel": 0, "online": 1, "name": "Stage",
                                                                   "uid": "95270000ABCDEFGH"}]}},
            "GetAbility": {"value": {"Ability": {"abilityChn": [
                {"ptzPreset": {"permit": 7, "ver": 1}, "ptzCtrl": {"permit": 7, "ver": 1},
                 "supportFLswitch": {"permit": 7, "ver": 1}, "supportAudioAlarm": {"permit": 7, "ver": 1},
                 "mainEncType": {"permit": 0, "ver": 1}}]}}},
            "GetPtzPreset": {"value": {"PtzPreset": [
                {"channel": 0, "enable": 1, "id": 16, "name": PRESET_NAME},
                {"channel": 0, "enable": 1, "id": 17, "name": "Box2 sign"},
                {"channel": 0, "enable": 0, "id": 18, "name": ""}]}},
            "GetZoomFocus": {"value": {"ZoomFocus": {"channel": 0, "zoom": {"pos": 5}, "focus": {"pos": 212}}},
                             "range": {"ZoomFocus": {"zoom": {"pos": {"min": 0, "max": 34}},
                                                     "focus": {"pos": {"min": 0, "max": 248}}}}},
            "GetAutoFocus": {"value": {"AutoFocus": {"channel": 0, "disable": 0}}},
            "GetWhiteLed": {"value": {"WhiteLed": {"channel": 0, "mode": 0, "bright": 80}},
                            "range": {"WhiteLed": {"bright": {"min": 0, "max": 100}}}},
            "GetAudioAlarm": {"value": {"Audio": {"schedule": {"enable": 0}}}},
            "GetAudioAlarmV20": {"value": {"Audio": {"enable": 0}}},
            "GetAudioCfg": {"value": {"AudioCfg": {"volume": 60}}},
            "GetIrLights": {"value": {"IrLights": {"state": "Auto"}}},
        }
        return dict(values.get(cmd, {}), cmd=cmd, code=0)
    return call, sent


class ProbeTests(unittest.TestCase):
    def test_sends_only_read_commands(self):
        call, sent = fake_nvr()
        report = probe.run(call, channel=0, user=USER)
        names = [c for c, _ in sent]
        self.assertEqual(names, list(probe.READ_ONLY))
        self.assertTrue(all(n.startswith("Get") for n in names))
        for cmd in ("PtzCtrl", "StartZoomFocus", "SetWhiteLed", "AudioAlarmPlay", "SetAutoFocus", "Reboot",
                    "SetPtzPreset", "SetAiCfg", "SetIsp", "Format", "Upgrade"):
            with self.assertRaises(probe.ProbeRefused):
                probe.guard(cmd)
        status = {r["id"]: r["status"] for r in report["summary"]}
        self.assertEqual([status[f"C{i}"] for i in range(1, 9)], ["FOUND"] * 8, report["summary"])
        # Owner comments 2026-12-05 (test_r1_camera_presets): 18 is not saved in this fixture; nothing reports
        # who recalled a preset.
        self.assertEqual((status["C9"], status["C15"]), ("NOT FOUND", "NOT FOUND"))

    def test_summary_facts(self):
        call, _ = fake_nvr()
        rows = {r["id"]: r for r in probe.run(call, user=USER)["summary"]}
        self.assertIn("v3.3.0.282", rows["C1"]["evidence"])
        self.assertIn("preset 17 saved", rows["C2"]["evidence"])
        self.assertIn("focus 212 (range 0-248)", rows["C4"]["evidence"])
        self.assertIn("autofocus on", rows["C5"]["evidence"])
        self.assertIn("did not switch it", rows["C6"]["evidence"])
        self.assertIn("did not sound it", rows["C7"]["evidence"])

    def test_missing_preset_and_unsupported_light_are_reported_not_guessed(self):
        call, _ = fake_nvr(missing=("GetWhiteLed", "GetAudioAlarm", "GetAudioAlarmV20"), fail=("GetAutoFocus",))
        rows = {r["id"]: r for r in probe.run(call, user=USER, privacy_preset=18)["summary"]}
        self.assertEqual(rows["C2"]["status"], "NOT FOUND", "preset 18 is not enabled")
        self.assertEqual(rows["C6"]["status"], "NOT FOUND")
        self.assertIn("rspCode -9", rows["C6"]["evidence"])
        self.assertEqual(rows["C7"]["status"], "NOT FOUND")
        self.assertEqual(rows["C5"]["status"], "NOT FOUND", "a failed read is reported, the rest still runs")

    def test_output_is_redacted(self):
        call, _ = fake_nvr()
        report = probe.run(call, user=USER)
        text = json.dumps(report) + probe.render(report)
        for secret in (SERIAL, MAC, IP, USER, PRESET_NAME, "95270000ABCDEFGH", "BOX2-NVR"):
            self.assertNotIn(secret, text)
        self.assertIn("RLN8-410", text)


class ProbeCliTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))

    def run_cli(self, *args):
        import box2_stream
        call, sent = fake_nvr()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(box2_stream, "AUDIT_FILE", self.home.paths.home / "audit.jsonl"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = box2_stream.run_camera_probe(list(args), dict(self.home.cfg, nvr_user=USER), transport=call)
        return rc, out.getvalue(), err.getvalue(), sent

    def test_markdown_json_and_private_out_file(self):
        rc, out, _, sent = self.run_cli()
        self.assertEqual(rc, 0)
        self.assertIn("| C2 | Preset 17, privacy (wall sign) | FOUND |", out)
        self.assertNotIn(USER, out)
        rc, out, _, _ = self.run_cli("--json")
        self.assertNotIn("raw", json.loads(out))
        self.assertIn("raw", json.loads(self.run_cli("--json", "--raw")[1]))
        dest = self.home.root / "probe.md"
        self.assertEqual(self.run_cli("--out", str(dest))[0], 0)
        self.assertEqual(oct(dest.stat().st_mode & 0o777), "0o600")
        rc, _, err, sent = self.run_cli("--out", str(dest))
        self.assertEqual((rc, sent), (2, []), "never overwrites, and refuses before contacting the NVR")
        self.assertIn("exists", err)
        audit = [json.loads(x) for x in (self.home.paths.home / "audit.jsonl").read_text().splitlines()]
        self.assertTrue(any(e.get("command") == "camera-probe" for e in audit))

    def test_without_credentials_nothing_is_contacted(self):
        env = dict(os.environ, BOX2_HOME=str(self.home.paths.home))
        cfg = json.loads(self.home.paths.config.read_text())
        cfg.pop("nvr_password", None)
        self.home.paths.config.write_text(json.dumps(cfg))
        out = subprocess.run([sys.executable, str(sup.JETSON / "box2_stream.py"), "camera-probe"],
                             capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assertIn("nvr_password", out.stderr)


class StandbyPreflightTests(unittest.TestCase):
    def test_warns_uncalibrated_and_passes_once_calibrated(self):
        import box2_stream
        import box2_standby
        try:
            from tools.jetson.tests.test_v1_standby import scene, ROI
        except ImportError:
            from tests.test_v1_standby import scene, ROI  # type: ignore
        home = Path(tempfile.mkdtemp())
        cfg_path = home / "config.json"
        rows = box2_stream._standby_preflight({}, cfg_path)
        self.assertEqual(rows[0][0], "WARN")
        self.assertIn("fixed crop", rows[0][2])
        self.assertIn("synthetic", box2_stream._standby_preflight({"standby": {"uncalibrated": "card"}}, cfg_path)[0][2])
        self.assertFalse((home / "standby").exists(), "preflight creates nothing")
        cal = box2_standby.CalibrationStore(home / "standby").save(scene(), ROI)
        rows = box2_stream._standby_preflight({}, cfg_path)
        self.assertEqual(rows[0][0], "PASS")
        self.assertIn(cal.version, rows[0][2])


if __name__ == "__main__":
    unittest.main()
