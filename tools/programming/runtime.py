"""The program command layer: the one writer of the program state, plus the operator CLI.

Every change (a host command, an authorized spoken command, the clock's tick) goes through
``ProgramRuntime.transact`` under an exclusive lock, so the state never forks: read the state, apply,
write it atomically (mode 600), append the records to the night's ledger. Readers (the broadcast renderer,
the performer display) only read ``state.json`` and call ``engine.resolve``; they never write.

Context (the authority kernel's mode and the on-air view) comes from a read-only provider. Unknown or stale
context is treated as "not presentable": nothing can be armed or scheduled and the panel is hidden. The
runtime never changes the kernel, the camera, the microphone, captions or recording.

Layout under ``~/box2-programming`` (``BOX2_PROGRAMMING_DIR`` overrides)::

    state.json            the program state (one writer)
    package -> <folder>   the active verified package (set by ``load``)
    ledger/<night>.jsonl  the program-event ledger
    topics-history.json   Improv Arena topics used recently
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import random
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from tools.program_engine.engine import CommandRefused, Context

from . import engine as E
from . import package as P
from . import schedule as S
from . import text as T
from . import topics as Tp
from .ledger import Ledger

CONTEXT_MAX_AGE_S = 5.0
UNKNOWN = Context("unknown", "unknown")


def default_root() -> Path:
    return Path(os.environ.get("BOX2_PROGRAMMING_DIR", str(Path.home() / "box2-programming")))


def night_of(epoch: float, tz) -> date:
    local = datetime.fromtimestamp(epoch, tz)
    return local.date() - timedelta(days=1) if local.time() < E.NIGHT_SPLIT else local.date()


class FileContext:
    """Reads ``{"mode": ..., "view": ..., "t": epoch}`` written by the integration layer. Missing, malformed
    or older than ``max_age_s``: UNKNOWN (fail closed)."""

    def __init__(self, path: Path, max_age_s: float = CONTEXT_MAX_AGE_S):
        self.path = Path(path)
        self.max_age_s = max_age_s

    def __call__(self, now: float) -> Context:
        try:
            d = json.loads(self.path.read_text())
            t = float(d["t"])
            mode, view = str(d["mode"]), str(d["view"])
        except (OSError, ValueError, KeyError, TypeError):
            return UNKNOWN
        if not (now - self.max_age_s <= t <= now + 1.0):
            return UNKNOWN
        return Context(mode, view)


class ProgramRuntime:
    def __init__(self, root: Path, context: Callable[[float], Context], schedule: Optional[S.ProgramSchedule] = None,
                 library: Optional[Dict[str, Tp.Topic]] = None):
        self.root = Path(root)
        self.context = context
        self.schedule = schedule
        self.library = library if library is not None else Tp.load_library()
        self.ledger = Ledger(self.root / "ledger")
        self._show: Optional[E.Show] = None
        self._show_key: Optional[Tuple[str, float]] = None

    # ------------------------------------------------------------------------------------- files
    @property
    def state_path(self) -> Path:
        return self.root / "state.json"

    @property
    def package_link(self) -> Path:
        return self.root / "package"

    def _ensure_root(self) -> None:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._ensure_root()
        fd = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def read_state(self) -> Optional[E.State]:
        try:
            s = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return None
        return s if isinstance(s, dict) and s.get("v") == 1 else None

    def _write_state(self, s: E.State) -> None:
        tmp = self.root / ".state.json.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(s, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.state_path)

    # ------------------------------------------------------------------------------------ package
    def show(self) -> E.Show:
        """The active package, verified again whenever its manifest changes (and on first use)."""
        try:
            target = self.package_link.resolve(strict=True)
            key = (str(target), (target / P.MANIFEST).stat().st_mtime)
        except OSError:
            raise CommandRefused("no package loaded: run `load <folder>` first") from None
        if self._show is None or self._show_key != key:
            try:
                self._show = E.Show(P.load(target), self.library)
            except P.PackageError as exc:
                self._show = None
                raise CommandRefused(f"the package is refused: {exc}") from None
            self._show_key = key
        return self._show

    def load_package(self, folder: Path, now: float) -> List[str]:
        """Verify a package and make it the active one. Refused while a program segment is on the panel."""
        pkg = P.load(Path(folder))
        with self._locked():
            s = self.read_state()
            if s and s.get("segment") and not s.get("ended"):
                raise CommandRefused("a program segment is running: end it before loading another package")
            tmp = self.root / ".package.tmp"
            if tmp.is_symlink() or tmp.exists():
                tmp.unlink()
            os.symlink(Path(folder).resolve(), tmp)
            os.replace(tmp, self.package_link)
            self._show = None
            fresh = E.initial_state(pkg.fingerprint[:16])
            fresh["updated"] = round(now, 3)
            self._write_state(fresh)
            self.ledger.append(night_of(now, pkg.tz).isoformat(),
                               [{"t": round(now, 3), "event": "package_loaded", "fingerprint": pkg.fingerprint,
                                 "source": "cli"}], session=self.session(fresh, pkg), package=pkg.id)
        return P.summary_lines(pkg)

    @staticmethod
    def session(state: E.State, pkg: P.Package) -> str:
        return f"{pkg.id}-{state.get('generation', 'x')}"

    # ---------------------------------------------------------------------------------- transact
    def transact(self, fn: Callable[[E.State, E.Show, float, Context], Tuple[E.State, List[E.Record]]],
                 now: Optional[float] = None) -> Tuple[E.State, List[E.Record]]:
        now = time.time() if now is None else now
        with self._locked():
            show = self.show()
            s = self.read_state() or E.initial_state(show.fingerprint[:16])
            ctx = self.context(now)
            new, recs = fn(s, show, now, ctx)
            if new is not s:
                self._write_state(new)
            if recs:
                self.ledger.append(night_of(now, show.package.tz).isoformat(), recs,
                                   session=self.session(new, show.package), package=show.package.id)
            return new, recs

    def command(self, cmd: str, arg: Any = None, source: str = "cli", now: Optional[float] = None):
        def fn(s, show, t, ctx):
            if cmd == "start":
                spec = arg if isinstance(arg, dict) else {"segment": arg}
                seg = show.package.segments.get(str(spec.get("segment")))
                if seg is not None and seg.format == "improv" and not spec.get("topics"):
                    spec = dict(spec, **self._draw(seg, spec.get("count"), spec.get("seed")))
                return E.apply(s, show, cmd, t, ctx, source=source, arg=spec)
            return E.apply(s, show, cmd, t, ctx, source=source, arg=arg)
        new, recs = self.transact(fn, now)
        if cmd == "start" and (new.get("run") or {}).get("topics"):
            Tp.update_history(self.root / "topics-history.json", new["run"]["topics"])
        return new, recs

    def _draw(self, seg: P.Segment, count: Optional[int], seed: Optional[int]) -> Dict[str, Any]:
        n = int(count or seg.topics or Tp.DEFAULT_TOPICS)
        seed = int(seed) if seed is not None else random.SystemRandom().randrange(1, 2 ** 31)
        recent = Tp.read_history(self.root / "topics-history.json")
        return {"topics": Tp.draw(self.library, n, seed, recent, seg.tags or None), "seed": seed}

    def tick(self, now: Optional[float] = None):
        def fn(s, show, t, ctx):
            steps: List[E.Step] = []
            if self.schedule is not None:
                steps = E.schedule_steps(show, self.schedule.occurrences(show.package.date))
            return E.tick(s, show, t, ctx, steps)
        return self.transact(fn, now)

    def highlight(self, note: str = "", source: str = "host", now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        with self._locked():
            show = self.show()
            s = self.read_state() or E.initial_state(show.fingerprint[:16])
            return self.ledger.highlight(night_of(now, show.package.tz).isoformat(), now, note=note, source=source,
                                         session=self.session(s, show.package), package=show.package.id)

    def status(self, now: Optional[float] = None) -> List[str]:
        now = time.time() if now is None else now
        show = self.show()
        s = self.read_state() or E.initial_state(show.fingerprint[:16])
        ctx = self.context(now)
        return [f"context: mode {ctx.mode}, view {ctx.view} ({'presentable' if ctx.presentable else 'not presentable'})"] \
            + E.status_lines(s, show, now)


# -------------------------------------------------------------------------------------------------- CLI
def _arg(cmd: str, rest: Sequence[str]) -> Any:
    if cmd == "arm":
        return int(rest[0]) if rest else None
    if cmd in ("goto", "score"):
        if not rest:
            raise CommandRefused(f"{cmd}: a number is needed")
        return int(rest[0])
    if cmd == "start":
        if not rest:
            raise CommandRefused("start: name a segment")
        spec: Dict[str, Any] = {"segment": rest[0]}
        for r in rest[1:]:
            k, _, v = r.partition("=")
            if k in ("number", "count", "seed") and v.lstrip("-").isdigit():
                spec[k] = int(v)
            else:
                raise CommandRefused(f"start: unknown option {r!r} (number=N, count=N, seed=N)")
        return spec
    return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.runtime",
                                 description="Box2 program engine: offline command layer (writes only its own folder)")
    ap.add_argument("--root", default=str(default_root()))
    ap.add_argument("--context-file", help="kernel context JSON (default: <root>/context.json); stale = not presentable")
    ap.add_argument("--schedule", help="program_schedule.json")
    ap.add_argument("cmd", choices=("load", "status", "tick", "highlight") + E.COMMANDS)
    ap.add_argument("rest", nargs="*")
    a = ap.parse_args(argv)
    root = Path(a.root)
    sched = S.ProgramSchedule.load(Path(a.schedule)) if a.schedule else None
    rt = ProgramRuntime(root, FileContext(Path(a.context_file) if a.context_file else root / "context.json"), sched)
    try:
        if a.cmd == "load":
            if not a.rest:
                raise CommandRefused("load: the package folder")
            for ln in rt.load_package(Path(a.rest[0]), time.time()):
                print(ln)
            return 0
        if a.cmd == "status":
            print("\n".join(rt.status()))
            return 0
        if a.cmd == "tick":
            _, recs = rt.tick()
            print(f"{len(recs)} record(s)")
            return 0
        if a.cmd == "highlight":
            rec = rt.highlight(" ".join(a.rest))
            print(f"highlight at {datetime.fromtimestamp(rec['t']).strftime('%H:%M:%S')}")
            return 0
        rt.command(a.cmd, _arg(a.cmd, a.rest))
        print("\n".join(rt.status()))
        return 0
    except (CommandRefused, T.ContentError, ValueError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
