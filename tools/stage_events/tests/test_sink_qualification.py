"""Offline fault injection only. Integer monotonic milliseconds, no I/O or workers."""
from dataclasses import dataclass, replace
import unittest

from .test_performer import Venue


@dataclass(frozen=True)
class Grant:
    # One synthetic, authenticated envelope per distinct validated frame.
    channel: str
    generation: int
    sequence: int
    issued: int
    capture: int
    authority_sample: int
    lease_end: int
    hard_end: int
    channel_end: int
    allowed: bool
    issuer_verified: bool = False
    public: bool = False


class Sink:
    """Single-use generation. A local interlock runs even if both senders stop."""

    def __init__(self, channel):
        self.channel = channel
        self.now = 0
        self.generation = 0
        self.close()

    def close(self):
        self.live = False
        self.pending = False  # synthetic buffered work
        self.armed = False
        return False

    def arm(self, generation, *, reconciled=False, fresh_start=False):
        self.close()
        if (type(generation) is not int or generation <= self.generation
                or reconciled is not True or fresh_start is not True):
            return False
        self.armed_at = self.now
        self.generation = generation
        self.last = None
        self.beat = None
        self.armed = True
        return True

    def check(self, now):
        if type(now) is not int or now < self.now:
            return self.close()
        self.now = now
        if self.live and now >= self.deadline:
            return self.close()
        return self.live

    def heartbeat(self, now, generation, sent):
        self.check(now)
        if (not self.armed or type(generation) is not int or generation != self.generation
                or type(sent) is not int or not self.armed_at <= sent <= now < sent + 200
                or (self.beat is not None and sent <= self.beat)):
            return self.close()
        self.beat = sent
        # A heartbeat proves liveness only. It cannot replace an expired grant.
        if self.live:
            self.deadline = min(self.grant_end, sent + 200)
        return self.live

    def deliver(self, now, g):
        self.check(now)
        if (not self.armed or self.beat is None or not isinstance(g, Grant)
                or g.issuer_verified is not True or g.public is not True or g.allowed is not True
                or any(type(x) is not int or x < 0 for x in
                       (g.generation, g.sequence, g.issued, g.capture, g.authority_sample,
                        g.lease_end, g.hard_end, g.channel_end))
                or self.channel not in ("mic", "captions", "cue") or g.channel != self.channel
                or min(g.capture, g.authority_sample) < self.armed_at
                or g.generation != self.generation or g.sequence == 0
                or max(g.capture, g.authority_sample) > g.issued or g.issued > now):
            return self.close()
        old = self.last
        if old and (g.sequence <= old.sequence or g.issued <= old.issued or g.capture <= old.capture
                    or g.authority_sample < old.authority_sample or g.hard_end > old.hard_end
                    or g.channel_end > old.channel_end):
            return self.close()
        self.grant_end = min(g.issued + 300, g.capture + 1000, g.authority_sample + 1000,
                             g.lease_end, g.hard_end, g.channel_end)
        self.deadline = min(self.grant_end, self.beat + 200)
        if now >= self.deadline:
            return self.close()
        self.last = g
        self.live = self.pending = True
        return True

    def emit(self, now, generation, sequence):
        """Final use check, including delayed caption completion."""
        return (self.check(now) and self.pending and generation == self.generation
                and sequence == self.last.sequence)


def fixture():
    v = Venue()
    start = v.start()
    assert start.started and start.indicator == "go"
    # Relative to GO. The 900 s fixture lease and 600 s slot start one second earlier.
    return {name: Grant(name, 1, 1, 0, 0, 0, 899000, 599000, end, allowed,
                        issuer_verified=True, public=True)
            for name, allowed, end in (("mic", start.mic, 60000),
                                       ("captions", start.captions, 60000),
                                       ("cue", start.indicator == "go", 1000))}


class Qualification(unittest.TestCase):
    def opened(self, grant):
        s = Sink(grant.channel)
        self.assertTrue(s.arm(1, reconciled=True, fresh_start=True))
        self.assertFalse(s.heartbeat(0, 1, 0))
        self.assertTrue(s.deliver(0, grant))
        return s

    def closed(self, s, t):
        self.assertFalse(s.emit(t, 1, 1))
        self.assertFalse(s.live or s.pending or s.armed)

    def test_process_stalls(self):
        for channel, g in fixture().items():
            for stalled, limit in (("producer", 300), ("watchdog", 200), ("both", 200)):
                with self.subTest(channel=channel, stalled=stalled):
                    s = self.opened(g)
                    if stalled == "producer":
                        self.assertTrue(s.heartbeat(150, 1, 150))
                    if stalled == "watchdog":
                        self.assertTrue(s.deliver(150, replace(g, sequence=2, issued=150, capture=150)))
                    self.assertTrue(s.check(limit - 1))
                    self.closed(s, limit)
                    self.assertFalse(s.heartbeat(limit, 1, limit))
                    self.assertFalse(s.deliver(limit, replace(g, sequence=3, issued=limit, capture=limit)))

    def test_independent_deadlines_and_buffer_discard(self):
        grants = fixture()
        sinks = {k: self.opened(replace(g, channel_end=t))
                 for (k, g), t in zip(grants.items(), (120, 80, 40))}
        for t in (39, 40, 79, 80, 119, 120):
            for k, end in (("mic", 120), ("captions", 80), ("cue", 40)):
                self.assertEqual(sinks[k].emit(t, 1, 1), t < end)
                self.assertEqual(sinks[k].pending, t < end)

    def test_earliest_absolute_expiry_including_delivery_delay(self):
        for g in fixture().values():
            for field in ("lease_end", "hard_end", "channel_end", "capture", "authority_sample"):
                s = Sink(g.channel)
                s.arm(1, reconciled=True, fresh_start=True)
                s.heartbeat(1000, 1, 1000)
                msg = replace(g, issued=1000, capture=1000, authority_sample=1000, channel_end=2000)
                msg = replace(msg, **{field: 100 if field in ("capture", "authority_sample") else 1100})
                self.assertTrue(s.deliver(1090, msg))
                self.assertTrue(s.emit(1099, 1, 1))
                self.closed(s, 1100)

    def test_revoke_privacy_unknown_or_invalid_message(self):
        for g in fixture().values():
            for change in (dict(public=False), dict(public=None), dict(issuer_verified=False),
                           dict(issuer_verified=1), dict(allowed=False), dict(allowed=None),
                           dict(sequence=1), dict(generation=2), dict(capture=0), dict(issued=101),
                           dict(lease_end=100), dict(hard_end=600000), dict(channel_end=float("nan"))):
                s = self.opened(g)
                update = replace(g, sequence=2, issued=100, capture=100)
                self.assertFalse(s.deliver(100, replace(update, **change)), change)
                self.closed(s, 100)
                self.assertFalse(s.deliver(101, update))

    def test_late_replacement_and_replayed_heartbeat(self):
        for g in fixture().values():
            s = self.opened(g)
            self.assertFalse(s.heartbeat(100, 1, 0))
            self.closed(s, 100)
            s = self.opened(g)
            self.assertFalse(s.deliver(200, replace(g, sequence=2, issued=199, capture=199)))
            self.closed(s, 200)

    def test_restart_clock_fault_and_delayed_completion(self):
        for g in fixture().values():
            s = self.opened(g)
            self.assertTrue(s.check(50))
            self.closed(s, 49)
            self.assertFalse(s.arm(1, reconciled=True, fresh_start=True))
            self.assertFalse(s.arm(2, fresh_start=True))
            self.assertFalse(s.arm(2, reconciled=True))
            self.assertTrue(s.arm(2, reconciled=True, fresh_start=True))
            self.assertFalse(s.heartbeat(60, 2, 60))
            self.assertTrue(s.deliver(60, replace(g, generation=2, issued=60, capture=60, authority_sample=60)))
            self.assertFalse(s.emit(61, 1, 1))
            self.assertFalse(s.deliver(62, g))
            self.closed(s, 62)

    def test_caption_revocation_leaves_other_permissions_independent(self):
        grants = fixture()
        sinks = {k: self.opened(g) for k, g in grants.items()}
        sinks["captions"].close()
        self.closed(sinks["captions"], 1)
        self.assertTrue(sinks["mic"].check(1))
        self.assertTrue(sinks["cue"].check(1))

    def test_cross_channel_and_privacy_cut(self):
        grants = fixture()
        for k, g in grants.items():
            s = self.opened(g)
            wrong = "captions" if k == "mic" else "mic"
            self.assertFalse(s.deliver(10, replace(g, channel=wrong, sequence=2, issued=10, capture=10)))
            self.closed(s, 10)
        sinks = [self.opened(g) for g in grants.values()]
        # Direct independent privacy trip, no further producer message.
        for s in sinks:
            s.close()
            self.closed(s, 1)
            self.assertFalse(s.heartbeat(2, 1, 2))

    def test_cue_deadlines_survive_continuous_refresh(self):
        v = Venue()
        v.start()
        wrap = v.run(2, 61)
        self.assertEqual(wrap.indicator, "wrap")
        for duration in (1000, 60000):
            g = replace(fixture()["cue"], channel_end=duration)
            s = self.opened(g)
            for t in range(100, duration, 100):
                self.assertTrue(s.heartbeat(t, 1, t))
                self.assertTrue(s.deliver(t, replace(g, sequence=t // 100 + 1, issued=t,
                                                    capture=t, authority_sample=t)))
            self.assertTrue(s.check(duration - 1))
            self.closed(s, duration)

    def test_cold_restart_needs_external_reconciliation(self):
        for name, g in fixture().items():
            s = Sink(name)
            self.assertFalse(s.heartbeat(0, 1, 0))
            self.assertFalse(s.deliver(0, g))
            self.closed(s, 0)
            self.assertFalse(s.arm(2, fresh_start=True))
            self.assertTrue(s.arm(2, reconciled=True, fresh_start=True))
            self.assertFalse(s.heartbeat(1, 1, 1))
            self.closed(s, 1)
