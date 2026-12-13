# Box2 Control Center (offline candidate)

**Status:** built and tested offline only. It is not installed on the Jetson, not wired into the broadcast, and
not reachable on the venue network. Production is still `ab97b31`. The pinned candidates (show-start `c74ccbb`,
hotfix `5e74895`, P1 revision `5feca6f`) and their folders are unchanged.

**Owner guide:** `docs/runbooks/CONTROL_CENTER.md`.

## 1. What it is

One signed-in set of pages for running the venue, served from the Jetson and opened from the office in a
browser or a full-screen kiosk. It brings together:
- the Director Console;
- the programming console (K1);
- the stage-screen keys;
- the routine `box2-stream` commands.

The Jetson stays the only server, director and encoder. The Mac is not needed.

| Area | Page | Where it comes from |
|---|---|---|
| On air | Overview | New: live status of the stream, the room, the microphone, music, captions, the program and the stage screens, with links to each area |
| | Broadcast | The installed Director Console's own dashboard and actions, drawn inside the Control Center |
| | Camera | New: who the camera follows (`select`), what it is framing and why (read from the status), the presets (read only), the NVR check (`nvr-ack`) |
| | Sound | New: microphone level and gate (read only), music on/off/automatic, next track, both volumes, music during sets, local source, captions |
| Programming | Show control | K1: arm a program; run Newsroom, Roasts, Picture This and Improv Arena |
| | Ticker | K1 ticker manager, plus the old ticker list (`joke remove`) and the broadcast theme (`theme`) |
| | Media and packages | K1 package pages, plus browser upload of a weekly package (zip) |
| | Schedule | K1 schedule, plus the nightly show window (read only) and a Bookings card that says "Not connected" |
| After the show | Recordings | The installed Director Console's session pages: transcripts, search, export |
| | Material exports | K1 material export, plus clips (`mark-set`, `clip`, `clips`) |
| Venue | Stage screens | New: pairing, keys, kinds, health of each screen |
| | System | New: installed version and what it supports, stream health, the Jetson's load and temperature, recent activity |

## 2. What it does not do, and why

| Not here | Why | Where instead |
|---|---|---|
| Restarts, installs, rollbacks | They have time limits and checkpoints | The guarded installer (`p1_install.py`) and its runbooks |
| Camera presets, manual moves, calibration | Waiting for Issue #11; presets 17 and 18 must not change | Issue #11 |
| Spotify and Suno sources | Rights not cleared (Issue #19) | Only the local library and stage beds can be chosen |
| Network exposure | Needs the owner's approval | It listens on 127.0.0.1; the office uses an SSH tunnel |
| Bookings | Kept by the website, not on the Jetson | The website's admin pages; the card says "Not connected" |
| Program sound on the broadcast | Needs the renderer integration (Issue #22), gated on P1 | Not shown as available |
| Deciding what is on air | That is the authority kernel's job | The installed command layer |

## 3. How it is built

**One process.** `python3 -m tools.control_center serve`:
- Standard library only, one thread per request.
- Listens on 127.0.0.1:8780. The other ports are 8765 (Director Console), 8766 (stage-screen server) and 8770
  (K1 console, which the Control Center replaces).

**Installed code first.** It loads the installed `~/box2-stream` modules in-process before its own modules
(`installed.load`). It refuses if another copy is already imported. So:
- the Broadcast and Recordings pages are the installed version's own code (`DirectorBridge`);
- the programming pages use the installed show window and authority definitions, not the repository's.

**Commands.** Every control that has no page in the Director Console runs the installed `box2_stream.py`:
- with a fixed argument list from `tools/control_center/actions.py` (17 actions);
- with `BOX2_HOME` set to the same state folder the pages read.

There is no shell and no free text. Values are checked against fixed lists or ranges before anything runs, and
a refused control changes nothing.

**Capability detection.** The installed source is read once at start:
- a command counts as available only when all of its expected handlers are present (`CLI_CAPS`);
- newer command-layer methods are detected by name (`METHOD_CAPS`, for example the show card in `c74ccbb`);
- a control the installed version lacks is shown as "not available in the installed version" rather than
  failing when clicked;
- `python3 -m tools.control_center check` prints the list and changes nothing.

## 4. Live status and feedback

**The live bar.** It is on every page and reads `/api/live` every 2 seconds. The snapshot:
- is built at most once a second, however many browsers are open;
- uses an allow-list of fields (no stream key, NVR address or password, no captions text);
- comes from `status.json`, `state.json`, the programming state and the screen registry.

**Freshness.**
- **Status report older than 5 seconds:** every stream value is dimmed and marked "(last report, not current)".
- **No answer from the Jetson:** a red line says that everything on the page may be out of date.
- **Times:** always shown in America/New_York.

**Feedback after a change.**
1. **Requested:** shown at once, with the command's own message.
2. **Confirmed:** only when the running broadcast reports the new value (for example `music_mode` becomes `off`).
3. **NOT confirmed after 8 seconds:** if the report never changes, it says so, along with the value the broadcast
   reports.

The page never shows a change as done because the command returned.

## 5. Security

The design is the Director Console's, reusing its password file:
- **Sign-in:** the owner password (scrypt).
- **Sessions:** server-side, 30 minutes idle and 12 hours at most, in an `HttpOnly`, `SameSite=Strict` cookie.
- **Sign-in protection:** a short-lived sign-in form token, and wrong passwords lock the address for a while
  (audited).
- **Every change:** a CSRF token plus an Origin check. `PUT` is accepted only for uploads; `DELETE` is refused.
- **Host names:** only allowed ones.
- **Response headers:** no-store, a strict content security policy (no inline script, no outside sources),
  frame-ancestors none.
- **Request bodies:** a declared length and a limit (64 KB for forms). An over-long body is refused without
  being read, and the connection is closed.
- **Logs:** no request lines or query strings in the journal. The audit log records each change and its exact
  argument list, but no passwords, keys or pairing codes.
- **Network:**
  - It listens on 127.0.0.1 only.
  - Any other address is refused at start unless `--allow-lan` is given, and then it also needs TLS or
    `--insecure-lan`.
  - Both need the owner's approval, and neither is in the runbook.

**Uploads** (`PUT /upload?name=FOLDER`):
- Sign-in and CSRF are checked before the first byte is read, and only one upload runs at a time.
- The free disk space is checked first, and the zip streams to disk in 1 MB pieces.
- Unpacking refuses:
  - absolute paths, `..`, backslashes, links and file types outside the package list;
  - archives without a manifest, and archives that are too large or compress suspiciously well;
  - a folder that already exists.
- Files are unpacked atomically with mode 600. A refused upload leaves nothing behind.
- The usual weekly check then runs before a package can be loaded.

**Blind content:**
- Picture This and other blind segments show only numbers and counts.
- No page shows their pictures, file names, hashes or prompts, and uploads never list their members.

## 6. Stage screens and the Apple TV

**Pairing.** Typing a 32-character key with a TV remote is error-prone, so a screen pairs with a six-digit code
(`tools/programming/endpoints.py`, protocol 1):
1. **The owner opens pairing** in Stage screens for 10 minutes. Outside that window every pairing request is
   refused.
2. **The screen asks** to be paired and shows a code.
3. **The owner types the code read from that screen** and names the screen. Waiting codes are never listed.
4. **The screen collects its key once**, and the key never appears on any page.

Limits: 5 waiting requests at most, 3 per address; a request lasts 10 minutes; a key waits 2 minutes for its
screen. Revoking a key refuses it at once, even mid-stream.

**The display server.** The stage-screen server (`display_server.py`, port 8766) answers pairing and sends
pictures. For the Apple TV to reach it, it has to listen on the venue network (`--allow-lan`), which needs the
owner's approval. The Control Center itself does not need that.

**The tvOS app** (`clients/tvos/Box2Stage`). The protocol, event parser, pairing client and network session now
live in a Swift package, `clients/tvos/Box2StageCore`, that compiles and is tested on Linux:
- **Unit tests:** 12 XCTests.
- **Test client:** `box2-stage-probe`, built from the same package. It pairs with and watches the real display
  server in 13 checks (`tools/programming/stage_probe_interop.py`), including wrong codes, revoked keys,
  blanking on PRIV and no key in the output.
- **App type-check:** `clients/tvos/AppModelCheck` type-checks the app's own model files against small
  stand-ins for UIKit and Combine. It found a real defect, a missing `import Combine`, which is now fixed.
- **CI:** the new `swift-core` job runs all three in the official `swift:6.1.2-noble` image.

The SwiftUI screens themselves still need Xcode on a Mac to build. That is a build step, not a runtime
dependency: the Apple TV runs the app on its own.

## 7. Office access

**SSH tunnel.** It goes from the office computer to the Jetson. The office user's SSH key is the access
control, and nothing listens on the network.

**Kiosk** (`tools/control_center/kiosk/box2-control-kiosk.sh`):
- **Tunnel:** it keeps the tunnel up, restarting it 2 seconds after a drop, and refuses if the local port is
  busy.
- **Browser:** it opens the first of Chromium, Chrome or Firefox found, full screen (or windowed), with its own
  profile (mode 700).
- **Exit:** closing the browser closes the tunnel.
- **Configuration:** `BOX2_JETSON` (required), `BOX2_CC_PORT`, `BOX2_LOCAL_PORT`, `BOX2_BROWSER`,
  `BOX2_WINDOWED`.

**Service** (`tools/control_center/systemd/box2-control-center.service`), a candidate user service:
- **Start:** it runs from `~/box2-programming-src` (the checkout the ticker runbook already sets up) against
  `~/box2-stream` and `~/box2-programming`.
- **Low priority:** `Nice=10`, `CPUWeight=20`, `IOWeight=20`.
- **Limits:** `MemoryMax=300M`, `TasksMax=64`, `NoNewPrivileges`. There is no `PrivateTmp`: in a user service
  it needs user namespaces, which Ubuntu 24.04 restricts by default, and the service would fail to start.
- **Restart:** only on failure.

The broadcast service is not touched.

## 8. Measurements (x86 test machine; the Jetson is NOT RUN)

| Measure | Result |
|---|---|
| CPU, one office browser polling every 2 s and reloading Sound every 30 s, 120 s | 0.27 % of one core |
| Memory (resident) | 48.2 MB |
| `/api/live` answer time | median 5.5 ms, worst 7.8 ms |

The cost on the Jetson, and whether it affects P1's frame-clock criteria, must be measured there (see §10).

## 9. Candidate manifest

| Part | Files | Needs | Changes on the Jetson |
|---|---|---|---|
| **CC1: Control Center** | `tools/control_center/` (`MANIFEST.sha256`) | Python 3 standard library, the installed `~/box2-stream`, the programming modules | Keeps sign-ins in memory. Writes the audit log, `~/box2-programming` (packages, ticker, screens) and, on Apply, the ticker's `messages`. Runs only the allow-listed commands. |
| **CC2: user service** | `tools/control_center/systemd/box2-control-center.service` | systemd user manager | One user unit. |
| **CC3: office kiosk** | `tools/control_center/kiosk/box2-control-kiosk.sh` | `ssh`, a browser, on the office computer | Nothing on the Jetson. |
| **D3: stage-screen pairing** | `tools/programming/endpoints.py`, `display_server.py`, `display_client.py` | as D2 | `display_endpoints.json`, `display_pairing.json` (mode 600). |
| **T1: tvOS app** | `clients/tvos/` | Xcode to build (Mac), tvOS 16+ | Nothing on the Jetson. |

Dependencies:
- **CC1:** needs the programming files from Phase I and II, but nothing from the pinned candidates. It works with
  `ab97b31` and detects what newer versions add.
- **D3 on the Apple TV:** needs the display server on the venue network (owner approval).

## 10. Acceptance criteria before production use (owner-run, physical; all NOT RUN)

1. **Install and check.**
   - Outside 20:30–02:30, update `~/box2-programming-src` and run `check`.
   - The listed capabilities must match the installed version.
   - `sha256sum -c MANIFEST.sha256` must pass.
2. **Cost.**
   - With the broadcast live and the P1 monitor running, keep the Control Center open in the office for at least
     30 minutes.
   - The P1 frame-clock, repeat and microphone criteria must be unchanged from a run without it.
   - Its CPU must stay under 2 % of one core and its memory under 100 MB.
3. **Every control.** On a rehearsal night:
   - each Sound, Camera and Ticker control shows "confirmed" within 8 s;
   - each matching `box2-stream status` value agrees;
   - a refused control changes nothing.
4. **Freshness.**
   - With the broadcast service stopped during a guarded install window, every stream value is marked
     "not current" within 10 s.
   - With the tunnel cut, the red line appears within 5 s.
5. **Privacy.**
   - With the room set to private, no page or snapshot shows captions, faces or room audio levels.
   - The Broadcast page's actions are refused or allowed exactly as in the Director Console.
6. **Stage screen** (needs approval for the display server on the network).
   - Pair the Apple TV with the code.
   - The PRIV blank must appear on the TV within 1 s of the room going private.
   - Revoking the key must blank it within 3 s.
   - Then measure the stage-display delay against the broadcast picture (Issue #18's three timing measures).
7. **Uploads.** A real weekly package uploads, passes the check and loads. Picture This stays numbers only on
   every page.

## 11. Rollback

- **CC1, CC2:**
  ```bash
  systemctl --user disable --now box2-control-center.service
  ```
  Then delete `~/.config/systemd/user/box2-control-center.service`. Keep `~/box2-programming-src`: the ticker
  tool uses it.
  - The broadcast, its configuration and the Director Console are unchanged, so nothing else needs undoing.
  - Ticker changes made from the Control Center are undone with Restore on the Ticker page, or
    `ticker restore`.
- **CC3:** close the kiosk, then delete the script and `~/.config/box2-control-kiosk`.
- **D3:**
  - Stop the display server.
  - Delete `display_endpoints.json` to retire every key, and `display_pairing.json`.
  - Remove the app from the Apple TV.

## 12. Validation

| Claim | Method | Result |
|---|---|---|
| Actions, uploads, live snapshot and installed-code loading | `tools/control_center/tests/test_units.py`, 17 tests | PASS |
| Sign-in, every page, commands, refusals, programming, uploads, screens, show card, CLI guards | `tools/control_center/tests/test_control_center.py`, 24 tests on byte-exact `ab97b31` and `c74ccbb` fixtures | PASS |
| No secrets or Picture This details on any page | the same tests: stream key, NVR password and address, last caption, Picture This hashes and file names | PASS |
| Pairing protocol and server routes | `tools/programming/tests/test_pairing.py`, 7 tests | PASS |
| Swift core | `swift test` in `clients/tvos/Box2StageCore`, 12 XCTests | PASS |
| Swift test client against the real display server | `stage_probe_interop`, 13 checks | PASS |
| tvOS app model files type-check | `swift build` in `clients/tvos/AppModelCheck` | PASS |
| Pages in a real browser | headless Chromium, 12 pages, desktop and phone width: one heading each, labelled inputs, no overflow, live updates, "NOT confirmed" shown when the change was not confirmed, stale and lost states | PASS |
| Kiosk tunnel, reconnect and cleanup | the script with a stand-in `ssh` and browser | PASS |
| Service unit syntax | `systemd-analyze verify` (system mode) | PASS (user mode NOT RUN) |
| Cost | §8 | PASS (x86, not the Jetson) |
| SwiftUI screens build | — | NOT RUN (needs Xcode) |
| Everything in §10 | — | NOT RUN (owner, physical) |

## 13. Phase III additions (branch `claude/studio-phase3`, offline candidate)

| Part | Module | Design |
|---|---|---|
| Broadcast preview | `preview.py` | Reuses the encoder's clip ring (`status.json` `clip_buffer`, 15 s MPEG-TS pieces). Only *finished* pieces (never the newest, at least 1 KB, untouched for 1 s). A still: one frame, 640 px, JPEG; a clip: `-c copy` remux to MP4 (mode 600, 2 kept). One FFmpeg at a time, `nice 19`, `ionice` idle, one thread, 10 s limit, at most one still per 5 s, nothing runs unless a signed-in page asks. Refuses when the newest piece is over 120 s old |
| Requested versus observed | `changes.py` | Each allow-listed command that succeeds is recorded with its value before, the value asked for and its limit. Outcomes are settled against the shared 1 s live snapshot; a stale broadcast report confirms nothing. Kept in memory (last 30); every request is also in the audit log |
| Quick controls | `quick.py` | A fixed catalogue of 15 existing controls (Director Console mode buttons and allow-listed commands); at most 10, saved in `<root>/control_center.json` (mode 600). Nothing that puts the stage on air or records |
| Feature states | `features.py` | Live, saved, awaiting integration, read only, not available; worked out where possible (ticker: saved lines against the broadcast's `ticker.json`; stage-screen server; preview; installed capabilities), fixed otherwise. Shown in words; colour only adds |
| Performance history | `history.py` | One numeric sample every 10 s (CPU from `/proc/stat`, memory, temperature, load, disk, broadcast fps when fresh, own RSS) to `<root>/control_center_history.jsonl` (mode 600), cut to 24 h hourly. Server-drawn SVG with a text summary and a table; spikes kept when downsampling |
| Diagnostic report | `diagnostics.py` | In-memory zip of allow-listed, scrubbed parts; the installed scrubber plus the installed, state and programming folders, the home folder and the host name replaced |
| Service | `service.py`, unit file | `Type=notify`, `WatchdogSec=60`; READY after the server is listening, then a keep-alive every 20 s only while `/healthz` answers on 127.0.0.1 within 5 s. `StartLimitBurst=5` in 300 s. `doctor` (read only) and `service-install` (prints, asks, then runs five steps for this unit only) |

`/healthz` answers `ok` to anyone on an allowed host name and says nothing else; every other new path needs the
signed-in session, and the POST (`/quick/save`) needs the CSRF token and Origin check.

**Cost while idle, on the x86 test machine (NOT the Jetson):** see the Phase III validation record. The Jetson's
cost during a live show is a physical acceptance item below.

### 13.1 Phase III acceptance (owner-run on the Jetson; all NOT RUN)

1. **Preview cost:** with the Overview open and visible for 10 minutes during a public rehearsal, the P1 monitor
   shows no increase in repeated frames or render time against 10 minutes with the page closed, and the
   Control Center's average CPU (Performance page) stays under 5 % of one core.
2. **Preview truth:** a clap on stage appears in the preview within 45 s; with the stream service stopped, the
   preview says it is not sending within 2 minutes and shows no picture.
3. **Requested versus confirmed:** Music off, then on, each shows *confirmed* within 8 s; with the stream service
   stopped, a change shows *not confirmed*.
4. **Watchdog:** `kill -STOP` of the Control Center's process makes systemd restart it within 90 s
   (`journalctl --user -u box2-control-center.service`); the broadcast is unaffected.
5. **Diagnostic report:** unzip it and search it for the stream key, the NVR address and password, the Jetson's
   host name and the home folder: none found.
6. **Kiosk and phone:** every page readable at the office screen and on a phone without sideways scrolling of
   the page (tables may scroll inside themselves).

### 13.2 Rollback

Check out `claude/platform-phase1` in `~/box2-programming-src` and run `service-install`, or remove the service
as in the owner guide §6. `control_center.json` and `control_center_history.jsonl` in the programming folder can be
deleted; nothing else reads them.

### 13.3 Production workspace (`workspace.py`, `workspace_pages.py`)

A weekly production workspace under **Programming**: drafts of program packages, made and edited from the office.
It adds no package format: every edit goes through the weekly workflow (`tools/programming/weekly.py`) and every
check through the package loader (`tools/programming/package.py`), exactly as `python3 -m tools.programming.weekly`
does. A draft lives in `<root>/drafts/<name>` (folder mode 700) until **Send** copies it, only when its check
passes and never over an existing folder, into `<root>/incoming/<name>`; the existing **Media and packages** page
then checks and loads it as before. Nothing in the workspace loads a package, arms a show or reaches the broadcast
(*Saved, not on air* on **What's connected**).

| Part | Behaviour |
|---|---|
| Drafts | New from the Friday format or a saved template; list with each draft's state; delete (the workspace copy only) |
| Stories | Reported: the source's own headline, source name, https link, publication date and who verified it (today's date recorded); satire: no source, always labelled SATIRE on air. Optional picture with its rights. A host-only factual summary, never on air |
| Pictures and videos | `.jpg`/`.png` (decoded in full on arrival, not just a header check) and `.mp4` (length read by FFprobe, 0.5 s to 10 min); rights required (`generated`, `owned`, `licensed` with its licence, `public_domain`); an optional on-air label; a video's own sound only when asked |
| Sounds | Intro, transition, closing, or canned laughter (up to the package limit), converted to the package's WAV; rights required. Not connected to the broadcast (R3, not built) |
| Breaks | *Fictional commercials* (label FICTIONAL COMMERCIAL) or *Sponsor break* (label SPONSOR): prepared, timed visual segments placed after a chosen segment |
| Timing | Title; seconds per item or performer-advanced; the numbered card before a blind reveal; the number of Improv topics |
| Rights | The owner's clearance (who and a statement). Any later change clears it again (the workflow's rule) |
| Templates | Structure only (segment ids, formats, titles, modes, concealment, timing, topics); never media, stories, sounds, notes or rights. Stored in `<root>/templates/<name>.json` (mode 600) |
| Rehearsal | One frame of one item, drawn by the broadcast's own panel renderer (`tools/programming/panels.py`) at 960×540, for the signed-in page only; for a video, at a chosen second. Loads only the rehearsed segment, in memory, with a placeholder clearance when the owner has not cleared rights yet; the draft on disk is not changed and sending still needs the real clearance |

**Concealment.** A concealed segment (Picture This) is shown as its count and positions only: no labels, rights,
kinds, previews or rehearsal (`/workspace/frame.jpg` and `/workspace/rehearse` answer 403 or redirect for it).
A label sent with a concealed upload is dropped. The page says uploads into it are for the curator, not the
performer, because the uploader's own computer shows the files. Every upload, concealed or not, sends the file's
extension only, never its name, and the browser's progress messages say "file 2 of 5", never a name.

**Uploads.** `PUT /workspace/upload?name=&segment=&what=media|sound|story&...&ext=` with the session cookie, the
`X-CSRF-Token` header and a same-origin `Origin`, one file per request, at most the package's own limit for its kind
(25 MB still, 400 MB video, 50 MB sound), with three times the file's size plus 2 GB of free disk required. The body
goes to a private staging file in `<root>/workspace-uploads` (mode 700/600), is checked by the workspace and is
deleted whatever the outcome. One upload at a time (shared with package uploads). A story without a picture is an
ordinary POST, so it also works without the page's script.

**Rows and numbers.** Rows show positions (01, 02, …), as the stage does; **Remove** names the item by the number in
its id, which can differ from its position after an earlier removal.

**Audit.** Every workspace action and upload writes `control_center_workspace` (action, draft, segment, outcome,
client) to the broadcast's audit log; never a file name, headline or label.

### 13.4 Production workspace acceptance (owner-run; all NOT RUN)

1. **A real week:** build next Friday's draft from the office (four stories, at least one reported with its link,
   six roasts, one fictional commercial video, a sponsor break), clear rights, send it, then check and load it on
   **Media and packages** outside 20:30–02:30. The loaded summary matches the draft.
2. **Rehearsal truth:** for three items (a story, a roast, a video at 5 s), the rehearsal frame matches the stage
   screen's picture for the same item during a private rehearsal.
3. **Concealment:** a curator (not the performer) uploads Picture This; the performer then opens the draft, the
   rehearsal links and the diagnostic report, and sees no Picture This picture, label or file name.
4. **Uploads on the Jetson:** a 300 MB video uploads from the office over the SSH tunnel, the P1 monitor shows no
   rise in repeated frames during the upload (done outside the protected window), and the staging folder is empty
   afterwards.
5. **Phone:** the draft page and a rehearsal are usable on a phone without sideways scrolling of the page.

### 13.5 Workspace rollback

The pages leave with the rest of Phase III (§13.2). `<root>/drafts`, `<root>/templates` and
`<root>/workspace-uploads` can be deleted; nothing else reads them. A draft already sent to `incoming` is an
ordinary package folder and stays until removed there.
