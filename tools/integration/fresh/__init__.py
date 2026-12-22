"""Small offline deltas over #38, plus the same mic fix on #33 controls."""
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent


def apply(tree, legacy=False):
    for name in ("mic", "frames"):
        if legacy and name == "frames":
            return
        diff = (HERE/(name+".patch")).read_text()
        if legacy:
            # #33 predates the per-tick lease. Keep its original scheduling
            # variants and put the same wait directly before their dequeue.
            diff = diff.replace("                 audio_lease = self.lease_getter()", "                 # Fail-closed: only chunks captured under the current authorization, source and view.")
        subprocess.run(["git", "apply", "-"], input=diff, text=True, check=True, cwd=tree)
