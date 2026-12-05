# M0 — Evidence capture and preservation (owner-run, read-only)

**Purpose.** Before any deployment, record exactly what is running on the Jetson and what is in the Antigravity workspace on the Mac, so that nothing is lost and later changes can be compared against facts rather than assumptions.

**Safety.** Every step below only reads. None of them stops, restarts or reconfigures the stream, moves a camera, or contacts the NVR or Twitch. The tools write only into a new folder they create. You can run them while the stream is live.

The tools live in `tools/m0/` of this repository. You need Python 3 (already on the Jetson and on macOS).

## 1. Jetson: back up first (about 2 minutes)

Plug in a private USB disk, or use any folder you control, then run:

```bash
tar -czf ~/box2-jetson-backup-$(date +%F).tar.gz -C ~ box2-stream stage-director .config/systemd/user/box2-stream.service .config/go-librespot 2>/dev/null; ls -lh ~/box2-jetson-backup-*.tar.gz
```

This archive contains `config.json` (NVR password and Twitch key). **Keep it private** and move it to the private disk. Saved clips are in `/mnt/ssd/box2-clips/saved/`. Copy them to the same disk if you want a second copy; the tool does not touch them.

## 2. Jetson: capture evidence (about 1 minute)

Copy `tools/m0/` to the Jetson (for example with `scp -r tools/m0 <jetson>:~/box2-m0-tools`), then run:

```bash
python3 ~/box2-m0-tools/m0_capture.py
```

It prints the path of a `box2-m0-evidence-<time>.tar.gz` archive. It contains:

| File | What it holds |
| --- | --- |
| `SUMMARY.json` | Service state, desired mode, storage, journal pattern counts, module versions |
| `deployed_sha256.txt` | Hashes of every deployed program file, mapped to repository paths |
| `services.txt` | `systemctl --user status/show/cat` for the stream and Spotify Connect units |
| `config_shape.json` | `config.json` key **names** and types only, plus a few non-secret switches; never passwords or keys |
| `ticker_privacy.json` | Privacy-related switches from `ticker.json` |
| `journal_excerpt.txt`, `journal_counts.json` | Filtered service log since 2026-11-27 |
| `storage.txt` | Disk use, ring segment count and age, saved clip counts, log line counts |
| `integrity_tail.jsonl`, `tegrastats.txt` | Last 50 telemetry records; 10 s of CPU/GPU/RAM load |
| `recordings_inventory.txt` | Names, sizes and dates of top-level media files (no content) |
| `host.txt`, `versions.txt`, `git_state.txt` | OS, time zone, installed versions, any local git state |

Addresses, MAC addresses, tokens, stream keys, e-mail addresses and your account name are redacted. Please skim the files before sharing. Share only the `.tar.gz`.

## 3. Mac: preserve the Antigravity workspace (about 1 minute)

```bash
python3 tools/m0/m0_antigravity_preserve.py
```

The default workspace is `~/.gemini/antigravity/scratch/box2`; pass `--workspace <path>` if it moved. It creates `~/box2-m0-antigravity-<time>/` with:

- `private/`: a bundle of every branch and stash, uncommitted and staged patches, each stash as a patch, and the untracked files. **Keep it private.** It may contain secrets or real footage. Add `--include-ignored` to also archive git-ignored files such as a local `config.json` or media.
- `shareable/`: redacted status, log, stash list, diff statistics and a hash manifest. Safe to share.

The workspace is not modified. Git runs with `--no-optional-locks`, so even `git status` does not touch its index.

## 4. Compare what is deployed with Git

On any machine with this repository:

```bash
python3 tools/m0/drift_compare.py --deployed deployed_sha256.txt --ref origin/feature/stage-director-antigravity-kickoff
```

The report lists files that are identical, files that differ (deployed bytes not in Git), files only on the device, and files only in Git. Exit code 0 means no drift. Run it again with `shareable/worktree_sha256.txt` from the Mac to see which uncommitted Antigravity edits match the Jetson.

## 5. What M0 unblocks

| Phase 0 item | Unblocked by |
| --- | --- |
| Deployed bytes vs Git (V8), uncommitted repairs (§7) | Steps 2–4 |
| Service health, restarts, view and schedule state | `services.txt`, `SUMMARY.json`, `journal_*` |
| Recording continuity and retention | `storage.txt`, `recordings_inventory.txt` |
| Telemetry review (dark-room alarms, A/V and ASR figures) | `integrity_tail.jsonl`, `journal_excerpt.txt` |
| Time zone of the device clock (schedule correctness) | `host.txt` |
| Independent Twitch delivery | Not covered: still needs a phone check off the venue Wi-Fi (audit §14.2) |

Evidence of the tools themselves: `tools/m0/tests/test_m0_tools.py` runs the capture against a fake Jetson home with stubbed system commands. It proves that no file outside the output folder changes and that only read-only commands are issued. It also checks that the outputs contain none of the planted secrets or identifiers, and that the drift report finds a planted modified file and a planted device-only file.
