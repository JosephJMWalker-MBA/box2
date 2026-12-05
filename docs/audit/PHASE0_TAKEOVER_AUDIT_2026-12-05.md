# BOX2 — Phase 0 Takeover Audit (Issue #10)

**Auditor:** Claude Code (cloud session, isolated Linux container). **Date:** 2026-12-05 (America/New_York).
**Scope:** Issue #10 Phase 0 in full, plus the additional P1 requirement *Independent Director Operation and Creative Capture*.
**Authority:** Inspection, preservation, isolated testing, and reporting only. I made **no** fixes, merges, deployments, production restarts, PTZ moves, firmware/config edits, source edits on any existing branch, or new features. This report and its evidence files are the only repository change. They are committed on `claude/practical-gates-mq8k03`.

**Status: STOPPED AT THE OWNER REVIEW GATE.** Implementation starts only after separate owner authorization.

**Update 2026-12-05:** the owner answered decisions 1–3 and asked for chat music voting. They are recorded in §15.1; §1, §8, §12 and §13 carry dated annotations. Implementation authorization (decision 12) is still open.

---

## 0. How to read this report

| Disposition | Meaning |
| --- | --- |
| **PASS** | I verified it directly with the command or method shown. |
| **FAIL** | I verified a defect directly (test, simulation, or code inspection with an exact reference). |
| **BLOCKED** | The check needs something prohibited or unavailable (production access, hardware, a credential, a live viewer). I did not attempt workarounds. |
| **NOT RUN** | Possible in principle, but I skipped it on purpose. The reason is stated. |

Evidence classes, from strongest to weakest:
1. **Observed here**: commands I ran in this session. Logs are in `docs/audit/phase0-evidence/`.
2. **Repo artifact**: committed JSON, results or docs written by Antigravity on the device. These are historical and I did not reproduce them.
3. **Owner report**: statements in issues or PR comments.
4. **Assertion**: claims in commit messages or docs with no supporting artifact.

Code references are to **`feature/stage-director-antigravity-kickoff` @ `41a3122`** unless stated otherwise.

**Access reality for this session.** No user machine was attached (`list_computer_folders` returned an empty list). That means the Jetson, the M4 Mac, the Antigravity workspace, the NVR, OBS, recordings and telemetry were all **unreachable**. `box2.yurrmom.com` returned an origin **HTTP 403** (LiteSpeed) to this datacenter client. A read-only Twitch public-metadata query was **denied by this session's permission policy**; I did not retry it or route around it. Every check that needs those systems is marked **BLOCKED**. Section 14 lists the exact read-only steps the owner can run to unblock each one.

---

## 1. Executive summary

1. **The production code path bypasses every consent and authorization gate.** `DirectorStream.ensure_session()` (`tools/jetson/box2_stream.py:3524-3540`) creates a perpetual, self-renewing 7-day `BookingSnapshot` with `privacy_class="public"`, `live_consent=True`, `tracking_consent=True`, `capture_verified=True`, and then calls `start_set(..., host_confirmed=True)`. It was introduced in `2f601a6` ("auto-renewing session … auto-reacquisition", 2026-11-16), one day after the production deployment. The Milestone 7 lifecycle tests (zero reads/writes after revoke, private bookings fail closed) all pass, but they test a library path that production never takes. **FAIL (P0).**
2. **The stage camera and mic go live to Twitch every night from 9 PM to 2 AM with face tracking, captions and SSD recording.** No booking, check-in or consent check is involved. The schedule uses naive device-local time and ignores **Tuesday** and date exceptions (`box2_stream.py:180-205, 280-295`). This conflicts with AGENTS.md §4 and §8 and with `PRIVATE_REHEARSAL_BROADCAST_CONTINUITY.md`. **FAIL (P0).** *Owner decision 2026-12-05: keep the nightly 9 PM–2 AM live stage running (§15.1).*
3. **Genuinely private, locally recorded rehearsal is not supported.** `rehearse` is a **public** stage broadcast. `privacy` is a *standby presentation*: the room mic is software-gated to zero, but camera and mic are still acquired and decoded, and the exterior camera keeps broadcasting. `off` stops all recording. Recording authorization does not exist separately from broadcast activation. **FAIL** against the P1 requirement.
4. **The exterior parking-lot camera (NVR ch1) is composited into the public stream.** This happens during standby (the default PIP) and on stage (the "wall projection"). It can reveal arrivals and departures, which the canon forbids for private guests, and it films neighbors' surroundings. ~~FAIL (P0 privacy).~~ **Re-rated 2026-12-05:** the owner keeps it on, and Issue #10 itself lists parking-lot overlays as programming to preserve, so P0 overstated it. The residual risk is limited to private-guest arrivals and neighbors (§8 R3, §15.1).
5. **None of the four quota-interrupted repairs is in the repository.** Commit `41a3122` is the last on any branch.
   - **Silent Twitch tee failure:** health is the encoder frame counter, the Twitch FLV slave and the SSD ring share one FFmpeg process, and there is no independent delivery check. Unfixed.
   - **Optical whip-saw:** I reproduced the mechanism with the real `ShotDirector`. Lens zoom is read as performer movement, so every close-up is aborted when lens settle is ≥1.8 s.
   - **Torso continuity:** the empty-stage reference is wiped on every optical move, which disables the torso hold.
   - **Dark-room alarms and ASR latency:** `av_drift_ms` is actually mic-queue depth × 50 ms, and the last commit "calibrated" it by raising the threshold from 120 to 260 ms. `asr_lag_ms` measures time since the last caption, not decode latency.

   Whether the Antigravity workspace or the Jetson holds uncommitted partial fixes is **BLOCKED** (unreachable).
6. **Tests: the 125-test claim at `41a3122` holds. All 125 pass with 0 skipped once OpenCV is installed.** **CI passes with 18 tests skipped**, including the privacy-critical capture-lifecycle tests, because the workflow installs no dependencies. The PHP MVP suites (PR #1 and PR #5) and the OBS probe suite also pass in isolation.
7. **A fresh rebuild from the repository fails.** `install_service.sh` deploys only `box2_stream.py`, which then crashes on import (`No module named 'tools'`). `STAGE_DIR` is hardcoded to `/home/<user>/stage-director`. The disaster-recovery guide's test command fails. Faster-whisper, PipeWire, go-librespot, Stockfish and python-chess are not installed by any script. **FAIL (P1 operational continuity).**
8. **Deployment ran ahead of the written review gate.** The last owner review in PR #9 covers Milestone 6 (`41ab9f8`). Its Milestone 7 assignment says "no live camera/mic, NVR, Twitch, OBS, PTZ, website, or host service changes." The 42 later commits are unreviewed in PR #9. They include "deploy Stage Director to live production Twitch service" (`56a654f`, Nov 15), Spotify/Suno radio with ad interception, ChessHeat, captions and optical cinematography. Issue #10 acknowledges that production deployment happened, but there is no written authorization record for it in the repository.
9. **Rights and terms exposure.** `box2_radio.py` routes the Spotify Free web player into Twitch, swaps out Spotify's ad breaks, and "DMCA-shields" third-party tracks after they start. `sync_yurrmom_previews.py` pulls Apple and Spotify *preview clips* to use as broadcast music. Issue #10 forbids replacing platform ads and generating artificial streaming royalties. **Owner decision required.** *Owner 2026-12-05: Spotify Premium is available and chat should vote on songs and skips. Premium removes the ad problem, not the broadcast-rights problem (§15.1).*
10. **Worth preserving:** a working, well-tested pure-Python decision core (`stage_director/*`); real on-device Jetson benchmarks; a hot-reloadable programming layer (ticker, countdown, ChessHeat, beds, ads); an SSD ring with clip and SRT export that works end-to-end in my sandbox; the read-only OBS probe; and the PHP/SQLite booking MVP with 300+ passing checks.

**Bottom line:** the system broadcasts and records reliably enough to be useful, but its privacy model is synthetic. Before any guest performer, private rehearsal or audience-interaction feature, the first implementation milestone must replace the fabricated consent with real, separate authorities for broadcast, room capture, local recording, ASR and the exterior camera.

---

## 2. Current production state

| Item | Best available evidence | Class | Disposition |
| --- | --- | --- | --- |
| Production host | Jetson Orin Nano Developer Kit Super 8 GB, Ubuntu 24.04.4, L4T R39.2.1 (JetPack 7.2.1), kernel 6.8.12-tegra, 25 W MAXN, FFmpeg 8.0.1, GStreamer 1.24.2, OpenCV 4.8.0 (`docs/JETSON_BENCHMARK_REPORT.md`) | Repo artifact | **BLOCKED** (not re-verified) |
| Live service | systemd **user** unit `box2-stream.service`: `python3 -u %h/box2-stream/box2_stream.py run`, `Restart=always`, linger enabled | Repo | **BLOCKED** |
| Code actually deployed | Unknown. The last committed head is `41a3122` (2026-11-28 00:34 ET). Deployment appears to be file copies, not `git checkout`. Use the hash manifest in `phase0-evidence/10_deployable_sha256_41a3122.txt` to compare. | — | **BLOCKED** |
| Pre-Director baseline (Nov 14) | PID 266619, `passthrough_remux (-c:v copy)`, 10.41 fps, ~25 days uptime, **91 lifetime restarts** (`tools/jetson/milestone7_benchmark_results.json`) | Repo artifact | Historical only |
| Current output (per code) | Director mode: OpenCV composite, `libx264 veryfast zerolatency`, 720p (1080p if a 4K probe succeeds), 10–15 fps source with `-r 30` output, 2500k (6000k at 1080p), AAC 48 kHz, FLV to `rtmp://live.twitch.tv/app` teed to SSD `segment` ring | Code | Design only. **BLOCKED** live |
| Daily schedule (per code) | 21:00–02:00 device-local = `stage` view (preset 16, Stage Director, mic live when someone is framed). Otherwise `privacy` standby (preset 17 wall sign, parking-lot PIP, ChessHeat, music). Every day, including Tuesday. | Code | **FAIL** vs AGENTS.md §8 |
| Twitch public delivery | Not observable from here (origin 403 and policy denial) | — | **BLOCKED** |
| Legacy website `box2.yurrmom.com` | Origin returns 403 to datacenter clients, `server: LiteSpeed`, HTTP/2 over TLS | Observed | **BLOCKED** for content and HTTPS trust |
| Booking MVP (PR #1/#5) | Not deployed (README and LAUNCH canon). There is no Jetson snapshot API. | Repo | As documented |
| Mac M4 / OBS | Reference and transitional. OBS 32.2.2 and BlackHole history are in Issue #2. | Owner report | **BLOCKED** |

---

## 3. Repository and deployment discrepancies

### 3.1 Branch map (all refs preserved; see §4)

| Ref | Head | Relation to `main` | Content | CI |
| --- | --- | --- | --- | --- |
| `main` | `8bac288` | — | Docs only (canon) | — |
| `feature/stage-director-antigravity-kickoff` (PR #9, draft) | `41a3122` | +52 / −0 | `stage_director/` (pure Python), `tools/jetson/` (production service, 4,372-line `box2_stream.py`), docs, stills | Green, but 18 skipped |
| `codex/secure-box2-mvp` (PR #1) | `044cd1e` | +3 / −7 (diverged) | PHP/SQLite MVP | My local run: PASS |
| `codex/private-room-top5` (PR #5, stacked on #1) | `0f7de0e` | +11 / −3 | MVP plus private capture and Top 5 ledger | My local run: PASS |
| `codex/obs-event-timeline-and-community-highlights` (PR #7) | `5309d69` | +2 | Docs | — |
| `policy/curated-showcase-booking` (PR #6) | `c48b33c` | +3 | Docs | — |
| `jetson/obs-readonly-probe` (no PR) | `3af98c1` | +1 | Read-only OBS WebSocket probe and inventory script | My local run: 11/11 PASS |

### 3.2 Discrepancies

| # | Discrepancy | Evidence |
| --- | --- | --- |
| D1 | Production behavior (synthetic consent, auto-reacquire, nightly auto-live, parking-lot broadcast) contradicts the hardening the owner reviewed in PR #9 milestones 1–6. | §6 and §8 |
| D2 | 42 commits after M6, including the production deployment, have no recorded owner review in PR #9. The M6 review's next assignment said "no live camera/mic, NVR, Twitch, OBS, PTZ, website, or host service changes." | PR #9 review history |
| D3 | The repository cannot reproduce production (installer layout, hardcoded paths, undeclared dependencies). | `phase0-evidence/06_installer_reproducibility.txt` |
| D4 | Deployed bytes on the Jetson, the Antigravity workspace (`/Users/<owner>/.gemini/antigravity/scratch/box2`, named in `tools/jetson/generate_comparison_graphic.py`), and the GitHub head have **unknown** mutual drift. | **BLOCKED**; manifest provided |
| D5 | The DR guide says "96 tests"; the head has 125. The DR guide says JetPack 5.x/6.x; the device is JetPack 7.2.1. | `docs/DISASTER_RECOVERY_AND_REBUILD_GUIDE.md` |
| D6 | The CI `paths:` filter covers only `stage_director/**`, so changes only under `tools/jetson/**` do not trigger CI. | `.github/workflows/stage-director-tests.yml:5-7` |
| D7 | README "Current status" describes only PR #1. It does not mention the live Jetson service. | `README.md` on `main` |
| D8 | Real recordings are referenced but are not in Git (correct): `~/stage_shadow_rehearsal.mp4`, `~/reframed_director_rehearsal.mp4`, `/mnt/ssd/box2-clips/{ring,saved}`, and gitignored `tools/jetson/*.jpg, *.mp4, stills_v2/` in the Antigravity workspace. | Code paths; `.gitignore` |

---

## 4. Preservation actions taken

| Action | Method | Result |
| --- | --- | --- |
| Fetched every branch and PR head | `git fetch origin '+refs/heads/*:…' '+refs/pull/*/head:…'` | 7 branches and 5 PR heads |
| Full-history bundle of all refs | `git bundle create … --all` then `git bundle verify` | Verified. Kept in session scratch (sha256 in `00_ref_manifest.txt`). The durable copy is GitHub itself; nothing was deleted, rewritten or force-pushed. |
| SHA manifest of all refs | `git for-each-ref` | `phase0-evidence/00_ref_manifest.txt` |
| Deployable-file hash manifest | `sha256sum` at `41a3122` | `phase0-evidence/10_deployable_sha256_41a3122.txt` |
| Original branches, PRs, issues, configs, recordings | Not modified | **PASS** (no writes outside this report) |
| Antigravity workspace, Jetson files, SSD recordings, calibration | Cannot reach | **BLOCKED**. The owner steps in §14.1 preserve them without altering the originals. |

Isolation used for every test: separate `git worktree`s under scratch, a sandbox `HOME`, `unshare -n` (no network namespace) where loopback was not needed, and `timeout` bounds. The only exceptions were loopback-only HTTP/WebSocket tests, which ran in the host namespace with proxies unset. Five tracked PNG fixtures that the test suite rewrites were restored in my scratch worktree. No repository branch was affected.

---

## 5. Inventory (repo-asserted; live verification BLOCKED)

**Cameras and channels.** These are *assumed* by code, not discovered.
- NVR (Reolink, LAN). It is found by **MAC address**. On restart, if the last-known address doesn't answer with the expected MAC, the service falls back to a **64-thread subnet-wide ping sweep** (`find_nvr`, `box2_stream.py:312-325`).
- ch0 is the stage PTZ **RLC-823A** (4K, 5× optical). Video comes as HTTP-FLV with a session token; mic audio comes via RTSP sub-stream (`h264Preview_01_sub`).
- ch1 is the **RLC-811A** "Parking Lot Center". Its video is used in the public composite and its audio is forbidden.
- `AudioAuthorityPolicy.forbidden_nvr_channels = (1..7)` names "Parking Lot, Lesson Rooms, Recording Booth, Reception Desk" (`stage_director/signal_integrity.py:33-45`). This implies more zones exist, but **no channel was discovered**. Issue #10 requires discovery.

**Optics and presets.** Preset **16** = stage resting. Preset **17** = privacy (Box 2 wall sign). Optical zoom positions are wide 5, medium 10, close-up 14 (0–34 range). PTZ backlash settle pass. At startup the service **writes camera config**: `SetAiCfg aiTrack=0` and `SetIsp` (60 Hz anti-flicker, DRC) (`nvr_configure_stage_optics`, `box2_stream.py:400`). Firmware versions are unknown (**BLOCKED**).

**Calibration.** The stage polygon was widened to x:5..635 and the floor cutoff set to y=315 (640-scale). Face fraction, headroom, max zoom, torso threshold and right-wall exclusion are tunable through `config.json` and `ticker.json` (hot reload).

**Audio sources and routing.**
- Stage mic (camera mic via NVR RTSP) goes through provenance verification (MAC, channel, OSD name), the stage gate, rumble HPF, auto-duck mixer, limiter, and FFmpeg pipe.
- A preferred USB "StageMic" ALSA match is supported if present.
- Music sources: SSD house music, **532-track YurrMom.Com preview catalog** (Apple/Spotify previews), generated stage beds and warm-up tracks, a Suno browser profile and Spotify Free browser profile through the PipeWire null-sink `box2_dj_bus`, and go-librespot (Spotify Connect "BOX 2 Stream").
- House ads come from `/mnt/ssd/media/box2-ads`.

**Services and processes.** `box2-stream.service` (user unit), go-librespot user unit (`install_spotify_connect.sh`), PipeWire, browser profiles for Suno and Spotify, Stockfish (`~/.local/bin/stockfish`), and faster-whisper `base.en` int8 at `/mnt/ssd/models/box2-asr`.

**Storage and retention (per code).**

| Path | Content | Retention | Note |
| --- | --- | --- | --- |
| `/mnt/ssd/box2-clips/ring/seg_%04d.ts` | Broadcast composite (overlays, music, ticker), 15 s segments | Wrap at 2880 segments ≈ **12 h** | Records during standby too |
| `/mnt/ssd/box2-clips/saved/*.mp4,.srt` | Operator clips plus SRT | **Unbounded** | No consent link |
| `/mnt/ssd/box2-clips/captions.jsonl` | Filtered ASR utterances | **Pruned at 24 h** | Original speech lost |
| `/mnt/ssd/box2-clips/sets.jsonl` | Auto-detected onstage sets | Unbounded | Face-presence based |
| `/mnt/ssd/box2-clips/integrity.jsonl` | Telemetry | Unbounded; every 2 s while not HEALTHY | Dark room means continuous growth |
| Reolink NVR / SD / cloud | Independent recording | Unknown | Not controlled by the Jetson (**BLOCKED**) |

**External integrations.** Twitch RTMP ingest (stream key in `config.json`). Apple iTunes Search API and the Spotify embed (catalog sync). Suno and Spotify web players. Spotify Connect. There is **no** Twitch chat, EventSub, Helix or booking API integration (only "future Chat DJ" comments in `box2_radio.py:378,419`).

**Network posture.** The NVR is reached with `CERT_NONE` and `SECLEVEL=0` TLS (`legacy_tls`, `:328`). The camera FLV session token travels over cleartext HTTP on the LAN. Restarts can trigger a 64-thread subnet ping sweep whenever the last-known NVR address fails.

---

## 6. Validation matrix

| ID | Check | Method / command | Evidence | Disposition |
| --- | --- | --- | --- | --- |
| V1 | Stage Director suite at `41a3122` | `HOME=<sandbox> unshare -n python -m unittest discover -s stage_director/tests -v` (OpenCV-headless 5.1.0, numpy 2.5.3, Pillow 13) | `01_…txt`: **Ran 125, OK, 0 skipped** | **PASS** |
| V2 | Same suite with pytest from repo root | `python -m pytest -q stage_director/tests` | 125 passed | **PASS** |
| V3 | CI actually executes the privacy tests | `gh api …/actions/jobs/<id>/logs` for `41a3122` | `02_ci_skip_gap.txt`: `OK (skipped=18)`, including "private booking must fail closed with 0 reads and 0 writes" and "revoking consent halts acquisition" | **FAIL** (coverage gap) |
| V4 | Simulator, framing simulator, OBS request fixture | `python -m stage_director.simulate [--framing]`, `python -m stage_director.obs_request_fixture` | `03_…txt`: cues `warn_60` at 541 s, `warn_15` at 586 s, `time_up` at 600 s; fixtures "ALL PASSED" | **PASS** |
| V5 | M7 capture lifecycle and A/V mux reproduction (x86, not Jetson) | `run_milestone7_validation.py --duration 75 --output/--json-out/--stills-dir <scratch>` under `unshare -n` | `04_…txt`: 1950 reads/writes, **300 post-revoke reads and writes dropped**, lifecycle `stopped`, A/V drift 21.3 ms start / 6.7 ms end, ffprobe valid | **PASS** (library only; see V12) |
| V6 | M7 harness robustness | Same | Crashed with `TypeError` when the system cascade was missing (hardcoded `/usr/share/opencv4/...`). Under OpenCV 5.x, `AttributeError: no CascadeClassifier`. It reports "Live service completely uninterrupted: True" with `PID: None`. | **FAIL** (evidence-quality defect) |
| V7 | PHP MVP PR #1 @`044cd1e` | `php -l` (31 files); `php tests/{run,blocks,migrations,ops,http}.php`; Playwright `tests/browser.cjs` | `05_…txt`: 78 + 64 + 65 + ops + **50 HTTP**; browser 12 PASS, 0 FAIL | **PASS** |
| V8 | PR #5 @`0f7de0e` | Same plus `p1.php`, `p1-upgrade.php` | 78 + 64 + 65 + ops + **67 privacy/capture/editorial** + upgrade + **67 HTTP**; browser 17 PASS | **PASS** |
| V9 | OBS read-only probe | `python -m unittest discover -s tools/jetson -p 'test_*.py'` (`jetson/obs-readonly-probe`) | 11/11 OK (mock server on loopback) | **PASS** |
| V10 | Installer and rebuild reproducibility | Sandbox `install_service.sh` with stubbed `sudo`/`systemctl`/`loginctl`, no network | `06_…txt`: deployed service fails on import; DR test command fails; deployed layout gives 12 failed tests | **FAIL** |
| V11 | Secrets in Git (all refs, full history) | `git log --all -p -G '<stream-key \| rtsp-cred \| password patterns>'` plus tree scans | Only placeholders and test fakes | **PASS** |
| V12 | Identifiers in Git | `git grep` for RFC1918 addresses and MACs | A private LAN address and the NVR MAC are committed in the DR guide (lines 21/66/97), `config.json.example:3`, `signal_integrity.py:39`, `box2_stream.py:724`, and tests | **FAIL** (low severity; Issue #10 asks to redact identifiers) |
| V13 | Committed images contain no real people | Contact sheet of committed stills | Synthetic cartoon faces only | **PASS** |
| V14 | Production consent and authorization enforcement | Code inspection `box2_stream.py:3524-3540` | Perpetual synthetic consent | **FAIL (P0)** |
| V15 | Private room denial / private rehearsal | Code inspection: view resolver, mic gate, ring tee, cam2 overlay | Acquisition continues, mic is gated in software only, ring records, exterior camera broadcast, no NVR control | **FAIL (P0)** |
| V16 | Schedule (America/New_York, Tuesday, exceptions, DST) | Code inspection `:180-205, :280-295` | Naive `datetime.now()`, no weekday or exception handling | **FAIL** |
| V17 | Silent Twitch tee failure (fix #1) | Code inspection `:3329-3338, :3956-4043` | Not fixed (§7.1) | **FAIL**; live **BLOCKED** |
| V18 | Optical whip-saw (fix #2) | Deterministic simulation with the real `ShotDirector` | `07_…txt`: false `physical_movement_pullback` on every close-up when settle ≥1.8 s; none with lens-normalized coordinates | **FAIL** (mechanism reproduced); live **BLOCKED** |
| V19 | Torso continuity across optical changes (fix #3) | Code inspection `:3694-3722, :3763` | Reference wiped on each optical move | **FAIL**; live **BLOCKED** |
| V20 | Dark-room false alarms and ASR decode latency (fix #4) | Code inspection `signal_integrity.py:213-379`, `box2_stream.py:3840-3862` | Not scene-aware; drift and lag metrics are mislabeled | **FAIL**; live **BLOCKED** |
| V21 | Standby sign focus during ChessHeat | Code inspection (preset 17 recall, no focus verification; sharpness ROI is stage-specific) | No sign-aware focus check exists | **BLOCKED** (needs live view); design gap noted |
| V22 | Unique source FPS vs encoded FPS | Code: source 10–15 fps rawvideo with `-r 30` output (duplication) | Expected ~2–3× duplicate frames by design; not measured live | **BLOCKED** |
| V23 | A/V sync in production | Telemetry `av_drift_ms` = queue depth × 50 ms | Not a sync measurement | **FAIL** (metric); live **BLOCKED** |
| V24 | Audio authority (mic provenance) | `test_stream_resilience` audio-authority tests pass (V1). Code pins MAC, channel and OSD. | Unit-level only | **PASS** (unit) / **BLOCKED** (live) |
| V25 | Caption and clip integrity | Sandbox CLI `clip` → MP4 + SRT; ffprobe | `08_…txt`: 120.2 s A+V MP4; SRT offsets correct | **PASS** (sandbox) |
| V26 | Transcription command | `box2_stream.py captions transcribe <mp4>` without faster-whisper | Clean failure message | **PASS** (error path); real ASR **NOT RUN** (no model download; x86 latency would not represent the Jetson) |
| V27 | Storage capacity, thermal and load headroom | Committed tegrastats (M7: CPU mean 44%, VDD_IN mean 6.5 W, RAM ~2.7 GB during the synthetic run *alongside* the passthrough service) | Historical; the current director-mode load is unknown | **BLOCKED** |
| V28 | Restart and recovery evidence | Code: `Restart=always`; in-process retry wait 6→30 s (`:4032-4036`); 20 s stall detector, NVR re-login | No current logs | **BLOCKED** |
| V29 | Twitch delivery (independent viewer) | Public metadata query | Denied by session permission policy; origin 403 for the website | **BLOCKED** |
| V30 | Archived-media replay of real performances | No access to recordings | — | **BLOCKED** |
| V31 | Twitch live switchover test (`test_live_switchover.py`) | Transmits to Twitch | Prohibited egress | **NOT RUN** (prohibited) |
| V32 | Shadow recording from the live camera (`run_stage_shadow_recording.py`) | Connects to the production NVR | Prohibited | **NOT RUN** (prohibited) |
| V33 | Owner CLI state transitions | Sandbox copy, 20 commands | `08_…txt`: all exit 0 (unknown command exits 1); state transitions as documented in §9.3 | **PASS** (sandbox); live effect **BLOCKED** |

---

## 7. Reconciliation of the four interrupted repairs (and the sign-focus item)

None of these fixes is present in any branch on GitHub. Uncommitted work may exist on the Jetson or in the Antigravity workspace; checking requires the owner steps in §14.

### 7.1 Silent Twitch tee-output failure: **FAIL (unfixed)**
- One FFmpeg process writes `-f tee "[f=flv]rtmp://…|[f=segment:onfail=ignore]ring/seg_%04d.ts"` (`:3329-3336`). The FLV slave has **no `onfail`**, so the tee default applies and its failure aborts the whole process.
  - **Consequence A:** a Twitch, DNS or ingest outage kills **local recording** too. Ring continuity depends on Twitch reachability.
  - **Consequence B:** health = the FFmpeg `-progress` frame counter plus "stdin write succeeded" (`last_progress` is refreshed on every successful pipe write). That measures the **encoder**, not **ingest acceptance** or **public playback**. A blackholed TCP path can look healthy until socket buffers fill.
- `status.json` reports `state: live` once FFmpeg starts. There is no independent confirmation that the stream is live (no Helix/API check, no RTMP acknowledgment tracking).
- After a fault, the restart path re-runs `find_nvr` (with a subnet sweep if the cached address fails) and `nvr_login` before it attempts Twitch again. The NVR session and camera stream are torn down for a Twitch-side problem.
- **Required repair (not implemented):**
  - Run the ring recorder and the Twitch publisher as independent processes, or as a tee with independent slaves and per-slave health.
  - Add a delivery probe that is distinct from encoder health.
  - Make DNS and reconnect behavior explicit with bounded backoff, so local recording continues through outages.
  - Give `status.json` separate `encoder_ok`, `ingest_ok`, `public_live_confirmed` and `ring_ok` fields.
  - Test with fault injection against a local RTMP sink (DNS failure, RST, blackhole, ingest rejection).

### 7.2 Optical medium/close-up whip-saw: **FAIL (mechanism reproduced)**
- `ShotDirector.step` estimates performer speed from face-box x in **raw frame pixels** (EMA, `cinematography.py:122-128`). It never resets `_last_face_x` when the lens zooms. Optical zoom radially shifts an off-centre face, so a stationary performer appears to "move". The `CLOSE_UP → MEDIUM physical_movement_pullback` guard is only `dwell ≥ 2.0 s` (`:174-175`), shorter than the lens/AF settle the slew concealer allows (up to 2.6 s).
- **Evidence:** `07_optical_whipsaw_simulation.txt`. A stationary, continuously speaking performer with lens settle ≥1.8 s and a 120–400 px offset gets **2 of 2 close-ups aborted** as `physical_movement_pullback`. The lens-normalized control gets **0 of 2**.
- Additional contributors: `_committed_optical_pos` is set at request time, and the HTTP zoom call is fire-and-forget (`:3769-3773`), so a failed call desynchronizes the model from the lens. Speed thresholds are not scaled by zoom factor.
- **Required repair:** normalize motion to lens-independent coordinates (divide by the zoom ratio around the optical centre); add a post-move settle window that freezes velocity estimation until AF settles; confirm the lens position; turn the simulation into a regression test; replay authorized footage.

### 7.3 Torso continuity across optical changes: **FAIL (unfixed)**
- The torso-presence hold compares a torso ROI with `_empty_stage_gray` (`:3694-3722`). Each optical move sets `_empty_stage_gray = None` (`:3763`). The reference is rebuilt only while the stage looks *empty and unlocked*, so after any zoom the hold cannot engage. Momentary face loss (profile, mic occlusion, AF blur) then falls to loss → wide, which is the reported discontinuity.
- **Required repair:** per-zoom-position references or a presence model that does not depend on an empty-stage background (e.g., person or torso detection on the sub-stream); carry tracking identity through optical changes under the settle window from 7.2.

### 7.4 Dark-room false alarms and ASR decode latency: **FAIL (unfixed, metrics mislabeled)**
- `is_sharp` = Laplacian variance ≥ 28 in a fixed stage ROI. Exposure uses a fixed "jukebox" ROI tuned for the wide preset (`signal_integrity.py:213-262`). In a black-painted dark room, on the privacy preset, or at other zooms, these are scene-unaware, so the status is `DEGRADED_QUALITY` and a log line is written every 2 s.
- `av_drift_ms` is `max(0, (len(mic_queue) - 2) * 50)` (`:3848`). That is a **queue-depth proxy, not A/V drift**. Commit `41a3122` subtracted 2 and raised the threshold from 120 to 260 ms. **That silences the alarm without measuring sync.**
- `asr_lag_ms` is "ms since the caption snapshot last updated while a performer is framed" (`:3849`). It grows during silence and is capped at 2500. **It is not decode latency.** Real per-chunk decode time, real-time factor and queue wait are not measured.
- **Required repair:** scene- and preset-aware quality baselines with hysteresis and a dark-scene state; a PTS-based A/V sync measurement on output packets (as the M7 ffprobe method does offline); per-chunk ASR timing (enqueue → decode start → decode end).

### 7.5 Standby sign focus during ChessHeat: **BLOCKED (design gap)**
Preset 17 is recalled with a settle pass (`:3575`), and focus is left to camera AF. Nothing verifies the sign is in focus, because the sharpness ROI and thresholds are stage-specific. ChessHeat runs Stockfish (`Threads 1, Hash 16, depth 6`) in a background worker. CPU contention with the composite loop is plausible but unmeasured. This needs a live view and telemetry (§14.2). No PTZ or focus command was issued.

---

## 8. Privacy, authorization and operational risk register

| # | Risk | Severity | Evidence | Canon conflict |
| --- | --- | --- | --- | --- |
| R1 | Synthetic perpetual consent in production. Any person on stage from 9 PM to 2 AM is face-tracked, broadcast, recorded to SSD and captioned. *Owner-accepted interim 2026-12-05: nightly live stage kept. Until M2 there is no private option from 9 PM to 2 AM.* | **P0** (owner-accepted interim) | `:3524-3540` | AGENTS.md §4; PRIVATE_REHEARSAL; Issue #8 "fail closed" |
| R2 | No private-rehearsal mode. "Privacy" standby gates the mic in software (acquisition continues); NVR/SD/cloud are untouched. | **P0** | `:1382-1405`, M6 review | PRIVATE_REHEARSAL §Broadcast boundary |
| R3 | The exterior parking-lot camera is broadcast (standby PIP and stage wall projection). It reveals arrivals and departures and films neighbor areas. *Owner keeps it on (2026-12-05); Issue #10 preserves parking-lot overlays. Residual: a private guest's arrival is a BOX2 transmission of their presence; neighbors' areas are in frame (decision 15).* | P1 (re-rated from P0) | `:3598-3613, :3817` | PRIVATE_REHEARSAL ("without publicly revealing … arriving/leaving") |
| R4 | `mute_mic_in_privacy` and `gate_mic_offstage` are hot-reloadable. A config edit sends room audio to Twitch at 0.12× during "privacy". | P1 | `:797-799, :873-878, :1393` | Fail-closed principle |
| R5 | No-numpy fallback references the undefined `mute_mic`, and is designed to pass raw mic audio regardless of gate. | P2 (latent) | `:1531` | Fail-closed |
| R6 | AMBIGUOUS tracking state auto-confirms the largest face (`reacquire_confirm_frames=1`). | P1 | `:3724-3727`, `:3281` | PR #9 review P1 (explicit host confirmation) |
| R7 | Auto-live every night including Tuesday and exception dates; device-local time. *Owner keeps the 9 PM–2 AM window (2026-12-05). M2 keeps today's every-night behavior as the default and makes weekdays, exceptions and the time zone explicit.* | P1 | `:180-205` | AGENTS.md §8 |
| R8 | ASR filter discards real speech ("thank you", "yeah", "bye", "okay", "um", anything with `www.`/`https://`) and strips "(Laughter)". Only filtered text is stored and it is pruned at 24 h. | P1 (creative provenance) | `box2_captions.py:63-110, :232` | P1 creative-capture requirement |
| R9 | Saved clips are retained indefinitely with no consent linkage. The ring records standby and exterior footage for 12 h. | P1 | §5 | AGENTS.md §6 retention |
| R10 | Spotify Free into Twitch with ad interception, a post-start "DMCA shield", and Apple/Spotify preview clips as broadcast music. *Owner has Spotify Premium (2026-12-05): ad interception becomes moot once playback moves to Premium. Broadcast rights remain: Twitch prohibits radio-style broadcasts of unowned, unlicensed recorded music, and Spotify licenses personal, non-commercial use (§15.1).* | P1 (legal / terms) | `box2_radio.py:2-7, :74-116`; `sync_yurrmom_previews.py` | Issue #10 (no platform ad replacement, no artificial royalties) |
| R11 | Service writes camera AI/ISP config at every start. | P2 | `:400-431` | "No firmware/config edits" (operational surprise) |
| R12 | Subnet-wide ping sweep on restart whenever the last-known NVR address fails. | P2 | `:312-325` | PR #9 review ("no auto-discovery/scanning") |
| R13 | NVR TLS verification disabled; cleartext FLV token on LAN. | P2 | `:328-333, :462` | AGENTS.md §6 |
| R14 | Private LAN address and NVR MAC in Git. | P3 | V12 | Issue #10 redaction |
| R15 | Rebuild is not reproducible; a single-device bus factor. | P1 (continuity) | V10 | AGENTS.md "document deployment" |
| R16 | CI skips privacy-critical tests; `tools/jetson`-only changes don't trigger CI. | P1 | V3, D6 | AGENTS.md "evidence for completion" |
| R17 | Unpinned OpenCV. OpenCV 5.x removes `CascadeClassifier`, which production face detection uses. | P2 | V6; `:3238-3243` | — |
| R18 | Clips come from the overlay composite. There is no clean performance master and recording rights are implicit. | P1 | §9.4 | Issue #10 (clean capture, explicit recording rights) |
| R19 | Historical owner transcripts exposed an NVR account credential (Issue #2). Whether it was rotated is unknown. | P1 | Issue #2 comments | AGENTS.md §6 |

**Operational note.** I did not stop, restart or reconfigure anything. If the owner wants interim risk reduction before implementation, the existing CLI provides `box2_stream.py privacy` (forces standby for all hours) or `box2_stream.py off` (stops the stream and ring). Both are owner decisions (§13). Neither stops NVR, SD or cloud recording. *2026-12-05: the owner chose to keep current behavior; nothing was changed.*

---

## 9. Independent Director Operation and Creative Capture (P1)

### 9.1 Can the owner operate BOX2 without an AI agent today?
**Partially.** A complete state CLI exists and its commands are simple. However:
- (a) It is invoked as `~/box2-stream/box2_stream.py <cmd>`. The `box2-stream` name in its messages assumes an alias that the installer does not create.
- (b) Several semantics are surprising: a bare `clip 60` means **60 minutes**; `auto` during show hours means **public stage**; `rehearse` is **public**.
- (c) There is no session concept, no transcript export, no private recording, and no rebuild path that works without an agent.

### 9.2 CLI inventory (dispatcher `box2_stream.py:4278-4366`)
`on | test | off`, `auto | done`, `privacy | standby | brb`, `stage`, `rehearse [minutes]`, `showtime`, `marathon`, `vod | vod-mode`, `music …`, `sync-catalog`, `dj …`, `joke(s) [add|remove]`, `theme <name>`, `captions [on|off|transcribe <mp4>]`, `integrity | signal | cinematography`, `mark-set`, `clip [duration|--last-set] [label]`, `clips`, `status`, `run`. Rehearsal-specific tools outside the service: `run_stage_shadow_recording.py` (local-only live capture; unreviewed; **NOT RUN**) and `reframe_rehearsal_clip.py` (offline reframing of a recorded clip).

### 9.3 Owner command reference

Verified in an isolated sandbox copy: CLI parsing, `state.json` transitions, clip MP4/SRT export from a synthetic ring. Live effect on the running service is **BLOCKED**: the service reads `state.json` about once a second, per code. Replace `B2=~/box2-stream/box2_stream.py`.

| Goal | Command | What it does today (verified in sandbox) | Caveat |
| --- | --- | --- | --- |
| System status | `python3 $B2 status` | Prints `status.json` (`state`, `fps`, `bitrate`, `restarts`, `last_error`, view, audio) | `live` = encoder running, **not** Twitch-confirmed. Output contains the NVR LAN address; redact before sharing. |
| Integrity / camera | `python3 $B2 integrity` | Shot, zoom, signal-integrity block | Drift and lag fields are mislabeled (§7.4) |
| Service logs | `journalctl --user -u box2-stream.service -n 200 --no-pager` | — | Redact the LAN address |
| Start a rehearsal (**public**) | `python3 $B2 rehearse 30` | `view=rehearse` for 30 min → resolves to `stage` (camera on stage, Stage Director, mic live when framed, **streamed and ring-recorded**) | Not private |
| Mark set start | `python3 $B2 mark-set` | Sets `manual_set_start_epoch` | Consumed by the next `clip` |
| Save a performance | `python3 $B2 clip --last-set my_label` or `python3 $B2 clip 10m my_label` | Lossless MP4 from the ring plus `.srt` from the caption log → `/mnt/ssd/box2-clips/saved/` | **Bare numbers are minutes.** Use `90s`/`10m`. The ring holds about 12 h. The source is the broadcast composite. |
| List recordings | `python3 $B2 clips` | Ring segment count and history minutes, recent auto-sets, last 15 saved clips | — |
| Retrieve a transcript | `ls /mnt/ssd/box2-clips/saved/*.srt` (copy off-device by your normal method) | SRT beside each saved clip | No per-session transcript export. `captions.jsonl` is pruned at 24 h and filtered (§8 R8). |
| Transcribe a file | `python3 $B2 captions transcribe /path/clip.mp4` | Offline faster-whisper → `.srt` | Needs the model at `/mnt/ssd/models/box2-asr`. The error path is verified. |
| End rehearsal / resume schedule | `python3 $B2 done` (alias `auto`) | `view=auto` → `stage` 21:00–02:00, otherwise `privacy` | During show hours this returns to **public stage** |
| Restore standby now | `python3 $B2 privacy` | `view=privacy` (wall sign, parking-lot PIP, music) until `auto` | Still streams and ring-records. Exterior camera on. |
| Stop broadcasting | `python3 $B2 off` | `desired=off`. The service loop idles and the ring stops. | NVR, SD and cloud recording unaffected |
| Resume broadcasting | `python3 $B2 on` | `desired=on` | — |
| Captions overlay | `python3 $B2 captions on` / `off` | Toggles the overlay and logging | `captions` status defaults to `"ready"` when the service hasn't reported an engine state |

### 9.4 Is genuinely private, local rehearsal recording supported? **No. FAIL.**

| Requirement | Today |
| --- | --- |
| Record locally **without** broadcasting the room | Not possible in the service. The ring exists only while streaming (`on` or `test`). `test` still sends media to Twitch ingest with `?bandwidthtest=true`, so it is off-premises egress. |
| Separate **public stage activation** from **private recording authorization** | Conflated. Stage activation = broadcast + record + caption + track. Recording has no authorization concept of its own. |
| Stop acquisition (not just mute) for private sessions | Not implemented. The software gate stays at 0 while capture continues. |
| NVR, SD and cloud capture state | Outside Jetson control. No acknowledgment gate exists in the service. |
| Clean performance capture separate from overlays | Not implemented. The ring is the overlay composite. |

### 9.5 Director Console feasibility: **Feasible after the privacy kernel (M2) and command layer (M5)**
A locally hosted, authenticated, mobile-friendly console is a good fit:
- Plain HTML, CSS and vanilla JS served on the LAN by the Jetson.
- A small backend that calls the **same deterministic command layer** as the CLI (no second control path).
- Hardened password login (hash, session rotation, idle timeout, CSRF, rate limit). No public exposure or third-party auth.
- A SQLite session ledger with FTS5 transcript search.
- Authenticated range-request downloads of media.
- This matches AGENTS.md §1: an optional adapter, no SPA framework, no external services.

Prerequisites, without which a console would only add a remote control for unsafe behavior:
- (1) Separate authorities for broadcast, room capture, local recording, ASR and the exterior camera.
- (2) A real session model with provenance.
- (3) An audit log of operator commands.
- (4) Reproducible deployment.

Risks: Jetson CPU headroom with the console running next to the encoder (measure it); LAN exposure (bind to the LAN interface and consider a firewall allowlist); credential storage outside the webroot.

### 9.6 Creative workflow: riff → transcription → review → Big Joke
Target, from the owner requirement: a spontaneous stage riff is automatically transcribed, reviewed by the owner, and developed into jokes in **Big Joke**. The system must preserve original speech, timestamps and session provenance, and must **never** auto-rewrite or generate jokes.

| Need | Current state | Gap |
| --- | --- | --- |
| Capture riff audio privately or publicly by explicit choice | Public only (stage view) | Private local recording mode (M2/M5) |
| Automatic transcription | Live faster-whisper while a performer is framed in stage view | Must also run in authorized private sessions. Needs real latency metrics. |
| Preserve **original** speech | Filtered text only; hallucination list drops real speech; 24 h prune | Store raw ASR output immutably (text, word timestamps if available, model name, version and params), with filtered text as a separate derived layer |
| Timestamps and provenance | Epoch start/end per utterance; clip times derived from file mtime | Session UUID, monotonic plus UTC and America/New_York times, media SHA-256, model version, operator, authority state at capture |
| Review | None (SRT files only) | Console transcript review with search, playback-at-timestamp, and owner annotations as a separate layer |
| Export to Big Joke | None | Deterministic export (JSON, plus TXT/SRT) with provenance. Big Joke import contract to be agreed. No rewriting. |
| Rights | Owner-only riffs vs guest material are not distinguished | Owner-only private sessions need an explicit "owner material" authority. Guests need booking consent. |

---

## 10. Existing capabilities worth preserving

- **`stage_director/` pure-Python core:** state machine, booking-snapshot types, capture lifecycle (`NO_INPUT/ARMED_PUBLIC/LIVE_PUBLIC/BLANK_PUBLIC_OUTPUT/STOPPED`), gated tracking with ambiguity handling, rate-limited framing, OBS translator, cinematography vocabulary, audio-authority provenance. 125 tests pass. This is the right foundation; production just does not use its authorization path.
- **Real device evidence:** Jetson inventory, synthetic encode/decode benchmarks and M7 tegrastats traces, honestly corrected through the owner's reviews.
- **The working broadcast chain:** NVR ingest, compositing, x264/AAC, Twitch, with stall detection and restart. The owner reports and the restart counters show long-run operation.
- **Programming layer** (preserve per Issue #10): ticker and jokes with hot reload, Showtime countdown, seasonal themes, ChessHeat with labeled HISTORICAL/LIVE SIM provenance, stage beds and warm-up tracks (generated, rights-clean), house ads directory, auto-duck mixer with an anti-pumping limiter, marathon/VOD cadence.
- **SSD ring + `clip`/`mark-set`/`--last-set` + SRT export:** verified end-to-end in the sandbox (V25).
- **`jetson/obs-readonly-probe`:** a GET-only, redacting OBS inventory tool (11/11). Useful for the Mac reference path and for evidence collection.
- **PHP/SQLite booking MVP (PR #1/#5):** booking collisions, DST, cancellations, signed links, CSRF/auth, private-capture semantics and Top 5 ledger, with 257 (PR #1) and 341 (PR #5) scripted checks plus browser checks passing locally. It is the natural source of a minimal authenticated booking snapshot for the Jetson.

---

## 11. Technical debt, regressions and architectural conflicts

1. **Regression of reviewed safety policy in the production path:** synthetic consent (R1), auto-reacquisition (R6), Twitch egress beyond the M6 gate (D2).
2. **Monolith:** `box2_stream.py` is 4,372 lines with 9 classes and many threads. State flows through JSON files (`state.json`, `ticker.json` hot reload, `status.json`). There is no message bus, no operator audit log, and implicit coupling between view, audio, captions and recording.
3. **Hardcoded paths and identity:** `/home/<user>/...` (`:90, :280, :3199`), MAC defaults, the channel map, and `/usr/share/opencv4` in harnesses.
4. **Mislabeled telemetry:** drift and ASR lag (§7.4), and "uninterrupted: True" reported with no PID (V6).
5. **Tests vs production:** the tests cover the library; production builds its own policy. CI skips dependency-bound tests. Some tests rewrite tracked fixtures.
6. **Install and dependency drift:** no lockfile or requirements; apt and pip mixed; undeclared faster-whisper, python-chess, Stockfish, PipeWire, go-librespot and browser profiles.
7. **Output pipeline limits:** 10–15 fps source upsampled to 30 fps; CPU compositing in OpenCV/NumPy; software x264. Adding effects, chat bubbles and multi-view will need measured headroom or a GStreamer/GPU compositing path.
8. **Data retention:** inconsistent (12 h ring, 24 h captions, unbounded clips and telemetry). No deletion workflow tied to consent.
9. **Conflicts with canon:** Tuesday/exception schedule, the private rehearsal model, exterior camera exposure, music rights, and the "no Reddit / no automated posting" family. No violations were found there, and no social APIs exist.

---

## 12. Architectural readiness for the Broadcast Director vision (Issue #10)

| Capability | Readiness | Why |
| --- | --- | --- |
| Source registry (multi-room cameras and audio) | **Low** | Channel map hardcoded; one stage camera plus one exterior overlay; no per-zone consent |
| Mode controller with priority and safe fallback | **Low–Medium** | `view` (`auto/stage/privacy/rehearse`) and `desired` (`on/off/test`) exist but are not composable. No priority model or emergency mode. Schedule is not timezone-aware. |
| Authorization and consent policy | **Medium (library) / Low (production)** | Good types and tests in `stage_director`; bypassed in production |
| Scene compositor (clean vs interactive) | **Low** | Single composite; no clean master |
| Graphics and effects engine (`!nuts`, chat bubbles, collision avoidance) | **Low** | Overlays are bespoke classes; no effect registry or layout reservation for face and captions. CPU budget unmeasured. |
| Twitch chat command gateway (subs/mods, rate limits, audit, emergency disable) | **None** | No chat, EventSub or Helix integration. Greenfield, and it must verify roles from trusted platform events. |
| Chat music vote (owner request 2026-12-05) | **Low–Medium** | Playback control already exists: the go-librespot Spotify Connect speaker exposes a loopback REST API, and `box2_radio.py` wraps `/player/next` and `/player/add_to_queue` (its docstring anticipates a "Chat DJ"). Missing: the chat gateway, vote engine, on-screen tally and a cleared catalog. |
| Ad and programming scheduler (rights, windows, caps, disclosure) | **Low** | Ads directory and interval timer only; no rights metadata, caps or disclosure |
| Comedian promotion with verified show metadata | **None** | Needs the booking snapshot and verified ticket metadata; no invented dates |
| Audio mixer with authority and ducking | **Medium** | Solid mixer and authority checks; needs separated speech/music stems and clean capture |
| Performance lifecycle and recording | **Low–Medium** | Ring and clip work; no session, provenance or consent linkage |
| Destination observability | **Low** | Encoder health only (§7.1) |

**Assessment:** the codebase is **not ready** for multi-room or audience-interactive features. It **can become ready** incrementally by extracting adapters around the existing working pieces, without a rewrite. The order matters: privacy and authorization first, then observability and reproducibility, then new surface area.

---

## 13. Proposed implementation milestones (cumulative, prioritized)

**Order after the owner's 2026-12-05 directions:** M0 → M1 → M2 → **M5** → M3 → M4 → M6 → **MV** → M7 → M8 → M9 → M10 → M11.

- The owner authorized M0 → M1 → M2. All three are implemented on `claude/practical-gates-mq8k03` and **not deployed**: M0 `a278e68`, M1 `53b69a7`, M2 `5786283`. Evidence: `docs/audit/M1_EVIDENCE_2026-12-05.md`, `docs/audit/M2_EVIDENCE_2026-12-05.md`.
- M5 moves up. The owner's direction: "Do not prioritize MV ahead of independent Director operation and durable creative capture." The owner must be able to enter rehearsal mode, record a set, retrieve a complete transcript and restore standby without a development agent.
- **M5 is implemented, and not deployed** (authorized 2026-12-05, decision 8 in §15.1). Commits: M5a `9b1d44a`, M5b `ff68b76`, M5c `bcc8c23`, M5d `4c29c60`, `6ad5e91` and the evidence commit.
  - Evidence: `docs/audit/M5_EVIDENCE_2026-12-05.md`.
  - Owner reference: `docs/runbooks/OWNER_COMMANDS.md`. A test executes it.
  - Deployment: `docs/runbooks/DEPLOYMENT_M5.md`. M1, M2 and M5 go to production together.
  - The Director Console (M6's core) was built with M5, by the owner's direction to develop the console and the capture workflow together.
- MV becomes the first slice of a shared audience command gateway. It is designed now (`docs/design/MUSIC_CATALOG_AND_AUDIENCE_GATEWAY.md`) and built after M5, because chat commands should run through the same command layer and audit as the owner's commands. MV does not need M3, M4 or M6, so it can move ahead of them once M5 is done.
- Every milestone still needs separate owner authorization before it is deployed (`docs/runbooks/DEPLOYMENT_M5.md`, which supersedes stages 0–1 of `DEPLOYMENT_M1_M2.md`).

Each milestone keeps all prior behavior that the owner chooses to keep. It must pass its acceptance tests in CI with dependencies installed (0 skipped) and in a sandbox before any device step, and it needs explicit owner authorization for any production change.

**M0 — Evidence capture and preservation (owner-run, read-only; §14).** *Implemented in `a278e68` (tools in `tools/m0/`); the owner runs it.* Bundle the Antigravity workspace and Jetson trees, compare the hash manifest, capture logs and telemetry, inventory recordings, confirm credential rotation. *Exit:* drift report; every BLOCKED item in §6 either resolved or still explicitly blocked.

**M1 — Repository truth and reproducibility.** *Implemented in `53b69a7`; one CI failure fixed in `5786283`. Not deployed.*
- Reconcile deployed bytes into a branch.
- Package the service (one install tree, no hardcoded `/home/<user>`), with pinned dependencies (OpenCV 4.x, faster-whisper, python-chess) and install scripts for optional components.
- CI installs dependencies, removes the path filter gap, and fails on skips. Tests stop writing tracked fixtures.
- Redact identifiers going forward.

*Acceptance:* a fresh container install plus a dry-run service start, with the DR guide verified step by step.

**M2 — Privacy and authorization kernel (P0).** *Implemented in `5786283`. Not deployed. Owner guide: `docs/runbooks/OPERATING_MODES.md`.*
- Replace synthetic consent with explicit operator modes and **separate authorities**: `broadcast_output`, `room_capture`, `local_recording`, `asr`, `exterior_camera`. Each defaults to fail-closed.
- Model the nightly 21:00–02:00 live stage as the owner's standing, logged authorization (owner decision 2026-12-05), not as a fabricated performer booking with invented consent flags. Booked performers' consents (M7) layer on top, and a private booking always overrides to private.
- `PRIVATE` stops acquisition of room audio and video, not just gating.
- Add a human-acknowledged NVR/SD/cloud gate, logged with a timestamp. It is an acknowledgment, not claimed control.
- Keep the exterior camera on by default (owner decision 2026-12-05), as its own authority so that a mode or a private booking can switch it independently.
- Schedule in America/New_York, DST-safe. The default keeps today's every-night 21:00–02:00 window (owner decision 2026-12-05); Tuesday and date exceptions become configurable rather than changed silently.
- AMBIGUOUS requires operator selection.
- Config can no longer hot-enable privacy-weakening options without an audit entry.

*Acceptance:* counted mock source and sink show **0 reads/writes** in private; revocation mid-set; restart, fault and reboot never resume room capture; Tuesday/DST/exception tests; ambiguous reacquisition denied.

**MV — Chat music vote (owner request 2026-12-05).** The first slice of the shared audience command gateway (M9). Design: `docs/design/MUSIC_CATALOG_AND_AUDIENCE_GATEWAY.md`. Built after M5.
- **When it applies:** only while music is the active programming (standby, breaks, after-hours). During a performer's set, votes pause and nothing changes the audio (Issue #10: protect active sets; chat never overrides consent).
- **Skip:** `!skip` passes when skip votes exceed half of the *active chatters*, with at least 2 votes, inside a 60-second window. Active chatters are unique, non-bot accounts that sent a message in the last 10 minutes. At most one skip per song, with a cooldown. These are initial defaults. Each is configurable per operating mode, per command, for subscribers and for moderators (owner direction 2026-12-05).
- **Choose the next song:** during each song the overlay shows 3 candidates from the allowlisted catalog. Chat votes `!1`, `!2` or `!3`, and the most votes plays next. A tie goes to the earliest leader; no votes means the normal rotation continues. An optional `!request <title>` matches only the allowlisted catalog.
- **Fairness and control:** one vote per account per round. Roles come from Twitch-supplied badges, never from message text. Moderators can veto or force-skip. The owner has a kill switch (config plus CLI). Rate limits and an audit log of each round, with configurable retention.
- **Honest display:** the on-screen tally shows the real count against the real threshold (e.g. "Skip 3/5"), never invented numbers (AGENTS.md).
- **Provider-independent catalog and playback (owner direction 2026-12-05):** votes choose catalog entries, never provider tracks directly. Each entry carries its rights basis and is eligible only while the owner has cleared it for broadcast. Authorized YurrMom.com music and local audio files come first and need no outside service. Spotify is an optional adapter, never required. A Premium subscription is not treated as a broadcast right (§15.1). No second Spotify account: the owner listens through the stream, the chat commands or YouTube.
- **Needs:** a Twitch bot account and token (decision 8), and the owner's per-track broadcast clearance in the catalog (decision 13).

*Acceptance:* simulated chat with no Twitch connection covers majority math, quorum, one vote per account, de-duplication, role claims in message text ignored, votes ignored during a set, moderator veto, kill switch, and an on-screen tally that matches the ledger. A mock player receives exactly one `next` or `queue` call per decided round. Entries not cleared for broadcast are never offered or played. Then a dry run against a local mock player. Production enablement needs separate owner authorization.

**M3 — Delivery observability and recording continuity (fix #1).**
- Independent ring recorder and publisher.
- Per-destination health (`encoder`, `ingest`, `public_live_confirmed` if the owner authorizes an API credential, `ring`), with DNS and reconnect policy.
- Retention budgets for ring, telemetry and logs.

*Acceptance:* fault injection against a local RTMP sink (DNS failure, RST, blackhole, rejection). The ring continues through outages and status reflects the truth.

**M4 — Cinematography and signal integrity (fixes #2, #3, #4, sign focus).**
- Lens-normalized motion and post-move settle; lens-position confirmation.
- Per-zoom presence model for torso continuity.
- Scene- and preset-aware quality baselines with a dark-scene state.
- PTS-based A/V sync and true ASR decode timing.
- Privacy-preset focus verification.

*Acceptance:* the whip-saw simulation and new torso and dark-scene simulations become regression tests; replay of authorized archived media (owner-supplied) shows bounded shot changes.

**M5 — Independent Director Operation and durable creative capture (P1; next after M2 by owner direction 2026-12-05).**
- Deterministic command layer and an installed `box2` CLI with verbs: `status`, `standby`, `rehearse --public|--private`, `record start|stop`, `save`, `sessions`, `transcripts list|show|export`, `restore-standby`, `stop`.
- Session ledger (SQLite) with provenance. Immutable raw ASR plus derived filtered text. Configurable retention.
- Clean performance master recorded separately from the broadcast composite when authorized.
- Big Joke export (JSON/TXT/SRT) with no rewriting.
- An owner runbook and a drill performed **without an AI agent**.

*Acceptance:* the owner completes start → riff → save → transcript export → restore standby from the runbook alone.

*Status (2026-12-05): implemented, not deployed.*

- **Delivered differently.**
  - The verbs are `box2-stream` commands. The shell alias is optional; no separate `box2` binary was built.
  - `stop` is `off`.
  - `transcripts list|show|export` became `sessions`, `transcript` and `export`.
  - The "clean performance master" is the stage camera's own NVR stream, copied without re-encoding. Its
    audio is the camera's audio channel, not the USB stage mic.
- **Acceptance status.** The command sequence is executed by `test_owner_commands_doc`. The drill on the
  Jetson waits for the deployment authorization (BLOCKED in the evidence).

**M6 — Local Director Console.** An authenticated, LAN-only, mobile-first UI over the M5 command layer: session history, FTS search, playback at a transcript timestamp, downloads, and an audit log. *Status: built with M5 (`tools/jetson/box2_console.py`), except an audit-log page; the audit log stays available with `box2-stream audit`. Further console features only on request.*

*Acceptance:* AGENTS.md security list (CSRF, auth, rate limit, session hardening, output encoding, no public media paths); a manual 360 px mobile check.

**M7 — Booking integration (requires separate authorization to merge/deploy PR #1/#5).** A minimal authenticated, versioned snapshot endpoint and a Jetson client. Consent flags drive M2 authorities. Stale or expired snapshots fail closed.

**M8 — Broadcast Director foundations.**
- Discovered source registry (no channel-number assumptions) with per-zone consent.
- Mode controller with priority (emergency/privacy > private > performer set > interactive > programming > standby).
- Scene compositor split between clean and interactive.
- Effect registry and ad/programming scheduler with rights metadata and caps.
- Measured Jetson headroom, or a compositing offload plan.

**M9 — Audience interaction.**
- Twitch chat/EventSub gateway with **roles verified from trusted platform events** (generalizing the MV slice).
- Allowlisted scene, preset and licensed-music commands; rate limits, cooldowns, queues, votes and dedupe; moderation, opt-out, expiry, safe text; audit; emergency disable.
- Chat bubbles placed to avoid the face, captions and critical graphics.
- `!nuts` implemented through the effect registry with intensity, duration, cooldown and no flashing hazards.
- Active-set protection, and performer-approved interactive sets only.

*Acceptance:* the Issue #10 list (role revocation, private room denial, chat injection and spam, effect/caption collision, emergency override).

**M10 — Advertising and comedian promotion.** An authorized media library with rights, validity windows, placement, priority, frequency caps and fallback. Disclosure of paid vs house promotion. Post-set promos only with permission and verified booking/ticket metadata. No platform-ad replacement and no artificial royalties.

**M11 — Multi-room expansion.** Green room, waiting room, booth and exterior zones, each with independent capture, recording, visibility, audio and consent. Private zones are never public by default.

---

## 14. Owner actions to unblock BLOCKED checks (read-only)

### 14.1 Preserve before anyone changes anything
- **Antigravity workspace on the Mac** (path in `tools/jetson/generate_comparison_graphic.py`): `cd ~/.gemini/antigravity/scratch/box2 && git status --porcelain && git stash list && git log --oneline -5 && git diff --stat`. Then run `git bundle create ~/box2-antigravity-$(date +%F).bundle --all`. Copy (do not move) untracked files, including stills and MP4s, to a private backup. **Keep them private:** they may contain real footage and `config.json` secrets.
- **Jetson:** back up `~/box2-stream/`, `~/stage-director/`, `~/.config/systemd/user/box2-stream.service`, `~/.config/go-librespot/`, `/mnt/ssd/box2-clips/saved/`, `~/stage_shadow_rehearsal.mp4` and `~/reframed_director_rehearsal.mp4` to a private disk. Do not stop the service to do it.

### 14.2 Read-only evidence to share (redact LAN addresses, keys and faces)
- Drift: `(cd ~/box2-stream && sha256sum *.py *.json.example jokes.json 2>/dev/null)` and `(cd ~/stage-director && find stage_director -name '*.py' -exec sha256sum {} +)`. Compare with `docs/audit/phase0-evidence/10_deployable_sha256_41a3122.txt`.
- Service: `systemctl --user status box2-stream.service --no-pager` and `python3 ~/box2-stream/box2_stream.py status`.
- Logs since the interruption: `journalctl --user -u box2-stream.service --since 2026-11-27 --no-pager | grep -E 'problem:|ffmpeg:|P2 shot|FAIL-CLOSED|state:' | tail -300`.
- Storage: `df -h /mnt/ssd; du -sh /mnt/ssd/box2-clips/*; wc -l /mnt/ssd/box2-clips/*.jsonl`.
- Telemetry: `tail -n 50 /mnt/ssd/box2-clips/integrity.jsonl` and `timeout 60 tegrastats --interval 1000`.
- Independent viewer: from a phone off the venue Wi-Fi, confirm that Twitch `cantonrefinery` is live, which view is shown, whether audio is audible, and the latency (clap test). Repeat during a deliberate Wi-Fi/DNS blip if you're comfortable doing so.
- Optional, to let me finish the BLOCKED items directly: attach the Jetson to a session through Remote Control, read-only. I would not restart, move or reconfigure anything.

---

## 15. Decisions requiring owner authorization

1. *(Answered 2026-12-05, §15.1.)* **Interim production posture (urgent).** Keep the current nightly auto-live stage with synthetic consent (owner-only use, written acknowledgment that no guests may perform)? Or force `privacy` standby or `off` until M2 ships? I have changed nothing.
2. *(Answered 2026-12-05, §15.1.)* **Exterior parking-lot camera** on the public stream: keep, disable by default, or allow only in specific modes?
3. *(Partly answered 2026-12-05, §15.1; the source question continues as decision 13.)* **Music and terms:** Spotify Free into Twitch, ad interception, the "DMCA shield", and Apple/Spotify preview clips as broadcast music. Continue, replace with owned local masters only, or suspend?
4. **Retention policy:** ring hours, saved clips, raw and filtered transcripts, telemetry, and owner-only riff archives.
5. **Recording authority for owner-only private rehearsals** (the creative workflow) vs guest sessions.
6. **Camera config writes at service start** (`aiTrack`, ISP): allow, or move them to a one-time manual step?
7. **NVR discovery:** replace the subnet sweep with a pinned address or DHCP reservation?
8. **Twitch API credential** (owner-provisioned) for `public_live_confirmed` delivery observability: authorize or not. Chat voting (MV) also needs an owner-created Twitch bot account with chat-read scope (plus send-message, if the bot should announce votes).
9. **Identifier cleanup:** remove the LAN address and MAC going forward only, or also rewrite history on the feature branch? A history rewrite needs explicit approval.
10. **Branch strategy:** split PR #9 into (a) the `stage_director` library and (b) a production service PR? Path to review, merge and deploy PR #1/#5 as the booking source of truth?
11. **Credential hygiene:** confirm rotation of the NVR account exposed in earlier transcripts (Issue #2), and of any stream key ever pasted in chats.
12. *(Answered 2026-12-05, §15.1.)* **Implementation authorization:**
    - M0 → M1 → M2 were authorized and implemented.
    - M5 was authorized and implemented (§15.1, decision 8).
    - Production deployment of M1, M2 and M5 needs a separate authorization, after the owner runs the staged evidence command and the evidence has been reviewed (`docs/runbooks/DEPLOYMENT_M5.md`).
    - Open: that deployment authorization, and which milestone follows M5. §13 allows MV or M3.
13. *(Partly answered 2026-12-05, §15.1: provider-independent catalog, authorized YurrMom.com music and local files first, Spotify optional; open: which tracks the owner clears for broadcast, and whether the Apple/Spotify preview clips stay.)* **Music source for the chat vote:** (a) a local cleared catalog only (recommended); (b) Spotify Premium limited to an owner-confirmed cleared allowlist, accepting the Spotify-terms risk; or (c) Spotify Premium unrestricted (not recommended: Twitch lists channel suspension for radio-style broadcasts). The Apple/Spotify preview-clip catalog and the "DMCA shield" follow the same choice.
14. *(Partly answered 2026-12-05, §15.1: the defaults stand as initial values and stay configurable by operating mode, command, subscriber privilege and moderator authority; open: the starting values.)* **Vote rules:** confirm or change the MV defaults: who counts as "people in chat" (active chatters in the last 10 minutes, or everyone connected, which lurkers make hard to reach), the quorum, the window, the cooldown, and whether subscribers or moderators get anything beyond the moderator veto.
15. **Private guests and the parking-lot feed:** while a private booking's arrival window is active, keep the feed, swap in house programming, or delay it? The canon promises that BOX2 transmissions will not reveal a private guest's presence. Not needed until private guests are booked.

### 15.1 Owner decisions recorded 2026-12-05

| # | Decision | Production change | Consequences recorded |
| --- | --- | --- | --- |
| 1 | **Keep the nightly 9 PM–2 AM live stage running.** | None (the current behavior continues) | Until M2, anyone on stage from 9 PM to 2 AM goes live, is face-tracked, is recorded to the SSD ring and is captioned. No private option exists in that window, so a performer who wants privacy cannot use it yet. Tuesday also goes live under the current code. M2 keeps the window as an explicit owner authorization (§13). |
| 2 | **Keep the parking-lot camera on.** The owner's rationale: the lot is the psychological entry point. Performers arrive through it, and the audience sees a performer arrive. | None | Consistent with Issue #10 ("preserve … parking-lot overlays"). R3 re-rated from P0 to P1. Residual: a private guest's arrival would be shown, and neighbors' areas are in frame (decision 15). |
| 3 | **Spotify Premium is available. Chat should choose what plays by voting, and skip a song when a majority of chat votes for it.** | None yet | Premium ends the ad-interception problem, because there are no ads to replace. It does not grant broadcast rights. Twitch's Music Guidelines prohibit radio-style broadcasts of recorded music without a live visual performance unless you own the rights and have Twitch's prior written authorization, and they list channel suspension as a penalty. Spotify's terms grant personal, non-commercial use. A chat-voted jukebox during standby is the radio-style case, so the track list decides the risk, not the subscription. Issue #10 already calls for "licensed music selection". Planned as milestone MV (§13); open questions are decisions 13 and 14. |

| 4 | **Proceed with M0 → M1 → M2 under the existing preservation and deployment safeguards.** Preserve the continuous broadcast and the owner-authorized nightly programming. | None. Implemented on the branch only; production deployment needs a separate authorization. | Implemented as `a278e68`, `53b69a7`, `5786283` (§13). M2 keeps the every-night 9 PM–2 AM live stage as the owner's standing authorization and keeps the parking-lot camera on in every mode. |
| 5 | **Music voting uses a provider-independent catalog and playback interface.** Authorized YurrMom.com music and local audio come first. Spotify is not a required dependency, and subscription access is not assumed to give rebroadcast rights. No second Spotify account: the owner listens through the stream, the chat commands or YouTube. | None | Design: `docs/design/MUSIC_CATALOG_AND_AUDIENCE_GATEWAY.md`. Replaces the earlier suggestion of a separate Spotify account for the stream. |
| 6 | **Vote rules are reasonable initial defaults**, configurable by operating mode, command, subscriber privilege and moderator authority. Build toward a shared audience command gateway for music, camera selection, animated graphics, visible chat messages, advertising, performer show information and ticket promotions. | None | Same design document; MV is its first slice. |
| 7 | **Do not prioritize MV ahead of independent Director operation and durable creative capture.** The owner must be able to enter rehearsal mode, record a set, retrieve a complete transcript and restore standby without a development agent. | None | M5 moved to directly after M2; MV after M5 (§13). |
| 8 | **M5 authorized on the development branch.** Four modes: standby, private room, private rehearsal (local capture while standby programming stays on air), public performance. Private rehearsal must not weaken the M2 kernel or imply broadcast permission. Develop the Director Console and the capture workflow together. Keep Big Joke optional, with a portable export first. Prepare one owner-executable M0 evidence and staged preflight command. Keep the production deployment gate. | None. Implemented on the branch only. | `docs/audit/M5_EVIDENCE_2026-12-05.md`. The staged command: `tools/deploy/owner_stage_and_collect.py`. Music: catalog and gateway design kept, no media deleted, vote thresholds configurable, Twitch bot enrollment deferred. |

Sources consulted for decision 3: [Twitch Music Guidelines](https://legal.twitch.com/legal/music/), [Twitch reporting process for participating music rights holders](https://legal.twitch.com/legal/dmca-guidelines/music-reporting-process), [Spotify Terms of Use](https://www.spotify.com/legal/end-user-agreement/). Check the current versions before relying on penalty details.

---

## 16. Evidence index (`docs/audit/phase0-evidence/`)

| File | Contents |
| --- | --- |
| `00_ref_manifest.txt` | All remote refs and SHAs; bundle checksum |
| `01_stage_director_unittest_full.txt` | 125/125 with dependencies installed |
| `02_ci_skip_gap.txt` | Local run without OpenCV, and the CI log summary (18 skipped) |
| `03_simulators_and_fixtures.txt` | Simulator, framing simulator, OBS fixture outputs |
| `04_milestone7_x86_reproduction.txt` | M7 harness run (sandbox outputs) and audit event log |
| `05_php_mvp_and_probe.txt` | PR #1, PR #5 and OBS probe results |
| `06_installer_reproducibility.txt` | Rebuild failure chain |
| `07_optical_whipsaw_simulation.txt` | Simulation source and sweep output |
| `08_owner_cli_sandbox.txt` | 20 CLI commands with state transitions; saved-clip SRT |
| `09_public_probe.txt` | Website and Twitch reachability from this environment |
| `10_deployable_sha256_41a3122.txt` | Hash manifest for drift comparison |

**Reproduction notes:** worktrees from the listed SHAs; `python3 -m venv --system-site-packages` with `opencv-python-headless<5`; `HOME=<sandbox> timeout <n> unshare -n …`; PHP 8.3.6 CLI; bundled Playwright Chromium (`channel` removed via a shim). The M7 harness needs `/usr/share/opencv4/haarcascades/haarcascade_frontalface_default.xml`; I placed OpenCV's upstream file there in the container only.
