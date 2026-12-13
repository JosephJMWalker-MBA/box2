"""The Apple TV app's protocol code (``clients/tvos/Box2StageCore``) against the real stage-screen server.

Runs ``box2-stage-probe`` (built from that Swift package) through pairing, display, authority loss and
revocation, against :mod:`tools.programming.display_server` on 127.0.0.1 with a synthetic package. It needs a
Swift toolchain, so it is not part of the Python suite; CI runs it in the ``swift-core`` job.

    swift build --package-path clients/tvos/Box2StageCore
    python3 -m tools.programming.stage_probe_interop --probe clients/tvos/Box2StageCore/.build/debug/box2-stage-probe

Exit 0 when every check passes; each check prints PASS or FAIL.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import List
from zoneinfo import ZoneInfo

from tools.program_engine.engine import Context

from . import display_server as D
from . import panels, runtime as R, testkit

TZ = ZoneInfo("America/New_York")
PUB = Context("public_stage", "stage")
PRIV = Context("private_rehearsal", "private")


class Checks:
    def __init__(self):
        self.failed = 0

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""), flush=True)
        self.failed += 0 if ok else 1
        return ok


def run(probe: Path) -> int:
    c = Checks()
    with tempfile.TemporaryDirectory(prefix="stage-interop-") as tmp:
        base = Path(tmp)
        ctx = {"now": PUB}
        rt = R.ProgramRuntime(base / "prog", lambda now: ctx["now"])
        t0 = datetime(2026, 12, 18, 21, 15, tzinfo=TZ).timestamp()
        clock = {"now": t0}
        rt.load_package(testkit.make_package(base / "pkg"), t0 - 3600)
        feed = D.StageFeed(rt.state_path, rt.show, lambda now: ctx["now"], panels.PanelRenderer(rt.show().package.root),
                           size=(320, 180), clock=lambda: clock["now"])
        registry = D.EndpointRegistry(base / D.ENDPOINTS_FILE)
        pairing = D.Pairing(base, registry)
        srv = D.serve(feed, "127.0.0.1", 0, registry, pairing)
        server = f"http://127.0.0.1:{srv.server_address[1]}"
        env = dict(os.environ, NO_PROXY="*", no_proxy="*")
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
            env.pop(k, None)
        try:
            # 1. pairing closed: the screen is told so
            r = subprocess.run([str(probe), "pair", server, str(base / "k0")], capture_output=True, text=True,
                               timeout=30, env=env)
            c.check("pairing closed is refused", r.returncode == 5 and "closed" in r.stderr, r.stderr)

            # 2. pairing: the code is shown, a wrong code is refused, the right one pairs, the key arrives once
            pairing.open()
            keyfile = base / "stage-tv.key"
            p = subprocess.Popen([str(probe), "pair", server, str(keyfile), "tvos", "Stage TV"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            first = p.stdout.readline().strip()
            code = first.split()[-1] if first.startswith("code ") else ""
            c.check("the screen shows a six-digit code", len(code) == 6 and code.isdigit(), first)
            wrong = f"{(int(code or 0) + 1) % 10 ** 6:06d}"
            with contextlib.suppress(D.PairingError):
                pairing.approve(wrong, "wrong-tv", "tvos")
            c.check("a wrong code pairs nothing", registry.identify("x") is None and not
                    any(e["name"] == "wrong-tv" for e in registry.listing()))
            pairing.approve(code, "stage-tv", "tvos")
            out, err = p.communicate(timeout=30)
            c.check("the screen collects its key", p.returncode == 0 and "paired stage-tv" in out, out + err)
            key = keyfile.read_text().strip() if keyfile.exists() else ""
            c.check("the key file is private (600)", keyfile.exists() and
                    stat.S_IMODE(keyfile.stat().st_mode) == 0o600)
            c.check("the key identifies stage-tv", registry.identify(key) == "stage-tv")
            c.check("the probe never printed the key", bool(key) and key not in out + err)
            row = [e for e in registry.listing() if e["name"] == "stage-tv"]
            c.check("the owner's kind is kept", bool(row) and row[0]["kind"] == "tvos")

            # 3. display: show a picture, acknowledge it; authority loss blanks it
            w = subprocess.Popen([str(probe), "watch", server, str(keyfile), "6"], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, env=env)
            lines: List[str] = []
            reader = threading.Thread(target=lambda: lines.extend(w.stdout), daemon=True)
            reader.start()
            time.sleep(1.0)
            rt.command("start", {"segment": "roasts"}, now=clock["now"])
            time.sleep(1.5)
            ctx["now"] = PRIV
            time.sleep(1.5)
            w.wait(timeout=30)
            reader.join(5)
            text = "".join(lines)
            c.check("hello names the endpoint", "hello endpoint=stage-tv" in text, text)
            events = [json.loads(x) for x in lines if x.startswith("{")]
            shown = [e for e in events if e["action"] == "shown"]
            blank_after = [e for e in events if e["action"] == "blank" and shown and e["v"] > shown[0]["v"]]
            c.check("a picture was fetched and shown", bool(shown) and shown[0]["bytes"] > 1000, text)
            c.check("authority loss blanked the screen", bool(blank_after), text)
            lat = feed.latency(endpoint="stage-tv")
            c.check("the server received the acknowledgements", lat.get("n", 0) >= 1, json.dumps(lat))

            # 4. revocation: the key is refused at once
            registry.revoke("stage-tv")
            r = subprocess.run([str(probe), "watch", server, str(keyfile), "2"], capture_output=True, text=True,
                               timeout=30, env=env)
            c.check("a revoked key is refused", r.returncode == 4 and "refused" in r.stdout, r.stdout + r.stderr)
        finally:
            feed.stop()
            with contextlib.suppress(Exception):
                srv.shutdown()
                srv.server_close()
    print(f"{'ALL PASS' if not c.failed else f'{c.failed} FAILED'}", flush=True)
    return 1 if c.failed else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.stage_probe_interop")
    ap.add_argument("--probe", required=True, help="the built box2-stage-probe")
    a = ap.parse_args(argv)
    return run(Path(a.probe).resolve())


if __name__ == "__main__":
    sys.exit(main())
