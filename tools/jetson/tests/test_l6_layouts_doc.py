"""L6 (Issue #11): the adaptive-layouts runbook (docs/runbooks/ADAPTIVE_LAYOUTS.md) runs as written.

Same method as the owner command reference (test_owner_commands_doc): the program is installed into a temporary
home and every ``run`` block is executed in order as ``python3 ~/box2-stream/box2_stream.py ...``; ``refuses``
blocks must be refused (exit 2) and change nothing. The repository's ChessHeat fixtures (two real ChessHeat
records and the labelled synthetic studies) are placed in ~/box2-stream/chessheat first. No camera, stream
service, ChessHeat, Stockfish or network is involved.
"""
import json
import shutil
import unittest
from pathlib import Path

try:
    from tools.jetson.tests import m5_support as sup  # noqa: F401
    from tools.jetson.tests import test_owner_commands_doc as doc
except ImportError:  # run from tools/jetson
    from tests import m5_support as sup  # type: ignore  # noqa: F401
    from tests import test_owner_commands_doc as doc  # type: ignore

import box2_control  # noqa: E402

PAGE = doc.RUNBOOKS / "ADAPTIVE_LAYOUTS.md"
FX = Path(__file__).parent / "fixtures" / "chessheat"


class LayoutsRunbookTests(unittest.TestCase):
    def test_adaptive_layouts_runbook_runs_as_written(self):
        doc.OwnerCommandsDocTests.check_markers(self, PAGE)
        doc.OwnerCommandsDocTests.check_names(self, PAGE)
        box = doc.Sandbox(self)
        feed = box.prog / "chessheat"
        (feed / "library").mkdir(parents=True)
        shutil.copy(FX / "real_attribution_startpos.json", feed / "current.json")
        shutil.copy(FX / "real_paired_e2e4.json", feed / "library" / "e2e4.json")
        shutil.copy(FX / "synthetic_studies.json", feed / "studies.json")
        state_before = box.paths.state.read_text()
        ran, refused = doc.OwnerCommandsDocTests.execute(self, PAGE, box)
        self.assertGreaterEqual(ran, 16)
        self.assertEqual(refused, 2)
        # What the page said would happen, happened.
        stills = box.root / "layout-previews"
        for name in ("chessheat_live-standby.png", "chess_chill-private.png", "position_study-standby.png",
                     "house_sign-private.png", "stage_first-live.png", "between_sets-public.png", "contact-sheet.jpg"):
            self.assertGreater((stills / name).stat().st_size, 1000, name)
        self.assertTrue((box.root / "chess-chill.png").read_bytes().startswith(b"\x89PNG"))
        layout = json.loads((box.prog / "layout.json").read_text())
        self.assertIsNone(layout["hold"], "the page releases its hold")
        self.assertIsNone(layout["rotation"], "the page returns the rotation to config.json")
        self.assertEqual(layout["guide"], [], "the page removes its guide line")
        rows = json.loads((box.prog / "messages.json").read_text())["messages"]
        self.assertEqual([(r["segments"], r["phases"]) for r in rows], [(["chess_chill"], ["house"])])
        self.assertEqual(box.paths.state.read_text(), state_before, "no command on the page changed the room")
        self.assertIsNone(box2_control.active_request(box2_control.read_state(box.paths)))
        audit = box.paths.audit.read_text()
        self.assertIn("layout.hold", audit)
        self.assertNotIn("Chess & Chill every weekday afternoon", audit, "guide text is never audited")
        self.assertNotIn("Tea and coffee", audit, "ticker text is never audited")


if __name__ == "__main__":
    unittest.main()
