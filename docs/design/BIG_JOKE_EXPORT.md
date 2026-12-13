# Big Joke export (`box2-big-joke-export`, version 1)

Status: offline candidate, Phase III (S5). Nothing is sent anywhere: the export is a local file or a download from
the Control Center. Big Joke is not connected to Box 2, and nothing in Box 2 depends on it.

Machine-readable schema: [`big_joke_export.schema.json`](big_joke_export.schema.json) (JSON Schema 2020-12).
Reference writer and validator: `tools/programming/review.py` (`bigjoke_export`, `validate_bigjoke`).

## 1. Where it comes from

```
program-event ledger  +  stage captions  ──ledger.export──▶  box2-material-export (per session)
                                                                  │  never changed
                                                review.candidates │  rules, with reasons
                                                                  ▼
                                 owner decisions (review file) ──▶  box2-big-joke-export (approved only)
```

1. **Material export** (`box2-material-export` v1, `tools/programming/ledger.py`): what was on the performer's
   panel and when, joined with the stage captions. The performer's words are included only when the export is
   made with an archival consent reference. Livestream consent is not archival consent.
2. **Suggestions** (`review.candidates`): fixed rules a person can check by hand. Each suggestion lists the rules
   that found it:

   | Rule | What it looks for | Window |
   |---|---|---|
   | `highlight` | a highlight marker (performer or host) | 20 s before to 3 s after |
   | `score` | a Roasts score | 30 s before |
   | `pause_after` | a silence of 1.2 to 8 s after a line | the line and the one leading to it |
   | `audience_reactions` | at least 3 viewer reactions | 6 s after a line |
   | `owner_chose` | the owner picked a time range | as given |

   A caption heard while Box 2's own sound was playing (a sting, a video, canned laughter) never counts, and a
   requested canned laugh is never a signal. Suggestions say nothing about whether something is funny or original:
   `strength` is only `marked` (a person's signal), `audience`, or `pause only`.
3. **Decisions** (`<root>/review/<export>.review.json`, mode 600): `pending`, `approved` or `set_aside`, with the
   owner's note, tags and own typed transcription. Setting aside deletes nothing. The owner's transcription sits
   beside the automatic words and never replaces them.
4. **Big Joke export**: approved items only.

## 2. Format

| Field | Meaning |
|---|---|
| `format`, `version` | `box2-big-joke-export`, `1` |
| `created` | ISO 8601 time with offset |
| `source.session`, `source.package` | the performance session and the weekly package (id, date, fingerprint) |
| `source.words_included` | whether the performer's words are present |
| `source.consent_ref` | the archival consent reference; required when words are included |
| `notice` | fixed text: times do not establish authorship, a first performance, copyright or theft |
| `words_origin` | how the words were made: unedited automatic speech recognition of the stage microphone |
| `items[]` | one per approved moment |

Each item:

| Field | Meaning |
|---|---|
| `id` | `c-` and 12 hex digits: a hash of session, start and end, stable across runs |
| `performed` | start and end, as epoch seconds and ISO 8601 |
| `program` | segment, item, number and kind that were on the panel |
| `prompt` | what Box 2 showed, with `origin`: `reported` (real news, with its source), `satire`, `generated`, `curated`, `library`, `card` or `unknown` |
| `material.origin` | always `performer`: these are the performer's words, not Box 2's |
| `material.spans[]` | the caption spans exactly as recorded: times, and `text` only when `words_included` |
| `found_by`, `reasons[]` | which rules (or the owner) found it, and why |
| `review` | `status` (always `approved`), who decided and when |
| `owner_additions` | optional: note, tags, `owner_transcription`, with `origin` starting `owner` |

## 3. Rules a receiver must keep

1. Treat `material.spans[].text` as the performer's original wording. Do not rewrite it in place. A cleaned-up
   version is a new, separately labelled field.
2. Keep `owner_additions` apart from `material`. The owner's typed transcription is not the automatic transcript.
3. Keep `prompt` apart from `material`. A prompt is what Box 2 showed (news, satire, a generated picture), not
   the performer's material.
4. Refuse words without a consent reference (`validate_bigjoke` and the schema both do).
5. Carry the `notice`. A timestamp shows when something was performed on this broadcast, nothing more.
6. Nothing is published, rewritten or discarded automatically, on either side.

## 4. Concealment

A segment shown blind on stage (Picture This) is listed by number only on the review pages: its prompt text,
picture and file name are never put on them, and no media is served from them. The export file itself carries
the prompt as recorded in the material export, because the item was shown on air by then.

## 5. Checks

| Claim | Method | Result |
|---|---|---|
| Rules, decisions, export and validator | `tools/programming/tests/test_review.py`, 16 tests | PASS (offline) |
| Pages, blind prompts by number only, download, refusals, audit without the owner's words | `tools/control_center/tests/test_review_pages.py`, 5 tests | PASS (offline) |
| Generated exports satisfy the JSON Schema | `jsonschema` 4.26 on this machine, words and times-only; a pending item and a missing consent are rejected | PASS (one-off; CI does not install `jsonschema`) |
| On the Jetson with a real night's export | — | NOT RUN (owner, physical) |
| A Big Joke importer reading this file | — | NOT RUN (no importer exists) |

## 6. Rollback

Remove `/review` by reverting the Control Center to the previous commit. Review files in `<root>/review/` are
the owner's decisions: keep them, or delete the folder. Exports, captions and the ledger are never touched.
