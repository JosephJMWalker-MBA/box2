# P1 broadcast reliability hotfix (owner-approved deployment only)

One commit on top of the Issue #14 hotfix (`c74ccbb`), which is itself one commit on top of `ab97b31` (the
deployed revision). It contains none of the Issue #11 work. Only `tools/jetson/box2_stream.py` changes.

| File | What | SHA-256 |
|---|---|---|
| `p1-hotfix.bundle` | ref `p1-hotfix`: `c74ccbb` and the P1 commit `P1_COMMIT` (needs `ab97b31`, which every clone of `claude/practical-gates-mq8k03` has) | `BUNDLE_SHA` |
| `0001-p1-frame-clock.patch` | the P1 change alone as a readable patch; `git apply --check` passes on `ab97b31` and on `c74ccbb` | `PATCH_SHA` |

How to install it, verify it and undo it: `docs/runbooks/BROADCAST_RELIABILITY.md` §5. Capture the Dec 7
evidence first (§1). What it changes, why, and the evidence: `docs/audit/P1_BROADCAST_RELIABILITY_EVIDENCE_2026-12-08.md`.

The same change is also on `claude/practical-gates-mq8k03`, merged with the Issue #11 work. That version is
not the one to deploy for this incident.
