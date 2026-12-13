"""The weekly production workspace: drafts of program packages made and edited in the Control Center.

Everything here goes through the weekly workflow (``tools/programming/weekly.py``) and the package checks
(``tools/programming/package.py``); nothing invents a second format. A draft lives in ``<root>/drafts/<name>``
(mode 700) until it is sent to ``<root>/incoming/<name>``, where the existing "Media and packages" page checks
and loads it. Nothing here loads a package, starts a segment or goes on air.

* **Stories:** a reported story keeps the source's own headline, the source, an https link and the publication
  date, and who verified it; a satire story has no source and always carries the SATIRE label (the package
  rules, unchanged).
* **Breaks:** fictional commercials and sponsor breaks are prepared visual segments whose items carry an on-air
  label (FICTIONAL COMMERCIAL, SPONSOR), so nobody mistakes them for real advertising or news.
* **Concealment:** a concealed segment (Picture This) is reported by count and number only. Its items are never
  listed, previewed or rehearsed here, and an upload into it is identified by its extension only (the browser
  never sends the file name, which could describe the picture).
* **Templates:** a show's structure (segments, titles, modes, timing), never its media, stories or rights.
* **Rehearsal:** one broadcast panel frame for one item, rendered privately for this page by the same
  renderer the broadcast uses. Never for a concealed segment.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from tools.programming import engine as E
from tools.programming import package as P
from tools.programming import weekly as W

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
SEG_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
MEDIA_EXT = {".jpg": "image", ".jpeg": "image", ".png": "image", ".mp4": "video"}
SOUND_EXT = (".wav", ".mp3", ".m4a")
RIGHTS = ("generated", "owned", "licensed", "public_domain")
BREAKS = {"commercials": ("Fictional commercials", "FICTIONAL COMMERCIAL", 30.0),
          "sponsor": ("Sponsor break", "SPONSOR", 20.0)}
REHEARSAL_SIZE = (960, 540)
MAX_VIDEO_S = 600.0


class WorkspaceError(ValueError):
    """Refused; the message is for the owner and never names a concealed file."""


def _err(exc: Exception) -> WorkspaceError:
    return WorkspaceError(str(exc)[:300])


def _video_frame(path: Path, t: float):
    """One frame of a draft's video at ``t`` seconds, for the rehearsal page only; None if unreadable
    (the panel is then not drawn, as on air)."""
    import cv2
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            return None
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(t)) * 1000.0)
        ok, frame = cap.read()
        return frame if ok else None
    finally:
        cap.release()


def _unreadable_picture(path: Path) -> bool:
    """True when a still does not decode in full (a correct header is not enough: the panel would be hidden)."""
    import cv2
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    return img is None or img.size == 0


def probe_duration(path: Path, ffprobe: str = "ffprobe") -> float:
    """A video's length in seconds, from its container (FFprobe); refused if unknown or out of range."""
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of",
                              "default=noprint_wrappers=1:nokey=1", str(path)], capture_output=True, text=True,
                             timeout=30).stdout.strip()
        d = float(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise WorkspaceError("the video's length could not be read: is it an MP4?") from None
    if not 0.5 <= d <= MAX_VIDEO_S:
        raise WorkspaceError(f"a video in a segment runs 0.5 s to {MAX_VIDEO_S / 60:.0f} min")
    return round(d, 3)


def _id_number(row: Dict[str, Any]) -> Optional[int]:
    """The number in an item's id (``roasts-03`` -> 3): what ``remove`` names. Positions can differ after a removal,
    so the page shows positions (as the stage does) and removes by this number."""
    tail = str(row.get("id", "")).split("-")[-1]
    return int(tail) if tail.isdigit() else None


class Workspace:
    def __init__(self, root: Path, ffprobe: str = "ffprobe"):
        self.root = Path(root)
        self.drafts = self.root / "drafts"
        self.templates_dir = self.root / "templates"
        self.incoming = self.root / "incoming"
        self.ffprobe = ffprobe

    # ------------------------------------------------------------------------------------------ helpers
    def _name(self, name: str) -> str:
        if not NAME.fullmatch(name or ""):
            raise WorkspaceError("a name is lowercase letters, digits, '.', '_' and '-'")
        return name

    def folder(self, name: str) -> Path:
        f = self.drafts / self._name(name)
        if not (f / P.MANIFEST).is_file():
            raise WorkspaceError(f"there is no draft called {name}")
        return f

    def _data(self, name: str) -> Dict[str, Any]:
        return W._read(self.folder(name))

    @staticmethod
    def _seg(data: Dict[str, Any], sid: str) -> Dict[str, Any]:
        for s in data.get("segments", []):
            if s.get("id") == sid:
                return s
        raise WorkspaceError(f"the draft has no segment {sid}")

    # ------------------------------------------------------------------------------------------ reading
    def names(self) -> List[str]:
        if not self.drafts.is_dir():
            return []
        return sorted(p.name for p in self.drafts.iterdir()
                      if p.is_dir() and NAME.fullmatch(p.name) and (p / P.MANIFEST).is_file())

    def summary(self, name: str) -> Dict[str, Any]:
        """What the editor page shows. A concealed segment: count and numbers only."""
        data = self._data(name)
        rights = data.get("rights") or {}
        out = {"name": name, "id": data.get("id"), "date": data.get("date"),
               "rights_cleared": bool(rights.get("cleared_by")), "cleared_by": rights.get("cleared_by", ""),
               "segments": []}
        for s in data.get("segments", []):
            concealed = bool(s.get("concealed"))
            fmt = s.get("format")
            key = "stories" if fmt == "newsroom" else "items"
            rows = list(s.get(key) or [])
            adv = s.get("advance") or {}
            sounds = s.get("sounds") or {}
            seg = {"id": s.get("id"), "title": s.get("title", ""), "format": fmt, "mode": s.get("mode"),
                   "concealed": concealed, "count": len(rows) if fmt != "improv" else int(s.get("topics") or 0),
                   "auto": bool(adv.get("auto")), "dwell_s": adv.get("dwell_s"), "card_s": s.get("card_s"),
                   "sounds": sorted(k for k, v in sounds.items() if v and k != "laughter"),
                   "laughter": len(sounds.get("laughter") or []), "rows": []}
            if concealed:
                seg["numbers"] = [f"{n:02d}" for n in range(1, len(rows) + 1)]
            elif fmt == "newsroom":
                for pos, r in enumerate(rows, 1):
                    src = r.get("source") if isinstance(r.get("source"), dict) else {}
                    seg["rows"].append({"number": f"{pos:02d}", "id_number": _id_number(r), "kind": r.get("kind"),
                                        "headline": r.get("headline", ""), "source": src.get("name", ""),
                                        "url": src.get("url", ""), "published": src.get("published", ""),
                                        "has_image": bool(r.get("visual"))})
            elif fmt == "visual":
                for pos, r in enumerate(rows, 1):
                    vis = r.get("visual") or {}
                    label = r.get("label", "")
                    if not label and vis.get("generated", vis.get("rights") == "generated"):
                        label = f"{P.LABEL_FICTIONAL} (automatic)"     # what the package loader adds on air
                    seg["rows"].append({"number": f"{pos:02d}", "id_number": _id_number(r), "kind": r.get("kind"),
                                        "label": label, "rights": vis.get("rights", ""),
                                        "duration_s": r.get("duration_s")})
            out["segments"].append(seg)
        return out

    # ------------------------------------------------------------------------------------------ drafts
    def create(self, name: str, show_date: date, template: str = "") -> Path:
        folder = self.drafts / self._name(name)
        if folder.exists():
            raise WorkspaceError(f"a draft called {name} already exists")
        self.drafts.mkdir(mode=0o700, parents=True, exist_ok=True)
        if template:
            segs = self.load_template(template)
            folder.mkdir(mode=0o700)
            data = {"format": P.FORMAT, "version": 1, "id": name, "date": show_date.isoformat(),
                    "timezone": "America/New_York", "rights": {"cleared_by": "", "cleared_at": "", "statement": ""},
                    "segments": segs, "order": [s["id"] for s in segs]}
            W._write(folder, data)
            return folder
        return W.new(folder, show_date, package_id=name)

    def delete(self, name: str) -> None:
        shutil.rmtree(self.folder(name))

    # ------------------------------------------------------------------------------------------ edits
    def add_story(self, name: str, *, headline: str, kind: str, source: str = "", url: str = "",
                  published: str = "", verified_by: str = "", verified_at: str = "", summary: str = "",
                  image: Optional[Path] = None, rights: str = "", license_: str = "") -> str:
        if kind not in ("reported", "satire"):
            raise WorkspaceError("a story is reported (from a source) or satire")
        if image is not None and _unreadable_picture(image):
            raise WorkspaceError("the story's picture could not be read: is it a complete .jpg or .png?")
        try:
            return W.add_story(self.folder(name), headline, kind, source=source, url=url, published=published,
                               verified_by=verified_by, verified_at=verified_at, summary=summary, image=image,
                               rights=rights, license_=license_)
        except (W.WeeklyError, P.PackageError, ValueError) as exc:
            raise _err(exc) from None

    def add_media(self, name: str, sid: str, src: Path, ext: str, rights: str, license_: str = "",
                  label: str = "", with_sound: bool = False) -> List[int]:
        ext = (ext or "").lower()
        if ext not in MEDIA_EXT:
            raise WorkspaceError("a picture is .jpg or .png; a video is .mp4")
        if rights not in RIGHTS:
            raise WorkspaceError(f"rights are one of {', '.join(RIGHTS)}")
        folder = self.folder(name)
        seg = self._seg(W._read(folder), sid)
        if seg.get("format") != "visual":
            raise WorkspaceError(f"{sid} takes stories or topics, not pictures")
        if not label:
            label = next((v[1] for k, v in BREAKS.items() if sid.startswith(f"{k}-")), "")
        staged = Path(str(src) + ext) if Path(src).suffix.lower() != ext else Path(src)
        if staged != Path(src):
            os.replace(src, staged)
        try:
            if MEDIA_EXT[ext] == "image" and _unreadable_picture(staged):
                raise WorkspaceError("the picture could not be read: is it a complete .jpg or .png?")
            duration = probe_duration(staged, self.ffprobe) if MEDIA_EXT[ext] == "video" else None
            return W.add_images(folder, sid, [staged], rights, license_, label=label, video_duration=duration,
                                with_sound=bool(with_sound and duration))
        except (W.WeeklyError, P.PackageError) as exc:
            raise _err(exc) from None
        finally:
            if staged != Path(src):
                staged.unlink(missing_ok=True)

    def add_sound(self, name: str, sid: str, role: str, src: Path, ext: str, rights: str,
                  license_: str = "") -> str:
        ext = (ext or "").lower()
        if ext not in SOUND_EXT:
            raise WorkspaceError("a sound is .wav, .mp3 or .m4a")
        if rights not in RIGHTS:
            raise WorkspaceError(f"rights are one of {', '.join(RIGHTS)}")
        staged = Path(str(src) + ext)
        os.replace(src, staged)
        try:
            return W.add_sound(self.folder(name), sid, role, staged, rights, license_)
        except (W.WeeklyError, P.PackageError) as exc:
            raise _err(exc) from None
        finally:
            staged.unlink(missing_ok=True)

    def remove(self, name: str, sid: str, number: int) -> None:
        try:
            W.remove_item(self.folder(name), sid, int(number))
        except (W.WeeklyError, P.PackageError) as exc:
            raise _err(exc) from None

    def set_timing(self, name: str, sid: str, *, manual: bool = False, dwell: Optional[float] = None,
                   card: Optional[float] = None, topics: Optional[int] = None, title: str = "") -> None:
        try:
            W.set_timing(self.folder(name), sid, dwell=dwell, card=card, manual=manual, topics=topics, title=title)
        except (W.WeeklyError, P.PackageError) as exc:
            raise _err(exc) from None

    def clear_rights(self, name: str, by: str, statement: str) -> None:
        try:
            W.clear_rights(self.folder(name), by, statement)
        except (W.WeeklyError, P.PackageError, ValueError) as exc:
            raise _err(exc) from None

    def add_break(self, name: str, kind: str, sid: str = "", after: str = "") -> str:
        """A fictional-commercial or sponsor break: a prepared visual segment, labelled on air."""
        if kind not in BREAKS:
            raise WorkspaceError("a break is commercials or sponsor")
        title, _label, dwell = BREAKS[kind]
        folder = self.folder(name)
        data = W._read(folder)
        ids = [s.get("id") for s in data.get("segments", [])]
        if not sid:
            n = 1
            while f"{kind}-{n}" in ids:
                n += 1
            sid = f"{kind}-{n}"
        if not SEG_ID.fullmatch(sid) or sid in ids:
            raise WorkspaceError("choose a new segment id: lowercase letters, digits and '-'")
        seg = {"id": sid, "format": "visual", "title": title, "mode": "prepared",
               "advance": {"auto": True, "dwell_s": dwell}, "items": []}
        data["segments"].append(seg)
        order = list(data.get("order") or ids)
        order.insert(order.index(after) + 1 if after in order else len(order), sid)
        data["order"] = order
        W._write(folder, data)
        return sid

    # ------------------------------------------------------------------------------------------ templates
    def _template_path(self, tname: str) -> Path:
        return self.templates_dir / f"{self._name(tname)}.json"

    def save_template(self, name: str, tname: str) -> Path:
        """The draft's structure only: no media, stories, sounds, notes or rights."""
        data = self._data(name)
        keep = ("id", "format", "title", "mode", "concealed", "card_s", "advance", "topics", "tags", "scoring")
        segs = []
        for s in data.get("segments", []):
            t = {k: s[k] for k in keep if k in s}
            if s.get("format") == "newsroom":
                t["stories"] = []
            elif s.get("format") == "visual":
                t["items"] = []
            segs.append(t)
        order = [sid for sid in (data.get("order") or []) if any(s["id"] == sid for s in segs)]
        segs.sort(key=lambda s: order.index(s["id"]) if s["id"] in order else len(order))
        path = self._template_path(tname)
        self.templates_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"format": "box2-show-template", "version": 1, "segments": segs}, f, indent=2, sort_keys=True)
        os.replace(tmp, path)
        return path

    def templates(self) -> List[str]:
        if not self.templates_dir.is_dir():
            return []
        return sorted(p.stem for p in self.templates_dir.glob("*.json") if NAME.fullmatch(p.stem))

    def load_template(self, tname: str) -> List[Dict[str, Any]]:
        path = self._template_path(tname)
        try:
            raw = json.loads(path.read_text())
        except (OSError, ValueError):
            raise WorkspaceError(f"there is no template called {tname}") from None
        if raw.get("format") != "box2-show-template" or not isinstance(raw.get("segments"), list):
            raise WorkspaceError(f"{tname} is not a show template")
        segs = []
        for s in raw["segments"]:
            if not isinstance(s, dict) or not SEG_ID.fullmatch(str(s.get("id", ""))):
                raise WorkspaceError(f"{tname} has a malformed segment")
            if s.get("format") not in P.FORMATS:
                raise WorkspaceError(f"{tname}: unknown segment format")
            segs.append(s)
        if not segs:
            raise WorkspaceError(f"{tname} has no segments")
        return segs

    # ------------------------------------------------------------------------------------------ check, send
    def check(self, name: str) -> Tuple[bool, List[str]]:
        return W.check(self.folder(name))

    def send(self, name: str, as_name: str = "") -> Path:
        """Copy a ready draft into incoming, where Media and packages checks and loads it."""
        ok, lines = self.check(name)
        if not ok:
            raise WorkspaceError(lines[0] if lines else "the draft is not ready")
        dst = self.incoming / self._name(as_name or name)
        if dst.exists():
            raise WorkspaceError(f"incoming already has {dst.name}: choose another name")
        self.incoming.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.incoming / f".send-{dst.name}"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(self.folder(name), tmp, symlinks=True)
        os.replace(tmp, dst)
        return dst

    # ------------------------------------------------------------------------------------------ rehearsal
    def rehearsal_frame(self, name: str, sid: str, number: int, size: Tuple[int, int] = REHEARSAL_SIZE,
                        library: Optional[Dict[str, Any]] = None, at_s: float = 1.0):
        """(BGR frame, description) of item ``number`` as the broadcast panel would draw it. Private: for this
        page only. Refused for a concealed segment, and for a draft that does not load."""
        folder = self.folder(name)
        seg_raw = self._seg(W._read(folder), sid)
        if seg_raw.get("concealed"):
            raise WorkspaceError("a concealed segment is never rehearsed here: numbers only, until it is on stage")
        data = W._read(folder)
        # Only the segment being rehearsed, so an unfinished segment elsewhere does not stop it (in memory only).
        data = dict(data, segments=[s for s in data.get("segments", []) if s.get("id") == sid], order=[sid])
        if not (data.get("rights") or {}).get("cleared_by"):
            # Rehearsal comes before clearance: load this one time with a placeholder clearance, in memory only.
            # The draft on disk is unchanged, and sending it still needs the owner's real clearance.
            data = dict(data, rights={"cleared_by": "rehearsal", "cleared_at": str(data.get("date", "")),
                                      "statement": "Private rehearsal; rights not cleared yet."})
        try:
            pkg = P.load(folder, json.dumps(data).encode())
        except P.PackageError as exc:
            raise WorkspaceError(f"the draft does not load yet: {exc}") from None
        if library is None:
            from tools.programming import topics as Tp
            library = Tp.load_library()
        from tools.program_engine.engine import Context
        from tools.programming import panels
        show = E.Show(pkg, library)
        ctx = Context("public_rehearsal", "stage")      # a context for the engine's rules; nothing goes on air
        from datetime import datetime, time as dtime
        t0 = datetime.combine(pkg.date, dtime(21, 30)).replace(tzinfo=pkg.tz).timestamp()   # its own show night
        st = E.initial_state("rehearsal")
        try:
            st, _ = E.apply(st, show, "arm", t0, ctx, "rehearsal", 30)
            spec: Dict[str, Any] = {"segment": sid}
            if pkg.segments[sid].format == "improv":
                from tools.programming import topics as Tp
                seg0 = pkg.segments[sid]
                spec.update(topics=Tp.draw(library, seg0.topics, 1, (), seg0.tags or None), seed=1)
            else:
                spec["number"] = int(number)
            st, _ = E.apply(st, show, "start", t0, ctx, "rehearsal", spec)
            if pkg.segments[sid].format == "improv" and int(number) > 1:
                st, _ = E.apply(st, show, "goto", t0, ctx, "rehearsal", int(number))
        except E.CommandRefused as exc:
            raise WorkspaceError(str(exc)) from None
        seg = pkg.segments[sid]
        at = t0 + (seg.card_s if seg.format == "visual" else 0.0) + 0.05
        p = E.resolve(st, show, at, E.BROADCAST)
        at_s = max(0.0, min(float(at_s), MAX_VIDEO_S))
        frame = panels.PanelRenderer(folder, video_frame=_video_frame).render(p, size, at_s)
        desc = f"{seg.title}: {p.number or '-'} of {p.count or '-'} ({p.kind})"
        if p.kind == "video":
            desc += f" at {at_s:.1f} s"
        return frame, desc
