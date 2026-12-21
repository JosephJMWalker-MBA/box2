"""Replay #33 M5 against the synthetic pinned service in a throwaway checkout."""
import subprocess
import sys
import tempfile
from tools.integration.clock.trial import HERE, patch, prepare


def stress(tree):
    path = "tools/jetson/tests/test_m5_private_rehearsal.py"
    source = (HERE.parents[2]/path).read_text()
    source = patch(source, "    def _transition(self, inject):", '''
    def test_poll_latency(self):
        self._transition(False, "_poll_authority")

    def test_render_latency(self):
        self._transition(False, "_render_private_canvas")

    def test_pipe_latency(self):
        self._transition(False, "write")

    def test_expiry_latency(self):
        self._transition(False, "expiry")

    def _transition(self, inject, stress=None):
        injected = []
        armed = []''')
    source = patch(source, '                    if inject and name == "write"', '''                    if armed and not injected:
                        active = self.aims[-1:] == ["stage"]
                        if (stress == name and active) or (
                                stress == "expiry" and name == "_poll_authority" and active
                                and start >= armed[0]+2.85):
                            injected.append(start)
                            time.sleep(0.24)
                    if inject and name == "write"''')
    source = patch(source, "        t_start = time.monotonic()", """        t_start = time.monotonic()
        armed.append(t_start)""")
    source = patch(source, '        stage, expiry = self.aim_times[-2:]', '''        stage, expiry = self.aim_times[-2:]
        if stress:
            self.assertEqual(len(injected), 1)
            self.assertFalse(s.authorities.session_capture)
            self.assertFalse(s.authorities.asr)
            with self.rig.lock:
                private = [red for t,red in self.rig.frames if stage < t < expiry]
            self.assertTrue(private and all(red < .01 for red in private))
            print("CLOCK-PRIVACY", stress, round((injected[0]-t_start)*1000),
                  round((expiry-t_start)*1000), round((right-left)*1000, 2), len(private))''')
    compile(source, path, "exec")
    (tree/path).write_text(source)


if __name__ == "__main__":
    for candidate in (False, True):
        print("CLOCK-PRIVACY candidate", candidate, flush=True)
        with tempfile.TemporaryDirectory() as tmp:
            tree = prepare(tmp, candidate)
            stress(tree)
            subprocess.run([sys.executable, "-m", "unittest", "tools.jetson.tests.test_m5_private_rehearsal",
                            "tools.jetson.tests.test_m2_authority_integration"], cwd=tree, check=True, timeout=360)
            if candidate:
                subprocess.run([sys.executable, "-m", "unittest", "tools.jetson.tests.test_p1_frame_clock",
                                "tools.jetson.tests.test_p1_revision"], cwd=tree, check=True, timeout=300)
