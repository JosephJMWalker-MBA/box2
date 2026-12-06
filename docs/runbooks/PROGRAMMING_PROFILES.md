# Programming profiles: readings, talks and news (owner runbook)

**What this is.** A *profile* is a kind of program, such as stand-up comedy (the default), a Scripture
reading, a literary reading, a book club, speech practice, a public address or news. It decides what the
broadcast looks and sounds like while that program is live: the badge, colours, lower third, ticker,
captions style, music, performer cues and camera cadence.

**What it is not.** A profile never decides whether the room is on air, recorded or transcribed. Those stay
separate choices, made with the same commands and grants as always (`OPERATING_MODES.md`). Choosing or
describing a profile changes nothing on air.

**Status.** These commands belong to the version on branch `claude/practical-gates-mq8k03`. The Jetson runs
them only after that version is installed, and installing needs your separate authorization
(`DEPLOYMENT_M5.md`, `ISSUE11_PHYSICAL_VALIDATION.md`). Nothing here has been tried on the Jetson, the
camera or Twitch yet.

**How this page is checked.** `tools/jetson/tests/test_o5_programs_doc.py` installs the program into a
temporary home and runs every block marked `run` in order. It checks that each `refuses` block is refused
and changes nothing. The checks use no camera, stream service or network.

## 1. The short card

| You want to… | Command |
|---|---|
| see the profiles | `box2-stream profile list` |
| see what a profile asks for | `box2-stream profile fields scripture` |
| prepare a program (nothing on air) | `box2-stream profile select scripture` |
| describe it | `box2-stream profile set book=John chapter=3 verses=16-21` |
| see what it would look like | `box2-stream profile preview --png ~/preview.png` |
| practise it privately (recorded here only) | `box2-stream profile begin private` |
| put it on air | `box2-stream profile begin public` |
| end it | `box2-stream profile end` |
| compare a recording with the text you read | `box2-stream reading ID attach ~/passage.txt` |

## 2. The profiles

| Profile | On air | Sound under the voice | Performer cues | Camera |
|---|---|---|---|---|
| `standup` | the nightly comedy show, unchanged | the comedy music and sponsor breaks | on | dynamic |
| `scripture` | `SCRIPTURE READING`, book chapter:verses and translation | silence | off | still |
| `literary` | `LITERARY READING`, work, author, section | silence | off | still |
| `book_club` | `BOOK CLUB`, book, author, host, chapters | silence | off | steady |
| `speech_practice` | `SPEECH PRACTICE`, topic, event, elapsed against target | silence | off | steady |
| `public_address` | `PUBLIC ADDRESS`, speaker, role, title, event | silence | off | still |
| `news` | `BOX 2 NEWS`, items labelled reported, commentary or unverified | restrained (quiet instrumental) | off | still |
| `piano`, `product_review` | not selectable yet: they wait for instrument audio (piano) and Issue #12 (product review) | | | |

- **Spoken word gets no sponsor breaks, no light or chime cues and no automatic set start.** Comedy keeps
  all of them.
- **Captions** appear only where the room's authority already allows them. A profile can restyle captions or
  switch them off; it can never switch them on.
- **Still** means one steady shot while the program is on air: no live optical zoom and no cuts to a closer
  shot. **Steady** holds each shot much longer and rarely cuts closer. **Dynamic** is the comedy show's own.
- The stage camera stays on the stage preset. A profile can name a camera *role*, for example a lectern.
  The role is used only after you map it to a preset you have checked (section 8). Presets 17 and 18 are
  never used for a role.

## 3. Prepare and describe a program (nothing goes on air)

<!-- verify: run -->
```bash
box2-stream profile list
box2-stream profile fields scripture
box2-stream profile select scripture
box2-stream profile set book=John chapter=3 verses=16-21 translation=KJV speaker="Ruth Example"
box2-stream profile show
```

- **What you type is all that is shown.** BOX2 never looks up, completes or guesses a title, author, verse,
  translation, headline, source or name. An empty field is simply not shown.
- **Name someone on air only with their agreement.** Leave `speaker` empty otherwise.
- **Private fields** (`notes`, `rights`, `rights_note`) are marked `[private]`. They stay on the Jetson and
  never go on air, to the website or to Twitch chat.
- `box2-stream profile set FIELD=` (nothing after `=`) clears one field. Changing the profile keeps the
  fields the two profiles share.

**Readings need their rights checked before they go public.** Private practice needs nothing.

<!-- verify: refuses -->
```bash
box2-stream profile begin public
```
Refused on purpose: `rights` is not yet set to a verified value. Set it only after you have checked:

<!-- verify: run -->
```bash
box2-stream profile set rights=public_domain rights_note="KJV, public domain in the US"
```
The choices are `public_domain`, `own_work`, `permission_on_file`, `licensed_for_streaming` and
`unverified`. BOX2 does not check the choice. It records that you made it, and it never reproduces a
protected text by itself: what goes on air is what is read aloud and what you typed in the fields.

## 4. Preview it

<!-- verify: run -->
```bash
box2-stream profile preview
box2-stream profile preview --png ~/scripture-preview.png
```
The preview prints the badge, lower third, ticker, sound, cues, framing and captions. `--png` also draws the
overlays into a picture. The preview never puts anything on air, and it never overwrites an existing file.
The Director Console shows the same picture on its Program card.

## 5. Private practice (recorded here only, never broadcast)

<!-- verify: run -->
```bash
box2-stream profile select speech_practice
box2-stream profile set topic="Why the library should open late" target_minutes=5 notes="slow down on the numbers"
box2-stream profile begin private --minutes 20
box2-stream profile show
box2-stream profile end
```

- `begin private` is a private rehearsal (`OWNER_COMMANDS.md`, section 4) that carries the program's
  details. The recording and transcript stay on the Jetson. Twitch keeps showing house programming, and
  nothing on air says a program is running.
- `--guest-consent "form 12"` records a guest's consent reference, exactly as for `rehearse --private`.
- `profile end` finishes and keeps the recording. `box2-stream cancel` throws it away. Any mode command
  ends the practice too.

## 6. Put a program on air

<!-- verify: run -->
```bash
box2-stream profile select literary
box2-stream profile set work_title="The Lantern by the River" author="A. Writer" rights=own_work
box2-stream profile begin public --rehearsal-minutes 15
box2-stream profile show
box2-stream profile end --then standby
box2-stream auto
```

- `begin public` puts the stage on air if it is not already: the room camera and microphone go to Twitch.
  `--rehearsal-minutes N` makes that a timed public rehearsal. Add `--record` to record it as a public
  session as well.
- The program's titles, ticker, colours and sound replace the comedy presentation only while the room is
  on the public stage. **The program ends by itself when the room leaves the public stage** (2 AM,
  `standby`, `private`, `restore-standby`), and its details leave the broadcast with it.
- `profile end` returns to the comedy presentation and leaves the stage as it is. `--then standby` (or
  `--then private`) also takes the stage off air.
- From the Director Console or the website, beginning a public program asks for a confirmation and needs the
  same public-stage grant as `box2-stream stage`.

**News.** Each item is labelled, and a reported item needs its source and date:

<!-- verify: run -->
```bash
box2-stream profile select news
box2-stream profile set segment="Neighborhood notes"
box2-stream profile news add "Library extends winter hours" --kind reported --source "Example Gazette" --date 2026-12-04
box2-stream profile news add "Why the late bus matters" --kind commentary
box2-stream profile news add "Possible water main work on Fifth Street" --kind unverified
box2-stream profile preview
box2-stream profile news remove 3
box2-stream profile clear
```
The ticker shows `REPORTED BY <source>, <date>: …`, `COMMENTARY: …` or `UNVERIFIED: …`. BOX2 never fetches,
writes or publishes news.

**Messages for one program.** An owner message can be written for one profile. It runs only while that
program is live on the public stage, and never in the comedy show or house programming:

<!-- verify: run -->
```bash
box2-stream message add "Readings are free; donations support the reading series." --hours 6 --profile literary
```

<!-- verify: refuses -->
```bash
box2-stream profile select piano
```
Refused: piano is on the roadmap but not selectable yet.

## 7. Reading practice: what you said against the text

After a session, attach the text you read: a passage, a chapter or your speech draft. BOX2 keeps three layers
apart and labels them wherever they are shown:

- **Spoken**: the original speech recognition, never edited. It can mishear words.
- **Source text**: what you attach. It stays with the session on the Jetson (owner-only file permissions) and
  is never put on air. BOX2 does not fetch, complete or verify it.
- **Alignment**: which words of the text were read, skipped, changed or added, timed from the recording.
  It is recomputed when the text or the transcript changes.

Put the text in a file first, for example:

<!-- verify: syntax -->
```bash
nano ~/passage.txt
```

<!-- verify: run -->
```bash
box2-stream reading 7c21 attach ~/passage.txt --note "draft 2"
box2-stream reading 7c21 show
box2-stream reading 7c21 feedback
box2-stream reading 7c21 aligned
box2-stream reading 7c21 aligned --format srt
```

- `feedback` covers pace, pauses, filler words, how much of the text was recognized as read, places to check,
  and the time against `target_minutes`. It is a private practice aid. A skipped or changed passage is a place
  to check, not a mistake: the recognizer can mishear.
- **Times.** By default the recognizer gives a time for each passage, not each word, so a word's time is
  estimated within its passage, and `feedback` says so. For word times, set
  `"sessions": {"asr_word_timestamps": true}` in `config.json`. Transcription then takes longer; try it on a
  short session first. Numbers read aloud ("three") and written as digits ("3") do not count as the same
  word.
- `aligned` prints your text, line by line, with the time each line was read. `--format srt` gives the same as
  captions timed to the recording. Lines that were not heard get no time.
- `box2-stream search WORDS` searches what was spoken in every session, and `box2-stream highlight` marks a
  passage, as for any session (`OWNER_COMMANDS.md`, section 7).
- `box2-stream reading ID remove` deletes the attached text and its alignment. Deleting the session removes
  them too.

**Exports leave the text and private details out unless you ask for them:**

<!-- verify: run -->
```bash
box2-stream export 7c21 --dest ~/box2-exports --no-media
box2-stream export 7c21 --dest ~/box2-exports --no-media --include-reference --include-private
```

- Without `--dest` the folder goes next to the sessions folder (`/mnt/ssd/box2-exports` on the Jetson). A
  second export never overwrites the first: it gets `-2` at the end.
- Every program export has the feedback (`reading.feedback.json`). Only `--include-reference` adds the
  source text, the alignment and the aligned captions, because the text may be protected.
- The program's private fields (notes, rights references) leave the device only with `--include-private`.
- The Director Console's export has the same two choices as tick boxes.
- The audit log records that you asked for them, never the text.

## 8. The Director Console and the website

- **Console** (`OWNER_COMMANDS.md`, section 10). The **Program** card lets you choose a profile, type the
  details, add news items, see the preview picture, and begin private practice, begin public or end. Each
  finished session page has a private **Reading practice** card: the program's details, the spoken / source /
  aligned layers, feedback, and a box to paste the text you read.
- **Website** (`web/director`). The Director page has the same choose / describe / begin / end controls. It
  shows only a public program's label. It cannot type private notes or rights references: enter those on the
  Jetson. Its commands pass the same gateway, so a website admin needs a grant of `profile.manage`, plus
  `view.public` to begin a public program or `capture.private` to begin practice. `website:*` means any
  signed-in website admin; `website:NAME` means one:

<!-- verify: syntax -->
```bash
box2-stream gateway grant 'website:*' profile.manage --hours 6 --note "reading night"
box2-stream gateway revoke 'website:*'
```

## 9. Adding a kind of program (configuration, not code)

A new profile is a few lines in `~/box2-stream/config.json`: what it extends and what differs. For example,
a story hour that looks like a literary reading with its own badge, colours and a quiet bed:

```json
"programming": {
  "profiles": {
    "story_hour": {
      "extends": "literary",
      "label": "Library story hour",
      "badge": "STORY HOUR",
      "palette": {"matte": "#1d2a1a", "rule": "#e0a526", "accent": "#e0a526", "text": "#fff8e6",
                  "ticker_bg": "#24331f", "ticker_text": "#ffe9b0", "badge_bg": "#2f4428", "badge_text": "#fff1c9"},
      "music": {"live": "restrained", "ads": false}
    }
  }
}
```

- The same block can change a built-in profile: `"scripture": {"badge": "EVENING READING"}`.
- `box2-stream preflight` lists the profiles and any configuration it ignored, and why. A broken profile is
  left out; the comedy show is never affected.
- The quiet bed's level is `program_restrained_music_gain` (default `0.05`, at most `0.25`). It can only make
  the music quieter than the comedy show, never louder.
- Camera roles are `"camera_preset_roles": {"lectern": 5}`, set only after you have checked that preset with
  the read-only preset probe (`ISSUE11_PHYSICAL_VALIDATION.md`, A3). Presets 17 and 18 are refused.

## 10. What these commands do not do

- They do not put the room on air or record it unless you say `begin public`, `--record` or `begin private`.
  Those need the same grants as before.
- They do not move the camera to a new preset, change camera settings, touch firmware, or use presets 17
  or 18.
- They do not fetch, look up or publish anything: no titles, verses, headlines, sources or names.
- They do not change public booking, which stays comedy-only (`docs/PRODUCT.md`).
- They do not deploy, restart services or change DNS.
