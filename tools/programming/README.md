# tools/programming: Box2 programming platform, Phases I and II (offline)

One program clock for Yurrmom Newsroom, visual decks (Yurrmom Roasts, Picture This, later formats) and Improv
Arena; a program schedule; a programmable ticker; a program-event ledger with a material export; spoken
commands; and a vendor-neutral performer display. Design record:
`docs/design/PROGRAMMING_PLATFORM_PHASE1.md` and `docs/design/PROGRAMMING_PLATFORM_PHASE2.md`. Runbooks:
`docs/runbooks/PROGRAMMABLE_TICKER.md`, `docs/runbooks/WEEKLY_PROGRAMMING.md`. Stage screens:
`docs/design/PERFORMER_DISPLAY_PROTOCOL.md`. The owner's pages are drawn inside the Box2 Control Center
(`tools/control_center`, `docs/design/CONTROL_CENTER.md`).

Not wired into the broadcast renderer and not installed anywhere. The renderer integration is gated on P1
physical acceptance (Issue #18).

| Module | Role |
|---|---|
| `package.py` | load and verify a weekly package (`PACKAGE.json`): integrity, rights, news rules, concealment |
| `engine.py` | the program state machine: `apply` (commands), `tick` (clock and schedule), `resolve` (what to show) |
| `schedule.py` | recurring blocks, breaks, ad hoc sets, show-night overrides, midnight and DST |
| `topics.py`, `content/improv_topics.json` | Improv Arena library and seeded draws |
| `runtime.py` | the single writer: lock, `state.json`, ledger; operator CLI |
| `ledger.py` | append-only ledger and the `box2-material-export` file |
| `review.py` | post-show suggestions (rules with reasons), owner decisions kept apart, the `box2-big-joke-export` file and its validator (`docs/design/BIG_JOKE_EXPORT.md`) |
| `voice.py` | spoken commands gated on microphone eligibility, occupancy and context |
| `ticker.py`, `text.py` | programmable ticker and the guarded `ticker.json` compiler |
| `panels.py`, `media.py` | panel pictures for every item kind; videos as timestamped stills |
| `display_server.py`, `stage/index.html` | the performer display: named endpoints with their own keys, protocol 1, loopback by default |
| `endpoints.py` | stage-screen keys and pairing by six-digit code (standard library only) |
| `display_client.py` | reference stage-screen client (also a Linux HDMI kiosk), including `pair`; the tvOS app is in `clients/tvos/Box2Stage`, its tested core in `clients/tvos/Box2StageCore` |
| `stage_probe_interop.py` | runs the Swift test client (`box2-stage-probe`) against the real display server |
| `console.py` | the owner's programming console (ticker, packages, schedule, control, exports, screens); its pages are reused by the Control Center |
| `convert_dec11.py` | Dec 11 `MANIFEST.json` packages to `PACKAGE.json` |
| `weekly.py` | the weekly content workflow (`docs/runbooks/WEEKLY_PROGRAMMING.md`) |
| `audio.py` | program audio model and preparation (intros, video sound, announcements, laughter) |
| `content/ticker_proposal.json` | the evergreen ticker lines proposed for the owner's approval |
| `testkit.py`, `bench.py` | synthetic packages; offline benchmark |

```bash
python3 -m unittest discover -s tools/programming/tests -t .
```

```bash
python3 -m tools.programming.bench --browser
```

Verify the candidate files:

```bash
cd tools/programming && sha256sum -c MANIFEST.sha256
```
