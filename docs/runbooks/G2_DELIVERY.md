# G2 delivery • d1 only • HOLD

This procedure is for independent review. The commands below operate on disposable offline checkouts. No installer, restart or account change is authorized. Follow [G1–G8](https://github.com/JosephJMWalker-MBA/box2/blob/8c821c5a362acb46f6a0292002128ece24f3349e/docs/runbooks/BOX2_COMMISSIONING.md) and [the #25 runbook](DEC19_RESTORATION.md). [Quality](G2_QUALITY.md) is a separate alternative on the same base.

## Offline preparation

From a full-history checkout with CI dependencies, create a new private output. Retain the receipt and the exact revision. Never feed the exported source patch or bundle to the P1 installer.

```sh
python3 -m tools.deploy.prepare_box2 delivery --base prod --out "$(mktemp -d)/d1"
python3 -m unittest -v tools.deploy.tests.test_g2_rehearsal.Rehearsal.test_delivery
python3 -m unittest tools.m0.tests.test_observe_twitch tools.jetson.tests.test_delivery_helix tools.jetson.tests.test_delivery_cycle
```

Require **0626b9a5c86e4b59d7cf8bedd22d6af468518ebe** from d1 on c74ccbb, matching [expected paths and hashes](../../tools/integration/EXPECTED.json), candidate tests and exact source inverse. The installed-layout test below the source layer is independent. No offline receipt certifies the current device.

## Common prerequisites for either procedure

1. Obtain a named owner decision for one track, exact commit, maintenance interval, who may stop, reverse and restart, and when to abandon the change. Require a separately reviewed live executor and a supervised recovery rehearsal on the actual storage layout. This draft supplies neither live execution nor automatic authority. No cutover on missing evidence.
2. Repeat G1 and G2 immediately before any later change. Require synchronized time, no performer, no recording request or active writer, fresh capture heartbeat, no pending recovery, verified privacy and independent playback. Resolve active holds without bypassing them. Preserve all existing show, recording, no-interruption and rollback windows. Record service status, presets and recovery operator. Stop on drift.
3. Require c74ccbb9f8e02ee087bfe5c71c14305d806ac9c5, its installed marker and [35-file guard](../../tools/deploy/prepare_box2.py) including the user unit. Neither track accepts the other, P1R or a mixed tree. Compute staging and archive space separately from recording reserve. Require at least three times program/settings bytes plus 1 GiB on home and sufficient additional working space. Previous free space and older backups cannot substitute for current checks.
4. Before a write, preserve private, verified copies of original files, modes, ownership, marker, unit and owner settings, plus a recovery inventory of sessions, SSD, credentials, audit, ring and presets. Never copy media into a program patch. Record missing paths explicitly. Reject existing candidate additions, symlinks, hard links, unexpected paths, insufficient space or unverified backup. Do not publish secrets. Dry-run exact restoration against the captured layout first.
5. A future executor must fence concurrent launches and competing writers before the first replacement. Require exclusive access, approved stop and positive confirmation that automatic restart cannot load a mixed version. Stage siblings on the same filesystem, verify hashes and permissions before each atomic rename, persist a private write-ahead receipt and sync files and parent directories. Track candidate identity separately from the base marker. Inspect actual bytes after an interruption, including pending siblings. Never continue a partially applied install on boot.

## Delivery installation sequence after separate approval

1. Reject pre-existing activation settings. Require delivery absent or off and preserve all other settings. The only allowed runtime additions, in order, are box2_helix.py, box2_delivery.py and box2_destination.py. Replace box2_console.py, box2_control.py, box2_showstart.py and finally box2_stream.py. Use the candidate's tools/jetson sources, never the checkout's installer, example configs, tests or service unit. Preserve original modes and ownership, with new modules owner-controlled and non-executable.
2. Verify the seven candidate digests, remaining 31 baseline entries, unit, marker, service settings and owner inventory before releasing the restart fence. Require new restart approval. Confirm one legacy publisher, advancing encoder and SSD continuity, effective room grants, recording recovery, G1 observation and independent playback. Any uncertainty holds activation.
3. Separate decision for observe. Keep legacy publishing in charge. The zero-scope Mac helper is observation-only. Never copy its credential into a candidate or grant metadata authority implicitly. Require independently provisioned credentials for any later approved account integration. Dual stays off until all G3 capability, fault, metadata, two-boundary and VOD checks can be conducted under their respective approvals. Preserve the 20:30 and 02:10 Eastern boundaries and narrower stage window. Never reconnect on an unknown API result.

## Delivery restoration

On a mismatch, outage, lost permission, stalled frames or recording risk, contain exposure immediately. Stop public transport on uncertain isolation. With approved rollback and exclusive access, stop candidate publisher activity and verify it is gone before allowing a legacy publisher. Preserve delivery-book.json and its retry history. Never reset counters, overwrite OAuth, undo newer owner edits or infer prior Twitch channel metadata. Any account-side correction needs separate authorization.

Apply the common recovery checkpoint below to the seven paths in reverse order. Remove only the three matching additions. Verify legacy mode, one publisher, fresh G1, protected recording recovery, previous permissions and uninterrupted existing data. Keep the failed candidate and diagnostics quarantined.

## Common recovery checkpoint

- Use a trusted external receipt. Validate **every** affected path and backup before rollback. Each target must match the original or candidate bytes and mode, or be absent only when originally absent. Preserve and stop on unknown or renamed content, damaged originals or ambiguous transaction state. Never run legacy ROLLBACK.sh.
- Reconcile any pending write against its receipt. Keep launch fenced. Restore changed originals atomically in reverse order, skip exact originals, and unlink only authorized additions matching their full expected digest. Recheck before each operation. Repeat from verified state after a second interruption. Never restore a whole owner directory or stale recordings. Reverse only separately recorded, approved setting deltas if unchanged since application. Conflict requires owner review.
- Require all 35 original hashes, metadata, original modes and owners, unchanged service unit, no candidate additions, intact owner edits, session inventory, privacy and safe state. Document the recovered tree before any separately approved restart. Recheck service identity, capture obligations, G1 and presets. Leave the service isolated on uncertainty. Each step needs ET/UTC, operator, observed result and private evidence reference.
