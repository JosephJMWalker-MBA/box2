# P1 candidate: one audio-master clock (offline only)

**Status: candidate. Not deployed, not wired into the renderer, not installed.** Production is `ab97b31`; hotfix `5e74895` is unchanged. Nothing here runs on the Jetson.

The reproduced mixer-stall mechanism is **not the confirmed Jetson root cause.** It reproduces the Jetson's signature on an x86 bench, nothing more. See `docs/audit/P1_AND_OCCUPANCY_REMEDIATION_DESIGN_2026-12-12.md` §1 and §6.

## What it is

`av_clock.py` holds two pure pieces, with no threads, pipes or FFmpeg:

- **`AudioMasterClock`:** the frame clock of candidate R3.
  - **One reference:** the audio actually written to the encoder paces the video.
    - Video behind it repeats frames.
    - Video ahead of it waits.
  - **Limits:** repeats per pass are capped. The video's lead is capped, `max_lead_s`, 1 s by default.
  - **Wall-clock fallback:** if the audio reference stops advancing for `max_catchup_s`, the clock falls back to `5e74895`'s wall-clock schedule, step for step.
  - **Counters:** `audio_paced`, `wall_fallbacks` and `lead_capped`, alongside the hotfix's own.
- **`mixer_step`:** candidate R1's mixer decision.
  - **Stall of 1 s or less:** the mixer catches up instead of dropping time.
  - **Longer stall:** it resyncs, and the video follows the audio.

## How it would integrate (not done; needs approval)

Only `tools/jetson/box2_stream.py`, on top of `5e74895`:

1. **`FrameClock`:** replaced by `AudioMasterClock`. The render loop passes `samples_written / 48000` as `ref_s`.
2. **Mixer loop:** the fixed 0.25 s resync becomes `mixer_step`.
3. **Status:** per-phase timing counters added (render, `tobytes`, first write, repeat writes, sleep) and the FFmpeg version.
4. **Everything else unchanged.** Camera direction, captions, gating, authority and configuration stay as they are.

## Tests

```bash
python3 -m unittest discover -s tools/p1_candidate/tests -t .
```

The tests run on a virtual clock (a simulated mixer plus render loop). They check:

- steady pacing;
- slow renders;
- the hotfix offset after a 600 ms stall, against the candidate;
- a 1.5 s stall;
- a late audio start;
- the dead-audio fallback;
- the lead cap;
- the repeat bound;
- a counter reset;
- the mixer decision;
- **wall-path parity:** the wall path matches the hotfix algorithm over 5,000 random steps.

## Acceptance before any install

These do not change:

- **Offline bench** (`tools/m0/p1_av_bench.py`), against FFmpeg 6 and FFmpeg 7 or later, every scenario in the design record:
  - passes/s ≥ 9.5;
  - writes held 90 ms or longer ≤ 1 %;
  - A/V offset spread ≤ 100 ms after warm-up;
  - no reset except for a stall over 1 s.
- **Physical, the strict CP7 criteria:**
  - A/V offset drift ≤ 100 ms;
  - microphone discards ≤ 0.1 %;
  - repeated frames ≤ 5 %;
  - the per-minute new-picture rate.

  The CI audio tolerance does not transfer.
