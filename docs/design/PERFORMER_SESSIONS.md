# Performer sessions and the false-offstage gate

[Issue #27](https://github.com/JosephJMWalker-MBA/box2/issues/27) implements the first offline slice of [#26](https://github.com/JosephJMWalker-MBA/box2/issues/26). No installation path. The only caller is the test suite. No real performer inputs, listener, audio, stream changes, credentials, website changes or device adapters.

## Which system failed

| Revision | Evidence and boundary |
| --- | --- |
| [Issue #14 pin](../hotfix/issue14/README.md) `c74ccbb9f8e02ee087bfe5c71c14305d806ac9c5` | The [Dec 19 audit](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/audit/DEC19_DELIVERY.md) reports 35/35 installed files matching, Control Center at `1fea955`. Rechecked the bundle and patch digests, all 35 mapped source hashes including the unit, and reverse applicability of the hotfix offline. No new device read. |
| [Studio base](https://github.com/JosephJMWalker-MBA/box2/tree/dbf908730987d67d3ef79c9b747b9a6ce4595392) | This PR branches directly from `dbf9087`. Its renderer also includes V5/V6, including a presence and speech timer. Never exercise that renderer as a substitute for the installed one. V5 supplies the queue row only. |
| [PR #25](https://github.com/JosephJMWalker-MBA/box2/pull/25) `92a69a0` | Separate draft. Its [runbook](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/DEC19_RESTORATION.md) keeps delivery observation, R2 floor calibration, and Q1 shadow comparison separate. A shadow observation grants nothing. No patch to either renderer, the R2 switches, Q1, or the restoration branch. |
| [P1R](../runbooks/P1_REVISION_QUALIFICATION.md) `5feca6f` | Still unqualified. Preserve [the prior failed bench](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50653274955/job/156299430478) and [#10 evidence](https://github.com/JosephJMWalker-MBA/box2/issues/10#issuecomment-7890955790). One gap run spanning four 10 ms detection windows and one mic underrun under synthetic load. A subsequent green run does not qualify the device. |

### Observed reading

Times below are relative to the Dec 19 controlled check, Eastern. Existing aggregate evidence only. The 251 polls represent 125 distinct reported frame counters (49.8% distinct). The median interval between first observations of new counters was 1.00 s, range 0.64–1.50 s. This measures status sampling. Capture age and per-frame detector coverage cannot be inferred.

- 125/125 distinct updates included the verified mic verdict, gate flag, optical command and measured levels. The interruption counter stayed at one. Mic reported open near +24. Optical command first observed at 5, then 10 at +31, 14 at +49.5 and 5 at +51.5. No lens feedback.
- Gate reported open at +55.5 and closed by +56.51. At +59.5 the pre-mix estimate was 35 dB over the estimated floor and the gated level was −90 dBFS. Local mix speech faded as music continued. Prior muted viewer replay and the owner's confirmation place the reader on the floor past the closure. **False offstage is confirmed for this sample.**
- 0/125 supplied the tracker state, digital zoom, shot reason, calibrated occupancy, frame age or target gain. Candidate boxes, actual hold settings, exact gaze/illumination, contrast, reference image and loss instant are unknown. The data cannot identify which detector failed, establish a content-related cause or explain every dropout in a longer performance.

### Reproduced mechanism

Read line numbers against `tools/jetson/box2_stream.py` **inside the pinned bundle**, not the studio version. For an offline source inspection from the repository root, use a disposable clone of a checkout with full history. The incremental bundle requires its parent `ab97b31`.

```sh
set -eu
review=$(mktemp -d)
git clone -q --shared --no-checkout . "$review"
git -C "$review" cat-file -e ab97b31448896e100c8026aa7f90961a50d60d55
git -C "$review" fetch --quiet "$PWD/docs/hotfix/issue14/issue14-hotfix.bundle" refs/heads/i14-hotfix-ab97b31
test "$(git -C "$review" rev-parse FETCH_HEAD)" = c74ccbb9f8e02ee087bfe5c71c14305d806ac9c5
git -C "$review" show FETCH_HEAD:tools/jetson/box2_stream.py | nl -ba | sed -n '1522,1589p;1697,1702p;3795,3813p;4178,4206p;4252,4256p;4300,4307p'
```

1. The frontal and local profile cascades feed the tracker (4100–4177). Without candidates the torso fallback needs the old locked anchor **and** an empty-stage reference. An optical request invalidates that reference immediately (4252–55). While locked the background learning branch cannot rebuild it (4178–4206). With the lock gone the learner can eventually treat a stationary torso as background.
2. The tracker may hold an old box for 14 s by default (3565). The shot director can still pick close during that hold. On loss it requests wide. The renderer calls the subject framed if tracking/holding **or** digital zoom > 1.15 **or** commanded optical position above wide (4300–07).
3. That bit feeds the mixer's onstage getter (3593). With stage view, verified source, room audio allowed and default offstage gate, its loss drops the target to zero. ASR stops accepting new pre-mix chunks and ducking sees −90 immediately (1522–88). Audio fades on 50 ms ticks with a 650 ms release constant. The status flag tests gain < 0.05 (1700). Already buffered captions can finish later.
4. The same bit drives set bookkeeping (3795–3813). After 25 s without another framed tick, the tracker clears the set, backdated to last seen. An auto-set marker also requires the clip buffer and at least 15 s. This replay writes no marker or recording.

[Replay code](../../tools/stage_events/tests/framing_replay.py) uses the actual tracker, framing engine and shot director. A test checks those sources plus geometry against the production manifest. The harness models the renderer predicates, torso region mean difference, mixer envelope and set timeout. It feeds idealized detector outputs, not pixels to Haar. All 1,221 synthetic ticks from +20 through +81 have frame age zero, authorized stage and verified input. At 20 Hz on a 640×360 canvas a centered box at x=300, top=86 is 48 px square then 62 px after +30.5. Frontal hits run +23.85 through +37.45, followed by zero frontal/profile hits to model looking down or occlusion. Speech pauses +49 to +51. Uniform background/torso values are 32/96. The independent floor fixture stays occupied.

| Synthetic time | Decision |
| --- | --- |
| +24, +30.5 | Four consistent hits acquire the face, then medium commands 10 and clears the reference. |
| +37.5, +48.5 | Holding with zero candidates, then `stationary_expressive_delivery` commands 14. |
| +51.45, +51.5 | Exactly 14 s since match still holds. Next tick loses the lock, `tracking_recovery_wide` commands 5. Zoom 1.586 keeps the mic target at one. |
| +54.25, +54.30 | Digital zoom crosses 1.154 → 1.148. Target, ASR feed and duck input drop. Gain still 0.926. |
| +56.20, +59.5 | Gain 0.049787 crosses the reported gate threshold, then reaches zero. |
| +79.25 | The modeled legacy set drops despite continued floor occupancy. |

This is one constructed counterexample. The hold and box inputs were selected to test timing compatibility. It is not a reconstruction of unlogged camera frames. With no optical moves and a retained reference, a delta of 7 fails in dim and bright fixtures while 18 or greater holds. With reference invalidation both fail. A profile hit preserves tracking through the pause. Changing the threshold alone cannot restore a missing reference.

## Explicit start and end contract

[Implementation](../../tools/stage_events/performer.py) and [tests](../../tools/stage_events/tests/test_performer.py) follow [#8](https://github.com/JosephJMWalker-MBA/box2/issues/8) and [#11's Dec 20 refinement](https://github.com/JosephJMWalker-MBA/box2/issues/11#issuecomment-7895662718). Only literal `enabled=True` in a synthetic caller opts in. No config switch or change to the ordinary [StageDirector and StageHub](STAGE_EVENTS.md). One serial caller and one injected UTC anchor plus monotonic seconds per simulation.

| State or transition | Required evidence and effect |
| --- | --- |
| Eligible | Authenticated, conflict-free, operator-assigned V5 `Entry`, checked in, paired with `BookingSnapshot` from `stage_director/core.py`. Confirmed walk-ups require the same complete time and consent envelope. Reject unknowns, changes of slot/ref/duration/source and revision rollback. Reuse booking refresh and M2 `AuthorityState`. Restrict to public stage, 21:00–02:00 Eastern on the six booking nights, narrowed by the actual schedule, mode window and holds. |
| Ready | Require one fresh body inside the measured polygon. The operator's confirmation and envelope must be current. The Director is idle. A mock introduction requires local listening and ASR permission, a trusted local event, matching alias verdict and confidence. Three tries per uninterrupted preparation, then manual fallback. Host/owner starts use the same safety checks. |
| Start → active | Burn ordered, scoped event numbers including premature attempts. Confirm revision, readiness, freshness (one second proposed) and any shortened-time preview. Dispatch the prior operator assignment and start together. The Director owns elapsed time. One GO edge. No automatic start on entry, repetition or reconnect. |
| Active | Narrow the hub on every tick. Captions also require the separate ASR bit. The camera replay with an independent floor fixture and +24.5 start stays eligible through +81. Face, volume, speech and zoom never establish presence. |
| Wrap → end | Apply the deadlines below. Stop on exit, cancellation, kill, source loss, revocation, stale or invalid evidence. An outside/empty observation immediately suppresses mic and ASR during exit debounce. Handoff is a pending indication only. Clear transient cues. No enforcement commands. Independent cut/isolate/verify tests remain intact. |
| Restart | Drop all transient timers and indications. Carry only a simulated journal with the consumed UTC fence, clear/assignment boundary, event sequence, frame replay fence and clock checks. No journal means disabled. Use the same show clock in a mock restart. Real clock and frame epochs, durable recovery and an independent watchdog need qualification. |

### Decisions for [review 7896141641](https://github.com/JosephJMWalker-MBA/box2/pull/28#issuecomment-7896141641)

**Capacity and time.** The original UTC reservation stays immutable and end-exclusive. Require separate, explicit nonnegative whole-second setup and turnover allowances, including explicit zero for existing fixtures. The requested duration plus both allowances must fit. Otherwise reject the booking in the simulation. No GO until setup ends. The protected turnover interval cannot be borrowed for performance, grace or an extension.

- Convert the usable reservation end (gross end less turnover), any explicit non-renewable permission end, public mode window and both schedules to one monotonic cutoff. The earliest wins. Refresh can shorten an active cutoff, never add time. The set and grace together are also bounded by the offline session limit.
- Before GO, show the earlier of the requested end and cutoff. A shortened preview shows the exact UTC deadline and time remaining with the mic closed. Require a later fresh trigger for that same deadline and revision. A trigger arriving with the first notice cannot start the set. Decline with less than one second left. This is a proposed minimum, not a recommendation to perform a one-second set.
- The existing Director validates the original 1–60 minute booking. Narrow its authorized duration **before** the first timer event, including sub-minute remnants. The same expiry drives the Director, remaining seconds and the private pre-end warning. Gross slot time is informational. For a 60 s reservation with zero margins, preview at +56 shows 4 s. GO at +57 gives both timers 3 s, with warning. At +60 both are cleared. The old Director display would still have had 58 s at +59.

**Separate indications.** The Director's existing fake performance illumination stays on during the active set and off during wrap. A separate in-memory recorder acknowledges one steady GO for at most 1 s, then clears. A private `wrap_soon` warning starts at 15 s remaining or immediately for a shorter set. At allotted expiry the independent **wrap indicator turns on** only while authorized grace remains. Clear it on extension, stop, handoff, loss of required evidence, revocation or restart. A hard boundary wins over a simultaneous cue. No wrap pulse after cutoff. These are simulated acknowledgements with expiry times. No relay, Reolink command or physical polarity assumption.

**Grace and extension.** Keep the inherited 60 s maximum grace inside the cutoff. Empty queue alone grants zero extra time. A fresh host/owner request for 30–1,800 whole seconds requires a known empty queue and a separately confirmed mock reservation for exactly that booking, revision, request sequence and UTC span. Start the increment at the existing allotted end, or at decision time if already in grace. Reject partial fits, stale or replayed requests and any overlap with protected time. Never move the slot fence, reset elapsed time or repeat GO. If more capacity is needed, the booking authority would first have to reserve it under a separately reviewed contract. No live queue mutations.

**Owner calibration pending.** Review the one-second GO and minimum, 15 s warning, steady wrap during permitted grace, setup and turnover budgets and maximum set length. The offline `max_set_s` option can narrow the duration to 60–3,600 seconds. A longer reservation does not lift this cap. Longer sets would require a separately approved higher bounded limit across booking, queue and Director, with the same earlier cutoff. No physical acceptance follows from these defaults.

**Floor qualification pending.** Require the designated source and calibrated view, strictly increasing source frame IDs **and** capture timestamps, age strictly below one second and valid body geometry. Reject duplicate, missing, moving, wrong-zone, ambiguous and multi-person evidence. After a clear floor require a newer operator assignment and a fresh start. Replacing an assignment in progress ends the current session. A single body cannot prove who it is or exclude an undetected swap. Later owner-authorized qualification must cover dark clothing and variable lighting, tight and moving views, occlusion, empty floor, multiple people and replacement/handoff cases. No physical coverage or real device identity was tested.

The mock input flags stand for decisions made elsewhere. They implement no trusted transport or credential verification. Neither a queue row, source match, alias verdict, reservation nor phrase grants access. No automatic grant for recording, local transcription, clipping, promotion or public transport. No live actuator commands. No emergency/privacy code changed.

### Renewable authorization · [review 7896586835](https://github.com/JosephJMWalker-MBA/box2/pull/28#issuecomment-7896586835)

[BookingSnapshot and refresh](../../stage_director/core.py) check `issued_at_utc <= now < expires_at_utc` on the incoming snapshot. The [adapter](../../stage_director/adapter.py) refreshes it. The booking timer uses stage seconds and slot end. A replacement can pass the core check even if the previous snapshot already expired. The offline session now checks the **previous** lease before replacement.

The [house adapter](../../tools/jetson/box2_authority.py) sets both slot end and expiry to the owner's window end. That boundary remains absolute. It supplies no guest consent. Neither the [line-up payload](../../web/director/app/promotion.php) nor [stage rows](../../tools/jetson/box2_promo.py) establish a renewable performer grant. Before integration, verify the actual issuer, authentication, issue times, revision ordering, revocation latency and permission semantics. Refuse unknown semantics. Map a non-renewable grant to an explicit `permission_end_utc` even if it coincides with the first snapshot expiry.

| Independent condition | Offline rule |
| --- | --- |
| Allotted time | One start, one Director countdown. The reservation less turnover, schedules, mode, explicit permission end and session cap limit both set and grace. A tighter fence sticks. Removing or widening a limit cannot refill time. Only the existing exact reservation procedure can add allotted seconds. |
| Booking lease | Reuse an identical snapshot only within its validity. Lengthening validity needs a higher revision and later issuance, issued by sample time and received strictly before the old expiry. Recheck the same assignment, consent, source, floor, queue and all other checks. A shorter lease takes effect immediately. |
| Revocation or lapse | Missing or invalid evidence, a gap, expiry even at the same instant as delivery, or a kill closes immediately on the simulated input. Stop, clear cues, discard transient authority and keep a started slot consumed. No grace after authority loss. No replay, renewal or restart revives it. |

**Counterexample and correction.** At [fad80fe9](https://github.com/JosephJMWalker-MBA/box2/tree/fad80fe9f49874855ae4eb7b3bb48779a3ce1882), GO at +1 on a 60 s booking showed 9 s. A +9 renewal to +19 still stopped at +10. The new regression renews ten-second leases every nine seconds through +63. GO shows 60 s, +10 shows 51 s, +61 enters wrap and +65 protects ten seconds of turnover through +75. Without renewal the stop is +10. A replacement issued at +9 but delivered at +10 or +10.25 cannot continue the set.

### Next integration gate · independent occupancy watchdog

This is a serial, injected-clock test contract. There is no background scheduler, device watchdog or live output. 125 distinct **status counters** in 251 polls cannot establish capture cadence, coverage or detector age. All mock frame IDs are synthetic.

1. **Source input.** Bind one authenticated capture generation, source, calibrated view and monotonic clock domain. The fixture uses one opaque generation-scoped `source_id`. Require increasing source sequence and acquisition time. Never derive either from poll count, decode time, inference completion or delivery. A duplicate, reorder, missing frame on `step`, transition, ambiguity or invalid payload still fails closed. The journal can burn an ID to reject replay. Only a usable observation advances the policy's last capture. Empty or outside evidence suppresses audio immediately.
2. **Timer input.** `watchdog(t)` takes no observation, booking or start event. `None` means no new decision. Polls cannot confirm entry or refresh authority. Expire at the earlier of acquisition + 1 s and authority sample + 1 s, even without another frame. Keep the lease, hard stop and grace end independent. In the ordered fixture a distinct fresh step can replace the old sample exactly at the one-second boundary if processed first. A timer first closes at equality. Reject samples already one second old, gaps beyond the bound and every lease tie. A delayed capture at +1.25 delivered at +1.75 closes by +2.25.
3. **Independent enforcement required before live use.** Schedule expiry independently of detector, status and renderer loops. Bound each downstream grant by the earliest deadline, with separate GO, illumination and wrap cutoffs. Provide immediate revocation and kill paths. The sink must default closed if the worker stalls or disappears. Prove mute, ASR suppression and cue clearing under detector silence, stalled processing, racing renewals, dead watchdog, stale messages and output delay. Measure worst-case cutoff at the sink. The existing Director light watchdog alone cannot establish this.
4. **Reset and restart.** On reconnect, sequence reset, generation change or time discontinuity, close and quarantine the old generation. Reject late deliveries. Never infer a new generation from a smaller ID. Invalidate uncertain clock mappings and discard cached frames, approvals, deadlines and outputs. Reconcile trusted consumed-slot and replay fences before explicitly binding a verified new generation. Require a measured clear floor, fresh assignment, new entry and explicit start. No restoration from uncertain clocks. The mock pins the clock anchor and last tick and cannot perform live recovery.

Owner calibration remains open. Proposed values are steady GO up to one second, optional private 15 s warning and distinct steady wrap only while authorized and reserved, at most 60 s without encroaching on a successor. Keep the one-hour cap. Consider 90 or 120 minutes separately after scheduling and physical endurance qualification. Setup and turnover budgets still need owner and venue decisions.

## Review, reverse and remaining gates

From the root on this branch, run the transition trace and the focused and cumulative suites.

```sh
python3 -m tools.stage_events.tests.framing_replay
python3 -m unittest tools.stage_events.tests.test_framing_replay tools.stage_events.tests.test_performer
python3 -m unittest discover -s tools/stage_events/tests -t .
python3 -m unittest discover -s tools/stage_occupancy/tests -t .
python3 -m unittest stage_director.tests.test_core stage_director.tests.test_tracking stage_director.tests.test_framing stage_director.tests.test_authorization_lifecycle tools.jetson.tests.test_box2_authority
(cd tools/stage_events && shasum -a 256 -c MANIFEST.sha256)
```

Renewed local review on Python 3.13.5 passed 59 focused tests (included in 128 stage-event tests), 25 occupancy and 74 core/tracker/framing/lifecycle/authority tests without skips. Six lease and nine watchdog cases build on the [44 focused and 113 stage-event tests at fad80fe9](https://github.com/JosephJMWalker-MBA/box2/pull/28#issuecomment-7896507346). The earlier shortened-preview test now supplies an explicit permission deadline and keeps the same timing assertions. Prior receipts remain available for [51ffdcc7](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50689427805) and [fad80fe9](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50692037599). Full Linux CI includes OpenCV and server tests unavailable locally. [Earlier CI](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50580916921/job/156073683369) demonstrated two dated fixtures. Separate commit `0706d1b` reuses only the test-date corrections from #25. Existing assertions and production checks stay intact.

To decline, close the draft and leave the base in use. To verify exact source reversal without touching the working tree, use a temporary index from a checkout containing both commits. The default below reverses only the renewed review corrections to `fad80fe9`. Use `51ffdcc7d6786af4cc0b2b0a95272849e7c389cf` for both review rounds or `dbf908730987d67d3ef79c9b747b9a6ce4595392` for the entire draft.

```sh
set -eu
base=fad80fe9f49874855ae4eb7b3bb48779a3ce1882
tmp=$(mktemp -d)
export GIT_INDEX_FILE="$tmp/index"
git read-tree HEAD
git diff --binary "$base" HEAD > "$tmp/27.patch"
git apply --cached --reverse --check "$tmp/27.patch"
git apply --cached --reverse "$tmp/27.patch"
test "$(git write-tree)" = "$(git rev-parse "$base^{tree}")"
unset GIT_INDEX_FILE
```

No production rollback is needed. Review the simulated trigger, bounded retries, grace, queue and restart policy before authorizing any separate integration work. Retain #25's read-only delivery observation and the independent [P1R CP0–CP9 gates](../runbooks/P1_REVISION_QUALIFICATION.md), including ±150 ms writer level, ≤100 ms spread, zero in-set mic discards/underruns/interruptions and encoded sync. Keep R2 calibration and Q1 shadow comparison ahead of any live gate change. Validate the real authenticated assignment and revocation path, actual floor coverage, off-floor rejection, source freshness, cue isolation, restart and rollback on an approved base. Hardware, load, physical privacy and delivery remain untested here. Every device trial and any later install need separate owner approval.
