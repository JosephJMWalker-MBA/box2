"""The Control Center's audience page (``/audience``): the owner's switch and the host's moderation.

Thin pages over :mod:`tools.audience.participation`. Offline prototype: no chat, website or Facebook connection
exists, so nothing arrives here by itself; the simulator (``python3 -m tools.audience simulate``) can fill the
queues for a rehearsal. Nothing on this page changes the broadcast, the mode, the recording or the microphone.

The page's context is always "not public": the Control Center does not hand audience code the kernel's state,
so a laugh track is refused here (it needs the broadcast's on-screen label, which waits for the renderer
integration).
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List

from tools.audience import participation as A
from tools.programming import console as K

if TYPE_CHECKING:                                   # pragma: no cover
    from .app import ControlCenter, Request, Response

esc = K.esc
GET_PATHS = ("/audience",)
POST_PATHS = ("/audience/config", "/audience/moderate", "/audience/poll", "/audience/poll/close",
              "/audience/round", "/audience/round/show", "/audience/round/close")
FEATURE_TEXT = {"reactions": "Emoji reactions (counted, never padded)",
                "topics": "Topic suggestions (each waits for your approval)",
                "polls": "Audience votes (the result is advice; you apply it)",
                "extensions": "Time-extension requests (queued for the host; never automatic)",
                "heckle": "King of the Heckle (performer opt-in, every heckle approved first)"}


class Pages:
    def __init__(self, cc: "ControlCenter"):
        self.cc = cc

    def _p(self) -> A.Participation:
        return A.Participation(self.cc.s.root, self.cc.tz, lambda: {"public": False})

    def _when(self, t: float) -> str:
        return datetime.fromtimestamp(t, self.cc.tz).strftime("%H:%M:%S")

    def _tonight(self, p: A.Participation) -> Dict[str, int]:
        try:
            lines = p.reactions_path(datetime.now().timestamp()).read_text().splitlines()
        except OSError:
            return {}
        c: Counter = Counter()
        for ln in lines:
            try:
                c[str(json.loads(ln)["kind"])] += 1
            except (ValueError, KeyError, TypeError):
                continue
        return dict(c)

    # ------------------------------------------------------------------------------------------ GET
    def get(self, req: "Request", ws: K.WebSession) -> "Response":
        try:
            p = self._p()
        except A.AudienceError as exc:
            return self.cc.page("Audience", f"<p class='warn'>{esc(str(exc))}</p>", ws)
        st = p.state
        f = self.cc.form
        checks = "".join(
            f"<label class='check'><input type='checkbox' name='f_{k}' value='1'{' checked' if k in st['features'] else ''}>"
            f" {esc(v)}</label>" for k, v in FEATURE_TEXT.items())
        config = f(ws, "/audience/config",
                   "<h2>Participation tonight</h2><fieldset><legend>Switched on</legend>"
                   f"<label class='check'><input type='checkbox' name='enabled' value='1'"
                   f"{' checked' if st['enabled'] else ''}> Listen to the audience (only while the broadcast is "
                   f"public)</label></fieldset><fieldset><legend>Features</legend>{checks}</fieldset>"
                   "<button type='submit'>Save</button>", cls="card")
        parts = ["<p class='lede'>Let the audience react, suggest topics, vote, ask for more time and play King of the "
                 "Heckle. Audience input is input only: it never changes the mode, the recording, the microphone or "
                 "the camera, and nothing anyone types reaches the stage or the broadcast until you approve it.</p>",
                 "<p class='note'><strong>Waiting for an integration.</strong> No chat or website is connected, so "
                 "nothing arrives here yet; the offline simulator can fill the queues for a rehearsal. Decisions are "
                 "saved on this Jetson only.</p>", config,
                 self._queue(ws, p, "topics", "Topic suggestions"),
                 self._poll(ws, p), self._heckle(ws, p)]
        tonight = self._tonight(p)
        counts = ", ".join(f"{esc(k)} {v}" for k, v in sorted(tonight.items())) or "none"
        parts.append(f"<section class='card'><h2>Tonight's reactions</h2><p>{counts}</p><p class='muted'>Real "
                     "reactions only. Box 2's own laugh track is never counted, and it plays only with the "
                     f"<strong>{esc(A.LAUGH_LABEL)}</strong> label on screen (waits for the renderer integration)."
                     "</p></section>")
        return self.cc.page("Audience", "".join(parts), ws)

    def _queue(self, ws: K.WebSession, p: A.Participation, queue: str, title: str) -> str:
        rows = []
        for x in p.state[queue]:
            if x["status"] != "pending":
                continue
            btns = "".join(self.cc.form(ws, "/audience/moderate",
                                        f"<input type='hidden' name='queue' value='{queue}'>"
                                        f"<input type='hidden' name='id' value='{esc(x['id'])}'>"
                                        f"<input type='hidden' name='approve' value='{v}'>"
                                        f"<button type='submit'{' class=primary' if v == '1' else ''}>{label}</button>")
                           for v, label in (("1", "Approve"), ("0", "Reject")))
            rows.append(f"<tr><td>{esc(self._when(x['t']))}</td><td>{esc(x['text'])}</td>"
                        f"<td class='buttons'>{btns}</td></tr>")
        approved = [x for x in p.state[queue] if x["status"] == "approved"]
        table = ("<table><thead><tr><th scope='col'>At</th><th scope='col'>Suggestion</th><th scope='col'>Decide"
                 "</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>") if rows else \
            "<p class='muted'>Nothing waiting.</p>"
        ok = ("<p>Approved: " + ", ".join(esc(x["text"]) for x in approved) + "</p>") if approved and \
            queue == "topics" else ""
        return f"<section class='card'><h2>{esc(title)}</h2>{table}{ok}</section>"

    def _poll(self, ws: K.WebSession, p: A.Participation) -> str:
        poll = p.state["poll"]
        if poll and not poll.get("closed"):
            rows = "".join(f"<li>{i + 1}. {esc(o)}: {c}</li>" for i, (o, c) in enumerate(zip(poll["options"],
                                                                                           poll["counts"])))
            return (f"<section class='card'><h2>Vote open: {esc(poll['question'])}</h2><ul>{rows}</ul>"
                    + self.cc.form(ws, "/audience/poll/close", "<button type='submit'>Close the vote</button>")
                    + "</section>")
        last = ""
        if poll and poll.get("result"):
            r = poll["result"]
            last = (f"<p class='muted'>Last vote: {esc(poll['question'])}: "
                    f"{esc(', '.join(r['leaders']) or 'no votes')} ({r['votes']} votes). {esc(r['note'])}.</p>")
        opts = "".join(f"<label for='po{i}'>Option {i}</label><input id='po{i}' name='o{i}' maxlength='40'"
                       f"{' required' if i <= 2 else ''}>" for i in range(1, 5))
        return self.cc.form(ws, "/audience/poll",
                            f"<h2>Audience vote</h2>{last}<label for='pq'>Question</label>"
                            "<input id='pq' name='question' maxlength='80' required>" + opts
                            + f"<label for='ps'>Seconds</label><input id='ps' name='seconds' type='number' "
                              f"min='{A.POLL_MIN_S}' max='{A.POLL_MAX_S}' value='60' required>"
                              "<p class='muted'>Viewers vote with !1 to !4. The result is advice: nothing changes until "
                              "you act on it.</p><button type='submit'>Open the vote</button>", cls="card")

    def _heckle(self, ws: K.WebSession, p: A.Participation) -> str:
        rnd = p.state["round"]
        board = p.leaderboard()
        table = ("<table><thead><tr><th scope='col'>Performer</th><th scope='col'>Crowns</th>"
                 "<th scope='col'>Comebacks</th></tr></thead><tbody>"
                 + "".join(f"<tr><td>{esc(r['performer'])}</td><td>{r['crowns']}</td><td>{r['comebacks']}</td></tr>"
                           for r in board) + "</tbody></table>") if board else ""
        if not rnd:
            return self.cc.form(
                ws, "/audience/round",
                "<h2>King of the Heckle</h2><p class='muted'>A round needs the performer's own opt-in. Viewers send "
                "!heckle; you approve each one before the performer sees it; viewers crown the comeback with 👑.</p>"
                "<label for='rp'>Performer (as shown on the ticker)</label><input id='rp' name='performer' "
                "maxlength='40' required><label for='rc'>Performer's opt-in reference</label>"
                "<input id='rc' name='consent' maxlength='80' required><button type='submit'>Open a round</button>"
                + table, cls="card")
        pending = self._queue(ws, p, "heckles", "Heckles waiting")
        ready = [x for x in p.state["heckles"] if x["status"] == "approved" and not x.get("shown_at")]
        shows = "".join(self.cc.form(ws, "/audience/round/show",
                                     f"<input type='hidden' name='id' value='{esc(x['id'])}'>"
                                     f"<span>{esc(x['text'])}</span> <button type='submit'>Show the performer</button>")
                        for x in ready) or "<p class='muted'>No approved heckle waiting.</p>"
        return (f"<section class='card'><h2>King of the Heckle: {esc(rnd['performer'])}</h2>{pending}"
                f"<h3>Approved, not shown yet</h3>{shows}"
                + self.cc.form(ws, "/audience/round/close", "<button type='submit'>Close the round</button>")
                + table + "</section>")

    # ------------------------------------------------------------------------------------------ POST
    def post(self, req: "Request", ws: K.WebSession, form: Dict[str, str]) -> "Response":
        path = req.path
        try:
            p = self._p()
            if path == "/audience/config":
                feats = [k for k in A.FEATURES if form.get(f"f_{k}") == "1"]
                p.configure(form.get("enabled") == "1", feats, by="owner (Control Center)")
                msg = ("Participation on: " + (", ".join(feats) or "no features")) if form.get("enabled") == "1" \
                    else "Participation off."
            elif path == "/audience/moderate":
                x = p.moderate(form.get("queue", ""), form.get("id", ""), form.get("approve") == "1",
                               by="host (Control Center)")
                msg = "Approved." if x["status"] == "approved" else "Rejected."
            elif path == "/audience/poll":
                opts: List[str] = [form.get(f"o{i}", "") for i in range(1, 5)]
                p.open_poll(form.get("question", ""), opts, int(form.get("seconds", "0") or 0),
                            by="host (Control Center)")
                msg = "Vote open."
            elif path == "/audience/poll/close":
                r = p.close_poll()["result"]
                msg = f"Vote closed: {', '.join(r['leaders']) or 'no votes'}. Nothing was applied."
            elif path == "/audience/round":
                p.open_round(form.get("performer", "").strip(), form.get("consent", ""), by="host (Control Center)")
                msg = "Round open."
            elif path == "/audience/round/show":
                p.show_heckle(form.get("id", ""))
                msg = "Shown to the performer (recorded; the stage screen shows it once integrated)."
            else:
                r = p.close_round()
                msg = f"Round closed: {r['crowns']} crowns."
            ok = True
        except (A.AudienceError, ValueError) as exc:
            ok, msg = False, f"Not saved: {exc}"
        self.cc.audit("control_center_audience", action=path, ok=ok, client=req.client)
        return self.cc.reply(req, ws, ok, msg, "/audience")
