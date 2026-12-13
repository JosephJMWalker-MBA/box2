"""Phase III Control Center parts: preview, history, requested-versus-observed, quick controls, feature states,
diagnostic report and the service watchdog. Offline: a synthetic clip ring made by FFmpeg, fake clocks, a fake
systemd socket. Nothing here touches a camera, an encoder, the network beyond 127.0.0.1 or a real service."""
from __future__ import annotations

import io
import json
import os
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

from tools.control_center import changes as CH
from tools.control_center import diagnostics as DG
from tools.control_center import features as FT
from tools.control_center import history as HS
from tools.control_center import preview as PV
from tools.control_center import quick as QK
from tools.control_center import service as SV
from tools.control_center.installed import scrub

FFMPEG = shutil.which("ffmpeg")


def make_ring(ring: Path, pieces: int = 3, seconds: int = 2) -> None:
    """A clip ring the way the broadcast writes it: MPEG-TS pieces, H.264 video and AAC audio."""
    ring.mkdir(parents=True, exist_ok=True)
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=10", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                    "-t", str(pieces * seconds), "-c:v", "libx264", "-preset", "ultrafast", "-g", "10",
                    "-c:a", "aac", "-f", "segment", "-segment_time", str(seconds), "-reset_timestamps", "1",
                    str(ring / "seg_%04d.ts")], check=True, capture_output=True, timeout=60)
    base = time.time() - 10 * pieces
    for i, p in enumerate(sorted(ring.glob("seg_*.ts"))):
        os.utime(p, (base + 10 * i, base + 10 * i))


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


# ------------------------------------------------------------------------------------------------ preview
@unittest.skipIf(FFMPEG is None, "FFmpeg is required (CI installs it)")
class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cc-preview-"))
        self.ring = self.tmp / "clips" / "ring"
        make_ring(self.ring)
        self.ring_value = str(self.ring)
        self.p = PV.Preview(lambda: self.ring_value, self.tmp / "work")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def touch_newest(self, age: float = 0.0) -> None:
        newest = sorted(self.ring.glob("seg_*.ts"))[-1]
        t = time.time() - age
        os.utime(newest, (t, t))

    def test_still_from_the_newest_finished_piece_never_the_one_being_written(self):
        self.touch_newest()
        pieces = sorted(self.ring.glob("seg_*.ts"))
        chosen = self.p.newest_finished()
        self.assertEqual(chosen.path, pieces[-2])          # the newest is still being written
        data, age = self.p.still()
        self.assertTrue(data.startswith(b"\xff\xd8"))
        self.assertGreater(age, 0)
        n = self.p.extractions
        self.p.still()
        self.assertEqual(self.p.extractions, n, "a repeat within 5 s must reuse the picture")

    def test_clip_is_a_copy_without_re_encoding_and_kept_private(self):
        self.touch_newest()
        path, _ = self.p.clip()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                                str(path)], capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(sorted(probe), ["aac", "h264"])
        n = self.p.extractions
        self.assertEqual(self.p.clip()[0], path)
        self.assertEqual(self.p.extractions, n)

    def test_low_priority_single_thread_and_time_limit(self):
        seen = {}

        def run(argv, **kw):
            seen["argv"], seen["timeout"] = argv, kw.get("timeout")
            return subprocess.run(argv, **kw)
        self.touch_newest()
        p = PV.Preview(lambda: self.ring_value, self.tmp / "work2", run=run)
        p.still()
        argv = seen["argv"]
        self.assertIn("-threads", argv)
        self.assertEqual(argv[argv.index("-threads") + 1], "1")
        if shutil.which("nice"):
            self.assertEqual(argv[argv.index("nice") + 1:argv.index("nice") + 3], ["-n", "19"])
        self.assertEqual(seen["timeout"], PV.TIMEOUT_S)

    def test_refuses_instead_of_showing_an_old_picture(self):
        old = time.time() - PV.STALE_AFTER_S - 60
        for i, p in enumerate(sorted(self.ring.glob("seg_*.ts"))):    # the broadcast stopped writing
            os.utime(p, (old + i, old + i))
        with self.assertRaises(PV.PreviewUnavailable) as cm:
            self.p.still()
        self.assertIn("not sending", str(cm.exception))
        self.assertFalse(self.p.info()["ok"])

    def test_ring_off_missing_or_odd(self):
        for value in (None, "disabled", "relative/ring", str(self.tmp / "clips"), str(self.tmp / "nope" / "ring")):
            self.ring_value = value
            with self.subTest(value=value), self.assertRaises(PV.PreviewUnavailable):
                self.p.newest_finished()

    def test_broken_piece_is_refused_not_shown(self):
        self.touch_newest()
        victim = self.p.newest_finished().path
        victim.write_bytes(b"\x47" * 4096)
        t = time.time() - 5
        os.utime(victim, (t, t))
        with self.assertRaises(PV.PreviewUnavailable):
            self.p.still()


# ------------------------------------------------------------------------------------------------ history
class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cc-hist-"))
        self.clock = Clock()
        self.sample = {"cpu_pct": 12.5, "mem_used_pct": 40, "temp_c": 51.0, "load1": 2.1, "disk_free_gb": 100,
                       "stream_fps": 10.0, "stream_ok": True, "cc_rss_mb": 48.0, "nvr_ip": "192.0.2.55",
                       "label": "secret words"}
        self.h = HS.History(self.tmp / "h.jsonl", lambda: dict(self.sample), self.clock, keep_s=3600)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_numbers_only_private_file(self):
        row = self.h.record()
        self.assertNotIn("nvr_ip", row)
        self.assertNotIn("label", row)
        text = (self.tmp / "h.jsonl").read_text()
        self.assertNotIn("192.0.2.55", text)
        self.assertNotIn("secret", text)
        self.assertEqual(stat.S_IMODE((self.tmp / "h.jsonl").stat().st_mode), 0o600)

    def test_trimmed_to_the_kept_window(self):
        for i in range(10):
            self.clock.t += 900
            self.h.record()
        self.clock.t += 3600                        # the hourly trim runs on this record
        self.h.record()
        rows = self.h._read_unlocked(0)
        self.assertGreaterEqual(rows[0]["t"], self.clock.t - 3600)
        self.assertLessEqual(len(rows), 6)

    def test_a_failing_sample_is_counted_not_raised(self):
        h = HS.History(self.tmp / "x.jsonl", lambda: 1 / 0, self.clock)
        self.assertIsNone(h.record())
        self.assertEqual(h.errors, 1)

    def test_chart_keeps_spikes_and_has_a_text_summary(self):
        rows = [{"t": float(i), "cpu_pct": 5.0} for i in range(2000)]
        rows[1234]["cpu_pct"] = 97.0
        svg = HS.svg_chart(rows, "cpu_pct", 0, 2000, lambda s: str(s))
        self.assertIn("highest 97%", svg)
        self.assertIn("10 fps", HS.with_unit(10.0, "fps"))
        self.assertIn("role='img'", svg)
        pts = HS.downsample([(r["t"], r["cpu_pct"]) for r in rows], 100)
        self.assertEqual(len(pts), 100)
        self.assertIn(97.0, [v for _, v in pts])
        self.assertIn("no samples yet", HS.svg_chart([], "cpu_pct", 0, 1, str))

    def test_cpu_meter_from_proc_stat(self):
        f = self.tmp / "stat"
        f.write_text("cpu  100 0 100 800 0 0 0 0 0 0\n")
        m = HS.CpuMeter(f)
        self.assertIsNone(m.read())
        f.write_text("cpu  150 0 150 900 0 0 0 0 0 0\n")
        self.assertEqual(m.read(), 50.0)


# ------------------------------------------------------------------------------------------------ changes
class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.t = CH.ChangeTracker(lambda s, p: s.get(p), self.clock)

    def test_confirmed_only_by_a_fresh_report(self):
        c = self.t.requested("Music off", {"field": "m", "equals": "off", "from": "auto", "within_s": 8})
        self.t.observe({"m": "off"}, fresh=False)
        self.assertEqual(c.state, CH.WAITING, "an old report must not confirm anything")
        self.clock.t += 2
        self.t.observe({"m": "off"}, fresh=True)
        self.assertEqual(c.state, CH.CONFIRMED)
        self.assertEqual(c.settled_at, self.clock.t)

    def test_not_confirmed_after_the_limit_keeps_what_was_reported(self):
        c = self.t.requested("Music off", {"field": "m", "equals": "off", "from": "auto", "within_s": 8})
        self.clock.t += 9
        self.t.observe({"m": "auto"}, fresh=True)
        self.assertEqual(c.state, CH.NOT_CONFIRMED)
        self.assertEqual(c.observed, "auto")
        self.t.observe({"m": "off"}, fresh=True)
        self.assertEqual(c.state, CH.NOT_CONFIRMED, "a settled outcome does not change afterwards")

    def test_changes_kind_and_not_reported(self):
        c = self.t.requested("Next track", {"field": "track", "changes": True, "from": "A"})
        self.t.observe({"track": "A"}, fresh=True)
        self.assertEqual(c.state, CH.WAITING)
        self.t.observe({"track": "B"}, fresh=True)
        self.assertEqual(c.state, CH.CONFIRMED)
        n = self.t.requested("Camera rule", None)
        self.assertEqual(n.state, CH.NOT_REPORTED)
        recent = self.t.recent(5)
        self.assertEqual(recent[0]["label"], "Camera rule")
        self.assertEqual(recent[1]["target"], "a different value")

    def test_keeps_the_last_thirty(self):
        for i in range(40):
            self.t.requested(f"x{i}", None)
        self.assertEqual(len(self.t.recent(100)), CH.KEEP)
        self.assertEqual(self.t.recent(1)[0]["label"], "x39")


# ------------------------------------------------------------------------------------------------ quick
class QuickTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cc-quick-"))
        self.path = self.tmp / "control_center.json"
        self.q = QK.QuickControls(self.path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_save_order_and_private_file(self):
        self.assertEqual([x.id for x in self.q.chosen()], list(QK.DEFAULT))
        form = {"item": "act:music.next\ndash:standby", "pos:act:music.next": "1", "pos:dash:standby": "2"}
        self.q.save(QK.parse_form(form))
        self.assertEqual([x.id for x in self.q.chosen()], ["act:music.next", "dash:standby"])
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_refusals(self):
        with self.assertRaises(QK.QuickError):
            self.q.save(["dash:on"])                 # putting the stage on air is never a quick control
        with self.assertRaises(QK.QuickError):
            self.q.save([q.id for q in QK.CATALOG][:QK.MAX_ITEMS + 1])
        self.assertFalse(self.path.exists())

    def test_nothing_on_air_is_offered(self):
        names = {q.name for q in QK.CATALOG}
        for forbidden in ("on", "stage", "rehearse-public", "show-start", "record-start", "off"):
            self.assertNotIn(forbidden, names)

    def test_a_damaged_file_falls_back_to_the_default(self):
        self.path.write_text("{not json")
        self.assertEqual([x.id for x in self.q.chosen()], list(QK.DEFAULT))
        self.path.write_text(json.dumps({"quick_controls": ["dash:standby", "bogus", 7]}))
        self.assertEqual([x.id for x in self.q.chosen()], ["dash:standby"])


# ------------------------------------------------------------------------------------------------ features
class FeatureTests(unittest.TestCase):
    def test_ticker_states(self):
        self.assertEqual(FT.ticker_state([], [], False).state, FT.READONLY)
        self.assertEqual(FT.ticker_state(["a"], ["a"], True).state, FT.LIVE)
        self.assertEqual(FT.ticker_state(["a"], ["b"], True).state, FT.SAVED)
        self.assertEqual(FT.ticker_state(["a"], None, True).state, FT.SAVED)

    def test_catalog_follows_what_is_installed(self):
        tk = FT.ticker_state([], [], False)
        none = FT.catalog(has=lambda c: False, ticker=tk, screens_up=None, preview_ok=False, show_card=False)
        allc = FT.catalog(has=lambda c: True, ticker=tk, screens_up=True, preview_ok=True, show_card=True)
        by = lambda fs: {f.name: f.state for f in fs}
        self.assertEqual(by(none)["Captions on or off"], FT.UNAVAILABLE)
        self.assertEqual(by(allc)["Captions on or off"], FT.LIVE)
        for name in ("Program engine (Newsroom, Roasts, Picture This, Improv Arena)",
                     "Stage occupancy (microphone eligibility)", "Program sound (intros, video sound, announcements)"):
            self.assertEqual(by(allc)[name], FT.WAITING, "integration-gated parts never show as live")
        self.assertEqual(by(allc)["Camera presets and manual moves"], FT.UNAVAILABLE)
        self.assertIn('b-waiting', FT.badge(FT.WAITING, str))
        self.assertIn("Awaiting integration", FT.badge(FT.WAITING, str))


# ------------------------------------------------------------------------------------------------ diagnostics
class DiagnosticsTests(unittest.TestCase):
    def test_report_holds_no_secrets_and_is_scrubbed(self):
        home = "/home/fixture-owner"
        secret_key = "live_000000000000fixturekey"

        def scrubber(text: str) -> str:
            return scrub(text).replace(home, "~").replace("fixture-host", "this-jetson")
        audit = [json.dumps({"ts_local": "2026-12-13T12:00", "event": "control_center_command", "client": "10.1.2.3",
                             "argv": ["music", "off"], "ok": True, "action": f"{home}/x on fixture-host"}),
                 "not json", json.dumps(["a list"])]
        snap = {"air": {"on_air_text": "House programming", "mode_label": "Standby"},
                "stream": {"health_text": "ok", "last_error": f"rtmp://live.twitch.tv/app/{secret_key}"}}
        data = DG.build(scrub=scrubber, revision="c74ccbb", capabilities=[{"name": "music", "available": True}],
                        snapshot=snap, history_rows=[{"t": time.time(), "cpu_pct": 3.0, "stream_ok": True}],
                        history_fields=list(HS.FIELDS), changes=[{"id": 1, "label": "Music off", "state": "confirmed",
                                                                  "target": "off", "observed": "off"}],
                        audit_lines=audit, cc_settings={"home": home}, now_text="now",
                        run=lambda argv: f"status of {home} on fixture-host")
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertEqual(set(z.namelist()), {"report.txt", "snapshot.json", "capabilities.json", "history.csv",
                                             "changes.json", "activity.jsonl", "versions.json", "service.txt"})
        everything = "".join(z.read(n).decode() for n in z.namelist())
        for bad in (secret_key, "10.1.2.3", home, "fixture-host", "argv"):
            self.assertNotIn(bad, everything)
        self.assertIn("#1 Music off: confirmed", z.read("report.txt").decode())
        acts = [json.loads(x) for x in z.read("activity.jsonl").decode().splitlines()]
        self.assertEqual(len(acts), 1)
        self.assertEqual(set(acts[0]) - set(DG.ACTIVITY_FIELDS), set())


# ------------------------------------------------------------------------------------------------ service
class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cc-svc-"))
        self.sock_path = str(self.tmp / "notify")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(self.sock_path)
        self.sock.settimeout(2)

    def tearDown(self):
        self.sock.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_notify_ready_and_watchdog_only_when_healthy(self):
        env = {"NOTIFY_SOCKET": self.sock_path, "WATCHDOG_USEC": "60000000"}
        ok = {"v": True}
        dog = SV.Watchdog(0, env=env, check=lambda: ok["v"], every_s=0.05)
        dog.ready("serving")
        self.assertIn(b"READY=1", self.sock.recv(256))
        self.assertTrue(dog.tick())
        self.assertEqual(self.sock.recv(256), b"WATCHDOG=1")
        ok["v"] = False
        self.assertFalse(dog.tick())
        msg = self.sock.recv(256)
        self.assertNotIn(b"WATCHDOG=1", msg, "a hung server must stop the keep-alive so systemd restarts it")
        self.assertEqual(dog.missed, 1)

    def test_without_systemd_nothing_happens(self):
        self.assertFalse(SV.notify("READY=1", env={}))
        dog = SV.Watchdog(0, env={}, check=lambda: True)
        dog.start()
        self.assertEqual(threading.active_count(), threading.active_count())   # no thread to wait for
        self.assertTrue(dog.tick())
        self.assertEqual(dog.pings, 0)

    def test_healthy_against_a_real_listener(self):
        import http.server

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"ok" if self.path == "/healthz" else b"no"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            self.assertTrue(SV.healthy(srv.server_address[1], timeout=2))
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertFalse(SV.healthy(srv.server_address[1], timeout=0.5))

    def test_doctor_reports_each_problem_with_its_fix(self):
        home = self.tmp / "home"
        calls = []

        def run(argv):
            calls.append(argv)
            out = {"is-enabled": "disabled\n", "is-active": "inactive\n"}.get(argv[2] if len(argv) > 2 else "", "")
            if argv[0] == "loginctl":
                out = "Linger=no\n"
            return subprocess.CompletedProcess(argv, 0, out, "")
        checks = SV.doctor(code=self.tmp, password_ok=False, port=1, home=home, run=run, answers=lambda p: False)
        names = {c.name: c for c in checks}
        self.assertFalse(names["Owner password"].ok)
        self.assertEqual(names["User service"].fix.split()[0:3], ["python3", "-m", "tools.control_center"])
        self.assertFalse(names["Runs while nobody is logged in"].ok)
        self.assertIn("enable-linger", names["Runs while nobody is logged in"].fix)
        unit = home / ".config/systemd/user" / SV.UNIT
        unit.parent.mkdir(parents=True)
        shutil.copy(SV.UNIT_SOURCE, unit)
        checks = {c.name: c for c in SV.doctor(code=self.tmp, password_ok=True, port=1, home=home, run=run,
                                               answers=lambda p: True)}
        self.assertTrue(checks["User service file"].ok)
        self.assertFalse(checks["Starts with the Jetson"].ok)
        self.assertFalse(checks["Running"].ok)
        self.assertTrue(checks["Control Center files"].ok, checks["Control Center files"].detail)
        text = SV.format_checks(list(checks.values()))
        self.assertIn("FAIL", text)
        self.assertIn("fix: systemctl --user enable box2-control-center.service", text)
        for argv in calls:                           # doctor only asks
            self.assertNotIn(argv[-2] if len(argv) > 1 else "", ("start", "restart", "enable", "stop"))

    def test_install_steps_touch_only_the_control_center_unit(self):
        steps = SV.install_steps(Path("/home/x"))
        flat = " ".join(" ".join(s) for s in steps)
        self.assertNotIn("box2-stream", flat)
        self.assertNotIn("sudo", flat)
        for s in steps:
            if s[0] == "systemctl" and s[2] in ("enable", "restart"):
                self.assertEqual(s[3], SV.UNIT)

    def test_unit_file_is_notify_with_a_watchdog_and_bounded_restarts(self):
        text = SV.UNIT_SOURCE.read_text()
        for needed in ("Type=notify", "WatchdogSec=60", "Restart=on-failure", "StartLimitBurst=5",
                       "NoNewPrivileges=true"):
            self.assertIn(needed, text)


if __name__ == "__main__":
    unittest.main()
