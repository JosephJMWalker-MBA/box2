# Box2 commissioning packet • 21 December 2026

**Decision today — hold production.** This is a review document. No live step has been authorized or performed under it. The next possible approval covers **G1 observation only**. No stage visit is needed for G1. The December 19 interruption permission expired. A signature on one gate never opens the next.

## Order and owner time

Use Eastern time and record UTC alongside it. Engineering prepares the evidence, runs authorized technical checks, monitors safety and assembles each receipt. The owner controls releases, account access, physical verification and consent. A second observer monitors the independent player away from the stage mic. If a required role cannot be covered, defer that test.

| Gate | Owner decision or hands-on work | Engineering exit evidence |
|---|---|---|
| G0 • existing record | None | Pins and limitations below. No remote inventory refresh. |
| G1 • first live observation | Approve read-only scope and privately authorize the broadcaster account. No stage or restart. Owner watches only if acting as independent observer. | Three paired samples spanning about 30 s and an off-network player verdict. |
| G2 • recovery readiness | Approve any device inspection separately. Confirm recording obligations, maintenance window and rollback authority. No performance. | Verified baseline, restore inventory, stop conditions and rehearsed reverse path for the exact change. |
| G3 • restoration | Approve profiles, content rights, exceptions and each installation, restart, fault and real handoff separately. Provide account-only Inspector and archive checks if unavailable to observer. No diagnostic performance. | Publisher recovery and two complete session-to-VOD receipts. |
| G4 • independent P1R | Separate install, restart, smoke, capture, endurance and rollback decisions. Owner on site for CP7, about 25 min. Three 5 min phone checks during an ordinary show, plus presets, Inspector and post-show review. | CP0–CP9 and all broadcast gates. Never combine the publisher fault with this run. |
| G5 • isolation and expiry | Approve the proposed budgets, consent scope and any isolated equipment work. Owner verifies independent recording controls and emergency stop. No performer required. | Verified issuer, downstream cutoffs, privacy and cold recovery. |
| G6 • shadow trial | Approve R2/Q1 setup and separately consent to **one 90 s public reading** only after clearance. Confirm the actual words and movements afterward. | Aligned mic, floor, player, image and caption evidence. No automatic retake. |
| G7 • cues | Decide timing and budgets. Owner checks sightlines and manual off in person. Any P5 actuation or public validation requires its own approval. | Independent cue, privacy and physical display results. |
| G8 • disposition | Review open failures and explicitly accept, defer or authorize rollback per track. | Signed records and safe baseline. No automatic activation. |

G1–G3 address broadcast delivery first. Keep the #25 tracks separate. If a prerequisite is blocked, continue only independent desk review. Never stack an unqualified candidate to save a maintenance window. In particular, G4 requires the exact show-start baseline. A retained delivery change blocks G4 until a separately approved return to that baseline or a newly reviewed integration procedure. Preserve G3 evidence and repeat delivery checks on any eventual combined build.

## G0 • What survives review

| Pin | Established evidence | Remaining gap |
|---|---|---|
| [#25 at 92a69a08](https://github.com/JosephJMWalker-MBA/box2/pull/25) • [audit](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/audit/DEC19_DELIVERY.md) • [restoration runbook](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/DEC19_RESTORATION.md) | December 19 installed comparison matched 35/35 at c74ccbb. Local SHOW LIVE could coexist with public loss. Verified mic still gated by +56.51 s with reader present. | Current inventory, public continuity, two final archives and physical cause remain unproved. 125 distinct counters in 251 polls cannot measure acquisition cadence. |
| [#28 at 9aa10306](https://github.com/JosephJMWalker-MBA/box2/pull/28#issuecomment-7902095349) • [contract](https://github.com/JosephJMWalker-MBA/box2/blob/9aa103060fbc50959ade69e7d25831083054af1e/docs/design/PERFORMER_SESSIONS.md) • [receipts](https://github.com/JosephJMWalker-MBA/box2/pull/28#issuecomment-7901270752) | Frozen default-off fixture. [CI](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50724540917) 1,459 + 348. One synthetic hour, 400 renewals, one GO. All three source reversals retained. | No guest issuer, real floor or endurance qualification. |
| [#29 at aacff5f0](https://github.com/JosephJMWalker-MBA/box2/pull/29#issuecomment-7902717601) • [sink plan](https://github.com/JosephJMWalker-MBA/box2/blob/aacff5f059c1e8ab71bcf735e4182b94371c72e0/docs/design/SINK_QUALIFICATION.md) | Frozen two-file test layer on #28. [CI](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50732460009) 1,469 + 348. Ten fault tests within 138 stage-event tests. Reverse tree f3e10d23368dc34ebc50487f25a3591c308af260. | No physical clock, concurrent watchdog, real grant, queue flush or measured output latency. |

All counts above are prior receipts. No new simulation or physical inference. The pins are separate from the historical Jetson baseline. Never install either fixture.

## G1 • Observe before changing anything

Use the [operator check and status definitions](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/DEC19_RESTORATION.md) from the pinned #25 checkout on the Mac. The owner provisions a private mode-600 broadcaster file in the dedicated observation home. Validate CantonRefinery identity and token lifetime. Allow validation, Get Streams and Get Videos only. No stream key, metadata writes, Jetson configuration, capture or new room permissions.

At +0, +15 and +30 s pair approved read-only local status with the external report and [CantonRefinery](https://www.twitch.tv/cantonrefinery) on a different connection at Source quality. Use existing authorized content. Keep monitoring audio away from room microphones.

| Time ET / UTC | Local frames, publisher, mode, mic, recording | API age, status, stream ID and profile | Player clock, picture, sound and latency | Decision |
|---|---|---|---|---|
| +0 | | | | |
| +15 | | | | |
| +30 | | | | |

First frame count is pending. More than 5 s without progress after advancement is stale. Publisher bytes indicate local writes only. API older than 35 s, failed authentication, rate limit or missing data means unknown. Probe exits 0 listed, 2 unknown, 3 offline. A listing without current moving picture and matching sound fails viewer verification. Investigate discrepancies without restarting. Log offline or unknown independently of encoder health. A matched archive remains provisional until finalized. Close G1 with the observed diagnosis even if delivery failed. An unknown result cannot authorize recovery.

## G2 • Preflight and stop authority

- Reconcile the actual clock, six-night schedule, exceptions, holds, effective permissions, running revision, unit, 35 hashes, installed marker, active recording, SSD headroom, presets, service health and rollback inventory under separate read-only permission. Stop on drift or uncertain ownership. Protect current sessions and recovery data.
- Preserve an immutable pre-change copy of files, unit, settings, owner data, capture state and presets. Record hashes, free space, active operator, independent observer, scope, expiration of approval, rollback owner and latest safe reversal time. Rehearse restore on a matching disposable copy. No approved restoration mechanism means no cutover.
- Use [#25 preparation](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/DEC19_RESTORATION.md) separately for d1 delivery and r2 then q1 quality. Require pinned base, path allowlist, hashes, focused tests and exact reverse tree. A receipt with base_checked=false cannot pass installed comparison. P1 installers do not accept these tracks. Require an independently reviewed, track-specific install and restore procedure. Ticker and programming activation stay outside this packet.
- At every gate, kill, withdrawn consent, privacy, isolation uncertainty and recording risk override recovery. Stop testing on unexpected exposure, stale frames, thermal or resource pressure, uncertain time or lost control. Immediately deny room paths and clear cues. If separation is uncertain, stop the public stream under the emergency procedure. Never wait for a maintenance window to contain exposure. Preserve protected files and prevent unattended re-entry.

## G3 • Delivery restoration and acceptance of #24

1. Keep delivery off by default. In separately approved observe mode the legacy publisher retains control. Before dual mode prove actual Linux FFmpeg memfd, descriptor option loading, RTMP playpath and selected ingest compatibility with dummy inputs. No secrets in arguments. Confirm VOD storage and visibility, disconnect protection, token renewal, metadata rights, Twitch Inspector, licensed house content, distinct approved titles and category IDs, closed-night plan, Director mode and explicit handoff and metadata switches.
2. Prove the synthetic fault first under the pinned procedure. Then obtain separate permission for one controlled publisher failure. Preserve one encoder and uninterrupted SSD timeline. Require 60 s startup grace, three distinct authenticated offline observations spanning at least 30 s and fresh evidence even on process failure. Recover only the publisher. Verify persisted pre-spawn accounting, backoffs of 45/120/300 s and at most four opens in a rolling 30 min. A competing healthy stream blocks opening. Corrupt state needs intervention. No reconnect from unknown evidence or after revocation. Repeat G1 on recovery.
3. At 20:30 close daytime, verify disconnect and begin comedy with house content. At 21:00 the separate kernel may grant stage access. At 02:00 return to house only. At 02:10 close comedy and start daytime. Verify both real handoffs, including actual interruption duration and player recovery. Proposed offline minimum 100 s, possibly longer with polling and profile checks. Spring's missing 02:10 maps to 03:10, fall's repeated hour stays one session. Tuesday closure, holds and private modes still govern room access.
4. Follow each session through its own end and archive finalization, including the following boundary if needed. Require two distinct stream IDs, two distinct public VOD IDs matched by exact stream ID, correct final durations, profiles, continuous expected content and real playback across joins. Investigate missing, merged, growing, ambiguous or truncated archives. Keep #24 open until recovery and both archive rows pass.

| Session ET | Actual start/end UTC, disconnect interval | Stream → public VOD IDs | Title/category, final duration, Inspector and playback | Verdict |
|---|---|---|---|---|
| Comedy 20:30–02:10 | | | | |
| Daytime 02:10–20:30 | | | | |

## G4 • P1R alone, on its own day

Use [P1 revision qualification](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/P1_REVISION_QUALIFICATION.md) for the controlling revision and overrides, [show-start safeguards](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/SHOW_START_INSTALL.md), [inherited manual steps](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/P1_INSTALL_DAY.md) and [all A1–A7, B1–B4 and C1 criteria](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/BROADCAST_RELIABILITY.md). Retain the [failed bench](https://github.com/JosephJMWalker-MBA/box2/issues/10#issuecomment-7890955790) with a gap across four 10 ms detection windows and one mic underrun. A later green CI result and shared-runner tolerance cannot excuse a production gap. Never install failed 5e74895 alone.

| Checkpoint | Required evidence or stop |
|---|---|
| CP0–CP4 | Non-root, synchronized time, read-only diagnostic, exact c74ccbb with show-start proved, verified bundle and ancestry 5feca6f ← 5e74895 ← c74ccbb ← ab97b31. Fetch, preserve existing evidence and preset list, verify backup and stage by 19:15. No unresolved failure. |
| CP5 and CP6 | Separate owner authorizations, empty stage, install by 19:30 and restart by 19:40. Confirm marker 5feca6f, both frame_clock and p1_timing, near-real-time speed and effective rights. |
| CP7 | Prepare the 2 min sync card outside 20:30–02:30. Reserve setup before the 20 min smoke monitor, start by 19:54 and finish by 20:15. Block if the complete sequence or rollback margin cannot fit. |
| CP8 | Start 5.3 h monitor at 20:50 expecting 5feca6f. Qualify one continuous five-hour show under real load. Owner checks phone off venue network at Source for 5 min around 21:05, 23:30 and 01:50. Check actual framing in a live set, unchanged presets including 16–18 and Inspector. |
| CP9a–d | From 02:30, before ring rollover around 08:30, complete inherited ring, VOD, preset and report checks. Resolve and record every REVIEW. |
| CP9e–f | Analyse the same 2 min card locally and in the Twitch VOD. Both encoded results must PASS. Inconclusive requires separate future qualification. |

**CP7 authorization conflict.** The inherited public rehearsal is outside standing 21:00–02:00 stage hours. It is blocked absent separate, time-limited public rehearsal and capture authorization supported by the unchanged kernel. If unavailable, defer and obtain an approved revised procedure. Never widen standing hours or substitute G6.

The inherited CP7 sequence starts with standby minutes 0–2, private isolation 2–4 with owner checking NVR/SD/cloud, separately authorized public rehearsal 4–19, return to standby and confirm READY. Cover all seven checks including two minutes speaking, clock and ten-minute phone observation, three claps and 60 s clip, then the full card at about 30 cm from the mic with phone speaker and Bluetooth off, 150 s clip, entry/movement/exit and presets, separate 60 s recording and recovery check, house ad and transitions. Missing clip or recording consent blocks the affected checks. Preserve all manual and automated criteria.

**Pass together.** Live every 10 s sample, one encoder run except allowed scheduled rollover, zero FFmpeg errors, exits or 20 s watchdog restarts. Every minute ≥0.99 real time, ≤5 s accumulated lag, zero schedule resets. Writer spread ≤100 ms and every live sample within ±150 ms. Repeats ≤5%, ≥80% fresh each minute and each on-air camera segment, no freeze ≥1 s, timestamp gap or decode error. Zero in-set mic discards, underruns and interruptions. Whole room-on-air discards and underruns each ≤0.1%, zero mixer resyncs or recorded digital-silence holes. Every thermal zone <85 °C, available memory ≥10%, service and FFmpeg memory growth ≤256 MB, record CPU/GPU/clocks. No phone spinner or audible gap, latency growth ≤2 s. Inspector steady with no disconnects. Five-hour VOD has no timestamp gap or in-set dropout, at most two dropouts/hour elsewhere, each heard and explained. Review repeats and freezes. Missing evidence is incomplete.

## G5 • Privacy, authority and independent cutoff before exposure

Use [operating modes](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/OPERATING_MODES.md) and the [sink qualification plan](https://github.com/JosephJMWalker-MBA/box2/blob/aacff5f059c1e8ab71bcf735e4182b94371c72e0/docs/design/SINK_QUALIFICATION.md). Begin isolated with dummy content. Never create a private room recording to prove isolation.

- Owner verifies every stage camera, mic, NVR, SD, cloud, clip ring, recording and room ASR path is disconnected or inhibited in private mode. Confirm externally that only independently isolated prerecorded house ads can continue. Check the transitions into and out of private, stale state, cancellation, operator kill, lost control and reboot. No cached captions, preview, queued frames, room samples, notes or recordings may leak or return. Stop transport on uncertainty. Restore only after fresh authorization.
- Before any active performer integration, identify and verify the real authenticated guest issuer, operator assignment, revision, consent scopes, capture verification and revocation path. A signed line-up, alias or owner house snapshot cannot grant guest rights. Authenticate and scope watchdog origin independently of grant origin. Bind source boot, capture acquisition time, clock domain, assignment, output, generation and sequence. Reject replay, wrong channel, missing proof and clock discontinuity. Unknown semantics deny.
- Measure final room sample before mix, encoding and buffering, ASR intake and queued completions, last visible caption, private cue blank and physical light-off. Trip each independently and together under revocation, privacy, delayed messages, full queues, stalled producer, dead watchdog and frozen sink worker. Require independent downstream fail-off even without callbacks. No heartbeat alone can grant output. ASR-only withdrawal must suppress captions without granting other rights.
- Record synchronized acquisition, issue, delivery, trip and last-output timestamps, worst case, distribution and uncertainty. No positive output at or beyond the earliest applicable lease, sample, watchdog, hard or phase deadline. Budget transport, clock error, queues and actuation in advance. **200, 300 and 1,000 ms are simulated only.** Unknown bounds or missing independent interlock block active use.
- On cold restart deny by default. Reconcile trusted clocks and durable consumed-slot and sequence fences. Discard old grants, buffers and generations. Require verified clear floor, fresh assignment, new entry and explicit start. Prove delayed old messages cannot revive output. No physical implementation is established by #28 or #29.

Record installed-path privacy and safe-stop results separately from future integration. Unimplemented controls remain blocked. Only strictly passive shadow measurement may proceed with those integration gaps open, after safe isolation of the installed path is proved and the owner approves the exact scope.

## G6 • Single proposed public mic and floor trial

The objective is to distinguish verified-source loss, false gate closure, mix dropout and delayed captions during posture changes. Preconditions are G1 evidence, G2 restore readiness, independent G4 acceptance, G5 installed-path safety, an approved matching R2 then Q1 build, shadow enabled and active occupancy off. Confirm stable resources, fresh source, calibration and empty-floor negative control. Use only an authorized show night within 21:00–02:00, a consenting reader, approved passage, observer, stop signal and already-permitted evidence. No new recording rights. Stop at 90 s or earlier on any G2 trip, unexpected mic opening, genuine gate failure or loss of evidence. No extra take.

| Elapsed | Owner action | Observer evidence |
|---|---|---|
| 0–15 s | Enter and settle on the mark | Empty-to-entry transition, verified input, first syllable |
| 15–35 s | Read facing forward | Baseline source, gate, speech, crop and player |
| 35–55 s | Keep reading while looking down | Sentence across movement, body versus framing, gate and ASR |
| 55–65 s | Continue while turning slightly | Last syllable, zoom, framing and ducking |
| 65–70 s | Pause in place | Presence must survive silence. Check music rise and release |
| 70–90 s | Exit and remain clear | Exit time, immediate suppression, muted empty floor, no residual captions or cues |

Align authorized pre-mix, mix, local recording and Source playback by timestamp. Log full-scale and empty chunks, noise, drops, decode cadence, actual crop, frame age, source verification, gate and gain. Never compensate for a closed gate with gain. Require uninterrupted speech on the authorized floor and zero false openings off it. Test wide, medium, tight, moving, dark clothing, changing light, missing feet, occlusion, empty, multiple people and handoff separately where existing evidence permits. Mark uncovered cases open without extending the trial. Shadow grants nothing.

Owner confirms exact spoken words and directions. Preserve original audio and raw finals separately from corrections. Score complete and audible passages, substitutions, deletions, insertions, human-confirmed hallucinations and partial/final latency separately using the [existing scorer procedure](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/DEC19_RESTORATION.md). December baseline was 58.59% WER over 128 words versus 17.19% over an aligned 64-word excerpt, with one confirmed false profanity. Different passages cannot establish model improvement.

## G7 • Cues and performer privacy

- After P1R acceptance follow [Issue #11 A/B review, C, T and P5](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/ISSUE11_PHYSICAL_VALIDATION.md) in order with their own approvals. Verify fake actuator first. Physical P5 requires verified controllability, standby, no performer or armed set, outside show and blackout, owner present with manual off. Low-brightness 3 s test, maximum 5 s, verify off and no FAULT. Preserve stale-command, watchdog and no-rapid-flash limits. Failure means manual off, restore fake actuator under approved procedure and halt. Optional local chime and later public T7/T8 checks require separate authorization.
- Legacy pulses and pre-end wrap do not validate [#28 semantics](https://github.com/JosephJMWalker-MBA/box2/blob/9aa103060fbc50959ade69e7d25831083054af1e/docs/design/PERFORMER_SESSIONS.md). Owner must decide separate indicator capability, polarity, steady GO duration (proposed 1 s), optional private warning (15 s), wrap only during genuinely reserved grace (≤60 s), setup and turnover. Do not drive the legacy spotlight with a one-second pulse. Keep the one-hour cap. Require explicit start, shortened preview and fresh trigger, distinct validated cue phases, no replay or extra GO. Timely higher revisions renew only freshness. Require known empty queue and exact confirmed booking, revision, request and UTC interval for any added time. No turnover or successor encroachment. Test clearing on lapse, exit, withdrawal, extension, hard stop and restart.
- Use the [private browser procedure](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/DEC19_RESTORATION.md) and [Apple TV checks](https://github.com/JosephJMWalker-MBA/box2/blob/92a69a08891ad419eec5f5183699f70121a93803/docs/runbooks/APPLE_TV_STAGE_SCREEN.md) first. Dedicated window or wired HDMI, no desktop mirror. Harmless marker through every preset, movement, reflection and input. Any visibility blocks notes. Named loopback browser only, private mode-600 cards, package and item scope, six-hour maximum. Verify holds, hidden and future items, revoked pairing, wrong package, stale context, heartbeat loss and expiry blanking. Require p95 ≤1 s and worst ≤2 s for display sync. These limits never extend a safety deadline.

## G8 • Rollback and signed evidence

| Checkpoint | Stop or restore |
|---|---|
| G1 or pre-cutover | Stop observation and secure local results. No service change to undo. Any unexpected mutation requires investigation. |
| #25 delivery or quality | Stop trial and contain exposure. Use only the rehearsed, separately authorized matching restore. Restore exact prior files and unit, remove only digest-verified additions, preserve owner data and recording recovery, recheck all 35 hashes, running revision, effective rights, independent player and archive status. No legacy helper or source patch on a running service. |
| P1R CP7–9 | Pacing, audio, picture, camera direction, privacy or show-start failure invokes section R. CP7 rollback before 20:20. Watchdog-only failure needs owner disposition, never a pass. Other manual failures hold for review. Guarded rollback only 02:30–20:20 ET with authorization. Restore c74ccbb first, verify 35 hashes, marker, show status and absent frame_clock. Never undo show-start underneath P1R. Never use backup ROLLBACK.sh. |
| Shadow, cue or restart fault | Deny outputs, isolate, blank display and verify physical off. Restore last verified configuration through its approved path. No automatic restart or repeated trial. #28/#29 require no live rollback. |

For each gate copy this row into the private commissioning log. Keep credentials, identifiers, media, notes and raw transcripts out of GitHub. Publish only sanitized verdicts and evidence references. No missing, inconclusive or unreviewed result can be counted as PASS.

| Gate / candidate and base | ET and UTC interval | Approval scope and expiry / operator | Expected vs observed / private evidence reference | PASS, FAIL, BLOCKED or INCOMPLETE | Stop action, verified restore, owner decision and next permitted step |
|---|---|---|---|---|---|
| | | | | | |

**Current disposition.** G0 evidence assembled. G1–G8 pending. No live change, physical acceptance or stage request.
