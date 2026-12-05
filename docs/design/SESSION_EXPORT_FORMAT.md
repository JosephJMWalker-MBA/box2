# BOX2 portable session export: `box2-session-export` version 1

Status: implemented in M5 (`tools/jetson/box2_archive.py`, command `box2-stream export`).
Audience: the owner, and anyone writing an importer (for example a future Big Joke adapter).

This is the format a rehearsal, a public recording, a preserved broadcast or an imported clip leaves
the device in. It needs no BOX2 code to read: plain folders, JSON, text subtitles and MP4 files.
Big Joke integration is optional and not built; when its contract is agreed, its adapter reads this
format (or registers in `box2_archive.EXPORTERS`). Nothing in BOX2 depends on Big Joke.

## 1. Layout

```
<session-id>/
  manifest.json               what this is, where it came from, the time base, every layer
  media/seg-00000.mp4 ...     the recorded media, byte for byte as stored on the device
  transcript.original.jsonl   original speech recognition, one observation per line
  transcript.original.txt     the same, as "[m:ss] text" lines
  transcript.original.srt     the same, as SubRip
  transcript.original.vtt     the same, as WebVTT
  captions.filtered.srt       the filtered caption layer (the public-caption filter), separate
  highlights.json             the owner's marks: start, end, label, note
  events.json                 what happened to the session (runs, gaps, disk, errors)
  SHA256SUMS                  SHA-256 of every file above (sha256sum -c compatible)
```

`--zip` puts the same folder in `<session-id>.zip`. `--no-media` leaves `media/` out; the manifest
still lists every segment with its size and hash, so the media can be matched later.

Session ids look like `20261205-214501-pr-3f9a`: local start time (America/New_York), a kind code
(`pr` private rehearsal, `pp` public performance, `pb` preserved broadcast, `ic` imported clip) and
a random suffix. The id is a label, not evidence.

## 2. Time base

Every time in the export is **seconds from the session start** (`session.started_utc`). Media
segments carry `start_offset_s` and `duration_s` on that time base, and transcript times use it too,
so a transcript line at 75.2 s is in the segment whose offset range contains 75.2 s. Where capture
was interrupted (the source dropped, the service restarted), there is a gap between one segment's end
and the next one's offset; `events.json` records it and `session.interrupted` is `true`.

Offsets come from the recorder's stream timestamps anchored to the device clock when each run started
(accurate to about half a second). They are not frame-accurate edit points.

## 3. `manifest.json`

```json
{
 "format": "box2-session-export", "version": 1,
 "exported_at_utc": "2026-12-05T22:10:03+00:00", "exported_by": "owner",
 "session": {
  "id": "20261205-214501-pr-3f9a", "kind": "private_rehearsal", "kind_label": "Private rehearsal",
  "privacy": "private", "title": "new closer", "notes": "", "state": "saved",
  "subject": "owner", "consent_ref_recorded": false, "authorized_by": "owner", "origin": "cli",
  "created_utc": "...", "started_utc": "...", "ended_utc": "...", "started_local": "2026-12-05 21:45:01 EST",
  "timezone": "America/New_York", "end_reason": "operator ended the session", "interrupted": false,
  "transcript_state": "complete", "authority": {...}, "provenance": {...}
 },
 "time_base": "seconds from session start (started_utc); media offsets and transcript times share it",
 "media": [{"seq": 0, "start_offset_s": 0.4, "duration_s": 60.0, "bytes": 1234567,
            "sha256": "...", "status": "complete", "file": "media/seg-00000.mp4"}],
 "layers": {
  "original_asr": {"files": ["transcript.original.jsonl", "..."], "observations": 42,
                   "runs": [{"engine": "faster-whisper", "model": "base.en", "params": {...}}]},
  "filtered_captions": {"file": "captions.filtered.srt", "lines": 39, "sources": ["filter:v1 (public caption filter)"]},
  "highlights": {"file": "highlights.json"}
 },
 "evidence_note": "Timestamps record when this device captured or preserved the media. ..."
}
```

* `privacy`: `private` for a private rehearsal (never broadcast), `public` otherwise. An importer must
  keep a private session private.
* `subject` / `consent_ref_recorded`: whose material it is. A guest rehearsal is only recorded with a
  consent reference; the reference itself stays on the device and is not exported.
* `provenance`: for a preserved broadcast, the window, the modes on air during it (from the audit log)
  and whether the owner confirmed a window the audit log did not cover; for an imported clip, the
  original file it refers to.
* `media[].status`: `complete`, or `partial` for a last segment recovered after an abrupt stop.
* `media[].file`: `null` when exported with `--no-media` or when the file is no longer on the device.

## 4. Transcript layers

**Original ASR** (`transcript.original.jsonl`), one JSON object per line:

```json
{"start_s": 75.2, "end_s": 78.9, "text": " and that's the airline food bit", "segment": 1,
 "asr_run": 3, "avg_logprob": -0.31, "no_speech_prob": 0.04, "words": null}
```

This is the engine's output exactly as produced: not filtered, not corrected, low-confidence lines
included. On the device these rows cannot be edited (SQLite triggers refuse it) and are removed only
when the whole session is deleted. A re-run (`box2-stream transcribe ID --retry-failed`) adds rows
from a new `asr_run`; it never replaces earlier ones.

**Filtered captions** (`captions.filtered.srt`) are derived with the same filter the public live
captions use: lines the engine itself marked as probably not speech or very low confidence are dropped,
bracketed non-speech tags such as `[Music]` are removed, and known silence hallucinations are dropped.
Words are not censored or corrected. For preserved
broadcasts and imported clips they come from the live caption log or the clip's `.srt`, and are
labelled so in `layers.filtered_captions.sources`; those are never presented as original ASR.

**Highlights** are the owner's own marks and notes. They never change either transcript layer.

## 5. Integrity

`box2-stream verify-export FOLDER` checks every file against `SHA256SUMS` and every media file against
the hash recorded when it was captured. On any machine: `cd <session-id> && sha256sum -c SHA256SUMS`.

## 6. What an export is not

A timestamp in an export records when this device captured or preserved the media. It does not
establish authorship, a first performance, copyright, or that material was taken from anyone
(AGENTS.md, Evidence). Performers own their original material; exporting it transfers nothing.

## 7. Compatibility

A version 1 reader must ignore unknown keys. A later version that changes the meaning of an existing
key or file gets a new `version` number; additions alone do not.
