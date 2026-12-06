# Owner stage test: real speech through capture, transcription, save and export

**Status: prepared offline; nothing here has been run.** Every check starts as `NOT RUN`. You run it at the
Jetson during your next owner-operated session.

**What it settles.** M5 acceptance A4 failed in your 2026-12-06 evidence. Two private rehearsals finished with
the transcript `complete` and no recognized speech:

| Session | Length | Segments | Transcript |
|---|---|---|---|
| `20261205-145530-pr-cc19` | 12.6 s | 1 | complete, 0 original observations |
| `20261205-144806-pr-d0f5` | 178.4 s | 3, all `asr=done` | complete, `transcript` prints no text |

`complete` says only that the recognizer ran. The cause is unknown. It may be a silent source, the wrong audio
being recorded, or recognition. This test tells those apart, then checks real speech end to end. It does not
assume a hardware fault, and it changes no camera, microphone or NVR setting.

**Rules.**

- Outside show hours (not 20:30–02:30 New York time), with nobody else in the room.
- Parts 1 and 2 need no new authorization:
  - Part 1 only reads.
  - Part 2 is a private rehearsal, the room is not on air, and nothing is installed.
- Part 3 puts the stage on air: **AUTHORIZATION**, separately.
- Keep the two earlier sessions until the diagnosis is done. They are evidence.
- If a step suggests changing a camera, microphone or NVR setting, write down what you see and stop. Each such
  change needs its own AUTHORIZATION.

## Part 1. Read-only diagnosis (no authorization; about 5 minutes)

This uses a checkout of the diagnostic revision. The installed service is not changed, and nothing is written
in `~/box2-stream` or the sessions folder.

```bash
git clone https://github.com/JosephJMWalker-MBA/box2.git ~/box2-diag-ac141cf
```
```bash
cd ~/box2-diag-ac141cf && git checkout --detach ac141cfff58393e9848a98d29b5504f3a75a99be && git log -1 --format='%H %s'
```

| Step | Command | Records |
|---|---|---|
| 1.1 | `python3 ~/box2-diag-ac141cf/tools/jetson/box2_audio_diag.py --home ~/box2-stream --path` | where the session recorder takes its audio, and where the broadcast microphone comes from |
| 1.2 | `python3 ~/box2-diag-ac141cf/tools/jetson/box2_audio_diag.py --home ~/box2-stream 20261205-145530-pr-cc19 --all` | a verdict for each segment of the short session |
| 1.3 | `python3 ~/box2-diag-ac141cf/tools/jetson/box2_audio_diag.py --home ~/box2-stream 20261205-144806-pr-d0f5 --all` | a verdict for each of the three segments |
| 1.4 | `BOX2_HOME=~/box2-stream python3 ~/box2-diag-ac141cf/tools/jetson/box2_stream.py capture-selftest --speech --asr` | the recorder and your speech model on synthetic speech and silence, in a temporary folder |

Step 1.1 reads only `config.json` and the list of sound cards. Steps 1.2 and 1.3 open the ledger read-only,
as the acceptance report does. Step 1.4 uses about one CPU core for about a minute, touches no camera or NVR,
and deletes its folder.

**Reading the verdicts (steps 1.2 and 1.3).**

| Verdict | What it shows | Next |
|---|---|---|
| No audio track | the recorded files have no audio: the source the recorder reads sent none | Compare with 1.1. Do not change the camera or NVR without AUTHORIZATION. |
| Silent audio track | the files have audio, but it is digital silence | Compare with 1.1 (which microphone the recorder takes) |
| Audio too quiet | there is audio, but below the level the transcriber normalizes | Listen privately (Part 2, 2.8); compare with 1.1 |
| Signal, no speech recognized | there is real signal and the recognizer found nothing | Listen privately; 1.4 shows whether the recognizer hears speech |
| Recognized, all filtered | text was recognized but the caption filter dropped it | `box2-stream transcript ID` shows the original |

**Reading 1.1.**

- **A USB stage microphone is connected.** The broadcast uses it, but the session recorder records the NVR
  channel's own audio. A rehearsal therefore does not record the USB microphone. This is how the code works,
  not a fault. Changing it is a code change, and the feature freeze applies.
- **No USB microphone is connected.** Both use the NVR channel.

**Reading 1.4.**

- `asr-speech` `PASS` with `asr-silence` `PASS`: the recorder and the speech model work on this device. Look
  at the room's source.
- `asr-speech` `FAIL` with `audio-speech` `PASS`: the recognizer on this device did not hear clear synthetic
  speech. Keep the output.
- `asr-model` `FAIL`: the model is missing (`DEPLOYMENT_M5.md` Part D, step 11).

## Part 2. Real speech, private (no new authorization; about 10 minutes)

The installed (R0) commands, as in the M5 drill (`DEPLOYMENT_M5.md` Part D, step 10).

| Step | Do | Expected |
|---|---|---|
| 2.1 | `box2-stream rehearse --private 5 --title "stage test"` | `PRIVATE REHEARSAL`; nothing from the room on air |
| 2.2 | On a phone off the venue Wi-Fi, watch Twitch | the BOX 2 card with music; **no room picture or sound**. If the room reaches Twitch, run `box2-stream restore-standby` and stop |
| 2.3 | Within 15 s: `box2-stream session` | `RECORDING` |
| 2.4 | At the performer's position, into the microphone performers use, read the script below | — |
| 2.5 | `box2-stream finish` | standby returns; the minutes recorded are printed |
| 2.6 | `box2-stream sessions show last` | segments; no `capture_gap` |
| 2.7 | After a few minutes: `box2-stream transcript last` | the script's words, roughly |
| 2.8 | Open the session in the Director Console (SSH tunnel, `OWNER_COMMANDS.md` §10) and play it | you hear your voice; note whether it is clear, faint or absent |
| 2.9 | `python3 ~/box2-diag-ac141cf/tools/jetson/box2_audio_diag.py --home ~/box2-stream last --all` | `Speech recognized`, or the verdict that says why not |
| 2.10 | `box2-stream save last --title "stage test"` | saved |
| 2.11 | `box2-stream export last --dest ~/box2-exports`, then `box2-stream verify-export` with the printed folder | `OK`: every file matches `SHA256SUMS` and the ledger's hashes |
| 2.12 | `box2-stream acceptance-report --out ~/m5-acceptance-stagetest.md` | A1–A8 as far as they apply; A4 `PASS` if speech was recognized |

**Script for 2.4** (about two minutes):

1. Normal voice, 30 seconds: "This is the BOX 2 stage test. I am speaking at the microphone, at a normal
   level." Then anything you like.
2. 10 seconds of silence.
3. Quiet voice, 30 seconds.
4. Count from one to twenty, normal voice.
5. Step two metres back from the microphone and say: "This is two metres from the microphone."

## Part 3. Public isolation (AUTHORIZATION, separately; optional)

Only in a public test window you authorize. This checks the other direction: that the broadcast microphone
puts your voice on air when it should.

| Step | Do | Expected |
|---|---|---|
| 3.1 | `box2-stream rehearse --public 2` | the stage camera and microphone on Twitch |
| 3.2 | Speak at the performer's position | heard on Twitch (phone off the venue Wi-Fi) |
| 3.3 | `box2-stream restore-standby` | standby; the room's sound is no longer on air |

Compare 3.2 with 2.8. If the broadcast is heard but the rehearsal is silent, the two use different audio. Part
1, step 1.1, shows which.

## Results (fill in)

| Step | Date, time, by | Result | Evidence (no transcript text, no names) |
|---|---|---|---|
| 1.1 audio path | | NOT RUN | |
| 1.2 cc19 check | | NOT RUN | |
| 1.3 d0f5 check | | NOT RUN | |
| 1.4 synthetic speech | | NOT RUN | |
| 2.1–2.3 private rehearsal, isolation | | NOT RUN | |
| 2.6 segments, no gap | | NOT RUN | |
| 2.7 transcript | | NOT RUN | |
| 2.8 listened | | NOT RUN | |
| 2.9 audio check | | NOT RUN | |
| 2.10 save | | NOT RUN | |
| 2.11 checksum-verified export | | NOT RUN | |
| 2.12 acceptance report | | NOT RUN | |
| 3.1–3.3 public isolation | | NOT RUN (AUTHORIZATION) | |

Result is `PASS`, `FAIL`, `BLOCKED` or `NOT RUN`. The export and the session are private; keep them on your
own devices.
