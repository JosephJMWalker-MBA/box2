# Show start alone (Issue #14): install checkpoints

> **Not authorized yet.** This runbook prepares an owner-run install. Each production step (CP5, CP6, R)
> needs the owner's separate approval. Nothing here has run on the Jetson.

## What this installs, and why on its own

- **The commit:** `c74ccbb`, which is `ab97b31` plus the Issue #14 show-start fix only. It does not include
  the P1 frame clock.
- **Why now:** P1 (`5e74895`, which contains this fix) failed CP7 on Dec 11 and was rolled back to `ab97b31`.
  The show-start fix should not wait for the P1 render-rate repair.
- **What changes in `~/box2-stream`:** 35 files, the same set the P1 hotfix installs. 34 are byte-identical to
  `5e74895`; only `box2_stream.py` differs (`docs/hotfix/issue14/expected-after-c74ccbb.sha256`).
- **Later, P1 on top:** a P1 revision built on `c74ccbb` changes only `box2_stream.py`, so a P1 rollback would
  return to `c74ccbb` and keep the show-start fix.

## How the commands protect production

The same guarded tool as P1, with `--target show-start`:

- **Its own records:** `~/box2-showstart-install/` (the P1 records in `~/box2-p1-install/` are never written).
- **Its own worktree:** `~/box2-showstart-hotfix`, checked out from the pinned bundle
  `docs/hotfix/issue14/issue14-hotfix.bundle` (SHA-256 `24793e8a…78ff`, head `c74ccbb9`). The history must be
  exactly `c74ccbb <- ab97b31`.
- **The same refusals as P1:**
  - nothing from 8:30 PM to 2:30 AM;
  - deadlines: stage by 7:15 PM, install by 7:30 PM, restart by 7:40 PM, rollback by 8:20 PM;
  - never as root; the clock must be synchronized;
  - production must match `ab97b31` (all 34 files) before install: **it refuses on top of `5e74895`**;
  - the two tracks never run at the same time.
- **Running-code check after restart:** `status.json` must carry the `show` block and no `frame_clock` block.
  `ab97b31` writes neither; `5e74895` writes both.
- **No speed check at restart:** `c74ccbb` does not report `speed_60s`. CP7 below covers the broadcast.

## CP0. Read-only diagnostic (any time)

```bash
git -C ~/box2-p1 fetch origin claude/practical-gates-mq8k03 && git -C ~/box2-p1 checkout claude/practical-gates-mq8k03 && git -C ~/box2-p1 pull --ff-only origin claude/practical-gates-mq8k03
```

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py diagnose --target show-start
```

Before CP1 the only expected FAIL is `~/box2-showstart-hotfix does not exist yet`.

## CP1. The worktree (no production change)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py fetch-hotfix --target show-start
```

## CP2. Captures and camera presets (read-only)

- **Captures:** already done. `~/box2-i14-evidence-20261212T171548Z` and `~/box2-p1-evidence-…` count.
- **Camera presets:** the record kept for P1 (`~/box2-p1-install/camera-presets-before.json`) is accepted and
  named. If there is none, take the Reolink preset-list screenshot and add `--presets-screenshot` at CP3.

## CP3. Preserve production (read-only for production)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py preserve --target show-start
```

## CP4. Stage (no production change; by 7:15 PM)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py stage --target show-start
```

## CP5. Install without restart (production change: approval needed; by 7:30 PM; nobody on stage)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py install --target show-start
```

## CP6. Restart onto the fix (production restart: approval needed; by 7:40 PM)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py restart --target show-start
```

## CP7. Checks the same afternoon (read-only)

```bash
box2-stream show status
```

It should say READY. Then the pre-show checklist in `SHOW_START.md` §2 before the show.

**The proof is the next show night:** an automatic 9 PM start with no manual command, recorded as in
`SHOW_START.md` §4 (P1, with a phone screen recording off the venue network, and `box2-stream audit 20`
showing `show_start_verified`). Issue #14 stays open until then.

## R. Roll back (2:30 AM – 8:20 PM only)

```bash
python3 ~/box2-p1/tools/deploy/p1_install.py rollback --target show-start
```

It verifies its source first, restores all 34 `ab97b31` files and `INSTALLED_FROM.txt`, restarts, and checks
that the running code reports neither `show` nor `frame_clock`. After a rollback, run `box2-stream auto` before
the next show (the old code holds a standby the fix wrote).

Never use the `ROLLBACK.sh` that the installer leaves in `~/box2-stream/.backup/`. `c74ccbb` has the same
`install_service.sh` as `5e74895`, so its script has the same faults as hazard H1: no time guard, no source
check, and `INSTALLED_FROM.txt` left naming the removed version.
