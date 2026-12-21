"""Temporary exact #35 fixture. No host sources, accounts or devices."""
import subprocess
import sys
import tempfile
from tools.integration.clock.privacy import stress
from tools.integration.clock.trial import prepare, patch


def profile(tree):
    stress(tree)
    base = tree/"tools/jetson"
    path = base/"box2_stream.py"
    s = patch(path.read_text(), "        self.schedule, self.auth_policy = schedule, policy",
              """        if hasattr(self, "expiry_log"):
            self.expiry_log.append(("decision", time.monotonic(), decision.mode.value, cur_utc.timestamp()))
        self.schedule, self.auth_policy = schedule, policy""")
    line = "self._decision, self.authorities, self.current_mode = decision, auths, decision.mode"
    s = patch(s, line, line+"""
        if hasattr(self, "expiry_log"):
            self.expiry_log.append(("publish", time.monotonic(), self.current_mode.value, auths.room_audio))""")
    s = patch(s, "mixer.note_authorities(auths)", """mixer.note_authorities(auths)
            if hasattr(self, "expiry_log"):
                self.expiry_log.append(("queue", time.monotonic(), self.current_mode.value, mixer._room_audio_gen))""")
    s = patch(s, "os.write(self.write_fd, out_bytes)", """os.write(self.write_fd, out_bytes)
                    if hasattr(self, "audio_edges"):
                        self.audio_edges.append((time.monotonic(), mic_raw is not None))""")
    path.write_text(s)
    path = base/"tests/test_m5_private_rehearsal.py"
    m = patch(path.read_text(), "        self.write_state(**self.rehearsal_state(minutes=0.05))",
              """        s.expiry_log = []
        grant_state = self.rehearsal_state(minutes=0.05)
        actual = grant_state["private_rehearsal"]["until_epoch"]
        deadline = time.monotonic() + (actual-time.time())
        self.write_state(**grant_state)""")
    m = patch(m, "        stage, expiry = self.aim_times[-2:]", """        stage, expiry = self.aim_times[-2:]
        edges = {k:round((min(t for name,t,mode,_ in s.expiry_log if name==k and mode=="standby"
                              and t>=deadline-.001)-deadline)*1000,2) for k in ("decision","publish","queue")}
        print("PRIVATE-END",stress,inject,edges,"standby_aim",round((expiry-deadline)*1000,2))
        self.assertFalse(s.authorities.session_capture or s.authorities.room_audio or s.authorities.asr)""")
    m += '''

class PublicExpiry(m2.AuthorityIntegrationBase):
    def test_normal(self):
        self.measure(.17, 0)

    def test_delayed(self):
        self.measure(.44, .24)

    def measure(self, phase, stall):
        self.write_state(desired="on",view="stage")
        s = self.start(self.cfg(nightly_live_stage=False))
        self.assertTrue(m2.wait_for(lambda: self.rig.mic_opens and any(r>.5 for r in self.frames_after(0)),6))
        s.expiry_log = []
        s.audio_mixer.audio_edges = []
        self.assertTrue(m2.wait_for(lambda: any(x[0]=="publish" for x in s.expiry_log),2))
        actual = time.time()+phase
        deadline = time.monotonic()+(actual-time.time())
        self.write_state(view_until=actual)
        calls = []
        original = m2.FakeEncoderStdin.write

        def timed(pipe,data):
            mode = s.current_mode.value
            if stall and not any(c[2] for c in calls) and time.monotonic()>=deadline-.11:
                time.sleep(stall)
                delayed = True
            else:
                delayed = False
            n = original(pipe,data)
            calls.append((time.monotonic(),mode,delayed))
            return n

        with mock.patch.object(m2.FakeEncoderStdin,"write",timed):
            self.assertTrue(m2.wait_for(lambda: any(k=="mic" and t>=deadline for k,t in self.rig.terminated),3))
            time.sleep(.5)
        def ms(t):
            return round((t-deadline)*1000,2)
        edges = {k:min(t for name,t,mode,_ in s.expiry_log if name==k and mode=="standby")
                 for k in ("decision","publish","queue")}
        closed = min(t for k,t in self.rig.terminated if k=="mic" and t>=deadline)
        eligible = [t for t,allowed in s.audio_mixer.audio_edges if allowed]
        frames = [t for t,mode,_ in calls if mode=="public_stage"]
        print("PUBLIC-END",phase,stall,{k:ms(t) for k,t in edges.items()},
              "last_stage_write",ms(max(frames)) if frames else None,"last_mic_input_write",
              ms(max(eligible)) if eligible else None,"mic_terminated",ms(closed),
              "gap_ms",round(self.max_gap()*1000,2),"delayed",sum(c[2] for c in calls))
        self.assertTrue(frames)
        self.assertFalse(s.authorities.room_audio or s.authorities.asr or s.authorities.session_capture)
        self.assertLess(closed-deadline,1)
        self.assertLess(self.max_gap(),m2.MAX_GAP_S)
        self.assertTrue(all(t<=edges["publish"] for t in frames))
        if stall:
            self.assertTrue(any(c[2] for c in calls))
'''
    path.write_text(m)
    path = base/"tests/test_m5_capture.py"
    c = patch(path.read_text(),"poll_s=0.2","poll_s=0.5")
    c = patch(c, """        box2_control.mutate_state(self.home.paths, lambda cur: cur["private_rehearsal"].update(
            until_epoch=time.time() + 1.0))""", """        rec = ctl.recorder
        self.assertIsNotNone(rec)
        events = []
        prev = rec.stop
        def timed(*args,**kwargs):
            events.append(time.monotonic())
            result = prev(*args,**kwargs)
            events.append(time.monotonic())
            return result
        rec.stop = timed
        old = ctl._close_session
        def closing(*args,**kwargs):
            events.append(time.monotonic())
            return old(*args,**kwargs)
        ctl._close_session = closing
        actual = time.time()+1.17
        end = time.monotonic()+(actual-time.time())
        box2_control.mutate_state(self.home.paths, lambda cur: cur["private_rehearsal"].update(
            until_epoch=actual))""")
    c = patch(c, '        self.assertIn("private_rehearsal_expired",', '''        print("RECORDER-END close/stop/return", [round((t-end)*1000,2) for t in events])
        self.assertGreaterEqual(len(events),3)
        self.assertFalse(rec.running)
        self.assertIn("private_rehearsal_expired",''')
    path.write_text(c)
    for source in (base/"box2_stream.py",base/"tests/test_m5_private_rehearsal.py",path):
        compile(source.read_text(),str(source),"exec")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        tree = prepare(tmp,True)
        profile(tree)
        subprocess.run([sys.executable,"-m","unittest","tools.jetson.tests.test_m5_private_rehearsal",
                        "tools.jetson.tests.test_m5_capture.CaptureTests.test_grant_expiry_finishes_and_returns_to_standby"],
                       cwd=tree,timeout=180,check=True)
