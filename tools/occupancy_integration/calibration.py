"""The stage floor, measured once per camera state (``stage_floor.json``, mode 600).

A calibration is a polygon in normalised image coordinates (0..1) for one exact camera state (a preset at a
fixed optical zoom, or the fixed wide view). The points are read off a still taken in that state; the still is
private, stays on the Jetson, and is never committed. ``overlay`` draws the polygon on a still so the owner
can check it, and writes the result privately.

Calibrate with a margin inside the real stage edge: a point exactly on an edge may fall either way.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from tools.stage_occupancy.policy import FloorCalibration

FORMAT = "box2-stage-floor"
MAX_POINTS = 16


class CalibrationError(ValueError):
    pass


def parse_points(text: str) -> Tuple[Tuple[float, float], ...]:
    """``"0.10,0.62 0.90,0.62 0.97,0.98 0.03,0.98"``: x,y pairs separated by spaces."""
    pts = []
    for part in text.split():
        x, _, y = part.partition(",")
        try:
            pts.append((float(x), float(y)))
        except ValueError:
            raise CalibrationError(f"{part!r} is not x,y") from None
    if not 3 <= len(pts) <= MAX_POINTS:
        raise CalibrationError(f"a floor polygon has 3 to {MAX_POINTS} points")
    return tuple(pts)


def _validate(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, dict) or raw.get("format") != FORMAT or raw.get("version") != 1:
        raise CalibrationError(f"not a {FORMAT} version 1 file")
    views = raw.get("views")
    if not isinstance(views, list):
        raise CalibrationError("views must be a list")
    seen = set()
    for v in views:
        if not isinstance(v, dict) or not isinstance(v.get("view_id"), str):
            raise CalibrationError("each view names its camera state (view_id)")
        if v["view_id"] in seen:
            raise CalibrationError(f"two calibrations for {v['view_id']}")
        seen.add(v["view_id"])
        if not v.get("measured_by") or not v.get("measured_at"):
            raise CalibrationError(f"{v['view_id']}: say who measured it and when")
        try:
            FloorCalibration(v["view_id"], tuple(tuple(p) for p in v.get("polygon", [])))
        except (ValueError, TypeError) as exc:
            raise CalibrationError(f"{v['view_id']}: {exc}") from None
        if len(v["polygon"]) > MAX_POINTS:
            raise CalibrationError(f"{v['view_id']}: at most {MAX_POINTS} points")
    return views


def read(path: Path) -> Dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {"format": FORMAT, "version": 1, "views": []}
    except (OSError, ValueError) as exc:
        raise CalibrationError(f"{path}: cannot be read ({exc})") from None
    _validate(raw)
    return raw


def load(path: Path) -> List[FloorCalibration]:
    """The calibrations, or an error. A missing file means no calibrated view: no occupancy evidence at all."""
    return [FloorCalibration(v["view_id"], tuple(tuple(p) for p in v["polygon"])) for v in read(path)["views"]]


def _write(path: Path, data: Dict[str, Any]) -> None:
    _validate(data)
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def set_view(path: Path, view_id: str, points: Sequence[Tuple[float, float]], measured_by: str,
             measured_at: Optional[date] = None, note: str = "") -> None:
    data = read(path)
    views = [v for v in data["views"] if v["view_id"] != view_id]
    views.append({"view_id": view_id, "polygon": [list(p) for p in points], "measured_by": measured_by.strip(),
                  "measured_at": (measured_at or date.today()).isoformat(), "note": note.strip()[:200]})
    data["views"] = views
    _write(path, data)


def remove_view(path: Path, view_id: str) -> bool:
    data = read(path)
    keep = [v for v in data["views"] if v["view_id"] != view_id]
    if len(keep) == len(data["views"]):
        return False
    data["views"] = keep
    _write(path, data)
    return True


def overlay(still: Path, cal: FloorCalibration, out: Path) -> Path:
    """Draw the floor polygon on a still (for the owner's check). The output is private (mode 600)."""
    import cv2
    import numpy as np
    img = cv2.imread(str(still), cv2.IMREAD_COLOR)
    if img is None:
        raise CalibrationError(f"{still}: not a readable picture")
    h, w = img.shape[:2]
    pts = np.array([[int(round(x * (w - 1))), int(round(y * (h - 1)))] for x, y in cal.polygon], np.int32)
    shade = img.copy()
    cv2.fillPoly(shade, [pts], (0, 160, 0))
    img = cv2.addWeighted(shade, 0.25, img, 0.75, 0)
    cv2.polylines(img, [pts], True, (0, 255, 0), max(2, w // 400))
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise CalibrationError("the overlay could not be encoded")
    out = Path(out)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(buf.tobytes())
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.occupancy_integration.calibration",
                                 description="Stage floor calibration (writes only the file named)")
    ap.add_argument("--file", default=str(Path.home() / "box2-programming" / "stage_floor.json"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set", help="record the floor polygon for one camera state")
    s.add_argument("view_id")
    s.add_argument("--points", required=True, help='"x,y x,y x,y ..." normalised 0..1, a margin inside the edge')
    s.add_argument("--by", required=True, help="who measured it")
    s.add_argument("--note", default="")
    sub.add_parser("list")
    r = sub.add_parser("remove")
    r.add_argument("view_id")
    o = sub.add_parser("overlay", help="draw a calibration on a private still to check it")
    o.add_argument("view_id")
    o.add_argument("--still", required=True)
    o.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "set":
            set_view(Path(a.file), a.view_id, parse_points(a.points), a.by, note=a.note)
            print(f"calibration for {a.view_id} saved in {a.file} (mode 600)")
        elif a.cmd == "list":
            for v in read(Path(a.file))["views"]:
                print(f"{v['view_id']:<20} {len(v['polygon'])} points, measured by {v['measured_by']} on "
                      f"{v['measured_at']}  {v.get('note', '')}")
        elif a.cmd == "remove":
            print("removed" if remove_view(Path(a.file), a.view_id) else "no such view")
        else:
            cal = next((c for c in load(Path(a.file)) if c.view_id == a.view_id), None)
            if cal is None:
                raise CalibrationError(f"no calibration for {a.view_id}")
            print(f"wrote {overlay(Path(a.still), cal, Path(a.out))} (mode 600; keep it private)")
        return 0
    except CalibrationError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
