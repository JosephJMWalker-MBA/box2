"""H1 remedy: neutralize the installer's unguarded ``ROLLBACK.sh`` files, reversibly.

Every run of ``install_service.sh`` (including those the guarded ``p1_install.py`` makes) leaves
``~/box2-stream/.backup/<UTC time>/ROLLBACK.sh``. That script has no time guard, does not verify what it copies
and does not restore ``INSTALLED_FROM.txt``. The installer is part of the pinned hotfix and is not changed; the
guarded rollback (``p1_install.py rollback --target ...``) never runs these scripts: it restores from its own
verified copies.

``scan`` (read-only) lists them. ``quarantine`` keeps each original byte for byte as ``ROLLBACK.sh.unguarded``
(read-only) and puts a small ``ROLLBACK.sh`` in its place that refuses and names the guarded command, with a
record ``ROLLBACK.sh.h1.json`` of the original's hash and mode. ``restore`` undoes exactly that, after checking
both files are still what it wrote. Nothing else in the backup folders is touched.

``quarantine`` and ``restore`` run only outside 20:30-02:30 New York on a network-synchronized clock, and only
with ``--yes``. Run them when no guarded install is in progress (before CP0, or after CP9 or a rollback), and
again after each accepted install, because the installer writes a new unguarded script every time.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from .window import guard_message

MARKER = "# BOX2-H1-GUARD-STUB"
STUB = f"""#!/usr/bin/env bash
{MARKER}
# This backup's original ROLLBACK.sh has no time guard and does not verify what it restores. It is kept,
# unchanged and read-only, as ROLLBACK.sh.unguarded beside this file. Use the guarded rollback instead:
#   python3 ~/box2-p1/tools/deploy/p1_install.py rollback --target <the target you installed>
echo "Refused (hazard H1): use the guarded rollback: python3 ~/box2-p1/tools/deploy/p1_install.py rollback --target <target>" >&2
exit 64
"""
STUB_SHA = hashlib.sha256(STUB.encode()).hexdigest()
SAVED = "ROLLBACK.sh.unguarded"
RECORD = "ROLLBACK.sh.h1.json"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scan(box2: Path) -> List[Dict[str, str]]:
    out = []
    base = box2 / ".backup"
    if not base.is_dir():
        return out
    for d in sorted(p for p in base.iterdir() if p.is_dir() and not p.is_symlink()):
        script, saved, record = d / "ROLLBACK.sh", d / SAVED, d / RECORD
        if script.is_symlink() or saved.is_symlink() or record.is_symlink():
            out.append({"folder": d.name, "state": "odd", "detail": "a symbolic link; left alone"})
            continue
        if not script.exists() and not saved.exists():
            continue
        if script.is_file() and sha(script) == STUB_SHA:
            ok = saved.is_file() and record.is_file()
            out.append({"folder": d.name, "state": "neutralized" if ok else "odd",
                        "detail": "" if ok else "the stub is there but its saved original or record is missing"})
        elif script.is_file() and not saved.exists():
            out.append({"folder": d.name, "state": "unguarded", "detail": sha(script)[:12]})
        else:
            out.append({"folder": d.name, "state": "odd", "detail": "unexpected files; left alone"})
    return out


def quarantine(box2: Path, now: Callable[[], float] = lambda: datetime.now(timezone.utc).timestamp()) -> List[str]:
    """All or nothing: every unguarded script is neutralized, or none is (what was done is undone)."""
    todo = [r for r in scan(box2) if r["state"] == "unguarded"]
    done: List[Path] = []
    try:
        for r in todo:
            d = box2 / ".backup" / r["folder"]
            script = d / "ROLLBACK.sh"
            st = script.stat()
            rec = {"format": "box2-h1-quarantine", "version": 1, "original_sha256": sha(script),
                   "original_mode": oct(st.st_mode & 0o7777), "stub_sha256": STUB_SHA,
                   "quarantined": datetime.fromtimestamp(now(), timezone.utc).isoformat(timespec="seconds")}
            os.link(script, d / SAVED)                    # same bytes, same mtime; fails if the name exists
            fd = os.open(d / RECORD, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump(rec, fh, indent=1)
                fh.write("\n")
            tmp = d / ".ROLLBACK.sh.stub.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
            with os.fdopen(fd, "w") as fh:
                fh.write(STUB)
            os.replace(tmp, script)                       # the original survives as the hard link
            os.chmod(d / SAVED, 0o400)
            done.append(d)
    except OSError:
        for d in done + ([box2 / ".backup" / todo[len(done)]["folder"]] if len(done) < len(todo) else []):
            _undo(d, strict=False)
        raise
    return [d.name for d in done]


def _undo(d: Path, strict: bool = True) -> None:
    """Put the original back. ``strict``: only if both files are exactly what ``quarantine`` wrote."""
    script, saved, record = d / "ROLLBACK.sh", d / SAVED, d / RECORD
    rec = None
    try:
        rec = json.loads(record.read_text())
    except (OSError, ValueError):
        if strict:
            raise OSError(f"{d.name}: the quarantine record cannot be read; left alone") from None
    if strict:
        if sha(saved) != rec["original_sha256"]:
            raise OSError(f"{d.name}: the saved original changed; left alone")
        if script.exists() and sha(script) != STUB_SHA:
            raise OSError(f"{d.name}: ROLLBACK.sh is not the stub this tool wrote; left alone")
    if saved.exists():
        if script.exists() and os.path.samefile(saved, script):
            saved.unlink()                                # interrupted before the stub went in
        else:
            os.replace(saved, script)
        if rec:
            os.chmod(script, int(rec["original_mode"], 8))
    (d / ".ROLLBACK.sh.stub.tmp").unlink(missing_ok=True)
    record.unlink(missing_ok=True)


def restore(box2: Path) -> List[str]:
    rows = [r for r in scan(box2) if r["state"] == "neutralized"]
    for r in rows:                                        # check everything before changing anything
        d = box2 / ".backup" / r["folder"]
        rec = json.loads((d / RECORD).read_text())
        if sha(d / SAVED) != rec.get("original_sha256"):
            raise OSError(f"{d.name}: the saved original changed; nothing was restored")
    for r in rows:
        _undo(box2 / ".backup" / r["folder"])
    return [r["folder"] for r in rows]


def main(argv: Optional[Sequence[str]] = None, *, now: Optional[Callable[[], float]] = None,
         synced: Optional[Callable[[], Optional[str]]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.hazards.legacy_rollback", description=__doc__.splitlines()[0])
    ap.add_argument("--box2", default=str(Path.home() / "box2-stream"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan", help="list the installer's rollback scripts (changes nothing)")
    for name in ("quarantine", "restore"):
        p = sub.add_parser(name)
        p.add_argument("--yes", action="store_true", help="really change the backup folders")
    a = ap.parse_args(argv)
    box2 = Path(a.box2)
    rows = scan(box2)
    if a.cmd == "scan":
        for r in rows:
            print(f"{r['state']:<12} {r['folder']}  {r['detail']}")
        n = sum(1 for r in rows if r["state"] == "unguarded")
        print(f"{n} unguarded, {sum(1 for r in rows if r['state'] == 'neutralized')} neutralized, "
              f"{sum(1 for r in rows if r['state'] == 'odd')} left alone")
        return 1 if n else 0
    problem = guard_message(now=now, synced=synced)
    if problem:
        print(f"REFUSED: {problem}. Nothing was changed.", file=sys.stderr)
        return 3
    if not a.yes:
        print("REFUSED: add --yes to change the backup folders. Nothing was changed.", file=sys.stderr)
        return 3
    try:
        changed = quarantine(box2) if a.cmd == "quarantine" else restore(box2)
    except (OSError, ValueError, KeyError) as exc:
        print(f"FAIL: {exc}. What this run changed was undone.", file=sys.stderr)
        return 2
    print(f"{a.cmd}: {len(changed)} folder(s): {', '.join(changed) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
