"""``box2-stream camera-probe``: a read-only look at what the NVR and room camera report they can do (Issue #11).

Issue #11 asks, before any focus correction, spotlight cue or audible cue is relied on, to "inspect preset 17,
focus, and firmware/API capabilities" and to "check RLC-823A/NVR capabilities". The owner's comments of
2026-12-05 add: discover every saved preset (17 is the legacy standby, 18 the preferred candidate), the monitor
point and its automatic return, patrol, auto-tracking, and whether the camera can tell who recalled a preset.
This module does exactly that and nothing else:

* only the commands in ``READ_ONLY`` are ever sent (all ``Get*``, plus Login/Logout to open and close the
  session); anything else is refused before it reaches the network (``ProbeRefused``);
* it never moves the camera, never changes focus, light, siren, recording or any setting, and never reboots;
* the output is redacted: serial numbers, MAC and IP addresses, user names, tokens, preset names, Wi-Fi and
  network names never appear, and any value that looks like an address is masked. Preset names appear only
  with ``--show-names``, for the owner's own copy; ``--json`` keeps a short fingerprint of each name so a
  later probe (``--compare``) shows a preset that was removed, added or renamed.

The transport is passed in (``call(cmd, body) -> reply``) so the tests can use a fake NVR and the service
module can pass its own TLS-legacy NVR client.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

# The only commands this module may send, with the parameters each takes. "action": 1 asks the firmware for the
# allowed range as well as the value, which is how the focus range and light brightness range are learned.
READ_ONLY: Dict[str, Dict[str, Any]] = {
    "GetDevInfo": {"action": 0, "channel": False},
    "GetChannelstatus": {"action": 0, "channel": False},
    "GetAbility": {"action": 0, "channel": False, "user": True},
    "GetPtzPreset": {"action": 0, "channel": True},
    "GetZoomFocus": {"action": 1, "channel": True},
    "GetAutoFocus": {"action": 1, "channel": True},
    "GetWhiteLed": {"action": 1, "channel": True},
    "GetAudioAlarm": {"action": 1, "channel": True},
    "GetAudioAlarmV20": {"action": 1, "channel": True},
    "GetAudioCfg": {"action": 1, "channel": True},
    "GetIrLights": {"action": 1, "channel": True},
    # Owner comments 2026-12-05: monitor point (guard) and its automatic return, patrol, position, auto-tracking.
    "GetPtzGuard": {"action": 0, "channel": True},
    "GetPtzPatrol": {"action": 0, "channel": True},
    "GetPtzCurPos": {"action": 0, "channel": True, "wrap": "PtzCurPos"},
    "GetAiCfg": {"action": 0, "channel": True},
}
SESSION = ("Login", "Logout")

REDACT_KEYS = {
    "serial", "uid", "mac", "ip", "ipaddress", "ipaddr", "gateway", "mask", "dns", "ddns", "domain", "host",
    "url", "username", "user", "password", "token", "ssid", "wifi", "email", "p2p", "name", "devname", "osd",
    "cloud", "pushtoken", "key", "secret", "nickname",
}
_ADDR = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b")


class ProbeRefused(RuntimeError):
    """A command outside the read-only allow-list was about to be sent. Nothing was sent."""


def guard(cmd: str) -> None:
    if cmd not in READ_ONLY and cmd not in SESSION:
        raise ProbeRefused(f"{cmd} is not a read-only probe command; nothing was sent")


def redact(value: Any, key: str = "") -> Any:
    k = key.lower()
    if k in REDACT_KEYS or any(k.endswith(s) for s in ("mac", "serial", "uid", "token", "password", "addr")):
        return "[redacted]" if value not in (None, "", [], {}) else value
    if isinstance(value, dict):
        return {kk: redact(vv, kk) for kk, vv in value.items()}
    if isinstance(value, list):
        return [redact(v, key) for v in value]
    if isinstance(value, str):
        return _ADDR.sub("[redacted]", value)
    return value


def _body(cmd: str, channel: int, user: str) -> List[Dict[str, Any]]:
    spec = READ_ONLY[cmd]
    param: Dict[str, Any] = {}
    if spec.get("channel"):
        param["channel"] = int(channel)
    if spec.get("user"):
        param["User"] = {"userName": user}
    if spec.get("wrap"):
        param = {spec["wrap"]: param}
    return [{"cmd": cmd, "action": spec["action"], "param": param}]


def _ok(reply: Optional[Dict[str, Any]]) -> bool:
    return isinstance(reply, dict) and reply.get("code") == 0


def _err(reply: Any) -> str:
    if isinstance(reply, dict):
        e = reply.get("error") or {}
        return f"rspCode {e.get('rspCode')}" if e else "no answer"
    return str(reply)


def run(call: Callable[[str, List[Dict[str, Any]]], Dict[str, Any]], channel: int = 0, user: str = "",
        privacy_preset: int = 17, stage_preset: int = 16, candidate_preset: Optional[int] = 18,
        show_names: bool = False, previous: Optional[Dict[str, Any]] = None,
        recall_channel: int = 0) -> Dict[str, Any]:
    """Send every allow-listed read and summarize. ``call`` is the transport; every command goes through ``guard``.
    ``previous`` is an earlier ``--json`` report (its ``inventory``) to compare the saved presets with.
    ``recall_channel`` is the channel the stream service recalls presets on (row C16)."""
    raw: Dict[str, Any] = {}
    sent: List[str] = []
    for cmd in READ_ONLY:
        guard(cmd)
        sent.append(cmd)
        try:
            raw[cmd] = call(cmd, _body(cmd, channel, user))
        except ProbeRefused:
            raise
        except Exception as exc:  # one failed read never stops the others
            raw[cmd] = {"code": -1, "error": {"detail": type(exc).__name__}}
    inv = inventory(raw)
    summary = summarize(raw, channel, privacy_preset, stage_preset, candidate_preset=candidate_preset,
                        show_names=show_names, recall_channel=recall_channel)
    if previous is not None:
        summary.append(compare(previous, inv))
    return {"channel": int(channel), "sent": sent, "summary": summary, "inventory": inv,
            "names_shown": bool(show_names), "raw": redact(raw)}


def _clean_name(name: Any) -> str:
    s = re.sub(r"[^A-Za-z0-9 _.,:+()#-]", "?", str(name or ""))[:32].strip()
    return _ADDR.sub("[redacted]", s)


def _presets(raw: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    pre = raw.get("GetPtzPreset")
    if not _ok(pre):
        return None
    out = []
    for p in ((pre.get("value") or {}).get("PtzPreset")) or []:
        try:
            if isinstance(p, dict) and int(p.get("enable", 0) or 0):
                out.append({"id": int(p.get("id")), "name": str(p.get("name") or "")})
        except (TypeError, ValueError):
            continue
    return sorted(out, key=lambda p: p["id"])


def inventory(raw: Dict[str, Any]) -> Dict[str, Any]:
    """What a later probe compares with: saved preset ids with a fingerprint of each name (never the name), the
    monitor point and patrol settings. Kept in ``--json`` output."""
    import hashlib
    presets = _presets(raw)
    guard_v = ((raw.get("GetPtzGuard") or {}).get("value") or {}).get("PtzGuard") if _ok(raw.get("GetPtzGuard")) else None
    return {"presets": None if presets is None else
            [{"id": p["id"], "name_fp": hashlib.sha256(p["name"].encode()).hexdigest()[:12]} for p in presets],
            "guard": {k: guard_v.get(k) for k in ("benable", "bexistPos", "timeout")} if isinstance(guard_v, dict) else None}


def compare(previous: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    """C17: every preset that was saved at the earlier probe is still saved, under the same name."""
    what, needed = "Saved presets since the earlier probe", "showing that no preset was overwritten or deleted"
    before = (previous.get("inventory") or previous).get("presets") if isinstance(previous, dict) else None
    now = current.get("presets")
    if before is None or now is None:
        return {"id": "C17", "capability": what, "status": "ERROR",
                "evidence": "no preset list in " + ("the earlier report" if before is None else "this probe"),
                "needed_for": needed}
    b = {int(p["id"]): p.get("name_fp") for p in before}
    n = {int(p["id"]): p.get("name_fp") for p in now}
    removed = sorted(set(b) - set(n))
    added = sorted(set(n) - set(b))
    renamed = sorted(i for i in set(b) & set(n) if b[i] != n[i])
    if not (removed or renamed):
        return {"id": "C17", "capability": what, "status": "FOUND",
                "evidence": f"all {len(b)} earlier presets still saved with the same names"
                            + (f"; added since: {', '.join(map(str, added))}" if added else ""), "needed_for": needed}
    parts = ([f"removed: {', '.join(map(str, removed))}"] if removed else []) + \
            ([f"renamed: {', '.join(map(str, renamed))}"] if renamed else []) + \
            ([f"added: {', '.join(map(str, added))}"] if added else [])
    return {"id": "C17", "capability": what, "status": "ATTENTION", "evidence": "; ".join(parts), "needed_for": needed}


def _ability(raw: Dict[str, Any], channel: int) -> Dict[str, Any]:
    ab = ((raw.get("GetAbility") or {}).get("value") or {}).get("Ability") or {}
    chans = ab.get("abilityChn") or []
    chn = chans[channel] if isinstance(chans, list) and len(chans) > channel else {}
    keep = {}
    for k, v in (chn or {}).items():
        if re.search(r"ptz|zoom|focus|white|flood|led|light|alarm|audio|siren|preset", k, re.I) and isinstance(v, dict):
            keep[k] = v.get("ver", v.get("permit"))
    return keep


def summarize(raw: Dict[str, Any], channel: int = 0, privacy_preset: int = 17, stage_preset: int = 16,
              candidate_preset: Optional[int] = 18, show_names: bool = False,
              recall_channel: int = 0) -> List[Dict[str, Any]]:
    """Facts the later stages depend on, each FOUND, NOT FOUND, ERROR or ATTENTION (a camera setting that can
    move it without the Director, or a mismatch), with redacted evidence."""
    rows: List[Dict[str, Any]] = []

    def row(fid, what, status, evidence, needed_for):
        rows.append({"id": fid, "capability": what, "status": status, "evidence": evidence, "needed_for": needed_for})

    dev = raw.get("GetDevInfo")
    if _ok(dev):
        info = (dev.get("value") or {}).get("DevInfo") or {}
        row("C1", "Device and firmware", "FOUND",
            f"model {info.get('model', '?')}, firmware {info.get('firmVer', '?')}, hardware {info.get('hardVer', '?')}, "
            f"{info.get('channelNum', '?')} channels", "matching the firmware to Reolink's API notes")
    else:
        row("C1", "Device and firmware", "ERROR", _err(dev), "matching the firmware to Reolink's API notes")

    pre = raw.get("GetPtzPreset")
    if _ok(pre):
        presets = ((pre.get("value") or {}).get("PtzPreset")) or []
        by_id = {int(p.get("id", -1)): p for p in presets if isinstance(p, dict)}
        for pid, label, fid in ((privacy_preset, "privacy (wall sign)", "C2"), (stage_preset, "stage", "C3")):
            p = by_id.get(int(pid))
            on = bool(p and int(p.get("enable", 0) or 0))
            row(fid, f"Preset {pid}, {label}", "FOUND" if on else "NOT FOUND",
                f"preset {pid} {'saved' if on else 'not saved on this channel'} (name not shown)",
                "standby framing" if fid == "C2" else "stage framing")
    else:
        row("C2", f"Preset {privacy_preset}, privacy (wall sign)", "ERROR", _err(pre), "standby framing")
        row("C3", f"Preset {stage_preset}, stage", "ERROR", _err(pre), "stage framing")

    zf = raw.get("GetZoomFocus")
    if _ok(zf):
        cur = (zf.get("value") or {}).get("ZoomFocus") or {}
        rng = ((zf.get("range") or {}).get("ZoomFocus")) or {}
        frng = ((rng.get("focus") or {}).get("pos")) or {}
        zrng = ((rng.get("zoom") or {}).get("pos")) or {}
        row("C4", "Lens zoom and focus positions readable", "FOUND",
            f"zoom {(cur.get('zoom') or {}).get('pos')} (range {zrng.get('min', '?')}-{zrng.get('max', '?')}), focus "
            f"{(cur.get('focus') or {}).get('pos')} (range {frng.get('min', '?')}-{frng.get('max', '?')})",
            "saving the lens position with the sign calibration; focus correction")
    else:
        row("C4", "Lens zoom and focus positions readable", "ERROR" if zf else "NOT FOUND", _err(zf),
            "saving the lens position with the sign calibration; focus correction")

    af = raw.get("GetAutoFocus")
    if _ok(af):
        dis = ((af.get("value") or {}).get("AutoFocus") or {}).get("disable")
        row("C5", "Autofocus setting", "FOUND",
            f"autofocus {'off (manual focus)' if dis else 'on'} (disable={dis})",
            "deciding whether focus correction is needed at all")
    else:
        row("C5", "Autofocus setting", "NOT FOUND", _err(af), "deciding whether focus correction is needed at all")

    wl = raw.get("GetWhiteLed")
    if _ok(wl):
        v = (wl.get("value") or {}).get("WhiteLed") or {}
        r = ((wl.get("range") or {}).get("WhiteLed") or {}).get("bright") or {}
        row("C6", "Spotlight (white LED) control", "FOUND",
            f"mode {v.get('mode')}, brightness {v.get('bright')} (range {r.get('min', '?')}-{r.get('max', '?')}); "
            "the probe did not switch it", "5-minute spotlight cue and wrap-up light")
    else:
        row("C6", "Spotlight (white LED) control", "NOT FOUND", _err(wl), "5-minute spotlight cue and wrap-up light")

    alarms = [c for c in ("GetAudioAlarmV20", "GetAudioAlarm") if _ok(raw.get(c))]
    if alarms:
        row("C7", "Audible alarm (siren) settings", "FOUND",
            f"{alarms[0]} answers; the probe did not sound it. Volume and tone limits must be confirmed on site",
            "the moderate wrap-up sound (never the siren pattern)")
    else:
        row("C7", "Audible alarm (siren) settings", "NOT FOUND", _err(raw.get("GetAudioAlarm")),
            "the moderate wrap-up sound (never the siren pattern)")

    _discovery(raw, row, privacy_preset, stage_preset, candidate_preset, show_names, channel, recall_channel)

    ab = _ability(raw, channel)
    if ab:
        row("C8", "Channel abilities reported", "FOUND", ", ".join(f"{k}={v}" for k, v in sorted(ab.items())),
            "cross-checking C4-C7")
    else:
        row("C8", "Channel abilities reported", "NOT FOUND" if _ok(raw.get("GetAbility")) else "ERROR",
            _err(raw.get("GetAbility")) if not _ok(raw.get("GetAbility")) else "no matching ability keys",
            "cross-checking C4-C7")
    rows.sort(key=lambda r: int(r["id"][1:]))
    return rows


def _discovery(raw, row, privacy_preset, stage_preset, candidate_preset, show_names, channel, recall_channel) -> None:
    """C9-C16 (owner comments 2026-12-05): the standby candidate, every saved preset, the monitor point and its
    automatic return, patrol, position, auto-tracking, attribution and the recall channel."""
    presets = _presets(raw)
    if candidate_preset is not None and int(candidate_preset) != int(privacy_preset):
        need = "the preferred standby composition (adopted only after a verified preview and a new calibration)"
        if presets is None:
            row("C9", f"Preset {candidate_preset}, standby candidate", "ERROR", _err(raw.get("GetPtzPreset")), need)
        else:
            on = any(p["id"] == int(candidate_preset) for p in presets)
            row("C9", f"Preset {candidate_preset}, standby candidate", "FOUND" if on else "NOT FOUND",
                f"preset {candidate_preset} {'saved' if on else 'not saved on this channel'}; standby still uses "
                f"preset {privacy_preset}", need)
    need = "keeping every saved preset (the program never saves, renames or deletes one)"
    if presets is None:
        row("C10", "All saved presets", "ERROR", _err(raw.get("GetPtzPreset")), need)
    else:
        roles = {int(privacy_preset): "standby", int(stage_preset): "stage"}
        if candidate_preset is not None:
            roles.setdefault(int(candidate_preset), "standby candidate")
        items = []
        for p in presets:
            label = str(p["id"])
            if show_names:
                label += f' "{_clean_name(p["name"])}"'
            if p["id"] in roles:
                label += f" ({roles[p['id']]})"
            items.append(label)
        row("C10", "All saved presets", "FOUND" if presets else "NOT FOUND",
            f"{len(presets)} saved: {', '.join(items) or 'none'}" + ("" if show_names else " (names not shown)"), need)

    g = raw.get("GetPtzGuard")
    need = "the Director and the camera never moving it against each other"
    if _ok(g):
        v = (g.get("value") or {}).get("PtzGuard") or {}
        on, exist, timeout = bool(int(v.get("benable", 0) or 0)), bool(int(v.get("bexistPos", 0) or 0)), v.get("timeout")
        row("C11", "Monitor point (guard) and automatic return", "ATTENTION" if on else "FOUND",
            f"monitor point saved: {'yes' if exist else 'no'}; automatic return {'ON after ' + str(timeout) + ' s' if on else 'off'}"
            + ("; the camera returns there by itself when no PTZ command arrives, which can move it off the stage "
               "during a set or off the standby preset" if on else ""), need)
    else:
        row("C11", "Monitor point (guard) and automatic return", "NOT FOUND", _err(g), need)

    pt = raw.get("GetPtzPatrol")
    if _ok(pt):
        routes = [r for r in ((pt.get("value") or {}).get("PtzPatrol") or []) if isinstance(r, dict)]
        active = [r for r in routes if int(r.get("enable", 0) or 0)]
        running = [r for r in routes if int(r.get("running", 0) or 0)]
        row("C12", "Patrol (cruise) routes", "ATTENTION" if running else "FOUND",
            f"{len(active)} enabled route(s)" + (f"; {len(running)} RUNNING now" if running else "; none running"), need)
    else:
        row("C12", "Patrol (cruise) routes", "NOT FOUND", _err(pt), need)

    cp = raw.get("GetPtzCurPos")
    need = "telling a manual move from the Director's placement; observing a preset arrival"
    if _ok(cp):
        v = (cp.get("value") or {}).get("PtzCurPos") or {}
        row("C13", "Current pan/tilt position readable", "FOUND", f"pan {v.get('Ppos')}, tilt {v.get('Tpos')} (raw units)", need)
    else:
        row("C13", "Current pan/tilt position readable", "NOT FOUND", _err(cp), need)

    ai = raw.get("GetAiCfg")
    need = "no automatic camera movement the Director does not know about"
    if _ok(ai):
        v = ai.get("value") or {}
        track = int(v.get("aiTrack", 0) or 0)
        row("C14", "Camera auto-tracking", "ATTENTION" if track else "FOUND",
            "auto-tracking ON: the camera can follow people by itself (the Director switches it off only when the "
            "stage goes on air)" if track else "auto-tracking off", need)
    else:
        row("C14", "Camera auto-tracking", "NOT FOUND", _err(ai), need)

    row("C15", "Who recalled a preset or moved the camera", "NOT FOUND",
        "none of the read-only commands reports who moved the camera or recalled a preset, or that a recall happened"
        + ("; C13 shows only where it points" if _ok(cp) else ""),
        "a preset recalled in the Reolink app counts only as a suggestion, never as owner intent or permission")

    row("C16", "Channel used for preset recalls", "FOUND" if int(channel) == int(recall_channel) else "ATTENTION",
        f"nvr_channel {channel}; presets are recalled on channel {recall_channel}"
        + ("" if int(channel) == int(recall_channel) else ": the probe read a different channel from the one the "
           "service moves"), "recalling the standby and stage presets on the right camera")


def render(report: Dict[str, Any]) -> str:
    lines = ["# BOX2 camera capability probe (read-only)", "",
             f"Channel {report['channel']}. Commands sent: {', '.join(report['sent'])} (plus Login/Logout). "
             "Nothing was moved, switched or changed. No preset was saved, renamed or deleted.", ""]
    if report.get("names_shown"):
        lines += ["**This copy shows your preset names.** Keep it private, or run again without --show-names to share.",
                  ""]
    lines += ["| ID | Capability | Status | Evidence (redacted) | Needed for |", "|---|---|---|---|---|"]
    for r in report["summary"]:
        ev = str(r["evidence"]).replace("|", "/")
        lines.append(f"| {r['id']} | {r['capability']} | {r['status']} | {ev} | {r['needed_for']} |")
    lines += ["", "Spotlight and audible cues stay on the fake actuator until the owner has run this probe, read C6/C7, "
              "and separately authorized a physical test outside show hours.", "",
              "ATTENTION rows are settings that can move the camera without the Director. Nothing here changes them: "
              "decide in review (runbook stage B) whether to change them in the Reolink app.",
              "A camera position, preset or monitor point never grants the microphone, recording or the public stage."]
    return "\n".join(lines) + "\n"
