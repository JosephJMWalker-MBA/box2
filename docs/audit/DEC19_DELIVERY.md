# December 19, 2026 • Box2 production reconciliation

All times Eastern. No production changes. Issues #24, #14, #10.

## What was actually running

- The owner's Mac collected four read-only service samples over 15.12 s, ending about 23:19:40. All 35 installed files including the unit matched the c74ccbb manifest. The Control Center checkout reported 1fea955. Both services were active with zero systemd restarts since their current starts. Desired on, marathon cadence, synchronized clock.
- 21:00:00 local mode and authority changes, local show check and Director arming. The owner observed Twitch offline. Arming recurred at 21:02:02 and verification at 21:02:03 after the owner's recovery. The incident log slice returned no usable transport messages. Absence of a counter is not zero errors.
- Independent signed-out playback at about 23:19 showed a moving clock and ticker, 1280×720, 30 output fps, H.264/AAC, 2480–2650 kbps download, 5.67–7.02 s player latency. Skipped frames 8, 9, 9 on that client. Playback was muted. This does not establish mic quality, incoming camera cadence or transport loss.
- [Current replay](https://www.twitch.tv/videos/2963630646) advanced through 00:48:08–12. The close shot was soft relative to overlay text. Out-of-season Black Friday copy was visible. [Prior archive](https://www.twitch.tv/videos/2961253863) was listed as 47:51:05. These same-title videos do not establish two scheduled profiles or finalization.
- Idle stage sample, not a performance load test. 448 encoded frames in 15.12 s, roughly 53% whole-system CPU busy, stream about 3.02 CPU cores, CPU 50.4–50.8 °C, about 4 GiB available, GPU sensor 0 in samples. Ethernet about 2.88 Mbps sent and 1.25 Mbps received with no new interface drops or errors. This is neither an upload capacity test nor a full-set thermal profile.
- The mic gate was closed with music playing. One cumulative mic authorization interruption remained unchanged. The 100–150 ms “A/V drift” field estimates queue depth above two chunks. It cannot measure encoded A/V sync. The reported live engine was faster-whisper base.en. Code uses two CPU threads, int8, English, beam 1, VAD, pre-mix high-pass audio downsampled to 16 kHz. The old “ASR lag” measures age since an update, not recognition delay.

## Findings and hypotheses

The local flag is assigned after constructing the encoder. Both writing raw frames and FFmpeg progress refresh the watchdog. Show verification checks local mode and frames. None proves destination delivery. Twitch [limits broadcasts to 48 hours](https://help.twitch.tv/articles/en_US/Knowledge/broadcasting-guidelines). The prior archive and 59 h local output are consistent with that limit. No transport trace identifies the exact break. Avoid diagnosing a failed tee output from a frame count.

Production and Antigravity 41a3122 share the basic x264 veryfast, zero-latency, 4-thread, 30 fps output with 60-frame GOP and AAC 128k/48 kHz stereo. Default render rates are 10 or 15 fps, depending on ingest. A 720p rendition alone cannot identify the camera feed. A cold start with room video prohibited skips the main-stream probe. Check native geometry, camera crop, lens readback and frame freshness before increasing output rate. A digital crop cannot recreate missing pixels.

The earlier Mac checkout has eight uncommitted files. A private binary diff preserves them. It has a TCP preflight, a tee error heuristic, torso persistence, decode timing and related tests. These were absent from the committed baseline. The generic “one slave left” pattern can mistake ring failure for publication failure. A TCP connect cannot verify Twitch playback. The active show-start fix tightens mic identity and ASR authority. Its caption decoder has no model change from 41a3122. No evidence yet attributes all three quality symptoms to a particular author.

## Reusable work and gates

- Reviewed 19 open issues and 5 open PRs. Main is a specification baseline. Booking and Top 5 branches, the OBS probe and temporary Friday Mac production are separate from the Jetson runtime. No Mac publisher should compete with it.
- Show-start c74ccbb is the verified rollback point. Prior P1 5e74895 failed CP7 with a repeat lock. P1R 5feca6f is an offline revision with audio-master pacing. Do not apply the old failing hotfix or combine P1R qualification with a delivery or renderer change. Retain #10 thresholds and encoded sync checks.
- Studio dbf9087 includes Phase III evidence. CP0–CP3 were recorded. CP4 and physical renderer/display acceptance remain separate. R1 and R2 are reproducible integration candidates, not installed. Prefer tools/programming and its runtime over the earlier Friday prototype, the shared Control Center over a new web app, and the existing display protocol over a second native client.
- Keep H1–H4 open. Use guarded restore, no legacy rollback script, no full media analysis or bulk NVR transfers during the show. Recording and clipping grants, independent device isolation and original retention rules remain unchanged. No private material in this issue, repository or test fixtures.
