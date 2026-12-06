# Adaptive layouts and ChessHeat programming (Issue #11)

What BOX 2 shows on Twitch between shows, and how you control it. Everything here is **off until you enable
it**. With it off, the stream looks exactly as it does today: the wall sign, the countdown and the self-play
chess card.

The commands on this page are tested exactly as written (`tools/jetson/tests/test_l6_layouts_doc.py`). The test
installs the program into a temporary home and runs every `run` block in order. Every `refuses` block must be
refused and change nothing. `syntax` blocks are not run, because they need ChessHeat, Stockfish, systemd or a
person.

## 1. The short card

| You want to | Command |
|---|---|
| See what is on, what is next and the ChessHeat feed | `box2-stream layout status` |
| See what a segment would show now | `box2-stream layout preview chessheat_live` |
| Get stills of every composition | `box2-stream layout previews --dir ~/layout-previews` |
| Keep one segment on | `box2-stream layout hold chess_chill --minutes 30` |
| Let the rotation continue | `box2-stream layout release` |
| Move on now | `box2-stream layout next` |
| Change the order and timing | `box2-stream layout rotation house_sign=300,chess_chill=600` |
| Edit the program guide | `box2-stream guide add "..."`, `guide list`, `guide remove N` |
| Add a ticker line for one segment | `box2-stream message add "..." --hours 24 --segment chess_chill` |

The same controls are on the Director Console, in the **House programming** card. The website can use them
too, but only after you grant it (section 8).

## 2. What it can and cannot change

* **House programming only.** That is standby, private and private rehearsal. They look identical, so viewers
  cannot tell that a rehearsal started. A live set or reading always keeps the stage-first picture with captions
  and the lower third. Nothing here can start, stop or interrupt one.
* **Never what the room shows.** Layouts arrange the picture the authority kernel already allowed. In private
  and private rehearsal, that picture is the synthetic house card, with no room pixels and no room audio. A
  change of mode is always a cut, never a fade that carries room pixels into a private picture. If anything
  fails, the stream shows the house canvas it would have shown without layouts.
* **Only real ChessHeat output.** BOX 2 computes nothing from a record except the ChessHeat viewer's own
  per-square display figure (count, minimum, maximum or mean of the record's values). It shows no engine
  evaluation, heat, move or solution that is not in the record or in a validated study. Synthetic test data
  carries the watermark **SYNTHETIC TEST DATA - NOT CHESSHEAT OUTPUT**.

| Segment | Composition | What it shows | When it is skipped |
|---|---|---|---|
| `house_sign` | house sign | the wall sign (standby) or house card (private), countdown, parking-lot picture | never: it fills in when nothing else is available |
| `chessheat_live` | chess first | a large board with the record's heat, side to move, engine and budget, and the ChessHeat caveat; the sign as a small inset | no ChessHeat record in `current.json`, or the record is older than `drop_after_s` |
| `chess_chill` | split screen | the board beside the house card, the program guide; BOX 2's own instrumental stage beds | no usable position |
| `position_study` | chess first | a study from `studies.json` that names who validated it and its source; the solution only from the study | no validated study |

`between_sets` (off by default, `layouts.between_sets`) puts the next performer and their approved promotions
beside a smaller stage picture. It applies only between sets on the public stage, only while nobody is framed
and only while no program (reading) is live.

## 3. Putting ChessHeat output where BOX 2 reads it

BOX 2 reads the folder `~/box2-stream/chessheat`:

* `current.json` is the live record. Within `stale_after_s` (120 s) of being written it is shown as
  **CHESSHEAT LIVE**. Until `drop_after_s` (1800 s) it is shown as **CHESSHEAT (NOT LIVE)** with its age, and
  after that the segment is skipped. BOX 2 never calls an old record live.
* `library/*.json` holds saved records for Chess & Chill. `NAME.meta.json` next to a record can add `event`,
  `players`, `move` or `note`. These are shown only if the file also names its `source` and `verified_by`.
* `studies.json` holds studies: `{"studies": [{"id", "fen", "title", "solution", "validated_by", "source"}]}`.
  A study without `validated_by` and `source` is never shown.

ChessHeat's own command line (from the ChessHeat repository, `chessheat` in its `pyproject.toml`) writes one
record. Write it beside the folder and then move it in, so BOX 2 never reads a half-written file:

<!-- verify: syntax -->
```bash
chessheat --fen "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1" --stockfish-path /usr/games/stockfish --output ~/box2-stream/chessheat/.current.json.tmp
mv ~/box2-stream/chessheat/.current.json.tmp ~/box2-stream/chessheat/current.json
```

A record that cannot be read is reported by `layout status` as `invalid` and shown nowhere. The last good
record is not reused. If the folder is empty or missing, the rotation simply skips the chess segments. No
network or ChessHeat service is needed.

## 4. Look before you enable it (nothing goes on air)

<!-- verify: run -->
```bash
box2-stream layout status
box2-stream layout preview chessheat_live
box2-stream layout preview position_study
box2-stream layout previews --dir ~/layout-previews
box2-stream layout preview chess_chill --png ~/chess-chill.png --room private
```

`previews` writes a still of every segment as it would look in standby (`-standby.png`) and in private or
private rehearsal (`-private.png`). It also writes the unchanged live picture (`stage_first-live.png`), the
between-sets picture and `contact-sheet.jpg`. The room is a labelled synthetic stand-in in every still, and
no camera is read. `previews` refuses a folder that is not empty, and `preview --png` never overwrites a file.

## 5. Rotation, hold, next

The rotation runs the segments in order, each for its dwell (30-3600 seconds), and skips any segment that is
unavailable. The timing does not depend on the mode.

<!-- verify: run -->
```bash
box2-stream layout hold chess_chill --minutes 30
box2-stream layout status
box2-stream layout release
box2-stream layout next
box2-stream layout rotation house_sign=300,chessheat_live=240,chess_chill=600
box2-stream layout rotation default
```

A hold without `--minutes` lasts until you release it. If the held segment becomes unavailable (for example,
the feed goes stale past `drop_after_s`), the rotation continues and the hold waits for it. `rotation default`
returns to `config.json`.

<!-- verify: refuses -->
```bash
box2-stream layout rotation house_sign=10
box2-stream layout hold stage_first
```

A dwell shorter than 30 s is refused, and a live composition is never a house segment.

## 6. The program guide and segment ticker lines

The guide is up to 12 owner-written lines, 80 characters each. In house programming the ticker always shows
the next live show from the schedule and the segment coming up next. Guide text is never written to the audit
log.

<!-- verify: run -->
```bash
box2-stream guide add "Chess & Chill every weekday afternoon"
box2-stream guide list
box2-stream message add "Tea and coffee on the house during Chess & Chill" --hours 24 --segment chess_chill
box2-stream message list
box2-stream guide remove 1
```

A `--segment` line runs only in house programming while that segment is on air. It can never be combined with
`--profile` or with `--phase live`. Every line is checked like any ticker message. It cannot claim that someone
is on stage.

## 7. Turning it on

Edit `~/box2-stream/config.json` and set `"enabled": true` in the `layouts` section. Then restart the stream
service. The restart is an owner action. It was not done as part of this work.

<!-- verify: syntax -->
```bash
nano ~/box2-stream/config.json
box2-stream preflight
sudo systemctl restart box2-stream
box2-stream layout status
```

When layouts are on, the ChessHeat folder replaces the self-play chess card, and its engine worker is not
started. To go back, set `"enabled": false` and restart. `layout.json` (your hold, rotation and guide) can be
deleted at any time.

| Setting (`config.json` → `layouts`) | Default | Meaning |
|---|---|---|
| `enabled` | `false` | layouts on or off |
| `rotation` | house sign 300 s, ChessHeat Live 240 s, Chess & Chill 600 s, position study 180 s | order and dwell |
| `transition` | `crossfade` | `crossfade` or `cut`. A crossfade happens only between pictures of the same privacy class |
| `transition_s` | `1.0` | 0-5 seconds |
| `between_sets` | `false` | the between-sets composition on the public stage |
| `segments` | `{}` | per segment: `composition`, `badge`, `exterior` (`off`, `base`, `inset`), `sign_inset`, `board_card`, `position_s` |
| `chessheat.dir` | `chessheat` | the feed folder, relative to `~/box2-stream` |
| `chessheat.stale_after_s` / `drop_after_s` | `120` / `1800` | when a record stops being live, and when it is dropped |
| `chessheat.metric` / `role` | `mean_cp_regret` / `all` | the ChessHeat viewer figure the colour shows |

**Music.** Chess & Chill plays only BOX 2's own instrumental stage beds (the files in `stage_beds_dir`, the
approved original music), at the normal level and ducked as usual. If that folder is empty, it plays
nothing. A live program's own sound policy always wins. Sponsor breaks follow the usual house schedule.

## 8. The Director Console and the website

The console's **House programming** card shows the segment on air, what is next, any hold, and the feed. It has
**Hold**, **Next segment** and **Release hold**, the rotation editor, previews (rendered one at a time on
request, nothing on air), the program guide and the ticker lines (add with a phase, a segment and hours;
remove).

The website's Director page has the same hold, next, release and guide controls. They stay disabled until you
grant the capability on the Jetson. Twitch chat never gets them.

<!-- verify: syntax -->
```bash
box2-stream gateway grant website:host layout.manage --hours 24
```

## 9. What this does not do

* No engine runs inside BOX 2 for layouts. No evaluations, heatmaps, move histories, puzzle solutions or
  side-to-move labels are invented. The side to move comes from the FEN.
* No pattern explanations, move-history narration or chat challenges. These wait for the data and for the
  audience gateway (Issues #10 and #12).
* No Twitch, website or ChessHeat connection is opened. No camera moves, and nothing is restarted.
* Physical acceptance has not been done: legibility on the real stream, the Orin's CPU cost, and the audio
  level of the beds. See `docs/audit/ISSUE11_LAYOUTS_EVIDENCE_2026-12-06.md`.
