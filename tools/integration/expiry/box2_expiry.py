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
        self.expired = threading.Event()
        self.end = self.wall = math.inf
        self.last = {}
        self._limit(decision.window[1].timestamp() if decision.window else 0)
        self._wake, self._signal = os.pipe()
        self.fd = self.timer = -1
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            self.fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
            # CLOSE_WRITE, MOVED_TO/FROM, DELETE, DELETE_SELF, MOVE_SELF
            if self.fd < 0 or libc.inotify_add_watch(self.fd, os.fsencode(paths.home), 0xFC8) < 0:
                raise OSError("no authority watch")
            # CLOCK_REALTIME, absolute timer with CANCEL_ON_SET. A wall-clock
            # step in either direction invalidates this generation.
            self.timer = libc.timerfd_create(0, os.O_CLOEXEC | os.O_NONBLOCK)
            if self.timer < 0:
                raise OSError("no clock watch")
            self.refresh()
            if self.valid():
                sec = int(self.wall)
                spec = (ctypes.c_long * 4)(0, 0, sec, int((self.wall-sec)*1e9))
                if libc.timerfd_settime(self.timer, 3, ctypes.byref(spec), None):
                    raise OSError("clock watch failed")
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
        if self.closed.is_set() or self.expired.is_set():
            return False
        if time.time() >= self.wall or time.monotonic() >= self.end:
            self.expired.set()
            return False
        return True

    def refresh(self):
        try:
            st = json.loads(self.paths.state.read_bytes())
            tk = json.loads(self.paths.ticker.read_bytes()) if self.paths.ticker.exists() else {}
            if not isinstance(st, dict) or not isinstance(tk, dict):
                raise ValueError("invalid authority input")
            decision, auth, _, _ = control.current_decision(self.paths, state=st, cfg=self.cfg, ticker=tk)
            if decision.mode != self.mode or decision.reason != self.reason or not decision.window:
                return self.cancel()
            self.snapshot = (st, tk)
            self.requested = -math.inf
            self._limit(decision.window[1].timestamp())
            if decision.reason in ("operator_stage", "operator_rehearse_public") and st.get("view_until") is not None:
                self.requested = float(st["view_until"])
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
        for fd in (self.fd,self.timer,self._wake,self._signal):
            if fd >= 0:
                os.close(fd)

    def _watch(self):
        try:
            names = {os.fsencode(p.name) for p in (self.paths.state,self.paths.ticker)}
            while self.valid():
                ready,_,_ = select.select([self.fd,self._wake,self.timer],[],[],max(0,self.end-time.monotonic()))
                if self._wake in ready or self.timer in ready or not ready:
                    break
                data = os.read(self.fd,65536)
                if not data:
                    return
                pos = 0
                while pos < len(data):
                    _,mask,_,size = struct.unpack_from("iIII",data,pos)
                    pos += 16
                    name = data[pos:pos+size].rstrip(b"\0")
                    pos += size
                    if mask & 0xCC00 or (name in names and mask & 0x240):
                        return
                    if name in names:
                        previous = self.wall
                        prior = self.snapshot
                        self.refresh()
                        # inotify can merge equal events or a later replace can
                        # overtake our read. Never accept replay of the same
                        # snapshot or a renewed deadline on this generation.
                        if self.snapshot == prior or self.requested > previous:
                            return
        except (OSError, ValueError, struct.error):
            pass
        finally:
            try:
                self.cancel()
            finally:
                self._cleanup()


# A congestion fuse, never an extension of authority.
WRITE_LIMIT = .5


def _pump(fd, data, lease, kind, until):
    """Unpublished preparation can stall. Only splice checked bytes into a
    Linux pipe. A torn or unconfirmed handoff poisons the entire session."""
    private = -1
    try:
        os.set_blocking(fd, False)
        size = len(data)
        if lease:
            if not lease.valid():
                return False
            private = os.memfd_create("box2-unit", os.MFD_CLOEXEC)
            if os.write(private, data) != size:
                raise BrokenPipeError("short staging write")
        else:
            data = memoryview(data)
        pos = 0
        while pos < size:
            if time.monotonic() >= until:
                raise TimeoutError("media pipe backpressure")
            if lease and not lease.valid():
                if pos:
                    raise BrokenPipeError("revoked partial media")
                return False
            try:
                if lease:
                    n = os.splice(private, fd, size-pos, offset_src=pos, flags=os.SPLICE_F_NONBLOCK)
                else:
                    n = os.write(fd, data[pos:])
            except BlockingIOError:
                end = min(until, lease.end) if lease else until
                select.select([], [fd], [], min(.025, max(0, end-time.monotonic())))
                continue
            stamp = time.monotonic()
            if n <= 0 or stamp >= until or (lease and not lease.valid()):
                raise BrokenPipeError("unconfirmed handoff")
            pos += n
            if lease:
                lease.last[kind] = stamp
        return True
    finally:
        if private >= 0:
            os.close(private)


def send(fd, data, lease, kind):
    try:
        return _pump(fd, data, lease, kind, time.monotonic()+WRITE_LIMIT)
    except OSError:
        lease.cancel()
        raise


def transfer(fd, payload, lease, kind):
    until = time.monotonic()+WRITE_LIMIT
    try:
        if _pump(fd, payload, lease, kind, until):
            return True
        _pump(fd, bytes(len(payload)), None, kind, until)
        return False
    except OSError:
        if lease:
            lease.cancel()
        raise

class Encoder:
    """One pair of raw streams. After a tear only fresh pipes can be used."""
    def __init__(self):
        self.retired = threading.Event()
        self.proc = None

    def attach(self, proc):
        self.proc = proc
        if self.retired.is_set():
            self.abort()

    def abort(self):
        self.retired.set()
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass

    def write(self, fd, payload, lease, kind):
        if self.retired.is_set():
            raise BrokenPipeError("retired encoder")
        try:
            return transfer(fd, payload, lease, kind)
        except OSError:
            self.abort()
            raise


class RecorderClock:
    """For our two explicitly mapped MPEG-TS streams. Hold each PES until the
    next presentation timestamp supplies its end. Never grant time for preload,
    or let a sparse input grow the pending queue without bound."""
    def __init__(self, origin):
        from collections import deque
        self.origin = origin
        self.queue = deque()
        self.open = {}

    def push(self, packet):
        if len(packet) != 188 or packet[0] != 0x47 or packet[1] & 128:
            raise ValueError("invalid TS")
        if len(self.queue) >= 32768:
            raise ValueError("unresolved recorder time")
        pid = (packet[1] & 31)*256 + packet[2]
        span = None
        if pid in (256, 257):
            if packet[1] & 64:
                i = 5+packet[4] if packet[3] & 32 else 4
                pes = packet[i:]
                if len(pes) < 14 or pes[:3] != b"\x00\x00\x01" or not pes[7] & 128:
                    raise ValueError("missing PTS")
                b = pes[9:14]
                pts = ((b[0] & 14)<<29 | b[1]<<22 | (b[2]>>1)<<15 | b[3]<<7 | b[4]>>1)
                stamp = self.origin + pts/90000
                if pid in self.open:
                    previous = self.open[pid]
                    if stamp <= previous[0]:
                        raise ValueError("unqualified presentation order")
                    # Native AAC priming shifts the entire MP4 timeline by
                    # one 1024-sample block, including the copied video track.
                    # Also reserve encoder buffering/padding on audio itself.
                    previous[1] = stamp + 1024/48000 + (2048/48000 if pid == 257 else 0)
                self.open[pid] = [stamp, None]
            if pid not in self.open:
                raise ValueError("orphan TS packet")
            span = self.open[pid]
        self.queue.append((span, packet))

    def ready(self):
        while self.queue:
            batch = bytearray()
            due = 0
            while self.queue and len(batch) < 188*21:
                span, packet = self.queue[0]
                if span and span[1] is None:
                    break
                if span:
                    due = max(due, span[1])
                self.queue.popleft()
                batch.extend(packet)
            if not batch:
                return
            yield due, batch
