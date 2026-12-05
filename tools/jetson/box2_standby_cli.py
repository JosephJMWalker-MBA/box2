"""``box2-stream sign ...``: the owner's wall-sign calibration controls (Issue #11 V1).

    box2-stream sign                          what is on air in standby and why (status)
    box2-stream sign preview [--roi R]     the running service writes standby/preview.jpg with the regions marked
    box2-stream sign save [--roi R] [--note TEXT]
                                              make the current settled picture the reference
    box2-stream sign list                  saved calibrations
    box2-stream sign restore VERSION       go back to a saved calibration
    box2-stream sign clear                 back to uncalibrated (history kept)

R is x1,y1,x2,y2 as fractions of the camera picture (0 to 1). None of these move the camera: the owner sets
preset 17 itself in the Reolink app, outside show hours (DEPLOYMENT runbook), and then calibrates here.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import box2_control
    import box2_standby
except ImportError:  # pragma: no cover
    from tools.jetson import box2_control, box2_standby  # type: ignore

CommandError = box2_control.CommandError


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CommandError(f"{self.prog}: {message}")


def _status(c: "box2_control.Control") -> Dict[str, Any]:
    store = box2_standby.CalibrationStore(c.paths.home / "standby")
    cal = store.current()
    live = box2_control.read_json(c.paths.status) if box2_control.service_alive(c.paths) else {}
    s = box2_standby.settings(c.cfg)
    return {"service_running": bool(live), "standby": live.get("standby"),
            "calibration": cal.as_dict() if cal else None, "saved_versions": len(store.versions()),
            "uncalibrated_policy": s["uncalibrated"], "focus_correction": s["focus_correction"]}


def _request(c: "box2_control.Control", op: str, roi: str = "", note: str = "", wait_s: float = 20.0) -> Dict[str, Any]:
    if not box2_control.service_alive(c.paths):
        raise CommandError("the stream service is not running, and only it can see the camera. Nothing was changed.")
    if roi:
        try:
            box2_standby.parse_roi(roi)
        except ValueError as exc:
            raise CommandError(str(exc))
    resp_file = c.paths.home / "standby" / "response.json"
    cur = box2_control.read_state(c.paths).get("standby_request") or {}
    seq = int(cur.get("seq", 0) or 0) + 1
    box2_control.update_state(c.paths, standby_request={"seq": seq, "op": op, "roi": roi, "note": note[:200],
                                                        "epoch": time.time(), "operator": c.operator,
                                                        "origin": c.origin})
    deadline = time.time() + wait_s
    while time.time() < deadline:
        try:
            r = json.loads(resp_file.read_text())
            if int(r.get("seq", -1)) == seq:
                return r
        except (OSError, ValueError):
            pass
        time.sleep(0.25)
    raise CommandError(f"the service did not answer within {int(wait_s)} s (is the camera connected?). "
                       "Nothing was saved.")


def main(argv: List[str], c: "box2_control.Control") -> int:
    sub = argv[0] if argv else "status"
    rest = argv[1:]
    store = box2_standby.CalibrationStore(c.paths.home / "standby")
    if sub == "status":
        st = _status(c)
        if "--json" in rest:
            print(json.dumps(st, indent=1))
            return 0
        v = st["standby"] or {}
        cal = st["calibration"]
        print(f"Calibration: {cal['version'] + ' (region ' + ','.join(f'{x:.3f}' for x in cal['roi']) + ')' if cal else 'none'}"
              f"; {st['saved_versions']} saved.")
        if not st["service_running"]:
            print("The stream service is not running: no live reading.")
        elif not v:
            print("No standby reading yet (standby is not on air right now).")
        else:
            on_air = "the wall sign" if v.get("show_sign") else "the synthetic BOX 2 card"
            print(f"On air in standby: {on_air}. State {v.get('state')}: {v.get('reason')}.")
            if v.get("score") is not None:
                print(f"Match {v.get('score')}, offset {v.get('offset_frac')}, sharpness {v.get('sharpness_ratio')} of "
                      f"calibrated, brightness {v.get('luma')}.")
        if not cal:
            print(f"Uncalibrated policy: {st['uncalibrated_policy']} "
                  f"({'the deployed fixed crop, unverified' if st['uncalibrated_policy'] == 'legacy' else 'the card'}).")
        print(f"Focus correction: {st['focus_correction']}.")
        return 0
    if sub in ("preview", "save"):
        p = _Parser(prog=f"box2-stream sign {sub}", add_help=False)
        p.add_argument("--roi", default="")
        p.add_argument("--note", default="")
        a = p.parse_args(rest)
        r = _request(c, sub, roi=a.roi, note=a.note)
        if not r.get("ok"):
            raise CommandError(r.get("message", "refused"))
        if sub == "preview":
            v = r.get("verdict") or {}
            print(f"Preview written to {c.paths.home / 'standby' / 'preview.jpg'} (yellow: calibrated region, "
                  f"green/red: where the sign was found). State {v.get('state')}: {v.get('reason')}.")
        else:
            c.audit("sign-save", version=r.get("version"), roi=a.roi or "current")
            print(f"Calibration {r.get('version')} saved. The service uses it within 2 seconds; "
                  f"\"box2-stream sign\" shows the result.")
        return 0
    if sub == "list":
        rows = store.versions()
        if not rows:
            print("No saved calibrations.")
        for row in rows:
            roi = ",".join(f"{x:.3f}" for x in row["roi"] or [])
            print(f"{'*' if row['current'] else ' '} {row['version']}  region {roi}  {row['note']}"
                  f"{'' if row['reference_present'] else '  (reference image missing)'}")
        return 0
    if sub == "restore":
        if len(rest) != 1:
            raise CommandError("usage: box2-stream sign restore VERSION (see: box2-stream sign list)")
        try:
            cal = store.restore(rest[0])
        except ValueError as exc:
            raise CommandError(str(exc))
        c.audit("sign-restore", version=cal.version)
        print(f"Calibration {cal.version} restored; the service uses it within 2 seconds.")
        return 0
    if sub == "clear":
        changed = store.clear()
        c.audit("sign-clear", changed=changed)
        policy = box2_standby.settings(c.cfg)["uncalibrated"]
        print(("Calibration cleared (saved versions kept). " if changed else "There was no calibration. ")
              + f"Standby now shows {'the deployed fixed crop' if policy == 'legacy' else 'the synthetic BOX 2 card'}.")
        return 0
    raise CommandError(f"unknown sign command {sub!r}: status, preview, save, list, restore, clear")
