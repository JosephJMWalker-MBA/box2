import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tools.jetson import box2_destination as P


def worker():
    return SimpleNamespace(sample=P.H.Sample(0), prepared=None, prepare_for=None,
                           archives=None, cancel=threading.Event(), streams=set())


class Routing(unittest.TestCase):
    def test_dual_requires_explicit_consent_and_profiles(self):
        self.assertFalse(P.policy({}))
        self.assertFalse(hasattr(dict(delivery_settings={"mode": "dual"}), "delivery_settings"))
        profile = dict(approved=True, game_id="1", title="Comedy")
        dual = dict(mode="dual", enable_handoffs=True, enable_metadata=True, comedy=profile,
                    daytime=dict(profile, title="Day", game_id="2"))
        self.assertEqual(P.policy(dict(delivery=dual)), dual)
        for overrides in (dict(enable_handoffs=False), dict(enable_metadata=1), dict(daytime=profile),
                          dict(daytime=dict(profile, approved=False)), dict(gap_seconds=35),
                          dict(gap_seconds=True), dict(mode="yes")):
            with self.assertRaises(ValueError):
                P.policy(dict(delivery=dict(dual, **overrides)))

    def test_stream_key_not_in_argv_or_report(self):
        fake = "dummy_only_1690"
        with tempfile.TemporaryFile() as fd, mock.patch.object(P.os, "memfd_create", create=True,
                 return_value=os.dup(fd.fileno())), mock.patch.object(P.os, "MFD_CLOEXEC", 1, create=True), \
                mock.patch.dict(os.environ, FFREPORT="file=test"), mock.patch.object(P.subprocess, "Popen") as popen:
            P.spawn("ffmpeg", "rtmps://live.twitch.tv/app/"+fake)
            cmd = popen.call_args.args[0]
            self.assertNotIn(fake, str(cmd))
            self.assertIn("-/rtmp_playpath", cmd)
            self.assertEqual(fd.read(), fake.encode())
            self.assertNotIn("FFREPORT", popen.call_args.kwargs["env"])
            for host in ("a.twitch.tv.other.invalid", "a.twitch.tv@other.invalid", "localhost"):
                with self.assertRaises(ValueError):
                    P.spawn("ffmpeg", "rtmp://"+host+"/app/"+fake)
            self.assertEqual(popen.call_count, 1)

    def test_encoder_preserves_mixer_descriptor_and_releases_writer_on_error(self):
        r = P.Relay()
        self.addCleanup(r.close)
        dest = SimpleNamespace(relay=r, close=r.close)
        def fail(*a, **kw):
            self.assertEqual(kw["pass_fds"], (22, r.writer))
            raise OSError()
        with self.assertRaises(OSError):
            P.encoder(dest, fail, ["ffmpeg"], pass_fds=(22,))
        self.assertIsNone(r.writer)
        self.assertTrue(r.ended.is_set())

    def test_detached_drain_and_new_publisher_never_gets_previous_bytes(self):
        r = P.Relay()
        self.addCleanup(r.close)
        for n in (1, 2):
            os.write(r.writer, b"private")
            deadline = time.monotonic()+2
            while r.bytes_in < 11*n-4 and time.monotonic()<deadline:
                time.sleep(.005)
            self.assertEqual(r.bytes_in, 11*n-4)
            p = subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
            r.attach(p)
            os.write(r.writer, b"open")
            self.assertTrue(P.select.select([p.stdout], [], [], 2)[0])
            self.assertEqual(p.stdout.read(4), b"open")
            r.disconnect()
            p.stdout.close()
        self.assertFalse(r.connected())

    def test_process_writes_do_not_count_as_advancing_output(self):
        now = 1800000000
        w = worker()
        dest = P.Destination(".", {"mode":"observe"}, "", "", lambda:False, mock.Mock(),
                             worker=w, now=lambda:now)
        self.addCleanup(dest.close)
        w.sample = P.H.Sample(now,"offline")
        self.assertEqual(dest.update(101)["encoder"],"pending")
        self.assertEqual(dest.update(102)["encoder"],"advancing")
        now += 6
        result = dest.update(102)
        self.assertEqual((result["encoder"],result["platform"]),("stale","offline"))
        self.assertEqual(dest.update(1)["encoder"],"pending")

    def test_monitor_has_no_actuators(self):
        now, w = 1800000000, worker()
        dest = P.Destination(".", {"mode":"observe"}, "", "", lambda:False, mock.Mock(),
                             worker=w, now=lambda:now)
        self.addCleanup(dest.close)
        dest.start_child = mock.Mock(side_effect=AssertionError)
        self.assertIsNone(dest.relay)
        w.sample = P.H.Sample(now,"live","ok","67",now-4)
        self.assertEqual(dest.update()["status"], "live")
        now += 36
        self.assertEqual(dest.update()["status"], "unknown")
        w.sample = P.H.Sample(now,"offline")
        self.assertEqual(dest.update()["status"], "offline")
        dest.start_child.assert_not_called()
        self.assertIsNone(w.prepare_for)

    def test_private_book_before_spawn_and_revoke(self):
        with tempfile.TemporaryDirectory() as d:
            now, allowed, w = 1800000000, True, worker()
            dest = P.Destination(d, {"mode":"dual"}, "", "", lambda:allowed, mock.Mock(),
                                 worker=w, now=lambda:now)
            self.addCleanup(dest.close)
            def spawn():
                self.assertEqual(P.D.Book.load(Path(d)/"delivery-book.json").attempts, [now])
                return subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
            dest.start_child = spawn
            for _ in range(3):
                w.sample = P.H.Sample(now,"offline")
                dest.update()
                now += 15
            self.assertEqual(w.prepare_for, P.D.slot(now).start)
            w.prepared = w.prepare_for
            w.sample = P.H.Sample(now,"offline")
            self.assertEqual(dest.update()["publisher"], "running")
            allowed = False
            self.assertEqual(dest.update()["publisher"], "disconnected")
            self.assertIsNone(w.prepared)
