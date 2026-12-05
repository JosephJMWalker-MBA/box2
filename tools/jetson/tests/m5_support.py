"""Shared fixtures for the M5 session tests (not a test module itself)."""
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
JETSON = REPO / "tools" / "jetson"
if str(JETSON) not in sys.path:
    sys.path.insert(0, str(JETSON))

import box2_authority  # noqa: E402
import box2_control  # noqa: E402
import box2_sessions  # noqa: E402

FFMPEG = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
FFPROBE = shutil.which("ffprobe") or "/usr/bin/ffprobe"
_ENCODERS = None


def has_encoder(name):
    global _ENCODERS
    if _ENCODERS is None:
        _ENCODERS = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return f" {name} " in _ENCODERS


def make_media(path, seconds=4.0, audio=True, fps=10, gop=10, freq=440, fmt=None):
    """A small synthetic camera-like file (test pattern + tone): H.264 when available, else MPEG-4."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    vcodec = "libx264" if has_encoder("libx264") else "mpeg4"
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc=size=160x120:rate={fps}:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={seconds}"]
    cmd += ["-c:v", vcodec, "-g", str(gop), "-keyint_min", str(gop), "-pix_fmt", "yuv420p"]
    if vcodec == "libx264":
        cmd += ["-preset", "ultrafast", "-sc_threshold", "0"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "64k"]
    if fmt:
        cmd += ["-f", fmt]
    cmd.append(str(path))
    subprocess.run(cmd, check=True, timeout=60)
    return path


def probe_streams(path):
    res = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, timeout=30)
    return sorted(x.strip() for x in res.stdout.split() if x.strip())


def deep_merge(base, extra):
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deep_merge(base[k], v)
        else:
            base[k] = v
    return base


class Home:
    """An isolated BOX2_HOME with its own sessions folder and clip folder."""

    def __init__(self, tmp, **cfg):
        self.root = Path(tmp)
        self.paths = box2_control.Paths.from_home(self.root / "home")
        self.paths.home.mkdir(parents=True, exist_ok=True)
        self.cfg = deep_merge({"sessions": {"dir": str(self.root / "sessions"), "segment_seconds": 2,
                                            "min_free_gb_to_start": 0, "stop_free_gb": 0.0,
                                            "asr_engine": "none"},
                               "clip_dir": str(self.root / "clips")}, cfg)
        self.paths.config.write_text(json.dumps(self.cfg))

    def control(self, wait_s=8.0, origin="cli"):
        return box2_control.Control(self.paths, origin=origin, wait_s=wait_s)

    def state(self):
        return box2_control.read_state(self.paths)

    def set_state(self, **kw):
        return box2_control.update_state(self.paths, **kw)

    def decision(self):
        return box2_control.current_decision(self.paths)[0]

    def store(self):
        return box2_control.open_store(self.paths)

    def audit_events(self):
        try:
            return [json.loads(x) for x in self.paths.audit.read_text().splitlines() if x.strip()]
        except OSError:
            return []


def wait_for(predicate, timeout=15.0, step=0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    return predicate()


class FakeProc:
    def __init__(self, rc=0):
        self.rc = rc

    def poll(self):
        return self.rc


class Launcher:
    """Stands in for the transcription subprocess launcher."""

    def __init__(self):
        self.calls = []

    def __call__(self, sid):
        self.calls.append(sid)
        return FakeProc(0)


def tmpdir(testcase):
    d = tempfile.mkdtemp(prefix="box2-m5-")
    testcase.addCleanup(shutil.rmtree, d, True)
    return d
