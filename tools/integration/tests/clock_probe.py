"""Disposable P1R fixture only. Numeric events on a shared monotonic timeline."""
import time
from collections import deque

events = deque(maxlen=30000)
origin = time.monotonic_ns()


def mark(kind, *values):
    events.append((time.monotonic_ns() - origin, kind, *values))


def begin():
    return time.monotonic_ns(), time.thread_time_ns()


def end(kind, start):
    mark(kind, (time.monotonic_ns()-start[0])/1e6, (time.thread_time_ns()-start[1])/1e6)


def summarize(rows):
    rows = sorted(rows, key=lambda x: x[0])
    if len(rows) >= events.maxlen:
        raise ValueError("trace overflow")
    boundary, = [r[0] for r in rows if r[1] == "boundary"]
    result = {}
    for phase, subset in (("startup", [r for r in rows if r[0] < boundary]),
                          ("steady", [r for r in rows if r[0] >= boundary])):
        def group(key):
            return [r for r in subset if r[1] == key]

        frames = group("frame")
        samples = group("sample")
        # Each published sample carries a frame serial, even if polled twice.
        lookup = {r[2]: r for r in rows if r[1] == "frame"}
        for _, _, serial, offset in samples:
            if lookup[serial][3] != offset:
                raise ValueError("sample mismatch")
        observed = [lookup[r[2]] for r in samples] or frames

        def explain(r):
            ns, _, serial, offset, ref, video, repeats, interval, render, pipe, tail = r
            residual = ref - video
            return dict(ms=round(ns/1e6), offset=offset, before_repeats=residual+repeats*interval,
                        repeats=repeats, residual=residual, audio_during_tail=offset-residual,
                        render=round(render, 1), first_pipe=round(pipe, 1), tail=round(tail, 1))

        misses = []
        for ns, _, depth, late in group("miss")[:5]:
            nearby = [((t-ns)/1e6, k, *v) for t, k, *v in rows
                      if abs(t-ns) < 100000000 and k in ("push", "take", "producer_late", "audio")]
            misses.append([round(ns/1e6, 2), depth, round(late, 2),
                           [[round(t, 2), k, *[round(x, 2) for x in v]] for t,k,*v in nearby]])
        peaks = {}
        for kind in ("render", "video", "audio", "flush", "controls", "take_cost", "wake", "late", "age", "producer_late"):
            peak = max(group(kind), key=lambda r: r[2])
            peaks[kind] = [round(peak[0]/1e6), *[round(v, 2) for v in peak[2:]]]
        first = {k: round(group(k)[0][0]/1e6, 2) for k in ("producer_late", "push", "take", "audio", "frame")}
        result[phase] = dict(first=first, frames=len(frames), polls=len(samples), misses=len(group("miss")),
                             depth=max(r[2] for r in group("push")), peak=peaks, context=misses,
                             extremes=[explain(f(observed, key=lambda r: r[3])) for f in (min, max)])
    return result
