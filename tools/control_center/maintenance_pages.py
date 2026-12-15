"""The Control Center's maintenance page (``/maintenance``): plan a closure, begin the safe hold, return to the
schedule.

Thin pages over :mod:`tools.maintenance.plans`. The two broadcast actions are production's own, through the
installed Director Console (the same code the Broadcast page uses, with its own audit):

* **Begin** asks for ``show-hold``: the private house card, no room camera or microphone. It never ends by itself.
* **Return to the nightly schedule** asks for ``auto`` after the owner confirms the room checks. If a show window
  is open at that moment, the stage goes on air at once, so that needs one more confirmation.

Nothing here begins or ends a safe hold on a timer. Until a plan is begun, the nightly schedule still goes live at
its time; the page and the overview say so.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from tools.maintenance import plans as M
from tools.programming import console as K

if TYPE_CHECKING:                                   # pragma: no cover
    from .app import ControlCenter, Request, Response

esc = K.esc
GET_PATHS = ("/maintenance", "/maintenance/closed-nights.json")
POST_PATHS = ("/maintenance/plan", "/maintenance/begin", "/maintenance/restore", "/maintenance/cancel")
STATE_TEXT = {"planned": "Planned", "holding": "In safe hold", "restored": "Back on the schedule",
              "cancelled": "Cancelled"}


class Pages:
    def __init__(self, cc: "ControlCenter"):
        self.cc = cc

    # ------------------------------------------------------------------------------------------ helpers
    def _show(self) -> Any:
        try:
            return self.cc.inst.authority_mod.ShowSchedule.from_config(self.cc.paths.cfg())
        except Exception:
            return None

    def store(self) -> M.Maintenance:
        show = self._show()
        windows = M.windows_from_show_schedule(show) if show is not None else None
        return M.Maintenance(self.cc.s.root, self.cc.tz, windows, clock=self.cc.clock)

    def _t(self, epoch: float) -> str:
        return datetime.fromtimestamp(epoch, self.cc.tz).strftime("%a %b %d, %I:%M %p").replace(" 0", " ")

    def _when(self, iso: str) -> str:
        return datetime.fromisoformat(iso).astimezone(self.cc.tz).strftime("%a %b %d, %I:%M %p").replace(" 0", " ")

    def _parse(self, d: str, t: str, what: str) -> float:
        try:
            local = datetime.fromisoformat(f"{d.strip()}T{t.strip()}")
        except ValueError:
            raise M.MaintenanceError(f"{what}: give a date and a time") from None
        # fold=0: in the autumn's repeated hour, the first occurrence; a time in the spring gap moves forward.
        return local.replace(tzinfo=self.cc.tz).timestamp()

    def _mode(self) -> Tuple[str, str]:
        """(mode label, raw mode) as the broadcast reports it now."""
        snap = self.cc.live.snapshot()
        air = snap.get("air") or {}
        return str(air.get("mode_label") or "Unknown"), str(air.get("mode") or "unknown")

    def _window_open(self) -> bool:
        show = self._show()
        if show is None:
            return True                               # unknown: assume it is (the stricter confirmation)
        try:
            from datetime import timezone
            return show.current_window(datetime.fromtimestamp(self.cc.clock(), timezone.utc)) is not None
        except Exception:
            return True

    def _console(self, req: "Request", ws: K.WebSession, form: Dict[str, str], action: str) -> Tuple[bool, str]:
        """Production's own action, through the installed Director Console; its JSON answer."""
        headers = dict(req.headers)
        headers["accept"] = "application/json"
        token = form.get("csrf", "")
        try:
            resp = self.cc.director.post(ws, token, f"/action/{action}", headers, b"", req.client, {"csrf": token})
            data = json.loads(resp.body.decode("utf-8") or "{}")
            return bool(data.get("ok")), str(data.get("message", ""))
        except Exception as exc:                      # an answer we cannot read is a failure, not a success
            return False, f"no readable answer from the broadcast ({type(exc).__name__})"

    # ------------------------------------------------------------------------------------------ overview
    def notice(self) -> str:
        """A banner for the overview, or nothing."""
        try:
            items = self.store().attention()
        except M.MaintenanceError as exc:
            return f"<section class='card warn'><p>Maintenance: {esc(str(exc))}</p></section>"
        out = []
        for a in items:
            if a["kind"] == "begin_soon":
                first = f" The first show night it closes starts {esc(self._when(a['first_show']))}." \
                    if a.get("first_show") else ""
                out.append(f"Maintenance begins {esc(self._t(a['start']))} and is not begun yet.{first} Until you "
                           "begin it, the nightly schedule still goes live at its time.")
            elif a["kind"] == "begin_late":
                out.append("Maintenance was due to begin at " + esc(self._t(a["start"])) + " and has not been "
                           "begun. The nightly schedule still goes live at its time.")
            elif a["kind"] == "holding":
                out.append("Maintenance: the broadcast is in the safe hold until you return it to the schedule.")
            else:
                out.append("Maintenance ended at " + esc(self._t(a["end"])) + ". The broadcast stays in the safe "
                           "hold until you confirm the room checks and return it to the schedule.")
        if not out:
            return ""
        return ("<section class='card note' role='status'><h2>Maintenance</h2>"
                + "".join(f"<p>{x}</p>" for x in out)
                + "<p><a href='/maintenance'>Open maintenance</a></p></section>")

    # ------------------------------------------------------------------------------------------ GET
    def get(self, req: "Request", ws: K.WebSession) -> "Response":
        from .app import Response
        try:
            store = self.store()
            plans = store.plans()
        except M.MaintenanceError as exc:
            return self.cc.page("Maintenance", f"<p class='warn'>{esc(str(exc))}</p>", ws)
        if req.path == "/maintenance/closed-nights.json":
            store_data = store._closed(plans)
            return Response(200, (json.dumps(store_data, indent=1) + "\n").encode(), "application/json",
                            [("Content-Disposition", "attachment; filename=box2-closed-nights.json"),
                             ("Cache-Control", "no-store")])
        label, _ = self._mode()
        f = self.cc.form
        intro = ("<p class='lede'>Close Box 2 for maintenance. A plan closes the show nights it overlaps: no program "
                 "is announced, armed or run on them, and you can download them for the booking site. "
                 "<strong>Beginning</strong> the plan puts the broadcast in the safe hold (the private house card: "
                 "no room camera or microphone). <strong>Returning</strong> to the schedule is always your decision, "
                 "after the room checks.</p>"
                 f"<p>Broadcast now: <strong data-live='air.mode_label'>{esc(label)}</strong></p>"
                 "<p class='note'>Until a plan is begun, the nightly schedule still goes live at its time.</p>")
        form = f(ws, "/maintenance/plan",
                 "<h2>Plan maintenance</h2>"
                 "<div class='two'><div><label for='ms-d'>Starts (date)</label><input id='ms-d' name='start_date' "
                 "type='date' required><label for='ms-t'>Starts (time)</label><input id='ms-t' name='start_time' "
                 "type='time' required></div><div><label for='me-d'>Ends (date)</label><input id='me-d' "
                 "name='end_date' type='date' required><label for='me-t'>Ends (time)</label><input id='me-t' "
                 "name='end_time' type='time' required></div></div>"
                 f"<label for='m-r'>Reason (private; never published)</label><input id='m-r' name='reason' "
                 f"maxlength='{M.MAX_REASON}'>"
                 f"<p class='muted'>Times are {esc(str(self.cc.tz))}. A plan lasts at most {M.MAX_DAYS} days. The "
                 "booking site sees only the dates and \"" + esc(M.PUBLIC_TEXT) + "\".</p>"
                 "<button type='submit'>Save the plan</button>", cls="card")
        open_ = [p for p in plans if p["state"] in M.OPEN_STATES]
        past = [p for p in plans if p["state"] not in M.OPEN_STATES][-10:]
        cards = "".join(self._card(ws, p) for p in sorted(open_, key=lambda p: p["start"]))
        closed = store.closed_nights()
        nights = (", ".join(esc(n) for n in closed) if closed else "none")
        exclusions = ("<section class='card'><h2>Closed nights</h2>"
                      f"<p>{nights}</p><p><a href='/maintenance/closed-nights.json'>Download the closed nights for "
                      "the booking site</a> (dates, times and \"" + esc(M.PUBLIC_TEXT) + "\" only).</p>"
                      "<p class='note'>Nothing is sent to the booking site automatically. Close each night with the "
                      "site's own night override; it refuses to close a night that still has bookings, so cancel "
                      "and tell those performers first.</p></section>")
        history = ""
        if past:
            rows = "".join(f"<tr><td>{esc(self._t(p['start']))}</td><td>{esc(self._t(p['end']))}</td>"
                           f"<td>{esc(STATE_TEXT[p['state']])}</td></tr>" for p in reversed(past))
            history = ("<section class='card'><h2>Earlier plans</h2><table><thead><tr><th scope='col'>Start</th>"
                       "<th scope='col'>End</th><th scope='col'>Result</th></tr></thead><tbody>"
                       f"{rows}</tbody></table></section>")
        body = intro + (cards or "<p class='muted'>No maintenance is planned.</p>") + form + exclusions + history
        return self.cc.page("Maintenance", body, ws)

    def _card(self, ws: K.WebSession, p: Dict[str, Any]) -> str:
        f = self.cc.form
        nights = "".join(f"<li>{esc(self._when(n['from']))} to {esc(self._when(n['until']))}</li>"
                         for n in p["nights"]) or "<li>No show night falls inside it.</li>"
        hid = f"<input type='hidden' name='id' value='{esc(p['id'])}'>"
        actions = ""
        if p["state"] == "planned":
            actions = (f(ws, "/maintenance/begin", hid + "<button type='submit' class='primary'>Begin maintenance: "
                         "safe hold</button>", confirm="Put the broadcast in the safe hold now?")
                       + f(ws, "/maintenance/cancel", hid + "<button type='submit'>Cancel the plan</button>"))
        elif p["state"] == "holding":
            checks = "".join(f"<label class='check'><input type='checkbox' name='{k}' value='1' required> {esc(t)}"
                             "</label>" for k, t in M.RESTORE_CHECKS)
            on_air = ("<label class='check'><input type='checkbox' name='confirm_public' value='yes'> If a show "
                      "window is open now, the stage goes on air at once. I am ready for that.</label>")
            actions = (f(ws, "/maintenance/restore", hid + "<fieldset><legend>Room checks</legend>" + checks
                         + "</fieldset>" + on_air + "<button type='submit' class='primary'>Return to the nightly "
                         "schedule</button>")
                       + f(ws, "/maintenance/cancel", hid + "<button type='submit'>Close the plan and stay in the "
                           "safe hold</button>"))
        reason = f"<p class='muted'>Reason (private): {esc(p['reason'])}</p>" if p.get("reason") else ""
        return (f"<section class='card'><h2>Maintenance {esc(self._t(p['start']))} to {esc(self._t(p['end']))}</h2>"
                f"<p><strong>{esc(STATE_TEXT[p['state']])}</strong></p>{reason}"
                f"<p>Show nights it closes:</p><ul class='plain'>{nights}</ul>{actions}</section>")

    # ------------------------------------------------------------------------------------------ POST
    def post(self, req: "Request", ws: K.WebSession, form: Dict[str, str]) -> "Response":
        path = req.path
        store = self.store()
        try:
            if path == "/maintenance/plan":
                start = self._parse(form.get("start_date", ""), form.get("start_time", ""), "Start")
                end = self._parse(form.get("end_date", ""), form.get("end_time", ""), "End")
                p = store.plan(start, end, form.get("reason", ""), by="owner")
                self.cc.audit("control_center_maintenance", action="plan", plan=p["id"], client=req.client)
                n = len(p["nights"])
                return self.cc.reply(req, ws, True, f"Maintenance planned. It closes {n} show night"
                                     f"{'' if n == 1 else 's'}. Begin it when the work starts.", "/maintenance")
            pid = form.get("id", "")
            plan = store.get(pid)
            if path == "/maintenance/begin":
                store.can_begin(pid)                  # every refusal first: production is asked only if it records
                ok, msg = self._console(req, ws, form, "show-hold")
                self.cc.audit("control_center_maintenance", action="begin", plan=pid, ok=ok, client=req.client)
                if not ok:
                    return self.cc.reply(req, ws, False, "The safe hold was not accepted, so maintenance did not "
                                         f"begin: {msg}", "/maintenance")
                store.begin(pid, by="owner", hold_result=msg)
                self.cc.changes.requested("Safe hold for maintenance (the Show card confirms it)", None)
                return self.cc.reply(req, ws, True, "Maintenance begun. " + msg, "/maintenance")
            if path == "/maintenance/restore":
                checks = {k: form.get(k) == "1" for k, _ in M.RESTORE_CHECKS}
                store.can_restore(pid, checks)
                if self._window_open() and form.get("confirm_public") != "yes":
                    raise M.MaintenanceError("a show window is open now, so the stage would go on air at once: "
                                             "tick that confirmation too")
                ok, msg = self._console(req, ws, form, "auto")
                self.cc.audit("control_center_maintenance", action="restore", plan=pid, ok=ok, client=req.client)
                if not ok:
                    return self.cc.reply(req, ws, False, "The schedule was not restored; the broadcast stays where "
                                         f"it is: {msg}", "/maintenance")
                store.restore(pid, by="owner", checks=checks, schedule_result=msg)
                self.cc.changes.requested("Nightly schedule after maintenance", None)
                return self.cc.reply(req, ws, True, "Back on the nightly schedule. " + msg, "/maintenance")
            if path == "/maintenance/cancel":
                holding = plan["state"] == "holding"
                store.cancel(pid, by="owner")
                self.cc.audit("control_center_maintenance", action="cancel", plan=pid, client=req.client)
                return self.cc.reply(req, ws, True, "Plan closed. The broadcast stays in the safe hold; return it to "
                                     "the schedule from Broadcast when the room is ready." if holding else
                                     "Plan cancelled; its nights are open again.", "/maintenance")
        except M.MaintenanceError as exc:
            return self.cc.reply(req, ws, False, str(exc), "/maintenance")
        from .app import Response
        return Response.text(404, "Not found")
