"""Optional, isolated publisher for the existing Director (never another room source).

The encoder still owns the local ring. Its second tee leg is an anonymous TS pipe.
Drain it even while disconnected. Never replay a backlog to a new destination.
"""
from __future__ import annotations

import dataclasses
import os
import re
import select
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

try:
    from . import box2_delivery as D, box2_helix as H
except ImportError:
    import box2_delivery as D
    import box2_helix as H


class RuntimeConfig(dict):
    """Only the real service can pass the handoff settings, never a replay or dry run."""
    def __init__(self, cfg, settings):
        super().__init__(cfg)
        self.delivery_settings = settings


def encoder(destination, popen, *args, **kwargs):
    relay = destination.relay if destination else None
    if relay:
        kwargs["pass_fds"] = tuple(kwargs.get("pass_fds", ())) + (relay.writer,)
    try:
        return popen(*args, **kwargs)
    except BaseException:
        if destination:
            destination.close()
        raise
    finally:
        if relay:
            relay.release_writer()


def policy(cfg):
    block = cfg.get("delivery", {})
    if not isinstance(block, dict) or block.get("mode", "off") not in ("off", "observe", "dual"):
        raise ValueError("invalid delivery mode")
    if block.get("mode") == "dual":
        gap = block.get("gap_seconds", 100)
        if type(gap) is not int or not 100 <= gap <= 300:
            raise ValueError("handoff gap must be 100..300 seconds")
        if (block.get("enable_handoffs") is not True or block.get("enable_metadata") is not True
                or not all(H.valid_profile(block.get(k)) for k in ("daytime", "comedy"))
                or any(block["daytime"][k] == block["comedy"][k] for k in ("title", "game_id"))
                or cfg.get("stream_mode", "director") != "director"):
            raise ValueError("dual needs explicit handoff, metadata and two approved profiles")
    return block


def remux_args(ffmpeg):
    # No re-encode. Do not synthesize audio or read from any capture device.
    return [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "mpegts", "-probesize", "2000000", "-analyzeduration", "2500000",
            "-i", "pipe:0", "-map", "0:v:0", "-map", "0:a:0", "-c", "copy",
            "-bsf:a", "aac_adtstoasc", "-f", "flv", "-flvflags", "no_duration_filesize"]


def spawn(ffmpeg, target):
    # Linux FFmpeg 8: load the playpath from a private anonymous descriptor.
    # Neither ps, stderr, FFREPORT nor the encoder's tee spec should expose a stream key.
    u = urlsplit(target)
    if (u.scheme not in ("rtmp", "rtmps") or not u.hostname or u.username or u.password
            or not re.fullmatch(r"[a-z0-9.-]+\.twitch\.tv", u.hostname)
            or not re.fullmatch(r"/app/[a-zA-Z0-9_-]{8,512}", u.path) or u.query or u.fragment):
        raise ValueError("unsupported destination")
    fd = os.memfd_create("box2-publish", os.MFD_CLOEXEC)
    try:
        os.fchmod(fd, 0o600)
        key = u.path.split("/")[-1].encode()
        if os.write(fd, key) != len(key):
            raise OSError("incomplete playpath")
        os.lseek(fd, 0, os.SEEK_SET)
        cmd = remux_args(ffmpeg) + ["-rtmp_app", "app", "-/rtmp_playpath", f"/proc/self/fd/{fd}",
                                    "-rw_timeout", "8000000", f"{u.scheme}://{u.netloc}/app/"]
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                bufsize=0, pass_fds=(fd,), env={k:v for k,v in os.environ.items() if k!="FFREPORT"})
    finally:
        os.close(fd)


class Relay:
    """A single reader drains the encoded pipe. A slow publisher cannot stall the local recording."""
    def __init__(self):
        self.reader, self.writer = os.pipe()
        self.child = self.broken = None
        self.bytes_in = self.bytes_out = 0
        self.lock = threading.Lock()
        self.ended = threading.Event()
        self.pump = threading.Thread(target=self._drain, name="box2-ts", daemon=True)
        self.pump.start()

    def output(self):
        return f"[f=mpegts:bsfs/v=dump_extra]pipe:{self.writer}"

    def release_writer(self):
        if self.writer is not None:
            os.close(self.writer)
            self.writer = None

    def _drain(self):
        try:
            while not self.ended.is_set():
                if not select.select([self.reader], [], [], .2)[0]:
                    continue
                with self.lock:
                    chunk = os.read(self.reader, 16384)
                    if not chunk:
                        break
                    self.bytes_in += len(chunk)
                    p = self.child
                    if p is None or self.broken is p:
                        continue
                    deadline = time.monotonic() + .20
                    try:
                        while chunk:
                            remaining = deadline-time.monotonic()
                            if remaining <= 0 or not select.select([], [p.stdin], [], remaining)[1]:
                                self.broken = p
                                break
                            try:
                                count = os.write(p.stdin.fileno(), chunk)
                            except BlockingIOError:
                                continue
                            self.bytes_out += count
                            chunk = chunk[count:]
                    except (ValueError, OSError):
                        self.broken = p
        finally:
            os.close(self.reader)
            self.ended.set()

    def attach(self, child):
        with self.lock:
            if self.child is not None or self.ended.is_set():
                raise RuntimeError("relay unavailable")
            os.set_blocking(child.stdin.fileno(), False)
            self.child, self.broken = child, None
            self.bytes_out = 0

    def connected(self):
        with self.lock:
            p = self.child
            return p is not None and p is not self.broken and p.poll() is None and not self.ended.is_set()

    def disconnect(self):
        with self.lock:
            p = self.child
            self.child = self.broken = None
        if p is not None:
            dispose(p)

    def close(self):
        self.disconnect()
        self.release_writer()
        self.ended.set()
        self.pump.join(1)


def dispose(p):
    try:
        if p.poll() is None:
            p.terminate()
        p.wait(timeout=1)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait(timeout=2)
    finally:
        p.stdin.close()


class Worker:
    """One serial HTTPS worker. All queued work is keyed to a specific session."""
    def __init__(self, api, settings, authorized, notify):
        self.api, self.settings, self.authorized, self.notify = api, settings, authorized, notify
        self.sample = H.Sample(0, reason="pending")
        self.prepare_for = self.prepared = None
        self.streams = set()
        self.archives = None
        self.cancel = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True, name="box2-twitch-check")
        self.thread.start()

    def run(self):
        next_metadata = next_archives = 0
        while not self.cancel.is_set():
            now = time.time()
            slot = D.slot(now)
            profile = self.settings.get(slot.profile)
            try:
                self.sample = self.api.poll(profile)
                if (self.prepare_for == slot.start and self.settings.get("mode") == "dual"
                        and self.prepared != slot.start and now >= next_metadata
                        and self.sample.state == "offline" and self.sample.fresh(time.time())
                        and D.slot(time.time()).start == slot.start and not self.cancel.is_set()
                        and self.authorized()):
                    self.prepare_for = None
                    if self.api.prepare(profile):
                        self.prepared = slot.start
                    else:
                        next_metadata = time.time() + 300
                        self.notify("metadata_refused", session=slot.start)
                if now >= next_archives and self.streams and self.sample.state == "live":
                    self.archives = self.api.archives(self.streams)
                    next_archives = now + 300
            except Exception:
                self.sample = H.Sample(now, reason="provider_error")
            self.cancel.wait(H.POLL)


class Destination:
    """One instance per Director. No network on the render, mixer or command thread."""
    def __init__(self, home, settings, target, ffmpeg, authorized, notify, *, worker=None, relay=None, now=time.time):
        self.path = Path(home)/"delivery-book.json"
        self.dual = settings.get("mode") == "dual"
        self.authorized, self.notify, self.now = authorized, notify, now
        self.start_child = lambda: spawn(ffmpeg, target)
        self.book = D.Book.load(self.path) if self.dual else D.Book()
        self.cycle = D.Cycle(self.book, settings.get("gap_seconds",100))
        self.relay = (relay or Relay()) if self.dual else None
        self.previous = None
        self.frame = self.advanced = None
        self.fault = False
        self.worker = worker or Worker(H.Helix(home), settings, authorized, notify)

    def update(self, frame=None):
        now, r, w = self.now(), self.relay, self.worker
        s, slot = w.sample, D.slot(now)
        fresh = s.fresh(now)
        # A process or input pipe write is not an advancing FFmpeg output counter.
        if type(frame) is int:
            if self.frame is None or frame < self.frame or (self.advanced and now < self.advanced):
                self.advanced = None
            elif frame > self.frame:
                self.advanced = now
            self.frame = frame
        age = now - self.advanced if self.advanced is not None else None
        result = {"mode":"dual" if r else "observe", "profile":slot.profile, "phase":slot.phase,
                  "session":slot.start, "boundary":slot.end, "checked":s.at,
                  "platform":s.state if fresh else "unknown", "reason":s.reason if fresh else "stale",
                  "stream_id":s.stream if fresh and H.numeric(s.stream) else "", "status":"unknown",
                  "publisher":"legacy", "vod_id":""}
        result["encoder"] = "pending" if age is None else "advancing" if age <= 5 else "stale"
        try:
            if not r:
                result["status"] = result["platform"]
                if result["stream_id"]:
                    w.streams = {s.stream}
                    result["vod_id"] = (w.archives or {}).get(s.stream,"")
            elif self.fault or r.ended.is_set():
                r.disconnect()
                result.update(status="check_publisher", publisher="disconnected")
            else:
                before = dataclasses.asdict(self.book)
                if not r.connected() and r.child is not None:
                    r.disconnect()
                self.book.archive(w.archives)
                action = self.cycle.decide(now, s, r.connected(), self.authorized(),
                                           metadata_ready=w.prepared == slot.start)
                if self.cycle.state != "await_metadata":
                    w.prepare_for = None
                if action == "disconnect":
                    r.disconnect()
                    w.prepared = w.prepare_for = None
                if before != dataclasses.asdict(self.book):
                    self.book.save(self.path)
                if action == "prepare":
                    w.prepare_for = slot.start
                if action == "connect" and self.authorized() and D.slot(self.now()).start == slot.start:
                    child = self.start_child()
                    try:
                        r.attach(child)
                    except Exception:
                        dispose(child)
                        raise
                w.streams = set(self.book.streams.values())
                sid = self.book.streams.get(str(slot.start))
                result.update(status=self.cycle.state, attempts=len(self.book.attempts),
                              publisher="running" if r.connected() else "disconnected",
                              vod_id=(w.archives or {}).get(sid, ""), bytes_to_publisher=r.bytes_out)
                if action in ("disconnect","connect"):
                    self.notify("destination_"+action, session=slot.start, profile=slot.profile)
        except Exception:
            # Keep the ring and independent capture alive. Never fall back to a second direct publisher.
            self.fault = True
            if r:
                r.disconnect()
            result.update(status="check_publisher",publisher="disconnected")
        fingerprint = tuple(result[k] for k in ("session","status","platform","stream_id","vod_id","reason","encoder"))
        if fingerprint != self.previous:
            self.notify("destination_status", **result)
            self.previous = fingerprint
        return result

    def stop_publishing(self):
        self.worker.cancel.set()
        if self.relay:
            self.relay.disconnect()

    def close(self):
        self.stop_publishing()
        if self.relay:
            self.relay.close()
