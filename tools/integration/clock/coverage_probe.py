"""Offline, synthetic only. Use the frozen #35 payload, bench and onset thresholds."""
import json
import subprocess
import sys
import tempfile

from tools.integration.clock.trial import CASES, prepare, probes, patch, instrument


def trace_edges(tree):
    bench = tree/"tools/m0/p1_av_bench.py"
    b = patch(bench.read_text(), "frame[box] = 255 if in_mark(seen) else 0", """frame[box] = 255 if in_mark(seen) else 0
                cp.mark("draw", seen-sync_t0, int(in_mark(seen)), cost)""")
    b = patch(b, "chunk = np.repeat(mono", """if sync_period and gate.any():
                cp.mark("tone", round((tt[gate.argmax()]-sync_t0)/sync_period))
            chunk = np.repeat(mono""")
    b = patch(b, "r = self.raw.write(data)", """r = self.raw.write(data)
            if sync_period:
                # Sample the white box within the actual payload after successful submission.
                center = (int(args.out_h*.40)*args.out_w + int(args.out_w*.11))*3
                cp.mark("sent", self.n, int(data[center] > 127))""")
    # Include writes through teardown when attributing the final partial period.
    b = patch(b, '    (work / "bench_report.json").write_text',
              '    report["trace"] = list(cp.events.copy())\n    (work / "bench_report.json").write_text')
    bench.write_text(b)
    probe = tree/"tools/m0/av_sync_probe.py"
    p = patch(probe.read_text(), "    for v in v_on:", """    # Independent fixed-level audit. Do not feed it back to the normal detector.
    fixed = [t for (s,x),(t,y) in zip(vid,vid[1:]) if x < 128 <= y]
    for v in v_on:""")
    p = patch(p, 'result.update({"file": path.name, "roi": list(roi),',
              'result.update(dict(fixed=fixed, audio_times=a_on, video_times=v_on))\n    result.update({"file": path.name, "roi": list(roi),')
    probe.write_text(p)
    for file in (bench,probe):
        compile(file.read_text(), str(file), "exec")


def identify(times, period):
    # Anchor the media grid at the bench's first scheduled mark. No best-match shifting.
    events = [round((t-2)/period) for t in times]
    if len(set(events)) != len(events) or any(abs(t-2-i*period) >= period/3 for i,t in zip(events,times)):
        raise ValueError("ambiguous onset IDs")
    return set(events)


def coverage(r, period):
    rows = r["trace"]
    sync = r["output"]["sync"]
    draws = [(t,white,cost) for _,kind,*args in rows if kind=="draw" for t,white,cost in [args]]
    tones = {x[2] for x in rows if x[1]=="tone"}
    rendered = {round(t/period) for t,white,_ in draws if white}
    sent = [x[2]/10 for x in rows if x[1]=="sent" and x[3]]
    written = identify([t for i,t in enumerate(sent) if not i or t-sent[i-1]>.5], period)
    decoded, detected, audio = [identify(sync[k],period) for k in ("fixed","video_times","audio_times")]
    missed = audio - rendered
    reasons = {}
    for i in sorted(missed):
        before = [d for d in draws if d[0] < i*period]
        following = [d for d in draws if d[0] >= i*period]
        if not before or not following:
            reasons[i] = "boundary"
            continue
        t,_,cost = before[-1]
        end = following[0][0]
        if end < i*period+.1:
            reasons[i] = "sampled-but-dark"
        else:
            reasons[i] = [round(1000*(t-i*period)),round(1000*(end-i*period)),cost]
    sets = [tones,audio,rendered,written,decoded,detected]
    detail = dict(counts=list(map(len,sets)),missing=reasons,unpaired_audio=sorted(audio-detected),
                  unpaired_video=sorted(detected-audio),diffs=[sorted(a^b) for a,b in zip(sets,sets[1:])],
                  sync=sync["verdict"],minimum=sync.get("measured_min_ms"),maximum=sync.get("measured_max_ms"))
    print("EVENTS",json.dumps(detail),flush=True)
    return tones == audio == rendered == written == decoded == detected and bool(audio) and sync["verdict"]=="PASS"


def execute(case):
    audio = case in ("repeat","ticks","guard")
    seconds, _, _, _, startup, _, every, cost, period = CASES["reference" if audio else case]
    with tempfile.TemporaryDirectory() as tmp:
        tree = prepare(tmp,case not in ("repeat","ticks"))
        if audio:
            seconds = 28
            instrument(tree,case if case!="guard" else "baseline")
            bench = tree/"tools/m0/p1_av_bench.py"
            # Same bounded delay on each copy at the two historical chunk positions.
            bench.write_text(patch(bench.read_text(),"chunk_t = next_t",
                "if t_index in (376*n,396*n): time.sleep(.012)\n            chunk_t = next_t"))
        else:
            probes(tree,case)
            trace_edges(tree)
        cmd = [sys.executable,"tools/m0/p1_av_bench.py","--checkout",str(tree),"--seconds",str(seconds),
               "--warmup","8","--heavy-every",str(every),"--heavy-ms",str(cost),
               "--ffmpeg-delay",str(startup/1000),"--sync-marks",str(period),"--label","ci"]
        p = subprocess.run(cmd,cwd=tree,text=True,capture_output=True,timeout=seconds+180)
        if p.returncode:
            raise RuntimeError(p.stderr[-500:] or p.stdout[-400:])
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
    if case in ("repeat","ticks"):
        # Characterize negative controls separately. Frozen CI assertions still apply.
        return "control"
    ok = (spread<=50 and max(map(abs,values))<=150 and r["speed"]>.97 and not misses
          and not any((clock["resets"],h["mic_chunks_dropped"],h["mic_underruns"],h["mixer_resyncs"]))
          and (not every or clock["repeated"]>0))
    if audio:
        return ok and r["output"]["gap_runs"]==0 and r["whole"]["starts_ms"]==[0] and r["whole"]["gap_windows_10ms"]==2
    return coverage(r,period) and ok


if __name__=="__main__":
    cases = {"audio":["repeat","ticks","guard"],"visual":["sync","sync-load"]}[sys.argv[1]]
    results = {k:execute(k) for k in cases}
    print("EVENT-GATES",results)
    if False in results.values():
        raise SystemExit(1)
