"""The stage director's broadcast router for integration candidate R2 (``box2_stage_gate.py`` on the Jetson).

The director and the renderer are separate processes. They meet in one private folder:

* the director writes ``stage_hold.json`` ``{"v": 1, "hold": true, "set": <set id>, "t": <epoch>}`` and keeps
  refreshing ``t`` while the cut lasts (the renderer ignores a hold older than 5 s);
* the renderer answers in ``stage_hold_ack.json`` with what it actually did since the hold began: whether it drew
  any room frame, whether it drew the house canvas, and the stage microphone gate's level.

``verify`` is True only for a fresh acknowledgement of *this* set showing no room frame, the house canvas and a
closed microphone (gate 0). Anything else (no answer, an old answer, another set's answer, a torn file) is not
verification, and the director then suppresses the alarm and the preset move.

The hold restricts and never grants: it does not change the operating mode, the authorities or the camera. If
the director stops refreshing it, the broadcast returns to whatever the authority kernel allows, and the
director, no longer verified, takes no action in the room.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

HOLD_FILE = "stage_hold.json"
ACK_FILE = "stage_hold_ack.json"
REFRESH_S = 1.0        # well inside the renderer's 5 s staleness
ACK_FRESH_S = 2.0      # the renderer acknowledges on its 0.5 s authority poll


def _write_atomic(path: Path, body: Dict[str, Any]) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(body, sort_keys=True))
    os.replace(tmp, path)


class FileRouter:
    physical = False        # a file in a private folder; the renderer does the switching

    def __init__(self, folder: Path, set_id: Callable[[], Optional[str]] = lambda: None,
                 wall: Callable[[], float] = time.time):
        self.folder = Path(folder).expanduser()
        self.set_id, self.wall = set_id, wall
        self.holding = False
        self.neutral_on = False
        self._set: Optional[str] = None
        self._since = 0.0
        self._written = -1e9
        self.last_ack: Optional[Dict[str, Any]] = None

    # --------------------------------------------------------------------------------- director calls
    def cut_to_house(self) -> None:
        self.holding = True
        self._set = self.set_id() or f"set-{int(self.wall())}"
        self._since = self.wall()
        self._write()

    def isolate_stage_audio(self) -> None:
        # The renderer isolates the stage microphone for the same hold: one file, one request.
        if not self.holding:
            self.cut_to_house()

    def verify(self) -> Optional[bool]:
        self.heartbeat()
        ack = self._read_ack()
        self.last_ack = ack
        if not self.holding or ack is None:
            return False
        now = self.wall()
        try:
            fresh = now - float(ack.get("t", 0.0)) <= ACK_FRESH_S and float(ack.get("t", 0.0)) >= self._since
        except (TypeError, ValueError):
            return False
        return bool(fresh and ack.get("v") == 1 and ack.get("set") == self._set
                    and ack.get("room_frames_since_hold") is False
                    and ack.get("house_frame_since_hold") is True
                    and ack.get("mic_gate") is not None and float(ack["mic_gate"]) == 0.0)

    def neutral(self) -> None:
        # The hold already shows the house canvas with the stage microphone closed; this only records the ask.
        self.neutral_on = True
        if self.holding:
            self._write()

    def release(self) -> None:
        self.holding = False
        self.neutral_on = False
        self._write()

    # ---------------------------------------------------------------------------------------- upkeep
    def heartbeat(self) -> None:
        """Called on every hub tick: keep a live hold fresh."""
        if self.holding and self.wall() - self._written >= REFRESH_S:
            self._write()

    def _write(self) -> None:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        body = {"v": 1, "hold": self.holding, "set": self._set, "t": round(self.wall(), 3)}
        if self.neutral_on:
            body["neutral"] = True
        _write_atomic(self.folder / HOLD_FILE, body)
        self._written = self.wall()

    def _read_ack(self) -> Optional[Dict[str, Any]]:
        try:
            d = json.loads((self.folder / ACK_FILE).read_text())
        except (OSError, ValueError):
            return None
        return d if isinstance(d, dict) else None
