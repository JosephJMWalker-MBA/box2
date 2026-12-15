#!/usr/bin/env python3
"""Run every BOX2 Python test suite and fail on errors, failures *or skips*.

A skipped privacy test is not a passing privacy test, so CI treats any skip as a
failure unless the test id is listed in ALLOWED_SKIPS with a reason.

    python3 tools/ci/run_tests.py            # from the repository root
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SUITES = (
    # (start dir, top-level dir)
    ("stage_director/tests", "stage_director/tests"),
    ("tools/jetson/tests", "."),
    ("tools/m0/tests", "."),
    ("tools/deploy/tests", "."),
    ("tools/obs_friday/tests", "."),
    ("tools/program_engine/tests", "."),
    ("tools/stage_occupancy/tests", "."),
    ("tools/p1_candidate/tests", "."),
    ("tools/programming/tests", "."),
    ("tools/occupancy_integration/tests", "."),
    ("tools/control_center/tests", "."),
    ("tools/stage_events/tests", "."),
    ("tools/audience/tests", "."),
    ("tools/maintenance/tests", "."),
    ("tools/hazards/tests", "."),
    ("tools/integration/tests", "."),
)
ALLOWED_SKIPS: dict[str, str] = {
    # "module.Class.test_name": "reason a skip is acceptable",
}


def main() -> int:
    os.chdir(REPO)
    sys.path.insert(0, str(REPO))
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for start, top in SUITES:
        if (REPO / start).is_dir():
            suite.addTests(loader.discover(start_dir=start, top_level_dir=top))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    bad_skips = [(t.id(), why) for t, why in result.skipped if t.id() not in ALLOWED_SKIPS]
    for test_id, why in bad_skips:
        print(f"SKIP NOT ALLOWED: {test_id}: {why}")
    print(f"ran={result.testsRun} failures={len(result.failures)} errors={len(result.errors)} "
          f"skipped={len(result.skipped)} disallowed_skips={len(bad_skips)}")
    return 0 if result.wasSuccessful() and not bad_skips else 1


if __name__ == "__main__":
    sys.exit(main())
