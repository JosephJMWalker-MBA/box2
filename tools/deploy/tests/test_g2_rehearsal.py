"""Offline installed-layout rehearsal. No CLI target, venue paths or service commands."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from tools.deploy.prepare_box2 import B, TRACKS, baseline, sha, verify_installed

# Dependencies first, stream entry point last. Deliberately exclude install scripts and tests.
TRACK_FILES = {
    "delivery": ("helix", "delivery", "destination", "console", "control", "showstart", "stream"),
    "quality": ("occupancy_policy", "occupancy_detector", "stage_gate", "quality", "stream"),
}


def image(path):
    if path.is_symlink():
        raise ValueError("symlink")
    if not path.exists():
        return None
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError("unexpected file")
    return sha(path.read_bytes()), stat.S_IMODE(st.st_mode)


def inventory(folder):
    return {str(p.relative_to(folder)): image(p) for p in folder.rglob("*") if not p.is_dir()}


def replace(source, dest):
    tmp = dest.with_suffix(".pending")
    with tmp.open("xb") as f:
        f.write(source.read_bytes())
        os.fchmod(f.fileno(), stat.S_IMODE(source.stat().st_mode))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, dest)


def recover(root, before, after, stop_after=None):
    """No partial cleanup on unknown bytes. Inputs are pinned by the test parent."""
    live, backup = root/"home/box2-stream", root/"rollback"
    for name, target in after.items():
        if image(backup/name) != before[name] or image(live/name) not in (before[name], target):
            raise ValueError("drift or damaged rollback")
    restored = 0
    for name in reversed(after):
        if image(live/name) == before[name]:
            continue
        if before[name] is None:
            (live/name).unlink()
        else:
            replace(backup/name, live/name)
        restored += 1
        if restored == stop_after:
            raise InterruptedError("simulated recovery interruption")


# Kill only a disposable Python child, after a real completed file replacement.
# No fault hook or target selection in any production module.
def interrupt(root, order, cut):
    code = """
import os, sys
from pathlib import Path
from tools.deploy.tests.test_g2_rehearsal import replace
root = Path(sys.argv[1])
for name in sys.argv[2:]:
    replace(root/'payload'/name, root/'home/box2-stream'/name)
os._exit(73)
"""
    result = subprocess.run([sys.executable, "-B", "-c", code, str(root), *order[:cut]],
                            cwd=B.REPO, timeout=30)
    if result.returncode != 73:
        raise RuntimeError("fault injection failed")


def fixture(root, track):
    expected = baseline("prod")
    label = TRACKS[track]
    pins = json.loads((B.HERE/"EXPECTED.json").read_text())[label]["prod"]
    b = B.build_stack(label.split(","), "prod", root)
    if b.commit != pins["commit"] or b.changed != pins["changed"]:
        raise ValueError("unpinned payload")
    live = root/"home/box2-stream"
    for name in expected:
        if name.startswith("../"):
            assert name == "../.config/systemd/user/box2-stream.service"
            src = "tools/jetson/box2-stream.service"
        else:
            src = name if name.startswith("stage_director/") else "tools/jetson/" + name
        file = live/name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(subprocess.check_output(["git", "show", b.base_commit + ":" + src], cwd=b.worktree))
        file.chmod(0o755 if name == "box2_stream.py" else 0o644)
    verify_installed(expected, live)
    for name in ("config.json", "ticker.json", "jokes.json", "state.json", "delivery-oauth.json",
                 "sessions/sessions.db", "clips/ring/sample", "music/track", ".backup/previous"):
        file = live/name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(os.urandom(32))
        file.chmod(0o600)
    (live/"INSTALLED_FROM.txt").write_text("fixture from " + b.base_commit)
    backup, payload = root/"rollback", root/"payload"
    backup.mkdir(mode=0o700)
    payload.mkdir(mode=0o700)
    before, after = {}, {}
    for suffix in TRACK_FILES[track]:
        name = "box2_" + suffix + ".py"
        src = b.worktree/"tools/jetson"/name
        if (name in expected) != (image(live/name) is not None):
            raise ValueError("addition collision")
        before[name] = image(live/name)
        if before[name]:
            shutil.copy2(live/name, backup/name)
        shutil.copyfile(src, payload/name)
        (payload/name).chmod(0o755 if suffix == "stream" else 0o644)
        after[name] = image(payload/name)
        if after[name][0] != pins["changed"]["tools/jetson/" + name]:
            raise ValueError("payload mismatch")
    runtime = {Path(p).name for p in pins["changed"] if Path(p).parent == Path("tools/jetson")
               and p.endswith(".py")}
    if set(after) != runtime:
        raise ValueError("unexpected runtime set")
    return live, before, after


class Rehearsal(unittest.TestCase):
    def exercise(self, track):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live, before, after = fixture(root, track)
            original = inventory(root/"home")
            order = list(after)
            for cut in range(len(order)+1):
                with self.subTest(track=track, installed=cut):
                    interrupt(root, order, cut)
                    partial = dict(original)
                    partial.update({"box2-stream/"+n: after[n] for n in order[:cut]})
                    self.assertEqual(inventory(root/"home"), partial)
                    recover(root, before, after)
                    recover(root, before, after)
                    verify_installed(baseline("prod"), live)
                    self.assertEqual(inventory(root/"home"), original)
            # Normal completion and a legitimate post-install owner edit.
            for name in order:
                replace(root/"payload"/name, live/name)
            self.assertEqual(inventory(root/"home"), partial)
            (live/"ticker.json").write_bytes(os.urandom(57))
            original["box2-stream/ticker.json"] = image(live/"ticker.json")
            with self.assertRaises(InterruptedError):
                recover(root, before, after, stop_after=1)
            self.assertEqual(image(live/"box2_stream.py"), before["box2_stream.py"])
            recover(root, before, after)
            self.assertEqual(inventory(root/"home"), original)
            # Unknown addition and damaged backup must each stop the entire restore.
            for name in order:
                replace(root/"payload"/name, live/name)
            addition = next(n for n in order if before[n] is None)
            (live/addition).write_bytes(b"unexpected")
            drift = inventory(root/"home")
            with self.assertRaises(ValueError):
                recover(root, before, after)
            self.assertEqual(inventory(root/"home"), drift)
            replace(root/"payload"/addition, live/addition)
            (root/"rollback/box2_stream.py").write_bytes(b"corrupt")
            drift = inventory(root/"home")
            with self.assertRaises(ValueError):
                recover(root, before, after)
            self.assertEqual(inventory(root/"home"), drift)

    def test_delivery(self):
        self.exercise("delivery")

    def test_quality(self):
        self.exercise("quality")
