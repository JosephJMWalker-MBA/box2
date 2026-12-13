"""Quick controls: the owner chooses which one-press controls sit on the Overview, from a fixed list.

Every choice is a control that already exists elsewhere in the Control Center, with the same checks:

* ``act:...`` runs an allow-listed command (:mod:`tools.control_center.actions`) with fixed values;
* ``dash:...`` is one of the installed Director Console's own buttons (it decides and confirms them itself).

Controls that put the stage on air, need typed values or need a confirmation box are not offered here; they
stay on their own pages. The choice is kept in ``<root>/control_center.json`` (mode 600), written atomically.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class QuickItem:
    id: str
    label: str
    kind: str                 # "act" or "dash"
    name: str                 # the action name or the Director Console action
    fields: Tuple[Tuple[str, str], ...] = ()
    cls: str = ""
    confirm: str = ""


CATALOG: Tuple[QuickItem, ...] = (
    QuickItem("dash:standby", "Standby (wall sign)", "dash", "standby"),
    QuickItem("dash:private", "Private room (no camera or mic)", "dash", "private"),
    QuickItem("dash:auto", "Nightly schedule", "dash", "auto"),
    QuickItem("dash:restore-standby", "End everything, standby", "dash", "restore-standby", cls="secondary",
              confirm="End every session and return to standby?"),
    QuickItem("act:music.on", "Music on", "act", "music.on"),
    QuickItem("act:music.off", "Music off", "act", "music.off"),
    QuickItem("act:music.auto", "Music automatic", "act", "music.auto"),
    QuickItem("act:music.next", "Next track", "act", "music.next"),
    QuickItem("act:captions.on", "Captions on", "act", "captions.on"),
    QuickItem("act:captions.off", "Captions off", "act", "captions.off"),
    QuickItem("act:camera.select.largest", "Camera: follow the largest person", "act", "camera.select",
              (("rule", "largest"),)),
    QuickItem("act:camera.select.left", "Camera: follow the leftmost person", "act", "camera.select",
              (("rule", "left"),)),
    QuickItem("act:camera.select.right", "Camera: follow the rightmost person", "act", "camera.select",
              (("rule", "right"),)),
    QuickItem("act:clip.mark-set", "Mark the start of a set", "act", "clip.mark-set"),
    QuickItem("act:clip.last-set", "Save the last set as a clip", "act", "clip.last-set"),
)
BY_ID: Dict[str, QuickItem] = {q.id: q for q in CATALOG}
DEFAULT = ("dash:standby", "dash:private", "dash:auto", "act:music.off", "act:music.auto", "act:captions.on")
MAX_ITEMS = 10


class QuickError(ValueError):
    pass


class QuickControls:
    def __init__(self, path: Path):
        self.path = path

    def chosen(self) -> List[QuickItem]:
        try:
            data = json.loads(self.path.read_text())
            ids = data.get("quick_controls") if isinstance(data, dict) else None
        except (OSError, ValueError):
            ids = None
        if not isinstance(ids, list):
            ids = list(DEFAULT)
        return [BY_ID[i] for i in ids if isinstance(i, str) and i in BY_ID][:MAX_ITEMS]

    def save(self, ids: Sequence[str]) -> List[QuickItem]:
        clean: List[str] = []
        for i in ids:
            if i not in BY_ID:
                raise QuickError(f"unknown control {i[:40]!r}")
            if i not in clean:
                clean.append(i)
        if len(clean) > MAX_ITEMS:
            raise QuickError(f"choose at most {MAX_ITEMS}")
        try:
            data = json.loads(self.path.read_text())
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        data["quick_controls"] = clean
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, self.path)
        return [BY_ID[i] for i in clean]


def parse_form(form: Dict[str, str]) -> List[str]:
    """The ticked ids, in the order of their position numbers (ties keep catalog order)."""
    ticked = [x for x in form.get("item", "").split("\n") if x]
    def pos(i: str) -> Tuple[int, int]:
        try:
            p = int(form.get(f"pos:{i}", "") or 99)
        except ValueError:
            p = 99
        return (p, [q.id for q in CATALOG].index(i) if i in BY_ID else 999)
    return sorted(ticked, key=pos)


def describe(item: QuickItem, available: Optional[bool]) -> str:
    return item.label + ("" if available in (None, True) else " (not in the installed version)")
