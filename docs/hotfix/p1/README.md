# P1 broadcast reliability hotfix (owner-approved deployment only)

One commit on top of the Issue #14 hotfix (`c74ccbb`), which is itself one commit on top of `ab97b31` (the
deployed revision). It contains none of the Issue #11 work.

- **Installed:** on top of `c74ccbb`, only `tools/jetson/box2_stream.py` changes. Against the deployed
  `ab97b31`, the install changes these files, because the Issue #14 fix comes with it:
  - `box2_stream.py`, `box2_authority.py`, `box2_control.py` and `box2_capture.py`;
  - `box2_console.py` and `console/console.js`;
  - one new file, `box2_showstart.py`.

  `stage_director/` and the systemd unit are unchanged.
- **Not installed:** the commit also carries its test (`tools/jetson/tests/test_p1_frame_clock.py`) and the
  offline bench (`tools/m0/p1_av_bench.py`). `install_service.sh` does not copy them.

| File | What | SHA-256 |
|---|---|---|
| `p1-hotfix.bundle` | ref `p1-hotfix`: `c74ccbb` and the P1 commit `5e748955cfe61cf96d85abe5da11cd3367fa49af` (needs `ab97b31`, which every clone of `claude/practical-gates-mq8k03` has) | `200b10de99d95b082e85759f054d858ae44911662faff072b1ff20d7a7c69c4a` |
| `expected-before-ab97b31.sha256` | the 34 files `~/box2-stream` must hold before the install, the unit included (`sha256sum -c`, run from `~/box2-stream`) | `e776f9a24e8c1587c0d7cd60884c56e21f2987028cb7384068f042e513529548` |
| `expected-after-5e74895.sha256` | the 35 files it must hold after the install, the unit included | `944e994cf72df4c0446827aa0f84145ac906b1568807d014265c07fd69bcc889` |
| `0001-p1-frame-clock.patch` | the P1 change alone as a readable patch; `git apply --check` passes on `ab97b31`, and it is exactly the bundle's last commit | `76a0d29c3e73a6f769a91e61354ffdf621929898992c43bdbfb0884b6122c1bf` |

How to install it, verify it and undo it: `docs/runbooks/P1_INSTALL_DAY.md`, as checkpoints CP0 to CP9 and
R. Each step is run by `tools/deploy/p1_install.py`, which checks this folder's files against the SHA-256
values above (built into the tool), refuses during the show window, and changes nothing when a check fails.
Start with its read-only `diagnose`. The reasons and criteria are in
`docs/runbooks/BROADCAST_RELIABILITY.md`. Capture the Dec 7 evidence first (`P1_INSTALL_DAY.md`, CP2). What
it changes, why, and the evidence: `docs/audit/P1_BROADCAST_RELIABILITY_EVIDENCE_2026-12-08.md`.

The same change is also on `claude/practical-gates-mq8k03`, merged with the Issue #11 work. That version is
not the one to deploy for this incident.

Checked here (not on the Jetson):

- `git bundle verify` passes. A fresh clone of the branch fetches the bundle, adds the worktree and prints
  `5e74895…`, `c74ccbb…`, `ab97b31…`.
- Full suite on `5e74895`: 317 tests, 0 failures, 0 skips.
