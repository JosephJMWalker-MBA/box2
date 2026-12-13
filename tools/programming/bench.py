"""Offline benchmark: panel rendering, per-frame composition, memory, and the stage display's paint delay.

    python3 -m tools.programming.bench [--browser] [--changes 40] [--json out.json]

Synthetic package only. Numbers are for the machine it runs on; the Jetson's must be measured on the Jetson
(gated with the renderer integration). ``--browser`` drives a headless Chromium (the Node Playwright) against the
stage display on loopback: the software path from the state write to the browser's paint, without screen
mirroring, a TV or the broadcast encoder.
"""
from __future__ import annotations

import argparse
import json
import resource
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import cv2
import numpy as np

from tools.program_engine import layout as Ly
from tools.program_engine.engine import Context

from . import engine as E
from . import package as P
from . import panels, testkit, topics

TZ = ZoneInfo("America/New_York")
PUB = Context("public_stage", "stage")


def _ms(fn, n):
    out = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t) * 1000)
    out.sort()
    return {"p50": round(statistics.median(out), 3), "p95": round(out[int(0.95 * (len(out) - 1))], 3),
            "max": round(out[-1], 3), "n": n}


def bench_render(pkg: P.Package, show: E.Show) -> dict:
    at = datetime(2026, 12, 18, 21, 0, tzinfo=TZ).timestamp()
    lay = Ly.SideBySide.fit(1280, 720)
    size = (lay.panel.w, lay.panel.h)
    cases = {"image": {"segment": "roasts"}, "headline": {"segment": "newsroom", "number": 1},
             "satire": {"segment": "newsroom", "number": 2}, "concealed_card": {"segment": "picture-this"},
             "topic": {"segment": "improv", "topics": topics.draw(show.library, 3, 1)}}
    out = {}
    for name, spec in cases.items():
        s, _ = E.apply(E.initial_state("b"), show, "start", at, PUB, arg=spec)
        p = E.resolve(s, show, at + 0.5)

        def once():
            panels.PanelRenderer(pkg.root).render(p, size)          # a fresh renderer: no cache hit
        out[name] = _ms(once, 30)
        out[name + "_stage_1280x720"] = _ms(lambda: panels.PanelRenderer(pkg.root).render(p, (1280, 720)), 15)
    return {"panel_size": list(size), "render_ms_on_change": out}


def bench_compose() -> dict:
    lay = Ly.SideBySide.fit(1280, 720)
    bg = lay.background()
    panel = np.full((lay.panel.h, lay.panel.w, 3), 90, np.uint8)
    crop = np.random.default_rng(1).integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
    out = bg.copy()
    full = np.empty((720, 1280, 3), np.uint8)
    today = _ms(lambda: cv2.resize(crop, (1280, 720), dst=full, interpolation=cv2.INTER_LINEAR), 200)
    side = _ms(lambda: Ly.compose(lay, bg, crop, panel, out), 200)
    return {"per_frame_ms": {"today_full_frame_resize": today, "side_by_side_compose": side}}


def bench_memory(pkg: P.Package, show: E.Show) -> dict:
    at = datetime(2026, 12, 18, 21, 15, tzinfo=TZ).timestamp()
    lay = Ly.SideBySide.fit(1280, 720)
    tracemalloc.start()
    r = panels.PanelRenderer(pkg.root)
    s, _ = E.apply(E.initial_state("m"), show, "start", at, PUB, arg="roasts")
    for k in range(40):                               # more changes than the cache holds
        s, _ = E.apply(s, show, "goto", at + k, PUB, arg=1 + k % 6)
        r.render(E.resolve(s, show, at + k + 0.1), (lay.panel.w, lay.panel.h))
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {"renderer_cache_entries": len(r._cache), "traced_current_mb": round(cur / 2 ** 20, 2),
            "traced_peak_mb": round(peak / 2 ** 20, 2),
            "process_max_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)}


NODE_DRIVER = r"""
const { chromium } = require('playwright');
(async () => {
  const [url, ms] = process.argv.slice(1);
  const b = await chromium.launch();
  const page = await b.newPage({ viewport: { width: 1280, height: 720 } });
  await page.goto(url);
  console.log('ready');
  await page.waitForTimeout(Number(ms));
  await b.close();
})().catch(e => { console.error(String(e)); process.exit(1); });
"""


def bench_browser(base: Path, changes: int) -> dict:
    """Headless Chromium (the Node Playwright preinstalled here) shows the stage page; Python makes the
    program changes; the page's paint acknowledgements give the delay."""
    import shutil
    import subprocess
    from . import display_server as D, runtime as R
    if not shutil.which("node"):
        return {"n": 0, "skipped": "node not found"}
    rt = R.ProgramRuntime(base / "prog", lambda now: PUB)
    rt.load_package(testkit.make_package(base / "pkg-b", roasts=6), time.time())
    feed = D.StageFeed(rt.state_path, rt.show, lambda now: PUB, panels.PanelRenderer(rt.show().package.root))
    key = "bench-key"
    srv = D.serve(feed, "127.0.0.1", 0, key)
    url = f"http://127.0.0.1:{srv.server_address[1]}/?k={key}"
    total_ms = 1500 + changes * 250 + 1500
    proc = subprocess.Popen(["node", "-e", NODE_DRIVER, url, str(total_ms)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    try:
        if proc.stdout.readline().strip() != "ready":
            return {"n": 0, "error": proc.stderr.read()[-400:]}
        time.sleep(0.8)
        since = time.time()
        rt.command("start", "roasts")
        time.sleep(0.4)
        for k in range(changes):
            rt.command("goto", 1 + (k + 1) % 6)
            time.sleep(0.25)
        proc.wait(timeout=total_ms / 1000 + 30)
    finally:
        if proc.poll() is None:
            proc.kill()
        feed.stop()
        srv.shutdown()
        srv.server_close()
    lat = feed.latency(since)
    lat["path"] = "state write -> poll (50 ms) -> render + JPEG -> SSE -> decode -> paint (loopback, headless)"
    return lat


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", action="store_true")
    ap.add_argument("--changes", type=int, default=40)
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    with tempfile.TemporaryDirectory() as d:
        base = Path(d)
        pkg = P.load(testkit.make_package(base / "pkg"))
        show = E.Show(pkg, topics.load_library())
        res = {"machine": "this machine (not the Jetson)", "cv2_threads": cv2.getNumThreads()}
        res.update(bench_render(pkg, show))
        res.update(bench_compose())
        res.update(bench_memory(pkg, show))
        if a.browser:
            res["stage_display_paint_delay_ms"] = bench_browser(base, a.changes)
    text = json.dumps(res, indent=1)
    print(text)
    if a.json:
        Path(a.json).write_text(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
