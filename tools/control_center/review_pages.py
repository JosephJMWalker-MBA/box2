"""The Control Center's material review pages (``/review``): after the show, on this Jetson only.

Thin pages over :mod:`tools.programming.review`. They read a material export (made on *Material exports*),
list the suggested moments with the rules that found them, record the owner's decisions in a separate review
file, and offer the Big Joke export of the approved moments as a download. Nothing here changes the export, the
captions or the ledger, publishes anything or sends anything anywhere.

A segment shown blind on stage (Picture This) is listed by number only: what it showed is never put on these
pages, and no picture or video is served from them.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from tools.programming import console as K
from tools.programming import review as R

if TYPE_CHECKING:                                   # pragma: no cover
    from .app import ControlCenter, Request, Response

esc = K.esc
GET_PATHS = ("/review", "/review/file", "/review/bigjoke")
POST_PATHS = ("/review/decide", "/review/add")
NIGHT_PREFIX = re.compile(r"(\d{4}-\d{2}-\d{2})-")
STATUS_TEXT = {"pending": "Not decided", "approved": "Approved", "set_aside": "Set aside"}
RULE_TEXT = {"highlight": "highlight marker", "score": "Roasts score", "pause_after": "pause after the line",
             "audience_reactions": "audience reactions", "owner_chose": "you chose it"}
FILTERS = ("all", "pending", "approved", "set_aside")


class Pages:
    def __init__(self, cc: "ControlCenter"):
        self.cc = cc

    # ------------------------------------------------------------------------------------------ helpers
    @property
    def exports(self) -> Path:
        return self.cc.s.root / "exports"

    @property
    def reviews(self) -> Path:
        return self.cc.s.root / "review"

    def _files(self) -> List[str]:
        try:
            return sorted((p.name for p in self.exports.glob("*.json")
                           if K.EXPORT_NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink()), reverse=True)
        except OSError:
            return []

    def _open(self, name: str):
        if name not in self._files():
            raise R.ReviewError("no such export file")
        export = R.load_export(self.exports / name)
        return export, R.Review(self.reviews, name)

    def _reactions(self, name: str, export: Dict[str, Any]) -> List[Dict[str, Any]]:
        m = NIGHT_PREFIX.match(name)
        entries = export.get("entries") or []
        if not m or not entries:
            return []
        return R.read_reactions(self.cc.s.root / "audience" / f"{m.group(1)}.jsonl",
                                min(e["start"] for e in entries), max(e["end"] for e in entries) + R.REACTION_WINDOW_S)

    def _t(self, epoch: float) -> str:
        return datetime.fromtimestamp(epoch, self.cc.tz).strftime("%H:%M:%S")

    def _when_text(self, iso: str) -> str:
        try:
            return datetime.fromisoformat(iso).astimezone(self.cc.tz).strftime("%a %b %d, %H:%M")
        except (TypeError, ValueError):
            return iso

    @staticmethod
    def _link(name: str, show: str = "all", anchor: str = "") -> str:
        q = urllib.parse.urlencode({"name": name, **({"show": show} if show != "all" else {})})
        return f"/review/file?{q}" + (f"#{anchor}" if anchor and R.CANDIDATE_ID.fullmatch(anchor) else "")

    # ------------------------------------------------------------------------------------------ GET
    def get(self, req: "Request", ws: K.WebSession) -> "Response":
        if req.path == "/review":
            return self.index(ws)
        if req.path == "/review/file":
            show = req.q("show", "all")
            return self.file(ws, req.q("name"), show if show in FILTERS else "all")
        return self.bigjoke(req, ws, req.q("name"))

    def index(self, ws: K.WebSession) -> "Response":
        rows = []
        for name in self._files():
            try:
                d = R.Review(self.reviews, name).load()["decisions"]
                n_ok = sum(1 for v in d.values() if v.get("status") == "approved")
                words = "words" if name.endswith("-words.json") else "times only"
                rows.append(f"<tr><td><a href='{esc(self._link(name))}'>{esc(name)}</a></td><td>{words}</td>"
                            f"<td>{len(d)}</td><td>{n_ok}</td></tr>")
            except R.ReviewError as exc:
                rows.append(f"<tr><td>{esc(name)}</td><td colspan='3' class='warn'>{esc(str(exc))}</td></tr>")
        table = ("<table><thead><tr><th scope='col'>Export</th><th scope='col'>Contains</th>"
                 "<th scope='col'>Decided</th><th scope='col'>Approved</th></tr></thead><tbody>" + "".join(rows)
                 + "</tbody></table>") if rows else \
            "<p>No material exports yet. Make one for a night on <a href='/exports'>Material exports</a>.</p>"
        body = ("<p class='lede'>Go through a night's material: Box 2 suggests moments by simple rules (your "
                "highlight markers, Roasts scores, pauses after a line, audience reactions) and shows why. You decide "
                "what to keep. Approved moments can be downloaded for Big Joke.</p>"
                "<p class='note'><strong>Saved on this Jetson only.</strong> Nothing here changes the broadcast, the "
                "captions or the export, publishes anything or deletes anything. Setting a moment aside only hides it "
                "from the approved list.</p>"
                "<p class='muted'>The performer's words appear only in exports made with an archival consent "
                "reference. Times record when material was performed on this broadcast; they do not establish "
                "authorship, a first performance or copyright.</p>" + table)
        return self.cc.page("Material review", body, ws)

    def file(self, ws: K.WebSession, name: str, show: str) -> "Response":
        try:
            export, rev = self._open(name)
            cands = rev.all_candidates(export, self._reactions(name, export))
        except R.ReviewError as exc:
            self.cc.flash(ws, "error", str(exc))
            from .app import Response
            return Response.redirect("/review")
        blind = R.blind_segments(export)
        words = bool(export.get("words_included"))
        counts = {k: sum(1 for c in cands if c["decision"]["status"] == k) for k in STATUS_TEXT}
        tabs = "".join(
            f"<li>{'<strong>' if f == show else ''}<a href='{esc(self._link(name, f))}'"
            f"{' aria-current=page' if f == show else ''}>"
            f"{esc('All' if f == 'all' else STATUS_TEXT[f])} ({len(cands) if f == 'all' else counts[f]})</a>"
            f"{'</strong>' if f == show else ''}</li>" for f in FILTERS)
        shown = [c for c in cands if show == "all" or c["decision"]["status"] == show]
        contains = ("the performer's words (automatic captions, unedited)" if words else
                    "times only (made without a consent reference, so no words)")
        parts = [f"<p class='lede'>{esc(name)}: {esc(contains)}. {len(cands)} moments.</p>",
                 "<p class='note'><strong>Saved only.</strong> Decisions go in a separate review file; the export and "
                 "the captions stay exactly as recorded.</p>",
                 f"<nav aria-label='Filter' class='toc'><ul>{tabs}</ul></nav>",
                 f"<p><a class='button' href='/review/bigjoke?name={esc(urllib.parse.quote(name))}'>Download the Big "
                 f"Joke export ({counts['approved']} approved)</a></p>"]
        for c in shown:
            parts.append(self._card(ws, name, show, c, blind, words))
        if not shown:
            parts.append("<p class='muted'>Nothing here.</p>")
        parts.append(self._add_form(ws, name))
        return self.cc.page("Material review", "".join(parts), ws)

    def _prompt(self, c: Dict[str, Any], blind: set) -> str:
        num = c.get("number")
        where = f"{esc(c.get('segment') or '-')} #{esc(num if num is not None else '-')}"
        if c.get("segment") in blind:
            return f"{where} <span class='muted'>(shown blind; listed by number only)</span>"
        p = c.get("prompt") or {}
        bits = []
        if p.get("text"):
            bits.append(f"“{esc(p['text'])}”")
        if p.get("label"):
            bits.append(f"<span class='badge b-saved'>{esc(p['label'])}</span>")
        src = p.get("source") or {}
        if src.get("source_name"):
            bits.append(f"<span class='muted'>{esc(src['source_name'])}, {esc(src.get('published', ''))}</span>")
        origin = {"reported": "reported news", "satire": "satire", "generated": "generated for Box 2",
                  "curated": "chosen by the curator", "library": "topic library", "card": "a Box 2 card"}.get(
            str(p.get("origin")), "not recorded")
        return f"{where}: {' '.join(bits) or '<span class=muted>no text</span>'} <span class='muted'>({esc(origin)})</span>"

    def _card(self, ws: K.WebSession, name: str, show: str, c: Dict[str, Any], blind: set, words: bool) -> str:
        cid = c["id"]
        d = c["decision"]
        reasons = "; ".join(
            RULE_TEXT.get(r["rule"], r["rule"])
            + (f" ({r['seconds']} s)" if "seconds" in r else "")
            + (f" ({r['count']} in {r['window_s']:.0f} s)" if "count" in r else "")
            + (f" by {r['by']}" if r.get("by") else "")
            + (f": {r['note']}" if r.get("note") else "") for r in c["reasons"])
        if words:
            lines = "".join(f"<li><span class='muted'>{esc(self._t(s['start_epoch']))}</span> {esc(s.get('text', ''))}"
                            "</li>" for s in c["spans"])
        else:
            lines = "".join(f"<li><span class='muted'>{esc(self._t(s['start_epoch']))}–"
                            f"{esc(self._t(s['end_epoch']))}</span> (times only)</li>" for s in c["spans"])
        radios = "".join(
            f"<label><input type='radio' name='status' value='{k}'{' checked' if d.get('status', 'pending') == k else ''}>"
            f" {esc(v)}</label>" for k, v in STATUS_TEXT.items())
        tags = ", ".join(d.get("tags") or [])
        decided = (f"<p class='muted'>{esc(STATUS_TEXT.get(d.get('status'), ''))} by {esc(d['by'])}, "
                   f"{esc(self._when_text(d.get('at', '')))}</p>" if d.get("by") else "")
        form = self.cc.form(
            ws, "/review/decide",
            f"<input type='hidden' name='name' value='{esc(name)}'><input type='hidden' name='id' value='{esc(cid)}'>"
            f"<input type='hidden' name='show' value='{esc(show)}'>"
            f"<fieldset><legend>Decision</legend>{radios}</fieldset>"
            f"<label for='n-{cid}'>Note (yours)</label><input id='n-{cid}' name='note' maxlength='{R.MAX_NOTE}' "
            f"value='{esc(d.get('note', ''))}'>"
            f"<label for='t-{cid}'>Tags, separated by commas</label><input id='t-{cid}' name='tags' maxlength='220' "
            f"value='{esc(tags)}'>"
            f"<label for='o-{cid}'>Your own transcription (kept beside the automatic words, never replacing them)"
            f"</label><textarea id='o-{cid}' name='transcription' rows='3' maxlength='{R.MAX_TRANSCRIPTION}'>"
            f"{esc(d.get('owner_transcription', ''))}</textarea>"
            "<button type='submit'>Save decision</button>", cls="")
        return (f"<section class='card' id='{esc(cid)}' aria-labelledby='h-{esc(cid)}'>"
                f"<h2 id='h-{esc(cid)}'>{esc(self._t(c['start']))} · {self._prompt(c, blind)}</h2>"
                f"<p><span class='badge b-readonly'>{esc(c['strength'])}</span> "
                f"<span class='muted'>Found by {esc(c['found_by'])}: {esc(reasons)}</span></p>"
                f"<ul class='plain'>{lines}</ul>{decided}{form}</section>")

    def _add_form(self, ws: K.WebSession, name: str) -> str:
        return self.cc.form(
            ws, "/review/add",
            "<h2>Add a moment yourself</h2><p class='muted'>Times on the night of the show (HH:MM or HH:MM:SS). "
            "The captions between them are added as one moment, exactly as recorded.</p>"
            f"<input type='hidden' name='name' value='{esc(name)}'>"
            "<label for='add-from'>From</label><input id='add-from' name='from' required pattern='\\d{1,2}:\\d{2}(:\\d{2})?'"
            " placeholder='21:14:05'>"
            "<label for='add-to'>To</label><input id='add-to' name='to' required pattern='\\d{1,2}:\\d{2}(:\\d{2})?'"
            " placeholder='21:14:40'><button type='submit'>Add moment</button>", cls="card")

    def bigjoke(self, req: "Request", ws: K.WebSession, name: str) -> "Response":
        from .app import Response
        try:
            export, rev = self._open(name)
            data = R.bigjoke_export(export, rev, self._reactions(name, export))
            problems = R.validate_bigjoke(data)
            if problems:
                raise R.ReviewError("the export would be invalid: " + "; ".join(problems[:3]))
        except R.ReviewError as exc:
            self.cc.audit("control_center_review", action="bigjoke", export=name[:120], ok=False, client=req.client)
            self.cc.flash(ws, "error", f"Not exported: {exc}")
            return Response.redirect("/review")
        self.cc.audit("control_center_review", action="bigjoke", export=name[:120], ok=True,
                      items=len(data["items"]), client=req.client)
        out = name[:-5] + "-bigjoke.json"
        return Response(200, (json.dumps(data, indent=1, ensure_ascii=False) + "\n").encode(), "application/json",
                        [("Content-Disposition", f"attachment; filename=\"{out}\"")])

    # ------------------------------------------------------------------------------------------ POST
    def _when(self, export: Dict[str, Any], text: str) -> float:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", text.strip())
        entries = export.get("entries") or []
        if not m or not entries:
            raise R.ReviewError("give times as HH:MM or HH:MM:SS")
        h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if h > 23 or mi > 59 or s > 59:
            raise R.ReviewError("give times as HH:MM or HH:MM:SS")
        first = datetime.fromtimestamp(min(e["start"] for e in entries), self.cc.tz)
        t = first.replace(hour=h, minute=mi, second=s, microsecond=0)
        if t < first - timedelta(hours=3):           # a show runs past midnight
            t += timedelta(days=1)
        return t.timestamp()

    def post(self, req: "Request", ws: K.WebSession, form: Dict[str, str]) -> "Response":
        name = form.get("name", "")
        show = form.get("show", "all") if form.get("show") in FILTERS else "all"
        back, anchor = "/review", ""
        try:
            export, rev = self._open(name)
            back = self._link(name, show)
            if req.path == "/review/decide":
                cid = form.get("id", "")
                known = {c["id"] for c in rev.all_candidates(export, self._reactions(name, export))}
                if cid not in known:
                    raise R.ReviewError("unknown moment")
                tags = [t for t in form.get("tags", "").split(",") if t.strip()]
                rec = rev.decide(cid, form.get("status", ""), by="owner (Control Center)", note=form.get("note", ""),
                                 tags=tags, transcription=form.get("transcription", ""))
                msg, anchor = f"Saved: {STATUS_TEXT[rec['status']]}.", cid
            else:
                c = rev.add_manual(export, self._when(export, form.get("from", "")), self._when(export, form.get("to", "")))
                msg, anchor = f"Added the moment at {self._t(c['start'])}.", c["id"]
            ok = True
        except (R.ReviewError, ValueError) as exc:
            ok, msg = False, f"Not saved: {exc}"
        self.cc.audit("control_center_review", action=req.path, export=name[:120], ok=ok, client=req.client)
        return self.cc.reply(req, ws, ok, msg, back + (f"#{anchor}" if anchor else ""))
