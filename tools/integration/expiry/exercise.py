"""Build the exact disposable parent, then exercise only the expiry delta."""
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile

from tools.integration.clock import expiry_probe
from tools.integration.clock.trial import prepare, patch, instrument

HERE = Path(__file__).resolve().parent
AUDIO = 'os.write(self.write_fd, out_bytes)'
VIDEO = 'self.proc.stdin.write(payload)'


def build(tmp,profile,case=None):
    tree = prepare(tmp,True)
    base = tree/"tools/jetson"
    subprocess.run(["git","apply",str(HERE/"guard.patch")],cwd=tree,check=True)
    from tools.integration.fresh import apply
    apply(tree)
    shutil.copyfile(HERE/"box2_expiry.py",base/"box2_expiry.py")
    shutil.copyfile(HERE/"checks.py",base/"tests/test_expiry_edges.py")
    shutil.copyfile(HERE/"persisted.py",base/"tests/persisted.py")
    shutil.copyfile(HERE/"faults.py",base/"tests/test_expiry_faults.py")
    stream = base/"box2_stream.py"
    # Give the frozen probes their original injection points, then put the
    # guarded sends back inside the instrumentation before compiling or running.
    code = stream.read_text()
    edge = '''if not self.encoder_guard.write(self.write_fd, out_bytes, audio_lease, "audio"):
                        mic_raw = None'''
    send = 'self._write_video(payload, video_lease)'
    code = patch(code,edge,AUDIO).replace(send,VIDEO)
    stream.write_text(code)
    if profile:
        expiry_probe.profile(tree)
        adapters(base)
    elif case:
        from tools.integration.clock.trial import probes
        probes(tree,case)
    else:
        instrument(tree,"baseline")
    code = patch(stream.read_text(),AUDIO,edge).replace(VIDEO,send)
    if 'os.write(self.write_fd' in code or code.count(send)!=2:
        raise ValueError("unprotected instrumentation")
    stream.write_text(code)
    for path in list(base.glob("box2_*.py"))+list((base/"tests").glob("test_m*.py")):
        compile(path.read_text(),str(path),"exec")
    return tree


def adapters(base):
    p = base/"tests/test_m2_authority_integration.py"
    s = patch(p.read_text(),"    def write(self, data):",'''    def write_checked(self,data,lease):
        self.lease = lease
        return self.write(data)

    def write(self, data):''')
    # The fake sink has no fd. Its atomic commit is the append under rig.lock.
    s = patch(s,"self.rig.frames.append((time.monotonic(), red))",'''lease = getattr(self,"lease",None)
            if lease is not None:
                if lease.valid():
                    lease.last["video"] = time.monotonic()
                else:
                    red = 0.0
                    lease.last["discard"] = time.monotonic()
            self.rig.frames.append((time.monotonic(), red))''')
    p.write_text(s)
    p = base/"tests/test_m5_private_rehearsal.py"
    s = patch(p.read_text(),"        actual = time.time()+phase",'''        lease = s.media_lease
        actual = time.time()+phase''')
    s = patch(s,"        self.assertTrue(frames)",'''        self.assertTrue(frames)
        print("PROTECTED-END", phase, {k:ms(t) for k,t in lease.last.items()}, flush=True)
        self.assertTrue(lease.closed.is_set())
        self.assertLessEqual(lease.end, deadline+.001)
        for name in ("audio","video","read"):
            self.assertLess(lease.last[name], min(deadline,lease.end))
        self.assertFalse(s.audio_mixer._mic_queue)
        if stall:
            self.assertIn("discard",lease.last)''')
    p.write_text(s)
    p = base/"tests/test_m5_capture.py"
    s = patch(p.read_text(),'        print("RECORDER-END close/stop/return",','''        print("PROTECTED-RECORDER", {k:round((t-end)*1000,2) for k,t in rec.lease.last.items()},flush=True)
        self.assertLess(rec.lease.last["record"], min(end,rec.lease.end))
        self.assertTrue(rec.lease.closed.is_set())
        from tools.jetson.tests.persisted import persisted
        persisted(self, rec, end, sid)
        print("RECORDER-END close/stop/return",''')
    p.write_text(s)


def clock(tree):
    cmd = [sys.executable,"tools/m0/p1_av_bench.py","--checkout",str(tree),"--seconds","28",
           "--warmup","8","--heavy-every","5","--heavy-ms","250","--label","ci"]
    proc = subprocess.run(cmd,cwd=tree,text=True,capture_output=True,timeout=120)
    if proc.returncode:
        raise RuntimeError(proc.stderr[-500:] or proc.stdout[-500:])
    report = json.loads(proc.stdout[proc.stdout.index("{"):])
    offsets = [x[3] for x in report["trace"] if x[1]=="frame"]
    h = report["audio_health_whole_run"]
    print("EXPIRY-CLOCK",min(offsets),max(offsets),report["speed"],report["whole"],
          h["mic_underruns"],h["mic_chunks_dropped"],h["mixer_resyncs"],flush=True)
    if (max(offsets)-min(offsets)>50 or max(map(abs,offsets))>150 or report["speed"]<=.97 or
        report["frame_clock"]["resets"] or not report["frame_clock"]["repeated"] or
        any(h[k] for k in ("mic_underruns","mic_chunks_dropped","mixer_resyncs")) or
        report["output"]["gap_runs"] or report["whole"]["gap_windows_10ms"]!=2 or
        report["whole"]["starts_ms"]!=[0]):
        raise ValueError("clock hold")


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        profile = sys.argv[1] in ("edges", "target", "faults")
        tree = build(tmp,profile)
        if sys.argv[1]=="faults":
            subprocess.run([sys.executable, "-m", "unittest", "-v",
                            "tools.jetson.tests.test_expiry_faults",
                            "tools.jetson.tests.test_m5_capture.CaptureTests.test_source_interruption_keeps_the_session_and_resumes"],
                           cwd=tree, timeout=90, check=True)
        elif sys.argv[1]=="target":
            subprocess.run([sys.executable, "-m", "unittest", "-v",
                            "tools.jetson.tests.test_expiry_edges",
                            "tools.jetson.tests.test_m5_capture.CaptureTests.test_grant_expiry_finishes_and_returns_to_standby"],
                           cwd=tree,timeout=90,check=True)
        elif profile:
            subprocess.run([sys.executable,"-m","unittest","-v",
                            "tools.jetson.tests.test_expiry_edges",
                            "tools.jetson.tests.test_m5_private_rehearsal",
                            "tools.jetson.tests.test_m2_authority_integration.RevocationTests",
                            "tools.jetson.tests.test_p1_revision.MicAuthorizationTests",
                            "tools.jetson.tests.test_p1_revision.MicReaderRevocationTests",
                            "tools.jetson.tests.test_p1_revision.MixerLoopCatchUpTests",
                            "tools.jetson.tests.test_m5_capture.CaptureTests.test_grant_expiry_finishes_and_returns_to_standby"],
                           cwd=tree,timeout=200,check=True)
        else:
            clock(tree)
