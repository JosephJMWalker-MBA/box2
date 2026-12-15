"""What each part of the Control Center actually does to the venue right now: live, saved, or waiting.

Every control and area is in one of these states, shown in words (never by colour alone):

* **Live**: acts on the running broadcast or the room now, and the page shows what the broadcast reports;
* **Saved, not on air**: kept on the Jetson, but nothing goes on air until a separate step (for example the
  ticker's Apply, or loading a package once the renderer integration is accepted);
* **Awaiting integration**: built and tested offline, not connected to the broadcast yet, with the gate that
  holds it;
* **Read only**: shows information, changes nothing;
* **Not available**: the installed version does not have it, or it waits for a named issue.

Where the state can be worked out (the ticker, the stage-screen server, the installed version's commands) it
is; otherwise it is fixed by what is installed. Nothing here grants or changes any authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence

LIVE, SAVED, WAITING, READONLY, UNAVAILABLE = "live", "saved", "waiting", "readonly", "unavailable"
LABELS = {LIVE: "Live", SAVED: "Saved, not on air", WAITING: "Awaiting integration", READONLY: "Read only",
          UNAVAILABLE: "Not available"}


@dataclass(frozen=True)
class Feature:
    name: str
    page: str
    state: str
    note: str


def badge(state: str, esc: Callable[[str], str]) -> str:
    return f"<span class='badge b-{esc(state)}'>{esc(LABELS.get(state, state))}</span>"


def ticker_state(saved_lines: Sequence[str], on_air: Optional[Sequence[str]], has_rows: bool) -> Feature:
    if not has_rows:
        return Feature("Programmable ticker lines", "/ticker", READONLY,
                       "No lines saved here; the broadcast shows its own ticker lines.")
    if on_air is None:
        return Feature("Programmable ticker lines", "/ticker", SAVED,
                       "The broadcast's ticker file could not be read, so it is not known what is on air.")
    if list(saved_lines) == list(on_air):
        return Feature("Programmable ticker lines", "/ticker", LIVE, "The saved lines are what the broadcast shows.")
    return Feature("Programmable ticker lines", "/ticker", SAVED,
                   "Saved lines differ from what the broadcast shows: press Apply on the Ticker page to put them "
                   "on air (or they have expired since the last Apply).")


def catalog(*, has: Callable[[str], bool], ticker: Feature, screens_up: Optional[bool], preview_ok: bool,
            show_card: bool) -> List[Feature]:
    def cmd(cap: str, name: str, page: str, note: str) -> Feature:
        return Feature(name, page, LIVE if has(cap) else UNAVAILABLE,
                       note if has(cap) else "Not in the installed version.")
    out = [
        Feature("Modes, rehearsals, public recording", "/broadcast", LIVE,
                "The installed Director Console's own controls and confirmations."),
        Feature("Show card (tonight's automatic start)", "/broadcast", LIVE if show_card else UNAVAILABLE,
                "Shown by the installed version." if show_card else "Not in the installed version."),
        cmd("music", "Music on, off, automatic, next, volumes", "/audio",
            "Confirmed when the broadcast reports the new setting."),
        cmd("captions", "Captions on or off", "/audio", "Confirmed when the broadcast reports it."),
        cmd("dj-local", "Music source (local library or stage beds)", "/audio",
            "Confirmed when the broadcast reports it. Spotify and Suno are not offered (rights, Issue #19)."),
        cmd("select", "Who the camera follows", "/camera", "The broadcast does not report the rule back."),
        cmd("theme", "Broadcast theme", "/ticker", "Written to the file the broadcast reads."),
        ticker,
        cmd("clip", "Saving clips", "/exports", "Clips stay on this Jetson."),
        Feature("Broadcast preview", "/", READONLY if preview_ok else UNAVAILABLE,
                "From the broadcast's own clip ring, about 15 to 30 s late." if preview_ok else
                "The broadcast's clip ring is off or not reporting."),
        Feature("Stage screens (pairing, keys)", "/screens",
                LIVE if screens_up else (UNAVAILABLE if screens_up is False else READONLY),
                "The stage-screen server answers." if screens_up else
                "The stage-screen server is not running here (it needs the owner's approval to reach the TV)."),
        Feature("Material review and Big Joke export", "/review", SAVED,
                "Decisions are saved on this Jetson; the export is a download. Never on air."),
        Feature("Production workspace (drafts, stories, media, breaks, templates, rehearsal)", "/workspace", SAVED,
                "Drafts on this Jetson; nothing goes on air until a draft is sent, checked and loaded."),
        Feature("Weekly packages (upload, check, load)", "/packages", SAVED,
                "Kept on the Jetson. Nothing reaches the broadcast until the renderer integration is accepted."),
        Feature("Program engine (Newsroom, Roasts, Picture This, Improv Arena)", "/control", WAITING,
                "Runs the program clock and the stage screen. On the broadcast only after P1 acceptance and the "
                "renderer integration (Issues #18, #22)."),
        Feature("Program schedule", "/schedule", SAVED,
                "Used by the program engine and the ticker's guide lines; the nightly show window is the "
                "broadcast's own."),
        Feature("Program sound (intros, video sound, announcements)", "/control", WAITING,
                "Needs the mixer integration (Issue #22)."),
        Feature("Spoken commands", "/control", WAITING,
                "Needs the caption integration and occupancy-gated microphone eligibility."),
        Feature("Stage occupancy (microphone eligibility)", "/camera", WAITING,
                "Offline candidate; needs P1 acceptance, a camera-position decision and a floor measurement."),
        Feature("Stage lighting and overtime enforcement", "/camera", WAITING,
                "Offline candidate with fake hardware (Issue #11, Dec 7 direction); no light or alarm is switched."),
        Feature("Audience participation (reactions, topics, votes, extensions, King of the Heckle)", "/audience",
                WAITING, "Offline prototype; no chat or website connection. Moderation is saved on this Jetson."),
        Feature("Maintenance (closures, safe hold, closed nights, return to the schedule)", "/maintenance",
                LIVE if show_card else UNAVAILABLE,
                "Begin and return use the broadcast's own safe hold and nightly schedule; closed nights stop the "
                "program schedule and are a download for the booking site." if show_card else
                "The installed version has no safe hold (show controls), so maintenance cannot begin."),
        Feature("Camera presets and manual moves", "/camera", UNAVAILABLE, "Waits for Issue #11."),
        Feature("Bookings", "/schedule", UNAVAILABLE, "Kept by the website; not connected to the Jetson."),
    ]
    return out


def summary(features: Sequence[Feature]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for f in features:
        out[f.state] = out.get(f.state, 0) + 1
    return out
