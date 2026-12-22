"""Use the frozen probes and time windows with the integrated disposable candidate."""
from tools.integration.clock.coverage_probe import coverage, trace_edges, identify
from tools.integration.clock.trial import CASES, instrument, patch, prepare
from tools.integration.expiry.exercise import build
from tools.integration.fresh import apply
import json
import subprocess
import sys
import tempfile


def camera(tree):
    trace_edges(tree)
    bench = tree/"tools/m0/p1_av_bench.py"
    b = bench.read_text()
    # Keep the same 100 ms optical signal and independent microphone. Paint
    # it once on the simulated source picture, upstream of all composition.
    start = b.index('            if sync_period > 0 and frame is not None:')
    end = b.index('            return out', start)
    paint = b[start:end]
    b = b[:start]+b[end:]
    b = patch(b,'        original_draw = b2s.TickerOverlay.draw', '''        publish = b2s.PrimaryCameraReader._publish
        def source(self, frame, seen):
            cost = 0
'''+paint+'''            publish(self, frame, seen)
        b2s.PrimaryCameraReader._publish = source
        original_draw = b2s.TickerOverlay.draw''')
    # Keep the loaded sink delay and payload audit on the actual guarded fd.
    b = patch(b,"        def write(self, data):", "        def write_checked(self, data, lease):")
    b = patch(b,"r = self.raw.write(data)",'''r = stream.encoder_guard.write(self.raw.fileno(), data, lease, "video")
            if not r:
                raise RuntimeError("guard rejected synthetic frame")''')
    b = patch(b,'            if cost:\n                time.sleep(cost', '            if cost:\n                cp.mark("heavy",cost)\n                time.sleep(cost')
    compile(b, str(bench), "exec")
    bench.write_text(b)


def execute(case):
    legacy = case in ("repeat", "ticks")
    exact = case.endswith("-exact")
    case = case.removesuffix("-exact")
    profile = "reference" if legacy or case=="guard" else "sync-load" if case=="short" else case
    seconds, _, _, _, startup, _, every, cost, period = CASES[profile]
    # The synthetic generators start before DirectorStream construction,
    # while duration is measured after it. At 122.094 s the next beep can
    # begin during the final render. Exercise that entire pulse and a dark
    # tail. Do not filter a single ID or drain past revocation.
    if period and case != "short" and not exact:
        seconds += 1
    with tempfile.TemporaryDirectory() as tmp:
        if legacy:
            tree = prepare(tmp, False)
            apply(tree, legacy=True)
            instrument(tree, case)
            seconds = 28
            bench = tree/"tools/m0/p1_av_bench.py"
            bench.write_text(patch(bench.read_text(), "chunk_t = next_t",
                "if t_index in (376*n,396*n): time.sleep(.012)\n            chunk_t = next_t"))
        else:
            tree = build(tmp,False,profile)
            camera(tree)
            if case=="guard":
                seconds = 28
                bench = tree/"tools/m0/p1_av_bench.py"
                bench.write_text(patch(bench.read_text(), "chunk_t = next_t",
                    "if t_index in (376*n,396*n): time.sleep(.012)\n            chunk_t = next_t"))
            if case=="short":
                seconds = 24
        cmd = [sys.executable,"tools/m0/p1_av_bench.py","--checkout",str(tree),"--seconds",str(seconds),
               "--warmup","8","--heavy-every",str(every),"--heavy-ms",str(cost),
               "--ffmpeg-delay",str(startup/1000),"--sync-marks",str(period),"--label","ci"]
        p = subprocess.run(cmd,cwd=tree,text=True,capture_output=True,timeout=seconds+180)
        if p.returncode or "Traceback" in p.stderr:
            raise RuntimeError(p.stderr[-1100:] or p.stdout[-400:])
        r = json.loads(p.stdout[p.stdout.index("{"):])
    rows = r["trace"]
    values = [x[3] for x in rows if x[1]=="frame"]
    clock = r["frame_clock"]
    misses = [round(x[0]/1e6,2) for x in rows if x[1]=="miss"]
    h = r["audio_health_whole_run"]
    spread = max(values)-min(values)
    print("EVENT-TRIAL",case,"writer",min(values),max(values),spread,"polls",r["writer_offset_sampled"],
          "speed",r["speed"],"miss_ms",misses,"whole",r.get("whole"),"post",r["output"].get("gap_runs"),
          "resets/drops/resync",clock["resets"],h["mic_chunks_dropped"],h["mixer_resyncs"],flush=True)
    ok = (r["speed"] > .97 and not misses and not clock["resets"] and
          not any(h[k] for k in ("mic_underruns","mixer_resyncs","mic_chunks_dropped"))
          and not r["mic_chunks_dropped"] and (not every or clock["repeated"]>0))
    if legacy:
        return (ok and r["whole"]["starts_ms"]==[0] and r["whole"]["gap_windows_10ms"]==2
                and r["output"]["gap_runs"]==0)
    if case=="guard":
        return (ok and spread<=50 and max(map(abs,values))<=150 and
                r["whole"]["starts_ms"]==[0] and r["whole"]["gap_windows_10ms"]==2 and
                r["output"]["gap_runs"]==0)
    sync = r["output"]["sync"]
    expected = 12 if case=="short" else (62 if exact else 63)
    print("FRESH",case,"heavy",sum(x[1]=="heavy" for x in rows),"clock catchups",clock["repeated"],
          "onsets",len(sync["video_times"]),sync["verdict"],sync.get("estimate_range_ms"),flush=True)
    return (coverage(r,period) and ok and set(range(expected)) <= identify(sync["video_times"],period)
            and (not every or any(x[1]=="heavy" for x in rows))
            and spread<=50 and max(map(abs,values))<=150
            and r["writer_offset_sampled"]["spread_ms"]<=100
            and not r["writer_offset_sampled"]["outside_150"])


if __name__ == "__main__":
    results = {case:execute(case) for case in sys.argv[1:]}
    print("FRESH-GATES",results)
    if not all(results.values()):
        raise SystemExit(1)
