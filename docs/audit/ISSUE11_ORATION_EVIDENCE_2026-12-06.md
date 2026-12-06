# Issue #11 evidence: Oration and Programming Profiles (O1–O5)

**Scope.** This covers the owner-authorized "Oration and Programming Profiles" work in Issue #11 (owner
comments 7449466473 and 7449483546).

**Where it is.** Branch `claude/practical-gates-mq8k03`:

| Commit | Stage | What |
|---|---|---|
| `64df27b` | O1 | profiles catalog and the metadata model |
| `2c20f3b` | O3a | gateway commands, control layer and CLI |
| `25b5e52` | O3b | Director Console card and website controls |
| `72ed38a` | O2 | a live program in the stream service |
| `c603070` | O4 | reading practice, alignment and exports |
| `8705263` | O5 | previews, fixtures, runbook and this evidence |

**Status (2026-12-06).** The owner accepted `87052632a08c0b17bc0a5b72d8001b5e6d0c71fd` as the **offline**
checkpoint for this work (CI run 47612476167, success). That acceptance covers the offline implementation and
the offline checks below. It is not physical acceptance: every physical and production check (OP0–OP6) is
still `NOT RUN` or `BLOCKED`. New feature development is frozen until commissioning is done. The combined
owner procedure for the `a87ac5c` candidate and this one is `docs/runbooks/COMMISSIONING_CHECKLIST.md`.

**What was not done.**

- Nothing was merged, deployed, installed or restarted.
- Nothing was changed on the Jetson, the NVR, the cameras, box2.yurrmom.com, its database or Twitch.
- No preset was recalled, saved or changed, and no light, chime or alarm was switched.
- The staged `a87ac5c` physical commissioning (`ISSUE11_PHYSICAL_VALIDATION.md`, stages A–C) is untouched.
  This work adds a separate Stage O that starts only after it.
- No public capture is authorized or implied by any of this.

**Where the checks ran.** A cloud sandbox (Python 3.13.18, PHP 8.3.6, SQLite 3.45.1) and GitHub Actions
(Python 3.12).

**What the checks used.** Fake Jetson homes, synthetic sessions and transcripts, the M2 test rig for the stream
service, and invented metadata (`tools/jetson/tests/fixtures/program_previews.json`).

**Dispositions.** As in `ISSUE11_EVIDENCE_2026-12-06.md`:

- **NOT RUN** where a check is read-only but needs access this session does not have;
- **BLOCKED** where it needs an action that requires the owner's separate authorization.

## What was asked, and where it is

| Owner deliverable | Implementation | Owner entry point | Tests |
|---|---|---|---|
| Profiles: standup, Scripture, literary, book club, speech practice, public address, news; piano and product review on the roadmap (#12) | `box2_profiles.BUILTIN_PROFILES`. Piano and product review are listed but refuse selection, with the reason. | `profile list`, `profile fields ID` | O1 catalog tests, O5 `test_every_selectable_spoken_profile_has_a_fixture` |
| Extensible through configuration, not code | `config.json` `programming.profiles`: `extends` plus what differs, or a change to a built-in. Problems are reported, never fatal. | runbook section 9, `preflight` | O1 `test_config_overrides_a_built_in_and_adds_a_profile_without_code`, O5 `test_a_profile_added_in_configuration_previews_with_its_own_look` |
| Capture, visibility and consent orthogonal to the profile | A profile changes presentation only. Begin private needs `capture.private`; begin public needs `view.public` and a confirmation from remote sources; `--record` needs `capture.public`. The kernel is unchanged. | `profile begin private\|public` | O3 `test_selecting_a_profile_never_grants_what_beginning_needs`, `test_remote_sources_need_profile_manage_and_never_get_it_by_default`, `test_already_public_stage_needs_only_profile_manage` |
| Intuitive flow: select, metadata, preview, begin | CLI `profile …`; console Program card with a preview picture; website Director page. All three go through the shared gateway. | `PROGRAMMING_PROFILES.md` sections 3–6 | O3 CLI and console tests, O5 runbook test |
| Distinct graphics and meaningful tickers | Per-profile badge, palette, lower third and ticker templates, filled only from typed fields. Owner messages can be scoped to one profile. | `profile preview --png`, `message add … --profile ID` | O1 presentation tests, O5 previews (six distinct stills, no invented words) |
| Live captions for spoken-word profiles | Shown where the kernel already authorizes captions. A profile restyles them or switches them off, never on. | — | O2 `test_a_program_can_restyle_or_switch_off_captions_never_switch_them_on` |
| Recording integration | Begin private is a private rehearsal carrying the program snapshot. Begin public with `--record` records it as a public session carrying the snapshot. | `profile begin …` | O3 `test_timed_public_rehearsal_and_recording_carry_the_program`, `test_private_practice_needs_no_public_details_and_ends_with_its_session` |
| Appropriate camera behaviour | Framing: dynamic (comedy), steady, or still (no live optical moves, one held shot). Camera roles stay inert until the owner maps a verified preset. Presets 17 and 18 are refused. | `camera_preset_roles` | O1 `test_camera_roles_are_owner_verified_and_never_the_standby_presets`, O2 framing and camera-role tests |
| Restrained music or silence; no comedy wrap-up signals | The mixer cap can only lower the music: silence → 0; restrained → instrumental beds at `program_restrained_music_gain`. No sponsor breaks. No cue light, chime or automatic set start. | — | O2 `test_music_policy_only_lowers`, `test_no_sponsor_breaks_when_a_program_says_so`, `test_no_cues_chimes_or_automatic_start_while_a_spoken_word_program_is_live` |
| Never fabricate bibliographic facts, headlines, citations or speaker identities | Only typed values are shown. An empty field is not shown, and a template line falls back to one with fewer fields. Nothing is fetched. The speaker field says "only with their agreement". | — | O1 `test_templates_show_only_what_was_typed`, O5 word-provenance check on every profile |
| News labels: reported, commentary, unverified | Each item carries a label. A reported item needs its source and date, and a future date is refused. | `profile news add` | O1 `test_news_items_are_sourced_dated_or_labelled`, O3 news tests, O5 news preview |
| Rights before public readings; no automatic reproduction of protected text | Readings need `rights` set to a verified value before going public; private practice needs nothing. A source text is never put on air and is exported only on request. | `profile set rights=…` | O1 and O3 rights tests, O4 export tests |
| Original ASR kept separate from the reading and reference alignment, with timestamps | The original observations are immutable (SQLite triggers). The source text is a private file with a SHA-256 record. The alignment is derived, timed from the spoken layer, and recomputed when either input changes. | `reading ID attach\|show\|aligned` | O4 `test_original_asr_is_never_changed_by_alignment`, `test_alignment_goes_stale_when_the_source_or_transcript_changes`, `test_a_tampered_source_text_is_refused` |
| Distinguish what was spoken, the source text and inferred metadata | The three layers are labelled in the CLI, the console card and the export manifest. Program metadata is labelled "entered by the operator; BOX2 verified none of them". | `reading ID show` | O4 CLI and console tests |
| Optional timed exports, search, highlights | `reading.aligned.srt` (with `--include-reference`), the original transcript SRT/VTT, and the existing `search` and `highlight`. | `export ID [--include-reference] [--include-private]` | O4 export tests |
| Private rehearsal feedback | Pace, pauses, filler words, coverage, places to check, and time against target. It gives positions and counts, never a judgement. | `reading ID feedback` | O4 feedback tests |
| Private transcripts stay local; no private metadata leaks | Private fields stay in `program.json` (mode 600) and the session record. The website cannot type them. The link status carries the public label only. The audit records commands, never values. Exports withhold private fields unless `--include-private` is given. | — | O1 `test_private_fields_never_reach_the_broadcast`; O3 `test_private_fields_never_reach_remote_sources_audit_or_public_status`, `test_private_notes_are_never_typed_through_the_website`, `test_the_website_status_carries_only_a_public_program_label`; O4 export tests; O5 previews |
| Transition and metadata-clearing tests | A public program ends when the room leaves the public stage, in the command layer and with a 10 s service backstop. The ended record keeps no metadata. A stale program after a restart is cleared. | — | O1 `test_begin_end_and_metadata_clearing`; O2 runtime tests; O3 `test_public_program_clears_when_the_room_leaves_the_stage`, `test_ended_programs_keep_no_metadata` |
| Previews and synthetic fixtures for each profile | `tests/fixtures/program_previews.json`, with the stills rendered by the stream's own overlay renderer | `profile preview --png` | O5 `test_o5_previews` (10 tests) |
| Backward-compatible defaults | Stand-up is the legacy default with the comedy presentation unchanged. House programming is identical with or without a program. A comedy session's export is unchanged. | — | O1 `test_standup_presentation_is_unchanged`; O2 `test_house_programming_is_identical_with_or_without_a_program`; O4 `test_comedy_session_without_program_or_source_has_no_reading_layer` |
| Website controls reuse the gateway | Signed command envelopes. `profile.manage` is a capability no source has by default. Private fields are refused from remote principals. | Director page | O3 console and link tests; `web/director/tests/director.php` profile queue tests (O3b) |
| Concise owner runbook | `docs/runbooks/PROGRAMMING_PROFILES.md` | — | O5 `test_o5_programs_doc` |
| Preserve bookings and the #12 roadmap | No booking file, route or migration changed. The only website changes are in the Director add-on (3 files: `app/director.php`, `app/views/director.php`, `tests/director.php`). Product review is held for #12. | — | `git diff --stat 64df27b^ HEAD -- web/` |

## Validation claims

### Offline (this session)

| ID | Claim | Command or method | Evidence | Disposition |
|---|---|---|---|---|
| OE1 | Full Python suite, no skips | `python3 tools/ci/run_tests.py` | `Ran 545 tests in 249.072s`, `OK`; `ran=545 failures=0 errors=0 skipped=0 disallowed_skips=0` | **PASS** |
| OE2 | Every module compiles, including on Python 3.11 (the Jetson needs 3.10 or later) | `python3 -m compileall -q tools`; `python3.11 -m py_compile` on every `tools/jetson/*.py` and test | no errors. One f-string that only Python 3.12 accepts was found and fixed before commit (O4). Python 3.10 itself is not available in the sandbox. | **PASS** |
| OE3 | PHP lint | `php -l` on every PHP file in `web/director` | 10 files, no errors | **PASS** |
| OE4 | O4 reading practice | `python3 -m unittest tests.test_o4_reading` | `Ran 25 tests`, `OK` | **PASS** |
| OE5 | O5 previews for every profile | `BOX2_PREVIEW_OUT=DIR python3 -m unittest tests.test_o5_previews` | `Ran 10 tests`, `OK`. 6 profile stills plus a config-defined profile; pairwise distinct; no word on screen that was not typed or fixed in the template; no private value in any plan. Contact sheet of the six stills: `docs/audit/issue11-oration-previews.jpg` | **PASS** |
| OE6 | The programming runbook runs as written | `python3 -m unittest tests.test_o5_programs_doc` | `Ran 1 test`, `OK`. At least 30 commands run in an installed sandbox and 2 are refused as documented. The page leaves no program live and no session running. Exports with and without the source text match the page. The audit holds none of the typed values. | **PASS** |
| OE7 | The owner command reference still runs as written | `tests/test_owner_commands_doc.py` | 4 tests OK | **PASS** (inside OE1) |
| OE8 | Sessions, CLI, console, install and O3 suites after O4 | `python3 -m unittest tests.test_o4_reading tests.test_m5_console tests.test_m5_sessions tests.test_m5_cli tests.test_owner_commands_doc tests.test_m1_install tests.test_o3_program_control` | `Ran 128 tests`, `OK` | **PASS** |
| OE9 | A live reading in the running stream service | O2 `ServiceTests.test_a_live_reading_in_the_running_service` (a real `DirectorStream` on the M2 rig) | passes. On the public stage: `scripture` presentation, music cap 0, no performer cues, still framing, and no private note in the service stats. When the room leaves the stage: the program ends, cues return, `program_end` is audited `by: stream service`, and no private note is in the audit | **PASS** (inside OE1) |
| OE11 | The console's Reading practice card and export options at phone size | Playwright, 390×844, a seeded session with a source text attached | the card shows the program details (the private note labelled), the spoken / source / aligned layers, the feedback, the timed lines and "not heard" lines, and the paste box. The export form shows three tick boxes, with only media ticked by default. | **PASS** |
| OE10 | CI on the pushed head `87052632a08c0b17bc0a5b72d8001b5e6d0c71fd` | GitHub Actions "BOX2 Python tests" | run 47612476167, conclusion `success`; independently confirmed by the owner | **PASS** |

### Physical and production (owner-run, `ISSUE11_PHYSICAL_VALIDATION.md` Stage O)

| ID | Check | Why not run here | Disposition |
|---|---|---|---|
| OP0 | O0 previews on the Jetson's own OpenCV, in a scratch folder | read-only for production, but needs the Jetson | **NOT RUN** |
| OP1 | O1 install the programming-profiles revision | installation and restart need authorization; waits for the `a87ac5c` Stage C sign-off | **BLOCKED** |
| OP2 | O2 private practice and reading feedback in the room | needs O1 | **BLOCKED** |
| OP3 | O3 a public reading on Twitch, then standby | needs O1 and a public test you authorize | **BLOCKED** |
| OP4 | O4 news bed level | configuration change and restart | **BLOCKED** |
| OP5 | O5 website controls | needs the website link (L1–L5) and a grant | **BLOCKED** |
| OP6 | O6 a camera role | needs A3, a verified preset, configuration, and a preset recall in a public test | **BLOCKED** |

## Limitations

- **Alignment is word matching.** It uses `difflib` on normalized words, after the recognizer.
  - A misheard word shows as "changed" or "skipped". The feedback says to treat these as places to check.
  - Digits and spoken numbers ("3" and "three") do not match.
  - It is computed after a session, not live.
- **Word times are estimated by default.** Transcription runs without word timestamps
  (`sessions.asr_word_timestamps` is false), so a word's time is spread within its passage, and the feedback
  says so. Turning word timestamps on is an owner choice: it makes transcription slower and is not measured
  on the Jetson.
- **Previews are not the camera picture.** They draw the overlays on a grey frame with the stream's
  renderer. Fonts and colours on the Jetson are checked by O0, and the broadcast itself by O3.
- **The restrained bed needs music.** It plays the instrumental stage beds already in the music library. With
  none, the program is silent.
- **Console paste limit.** A pasted source text is limited to 20,000 characters (the console's request limit).
  Longer texts go through `box2-stream reading ID attach FILE` (up to 200,000 characters).
- **The website needs the link.** Its profile controls depend on the website link, which ships off, and on an
  owner grant of `profile.manage`. They were tested against a local PHP server and the real gateway, not the
  live site.
- **Rights are the owner's statement.** BOX2 records what the owner chose; it checks nothing.
- **Piano and product review are not selectable.** Piano waits for instrument-audio modelling and product
  review waits for Issue #12, as the owner asked.
- **Camera roles are inert.** `camera_preset_roles` is empty by default, so every program uses the stage
  preset until the owner maps a preset verified with the read-only probe.

## Known issue found during commissioning planning (fixed later in `92cebbe`, outside both candidates)

- **K1. The console's on-air banner overstates standby.** `ConsoleApp.status_payload` in
  `tools/jetson/box2_console.py` shows "ON AIR: stage camera and microphone (PUBLIC)" whenever room video *or*
  room audio is on air. In standby the wall-sign room camera is on air with no room audio, so the console
  banner claims the microphone is live when it is not. The authority's own `on_air` text ("room camera (wall
  sign), house programming") and the stream itself are correct. The defect is already in the M5 console
  (`ab97b31`, the last commit before Issue #11, which is what production is expected to run; step 1.2 of the
  checklist confirms it), and in `a87ac5c` and `8705263`; it overstates rather than hides what is public. The
  owner approved the fix as separate offline work: `92cebbe` (Issue #11 D1), in neither staged candidate. Until a
  revision with it is installed, in standby trust Twitch, the console's **Room and schedule** card's mode, or the `on_air` line of
  `box2-stream mode`.

## Rollback

- `box2-stream profile end --then standby` or `box2-stream restore-standby` ends a program at once.
- Every program feature is inert until a profile is begun. Stand-up stays the nightly default.
- Reinstalling the previous revision (Stage C rollback) removes the feature. `program.json` and any
  `reading/` folders are left in place and ignored by the older version.
