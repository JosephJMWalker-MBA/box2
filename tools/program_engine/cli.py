#!/usr/bin/env python3
"""Box2 program engine, offline commands. Nothing here touches the broadcast, the renderer or the network.

    python3 -m tools.program_engine.cli install <delivered package folder> <programs folder>
    python3 -m tools.program_engine.cli timeline <programs folder>/current [--newsroom 21:00 --roasts 21:15]
    python3 -m tools.program_engine.cli preview <output folder>          (synthetic test cards only)

Picture This is shown as numbers and times only, everywhere.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path

from . import engine as E
from . import plan as P


def cmd_install(a) -> int:
    try:
        _plan, lines = P.install(Path(a.package), Path(a.programs))
    except (P.PlanError, OSError, ValueError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    print("\n".join(["INSTALLED"] + lines))
    return 0


def cmd_timeline(a) -> int:
    try:
        plan = P.load_plan(Path(a.current))
        sched = E.Schedule(newsroom=a.newsroom, roasts=a.roasts)
    except (P.PlanError, E.CommandRefused, OSError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    fmt = lambda t: datetime.fromtimestamp(t, plan.tz).strftime("%H:%M:%S")
    print("\n".join(P.summary(plan)))
    print(f"{fmt(plan.local_instant(sched.newsroom))}  Newsroom (scheduled; graphics on cue)")
    t = plan.local_instant(sched.roasts)
    for did in P.TIMED_DECKS:
        deck = plan.decks.get(did)
        if not deck:
            continue
        print(f"{fmt(t)}  {deck.title} (" + ("scheduled" if did == "roasts" else "follows when armed") + ")")
        if a.items:
            for it in deck.items:
                name = f"prompt {it.number:02d}" if deck.concealed else f"{it.id}"
                print(f"    {fmt(t + it.card_start_s)} card, {fmt(t + it.reveal_s)} {name}")
        t += deck.duration_s
    print(f"{fmt(t)}  normal programming returns (when armed)")
    return 0


def cmd_preview(a) -> int:
    """Composited stills from synthetic test cards, to judge the layout: performer, picture, ticker and
    captions. Never uses a real package."""
    import cv2
    import numpy as np
    from .layout import SideBySide, compose, prepare_panel
    from .testcards import make_package
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "jetson"))
    import box2_captions

    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        src = make_package(Path(tmp) / "src", items=3, news=2)
        plan, _ = P.install(src, Path(tmp) / "programs")
        for w, h in ((1280, 720), (1920, 1080)):
            lay = SideBySide.fit(w, h)
            bg = lay.background()
            cam = np.full((h, w, 3), (40, 38, 34), dtype=np.uint8)           # a stand-in performer
            cv2.ellipse(cam, (w // 2, int(h * 0.38)), (int(h * 0.09), int(h * 0.12)), 0, 0, 360, (150, 160, 175), -1)
            cv2.rectangle(cam, (w // 2 - int(h * 0.16), int(h * 0.52)), (w // 2 + int(h * 0.16), h), (90, 70, 60), -1)
            cv2.putText(cam, "STAGE CAMERA (stand-in)", (int(w * 0.05), int(h * 0.12)), cv2.FONT_HERSHEY_DUPLEX,
                        h / 720.0, (220, 220, 220), 2, cv2.LINE_AA)
            ov = box2_captions.LiveCaptionOverlay(types.SimpleNamespace(enabled=True), config_path="/nonexistent",
                                                  state_path="/nonexistent", base_w=w, base_h=h)
            sprite = ov._render_sprite_bgra([[("So", False), ("my", False), ("mother", True), ("said", False)],
                                             [("nothing", False), ("for", False), ("ten", False), ("minutes", True)]])
            s = E.initial_state("preview")
            t0 = plan.local_instant("21:15")
            cases = [("newsroom", "news", 1, 1), ("roasts-card", "roasts", None, 1), ("roasts-image", "roasts", None, 10)]
            for name, seg, news, dt in cases:
                st = E.apply(s, plan, "start", t0, E.Context("public_stage", "stage"), "cli",
                             "newsroom" if seg == "news" else seg)[0]
                if news:
                    st = E.apply(st, plan, "news", t0, E.Context("public_stage", "stage"), "cli", news)[0]
                p = E.resolve(st, plan, t0 + dt)
                img = cv2.imread(str(plan.path(p.asset)))
                frame = compose(lay, bg, cam, prepare_panel(img, lay.panel, p.label))
                frame[:lay.top_matte_h] = (20, 20, 20)                         # where the ticker draws
                cv2.putText(frame, "TICKER (drawn by the renderer, unchanged)", (int(w * 0.03), int(lay.top_matte_h * 0.6)),
                            cv2.FONT_HERSHEY_DUPLEX, h / 900.0, (200, 200, 200), 2, cv2.LINE_AA)
                if sprite is not None:
                    sh, sw = sprite.shape[:2]
                    y0, x0 = h - sh - ov.bottom_margin, (w - sw) // 2
                    alpha = sprite[:, :, 3:4].astype(np.float32) / 255.0
                    roi = frame[y0:y0 + sh, x0:x0 + sw].astype(np.float32)
                    frame[y0:y0 + sh, x0:x0 + sw] = (roi * (1 - alpha) + sprite[:, :, :3] * alpha).astype(np.uint8)
                path = out_dir / f"side_by_side_{name}_{w}x{h}.png"
                cv2.imwrite(str(path), frame)
                print(path)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="program_engine", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install")
    i.add_argument("package")
    i.add_argument("programs")
    t = sub.add_parser("timeline")
    t.add_argument("current")
    t.add_argument("--newsroom", default="21:00")
    t.add_argument("--roasts", default="21:15")
    t.add_argument("--items", action="store_true", help="every prompt's times (Picture This: numbers only)")
    p = sub.add_parser("preview")
    p.add_argument("out")
    a = ap.parse_args(argv)
    return {"install": cmd_install, "timeline": cmd_timeline, "preview": cmd_preview}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
