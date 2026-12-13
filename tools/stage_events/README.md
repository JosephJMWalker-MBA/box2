# Stage events (offline candidate)

The stage's parts in one place: occupancy, microphone eligibility, the set timer, the spotlight, overtime
enforcement (Issue #11, Dec 7 owner direction), camera composition hints, spoken commands, performer-display
cues and audience signals. Fake devices only; nothing is installed or connected.

| File | What it does |
|---|---|
| `actuators.py` | the device interfaces, fakes that record what would happen, time-limited calls, and disabled physical adapters (spotlight, siren, tone, preset recall) |
| `director.py` | one set's lifecycle: authorize, start on confirmed entry, spotlight, 60 s grace, cut → isolate → verify → bounded alarm → standby preset, restart safety |
| `hub.py` | joins the occupancy gate, the director, the voice gate, display cues and audience signals; it can only narrow the microphone |
| `router.py` | the file router for integration candidate R2: writes the hold the renderer obeys, and calls isolation verified only from the renderer's fresh acknowledgement (`docs/design/INTEGRATION_CANDIDATES.md`) |
| `__main__.py` | `python3 -m tools.stage_events simulate --scenario overtime` prints a scripted set |

Design, hardware review and acceptance: `docs/design/STAGE_EVENTS.md`.

Tests: `python3 -m unittest discover -s tools/stage_events/tests -t .`
