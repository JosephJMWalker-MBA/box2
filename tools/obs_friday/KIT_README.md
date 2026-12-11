# Box2 Friday kit (temporary Mac OBS production)

The full procedure, with checkpoints, is `docs/runbooks/FRIDAY_OBS.md` in the box2 repository. In short:

1. Unpack this folder to `~/Box2Friday`. Don't browse `current/` in Finder's icon or gallery view, and never
   open `picture_this.blind`.
2. In Terminal: `~/Box2Friday/install.sh`. It checks the media and writes `obs/Box2_Friday.json`.
3. In OBS: Scene Collection → Import → that file. Then make a new profile "Box2 Friday" (runbook M2).
4. Each week: `~/Box2Friday/week.sh --roasts … --picture-this … --news …` with OBS closed.

| Folder | What |
|---|---|
| `obs/` | scene collection template and the control script `box2_friday.lua` |
| `assets/cards/` | Standby, Opening, Intermission, Closing and Privacy cards |
| `current/` | this week's media, checked by `SHA256SUMS` (unused Newsroom slots hold a tiny placeholder that is never shown) |
| `music/` | `bed.m4a`: 10 s of silence; replace it with a local master you hold the broadcast rights to |

Hotkeys (Control+Option; stored in the collection, changeable in OBS Settings → Hotkeys):

| Key | Action |
|---|---|
| A / D | arm / disarm the schedule |
| P | **PRIVACY**: cut to the privacy card and disarm |
| 1–8 | Newsroom graphic 1–8 (only while 3 Newsroom is on air) |
| 0 | clear the Newsroom graphic |
| → / ← | next / previous prompt in the segment video on air |
| H | hold / resume the segment video on air |

The script never starts or stops streaming, and it never touches the Jetson, the NVR or the camera.
