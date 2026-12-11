#!/usr/bin/env python3
"""Build the Box2 Friday OBS kit: a reusable scene collection, its control script, cards and this week's media.

The kit is unpacked on the Mac (recommended at ~/Box2Friday). ``install.sh`` there writes the collection with
the Mac's real path; the operator imports it into OBS as a new collection, so existing OBS collections and
profiles are not changed.

    python3 tools/obs_friday/build_kit.py --out DIR \
        --roasts ROASTS.mp4 --picture-this PT.mp4 --news-dir NEWS_DIR [--week-label TEXT] [--zip]

Rules the collection follows (tests: tools/obs_friday/tests/test_build_kit.py):
  * Camera (and so the stage microphone, which comes with the camera stream) only in stage scenes:
    3 Newsroom, 4 Yurrmom Roasts, 5 Picture This, 6 After Hours. Cards, music and the privacy scene carry no
    camera and no microphone.
  * Each segment video and each Newsroom graphic is one OBS source. The program scenes and the Apple TV
    scene ("APPLE TV · Stage Display") use that same source, so both play from one clock.
  * Segment videos open only while their scene is on air (restart on activate, close when inactive), so
    the Apple TV shows nothing from a segment before it starts.
  * The Picture This video is copied byte for byte and named ``picture_this.blind`` so that Finder and
    Quick Look make no thumbnail of it. OBS reads it by content, not by its name. It is never decoded here.
  * No stream key, camera password or recording settings are written: the operator enters them in OBS.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path

ROOT_TOKEN = "__BOX2_FRIDAY__"
CANVAS = (1280, 720)
NEWS_SLOTS = 8
HERE = Path(__file__).resolve().parent

SCENE_PRIVACY = "0 PRIVACY"
SCENE_STANDBY = "1 Standby"
SCENE_OPENING = "2 Opening"
SCENE_NEWSROOM = "3 Newsroom"
SCENE_ROASTS = "4 Yurrmom Roasts"
SCENE_PT = "5 Picture This"
SCENE_AFTER = "6 After Hours"
SCENE_INTERMISSION = "7 Intermission"
SCENE_CLOSING = "8 Closing"
PROMPT_NEWS = "Prompt · Newsroom"
PROMPT_ROASTS = "Prompt · Roasts"
PROMPT_PT = "Prompt · Picture This"
STAGE_DISPLAY = "APPLE TV · Stage Display"
OPERATOR = "OPERATOR · Status (never on air)"

PROGRAM_SCENES = [SCENE_PRIVACY, SCENE_STANDBY, SCENE_OPENING, SCENE_NEWSROOM, SCENE_ROASTS, SCENE_PT,
                  SCENE_AFTER, SCENE_INTERMISSION, SCENE_CLOSING]
STAGE_SCENES = {SCENE_NEWSROOM, SCENE_ROASTS, SCENE_PT, SCENE_AFTER}
HELPER_SCENES = [PROMPT_NEWS, PROMPT_ROASTS, PROMPT_PT, STAGE_DISPLAY, OPERATOR]

CAMERA = "Stage Camera"
MEDIA_ROASTS = "Media · Roasts"
MEDIA_PT = "Media · Picture This"
MUSIC = "Music · Between segments"
CAMERA_PLACEHOLDER = "rtsp://CHANGE-ME-IN-OBS"
# Operator controls: OBS's native "show item" hotkeys (Control+Option+key) on flags the control script reads.
FLAG_ARMED = "Flag · ARMED"
REQUEST_FLAGS = [("Flag · Next prompt", "OBS_KEY_RIGHT"), ("Flag · Previous prompt", "OBS_KEY_LEFT"),
                 ("Flag · Hold", "OBS_KEY_H"), ("Flag · News clear", "OBS_KEY_0")] + \
                [(f"Flag · News {i:02d}", f"OBS_KEY_{i}") for i in range(1, 9)]


def color_abgr(hex_rgb: str, alpha: int = 255) -> int:
    r, g, b = (int(hex_rgb[i:i + 2], 16) for i in (0, 2, 4))
    return (alpha << 24) | (b << 16) | (g << 8) | r


def _uuid(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "box2-friday/" + name))


def _source(name: str, kind: str, settings: dict, **extra) -> dict:
    src = {
        "name": name, "uuid": _uuid(name), "id": kind, "versioned_id": kind, "settings": settings,
        "mixers": 255, "sync": 0, "flags": 0, "volume": 1.0, "balance": 0.5, "enabled": True, "muted": False,
        "push-to-mute": False, "push-to-mute-delay": 0, "push-to-talk": False, "push-to-talk-delay": 0,
        "hotkeys": {}, "deinterlace_mode": 0, "deinterlace_field_order": 0, "monitoring_type": 0,
        "private_settings": {},
    }
    src.update(extra)
    return src


def _item(source_name: str, item_id: int, pos=(0, 0), size=CANVAS, visible=True) -> dict:
    return {
        "name": source_name, "source_uuid": _uuid(source_name), "visible": visible, "locked": False,
        "rot": 0.0, "pos": {"x": float(pos[0]), "y": float(pos[1])}, "scale": {"x": 1.0, "y": 1.0},
        "alignment": 5, "bounds_type": 2, "bounds_alignment": 0,
        "bounds": {"x": float(size[0]), "y": float(size[1])},
        "crop_left": 0, "crop_top": 0, "crop_right": 0, "crop_bottom": 0, "id": item_id,
        "group_item_backup": False, "scale_filter": "disable", "blend_method": "default", "blend_type": "normal",
        "show_transition": {"duration": 0}, "hide_transition": {"duration": 0}, "private_settings": {},
    }


def _binding(key: str) -> list:
    """A Control+Option (Control+Alt) key binding as OBS stores it."""
    return [{"key": key, "control": True, "alt": True}]


def _scene(name: str, items: list, item_hotkeys: dict | None = None, **extra) -> dict:
    """items: [(source name, transform kwargs)]; item_hotkeys: {source name: (show key, hide key or None)}."""
    built = [_item(src, i + 1, **kw) for i, (src, kw) in enumerate(items)]
    hotkeys = {}
    for item in built:
        keys = (item_hotkeys or {}).get(item["name"])
        if keys:
            show, hide = keys
            hotkeys[f"libobs.show_scene_item.{item['id']}"] = _binding(show)
            hotkeys[f"libobs.hide_scene_item.{item['id']}"] = _binding(hide) if hide else []
    src = _source(name, "scene", {"id_counter": len(built), "custom_size": False, "items": built}, **extra)
    src["hotkeys"].update(hotkeys)
    return src


def _text(name: str, text: str, size: int, bold: bool = True) -> dict:
    return _source(name, "text_ft2_source_v2", {
        "text": text, "font": {"face": "Helvetica", "size": size, "style": "Bold" if bold else "Regular",
                               "flags": 1 if bold else 0},
        "color1": 4294967295, "color2": 4294967295, "outline": False, "drop_shadow": True, "word_wrap": False,
        "antialiasing": True,
    })


def _media_file(name: str, rel: str, looping: bool = False) -> dict:
    return _source(name, "ffmpeg_source", {
        "is_local_file": True, "local_file": f"{ROOT_TOKEN}/{rel}", "looping": looping,
        "restart_on_activate": True, "close_when_inactive": True, "clear_on_media_end": True,
        "hw_decode": True, "speed_percent": 100,
    })


def build_collection() -> dict:
    full = {}
    left_box, right_box, box = (24, 189), (648, 189), (608, 342)
    sources = [
        _source("Color · Background", "color_source_v3",
                {"color": color_abgr("10141a"), "width": CANVAS[0], "height": CANVAS[1]}),
        _source("Color · Black", "color_source_v3",
                {"color": color_abgr("000000"), "width": CANVAS[0], "height": CANVAS[1]}),
        _source(CAMERA, "ffmpeg_source", {
            "is_local_file": False, "input": CAMERA_PLACEHOLDER, "input_format": "", "reconnect_delay_sec": 2,
            "buffering_mb": 1, "hw_decode": True, "restart_on_activate": False, "close_when_inactive": False,
            "clear_on_media_end": False, "ffmpeg_options": "rtsp_transport=tcp",
        }, filters=[{
            "name": "Limiter", "id": "limiter_filter", "versioned_id": "limiter_filter", "enabled": True,
            "uuid": _uuid("Stage Camera/limiter"), "settings": {"threshold": -3.0, "release_time": 60},
            "mixers": 0, "sync": 0, "flags": 0, "volume": 1.0, "balance": 0.5, "muted": False,
            "push-to-mute": False, "push-to-mute-delay": 0, "push-to-talk": False, "push-to-talk-delay": 0,
            "hotkeys": {}, "deinterlace_mode": 0, "deinterlace_field_order": 0, "monitoring_type": 0,
            "private_settings": {},
        }]),
        _media_file(MEDIA_ROASTS, "current/roasts.mp4"),
        _media_file(MEDIA_PT, "current/picture_this.blind"),
        _media_file(MUSIC, "music/bed.m4a", looping=True),
        _text("Text · Countdown", "Starts at 9 PM", 64),
        _text("Text · Segment Roasts", "YURRMOM ROASTS", 54),
        _text("Text · Segment Picture This", "PICTURE THIS", 54),
        _text("Text · Operator Status", "control script not loaded", 26, bold=False),
        _text(FLAG_ARMED, "ARMED: schedule active", 48),
    ] + [_text(f, "request: " + f.split(" · ", 1)[1], 30) for f, _ in REQUEST_FLAGS]
    for card in ("standby", "opening", "intermission", "closing", "privacy"):
        sources.append(_source(f"Card · {card.capitalize()}", "image_source",
                               {"file": f"{ROOT_TOKEN}/assets/cards/{card}.png", "unload": False}))
    for i in range(1, NEWS_SLOTS + 1):
        sources.append(_source(f"News {i:02d}", "image_source",
                               {"file": f"{ROOT_TOKEN}/current/news/{i:02d}.jpg", "unload": False}))
    # Note: the segment-title texts sit above the two boxes; the Operator status is a separate helper scene.
    scenes = [
        _scene(PROMPT_NEWS, [(f"News {i:02d}", {"visible": False}) for i in range(1, NEWS_SLOTS + 1)]),
        _scene(PROMPT_ROASTS, [(MEDIA_ROASTS, full)]),
        _scene(PROMPT_PT, [(MEDIA_PT, full)]),
        _scene(STAGE_DISPLAY, [("Color · Black", full), (PROMPT_ROASTS, full), (PROMPT_PT, full), (PROMPT_NEWS, full)]),
        _scene(OPERATOR, [("Color · Background", full), ("Text · Operator Status", {"pos": (24, 24), "size": (1232, 560)}),
                          (FLAG_ARMED, {"pos": (24, 600), "size": (600, 90), "visible": False})]
               + [(f, {"pos": (700, 620), "size": (556, 60), "visible": False}) for f, _ in REQUEST_FLAGS],
               item_hotkeys=dict([(FLAG_ARMED, ("OBS_KEY_A", "OBS_KEY_D"))] + [(f, (k, None)) for f, k in REQUEST_FLAGS])),
        # Privacy: its own native hotkey (Control+Option+P) and a Cut transition override, so it is instant.
        _scene(SCENE_PRIVACY, [("Card · Privacy", full)],
               private_settings={"transition": "Cut", "transition_duration": 0},
               hotkeys={"OBSBasic.SelectScene": _binding("OBS_KEY_P")}),
        _scene(SCENE_STANDBY, [("Card · Standby", full), (MUSIC, full)]),
        _scene(SCENE_OPENING, [("Card · Opening", full), ("Text · Countdown", {"pos": (340, 520), "size": (600, 90)}),
                               (MUSIC, full)]),
        _scene(SCENE_NEWSROOM, [(CAMERA, full), (PROMPT_NEWS, {"pos": (696, 24), "size": (560, 315)})]),
        _scene(SCENE_ROASTS, [("Color · Background", full), (CAMERA, {"pos": left_box, "size": box}),
                              (PROMPT_ROASTS, {"pos": right_box, "size": box}),
                              ("Text · Segment Roasts", {"pos": (24, 96), "size": (1232, 70)})]),
        _scene(SCENE_PT, [("Color · Background", full), (CAMERA, {"pos": left_box, "size": box}),
                          (PROMPT_PT, {"pos": right_box, "size": box}),
                          ("Text · Segment Picture This", {"pos": (24, 96), "size": (1232, 70)})]),
        _scene(SCENE_AFTER, [(CAMERA, full)]),
        _scene(SCENE_INTERMISSION, [("Card · Intermission", full), (MUSIC, full)]),
        _scene(SCENE_CLOSING, [("Card · Closing", full), (MUSIC, full)]),
    ]
    return {
        "name": "Box2 Friday",
        "current_scene": SCENE_STANDBY, "current_program_scene": SCENE_STANDBY,
        "scene_order": [{"name": n} for n in PROGRAM_SCENES + HELPER_SCENES],
        "sources": sources + scenes, "groups": [], "quick_transitions": [], "transitions": [],
        "saved_projectors": [], "current_transition": "Fade", "transition_duration": 500,
        "preview_locked": False, "scaling_enabled": False, "scaling_level": 0, "scaling_off_x": 0.0,
        "scaling_off_y": 0.0, "resolution": {"x": CANVAS[0], "y": CANVAS[1]},
        "modules": {"scripts-tool": [{"path": f"{ROOT_TOKEN}/obs/box2_friday.lua", "settings": {}}]},
    }


CARD_TEXT = {
    "standby": ("FRIDAY NIGHT AT BOX2", "Tonight at 9 PM", "Newsroom · Yurrmom Roasts · Picture This · After Hours"),
    "opening": ("FRIDAY NIGHT AT BOX2", "Original comedy, live", ""),
    "intermission": ("INTERMISSION", "Friday Night at Box2", "Back shortly"),
    "closing": ("THANKS FOR WATCHING", "Friday Night at Box2", "Every Friday at 9 PM · twitch.tv/cantonrefinery"),
    "privacy": ("WE'LL BE RIGHT BACK", "Friday Night at Box2", ""),
}


def make_cards(dest: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    def font(size, bold=True):
        for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                  "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"):
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
        return ImageFont.load_default()

    dest.mkdir(parents=True, exist_ok=True)
    for key, (title, sub, line) in CARD_TEXT.items():
        im = Image.new("RGB", CANVAS, (16, 20, 26))
        d = ImageDraw.Draw(im)
        d.rectangle([40, 40, CANVAS[0] - 40, CANVAS[1] - 40], outline=(214, 160, 74), width=4)
        for text, size, y, colour in ((title, 72, 250, (255, 255, 255)), (sub, 40, 350, (214, 160, 74)),
                                      (line, 28, 420, (200, 205, 214))):
            if not text:
                continue
            f = font(size, bold=size >= 40)
            w = d.textbbox((0, 0), text, font=f)[2]
            d.text(((CANVAS[0] - w) // 2, y), text, font=f, fill=colour)
        im.save(dest / f"{key}.png", optimize=True)
    # Unused Newsroom slots get this 16x16 placeholder: OBS then finds every file (no Missing Files
    # warning) and the control script refuses to show a slot narrower than 64 px.
    Image.new("RGB", (16, 16), (0, 0, 0)).save(dest / "empty_slot.jpg", quality=90)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def news_files(news_dir: Path) -> list:
    return sorted(p for p in news_dir.iterdir() if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg"))


def make_silent_bed(dest: Path) -> None:
    """10 s of stereo silence (AAC), so the music source finds its file until the owner adds a master."""
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-t", "10", "-c:a", "aac", "-b:a", "64k", "-map_metadata", "-1", str(dest)], check=True)


def copy_week(out: Path, roasts: Path, picture_this: Path, news_dir: Path, label: str) -> list:
    cur = out / "current"
    (cur / "news").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(roasts, cur / "roasts.mp4")
    shutil.copyfile(picture_this, cur / "picture_this.blind")  # bytes only; never opened as video here
    news = news_files(news_dir)
    if not 1 <= len(news) <= NEWS_SLOTS:
        raise SystemExit(f"FAIL: {len(news)} Newsroom JPEGs in {news_dir}; 1 to {NEWS_SLOTS} expected")
    mapping = []
    for i, p in enumerate(news, 1):
        shutil.copyfile(p, cur / "news" / f"{i:02d}.jpg")
        mapping.append(f"news/{i:02d}.jpg <- {p.name}")
    for i in range(len(news) + 1, NEWS_SLOTS + 1):
        shutil.copyfile(out / "assets" / "cards" / "empty_slot.jpg", cur / "news" / f"{i:02d}.jpg")
        mapping.append(f"news/{i:02d}.jpg <- (no graphic this week)")
    files = ["roasts.mp4", "picture_this.blind"] + [f"news/{i:02d}.jpg" for i in range(1, NEWS_SLOTS + 1)]
    (cur / "SHA256SUMS").write_text("".join(f"{sha256(cur / f)}  {f}\n" for f in files))
    (cur / "WEEK.txt").write_text(f"{label}\n" + "\n".join(mapping) + "\n")
    return files


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--roasts", type=Path)
    ap.add_argument("--picture-this", type=Path)
    ap.add_argument("--news-dir", type=Path)
    ap.add_argument("--week-label", default="")
    ap.add_argument("--zip", action="store_true")
    a = ap.parse_args(argv)
    out = a.out
    # Check everything before writing anything, so a refusal leaves no half-built kit.
    if out.exists():
        print(f"FAIL: {out} exists; choose a new folder", file=sys.stderr)
        return 2
    week = a.roasts or a.picture_this or a.news_dir
    if week:
        if not (a.roasts and a.picture_this and a.news_dir):
            print("FAIL: --roasts, --picture-this and --news-dir go together", file=sys.stderr)
            return 2
        for f in (a.roasts, a.picture_this):
            if not f.is_file() or f.stat().st_size == 0:
                print(f"FAIL: video missing or empty: {f.name}", file=sys.stderr)
                return 2
        n = len(news_files(a.news_dir)) if a.news_dir.is_dir() else 0
        if not 1 <= n <= NEWS_SLOTS:
            print(f"FAIL: {n} Newsroom JPEGs in {a.news_dir}; 1 to {NEWS_SLOTS} expected", file=sys.stderr)
            return 2
    if shutil.which("ffmpeg") is None:
        print("FAIL: ffmpeg is needed to write the silent music placeholder", file=sys.stderr)
        return 2
    (out / "obs").mkdir(parents=True)
    (out / "music").mkdir()
    make_silent_bed(out / "music" / "bed.m4a")
    (out / "music" / "PUT_YOUR_OWN_MASTER_HERE.txt").write_text(
        "bed.m4a here is 10 seconds of silence, so OBS finds the file. Replace it (same name) with a local\n"
        "master you own the broadcast rights to: no Spotify or other streaming service, no preview clips.\n"
        "It loops in 1 Standby, 2 Opening, 7 Intermission and 8 Closing only, never under the microphone.\n")
    (out / "obs" / "Box2_Friday.template.json").write_text(json.dumps(build_collection(), indent=2, ensure_ascii=False))
    shutil.copyfile(HERE / "box2_friday.lua", out / "obs" / "box2_friday.lua")
    for script in ("install.sh", "week.sh"):
        shutil.copyfile(HERE / script, out / script)
        os.chmod(out / script, 0o755)
    shutil.copyfile(HERE / "KIT_README.md", out / "README.md")
    make_cards(out / "assets" / "cards")
    if week:
        copy_week(out, a.roasts, a.picture_this, a.news_dir, a.week_label)
    if a.zip:
        zpath = out.with_suffix(".zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(out.rglob("*")):
                if p.is_file():
                    info = zipfile.ZipInfo.from_file(p, Path("Box2Friday") / p.relative_to(out))
                    with open(p, "rb") as f:
                        z.writestr(info, f.read(), compress_type=zipfile.ZIP_STORED if p.suffix in (".mp4", ".blind", ".jpg") else zipfile.ZIP_DEFLATED)
        print(f"zip: {zpath} sha256 {sha256(zpath)}")
    print(f"kit: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
