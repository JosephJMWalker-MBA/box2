"""Retain all R2 hold/privacy and synthetic mixer checks on the quality candidate."""
from pathlib import Path
import tempfile
import unittest

from tools.deploy.prepare_box2 import stage


class StageQualityIntegration(unittest.TestCase):
    def test_real_r2_and_quality_on_both_baselines(self):
        with tempfile.TemporaryDirectory() as tmp:
            for base in ("prod", "p1r"):
                with self.subTest(base=base):
                    receipt = stage("quality", base, Path(tmp)/base)
                    self.assertTrue(receipt["inverse_verified"])
                    self.assertFalse(receipt["installed"])
