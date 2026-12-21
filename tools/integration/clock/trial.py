"""Synthetic comparison only. No target, credentials, device input or service operation."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from tools.integration import build
from tools.integration.tests.test_clock_probe import instrument, patch

HERE = Path(__file__).resolve().parent
BEFORE = "2e6049e7788dcb2c9497b7d73c1811cae28e60a6967e0ff40715e60261766117"
AFTER = "0a6b23bfaba77329bdd58a4a4190ebd68ad2b3c0debb7a3862b5a56b4442842c"
# duration, producer phase ms, max jitter ms, seed, encoder start delay ms,
# synthetic pipe service delay every 17 writes ms, heavy cadence, cost ms, mark period s
CASES = {
    "reference": (32, 0, 0, 1, 0, 0, 5, 250, 0),
    "jitter": (40, 7, 5, 41, 40, 12, 7, 225, 0),
    "pressure": (45, 12, 8, 92, 115, 35, 4, 285, 0),
    "extended": (300, 4, 6, 314, 65, 14, 9, 250, 0),
    "sync": (122, 0, 0, 5, 0, 0, 0, 0, 1.937),
    "sync-load": (122, 6, 5, 81, 45, 15, 5, 250, 1.937),
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(tmp, candidate):
    b = build.build_stack(["r1", "r2"], "p1r", Path(tmp))
    pin = json.loads((build.HERE/"EXPECTED.json").read_text())["r1,r2"]["p1r"]
    if (b.commit, b.changed) != (pin["commit"], pin["changed"]):
        raise ValueError("stack drift")
    tree = b.worktree
    path = tree/"tools/jetson/box2_stream.py"
    if digest(path) != BEFORE:
        raise ValueError("source drift")
    if candidate:
        diff = str(HERE/"correction.patch")
        for flags, expected in (([], AFTER), (["-R"], BEFORE), ([], AFTER)):
            subprocess.run(["git", "apply", *flags, diff], cwd=tree, check=True)
            if digest(path) != expected:
                raise ValueError("roundtrip")
    return tree


def probes(tree, case):
    _, phase, jitter, seed, _, delay, _, _, _ = CASES[case]
    instrument(tree, "baseline")
    jetson = tree/"tools/jetson"
    cp = jetson/"clock_probe.py"
    cp.write_text(patch(cp.read_text(), "maxlen=30000", "maxlen=200000"))
    stream = jetson/"box2_stream.py"
    # Only aggregate power from the first synthetic mixer chunk, before AAC.
    s = patch(stream.read_text(), "os.write(self.write_fd, out_bytes)", """if first_write:
                        pcm_start = np.frombuffer(out_bytes, dtype=np.int16).astype(float)
                        cp.mark("pcm", *[float(np.sqrt(np.mean(x*x))) for x in np.split(pcm_start, 5)])
                    os.write(self.write_fd, out_bytes)""")
    stream.write_text(s)
    bench = tree/"tools/m0/p1_av_bench.py"
    b = patch(bench.read_text(), "next_t = time.monotonic()\n        tagged",
              f"import random\n        rng = random.Random({seed})\n        next_t = time.monotonic()+{phase}/1000\n        tagged")
    b = patch(b, "chunk_t = next_t", f"if {jitter}: time.sleep(rng.uniform(0, {jitter}/1000))\n            chunk_t = next_t")
    b = patch(b, "r = self.raw.write(data)", f"""if {delay} and self.n % 17 == 16:
                time.sleep({delay}/1000)
            r = self.raw.write(data)""")
    b = patch(b, 'skip_s=report.get("warmup_media_s", 0.0),', 'skip_s=0.0,')
    b = patch(b, 'report["output"] = probe(out)', '''report["output"] = probe(out)
            import av_sync_probe
            report["starts"] = av_sync_probe._probe_starts(out)''')
    bench.write_text(b)
    for p in (stream, cp, bench):
        compile(p.read_text(), str(p), "exec")


def run(case, candidate):
    seconds, _, _, _, startup, _, every, cost, period = CASES[case]
    with tempfile.TemporaryDirectory() as tmp:
        tree = prepare(tmp, candidate)
        probes(tree, case)
        cmd = [sys.executable, "tools/m0/p1_av_bench.py", "--checkout", str(tree),
               "--seconds", str(seconds), "--warmup", "8", "--heavy-every", str(every),
               "--heavy-ms", str(cost), "--ffmpeg-delay", str(startup/1000), "--sync-marks", str(period)]
        proc = subprocess.run(cmd, cwd=tree, capture_output=True, text=True, timeout=seconds+240)
        if proc.returncode:
            raise RuntimeError(proc.stderr[-500:] or proc.stdout[-500:])
        r = json.loads(proc.stdout[proc.stdout.index("{"):])
    rows = r["trace"]
    if len(rows) >= 200000:
        raise ValueError("overflow")
    boundary, = [x[0] for x in rows if x[1] == "boundary"]
    pcm, = [x[2:] for x in rows if x[1] == "pcm"]
    out = r["output"]
    def bounds(values):
        return [min(values), max(values), max(values)-min(values)]
    def frames(start):
        return bounds([x[3] for x in rows if x[1] == "frame" and x[0] >= start])
    health = r["audio_health_whole_run"]
    stats = dict(case=case, candidate=candidate, speed=r["speed"], starts=r["starts"],
                 initial_rms=[round(v) for v in pcm], misses=sum(x[1]=="miss" for x in rows),
                 health_misses=health["mic_underruns"], drops=health["mic_chunks_dropped"],
                 resets=r["frame_clock"]["resets"], resyncs=health["mixer_resyncs"],
                 pipe_peak=r["stdin_writes"]["worst_ms_whole_run"],
                 measured_from=r["warmup_media_s"]+1, lifetime=frames(0), steady=frames(boundary),
                 polls=bounds([x[3] for x in rows if x[1]=="sample"]))
    if period:
        sync = out["sync"]
        stats["sync"] = {k:v for k,v in sync.items() if k not in ("marks_detail","roi","file")}
    else:
        stats.update(whole=r["whole"], steady_gaps=out["gap_runs"])
    print("CLOCK-RESULT", json.dumps(stats, separators=(",", ":")), flush=True)
    return stats


def main(case):
    # Collect both outcomes even when a reference gate fails. Never relabel a failed reference.
    pair = [run(case, flag) for flag in (False, True)]
    for row in pair:
        failures = []
        if row["speed"] <= .97:
            failures.append("speed")
        for key in ("misses","health_misses","drops","resets","resyncs","steady_gaps"):
            if row.get(key):
                failures.append(key)
        for key in ("lifetime","steady","polls"):
            low, high, spread = row[key]
            if spread > 100 or max(abs(low),abs(high)) > 150:
                failures.append(key)
        if "sync" in row:
            if row["sync"]["verdict"] != "PASS":
                failures.append("sync")
        else:
            if row["whole"]["gap_windows_10ms"] != 2 or row["whole"]["starts_ms"] != [0]:
                failures.append("unexplained-silence")
            if min(row["initial_rms"]) <= 0:
                failures.append("silent-input")
        print("CLOCK-GATES", case, row["candidate"], failures)
        if row["candidate"] and failures:
            raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv[1])
