"""One live snapshot for every page and the live bar, built at most once a second however many browsers poll.

Sources, all read-only:
* ``air``: the installed Director Console's status payload (mode, what is on air, recording, the show card);
* ``stream``: an allow-listed subset of the running service's ``status.json`` (frame rate, music, microphone
  level and gate, camera shot), with its age. Nothing else from that file leaves the Jetson (it also names
  the NVR's address);
* ``requested``: what the owner last asked for in ``state.json`` (music and captions settings), so a page can
  show *requested* next to *actual*;
* ``program``: the programming engine's status lines (numbers only for concealed segments);
* ``screens``: the stage-screen server's health;
* ``system``: load, memory, temperature, disk.

Every value the Control Center did not read is shown as *unknown*, never guessed.
"""
from __future__ import annotations

import os
import shutil
import threading
import time
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from .installed import Installed, scrub

STREAM_KEYS = (
    "state", "since", "restarts", "last_error", "fps", "bitrate", "frame", "out_time", "updated", "mode", "view",
    "operating_mode", "view_policy", "stream_cadence", "next_scheduled_refresh",
    "shot", "shot_reason", "optical_zoom_pos", "slew_concealing", "active_set_start_epoch",
    "signal_integrity",
    "mic_dbfs", "mic_gated", "mic_authority", "voice_ducking", "music_mode", "dj_mode", "effective_dj_mode",
    "audio_source", "music_playing", "music_track", "music_gain", "music_onstage_mode",
    "captions_enabled", "captions_engine",
)
# Left out on purpose: nvr_ip (the NVR's address), mic_source_id (a device identifier) and last_caption (the
# performer's words: they stay in the caption log, not in a status poll).
REQUESTED_KEYS = ("music", "captions", "dj", "subject_select", "cadence", "nvr_ack_epoch")
MUSIC_REQUESTED = ("mode", "idle_volume", "onstage_volume", "onstage_speech_volume", "onstage_mode", "skip_seq")
STALE_S = 5.0


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def system_stats(paths_for_disk: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    try:
        load = Path("/proc/loadavg").read_text().split()
        out["load1"], out["load5"] = float(load[0]), float(load[1])
    except (OSError, ValueError, IndexError):
        pass
    out["cpus"] = os.cpu_count() or 1
    try:
        mem = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, _, v = line.partition(":")
            mem[k] = int(v.split()[0])
        out["mem_used_pct"] = round(100.0 * (1 - mem["MemAvailable"] / mem["MemTotal"]), 1)
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        pass
    temps = []
    try:
        for zone in sorted(os.listdir("/sys/class/thermal")):
            if zone.startswith("thermal_zone"):
                try:
                    temps.append(int(Path(f"/sys/class/thermal/{zone}/temp").read_text().strip()) / 1000.0)
                except (OSError, ValueError):
                    pass
    except OSError:
        pass
    if temps:
        out["temp_c"] = round(max(temps), 1)
    try:
        out["uptime_s"] = int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        pass
    for p in paths_for_disk:
        try:
            out["disk_free_gb"] = round(shutil.disk_usage(p).free / 1e9, 1)
            break
        except OSError:
            continue
    return out


class Live:
    def __init__(self, inst: Installed, air: Callable[[], Dict[str, Any]], program: Callable[[], List[str]],
                 screens: Callable[[], Dict[str, Any]], clock: Callable[[], float] = time.time, ttl_s: float = 1.0,
                 tz: Optional[tzinfo] = None, after: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.inst = inst
        self._after = after              # adds derived parts (requested-versus-observed) to each new snapshot
        self.tz = tz or ZoneInfo("America/New_York")
        self._air, self._program, self._screens = air, program, screens
        self.clock = clock
        self.ttl_s = ttl_s
        self._lock = threading.Lock()
        self._cached: Optional[Dict[str, Any]] = None
        self._at = -1e9
        self.builds = 0

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if self._cached is None or now - self._at >= self.ttl_s:
                self._cached = self._build()
                if self._after is not None:
                    try:
                        self._after(self._cached)
                    except Exception as exc:
                        self._cached["after_error"] = scrub(f"{exc.__class__.__name__}: {exc}")[:200]
                self._at = now
                self.builds += 1
            return self._cached

    # ------------------------------------------------------------------------------------------ parts
    def _safe(self, fn: Callable[[], Any], fallback: Any) -> Any:
        try:
            return fn()
        except Exception as exc:  # a broken source must not take the whole page down
            return {**fallback, "error": scrub(f"{exc.__class__.__name__}: {exc}")[:300]}

    def _stream(self, now: float) -> Dict[str, Any]:
        raw = self.inst.read_json("status.json")
        age = self.inst.file_age_s("status.json", now)
        s = {k: raw.get(k) for k in STREAM_KEYS if k in raw}
        # The nested signal record also contains the NVR and microphone identifiers.
        if "signal_integrity" in s:
            signal = s["signal_integrity"]
            allowed = ("mic_verified", "pre_mix_isolated", "focus_sharpness", "face_luma",
                       "jukebox_luma", "speech_snr_db", "av_drift_ms", "mic_interruptions")
            s["signal_integrity"] = {k: signal[k] for k in allowed if isinstance(signal, dict)
                                     and type(signal.get(k)) in (int, float, bool)}
        if s.get("last_error"):
            s["last_error"] = scrub(str(s["last_error"]))[:300]
        s["age_s"] = None if age is None else round(age, 1)
        s["fresh"] = age is not None and 0 <= age <= STALE_S
        fps = _num(s.get("fps"))
        if age is None:
            s["health_text"], s["health_class"] = "no status file", "bad"
        elif age < 0 or age > STALE_S:
            s["health_text"], s["health_class"] = f"no update for {int(age)} s", "bad"
        else:
            st = str(s.get("state") or "?")
            s["health_text"] = f"{st}, {fps:.1f} fps" if fps is not None else st
            s["health_class"] = "ok" if st in ("live", "testing") else "warn"
        s["encoder_text"] = s["health_text"].replace("live", "running")
        info = raw.get("delivery")
        report, detail = "unknown", ""
        s["publisher_text"] = "unverified"
        if s["fresh"] and isinstance(info, dict):
            if info.get("encoder") in ("pending", "advancing", "stale"):
                s["encoder_text"] = info["encoder"] + (f", {fps:.1f} fps" if fps is not None else "")
                s["health_class"] = {"pending":"warn","advancing":"ok","stale":"bad"}[info["encoder"]]
            if info.get("publisher") in ("legacy", "running", "disconnected"):
                s["publisher_text"] = info["publisher"]
            stamp = _num(info.get("checked"))
            if stamp and 0 <= now - stamp <= 35 and info.get("platform") in ("live", "offline"):
                report = info["platform"]
            state = info.get("status")
            if report == "unknown" and info.get("reason") in ("authorization_required", "rate_limited",
                                                                "provider_error", "stale_response", "stale"):
                detail = " · " + info["reason"].replace("_", " ")
            if state in ("retry_limit", "recovering", "check_publisher", "clock_rollback",
                         "blocked", "metadata_mismatch", "await_metadata", "identity_unverified", "backoff"):
                detail = " · " + state.replace("_", " ")
        s["platform_text"] = report + detail
        s["platform_class"] = ("bad" if report == "offline" else
                               "ok" if report == "live" and not detail else "warn")
        db = _num(s.get("mic_dbfs"))
        if not s["fresh"] or db is None:
            s["mic_text"] = "unknown"
        else:
            s["mic_text"] = f"{db:.0f} dB, {'gated (muted)' if s.get('mic_gated') else 'open'}"
        mode = s.get("music_mode")
        track = str(s.get("music_track") or "").strip()
        if not s["fresh"] or mode is None:
            s["music_text"] = "unknown"
        else:
            s["music_text"] = f"{mode}" + (f": {track[:60]}" if track and s.get("music_playing") else "")
        return s

    def _requested(self) -> Dict[str, Any]:
        st = self.inst.read_json("state.json")
        out = {k: st.get(k) for k in REQUESTED_KEYS if k in st}
        if isinstance(out.get("music"), dict):
            out["music"] = {k: out["music"].get(k) for k in MUSIC_REQUESTED if k in out["music"]}
        mode = (out.get("music") or {}).get("mode") if isinstance(out.get("music"), dict) else None
        out["music_mode_text"] = str(mode) if mode else "not set (automatic)"
        return out

    def _build(self) -> Dict[str, Any]:
        now = self.clock()
        air = self._safe(self._air, {"mode": "unknown", "mode_label": "Unknown", "air_class": "off",
                                     "on_air_text": "Unknown: the Control Center cannot read the broadcast state.",
                                     "authorities": {}})
        if air.get("air_class") == "public":
            air["on_air_short"] = "PUBLIC stage output"
            air["on_air_text"] = "Local output may expose the stage or microphone (PUBLIC). Check Twitch separately."
        elif air.get("mode") == "off":
            air["on_air_short"] = "Stream off"
        elif air.get("mode") == "unknown":
            air["on_air_short"] = "Unknown"
        else:
            air["on_air_short"] = "House programming"
        if isinstance(air.get("show_text"), str):
            air["show_text"] = air["show_text"].replace("SHOW: LIVE", "SHOW: LOCAL STAGE")
        sess = air.get("session") or {}
        air["recording_short"] = ("recording" if air.get("recording") else
                                  "session open, not recording" if sess else "not recording")
        program = self._safe(lambda: {"lines": self._program()}, {"lines": []})
        lines = [str(x) for x in program.get("lines") or []]
        useful = [x for x in lines if not x.startswith("context:")]      # the first line is the authority context
        first = useful[0].split(": run `")[0] if useful else ""      # terminal hints mean nothing on this page
        program["short"] = (first[:80] if first else ("unavailable" if program.get("error") else "idle"))
        screens = self._safe(self._screens, {"endpoints": []})
        eps = screens.get("endpoints") or []
        showing = sum(1 for e in eps if e.get("status") in ("showing", "updating", "behind"))
        if screens.get("error") or screens.get("running") is False:
            screens["short"] = "server not running"
        elif not eps:
            screens["short"] = "none paired"
        else:
            screens["short"] = f"{showing} of {len(eps)} connected"
        stream = self._stream(now)
        disks = [str(air.get("sessions_dir") or ""), str(self.inst.state)]
        system = system_stats([d for d in disks if d])
        bits = []
        if "load1" in system:
            bits.append(f"load {system['load1']:.1f} on {system['cpus']} cores")
        if "temp_c" in system:
            bits.append(f"{system['temp_c']:.0f} °C")
        if "disk_free_gb" in system:
            bits.append(f"{system['disk_free_gb']:.0f} GB free")
        system["short"] = ", ".join(bits) or "unknown"
        return {
            "now": now,
            "meta": {"built": now, "fresh_text": datetime.fromtimestamp(now, self.tz).strftime("%H:%M:%S"),
                     "revision": self.inst.revision},
            "air": air, "stream": stream, "requested": self._requested(), "program": program,
            "screens": screens, "system": system,
        }


def get_path(snapshot: Dict[str, Any], dotted: str) -> Any:
    cur: Any = snapshot
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur
