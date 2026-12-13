"""``python3 -m tools.control_center [serve|check]`` from the repository folder.

``serve`` starts the Control Center (127.0.0.1:8780 by default). ``check`` loads the installed folder and
prints what it supports, changing nothing.

The installed folder is loaded *before* the Control Center's own modules, so the programming code uses the
installed version's show window and authority definitions rather than the repository's copies.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Optional, Sequence

from . import installed as I


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python3 -m tools.control_center",
                                 description="Box2 Control Center (offline candidate)")
    ap.add_argument("cmd", nargs="?", default="serve", choices=("serve", "check"))
    ap.add_argument("--code", default=os.environ.get("BOX2_CODE", str(Path.home() / "box2-stream")),
                    help="the installed broadcast folder (default ~/box2-stream)")
    ap.add_argument("--state", help="its state folder if not the same ($BOX2_HOME)")
    ap.add_argument("--root", help="the programming folder (default ~/box2-programming)")
    ap.add_argument("--home", default=str(Path.home()))
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--allow-lan", action="store_true", help="listen beyond this Jetson (owner approval needed)")
    ap.add_argument("--insecure-lan", action="store_true", help="with --allow-lan: without TLS")
    ap.add_argument("--tls-cert", default="")
    ap.add_argument("--tls-key", default="")
    ap.add_argument("--allowed-host", action="append", default=[], help="a host name browsers may use (repeatable)")
    ap.add_argument("--password-file", help="default: the Director Console's console_auth.json")
    ap.add_argument("--display-port", type=int, default=8766)
    ap.add_argument("--upload-max-mb", type=int, default=2048)
    ap.add_argument("--captions", help="captions.jsonl for material exports (default ~/clips/captions.jsonl)")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    a = _parser().parse_args(argv)
    try:
        inst = I.load(a.code, a.state)
    except I.InstallError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    if a.cmd == "check":
        print(f"installed: {inst.code}\nstate: {inst.state}\nversion: {inst.revision}")
        for c in I.capability_report(inst):
            print(f"  {c['name']:<14} {c['kind']:<8} {'yes' if c['available'] else 'not in this version'}")
        return 0
    from tools.programming.runtime import default_root   # after the installed folder is loaded

    from .app import ControlCenter, Settings
    from .server import serve
    st = Settings(root=Path(a.root) if a.root else default_root(), home=Path(a.home), bind=a.bind, port=a.port,
                  tls_cert=a.tls_cert, tls_key=a.tls_key, insecure_lan=a.insecure_lan,
                  allowed_hosts=tuple(h.lower() for h in a.allowed_host),
                  password_file=Path(a.password_file) if a.password_file else None, display_port=a.display_port,
                  upload_max_mb=max(1, a.upload_max_mb), captions=Path(a.captions) if a.captions else None)
    problem = st.startup_problem(a.allow_lan)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    app = ControlCenter(st, inst)
    if not app.passwords.configured():
        print("refused: no owner password. Run `box2-stream console-password` (the Director Console's) first.",
              file=sys.stderr)
        return 2
    srv = serve(app, log=lambda m: print(m, file=sys.stderr, flush=True))
    scheme = "https" if st.tls else "http"
    print(f"Box2 Control Center on {scheme}://{st.bind}:{st.port}/ for {inst.code} ({inst.revision})", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
