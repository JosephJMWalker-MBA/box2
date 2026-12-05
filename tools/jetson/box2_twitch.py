"""Twitch chat adapter (Issue #11 V6): chat commands through the shared gateway. Off by default.

    box2-stream twitch status        configuration, token file check, last connection
    box2-stream twitch run           connect and serve (for box2-twitch.service; not started by the installer)

What it does: reads #cantonrefinery chat over Twitch's TLS chat service (outbound only; no listening port) and
hands each line to ``box2_gateway.Gateway.chat`` as principal ``twitch:<user-id>`` with roles taken from the
chat badges (broadcaster, moderator, vip, subscriber, viewer). The gateway decides everything, exactly as for
the console and the website:

* public read-only commands (!time !schedule !next !comic !socials !tickets) answer anyone, with cooldowns;
  performer details only in a public mode and only what the performer opted in to (box2_promo).
* ``!b2 <word>`` commands need capabilities. A role alone never grants capture, public visibility or private
  recording (those are SENSITIVE and only an owner's named grant to ``twitch:<user-id>`` can give them), and
  no command reaches a shell or the camera's PTZ.
* a stale line (sent more than 30 s ago, e.g. after a reconnect) is never executed.

Replies go back to chat at most one per ``reply_interval_s``; a reply that would have to wait is dropped, never
queued (nothing is said late). Refusals are answered only for moderators and the broadcaster.

Other chat lines (``!nuts``, music votes, chat overlays from Issue #10) are not commands: they pass to the
registered ``hooks`` untouched, so those features can attach here later without a second chat connection.

Configuration (config.json "twitch"; the token is never in config.json):

    "twitch": {"enabled": false, "channel": "cantonrefinery", "nick": "<bot account login>",
               "token_file": "twitch_token", "reply": true, "reply_interval_s": 2.0}

``token_file`` (relative to the BOX2 home) holds the bot account's chat token (scopes chat:read and chat:edit)
and must be mode 600. The gateway's "twitch" source must also be enabled (gateway.sources.twitch.enabled).
"""
from __future__ import annotations

import json
import os
import re
import socket
import ssl
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional

try:
    import box2_control
    import box2_gateway as gw
    import box2_promo
except ImportError:  # pragma: no cover
    from tools.jetson import box2_control, box2_promo, box2_gateway as gw  # type: ignore

HOST, PORT = "irc.chat.twitch.tv", 6697
MAX_LINE = 4096
MAX_REPLY = 400
DEFAULT_CHANNEL = "cantonrefinery"
_LOGIN = re.compile(r"[a-z0-9_]{3,25}")
ROLE_BADGES = {"broadcaster": "broadcaster", "moderator": "moderator", "vip": "vip", "subscriber": "subscriber",
               "founder": "subscriber"}


@dataclass(frozen=True)
class TwitchConfig:
    enabled: bool
    channel: str
    nick: str
    token_file: Path
    reply: bool
    reply_interval_s: float
    problem: str = ""

    @classmethod
    def from_config(cls, cfg: Dict[str, Any], home: Path) -> "TwitchConfig":
        raw = cfg.get("twitch", {})
        if not isinstance(raw, dict):
            return cls(False, DEFAULT_CHANNEL, "", home / "twitch_token", False, 2.0, "twitch is not an object: off")
        channel = str(raw.get("channel", DEFAULT_CHANNEL) or DEFAULT_CHANNEL).lower().lstrip("#")
        nick = str(raw.get("nick", "") or "").lower()
        tf = Path(str(raw.get("token_file", "twitch_token") or "twitch_token"))
        token_file = tf if tf.is_absolute() else home / tf
        try:
            interval = min(30.0, max(1.6, float(raw.get("reply_interval_s", 2.0))))
        except (TypeError, ValueError):
            interval = 2.0
        problem = ""
        if not _LOGIN.fullmatch(channel):
            problem = f"twitch.channel {channel!r} is not a channel name"
        elif raw.get("enabled") is True and not _LOGIN.fullmatch(nick):
            problem = "twitch.nick (the bot account's login) is missing or invalid"
        return cls(raw.get("enabled") is True and not problem, channel, nick, token_file, raw.get("reply", True) is True,
                   interval, problem)


def read_token(path: Path) -> str:
    """The chat token, only from a file that only this user can read. Raises GatewayError otherwise."""
    try:
        st = path.stat()
    except OSError:
        raise gw.GatewayError(f"no token file {path.name} (see OWNER_COMMANDS.md: Twitch chat)")
    if stat.S_IMODE(st.st_mode) & 0o077:
        raise gw.GatewayError(f"{path.name} must be mode 600 (chmod 600 {path.name}); it is {oct(stat.S_IMODE(st.st_mode))}")
    token = path.read_text().strip()
    if token.startswith("oauth:"):
        token = token[6:]
    if not re.fullmatch(r"[A-Za-z0-9]{20,64}", token):
        raise gw.GatewayError(f"{path.name} does not hold a chat token")
    return token


# --------------------------------------------------------------------------- IRC parsing
@dataclass
class ChatLine:
    command: str
    tags: Dict[str, str] = field(default_factory=dict)
    nick: str = ""
    channel: str = ""
    text: str = ""
    params: List[str] = field(default_factory=list)


def _unescape(v: str) -> str:
    out, i = [], 0
    table = {":": ";", "s": " ", "\\": "\\", "r": "\r", "n": "\n"}
    while i < len(v):
        if v[i] == "\\" and i + 1 < len(v):
            out.append(table.get(v[i + 1], v[i + 1]))
            i += 2
        else:
            out.append(v[i])
            i += 1
    return "".join(out)


def parse_line(line: str) -> Optional[ChatLine]:
    line = line.rstrip("\r\n")
    if not line or len(line) > MAX_LINE:
        return None
    tags: Dict[str, str] = {}
    if line.startswith("@"):
        raw, _, line = line.partition(" ")
        for part in raw[1:].split(";"):
            k, _, v = part.partition("=")
            tags[k] = _unescape(v)
    prefix = ""
    if line.startswith(":"):
        prefix, _, line = line[1:].partition(" ")
    head, sep, trailing = line.partition(" :")
    parts = head.split()
    if not parts:
        return None
    params = parts[1:] + ([trailing] if sep else [])
    msg = ChatLine(parts[0].upper(), tags, prefix.split("!", 1)[0].lower(), params=params)
    if msg.command == "PRIVMSG" and len(params) >= 2:
        msg.channel, msg.text = params[0].lstrip("#").lower(), params[1]
    return msg


def roles_for(tags: Dict[str, str]) -> FrozenSet[str]:
    roles = {"viewer"}
    for badge in (tags.get("badges") or "").split(","):
        name = badge.split("/", 1)[0]
        if name in ROLE_BADGES:
            roles.add(ROLE_BADGES[name])
    if tags.get("mod") == "1":
        roles.add("moderator")
    return frozenset(roles)


def principal_for(msg: ChatLine) -> Optional["gw.Principal"]:
    uid = msg.tags.get("user-id", "")
    if not re.fullmatch(r"\d{1,20}", uid):
        return None  # no stable identity: ignored (a display name can be changed by its owner)
    return gw.Principal("twitch", f"twitch:{uid}", roles_for(msg.tags), display=msg.tags.get("display-name", msg.nick))


def clean_reply(text: str) -> str:
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text)).strip()
    if s.startswith(("/", ".")):
        s = " " + s  # never a chat command of its own (/ban, .timeout, ...)
    return s[:MAX_REPLY]


# --------------------------------------------------------------------------- the adapter
class TwitchChat:
    def __init__(self, paths: "box2_control.Paths", gateway: Optional["gw.Gateway"] = None,
                 clock: Callable[[], float] = time.time,
                 connect: Optional[Callable[[], Any]] = None,
                 hooks: Optional[List[Callable[["gw.Principal", ChatLine], None]]] = None):
        self.paths = paths
        self.clock = clock
        self.gateway = gateway or gw.Gateway(paths, clock=clock, info_provider=box2_promo.info_provider(paths, clock))
        self._connect = connect
        self.hooks = list(hooks or [])
        self.sock: Any = None
        self._last_reply = -1e9
        self.state_file = paths.home / "twitch_status.json"
        self.counts = {"lines": 0, "commands": 0, "replies": 0, "dropped_replies": 0}

    def config(self) -> TwitchConfig:
        return TwitchConfig.from_config(self.paths.cfg(), self.paths.home)

    # ----- one chat line
    def handle(self, msg: ChatLine, cfg: Optional[TwitchConfig] = None) -> Optional[str]:
        """Decide one PRIVMSG. Returns the reply that was sent (or None)."""
        cfg = cfg or self.config()
        if msg.command != "PRIVMSG" or msg.channel != cfg.channel:
            return None
        self.counts["lines"] += 1
        p = principal_for(msg)
        if p is None:
            return None
        sent = None
        try:
            sent = int(msg.tags["tmi-sent-ts"]) / 1000.0
        except (KeyError, ValueError):
            pass
        if gw.parse_chat(msg.text) is None:
            for hook in self.hooks:  # not a command: Issue #10 features (!nuts, votes, overlays) attach here
                try:
                    hook(p, msg)
                except Exception:
                    pass
            return None
        res = self.gateway.chat(p, msg.text, sent_epoch=sent)
        if res is None:
            return None  # stale: never run, never answered
        self.counts["commands"] += 1
        if not cfg.reply or not res.message:
            return None
        if not res.ok and not (p.roles & {"moderator", "broadcaster"}):
            return None  # refusals are not broadcast to everyone
        now = self.clock()
        if now - self._last_reply < cfg.reply_interval_s:
            self.counts["dropped_replies"] += 1
            return None  # dropped, never queued: nothing is said late
        self._last_reply = now
        reply = clean_reply(res.message)
        parent = msg.tags.get("id", "")
        prefix = f"@reply-parent-msg-id={parent} " if re.fullmatch(r"[A-Za-z0-9-]{1,64}", parent) else ""
        self.send(f"{prefix}PRIVMSG #{cfg.channel} :{reply}")
        self.counts["replies"] += 1
        return reply

    # ----- connection
    def send(self, line: str) -> None:
        if self.sock is not None:
            self.sock.sendall((line.replace("\r", " ").replace("\n", " ") + "\r\n").encode("utf-8"))

    def _open(self) -> Any:
        if self._connect:
            return self._connect()
        ctx = ssl.create_default_context()
        raw = socket.create_connection((HOST, PORT), timeout=15)
        s = ctx.wrap_socket(raw, server_hostname=HOST)
        s.settimeout(330)  # Twitch pings about every 5 minutes
        return s

    def session(self, cfg: TwitchConfig, token: str, stop: Optional[Callable[[], bool]] = None) -> str:
        """Connect, join and serve until the connection ends. Returns why it ended."""
        self.sock = self._open()
        try:
            self.send("CAP REQ :twitch.tv/tags twitch.tv/commands")
            self.sock.sendall(f"PASS oauth:{token}\r\n".encode())
            self.send(f"NICK {cfg.nick}")
            self.send(f"JOIN #{cfg.channel}")
            self._status(connected=True, error="")
            buf = b""
            while not (stop and stop()):
                data = self.sock.recv(8192)
                if not data:
                    return "connection closed"
                buf += data
                if len(buf) > 65536:
                    return "line too long"
                while b"\r\n" in buf:
                    raw, buf = buf.split(b"\r\n", 1)
                    msg = parse_line(raw.decode("utf-8", "replace"))
                    if msg is None:
                        continue
                    if msg.command == "PING":
                        self.send("PONG :" + (msg.params[-1] if msg.params else "tmi.twitch.tv"))
                    elif msg.command == "RECONNECT":
                        return "server asked to reconnect"
                    elif msg.command == "NOTICE" and "authentication failed" in (msg.params[-1] if msg.params else "").lower():
                        raise gw.GatewayError("Twitch refused the chat token (authentication failed)")
                    elif msg.command == "PRIVMSG":
                        self.handle(msg, cfg)
            return "stopped"
        finally:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def run(self, stop: Optional[Callable[[], bool]] = None) -> None:
        backoff = 2.0
        while not (stop and stop()):
            cfg = self.config()
            if not cfg.enabled:
                self._status(connected=False, error=cfg.problem or "off (config twitch.enabled)")
                time.sleep(30)
                continue
            try:
                why = self.session(cfg, read_token(cfg.token_file), stop)
                backoff = 2.0
            except gw.GatewayError as exc:
                why, backoff = str(exc), 300.0  # a configuration fault: do not hammer Twitch
            except (OSError, ssl.SSLError) as exc:
                why, backoff = f"{type(exc).__name__}", min(120.0, backoff * 2)
            self._status(connected=False, error=why)
            time.sleep(backoff)

    def _status(self, connected: bool, error: str) -> None:
        st = {"connected": connected, "epoch": self.clock(), "error": error[:200], **self.counts}
        try:
            box2_control.write_json_atomic(self.state_file, st, mode=0o600)
        except OSError:
            pass


# --------------------------------------------------------------------------- CLI
def main(argv: List[str], c: "box2_control.Control") -> int:
    sub = argv[0] if argv else "status"
    chat = TwitchChat(c.paths)
    cfg = chat.config()
    if sub == "status":
        print(f"Twitch chat: {'on' if cfg.enabled else 'off'} (#{cfg.channel}, bot {cfg.nick or 'not set'}); "
              f"replies {'on' if cfg.reply else 'off'}, at most one every {cfg.reply_interval_s:g} s.")
        if cfg.problem:
            print(f"WARNING: {cfg.problem}")
        try:
            read_token(cfg.token_file)
            print(f"Token file {cfg.token_file.name}: present, mode 600.")
        except gw.GatewayError as exc:
            print(f"Token: {exc}")
        src = gw.Gateway(c.paths).config().sources.get("twitch") or {}
        if not src.get("enabled"):
            print("Gateway source \"twitch\" is off: chat commands are refused until gateway.sources.twitch.enabled.")
        st = box2_control.read_json(chat.state_file)
        if st:
            print(f"Last: {'connected' if st.get('connected') else 'not connected'} at "
                  f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.get('epoch', 0)))}"
                  + (f" ({st['error']})" if st.get("error") else "")
                  + f"; {st.get('commands', 0)} command(s), {st.get('replies', 0)} repl(ies).")
        return 0
    if sub == "run":
        if not cfg.enabled:
            raise box2_control.CommandError(cfg.problem or "Twitch chat is off (config.json twitch.enabled)")
        chat.run()
        return 0
    raise box2_control.CommandError("usage: box2-stream twitch status | run")
