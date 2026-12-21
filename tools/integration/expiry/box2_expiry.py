"""One-way authority fence for the disposable Linux R1+R2/P1R candidate."""
import ctypes
import json
import math
import os
import select
import struct
import threading
import time

try:
    import box2_control as control
except ImportError:
    from tools.jetson import box2_control as control


class Lease:
    """Re-resolving an existing grant may shorten it, never extend or resurrect it."""
    def __init__(self, paths, cfg, decision, revoke, sid=None):
        self.paths, self.cfg, self.revoke, self.sid = paths, cfg, revoke, sid
        self.mode = decision.mode
        self.reason = decision.reason
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.end = self.wall = math.inf
        self.last = {}
        self._limit(decision.window[1].timestamp() if decision.window else 0)
        self._wake, self._signal = os.pipe()
        self.fd = -1
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            self.fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
            # CLOSE_WRITE, MOVED_TO/FROM, DELETE, DELETE_SELF, MOVE_SELF
            if self.fd < 0 or libc.inotify_add_watch(self.fd, os.fsencode(paths.home), 0xFC8) < 0:
                raise OSError("no authority watch")
            self.refresh()
            threading.Thread(target=self._watch, daemon=True).start()
        except Exception:
            self.cancel()
            self._cleanup()
            raise

    def _limit(self, epoch):
        epoch = float(epoch)
        if not math.isfinite(epoch):
            raise ValueError("nonfinite deadline")
        if epoch < self.wall:
            self.wall = epoch
            self.end = min(self.end, time.monotonic() + (epoch - time.time()))

    def valid(self):
        return not self.closed.is_set() and time.time() < self.wall and time.monotonic() < self.end

    def refresh(self):
        try:
            st = json.loads(self.paths.state.read_bytes())
            tk = json.loads(self.paths.ticker.read_bytes()) if self.paths.ticker.exists() else {}
            if not isinstance(st, dict) or not isinstance(tk, dict):
                raise ValueError("invalid authority input")
            decision, auth, _, _ = control.current_decision(self.paths, state=st, cfg=self.cfg, ticker=tk)
            if decision.mode != self.mode or decision.reason != self.reason or not decision.window:
                return self.cancel()
            self._limit(decision.window[1].timestamp())
            if decision.reason in ("operator_stage", "operator_rehearse_public") and st.get("view_until") is not None:
                self._limit(st["view_until"])
            if self.sid is not None:
                req = control.active_request(st)
                if not auth.session_capture or not req or req[1] != self.sid:
                    return self.cancel()
                if req[2].get("until_epoch") is not None:
                    self._limit(req[2]["until_epoch"])
            if not self.valid():
                self.cancel()
        except Exception:
            self.cancel()

    def cancel(self):
        with self.lock:
            if self.closed.is_set():
                return
            self.closed.set()
            self.last["revoked"] = time.monotonic()
            os.write(self._signal,b"x")
        self.revoke(self)

    def _cleanup(self):
        for fd in (self.fd,self._wake,self._signal):
            if fd >= 0:
                os.close(fd)

    def _watch(self):
        try:
            names = {os.fsencode(p.name) for p in (self.paths.state,self.paths.ticker)}
            while self.valid():
                ready,_,_ = select.select([self.fd,self._wake],[],[],max(0,self.end-time.monotonic()))
                if self._wake in ready or not ready:
                    break
                data = os.read(self.fd,65536)
                pos = 0
                while pos < len(data):
                    _,mask,_,size = struct.unpack_from("iIII",data,pos)
                    pos += 16
                    name = data[pos:pos+size].rstrip(b"\0")
                    pos += size
                    if mask & 0xCC00 or (name in names and mask & 0x240):
                        return
                    if name in names:
                        self.refresh()
        finally:
            try:
                self.cancel()
            finally:
                self._cleanup()


def send(fd, data, lease, kind):
    """Nonblocking kernel handoff. Revalidate after every wait. Never complete a
    revoked partial frame with protected bytes. Raw encoder must abort on a tear."""
    os.set_blocking(fd,False)
    buf = memoryview(data)
    while buf:
        with lease.lock:
            if not lease.valid():
                if len(buf) != len(data):
                    raise BrokenPipeError("revoked partial media")
                return False
            try:
                n = os.write(fd,buf)
            except BlockingIOError:
                n = None
            if n is not None:
                stamp = time.monotonic()
                if n <= 0 or not lease.valid():
                    raise BrokenPipeError("unconfirmed handoff")
                lease.last[kind] = stamp
                buf = buf[n:]
                continue
        select.select([], [fd], [], min(.05,max(0,lease.end-time.monotonic())))
    return True


def transfer(fd, payload, lease, kind):
    # Bypass buffered file objects. For already expired work send only inert data.
    try:
        if lease is not None and send(fd,payload,lease,kind):
            return True
        os.set_blocking(fd,True)
        data = memoryview(payload if lease is None else bytes(len(payload)))
        while data:
            n = os.write(fd,data)
            if n <= 0:
                raise BrokenPipeError("closed media pipe")
            data = data[n:]
        return lease is None
    finally:
        os.set_blocking(fd,True)
