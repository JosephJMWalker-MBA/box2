# tools/control_center: Box2 Control Center (offline candidate)

One signed-in set of pages for running Box 2 from the office, served from the Jetson on 127.0.0.1:8780. It
reuses the installed Director Console and the programming console (`tools/programming/console.py`), and runs the
installed `box2-stream` commands with fixed argument lists. Not installed anywhere.

- **Owner guide:** `docs/runbooks/CONTROL_CENTER.md`.
- **Design, acceptance criteria and rollback:** `docs/design/CONTROL_CENTER.md`.

| File | Role |
|---|---|
| `installed.py` | loads the installed `~/box2-stream` modules first; detects what that version supports; removes secrets from text |
| `actions.py` | the 17 allow-listed controls: argument lists, checks, and the value that confirms each one |
| `director.py` | the installed Director Console's pages and actions, drawn inside the Control Center |
| `live.py` | the live snapshot behind the status line (allow-listed fields, freshness, built at most once a second) |
| `uploads.py` | weekly package uploads: safe, atomic unpacking into `incoming/` |
| `workspace.py` | the production workspace's rules: drafts, stories, media, breaks, templates, rehearsal frames, sending to `incoming/` (through the weekly workflow and package checks) |
| `workspace_pages.py` | the workspace pages and its one-file uploads (extension only, never a file name) |
| `review_pages.py` | after the show: suggested moments with their reasons, the owner's decisions, the Big Joke download (`tools/programming/review.py` holds the rules) |
| `audience_pages.py` | the owner's participation switch, the host's topic and heckle queues, votes and King of the Heckle rounds (`tools/audience/participation.py` holds the rules; offline prototype) |
| `maintenance_pages.py` | maintenance plans, the safe hold through production's own `show-hold`, the room checks before returning to the schedule, and the closed nights for the booking site (`tools/maintenance/plans.py` holds the rules) |
| `preview.py` | broadcast preview from the encoder's own clip ring (still and short clip; no second encoder) |
| `changes.py` | requested versus observed: each change and what the broadcast then reported |
| `quick.py` | the owner's choice of one-press controls for the Overview, from a fixed list |
| `features.py` | which parts are live, saved only, awaiting integration, read only or not available |
| `history.py` | resource and performance history (numbers only, 24 hours) and its charts |
| `diagnostics.py` | the downloadable diagnostic report (allow-listed, scrubbed, built in memory) |
| `service.py` | systemd readiness and watchdog, `doctor` and `service-install` |
| `app.py` | sign-in, pages, routing, feedback, stage screens, system page |
| `server.py` | the HTTP server (standard library), including the streamed upload |
| `static/cc.css`, `static/cc.js` | layout and the live status line (no outside sources) |
| `kiosk/box2-control-kiosk.sh` | the office kiosk: SSH tunnel plus a full-screen browser |
| `systemd/box2-control-center.service` | a candidate user service (`Type=notify`, watchdog, bounded restarts) |

Commands:

```bash
python3 -m tools.control_center check --code ~/box2-stream
```

```bash
python3 -m unittest discover -s tools/control_center/tests -t .
```

Verify the candidate files:

```bash
cd tools/control_center && sha256sum -c MANIFEST.sha256
```
