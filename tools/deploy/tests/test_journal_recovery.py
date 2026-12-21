"""Crash matrix for isolated G2 fixtures only. No executable install or service entry point."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.deploy.tests.test_g2_rehearsal import (
    B, baseline, fixture, image, inventory, sha, verify_installed,
)


def durable(folder):
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def crash(cut, here):
    if cut == here:
        os._exit(73)  # disposable child only


def publish(path, data, mode, cut, phase, suffix=""):
    pending = path.with_name(path.name + ("."+suffix if suffix else "") + ".pending")
    with pending.open("xb") as f:
        os.fchmod(f.fileno(), mode)
        split = len(data)//2
        f.write(data[:split])
        f.flush()
        os.fsync(f.fileno())
        crash(cut, phase+"-partial")
        f.write(data[split:])
        f.flush()
        os.fsync(f.fileno())
    durable(path.parent)
    crash(cut, phase+"-pending")
    os.replace(pending, path)
    durable(path.parent)
    crash(cut, phase+"-renamed")


def check(path, allowed):
    value = image(path)
    if value is not None and path.stat().st_uid != os.getuid():
        raise ValueError("owner")
    if value not in allowed:
        raise ValueError("drift")
    return value


def transaction(root, digest, cut, install):
    # External digest binds the complete independent fixture plan, including absence.
    receipt = root/"receipt"
    check(receipt, [(digest, 0o400)])
    data = receipt.read_bytes()
    plan = json.loads(data)
    live = root/"home/box2-stream"
    journal = root/"intent"
    for folder in (root, root/"home", live, root/"rollback", root/"payload"):
        if folder.is_symlink() or not folder.is_dir() or folder.stat().st_uid != os.getuid():
            raise ValueError("unsafe directory")
    active = check(journal, [None, (digest, 0o400)])
    temp = root/"intent.pending"
    pending = []
    if install and (active or image(temp)):
        raise ValueError("existing transaction")
    if image(temp):
        if active:
            raise ValueError("conflicting intent")
        check(temp, [(sha(data[:len(data)//2]), 0o400), (digest, 0o400)])
        pending.append(temp)
    # Validate every path before cleanup. A receipt-specific pending name is reserved
    # exclusively for this transaction, under a single-writer fixture assumption.
    changes = []
    for name, old, new in plan["entries"]:
        before, after = tuple(old) if old else None, tuple(new)
        backup, payload = root/"rollback"/name, root/"payload"/name
        check(backup, [before])
        check(payload, [after])
        dest = live/name
        current = check(dest, [before, after] if active and not install else [before])
        for kind, src, expected in (("put", payload, after), ("undo", backup, before)):
            tmp = live/(name+"."+plan["id"]+"."+kind+".pending")
            if image(tmp):
                if not active or install or not expected or current != (before if kind == "put" else after):
                    raise ValueError("orphan")
                content = src.read_bytes()
                check(tmp, [expected, (sha(content[:len(content)//2]), expected[1])])
                pending.append(tmp)
        if install or current != before:
            changes.append((dest, payload if install else backup, after if install else before))
    if install:
        publish(journal, data, 0o400, cut, "intent")
    for path in pending:
        path.unlink()
        durable(path.parent)
    kind = "put" if install else "undo"
    for dest, src, expected in (changes if install else reversed(changes)):
        if expected:
            phase = kind+"-"+dest.name
            publish(dest, src.read_bytes(), expected[1], cut, phase, plan["id"]+"."+kind)
        else:
            dest.unlink()
            durable(live)
            crash(cut, "undo-unlink")
    if not install and active:
        crash(cut, "before-clear")
        journal.unlink()
        durable(root)
        crash(cut, "after-clear")


def child(root, digest, cut="", install=False):
    code = """from tools.deploy.tests.test_journal_recovery import transaction, Path
import sys
transaction(Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]=='put')
"""
    return subprocess.run([sys.executable, "-B", "-c", code, str(root), digest, cut,
                           "put" if install else "undo"], cwd=B.REPO, timeout=30).returncode


class Recovery(unittest.TestCase):
    def exercise(self, track):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live, before, after = fixture(root, track)
            original = inventory(root/"home")
            nonce = os.urandom(12).hex()
            data = json.dumps(dict(id=nonce, entries=[[n, before[n], after[n]] for n in after])).encode()
            receipt = root/"receipt"
            receipt.write_bytes(data)
            receipt.chmod(0o400)
            digest = sha(data)
            ticker = live/"ticker.json"

            def verify():
                self.assertEqual(child(root, digest), 0)
                self.assertEqual(child(root, digest), 0)
                verify_installed(baseline("prod"), live)
                self.assertEqual(inventory(root/"home"), original)
                self.assertFalse((root/"intent").exists() or (root/"intent.pending").exists())

            stages = ("-partial", "-pending", "-renamed")
            for phase in ["intent"] + ["put-"+n for n in after]:
                for stage in stages:
                    with self.subTest(track=track, cut=phase+stage):
                        self.assertEqual(child(root, digest, phase+stage, True), 73)
                        ticker.write_bytes(os.urandom(47))
                        original["box2-stream/ticker.json"] = image(ticker)
                        verify()
            for cut in ["undo-box2_stream.py"+s for s in stages]+["undo-unlink", "before-clear", "after-clear"]:
                with self.subTest(track=track, reverse=cut):
                    self.assertEqual(child(root, digest, install=True), 0)
                    self.assertEqual(child(root, digest, cut), 73)
                    verify()

            self.assertEqual(child(root, digest, "put-box2_stream.py-pending", True), 73)
            tmpfile = live/("box2_stream.py."+nonce+".put.pending")
            valid = tmpfile.read_bytes()
            for bad in ("torn-journal", "missing", "untrusted", "foreign", "symlink", "hardlink"):
                journal = root/"intent"
                if bad == "torn-journal":
                    journal.chmod(0o600)
                    journal.write_bytes(data[:5])
                    journal.chmod(0o400)
                elif bad == "missing":
                    journal.unlink()
                elif bad == "untrusted":
                    receipt.chmod(0o600)
                elif bad == "foreign":
                    tmpfile.write_bytes(b"unknown")
                else:
                    tmpfile.unlink()
                    if bad == "symlink":
                        tmpfile.symlink_to(ticker)
                    else:
                        os.link(ticker, tmpfile)
                with self.assertRaises(ValueError):
                    transaction(root, digest, "", False)
                self.assertTrue(tmpfile.exists())
                if bad in ("symlink", "hardlink"):
                    tmpfile.unlink()
                tmpfile.write_bytes(valid)
                tmpfile.chmod(0o755)
                journal.unlink(missing_ok=True)
                journal.write_bytes(data)
                journal.chmod(0o400)
                receipt.chmod(0o400)
                self.assertEqual(image(ticker), original["box2-stream/ticker.json"])
                self.assertEqual(image(live/next(iter(after))), after[next(iter(after))])
            verify()

    def test_delivery(self):
        self.exercise("delivery")

    def test_quality(self):
        self.exercise("quality")
