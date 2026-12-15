# Hazard remedies (H1, H2, H4)

Small owner-run tools for hazards recorded in `docs/audit/P1_BROADCAST_RELIABILITY_EVIDENCE_2026-12-08.md`. Each one
is reversible, runs only outside 20:30–02:30 New York on a network-synchronized clock, and changes nothing in the
pinned installer, the hotfix or the broadcast service. The design and status are in
`docs/design/MAINTENANCE_AND_HAZARDS.md`.

| File | Hazard | What it does |
|---|---|---|
| `legacy_rollback.py` | H1: the installer leaves an unguarded `ROLLBACK.sh` in every backup folder | `scan` lists them and changes nothing. `quarantine --yes` keeps each original byte for byte as `ROLLBACK.sh.unguarded` (read-only) and puts a script in its place that refuses (exit 64) and names the guarded command. `restore --yes` puts every original back after checking nothing was changed. |
| `offpeak.py` | H2 and H4: heavy evidence jobs (decoding recordings, NVR downloads) competing with the show | `run [--deadline HH:MM] [--minutes N] -- COMMAND` starts the command only off-peak, at the lowest CPU and disk priority, and stops it at the deadline (default 20:15) with exit 75, reported as INCOMPLETE. |
| `window.py` | shared | The protected window and the clock check, the same rule as `tools/deploy/p1_install.py`. |

## Use

From the checkout (`~/box2-programming-src`, on this branch). Read-only first:

```bash
cd ~/box2-programming-src && python3 -m tools.hazards.legacy_rollback scan
```

Then, outside the window and when no guarded install is in progress (before CP0, or after CP9 or a rollback):

```bash
cd ~/box2-programming-src && python3 -m tools.hazards.legacy_rollback quarantine --yes
```

Run `quarantine` again after each accepted install: the installer writes a new unguarded script every time.
To undo it:

```bash
cd ~/box2-programming-src && python3 -m tools.hazards.legacy_rollback restore --yes
```

An evidence job off-peak, for example a capture that copies recordings, estimated at 40 minutes:

```bash
cd ~/box2-programming-src && python3 -m tools.hazards.offpeak run --minutes 40 -- python3 ~/box2-p1/tools/m0/p1_broadcast_capture.py --copy-media
```

Exit codes: `legacy_rollback scan` exits 1 when an unguarded script remains. Both tools exit 3 when they refuse
(nothing changed or started) and 2 when a change failed and was undone; `offpeak` otherwise returns the command's
own exit status, or 75 when the deadline stopped it.

## Limits

* `offpeak` sets no bandwidth limit. An NVR download over the venue's internet connection still competes with the
  broadcast upload; download on the venue's own network.
* Neither tool can tell whether a guarded install is in progress; the runbook step says when to run them.
* The installer's guarded rollback never runs `ROLLBACK.sh` and reads only the program files from a backup folder,
  so the replacement script and the saved original do not change what it restores.
