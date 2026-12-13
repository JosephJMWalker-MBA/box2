# Weekly programming: preparing Friday's package

This is the routine for preparing one Friday's program content: Newsroom stories, Roasts pictures, Picture This
pictures and Improv Arena settings. It produces one folder, a **program package**, that the program engine checks
before every show.

**What this does today:** it prepares and checks the package. Nothing reaches the broadcast or the stage screen
until the renderer integration (Issue #22) and the stage display (Issue #23) are accepted. Those are gated on P1
physical acceptance. Until then, the package is the source of truth for the content, and the OBS kit stays the
emergency alternative.

Tools: `tools/programming/weekly.py` (build and check), `tools/programming/convert_dec11.py` (reuse a Dec 11
package). Both run on the Mac or the Jetson, need only Python 3 (OpenCV for `preview`), and never touch the
broadcast. Design: `docs/design/PROGRAMMING_PLATFORM_PHASE1.md`.

In the commands below, `W` stands for `python3 -m tools.programming.weekly`, run from a checkout of
`claude/platform-phase1` (on the Jetson, `~/box2-programming-src`, see `PROGRAMMABLE_TICKER.md` for the setup).

## Who sees what

- **Picture This** is blind for the performer. Someone other than the performer (a curator) adds its pictures,
  and the performer never opens the package folder's `picture-this/` folder or a contact sheet from before
  the show. The tool renames the pictures to numbers as it adds them, never prints their names, and the
  contact sheet shows a numbered card in place of each one.
- **Roasts** are shown to the performer for the first time on stage too (`mode: blind`), but they aren't
  concealed: the curator can review them on the contact sheet.
- **Newsroom** is prepared: the performer reads the stories and the host-only notes beforehand.

## Monday to Wednesday: content

1. Start the week's folder (one per Friday):

   ```bash
   W new ~/Box2/2026-12-18 --date 2026-12-18
   ```

2. **Newsroom stories.** A reported story uses the source's own headline, word for word, its link and its
   publication date, and records who verified it and when. Anything else is satire, which is labelled
   "SATIRE - NOT A NEWS REPORT" on air and has no source.

   ```bash
   W story ~/Box2/2026-12-18 --reported --headline "THE SOURCE'S OWN HEADLINE" --source "Outlet name" --url https://outlet.example/story --published 2026-12-17 --verified-by "Your name" --summary "Two lines of facts" --comment "An angle for you only"
   ```

   ```bash
   W story ~/Box2/2026-12-18 --satire --headline "A satirical headline"
   ```

   Add `--image FILE --rights generated` to pair a story with an AI-generated satirical illustration. It is
   labelled "SATIRICAL ILLUSTRATION - AI-GENERATED" on air. A news outlet's photo airs only with
   `--rights licensed --license "..."`.

3. **Roasts pictures** (fictional characters only; they are labelled "FICTIONAL - AI-GENERATED"):

   ```bash
   W images ~/Box2/2026-12-18 roasts ~/Downloads/roasts/*.png --rights generated
   ```

4. **Picture This pictures** (the curator runs this, not the performer):

   ```bash
   W images ~/Box2/2026-12-18 picture-this ~/Downloads/pt/*.png --rights generated --shuffle
   ```

5. **Videos** (a short generated clip or a fictional commercial) go into a visual segment one at a time, with
   their length in seconds. `--with-sound` also prepares the video's sound track (48 kHz WAV, loudness-
   normalised), which plays on the program clock with the picture, under the stage microphone.

   ```bash
   W video ~/Box2/2026-12-18 picture-this ~/Downloads/clip.mp4 --duration 24 --rights generated --with-sound
   ```

6. **Sounds** (optional): an intro, transition or closing sting for a segment, or canned laughter. Each is
   prepared and checked like any other file. Laughter plays only when asked for ("Box Two, laughs", or the
   host), only in a gap in the performer's speech, and stops the moment the performer speaks.

   ```bash
   W sound ~/Box2/2026-12-18 roasts intro ~/Downloads/roasts-intro.wav --rights owned
   ```

   ```bash
   W sound ~/Box2/2026-12-18 roasts laughter ~/Downloads/laugh-1.wav --rights licensed --license "Library name, licence terms"
   ```

Every command checks the segment it changed with the same rules the show uses, and a refused change leaves the
folder as it was. `W remove FOLDER SEGMENT NUMBER` takes an item out.

## Thursday: timing and rights

7. Timing. The defaults are a 3-second numbered card, then 117 seconds of picture, so 15 pictures fill a
   30-minute slot. The Newsroom advances by hand. Improv Arena never has a timer (a topic holds while it works).

   ```bash
   W timing ~/Box2/2026-12-18 roasts --dwell 117 --card 3
   ```

   ```bash
   W timing ~/Box2/2026-12-18 improv --topics 10
   ```

   `--manual` makes a segment advance only by command.

8. Record your publication-rights clearance. The package doesn't load without it:

   ```bash
   W clear ~/Box2/2026-12-18 --by "Your name" --statement "Generated for Box 2; cleared for broadcast and recording"
   ```

## Friday morning: check

9. The full check, and how each segment fits its slot in the program schedule:

   ```bash
   W check ~/Box2/2026-12-18
   ```

   **PASS:** the last line is `READY: the package loads with every check the show runs`. Notes about a segment
   that ends early or runs long don't block it. Exit code 2 and `NOT READY: ...` name what to fix.

10. The contact sheet (the curator, or the performer only if Picture This is not in it):

   ```bash
   W preview ~/Box2/2026-12-18 ~/Box2/2026-12-18-contact.jpg
   ```

11. Re-verify each reported story the morning of the show. If a story changed, remove it and add it again.

12. Copy the folder to the Jetson. Its checksums detect any damage in transit:

    ```bash
    scp -r ~/Box2/2026-12-18 jetson:~/box2-packages/
    ```

    Then check it there with the same `check` command. Loading it into the program engine
    (`python3 -m tools.programming.runtime load ~/box2-packages/2026-12-18`) has no effect on the broadcast until
    the integration is accepted.

## Reusing the Dec 11 content

The Dec 11 package (`MANIFEST.json` format) converts into a program package with the same timing:

```bash
python3 -m tools.programming.convert_dec11 ~/Box2Media_Dec11 ~/Box2/2026-12-18 --date 2026-12-18 --cleared-by "Your name" --statement "Generated for Box 2; cleared for broadcast" --rights generated --pick roasts=1-6
```

- `--pick roasts=1-6` keeps only those numbers (Roasts 07–15 have the artistic limits recorded on Issue #18).
- The Dec 11 Newsroom stills have no verified headlines. They convert to labelled illustrations with no headline,
  so nothing is presented as news. To pair them with real stories, pass `--stories stories.json`, where each
  story is written as in step 2 plus `"still": "NEWS-02"`.
- Picture This keeps its numbers; nothing else from its file names is kept.
- The output folder must not exist; the converter writes nothing if any check fails.

Then continue from step 7 (`W timing`, `W check`) on the converted folder.

## Undo

A package is only files. Delete the week's folder to discard it; nothing else changed. A package loaded into the
program engine is replaced by loading another one.
