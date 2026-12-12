#!/usr/bin/env python3
"""Issue #14: read-only, redacted evidence about a scheduled show start (run by the owner).

Run it on the Jetson BEFORE any restart, deployment or fix, so the evidence is preserved as it is:

    python3 i14_incident_capture.py                          # Dec 6 2026, 20:00-22:00 ET (the incident)
    python3 i14_incident_capture.py --date 2026-12-06 --from 20:00 --to 22:00

It writes one folder and one .tar.gz in your home folder (``box2-i14-evidence-<UTC>``):

* ``summary.md``: what the authority did at the scheduled start (on time, late, or never public) with
  timestamps and reason codes; separately, whether the stream was running and switched to the stage view
  (broadcast availability, which the authority alone does not prove); what was requested, what the kernel
  permitted and what the stream reported, and what is still uncertain;
* ``timeline.jsonl``: audit events in the window (mode changes, authority changes, owner commands, session
  events), with names, consent references, titles and notes removed;
* ``state.json`` / ``status.json`` / ``ticker_flags.json`` / ``schedule_config.json``: the fields that decide
  the mode, never credentials, contact details or room media;
* ``journal.txt``: matching stream-service log lines (redacted);
* ``services.txt``, ``clock.txt``, ``deployed_hashes.txt``.

What it never does: start, stop or restart a service; move a camera; touch the NVR, Twitch or the network;
change any BOX 2 file (it reads files and runs a short allowlist of read-only commands); copy recordings,
transcripts, jokes, joke submissions or credentials. Python bytecode is not written next to BOX 2's code.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from m0_capture import run_readonly  # noqa: E402
from sanitize import sanitize  # noqa: E402

TZ = "America/New_York"
SAFE_AUDIT_KEYS = {
    "ts_utc", "ts_local", "event", "mode", "reason", "authorization", "previous", "previous_reason", "view",
    "window", "command", "origin", "operator", "then", "session_id", "ended_session", "changes", "public",
    "minutes", "until_epoch", "kind", "state", "verified", "problems", "latency_s", "deadline_s",
    "window_start", "already", "changed", "verdict", "blockers", "rule", "key", "from", "to",
}
STATE_KEYS = ("desired", "view", "view_until", "private", "manual_set_start_epoch", "nvr_ack_epoch", "set",
              "cadence")
STATUS_KEYS = ("state", "since", "updated", "restarts", "last_error", "operating_mode", "view", "frame", "fps",
               "view_policy", "show", "ptz")
JOURNAL_PATTERNS = ("Authority:", "view transition", "capture:", "problem:", "streaming", "SHOW START",
                    "Show start", "Traceback", "restarting", "ffmpeg exited", "recovered", "rollover",
                    "private rehearsal", "room camera")
PUBLIC_MODES = ("public_stage", "public_rehearsal")
DECIDING_COMMANDS = {"standby", "privacy", "brb", "private", "auto", "done", "stage", "showtime", "on", "off",
                     "test", "finish", "cancel", "restore-standby", "rehearse", "show_start", "show_hold",
                     "show_end", "show_arm"}


def _zone():
    from zoneinfo import ZoneInfo
    return ZoneInfo(TZ)


def local(epoch: Optional[float]) -> Optional[str]:
    if epoch is None:
        return None
    try:
        return datetime.fromtimestamp(float(epoch), timezone.utc).astimezone(_zone()).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return f"unreadable ({epoch!r})"


def read_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def mtime(path: Path) -> Optional[float]:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def parse_ts(entry: Dict[str, Any]) -> Optional[datetime]:
    raw = entry.get("ts_utc")
    try:
        dt = datetime.fromisoformat(str(raw))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def journal_ts(line: str) -> Optional[datetime]:
    """The timestamp journalctl -o short-iso puts first on a line."""
    try:
        dt = datetime.fromisoformat(line.split(" ", 1)[0])
    except (ValueError, IndexError):
        return None
    return dt if dt.tzinfo else None


def authority_at_start(changes: List[Dict[str, Any]], start_u: datetime, grace_min: int = 10) -> Dict[str, Any]:
    """What the authority did at the scheduled start, from mode_change audit rows (any order).

    A change stamped exactly at the start counts as in effect at the start: the kernel decides at the start
    instant, and audit timestamps have one-second resolution."""
    rows = sorted((r for r in changes if parse_ts(r)), key=parse_ts)
    before = [r for r in rows if parse_ts(r) <= start_u]
    after = [r for r in rows if start_u < parse_ts(r) <= start_u + timedelta(minutes=grace_min)]
    in_effect = before[-1] if before else None
    out: Dict[str, Any] = {
        "in_effect_at_start": ({"mode": in_effect.get("mode"), "reason": in_effect.get("reason"),
                                "since_local": in_effect.get("ts_local")} if in_effect else None),
        "changes_after": [{"at_local": r.get("ts_local"), "previous": r.get("previous"), "mode": r.get("mode"),
                           "reason": r.get("reason")} for r in after]}
    if in_effect and in_effect.get("mode") in PUBLIC_MODES:
        public, result = in_effect, "on_time"
    else:
        public = next((r for r in after if r.get("mode") in PUBLIC_MODES), None)
        result = "late" if public else "not_public"
    out["result"] = result
    if public:
        out.update(at_local=public.get("ts_local"), previous=public.get("previous"), mode=public.get("mode"),
                   reason=public.get("reason"), delay_s=round((parse_ts(public) - start_u).total_seconds(), 1))
    return out


def broadcast_at_start(journal_lines: List[str], status: Dict[str, Any], start: datetime,
                       grace_min: int = 10) -> Dict[str, Any]:
    """Whether the stream was running across the start and switched to the stage view (from the journal and
    the stream's own status). Says nothing about what Twitch viewers received."""
    stage = None
    for ln in journal_lines:
        ts = journal_ts(ln)
        if ts and "view transition" in ln and "-> stage" in ln and start - timedelta(seconds=1) <= ts \
                <= start + timedelta(minutes=grace_min):
            stage = ts
            break
    since = None
    try:
        since = datetime.strptime(str(status.get("since")), "%Y-%m-%d %H:%M:%S").replace(tzinfo=start.tzinfo)
    except (TypeError, ValueError):
        pass
    restarts = status.get("restarts")
    running = (status.get("state") == "live" and since is not None and since <= start and restarts == 0)
    return {"stage_view_at_local": stage.isoformat(timespec="seconds") if stage else None,
            "stage_view_delay_s": round((stage - start).total_seconds(), 1) if stage else None,
            "stream_state_now": status.get("state"), "stream_since_local": since.isoformat() if since else None,
            "stream_restarts": restarts, "running_across_start": running,
            "not_measured": ["what Twitch viewers received (the VOD at the start time)",
                             "encoder delivery speed during the show (the P1 capture)"]}


def redact_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in entry.items() if k in SAFE_AUDIT_KEYS}
    dropped = sorted(k for k in entry if k not in SAFE_AUDIT_KEYS)
    if dropped:
        out["_fields_removed"] = dropped
    return json.loads(sanitize(json.dumps(out, default=str)))


def grant_summary(g: Any) -> Any:
    if not isinstance(g, dict):
        return g
    return {"session_id": g.get("session_id"), "started_local": local(g.get("started_epoch")),
            "until_local": local(g.get("until_epoch")), "origin": g.get("origin"),
            "authorized_by_present": bool(g.get("authorized_by")), "consent_ref_present": bool(g.get("consent_ref")),
            "subject_present": bool(g.get("subject"))}


class Capture:
    def __init__(self, args):
        self.args = args
        self.box2 = Path(args.box2_dir).expanduser()
        self.journal_lines: List[str] = []
        day = datetime.strptime(args.date, "%Y-%m-%d").date()
        zone = _zone()
        self.t0 = datetime.combine(day, datetime.strptime(args.start, "%H:%M").time(), zone)
        self.t1 = datetime.combine(day, datetime.strptime(args.end, "%H:%M").time(), zone)
        if self.t1 <= self.t0:
            self.t1 += timedelta(days=1)
        self.show_start = datetime.combine(day, datetime.strptime(args.show_start, "%H:%M").time(), zone)
        self.incident = (datetime.combine(day, datetime.strptime(args.incident, "%H:%M:%S").time(), zone)
                         if args.incident else None)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.out = Path(args.out).expanduser() if args.out else Path.home() / f"box2-i14-evidence-{stamp}"
        self.notes: List[str] = []
        self.facts: Dict[str, Any] = {"captured_utc": stamp, "window_local": [self.t0.isoformat(), self.t1.isoformat()],
                                      "tool": "tools/m0/i14_incident_capture.py", "box2_dir": "~/box2-stream"}

    def write(self, name: str, data: Any) -> None:
        text = data if isinstance(data, str) else json.dumps(data, indent=2, default=str)
        (self.out / name).write_text(sanitize(text if text.endswith("\n") else text + "\n"))

    # -- files that decide the mode ------------------------------------------------------------
    def files(self) -> None:
        now = datetime.now(timezone.utc).timestamp()
        st = read_json(self.box2 / "state.json")
        state = {k: st.get(k) for k in STATE_KEYS if k in st}
        state["view_until_local"] = local(st.get("view_until")) if st.get("view_until") is not None else None
        state["private_rehearsal"] = grant_summary(st.get("private_rehearsal"))
        state["public_recording"] = grant_summary(st.get("public_recording"))
        state["_file_modified_local"] = local(mtime(self.box2 / "state.json"))
        state["_other_keys"] = sorted(k for k in st if k not in STATE_KEYS + ("private_rehearsal", "public_recording"))
        self.facts["state"] = state
        self.write("state.json", state)

        sj = read_json(self.box2 / "status.json")
        status = {k: sj.get(k) for k in STATUS_KEYS if k in sj}
        auth = sj.get("authority") if isinstance(sj.get("authority"), dict) else {}
        status["authority"] = {k: auth.get(k) for k in ("mode", "reason", "authorization", "view", "window",
                                                        "schedule", "nightly_live_stage", "next_live_window_local",
                                                        "on_air", "authorities") if k in auth}
        m = mtime(self.box2 / "status.json")
        status["_file_modified_local"], status["_age_s"] = local(m), (round(now - m, 1) if m else None)
        self.facts["status"] = status
        self.write("status.json", status)

        cap = read_json(self.box2 / "capture_status.json")
        self.write("capture_status.json", {k: cap.get(k) for k in ("updated_epoch", "recording", "session_id",
                                                                    "state", "last_error") if k in cap})

        tk = read_json(self.box2 / "ticker.json")
        ph = tk.get("privacy_placeholder") if isinstance(tk.get("privacy_placeholder"), dict) else {}
        flags = {"privacy_mode": tk.get("privacy_mode"), "privacy_placeholder.enabled": ph.get("enabled"),
                 "privacy_placeholder.badge_label": ph.get("badge_label"), "seasonal_theme": tk.get("seasonal_theme"),
                 "seasonal_theme_until": tk.get("seasonal_theme_until")}
        self.facts["ticker"] = flags
        self.write("ticker_flags.json", flags)

        cfg = read_json(self.box2 / "config.json")
        keep = ("show_schedule", "nightly_live_stage", "show_start_hour", "show_end_hour", "private_rehearsal",
                "stream_mode", "privacy_preset_id", "stage_resting_preset_id", "mute_mic_in_privacy", "show_start")
        sched = {k: cfg.get(k) for k in keep if k in cfg}
        sched["_missing_keys_use_code_defaults"] = [k for k in ("show_schedule", "nightly_live_stage") if k not in cfg]
        self.facts["config"] = sched
        self.write("schedule_config.json", sched)

    # -- audit timeline -------------------------------------------------------------------------
    def audit(self) -> None:
        path = self.box2 / "audit.jsonl"
        rows, before = [], []
        t0u, t1u = self.t0.astimezone(timezone.utc), self.t1.astimezone(timezone.utc)
        day_start = (self.t0 - timedelta(hours=self.args.lookback_hours)).astimezone(timezone.utc)
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    ts = parse_ts(e) if isinstance(e, dict) else None
                    if ts is None:
                        continue
                    if t0u <= ts <= t1u:
                        rows.append(redact_entry(e))
                    elif day_start <= ts < t0u and (e.get("event") in ("mode_change", "service_start",
                                                                       "private_rehearsal_expired")
                                                    or e.get("command") in DECIDING_COMMANDS):
                        before.append(redact_entry(e))
        except OSError as exc:
            self.notes.append(f"audit.jsonl not readable: {type(exc).__name__}")
        self.facts["audit_in_window"] = len(rows)
        self.facts["audit_before_window"] = before[-40:]
        self.write("timeline.jsonl", "\n".join(json.dumps(r) for r in before[-40:] + rows))
        self.rows, self.before = rows, before

    # -- logs and system --------------------------------------------------------------------------
    def journal(self) -> None:
        since = self.t0.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        until = self.t1.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        parts = []
        for unit in ("box2-stream.service", "box2-console.service"):
            raw = run_readonly(["journalctl", "--user", "-u", unit, "--since", since, "--until", until,
                                "-o", "short-iso", "--no-pager"], timeout=60)
            keep = [ln for ln in raw.splitlines() if any(p in ln for p in JOURNAL_PATTERNS) or ln.startswith("[")]
            if unit == "box2-stream.service":
                self.journal_lines = keep
            parts.append(f"=== {unit} ({len(keep)} matching lines of {len(raw.splitlines())})\n" + "\n".join(keep))
        self.write("journal.txt", "\n\n".join(parts))

    def services(self) -> None:
        parts = []
        for unit in ("box2-stream.service", "box2-console.service"):
            parts.append(run_readonly(["systemctl", "--user", "show", unit, "-p",
                                       "ActiveState,SubState,ActiveEnterTimestamp,ExecMainStartTimestamp,NRestarts,"
                                       "InvocationID"]))
        self.write("services.txt", "\n".join(parts))
        self.write("clock.txt", run_readonly(["timedatectl", "show"]) + f"\nlocal now: "
                   f"{datetime.now().astimezone().isoformat()}\nTZ env: {os.environ.get('TZ', '(unset)')}\n")

    def hashes(self) -> None:
        lines = []
        for p in sorted(self.box2.glob("*.py")) + sorted(self.box2.glob("console/*")):
            if p.is_file():
                lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(self.box2)}")
        self.write("deployed_hashes.txt", "\n".join(lines) or "(no program files found)")
        self.facts["deployed_files"] = len(lines)

    # -- what the deployed kernel decides with the captured state ------------------------------
    def replay(self) -> None:
        if not self.incident:
            return
        sys.path.insert(0, str(self.box2))
        try:
            import box2_authority as A  # the deployed copy; pure functions, nothing is written
        except Exception as exc:  # pragma: no cover - depends on the device
            self.notes.append(f"replay not possible: {type(exc).__name__}")
            return
        finally:
            sys.path.pop(0)
        cfg = read_json(self.box2 / "config.json")
        st = read_json(self.box2 / "state.json")
        tk = read_json(self.box2 / "ticker.json")
        at = self.incident.astimezone(timezone.utc)
        d = A.resolve_mode(st, at, A.ShowSchedule.from_config(cfg), A.AuthorityPolicy.from_config(cfg),
                           A.ticker_privacy_forced(tk))
        win = A.ShowSchedule.from_config(cfg).current_window(at)
        self.facts["replay_with_current_state"] = {
            "at_local": self.incident.isoformat(), "mode": d.mode.value, "reason": d.reason,
            "window_open": bool(win), "caveat": "uses state.json as it is NOW; if it changed after the incident, "
                                                "the timeline is the evidence"}

    # -- authority at the start, then broadcast availability (separate questions) ------------------
    def analyse(self) -> List[str]:
        start_u = self.show_start.astimezone(timezone.utc)
        rows = self.before + self.rows
        changes = [r for r in rows if r.get("event") == "mode_change" and parse_ts(r)]
        cmds = [r for r in rows if r.get("command") in DECIDING_COMMANDS or r.get("event") in (
            "private_rehearsal_expired", "service_start")]
        lines = [f"# Issue #14 show-start evidence ({self.show_start.date()})", "",
                 f"Captured {self.facts['captured_utc']} UTC, read-only. Window {self.t0:%H:%M}-{self.t1:%H:%M} ET.", ""]
        a = authority_at_start(changes, start_u)
        self.facts["authority_at_start"] = a
        lines.append(f"## Authority at the scheduled start {self.show_start:%H:%M}")
        ie = a["in_effect_at_start"]
        if a["result"] == "on_time":
            lines.append(f"* **Authority transition: ON TIME.** {a.get('previous')} -> {a['mode']} ({a['reason']}) "
                         f"at {a['at_local']}, {abs(a['delay_s']):.0f} s "
                         f"{'after' if a['delay_s'] > 0 else 'before'} the scheduled start.")
        elif a["result"] == "late":
            lines.append(f"* **Authority transition: LATE.** At the start the mode was {ie and ie['mode']} "
                         f"({ie and ie['reason']}); {a.get('previous')} -> {a['mode']} ({a['reason']}) followed at "
                         f"{a['at_local']}, {a['delay_s']:.0f} s after the start.")
        else:
            if ie:
                lines.append(f"* Mode in effect at the scheduled start {self.show_start:%H:%M}: **{ie['mode']}** "
                             f"({ie['reason']}), since {ie['since_local']}.")
            else:
                lines.append(f"* No mode change was recorded in the {self.args.lookback_hours} h before the start: "
                             "the mode in effect came from the service start or earlier (see services.txt).")
            if a["changes_after"]:
                lines.append("* **Authority transition: NOT PUBLIC.** Mode changes in the 10 minutes after the start, "
                             "none to a public stage mode: " + "; ".join(
                                 f"{c['at_local']} {c['previous']}->{c['mode']} ({c['reason']})" for c in a["changes_after"]))
            else:
                lines.append("* **Authority transition: NOT PUBLIC. No mode change was recorded in the 10 minutes after "
                             "the start.** The authority did not request the public stage (a timer reaching zero is not "
                             "permission to show the room).")
        after_cmds = [r for r in cmds if parse_ts(r) and start_u < parse_ts(r) <= start_u + timedelta(minutes=10)
                      and r.get("event") == "operator_command"]
        if after_cmds:
            followed = [c for c in a["changes_after"]]
            lines.append("* Owner commands in the 10 minutes after the start: " + ", ".join(
                f"{r.get('ts_local')} {r.get('command')}" for r in after_cmds) + (
                "; no mode change followed them." if not followed else "; mode changes in that time are listed above."))

        b = broadcast_at_start(self.journal_lines, self.facts.get("status", {}), self.show_start)
        self.facts["broadcast_at_start"] = b
        lines += ["", "## Broadcast availability (a separate question from authority)"]
        lines.append(f"* Stage view selected: {b['stage_view_at_local'] + ' (journal: view transition to stage)' if b['stage_view_at_local'] else 'no view transition to the stage in the captured journal lines'}.")
        if b["running_across_start"]:
            lines.append(f"* Stream process: live now, running since {b['stream_since_local']} with "
                         f"{b['stream_restarts']} restarts, so it was running across the start.")
        else:
            lines.append(f"* Stream process: state now {b['stream_state_now']}, since {b['stream_since_local']}, "
                         f"restarts {b['stream_restarts']}: running across the start is NOT established.")
        lines.append("* Not measured by this capture: " + "; ".join(b["not_measured"]) + ".")
        blocked = [r for r in self.rows if r.get("event") in ("show_start_blocked", "show_start_not_verified",
                                                              "show_start_verified")]
        for r in blocked:
            lines.append(f"* {r.get('ts_local')} {r.get('event')}: {r.get('mode')} ({r.get('reason')}) "
                         f"{r.get('problems') or ''}")
        lines += ["", "## Owner and service actions that set the mode (most recent last)"]
        for r in cmds[-15:]:
            lines.append(f"* {r.get('ts_local')} {r.get('event')} {r.get('command') or ''} "
                         f"origin={r.get('origin') or '-'} then={r.get('then') or '-'}")
        if not cmds:
            lines.append("* none in the captured period")
        st, sj = self.facts.get("state", {}), self.facts.get("status", {})
        a = sj.get("authority", {})
        lines += ["", "## Requested, permitted, on air (now, at capture time)",
                  f"* state.json: desired={st.get('desired')} view={st.get('view')} "
                  f"view_until={st.get('view_until_local')} private={st.get('private')} "
                  f"private_rehearsal={'yes' if st.get('private_rehearsal') else 'no'} "
                  f"(modified {st.get('_file_modified_local')})",
                  f"* status.json (the stream's own report, {sj.get('_age_s')} s old): state={sj.get('state')} "
                  f"mode={sj.get('operating_mode')} view={sj.get('view')} reason={a.get('reason')}",
                  f"* ticker flags: {self.facts.get('ticker')}",
                  f"* schedule config: {self.facts.get('config')}"]
        if "replay_with_current_state" in self.facts:
            r = self.facts["replay_with_current_state"]
            lines.append(f"* deployed kernel with today's state at {r['at_local']}: {r['mode']} ({r['reason']}); "
                         f"window open: {r['window_open']}. {r['caveat']}.")
        lines += ["", "## Reading this", "",
                  "* `operator_standby`: a standby (standby, finish, cancel, restore-standby, the console's Standby "
                  "or the end of a private rehearsal) was still in force; before the Issue #14 fix it never ended "
                  "on its own.",
                  "* `private_rehearsal_ended`: an ended rehearsal was still in state.json.",
                  "* `ticker_privacy_mode`: the ticker privacy flag was on.",
                  "* `outside_nightly_window` / `nightly_live_stage_disabled`: schedule or configuration.",
                  "* No `mode_change` at all and a stale status: the stream service was not running its loop.",
                  "", "Nothing on this machine was changed by this capture."]
        if self.notes:
            lines += ["", "## Capture notes"] + [f"* {n}" for n in self.notes]
        return lines

    def run(self) -> Path:
        self.out.mkdir(parents=True, exist_ok=False)
        os.chmod(self.out, 0o700)
        for name, fn in (("files", self.files), ("audit", self.audit), ("journal", self.journal),
                         ("services", self.services), ("hashes", self.hashes), ("replay", self.replay)):
            try:
                fn()
            except Exception as exc:  # partial evidence beats none
                self.notes.append(f"{name}: {type(exc).__name__}: {exc}")
                if name == "audit":
                    self.rows, self.before = [], []
        self.write("summary.md", "\n".join(self.analyse()))
        self.write("facts.json", self.facts)
        archive = self.out.with_suffix(".tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(self.out, arcname=self.out.name)
        os.chmod(archive, 0o600)
        return archive


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--box2-dir", default=os.environ.get("BOX2_HOME", "~/box2-stream"))
    ap.add_argument("--date", default="2026-12-06", help="local date of the show (default %(default)s)")
    ap.add_argument("--from", dest="start", default="20:00")
    ap.add_argument("--to", dest="end", default="22:00")
    ap.add_argument("--show-start", default="21:00")
    ap.add_argument("--incident", default="21:02:38", help="local time to replay the kernel at ('' to skip)")
    ap.add_argument("--lookback-hours", type=int, default=36)
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    archive = Capture(args).run()
    print(f"Issue #14 evidence written to {archive}. Start with summary.md inside it.")
    print("It is redacted, but skim it before sharing. Nothing on this machine was changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
