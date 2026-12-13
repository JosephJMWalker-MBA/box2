"""The Control Center's HTTP server (standard library, one thread per request).

Same rules as the Director Console's server: bodies have a declared length and a limit (refused bodies are
never read, and the connection is closed), no request or query is logged (they can carry session ids and form
values), files are sent in ranges for video seeking, temporary exports are removed once sent, and a crash is
answered without a traceback.

The one addition is ``PUT /upload?name=FOLDER``: a weekly package (zip) streamed to disk in 1 MB pieces, never
held in memory, signed-in and CSRF-checked before the first byte is read, one upload at a time, with room on
the disk checked first.
"""
from __future__ import annotations

import http.server
import os
import secrets
import shutil
import ssl
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

from . import uploads as U
from . import workspace_pages as WP
from .app import MAX_BODY, SECURITY_HEADERS, ControlCenter, Request, Response


def make_handler(app: ControlCenter, log: Callable[[str], None] = lambda m: None):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "Box2ControlCenter"
        sys_version = ""

        def version_string(self):
            return self.server_version

        def log_message(self, *a):          # query strings and cookies stay out of the journal
            pass

        def _request(self, method: str, body: bytes = b"") -> Optional[Request]:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            if "\x00" in path or "/../" in path or path.endswith("/.."):
                return None
            return Request(method, path, urllib.parse.parse_qs(parsed.query, max_num_fields=20),
                           {k.lower(): v for k, v in self.headers.items()}, body, self.client_address[0])

        def _length(self) -> Optional[int]:
            if "transfer-encoding" in {k.lower() for k in self.headers.keys()}:
                return None
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                return None
            return n if n >= 0 else None

        def _dispatch(self, method: str) -> None:
            head_only = method == "HEAD"
            method = "GET" if head_only else method
            body = b""
            if method == "POST":
                n = self._length()
                if n is None:
                    self.close_connection = True
                    return self._send(Response.text(411, "Length required"))
                if n > MAX_BODY:
                    self.close_connection = True
                    return self._send(Response.text(413, "Request too large"))
                body = self.rfile.read(n)
            req = self._request(method, body)
            if req is None:
                return self._send(Response.text(404, "Not found"))
            try:
                resp = app.handle(req)
            except Exception as exc:        # never show a traceback to the browser
                log(f"control center: error on {method} {req.path}: {exc.__class__.__name__}")
                resp = Response.text(500, "Something went wrong; the Control Center log has details.")
            self._send(resp, head_only)

        def do_GET(self):  # noqa: N802
            self._dispatch("GET")

        def do_HEAD(self):  # noqa: N802
            self._dispatch("HEAD")

        def do_POST(self):  # noqa: N802
            self._dispatch("POST")

        def do_PUT(self):  # noqa: N802
            req = self._request("PUT")
            if req is not None and req.path == WP.UPLOAD_PATH:
                return self._workspace_upload(req)
            if req is None or req.path != "/upload":
                self.close_connection = True
                return self._send(Response.text(405, "Method not allowed"))
            self._upload(req)

        def do_DELETE(self):  # noqa: N802
            self.close_connection = True
            self._send(Response.text(405, "Method not allowed"))

        do_PATCH = do_OPTIONS = do_DELETE

        def send_error(self, code, message=None, explain=None):
            self.close_connection = True
            self._send(Response.text(int(code), "Bad request" if int(code) < 500 else "Server error"))

        # -------------------------------------------------------------------------------------- upload
        def _upload(self, req: Request) -> None:
            self.close_connection = True        # a refused body is never read
            ws, refused = app.authorize_put(req)
            if refused is not None:
                return self._send(refused)
            name = req.q("name")
            if not U.NAME.fullmatch(name or ""):
                return self._send(Response.json({"ok": False, "message": "Choose a folder name: lowercase letters, "
                                                 "digits, '.', '_' and '-'."}, 400))
            n = self._length()
            limit = app.s.upload_max_mb * 1024 * 1024
            if n is None or n == 0:
                return self._send(Response.json({"ok": False, "message": "The upload had no length."}, 411))
            if n > limit:
                return self._send(Response.json({"ok": False, "message": f"Over the {app.s.upload_max_mb} MB "
                                                 "limit."}, 413))
            ctype = req.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype not in ("application/zip", "application/x-zip-compressed", "application/octet-stream"):
                return self._send(Response.json({"ok": False, "message": "Upload a .zip file."}, 415))
            app.incoming.mkdir(mode=0o700, parents=True, exist_ok=True)
            U.sweep(app.incoming, 3600, time.time())
            free = U.free_bytes(app.incoming)
            if free is not None and free < n * 2 + 2 * 1024 ** 3:
                return self._send(Response.json({"ok": False, "message": "Not enough free disk for this package "
                                                 "(it needs about twice its size, plus 2 GB to spare)."}, 507))
            if not app.upload_lock.acquire(blocking=False):
                return self._send(Response.json({"ok": False, "message": "Another upload is running."}, 409))
            tmp = app.incoming / f".upload-{secrets.token_hex(6)}.zip"
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                left = n
                with os.fdopen(fd, "wb") as out:
                    while left > 0:
                        chunk = self.rfile.read(min(1 << 20, left))
                        if not chunk:
                            break
                        out.write(chunk)
                        left -= len(chunk)
                if left:
                    return self._send(Response.json({"ok": False, "message": "The upload stopped part way."}, 400))
                return self._send(app.finish_upload(ws, name, tmp, req.client))
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                app.upload_lock.release()

        def _workspace_upload(self, req: Request) -> None:
            """One file into a workspace draft. The query names the draft, segment, use, rights and the file's
            extension; never its name. The body goes to a private staging file and is checked by the workspace."""
            self.close_connection = True
            ws, refused = app.authorize_put(req)
            if refused is not None:
                return self._send(refused)
            limit, why = app.workspace.upload_limit(req)
            if limit is None:
                return self._send(Response.json({"ok": False, "message": why}, 400))
            n = self._length()
            if n is None or n == 0:
                return self._send(Response.json({"ok": False, "message": "The upload had no length."}, 411))
            if n > limit:
                return self._send(Response.json({"ok": False, "message": f"Over the {limit // (1024 * 1024)} MB "
                                                 "limit for this kind of file."}, 413))
            tmp = app.workspace.staging()
            free = U.free_bytes(tmp.parent)
            if free is not None and free < n * 3 + 2 * 1024 ** 3:
                return self._send(Response.json({"ok": False, "message": "Not enough free disk (it needs about three "
                                                 "times the file's size, plus 2 GB to spare)."}, 507))
            if not app.upload_lock.acquire(blocking=False):
                return self._send(Response.json({"ok": False, "message": "Another upload is running."}, 409))
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                left = n
                with os.fdopen(fd, "wb") as out:
                    while left > 0:
                        chunk = self.rfile.read(min(1 << 20, left))
                        if not chunk:
                            break
                        out.write(chunk)
                        left -= len(chunk)
                if left:
                    return self._send(Response.json({"ok": False, "message": "The upload stopped part way."}, 400))
                try:
                    resp = app.workspace.finish_upload(req, ws, tmp)
                except Exception as exc:        # never a traceback to the browser
                    log(f"control center: workspace upload error: {exc.__class__.__name__}")
                    resp = Response.json({"ok": False, "message": "The file could not be added; the Control "
                                          "Center log has details."}, 500)
                return self._send(resp)
            finally:
                for p in tmp.parent.glob(tmp.name + "*"):     # the staged copy, with or without its extension
                    try:
                        p.unlink()
                    except OSError:
                        pass
                app.upload_lock.release()

        # -------------------------------------------------------------------------------------- send
        def _send(self, resp: Response, head_only: bool = False) -> None:
            fh = None
            if resp.file is not None:
                try:
                    fh = open(resp.file, "rb")
                except OSError:
                    if resp.cleanup is not None:
                        shutil.rmtree(resp.cleanup, ignore_errors=True)
                    return self._send(Response.text(404, "Not found"), head_only)
            try:
                if fh is not None and resp.cleanup is not None:
                    shutil.rmtree(resp.cleanup, ignore_errors=True)   # the open file stays readable
                self.send_response(resp.status)
                if self.close_connection:
                    self.send_header("Connection", "close")
                for k, v in SECURITY_HEADERS:
                    self.send_header(k, v)
                if app.s.tls:
                    self.send_header("Strict-Transport-Security", "max-age=31536000")
                self.send_header("Content-Type", resp.content_type)
                for k, v in resp.headers:
                    self.send_header(k, v)
                if fh is not None:
                    start, end = resp.file_range or (0, -1)
                    length = max(0, end - start + 1)
                    self.send_header("Content-Length", str(length))
                    self.end_headers()
                    if not head_only and length:
                        fh.seek(start)
                        left = length
                        while left > 0:
                            chunk = fh.read(min(65536, left))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            left -= len(chunk)
                else:
                    self.send_header("Content-Length", str(len(resp.body)))
                    self.end_headers()
                    if not head_only:
                        self.wfile.write(resp.body)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                if fh is not None:
                    fh.close()
                if resp.cleanup is not None:
                    shutil.rmtree(resp.cleanup, ignore_errors=True)

    return Handler


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):   # a browser that hung up is not an error
        pass


def serve(app: ControlCenter, log: Callable[[str], None] = lambda m: None) -> http.server.ThreadingHTTPServer:
    srv = _Server((app.s.bind, app.s.port), make_handler(app, log))
    if app.s.tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(Path(app.s.tls_cert).expanduser()), str(Path(app.s.tls_key).expanduser()))
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    if app.s.port == 0:
        app.s.port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True, name="control-center").start()
    return srv
