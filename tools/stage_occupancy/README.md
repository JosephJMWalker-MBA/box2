# Stage occupancy (offline reference, not deployed)

The physical stage as the microphone's spatial boundary: "If I'm on stage, pick it up. If I'm off stage, mute it."

- `policy.py`: the pure policy (body evidence in a calibrated floor polygon → occupied / vacant / unknown), microphone eligibility (authority AND provenance AND fresh occupancy), and events that grant nothing.
- `tests/test_policy.py`: the acceptance tests (synthetic body boxes, fake monotonic clock).

It imports nothing from the broadcast and has no camera, audio or network access. Design, evaluation of the deployed camera geometry and the integration plan: `docs/design/STAGE_OCCUPANCY.md`.

    python3 -m unittest tools.stage_occupancy.tests.test_policy
