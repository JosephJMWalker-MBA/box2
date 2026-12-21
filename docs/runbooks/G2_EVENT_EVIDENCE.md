# G2 event qualification • 21 December 2026 • G3 held

Review [6449490997](https://github.com/JosephJMWalker-MBA/box2/pull/35#pullrequestreview-6449490997)
applies to frozen c8df1c5f. This branch changes no deployed service, candidate patch,
permission, schedule, expiry rule, existing test or acceptance threshold.

## Owner change record, separate from these runs

Joseph corrected group write on the owner-held ticker file (0664 → 0644).
The read-only pre-change check matched 35 files and reported five Black Friday
joke matches, old messages/theme and the inset setting still visible. The owner
authorized the YurrMom Radio / ChessHeat / comedy at 9 PM Eastern refresh,
retirement of stale promotions and hiding the exterior inset in standby.
Owner reports successful configuration verification but stale visible ticker.
Record as configuration/output mismatch, public acceptance open. No final
per-field receipt or independent visual confirmation of inset removal here.
Do not infer camera shutdown, DJ mode changes, service restart or viewer
acceptance. No configuration was queried or changed for this investigation.

## Replay in a full disposable clone with the #35 CI dependencies

```sh
python -m unittest tools.integration.tests.test_event_ids
python -m tools.integration.clock.coverage_probe visual
python -m tools.integration.clock.coverage_probe audio
python -m tools.integration.clock.expiry_probe
```

Run separately. The visual job deliberately goes red on incomplete coverage.
The audio job separates historical experimental controls from the guarded
candidate. Unmodified main-suite failures remain failures. No retries to green.

* Visual reuses the two 122 s #35 cases (seed 5 and loaded seed 81). Log
  generated synthetic tone IDs, decoded audio onsets, rendered whites, white
  packets at the video pipe, decoder luma crossings at 128 and the unchanged
  probe detections, in that order. Diffs are adjacent symmetric differences.
  IDs start at zero. Map PTS to the nearest nominal 2 + 1.937i s, refusing
  collisions or residuals ≥ one third period. No fitting, stretching flashes,
  trimming tail marks or changing thresholds. Missing triples give previous
  and next camera sample relative to nominal onset in ms and preceding
  injected render cost. A boundary is reported separately. A repeated image
  cannot represent an event never sampled. Admission requires every set
  identical and nonempty, existing sync PASS and the #35 margin.
* [Archived failure](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50891185071/job/157087570116).
  Both #33 experimental branches changed repeat math only. They omit even
  the first 25 ms phase separation. At 18834.04 and 19834.38 ms the respective
  empty takes preceded pushes by 0.72 and 1.06 ms. Producer lateness 1.32 and
  2.24 ms, audio write 0.14 and 0.02 ms. Each untrimmed decode contained six
  silent 10 ms windows, two at origin and four in the additional gap starting
  at 18.83 or 19.83 s. The original host schedule has no reproducible RNG seed.
  Retain [prior repeat](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50879249731)
  and [prior ticks](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50879577604).
  New 28 s runs inject identical 12 ms delays at chunks 376 and 396.
  Earlier starvation can leave a chunk buffered and move the observed miss.
  Whole decode includes AAC priming. The separate post count uses the bench's
  8 s wall warm-up mapped to media plus one second. No new gap is excused.
* Expiry maps stored UTC until_epoch or view_until to monotonic time at
  grant creation. All END values are signed ms from that deadline, except
  gap duration, input phase and stall parameters (seconds for parameters).
  PRIVATE-END tracks the independent service decision, publication, queue
  notification and standby aim. Public inputs were already forbidden during
  private rehearsal. RECORDER-END separately uses the real synthetic FFmpeg
  recorder and the controller's default 500 ms poll. Stop return bounds
  process closure, not the last stored sample. PUBLIC-END uses a fake public
  stage and no standing schedule in this fixture, then standby. Room camera
  remains permitted for the sign. Time actual fake sink completions tagged
  with the entering mode, writes with a microphone buffer before mixing
  (synthetic silence), queue invalidation and fake process termination.
  These are software boundaries, not physical shutter, acoustic, compositor
  buffer, CDN or viewer measurements. ASR disabled in M2. A positive tail is
  unresolved exposure potential even if the 750 ms frame and 1 s mic checks
  pass. No change to independent physical or recording gates.
