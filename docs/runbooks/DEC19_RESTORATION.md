# Box2 delivery, quality and studio qualification

Draft for #24, #19, #21 and #23. Production was verified against c74ccbb on December 19. [Evidence and unknowns](../audit/DEC19_DELIVERY.md). A successful local check alone cannot confirm a viewer has picture or sound.

## During a show

1. Keep the existing automatic stage policy. Confirm the local clock, scheduled show, room grants, verified microphone, gate and recording status separately. In a private session, keep the room isolated. Stop public output if isolation cannot be established. Never open the room, start a second encoder or change the mic source to diagnose a platform failure.
2. On a separate connection, play [CantonRefinery](https://www.twitch.tv/cantonrefinery). Check that the clock advances, sound matches speech and the picture is current. Use the player's Source rendition for comparison. Keep monitoring sound away from the stage microphone. A listing, a preview and a running process each prove less than moving playback.
3. If speech cuts out, preserve the time, whether the performer was still on the floor, zoom, gate and source-verification status. Check the local mix and the corresponding public playback. Do not raise gain to compensate for a closed gate. Do not publish recordings, raw captions, credentials, device IDs or private cues.
4. On c74ccbb, **SHOW LIVE means local only**. For sustained public loss with no safe destination recovery, use the existing supervised manual service procedure only after checking recording obligations, preserving evidence and obtaining authorization for the interruption. The December 19 diagnostic permission was time-limited. A service restart may interrupt recording. Never use repeated restarts to clear unknown platform health.

## Read the proposed status

| Indicator | Evidence and action |
|---|---|
| Local encoder | An increasing FFmpeg frame counter. First count is pending. More than five seconds without progress after advancement is stale. Check local ingest and resource pressure. |
| Publisher process | Legacy, running or disconnected. Bytes sent to the remux process prove only local writes. |
| Twitch reports | Authenticated Get Streams result for the channel. After 35 seconds without fresh data, unknown. Unknown never drives automatic reconnect. Check the credential, clock, API response or rate limit. |
| Session and profile | Eastern session start, next boundary, comedy or daytime. A reused stream ID or mismatched metadata needs inspection. The scheduled phase grants no room rights. |
| Archive | Match an exact stream ID to a public archive ID. Missing, ambiguous and still-growing videos remain unaccepted. A distinct pair of IDs is necessary. Verify final durations, titles, categories and actual playback in the account. |

## Prepare one offline candidate

Use a clean checkout of this PR and the dependencies from CI. Run from the repository root. Each output must be new. No command in this section installs anything, opens the room, signs into Twitch or restarts a service.

```sh
python3 -m tools.deploy.prepare_box2 delivery --base prod --out "$HOME/box2-delivery-review"
python3 -m tools.deploy.prepare_box2 quality --base prod --out "$HOME/box2-quality-review"
python3 -m tools.deploy.prepare_box2 ticker --base prod --out "$HOME/box2-ticker-review"
```

The tracks map to d1, r2 followed by q1, and t1. Here d1 means destination delivery. Issue #23's display uses the studio source. Use base p1r only for qualification on that revision. The guard verifies the original bundle, 35-file manifest, candidate commit, changed paths and hashes, focused tests and exact reverse Git tree. The optional `--installed "$HOME/box2-stream"` repeats the read-only file comparison on the Jetson. A receipt without that flag has `base_checked=false`. A source rollback patch is only for the matching candidate checkout. It cannot restore a live service.

**Installation boundary** — Keep the verified production tree and service unit, preserve settings, owner data, capture and current rollback inventory using the established guarded workflow. Reconcile a changed hash or an open recording before any cutover. The existing P1 installer accepts only its pinned targets. Never give it these candidate bundles or use the legacy rollback helper. Require a separately approved candidate-specific installation and restore rehearsal before switching production. Restore the exact pre-change files, remove only candidate additions verified by digest, preserve owner data, reverify 35 hashes, confirm effective authorities and recording recovery, then independently verify playback. Leave other tracks untouched.

## Operator check before installing anything

The first approved observation can run on the Mac from a checkout of this PR. Use a separate private directory with the broadcaster file described below. Keep the token on the operator machine. This probe permits only token validation, Get Streams and Get Videos. It does not need permission to change channel metadata.

```sh
python3 -m tools.m0.observe_twitch --home "$HOME/.box2-observe"
```

Compare the three samples about 15 seconds apart with contemporaneous Jetson status and a separate player. An observed archive means one public video matched that stream ID at that time. Playback and finalization always remain unverified by this check. The last platform result sets the exit status, 0 for listed, 2 for unknown, 3 for offline. Unknown includes missing credentials. Never restart on this result alone. No settings change, stream key, installation, camera, microphone, service interruption or stage participation is needed.

## Delivery acceptance sequence

1. Start with observation only, separately approved. The candidate's optional `delivery.mode` is off by default. In `observe`, the legacy publisher remains in charge. Provision a dedicated broadcaster-authorized file named `delivery-oauth.json` in BOX2_HOME, owner only, mode 600, with client_id, access_token and broadcaster_id. Never put secrets in a repository, chat, screenshot or command argument. Identity must validate against CantonRefinery. Access-token renewal is an external prerequisite. Loss of API authorization cannot establish a stream outage.
2. Before any dual trial, demonstrate the actual Linux FFmpeg build supports memfd, descriptor-backed option values, the RTMP playpath option and the selected Twitch server using dummy inputs. Refuse any workaround putting keys in command arguments. Verify ingest at Twitch Inspector, VOD storage and visibility, disconnect protection and token lifetime. Confirm account rights to manage broadcast metadata. Require distinct approved comedy and daytime titles and category IDs, licensed content, a closed-night plan, explicit handoff and metadata switches and Director mode. No real channel profiles are supplied by this PR.
3. Verify one synthetic fault first. Keep the same encoder and SSD timeline. Observe pending, three different authenticated offline samples over at least 30 seconds, a 60-second startup grace and a publisher-only recovery. A failed publisher process also requires fresh evidence. Backoff is 45, 120, then 300 seconds, with four opens at most per rolling 30 minutes, persisted before spawn. A broken state file requires intervention. A failed observer never proves offline. A healthy competing stream blocks a fresh connection. Revocation beats recovery.
4. Only after acceptance, trial the two actual boundaries. At 20:30 ET close daytime, wait for verified disconnection and start comedy with house content. At 21:00 the existing authority kernel independently decides stage access. At 02:00 return to house content. At 02:10 close comedy and start daytime. The initial proposed offline minimum is 100 seconds. Polling and metadata checks can lengthen it. Measure before tuning. Spring-forward maps the absent 02:10 to 03:10. The repeated fall hour is one session. Closed nights, holds and private rehearsals still apply.
5. Record two distinct stream IDs, corresponding public archive IDs and finalized durations after both sessions end. Compare real playback across the joins, not just API results. Keep #24 open until recovery, truthful profiles and both VODs pass.

## Stage quality acceptance

Keep the [P1 revision qualification](P1_REVISION_QUALIFICATION.md) separate from renderer and gate changes. The failed older hotfix remains excluded. Retain all [broadcast criteria](BROADCAST_RELIABILITY.md), including encoded A/V and endurance checks.

R2 + Q1 supports `stage_gate.shadow=true` with occupancy off. It compares the detector with the old mic decision. No sample is a permission grant. Check calibration against actual camera states, including wide, medium, close and moving, plus a valid empty floor. Dark clothing, tight crops or missing feet may defeat HOG. Never infer presence from loudness or open a room microphone by default. Reject any false onstage detection off the floor. With occupancy active, missing calibration or stale body evidence closes the gate.

After separate hardware approval, use one 90-second public check in the authorized window. Allow 15 seconds for entry, read 20 seconds facing forward, 20 seconds looking down, 10 seconds turned slightly, hold a five-second pause, then exit for 20 seconds. Capture only already-authorized evidence. Compare first and last syllables, source validity, dip and release, gate transitions, input full-scale and empty chunks, decode cadence and actual crop. Verify a continuous sentence through each movement, immediate response to privacy and a muted empty floor before any active trial. Stop for resource pressure, exposure, recording risk or stalled frames.

Use `python3 -m tools.m0.caption_score REFERENCE.txt FINALS.jsonl` privately on a selected, manually verified passage. Keep original audio and raw finals immutable. Score the complete passage and a separately marked audible interval. Compare false words by human review. Report final and partial latency separately. Use the same pre-mix input for model comparisons. No in-service model swap.

## Programming and ticker

Keep the current engine as the single program clock. Use the existing Control Center to select an approved package, start, hold, resume, skip and end. The Friday example has opening, Newsroom, Roasts, Picture This and after-hours blocks. It is an example, never an authorization for another date. Use the existing ChessHeat and house path for standby and approved music, countdown and interstitial controls. Standby still permits program preparation. Private, stale and withdrawn contexts block commands that would queue a reveal. On a loss of the stage view the active panel hides and holds, even immediately after starting. Restore the authorized public context and explicitly resume or choose a new item. Verify asset rights, schedule exceptions, stage starts and endings, concealed content, manual override and fallback in a rehearsal before R1 activation. Do not activate new commercial or booking copy without approval.

For a reviewable edition, work on a private draft. Preview alone writes nothing.

```sh
python3 -m tools.programming.editorial tools/programming/content/history_dec20.json
```

Each fact requires a source URL, verification and the correct Eastern calendar date. Add an optional joke only to a private copy. Include `--include-jokes` to review its separate COMEDY line. The owner can rerun with the same options and `--approve-preview` followed by the exact printed digest. Any revision needs a new review. Use authorized expiring booking, music and project rows only. Reference opted-in, expiring, all-phase promotions by message_ids. On withdrawal, expire or remove the source message immediately. The renderer rechecks the reviewed row against messages.json each refresh. Edits, removal, missing consent or an unreadable store suppress that line. For direct copy, withdraw the dated edition and review a replacement. The review hash binds the preview to the saved version. It does not authenticate other users of the same operating system account.

After independent T1 approval, `editorial_cache=true` in ticker.json selects the local edition. Sponsor thanks and the house name survive a missing or expired file. Old jokes are excluded. The optional `--ticker-guide` on the existing panel publisher supplies upcoming schedule lines from program_schedule.json, expiring at the next start or within 60 seconds. No network or generation runs in the renderer.

## Private stage screen

Start with the current browser display and a dedicated mirrored window or wired HDMI. Evaluate that path before installing another app. The native tvOS client receives the existing image protocol. Private cards use the browser only. Keep pairing keys private and avoid whole-desktop mirroring. Test a harmless marker through all camera presets, lens moves, mirrors and other video inputs. If the screen or reflections appear anywhere, leave private cards off.

With a named browser endpoint, the new opt-in flags are `--cue-endpoint NAME --screen-out-of-shot`. They require numeric loopback, a named browser key and no LAN or general notes switch. Use a local browser or a separately authorized loopback tunnel. Keep performer-cues.json outside public assets, owner-only mode 600 in the programming root. Fields are version 1, package fingerprint, starts and expires as epoch seconds (six hours maximum), and cards keyed by segment and item IDs. Optional text fields are recall, next, set, history, instruction and reminder. The item timer follows the existing program clock through holds. The cue overlay never reads a future item or a concealed segment. A stale context, wrong package, expiry or lost heartbeat must clear it. Confirm on the actual screen with the existing [Apple TV procedure](APPLE_TV_STAGE_SCREEN.md). Require p95 at most 1 second and worst at most 2 seconds. No physical sync result is claimed.
