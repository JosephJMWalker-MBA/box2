import hashlib
from pathlib import Path
import tempfile
import unittest

from tools.deploy.prepare_box2 import baseline, stage, verify_installed


class Preparation(unittest.TestCase):
    def test_pinned_guards_and_modified_install(self):
        self.assertEqual(len(baseline("prod")),35)
        self.assertEqual(len(baseline("p1r")),35)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"program.py"
            p.write_bytes(b"one")
            want = {p.name:hashlib.sha256(b"one").hexdigest()}
            verify_installed(want,Path(tmp))
            p.write_bytes(b"two")
            with self.assertRaises(ValueError):
                verify_installed(want,Path(tmp))

    def test_no_replace_and_inverse(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/"delivery"
            receipt = stage("delivery","prod",target)
            self.assertFalse(receipt["installed"])
            self.assertTrue(receipt["inverse_verified"])
            self.assertFalse(receipt["base_checked"])
            for name,expected in receipt["artifacts"].items():
                self.assertEqual(hashlib.sha256((target/name).read_bytes()).hexdigest(),expected)
            with self.assertRaises(ValueError):
                stage("delivery","prod",target)
