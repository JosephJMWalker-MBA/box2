"""Stage actuators: the spotlight, the room alarm, the camera's preset moves and the program router.

Every physical device sits behind a small interface with a **fake** that records what would happen. The fakes
are the default everywhere, and nothing in this package switches a real light, sounds a real alarm or moves a
real camera unless the owner configures a physical adapter after the physical validation procedure.

``Guarded`` wraps any actuator call with a time limit (a hung NVR request cannot hold the stage director) and
remembers faults: after a fault or a time-out the device is not called again until the owner resets it, and the
director treats it as unavailable (lights off, alarm and preset moves suppressed).

Physical adapters (all disabled by default; their request shapes are **unverified against the venue's NVR** and
must pass the physical procedure first):

* ``ReolinkSpotlight``: the stage-facing camera's white LED (``SetWhiteLed``), the light the owner's Dec 7
  direction keeps on for the whole set;
* ``ReolinkSiren``: the camera's audio alarm, one bounded play (``AudioAlarmPlay`` with ``times`` = 1);
* ``LocalTone``: a short tone from the Jetson's own audio output, if a room speaker is connected (bounded
  length and volume; never a continuous siren);
* ``ReolinkPresets``: recall (``ToPos``) of two presets the owner names, the calibrated safe standby and the
  stage position. It cannot save, clear or move to any other preset, and it refuses presets 17 and 18 unless
  the owner explicitly names them as the calibrated standby (they are never written).

The ``ProgramRouter`` is not hardware: it is how the director asks the broadcast to cut to house programming
and isolate the stage microphone, and how it learns whether that actually happened (``verify``). Its fake can
be told to fail, to exercise the "isolation could not be confirmed" path.
"""
from __future__ import annotations

import math
import struct
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

CALL_TIMEOUT_S = 2.0
ALARM_MAX_S = 5.0
ALARM_MIN_S = 0.5
PROTECTED_PRESETS = (17, 18)


class ActuatorError(Exception):
    pass


class ActuatorTimeout(ActuatorError):
    pass


class Guarded:
    """Calls ``fn`` with a time limit; after a fault the device stays unavailable until ``reset``."""

    def __init__(self, name: str, timeout_s: float = CALL_TIMEOUT_S):
        self.name = name
        self.timeout_s = timeout_s
        self.fault: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.fault is None

    def call(self, fn: Callable[..., Any], *args: Any) -> Any:
        if self.fault is not None:
            raise ActuatorError(f"{self.name} is unavailable after a fault ({self.fault})")
        box: Dict[str, Any] = {}

        def run() -> None:
            try:
                box["value"] = fn(*args)
            except BaseException as exc:   # noqa: BLE001 - recorded as a fault, never raised in the worker
                box["error"] = exc
        t = threading.Thread(target=run, name=f"actuator-{self.name}", daemon=True)
        t.start()
        t.join(self.timeout_s)
        if t.is_alive():
            self.fault = f"no answer within {self.timeout_s:g} s"
            raise ActuatorTimeout(f"{self.name}: {self.fault}")
        if "error" in box:
            self.fault = type(box["error"]).__name__
            raise ActuatorError(f"{self.name}: {self.fault}") from box["error"]
        return box.get("value")

    def reset(self) -> None:
        self.fault = None


# ------------------------------------------------------------------------------------------------ fakes
class Recorder:
    """Shared, ordered record of what every fake did (the tests check ordering across devices)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.events: List[Tuple[float, str, Any]] = []
        self._lock = threading.Lock()

    def add(self, what: str, detail: Any = None) -> None:
        with self._lock:
            self.events.append((self.clock(), what, detail))

    def names(self) -> List[str]:
        return [e[1] for e in self.events]


class FakeLight:
    physical = False

    def __init__(self, rec: Recorder, fail: bool = False, hang_s: float = 0.0):
        self.rec, self.fail, self.hang_s = rec, fail, hang_s
        self.on = False

    def set(self, on: bool, brightness: int) -> None:
        if self.hang_s:
            time.sleep(self.hang_s)
        if self.fail:
            raise OSError("fake light fault")
        self.on = bool(on)
        self.rec.add("light_on" if on else "light_off", int(brightness) if on else None)


class FakeAlarm:
    physical = False

    def __init__(self, rec: Recorder, fail: bool = False, hang_s: float = 0.0):
        self.rec, self.fail, self.hang_s = rec, fail, hang_s
        self.sounding = False

    def sound(self, seconds: float) -> None:
        if self.hang_s:
            time.sleep(self.hang_s)
        if self.fail:
            raise OSError("fake alarm fault")
        self.sounding = True
        self.rec.add("alarm", round(seconds, 2))

    def stop(self) -> None:
        self.sounding = False
        self.rec.add("alarm_stop")


class FakePresets:
    physical = False

    def __init__(self, rec: Recorder, standby: Optional[int] = None, stage: Optional[int] = None,
                 fail: bool = False):
        self.rec, self.fail = rec, fail
        self.standby_id, self.stage_id = standby, stage

    def go(self, which: str) -> None:
        if self.fail:
            raise OSError("fake preset fault")
        preset = self.standby_id if which == "standby" else self.stage_id
        if preset is None:
            raise ActuatorError(f"no calibrated {which} preset is configured")
        self.rec.add(f"preset_{which}", preset)


class FakeRouter:
    """The broadcast side: cut to house programming, isolate the stage microphone, report what happened."""
    physical = False

    def __init__(self, rec: Recorder, verifies: bool = True):
        self.rec = rec
        self.verifies = verifies           # False: the broadcast cannot confirm isolation
        self.cut = False
        self.isolated = False
        self.neutral_on = False

    def cut_to_house(self) -> None:
        self.cut = True
        self.rec.add("program_cut_to_house")

    def isolate_stage_audio(self) -> None:
        self.isolated = True
        self.rec.add("stage_audio_isolated")

    def verify(self) -> Optional[bool]:
        ok = self.verifies and self.cut and self.isolated
        self.rec.add("isolation_verified" if ok else "isolation_unconfirmed")
        return ok

    def neutral(self) -> None:
        self.neutral_on = True
        self.rec.add("neutral_output")

    def release(self) -> None:
        self.isolated = False
        self.neutral_on = False
        self.rec.add("stage_audio_released")


# ------------------------------------------------------------------------------------------------ physical
class ReolinkSpotlight:
    """``SetWhiteLed`` through the NVR API. ``call(cmd, param)`` is the owner-configured NVR client."""
    physical = True

    def __init__(self, call: Callable[[str, Dict[str, Any]], Any], channel: int = 0):
        self.call, self.channel = call, int(channel)
        self.on = False

    def set(self, on: bool, brightness: int) -> None:
        self.call("SetWhiteLed", {"WhiteLed": {"channel": self.channel, "state": 1 if on else 0,
                                               "bright": max(10, min(100, int(brightness)))}})
        self.on = bool(on)


class ReolinkSiren:
    """One bounded play of the camera's audio alarm. Never ``manual_switch`` on (a continuous siren)."""
    physical = True

    def __init__(self, call: Callable[[str, Dict[str, Any]], Any], channel: int = 0):
        self.call, self.channel = call, int(channel)

    def sound(self, seconds: float) -> None:
        self.call("AudioAlarmPlay", {"channel": self.channel, "alarm_mode": "times", "times": 1,
                                     "manual_switch": 0})

    def stop(self) -> None:
        self.call("AudioAlarmPlay", {"channel": self.channel, "alarm_mode": "manul", "manual_switch": 0})


class LocalTone:
    """A short two-tone alarm from the Jetson's audio output (``aplay``): at most ``ALARM_MAX_S`` seconds and
    60 % of full scale, gently enveloped (no click, no rapid on/off pattern)."""
    physical = True

    def __init__(self, workdir: Path, device: str = "", volume: int = 40,
                 runner: Callable[..., Any] = subprocess.Popen):
        self.workdir, self.device, self.runner = Path(workdir), device, runner
        self.volume = max(5, min(60, int(volume)))
        self._proc: Any = None

    def wav(self, seconds: float) -> Path:
        seconds = max(ALARM_MIN_S, min(ALARM_MAX_S, float(seconds)))
        path = self.workdir / f"stage_alarm_{int(seconds * 10)}_{self.volume}.wav"
        if path.exists():
            return path
        self.workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
        rate = 22050
        n = int(rate * seconds)
        amp = 32767 * 0.6 * self.volume / 100.0
        frames = bytearray()
        for i in range(n):
            tone = 740.0 if (i // (rate // 2)) % 2 == 0 else 587.0      # alternates twice a second
            env = min(1.0, i / (0.03 * rate), (n - i) / (0.1 * rate))
            frames += struct.pack("<h", int(amp * env * math.sin(2 * math.pi * tone * i / rate)))
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(frames))
        return path

    def sound(self, seconds: float) -> None:
        cmd = ["aplay", "-q"] + (["-D", self.device] if self.device else []) + [str(self.wav(seconds))]
        self._proc = self.runner(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self) -> None:
        if self._proc is not None and hasattr(self._proc, "terminate"):
            try:
                self._proc.terminate()
            except OSError:
                pass
        self._proc = None


class ReolinkPresets:
    """Recall of the two presets the owner configured. Only ``ToPos``: never saves, clears or patrols."""
    physical = True

    def __init__(self, call: Callable[[str, Dict[str, Any]], Any], channel: int = 0,
                 standby: Optional[int] = None, stage: Optional[int] = None, allow_protected_standby: bool = False):
        for name, value in (("standby", standby), ("stage", stage)):
            if value is not None and not (1 <= int(value) <= 64):
                raise ActuatorError(f"{name} preset {value} is out of range")
        if stage is not None and int(stage) in PROTECTED_PRESETS:
            raise ActuatorError(f"preset {stage} is protected and cannot be the stage position")
        if standby is not None and int(standby) in PROTECTED_PRESETS and not allow_protected_standby:
            raise ActuatorError(f"preset {standby} is protected; name it as the standby only with the owner's "
                                "explicit calibration decision")
        self.call, self.channel = call, int(channel)
        self.standby_id = None if standby is None else int(standby)
        self.stage_id = None if stage is None else int(stage)

    def go(self, which: str) -> None:
        preset = self.standby_id if which == "standby" else self.stage_id if which == "stage" else None
        if preset is None:
            raise ActuatorError(f"no calibrated {which} preset is configured")
        self.call("PtzCtrl", {"channel": self.channel, "op": "ToPos", "id": preset, "speed": 32})
