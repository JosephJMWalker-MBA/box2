"""M2 integration: the operating mode decides what the running service may acquire.

The real DirectorStream runs against counted fakes: a fake room camera (solid red frames), a fake
exterior camera (solid green), a fake microphone process and a fake encoder that records every
frame. Nothing here opens a real camera, microphone, NVR, Twitch, Spotify or network connection.
"""
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import numpy as np

REPO = Path(__file__).resolve().parents[3]
JETSON = REPO / "tools" / "jetson"
STREAM = JETSON / "box2_stream.py"
if str(JETSON) not in sys.path:
    sys.path.insert(0, str(JETSON))
import box2_authority  # noqa: E402

DOC_MAC = "02:00:5e:00:53:01"  # documentation-range address
ROOM_URL = "fake://room-camera"
EXTERIOR_URL = "fake://exterior-camera"
W, H = 640, 360
# Output continuity at 10 fps (one frame every 0.1 s). Locally no gap exceeded 0.3 s, including the
# instant of a revocation; 0.75 s leaves room for slower CI machines. (The service itself restarts
# the stream only after STALL_SECONDS = 20 s without frames.)
MAX_GAP_S = 0.75


def load_stream_module(home):
    """A fresh copy of box2_stream whose data files live in `home`."""
    os.environ["BOX2_HOME"] = str(home)
    try:
        name = f"box2_stream_m2_{int(time.monotonic() * 1e6)}"
        spec = importlib.util.spec_from_file_location(name, STREAM)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        os.environ.pop("BOX2_HOME", None)


class FakeCapture:
    def __init__(self, url, rig):
        self.url, self.rig, self.open = url, rig, True
        color = (0, 0, 255) if url == ROOM_URL else (0, 255, 0)
        self.frame = np.full((H, W, 3), color, dtype=np.uint8)

    def isOpened(self):
        return self.open

    def read(self):
        time.sleep(1 / 30.0)
        if not self.open:
            return False, None
        return True, self.frame.copy()

    def release(self):
        if self.open:
            self.open = False
            self.rig.releases.append((self.url, time.monotonic()))


class FakeStream:
    def __init__(self, on_read=None):
        self.on_read = on_read

    def read(self, n):
        time.sleep(0.05)
        return b"\x00" * n

    def readline(self):
        return b""  # no progress lines: the reader threads end at once

    def __iter__(self):
        return iter(())

    def close(self):
        pass


class FakeEncoderStdin:
    def __init__(self, rig):
        self.rig = rig
        self.closed = False

    def write(self, data):
        frame = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3)[::4]  # every 4th pixel is enough
        red = float(np.mean((frame[:, 2] > 200) & (frame[:, 1] < 60) & (frame[:, 0] < 60)))
        with self.rig.lock:
            self.rig.frames.append((time.monotonic(), red))
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakeProc:
    _pid = 900000

    def __init__(self, kind, rig):
        self.kind, self.rig = kind, rig
        FakeProc._pid += 1
        self.pid = FakeProc._pid
        self.returncode = None
        self.stdin = FakeEncoderStdin(rig) if kind == "encoder" else None
        self.stdout = FakeStream()
        self.stderr = FakeStream()

    def poll(self):
        if self.kind == "encoder" and self.stdin.closed:
            self.returncode = 0
        return self.returncode

    def terminate(self):
        if self.returncode is None:
            self.returncode = -15
            self.rig.terminated.append((self.kind, time.monotonic()))

    kill = terminate

    def wait(self, timeout=None):
        return self.returncode


class Rig:
    """Counted fakes for every source and sink."""

    def __init__(self):
        self.lock = threading.Lock()
        self.opened = []          # (url, t)
        self.releases = []
        self.mic_opens = []       # t
        self.terminated = []      # (kind, t)
        self.frames = []          # (t, red fraction)
        self.blocked = []
        self._drains = []

    def open_capture(self, url):
        with self.lock:
            self.opened.append((url, time.monotonic()))
        return FakeCapture(url, self)

    def popen(self, cmd, *args, **kwargs):
        if "rawvideo" in cmd and "pipe:0" in cmd:
            for fd in kwargs.get("pass_fds", ()):
                dup = os.dup(fd)
                t = threading.Thread(target=self._drain, args=(dup,), daemon=True)
                t.start()
            return FakeProc("encoder", self)
        if "-vn" in cmd:
            with self.lock:
                self.mic_opens.append(time.monotonic())
            return FakeProc("mic", self)
        self.blocked.append(cmd[:3])
        raise OSError("blocked in test")

    @staticmethod
    def _drain(fd):
        try:
            while os.read(fd, 65536):
                pass
        except OSError:
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def room_opens(self):
        return [t for u, t in self.opened if u == ROOM_URL]

    def exterior_opens(self):
        return [t for u, t in self.opened if u == EXTERIOR_URL]


def wait_for(pred, timeout=6.0, step=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def ny_hhmm(delta_hours):
    tz = box2_authority.ZoneInfo(box2_authority.DEFAULT_TZ)
    return (datetime.now(timezone.utc).astimezone(tz) + timedelta(hours=delta_hours)).strftime("%H:%M")


class AuthorityIntegrationBase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="box2-m2-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.bs = load_stream_module(self.home)
        self.rig = Rig()
        patches = [
            mock.patch.object(self.bs.PrimaryCameraReader, "_open_capture", staticmethod(self.rig.open_capture)),
            mock.patch.object(self.bs.subprocess, "Popen", side_effect=self.rig.popen),
            mock.patch.object(self.bs.os, "killpg"),
            mock.patch.object(self.bs.box2_radio, "MprisRadioController"),
            mock.patch.object(self.bs.box2_radio, "ensure_pipewire_dj_bus"),
            mock.patch.object(self.bs, "discover_authorized_usb_mic", return_value=None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.stream = None

    def cfg(self, **extra):
        media = self.home / "media"
        cfg = {
            "nvr_mac": DOC_MAC, "nvr_channel": 0, "output_width": W, "output_height": H, "output_fps": 10.0,
            "radio_control_enabled": False, "chessheat_enabled": False, "live_captions_enabled": False,
            "enable_clip_buffer": False, "music_dir": str(media / "m"), "ads_dir": str(media / "a"),
            "stage_beds_dir": str(media / "b"), "clip_dir": str(self.home / "clips"),
        }
        cfg.update(extra)
        return cfg

    def write_state(self, **state):
        cur = {}
        path = self.home / "state.json"
        if path.exists():
            cur = json.loads(path.read_text())
        cur.update(state)
        cur = {k: v for k, v in cur.items() if v is not None}
        path.write_text(json.dumps(cur))

    def start(self, cfg, exterior=True):
        self.stream = self.bs.DirectorStream(ROOM_URL, "fake://out.flv", [], cfg,
                                             cam2_url=EXTERIOR_URL if exterior else None, ip=None, token=None)
        self.addCleanup(self.stop)
        return self.stream

    def stop(self):
        if self.stream is not None:
            self.stream.stop()
            self.stream = None

    def audit(self):
        path = self.home / "audit.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def frames_after(self, t0):
        with self.rig.lock:
            return [red for t, red in self.rig.frames if t >= t0]

    def max_gap(self):
        with self.rig.lock:
            ts = [t for t, _ in self.rig.frames]
        return max((b - a for a, b in zip(ts, ts[1:])), default=0.0)


class PrivateModeTests(AuthorityIntegrationBase):
    def test_private_start_never_opens_room_camera_or_mic_and_keeps_broadcasting(self):
        self.write_state(desired="on", view="private")
        s = self.start(self.cfg())
        time.sleep(3.2)
        self.assertEqual(self.rig.room_opens(), [], "room camera opened in PRIVATE")
        self.assertEqual(self.rig.mic_opens, [], "room microphone opened in PRIVATE")
        self.assertEqual(s.cam_reader.open_count, 0)
        self.assertEqual(s.audio_mixer.mic_open_count, 0)
        frames = self.frames_after(0)
        self.assertGreaterEqual(len(frames), 20, "broadcast output must continue in PRIVATE")
        self.assertTrue(all(red < 0.01 for red in frames), "room pixels reached the output in PRIVATE")
        self.assertLess(self.max_gap(), MAX_GAP_S)
        # Owner decision 2026-12-05: the parking-lot camera stays on, also in private mode.
        self.assertGreaterEqual(len(self.rig.exterior_opens()), 1)
        self.assertEqual(s.stats["operating_mode"], "private")
        self.assertEqual(s.adapter.director.mode.value, "off")
        start = [e for e in self.audit() if e["event"] == "service_start"]
        self.assertEqual(start[0]["mode"], "private")
        self.assertFalse(start[0]["authorities"]["room_video"])
        self.assertIn("NOT acknowledged", s.stats["authority"]["nvr_independent_recording"])

    def test_exterior_camera_can_be_excluded_from_private(self):
        self.write_state(desired="on", view="private")
        self.start(self.cfg(exterior_camera={"enabled": True, "in_private": False}))
        time.sleep(3.0)
        self.assertEqual(self.rig.exterior_opens(), [])
        self.assertEqual(self.rig.room_opens(), [])

    def test_private_to_standby_and_back_opens_room_camera_only_while_authorized(self):
        self.write_state(desired="on", view="private")
        s = self.start(self.cfg())
        time.sleep(1.0)
        self.assertEqual(self.rig.room_opens(), [])
        self.write_state(view="privacy")  # standby: wall sign, room camera authorized, room audio not
        self.assertTrue(wait_for(lambda: len(self.rig.room_opens()) == 1, 3.0))
        time.sleep(1.0)
        self.assertEqual(self.rig.mic_opens, [], "standby must not open the room microphone by default")
        t_private = time.monotonic()
        self.write_state(view="private")
        self.assertTrue(wait_for(lambda: s.cam_reader.paused, 1.0))
        self.assertTrue(wait_for(lambda: any(u == ROOM_URL for u, _ in self.rig.releases), 1.5))
        time.sleep(1.0)
        self.assertEqual(len(self.rig.room_opens()), 1)
        late = self.frames_after(t_private + 0.7)
        self.assertTrue(late and all(red < 0.01 for red in late))
        self.assertLess(self.max_gap(), MAX_GAP_S)


class RevocationTests(AuthorityIntegrationBase):
    def test_revocation_mid_set_releases_camera_and_microphone(self):
        self.write_state(desired="on", view="stage")
        s = self.start(self.cfg())
        self.assertTrue(wait_for(lambda: self.rig.mic_opens and s.adapter.director.mode.value == "live", 6.0),
                        "public stage did not open the microphone and arm the director")
        self.assertEqual(len(self.rig.room_opens()), 1)
        self.assertTrue(wait_for(lambda: any(r > 0.5 for r in self.frames_after(0)), 3.0),
                        "stage frames should show the room in a public mode")

        t0 = time.monotonic()
        self.write_state(view="private")
        self.assertTrue(wait_for(lambda: s.cam_reader.paused, 1.0), "camera not released within 1 s")
        self.assertTrue(wait_for(lambda: any(k == "mic" and t >= t0 for k, t in self.rig.terminated), 1.0),
                        "microphone process not terminated within 1 s")
        latency = min(t for k, t in self.rig.terminated if k == "mic" and t >= t0) - t0
        self.assertLess(latency, 1.0)
        time.sleep(1.5)
        late = self.frames_after(t0 + 0.7)
        self.assertTrue(late and all(r < 0.01 for r in late), "room pixels after revocation")
        self.assertEqual(len(self.rig.room_opens()), 1)
        self.assertEqual(len(self.rig.mic_opens), 1)
        self.assertEqual(s.adapter.director.mode.value, "off")
        self.assertLess(self.max_gap(), MAX_GAP_S, "broadcast output must not stall during the transition")
        events = self.audit()
        names = [e["event"] for e in events]
        self.assertIn("director_armed", names)
        self.assertIn("director_disarmed", names)
        change = [e for e in events if e["event"] == "mode_change" and e["mode"] == "private"][-1]
        self.assertEqual(change["previous"], "public_stage")
        auth = [e for e in events if e["event"] == "authority_change"][-1]
        self.assertEqual(auth["changes"]["room_video"], {"from": True, "to": False})
        self.assertEqual(auth["changes"]["room_audio"], {"from": True, "to": False})


class ScheduleTests(AuthorityIntegrationBase):
    def test_nightly_window_arms_director_with_owner_standing_authorization(self):
        self.write_state(desired="on", view="auto")
        s = self.start(self.cfg(show_schedule={"start": ny_hhmm(-1), "end": ny_hhmm(+1)}), exterior=False)
        self.assertTrue(wait_for(lambda: s.adapter.director.mode.value == "live", 4.0))
        armed = [e for e in self.audit() if e["event"] == "director_armed"][-1]
        self.assertEqual(armed["reason"], "nightly_live_window")
        self.assertIn("owner_standing_authorization", armed["authorization"])
        self.assertTrue(armed["booking_id"].startswith("house-nightly-"))
        self.assertEqual(s.stats["operating_mode"], "public_stage")

    def test_outside_window_is_standby_with_director_off(self):
        self.write_state(desired="on", view="auto")
        s = self.start(self.cfg(show_schedule={"start": ny_hhmm(+2), "end": ny_hhmm(+3)}), exterior=False)
        time.sleep(1.5)
        self.assertEqual(s.current_mode.value, "standby")
        self.assertEqual(s.adapter.director.mode.value, "off")
        self.assertEqual(self.rig.mic_opens, [])

    def test_nightly_live_stage_can_be_disabled(self):
        self.write_state(desired="on", view="auto")
        s = self.start(self.cfg(show_schedule={"start": ny_hhmm(-1), "end": ny_hhmm(+1)},
                                nightly_live_stage={"enabled": False}), exterior=False)
        time.sleep(1.0)
        self.assertEqual(s.current_mode.value, "standby")
        self.assertEqual(s.adapter.director.mode.value, "off")


class OperatorSelectionTests(AuthorityIntegrationBase):
    def test_ambiguous_stage_waits_for_an_explicit_operator_choice(self):
        self.write_state(desired="on", view="private")
        s = self.start(self.cfg(), exterior=False)
        now = datetime.now(timezone.utc)
        self.assertIsNone(s._pending_subject_rule())
        self.write_state(subject_select={"rule": "left", "seq": 1, "epoch": time.time()})
        s._poll_authority(now, time.monotonic())
        self.assertEqual(s._pending_subject_rule(), "left")
        s._consume_subject_rule("left")
        s._poll_authority(now, time.monotonic())
        self.assertIsNone(s._pending_subject_rule(), "a selection applies once")
        self.write_state(subject_select={"rule": "right", "seq": 2, "epoch": time.time() - 600})
        s._poll_authority(now, time.monotonic())
        self.assertIsNone(s._pending_subject_rule(), "stale selections are ignored")
        source = inspect.getsource(self.bs.DirectorStream.run_worker)
        self.assertNotIn("primary = max(candidate_boxes", source, "largest-face auto-confirm must be gone")

    def test_legacy_auto_pick_is_opt_in_and_audited(self):
        self.write_state(desired="on", view="private")
        s = self.start(self.cfg(operator_confirmation_required=False), exterior=False)
        self.assertEqual(s._pending_subject_rule(), "largest")
        start = [e for e in self.audit() if e["event"] == "service_start"][0]
        self.assertIn("operator_confirmation_required", [w["key"] for w in start["privacy_weakening_settings"]])


class PolicyTests(unittest.TestCase):
    def test_passthrough_only_in_public_modes(self):
        home = Path(tempfile.mkdtemp(prefix="box2-m2p-"))
        self.addCleanup(shutil.rmtree, home, True)
        bs = load_stream_module(home)
        M = box2_authority.OperatingMode
        for mode, allowed in ((M.OFF, False), (M.PRIVATE, False), (M.STANDBY, False),
                              (M.PUBLIC_STAGE, True), (M.PUBLIC_REHEARSAL, True)):
            self.assertEqual(bs.passthrough_allowed(box2_authority.ModeDecision(mode, "t", "t")), allowed, mode)

    def test_ticker_json_no_longer_weakens_microphone_privacy(self):
        home = Path(tempfile.mkdtemp(prefix="box2-m2t-"))
        self.addCleanup(shutil.rmtree, home, True)
        bs = load_stream_module(home)
        ticker = home / "ticker.json"
        ticker.write_text(json.dumps({"audio_mixer": {"mute_mic_in_privacy": False, "gate_mic_offstage": False,
                                                      "offstage_mic_scale": 0.9}}))
        with mock.patch.object(bs.subprocess, "Popen", side_effect=OSError("blocked")):
            mixer = bs.BroadcastAudioMixer(cfg={"radio_control_enabled": False, "stage_mic_enabled": False,
                                                "music_dir": str(home / "m"), "ads_dir": str(home / "a"),
                                                "stage_beds_dir": str(home / "b")},
                                           ticker_path=str(ticker))
            try:
                mixer._poll_live_controls(force=True)
                self.assertTrue(mixer._mute_mic_in_privacy)
                self.assertTrue(mixer._gate_mic_offstage)
                self.assertEqual(mixer._offstage_mic_scale, 0.0)
            finally:
                mixer.stop()

    def test_legacy_schedule_helpers_are_dst_safe(self):
        home = Path(tempfile.mkdtemp(prefix="box2-m2d-"))
        self.addCleanup(shutil.rmtree, home, True)
        bs = load_stream_module(home)
        # Naive datetimes are New York wall-clock time.
        self.assertTrue(bs.is_within_show_hours(datetime(2026, 11, 1, 1, 30)))   # repeated hour (fall back)
        self.assertFalse(bs.is_within_show_hours(datetime(2026, 11, 1, 2, 30)))
        self.assertEqual(bs.seconds_until_showtime(datetime(2027, 3, 14, 20, 0)), 3600.0)
        # Aware instants: 2027-03-15 01:00 UTC is 21:00 EDT on 2027-03-14.
        self.assertTrue(bs.is_within_show_hours(datetime(2027, 3, 15, 1, 0, tzinfo=timezone.utc)))
        self.assertFalse(bs.is_within_show_hours(datetime(2027, 3, 15, 0, 59, tzinfo=timezone.utc)))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="box2-m2cli-"))
        self.addCleanup(shutil.rmtree, self.home, True)

    def cli(self, *args):
        env = dict(os.environ, BOX2_HOME=str(self.home))
        return subprocess.run([sys.executable, str(STREAM), *args], capture_output=True, text=True,
                              timeout=60, env=env)

    def test_operator_commands_are_audited_and_private_is_explained(self):
        out = self.cli("private")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("PRIVATE", out.stdout)
        self.assertIn("nvr-ack", out.stdout)
        mode = json.loads(self.cli("mode").stdout)
        self.assertEqual(mode["mode"], "private")
        self.assertFalse(mode["authorities"]["room_video"])
        self.assertFalse(mode["authorities"]["room_audio"])
        self.assertTrue(mode["authorities"]["broadcast_output"])
        self.assertIn("NOT acknowledged", mode["nvr_independent_recording"])
        self.assertEqual(self.cli("nvr-ack").returncode, 0)
        self.assertIn("owner acknowledged", json.loads(self.cli("mode").stdout)["nvr_independent_recording"])
        self.assertEqual(self.cli("select", "left").returncode, 0)
        self.assertNotEqual(self.cli("select", "tallest").returncode, 0)
        rehearse = self.cli("rehearse", "--public", "5")  # M5: a rehearsal must say public or private
        self.assertIn("PUBLIC REHEARSAL", rehearse.stdout)
        self.assertEqual(json.loads(self.cli("mode").stdout)["mode"], "public_rehearsal")
        self.assertIn("STANDBY", self.cli("standby").stdout)
        entries = [json.loads(x) for x in self.cli("audit", "50").stdout.splitlines()]
        commands = [e["command"] for e in entries if e["event"] == "operator_command"]
        self.assertEqual(commands, ["private", "nvr-ack", "select", "rehearse", "standby"])
        state = json.loads((self.home / "state.json").read_text())
        self.assertEqual(state["view"], "privacy")
        self.assertEqual(state["subject_select"]["rule"], "left")



def _pre_m2_view_policy(st, now_epoch):
    """`view_policy` verbatim from production commit 41a3122 (before M2), with the state passed in."""
    v = st.get('view', 'auto')
    until = st.get('view_until')
    if until is not None:
        cur_ts = float(now_epoch)
        try:
            if cur_ts >= float(until):
                return 'auto'
        except (TypeError, ValueError):
            return 'auto'
    if v in ('privacy', 'standby', 'brb'):
        return 'privacy'
    if v == 'rehearse':
        return 'rehearse'
    if v == 'stage':
        return 'stage'
    return 'auto'


def _pre_m2_desired_view(st, now_epoch, inside_nightly_window):
    """The rest of 41a3122 `desired_view`: anything not privacy/stage/rehearse follows the 9 PM-2 AM schedule."""
    pol = _pre_m2_view_policy(st, now_epoch)
    if pol == 'privacy':
        return 'privacy'
    if pol in ('stage', 'rehearse'):
        return 'stage'
    return 'stage' if inside_nightly_window else 'privacy'


class RollbackCompatibilityTests(unittest.TestCase):
    """A rollback to the pre-M2 service must never turn PRIVATE into the live stage."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="box2-m2rollback-"))
        self.addCleanup(shutil.rmtree, self.home, True)

    def cli(self, *args):
        env = dict(os.environ, BOX2_HOME=str(self.home))
        out = subprocess.run([sys.executable, str(STREAM), *args], capture_output=True, text=True,
                             timeout=60, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out

    def state(self):
        return json.loads((self.home / "state.json").read_text())

    def mode(self):
        return json.loads(self.cli("mode").stdout)["mode"]

    def test_private_state_reads_as_standby_in_pre_m2_code_inside_the_nightly_window(self):
        self.cli("on")
        self.cli("private")
        st = self.state()
        self.assertEqual(st["view"], "privacy")
        self.assertIs(st["private"], True)
        self.assertEqual(self.mode(), "private")
        now = time.time()
        self.assertEqual(_pre_m2_desired_view(st, now, inside_nightly_window=True), "privacy")
        # The plain {"view": "private"} form would have gone live on stage after a rollback.
        self.assertEqual(_pre_m2_desired_view({"view": "private"}, now, inside_nightly_window=True), "stage")

    def test_every_other_view_command_leaves_private(self):
        expected = {"auto": None, "standby": "standby", "stage": "public_stage",
                    "rehearse": "public_rehearsal", "showtime": "public_stage", "on": None}
        for command, mode in expected.items():
            with self.subTest(command=command):
                self.cli("on")
                self.cli("private")
                self.assertEqual(self.mode(), "private")
                self.cli(*((command, "--public", "5") if command == "rehearse" else (command,)))
                self.assertNotIn("private", self.state())
                now_mode = self.mode()
                self.assertNotEqual(now_mode, "private")
                if mode is not None:
                    self.assertEqual(now_mode, mode)

    def test_off_then_on_follows_the_schedule_as_before(self):
        self.cli("on")
        self.cli("private")
        self.cli("off")
        self.assertEqual(self.mode(), "off")
        self.assertNotIn("private", self.state())
        # `on` means "live with the nightly schedule", as it did before M2.
        self.cli("on")
        self.assertIn(self.mode(), ("standby", "public_stage"))

    def test_legacy_private_view_value_is_still_honoured(self):
        (self.home / "state.json").write_text(json.dumps({"desired": "on", "view": "private"}))
        self.assertEqual(self.mode(), "private")


if __name__ == "__main__":
    unittest.main()
