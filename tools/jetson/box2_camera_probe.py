"""``box2-stream camera-probe``: a read-only look at what the NVR and room camera report they can do (Issue #11).

Issue #11 asks, before any focus correction, spotlight cue or audible cue is relied on, to "inspect preset 17,
focus, and firmware/API capabilities" and to "check RLC-823A/NVR capabilities". This module does exactly that and
nothing else:

* only the commands in ``READ_ONLY`` are ever sent (all ``Get*``, plus Login/Logout to open and close the
  session); anything else is refused before it reaches the network (``ProbeRefused``);
* it never moves the camera, never changes focus, light, siren, recording or any setting, and never reboots;
* the output is redacted: serial numbers, MAC and IP addresses, user names, tokens, preset names, Wi-Fi and
  network names never appear, and any value that looks like an address is masked.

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
    return [{"cmd": cmd, "action": spec["action"], "param": param}]


def _ok(reply: Optional[Dict[str, Any]]) -> bool:
    return isinstance(reply, dict) and reply.get("code") == 0


def _err(reply: Any) -> str:
    if isinstance(reply, dict):
        e = reply.get("error") or {}
        return f"rspCode {e.get('rspCode')}" if e else "no answer"
    return str(reply)


def run(call: Callable[[str, List[Dict[str, Any]]], Dict[str, Any]], channel: int = 0, user: str = "",
        privacy_preset: int = 17, stage_preset: int = 16) -> Dict[str, Any]:
    """Send every allow-listed read and summarize. ``call`` is the transport; every command goes through ``guard``."""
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
    return {"channel": int(channel), "sent": sent, "summary": summarize(raw, channel, privacy_preset, stage_preset),
            "raw": redact(raw)}


def _ability(raw: Dict[str, Any], channel: int) -> Dict[str, Any]:
    ab = ((raw.get("GetAbility") or {}).get("value") or {}).get("Ability") or {}
    chans = ab.get("abilityChn") or []
    chn = chans[channel] if isinstance(chans, list) and len(chans) > channel else {}
    keep = {}
    for k, v in (chn or {}).items():
        if re.search(r"ptz|zoom|focus|white|flood|led|light|alarm|audio|siren|preset", k, re.I) and isinstance(v, dict):
            keep[k] = v.get("ver", v.get("permit"))
    return keep


def summarize(raw: Dict[str, Any], channel: int = 0, privacy_preset: int = 17, stage_preset: int = 16) -> List[Dict[str, Any]]:
    """Facts the later stages depend on, each FOUND, NOT FOUND or ERROR, with redacted evidence."""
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

    ab = _ability(raw, channel)
    if ab:
        row("C8", "Channel abilities reported", "FOUND", ", ".join(f"{k}={v}" for k, v in sorted(ab.items())),
            "cross-checking C4-C7")
    else:
        row("C8", "Channel abilities reported", "NOT FOUND" if _ok(raw.get("GetAbility")) else "ERROR",
            _err(raw.get("GetAbility")) if not _ok(raw.get("GetAbility")) else "no matching ability keys",
            "cross-checking C4-C7")
    return rows


def render(report: Dict[str, Any]) -> str:
    lines = ["# BOX2 camera capability probe (read-only)", "",
             f"Channel {report['channel']}. Commands sent: {', '.join(report['sent'])} (plus Login/Logout). "
             "Nothing was moved, switched or changed.", "",
             "| ID | Capability | Status | Evidence (redacted) | Needed for |", "|---|---|---|---|---|"]
    for r in report["summary"]:
        ev = str(r["evidence"]).replace("|", "/")
        lines.append(f"| {r['id']} | {r['capability']} | {r['status']} | {ev} | {r['needed_for']} |")
    lines += ["", "Spotlight and audible cues stay on the fake actuator until the owner has run this probe, read C6/C7, "
              "and separately authorized a physical test outside show hours."]
    return "\n".join(lines) + "\n"
