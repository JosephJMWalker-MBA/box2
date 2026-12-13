"""``python3 -m tools.control_center [serve|check|doctor|service-install]`` from the repository folder.

``serve`` starts the Control Center (127.0.0.1:8780 by default). ``check`` loads the installed folder and
prints what it supports, changing nothing. ``doctor`` checks the Control Center's own service, files and
password, changing nothing. ``service-install`` prints the steps that install (or update) the Control Center's
own user service, then runs them only after the owner types ``yes``; it never touches the broadcast service.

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
    ap.add_argument("cmd", nargs="?", default="serve", choices=("serve", "check", "doctor", "service-install"))
    ap.add_argument("--yes", action="store_true", help="service-install: do not ask before each run")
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


def _service_install(home: Path, assume_yes: bool, ask=input, run=None) -> int:
    import subprocess

    from . import service as SV
    run = run or (lambda argv: subprocess.run(argv).returncode)
    steps = SV.install_steps(home)
    print("These steps install or update the Control Center's own user service (box2-control-center). They do")
    print("not touch the broadcast (box2-stream) or any other service:")
    for s in steps:
        print("  " + " ".join(s))
    if not assume_yes and ask("Run them now? Type yes: ").strip().lower() != "yes":
        print("Nothing was changed.")
        return 1
    for s in steps:
        code = run(s)
        if code != 0:
            print(f"FAILED (exit {code}): {' '.join(s)}. Stopped; the steps before it are done. "
                  "Run `python3 -m tools.control_center doctor` to see the state.", file=sys.stderr)
            return 1
    print("Done. Check it with: python3 -m tools.control_center doctor")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    a = _parser().parse_args(argv)
    if a.cmd == "service-install":
        return _service_install(Path(a.home), a.yes)
    try:
        inst = I.load(a.code, a.state)
    except I.InstallError as exc:
        if a.cmd == "doctor":
            from . import service as SV
            checks = SV.doctor(code=Path(a.code), password_ok=False, port=a.port, home=Path(a.home),
                               load_error=str(exc))
            print(SV.format_checks(checks))
            return 1
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    if a.cmd == "doctor":
        from tools.programming import console as K

        from . import service as SV
        secret = Path(a.password_file) if a.password_file else inst.paths().console_secret
        checks = SV.doctor(code=inst.code, password_ok=K.PasswordFile(secret).configured(), port=a.port,
                           home=Path(a.home))
        print(SV.format_checks(checks))
        return 0 if all(c.ok is not False for c in checks) else 1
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
    from . import service as SV
    srv = serve(app, log=lambda m: print(m, file=sys.stderr, flush=True))
    scheme = "https" if st.tls else "http"
    print(f"Box2 Control Center on {scheme}://{st.bind}:{st.port}/ for {inst.code} ({inst.revision})", flush=True)
    app.history.start()
    dog = SV.Watchdog(st.port, check=lambda: SV.healthy(st.port, tls=st.tls))
    dog.ready(f"serving on {st.bind}:{st.port}")       # systemd (Type=notify) waits for this
    dog.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        dog.stop()
        app.history.stop()
        srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
