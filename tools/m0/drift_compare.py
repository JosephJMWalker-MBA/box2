#!/usr/bin/env python3
"""Compare deployed file hashes (from m0_capture.py) with a repository ref.

Read-only: uses ``git ls-tree`` and ``git cat-file`` against the local clone.

    python3 tools/m0/drift_compare.py --deployed deployed_sha256.txt --ref origin/feature/stage-director-antigravity-kickoff

Exit status: 0 when every deployed file matches the ref, 1 when anything
differs or exists only on the device, 2 on usage errors.
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

DEPLOYABLE_PREFIXES = ("tools/jetson/", "stage_director/")


def parse_manifest(text: str) -> dict[str, str]:
    """Parse ``<sha256>  <path>[  [note]]`` lines; later duplicates win."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2 or len(parts[0]) != 64:
            continue
        out[parts[1]] = parts[0].lower()
    return out


def _deployable(path: str) -> bool:
    if path.startswith("stage_director/"):
        return path.endswith(".py")
    if path.startswith("tools/jetson/") and path.count("/") == 2:
        name = path.rsplit("/", 1)[1]
        return name.endswith(".py") or name.endswith(".example") or name == "jokes.json"
    return False


def repo_hashes(ref: str, repo: Path) -> dict[str, str]:
    names = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(repo), "ls-tree", "-r", "--name-only", ref, "--", *DEPLOYABLE_PREFIXES],
        capture_output=True, text=True, check=True).stdout.split("\n")
    out = {}
    for name in filter(None, names):
        if not _deployable(name):
            continue
        blob = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), "cat-file", "blob", f"{ref}:{name}"],
                              capture_output=True, check=True).stdout
        out[name] = hashlib.sha256(blob).hexdigest()
    return out


def compare(deployed: dict[str, str], repo: dict[str, str]) -> dict[str, list[str]]:
    result = {"identical": [], "differs": [], "deployed_only": [], "repo_only": []}
    for path, digest in sorted(deployed.items()):
        if path not in repo:
            result["deployed_only"].append(path)
        elif repo[path] == digest:
            result["identical"].append(path)
        else:
            result["differs"].append(path)
    result["repo_only"] = sorted(p for p in repo if p not in deployed)
    return result


def render(result: dict[str, list[str]], ref: str) -> str:
    lines = [f"# Drift report against `{ref}`", ""]
    lines.append("| Category | Count |")
    lines.append("| --- | --- |")
    for key in ("identical", "differs", "deployed_only", "repo_only"):
        lines.append(f"| {key} | {len(result[key])} |")
    for key, title in (("differs", "Differs from the ref (deployed bytes not in Git at this ref)"),
                       ("deployed_only", "On the device only (not in Git at this ref)"),
                       ("repo_only", "In Git only (not found on the device; informational)")):
        if result[key]:
            lines += ["", f"## {title}", *[f"- `{p}`" for p in result[key]]]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--deployed", required=True, help="deployed_sha256.txt from m0_capture.py")
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--out", help="write the markdown report here as well")
    args = ap.parse_args(argv)
    try:
        deployed = parse_manifest(Path(args.deployed).read_text())
        repo = repo_hashes(args.ref, Path(args.repo))
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"drift_compare: {exc}", file=sys.stderr)
        return 2
    result = compare(deployed, repo)
    report = render(result, args.ref)
    print(report, end="")
    if args.out:
        Path(args.out).write_text(report)
    return 1 if (result["differs"] or result["deployed_only"]) else 0


if __name__ == "__main__":
    sys.exit(main())
