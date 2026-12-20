"""Offline only. Rebuild one guarded candidate and prove that its inverse restores every tracked file."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from tools.integration import build as B
from tools.deploy.p1_install import TARGETS

TRACKS = {"delivery": "d1", "quality": "r2,q1", "ticker": "t1"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def baseline(base):
    target = TARGETS["show-start" if base == "prod" else "p1r"]
    manifest = target.after
    raw = (B.REPO / manifest.rel).read_bytes()
    bundle = (B.REPO / target.bundle_rel).read_bytes()
    if sha(raw) != manifest.sha256 or sha(bundle) != target.bundle_sha256:
        raise ValueError("base material does not match guarded installer")
    rows = [line.split() for line in raw.decode().splitlines() if line.strip() and not line.startswith("#")]
    result = {name:digest for digest,name in rows}
    if len(result) != manifest.count or target.commit != B.BASES[base]["commit"]:
        raise ValueError("wrong installed base")
    return result


def verify_installed(expected, folder):
    """Read only manifest-listed code, never copy the venue's settings, keys or recordings."""
    for name,digest in expected.items():
        f = folder/name
        if f.is_symlink() or not f.is_file() or sha(f.read_bytes()) != digest:
            raise ValueError("installed files differ from the named base")


def stage(track, base, out, installed=None):
    name = TRACKS[track]
    expected = baseline(base)
    pins = json.loads((B.HERE/"EXPECTED.json").read_text())[name][base]
    if installed:
        verify_installed(expected, installed)
    out = out.absolute()
    if out.exists() or out.is_symlink() or not out.parent.is_dir():
        raise ValueError("choose an unused child of an existing output folder")
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=out.parent) as scratch:
        b = B.build_stack(name.split(","),base,Path(tmp),tests="candidate")
        if not b.tests_ok or b.changed != pins["changed"] or b.commit != pins["commit"]:
            raise ValueError("candidate tests or pinned replay failed")
        if any(not p.startswith("tools/jetson/") or not p.endswith((".py",".sh")) for p in b.changed):
            raise ValueError("unexpected candidate content")
        root = Path(scratch)
        B.export(b,root)
        rollback = root/"restore-source.patch"
        rollback.write_bytes(subprocess.check_output(["git","diff","--binary",b.commit,b.base_commit],
                                                      cwd=b.worktree))
        # Apply the reverse only inside the throw-away build and compare Git trees, including file modes.
        B._git(b.worktree,"apply","--index",str(rollback))
        if B._git(b.worktree,"write-tree") != B._git(b.worktree,"rev-parse",b.base_commit+"^{tree}"):
            raise ValueError("inverse replay mismatch")
        receipt = dict(track=track,base=b.base_commit,commit=b.commit,base_checked=bool(installed),
                       tests="candidate",inverse_verified=True,installed=False,
                       artifacts={p.name:sha(p.read_bytes()) for p in root.iterdir()})
        (root/"receipt.json").write_text(json.dumps(receipt,indent=2,sort_keys=True)+"\n")
        if installed:
            verify_installed(expected, installed)
        # Never replace a previous checkpoint.
        out.mkdir(mode=0o700)
        for p in root.iterdir():
            with p.open("rb") as src,(out/p.name).open("xb") as dest:
                shutil.copyfileobj(src,dest)
    return receipt


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("track",choices=TRACKS)
    ap.add_argument("--base",choices=B.BASES,required=True)
    ap.add_argument("--installed",type=Path,help="optional read-only installed manifest comparison")
    ap.add_argument("--out",type=Path,required=True)
    args = ap.parse_args()
    os.umask(0o077)
    try:
        result = stage(args.track,args.base,args.out,args.installed)
    except (OSError, ValueError, B.BuildError, subprocess.SubprocessError):
        ap.exit(2,"Preparation refused. Check base, destination, tests and replay. Nothing installed.\n")
    print(result["commit"],"candidate tested, inverse verified, no live changes")


if __name__ == "__main__":
    main()
