# Issue #11 evidence: adaptive broadcast layouts and ChessHeat programming (L1–L6)

**Scope.** This covers the owner-authorized layouts and ChessHeat programming work in Issue #11 (owner comment
7454007548). It also closes the "ticker editor" console gap from comment 7453979739.

**Where it is.** Branch `claude/practical-gates-mq8k03`:

| Commit | Stage | What |
|---|---|---|
| `b70a031` | L1, L2 | compositions and the composer; the ChessHeat feed reader with its real-data guard; the real and synthetic fixtures |
| `df03274` | L3 | tests for rotation, the mode-aware ticker and the program guide |
| `a65fe9e` | L4, L5 | gateway, CLI, Director Console and website controls; stream integration; the config template |
| (this commit) | L6 | the owner runbook and its executable test; previews; this evidence; console picker fix |

Each stage is a separate commit on top of the accepted offline work. Reverting the L commits restores the
previous behaviour. With `layouts.enabled` false, which is the default, the stream already behaves exactly as
before (L5 `test_layouts_off_leave_the_stream_unchanged`, `test_layouts_off_start_the_legacy_card_as_before`).

**What was not done.**

- Nothing was merged, deployed, installed or restarted.
- Nothing was changed on the Jetson, the NVR, the cameras, box2.yurrmom.com or Twitch.
- No camera was moved, no preset was recalled or saved, and no light, chime or alarm was switched.
- No ChessHeat, Stockfish, website or Twitch connection was opened.
- Physical stage and audio acceptance (`COMMISSIONING_CHECKLIST.md`) is untouched. It remains the next owner
  priority, and layouts commissioning comes after it.

**Where the checks ran.** A cloud sandbox (Python 3.13, PHP 8.3, 4 x86 cores, Chromium through Playwright) and
GitHub Actions (Python 3.12).

**What the checks used.**

- Two **real ChessHeat records**, byte-for-byte from ChessHeat commit `4082782`:
  - `real_attribution_startpos.json` (SHA-256 `c1678d77…c6f5`);
  - `real_paired_e2e4.json` (SHA-256 `f0dd7979…d822`).
- **Synthetic** recurrence values and studies, marked `box2_synthetic` and watermarked on screen.
- Labelled synthetic stand-ins for the room. No camera pixel was read.
- The M2 rig for the real stream service, with fake cameras.

Provenance is in `tools/jetson/tests/fixtures/chessheat/PROVENANCE.md`.

**Dispositions.**

- **PASS**: the check ran and passed.
- **NOT RUN**: the check is read-only but needs access this session does not have.
- **BLOCKED**: the check needs an action that requires the owner's separate authorization.

## Previews for review

- `docs/audit/issue11-layouts-previews.jpg` is the contact sheet: every segment in standby and in private /
  private rehearsal, the unchanged live picture, and between sets.
- `docs/audit/issue11-layouts-chessheat_live-private.jpg` is ChessHeat Live as a private rehearsal would show
  it. It is identical to private.
- `docs/audit/issue11-layouts-chess_chill-standby.jpg` is Chess & Chill in standby.

The previews are 1280×720, rendered by the stream's own renderer with
`box2-stream layout previews --dir DIR`. The ChessHeat Live heat and its caption come from the real attribution
record. The position study is **synthetic** and says so on the board.

## What was asked, and where it is

| Owner requirement (7454007548) | Implementation | Owner entry point | Tests |
|---|---|---|---|
| Compositions: stage-first, chess-first, split-screen, house sign, between-set promotions | `box2_layouts.geometry` / `Composer`: `stage_first` (identity), `chess_first`, `split_screen`, `house_sign`, `between_sets` | `layout preview`, `layout previews` | L1 `test_l1_layouts` (geometry, legibility, panel overflow, cost) |
| The chessboard as primary content during downtime | `chess_first` gives the board 80% of the picture height (578 px at 720p, 867 px at 1080p), or 95% of the area below the ticker. The sign becomes an inset or is dropped. | rotation | L1, L5 `test_house_composition_replaces_the_canvas…` |
| CLI and local Director Console preview and selection | `box2-stream layout ...` / `guide ...`; console **House programming** card | `ADAPTIVE_LAYOUTS.md` sections 4–6, 8 | L4 CLI and console tests, L6 runbook test |
| Editable, mode-aware ticker and program guide | The segment leads the house ticker. The guide holds the next live show from the schedule, what is coming up, and owner lines. Ticker lines can be scoped to one segment. Live and between tickers are unchanged. | `guide add`, `message add --segment` | L3 ticker/guide tests, L4 `test_ticker_lines_scoped_to_a_segment_run_only_there`, L5 `test_segment_lines_follow_the_segment_on_air` |
| Optional exterior inset and ChessHeat overlay | Per-segment `exterior` (`off`, `base` or `inset`), drawn only with a frame the stream passes while the exterior-camera authority holds. The PIP is not drawn twice. | `config.json` `layouts.segments` | L1 inset geometry, L5 `test_the_exterior_pip_goes_on_the_base_only_when_the_composition_asks` |
| Shared gateway for future website/moderator controls | `layout.manage` capability: local owner sources only, never a remote or Twitch default. The website Director queue has hold, next, release and guide. | `gateway grant website:host layout.manage` | L4 `test_layout_manage_is_never_a_remote_default`, `test_an_owner_grant_lets_the_website_arrange_house_programming`; `web/director/tests/director.php` layout checks |
| Rotate approved house programming during downtime: dwell, transitions, manual hold | `Sequencer` is deterministic, with a 30–3600 s dwell. It skips unavailable segments, advances at once when one becomes unavailable, and supports hold, skip and a fallback. Crossfade or cut. | `layout hold/release/next/rotation` | L3 sequencer tests; L4 command tests |
| Never interrupt an active set or reading | Rotation applies to HOUSE plans only. Between-sets needs the public stage, nobody framed and no live program. | — | L5 `test_a_live_set_keeps_the_stage_first_plan`, `test_a_public_stage_keeps_the_room_picture_with_layouts_on` |
| Never expose private rehearsal activity, identity, room pixels or audio | The mode is not an input. Private and private rehearsal compose over the same synthetic canvas. A mode change is a cut, never a fade carrying room pixels. Failure returns the safe canvas. | — | L3 mode-independence; L5 `test_house_modes_get_the_same_plan_and_segment`, `test_private_and_private_rehearsal_frames_are_identical`, `test_private_with_layouts_never_shows_the_room…`; L1 transition-class tests |
| Composition independent of capture/visibility authority | `layout.json` holds no capture or visibility state. Layout commands never change the mode, authorities or `state.json`. | — | L3 `layout.json` tests; L4 `test_hold_release_next_and_rotation_change_only_layout_json`; L6 runbook leaves `state.json` byte-identical |
| Actual ChessHeat feed and verified metadata; nothing fabricated | `box2_chessfeed` reads only ChessHeat viewer records. The only computation is the viewer's own `calculateMetric`. Side to move comes from the FEN. Metadata needs `source` plus `verified_by`. Studies need `validated_by` plus `source`. Stale records are never called live. Invalid records are shown nowhere. | `layout status` | L2 `test_l2_chessfeed` (31 tests: aggregates equal ChessHeat's own, turn claims, stale/expired/invalid, metadata, studies) |
| Synthetic fixtures clearly labelled | `box2_synthetic` gives an on-board watermark plus "SYNTHETIC" in previews, CLI and console. | — | L1/L2 watermark tests; L4 `test_preview_and_status_use_the_real_folder_and_label_synthetic_data` |
| Initial segments: ChessHeat Live; Chess & Chill with approved original music; puzzle/position study where validated content exists | `chessheat_live`, `chess_chill` (music policy `beds`: only BOX 2's own instrumental stage beds), `position_study` (only validated studies) | rotation | L2/L3; L5 `test_chess_and_chill_asks_for_beds_only_in_house_and_never_over_a_program` |
| Later: pattern explanations, narration, chat challenges | **Not implemented**, as asked. They wait for #10 and #12. | — | — |
| Preserve captions, promotions, profiles, legibility, privacy fallback, ducking, bounded resources, local operation without the feed | Live and between plans are unchanged. Profiles are untouched (a live program's sound policy wins). Text sizes scale with output height and are checked at 720p. Every failure falls back. The beds go through the normal envelope. Drawing is cached. An empty feed folder means the chess segments are skipped. | — | L1 cost and legibility; L5 failure tests; full suite (O-series profile tests unchanged) |
| Deterministic tests, screenshot fixtures, exact owner controls | L1–L6 tests; the previews above; `docs/runbooks/ADAPTIVE_LAYOUTS.md` (executed by L6) | — | see Validation |
| Keep the new work separately recoverable | separate commits; off by default; pure model split so the console and gateway stay light | — | L4 `test_the_console_gateway_and_link_never_load_the_video_stack` |
| Console gap (7453979739): ticker editor | **House programming → Ticker lines**: add with phase, segment and hours; list; remove | console | L4 `test_hold_rotation_guide_and_ticker_lines_from_the_console` |

## Validation claims

| ID | Claim | Command or method | Evidence | Disposition |
|---|---|---|---|---|
| LE1 | Full Python suite, no skips | `python3 tools/ci/run_tests.py` | `Ran 655 tests in 302.936s`, `OK`; `ran=655 failures=0 errors=0 skipped=0 disallowed_skips=0`. This was the tree before the L6 docs and test. LE9 has the final run. | **PASS** |
| LE2 | Modules touched by the last edits | `python3 -m unittest` on L1–L6, owner-commands doc, O5 doc, O3, V4, O2, M1 install, V3 link, M5 console | `Ran 218 tests in 109.038s`, `OK` | **PASS** |
| LE3 | Compile, shell and PHP lint | `python3 -m compileall -q tools/jetson`; `bash -n` on every tracked `.sh`; `php -l` on every `web/**.php` | no errors | **PASS** |
| LE4 | Regression found and fixed during integration | First full run after L4/L5 wiring: 3 failures (O2 ×2, V4 ×1). Older stream test doubles had no layout runtime, so the plan fell back to neutral. Fixed with a module-level guard (`_layout_runtime`) so a stream without layouts behaves exactly as before. | rerun `OK` | **PASS** |
| LE5 | The console, gateway and website link do not load numpy, PIL or OpenCV | L4 `test_the_console_gateway_and_link_never_load_the_video_stack` (subprocess import check). Found during this work: the gateway's first import of the layouts module pulled in the video stack. Fixed by splitting `box2_layout_model`. | `OK` | **PASS** |
| LE6 | The runbook runs as written | `python3 -m unittest tools.jetson.tests.test_l6_layouts_doc` (installed sandbox) | `OK`. At least 16 commands ran and 2 were refused as documented. Previews and contact sheet were written, and the hold, rotation and guide were left clean. `state.json` is unchanged, and no guide or ticker text is in the audit. | **PASS** |
| LE7 | The console card at phone size | Playwright (Node), 390×844: log in, add a guide line, add a segment ticker line, hold Chess & Chill for 30 min, open the previews | No horizontal scroll (`scrollWidth 390`). 0 unlabelled controls. Four previews rendered (1280 px natural, 320 px shown). The hold was saved as `console:owner`. Found: the segment picker reset after a hold; fixed so it preselects the held segment, with a test. | **PASS** |
| LE8 | Composition cost (sandbox x86, 4 cores, not the Orin) | `LayoutRuntime.compose` 60 frames after the first | Steady state per frame, median / p95: 720p ChessHeat Live 2.6 / 3.6 ms, Chess & Chill 1.8 / 3.1 ms, house sign 0.4 / 0.5 ms; 1080p 3.9 / 4.2 ms, 3.6 / 4.1 ms, 0.9 / 1.0 ms. The first frame after a segment or record change, including drawing, takes 7–32 ms. A console preview render (child process) takes 0.35 s with 98 MB peak RSS. | **PASS** (sandbox only; see LP2) |
| LE9 | Full suite on the final tree (this commit) | `python3 tools/ci/run_tests.py` | `Ran 671 tests in 317.479s`, `OK`; `ran=671 failures=0 errors=0 skipped=0 disallowed_skips=0` | **PASS** |
| LE10 | CI on the pushed heads | GitHub Actions "BOX2 Python tests" | `b70a031` success (run 47692531874); `df03274` success (run 47692637386); `a65fe9e` success (run 47695367705). This commit: see the Issue #11 report. | **PASS** (this commit: see report) |

### Physical and production (owner-run, after the commissioning checklist)

| ID | Check | Why not run here | Disposition |
|---|---|---|---|
| LP0 | Previews on the Jetson's own OpenCV and fonts, from a checkout into a scratch `BOX2_HOME` | read-only for production, but needs the Jetson | **NOT RUN** |
| LP1 | Install the revision with layouts still off; the stream looks as before | installation and restart need authorization | **BLOCKED** |
| LP2 | Orin cost with layouts on: frame time, CPU, memory, and any late frame at segment changes | needs LP1, `layouts.enabled` and a restart | **BLOCKED** |
| LP3 | Legibility on Twitch at phone and desktop sizes | needs a live stream with layouts on | **BLOCKED** |
| LP4 | Chess & Chill bed level and ducking in the room and on the stream | configuration, restart, audio check | **BLOCKED** |
| LP5 | A ChessHeat record written on the Jetson (Stockfish present, atomic `mv` into the folder) | needs ChessHeat and Stockfish on the device | **NOT RUN** |
| LP6 | Website controls with a `layout.manage` grant | needs the website link, which ships off, and a grant | **BLOCKED** |
| LP7 | A private rehearsal during ChessHeat Live shows no change on Twitch | needs LP1 and LP2, and a private rehearsal | **BLOCKED** |

## Limitations

- **The first frame of a new segment is drawn in the render thread.** The board and panel are cached, but they
  are drawn again when the segment or the record changes: 7–32 ms here. On the Orin this may make one late
  frame every few minutes. LP2 measures it. Moving the drawing to a worker thread was not done, because the
  problem has not been measured.
- **Segment lines lag one plan tick.** A ticker line scoped to a segment follows the segment chosen on the
  previous plan update (0.5 s).
- **Turning layouts on needs a restart.** The stream reads `config.json` at start. Hold, rotation and guide
  changes apply without one.
- **Studies are structurally checked.** Without `python-chess` (it is not installed in CI or the template),
  a study is checked for a well-formed FEN, the side to move and the presence of `validated_by` and `source`.
  Its move is not replayed. With `python-chess` installed, the move is also checked for legality.
- **There are no real studies yet.** Position study shows only the synthetic, labelled fixture in previews. In
  production it is skipped until you add validated studies.
- **Long guide lines are cut** to 80 characters by the gateway, and the reply shows what was kept.
- **The exterior inset is configuration only.** No segment uses `inset` by default.
- **Console gaps not done in this pass** (7453979739): sign/health status, remote gateway pause, and
  "preserve recent broadcast" on the console. The CLI equivalents (`standby status`, `gateway off`,
  `preserve`) exist.

## Rollback

- Layouts are off by default: leave `layouts.enabled` false, or set it back and restart.
- `~/box2-stream/layout.json` (hold, rotation, guide) can be deleted. Segment-scoped ticker lines can be
  removed with `box2-stream message remove ID`, and they expire on their own.
- Code: revert `a65fe9e`, `df03274` and `b70a031`, in that order, together with this commit. Nothing outside
  `tools/jetson`, `web/director` and `docs` changed.

## Owner next steps (in order; nothing here is authorized yet)

1. Finish the physical stage and audio commissioning (`COMMISSIONING_CHECKLIST.md`). It stays first.
2. Review the previews above and say which compositions, badges and dwell times to keep.
3. LP0: on the Jetson, from a checkout, render the previews into a scratch home. This is read-only for
   production:
   `BOX2_HOME=/tmp/l-check python3 tools/jetson/box2_stream.py layout previews --dir /tmp/l-check/out`
4. When you authorize it: LP1 (install with layouts off), then LP2–LP4 with `layouts.enabled` true in a quiet
   window, then LP7.
5. LP5: decide where ChessHeat runs and write records into `~/box2-stream/chessheat` as in the runbook,
   section 3.
6. Optional: LP6, `box2-stream gateway grant website:host layout.manage` once the website link is
   commissioned.
