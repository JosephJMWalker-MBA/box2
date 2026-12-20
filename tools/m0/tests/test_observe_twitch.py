import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path

from tools.m0 import observe_twitch as O


class ReadOnly(unittest.TestCase):
    def test_deny_writes_and_other_endpoints(self):
        for host,method,path in (("api.twitch.tv","PATCH","/helix/channels"),
                                 ("example.com","GET","/helix/streams"),
                                 ("api.twitch.tv","GET","/helix/users")):
            with self.assertRaises(ValueError):
                O.read_only(host,method,path,{},None)
        with self.assertRaises(ValueError):
            list(O.observe(".",count=6))

    def test_no_credentials_no_network_or_changes(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(O.main(["--home",tmp]),2)
            self.assertEqual(list(Path(tmp).iterdir()),[])
            self.assertEqual(json.loads(out.getvalue())["reason"],"authorization_required")

    def test_advance_and_revocation_without_ids(self):
        now = 1800000000
        calls = []
        def sleep(seconds):
            nonlocal now
            now += seconds
        def call(host,method,path,headers,body):
            calls.append((method,path))
            status = 200
            if host == "id.twitch.tv":
                data = dict(user_id="21", client_id="app", login=O.H.LOGIN, expires_in=300)
            elif path.startswith("/helix/streams?"):
                if now >= 1800000030:
                    status = 401
                data = dict(pagination={}, data=[dict(user_id="21",user_login=O.H.LOGIN, type="live",
                            id="87654321",started_at=datetime.fromtimestamp(1799999999,timezone.utc).isoformat())])
            else:
                data = dict(data=[dict(user_id="21",type="archive",viewable="public",id="12345678",stream_id="87654321")])
            return status, {"date":formatdate(now,usegmt=True)}, json.dumps(data).encode()
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp)/"delivery-oauth.json"
            original = json.dumps(dict(broadcaster_id="21",access_token="dummy",client_id="app"))
            f.write_text(original)
            f.chmod(0o600)
            results = list(O.observe(tmp,5,clock=lambda:now,sleep=sleep,call=call))
            self.assertEqual(f.read_text(),original)
        self.assertEqual([r["platform"] for r in results],["live","live","unknown"])
        self.assertEqual([r["same_stream"] for r in results],[None,True,None])
        self.assertEqual(results[1]["archive"],"observed")
        self.assertTrue(all(r["playback"] == r["finalization"] == "unverified" for r in results))
        self.assertTrue(all(m=="GET" for m,_ in calls))
        for value in ("12345678","87654321","dummy"):
            self.assertNotIn(value,str(results))
