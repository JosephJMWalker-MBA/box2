# P1 revision (offline candidate; installing it needs separate owner approval)

One commit on top of the P1 hotfix (`5e74895`), which is on the Issue #14 fix (`c74ccbb`), which is on
`ab97b31` (the deployed revision). It contains none of the Issue #11 work, and neither the stage-occupancy
policy nor the Friday program engine.

- **Installed:** on top of `c74ccbb` (the show-start fix, installed first with its own approval), only
  `box2_stream.py` changes. The other 34 installed files are byte-identical to `c74ccbb` and `5e74895`.
- **Not installed:** the commit also carries its tests (`tools/jetson/tests/test_p1_revision.py`), the offline
  bench (`tools/m0/p1_av_bench.py`) and the encoded A/V sync probe (`tools/m0/av_sync_probe.py`).
  `install_service.sh` does not copy them.

| File | What | SHA-256 |
|---|---|---|
| `p1r-revision.bundle` | ref `p1r-revision`: `c74ccbb`, `5e74895` and the revision `5feca6fdc24ee82201aac515e7783862063078f2` (needs `ab97b31`, which every clone of `claude/practical-gates-mq8k03` has) | `92b678889ce28529c934546ce222c22d72b9df3f989d1f16cb16dc4f1494be5b` |
| `expected-after-p1r.sha256` | the 35 files `~/box2-stream` must hold after the install, the unit included (`sha256sum -c`, run from `~/box2-stream`). Before the install it must match `docs/hotfix/issue14/expected-after-c74ccbb.sha256` | `a061def5c793ab42471832cfc16b6dfe3666d632f11fa0486aafd46ad30e552e` |
| `0001-p1-revision.patch` | the revision alone as a readable patch; it applies on `5e74895` and is exactly the bundle's last commit | `2d8805f355b326219a438476a74c0a316255b69faf7f838d4615eb68b6724d6c` |

How to install it, qualify it and undo it: `docs/runbooks/P1_REVISION_QUALIFICATION.md`. Each step runs through
`tools/deploy/p1_install.py --target p1r`, which checks these files against the SHA-256 values above (built
into the tool), refuses during the show window and on any production that is not `c74ccbb`, and changes
nothing when a check fails. Its rollback restores `c74ccbb`, so the show-start fix stays.

What it changes, the tests, the bench and what is still not established:
`docs/audit/P1_REVISION_EVIDENCE_2026-12-12.md`.

CI fetches this bundle and runs the candidate's own suite at its exact commit on every push.
