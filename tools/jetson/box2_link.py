"""BOX2 website link (Issue #11 V3): the Jetson keeps authority and reaches out; nothing reaches in.

The Jetson polls the website admin (``link.url``, HTTPS) every few seconds with a signed status, and receives
any commands the authenticated website admin queued. Each command is a signed envelope that the shared gateway
(``box2_gateway``) verifies and decides exactly like a console or chat command: source "website", owner-granted
capabilities, expiry, replay ledger, kill switch, audit. Results go back with the next poll.

* No listening port, no inbound connection, no credentials or private material leave the Jetson: the status
  carries the operating mode, on-air state, whether something is recording, the standby sign state and the
  gateway's pauses, never a session id, title, guest, consent reference, transcript or media.
* With each poll the website also sends tonight's line-up (V6, box2_promo), signed for the purpose "lineup":
  it is stored, never executed, and only an approved, current promotion is ever shown.
* If the website is down, slow or wrong, nothing changes on the Jetson: the CLI and console keep working, and
  queued commands expire on the website (they are never executed late).
* One shared secret per key id, stored in ``link_secret.json`` (mode 600) here and in the website's private
  config; per-direction keys derived from it, so a status can never be replayed as a command.

    box2-stream link status | once | run
    box2-stream link key new | list | revoke KID
"""
from __future__ import annotations

import json
import os
import re
import secrets
import ssl
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import box2_control
    import box2_gateway as gw
    import box2_promo
except ImportError:  # pragma: no cover
    from tools.jetson import box2_control, box2_promo, box2_gateway as gw  # type: ignore

MAX_RESPONSE = 65536
MAX_COMMANDS = 5
STATUS_TTL_S = 60.0


@dataclass(frozen=True)
class LinkConfig:
    enabled: bool
    url: str
    interval_s: float
    timeout_s: float
    ca_file: str
    problem: str = ""

    @classmethod
    def from_config(cls, cfg: Dict[str, Any]) -> "LinkConfig":
        raw = cfg.get("link", {})
        if not isinstance(raw, dict):
            return cls(False, "", 5.0, 8.0, "", "link is not an object: off")
        url = str(raw.get("url", "") or "")
        problem = ""
        if url:
            u = urllib.parse.urlparse(url)
            local = u.hostname in ("127.0.0.1", "localhost", "::1")
            if u.scheme != "https" and not (u.scheme == "http" and local):
                problem = "link.url must be https:// (http only to this machine, for tests)"
            elif u.username or u.password or u.query or u.fragment:
                problem = "link.url must not carry credentials, a query or a fragment"
        try:
            interval = min(300.0, max(2.0, float(raw.get("interval_s", 5))))
            timeout = min(30.0, max(2.0, float(raw.get("timeout_s", 8))))
        except (TypeError, ValueError):
            interval, timeout, problem = 5.0, 8.0, problem or "link.interval_s / timeout_s must be numbers"
        enabled = raw.get("enabled") is True and bool(url) and not problem
        return cls(enabled, url, interval, timeout, str(raw.get("ca_file", "") or ""), problem)


# --------------------------------------------------------------------------- keys
class KeyStore:
    """link_secret.json (mode 600): {"active": KID, "keys": {KID: secret}, "revoked": [KID, ...]}."""

    def __init__(self, path: os.PathLike):
        self.path = Path(path)

    def load(self) -> Dict[str, Any]:
        d = box2_control.read_json(self.path)
        keys = d.get("keys") if isinstance(d.get("keys"), dict) else {}
        return {"active": d.get("active"), "keys": keys, "revoked": list(d.get("revoked") or [])}

    def _save(self, d: Dict[str, Any]) -> None:
        box2_control.write_json_atomic(self.path, d, mode=0o600)

    def new(self) -> Tuple[str, str]:
        d = self.load()
        n = 1 + max([int(m.group(1)) for k in list(d["keys"]) + d["revoked"] if (m := re.fullmatch(r"k(\d+)", k))]
                    or [0])
        kid, secret = f"k{n}", gw.new_secret()
        d["keys"][kid] = secret
        d["active"] = kid
        self._save(d)
        return kid, secret

    def revoke(self, kid: str) -> bool:
        d = self.load()
        if kid not in d["keys"]:
            return False
        d["keys"].pop(kid)
        d["revoked"] = sorted(set(d["revoked"]) | {kid})
        if d["active"] == kid:
            d["active"] = None
        self._save(d)
        return True

    def keyring(self) -> Tuple[Optional[str], Dict[str, bytes], List[str]]:
        d = self.load()
        ring: Dict[str, bytes] = {}
        for kid, text in d["keys"].items():
            try:
                ring[str(kid)] = gw.decode_secret(str(text))
            except Exception:
                continue
        active = d["active"] if d["active"] in ring else None
        return active, ring, d["revoked"]


# --------------------------------------------------------------------------- the link
def https_transport(ca_file: str = "") -> Callable[[str, bytes, float], bytes]:
    ctx = ssl.create_default_context(cafile=ca_file or None)  # certificates and host names are verified

    def send(url: str, data: bytes, timeout: float) -> bytes:
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "box2-link/1"})
        if urllib.parse.urlparse(url).scheme == "http":  # LinkConfig allows plain http only to this machine
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        else:
            opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise ValueError("response too large")
            return body
    return send


class Link:
    def __init__(self, paths: "box2_control.Paths", transport: Optional[Callable[[str, bytes, float], bytes]] = None,
                 clock: Callable[[], float] = time.time, gateway: Optional["gw.Gateway"] = None):
        self.paths = paths
        self.clock = clock
        self.keys = KeyStore(paths.home / "link_secret.json")
        self.gateway = gateway or gw.Gateway(paths, clock=clock, info_provider=box2_promo.info_provider(paths, clock))
        self.lineup = box2_promo.cache_for(paths, clock)
        self._transport = transport
        self.state_file = paths.home / "link_status.json"
        st = box2_control.read_json(self.state_file)
        self.pending: List[Dict[str, Any]] = [r for r in st.get("pending_results", []) if isinstance(r, dict)][-20:]

    def config(self) -> LinkConfig:
        return LinkConfig.from_config(self.paths.cfg())

    def transport(self, lc: LinkConfig) -> Callable[[str, bytes, float], bytes]:
        return self._transport or https_transport(lc.ca_file)

    def status_body(self, now: float) -> Dict[str, Any]:
        c = box2_control.Control(self.paths, origin="website", operator="link")
        st = c.status(create_store=False)
        live = box2_control.read_json(self.paths.status) if box2_control.service_alive(self.paths, now) else {}
        sess = st.get("session") or {}
        ks = gw.kill_switch(box2_control.read_state(self.paths))
        caps = sorted(self.gateway.capabilities(gw.Principal("website", "website:host")))
        standby = live.get("standby") or {}
        stage = live.get("stage_manager") or {}
        return {
            "mode": st["mode"], "mode_label": st["mode_label"], "on_air": st.get("on_air"),
            "public": st.get("public"), "authorities": st.get("authorities"),
            "service_running": st.get("service_running"), "recording": st.get("recording"),
            "session_active": bool(sess), "session_kind": sess.get("kind") if sess else None,
            "next_live_window_local": st.get("next_live_window_local"), "schedule": st.get("schedule"),
            "standby_sign": {"state": standby.get("state"), "show_sign": standby.get("show_sign")} if standby else None,
            "stage": {k: stage.get(k) for k in ("state", "elapsed_s", "allotted_s", "cue") if k in stage} or None,
            "gateway": {"remote_paused": not ks["remote"], "website_paused": "website" in ks["sources_off"],
                        "website_capabilities": caps},
            # Issue #11 Oration: only a program live on the public stage (its profile and label), never a draft,
            # private practice or any detail entered; and the profiles the website may offer
            "program": c.program_summary("public") or None,
            "profiles": self._profiles(c),
            "now_local": st.get("now_local"),
        }

    @staticmethod
    def _profiles(c: "box2_control.Control") -> List[Dict[str, str]]:
        try:
            cat = c.catalog()
            return [{"id": pid, "label": cat.profiles[pid].label} for pid in cat.ids() if cat.profiles[pid].available]
        except Exception:
            return []

    def poll_once(self) -> Dict[str, Any]:
        """One round trip. Returns a summary; never raises for network or website faults."""
        now = self.clock()
        lc = self.config()
        if not lc.enabled:
            return self._record(now, ok=False, error=lc.problem or "link is off (config link.enabled)")
        kid, ring, revoked = self.keys.keyring()
        if not kid:
            return self._record(now, ok=False, error='no link key: run "box2-stream link key new"')
        results, self.pending = self.pending[:20], []
        body = {"v": 1, "typ": "status", "aud": "box2-website", "src": "jetson", "id": secrets.token_hex(16),
                "iat": now, "exp": now + STATUS_TTL_S, "status": self.status_body(now), "results": results}
        env = gw.seal(ring[kid], kid, "status", body)
        try:
            raw = self.transport(lc)(lc.url, json.dumps(env).encode(), lc.timeout_s)
            reply = json.loads(raw.decode("utf-8"))
            if not isinstance(reply, dict):
                raise ValueError("reply is not an object")
        except Exception as exc:
            self.pending = results + self.pending  # report them next time
            return self._record(now, ok=False, error=f"{type(exc).__name__}: {str(exc)[:120]}")
        if reply.get("error"):
            self.pending = results + self.pending
            return self._record(now, ok=False, error=f"website refused the status: {str(reply['error'])[:80]}")
        executed = 0
        skew = None
        if isinstance(reply.get("server_time"), (int, float)):
            skew = round(float(reply["server_time"]) - now, 1)
        for env_cmd in (reply.get("commands") or [])[:MAX_COMMANDS]:
            if not isinstance(env_cmd, dict):
                continue
            res = self.gateway.execute_envelope(env_cmd, ring, revoked=revoked)
            cid = ""
            try:
                cid = str(json.loads(env_cmd.get("body", "{}")).get("id", ""))[:64]
            except Exception:
                pass
            if cid:
                self.pending.append({"id": cid, "ok": res.ok, "reason": res.reason, "message": res.message[:300]})
            executed += 1
        lineup = self._take_lineup(reply["lineup"], ring, revoked, now) if "lineup" in reply else None
        return self._record(now, ok=True, executed=executed, skew=skew, lineup=lineup)

    def _take_lineup(self, env: Any, ring: Dict[str, bytes], revoked: List[str], now: float) -> str:
        """Tonight's line-up (V6): verified with the "lineup" key, never executed, stored only if newer."""
        try:
            body = gw.open_envelope(env, ring, "lineup", now=now, revoked=revoked, max_body=box2_promo.MAX_BODY)
        except gw.EnvelopeRejected as exc:
            return f"refused ({exc.reason})"
        if body.get("src") != "website" or not isinstance(body.get("rows"), list):
            return "refused (format)"
        try:
            ok, why = self.lineup.store(body, now)
        except OSError as exc:
            return f"not stored ({type(exc).__name__})"
        return why if ok else f"kept the stored one: {why}"

    def _record(self, now: float, ok: bool, error: str = "", executed: int = 0,
                skew: Optional[float] = None, lineup: Optional[str] = None) -> Dict[str, Any]:
        prev = box2_control.read_json(self.state_file)
        st = {"last_attempt_epoch": now, "last_ok_epoch": now if ok else prev.get("last_ok_epoch"),
              "last_error": "" if ok else error, "commands_total": int(prev.get("commands_total", 0) or 0) + executed,
              "clock_skew_s": skew if skew is not None else prev.get("clock_skew_s"),
              "last_lineup": lineup if lineup is not None else prev.get("last_lineup"),
              "pending_results": self.pending}
        try:
            box2_control.write_json_atomic(self.state_file, st, mode=0o600)
        except OSError:
            pass
        return {"ok": ok, "error": error, "executed": executed, "skew": skew, "lineup": lineup}

    def run(self, stop: Optional[Callable[[], bool]] = None) -> None:
        backoff = 0.0
        while not (stop and stop()):
            lc = self.config()
            r = self.poll_once()
            backoff = 0.0 if r["ok"] else min(60.0, max(lc.interval_s, backoff * 2 or lc.interval_s))
            time.sleep(lc.interval_s if r["ok"] else backoff)


# --------------------------------------------------------------------------- CLI
def main(argv: List[str], c: "box2_control.Control") -> int:
    sub = argv[0] if argv else "status"
    link = Link(c.paths)
    if sub == "key":
        op = argv[1] if len(argv) > 1 else "list"
        if op == "new":
            kid, secret = link.keys.new()
            c.audit("link-key-new", kid=kid)
            print(f"New link key {kid} (now active). Put it in the website's private config, outside the web root:\n\n"
                  f"    'director_link_keys' => ['{kid}' => '{secret}'],\n\n"
                  "It is shown once and stored here in link_secret.json (mode 600). Anyone with it can queue "
                  "commands that the Jetson's gateway still checks; revoke it with \"box2-stream link key revoke "
                  f"{kid}\".")
            return 0
        if op == "list":
            d = link.keys.load()
            for kid in sorted(d["keys"]):
                print(f"{kid}{' (active)' if kid == d['active'] else ''}")
            for kid in d["revoked"]:
                print(f"{kid} (revoked)")
            if not d["keys"] and not d["revoked"]:
                print("No link keys.")
            return 0
        if op == "revoke" and len(argv) == 3:
            if not link.keys.revoke(argv[2]):
                raise box2_control.CommandError(f"no key {argv[2]!r}")
            c.audit("link-key-revoke", kid=argv[2])
            print(f"Key {argv[2]} revoked: envelopes signed with it are refused from now on. Remove it from the "
                  "website's config too.")
            return 0
        raise box2_control.CommandError("usage: box2-stream link key new | list | revoke KID")
    if sub == "status":
        lc = link.config()
        st = box2_control.read_json(link.state_file)
        kid, _, _ = link.keys.keyring()
        host = urllib.parse.urlparse(lc.url).hostname if lc.url else "-"
        print(f"Link: {'on' if lc.enabled else 'off'} (website {host}); key {kid or 'none'}; "
              f"every {lc.interval_s:g} s.")
        if lc.problem:
            print(f"WARNING: {lc.problem}")
        if st:
            last = st.get("last_ok_epoch")
            print(f"Last contact: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(last)) if last else 'never'}; "
                  f"commands received: {st.get('commands_total', 0)}"
                  + (f"; last error: {st['last_error']}" if st.get("last_error") else "."))
        lu = link.lineup.summary()
        if lu.get("present"):
            print(f"Line-up: {lu['sets']} set(s), {lu['checked_in']} checked in, {lu['promoted']} promoted; "
                  f"{lu['age_s']:.0f} s old" + ("" if lu["fresh"] else " (STALE: names and links are not used)")
                  + (f"; last: {st['last_lineup']}" if st.get("last_lineup") else "") + ".")
        else:
            print("Line-up: none received (the website's promotion add-on sends it with each poll).")
        return 0
    if sub == "once":
        r = link.poll_once()
        print(("OK" if r["ok"] else "NOT CONNECTED") + (f": {r['error']}" if r["error"] else "")
              + f"; {r['executed']} command(s) received.")
        return 0 if r["ok"] else 3
    if sub == "run":
        link.run()
        return 0
    raise box2_control.CommandError("usage: box2-stream link status | once | run | key new|list|revoke KID")
