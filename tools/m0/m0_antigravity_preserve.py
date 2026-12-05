#!/usr/bin/env python3
"""Preserve the Antigravity workspace without changing it (run by the owner on the Mac).

Creates two folders under the output directory:

  private/    full-fidelity copies to keep on a private disk and NOT share:
              a git bundle of every ref, uncommitted and staged patches, each
              stash as a patch, and a tarball of untracked files. These may
              contain real footage or secrets.
  shareable/  redacted facts that are safe to hand to a reviewer: branch and
              status summary, recent log, stash list, diff statistics, and a
              hash manifest of tools/jetson and stage_director working files
              (feed it to tools/m0/drift_compare.py).

The workspace is only read. Git runs with --no-optional-locks so that even
`git status` does not refresh the index.

    python3 m0_antigravity_preserve.py                      # default workspace path
    python3 m0_antigravity_preserve.py --workspace ~/path/to/box2 --out ~/box2-m0-antigravity
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sanitize import sanitize  # noqa: E402

DEFAULT_WORKSPACE = "~/.gemini/antigravity/scratch/box2"


def git(ws: Path, *args: str, binary: bool = False):
    res = subprocess.run(["git", "--no-optional-locks", "-C", str(ws), *args], capture_output=True,
                         text=not binary, stdin=subprocess.DEVNULL)
    if res.returncode != 0:
        err = res.stderr if not binary else res.stderr.decode(errors="replace")
        raise RuntimeError(f"git {' '.join(args[:2])} failed: {err.strip()[:200]}")
    return res.stdout


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def preserve(ws: Path, out: Path, include_ignored: bool = False) -> dict:
    private = out / "private"
    shareable = out / "shareable"
    private.mkdir(parents=True, exist_ok=False)
    shareable.mkdir(parents=True)
    os.chmod(out, 0o700)
    os.chmod(private, 0o700)
    report: dict = {"workspace": "<workspace>", "errors": []}

    def keep(name, fn):
        try:
            fn()
        except Exception as exc:
            report["errors"].append(f"{name}: {exc}")

    # ---- private, full fidelity ------------------------------------------------
    keep("bundle", lambda: git(ws, "bundle", "create", str(private / "antigravity-all-refs.bundle"), "--all"))
    keep("diff", lambda: (private / "uncommitted.patch").write_bytes(git(ws, "diff", "--binary", binary=True)))
    keep("diff-cached", lambda: (private / "staged.patch").write_bytes(git(ws, "diff", "--cached", "--binary", binary=True)))

    def stashes():
        lines = [ln for ln in git(ws, "stash", "list").splitlines() if ln.strip()]
        for i, _ in enumerate(lines):
            (private / f"stash-{i}.patch").write_bytes(
                git(ws, "stash", "show", "-p", "--binary", "--include-untracked", f"stash@{{{i}}}", binary=True))
        report["stash_count"] = len(lines)
    keep("stashes", stashes)

    def untracked():
        raw = git(ws, "ls-files", "--others", "--exclude-standard", "-z")
        names = [n for n in raw.split("\0") if n]
        report["untracked_count"] = len(names)
        with tarfile.open(private / "untracked-files.tar.gz", "w:gz") as tar:
            for n in names:
                tar.add(ws / n, arcname=n)
        ign = git(ws, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z")
        ignored = [n for n in ign.split("\0") if n]
        report["ignored_entries"] = len(ignored)
        (private / "ignored-entries.txt").write_text("\n".join(ignored) + "\n")
        if include_ignored:
            with tarfile.open(private / "ignored-files.tar.gz", "w:gz") as tar:
                for n in ignored:
                    tar.add(ws / n, arcname=n)
    keep("untracked", untracked)

    # ---- shareable, redacted ----------------------------------------------------
    def facts():
        parts = [
            "$ git status --porcelain=v1 -b\n" + git(ws, "status", "--porcelain=v1", "-b"),
            "$ git log --oneline --decorate -20\n" + git(ws, "log", "--oneline", "--decorate", "-20"),
            "$ git stash list\n" + git(ws, "stash", "list"),
            "$ git diff --stat\n" + git(ws, "diff", "--stat"),
            "$ git diff --cached --stat\n" + git(ws, "diff", "--cached", "--stat"),
            "$ git rev-parse HEAD\n" + git(ws, "rev-parse", "HEAD"),
            "$ git branch -vv\n" + git(ws, "branch", "-vv"),
        ]
        (shareable / "workspace_state.txt").write_text(sanitize("\n".join(parts)))
    keep("facts", facts)

    def manifest():
        lines = ["# Working-tree hashes (including uncommitted edits), repository-relative paths"]
        for top in ("tools/jetson", "stage_director"):
            base = ws / top
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                if p.is_file() and "__pycache__" not in p.parts and (
                        p.suffix == ".py" or p.name.endswith(".example") or p.name == "jokes.json"):
                    lines.append(f"{sha256_file(p)}  {p.relative_to(ws).as_posix()}")
        (shareable / "worktree_sha256.txt").write_text("\n".join(lines) + "\n")
        report["hashed_files"] = len(lines) - 1
    keep("manifest", manifest)

    summary = "\n".join(f"{k}: {v}" for k, v in report.items())
    (shareable / "SUMMARY.txt").write_text(sanitize(summary) + "\n")
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workspace", default=DEFAULT_WORKSPACE)
    ap.add_argument("--out", help="output folder (default ~/box2-m0-antigravity-<UTC>)")
    ap.add_argument("--include-ignored", action="store_true",
                    help="also archive git-ignored files (may include config.json secrets and large media)")
    args = ap.parse_args(argv)
    ws = Path(args.workspace).expanduser()
    if not (ws / ".git").exists():
        print(f"Not a git workspace: {ws}", file=sys.stderr)
        return 2
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out).expanduser() if args.out else Path.home() / f"box2-m0-antigravity-{stamp}"
    report = preserve(ws, out, include_ignored=args.include_ignored)
    print(f"Preserved to {out}")
    print("  private/   keep on a private disk; do not upload or share")
    print("  shareable/ redacted; safe to share for review")
    if report["errors"]:
        print("Some steps reported errors (see shareable/SUMMARY.txt).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
