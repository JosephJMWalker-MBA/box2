"""Exercise the patched baseline, including old status files and fresh platform evidence."""
import unittest
from datetime import datetime, timezone
from pathlib import Path

from tools.jetson import box2_authority as A, box2_showstart as S


class LocalScope(unittest.TestCase):
    def test_pipeline_compiles(self):
        for name in ("box2_stream.py", "box2_console.py", "box2_control.py"):
            path = Path(S.__file__).with_name(name)
            compile(path.read_text(), name, "exec")

    def test_destination_is_independent(self):
        now = datetime(2026, 12, 20, 3, tzinfo=timezone.utc)
        status = dict(state="live", operating_mode="public_stage", view="stage", frame=50)
        for age, delta, state, expected in [(1,0,"live","live"), (11,0,"live","unknown"),
                                          (0,0,"offline","offline"), (1,36,"offline","unknown"),
                                          (1,-5,"live","unknown"), (1,1,"anything","unknown")]:
            status["delivery"] = dict(platform=state, checked=now.timestamp()-delta)
            pf = S.preflight({"desired":"on"},now,A.ShowSchedule(),A.AuthorityPolicy(),False,status,age)
            self.assertEqual(pf["twitch"], expected)
            self.assertNotEqual(pf["verdict"], "LIVE")
            self.assertIn("Twitch reports "+expected, " ".join(S.preflight_lines(pf)))
