# G2 quality • R2 then Q1 • HOLD

Apply the [common prerequisites and recovery checkpoint](G2_DELIVERY.md) in full. This track starts on clean c74ccbb. It cannot follow an installed d1 or P1R build. Returning to baseline requires its own approval. Retain the [P1R CP0–CP9 gates](P1_REVISION_QUALIFICATION.md), [previous audio failure](https://github.com/JosephJMWalker-MBA/box2/issues/10#issuecomment-7890955790), [physical acceptance thresholds](BROADCAST_RELIABILITY.md) and G5 privacy checks before G6. No stage work or configuration change is authorized.

## Offline preparation

```sh
python3 -m tools.deploy.prepare_box2 quality --base prod --out "$(mktemp -d)/r2-q1"
python3 -m unittest -v tools.deploy.tests.test_g2_rehearsal.Rehearsal.test_quality
python3 -m unittest tools.integration.tests.test_stage_quality_build
```

Require **3b635ec15351fc25c970718bd1802716f804b229** for the complete R2,Q1 stack on prod, matching [expected hashes](../../tools/integration/EXPECTED.json), both candidate suites and source reversal. Missing NumPy, OpenCV or another dependency blocks the affected tests. Never qualify the stack from a file round trip alone.

## Quality installation sequence after separate approval

1. Check stage_gate and all external override sources. Require occupancy and shadow off for initial load. Do not enable hold or alter an existing hold. If safe preservation is unclear, stop. Preserve calibration, capture permissions, audio routing, caption settings and operator data. Verify a clean baseline and fence service launches as described in the common procedure.
2. Add box2_occupancy_policy.py, box2_occupancy_detector.py, box2_stage_gate.py and box2_quality.py in order. Replace only box2_stream.py last. Use the final combined sources from tools/jetson. No intermediate R2 service start. Never install the changed packaging script or tests. Require the five target digests, other 34 baseline entries, unit, metadata, modes and original settings.
3. A separately approved restart must establish one unchanged delivery route, working privacy, recording recovery, existing mic decision and no detector authority. Verify fresh decode cadence, actual crop, mic missing/full-scale chunks, gate target, caption latency and resource deltas. Compare the original G1 and repeat independent playback. Any exposed note, lost authority, abnormal recording state, unexplained gate change, frame stall or overload stops the trial.
4. Shadow requires a separate owner decision after calibrated source and acquisition-age checks. Only stage_gate.shadow may be enabled with stage_gate.occupancy false. Confirm the existing decision remains authoritative, hold and isolation still win and shadow cannot open audio or captions. The [single 90-second trial](DEC19_RESTORATION.md) remains separately gated. No tuning of gain, bitrate, model or thresholds. No permission to enable active gating.

## Quality restoration

Contain any exposure, stop on privacy uncertainty and keep launch fenced. Preserve independent hold and revoke paths. Undo only a separately approved shadow setting delta under the common conflict check. Verify all sources and backups, restore box2_stream.py first, then remove only digest-matched additions in reverse order (quality, stage_gate, occupancy_detector, occupancy_policy). Preserve calibration, hold evidence, presets, current session records, audio and original transcripts.

Complete the common 35-file recovery checkpoint, verify original gate and caption behavior under existing authority and repeat G1 after an approved restart. No new room grant to test a rollback. A recovered baseline still carries the historical false-offstage risk. Escalate recurring speech loss without forcing an open mic.
