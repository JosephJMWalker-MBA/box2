# Programmable ticker (owner-run, production-compatible)

The ticker tool keeps Box 2's ticker lines with kinds, schedules and expiries, and writes the current lines into
the running broadcast's `ticker.json` `messages`. Production (`ab97b31`, and the show-start and P1 revision
candidates) reads that key within 2 seconds. **There is no restart and no service change.**

Design and rules: `docs/design/PROGRAMMING_PLATFORM_PHASE1.md` section 5.

## What it changes, and what it never changes

| Changes | Never changes |
|---|---|
| `~/box2-stream/ticker.json`, key `messages` only (atomic write, file mode kept) | any other `ticker.json` key: `seasonal_theme`, privacy keys, levels |
| its own folder `~/box2-programming/` (mode 700): `messages.json`, `program_schedule.json`, `ticker-backups/` | `config.json`, `jokes.json`, the service, the camera, the microphone, privacy, recording |

It refuses, and writes nothing, when:
- `ticker.json` is missing, is not valid JSON, or is not a JSON object (it never rebuilds the file);
- a line would claim someone is on stage now, shows an email address or phone number, or links anywhere other
  than Box 2's own sites;
- a guarded install holds the owner files, from its preserve step until it is installed or rolled back. Change
  the ticker before CP3 or after the install, never between CP3 and CP5.

Every version it replaces is kept in `~/box2-programming/ticker-backups/` (mode 600, last 20).

## Kinds of line

| Command | Use | Rule |
|---|---|---|
| `evergreen "TEXT"` | Box 2 and Canton Refinery lines | no expiry; shown when nothing else is |
| `announcement "TEXT" --until "YYYY-MM-DD HH:MM"` | a dated notice | must expire (at most 90 days) |
| `promo "TEXT" --hours 72` | rotating promotions | must expire; two per 10-minute cycle |
| `sponsor "TEXT" --every 5` | Yurrmom.com sponsorship | inserted every N lines |
| `performer NAME --handle Instagram:@name --next "Fri Dec 19 at Box 2" --consent "REF" --hours 48` | a performer's handles and next appearance | needs the performer's opt-in reference; must expire; handles without dots |

Options for every kind: `--from "YYYY-MM-DD HH:MM"` (start later), `--segment ID` (only while that program
segment is on air; for the future renderer integration), `--order N`. Times are show-local (New York).
`list`, `remove ID` and `expire ID` manage the lines.

## Setup (once)

A separate checkout, so the guarded installer's own checkout (`~/box2-p1`) is never switched:

```bash
git clone --branch claude/platform-phase1 --single-branch "$(git -C ~/box2-p1 remote get-url origin)" ~/box2-programming-src
```

Later updates:

```bash
git -C ~/box2-programming-src pull --ff-only
```

## Replacing the ticker lines

1. Add the lines (examples; write your own):

   ```bash
   cd ~/box2-programming-src && python3 -m tools.programming.ticker evergreen "Box 2 comedy at Canton Refinery"
   ```

   ```bash
   cd ~/box2-programming-src && python3 -m tools.programming.ticker sponsor "Box 2 is brought to you by yurrmom.com" --every 5
   ```

2. Preview exactly what would be written (reads only):

   ```bash
   cd ~/box2-programming-src && python3 -m tools.programming.ticker preview --legacy
   ```

3. Show the change without writing it:

   ```bash
   cd ~/box2-programming-src && python3 -m tools.programming.ticker apply --dry-run
   ```

4. Write it. The broadcast shows the new lines within 2 seconds:

   ```bash
   cd ~/box2-programming-src && python3 -m tools.programming.ticker apply
   ```

**PASS:** it prints `wrote N ticker lines ... (backup ...)` and the broadcast ticker shows those lines. The
seasonal greeting and the jokes are still woven in as before (`box2-stream theme classic` and
`box2-stream joke` control those, unchanged).

## Undo

```bash
cd ~/box2-programming-src && python3 -m tools.programming.ticker restore
```

This puts back the `messages` from before the last `apply` (other keys stay as they are now). Run it again to
go back one more version. Older versions are in `~/box2-programming/ticker-backups/`.

## Expiry and "tonight" lines on production

Production shows whatever `messages` holds, so a line that expires leaves the broadcast only when `apply` runs
again. Two choices, yours:

- run `apply` after any change and on show days (simple; an expired promo stays up until the next apply);
- or let a timer run it every 5 minutes. It writes only when the lines change and refuses during a guarded
  install. This adds a scheduled job on the Jetson, so it needs your go-ahead; the line for `crontab -e` is:

  ```text
  */5 * * * * cd ~/box2-programming-src && python3 -m tools.programming.ticker apply >/dev/null 2>&1
  ```

  Remove that line to stop it.

Programming lines ("TONIGHT: 9:15 PM YURRMOM ROASTS") appear only if
`~/box2-programming/program_schedule.json` exists. Use them only with the timer, or they go stale during the
night. The "NOW: ..." line comes only from the program engine's real state, after the renderer integration.
