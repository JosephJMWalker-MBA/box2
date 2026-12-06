"""Issue #11 owner comments of 2026-12-05: camera presets, manual Reolink control and privacy invariance.

* Presets: 17 stays the legacy standby, 18 is reported as the preferred candidate, every saved preset is
  discovered read-only (monitor point, patrol, position, auto-tracking too), and a later probe shows a preset
  that was removed or renamed. The program never saves, renames or deletes a preset, a monitor point or a patrol.
* Manual control: moving the camera (the Reolink app, the monitor point's automatic return, patrol, tracking)
  never puts the room on air in standby. A calibration counts only on the preset it was saved on.
* Privacy invariance: no camera position, preset or arrival is an input to what is authorized, and chat has no
  camera control.

No network, no camera and nothing physical: synthetic frames and a fake NVR.
"""
import contextlib
import hashlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from tools.jetson.tests import m5_support as sup
    from tools.jetson.tests.test_v1_standby import scene, ROI
    from tools.jetson.tests.test_v1_camera_probe import fake_nvr, USER
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore
    from tests.test_v1_standby import scene, ROI  # type: ignore
    from tests.test_v1_camera_probe import fake_nvr, USER  # type: ignore

import box2_camera_probe as probe  # noqa: E402
import box2_standby as sb  # noqa: E402

PRESETS = [{"channel": 0, "enable": 1, "id": 1, "name": "Piano corner"},
           {"channel": 0, "enable": 1, "id": 16, "name": "Stage wide"},
           {"channel": 0, "enable": 1, "id": 17, "name": "Box2 sign"},
           {"channel": 0, "enable": 1, "id": 18, "name": "Box2 sign new"},
           {"channel": 0, "enable": 0, "id": 19, "name": ""}]


def discovery_nvr(presets=PRESETS, guard=None, patrol=None, curpos=True, ai_track=0, missing=()):
    base, sent = fake_nvr(missing=missing)

    def call(cmd, body):
        if cmd in missing:
            return base(cmd, body)
        extra = {
            "GetPtzPreset": {"value": {"PtzPreset": presets}},
            "GetPtzGuard": {"value": {"PtzGuard": guard or {"channel": 0, "benable": 0, "bexistPos": 1, "timeout": 60}}},
            "GetPtzPatrol": {"value": {"PtzPatrol": patrol if patrol is not None else
                                       [{"channel": 0, "enable": 1, "id": 0, "running": 0, "name": "Cruise"}]}},
            "GetPtzCurPos": {"value": {"PtzCurPos": {"channel": 0, "Ppos": 1234, "Tpos": 210}}},
            "GetAiCfg": {"value": {"channel": 0, "aiTrack": ai_track, "trackType": {"people": 1}}},
        }
        if cmd in extra and (cmd != "GetPtzCurPos" or curpos):
            sent.append((cmd, body))
            return dict(extra[cmd], cmd=cmd, code=0)
        if cmd == "GetPtzCurPos" and not curpos:
            sent.append((cmd, body))
            return {"cmd": cmd, "code": 1, "error": {"detail": "not support", "rspCode": -9}}
        return base(cmd, body)
    return call, sent


class PresetDiscoveryTests(unittest.TestCase):
    def rows(self, **kw):
        call, sent = discovery_nvr(**{k: v for k, v in kw.items() if k in ("presets", "guard", "patrol", "curpos",
                                                                           "ai_track", "missing")})
        rep = probe.run(call, user=USER, **{k: v for k, v in kw.items() if k in ("show_names", "previous",
                                                                                  "recall_channel", "channel")})
        return {r["id"]: r for r in rep["summary"]}, rep, sent

    def test_every_preset_17_legacy_18_candidate_never_a_name_by_default(self):
        rows, rep, sent = self.rows()
        self.assertEqual(rows["C2"]["status"], "FOUND", "17 stays the standby preset")
        self.assertEqual(rows["C9"]["status"], "FOUND")
        self.assertIn("preset 18 saved; standby still uses preset 17", rows["C9"]["evidence"])
        self.assertEqual(rows["C10"]["evidence"],
                         "4 saved: 1, 16 (stage), 17 (standby), 18 (standby candidate) (names not shown)")
        text = json.dumps(rep) + probe.render(rep)
        for name in ("Piano corner", "Stage wide", "Box2 sign", "Cruise"):
            self.assertNotIn(name, text)
        fps = {p["id"]: p["name_fp"] for p in rep["inventory"]["presets"]}
        self.assertEqual(fps[18], hashlib.sha256(b"Box2 sign new").hexdigest()[:12])
        self.assertEqual([c for c, _ in sent], list(probe.READ_ONLY), "only the allow-listed reads")
        curpos = next(b for c, b in sent if c == "GetPtzCurPos")
        self.assertEqual(curpos[0]["param"], {"PtzCurPos": {"channel": 0}})

    def test_names_only_on_request_for_the_owners_copy(self):
        _, rep, _ = self.rows(show_names=True)
        text = probe.render(rep)
        self.assertIn('17 "Box2 sign" (standby)', text)
        self.assertIn('18 "Box2 sign new" (standby candidate)', text)
        self.assertIn("This copy shows your preset names", text)
        hostile = PRESETS + [{"channel": 0, "enable": 1, "id": 20, "name": "| <b>x</b> 10.0.0.5"}]
        rows, _, _ = self.rows(presets=hostile, show_names=True)
        self.assertNotIn("10.0.0.5", rows["C10"]["evidence"])
        self.assertNotIn("<b>", rows["C10"]["evidence"])

    def test_monitor_point_patrol_tracking_and_attribution(self):
        rows, _, _ = self.rows()
        self.assertEqual(rows["C11"]["status"], "FOUND")
        self.assertIn("monitor point saved: yes; automatic return off", rows["C11"]["evidence"])
        self.assertEqual(rows["C12"]["status"], "FOUND")
        self.assertIn("1 enabled route(s); none running", rows["C12"]["evidence"])
        self.assertEqual((rows["C13"]["status"], rows["C14"]["status"]), ("FOUND", "FOUND"))
        self.assertIn("pan 1234, tilt 210", rows["C13"]["evidence"])
        self.assertEqual(rows["C15"]["status"], "NOT FOUND", "attribution is never assumed")
        self.assertIn("never as owner intent or permission", rows["C15"]["needed_for"])
        self.assertEqual(rows["C16"]["status"], "FOUND")
        rows, _, _ = self.rows(guard={"benable": 1, "bexistPos": 1, "timeout": 30}, ai_track=1,
                               patrol=[{"enable": 1, "running": 1}], recall_channel=0, channel=1)
        self.assertEqual(rows["C11"]["status"], "ATTENTION")
        self.assertIn("automatic return ON after 30 s", rows["C11"]["evidence"])
        self.assertIn("off the stage during a set", rows["C11"]["evidence"])
        self.assertEqual(rows["C12"]["status"], "ATTENTION")
        self.assertEqual(rows["C14"]["status"], "ATTENTION")
        self.assertEqual(rows["C16"]["status"], "ATTENTION", "nvr_channel 1 but presets recalled on channel 0")

    def test_unsupported_reads_are_reported_not_guessed(self):
        rows, _, _ = self.rows(curpos=False, missing=("GetPtzGuard", "GetPtzPatrol", "GetAiCfg"))
        for rid in ("C11", "C12", "C13", "C14"):
            self.assertEqual(rows[rid]["status"], "NOT FOUND", rid)
        self.assertNotIn("C13 shows", rows["C15"]["evidence"])
        rows, _, _ = self.rows(presets=[p for p in PRESETS if p["id"] != 18])
        self.assertEqual(rows["C9"]["status"], "NOT FOUND")

    def test_a_later_probe_shows_a_removed_or_renamed_preset(self):
        _, before, _ = self.rows()
        rows, _, _ = self.rows(previous=json.loads(json.dumps({"inventory": before["inventory"]})))
        self.assertEqual(rows["C17"]["status"], "FOUND")
        self.assertIn("all 4 earlier presets still saved with the same names", rows["C17"]["evidence"])
        changed = [p for p in PRESETS if p["id"] != 1]
        changed = [dict(p, name="Moved sign") if p["id"] == 17 else p for p in changed]
        changed.append({"channel": 0, "enable": 1, "id": 21, "name": "Ad break"})
        rows, _, _ = self.rows(presets=changed, previous=before)
        self.assertEqual(rows["C17"]["status"], "ATTENTION")
        self.assertEqual(rows["C17"]["evidence"], "removed: 1; renamed: 17; added: 21")

    def test_the_probe_can_never_write_presets_guard_or_patrol(self):
        for cmd in ("SetPtzPreset", "SetPtzGuard", "SetPtzPatrol", "PtzCtrl", "SetAiCfg", "SetPtzTattern"):
            with self.assertRaises(probe.ProbeRefused):
                probe.guard(cmd)
        self.assertTrue(all(c.startswith("Get") for c in probe.READ_ONLY))


class ProbeCliTests(unittest.TestCase):
    def setUp(self):
        self.home = sup.Home(sup.tmpdir(self))

    def cli(self, *args, call=None):
        import box2_stream
        call, sent = call or discovery_nvr()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(box2_stream, "AUDIT_FILE", self.home.paths.home / "audit.jsonl"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = box2_stream.run_camera_probe(list(args), dict(self.home.cfg, nvr_user=USER), transport=call)
        return rc, out.getvalue(), err.getvalue(), sent

    def test_json_baseline_then_compare(self):
        base = self.home.root / "presets.json"
        rc, _, _, _ = self.cli("--json", "--out", str(base))
        self.assertEqual(rc, 0)
        saved = json.loads(base.read_text())
        self.assertIn("inventory", saved)
        self.assertNotIn("Box2 sign", base.read_text())
        rc, out, _, _ = self.cli("--compare", str(base))
        self.assertEqual(rc, 0)
        self.assertIn("| C17 | Saved presets since the earlier probe | FOUND |", out)
        self.assertIn("| C9 | Preset 18, standby candidate | FOUND |", out)
        bad = self.home.root / "bad.json"
        bad.write_text("[1, 2]")
        for f in (bad, self.home.root / "missing.json"):
            rc, _, err, sent = self.cli("--compare", str(f))
            self.assertEqual((rc, sent), (2, []), "refused before the NVR is contacted")
            self.assertIn("earlier", err)

    def test_show_names_and_the_configured_candidate(self):
        import box2_stream
        rc, out, _, _ = self.cli("--show-names")
        self.assertIn('"Piano corner"', out)
        call, _ = discovery_nvr()
        o = io.StringIO()
        with mock.patch.object(box2_stream, "AUDIT_FILE", self.home.paths.home / "audit.jsonl"), \
                contextlib.redirect_stdout(o):
            box2_stream.run_camera_probe([], dict(self.home.cfg, nvr_user=USER, standby_candidate_preset_id=1,
                                                  privacy_preset_id=18), transport=call)
        self.assertIn("| C2 | Preset 18, privacy (wall sign) | FOUND |", o.getvalue())
        self.assertIn("| C9 | Preset 1, standby candidate | FOUND |", o.getvalue())


class ManualMovementTests(unittest.TestCase):
    """Standby must never show the room because someone moved the camera (owner comment 7447663329)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.store = sb.CalibrationStore(self.dir / "standby")

    def settle(self, v, t=10.0, frame=None):
        frame = scene() if frame is None else frame
        r = None
        for i in range(6):
            r = v.evaluate(frame, t + i * 0.4)
        return r, t + 2.4

    def test_uncalibrated_crop_only_where_the_director_placed_the_camera(self):
        v = sb.StandbyValidator(self.store, {})
        r, t = self.settle(v)
        self.assertEqual((r.state, r.show_sign, r.legacy), (sb.UNCALIBRATED, True, True))
        r = v.evaluate(scene(dx=70), t)  # panned in the Reolink app
        self.assertEqual((r.state, r.show_sign), (sb.MOVED, False), r)
        self.assertIn("Reolink app", r.reason)
        self.assertFalse(v.evaluate(scene(sign=False), t + 0.1).show_sign, "the room: never")
        r = v.evaluate(scene(), t + 0.2)
        self.assertEqual((r.state, r.show_sign), (sb.CONFIRMING, False), "back where it was placed: confirm first")
        self.assertTrue(v.evaluate(scene(), t + 0.3).show_sign)

    def test_light_changes_do_not_hide_the_sign(self):
        v = sb.StandbyValidator(self.store, {})
        _, t = self.settle(v)
        for i, gain in enumerate((0.9, 0.75, 0.6, 0.5, 0.45)):
            r = v.evaluate(scene(gain=gain), t + 70 * (i + 1))
            self.assertTrue(r.show_sign, (gain, r))

    def test_a_camera_that_never_settles_stays_on_the_card_until_placed_again(self):
        v = sb.StandbyValidator(self.store, {})
        r = None
        for i in range(70):  # moving the whole time, 28 s
            r = v.evaluate(scene(dx=(i % 2) * 40), 10.0 + i * 0.4)
            self.assertFalse(r.show_sign)
        self.assertEqual(r.state, sb.MOVED)
        self.assertIn("did not settle", r.reason)
        self.assertFalse(v.evaluate(scene(), 40.0).show_sign, "still: but the placement window has passed")
        v.reset()  # the Director recalls the standby preset (a transition, a restart)
        r, _ = self.settle(v, t=50.0)
        self.assertTrue(r.show_sign)

    def test_the_directors_own_slew_keeps_the_deployed_behaviour(self):
        v = sb.StandbyValidator(self.store, {})
        r = v.evaluate(scene(dx=80), 10.0, slew_until=12.0)
        self.assertEqual((r.state, r.legacy), (sb.UNCALIBRATED, True), "covered by the service's held picture")
        r, _ = self.settle(v, t=12.0)
        self.assertTrue(r.show_sign, "the reference is taken after the slew")

    def test_calibrated_sign_is_rechecked_on_every_frame(self):
        self.store.save(scene(), ROI, now=1_800_000_000.0, preset_id=17)
        v = sb.StandbyValidator(self.store, {}, preset_id=17)
        v.evaluate(scene(), 100.0)
        r = v.evaluate(scene(), 100.6)
        self.assertEqual(r.state, sb.VERIFIED)
        r = v.evaluate(scene(dx=90), 100.7)  # within the 0.5 s between full readings
        self.assertEqual((r.state, r.show_sign), (sb.MOVED, False))
        r = v.evaluate(scene(), 100.8)
        self.assertFalse(r.show_sign, "until the next full reading confirms the sign again")

    def test_a_calibration_counts_only_on_its_own_preset(self):
        cal = self.store.save(scene(), ROI, now=1_800_000_000.0, preset_id=17)
        before = (self.dir / "standby" / sb.CAL_FILE).read_bytes()
        v = sb.StandbyValidator(self.store, {}, preset_id=18)
        self.assertIsNone(v.calibration)
        self.assertEqual(v.mismatch, 17)
        self.assertFalse(v.legacy_allowed, "not the unverified crop either")
        r = v.evaluate(scene(), 10.0)
        self.assertEqual((r.state, r.show_sign), (sb.UNCALIBRATED, False))
        self.assertIn("saved on preset 17; standby uses preset 18", r.reason)
        self.assertEqual((self.dir / "standby" / sb.CAL_FILE).read_bytes(), before, "kept untouched")
        v17 = sb.StandbyValidator(self.store, {}, preset_id=17)
        self.assertEqual(v17.calibration.version, cal.version)
        import box2_stream
        rows = box2_stream._standby_preflight({"privacy_preset_id": 18}, self.dir / "config.json")
        self.assertEqual(rows[0][0], "WARN")
        self.assertIn("saved on preset 17, but standby uses preset 18", rows[0][2])
        self.assertEqual(box2_stream._standby_preflight({}, self.dir / "config.json")[0][0], "PASS")
        for cfg in ({"privacy_preset_id": 16}, {"standby_candidate_preset_id": 16}):
            rows = box2_stream._standby_preflight(cfg, self.dir / "config.json")
            self.assertEqual(rows[0][0], "FAIL", "a preset collision: standby would aim at the stage")


RUNTIME = sorted(p for p in sup.JETSON.glob("box2_*.py"))


class PrivacyInvarianceTests(unittest.TestCase):
    def test_no_module_saves_renames_or_deletes_presets_guard_or_patrol(self):
        writes, ptz_ops = set(), set()
        for path in RUNTIME:
            text = path.read_text()
            for cmd in re.findall(r"['\"]cmd['\"]\s*:\s*['\"](\w+)['\"]|cmd=(\w+)&", text):
                c = cmd[0] or cmd[1]
                if not c.startswith("Get") and c not in ("Login", "Logout"):
                    writes.add(c)
            if "'PtzCtrl'" in text or '"PtzCtrl"' in text:
                ptz_ops |= set(re.findall(r"'op':\s*'(\w+)'", text)) - {"ZoomPos", "FocusPos"}
        self.assertTrue(writes <= {"PtzCtrl", "StartZoomFocus", "SetAiCfg", "SetIsp"}, writes)
        self.assertEqual(ptz_ops, {"ToPos"}, "the only pan/tilt command recalls a saved preset")
        for path in RUNTIME:
            for forbidden in ("SetPtzPreset", "SetPtzGuard", "SetPtzPatrol", "SetPtzTattern"):
                if path.name != "box2_camera_probe.py":
                    self.assertNotIn(forbidden, path.read_text(), path.name)

    def test_camera_position_is_never_an_input_to_authority(self):
        import box2_authority
        src = Path(box2_authority.__file__).read_text()
        for word in ("preset", "ptz", "PtzCurPos", "standby_framing", "box2_standby", "camera_probe"):
            self.assertNotIn(word.lower(), src.lower(), word)
        verdict_fields = set(sb.Verdict.__dataclass_fields__)
        self.assertFalse(verdict_fields & {"mode", "authorities", "room_audio", "mic", "capture", "public"},
                         "a standby verdict chooses the sign or the card, nothing else")

    def test_chat_and_remote_sources_have_no_camera_control(self):
        import box2_gateway as gw
        ids = set(gw.default_registry().ids())
        self.assertIn("cue.clear", ids)
        for cid in ids:
            self.assertFalse(re.search(r"ptz|preset|pan|tilt|zoom|focus|guard|patrol|camera\.", cid), cid)
        for word in list(gw.PRIVILEGED_CHAT) + list(gw.PUBLIC_CHAT):
            self.assertFalse(re.search(r"ptz|preset|cam|zoom|focus", word), word)


if __name__ == "__main__":
    unittest.main()
