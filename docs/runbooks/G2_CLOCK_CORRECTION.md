# G2 clock experiment • offline only • G3 held

This is a one-file experiment for R1+R2 on P1R at
`6b4f687157ec112f4cebc3e81b3331f2a73f1556`. The production c74ccbb baseline,
d1, R2+Q1, plain P1R and studio trees are incompatible. No installer, restart,
account action, change of room permissions or physical commissioning is authorized.
Preserve #25, #28, #29, #30, #32 and #33 independently.

## Reproduce

Use the CI dependencies and full git history with the existing bundles. From repository root run

```sh
python3 -m tools.integration.clock.origin
python3 -m tools.integration.clock.privacy
for profile in reference jitter pressure extended sync sync-load; do
    python3 -m tools.integration.clock.trial "$profile" || echo "HOLD $profile"
done
```

Record each exit separately. Any failure, absent receipt or inconclusive sync holds review.
See [trial.py](../../tools/integration/clock/trial.py) for exact seeds and loads.
The pressure case delays encoder start and every seventeenth video write.
Synthetic delays model service contention. They do not reproduce Jetson scheduling.
The five-minute run is short relative to CP9 endurance. The two 122 s sync
runs use synthetic simultaneous camera flashes and mic beeps every 1.937 s,
starting two seconds after initialization. Positive offsets mean sound later.
Use the existing probe, including its interval uncertainty and unpaired counts.
Do not convert a missing flash to an in-sync observation.

CLOCK-RESULT lifetime and steady bounds use every published frame snapshot,
including pre-monitor startup for lifetime. Polls are 100 ms monitor samples.
Each triple is minimum, maximum and spread in ms. The bench starts its speed and
poll sample after 8 wall seconds. Measured tone gaps skip the reported warm-up
media duration plus one second. Whole tone decode, first five 10 ms mixer
RMS values, absolute stream starts, lifetime misses and sync omit no startup.
The marker fixture intentionally contains silence between beeps. Never apply
tone gap logic to it. Inspect full decoded silence counts even if priming is
confirmed. Never trim or silently subtract a startup fault. Keep the original
gap, speed, reset, drop, ±150 ms level and 100 ms spread gates. Seek ≤50 ms.
The additional lifetime spread check can reject a case that monitor polls miss.

The candidate offsets mixer wake by 25 ms. It tracks a completed sample count
and scheduled tick together and targets the next 10 fps render one 50 ms
audio chunk plus 10 ms beyond the video boundary. A stale or inconsistent edge
keeps the existing sleep. Repeat decisions use half-up sample units, preserving
the cap and wall fallback. Review authority-poll latency, stale frame reuse,
startup and output lip sync independently. Changes to other rates require fresh
qualification. The delay experiment grants no extra audio or camera authority.

## Candidate installation rehearsal

1. Use a fresh private temporary checkout. Build the exact pinned stack and
   compare the commit and complete changed-file manifest with EXPECTED.json.
   The trial's prepare function exercises this sequence. Verify the only patch
   target is tools/jetson/box2_stream.py, SHA-256
   `2e6049e7788dcb2c9497b7d73c1811cae28e60a6967e0ff40715e60261766117`.
2. Apply [correction.patch](../../tools/integration/clock/correction.patch)
   only inside this fixture. Require
   `0a6b23bfaba77329bdd58a4a4190ebd68ad2b3c0debb7a3862b5a56b4442842c`.
   Reverse to the original digest and reapply before adding disposable probes.
   Never select a probed file as payload. Retain trial logs with both heads.
3. A future installed exercise requires separate owner approval, a reviewed
   full-stack manifest and executor, and a newly demonstrated recovery path
   back to the 35-entry production receipt. None is provided by this diff.
   Apply [common guards and rollback margin](G2_DELIVERY.md), [P1R CP0–CP9](P1_REVISION_QUALIFICATION.md)
   and G1 through G6 unchanged. Reject direct application to the current host.
4. Before any independently approved installation, require fresh 35 hashes,
   unit, marker and control pin, correct storage and clock, recording heartbeat,
   no active, requested or imminent recording obligation and an exclusive writer
   and launch fence. Require intact privacy isolation, revoke and owner hold.
   Archive byte-exact binaries and metadata with separate digest custody.
   Inventory sessions, clips, SSD, settings, presets, consent, audit, ASR,
   credentials and owner edits privately. None are payload. Stop on any drift.
5. Only on an independently qualified installed parent matching every entry
   may a future executor stage the one replacement beside its destination,
   preserve owner/group/mode/ACL, sync intent and bytes, verify the candidate
   digest, atomically rename, sync the directory and verify the entire tree.
   Never use the source checkout as proof of installed equivalence.

## Restoration and interruption

On drift, uncertain isolation, expired authority, recording risk or timing
failure, hold launch, contain exposure and retain the journal. No automatic
restart. Compare live, pending, parent backup and transaction identity against
an independently trusted receipt before touching any file. Reject foreign,
linked, torn or ambiguous files. Preserve them for review. A verified parent
needs no rewrite. For an exact candidate only, restore the archived parent
atomically with all original metadata and directory sync. Check idempotence
after interruption before retiring intent. Preserve all newer owner data.
Reversing the patch recovers the experimental parent only. A separately
approved full-stack reversal must recover c74ccbb, all 35 entries, unit,
marker, recording continuity and owner inventory. Do not reuse d1 or quality
journals. Require fresh approval for restart and repeat independent delivery,
privacy, CP9 local and VOD checks before any further gate. #33 crash evidence
does not qualify this executor or prove power-loss durability.
