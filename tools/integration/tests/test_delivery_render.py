"""The composed candidates must still run on generated media with no authority or credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.integration import build as B


class LocalProgram(unittest.TestCase):
    def test_dry_run_never_publishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for base in ("prod", "p1r"):
                with self.subTest(base=base):
                    b = B.build_stack(["d1","t1"], base, root, tests="candidate")
                    self.assertTrue(b.tests_ok, b.tests_tail)
                    home = root/("home-"+base)
                    home.mkdir()
                    (home/"ticker.json").write_text(json.dumps(dict(editorial_cache=True)))
                    env = dict(os.environ, BOX2_HOME=str(home), HOME=str(home))
                    # Keep all confirmation, idempotence, private standby and show-start assertions.
                    check = subprocess.run([sys.executable, "-m", "unittest",
                                            "tools.jetson.tests.test_m5_console.ControlTests",
                                            "tools.jetson.tests.test_i14_show_start"],
                                           cwd=b.worktree, env=env, capture_output=True, text=True, timeout=180)
                    self.assertEqual(check.returncode,0,check.stderr[:1200])
                    self.assertNotIn("skipped=",check.stderr)
                    result = subprocess.run([sys.executable, str(b.worktree/"tools/jetson/box2_stream.py"),
                                             "dry-run","--seconds","8","--view","stage"],
                                            cwd=b.worktree,env=env,capture_output=True,text=True,timeout=240)
                    self.assertEqual(result.returncode,0,result.stderr[-500:])
                    report=json.loads(result.stdout[result.stdout.index("{"):])
                    self.assertEqual(report.get("result"),"PASS",report)
                    self.assertFalse((home/"delivery-book.json").exists())
