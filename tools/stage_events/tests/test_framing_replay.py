"""#27. Scope the failure to a specific code path and test the alternate inputs."""
import hashlib
from pathlib import Path
import unittest

from .framing_replay import replay


def trace(**options):
    return {r["t"]: r for r in replay(**options)}


class FramingReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = trace()

    def test_reused_vision_logic_matches_issue14_pin(self):
        root = Path(__file__).resolve().parents[3]
        manifest = root / "docs/hotfix/issue14/expected-after-c74ccbb.sha256"
        expected = {path: digest for line in manifest.read_text().splitlines()
                    if line and not line.startswith("#") for digest, path in [line.split()]}
        for module in ("tracking", "framing", "geometry", "cinematography"):
            path = f"stage_director/{module}.py"
            self.assertEqual(hashlib.sha256((root / path).read_bytes()).hexdigest(), expected[path])

    def test_hold_can_choose_close_then_wide_without_an_exit(self):
        r = self.r
        self.assertEqual(len(r), 1221)
        self.assertTrue(all(x["verified"] and x["stage_authorized"] and x["floor"] == "occupied"
                            and x["frame_age_ms"] == 0 for t, x in r.items() if t >= 24))
        self.assertTrue(r[30]["reference"])
        self.assertEqual(r[30.5]["command"], 10)
        self.assertFalse(any(r[t]["reference"] for t in r if 30.5 <= t <= 51.5))
        self.assertEqual(r[37.5]["candidates"], 0)
        self.assertEqual(r[48.5]["reason"], "stationary_expressive_delivery")
        self.assertEqual(r[48.5]["command"], 14)
        self.assertEqual(r[51.45]["since_match"], 14)
        self.assertEqual(r[51.45]["tracking"], "holding")
        self.assertEqual(r[51.5]["tracking"], "lost")
        self.assertEqual(r[51.5]["reason"], "tracking_recovery_wide")
        self.assertEqual(r[51.5]["command"], 5)
        self.assertIsNone(r[51.5]["observed_lens"])
        self.assertGreater(r[51.5]["zoom"], 1.15)
        self.assertEqual(r[51.5]["target"], 1)

    def test_target_asr_and_ducking_drop_before_gain_and_set(self):
        r = self.r
        self.assertTrue(r[54.25]["asr"])
        self.assertTrue(r[54.25]["duck_input"])
        self.assertLessEqual(r[54.3]["zoom"], 1.15)
        self.assertEqual(r[54.3]["target"], 0)
        self.assertFalse(r[54.3]["asr"])
        self.assertFalse(r[54.3]["duck_input"])
        self.assertGreater(r[54.3]["gain"], .9)
        self.assertFalse(r[56.15]["gated"])
        self.assertTrue(r[56.2]["gated"])
        self.assertEqual(r[59.5]["gain"], 0)
        self.assertTrue(r[79.2]["set_active"])
        self.assertFalse(r[79.25]["set_active"])
        self.assertTrue(r[79.25]["speaking"])

    def test_contrast_only_matters_with_a_reference(self):
        for background, shirt in ((16, 23), (180, 187), (16, 34), (180, 220)):
            with self.subTest(background=background, shirt=shirt):
                fixed = trace(background=background, shirt=shirt, optical=False)
                self.assertEqual(fixed[38]["torso_delta"], shirt - background)
                self.assertEqual(fixed[60]["gated"], shirt - background < 18)
                moved = trace(background=background, shirt=shirt)
                self.assertIsNone(moved[38]["torso_delta"])
                self.assertTrue(moved[60]["gated"])

    def test_profile_fallback_survives_occlusion_and_speech_pause(self):
        r = trace(profile=True)
        self.assertFalse(r[50]["speaking"])
        self.assertEqual(r[50]["profile"], 1)
        self.assertTrue(all(x["target"] for t, x in r.items() if t >= 24))
