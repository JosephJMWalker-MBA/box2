"""Build and test integration candidates on the pinned production revisions, in throw-away repositories.

    python3 -m tools.integration.build r1 --base prod      # production (show-start c74ccbb)
    python3 -m tools.integration.build r1 --base p1r       # the P1 revision candidate (5feca6f)
    python3 -m tools.integration.build r1 --base p1r --tests full --out DIR
    python3 -m tools.integration.build r1,r2 --base prod   # stacked, one commit each, in that order

Each candidate is a folder here: ``CANDIDATE.json`` (files to add, patches to apply), its new files, its
patches and its tests. The build:

1. clones this repository without a checkout into a temporary folder and fetches the base from its pinned
   bundle (``docs/hotfix/...``, read only);
2. checks the base commit id;
3. adds the files, copies any vendored file from this repository (pinned by its SHA-256, with exact
   one-time edits) and applies the patches (``git apply``; any failure stops the build);
4. commits with a fixed author, date and message, so the candidate commit id is reproducible;
5. runs the candidate's own tests, or the base's whole suite plus them (``--tests full``);
6. with ``--out``: writes the candidate as a patch, a bundle and the SHA-256 of every file it changes.

Nothing here touches the Jetson, this checkout's working tree, or the pinned folders.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent

BASES: Dict[str, Dict[str, str]] = {
    "prod": {"bundle": "docs/hotfix/issue14/issue14-hotfix.bundle", "ref": "refs/heads/i14-hotfix-ab97b31",
             "commit": "c74ccbb9f8e02ee087bfe5c71c14305d806ac9c5", "label": "production (show-start c74ccbb)"},
    "p1r": {"bundle": "docs/hotfix/p1r/p1r-revision.bundle", "ref": "refs/heads/p1r-revision",
            "commit": "5feca6fdc24ee82201aac515e7783862063078f2", "label": "P1 revision candidate (5feca6f)"},
}
FIXED_ENV = {"GIT_AUTHOR_NAME": "Box2 integration candidate", "GIT_AUTHOR_EMAIL": "candidate@box2.invalid",
             "GIT_COMMITTER_NAME": "Box2 integration candidate", "GIT_COMMITTER_EMAIL": "candidate@box2.invalid",
             "GIT_AUTHOR_DATE": "2026-12-13T12:00:00-05:00", "GIT_COMMITTER_DATE": "2026-12-13T12:00:00-05:00"}


class BuildError(Exception):
    pass


@dataclass
class Built:
    candidate: str
    base: str
    base_commit: str
    commit: str
    worktree: Path
    changed: Dict[str, str]          # path -> sha256 after the candidate
    tests: Optional[str] = None      # "candidate" or "full"
    tests_ok: Optional[bool] = None
    tests_tail: str = ""


def _git(cwd: Path, *args: str, env: Optional[Dict[str, str]] = None, check: bool = True) -> str:
    # Only the candidate decides the commit: no system or user git configuration (a user's commit signing, for
    # one, would put a signature in the commit and change its hash on that machine alone).
    r = subprocess.run(["git", "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args], cwd=cwd,
                       capture_output=True, text=True,
                       env=dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, **(env or {})))
    if check and r.returncode != 0:
        raise BuildError(f"git {' '.join(args[:2])} failed: {r.stderr.strip()[-400:]}")
    return r.stdout.strip()


def load_spec(name: str) -> Dict:
    folder = HERE / name
    if not folder.is_dir():                               # "r1" names the folder "r1_program_panel"
        found = sorted(f for f in HERE.glob(f"{name}_*") if (f / "CANDIDATE.json").is_file())
        folder = found[0] if len(found) == 1 else folder
    spec_path = folder / "CANDIDATE.json"
    if not spec_path.is_file():
        raise BuildError(f"unknown candidate {name}")
    spec = json.loads(spec_path.read_text())
    spec["folder"] = folder
    return spec


def _vendor(item: Dict, wt: Path, base: str) -> None:
    """Copy a file from this repository into the candidate, pinned by its hash, with exact one-time edits."""
    src = REPO / item["from"]
    data = src.read_bytes()
    if hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise BuildError(f"{item['from']} changed since the candidate pinned it")
    text = data.decode()
    for old, new in item.get("replace", []):
        if text.count(old) != 1:
            raise BuildError(f"{item['from']}: the text to replace must occur exactly once")
        text = text.replace(old, new)
    target = wt / item["to"]
    if target.exists():
        if target.read_text() == text:              # the same vendored copy from a candidate below: fine
            return
        raise BuildError(f"{item['to']} already exists on {base}: the candidate would overwrite it")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def _apply(name: str, spec: Dict, wt: Path, base: str) -> None:
    folder: Path = spec["folder"]
    for src, dest in spec.get("files", {}).items():
        target = wt / dest
        if target.exists():
            raise BuildError(f"{dest} already exists on {base}: the candidate would overwrite it")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(folder / src, target)
    for item in spec.get("vendored", []):
        _vendor(item, wt, base)
    for patch in spec.get("patches", []):
        p = str(folder / patch)
        _git(wt, "apply", "--check", p)
        _git(wt, "apply", p)
    _git(wt, "add", "-A")
    b = BASES[base]
    msg = f"{spec['title']} (integration candidate {name}, on {b['label']})\n\n{spec['summary']}\n"
    _git(wt, "commit", "-q", "--no-verify", "-m", msg, env=FIXED_ENV)


def build(name: str, base: str, work: Path, tests: Optional[str] = None) -> Built:
    """One candidate on one base."""
    return build_stack([name], base, work, tests)


def build_stack(names: List[str], base: str, work: Path, tests: Optional[str] = None) -> Built:
    """Candidates one on top of another (one commit each), in the order given, on one base."""
    if base not in BASES:
        raise BuildError(f"unknown base {base}")
    if not names or len(set(names)) != len(names):
        raise BuildError("name each candidate once")
    specs = [load_spec(n) for n in names]
    for n, spec in zip(names, specs):
        if base not in spec.get("bases", []):
            raise BuildError(f"{n} is not offered on {base}")
    b = BASES[base]
    label = "+".join(names)
    repo, wt = work / "repo", work / f"{label}-{base}"
    if not repo.exists():
        _git(work, "clone", "-q", "--no-checkout", "--shared", str(REPO), str(repo))
        for x in maintenance_off():
            _git(repo, "config", *x)
    _git(repo, "fetch", "-q", str(REPO / b["bundle"]), f"{b['ref']}:refs/heads/base-{base}")
    got = _git(repo, "rev-parse", f"refs/heads/base-{base}")
    if got != b["commit"]:
        raise BuildError(f"base {base} is {got}, expected {b['commit']}")
    if wt.exists():
        raise BuildError(f"{wt} already exists")
    _git(repo, "worktree", "add", "-q", "--detach", str(wt), b["commit"])
    for n, spec in zip(names, specs):
        _apply(n, spec, wt, base)
    commit = _git(wt, "rev-parse", "HEAD")
    names_changed = _git(wt, "diff", "--name-only", b["commit"], "HEAD").splitlines()
    changed = {n: hashlib.sha256((wt / n).read_bytes()).hexdigest() for n in sorted(names_changed)}
    out = Built(label, base, b["commit"], commit, wt, changed)
    if tests:
        out.tests = tests
        modules = [m for spec in specs for m in spec.get("tests", [])]
        cmd = ([sys.executable, "tools/ci/run_tests.py"] if tests == "full" else
               [sys.executable, "-m", "unittest", *modules])
        r = subprocess.run(cmd, cwd=wt, capture_output=True, text=True, timeout=3600)
        out.tests_ok = r.returncode == 0
        log = (r.stdout + r.stderr).strip()
        # An instrumented timing dump can bury the failed assertion. Retain test names
        # without copying full assertion payloads or raising the output ceiling.
        failures = [line[:180] for line in log.splitlines() if line.startswith(("FAIL: ", "ERROR: "))]
        out.tests_tail = "\n".join([*failures[:8], log[-1500:]])
    return out


def maintenance_off() -> List[List[str]]:
    """Throw-away repositories: no automatic maintenance writing into them while they are deleted."""
    return [["maintenance.auto", "false"], ["gc.auto", "0"], ["fetch.writeCommitGraph", "false"]]


def export(built: Built, out: Path) -> List[Path]:
    out = out.resolve()  # git bundle runs inside the temporary worktree
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{built.candidate}-on-{built.base}"
    patch = out / f"{stem}.patch"
    patch.write_text(_git(built.worktree, "format-patch", "--stdout", f"{built.base_commit}..HEAD") + "\n")
    bundle = out / f"{stem}.bundle"
    _git(built.worktree, "branch", "-f", stem, "HEAD")
    _git(built.worktree, "bundle", "create", str(bundle), stem, f"^{built.base_commit}")
    sums = out / f"{stem}.expected-after.sha256"
    sums.write_text("".join(f"{h}  {p}\n" for p, h in built.changed.items()))
    return [patch, bundle, sums]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.integration.build")
    ap.add_argument("candidate", help="a candidate (r1), or several stacked in order (r1,r2)")
    ap.add_argument("--base", choices=sorted(BASES), required=True)
    ap.add_argument("--tests", choices=("none", "candidate", "full"), default="candidate")
    ap.add_argument("--out", help="write the patch, bundle and checksums here")
    ap.add_argument("--keep", action="store_true", help="keep the throw-away repository")
    a = ap.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="box2-candidate-"))
    try:
        b = build_stack(a.candidate.split(","), a.base, work, None if a.tests == "none" else a.tests)
        print(f"candidate {b.candidate} on {BASES[b.base]['label']}: commit {b.commit}")
        for p, h in b.changed.items():
            print(f"  {h[:16]}  {p}")
        if b.tests:
            print(f"tests ({b.tests}): {'PASS' if b.tests_ok else 'FAIL'}")
            print(b.tests_tail if not b.tests_ok else b.tests_tail.splitlines()[-1])
        if a.out:
            for p in export(b, Path(a.out)):
                print(f"wrote {p}")
        if a.keep:
            print(f"kept {work}")
        return 0 if (b.tests_ok is not False) else 1
    except BuildError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    finally:
        if not a.keep:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
