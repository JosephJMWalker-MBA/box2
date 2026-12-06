# ChessHeat fixtures: provenance

| File | What it is | Source | SHA-256 |
|---|---|---|---|
| `real_attribution_startpos.json` | **Real ChessHeat output.** An attribution viewer record for the starting position, from Stockfish 18 at 100,000 nodes. | `viewer_test.json` in github.com/JosephJMWalker-MBA/ChessHeat at `4082782d8be12b18ec17e065faebe3fca9afe8bd` (2026-09-27), byte-for-byte | `c1678d77971a104bfb922c08cd43c40ff562b825427996db0c11a2a042e7c6f5` |
| `real_paired_e2e4.json` | **Real ChessHeat output.** A paired transition record for 1. e4, from Stockfish 18 at 100,000 nodes. | `viewer_delta_test.json`, same commit, byte-for-byte | `f0dd7979960481ccc1f145569c8530eadd46782c4d4fee4bf17162d2d75cd822` |
| `synthetic_recurrence.json` | **SYNTHETIC.** Recurrence values made up for layout tests. They are marked `box2_synthetic`, and the board is watermarked. | written for BOX 2 | n/a |
| `synthetic_studies.json` | **SYNTHETIC.** One valid study and two that must be rejected: no validator, and a side to move that contradicts the FEN. The valid study is a one-move back-rank mate; the move was checked by hand. | written for BOX 2 | n/a |

ChessHeat calls the real records research inspection layers, not a validated heat model. BOX 2 shows them
with that caveat and computes nothing from them except the ChessHeat viewer's own display aggregation.
