"""Retain all R2 hold/privacy and synthetic mixer checks on the quality candidate."""
from pathlib import Path
import tempfile
import unittest

from tools.integration import build as B


class StageQualityIntegration(unittest.TestCase):
    def test_real_r2_and_quality_on_both_baselines(self):
        with tempfile.TemporaryDirectory() as tmp:
            for base in ("prod", "p1r"):
                with self.subTest(base=base):
                    b = B.build_stack(["r2", "q1"], base, Path(tmp), tests="candidate")
                    self.assertTrue(b.tests_ok, b.tests_tail)
