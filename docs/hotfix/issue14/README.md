# Issue #14 hotfix (for owner-approved deployment only)

One commit on top of `ab97b31` (M1 + M2 + M5, the revision believed to be in production). It contains
none of the Issue #11 work.

| File | What | SHA-256 |
|---|---|---|
| `issue14-hotfix.bundle` | the exact commit `c74ccbb9f8e02ee087bfe5c71c14305d806ac9c5` (fetch it, then check it out) | `24793e8a1e8a98afd906da883d6adac45b6a83bc3451abdeff8bed83b17878ff` |
| `0001-issue-14-hotfix.patch` | the same change as a readable patch (`git apply --check` passes on `ab97b31`) | `0ed334f97d28af13caaefb037dc54dde4b6f271332e2564af6c89a0e9aec5d3e` |

How to use it: `docs/runbooks/SHOW_START.md` §3 (capture first, then stage, then install with your
approval). What it changes and the evidence: `docs/audit/ISSUE14_SHOW_START_EVIDENCE_2026-12-07.md`.

The same fix is also on `claude/practical-gates-mq8k03`, merged with the Issue #11 work. That version is
not the one to deploy for the incident.
