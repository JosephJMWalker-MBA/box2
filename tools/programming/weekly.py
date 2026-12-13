"""Weekly content production: build Friday's program package step by step, then check it.

One folder per week. Each command changes ``PACKAGE.json`` and the files it names, and checks the segment it
changed with the package loader's own rules before keeping the change (a refused change leaves the folder as it
was). ``check`` runs the full loader, the same check every show runs, and compares each segment's length with
its slot in the program schedule. Works on the Mac or the Jetson; nothing here touches the broadcast.

Typical week::

    weekly new ~/Box2/2026-12-18 --date 2026-12-18
    weekly story ~/Box2/2026-12-18 --reported --headline "..." --source "Example Wire" \\
        --url https://example.org/a --published 2026-12-17 --verified-by Host --summary "..."
    weekly images ~/Box2/2026-12-18 roasts ~/Downloads/roasts/*.png --rights generated
    weekly images ~/Box2/2026-12-18 picture-this ~/Downloads/pt/*.png --rights generated --shuffle
    weekly timing ~/Box2/2026-12-18 roasts --dwell 117 --card 3
    weekly clear ~/Box2/2026-12-18 --by Owner --statement "Generated for Box 2; cleared for broadcast"
    weekly check ~/Box2/2026-12-18
    weekly preview ~/Box2/2026-12-18 ~/Box2/2026-12-18-contact.jpg

Picture This stays concealed: its files are renamed to numbers as they are added, the tool never prints a
concealed file's name, and the contact sheet shows a numbered card in place of each concealed picture (it
never decodes them).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import package as P
from . import schedule as S
from . import text as T

TEMPLATE_SEGMENTS: Dict[str, Dict[str, Any]] = {
    "newsroom": {"id": "newsroom", "format": "newsroom", "title": "Yurrmom Newsroom", "mode": "prepared",
                 "stories": []},
    "roasts": {"id": "roasts", "format": "visual", "title": "Yurrmom Roasts", "mode": "blind", "card_s": 3,
               "advance": {"auto": True, "dwell_s": 117}, "items": []},
    "picture-this": {"id": "picture-this", "format": "visual", "title": "Picture This", "mode": "blind",
                     "concealed": True, "card_s": 3, "advance": {"auto": True, "dwell_s": 117}, "items": []},
    "improv": {"id": "improv", "format": "improv", "title": "Improv Arena", "mode": "blind", "topics": 10},
}
NEAR_S = 120.0                    # a segment within two minutes of its slot counts as a fit


class WeeklyError(P.PackageError):
    pass


# ------------------------------------------------------------------------------------------ the draft
def _read(folder: Path) -> Dict[str, Any]:
    try:
        data = json.loads((folder / P.MANIFEST).read_text())
    except (OSError, ValueError):
        raise WeeklyError(f"{folder} has no readable {P.MANIFEST}: start with 'new'") from None
    if not isinstance(data, dict) or data.get("format") != P.FORMAT:
        raise WeeklyError(f"{P.MANIFEST} is not a {P.FORMAT} file")
    return data


def _write(folder: Path, data: Dict[str, Any]) -> None:
    tmp = folder / f".{P.MANIFEST}.tmp"
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, folder / P.MANIFEST)


def _segment(data: Dict[str, Any], sid: str) -> Dict[str, Any]:
    for s in data.get("segments") or []:
        if s.get("id") == sid:
            return s
    raise WeeklyError(f"no segment {sid!r} in this package (segments: "
                      f"{', '.join(s.get('id', '?') for s in data.get('segments') or [])})")


def _validate(folder: Path, data: Dict[str, Any], sid: str) -> None:
    """The loader's own rules for one segment (integrity, rights, news rules, concealment)."""
    seg = _segment(data, sid)
    try:
        pkg_date = T.iso_date(data.get("date"), "date")
        P._Parser(folder, data).segment(seg, 1, pkg_date)
    except P.PackageError:
        raise
    except T.ContentError as exc:
        raise WeeklyError(f"segment {sid}: text refused" + ("" if seg.get("concealed") else f" ({exc})")) from None


def _change(folder: Path, sid: str, fn, added: Sequence[Path] = ()) -> Dict[str, Any]:
    """Apply ``fn(data)``, validate the segment, keep it; on refusal remove ``added`` files and keep the old
    manifest."""
    data = _read(folder)
    try:
        fn(data)
        _validate(folder, data, sid)
    except BaseException:
        for p in added:
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        raise
    _write(folder, data)
    return data


def _next_number(seg: Dict[str, Any], key: str) -> int:
    nums = [int(str(i.get("id", "")).split("-")[-1]) for i in seg.get(key) or []
            if str(i.get("id", "")).split("-")[-1].isdigit()]
    return max(nums or [0]) + 1


def _copy_in(src: Path, folder: Path, rel: str, kind: str) -> Tuple[Path, str]:
    src = Path(src)
    if src.is_symlink() or not src.is_file():
        raise WeeklyError("a file to add is missing or not a regular file")
    limit = P.MAX_VIDEO if kind == "video" else P.MAX_STILL
    if not 0 < src.stat().st_size <= limit:
        raise WeeklyError(f"a file to add is empty or larger than {limit // (1024 * 1024)} MB")
    if not P._magic_ok(src, kind):
        raise WeeklyError(f"a file to add is not a real {'MP4' if kind == 'video' else 'JPEG or PNG'}")
    dst = folder / rel
    if dst.exists():
        raise WeeklyError("the package already has a file with that number")
    dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    os.chmod(dst, 0o600)
    return dst, P.sha256_file(dst)


def _asset(rel: str, sha: str, rights: str, license_: str, generated: bool, kind: str = "still") -> Dict[str, Any]:
    a: Dict[str, Any] = {"file": rel, "sha256": sha, "rights": rights, "generated": generated}
    if kind == "video":
        a["kind"] = "video"
    if license_:
        a["license"] = license_
    return a


def _ext(path: Path, kind: str) -> str:
    if kind == "video":
        return ".mp4"
    return ".png" if path.suffix.lower() == ".png" else ".jpg"


# ------------------------------------------------------------------------------------------ commands
def new(folder: Path, show_date: date, package_id: str = "", without: Sequence[str] = ()) -> Path:
    folder = Path(folder)
    if folder.exists() and any(folder.iterdir()):
        raise WeeklyError("the folder exists and is not empty")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    segs = [json.loads(json.dumps(v)) for k, v in TEMPLATE_SEGMENTS.items() if k not in without]
    data = {"format": P.FORMAT, "version": 1, "id": package_id or f"friday-{show_date.isoformat()}",
            "date": show_date.isoformat(), "timezone": "America/New_York",
            "rights": {"cleared_by": "", "cleared_at": "", "statement": ""},
            "segments": segs, "order": [s["id"] for s in segs]}
    _write(folder, data)
    return folder


def add_story(folder: Path, headline: str, kind: str, *, source: str = "", url: str = "", published: str = "",
              verified_by: str = "", verified_at: str = "", summary: str = "", comments: Sequence[str] = (),
              image: Optional[Path] = None, rights: str = "", license_: str = "", sid: str = "newsroom") -> str:
    added: List[Path] = []
    holder: Dict[str, str] = {}

    def fn(data):
        seg = _segment(data, sid)
        if seg.get("format") != "newsroom":
            raise WeeklyError(f"{sid} is not a newsroom segment")
        n = _next_number(seg, "stories")
        story: Dict[str, Any] = {"id": f"story-{n}", "kind": kind, "headline": headline}
        if kind == "reported":
            story.update({"headline_source": "verbatim",
                          "source": {"name": source, "url": url, "published": published},
                          "verified": {"by": verified_by, "at": verified_at or date.today().isoformat()}})
            if summary:
                story["summary"] = summary
        if comments:
            story["commentary"] = [{"text": c, "kind": "observation" if kind == "reported" else "satire"}
                                   for c in comments]
        if image is not None:
            if not rights:
                raise WeeklyError("an image needs --rights")
            rel = f"news/{n:02d}{_ext(Path(image), 'still')}"
            dst, sha = _copy_in(Path(image), folder, rel, "still")
            added.append(dst)
            story["visual"] = dict(_asset(rel, sha, rights, license_, rights == "generated"),
                                   kind="satirical_illustration" if rights == "generated" else
                                   ("source_image" if rights == "licensed" else "graphic"))
        seg.setdefault("stories", []).append(story)
        holder["id"] = story["id"]

    _change(folder, sid, fn, added)
    return holder["id"]


def _prepared_sound(src: Path, folder: Path, rel: str, prepare: Optional[Any] = None) -> Tuple[Path, str]:
    """A sound (or a video's sound track) prepared into the package as 48 kHz stereo WAV."""
    from . import audio as A
    dst = folder / rel
    if dst.exists():
        raise WeeklyError("the package already has a sound with that number")
    try:
        sha = (prepare or A.prepare)(Path(src), dst)
    except A.AudioError as exc:
        raise WeeklyError(f"sound refused: {exc}") from None
    return dst, sha


def add_sound(folder: Path, sid: str, role: str, src: Path, rights: str, license_: str = "",
              prepare: Optional[Any] = None) -> str:
    """An intro, transition or closing sting, or one more canned laughter, prepared and added to a segment.
    A sting replaces the one before it (its file is removed once the change is kept)."""
    if role not in P.SOUND_ROLES + ("laughter",):
        raise WeeklyError(f"role is one of {', '.join(P.SOUND_ROLES + ('laughter',))}")
    new_files: List[Path] = []
    old_files: List[Path] = []
    holder: Dict[str, str] = {}

    def fn(data):
        seg = _segment(data, sid)
        sounds = seg.setdefault("sounds", {})
        used = {int(Path(a["file"]).stem) for a in ([v for k, v in sounds.items() if k != "laughter"]
                                                    + list(sounds.get("laughter") or []))
                if Path(a["file"]).stem.isdigit()}
        n = max(used | {0}) + 1
        rel = f"sounds/{sid}/{n:02d}.wav"
        dst, sha = _prepared_sound(src, folder, rel, prepare)
        new_files.append(dst)
        a = _asset(rel, sha, rights, license_, rights == "generated")
        if role == "laughter":
            sounds.setdefault("laughter", []).append(a)
        else:
            if sounds.get(role):
                old_files.append(folder / sounds[role]["file"])
            sounds[role] = a
        holder["rel"] = rel

    _change(folder, sid, fn, new_files)
    for f in old_files:
        f.unlink(missing_ok=True)
    return holder["rel"]


def add_images(folder: Path, sid: str, paths: Sequence[Path], rights: str, license_: str = "",
               shuffle: bool = False, label: str = "", video_duration: Optional[float] = None,
               with_sound: bool = False, prepare: Optional[Any] = None) -> List[int]:
    """Add stills (or one video with ``video_duration``) to a visual segment. Returns the new numbers."""
    paths = list(paths)
    if not paths:
        raise WeeklyError("no files named")
    if shuffle:
        secrets.SystemRandom().shuffle(paths)
    added: List[Path] = []
    numbers: List[int] = []

    def fn(data):
        seg = _segment(data, sid)
        if seg.get("format") != "visual":
            raise WeeklyError(f"{sid} is not a visual segment")
        concealed = bool(seg.get("concealed"))
        n = _next_number(seg, "items")
        for path in paths:
            kind = "video" if video_duration is not None else "still"
            rel = f"{sid}/{n:02d}{_ext(Path(path), kind)}"
            dst, sha = _copy_in(Path(path), folder, rel, kind)
            added.append(dst)
            item: Dict[str, Any] = {"id": f"{n:02d}", "kind": "video" if kind == "video" else "image",
                                    "visual": _asset(rel, sha, rights, license_, rights == "generated", kind)}
            if kind == "video":
                item["duration_s"] = video_duration
                if with_sound:
                    srel = f"{sid}/{n:02d}.wav"
                    sdst, ssha = _prepared_sound(Path(path), folder, srel, prepare)
                    added.append(sdst)
                    item["sound"] = _asset(srel, ssha, rights, license_, rights == "generated")
            if label and not concealed:
                item["label"] = label
            seg.setdefault("items", []).append(item)
            numbers.append(n)
            n += 1

    _change(folder, sid, fn, added)
    return numbers


def remove_item(folder: Path, sid: str, number: int) -> None:
    removed: List[str] = []

    def fn(data):
        seg = _segment(data, sid)
        key = "stories" if seg.get("format") == "newsroom" else "items"
        keep = []
        for it in seg.get(key) or []:
            if str(it.get("id", "")).split("-")[-1].isdigit() and int(str(it["id"]).split("-")[-1]) == number:
                for k in ("visual", "sound"):
                    if it.get(k):
                        removed.append(it[k]["file"])
                continue
            keep.append(it)
        if len(keep) == len(seg.get(key) or []):
            raise WeeklyError(f"{sid} has no item numbered {number:02d}")
        seg[key] = keep

    data = _read(folder)
    fn(data)                                       # a segment may become empty: kept, and 'check' says so
    _write(folder, data)
    for rel in removed:
        (folder / rel).unlink(missing_ok=True)


def set_timing(folder: Path, sid: str, dwell: Optional[float] = None, card: Optional[float] = None,
               manual: bool = False, auto: bool = False, topics: Optional[int] = None, title: str = "") -> None:
    def fn(data):
        seg = _segment(data, sid)
        if title:
            seg["title"] = title
        if seg.get("format") == "improv":
            if dwell is not None or card is not None or auto:
                raise WeeklyError("Improv Arena has no timer: a topic holds while it works (use --topics)")
            if topics is not None:
                seg["topics"] = topics
            return
        if topics is not None:
            raise WeeklyError("--topics is for Improv Arena")
        adv = dict(seg.get("advance") or {})
        if manual:
            adv = {"auto": False}
        if auto or dwell is not None:
            adv["auto"] = True
            adv["dwell_s"] = dwell if dwell is not None else adv.get("dwell_s", 60)
        seg["advance"] = adv
        if card is not None:
            if seg.get("format") != "visual":
                raise WeeklyError("--card is for visual segments")
            seg["card_s"] = card

    data = _read(folder)
    fn(data)
    seg = _segment(data, sid)
    if seg.get("items") or seg.get("stories") or seg.get("format") == "improv":
        _validate(folder, data, sid)
    _write(folder, data)


def clear_rights(folder: Path, by: str, statement: str, at: Optional[date] = None) -> None:
    data = _read(folder)
    data["rights"] = {"cleared_by": T.line(by, "cleared by", max_len=40, link_domains=()),
                      "cleared_at": (at or date.today()).isoformat(),
                      "statement": T.line(statement, "rights statement", max_len=200)}
    _write(folder, data)


# ------------------------------------------------------------------------------------------- checks
def segment_length(seg: P.Segment) -> Optional[float]:
    """Seconds a timed segment runs on its own; None when any item waits for a command."""
    total = 0.0
    for it in seg.items:
        if it.dwell_s is None:
            return None
        total += it.dwell_s + (seg.card_s if seg.format == "visual" and it.role == "item" else 0.0)
    return total


def check(folder: Path, sched: Optional[S.ProgramSchedule] = None) -> Tuple[bool, List[str]]:
    """(ready, lines). Ready means the package loads; the schedule notes never block it."""
    try:
        pkg = P.load(Path(folder))
    except P.PackageError as exc:
        return False, [f"NOT READY: {exc}"]
    lines = P.summary_lines(pkg)
    sched = sched or S.ProgramSchedule.from_dict(S.FRIDAY_DEFAULT)
    occ = {o.block.segment: o for o in sched.occurrences(pkg.date) if o.block.segment}
    notes = []
    if not occ:
        notes.append(f"note: the program schedule has no segments on {pkg.date.isoformat()} "
                     f"({pkg.date.strftime('%A')}): the package can still be started by hand")
    for sid, o in occ.items():
        if sid not in pkg.segments:
            notes.append(f"note: the schedule runs {sid} that night, but this package has no {sid}: that slot "
                         "shows nothing")
    for sid in pkg.order:
        seg = pkg.segments[sid]
        o = occ.get(sid)
        length = segment_length(seg)
        if o is None:
            if occ:
                notes.append(f"note: {sid} has no slot in the schedule that night: it runs only when started by hand")
            continue
        slot = o.end_epoch - o.start_epoch
        if length is None:
            notes.append(f"{sid}: advanced by hand, slot {slot / 60:.0f} min")
        elif length > slot + 1e-6:
            notes.append(f"note: {sid} runs {length / 60:.1f} min, longer than its {slot / 60:.0f}-min slot: the next "
                         "scheduled segment does not start until it ends or is ended")
        elif slot - length > NEAR_S:
            notes.append(f"note: {sid} runs {length / 60:.1f} min, {(slot - length) / 60:.1f} min short of its "
                         f"{slot / 60:.0f}-min slot: the panel clears and waits for the next segment")
        else:
            notes.append(f"{sid}: {length / 60:.1f} min in its {slot / 60:.0f}-min slot")
    return True, lines + notes + ["READY: the package loads with every check the show runs"]


def preview(folder: Path, out: Path, thumb: Tuple[int, int] = (320, 180), columns: int = 5) -> Path:
    """A contact sheet. Concealed items appear as numbered cards only: their files are never decoded."""
    import cv2
    import numpy as np

    from . import panels
    pkg = P.load(Path(folder))
    w, h = thumb
    tiles: List[Any] = []
    for sid in pkg.order:
        seg = pkg.segments[sid]
        tiles.append(("header", seg.title + (" (concealed: numbers only)" if seg.concealed else "")))
        count = seg.item_count()
        for it in seg.items:
            if seg.concealed and it.role == "item":
                img = panels.numbered_card(thumb, seg.title, it.number, count)
            elif it.asset is not None and it.asset.kind == "still":
                raw = cv2.imread(str(pkg.path(it.asset.file)), cv2.IMREAD_COLOR)
                img = panels.text_card(thumb, seg.title, "unreadable image") if raw is None else \
                    cv2.resize(raw, thumb, interpolation=cv2.INTER_AREA)
                if it.label and raw is not None:
                    panels.Ly._draw_label(img, it.label)
            elif it.asset is not None:
                img = panels.text_card(thumb, seg.title, f"video {it.number}", f"{it.duration_s:g} s")
            else:
                img = panels.text_card(thumb, seg.title, it.text or it.kind, it.subtext, it.label)
            tiles.append(("tile", img))
    rows: List[Any] = []
    row: List[Any] = []

    def flush():
        if row:
            blank = np.zeros((h, w, 3), dtype=np.uint8)
            rows.append(np.hstack(row + [blank] * (columns - len(row))))
            row.clear()

    for kind, val in tiles:
        if kind == "header":
            flush()
            band = np.full((40, w * columns, 3), 30, dtype=np.uint8)
            cv2.putText(band, val[:80], (10, 28), cv2.FONT_HERSHEY_DUPLEX, 0.8, (240, 240, 240), 1, cv2.LINE_AA)
            rows.append(band)
        else:
            row.append(val)
            if len(row) == columns:
                flush()
    flush()
    sheet = np.vstack(rows) if rows else np.zeros((h, w, 3), dtype=np.uint8)
    out = Path(out)
    ok, buf = cv2.imencode(".jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise WeeklyError("the contact sheet could not be encoded")
    out.write_bytes(buf.tobytes())
    os.chmod(out, 0o600)
    return out


# ----------------------------------------------------------------------------------------------- CLI
def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.weekly", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("new", help="start a week's package folder")
    p.add_argument("folder", type=Path)
    p.add_argument("--date", required=True, type=date.fromisoformat)
    p.add_argument("--id", default="")
    p.add_argument("--without", action="append", default=[], choices=sorted(TEMPLATE_SEGMENTS))
    p = sub.add_parser("story", help="add a Newsroom story")
    p.add_argument("folder", type=Path)
    k = p.add_mutually_exclusive_group(required=True)
    k.add_argument("--reported", action="store_true", help="a real story: the source's own headline")
    k.add_argument("--satire", action="store_true", help="satire: always labelled, never sourced")
    p.add_argument("--headline", required=True)
    p.add_argument("--source", default="")
    p.add_argument("--url", default="")
    p.add_argument("--published", default="")
    p.add_argument("--verified-by", default="")
    p.add_argument("--verified-at", default="")
    p.add_argument("--summary", default="")
    p.add_argument("--comment", action="append", default=[], help="host-only commentary (repeatable)")
    p.add_argument("--image", type=Path)
    p.add_argument("--rights", default="", choices=("",) + P.RIGHTS)
    p.add_argument("--license", default="")
    p.add_argument("--segment", default="newsroom")
    p = sub.add_parser("images", help="add pictures to a visual segment (concealed: numbers only)")
    p.add_argument("folder", type=Path)
    p.add_argument("segment")
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--rights", required=True, choices=P.RIGHTS)
    p.add_argument("--license", default="")
    p.add_argument("--shuffle", action="store_true")
    p.add_argument("--label", default="")
    p = sub.add_parser("video", help="add one video to a visual segment")
    p.add_argument("folder", type=Path)
    p.add_argument("segment")
    p.add_argument("file", type=Path)
    p.add_argument("--duration", required=True, type=float, help="its length in seconds")
    p.add_argument("--rights", required=True, choices=P.RIGHTS)
    p.add_argument("--license", default="")
    p.add_argument("--with-sound", action="store_true", help="prepare and keep the video's sound track")
    p = sub.add_parser("sound", help="add a sting (intro, transition, closing) or canned laughter to a segment")
    p.add_argument("folder", type=Path)
    p.add_argument("segment")
    p.add_argument("role", choices=P.SOUND_ROLES + ("laughter",))
    p.add_argument("file", type=Path)
    p.add_argument("--rights", required=True, choices=P.RIGHTS)
    p.add_argument("--license", default="")
    p = sub.add_parser("remove", help="remove an item by number")
    p.add_argument("folder", type=Path)
    p.add_argument("segment")
    p.add_argument("number", type=int)
    p = sub.add_parser("timing", help="segment timing and title")
    p.add_argument("folder", type=Path)
    p.add_argument("segment")
    p.add_argument("--dwell", type=float, help="seconds each item stays (turns automatic advance on)")
    p.add_argument("--card", type=float, help="seconds of the numbered card before each picture")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--manual", action="store_true", help="advance only by command")
    g.add_argument("--auto", action="store_true")
    p.add_argument("--topics", type=int, help="Improv Arena: topics per session")
    p.add_argument("--title", default="")
    p = sub.add_parser("clear", help="record your publication-rights clearance")
    p.add_argument("folder", type=Path)
    p.add_argument("--by", required=True)
    p.add_argument("--statement", required=True)
    p = sub.add_parser("check", help="full check, and the fit with the program schedule")
    p.add_argument("folder", type=Path)
    p.add_argument("--schedule", type=Path, help="a program_schedule.json (default: the Friday defaults)")
    p = sub.add_parser("preview", help="contact sheet (concealed items as numbered cards)")
    p.add_argument("folder", type=Path)
    p.add_argument("out", type=Path)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "new":
            new(a.folder, a.date, a.id, a.without)
            print(f"started {a.folder} for {a.date.isoformat()}")
        elif a.cmd == "story":
            sid = add_story(a.folder, a.headline, "reported" if a.reported else "satire", source=a.source,
                            url=a.url, published=a.published, verified_by=a.verified_by,
                            verified_at=a.verified_at, summary=a.summary, comments=a.comment, image=a.image,
                            rights=a.rights, license_=a.license, sid=a.segment)
            print(f"added {sid}")
        elif a.cmd in ("images", "video"):
            files = a.files if a.cmd == "images" else [a.file]
            nums = add_images(a.folder, a.segment, files, a.rights, a.license,
                              shuffle=getattr(a, "shuffle", False), label=getattr(a, "label", ""),
                              video_duration=a.duration if a.cmd == "video" else None,
                              with_sound=getattr(a, "with_sound", False))
            print(f"added {len(nums)} item(s) to {a.segment}: numbers {nums[0]:02d} to {nums[-1]:02d}")
        elif a.cmd == "sound":
            rel = add_sound(a.folder, a.segment, a.role, a.file, a.rights, a.license)
            print(f"added the {a.role} sound to {a.segment} ({Path(rel).name})")
        elif a.cmd == "remove":
            remove_item(a.folder, a.segment, a.number)
            print(f"removed {a.segment} {a.number:02d}")
        elif a.cmd == "timing":
            set_timing(a.folder, a.segment, a.dwell, a.card, a.manual, a.auto, a.topics, a.title)
            print(f"{a.segment} timing saved")
        elif a.cmd == "clear":
            clear_rights(a.folder, a.by, a.statement)
            print("rights clearance recorded")
        elif a.cmd == "check":
            sched = S.ProgramSchedule.load(a.schedule) if a.schedule else None
            ready, lines = check(a.folder, sched)
            print("\n".join(lines))
            return 0 if ready else 2
        elif a.cmd == "preview":
            print(f"contact sheet written to {preview(a.folder, a.out)}")
    except (P.PackageError, T.ContentError, OSError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
