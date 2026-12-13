# Integration candidates

Offline builds of new broadcast features on the pinned broadcast revisions, for review before any deployment.
The design record, gates and rollback are in `docs/design/INTEGRATION_CANDIDATES.md`.

| Folder | Candidate | Switch (default off) |
|---|---|---|
| `r1_program_panel/` | R1: program panel beside the stage picture | `program_panel.enabled` |
| `r2_stage_gate/` | R2: occupancy decides the stage microphone; the stage director's hold | `stage_gate.occupancy`, `stage_gate.hold` |

Each folder has `CANDIDATE.json` (files, vendored files pinned by SHA-256, patches, tests), its new modules,
its patches to `box2_stream.py` and `install_service.sh`, and its tests (installed under `tools/jetson/tests/`
in the candidate commit).

```
python3 -m tools.integration.build r1 --base prod                 # production (c74ccbb)
python3 -m tools.integration.build r2 --base p1r --tests full     # P1 revision candidate (5feca6f), whole suite
python3 -m tools.integration.build r1,r2 --base prod --out DIR    # stacked; patch, bundle, checksums
```

The build clones this repository without a checkout into a temporary folder, fetches the base from its pinned
bundle in `docs/hotfix/`, checks the base commit, applies the candidate, commits with a fixed author and date,
and runs the tests. It never touches the Jetson, this working tree or the pinned folders.

After changing any candidate file, regenerate `EXPECTED.json` (the reproducible commit ids the tests check). The
build runs git without the system or user configuration and never signs, so the ids are the same on every
machine (a user's commit signing once made them differ between a workstation and CI):

```
python3 - <<'PY'
import json, tempfile
from pathlib import Path
from tools.integration import build as BD
out = {}
with tempfile.TemporaryDirectory() as tmp:
    for name in ("r1", "r2", "r1,r2"):
        for base in ("prod", "p1r"):
            b = BD.build_stack(name.split(","), base, Path(tmp))
            out.setdefault(name, {})[base] = {"commit": b.commit, "changed": b.changed}
Path("tools/integration/EXPECTED.json").write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
PY
```

## Known intermittent failure: P1R's own real-time bench

On CI run 49144989612 (commit a43a6cd), the p1r job failed one of 384 tests: P1R's
`BenchToolTests.test_real_stream_keeps_real_time_with_slow_frames` (`tools/jetson/tests/test_p1_frame_clock.py`
at 5feca6f) saw one audio gap run (4 windows of 10 ms) where it requires none.

It is P1R's bench, not R1 or R2. The same bench, 28 s with 5 heavy frames of 250 ms each, run 6 times on each build
here, alternating:

| Build | Runs with a gap | Detail |
|---|---|---|
| P1R alone | 1 of 6 | gap_runs 1, gap_windows 4: the same numbers as CI |
| P1R with R1 and R2 | 0 of 6 | |

The bench measures real time on a shared machine, so a busy runner can make it fail. P1R and its tests are pinned
and are not changed here, and the job is not set to retry: a failure stays visible. It is CI-machine evidence only;
P1R's physical qualification (CP7 to CP9 on the Jetson) is what decides P1R.
