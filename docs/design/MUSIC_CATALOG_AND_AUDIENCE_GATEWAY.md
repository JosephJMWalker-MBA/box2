# Music catalog, playback interface and audience command gateway (design)

**Status:** design only. Nothing here is implemented or deployed. It is milestone MV, the first slice
of the audience gateway (M9), and it is built **after M5** (independent Director operation and
durable creative capture), by the owner's direction of 2026-12-05. Production use needs a separate
owner authorization.

**Owner directions this design follows (2026-12-05):**

- Use a provider-independent music catalog and playback interface.
- Put authorized YurrMom.com music and local audio files first.
- Spotify is not a required dependency. A subscription is not assumed to give rebroadcast rights.
- No second Spotify account. The owner listens through the stream, the chat commands or YouTube.
- The vote rules are reasonable starting defaults. They stay configurable by operating mode, command,
  subscriber privilege and moderator authority.
- Build toward one shared audience command gateway for music, camera selection, animated graphics,
  visible chat messages, advertising, performer show information and ticket promotions.

---

## 1. Principles

1. **Votes choose catalog entries, never provider tracks.** Chat picks from entries the owner has
   cleared for broadcast. A provider (local file, Spotify) only plays an entry.
2. **Clearance is recorded, not assumed.** Each entry records its rights basis and the owner's
   broadcast clearance. An entry without clearance is never offered to chat and never played by the
   vote. The software records the owner's statement. It does not decide who owns what.
3. **Local first.** Music plays with no outside service: files on the SSD, decoded by FFmpeg into the
   existing broadcast mixer. Spotify, if used, is an optional adapter. If it is missing or fails, local
   music continues.
4. **One command path.** A chat command becomes the same command an owner can type (M5 command
   layer). It is checked against the same authorities (M2) and written to the same audit log.
5. **Chat never weakens privacy or interrupts a set.** The gateway cannot change the operating mode,
   cannot open a camera or microphone, and cannot reveal a private room. During a performer's set,
   commands that change the sound or the picture wait or are refused, unless the performer chose an
   interactive set (M7/M9).
6. **Honest display.** On-screen counts are the real counts against the real threshold (AGENTS.md:
   no fake counters).
7. **Continuity first.** Any gateway, adapter or catalog failure leaves the stream running on house
   programming.

## 2. Where this starts from (current production code)

| Piece | Today | Kept or changed |
|---|---|---|
| House music | `BroadcastAudioMixer` plays a shuffled, non-repeating deck of every audio file in `music_dir` and inserts a promo from `ads_dir` every N tracks. `box2_stream.py music next` advances it (`skip_seq`). | Kept as the **local adapter**. The deck draws from eligible catalog entries instead of a folder listing, once the owner turns enforcement on (§3.4). |
| YurrMom.com files | `sync_yurrmom_previews.py` downloads 30-second **preview clips** found through the Apple iTunes Search API and the Spotify embed (532 tracks on the SSD at last report). | The owner's own **masters** replace them as the preferred source (§3.3). Preview-derived files stay playable until the owner decides (decision 13). |
| Spotify | go-librespot speaker on `127.0.0.1:3678`; `box2_radio.py` wraps `/player/next` and `/player/add_to_queue`. | Becomes an **optional adapter** (§4.3). |
| Spotify Free web player, Suno browser, ad interception, "DMCA shield" | `box2_radio.py` through the PipeWire DJ bus. | Not part of this design. The catalog never routes a vote to them. They stay as they are until the owner decides to retire them (Phase 0 decision 3), because removing them changes production. |
| Chat | None. | New gateway (§5). |

## 3. Music catalog

### 3.1 Storage and owner control

- The catalog lives in SQLite (`~/box2-stream/box2.db`), the same database as the M5 session ledger.
- The owner manages it with the installed CLI, with no development agent:

```bash
box2 music import ~/music/yurrmom-masters --rights owner_master --artist "YurrMom.Com"
```
```bash
box2 music list --uncleared
```
```bash
box2 music clear <entry-id> --note "own master and composition"
```
```bash
box2 music export catalog.csv
```

- `export` writes a spreadsheet the owner can edit. `import-csv` reads it back. Changes are shown and
  confirmed before they apply.
- Every change is written to the audit log.

### 3.2 Entry fields

| Field | Meaning |
|---|---|
| `entry_id` | Stable identity. Local files: SHA-256 of the audio bytes, so renaming a file keeps the entry and a changed file becomes a new entry. Provider tracks: the provider URI. |
| `title`, `artist`, `album`, `duration_s` | Display data. Shown on the Now Playing tab and in vote candidates. |
| `adapter` | `local` or `spotify` (more can be added). |
| `locator` | Local path relative to the music folder, or the provider URI. |
| `rights_basis` | `owner_master` (owner holds master and composition), `licensed_library`, `generated_commercial` (for example a generator plan that grants commercial use), `public_domain`, `creative_commons`, `other`, `unknown`. |
| `file_origin` | Where these bytes came from: `owner_export`, `purchased_download`, `library_download`, `third_party_preview` (for example the Apple/Spotify preview clips), `provider_stream`. Kept separate from the rights basis: owning a song and the terms attached to a particular file can differ. |
| `rights_holder`, `license_ref` | Who holds the rights and where the licence or agreement is kept (a reference only, never the document). |
| `license_expires_on` | Optional end date. An expired entry stops being eligible automatically. |
| `cleared_for_broadcast`, `cleared_by`, `cleared_at`, `clearance_note` | The owner's clearance statement. Default **not cleared**. |
| `tier` | Programming priority: 1 = authorized YurrMom.com music, 2 = other cleared local music, 3 = optional provider adapters. |
| `allowed_modes` | Operating modes the entry may play in (default STANDBY, PRIVATE and breaks in PUBLIC_STAGE). |
| `votable`, `explicit` | Whether chat may choose it; content flag for programming rules. |
| `retired_at` | Removed from rotation without deleting history. |

### 3.3 Eligibility

An entry is **eligible** to be played or offered to chat only when all of these hold:

- `cleared_for_broadcast` is true and `rights_basis` is not `unknown`;
- the licence has not expired and the entry is not retired;
- the current operating mode is in `allowed_modes`;
- for a local entry, the file exists and its hash still matches `entry_id`;
- for a provider entry, the adapter is enabled and healthy.

Rotation and vote candidates draw from tier 1 first. Lower tiers fill in only when the configured
share or the eligible set requires it.

**YurrMom.com first.** The recommended source is the owner's own full-length masters, imported as
`owner_master` / `owner_export`, tier 1. The existing preview clips are imported as
`file_origin: third_party_preview`, **not cleared** by default, and listed by
`box2 music list --uncleared`. The owner can clear them or replace them with masters (decision 13).
This design makes no claim about the terms that apply to preview files. It only records them, so
the owner can see them and decide.

### 3.4 Rollout without changing tonight's programming

| Stage | `music_catalog.enforce` | What plays | What the owner sees |
|---|---|---|---|
| A. Observe | `false` (default) | Exactly what plays today: every file in `music_dir`. | `preflight` and `box2 music status` report how many on-air files are uncleared. |
| B. Enforce | `true` (owner switch) | Only eligible entries. | Uncleared files are skipped and logged. |
| Empty set | either | The owner's `fallback` list, if any; otherwise silence under the ticker and countdown. The stream keeps running. | `music: no eligible tracks` in status and preflight. |

Votes (§6) run only against eligible entries, in either stage.

## 4. Playback interface

### 4.1 Contract

Every provider implements the same small interface. The vote engine and the owner's commands talk
only to the `PlaybackController`, never to a provider.

```python
class PlaybackAdapter(Protocol):
    name: str                                   # "local", "spotify"
    def health(self) -> AdapterHealth: ...      # available / degraded / unavailable, with a reason
    def can_play(self, entry: CatalogEntry) -> bool: ...
    def start(self, entry: CatalogEntry) -> PlayHandle: ...   # begins audio into the broadcast mixer
    def stop(self, handle: PlayHandle) -> None: ...
    def position(self, handle: PlayHandle) -> PlaybackPosition: ...  # elapsed, duration, ended?

class PlaybackController:
    def now_playing(self) -> NowPlaying: ...    # entry, adapter, started_at, position
    def set_next(self, entry_id: str, origin: CommandOrigin) -> Result: ...  # one "next" slot
    def skip(self, origin: CommandOrigin) -> Result: ...
    def pause_rotation(self, origin: CommandOrigin) -> Result: ...
```

- The controller owns the rotation deck, the single "next" slot and the switch between adapters.
- Every call carries a `CommandOrigin` (owner CLI, console, moderator, vote round) for the audit log.
- All audio reaches Twitch through the existing `BroadcastAudioMixer`, with its fades and ducking.
  No adapter writes to the encoder directly.

### 4.2 Local adapter (required, default)

It wraps today's music worker: FFmpeg decodes the file to 48 kHz stereo PCM for the mixer. It is the
only adapter needed for music, votes and skips to work.

### 4.3 Spotify adapter (optional)

- Off unless `music.adapters.spotify.enabled` is true and the go-librespot speaker answers on
  loopback.
- Plays only catalog entries with `adapter: spotify` that the owner has cleared like any other entry.
  A Premium subscription does not clear anything by itself.
- Uses the existing loopback calls (`/player/add_to_queue`, `/player/next`).
- **One account, one device.** The owner chose not to add a second account. If the owner plays
  Spotify somewhere else, the stream's Spotify playback stops. The controller notices that playback
  has stopped or that the position has not advanced for `takeover_grace_s` (default 5 s). It then
  marks the adapter degraded and continues with local music. The broadcast never goes silent waiting
  for Spotify.
- Its absence never fails `preflight`. It is reported as `INFO spotify-adapter: not configured`.

## 5. Audience command gateway

### 5.1 Pipeline

```
platform adapter ─► normalize ─► de-duplicate ─► parse ─► policy ─► rate limit ─► handler ─► command layer (M5) ─► effect
 (Twitch, or the    AudienceEvent  by message id  registry  §5.3     per user /   vote engine   same commands as   mixer, overlay,
  simulator)                                       only               command      or direct     the owner's CLI    director, ...
                                                                                                         │
                                                                     audit log ◄─────────────────────────┘
                                                                     on-screen feedback (real counts only)
```

- **AudienceEvent:** `platform`, `message_id`, `user_key`, `display_name`, `roles`, `text`,
  `received_at`.
  - `user_key` is a keyed hash of the platform user id, kept for de-duplication and audit.
  - `roles` come only from platform-verified data (Twitch badges or EventSub fields), never from
    message text.
- **Parser:** strict grammar (`!command` plus arguments from a fixed list). Unknown commands are
  ignored without a reply.
- **Simulator adapter:** feeds scripted events. All tests and dry runs use it, with no Twitch
  connection.
- **Twitch adapter:** needs an owner-created bot account and token (Phase 0 decision 8). It is enabled
  only by a separate authorization.

### 5.2 Command registry

Each command family is registered with a handler, a default policy and an on/off switch. MV builds the
music family. The others are listed so the policy model and audit format fit them from the start. They
are built in M8–M10.

| Family | Example commands | Effect, and the limits that do not depend on configuration |
|---|---|---|
| Music | `!skip`, `!1` `!2` `!3`, `!request <title>`, `!song` | Skip or choose the next **eligible** entry. `!song` only reads. |
| Camera selection | `!cam stage`, `!cam lot` | Chooses among owner-allowlisted views that the current mode already authorizes. It never opens a source, never selects a private zone and never drives the PTZ to arbitrary positions. |
| Animated graphics | `!nuts`, ... | Effect registry (M8): intensity, duration and cooldown. No more than three flashes per second. Placed clear of the performer's face and the captions. |
| Visible chat messages | `!say <text>` or highlighted messages | Moderation queue, length limit, links removed, block list, expiry. A user can opt out of having their messages shown. |
| Advertising | `!sponsor` | Shows the current house or sponsor card from the ad library (M10), labelled paid or house. Chat cannot buy or schedule ads. |
| Performer show information | `!who`, `!comic` | The current performer's card only from verified booking data and with the performer's permission (M7). Never in PRIVATE. |
| Ticket promotions | `!tickets` | Promotion card from verified booking or ticket data. Never shows invented availability. |

### 5.3 Policy model

The policy is evaluated in a fixed order. Each layer can only narrow what the layer above allows.

1. **Invariants (code, not configuration).** The rules in §1 items 4–6 and the "limits that do not
   depend on configuration" column above.
2. **Gateway master switch.** `gateway.enabled`, plus the owner's kill switch (§5.5).
3. **Operating mode.** Per command family and per command: `allow`, `deny` or `defer_during_set`.
4. **Command.** Enabled, vote rules, cooldowns.
5. **Role.** What each verified role may do.

Roles, lowest to highest: `viewer`, `subscriber`, `vip`, `moderator`, `broadcaster`. Each command's
`roles` table says what a role may do: `none`, `vote`, `direct` (act without a vote), `veto`,
`force`, `pause`.

**Subscriber privilege** (configurable, default none beyond a viewer):

- `vote_weight` (default 1, so a majority stays a majority of people);
- a shorter `per_user_cooldown_s`;
- access to subscriber-only commands.

**Moderator authority** (default):

- veto an open round;
- force-skip;
- pause a command or the whole gateway for N minutes;
- clear the request queue.

Each moderator action is audited with the moderator's `user_key`. The broadcaster can do everything a
moderator can, plus change configuration through the owner CLI.

### 5.4 Example configuration (`config.json`, initial defaults)

```json
"gateway": {
  "enabled": false,
  "platforms": {"twitch": {"enabled": false, "channel": "cantonrefinery"}},
  "active_chatter_window_s": 600,
  "ignore_accounts": ["<bot account names>"],
  "commands": {
    "music.skip": {
      "enabled": true,
      "modes": {"STANDBY": "allow", "PRIVATE": "allow", "PUBLIC_STAGE": "defer_during_set",
                "PUBLIC_REHEARSAL": "deny", "OFF": "deny"},
      "roles": {"viewer": ["vote"], "subscriber": ["vote"], "vip": ["vote"],
                "moderator": ["vote", "veto", "force"], "broadcaster": ["vote", "veto", "force"]},
      "vote": {"threshold": "majority_of_active", "min_votes": 2, "window_s": 60,
               "max_passes_per_track": 1, "cooldown_s": 120, "subscriber_weight": 1},
      "rate": {"per_user_cooldown_s": 10}
    },
    "music.next": {
      "enabled": true,
      "modes": {"STANDBY": "allow", "PRIVATE": "allow", "PUBLIC_STAGE": "defer_during_set",
                "PUBLIC_REHEARSAL": "deny", "OFF": "deny"},
      "roles": {"viewer": ["vote"], "subscriber": ["vote"], "vip": ["vote"],
                "moderator": ["vote", "veto"], "broadcaster": ["vote", "veto", "direct"]},
      "vote": {"candidates": 3, "close_before_end_s": 20, "no_repeat_within": 20,
               "tie_break": "earliest_leader", "subscriber_weight": 1}
    },
    "music.request": {"enabled": false},
    "music.song": {"enabled": true}
  }
}
```

The gateway ships **off**. A bad policy file disables the gateway (fail closed) and `preflight`
reports it; the stream is not affected.

### 5.5 Kill switch

```bash
box2 gateway off
```
```bash
box2 gateway command music.skip off
```

- It works without the gateway or Twitch, through the same state file the service already polls. It
  takes effect within half a second.
- It is audited, and the setting survives a restart.

## 6. Music vote rules (initial defaults)

### Skip

- **Who counts.** Active chatters are unique accounts that sent a message in the last
  `active_chatter_window_s` (600 s), not counting `ignore_accounts` and known bots.
- **When it passes.** The skip passes when the weighted votes are more than half the active chatters
  and at least `min_votes` (2), within `window_s` (60 s) of the first vote.
- **Limits.** One pass per track and a `cooldown_s` after a pass. With one person in chat, `min_votes`
  2 stops a single viewer skipping everything. Set it to 1 to allow that.

### Next song

- While a track plays, the overlay shows `candidates` (3) eligible entries, not recently played,
  drawn from tier 1 first. Chat votes `!1`, `!2` or `!3`.
- The round closes `close_before_end_s` (20 s) before the track ends. The most votes wins.
- A tie goes to the entry that reached the leading count first. With no votes, the normal rotation
  continues.

### Applies to both

- **One vote per account per round.** A later vote from the same account replaces the earlier one.
- **The on-screen tally** shows the real count against the real threshold, recomputed as chatters
  come and go, for example `SKIP 3 / needs 5 · 41 s`.
- **Audit.** Each round's opening, each vote (as `user_key`), the result with counts, threshold and
  active chatters, and the action taken. Retention is configurable (Phase 0 decision 4). Chat text is
  not stored beyond the command.

## 7. Failure behaviour

| Failure | Result |
|---|---|
| Twitch disconnects | Rounds in progress close with no action; rotation continues; status shows the gateway offline. |
| Spotify unavailable or taken over by another device | Adapter degraded; local music continues within `takeover_grace_s`. |
| No eligible entries | Fallback list, else silence under the ticker; stream keeps running (§3.4). |
| File changed or missing | Entry ineligible until re-imported; logged. |
| Policy file invalid | Gateway disabled; `preflight` FAIL line for the gateway only. |
| Mode changes to a protected state mid-round | Round cancelled with no action; audited. |

## 8. Acceptance tests (no Twitch connection, all in CI)

1. Skip majority arithmetic, `min_votes`, window and cooldown, with weights.
2. One vote per account. Duplicate message ids ignored. Role claims written in message text are
   ignored.
3. Policy matrix: every command × mode × role resolves as configured. Each layer only narrows.
4. Invariants hold under any configuration:
   - the gateway cannot change the mode or an authority;
   - camera selection never opens a source or selects a private zone;
   - commands that change sound or picture are deferred or denied during a set.
5. Eligibility: uncleared, `unknown`, expired, retired, hash-mismatched and wrong-mode entries are
   never offered and never played.
6. Spotify absent → no error and local music plays. Spotify present → only cleared entries are
   queued. Simulated takeover → local music within `takeover_grace_s`.
7. A mock player receives exactly one `skip` or `set_next` per decided round.
8. The on-screen tally equals the audit ledger for every frame of a simulated round.
9. Kill switch takes effect within 0.5 s and survives a restart.
10. Observe stage plays exactly what today's folder rotation plays. Enforce stage plays only eligible
    entries.
11. Dry run with the simulator: overlay tally rendered, audio continuous across a vote-driven skip
    (largest output gap measured, as in the M2 evidence).

## 9. Build order

| Step | Contents | Changes production behaviour? |
|---|---|---|
| MV-a | Catalog (SQLite), import/clear/list/export CLI, eligibility, observe-stage reporting in `preflight` and `status` | No |
| MV-b | `PlaybackController` and local adapter behind the existing mixer; `music_catalog.enforce` switch | Only when the owner turns enforcement on |
| MV-c | Gateway core, simulator, policy, vote engine, kill switch, on-screen tally in dry run | No (gateway off) |
| MV-d | Twitch adapter (bot account, decision 8) | Only with a separate authorization |
| MV-e | Optional Spotify adapter | Only if the owner enables it |
| Later | Camera selection, graphics, visible chat, advertising, performer information, ticket promotions (M8–M10) | Each separately authorized |

MV-a and MV-c depend on the M5 command layer and audit, and on the M2 authorities that are already
built.

## 10. Owner decisions still open

1. Which tracks to clear for broadcast. Whether the preview-clip files stay or are replaced by masters
   (Phase 0 decision 13).
2. Starting vote values, and whether subscribers get any extra weight or commands (decision 14).
3. Twitch bot account and token (decision 8).
4. Retention for vote audits (decision 4).
5. Whether to retire the Spotify Free web player, Suno browser and ad-interception path (decision 3).
