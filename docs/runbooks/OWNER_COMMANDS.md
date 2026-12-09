# BOX2 owner command reference (M5)

This is the complete set of commands for running BOX2 at the Jetson. You do not need a development agent,
this repository's history or any other document to use it.

**Status.** These commands belong to the M5 version on branch `claude/practical-gates-mq8k03`.
The Jetson runs them only after that version has been installed (`DEPLOYMENT_M5.md`), and installing it
needs your separate authorization. Until then the Jetson keeps its current version. That version has no
private rehearsal, sessions or Director Console.

**How this page is checked.** `tools/jetson/tests/test_owner_commands_doc.py` reads this file and does
the following:

1. It installs the program into a temporary home with `install_service.sh`.
2. It runs every command marked as runnable, in the order shown, as `python3 ~/box2-stream/box2_stream.py …`.
3. It checks that each command succeeds, or that it refuses when this page says it refuses.

Commands that need the real camera, a person or a network (the console server, SSH, copying files off
the device) are checked for spelling against the program's command list instead. The test does not show
that the camera records. The capture tests and `capture-selftest` show that.

---

## 0. Before you start

Log in to the Jetson (keyboard or SSH). Every command on this page is written as `box2-stream <command>`.
It stands for:

```
python3 ~/box2-stream/box2_stream.py <command>
```

To type the short form, add the short name once. This is optional and only changes your own shell:

<!-- verify: syntax -->
```bash
echo "alias box2-stream='python3 ~/box2-stream/box2_stream.py'" >> ~/.bashrc && source ~/.bashrc
```

**Rules every command follows:**

- **Exit status 0 means done.** Status `2` means refused, and the message starts with `Refused:` and
  says why. **A refused command changes nothing.**
- A change takes effect within about half a second. The stream does not drop.
- Every change is written to `~/box2-stream/audit.jsonl` with the time and the command.
- No command prints a password, stream key or network address.

## 1. The short card

| You want to… | Command |
|---|---|
| see what is on air and what is allowed | `box2-stream mode` |
| rehearse **without** going on air | `box2-stream rehearse --private 45 --title "new closer"` |
| stop that rehearsal and keep it | `box2-stream finish` |
| stop it and throw it away | `box2-stream cancel` |
| rehearse **on air** | `box2-stream rehearse --public 30` |
| record a public set | `box2-stream record start` … `box2-stream record stop` |
| get back to the wall sign, whatever is happening | `box2-stream restore-standby` |
| follow the nightly schedule again | `box2-stream auto` |
| nothing from the room at all, now | `box2-stream private` |
| read what was said | `box2-stream transcript last` |
| find a line | `box2-stream search airline food` |
| take a session off the device | `box2-stream export ID --zip` |
| keep the last half hour of the broadcast | `box2-stream preserve 30` |
| prepare a reading, talk or news program | `box2-stream profile select scripture` (`PROGRAMMING_PROFILES.md`) |
| compare a recording with the text you read | `box2-stream reading ID feedback` (`PROGRAMMING_PROFILES.md`) |
| see or steer what runs between shows (layouts, ChessHeat) | `box2-stream layout status` (`ADAPTIVE_LAYOUTS.md`) |
| check that tonight's show will start, or start it yourself | `box2-stream show status` (`SHOW_START.md`) |
| the broadcast buffers or the sound is choppy | preserve and measure first: `BROADCAST_RELIABILITY.md` §1 |
| check that the P1 hotfix can be installed (read-only, changes nothing) | `python3 ~/box2-p1/tools/deploy/p1_install.py diagnose` |
| install, check or roll back the P1 broadcast hotfix | `P1_INSTALL_DAY.md`, one checkpoint at a time; where you are: `python3 ~/box2-p1/tools/deploy/p1_install.py checkpoints`; the broadcast at any time: `python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py status` |
| check the recording after a P1 test (from 2:30 AM) | `python3 ~/box2-p1/tools/m0/p1_endurance_monitor.py analyse-ring ~/box2-p1-endurance-<UTC>` (`P1_INSTALL_DAY.md`, CP9a) |

`ID` is a session id such as `20261205-214501-pr-3f9a`. Instead of the full id you can type any part of
it that matches only one session (`3f9a`), or `last` for the newest session with something recorded in it.

## 2. What is happening now

<!-- verify: run -->
```bash
box2-stream mode
```
Shows the following:

- the operating mode (`standby`, `private`, `private_rehearsal`, `public_stage`, `public_rehearsal`,
  `off`) and why it is in force;
- what the mode allows: `room_video`, `room_audio`, `session_capture`, `session_transcription` and others;
- what is on air;
- the active session, and whether it is recording;
- the next live window;
- the free disk space for sessions.

<!-- verify: run -->
```bash
box2-stream session
```
One line about the active rehearsal or recording: `RECORDING` or `NOT RECORDING`, time elapsed, time
left, minutes recorded, and the transcript state. It also says what is on air: `house programming only`
during a private rehearsal.

<!-- verify: run -->
```bash
box2-stream status
```
The stream service's own report: live or not, the view, the audio mix and the clip buffer.

<!-- verify: run -->
```bash
box2-stream audit 20
```
The last 20 audit entries: mode changes, permission changes, every command, and every session start and
end.

## 3. Operating modes

| Mode | Started by | On air | Room camera and microphone used for |
|---|---|---|---|
| **Standby** | `auto` outside 9 PM–2 AM, `standby` | wall sign, music, ticker, overlays | camera framed on the wall sign; microphone off |
| **Private room** | `private` | BOX 2 card, music, ticker | nothing: neither is opened |
| **Private rehearsal** | `rehearse --private` | BOX 2 card, music, ticker, as in the private room | recording and transcription **on this device only** |
| **Public stage** | `auto` 9 PM–2 AM, `stage`, `showtime` | stage camera and microphone | broadcast; recording only with `record start` |
| **Public rehearsal** | `rehearse --public` | stage camera and microphone | broadcast; recording only with `record start` |
| **Off** | `off` | nothing | nothing |

Full detail: `docs/runbooks/OPERATING_MODES.md`.

<!-- verify: run -->
```bash
box2-stream auto
```
Follow the schedule: the public stage from 9 PM to 2 AM (New York time), standby otherwise.

<!-- verify: run -->
```bash
box2-stream standby
```
House programming now, until `auto`.

<!-- verify: run -->
```bash
box2-stream private
```
Stop using the room camera and microphone now. Music, ticker and the parking-lot picture stay on air.
Private mode never ends on a timer.

**The service does not control the NVR.** If the NVR, a camera's SD card or a cloud plan records the
room by itself, it keeps recording. Check those in the Reolink app, then record that you checked:

<!-- verify: run -->
```bash
box2-stream nvr-ack
```

<!-- verify: run -->
```bash
box2-stream stage
```
Public stage now, until `auto`. `box2-stream showtime` does the same and turns the music on.

<!-- verify: run -->
```bash
box2-stream select left
```
When two people are framed, the camera holds a wide shot until you choose `left`, `right`, `center` or
`largest`. The choice applies once.

<!-- verify: run -->
```bash
box2-stream off
box2-stream on
```
`off` stops the stream. `on` starts it again and follows the schedule.

## 4. Private rehearsal (recorded here, never broadcast)

<!-- verify: run -->
```bash
box2-stream rehearse --private 45 --title "new closer"
```

- The stage camera's picture and sound are recorded **on this device only**, and transcribed.
- Twitch shows house programming: the BOX 2 card, music and ticker. **Nothing from the room goes on air.**
- The rehearsal ends after 45 minutes. Without a number it lasts 60 minutes; the most is 240.
- When the time is up, the recording is finished and kept, and standby returns by itself.

The command refuses, and changes nothing, in these cases:

- a rehearsal or recording is already running;
- the stream is `off`;
- private rehearsal is switched off in `config.json`;
- there is not enough disk space (4 GB by default).

If the stream service is not running, the command says so: the request stands, and recording starts when
the service runs.

<!-- verify: refuses -->
```bash
box2-stream rehearse 30
```
**Refused on purpose.** A bare `rehearse` does not say whether you mean on air or not, so nothing happens.
Always write `--private` or `--public`.

**While it runs:**

<!-- verify: run -->
```bash
box2-stream session
```

**End it and keep it:**

<!-- verify: run -->
```bash
box2-stream finish
```
After a private rehearsal, standby goes on air. To go somewhere else, use `--then auto` (the schedule) or
`--then private` (the private room):

<!-- verify: syntax -->
```bash
box2-stream finish --then private
```

**Keep it for good:**

- A finished session stays until you delete it, but marking it saved protects it from `sessions purge`.
- With no ID, `save` saves the newest finished session.

<!-- verify: run -->
```bash
box2-stream save --title "new closer, take 2" --note "tag lands better slower"
```

**Someone else's material.** A guest's rehearsal is only recorded with a consent reference: the number of
a signed form, for example. The reference stays on this device and is never exported.

<!-- verify: run -->
```bash
box2-stream rehearse --private 30 --guest-consent "form 2026-12-05 #3" --title "guest: Sam"
```

**Throw it away instead:**

<!-- verify: run -->
```bash
box2-stream cancel
```
Cancel ends the rehearsal and marks it cancelled. The service removes it, media included, once 24 hours
have passed. Until then you can bring it back:

<!-- verify: syntax -->
```bash
box2-stream sessions restore 20261205-214501-pr-3f9a
```

**Any mode command ends a private rehearsal.** `stage`, `standby`, `private`, `auto` and
`rehearse --public` all end it first, and keep its recording.

## 5. Public rehearsal and public recording

<!-- verify: run -->
```bash
box2-stream rehearse --public 30
```
**On air.** The stage camera and microphone go to Twitch for 30 minutes (background music quiet), then the
schedule resumes. End it early with `box2-stream auto`.

<!-- verify: run -->
```bash
box2-stream record start --title "late show"
```
<!-- verify: run -->
```bash
box2-stream record stop
```

- `record start` records the stage camera's own picture and sound, without overlays, as a
  public-performance session on this device.
- It works only in a public mode. When the public mode ends (2 AM, `standby`, `private`, and so on), the
  recording stops and is kept.

## 6. Back to standby, and the schedule

<!-- verify: run -->
```bash
box2-stream restore-standby
```
This ends whatever is running: a private rehearsal, a public recording, a manual stage or a public
rehearsal. Recordings are kept. Then it puts standby on air. **Use it whenever you are unsure.**

<!-- verify: refuses -->
```bash
box2-stream record start
```
Refused in standby. Nothing from the room is on air, so there is nothing public to record. Use
`rehearse --private`.

<!-- verify: run -->
```bash
box2-stream auto
```
Back to the schedule: 9 PM to 2 AM public stage on show nights, standby otherwise. The nights, times and
exceptions are in `config.json` (`show_schedule`). See `OPERATING_MODES.md`, "Schedule".

## 7. Reviewing sessions

<!-- verify: run -->
```bash
box2-stream sessions
box2-stream sessions --all
```

- `sessions` lists the sessions, newest first, with their state, length and transcript state.
- `--all` also lists cancelled ones, and failed ones (nothing was recorded; `sessions show ID` says why).

<!-- verify: run -->
```bash
box2-stream sessions show last
```
The full record: segments with their offsets and hashes, transcript runs, events (gaps, disk, errors)
and highlights. Add `--json` for the raw data.

**The two transcript layers** are kept apart:

- **Original:** what the speech recognizer produced, exactly. It is never edited.
- **Filtered:** the same lines passed through the public caption filter.

<!-- verify: run -->
```bash
box2-stream transcript last
box2-stream transcript last --format srt
box2-stream transcript last --filtered
```

- Each line of the plain format is `[m:ss] text`, timed from the start of the session.
- `--format srt` or `--format vtt` gives a subtitle file. `--format jsonl` gives the raw observations,
  original layer only.

<!-- verify: run -->
```bash
box2-stream search airline food
```
Searches the original transcripts of every session. Each hit is printed as `ID  m:ss  text`.

<!-- verify: run -->
```bash
box2-stream highlight last 0:15 0:42 "airline food tag" --note "slow down here"
box2-stream highlights last
```
Highlights are your own marks. They never change a transcript. Remove one with
`box2-stream highlight last --remove 1`.

**Transcription** runs by itself, at low priority and one session at a time: while a session records,
and after it ends. To run it again by hand:

<!-- verify: syntax -->
```bash
box2-stream transcribe last
box2-stream transcribe last --retry-failed
```

- `--retry-failed` tries again the segments that failed.
- Each run adds new original rows. It never replaces earlier ones.
- The transcript state can be:

| State | Meaning |
|---|---|
| `pending` | not run yet |
| `running` | in progress |
| `complete` | done |
| `partial` | some segments failed |
| `failed` | every segment failed |
| `unavailable` | no speech model on this device, or transcription switched off |
| `none` | nothing to transcribe |
| `disabled` | transcription was switched off when the session started |

**In a browser:** the Director Console (section 10) shows the same sessions. It also plays the media with
the transcript beside it, and clicking a line jumps to it.

## 8. Taking a session off the device (export)

<!-- verify: run -->
```bash
box2-stream export 20261205-214501-pr-3f9a --dest ~/box2-exports
box2-stream verify-export ~/box2-exports/20261205-214501-pr-3f9a
```

- `export` writes one folder: the media, both transcript layers (as text, SRT, VTT and JSON lines), the
  highlights, the events and a manifest. A `SHA256SUMS` file covers all of them.
- `--zip` delivers the same folder as a single `<ID>.zip` file instead. `--no-media` leaves the video out.
- An earlier export is never overwritten: the next export of the same session is named `<ID>-2`.
- Without `--dest` the folder goes next to the sessions folder: `/mnt/ssd/box2-exports` on the Jetson.
- `verify-export` checks every file again.
- A program session's export also has its practice feedback. A text you attached for reading practice, and
  the program's private notes, are added only with `--include-reference` and `--include-private`
  (`PROGRAMMING_PROFILES.md`, section 7).

The format is described in `docs/design/SESSION_EXPORT_FORMAT.md`. Any program can read it, and BOX2 is
not needed to open it.

<!-- verify: run -->
```bash
box2-stream export 20261205-214501-pr-3f9a --dest ~/box2-exports --zip --no-media
```

To check a copy on another computer, then copy it there from that computer:

<!-- verify: syntax -->
```bash
cd 20261205-214501-pr-3f9a && sha256sum -c SHA256SUMS
```
<!-- verify: syntax -->
```bash
scp -r jetson:/mnt/ssd/box2-exports/20261205-214501-pr-3f9a ~/Desktop/
```

An export records when this device captured the media. It does **not** prove who wrote the material, that
this was its first performance, or that anyone copied it.

## 9. Keeping earlier material (preservation)

The broadcast ring buffer keeps roughly the last 12 hours of what went on air, then overwrites it. To
keep part of it as a session that never expires:

<!-- verify: run -->
```bash
box2-stream preserve 30 --title "Friday late set"
```

- This keeps the last 30 minutes. For an earlier window, add `--ending-minutes-ago`. For example,
  `preserve 20 --ending-minutes-ago 90` keeps 20 minutes that ended an hour and a half ago.
- The ring holds **the broadcast**: the picture and sound that were on air, with overlays. It never holds
  private-room or private-rehearsal media, because none of that goes on air.
- The session records which modes were on air during the window, taken from the audit log.
- If the window starts before the audit log does (for example, just after the first M5 installation),
  the command refuses. Add `--accept-unaudited` only if you know that window was authorized. That
  confirmation is recorded.

<!-- verify: run -->
```bash
box2-stream import-clips
```
Registers the clips saved earlier with `box2-stream clip` as sessions, so they can be searched, reviewed
and exported. The files stay where they are, unchanged. A clip's `.srt` captions become its filtered
layer.

## 10. The Director Console (phone or laptop)

The console is a web page for the same controls:

- the mode, the session timers, and recording and transcription status;
- start, finish, save and cancel a rehearsal;
- return to standby or to the schedule;
- the session archive, with playback, transcript, search, highlights and export.

It needs a password. Only one person signs in, as `owner`.

**Set or change the password** (at least 10 characters). Changing it signs out every browser:

<!-- verify: syntax -->
```bash
box2-stream console-password
```

**Run it.** By default it listens only on the Jetson itself (`127.0.0.1:8765`). Stop it with Ctrl-C.

<!-- verify: syntax -->
```bash
box2-stream console
```

**Reach it from a laptop** without opening anything to the network. Use an SSH tunnel, then open
`http://localhost:8765/` on the laptop:

<!-- verify: syntax -->
```bash
ssh -L 8765:127.0.0.1:8765 jetson
```

**Reach it from a phone on the venue network.** This needs an encrypted connection. Make a certificate once:

<!-- verify: syntax -->
```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=box2-console" -keyout ~/box2-stream/console-key.pem -out ~/box2-stream/console-cert.pem && chmod 600 ~/box2-stream/console-key.pem
```

Then add this to `~/box2-stream/config.json`:

```json
"console": {"bind": "0.0.0.0", "port": 8765,
            "tls_cert": "~/box2-stream/console-cert.pem", "tls_key": "~/box2-stream/console-key.pem"}
```

- Open `https://<the Jetson's address>:8765/`. The phone warns once about the self-made certificate.
- Reaching it by a name other than its address or the Jetson's own hostname? Add that name to
  `"allowed_hosts"`.
- The console refuses to listen on the network without a certificate, unless you set
  `"allow_insecure_lan": true`. That sends the password unencrypted.

**Behaviour you should know:**

- Five wrong passwords from one address lock that address out for 15 minutes.
- A sign-in ends after 30 minutes idle or 12 hours in all.
- Restarting the console signs everyone out.

**Keep it running after you log out (optional).** `install_service.sh` copies
`~/box2-stream/box2-console.service` but never enables it. Enabling it is your decision:

<!-- verify: syntax -->
```bash
cp ~/box2-stream/box2-console.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now box2-console.service
```

### Remote commands: the website, Twitch and agents (the gateway)

The CLI, the console, and later the website admin, Twitch moderators and conversational agents all send
commands through one gateway on the Jetson. It applies the same rules to each. The website and chat only
*ask*: the Jetson decides, and the stream service enforces.

- **Remote sources ship off.** They are on only when `config.json` says
  `"gateway": {"sources": {"website": {"enabled": true}}}` (or `twitch`, or `agent`).
- **By default the website may only reduce what the room shows.** It can read the status, switch to
  standby or private, finish or cancel a session (kept or cancelled, never deleted), and clear cues.
- **A Twitch moderator can never get capture, public visibility or private recording from their role.**
  By default a moderator can read the status and clear cues.
- **Sensitive capabilities need a named grant from you.** These are `view.public`, `view.auto`,
  `stream.on`, `capture.private` and `capture.public`. A grant can have an expiry, and you can revoke
  it at any time.
- **Commands that put the stage on air need a confirmation** from every source but the CLI.
- **Twitch accounts are identified by their numeric user id,** for example `twitch:41234`. A refused
  attempt appears in `box2-stream audit` with the account's display name.
- **There are no remote commands for anything else:** no shell, camera movement, settings, firmware or
  deletion.

<!-- verify: run -->
```bash
box2-stream gateway
box2-stream gateway capabilities
box2-stream gateway try twitch:41234 --roles moderator "!b2 stage confirm"
```
These show:

- what is on, and the grants;
- what each capability allows;
- whether a command would be allowed, without running it.

<!-- verify: run -->
```bash
box2-stream gateway grant twitch:41234 view.safe --hours 6 --note "Friday host"
box2-stream gateway grants
box2-stream gateway revoke twitch:41234
```

**Pause every remote source at once.** This needs neither the website nor Twitch, survives a restart, and
never affects the CLI or the console:

<!-- verify: run -->
```bash
box2-stream gateway off
box2-stream gateway on
```
`--source twitch` or `--command view.private` pauses one source or one command.

### The website link (Director page on the booking site)

The Jetson can poll the website admin **outbound**, so the host can use the Director page from anywhere.
Nothing on the Jetson listens for the website. The website shows only what the Jetson reports, and every
command it queues still passes the gateway above.

<!-- verify: run -->
```bash
box2-stream link
box2-stream link key list
```
These show whether the link is on, which key it uses, the last contact, and the last error.

To set it up, outside show hours:

<!-- verify: run -->
```bash
box2-stream link key new
```

1. Run the command above. It prints a secret **once** and keeps it in `~/box2-stream/link_secret.json`
   (mode 600). The secret goes into the website's private configuration (`web/director/INSTALL.md`). Never
   put it in chat or email.
2. In `config.json`, set `"link": {"enabled": true, "url": "https://box2.yurrmom.com/director/api/poll"}` and
   `"gateway": {"sources": {"website": {"enabled": true}}}`.
3. Test one round trip, then keep it running:

<!-- verify: syntax -->
```bash
box2-stream link once
cp ~/box2-stream/box2-link.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now box2-link.service
```

- `link once` prints `OK` or `NOT CONNECTED`, with the reason.
- Commands queued on the website expire after 90 seconds if the Jetson does not fetch them. They are never
  executed late.
- `box2-stream link key revoke k1` stops a leaked or old key at once. Remove it from the website too.
- `box2-stream gateway off --source website` pauses the website without touching the link or the key.

### The broadcast ticker: messages, themes and the performer's name

What the header, ticker, countdown and lower third show now follows the operating mode and the stage:

- **Standby, private and private rehearsal look exactly alike on air.** The ticker runs your house messages
  and jokes, and the countdown runs to the next real show. Nothing on air says "on stage", "private",
  "rehearsal" or anyone's name.
- **Public stage, performer checked in** (V5): the ticker leads with `NOW ON STAGE` and `UP NEXT`, and a
  lower third above the captions shows the performer's approved name and the set time. It never covers
  the captions, the header or the camera picture-in-picture; if it cannot fit, it is not drawn.
- **Public stage, nobody on:** `BETWEEN SETS`, who is up next (only if they opted in) and promos.
- **Old "NOW ON STAGE" or "UP NEXT" lines in `ticker.json` are no longer shown.** Only the stage manager's
  real data may say that.
- **Seasonal themes retire on their own.** Black Friday runs from the week before Thanksgiving through
  Cyber Monday; Thanksgiving from November 1 through the Sunday after. Their jokes and greeting leave with
  them. To keep a theme longer, or to end it sooner, put `"seasonal_theme_until": "YYYY-MM-DD"` in
  `ticker.json`.

Your own ticker messages always expire, and run in order (lowest `--order` first):

<!-- verify: run -->
```bash
box2-stream message add "Book your 10 minutes at box2.yurrmom.com" --phase house --hours 48
box2-stream message list
box2-stream message preview --phase house
box2-stream message preview --phase live --performer "Sample Comic" --next "Next Comic"
box2-stream message remove 1
```

- `--phase` is `all` (the default), `house` (standby and private alike), `live` or `between`.
- `--from "2026-12-11 18:00" --until "2026-12-12 02:00"` gives a window in show-local time instead of
  `--hours`.
- Text must be one line of at most 140 characters. Links may only point to `box2.yurrmom.com`,
  `yurrmom.com` or `twitch.tv` (change the list with `"presentation": {"link_domains": [...]}` in
  `config.json`). Anything else is refused with the reason.
- The audit log records who added or removed a message, never its text.
- The website's Director page has the same two commands once you grant `message.post`
  (`box2-stream gateway grant website:host message.post --hours 12`).
- `"presentation": {"show_allotted": false}` hides the allotted time on the lower third.

A still picture of a phase, for checking before a show. It is written to a new file and nothing goes on
air:

<!-- verify: syntax -->
```bash
box2-stream message preview --phase live --performer "Sample Comic" --png ~/preview-live.png
```

### Programs: readings, talks and news (programming profiles)

Stand-up is the default and the nightly show is unchanged. For a Scripture or literary reading, a book club,
speech practice, a public address or news, choose a profile, type its details, preview it, then practise it
privately or put it on air. The program has its own badge, colours, ticker, quiet sound and still camera, and
it never changes whether the room is on air. Everything is on its own page, `PROGRAMMING_PROFILES.md`, which
is checked the same way as this one.

### Between shows: adaptive layouts and ChessHeat

What runs on Twitch between shows can rotate through the house sign, ChessHeat Live (real ChessHeat records
only), Chess & Chill and validated position studies. It runs only in house programming, never during a set or
reading, and it is off until you enable it. Hold, skip, rotate, preview and edit the program guide from the
console's **House programming** card or with `box2-stream layout ...` and `box2-stream guide ...`. Everything
is on its own page, `ADAPTIVE_LAYOUTS.md`, which is checked the same way as this one.

### The stage manager: line-up, set timer and performer cues

The stage manager runs inside the stream service. The console's **Stage** card, the website's Director page
(once granted), Twitch moderators (once granted) and these commands all reach it through the same gateway.
(`box2-stream stage` is unchanged: it still puts the stage on air.)

<!-- verify: run -->
```bash
box2-stream lineup
box2-stream lineup status --json
```
These show the set timer, the line-up counts, and the cue state (light, chimes, actuator, faults).

During a show:

<!-- verify: syntax -->
```bash
box2-stream lineup add "Sample Comic" --minutes 10
box2-stream lineup checkin w1
box2-stream lineup start
box2-stream timer extend 2
box2-stream lineup advance
box2-stream cue clear
```

- **Check-in** puts a booking (or a walk-up, `w1`, `w2`, ...) in tonight's line-up. A walk-up's name is
  shown on air only if you type it, so leave it out if they did not agree.
- **`lineup start`** calls up the next checked-in performer and arms the timer. The timer then starts by
  itself once someone has been tracked on stage for 3 seconds **and** there has been a second of speech on
  the stage microphone. Nobody is identified; it is presence and voice activity only. Without an
  authorized microphone, start it yourself with `box2-stream timer start`.
- **The timer never resets on pauses.** Walking into the crowd or a long silence does not stop it. Out of
  frame for 45 seconds ends the set, frozen at the moment they were last seen; `timer start` within
  5 minutes resumes it without losing time.
- `lineup advance` ends the set and arms the next performer. With someone armed but not started, it moves
  them to the back of the line. `lineup noshow` skips the next performer. `lineup remove REF` takes someone
  out (a cancellation) and, if they are on stage, ends the set and clears the cues at once.
- **Cues** (bounded, and never a siren or rapid flashing):
  - a 3-second spotlight pulse at every 5-minute mark;
  - a steady wrap-up light from 1 minute before time, for at most 2 minutes;
  - when time is up **and** the next performer is checked in and waiting, a soft chime, at most 3 times,
    a minute apart.
- **The cues clear at once** when:
  - the performer leaves the frame;
  - the set ends, or is cancelled;
  - the mode leaves the public stage;
  - you run `cue clear` (it also silences the rest of that set's chimes);
  - the light or sound device reports a fault.
- **Safety limits on the light:**
  - a switch-on that arrives more than 1.5 seconds late is dropped;
  - the light never switches on sooner than 2 seconds after its last change;
  - it goes off if the stage manager stops ticking, and it is never on for more than about 3 minutes.
- **Until you enable them, the cues are not physical.** `"stage": {"actuator": "fake"}` (the default)
  only records what would have happened (`box2-stream lineup`, `box2-stream audit`).
  - The camera spotlight (`"actuator": "camera_spotlight"`) and the soft local chime (`"chime": "local"`,
    `"chime_device": "..."`) are switched on only after the physical validation procedure in
    `docs/runbooks/ISSUE11_PHYSICAL_VALIDATION.md`.
  - The camera's siren is never used.
- **Testing a cue by hand (physical validation only).** This switches the real light or plays the real
  chime once the actuator is enabled, so run it only as part of that procedure:

<!-- verify: syntax -->
```bash
box2-stream cue test light 3 --confirm
box2-stream cue test chime --confirm
```

  - A light test lasts 1 to 5 seconds (3 if you give no number) and then switches off; one chime is one
    chime.
  - It runs only at the venue (this command or the Director Console), never from the website or chat.
  - It is refused on the public stage, with a set armed or running, during show hours and in the 30
    minutes before them.
  - Going public, starting a set, `cue clear` or a device fault ends it at once.
  - It first clears a fault recorded earlier, so it is also how you retry after fixing the device (arming
    the next set clears it too; within a set, nothing switches on again after a fault).
- Every limit has a ceiling in the program: volume at most 60 of 100, a pulse at most 5 seconds, a
  wrap-up light at most 3 minutes, and at most 3 chimes.
- The website needs `stage.manage` and `timer.control` grants for these buttons. A Twitch moderator can
  `!b2 clear` by default; anything else needs a named grant. Chat replies say only "Done." and never
  list the line-up.

### Booked performers and their promotion (from the website)

With the website link on and the promotion add-on installed on the booking site (`web/director/INSTALL.md`),
each poll also brings **tonight's line-up**: the booked sets, their lengths, check-ins made at the host
desk, cancellations, and (only for performers who opted in and whom you approved) a display name, social
links, a next-show line and a ticket link you checked. Nothing else about a booking comes to the Jetson:
no legal name, email, phone or teleprompter text.

<!-- verify: run -->
```bash
box2-stream link status
```
Its last line shows the line-up: how many sets, how many are checked in and promoted, and how old it is.

- **Booked sets join the stage manager by themselves.** A check-in at the website's host desk checks them
  in here, so `lineup start` calls them up and their approved name goes on the lower third. Walk-ups still
  use `lineup add`.
- **A set cancelled on the website (or marked no-show) leaves the line-up at once.** If it is armed or on
  stage, that set ends and the cues clear. A set on stage is never cut off because the website marked it
  performed.
- **After a set**, the ticker thanks the performer and names their platforms and next show, pointing to
  `box2.yurrmom.com/lineup`. It never draws another website's address on air. The thank-you stays up
  between sets for at most 10 minutes and ends when the next set starts.
- **Promotion is separate from recording.** Promoting a performer never allows livestream, archive or
  clips, and a recording choice never allows promotion.
- **Only what is current is used.** If the website has not confirmed the line-up for 5 minutes (the link
  is down), the sets stay but names and links are dropped until it is back, so a withdrawal is never
  outrun by an old copy. A line-up older than 12 hours is ignored.
- Approve, correct, check a ticket link, revoke and set expiry on the website's **Performer promotions**
  page (host desk). Performers withdraw with the link shown once after they book.

### Twitch chat commands (off until you set them up)

An adapter reads #cantonrefinery chat and passes commands to the gateway. It only connects outward to
Twitch's chat service.

- `!time`, `!schedule`, `!next`, `!comic`, `!socials` and `!tickets` answer anyone, with cooldowns.
  Performer details appear only on the public stage and only for promoted performers. Otherwise every
  mode gives the same neutral answer, so chat never learns whether the room is in use.
- `!b2 status`, `!b2 clear` (moderators by default) and other `!b2` words need capabilities. Grant them
  to a person by their numeric Twitch user id; a role never gives capture, public visibility or private
  recording.
- A command more than 30 seconds old (after a reconnect) is never run. Replies are at most one every
  2 seconds; a reply that would have to wait is dropped, never sent late. Refusals are answered only to
  moderators and the broadcaster.
- Other chat lines (for Issue #10's `!nuts`, music votes and chat overlays) are not commands; the
  adapter hands them on untouched for those features to use later.

<!-- verify: run -->
```bash
box2-stream twitch status
```

To set it up, outside show hours:

1. Create (or choose) a bot account and get a chat token for it with the scopes `chat:read` and
   `chat:edit`. Put only the token in `~/box2-stream/twitch_token` and make it private (below). Never put
   it in `config.json`, chat or email.
2. In `config.json`, set `"twitch": {"enabled": true, "nick": "<bot login>"}` and
   `"gateway": {"sources": {"twitch": {"enabled": true}}}`.
3. Check, then keep it running:

<!-- verify: syntax -->
```bash
chmod 600 ~/box2-stream/twitch_token
box2-stream twitch status
cp ~/box2-stream/box2-twitch.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now box2-twitch.service
```

- `box2-stream gateway off --source twitch` pauses chat commands at once without disconnecting.
- `"reply": false` in the `twitch` section keeps the commands but posts nothing in chat.

## 11. Health checks (safe at any time; they change nothing)

<!-- verify: run -->
```bash
box2-stream preflight
```
This checks the installation and settings without touching the camera, NVR or Twitch. It covers
Python, ffmpeg, the config keys and permissions, the schedule, the storage, the session settings and the
speech model.

- Each line is `PASS`, `INFO`, `WARN` or `FAIL`. The last line is the verdict.
- Add `--json` for machine-readable output.

<!-- verify: run -->
```bash
box2-stream dry-run --seconds 20 --view private-rehearsal
```

- This runs the whole broadcast pipeline, and the session recorder beside it, on a synthetic test
  picture. It writes to a temporary folder and deletes it.
- It reports `"result": "PASS"` and `"room_camera_opens": 0`, and the session reports at least one
  segment.
- The views `stage`, `privacy` and `private` also work.
- It uses about one CPU core. Run it outside show hours.

<!-- verify: run -->
```bash
box2-stream capture-selftest --seconds 8
```
This runs the real session recorder on a synthetic camera in a temporary folder: record, finish, return
to standby, check the media and export. It ends with `capture self-test: PASS`.

<!-- verify: syntax -->
```bash
box2-stream capture-selftest --asr
```
Also loads the speech model from disk, never from the network. If that check fails, the model is
missing; see section 12.

### When a transcript is "complete" but empty

`complete` means the recognizer ran. It does not mean speech was captured. These three commands tell the
cases apart. They only read: the media, the original transcript and the ledger are not changed.

<!-- verify: syntax -->
```bash
box2-stream audio-check last
```
Measures each recorded segment of the session: whether it has an audio track, its peak and RMS level, how
much of it is active, and what the recognizer produced. It ends with one verdict per segment and what to do
next:

| Verdict | Meaning |
|---|---|
| Speech recognized | the recognizer returned text that passed the caption filter |
| Recognized, all filtered | the recognizer returned text; the caption filter dropped all of it (the original is kept) |
| Signal, no speech recognized | the audio has signal, the recognizer returned nothing: listen to it privately |
| Audio too quiet | below the level the transcriber normalizes (peak under -44.4 dBFS or RMS under -58 dBFS) |
| Silent audio track | an audio track at or below -80 dBFS: digital silence from the source |
| No audio track | the file has no audio: the source sent none |

It checks up to 30 segments, spread evenly; add `--all` for every one. The result is also kept beside the
session (no transcript text) and shown on the console's session page, under **Audio check**.

<!-- verify: run -->
```bash
box2-stream audio-path
```
Shows where the session recorder takes its audio (the NVR channel's own stream, first audio track) and where
the broadcast microphone comes from (a USB stage microphone on the Jetson when one is connected, otherwise the
same NVR channel). If a USB stage microphone is connected, a rehearsal does not record it. Nothing is opened:
it reads the configuration and the list of sound cards.

<!-- verify: syntax -->
```bash
box2-stream capture-selftest --speech --asr
```
Records synthetic speech, digital silence and a source with no audio through the real recorder, in a
temporary folder, and checks that the audio check tells them apart. With `--asr`, the speech model then
transcribes the synthetic speech (it must hear the counted words) and the silence (it must hear nothing). If
this passes and a real rehearsal is still empty, the recorder and the recognizer work: look at the room's
audio source. No camera, NVR, network or Twitch is touched. Run it outside show hours (about a minute).

<!-- verify: syntax -->
```bash
box2-stream acceptance-report --out ~/m5-acceptance.md
```
After the private rehearsal drill, this writes the evidence for the M5 acceptance record. It reads the
session ledger read-only and changes nothing.

- It checks that a private rehearsal finished with media, was saved, and has a transcript. It checks that
  every recorded segment still matches its hash, that there is no capture gap, and that each export
  folder verifies. It also lists which drill commands are in the audit log.
- Each line is `PASS`, `FAIL` or `NOT RUN`, and `NOT RUN` says what to do first. The command exits 1 if
  any line is `FAIL`.
- It never includes titles, notes, guest names or transcript text, so you can share the file.
- `--no-hash` skips hashing the media, which is faster. `--json` gives machine-readable output.

### The standby wall sign (calibration) and the camera's capabilities

In standby the room camera rests on preset 17, the BOX 2 wall sign. Arriving at a preset does not prove
the picture is right, so once the sign is calibrated, the service checks every settled picture against
the saved reference: position, sharpness, brightness and detail. Two good readings in a row put the sign
on air. Any doubt shows the synthetic BOX 2 card at once, with no room pixels. Until you calibrate,
standby shows the same fixed crop as before (setting `standby.uncalibrated`: `legacy`, or `card`), and
`preflight` warns `standby-sign`.

<!-- verify: run -->
```bash
box2-stream sign
box2-stream sign list
```
This shows what standby has on air and why (`verified`, `soft_focus`, `misframed`, `blurry`,
`unreadable`, `moved`, `no_signal`, `settling`), and lists the saved calibrations. Nothing changes.

**Presets.** Never re-save preset 17 in the Reolink app.

- Preset 17 is the legacy standby position, kept for recovery and comparison.
- Save a new composition under a new number. Your preferred one is preset 18, still to be verified.
- Standby recalls the preset in `privacy_preset_id` (17 unless you change it).

To calibrate, outside show hours:

1. Put standby on air (`box2-stream privacy`, or wait for the schedule) and wait 10 seconds.
2. Run the commands below.

<!-- verify: syntax -->
```bash
box2-stream sign preview --roi 0.30,0.25,0.70,0.62
box2-stream sign save --roi 0.30,0.25,0.70,0.62 --note "preset 17 checked"
```

- `preview` writes `~/box2-stream/standby/preview.jpg` (mode 600), with the region in yellow and the
  sign it found in green or red. Copy it off the Jetson with `scp` to look at it.
- The region is `x1,y1,x2,y2` as fractions of the camera picture. Adjust it until yellow frames the
  sign, then `save`. The service uses the new reference within 2 seconds.
- `box2-stream sign restore VERSION` goes back to an earlier calibration. `box2-stream sign clear`
  returns to uncalibrated, and the history is kept.
- Both commands refuse outside standby: "the room camera is not on the wall sign".
- A calibration counts only on the preset it was saved on. If you change `privacy_preset_id` (for example
  to 18), standby shows the synthetic card until you save a calibration on the new preset. The old one stays
  in `sign list` for `sign restore`.

**Moving the camera yourself (the Reolink app).** Moving the camera never changes the mode, the
microphone or recording.

- **Standby.** It never puts the room on air: on this version standby shows the synthetic card as soon as
  the picture leaves the sign, or leaves where the Director placed the camera if the sign is not
  calibrated. That gives you a private look: `sign preview` writes the current picture to the private
  file, and nothing goes on air.
- **Back to normal.** Recall the standby preset in the app, or save a calibration for the new framing.
  Returning from `private` to standby does not move the camera.
- **Listening.** To check what viewers hear, listen to Twitch, not the Reolink app. The app plays the
  camera's own microphone, which never reaches the broadcast in standby.

<!-- verify: syntax -->
```bash
box2-stream camera-probe --out ~/camera-probe.md
box2-stream camera-probe --show-names --out ~/camera-probe-names.md
box2-stream camera-probe --json --out ~/camera-presets-baseline.json
box2-stream camera-probe --compare ~/camera-presets-baseline.json --out ~/camera-probe-after.md
```
This asks the NVR, read-only, what the room camera reports:

- every saved preset, with 16 (stage), 17 (standby) and 18 (standby candidate) marked;
- the monitor point and whether the camera returns to it by itself;
- patrol routes, the current pan and tilt, and the camera's own auto-tracking;
- the lens zoom and focus positions and ranges, and whether autofocus is on;
- whether the spotlight and the audible alarm can be controlled.

It sends only `Get` commands. It moves, switches and sounds nothing, and it never saves, renames or deletes
a preset. The output has no addresses, serial numbers, names or passwords.

- **Preset names** appear only with `--show-names`. That copy is yours; keep it private.
- **`--json`** keeps a fingerprint of each name. A later `--compare` of that file shows any preset removed,
  added or renamed since (row C17).
- **Who moved the camera.** Row C15 says whether the camera can report who recalled a preset. Until it can,
  a preset you recall in the app is never treated as an instruction. Focus correction (`standby.focus_correction`, off by default) and
any spotlight or sound cue stay off until you have read this report and separately authorized a test
outside show hours.

## 12. When something goes wrong

| What you see | What it means | What to do |
|---|---|---|
| Unsure what is on air | — | `box2-stream restore-standby`, then `box2-stream mode` |
| Room must be off air **and** not acquired, now | — | `box2-stream private`. If in doubt, `box2-stream off` stops the stream. |
| `session` says `NOT RECORDING (stream service not attached)` | the service is stopped or restarting | `systemctl --user status box2-stream.service --no-pager`. Recording starts when it runs. |
| Session marked `interrupted` | the camera feed dropped or the service restarted during it | Nothing is lost. The recording continues in new segments, and `sessions show ID` lists the gap. |
| Session `failed` | nothing was recorded (reason in `sessions show ID`) | Usually the service was not running, or disk space was too low to start. |
| `rehearse --private` refused for disk space | less than 4 GB free | `df -h /mnt/ssd`. Export and delete old sessions, or `sessions purge`. |
| Rehearsal ended by itself, mode now `private` | disk fell below 1.5 GB during it | The recording up to that point is kept. The room stays private so nothing goes on air unasked. |
| Transcript `unavailable` | no speech model, or switched off | `box2-stream preflight` (line `session-asr`). Install the model, then `transcribe ID`. |
| Transcript `partial` or `failed` | some segments could not be transcribed | `box2-stream transcribe ID --retry-failed`. The media is unaffected. |
| Console: "Too many failed sign-ins" | five wrong passwords | Wait 15 minutes, or run `box2-stream console-password` at the Jetson. |
| Forgot the console password | — | `box2-stream console-password` sets a new one. |

**Speech model.** Session transcription and live captions share one local model folder,
`/mnt/ssd/models/box2-asr` (`base.en` by default). Nothing is ever downloaded during a show:
`asr_allow_download` is `false`. If the live captions already work on the Jetson, the model is already
there.

## 13. Deleting

<!-- verify: refuses -->
```bash
box2-stream sessions delete 20261205-214501-pr-3f9a
```
Refused without confirmation. **Deleting is permanent:** the media, both transcript layers and the
highlights all go. To confirm, type the full id twice:

<!-- verify: run -->
```bash
box2-stream sessions delete 20261205-214501-pr-3f9a --confirm 20261205-214501-pr-3f9a
```

<!-- verify: run -->
```bash
box2-stream sessions purge
```
This removes cancelled sessions older than the retention time (24 hours): their media, transcripts and
records. The service does the same by itself once an hour. Saved and finished sessions are never purged.

## 14. Where things are

| What | Where |
|---|---|
| Program | `~/box2-stream/` (`box2_stream.py` and the modules beside it) |
| Settings | `~/box2-stream/config.json` (mode 600). Sections `sessions`, `private_rehearsal`, `console` |
| Current mode request | `~/box2-stream/state.json` |
| Audit log | `~/box2-stream/audit.jsonl` |
| Console password hash | `~/box2-stream/console_auth.json` (mode 600) |
| Sessions (media and database) | `/mnt/ssd/box2-sessions/`. `sessions.db` is the index; each session has a folder. |
| Exports (default) | `/mnt/ssd/box2-exports/` |
| Broadcast ring buffer and saved clips | `/mnt/ssd/box2-clips/` |
| Service | `systemctl --user status box2-stream.service` |
| Tonight's line-up from the website | `~/box2-stream/lineup.json` (mode 600) |
| Twitch chat token | `~/box2-stream/twitch_token` (mode 600; you create it) |
| Program draft and live program | `~/box2-stream/program.json` (mode 600) |
| A text attached for reading practice | the session's folder, `media/reading/` (owner-only) |

**Settings and their defaults:**

| Setting | Default | Meaning |
|---|---|---|
| `private_rehearsal.enabled` | `true` | `false` refuses every private rehearsal |
| `private_rehearsal.max_minutes` | `240` | the longest a rehearsal may run |
| `private_rehearsal.default_minutes` | `60` | the length when no number is given |
| `sessions.dir` | `/mnt/ssd/box2-sessions` | where sessions are stored |
| `sessions.min_free_gb_to_start` | `4` | free disk space needed to start a session |
| `sessions.stop_free_gb` | `1.5` | a session stops below this |
| `sessions.segment_seconds` | `60` | length of each media file |
| `sessions.source_stream` | `sub` | `main` records the camera's full-resolution stream |
| `sessions.transcription` | `true` | `false` turns transcription off |
| `sessions.public_capture` | `true` | `false` refuses `record start` |
| `sessions.asr_engine` | `faster-whisper` | `none` turns transcription off |
| `sessions.asr_model` | `base.en` | the speech model name |
| `sessions.cancelled_retention_hours` | `24` | how long cancelled media is kept |

The service reads `config.json` when it starts. A change takes effect after
`systemctl --user restart box2-stream.service`, which interrupts the broadcast briefly; do it outside show
hours.

## 15. What these commands do not do

- **They do not control the NVR, camera SD cards or cloud recording.** Check those yourself
  (`nvr-ack`).
- **They do not send anything off the device.** There are no uploads, and Big Joke is not connected.
  Exports stay where you put them.
- **Session audio is the camera's audio channel** (from the NVR), not the stage USB microphone, which the
  broadcast mixer uses exclusively.
- **Transcript times are accurate to about half a second.** They are not frame-accurate edit points.
