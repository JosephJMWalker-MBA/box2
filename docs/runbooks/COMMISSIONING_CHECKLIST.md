# Owner commissioning checklist: Issue #11 (`a87ac5c`) and its Oration successor (`8705263`)

One checklist for putting both reviewed candidates into service. Each check runs once, on the candidate that
introduced it, and gets its own evidence row. There are two install gates, each with its own written
authorization and its own rollback checkpoint. The detailed procedure behind each step is in the runbook it
names; this page says what to do, in which order, and what can be skipped.

**Status (2026-12-06, updated with your terminal evidence).**

- **The candidates are frozen.** `a87ac5c` and `8705263` stay exactly as staged. Later commits on the branch
  are separate offline work that you approved in Issue #11. None of it is in either candidate. It reaches
  the Jetson only as a later candidate, with its own gate.
  - `92cebbe`: the K1 fix.
  - `4acddce` and `ac141cf`: the audio diagnostics.
  - The layout and ChessHeat work that follows.
- **Phase 1 progress (your evidence).**
  - 1.1–1.4 staging: `PASS`, from your terminal evidence. The complete archives are not yet independently
    reviewed, and two staged preflight `WARN` rows need a full-text review.
  - 1.5 M5 acceptance: **open**. A4 `FAIL`: the latest private rehearsals have complete transcripts with
    no recognized speech.
  - 1.6 camera probe: reports, private name copy and baseline generated (mode 600). You summarized their
    contents; confirm the result.
  - 1.7 previews, 1.8 website schema and the Stage B review: outstanding.
- **Gate 1 is BLOCKED** until M5 acceptance passes. The next step is `OWNER_STAGE_TEST.md`. Its Part 1 is
  read-only and can run now; Part 2 is your next owner-operated session.
- **Steps marked AUTHORIZATION** need your separate go-ahead at the time. One approval never covers another
  step. A file being created is not a `PASS`: each result needs its contents reviewed.

## The candidates and the rollback checkpoints

| | Revision | What it is | Offline acceptance | CI |
|---|---|---|---|---|
| **R0** | what the Jetson runs now (M1, M2, M5; the exact commit is confirmed in step 1.2) | the current production | — | — |
| **Candidate 1** | `a87ac5c73ca6757c309904a0c25922558669bcdb` | Issue #11 V0–V7 and the camera reconciliation | `docs/audit/ISSUE11_EVIDENCE_2026-12-06.md` | run 47589723730, success |
| **Candidate 2** | `87052632a08c0b17bc0a5b72d8001b5e6d0c71fd` | candidate 1 plus Oration and Programming Profiles (O1–O5) | `docs/audit/ISSUE11_ORATION_EVIDENCE_2026-12-06.md`; accepted by the owner 2026-12-06 | run 47612476167, success (independently confirmed) |

Candidate 2 contains every commit of candidate 1 (`git merge-base --is-ancestor` holds). This page is a later,
documentation-only commit. Both candidates stay exactly as listed above.

| Checkpoint | Reached when | Going back to it |
|---|---|---|
| **RB0** = R0 | before Gate 1 | the `ROLLBACK.sh` printed at Gate 1, as in `DEPLOYMENT_M5.md` "Roll back" |
| **RB1** = candidate 1 accepted | after Gate 1, its core checks and one good show night | the `ROLLBACK.sh` printed at Gate 2 |
| **RB2** = candidate 2 accepted | after Gate 2, its smoke test and one good show night | — |

Write down each `ROLLBACK.sh` path the moment the installer prints it. Before any change to `config.json`,
keep a private copy that keeps its owner-only permission:

```bash
cp -p ~/box2-stream/config.json ~/box2-stream/config.json.bak-$(date -u +%Y%m%dT%H%MZ)
```

**At any moment, these make everything safe**, and none needs the website or Twitch:

- the console's **End everything, standby** button;
- the same from Terminal:

```bash
box2-stream restore-standby
```
```bash
box2-stream gateway off
```

`gateway off` pauses every remote source. The console and the CLI keep working.

## How the testing is kept small

1. **One read-only sitting covers both candidates.** Both are staged at once. Candidate 2's staging skips the
   backup and the M0 evidence that candidate 1's run took minutes earlier. The camera probe and the website
   schema are taken once: neither changed between the candidates.
2. **Candidate 1 gets only what must be proven before it becomes a rollback point.** That is install,
   standby, the private-rehearsal privacy drill, the console, and one show night.
3. **Most candidate-1 features are tested once, on candidate 2.** These are the website link, the stage
   manager in a real set, the physical cues and Twitch chat. Candidate 2 contains all of candidate 1's code,
   and it changes the stage cues and presentation those checks exercise, so one run on the final code covers
   both. Each result is still recorded against the candidate that introduced the feature. If a feature fails
   on candidate 2, roll back to RB1, repeat that one check there, then decide which candidate is at fault.
4. **After Gate 2, a short smoke test replaces repeating Stage C.** It covers only what the Oration code
   touched: presentation, music mixing, stage cues, the console, the gateway, the website link, captions and
   exports. The authority kernel, capture, transcription, standby validation, the camera probe, Twitch chat
   and promotion are unchanged between the candidates.
5. **Windows are shared, evidence is not.** One authorized public test window carries both the stage-manager
   set (T) and the public reading (O3). One session on the copy of the website carries both the link checks
   (L) and the website program controls (O5). Each keeps its own result rows.
6. **The private-rehearsal drill is repeated on purpose** at each gate. It is the check that nothing from the
   room reaches Twitch, and it decides whether to roll back.

## Phase 1. One read-only sitting (no authorization; outside show hours)

Nothing here changes production. The staging tool refuses from 20:30 to 02:30 New York time. If you already
ran any of 1.1–1.5 for candidate 1, record the result and skip it.

| Step | What | How | Evidence |
|---|---|---|---|
| 1.1 | Clone candidate 1 and check the revision | `ISSUE11_PHYSICAL_VALIDATION.md` A1 (`~/box2-issue11-a87ac5c`) | the printed hash and subject |
| 1.2 | Stage candidate 1, with the backup and the M0 evidence | A1 staging command | `~/box2-evidence-issue11-a87ac5c*` and its `results.md`; every row `PASS` |
| 1.3 | Clone candidate 2 and check the revision | commands below | the printed hash and subject |
| 1.4 | Stage candidate 2, without a second backup or M0 | command below | `~/box2-evidence-issue11-8705263*`; every row `PASS` except `backup` and `m0-evidence` (`NOT RUN`, skipped at your request) |
| 1.5 | M5 acceptance of R0, if not already done | `DEPLOYMENT_M5.md` Part D drill, then A2 (report from the staged candidate 1) | `~/m5-acceptance-*.md` |
| 1.6 | Camera presets and capabilities, three runs | A3, from the staged candidate 1 | `~/camera-probe-*.md`, the private names copy, `~/camera-presets-baseline.json` |
| 1.7 | Program previews on the Jetson's own OpenCV | commands below | six PNG files in `~/box2-o0` |
| 1.8 | The live website's schema (on the web host) | W1 | `~/box2-schema-*.md` |

**1.3 and 1.4: candidate 2.**

```bash
git clone https://github.com/JosephJMWalker-MBA/box2.git ~/box2-issue11-8705263
```
```bash
cd ~/box2-issue11-8705263 && git checkout --detach 87052632a08c0b17bc0a5b72d8001b5e6d0c71fd && git log -1 --format='%H %s'
```

Expected: `87052632a08c0b17bc0a5b72d8001b5e6d0c71fd Issue #11 O5: profile previews from synthetic fixtures, owner runbook, Stage O acceptance plan, evidence`.

```bash
python3 ~/box2-issue11-8705263/tools/deploy/owner_stage_and_collect.py --skip-backup --skip-m0 --staging ~/box2-staging-issue11-8705263 --out ~/box2-evidence-issue11-8705263
```

Expected:

- every row `PASS`, except `backup` and `m0-evidence`, which read `NOT RUN` (skipped at your request);
- the staged preflight (`preflight.json` in the evidence) includes `profiles`: "7 available …; default
  standup; camera roles: none";
- the `dry-run` row draws the private, private-rehearsal, standby and stage views with candidate 2's code
  on a synthetic picture.

**1.7: previews.** This uses a scratch home, so neither production nor either staging folder is written:

```bash
mkdir -p ~/box2-o0
```
```bash
BOX2_HOME=~/box2-o0 /usr/bin/python3 ~/box2-staging-issue11-8705263/box2-stream/box2_stream.py profile select scripture
```
```bash
BOX2_HOME=~/box2-o0 /usr/bin/python3 ~/box2-staging-issue11-8705263/box2-stream/box2_stream.py profile set book=John chapter=3 verses=16-21 translation=KJV
```
```bash
BOX2_HOME=~/box2-o0 /usr/bin/python3 ~/box2-staging-issue11-8705263/box2-stream/box2_stream.py profile preview --png ~/box2-o0/scripture.png
```

Repeat for `literary`, `book_club`, `speech_practice`, `public_address` and `news`. The fields are in
`PROGRAMMING_PROFILES.md`. Each picture must be readable and look different from the others. Remove
`~/box2-o0` afterwards.

**Remaining read-only checks** (no authorization; outside show hours):

1. **The two preflight `WARN` rows**, in full:

   ```bash
   python3 -c "import glob, json; [print(f, r['check'], '|', r['detail']) for f in sorted(glob.glob('$HOME/box2-evidence-issue11-*/shareable/preflight.json')) for r in json.load(open(f)) if r['status'] == 'WARN']"
   ```

   Each `privacy-setting` WARN is a setting that weakens privacy. Keep it only on purpose.
2. **The audio diagnosis**: `OWNER_STAGE_TEST.md` Part 1, steps 1.1–1.4.
3. **1.7 previews** and **1.8 website schema**, as above.
4. **The Stage B review** (Phase 2).

## Phase 2. Review (no change)

- **Stage B** of `ISSUE11_PHYSICAL_VALIDATION.md`. Decide on the monitor point, a patrol and auto-tracking
  (each a camera setting: AUTHORIZATION, and record the before and after values). Check C16, and decide
  whether the website stage L can proceed.
- **Both staging results.** Every row `PASS` or explained.
- **Fill in the authorization register** (below) for Gate 1, with the commit, the SHA-256 of the evidence
  archive, and who authorizes.

## Gate 1. Install candidate 1 (AUTHORIZATION)

Outside 21:00–02:00, nobody on stage. Follow Stage C of `ISSUE11_PHYSICAL_VALIDATION.md`: the installer from
`~/box2-issue11-a87ac5c`, with `--restart`. **Write down the `ROLLBACK.sh` path** (it returns to RB0).

**Core checks on candidate 1.** These decide whether it can become RB1:

| ID | Check | Console path (where there is one) | Terminal |
|---|---|---|---|
| G1.1 | C1–C6: preflight, sign, line-up, gateway, link, Twitch status | — | Stage C commands |
| G1.2 | C7: standby on Twitch looks as before | — | watch Twitch on a phone off the venue Wi-Fi |
| G1.3 | Private-rehearsal privacy drill (3 min) | **Private rehearsal** card → Start; **Finish** | `DEPLOYMENT_M5.md` Part D step 10 |
| G1.4 | Standby sign: S1, S2, then S3, S5 and S6 | — | Stage S |
| G1.5 | The console | see "The Director Console" below | — |
| G1.6 | One show night: 9 PM public stage, 2 AM standby, comedy presentation, music and sponsor breaks as before | the dashboard during the show | `box2-stream audit` the next day |

**Stop and roll back to RB0** if any room picture or sound reaches Twitch in standby, private or a private
rehearsal, or if preflight shows `FAIL`.

When G1.1–G1.6 pass, **candidate 1 is RB1**.

Optional on candidate 1, whenever you choose:

- S4 and S7 (preset 18; AUTHORIZATION);
- focus correction (AUTHORIZATION).

They do not gate anything below.

## The Director Console (everyday operation without Terminal)

The console is already in both candidates. Set it up once at Gate 1 and it stays through Gate 2. Details are
in `OWNER_COMMANDS.md` §10.

| Step | What | Authorization |
|---|---|---|
| CN1 | Set the password (at least 10 characters) | part of Gate 1 |
| CN2 | Choose how you reach it: **(a)** a laptop through an SSH tunnel, with no network change; or **(b)** a phone on the venue network: a self-made certificate and the `console` section in `config.json` (`bind`, `port`, `tls_cert`, `tls_key`) | (b) is a production configuration change: AUTHORIZATION |
| CN3 | Keep it running: enable `box2-console.service` (the installer copies it but never enables it) | AUTHORIZATION (enables a service) |
| CN4 | Sign in from the phone or laptop. See the mode, start and finish a 1-minute private rehearsal, open its session page, play it, download the export (without media) | — |
| CN5 | Wrong password five times from one address: that address is locked out for 15 minutes | — |

```bash
box2-stream console-password
```
```bash
cp ~/box2-stream/box2-console.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now box2-console.service
```

**Known issue K1, in the M5 console (`ab97b31`) and both candidates.** It is fixed in `92cebbe`, which is in
neither candidate.

- **What you see.** In standby (and on a "privacy" view, which is standby), the console's top line reads
  "ON AIR: stage camera and microphone (PUBLIC)".
- **What is really on air.** Standby puts the room camera, framed on the wall sign, on air, with house
  programming and **no room sound**. The line overstates what is on air; it never understates it.
- **What to trust.** Twitch, the **Room and schedule** card's mode, and the `on_air` line of
  `box2-stream mode`.
- **The fix** (`92cebbe`) shows "room camera framed on the wall sign … No room sound" in standby. It
  reaches the Jetson only with a later candidate, re-checked by CN4.

## Gate 2. Install candidate 2 (AUTHORIZATION)

Only after RB1. Outside 21:00–02:00, nobody on stage. Same procedure as Gate 1, from `~/box2-issue11-8705263`
with `--restart`. **Write down the new `ROLLBACK.sh` path** (it returns to RB1). The installer restarts only
the stream service, so also restart the console to load its new code. That restart signs everyone out:

```bash
systemctl --user restart box2-console.service
```

**Smoke test.** This replaces repeating Stage C; it covers only what the Oration code touched:

| ID | Check | Expected |
|---|---|---|
| G2.1 | `box2-stream preflight` | no `FAIL`; `INFO profiles 7 available …; default standup; camera roles: none`; no `installed-files` difference |
| G2.2 | Standby on Twitch, and `box2-stream sign` | as at RB1 (the same sign state) |
| G2.3 | `box2-stream lineup`, `box2-stream gateway`, `box2-stream link status` | as at RB1: no set, the same actuator, the same sources and link state |
| G2.4 | Console | signs in; the dashboard has a **Program** card with the profile list (Stand-up comedy first) and "nothing changes on air until you begin it"; no program live; the Stage card as before |
| G2.5 | Private-rehearsal privacy drill (2 min), from the console | as G1.3; then the session page shows the transcript and a **Reading practice** card; the export downloads |
| G2.6 | O2: private practice from the console's Program card (speech practice), then paste the text you read into the session's Reading practice card | `ISSUE11_PHYSICAL_VALIDATION.md` O2 |
| G2.7 | One show night | the comedy show exactly as at RB1: stand-up presentation, music, sponsor breaks, the stage manager's behaviour, captions if on |

**Stop and roll back to RB1** on any room picture or sound in standby, private or a private rehearsal, on a
preflight `FAIL`, or if the comedy show differs from RB1.

When G2.1–G2.7 pass, **candidate 2 is RB2**.

## Phase 3. The remaining acceptance, once each, on candidate 2

Each row keeps the candidate that introduced it, so the evidence stays separate. Do them in any order;
nothing here blocks the everyday use of the console.

| Check | Introduced by | Window | Authorization | Procedure |
|---|---|---|---|---|
| T1–T10 stage manager in a real set (fake cues) | candidate 1 | **shared public window** | **yes** (public test) or a show night | Stage T |
| O3 public reading, then `restore-standby` | candidate 2 | **the same public window**, after T | the same approval, recorded for both | Stage O |
| L1–L5 website link and promotion, on a **copy** of the site | candidate 1 | **shared copy-site session** | **yes** (outbound link) | Stage L |
| O5 program controls on the copy's Director page | candidate 2 | **the same copy-site session** | the same, plus a `profile.manage` grant | Stage O |
| P5 spotlight and chime | candidate 1 | outside show hours, off air | **yes** (each switch-on, each restart) | Stage P5 |
| TW Twitch chat | candidate 1 | any | **yes** (token, outbound) | Twitch chat section |
| O4 news bed level | candidate 2 | during an authorized public test | **yes** (configuration, restart) | Stage O |
| O6 a camera role | candidate 2 | a public test | **yes** (configuration, restart, preset recall) | Stage O |

## Phase 4. box2.yurrmom.com (AUTHORIZATION)

The aim is everyday control from the website. It follows L1–L5 and O5 on the copy:

1. **L6**: the add-on on the live site, with a backup first (`php bin/backup.php`).
2. The link service on the Jetson (`OWNER_COMMANDS.md`, "The website link").
3. Grants. By default the website can only reduce what the room shows: standby, private, finish or cancel,
   clear cues. Grant `message.post`, `stage.manage`, `timer.control` and `profile.manage` as you need them,
   with an expiry. The on-air capabilities (`view.public`, `view.auto`, `stream.on`, `capture.private`) are
   sensitive. Grant them only to a named admin, only for a night, and they always ask for confirmation.
4. **Rollback:** `box2-stream gateway off --source website` (immediate), then `"link": {"enabled": false}`
   and restoring the site files from the backup.

## What each surface can do on candidate 2

| Everyday task | Console | Website (after Phase 4, with grants) | Terminal |
|---|---|---|---|
| What is on air, the mode, the session | yes (K1 above) | yes | `mode` |
| Standby, private room, nightly schedule | yes | standby and private by default; schedule with a grant | yes |
| End everything, standby | yes | yes | `restore-standby` |
| Stream off and on | yes | with grants | yes |
| Public stage, public rehearsal | yes (asks for confirmation) | with a grant (asks for confirmation) | yes |
| Private rehearsal: start | yes | no (it records the room) | yes |
| Private rehearsal: finish, cancel | yes | yes | yes |
| Record a public set: start, stop | yes | stop only | yes |
| Sessions: play, transcript, search, highlights, save, export, delete | yes | no (private by design) | yes |
| Stage manager: add, check in, start, next, no-show, timer, clear cues | yes | yes with `stage.manage` and `timer.control` (add through bookings) | yes |
| Program: choose, describe, news, preview, begin, end | yes | yes with `profile.manage` (no preview picture, no private notes) | yes |
| Reading practice | yes | no (private) | yes |
| Ticker messages | **no** | yes with `message.post` | `message` |
| Standby sign state and calibration | **no** | no | `sign` |
| Health check | **no** | no | `preflight` |
| Pause remote sources, grants, link keys | **no** | no | `gateway`, `link` |
| Keep the last minutes of the broadcast | **no** | no | `preserve` |
| Commissioning only: install, rollback, camera probe, acceptance report | no | no | yes (by design) |

**After the freeze (proposals, not being built).** These are the gaps that keep everyday operation in
Terminal, in order of everyday value:

1. fix K1;
2. ticker messages on the console;
3. a read-only standby-sign line on the dashboard;
4. a **Pause website and Twitch** button (`gateway off`);
5. a read-only health summary;
6. a **Keep the last 30 minutes** button.

Each would be its own small candidate with its own approval.

## Authorization register (fill in)

One line per approval. An approval covers only its own line.

| # | Action | Approved by / when | Done / when | Rollback used? |
|---|---|---|---|---|
| A1 | Gate 1: install candidate 1 and restart the stream service | | | |
| A2 | Console: production `console` settings (phone access) and enabling `box2-console.service` | | | |
| A3 | Camera setting changes decided in Phase 2 (monitor point, patrol, tracking), each listed | | | |
| A4 | S4 preset 18 preview; S7 adopting preset 18; focus correction (each separately) | | | |
| A5 | Speech model download (if preflight says it is missing) | | | |
| A6 | Gate 2: install candidate 2, restart the stream and console services | | | |
| A7 | The shared public test window (T and O3) | | | |
| A8 | Website link to the copy of the site (L2–L5, O5) | | | |
| A9 | Live website add-on, link service, website grants (Phase 4) | | | |
| A10 | Physical cues (P5), each switch-on and restart | | | |
| A11 | Twitch chat (TW) | | | |
| A12 | O4 news bed level; O6 camera role (each separately) | | | |

## Results sheet (fill in)

| Check | Introduced by | Run on (R0 / C1 / C2) | Date, time, by | Result | Evidence |
|---|---|---|---|---|---|
| 1.1–1.4 staging, both candidates | C1, C2 | — (read-only) | C1 Dec 5 20:08 ET; C2 Dec 6 02:31 ET (20261206T073135Z); owner | PASS (owner terminal evidence) | each 16 PASS, no FAIL; production files unchanged apart from allowed runtime status; same process, restart count and start time; credential scan clean. C2 ran with a fresh backup and M0. Archives not yet independently reviewed; two WARN rows to review |
| 1.5 M5 acceptance | M5 | R0 | Dec 6; owner | FAIL (A4) | A1, A2, A5, A6, A8 PASS; A3, A7 NOT RUN; A4 FAIL: `20261205-145530-pr-cc19` (12.6 s, 1 segment, hashes verified, no gaps) complete with 0 observations; `20261205-144806-pr-d0f5` (178.4 s, 3 segments) no text. Next: `OWNER_STAGE_TEST.md` |
| 1.6 camera probe | C1 | R0 (read-only) | Dec 6; owner | owner to confirm | Channel 0: firmware v3.0.0.173_22041117; presets 1–19 present (16 stage, 17 legacy standby, 18 candidate); zoom 24 of 0–34; focus 211 of 0–1150; spotlight and alarm settings readable, no actuator tested. C5 autofocus unavailable (-26); C11 guard and C13 current pan/tilt unavailable (-9); C15 attribution unavailable. No patrol enabled; auto-tracking off; C16 channel matches. Monitor point unknown. Private name report and baseline generated (mode 600). |
| Audio diagnosis (`OWNER_STAGE_TEST.md` Part 1) | D2 | R0 (read-only, from a checkout) | | NOT RUN | |
| Owner stage test (Part 2) | M5 | R0 | | NOT RUN | |
| 1.7 previews | C2 | — (scratch) | | NOT RUN | |
| 1.8 website schema | C1 | live site (read-only) | | NOT RUN | |
| G1.1–G1.6 | C1 | C1 | | BLOCKED (M5 acceptance) | |
| CN1–CN5 console | M5/C1 | C1 | | NOT RUN | |
| G2.1–G2.7 | C2 | C2 | | NOT RUN | |
| T1–T10 | C1 | C2 | | NOT RUN | |
| O3 | C2 | C2 | | NOT RUN | |
| L1–L5 | C1 | C2 | | NOT RUN | |
| O5 | C2 | C2 | | NOT RUN | |
| P5.1–P5.4 | C1 | C2 | | NOT RUN | |
| TW1–TW5 | C1 | C2 | | NOT RUN | |
| O4, O6 | C2 | C2 | | NOT RUN | |
| L6 and the live link (Phase 4) | C1, C2 | C2 | | NOT RUN | |

Result is `PASS`, `FAIL`, `BLOCKED` (a prerequisite or an authorization is missing) or `NOT RUN`. Keep the
evidence files privately; the shareable ones (staging `results.md`, the first camera-probe report, the
acceptance report) hold no names, addresses or credentials.
