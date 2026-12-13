"""Box2 programmable ticker: kinds of lines, rotation, evergreen fallback, and a compiler for the deployed ticker.

Storage is the dev branch's owner-message format (``box2_presentation.MessageStore``, ``messages.json``, mode
600), so the Director Console's "Ticker lines" and ``box2-stream message`` can work on the same file once the
dev branch is deployed. Until then the CLI keeps it in ``~/box2-programming/messages.json``, outside the
broadcast service's folder (the guarded installer checks that folder). This module adds *kinds* as extra keys
that older readers ignore (an older reader shows every active line once per cycle):

=============  ==========================================================================================
kind           rule
=============  ==========================================================================================
evergreen      Box 2 and Canton Refinery lines with no expiry. Always in rotation; the fallback when nothing
               scheduled is active.
announcement   A scheduled line: it must expire (at most 90 days).
promo          A rotating promotional line: it must expire; ``PROMOS_PER_CYCLE`` of the active promos run per
               cycle, rotating.
sponsor        A sponsorship line (Yurrmom.com): inserted every ``every`` lines.
performer      A performer's name, social handles and next appearance, only with a consent reference (the
               performer opted in and the owner approved), and it must expire.
=============  ==========================================================================================

Programming lines ("TONIGHT 9:15 PM: YURRMOM ROASTS") come from the program schedule, and "NOW: ..." only
from the engine's real state. A line can be scoped to program segments (``program_segments``): it runs
only while one of them is on air.

The compiler (``apply``) writes the composed lines into the deployed ticker's ``ticker.json`` ``messages``
(ab97b31, c74ccbb and the P1 revision read it within 2 s; no restart). It changes nothing else in that file,
refuses a damaged file, keeps a backup of every version it replaces, and refuses while a guarded install
has recorded the owner files (an install in progress), because the installer checks those files did not
change between its preserve and install steps.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

try:
    import box2_presentation
except ImportError:  # pragma: no cover
    from tools.jetson import box2_presentation  # type: ignore

from . import text as T

HOUSE, LIVE, BETWEEN = box2_presentation.HOUSE, box2_presentation.LIVE, box2_presentation.BETWEEN
PHASES = box2_presentation.PHASES
KINDS = ("evergreen", "announcement", "promo", "sponsor", "performer")
EXPIRING = ("announcement", "promo", "performer")
MAX_DAYS = 90
PROMOS_PER_CYCLE = 2
ROTATE_S = 600.0                  # the promo rotation moves on every 10 minutes
DEFAULT_SPONSOR_EVERY = 5
MAX_LINES = 24
FALLBACK = ("BOX 2 | CANTON REFINERY",)
INSTALL_RECORDS = ("box2-p1-install", "box2-showstart-install", "box2-p1r-install")
INSTALL_BUSY = ("preserved", "staged", "installed", "restart_failed", "inconsistent")
BACKUP_KEEP = 20


class TickerError(T.ContentError):
    pass


# ------------------------------------------------------------------------------------------- the store
class TickerStore(box2_presentation.MessageStore):
    """messages.json with kinds. Every row keeps the MessageStore keys, so older readers still work."""

    def add_entry(self, kind: str, text: str, *, phases: Sequence[str] = PHASES, start: Optional[float] = None,
                  end: Optional[float] = None, order: Optional[int] = None, program_segments: Sequence[str] = (),
                  every: Optional[int] = None, consent_ref: str = "", created_by: str = "owner",
                  now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        if kind not in KINDS:
            raise TickerError(f"kind must be one of {', '.join(KINDS)}")
        clean = T.line(text, f"{kind} line", link_domains=self.link_domains)
        phases = tuple(dict.fromkeys(phases))
        if not phases or any(p not in PHASES for p in phases):
            raise TickerError(f"phases are {', '.join(PHASES)}")
        if kind == "evergreen" and end is not None:
            raise TickerError("an evergreen line has no expiry (use announcement for a dated line)")
        if kind in EXPIRING and end is None:
            raise TickerError(f"{'an' if kind[0] in 'aeiou' else 'a'} {kind} line must expire (--until or --hours)")
        if end is not None:
            if end <= (start if start is not None else now):
                raise TickerError("the line would end before it starts")
            if end - now > MAX_DAYS * 86400.0:
                raise TickerError(f"at most {MAX_DAYS} days ahead")
        if kind == "performer" and not T.line(consent_ref or "-", "consent").strip("-"):
            raise TickerError("a performer line needs --consent (the performer's opt-in and your approval)")
        if every is not None and (kind != "sponsor" or not 2 <= int(every) <= 20):
            raise TickerError("--every is for sponsor lines: 2 to 20")
        segs = [str(s) for s in dict.fromkeys(program_segments)][:8]
        rows = self.load()
        mid = 1 + max([int(r["id"]) for r in rows if str(r.get("id", "")).isdigit()] or [0])
        row = {"id": str(mid), "text": clean, "phases": list(phases), "start_epoch": start, "end_epoch": end,
               "order": int(order) if order is not None else 10 * mid, "created_by": created_by,
               "created_epoch": round(now, 3), "kind": kind}
        if segs:
            row["program_segments"] = segs
        if kind == "sponsor":
            row["every"] = int(every or DEFAULT_SPONSOR_EVERY)
        if kind == "performer":
            row["consent_ref"] = T.line(consent_ref, "consent", max_len=80)
        rows.append(row)
        self._save(rows)
        return row

    def expire(self, mid: str, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        rows = self.load()
        for r in rows:
            if str(r["id"]) == str(mid):
                if r.get("kind") == "evergreen":
                    raise TickerError("an evergreen line is removed, not expired")
                r["end_epoch"] = round(now, 3)
                self._save(rows)
                return True
        return False


def performer_text(name: Any, handles: Sequence[Tuple[str, str]] = (), next_show: Any = "") -> str:
    """'Catch NAME (@x on Instagram) next: Fri Dec 19 at Box 2'. Only what the performer opted in to."""
    who = T.line(name, "performer name", max_len=40)
    hs = [T.handle(p, h, "handle") for p, h in handles][:2]
    nxt = T.optional_line(next_show, "next appearance", max_len=60)
    out = f"{who}" + (f" ({', '.join(hs)})" if hs else "")
    out = (f"Catch {out} next: {nxt}" if nxt else f"Thanks {out}!")
    return T.line(out, "performer line")


# ----------------------------------------------------------------------------------------- composition
@dataclass
class TickerContext:
    phase: str = HOUSE
    program_segment: Optional[str] = None         # the engine's real segment on air (None: none)
    now_title: str = ""                            # its title, for the "NOW:" line (engine state only)
    profile: Optional[str] = None
    guide: List[str] = field(default_factory=list)          # schedule.guide_lines (upcoming, house-safe)
    performer_lines: List[str] = field(default_factory=list)  # box2_promo lines (website opt-in), if any


def kind_of(row: Dict[str, Any]) -> str:
    """A row written by the existing console or ``box2-stream message`` has no kind: with an expiry it is an
    announcement, without one an evergreen line (exactly how those tools present it today)."""
    k = row.get("kind")
    if k is None:
        return "evergreen" if row.get("end_epoch") is None else "announcement"
    return str(k)


def _active_rows(rows: Sequence[Dict[str, Any]], now: float, ctx: TickerContext) -> List[Dict[str, Any]]:
    out = []
    for r in sorted(rows, key=lambda r: (int(r.get("order", 0) or 0), str(r.get("id")))):
        if ctx.phase not in (r.get("phases") or ()):
            continue
        if r.get("segments"):                                   # house-layout scoping (box2_layouts rule)
            continue
        segs = r.get("program_segments")
        if segs and ctx.program_segment not in segs:
            continue
        scope = r.get("profiles")
        if scope and (ctx.profile or "standup") not in scope:
            continue
        if r.get("start_epoch") is not None and now < float(r["start_epoch"]):
            continue
        if r.get("end_epoch") is not None and now >= float(r["end_epoch"]):
            continue
        kind = kind_of(r)
        if kind not in KINDS or (kind in EXPIRING and r.get("end_epoch") is None):
            continue                                            # a hand-edited row cannot bypass expiry
        if kind == "performer" and not r.get("consent_ref"):
            continue
        try:                                                    # stored text is checked again
            r = dict(r, text=T.line(r.get("text", ""), "stored line"))
        except T.ContentError:
            continue
        out.append(dict(r, kind=kind))
    return out


def compose(rows: Sequence[Dict[str, Any]], now: float, ctx: TickerContext, max_lines: int = MAX_LINES) -> List[str]:
    """The ticker's lines at ``now``: programming first, then the rotation (evergreen, announcements, the
    promos of this cycle, performer lines), with sponsor lines every N. Never empty."""
    act = _active_rows(rows, now, ctx)
    by = {k: [r for r in act if r["kind"] == k] for k in KINDS}
    lead: List[str] = []
    if ctx.program_segment and ctx.now_title:
        lead.append(T.line(f"NOW: {ctx.now_title.upper()}", "now line"))
    lead.extend(ctx.guide)
    promos = by["promo"]
    cycle = int(now // ROTATE_S)
    if promos:
        k = min(PROMOS_PER_CYCLE, len(promos))
        start = (cycle * k) % len(promos)
        promos = [promos[(start + i) % len(promos)] for i in range(k)]
    body = [r["text"] for r in by["announcement"]] + [r["text"] for r in promos] \
        + [r["text"] for r in by["performer"]] + list(ctx.performer_lines) + [r["text"] for r in by["evergreen"]]
    if not body:
        body = list(FALLBACK)
    sponsors = by["sponsor"]
    out: List[str] = []
    if sponsors:
        every = min(int(s.get("every", DEFAULT_SPONSOR_EVERY)) for s in sponsors)
        sp = 0
        for i, t in enumerate(body):
            if i % every == 0:
                out.append(sponsors[(cycle + sp) % len(sponsors)]["text"])
                sp += 1
            out.append(t)
    else:
        out = body
    sponsor_texts = {s["text"] for s in sponsors}
    seen, final = set(), []
    for t in lead + out:
        if t in sponsor_texts:                   # a sponsor line repeats by design (every N lines)
            if not final or final[-1] != t:
                final.append(t)
        elif t not in seen:
            seen.add(t)
            final.append(t)
    return final[:max_lines] or list(FALLBACK)


# ---------------------------------------------------------------------------- compiler for ticker.json
def legacy_lines(rows: Sequence[Dict[str, Any]], now: float, guide: Sequence[str] = ()) -> List[str]:
    """The lines for the deployed ticker, which shows the same ticker in every mode. So only house lines
    (safe in standby and private alike), upcoming programming only, and no "NOW" line."""
    return compose(rows, now, TickerContext(phase=HOUSE, guide=list(guide)))


def install_busy(home: Path) -> List[str]:
    """Guarded installs whose records say the owner files are being held (preserve .. install)."""
    busy = []
    for d in INSTALL_RECORDS:
        p = home / d / "checkpoints.jsonl"
        if not p.exists():
            continue
        state = "new"
        try:
            for ln in p.read_text().splitlines():
                if ln.strip():
                    state = json.loads(ln).get("state") or state
        except (OSError, ValueError, AttributeError):
            state = "inconsistent"
        if state in INSTALL_BUSY:
            busy.append(f"{d}: {state}")
    return busy


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class ApplyResult:
    changed: bool
    lines: List[str]
    before_sha256: str
    after_sha256: str
    backup: Optional[str] = None


def apply_legacy(ticker_path: Path, lines: Sequence[str], backup_dir: Path, home: Path, dry_run: bool = False,
                 now: Optional[float] = None) -> ApplyResult:
    """Write ``lines`` as ticker.json ``messages``; every other key and the file mode are kept."""
    now = time.time() if now is None else now
    busy = install_busy(home)
    if busy:
        raise TickerError("a guarded install holds the owner files (" + "; ".join(busy)
                          + "): the ticker is not changed until it is installed or rolled back")
    try:
        raw = ticker_path.read_bytes()
    except FileNotFoundError:
        raise TickerError(f"{ticker_path} does not exist: nothing changed") from None
    try:
        data = json.loads(raw)
    except ValueError:
        raise TickerError(f"{ticker_path} is not valid JSON: nothing changed (it is never rewritten from scratch)") from None
    if not isinstance(data, dict):
        raise TickerError(f"{ticker_path} is not a JSON object: nothing changed")
    lines = [T.line(x, "compiled line", allow_live_claim=False) for x in lines]
    if not lines:
        raise TickerError("no lines to write: nothing changed")
    if data.get("messages") == lines:
        return ApplyResult(False, list(lines), _sha(raw), _sha(raw))
    new = dict(data)
    new["messages"] = list(lines)
    body = (json.dumps(new, indent=1) + "\n").encode()
    if dry_run:
        return ApplyResult(True, list(lines), _sha(raw), _sha(body))
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now)) + f"-{_sha(raw)[:8]}"
    bk = backup_dir / f"ticker-{stamp}.json"
    fd = os.open(bk, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw)
    mode = ticker_path.stat().st_mode & 0o777
    tmp = ticker_path.with_name(f".{ticker_path.name}.programming.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, ticker_path)
    for old in sorted(backup_dir.glob("ticker-*.json"))[:-BACKUP_KEEP]:
        old.unlink()
    return ApplyResult(True, list(lines), _sha(raw), _sha(body), str(bk))


def restore_legacy(ticker_path: Path, backup_dir: Path, home: Path) -> str:
    """Put back the newest backup's ``messages`` (the other keys stay as they are now)."""
    busy = install_busy(home)
    if busy:
        raise TickerError("a guarded install holds the owner files (" + "; ".join(busy) + "): nothing changed")
    backups = sorted(backup_dir.glob("ticker-*.json"))
    if not backups:
        raise TickerError("no ticker backup to restore")
    try:
        old = json.loads(backups[-1].read_bytes())
        msgs = old.get("messages") if isinstance(old, dict) else None
    except ValueError:
        msgs = None
    if not isinstance(msgs, list) or not all(isinstance(m, str) for m in msgs):
        raise TickerError(f"{backups[-1].name} has no usable messages: nothing changed")
    data = json.loads(ticker_path.read_bytes())
    if not isinstance(data, dict):
        raise TickerError(f"{ticker_path} is not a JSON object: nothing changed")
    data["messages"] = msgs
    mode = ticker_path.stat().st_mode & 0o777
    tmp = ticker_path.with_name(f".{ticker_path.name}.programming.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps(data, indent=1) + "\n")
    os.replace(tmp, ticker_path)
    backups[-1].rename(backups[-1].with_suffix(".restored"))
    return backups[-1].name


# ------------------------------------------------------------------------------------------------- CLI
# ---------------------------------------------------------------------------------------- the proposal
PROPOSAL = Path(__file__).resolve().parent / "content" / "ticker_proposal.json"
PROPOSAL_FORMAT = "box2-ticker-proposal"


@dataclass(frozen=True)
class Proposed:
    key: str
    kind: str
    text: str
    basis: str
    confirm: Tuple[str, ...]
    every: Optional[int] = None


def load_proposal(path: Path = PROPOSAL) -> Tuple[List[Proposed], Dict[str, str]]:
    """The proposed lines (each checked by the ticker's own rules) and the deferred ones (key -> until)."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        raise TickerError("the proposal file is missing or not valid JSON") from None
    if not isinstance(data, dict) or data.get("format") != PROPOSAL_FORMAT or data.get("version") != 1:
        raise TickerError(f"not a {PROPOSAL_FORMAT} version 1 file")
    lines, keys = [], set()
    for raw in data.get("lines") or []:
        key = str(raw.get("key", ""))
        if not key or key in keys:
            raise TickerError("proposal: every line has its own key")
        keys.add(key)
        kind = str(raw.get("kind", ""))
        if kind not in ("evergreen", "sponsor"):
            raise TickerError(f"proposal {key}: only evergreen and sponsor lines are proposed (no expiry to choose)")
        confirm = tuple(str(c) for c in raw.get("confirm") or [])
        lines.append(Proposed(key, kind, T.line(raw.get("text"), f"proposal {key}"), str(raw.get("basis", "")),
                              confirm, int(raw["every"]) if kind == "sponsor" and raw.get("every") else None))
    deferred = {str(d.get("key")): str(d.get("until", "")) for d in data.get("deferred") or []}
    if keys & set(deferred):
        raise TickerError("proposal: a key is both proposed and deferred")
    return lines, deferred


def adopt(store: TickerStore, keys: Sequence[str], path: Path = PROPOSAL,
          now: Optional[float] = None) -> List[Tuple[str, str]]:
    """Add the named proposed lines to the store (the owner's approval). A key already adopted is skipped.
    Returns (key, outcome) pairs. A deferred or unknown key refuses the whole call."""
    lines, deferred = load_proposal(path)
    by_key = {p.key: p for p in lines}
    for k in keys:
        if k in deferred:
            raise TickerError(f"{k} is deferred until {deferred[k]}: it is not proposed yet")
        if k not in by_key:
            raise TickerError(f"{k} is not a proposed line")
    done = {str(r.get("proposal_key")) for r in store.load() if r.get("proposal_key")}
    out = []
    for k in dict.fromkeys(keys):
        if k in done:
            out.append((k, "already adopted"))
            continue
        p = by_key[k]
        row = store.add_entry(p.kind, p.text, every=p.every, now=now, created_by="owner (proposal)")
        rows = store.load()
        for r in rows:
            if str(r.get("id")) == str(row["id"]):
                r["proposal_key"] = k
        store._save(rows)
        out.append((k, f"added as line {row['id']}"))
    return out


def _local_epoch(text: str, tz: ZoneInfo) -> float:
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=tz).timestamp()
    except ValueError:
        raise TickerError(f"{text!r}: use \"YYYY-MM-DD HH:MM\" (show-local time)") from None


def _window(args, tz: ZoneInfo, now: float) -> Tuple[Optional[float], Optional[float]]:
    start = _local_epoch(args.start, tz) if getattr(args, "start", None) else None
    end = None
    if getattr(args, "until", None):
        end = _local_epoch(args.until, tz)
    elif getattr(args, "hours", None):
        end = (start or now) + float(args.hours) * 3600.0
    return start, end


def main(argv: Optional[Sequence[str]] = None) -> int:
    home = Path(os.environ.get("BOX2_HOME_DIR", str(Path.home())))
    box2 = home / "box2-stream"
    own = home / "box2-programming"           # the tool's own files: never inside box2-stream (installer checks)
    ap = argparse.ArgumentParser(prog="python3 -m tools.programming.ticker",
                                 description="Box2 programmable ticker (offline tool; writes only the files named)")
    ap.add_argument("--store", default=str(own / "messages.json"))
    ap.add_argument("--schedule", default=str(own / "program_schedule.json"))
    ap.add_argument("--config", default=str(box2 / "config.json"), help="read only: show nights and overrides")
    ap.add_argument("--timezone", default="America/New_York")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for kind in KINDS:
        p = sub.add_parser(kind, help=f"add a {kind} line")
        if kind == "performer":
            p.add_argument("name")
            p.add_argument("--handle", action="append", default=[], metavar="PLATFORM:@NAME")
            p.add_argument("--next", default="", help="next appearance, e.g. 'Fri Dec 19 at Box 2'")
            p.add_argument("--consent", required=True, help="where the performer's opt-in is recorded")
        else:
            p.add_argument("text")
        if kind == "sponsor":
            p.add_argument("--every", type=int, default=DEFAULT_SPONSOR_EVERY)
        p.add_argument("--phase", choices=("all",) + PHASES, default="all")
        p.add_argument("--segment", action="append", default=[], help="only while this program segment is on air")
        p.add_argument("--from", dest="start")
        p.add_argument("--until")
        p.add_argument("--hours", type=float)
        p.add_argument("--order", type=int)
    for name in ("remove", "expire"):
        sub.add_parser(name).add_argument("id")
    pv = sub.add_parser("preview")
    pv.add_argument("--at", help="\"YYYY-MM-DD HH:MM\" show-local (default: now)")
    pv.add_argument("--phase", choices=PHASES, default=HOUSE)
    pv.add_argument("--segment")
    pv.add_argument("--legacy", action="store_true", help="exactly what apply would write")
    ap_apply = sub.add_parser("apply", help="write the lines into the deployed ticker.json messages")
    ap_apply.add_argument("--ticker", default=str(box2 / "ticker.json"))
    ap_apply.add_argument("--dry-run", action="store_true")
    pr = sub.add_parser("proposal", help="show the proposed evergreen lines (reads only)")
    pr.add_argument("--file", default=str(PROPOSAL))
    ad = sub.add_parser("adopt", help="add proposed lines by key: your approval of each line and its facts")
    ad.add_argument("keys", nargs="+")
    ad.add_argument("--file", default=str(PROPOSAL))
    rs = sub.add_parser("restore", help="put back the ticker.json messages from before the last apply")
    rs.add_argument("--ticker", default=str(box2 / "ticker.json"))
    args = ap.parse_args(argv)
    tz = ZoneInfo(args.timezone)
    now = time.time()
    if args.cmd in KINDS + ("remove", "expire", "adopt"):
        Path(args.store).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    store = TickerStore(Path(args.store))
    backups = home / "box2-programming" / "ticker-backups"
    try:
        if args.cmd == "list":
            rows = store.load()
            for r in rows:
                end = r.get("end_epoch")
                state = ("expired" if end is not None and now >= float(end) else
                         "scheduled" if r.get("start_epoch") and now < float(r["start_epoch"]) else "active")
                until = datetime.fromtimestamp(float(end), tz).strftime("%Y-%m-%d %H:%M") if end else "no expiry"
                print(f"{r['id']:>3}  {kind_of(r):<12} {state:<9} {until:<16} "
                      f"{','.join(r.get('phases') or [])}  {r.get('text', '')}")
            if not rows:
                print("no lines yet")
            return 0
        if args.cmd in KINDS:
            start, end = _window(args, tz, now)
            phases = PHASES if args.phase == "all" else (args.phase,)
            if args.cmd == "performer":
                handles = []
                for h in args.handle:
                    plat, _, name = h.partition(":")
                    handles.append((plat, name))
                text = performer_text(args.name, handles, args.next)
            else:
                text = args.text
            row = store.add_entry(args.cmd, text, phases=phases, start=start, end=end, order=args.order,
                                  program_segments=args.segment, every=getattr(args, "every", None),
                                  consent_ref=getattr(args, "consent", ""), now=now)
            print(f"added {row['kind']} line {row['id']}: {row['text']}")
            return 0
        if args.cmd == "proposal":
            lines, deferred = load_proposal(Path(args.file))
            adopted = {str(r.get("proposal_key")) for r in store.load() if r.get("proposal_key")}
            for p in lines:
                mark = "adopted" if p.key in adopted else "proposed"
                print(f"{p.key:<15} {p.kind:<9} {mark:<8} {p.text}")
                for c in p.confirm:
                    print(f"{'':<15} adopting confirms: {c}")
            for k, until in deferred.items():
                print(f"{k:<15} deferred  until {until}")
            return 0
        if args.cmd == "adopt":
            for key, outcome in adopt(store, args.keys, Path(args.file), now):
                print(f"{key}: {outcome}")
            print("nothing is on air until you run: python3 -m tools.programming.ticker apply")
            return 0
        if args.cmd == "remove":
            print("removed" if store.remove(args.id) else "no such line")
            return 0
        if args.cmd == "expire":
            print("expired" if store.expire(args.id, now) else "no such line")
            return 0
        guide = _guide(Path(args.schedule), now, Path(args.config))
        if args.cmd == "preview":
            at = _local_epoch(args.at, tz) if args.at else now
            if args.legacy:
                lines = legacy_lines(store.load(), at, _guide(Path(args.schedule), at, Path(args.config)))
            else:
                lines = compose(store.load(), at, TickerContext(phase=args.phase, program_segment=args.segment,
                                                                guide=_guide(Path(args.schedule), at,
                                                                             Path(args.config))))
            for i, t in enumerate(lines, 1):
                print(f"{i:>2}. {t}")
            return 0
        if args.cmd == "apply":
            res = apply_legacy(Path(args.ticker), legacy_lines(store.load(), now, guide), backups, home,
                               dry_run=args.dry_run, now=now)
            verb = "would write" if args.dry_run and res.changed else "wrote" if res.changed else "unchanged:"
            print(f"{verb} {len(res.lines)} ticker lines into {args.ticker}"
                  + (f" (backup {res.backup})" if res.backup else ""))
            for i, t in enumerate(res.lines, 1):
                print(f"{i:>2}. {t}")
            return 0
        if args.cmd == "restore":
            print(f"restored the messages from {restore_legacy(Path(args.ticker), backups, home)}")
            return 0
    except (T.ContentError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 1


def _guide(path: Path, now: float, config: Optional[Path] = None) -> List[str]:
    if not path.exists():
        return []
    from .schedule import ProgramSchedule
    try:
        show = None
        try:
            from tools.jetson import box2_authority
            cfg = config if config is not None else path.parent / "config.json"
            show = box2_authority.ShowSchedule.from_config(json.loads(cfg.read_text()) if cfg.exists() else {})
        except Exception:
            show = None
        return ProgramSchedule.load(path, show).guide_lines(now)
    except T.ContentError as exc:
        print(f"note: program schedule not used ({exc})", file=sys.stderr)
        return []


if __name__ == "__main__":
    sys.exit(main())
