"""The production workspace: drafts, stories, media, breaks, templates, rehearsal, sending, concealment.

The logic is tested directly; the pages and uploads through a running Control Center over an installed copy of
production (the same fixture as the other Control Center tests). Synthetic pictures only.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import cv2

from tools.control_center import workspace as WS
from tools.programming import package as P
from tools.programming import testkit as TK

from .test_control_center import Base

NIGHT = date(2026, 12, 18)
SECRET = "HIDDEN-PICTURE-TEXT"


def _png(path: Path, text: str) -> bytes:
    TK.write_still(path, TK.card(text))
    return path.read_bytes()


class WorkspaceLogicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ws-"))
        self.w = WS.Workspace(self.tmp / "root")
        self.src = self.tmp / "src"
        self.src.mkdir()
        self.w.create("fri", NIGHT)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def staged(self, text: str, ext: str = ".png") -> Path:
        """An upload as the server stages it: a file with no name and no extension."""
        _png(self.src / f"x{ext}", text)
        dst = self.tmp / f"up-{len(list(self.tmp.iterdir()))}"
        dst.write_bytes((self.src / f"x{ext}").read_bytes())
        return dst

    def test_default_draft_is_the_friday_format(self):
        s = self.w.summary("fri")
        self.assertEqual([g["id"] for g in s["segments"]], ["newsroom", "roasts", "picture-this", "improv"])
        pt = next(g for g in s["segments"] if g["id"] == "picture-this")
        self.assertTrue(pt["concealed"])
        self.assertEqual(pt["mode"], "blind")
        self.assertFalse(s["rights_cleared"])
        self.assertEqual((self.tmp / "root/drafts/fri").stat().st_mode & 0o777, 0o700)

    def test_names_cannot_escape_the_workspace(self):
        for bad in ("../x", "a/b", "", "UPPER", ".hidden", "x" * 70):
            with self.assertRaises(WS.WorkspaceError):
                self.w.create(bad, NIGHT)
        with self.assertRaises(WS.WorkspaceError):
            self.w.folder("../drafts")
        with self.assertRaises(WS.WorkspaceError):
            self.w.create("fri", NIGHT)                # never overwrites a draft

    def test_reported_story_needs_its_source_and_satire_is_labelled(self):
        with self.assertRaises(WS.WorkspaceError):
            self.w.add_story("fri", headline="A real story", kind="reported")        # no source
        with self.assertRaises(WS.WorkspaceError):
            self.w.add_story("fri", headline="A real story", kind="reported", source="Example News",
                             url="http://example.org/a", published="2026-12-11", verified_by="host",
                             verified_at="2026-12-12")                                   # not https
        with self.assertRaises(WS.WorkspaceError):
            self.w.add_story("fri", headline="Made up", kind="opinion")
        self.w.add_story("fri", headline="A real story", kind="reported", source="Example News",
                         url="https://example.org/a", published="2026-12-11", verified_by="host",
                         verified_at="2026-12-12", summary="What happened, in two lines.")
        self.w.add_story("fri", headline="Local man reads terms of service", kind="satire")
        rows = next(g for g in self.w.summary("fri")["segments"] if g["id"] == "newsroom")["rows"]
        self.assertEqual([r["kind"] for r in rows], ["reported", "satire"])
        self.assertEqual(rows[0]["source"], "Example News")
        data = json.loads((self.tmp / "root/drafts/fri" / P.MANIFEST).read_text())
        sat = next(s for s in data["segments"] if s["id"] == "newsroom")["stories"][1]
        self.assertNotIn("source", {k for k, v in sat.items() if v})

    def test_concealed_segment_reports_numbers_only(self):
        for i in range(3):
            self.w.add_media("fri", "picture-this", self.staged(f"{SECRET} {i}"), ".png", "generated",
                             label="a label that would describe it")
        pt = next(g for g in self.w.summary("fri")["segments"] if g["id"] == "picture-this")
        self.assertEqual(pt["count"], 3)
        self.assertEqual(pt["numbers"], ["01", "02", "03"])
        self.assertEqual(pt["rows"], [])
        text = json.dumps(self.w.summary("fri"))
        self.assertNotIn("describe it", text)
        data = (self.tmp / "root/drafts/fri" / P.MANIFEST).read_text()
        self.assertNotIn("describe it", data)          # a concealed item keeps no label at all
        with self.assertRaisesRegex(WS.WorkspaceError, "concealed"):
            self.w.rehearsal_frame("fri", "picture-this", 1)

    def test_rows_show_positions_and_remove_by_id(self):
        for t in ("A", "B", "C"):
            self.w.add_media("fri", "roasts", self.staged(t), ".png", "generated")
        self.w.add_story("fri", headline="Satire line", kind="satire")
        news = next(g for g in self.w.summary("fri")["segments"] if g["id"] == "newsroom")["rows"]
        self.assertEqual((news[0]["number"], news[0]["id_number"]), ("01", 1))
        self.w.remove("fri", "roasts", 2)
        rows = next(g for g in self.w.summary("fri")["segments"] if g["id"] == "roasts")["rows"]
        self.assertEqual([(r["number"], r["id_number"]) for r in rows], [("01", 1), ("02", 3)])
        self.assertEqual(rows[0]["label"], "FICTIONAL - AI-GENERATED (automatic)")
        frame, desc = self.w.rehearsal_frame("fri", "roasts", 2)    # position 2 is the item with id 03
        self.assertIn("2 of 2", desc)
        with self.assertRaises(WS.WorkspaceError):
            self.w.remove("fri", "roasts", 2)                         # already gone: refused, nothing else removed

    def test_breaks_are_labelled_and_placed(self):
        sid = self.w.add_break("fri", "commercials", after="roasts")
        self.assertEqual(sid, "commercials-1")
        self.assertEqual(self.w.add_break("fri", "sponsor", after="improv"), "sponsor-1")
        TK.write_video(self.src / "ad.mp4", 2.0, real=True)
        up = self.tmp / "ad"
        up.write_bytes((self.src / "ad.mp4").read_bytes())
        self.w.add_media("fri", sid, up, ".mp4", "generated")
        data = json.loads((self.tmp / "root/drafts/fri" / P.MANIFEST).read_text())
        self.assertEqual(data["order"], ["newsroom", "roasts", "commercials-1", "picture-this", "improv", "sponsor-1"])
        item = next(s for s in data["segments"] if s["id"] == sid)["items"][0]
        self.assertEqual(item["label"], "FICTIONAL COMMERCIAL")
        self.assertAlmostEqual(item["duration_s"], 2.0, delta=0.2)
        with self.assertRaises(WS.WorkspaceError):
            self.w.add_break("fri", "infomercial")

    def test_bad_media_is_refused(self):
        bad = self.tmp / "bad"
        bad.write_bytes(b"not a picture at all")
        with self.assertRaises(WS.WorkspaceError):
            self.w.add_media("fri", "roasts", bad, ".png", "generated")
        with self.assertRaises(WS.WorkspaceError):
            self.w.add_media("fri", "roasts", self.staged("ok"), ".gif", "generated")
        with self.assertRaises(WS.WorkspaceError):
            self.w.add_media("fri", "roasts", self.staged("ok"), ".png", "found it online")
        with self.assertRaises(WS.WorkspaceError):
            self.w.add_media("fri", "newsroom", self.staged("ok"), ".png", "generated")
        fake = self.tmp / "fake"
        fake.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)        # an MP4 header, no video
        with self.assertRaises(WS.WorkspaceError):
            self.w.add_media("fri", "roasts", fake, ".mp4", "generated")

    def test_template_keeps_structure_never_content(self):
        self.w.add_media("fri", "roasts", self.staged("roast"), ".png", "generated")
        self.w.add_story("fri", headline="Satire line", kind="satire")
        self.w.set_timing("fri", "roasts", dwell=90, card=2)
        self.w.add_break("fri", "sponsor", after="roasts")
        self.w.clear_rights("fri", "owner", "All generated for Box2.")
        self.w.save_template("fri", "friday")
        raw = (self.tmp / "root/templates/friday.json").read_text()
        for leaked in ("Satire line", "owner", "All generated", "sha256", "media/"):
            self.assertNotIn(leaked, raw)
        self.w.create("next", date(2026, 12, 25), template="friday")
        s = self.w.summary("next")
        self.assertEqual([g["id"] for g in s["segments"]],
                         ["newsroom", "roasts", "sponsor-1", "picture-this", "improv"])
        roasts = next(g for g in s["segments"] if g["id"] == "roasts")
        self.assertEqual((roasts["dwell_s"], roasts["card_s"], roasts["count"]), (90, 2, 0))
        self.assertFalse(s["rights_cleared"])
        with self.assertRaises(WS.WorkspaceError):
            self.w.create("other", NIGHT, template="missing")

    def test_send_only_when_ready_and_never_overwrites(self):
        self.w.add_media("fri", "roasts", self.staged("roast"), ".png", "generated")
        self.w.add_media("fri", "picture-this", self.staged(SECRET), ".png", "generated")
        self.w.add_story("fri", headline="Satire line", kind="satire")
        with self.assertRaises(WS.WorkspaceError):
            self.w.send("fri")                          # rights not cleared
        self.w.clear_rights("fri", "owner", "All generated for Box2.")
        ok, lines = self.w.check("fri")
        self.assertTrue(ok, lines)
        dest = self.w.send("fri")
        self.assertEqual(dest, self.tmp / "root/incoming/fri")
        P.load(dest)                                     # the existing loader accepts it
        with self.assertRaises(WS.WorkspaceError):
            self.w.send("fri")
        self.assertEqual(self.w.send("fri", "fri-2").name, "fri-2")

    def test_rehearsal_uses_the_broadcast_renderer(self):
        self.w.add_media("fri", "roasts", self.staged("ROAST ONE"), ".png", "generated")
        self.w.add_story("fri", headline="Satire line", kind="satire")
        frame, desc = self.w.rehearsal_frame("fri", "roasts", 1)
        self.assertEqual(frame.shape, (540, 960, 3))
        self.assertIn("1 of 1", desc)
        frame, desc = self.w.rehearsal_frame("fri", "newsroom", 1)
        self.assertIn("headline", desc)
        frame, desc = self.w.rehearsal_frame("fri", "improv", 2)
        self.assertIn("topic", desc)
        sid = self.w.add_break("fri", "commercials")
        TK.write_video(self.src / "ad.mp4", 2.0, real=True)
        up = self.tmp / "ad"
        up.write_bytes((self.src / "ad.mp4").read_bytes())
        self.w.add_media("fri", sid, up, ".mp4", "generated")
        frame, desc = self.w.rehearsal_frame("fri", sid, 1, at_s=1.5)
        self.assertIsNotNone(frame)
        self.assertIn("at 1.5 s", desc)


class WorkspacePageTests(Base):
    """Over HTTP, against an installed copy of production."""
    rev = "c74ccbb"

    def put(self, query: str, data: bytes, csrf: bool = True, origin: bool = True):
        h = {"Content-Type": "application/octet-stream", "Accept": "application/json"}
        if csrf:
            h["X-CSRF-Token"] = self.c.csrf
        status, _, body = self.c.request("PUT", f"/workspace/upload?{query}", body=data, headers=h, origin=origin)
        return status, json.loads(body)

    def make(self, name: str, night: date = NIGHT) -> str:
        self.c.page("/workspace")
        status, hdr, _ = self.c.post("/workspace/create", name=name, date=night.isoformat(), template="")
        self.assertEqual(status, 303)
        self.assertIn(f"/workspace/draft?name={name}", hdr["location"])
        return self.c.page(f"/workspace/draft?name={name}").decode()

    def png(self, text: str) -> bytes:
        return _png(self.tmp / "p.png", text)

    def test_listed_in_navigation_and_saved_only(self):
        page = self.c.page("/workspace").decode()
        self.assertIn("Production workspace", page)
        self.assertIn("Nothing on this page changes the broadcast", page)
        connected = self.c.page("/connected").decode()
        self.assertIn("Production workspace", connected)
        saved = re.search(r"<h2><span class='badge b-saved'>Saved, not on air</span> \d+</h2><ul>(.*?)</ul>", connected)
        self.assertIsNotNone(saved)
        self.assertIn("<a href='/workspace'>Production workspace", saved.group(1))

    def test_full_draft_flow_to_incoming(self):
        # Verifying and clearing rights today must precede the performance.
        # Keep the real date guards intact even after the old fixture's show night.
        page = self.make("flow", max(NIGHT, date.today() + timedelta(days=7)))
        for seg in ("newsroom", "roasts", "picture-this", "improv"):
            self.assertIn(f"id='{seg}'", page)
        st, j = self.put("name=flow&segment=roasts&what=media&rights=generated&ext=.png", self.png("ROAST A"))
        self.assertEqual(st, 200, j)
        st, j = self.put("name=flow&segment=picture-this&what=media&rights=generated&ext=.png&label=tells+all",
                         self.png(SECRET))
        self.assertEqual(st, 200, j)
        self.assertNotIn("tells all", j["message"])
        self.c.page("/workspace/draft?name=flow")
        status, _, _ = self.c.post("/workspace/story", name="flow", segment="newsroom", kind="satire",
                                   headline="Local man reads terms of service", rights="generated")
        self.assertEqual(status, 303)
        st, j = self.put("name=flow&segment=newsroom&what=story&kind=reported&headline=Owl+captured&source=Example"
                         "&url=https%3A%2F%2Fexample.org%2Fowl&published=2026-12-10&verified_by=host&rights=generated"
                         "&ext=.jpg", _jpg(self.tmp / "s.jpg", "OWL"))
        self.assertEqual(st, 200, j)
        page = self.c.page("/workspace/draft?name=flow").decode()
        self.assertIn("Owl captured", page)
        self.assertIn("Example, 2026-12-10", page)
        self.assertIn("1 item(s): 01", page)
        self.assertNotIn("tells all", page)
        status, _, _ = self.c.post("/workspace/rights", name="flow", by="owner", statement="All generated for Box2.")
        self.assertEqual(status, 303)
        page = self.c.page("/workspace/draft?name=flow").decode()
        self.assertIn("Send to Media and packages", page)
        status, hdr, _ = self.c.post("/workspace/send", name="flow", **{"as": "flow"})
        self.assertEqual((status, hdr["location"]), (303, "/packages"))
        P.load(self.root / "incoming/flow")
        acts = [a for a in self.audit() if a.get("event") == "control_center_workspace"]
        self.assertTrue(any(a.get("action") == "/workspace/send" and a.get("ok") for a in acts))
        self.assertTrue(any(a.get("action") == "upload-media" for a in acts))

    def test_concealed_is_never_previewed(self):
        self.make("hide")
        st, _ = self.put("name=hide&segment=picture-this&what=media&rights=generated&ext=.png", self.png(SECRET))
        self.assertEqual(st, 200)
        status, _, body = self.c.request("GET", "/workspace/frame.jpg?name=hide&segment=picture-this&n=1")
        self.assertEqual(status, 403)
        self.assertNotIn(b"\xff\xd8", body[:2])
        status, hdr, _ = self.c.request("GET", "/workspace/rehearse?name=hide&segment=picture-this&n=1")
        self.assertEqual(status, 303)
        page = self.c.page("/workspace/draft?name=hide").decode()
        self.assertNotIn("/workspace/rehearse?name=hide&amp;segment=picture-this", page)
        self.assertNotIn("/workspace/frame.jpg", page)

    def test_rehearsal_frame_and_page(self):
        self.make("reh")
        self.put("name=reh&segment=roasts&what=media&rights=generated&ext=.png", self.png("R1"))
        self.put("name=reh&segment=roasts&what=media&rights=generated&ext=.png", self.png("R2"))
        page = self.c.page("/workspace/rehearse?name=reh&segment=roasts&n=2").decode()
        self.assertIn("2 of 2", page)
        self.assertIn("Previous", page)
        status, hdr, body = self.c.request("GET", "/workspace/frame.jpg?name=reh&segment=roasts&n=2")
        self.assertEqual((status, hdr["content-type"]), (200, "image/jpeg"))
        img = cv2.imdecode(__import__("numpy").frombuffer(body, "uint8"), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape[:2], (540, 960))
        self.assertEqual(hdr.get("cache-control"), "no-store")

    def test_upload_refusals(self):
        self.make("ref")
        good = "name=ref&segment=roasts&what=media&rights=generated&ext=.png"
        self.assertEqual(self.put(good, self.png("x"), csrf=False)[0], 403)
        self.assertEqual(self.put(good, self.png("x"), origin=False)[0], 403)
        for q, code in (("name=ref&segment=roasts&what=media&rights=generated&ext=.exe", 400),
                        ("name=..%2Fx&segment=roasts&what=media&rights=generated&ext=.png", 400),
                        ("name=ref&segment=roasts&what=script&rights=generated&ext=.png", 400),
                        ("name=ref&segment=roasts&what=sound&role=intro&rights=generated&ext=.png", 400),
                        ("name=ref&segment=roasts&what=media&rights=stolen&ext=.png", 409),
                        ("name=ref&segment=newsroom&what=media&rights=generated&ext=.png", 409),
                        ("name=nope&segment=roasts&what=media&rights=generated&ext=.png", 409)):
            st, j = self.put(q, self.png("x"))
            self.assertEqual(st, code, (q, j))
        st, j = self.put(good, b"\x89PNG\r\n\x1a\n" + b"junk" * 10)
        self.assertEqual(st, 409, j)
        staging = self.root / "workspace-uploads"
        self.assertEqual([p for p in staging.iterdir()], [])          # nothing left behind
        signed_out = type(self.c)(self.c.port)
        st, _, _ = signed_out.request("PUT", f"/workspace/upload?{good}", body=b"x",
                                      headers={"Accept": "application/json"})
        self.assertEqual(st, 401)

    def test_forms_refuse_without_csrf_and_report_errors(self):
        self.make("csrf")
        status, _, _ = self.c.request("POST", "/workspace/delete", form={"name": "csrf"})
        self.assertEqual(status, 403)
        self.assertTrue((self.root / "drafts/csrf").is_dir())
        status, _ = self.c.act("/workspace/story", name="csrf", segment="newsroom", kind="reported", headline="x")
        self.assertEqual(status, 409)
        status, j = self.c.act("/workspace/create", name="../up", date="2026-12-18")
        self.assertEqual(status, 409)
        self.assertFalse((self.root.parent / "up").exists())
        status, j = self.c.act("/workspace/delete", name="csrf")
        self.assertEqual(status, 200, j)
        self.assertFalse((self.root / "drafts/csrf").exists())

    def test_break_timing_and_template_pages(self):
        self.make("tpl")
        status, j = self.c.act("/workspace/break", name="tpl", kind="commercials", after="roasts")
        self.assertEqual(status, 200, j)
        status, j = self.c.act("/workspace/timing", name="tpl", segment="roasts", dwell="60", card="2", title="Roasts")
        self.assertEqual(status, 200, j)
        status, j = self.c.act("/workspace/timing", name="tpl", segment="improv", topics="12")
        self.assertEqual(status, 200, j)
        status, j = self.c.act("/workspace/template", name="tpl", template="house")
        self.assertEqual(status, 200, j)
        page = self.c.page("/workspace").decode()
        self.assertIn("Template: house", page)
        status, _, _ = self.c.post("/workspace/create", name="tpl2", date="2026-12-25", template="house")
        self.assertEqual(status, 303)
        page = self.c.page("/workspace/draft?name=tpl2").decode()
        self.assertIn("id='commercials-1'", page)
        self.assertIn("12 topics", page)
        self.assertIn("Advances every 60 s after a 2 s numbered card", page)


def _jpg(path: Path, text: str) -> bytes:
    cv2.imwrite(str(path), TK.card(text))
    return path.read_bytes()


if __name__ == "__main__":
    unittest.main()
