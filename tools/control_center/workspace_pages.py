"""The Control Center's weekly production workspace pages (``/workspace``).

Thin pages over :mod:`tools.control_center.workspace`: every rule (stories, rights, labels, concealment, timing,
templates) lives there and in the weekly workflow it reuses. These pages only collect a form, call it, and
report what it said. Nothing here loads a package, arms a show or goes on air: a finished draft is sent to
*incoming*, where the existing "Media and packages" page checks and loads it.

Concealed segments (Picture This) show their count and numbers only. Their files are never listed, previewed
or rehearsed, and an upload into one carries the file's extension only, never its name.
"""
from __future__ import annotations

import os
import secrets
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from tools.programming import console as K
from tools.programming import package as P

from . import workspace as WS

if TYPE_CHECKING:                                   # pragma: no cover
    from .app import ControlCenter, Request, Response

esc = K.esc
GET_PATHS = ("/workspace", "/workspace/draft", "/workspace/rehearse", "/workspace/frame.jpg")
POST_PATHS = ("/workspace/create", "/workspace/delete", "/workspace/story", "/workspace/remove",
              "/workspace/timing", "/workspace/rights", "/workspace/break", "/workspace/template",
              "/workspace/send")
UPLOAD_PATH = "/workspace/upload"
UPLOAD_LIMITS = {"media": P.MAX_VIDEO, "story": P.MAX_STILL, "sound": P.MAX_AUDIO}
EXT_KIND = {**{e: "media" for e in WS.MEDIA_EXT}, **{e: "sound" for e in WS.SOUND_EXT}}
RIGHTS_TEXT = {"generated": "Generated (AI or made for this show)", "owned": "Owned by Box2 or the performer",
               "licensed": "Licensed (name the licence)", "public_domain": "Public domain"}
FORMAT_TEXT = {"newsroom": "Newsroom", "visual": "Pictures and video", "improv": "Improv topics"}


class Pages:
    def __init__(self, cc: "ControlCenter"):
        self.cc = cc
        self.ws = WS.Workspace(cc.s.root)

    # ------------------------------------------------------------------------------------------ helpers
    def _back(self, name: str = "", anchor: str = "") -> str:
        if not name or not WS.NAME.fullmatch(name):
            return "/workspace"
        return f"/workspace/draft?name={name}" + (f"#{anchor}" if anchor and WS.SEG_ID.fullmatch(anchor) else "")

    def _form(self, ws: K.WebSession, action: str, inner: str, cls: str = "card", confirm: str = "") -> str:
        return self.cc.form(ws, action, inner, cls, confirm)

    @staticmethod
    def _hidden(**fields: Any) -> str:
        return "".join(f"<input type='hidden' name='{esc(k)}' value='{esc(v)}'>" for k, v in fields.items())

    @staticmethod
    def _rights_select(fid: str) -> str:
        opts = "".join(f"<option value='{k}'>{esc(v)}</option>" for k, v in RIGHTS_TEXT.items())
        return (f"<label for='{fid}'>Rights</label><select id='{fid}' name='rights' required>{opts}</select>"
                f"<label for='{fid}-lic'>Licence (when licensed)</label>"
                f"<input id='{fid}-lic' name='license' maxlength='200'>")

    # ------------------------------------------------------------------------------------------ GET
    def get(self, req: "Request", ws: K.WebSession) -> "Response":
        path = req.path
        if path == "/workspace":
            return self.index(ws)
        if path == "/workspace/draft":
            return self.draft(ws, req.q("name"))
        if path == "/workspace/rehearse":
            return self.rehearse(ws, req.q("name"), req.q("segment"), req.q("n", "1"), req.q("at", "1"))
        return self.frame(req.q("name"), req.q("segment"), req.q("n", "1"), req.q("at", "1"))

    def index(self, ws: K.WebSession) -> "Response":
        rows = []
        for name in self.ws.names():
            try:
                s = self.ws.summary(name)
                ok, _ = self.ws.check(name)
                state = "<span class='ok'>ready to send</span>" if ok else "<span class='muted'>not ready</span>"
                rows.append(f"<tr><td><a href='{esc(self._back(name))}'>{esc(name)}</a></td><td>{esc(s['date'])}</td>"
                            f"<td>{len(s['segments'])}</td><td>{state}</td></tr>")
            except WS.WorkspaceError as exc:
                rows.append(f"<tr><td>{esc(name)}</td><td colspan='3' class='warn'>{esc(str(exc))}</td></tr>")
        table = ("<table><thead><tr><th scope='col'>Draft</th><th scope='col'>Show night</th>"
                 "<th scope='col'>Segments</th><th scope='col'>State</th></tr></thead><tbody>"
                 + "".join(rows) + "</tbody></table>") if rows else "<p>No drafts yet.</p>"
        templates = self.ws.templates()
        topts = "<option value=''>Friday format (Newsroom, Roasts, Picture This, Improv Arena)</option>" + "".join(
            f"<option value='{esc(t)}'>Template: {esc(t)}</option>" for t in templates)
        create = self._form(ws, "/workspace/create",
                            "<h2>New draft</h2>"
                            "<label for='ws-name'>Name</label><input id='ws-name' name='name' required "
                            "pattern='[a-z0-9][a-z0-9._\\-]{0,63}' placeholder='friday-2026-12-18'>"
                            "<label for='ws-date'>Show night</label><input id='ws-date' name='date' type='date' required>"
                            f"<label for='ws-template'>Start from</label><select id='ws-template' name='template'>"
                            f"{topts}</select><button type='submit' class='primary'>Create</button>")
        tlist = ("<ul>" + "".join(f"<li>{esc(t)}</li>" for t in templates) + "</ul>") if templates else \
            "<p class='muted'>None saved yet. Save one from any draft: it keeps the segments and timing only.</p>"
        body = ("<p class='lede'>Prepare a week's show here: stories, pictures, videos, sounds, breaks and timing. "
                "A draft is private to this Jetson and never goes on air from here. When it is ready, send it to "
                "<a href='/packages'>Media and packages</a>, which checks and loads it.</p>"
                "<p class='note'><strong>Saved only.</strong> Nothing on this page changes the broadcast.</p>"
                f"<h2>Drafts</h2>{table}{create}<h2>Show templates</h2>{tlist}")
        return self.cc.page("Production workspace", body, ws)

    def draft(self, ws: K.WebSession, name: str) -> "Response":
        try:
            s = self.ws.summary(name)
            ok, lines = self.ws.check(name)
        except WS.WorkspaceError as exc:
            self.cc.flash(ws, "error", str(exc))
            from .app import Response
            return Response.redirect("/workspace")
        segs = s["segments"]
        nav = "<nav aria-label='Segments' class='toc'><ul>" + "".join(
            f"<li><a href='#{esc(g['id'])}'>{esc(g['title'] or g['id'])}</a></li>" for g in segs) + "</ul></nav>"
        parts = [f"<p class='lede'>Show night {esc(s['date'])}. "
                 + ("Rights cleared by " + esc(s['cleared_by']) + "." if s["rights_cleared"] else
                    "<strong>Rights not cleared yet.</strong>") + "</p>",
                 "<p class='note'><strong>Saved only.</strong> Edits change this draft, never the broadcast.</p>",
                 nav]
        for g in segs:
            parts.append(self._segment(ws, name, g, [x["id"] for x in segs]))
        parts.append(self._rights_form(ws, name, s))
        parts.append(self._check_card(ws, name, ok, lines))
        parts.append(self._template_form(ws, name))
        parts.append(self._form(ws, "/workspace/delete", self._hidden(name=name)
                                + "<h2>Delete this draft</h2><p class='muted'>Removes the draft and its files from the "
                                  "workspace. A copy already sent to incoming is not touched.</p>"
                                  "<button type='submit' class='danger'>Delete draft</button>",
                                confirm=f"Delete the draft {name} and its files?"))
        return self.cc.page(f"Draft: {name}", "".join(parts), ws)

    def _segment(self, ws: K.WebSession, name: str, g: Dict[str, Any], ids: List[str]) -> str:
        sid = g["id"]
        mode = "blind" if g["mode"] == "blind" else "prepared"
        head = (f"<section id='{esc(sid)}' class='card'><h2>{esc(g['title'] or sid)}</h2>"
                f"<p class='muted'>{esc(FORMAT_TEXT.get(g['format'], g['format']))}, {mode}"
                + (", <strong>concealed</strong>" if g["concealed"] else "") + ". "
                + self._timing_text(g) + "</p>")
        body = ""
        if g["concealed"]:
            nums = ", ".join(g.get("numbers") or []) or "none yet"
            body += (f"<p>{g['count']} item(s): {esc(nums)}.</p><p class='warn'>Concealed until it is on stage. "
                     "This page shows numbers only and never previews or rehearses them. Uploads here should be "
                     "made by the curator, not the performer: whoever uploads sees the files on their own "
                     "computer.</p>")
        elif g["format"] == "newsroom":
            body += self._stories_table(ws, name, g)
        elif g["format"] == "visual":
            body += self._items_table(ws, name, g)
        else:
            body += (f"<p>{g['count']} topic(s) drawn from the topic library on the night. "
                     f"<a href='/workspace/rehearse?name={esc(name)}&amp;segment={esc(sid)}&amp;n=1'>Rehearse"
                     "</a> (shows a sample draw, not the night's).</p>")
        if g["format"] == "newsroom":
            body += self._story_form(ws, name, sid)
        if g["format"] == "visual":
            body += self._media_form(ws, name, sid, g["concealed"])
        body += self._sound_form(ws, name, sid, g)
        body += self._timing_form(ws, name, g)
        if not sid.startswith(tuple(f"{k}-" for k in WS.BREAKS)):
            body += self._break_form(ws, name, sid)
        return head + body + "</section>"

    @staticmethod
    def _timing_text(g: Dict[str, Any]) -> str:
        if g["format"] == "improv":
            return f"{g['count']} topics, advanced by the performer."
        if not g["auto"]:
            return "Advanced by the performer (no timer)."
        card = f" after a {g['card_s']:g} s numbered card" if g.get("card_s") else ""
        return f"Advances every {g['dwell_s']:g} s{card}."

    def _stories_table(self, ws: K.WebSession, name: str, g: Dict[str, Any]) -> str:
        if not g["rows"]:
            return "<p>No stories yet.</p>"
        rows = []
        for r in g["rows"]:
            kind = ("<span class='badge b-readonly'>Reported</span>" if r["kind"] == "reported"
                    else "<span class='badge b-saved'>Satire</span>")
            src = f"{esc(r['source'])}, {esc(r['published'])}" if r["kind"] == "reported" else "not a news report"
            rows.append(f"<tr><td>{esc(r['number'])}</td><td>{kind}</td><td>{esc(r['headline'])}</td><td>{src}</td>"
                        f"<td>{'picture' if r['has_image'] else '-'}</td><td>"
                        f"<a href='/workspace/rehearse?name={esc(name)}&amp;segment={esc(g['id'])}&amp;n="
                        f"{esc(int(r['number']))}'>Rehearse</a> "
                        + self._remove_button(ws, name, g["id"], r) + "</td></tr>")
        return ("<table><thead><tr><th scope='col'>#</th><th scope='col'>Kind</th><th scope='col'>Headline</th>"
                "<th scope='col'>Source</th><th scope='col'>Visual</th><th scope='col'></th></tr></thead><tbody>"
                + "".join(rows) + "</tbody></table>")

    def _items_table(self, ws: K.WebSession, name: str, g: Dict[str, Any]) -> str:
        if not g["rows"]:
            return "<p>No pictures or videos yet.</p>"
        rows = []
        for r in g["rows"]:
            dur = f" ({float(r['duration_s']):.1f} s)" if r.get("duration_s") else ""
            rows.append(f"<tr><td>{esc(r['number'])}</td><td>{esc(r['kind'])}{esc(dur)}</td><td>{esc(r['label'])}</td>"
                        f"<td>{esc(r['rights'])}</td><td><a href='/workspace/rehearse?name={esc(name)}&amp;segment="
                        f"{esc(g['id'])}&amp;n={esc(int(r['number']))}'>Rehearse</a> "
                        + self._remove_button(ws, name, g["id"], r) + "</td></tr>")
        return ("<table><thead><tr><th scope='col'>#</th><th scope='col'>Kind</th><th scope='col'>On-air label</th>"
                "<th scope='col'>Rights</th><th scope='col'></th></tr></thead><tbody>" + "".join(rows)
                + "</tbody></table>")

    def _remove_button(self, ws: K.WebSession, name: str, sid: str, row: Dict[str, Any]) -> str:
        if row.get("id_number") is None:
            return ""
        return self.cc.form(ws, "/workspace/remove", self._hidden(name=name, segment=sid, n=row["id_number"])
                            + "<button type='submit' class='link'>Remove</button>", "inline",
                            f"Remove item {row['number']} from {sid}?")

    def _story_form(self, ws: K.WebSession, name: str, sid: str) -> str:
        f = f"st-{sid}"
        return self.cc.form(
            ws, "/workspace/story",
            self._hidden(name=name, segment=sid, what="story")
            + "<details><summary>Add a story</summary>"
            f"<fieldset><legend>Kind</legend><label><input type='radio' name='kind' value='reported' checked> "
            "Reported: a real story from a named source</label><label><input type='radio' name='kind' "
            "value='satire'> Satire: invented, always labelled SATIRE on air</label></fieldset>"
            f"<label for='{f}-h'>Headline (a reported story keeps the source's own headline, word for word)</label>"
            f"<input id='{f}-h' name='headline' required maxlength='200'>"
            f"<label for='{f}-src'>Source (reported only)</label><input id='{f}-src' name='source' maxlength='80'>"
            f"<label for='{f}-url'>Link (https, reported only)</label><input id='{f}-url' name='url' type='url' "
            "maxlength='500' pattern='https://.*'>"
            f"<label for='{f}-pub'>Published (reported only)</label><input id='{f}-pub' name='published' type='date'>"
            f"<label for='{f}-vb'>Verified by (reported only)</label><input id='{f}-vb' name='verified_by' "
            "maxlength='60'>"
            f"<label for='{f}-sum'>Factual summary for the host (never on air)</label>"
            f"<textarea id='{f}-sum' name='summary' maxlength='600' rows='3'></textarea>"
            f"<label for='{f}-img'>Supporting picture (optional)</label><input id='{f}-img' type='file' "
            "accept='.jpg,.jpeg,.png,image/jpeg,image/png'>"
            + self._rights_select(f"{f}-r")
            + "<button type='submit' class='primary'>Add story</button></details>",
            "upload-form", "").replace("<form method='post'", f"<form data-upload='{UPLOAD_PATH}' method='post'", 1)

    def _media_form(self, ws: K.WebSession, name: str, sid: str, concealed: bool) -> str:
        f = f"md-{sid}"
        label_field = "" if concealed else (
            f"<label for='{f}-label'>On-air label (optional; breaks add theirs automatically)</label>"
            f"<input id='{f}-label' name='label' maxlength='60'>")
        sound = "" if concealed else (f"<label><input type='checkbox' name='sound' value='1'> Play a video's own "
                                      "sound (under the microphone)</label>")
        warn = ("<p class='warn'>Concealed: after upload only the numbers are shown.</p>" if concealed else "")
        return (f"<form data-upload='{UPLOAD_PATH}' data-concealed='{1 if concealed else 0}' class='upload-form'>"
                + self._hidden(name=name, segment=sid, what="media")
                + f"<details><summary>Add pictures or videos</summary>{warn}"
                f"<label for='{f}-file'>Files (.jpg, .png or .mp4; several at once is fine)</label>"
                f"<input id='{f}-file' type='file' multiple required accept='.jpg,.jpeg,.png,.mp4,image/jpeg,"
                "image/png,video/mp4'>"
                + label_field + sound + self._rights_select(f"{f}-r")
                + "<progress max='100' value='0' hidden></progress>"
                "<button type='submit' class='primary'>Upload</button></details></form>")

    def _sound_form(self, ws: K.WebSession, name: str, sid: str, g: Dict[str, Any]) -> str:
        f = f"sd-{sid}"
        have = ", ".join(g["sounds"]) or "none"
        laughs = f"; {g['laughter']} canned laughter" if g["laughter"] else ""
        roles = "".join(f"<option value='{r}'>{r.capitalize()}</option>" for r in P.SOUND_ROLES) + \
            "<option value='laughter'>Canned laughter (disclosed on air)</option>"
        return (f"<form data-upload='{UPLOAD_PATH}' class='upload-form'>" + self._hidden(name=name, segment=sid,
                                                                                         what="sound")
                + f"<details><summary>Sounds: {esc(have)}{esc(laughs)}</summary>"
                f"<p class='muted'>An introduction, transition or closing sting, or canned laughter. Each is played "
                "under the stage microphone, which always takes priority. Not connected to the broadcast yet.</p>"
                f"<label for='{f}-role'>Use</label><select id='{f}-role' name='role'>{roles}</select>"
                f"<label for='{f}-file'>File (.wav, .mp3 or .m4a)</label><input id='{f}-file' type='file' required "
                "accept='.wav,.mp3,.m4a,audio/*'>" + self._rights_select(f"{f}-r")
                + "<progress max='100' value='0' hidden></progress>"
                "<button type='submit'>Upload sound</button></details></form>")

    def _timing_form(self, ws: K.WebSession, name: str, g: Dict[str, Any]) -> str:
        f = f"tm-{g['id']}"
        inner = self._hidden(name=name, segment=g["id"]) + "<details><summary>Title and timing</summary>"
        inner += (f"<label for='{f}-title'>Title</label><input id='{f}-title' name='title' maxlength='60' "
                  f"value='{esc(g['title'])}'>")
        if g["format"] == "improv":
            inner += (f"<label for='{f}-n'>Topics</label><input id='{f}-n' name='topics' type='number' min='1' "
                      f"max='50' value='{esc(g['count'] or 10)}'>")
        else:
            inner += (f"<label><input type='checkbox' name='manual' value='1'{'' if g['auto'] else ' checked'}> "
                      "The performer advances (no timer)</label>"
                      f"<label for='{f}-d'>Seconds on each item (when timed)</label><input id='{f}-d' name='dwell' "
                      f"type='number' min='5' max='600' step='1' value='{esc(g['dwell_s'] or '')}'>")
            if g["mode"] == "blind":
                inner += (f"<label for='{f}-c'>Seconds on the numbered card before each reveal</label>"
                          f"<input id='{f}-c' name='card' type='number' min='0' max='30' step='0.5' "
                          f"value='{esc(g['card_s'] if g['card_s'] is not None else '')}'>")
        inner += "<button type='submit'>Save</button></details>"
        return self.cc.form(ws, "/workspace/timing", inner)

    def _break_form(self, ws: K.WebSession, name: str, sid: str) -> str:
        opts = "".join(f"<option value='{k}'>{esc(v[0])} (labelled {esc(v[1])})</option>"
                       for k, v in WS.BREAKS.items())
        return self.cc.form(ws, "/workspace/break", self._hidden(name=name, after=sid)
                            + f"<details><summary>Add a break after this segment</summary>"
                            f"<label for='br-{esc(sid)}'>Kind</label><select id='br-{esc(sid)}' name='kind'>{opts}"
                            "</select><p class='muted'>A break is a short timed segment of your own pictures or "
                            "videos. Every item carries its label on air, so nobody mistakes it for real "
                            "advertising.</p><button type='submit'>Add break</button></details>")

    def _rights_form(self, ws: K.WebSession, name: str, s: Dict[str, Any]) -> str:
        return self._form(ws, "/workspace/rights", self._hidden(name=name)
                          + "<h2>Rights</h2><p class='muted'>Confirm that Box2 may show and broadcast everything in "
                            "this draft. Adding anything later clears this again.</p>"
                            "<label for='rt-by'>Cleared by</label><input id='rt-by' name='by' required maxlength='60'"
                          + (f" value='{esc(s['cleared_by'])}'" if s["cleared_by"] else "") + ">"
                          "<label for='rt-st'>Statement</label><textarea id='rt-st' name='statement' required "
                          "maxlength='500' rows='2'>All media is generated for Box2, owned by Box2 or the performer, "
                          "or licensed for broadcast.</textarea><button type='submit'>Clear rights</button>")

    def _check_card(self, ws: K.WebSession, name: str, ok: bool, lines: List[str]) -> str:
        items = "".join(f"<li>{esc(x)}</li>" for x in lines[:40])
        send = self._form(ws, "/workspace/send", self._hidden(name=name)
                          + "<label for='sd-as'>Name in incoming</label>"
                          f"<input id='sd-as' name='as' value='{esc(name)}' pattern='[a-z0-9][a-z0-9._\\-]{{0,63}}'>"
                          "<button type='submit' class='primary'>Send to Media and packages</button>",
                          "inline") if ok else ""
        return (f"<section class='card'><h2>Check</h2><p class='{'ok' if ok else 'warn'}'>"
                + ("Ready. Send it to Media and packages, which checks it again and loads it." if ok else
                   "Not ready yet:") + f"</p><ul>{items}</ul>{send}</section>")

    def _template_form(self, ws: K.WebSession, name: str) -> str:
        return self._form(ws, "/workspace/template", self._hidden(name=name)
                          + "<h2>Save as a template</h2><p class='muted'>Keeps the segments, titles, modes and timing; "
                            "never the media, stories, sounds or rights.</p><label for='tp-n'>Template name</label>"
                            "<input id='tp-n' name='template' required pattern='[a-z0-9][a-z0-9._\\-]{0,63}' "
                            "placeholder='friday'><button type='submit'>Save template</button>")

    # ------------------------------------------------------------------------------------------ rehearsal
    @staticmethod
    def _int(v: str, lo: int, hi: int, default: int) -> int:
        try:
            return max(lo, min(hi, int(v)))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _float(v: str, lo: float, hi: float, default: float) -> float:
        try:
            x = float(v)
        except (TypeError, ValueError):
            return default
        return default if x != x else max(lo, min(hi, x))

    def rehearse(self, ws: K.WebSession, name: str, sid: str, n: str, at: str) -> "Response":
        from .app import Response
        try:
            s = self.ws.summary(name)
        except WS.WorkspaceError as exc:
            self.cc.flash(ws, "error", str(exc))
            return Response.redirect("/workspace")
        seg = next((g for g in s["segments"] if g["id"] == sid), None)
        if seg is None or seg["concealed"]:
            self.cc.flash(ws, "error", "A concealed segment is never rehearsed here." if seg else "No such segment.")
            return Response.redirect(self._back(name))
        count = max(1, seg["count"])
        num = self._int(n, 1, count, 1)
        t = self._float(at, 0.0, WS.MAX_VIDEO_S, 1.0)
        try:
            _, desc = self.ws.rehearsal_frame(name, sid, num, (160, 90), at_s=t)
            err = ""
        except WS.WorkspaceError as exc:
            desc, err = "", str(exc)
        q = f"name={esc(name)}&amp;segment={esc(sid)}"
        prev = f"<a href='/workspace/rehearse?{q}&amp;n={num - 1}'>Previous</a>" if num > 1 else ""
        nxt = f"<a href='/workspace/rehearse?{q}&amp;n={num + 1}'>Next</a>" if num < count else ""
        video = ""
        row = next((r for r in seg.get("rows", []) if r.get("number") and int(r["number"]) == num), {})
        if row.get("duration_s"):
            video = ("<form method='get' action='/workspace/rehearse' class='inline'>"
                     + self._hidden(name=name, segment=sid, n=num)
                     + f"<label for='rh-at'>Time in the video (s)</label><input id='rh-at' name='at' type='number' "
                     f"min='0' max='{float(row['duration_s']):g}' step='0.5' value='{t:g}'>"
                     "<button type='submit'>Show</button></form>")
        pic = (f"<figure><img class='rehearsal' alt='{esc(desc)}' width='960' height='540' "
               f"src='/workspace/frame.jpg?{q}&amp;n={num}&amp;at={t:g}'><figcaption>{esc(desc)}</figcaption>"
               "</figure>") if not err else f"<p class='warn'>{esc(err)}</p>"
        body = (f"<p><a href='{esc(self._back(name, sid))}'>Back to the draft</a></p>"
                "<p class='note'><strong>Private rehearsal.</strong> This is the panel exactly as the broadcast and "
                "the stage screen would draw it, made here for this page only. Nothing is sent anywhere.</p>"
                f"{pic}<p class='pager'>{prev} {num} of {count} {nxt}</p>{video}")
        return self.cc.page(f"Rehearse: {seg['title'] or sid}", body, ws)

    def frame(self, name: str, sid: str, n: str, at: str) -> "Response":
        from .app import Response
        import cv2
        try:
            frame, _ = self.ws.rehearsal_frame(name, sid, self._int(n, 1, P.MAX_ITEMS, 1),
                                               at_s=self._float(at, 0.0, WS.MAX_VIDEO_S, 1.0))
        except WS.WorkspaceError as exc:
            return Response.text(403 if "concealed" in str(exc) else 404, str(exc))
        if frame is None:
            return Response.text(404, "Nothing to draw for this item (an unreadable file hides the panel).")
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok:
            return Response.text(500, "The picture could not be encoded.")
        return Response(200, buf.tobytes(), "image/jpeg")

    # ------------------------------------------------------------------------------------------ POST
    def post(self, req: "Request", ws: K.WebSession, form: Dict[str, str]) -> "Response":
        path = req.path
        name = form.get("name", "")
        sid = form.get("segment", "")
        back = "/workspace" if path == "/workspace/create" else self._back(name, sid or form.get("after", ""))
        try:
            if path == "/workspace/create":
                try:
                    night = date.fromisoformat(form.get("date", ""))
                except ValueError:
                    raise WS.WorkspaceError("choose the show night") from None
                self.ws.create(name, night, form.get("template", ""))
                msg = f"Draft {name} created for {night.isoformat()}."
                back = self._back(name)
            elif path == "/workspace/delete":
                self.ws.delete(name)
                msg, back = f"Draft {name} deleted.", "/workspace"
            elif path == "/workspace/story":
                return self._story(req, ws, form, None, "")
            elif path == "/workspace/remove":
                self.ws.remove(name, sid, self._int(form.get("n", ""), 1, P.MAX_ITEMS, 0))
                msg = f"Removed the item from {sid}. Rights must be cleared again."
            elif path == "/workspace/timing":
                manual = form.get("manual") == "1"
                dwell = form.get("dwell", "").strip()
                card = form.get("card", "").strip()
                topics = form.get("topics", "").strip()
                self.ws.set_timing(name, sid, manual=manual, dwell=float(dwell) if dwell and not manual else None,
                                   card=float(card) if card else None, topics=int(topics) if topics else None,
                                   title=form.get("title", "").strip())
                msg = f"Saved the title and timing of {sid}."
            elif path == "/workspace/rights":
                self.ws.clear_rights(name, form.get("by", "").strip(), form.get("statement", "").strip())
                msg = "Rights cleared."
            elif path == "/workspace/break":
                new = self.ws.add_break(name, form.get("kind", ""), after=form.get("after", ""))
                msg, back = f"Added {new}. Upload its pictures or videos.", self._back(name, new)
            elif path == "/workspace/template":
                self.ws.save_template(name, form.get("template", ""))
                msg = f"Saved the template {form.get('template')}."
            elif path == "/workspace/send":
                dest = self.ws.send(name, form.get("as", "") or name)
                msg, back = (f"Sent to incoming as {dest.name}. Check and load it on Media and packages.",
                             "/packages")
            else:
                from .app import Response
                return Response.text(404, "Not found")
            ok = True
        except (WS.WorkspaceError, ValueError) as exc:
            ok, msg = False, f"Not saved: {exc}"
        self.cc.audit("control_center_workspace", action=path, draft=name[:64], segment=sid[:32], ok=ok,
                      client=req.client)
        return self.cc.reply(req, ws, ok, msg, back)

    def _story(self, req: "Request", ws: K.WebSession, form: Dict[str, str], image: Optional[Path],
               ext: str) -> "Response":
        name = form.get("name", "")
        rights = form.get("rights", "") if image is not None else ""
        try:
            if image is not None:
                if ext not in (".jpg", ".jpeg", ".png"):
                    raise WS.WorkspaceError("a story's picture is .jpg or .png")
                if rights not in WS.RIGHTS:
                    raise WS.WorkspaceError("choose the picture's rights")
                staged = Path(str(image) + ext)
                os.replace(image, staged)
                image = staged
            kind = form.get("kind", "")
            reported = kind == "reported"
            num = self.ws.add_story(name, headline=form.get("headline", "").strip(), kind=kind,
                                    source=form.get("source", "").strip() if reported else "",
                                    url=form.get("url", "").strip() if reported else "",
                                    published=form.get("published", "").strip() if reported else "",
                                    verified_by=form.get("verified_by", "").strip() if reported else "",
                                    verified_at=(datetime.fromtimestamp(self.cc.clock(), self.cc.tz).date().isoformat() if reported else ""),
                                    summary=form.get("summary", "").strip(), image=image, rights=rights,
                                    license_=form.get("license", "").strip())
            ok, msg = True, "Added the story." if num else "Added."
        except WS.WorkspaceError as exc:
            ok, msg = False, f"Not saved: {exc}"
        finally:
            if image is not None:
                image.unlink(missing_ok=True)
        self.cc.audit("control_center_workspace", action="/workspace/story", draft=name[:64], ok=ok,
                      picture=image is not None, client=req.client)
        return self.cc.reply(req, ws, ok, msg, self._back(name, form.get("segment", "")), extra={"refresh": ok})

    # ------------------------------------------------------------------------------------------ PUT
    def upload_limit(self, req: "Request") -> Tuple[Optional[int], str]:
        """(byte limit, refusal) for a workspace upload, from its query alone (before any body is read)."""
        what = req.q("what")
        ext = req.q("ext").lower()
        if what not in UPLOAD_LIMITS:
            return None, "Unknown upload."
        if what == "story" and ext not in (".jpg", ".jpeg", ".png"):
            return None, "A story's picture is .jpg or .png."
        if what != "story" and EXT_KIND.get(ext) != what:
            return None, ("A picture is .jpg or .png; a video is .mp4." if what == "media"
                          else "A sound is .wav, .mp3 or .m4a.")
        if not WS.NAME.fullmatch(req.q("name")):
            return None, "Unknown draft."
        return UPLOAD_LIMITS[what], ""

    def finish_upload(self, req: "Request", ws: K.WebSession, tmp: Path) -> "Response":
        from .app import Response
        form = {k: v[0] for k, v in req.query.items() if v}
        what, ext = form.get("what", ""), form.get("ext", "").lower()
        name, sid = form.get("name", ""), form.get("segment", "")
        if what == "story":
            return self._story(req, ws, form, tmp, ext)
        try:
            if what == "media":
                nums = self.ws.add_media(name, sid, tmp, ext, form.get("rights", ""), form.get("license", ""),
                                         form.get("label", "").strip(), form.get("sound") == "1")
                msg = f"Added item {', '.join(str(n) for n in nums)} to {sid}."
            else:
                self.ws.add_sound(name, sid, form.get("role", ""), tmp, ext, form.get("rights", ""),
                                  form.get("license", ""))
                msg = f"Added the {form.get('role')} sound to {sid}."
            ok = True
        except WS.WorkspaceError as exc:
            ok, msg = False, f"Not added: {exc}"
        self.cc.audit("control_center_workspace", action=f"upload-{what}", draft=name[:64], segment=sid[:32],
                      ok=ok, client=req.client)
        return Response.json({"ok": ok, "message": msg, "refresh": ok}, 200 if ok else 409)

    def staging(self) -> Path:
        d = self.ws.root / "workspace-uploads"
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        return d / f".up-{secrets.token_hex(6)}"
