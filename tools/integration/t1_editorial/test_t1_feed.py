from pathlib import Path
import json
import tempfile
import unittest

from tools.jetson import box2_editorial as F


class TestFeed(unittest.TestCase):
    def test_handoff_expiry_and_corruption(self):
        now = 1800000000
        date = F.datetime.fromtimestamp(now,F.NY).date().isoformat()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/(date+".json")
            self.assertEqual(F.lines(tmp,now),[F.SPONSOR,F.HOUSE])
            body = dict(v=1,date=date,rows=[dict(starts=now,expires=now+1,line="A"),
                                           dict(starts=now,expires=now+1,line="a")])
            data = dict(edition=body,owner_review=F.digest(body))
            path.write_text(json.dumps(data))
            path.chmod(0o600)
            self.assertEqual(F.lines(tmp,now),[F.SPONSOR,"A",F.HOUSE])
            self.assertEqual(F.lines(tmp,now+1),[F.SPONSOR,F.HOUSE])
            body["rows"][0]["line"]="changed"
            path.write_text(json.dumps(data))
            self.assertEqual(F.lines(tmp,now),[F.SPONSOR,F.HOUSE])
            path.write_text("{")
            self.assertEqual(F.lines(tmp,now),[F.SPONSOR,F.HOUSE])

    def test_compiles(self):
        path = Path(F.__file__).with_name("box2_stream.py")
        compile(path.read_text(), str(path), "exec")
