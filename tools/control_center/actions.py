"""Every control the Control Center runs as a ``box2-stream`` command, with its exact argument list.

Each action builds a fixed argument list from validated form fields; nothing the browser sends reaches the
command line unchecked. An action is offered only when the installed version has its command
(:data:`tools.control_center.installed.CLI_CAPS`). Where the running broadcast reports the result, the action
names the live field and value to wait for, so the page shows *requested* and then *confirmed* (or *not
confirmed*), never just "done".

Not here, on purpose:
* Room camera, room microphone and public-stage authority: they go through the installed command layer's
  ``Control`` methods (the Director Console's own actions), which the authority kernel checks.
* Camera presets and manual camera moves: the installed version has no such command, and camera preset control
  waits for Issue #11. Presets 17 and 18 and the calibration are never written.
* Spotify or Suno as music sources: only the local library and the stage beds (rights, Issue #19).
* Service restarts and installs: they follow the guarded installer's procedure, not a button.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .installed import Installed

THEMES = {"classic": "Classic (evergreen)", "thanksgiving": "Thanksgiving", "black_friday": "Black Friday"}
SELECT_RULES = {"largest": "Largest person", "left": "Leftmost person", "right": "Rightmost person",
                "center": "Person nearest the centre"}
ONSTAGE_MODES = {"undertone": "Undertone (music stays quietly under the set)",
                 "bed": "Stage bed (instrumental groove during sets)",
                 "walkup": "Walk-up (8 s intro, then a dry set)"}
LOCAL_SOURCES = {"house": "Local music library", "beds": "Stage beds"}
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,39}")


class ActionError(ValueError):
    """Refused before anything ran: the message says why, in owner language."""


@dataclass(frozen=True)
class Action:
    name: str
    area: str
    label: str
    needs: str
    build: Callable[[Dict[str, str], Installed], List[str]]
    expect: Optional[Callable[[Dict[str, str]], Dict[str, Any]]] = None
    confirm: str = ""
    audit_fields: tuple = field(default_factory=tuple)


def _volume(form: Dict[str, str], key: str = "value") -> str:
    raw = (form.get(key) or "").strip()
    try:
        v = float(raw)
    except ValueError:
        raise ActionError("Volume must be a number from 0 to 100.")
    if v > 1.0:            # the page sends percent; the command takes 0.00 to 1.00
        v = v / 100.0
    if not 0.0 <= v <= 1.0:
        raise ActionError("Volume must be from 0 to 100.")
    return f"{v:.2f}"


def _choice(form: Dict[str, str], key: str, allowed: Dict[str, str]) -> str:
    value = (form.get(key) or "").strip().lower()
    if value not in allowed:
        raise ActionError(f"Choose one of: {', '.join(allowed.values())}.")
    return value


def _label(form: Dict[str, str]) -> Optional[str]:
    raw = (form.get("label") or "").strip()
    if not raw:
        return None
    if not LABEL.fullmatch(raw):
        raise ActionError("A clip label may use letters, numbers, spaces, - and _ (up to 40 characters).")
    return raw.replace(" ", "_")


def joke_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def legacy_jokes(inst: Installed) -> List[str]:
    """The old ticker list in ``jokes.json``, read the way the installed ``joke`` command reads it."""
    try:
        data = json.loads((inst.state / "jokes.json").read_text())
    except (OSError, ValueError):
        return []
    items = data.get("jokes", []) if isinstance(data, dict) else data if isinstance(data, list) else []
    return [str(x).strip() for x in items if str(x).strip()]


def _joke_remove(form: Dict[str, str], inst: Installed) -> List[str]:
    try:
        n = int(form.get("n", ""))
    except ValueError:
        raise ActionError("No line was chosen.")
    jokes = legacy_jokes(inst)
    if not 1 <= n <= len(jokes) or joke_digest(jokes[n - 1]) != form.get("digest", ""):
        raise ActionError("The old ticker list changed since this page loaded. Nothing was removed; reload and "
                          "try again.")
    return ["joke", "remove", str(n)]


def _clip_minutes(form: Dict[str, str], inst: Installed) -> List[str]:
    try:
        m = int(form.get("minutes", ""))
    except ValueError:
        raise ActionError("Minutes must be a whole number from 1 to 60.")
    if not 1 <= m <= 60:
        raise ActionError("Minutes must be from 1 to 60.")
    label = _label(form)
    # Always with a unit: a bare number would be read as minutes by some versions and seconds by none.
    return ["clip", f"{m}m"] + ([label] if label else [])


def _clip_last_set(form: Dict[str, str], inst: Installed) -> List[str]:
    label = _label(form)
    return ["clip", "--last-set"] + ([label] if label else [])


def _nvr_ack(form: Dict[str, str], inst: Installed) -> List[str]:
    return ["nvr-ack"]


def _const(*argv: str) -> Callable[[Dict[str, str], Installed], List[str]]:
    return lambda form, inst: list(argv)


def _expect(field_name: str, value: Any, within_s: float = 8.0) -> Callable[[Dict[str, str]], Dict[str, Any]]:
    return lambda form: {"field": field_name, "equals": value, "within_s": within_s}


ACTIONS: Dict[str, Action] = {a.name: a for a in [
    Action("music.on", "audio", "Music on", "music", _const("music", "on"), _expect("stream.music_mode", "on")),
    Action("music.off", "audio", "Music off", "music", _const("music", "off"), _expect("stream.music_mode", "off")),
    Action("music.auto", "audio", "Music automatic", "music", _const("music", "auto"),
           _expect("stream.music_mode", "auto")),
    Action("music.next", "audio", "Next track", "music", _const("music", "next"),
           lambda form: {"field": "stream.music_track", "changes": True, "within_s": 10.0}),
    Action("music.volume", "audio", "Music volume between sets", "music",
           lambda form, inst: ["music", "vol", _volume(form)], audit_fields=("value",)),
    Action("music.onstage-volume", "audio", "Music volume under a set", "music-onstage",
           lambda form, inst: ["music", "onstage-vol", _volume(form)], audit_fields=("value",)),
    Action("music.onstage-mode", "audio", "Music during sets", "music-onstage",
           lambda form, inst: ["music", _choice(form, "mode", ONSTAGE_MODES)], audit_fields=("mode",)),
    Action("music.source", "audio", "Music source", "dj-local",
           lambda form, inst: ["dj", _choice(form, "source", LOCAL_SOURCES)],
           lambda form: {"field": "stream.dj_mode", "equals": (form.get("source") or "").strip().lower(),
                         "within_s": 8.0}, audit_fields=("source",)),
    Action("captions.on", "audio", "Captions on", "captions", _const("captions", "on"),
           _expect("stream.captions_enabled", True)),
    Action("captions.off", "audio", "Captions off", "captions", _const("captions", "off"),
           _expect("stream.captions_enabled", False)),
    Action("ticker.joke-remove", "ticker", "Remove an old ticker line", "jokes", _joke_remove,
           audit_fields=("n",)),
    Action("ticker.theme", "ticker", "Broadcast theme", "theme",
           lambda form, inst: ["theme", _choice(form, "theme", THEMES)], audit_fields=("theme",)),
    Action("camera.select", "camera", "Who the camera follows", "select",
           lambda form, inst: ["select", _choice(form, "rule", SELECT_RULES)], audit_fields=("rule",)),
    Action("nvr.ack", "system", "Record that the NVR, SD cards and cloud do not record the room", "nvr-ack",
           _nvr_ack, confirm="I checked that the NVR, the camera SD cards and any cloud plan are not recording "
                             "the room on their own."),
    Action("clip.mark-set", "recordings", "Mark the start of a set", "mark-set", _const("mark-set")),
    Action("clip.last-set", "recordings", "Save the last set as a clip", "clip", _clip_last_set,
           audit_fields=("label",)),
    Action("clip.minutes", "recordings", "Save the last few minutes as a clip", "clip", _clip_minutes,
           audit_fields=("minutes", "label")),
]}


def available(inst: Installed, area: Optional[str] = None) -> Dict[str, bool]:
    return {name: inst.has(a.needs) for name, a in ACTIONS.items() if area is None or a.area == area}


def prepare(name: str, form: Dict[str, str], inst: Installed) -> List[str]:
    """Validates and returns the exact argument list, or raises :class:`ActionError`."""
    action = ACTIONS.get(name)
    if action is None:
        raise ActionError("Unknown control.")
    if not inst.has(action.needs):
        raise ActionError(f"{action.label}: not available in the installed version ({inst.revision}).")
    if action.confirm and form.get("confirm") != "yes":
        raise ActionError(f"Tick the confirmation first: {action.confirm}")
    return action.build(form, inst)
