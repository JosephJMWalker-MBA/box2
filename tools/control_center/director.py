"""The installed Director Console's pages inside the Control Center, unchanged.

The broadcast status, the room and schedule controls, the public-stage confirmations, private rehearsals,
public recording, the show card (when the installed version has it) and the session review pages are the
Director Console's own code, from the installed folder. The Control Center only:

* signs the owner in once (the same password file) and checks the CSRF token before anything is passed on;
* draws those pages inside its own layout (navigation, live bar) instead of the console's;
* sends the console's "back to the dashboard" redirects to ``/broadcast``.

Nothing here decides who or what is on air: every action is the console's, through the installed command
layer and its authority kernel.
"""
from __future__ import annotations

import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Tuple

from .installed import Installed

# The console's own routes the Control Center passes through (GET), and its form actions (POST).
GET_PREFIXES = ("/sessions", "/media/")
POST_PREFIXES = ("/action/", "/sessions/")


class DirectorBridge:
    def __init__(self, inst: Installed, render: Callable[[str, str, Any, List[Tuple[str, str]]], str],
                 clock: Callable[[], float]):
        mod = inst.console_mod
        self.mod = mod
        self.inst = inst

        class Bridged(mod.ConsoleApp):  # type: ignore[misc, valid-type]
            def page(self_inner, title, body, ws, flash=()):
                cc = getattr(ws, "cc", None) if ws is not None else None
                return render(title, body, cc, list(flash))

        paths = inst.paths()
        settings = mod.ConsoleSettings.from_config(paths.cfg())
        self.app = Bridged(paths, settings=settings, clock=clock)

    # ------------------------------------------------------------------------------------------ adapters
    def _ws(self, cc: Any) -> Any:
        ws = self.mod.WebSession(operator="owner", csrf=cc.csrf, created=cc.created, last=cc.last,
                                 auth_sig=cc.auth_sig, flash=cc.flash)
        ws.cc = cc
        return ws

    @staticmethod
    def _sync_flash(cc: Any, ws: Any) -> None:
        if ws.flash is not cc.flash:            # the console took (and showed) the messages
            cc.flash[:] = ws.flash

    def _req(self, method: str, path: str, query: Dict[str, List[str]], headers: Dict[str, str], body: bytes,
             client: str) -> Any:
        return self.mod.Request(method, path, query, headers, body, client)

    # ------------------------------------------------------------------------------------------ pages
    def status(self) -> Dict[str, Any]:
        return self.app.status_payload()

    def dashboard(self, cc: Any) -> Any:
        ws = self._ws(cc)
        try:
            return self.app.dashboard(ws)
        finally:
            self._sync_flash(cc, ws)

    def get(self, cc: Any, path: str, query: Dict[str, List[str]], headers: Dict[str, str], client: str) -> Any:
        ws = self._ws(cc)
        try:
            return self.app.get(self._req("GET", path, query, headers, b"", client), ws)
        finally:
            self._sync_flash(cc, ws)

    def post(self, cc: Any, token: str, path: str, headers: Dict[str, str], body: bytes, client: str,
             form: Dict[str, str]) -> Any:
        ws = self._ws(cc)
        try:
            resp = self.app.post(self._req("POST", path, {}, headers, body, client), ws, token, form)
        finally:
            self._sync_flash(cc, ws)
        loc = dict((k.lower(), v) for k, v in resp.headers).get("location")
        if resp.status == 303 and loc == "/":
            resp.headers = [(k, "/broadcast" if k.lower() == "location" else v) for k, v in resp.headers]
        return resp

    def has_route(self, method: str, path: str) -> bool:
        if method == "GET":
            return path.startswith(GET_PREFIXES)
        return path.startswith(POST_PREFIXES)


def parse_query(raw: str) -> Dict[str, List[str]]:
    return urllib.parse.parse_qs(raw, keep_blank_values=True, max_num_fields=20)
