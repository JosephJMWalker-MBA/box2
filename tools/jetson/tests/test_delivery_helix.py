import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path

from tools.jetson import box2_helix as H


class Twitch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = 1800000000
        self.h = H.Helix(tmp.name, self.fetch, lambda: self.t)
        self.h.file.write_text(json.dumps(dict(client_id="app", access_token="dummy", broadcaster_id="42")))
        os.chmod(self.h.file, 0o600)
        self.calls = []
        self.profile = dict(approved=True, title="House", game_id="99")
        self.valid = dict(client_id="app", login=H.LOGIN, expires_in=3600,
                          user_id="42", scopes=["channel:manage:broadcast"])
        self.row = dict(user_login=H.LOGIN, user_id="42", type="live", id="7", title="House", game_id="99",
                        started_at=datetime.fromtimestamp(self.t - 30, timezone.utc).isoformat())
        self.response = {"data": [self.row], "pagination": {}}
        self.headers = {}
        self.code = 200

    def fetch(self, host, method, path, headers, body):
        self.calls.append((host, method, path))
        if self.code == -1:
            raise TimeoutError("private dummy")
        hdr = {"date": formatdate(self.t, usegmt=True), **self.headers}
        return (204 if method == "PATCH" else self.code, hdr,
                json.dumps(self.valid if path == "/oauth2/validate" else self.response).encode())

    def test_live_matched_and_cached(self):
        s = self.h.poll(self.profile)
        self.assertEqual((s.state, s.stream, s.metadata), ("live", "7", True))
        self.assertIs(self.h.poll(), s)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(s.fresh(self.t + 36))
        self.assertFalse(s.fresh(self.t - 1))

    def test_broadcaster_offline(self):
        self.response["data"] = []
        self.assertEqual(self.h.poll().state, "offline")
        self.assertEqual(self.calls[-1], ("api.twitch.tv", "GET", "/helix/streams?user_id=42"))

    def test_bad_identity_expiry_and_scope(self):
        for key, val in [("login", "someone"), ("user_id", "22"), ("client_id", "x"), ("expires_in", 0)]:
            self.t += 20
            old = self.valid[key]
            self.valid[key] = val
            self.assertEqual(self.h.poll().state, "unknown")
            self.valid[key] = old
        self.valid["scopes"] = []
        self.assertFalse(self.h.prepare(self.profile))

    def test_error_not_offline_or_leak(self):
        self.response["data"] = []
        for code in [401, 403, 500, 302, -1]:
            self.t += 40
            self.code = code
            s = self.h.poll()
            self.assertEqual(s.state, "unknown")
            self.assertNotIn("dummy", repr(s))

    def test_bad_data_dates_and_wrong_channel(self):
        for data in [None, {}, {"data":[]}, {"pagination": {}, "data":[], "error":"denied"},
                     {"data":{}, "pagination":{}}, {"data":[dict(self.row,user_login="wrong")], "pagination":{}}]:
            self.t += 40
            self.response = data
            self.assertEqual(self.h.poll().state, "unknown")
        self.response = dict(data=[], pagination={})
        self.headers = {"age":"42"}
        self.t += 40
        self.assertEqual(self.h.poll().state, "unknown")

    def test_429_and_reset(self):
        self.code = 429
        self.headers = {"ratelimit-reset": str(self.t + 120)}
        self.assertEqual(self.h.poll().reason, "rate_limited")
        self.t += 90
        self.assertEqual(self.h.poll().state, "unknown")
        self.assertEqual(len(self.calls), 1)
        self.code = 200
        self.t += 31
        self.assertEqual(self.h.poll().state, "live")

    def test_bad_file_and_removal(self):
        self.assertEqual(self.h.poll().state, "live")
        self.h.file.chmod(0o644)
        self.t += 20
        self.assertEqual(self.h.poll().state, "unknown")
        self.h.file.unlink()
        self.t += 20
        self.assertEqual(self.h.poll().state, "unknown")

    def test_no_metadata_write_in_observer(self):
        self.h.poll()
        self.assertFalse(self.h.prepare(dict(self.profile, approved=False)))
        self.assertEqual([method for _,method,_ in self.calls], ["GET","GET"])
        self.assertTrue(self.h.prepare(self.profile))
        self.assertEqual(self.calls[-1][1:], ("PATCH", "/helix/channels?broadcaster_id=42"))

    def test_archive_identity_and_ambiguity(self):
        a = dict(type="archive", user_id="42", id="70", stream_id="7", viewable="public")
        self.response = dict(data=[a, dict(a,stream_id="8",id="80"), dict(a,stream_id="9",type="highlight"),
                                   dict(a,stream_id="10",user_id="6"),dict(a,stream_id="11",viewable="private")])
        self.assertEqual(self.h.archives({"7","8","9","10","11"}), {"7":"70","8":"80"})
        self.response["data"].append(dict(a,id="71"))
        self.assertEqual(self.h.archives({"7"}), {})
