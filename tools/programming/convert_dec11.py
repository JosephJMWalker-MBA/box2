"""Convert a Dec 11-format media package (``MANIFEST.json``) into a Box2 program package (``PACKAGE.json``).

So the Newsroom, Roasts and Picture This content generated for Dec 11 can be reused by the program engine
without regenerating it. The Dec 11 structure check is the Step-1 loader (``tools/program_engine/plan.py``),
reused unchanged; the result is then loaded by ``package.load``, the same check every show runs, before it
is kept.

What it does and does not do:

* **Stills only.** Each timed deck becomes a visual segment of numbered images with the same timing: the
  numbered card for ``reveal_s - card_start_s`` seconds, then the picture until ``end_s``. The engine draws
  its own numbered cards, so the Dec 11 card images and the 30-minute segment videos are not copied.
* **Integrity.** Every still must be a regular file inside the package with the SHA-256 the manifest names.
  It is copied, and the copy is hashed again. Any failure leaves no output.
* **Rights.** Nothing converts until the owner states the rights (who cleared them, the basis, the licence
  if licensed). The Dec 11 decks are AI-generated, so every converted still is marked as generated, and
  its on-air label says so.
* **No fabricated news.** The Dec 11 Newsroom stills are satirical illustrations with no verified headline.
  By default they become a "Yurrmom Newsroom" segment of labelled illustrations (SATIRICAL ILLUSTRATION -
  AI-GENERATED), with no headline, so nothing is presented as news. With ``--stories FILE`` the owner
  supplies the stories (reported, with the source's verbatim headline, link, date and verification; or
  satire), each naming the still it uses; the package loader then applies the news rules.
* **Picture This stays concealed.** Its stills are renamed ``pt/NN.jpg`` with ids ``PT-NN``; nothing from the
  original names is kept. Errors and the summary name numbers only. Nothing here decodes or shows a still.

Usage::

    python3 -m tools.programming.convert_dec11 SOURCE OUTPUT --cleared-by Owner \\
        --statement "AI-generated for Box 2; cleared for broadcast and recording" --rights generated \\
        [--date 2026-12-18] [--stories stories.json] [--without picture-this] [--pick roasts=1-6]

OUTPUT must not exist. It is created mode 700, files mode 600.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from tools.program_engine import plan as dec11

from . import package as P
from . import text as T

SEGMENT_TITLES = {"roasts": "Yurrmom Roasts", "picture-this": "Picture This", "newsroom": "Yurrmom Newsroom"}
FOLDERS = {"roasts": ("RO", "ro"), "picture-this": ("PT", "pt"), "newsroom": ("NEWS", "news")}
STORY_KEYS = {"still", "id", "kind", "headline", "headline_source", "source", "verified", "summary",
              "commentary", "dwell_s"}


class ConvertError(P.PackageError):
    """The conversion is refused. Messages name segments and numbers only."""


# ------------------------------------------------------------------------------------------- reading
def _read_source(src: Path) -> Tuple[date, Any, Dict[str, dec11.Deck], Tuple[dec11.Still, ...]]:
    mpath = src / dec11.MANIFEST
    try:
        st = mpath.lstat()
    except FileNotFoundError:
        raise ConvertError(f"{dec11.MANIFEST} missing: not a Dec 11-format package") from None
    if mpath.is_symlink() or not mpath.is_file() or st.st_size > P.MAX_MANIFEST:
        raise ConvertError(f"{dec11.MANIFEST} is not a regular file under 1 MB")
    try:
        raw = json.loads(mpath.read_text())
    except (ValueError, UnicodeDecodeError):
        raise ConvertError(f"{dec11.MANIFEST} is not valid JSON") from None
    try:
        return dec11.parse_manifest(raw)
    except dec11.PlanError as exc:              # its messages already name numbers only
        raise ConvertError(str(exc)) from None


def _verified_copy(src_root: Path, rel: str, sha: str, dst_root: Path, new_rel: str, what: str) -> None:
    """Copy one still after checking it; the copy is hashed again (a file that changes mid-copy is refused)."""
    path = P._real(src_root, rel, what, P.MAX_STILL)
    if not P._magic_ok(path, "still"):
        raise ConvertError(f"{what}: not a real JPEG or PNG file")
    if P.sha256_file(path) != sha:
        raise ConvertError(f"{what}: SHA-256 does not match the manifest")
    dst = dst_root / new_rel
    dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(path, dst)
    os.chmod(dst, 0o600)
    if P.sha256_file(dst) != sha:
        raise ConvertError(f"{what}: the copy does not match (the file changed while copying)")


def _ext(rel: str) -> str:
    return ".png" if rel.lower().endswith(".png") else ".jpg"


# -------------------------------------------------------------------------------------------- timing
def _deck_timing(deck: dec11.Deck) -> Tuple[float, List[float], float]:
    """(card_s, dwell per item, segment dwell). Each item keeps its start instant: card + dwell equals the
    original item length exactly, so the converted deck runs to the same clock as the Dec 11 video."""
    cards = [round(it.reveal_s - it.card_start_s, 3) for it in deck.items]
    card_s = statistics.median(cards)
    if not 0 <= card_s <= 30:
        raise ConvertError(f"{deck.id}: numbered card length {card_s:g} s is outside 0 to 30 s")
    dwells = []
    for it in deck.items:
        d = round((it.end_s - it.card_start_s) - card_s, 3)
        if not 2 <= d <= 1800:
            raise ConvertError(f"{deck.id} prompt {it.number:02d}: picture time {d:g} s is outside 2 to 1800 s")
        dwells.append(d)
    seg_dwell = min(max(statistics.median(dwells), 5.0), 1800.0)
    return card_s, dwells, seg_dwell


# ------------------------------------------------------------------------------------------ building
def _asset(rel: str, sha: str, rights: str, license_: str) -> Dict[str, Any]:
    a: Dict[str, Any] = {"file": rel, "sha256": sha, "rights": rights, "generated": True}
    if license_:
        a["license"] = license_
    return a


def _timed_segment(deck: dec11.Deck, src: Path, out: Path, rights: str, license_: str,
                   pick: Optional[Sequence[int]] = None) -> Dict[str, Any]:
    idp, folder = FOLDERS[deck.id]
    concealed = deck.concealed
    card_s, dwells, seg_dwell = _deck_timing(deck)
    items = []
    for it, dwell in zip(deck.items, dwells):
        if pick is not None and it.number not in pick:
            continue
        rel = f"{folder}/{it.number:02d}{_ext(it.image)}"
        _verified_copy(src, it.image, it.image_sha256, out, rel, f"{deck.id} prompt {it.number:02d}")
        item: Dict[str, Any] = {"id": f"{idp}-{it.number:02d}", "kind": "image",
                                "visual": _asset(rel, it.image_sha256, rights, license_)}
        if abs(dwell - seg_dwell) > 1e-6:
            item["dwell_s"] = dwell
        items.append(item)
    seg: Dict[str, Any] = {"id": deck.id, "format": "visual", "title": SEGMENT_TITLES[deck.id], "mode": "blind",
                           "card_s": card_s, "advance": {"auto": True, "dwell_s": seg_dwell}, "items": items}
    if concealed:
        seg["concealed"] = True
    return seg


def _copy_stills(stills: Sequence[dec11.Still], src: Path, out: Path, rights: str,
                 license_: str) -> Dict[str, Dict[str, Any]]:
    by_id: Dict[str, Dict[str, Any]] = {}
    for s in stills:
        rel = f"news/{s.slot:02d}{_ext(s.file)}"
        _verified_copy(src, s.file, s.sha256, out, rel, f"newsroom {s.slot:02d}")
        by_id[s.id] = _asset(rel, s.sha256, rights, license_)
    return by_id


def _graphics_segment(stills: Sequence[dec11.Still], assets: Mapping[str, Dict[str, Any]]) -> Dict[str, Any]:
    """The default: labelled illustrations, advanced by hand, no headline (no news is presented)."""
    items = [{"id": f"NEWS-{s.slot:02d}", "kind": "image", "label": P.LABEL_ILLUSTRATION,
              "visual": assets[s.id]} for s in stills]
    return {"id": "newsroom", "format": "visual", "title": SEGMENT_TITLES["newsroom"], "mode": "prepared",
            "items": items}


def _stories_segment(spec: Any, assets: Mapping[str, Dict[str, Any]]) -> Tuple[Dict[str, Any], List[str]]:
    """Owner-supplied stories, each optionally using one Dec 11 still as its satirical illustration."""
    s = P._keys(spec, {"mode", "intro", "closing", "advance", "stories"}, "stories file")
    raw = s.get("stories")
    if not isinstance(raw, list) or not raw:
        raise ConvertError("stories file: stories missing")
    stories, used = [], []
    for k, st in enumerate(raw, 1):
        story = dict(P._keys(st, STORY_KEYS, f"stories file story {k}"))
        still = story.pop("still", None)
        if still is not None:
            if still not in assets:
                raise ConvertError(f"stories file story {k}: still {still!r} is not one of the package's Newsroom "
                                   "stills")
            if still in used:
                raise ConvertError(f"stories file story {k}: still {still!r} is used twice")
            used.append(still)
            story["visual"] = dict(assets[still], kind="satirical_illustration")
        stories.append(story)
    seg: Dict[str, Any] = {"id": "newsroom", "format": "newsroom", "title": SEGMENT_TITLES["newsroom"],
                           "mode": str(s.get("mode", "prepared")), "stories": stories}
    for key in ("intro", "closing", "advance"):
        if s.get(key) is not None:
            seg[key] = s[key]
    return seg, used


def parse_pick(values: Sequence[str]) -> Dict[str, List[int]]:
    """``roasts=1-6,9`` -> {"roasts": [1, 2, 3, 4, 5, 6, 9]}. Numbers only, so it is safe for Picture This."""
    out: Dict[str, List[int]] = {}
    for v in values:
        seg, _, spec = str(v).partition("=")
        if seg not in SEGMENT_TITLES or not spec:
            raise ConvertError(f"--pick is SEGMENT=NUMBERS with SEGMENT one of {', '.join(SEGMENT_TITLES)}")
        nums: List[int] = []
        for part in spec.split(","):
            lo, _, hi = part.strip().partition("-")
            if not lo.isdigit() or (hi and not hi.isdigit()):
                raise ConvertError(f"--pick {seg}: numbers and ranges only, e.g. 1-6,9")
            a, b = int(lo), int(hi or lo)
            if not 1 <= a <= b <= 200:
                raise ConvertError(f"--pick {seg}: numbers from 1 to 200, ranges low-high")
            nums.extend(n for n in range(a, b + 1) if n not in nums)
        out.setdefault(seg, [])
        out[seg].extend(n for n in nums if n not in out[seg])
    return out


def convert(source: Path, output: Path, cleared_by: str, statement: str, rights: str, license_: str = "",
            cleared_at: Optional[date] = None, show_date: Optional[date] = None, package_id: str = "",
            stories: Any = None, without: Sequence[str] = (), today: Optional[date] = None,
            pick: Optional[Mapping[str, Sequence[int]]] = None) -> Tuple[P.Package, List[str]]:
    """Convert ``source`` into a new package folder ``output``. Returns the verified package and the
    host-safe report. Nothing is left at ``output`` if anything fails."""
    source, output = Path(source), Path(output)
    today = today or date.today()
    if rights not in P.RIGHTS:
        raise ConvertError(f"rights must be one of {', '.join(P.RIGHTS)}")
    if rights == "licensed" and not license_.strip():
        raise ConvertError("licensed rights name the licence (--license)")
    unknown = set(without) - set(SEGMENT_TITLES)
    if unknown:
        raise ConvertError(f"--without names one of {', '.join(SEGMENT_TITLES)}")
    if stories is not None and "newsroom" in without:
        raise ConvertError("--stories and --without newsroom contradict each other")
    if output.exists() or output.is_symlink():
        raise ConvertError("the output folder already exists: choose a new one")
    orig_date, tz, decks, stills = _read_source(source)
    pick = dict(pick or {})
    if "newsroom" in pick and stories is not None:
        raise ConvertError("--pick newsroom and --stories contradict each other (stories name their stills)")
    for seg, nums in pick.items():
        have = [it.number for it in decks[seg].items] if seg in decks else [s.slot for s in stills]
        if seg in without or not have:
            raise ConvertError(f"--pick {seg}: that segment is not being converted")
        missing = [n for n in nums if n not in have]
        if missing or not nums:
            raise ConvertError(f"--pick {seg}: no item numbered {', '.join(f'{n:02d}' for n in missing)}")
    if "newsroom" in pick:
        stills = tuple(s for s in stills if s.slot in pick["newsroom"])
    show_date = show_date or orig_date
    cleared_at = cleared_at or today
    if cleared_at > today:
        raise ConvertError("rights cleared_at is in the future")
    pid = package_id or f"converted-{orig_date.isoformat()}-for-{show_date.isoformat()}"

    output.parent.mkdir(parents=True, exist_ok=True)
    work = output.parent / f".{output.name}.incoming-{os.getpid()}"
    if work.exists():
        raise ConvertError("a conversion into this folder is already in progress")
    report: List[str] = []
    try:
        work.mkdir(mode=0o700)
        segments: List[Dict[str, Any]] = []
        news_assets: Dict[str, Dict[str, Any]] = {}
        if "newsroom" not in without and (stills or stories is not None):
            news_assets = _copy_stills(stills, source, work, rights, license_)
            if stories is None:
                segments.append(_graphics_segment(stills, news_assets))
                report.append(f"newsroom: {len(stills)} satirical illustrations, labelled, advanced by hand; "
                              "no headlines (no news is presented). Add --stories to pair them with verified "
                              "stories.")
            else:
                seg, used = _stories_segment(stories, news_assets)
                segments.append(seg)
                unused = [s for s in stills if s.id not in used]
                for s in unused:
                    (work / news_assets[s.id]["file"]).unlink()
                report.append(f"newsroom: {len(seg['stories'])} stories from the stories file; "
                              f"{len(used)} use a Dec 11 still, {len(unused)} still(s) not used and not copied")
        for did in dec11.TIMED_DECKS:
            deck = decks.get(did)
            if deck is None or did in without:
                continue
            seg = _timed_segment(deck, source, work, rights, license_, pick.get(did))
            segments.append(seg)
            card = seg["card_s"]
            kept = len(seg["items"])
            minutes = sum(card + float(i.get("dwell_s", seg["advance"]["dwell_s"])) for i in seg["items"]) / 60
            report.append(f"{did}: {kept} of {len(deck.items)} stills, {minutes:.0f} min, numbered card "
                          f"{card:g} s then the picture" + (" (concealed: numbers only)" if deck.concealed else ""))
        if not segments:
            raise ConvertError("nothing left to convert")
        manifest = {"format": P.FORMAT, "version": 1, "id": pid, "date": show_date.isoformat(),
                    "timezone": tz.key,
                    "rights": {"cleared_by": cleared_by, "cleared_at": cleared_at.isoformat(), "statement": statement},
                    "segments": segments, "order": [s["id"] for s in segments]}
        mpath = work / P.MANIFEST
        mpath.write_text(json.dumps(manifest, indent=1) + "\n")
        os.chmod(mpath, 0o600)
        pkg = P.load(work)                          # the same check every show runs
        os.rename(work, output)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    pkg = P.load(output)
    report.append("not copied: the Dec 11 numbered card images (the engine draws its own) and the segment "
                  "videos (the engine shows the stills on the same clock)")
    return pkg, P.summary_lines(pkg) + report


# ----------------------------------------------------------------------------------------------- CLI
def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="convert_dec11", description=__doc__.split("\n\n")[0])
    ap.add_argument("source", type=Path, help="a Dec 11-format folder with MANIFEST.json")
    ap.add_argument("output", type=Path, help="the new package folder (must not exist)")
    ap.add_argument("--cleared-by", required=True, help="who cleared the publication rights")
    ap.add_argument("--statement", required=True, help="what was cleared, in one line")
    ap.add_argument("--rights", required=True, choices=P.RIGHTS, help="the rights basis for every still")
    ap.add_argument("--license", default="", help="the licence, when --rights licensed")
    ap.add_argument("--cleared-at", type=date.fromisoformat, help="YYYY-MM-DD (default today)")
    ap.add_argument("--date", type=date.fromisoformat, help="the show date (default: the Dec 11 package's)")
    ap.add_argument("--id", default="", help="the package id")
    ap.add_argument("--stories", type=Path, help="a JSON file of verified stories for the Newsroom stills")
    ap.add_argument("--pick", action="append", default=[], metavar="SEGMENT=NUMBERS",
                    help="keep only these items, e.g. roasts=1-6 (repeatable; numbers only)")
    ap.add_argument("--without", action="append", default=[], choices=sorted(SEGMENT_TITLES),
                    help="leave a segment out (repeatable)")
    a = ap.parse_args(argv)
    stories = None
    try:
        if a.stories is not None:
            try:
                stories = json.loads(a.stories.read_text())
            except (OSError, ValueError):
                raise ConvertError("the stories file is missing or not valid JSON") from None
        _, lines = convert(a.source, a.output, a.cleared_by, a.statement, a.rights, a.license, a.cleared_at,
                           a.date, a.id, stories, a.without, pick=parse_pick(a.pick))
    except (P.PackageError, T.ContentError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    print(f"package written to {a.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
