# Independent output expiry qualification

[Review 7902095349](https://github.com/JosephJMWalker-MBA/box2/pull/28#issuecomment-7902095349) freezes the offline baseline at [9aa10306](https://github.com/JosephJMWalker-MBA/box2/tree/9aa103060fbc50959ade69e7d25831083054af1e). This separate test-only workstream changes no candidate files. Keep [all three reversal receipts](https://github.com/JosephJMWalker-MBA/box2/pull/28#issuecomment-7901270752). Reject this increment by discarding its branch. No install or live authorization exists.

## Trust boundary

1. [director_poll and director_lineup](../../web/director/app/director.php) authenticate the Director exchange and sign a purpose-specific line-up. [promotion_lineup_payload](../../web/director/app/promotion.php) supplies booking reference, timing, state and optional promotional fields. [stage_rows](../../tools/jetson/box2_promo.py) feeds the stage queue. A signed row alone proves neither current guest consent nor who occupies the floor.
2. [house_snapshot_fields](../../tools/jetson/box2_authority.py) expresses owner house authority only. [Booking refresh](../../stage_director/core.py) validates a supplied snapshot. The [offline session](../../tools/stage_events/performer.py) assumes trusted verdicts. No authenticated guest issuer binding operator assignment, capture verification, current consent, floor generation, cancellation and renewable lease to these sinks was established. **Deny until identified and qualified.** Reject unknown issuer, scope, time domain, expiry semantics or revocation path. Require authenticated test vectors for issue, renewal, withdrawal and replay before wiring.
3. The [harness](../../tools/stage_events/tests/test_sink_qualification.py) samples actual mock session decisions. It supplies synthetic timestamps, verification flags and absolute bounds. One generation represents a unique session, assignment, source boot, clock domain and sink authorization interval. Only trusted reconciliation plus a fresh confirmed start may arm a new session. Never advance a generation on message arrival. The fixture models a single continuous interval per output. A later cue phase or approved extension needs a separately validated interval. No renewal can widen that interval here.

## Virtual clock contract

Times are monotonic integer milliseconds. **Test constants only**. Each sink checks before replacement and final use. A message cannot refresh a missing interval. Heartbeats carry no positive authority. Grant delivery never restarts a TTL. The exclusive deadline is the earliest of

- last producer issuance + 300 ms and last independent watchdog send + 200 ms
- validated acquisition + 1,000 ms and authority sample + 1,000 ms
- current lease, non-renewable permission, schedule, reservation less turnover, session cap and the specific output deadline. The fixture combines immutable limits in `hard_end`.

With fresh inputs at zero, stopping only the producer closes by 300 ms. Stopping the watchdog or both processes closes by 200 ms. Earlier limits always win. A received revocation or privacy trip invalidates pending work immediately. A lost revocation requires a separately guaranteed bound from issuer to sink. Continuing stale affirmative messages invalidate the safety case.

| Final boundary | Required behavior by the deadline |
| --- | --- |
| Room mic | Zero room contribution before mixing, encoding and any buffer write. Drop queued room samples. No fade tail or reliance on the renderer's onstage flag. |
| ASR and captions | Stop intake, invalidate outstanding work, discard queued results and blank visible text. Check again at publication against generation and sequence. Loss of ASR alone cannot grant or revoke independent mic permission. |
| Private cues | Clear visible timer, GO, warning, wrap and reminders. De-energize illumination at allotted end. Never let a heartbeat prolong GO or wrap. The one-second GO, optional 15 s warning and at most 60 s of reserved grace remain proposals. |

The fixture uses a pending bit in place of samples, text and physical output. Its checks represent an ideal local interlock. No running process is killed and no latency is measured. Each actual sink must have independent fail-off enforcement even if the renderer, worker or watchdog freezes. A stalled sink must expire downstream without a callback. Reject any design requiring the stalled process to clear itself.

## Next gates, separately authorized

- Instrument source capture, grant issue, receipt, trip, last audible room sample, last rendered caption and actual cue-off in one verified clock domain. Measure maximum and distribution under queue saturation, delayed/reordered delivery, separate and simultaneous stalls, suspend, reboot and time skew. Require zero positive output at or beyond the exclusive deadline. Subtract worst-case transport, buffering, actuation and clock uncertainty before granting. Deny if headroom or the approved end-to-end revocation budget is unknown. Do not infer a physical budget from test constants.
- Privacy overrides every output and recording path, including NVR and cloud. Verify disconnection before isolated house programming. Stop transport on uncertainty. Prove no queued content returns after reconnect. No automatic capture, transcription retention, clipping or promotion rights.
- On restart begin closed. Invalidate old generations, persist consumed slots and sequence fences, reconcile issuer and trusted clocks, then require verified clear floor, fresh assignment, fresh entry and explicit start. Prove power-loss recovery and reject stale messages after restart. The mock reconciliation flag provides no durability.
- Retain [#25](https://github.com/JosephJMWalker-MBA/box2/pull/25) read-only delivery observation, R2 calibration and Q1 shadow comparison, [P1R CP0–CP9](../runbooks/P1_REVISION_QUALIFICATION.md) and the [prior audio gap](https://github.com/JosephJMWalker-MBA/box2/issues/10#issuecomment-7890955790). Real issuer, consent, floor coverage, watchdog independence, device cutoff, privacy, recovery, load and endurance remain open. Owner calibration, hardware trials and deployment each require separate decisions.

## Reproduce offline

```sh
python3 -m unittest -v tools.stage_events.tests.test_sink_qualification
python3 -m unittest discover -s tools/stage_events/tests -t .
(cd tools/stage_events && shasum -a 256 -c MANIFEST.sha256)
```

The fault suite covers both sender stalls separately and together, asynchronous output expiry, delayed grants, stale work, revocation, privacy, generation and clock faults, cold restart, cross-channel rejection and bounded cue refresh. No media, device, credential or network access is needed.
