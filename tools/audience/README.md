# Audience participation (offline prototype)

Reactions, topic suggestions, votes, time-extension requests, King of the Heckle and the disclosure of synthetic
laughter. Audience input is input, never authority: it cannot change the mode, the recording, the microphone,
the camera, the program or the set's time. Design, rules and acceptance: `docs/design/AUDIENCE_PARTICIPATION.md`.

| File | What it holds |
|---|---|
| `participation.py` | the rules, the moderation queues, polls, rounds, the laugh-track label |
| `__main__.py` | the offline simulator and a status print (never prints viewer ids) |
| `tests/` | synthetic chat only; one test wires it to the real stage hub with fake devices |
| `MANIFEST.sha256` | file checksums (checked by the tests) |

Nothing here connects to Twitch, Reddit, Facebook or the website.

Try it with a file of chat lines, one JSON object per line (`{"viewer": "a", "text": "!topic parking", "t": 1800000000}`):

```bash
python3 -m tools.audience --root /tmp/aud simulate chat.jsonl --public --set-running --enable topics,reactions,polls
```

```bash
python3 -m tools.audience --root /tmp/aud status
```

Without `--public` everything is dropped, as it would be in standby or the private room.
