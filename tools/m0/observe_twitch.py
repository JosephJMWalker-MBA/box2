"""One read-only Twitch check from an operator machine. No stream service, network listener or settings writes."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

from tools.jetson import box2_helix as H


def read_only(host, method, path, headers, body):
    if method != "GET" or body is not None or (host, path.partition("?")[0]) not in (
            ("id.twitch.tv", "/oauth2/validate"), ("api.twitch.tv", "/helix/streams"),
            ("api.twitch.tv", "/helix/videos")):
        raise ValueError("read-only observation")
    return H.request(host, method, path, headers, body)


def observe(folder, count=3, *, clock=time.time, sleep=time.sleep, call=read_only):
    if type(count) is not int or not 1 <= count <= 5:
        raise ValueError("one to five checks")
    api = H.Helix(folder, call=call, clock=clock)
    identity = None
    for i in range(count):
        if i:
            sleep(H.POLL)
        sample = api.poll()
        archive = "unchecked"
        if sample.state == "live" and sample.fresh(clock()):
            mapping = api.archives({sample.stream})
            if mapping is not None:
                archive = "observed" if mapping.get(sample.stream) else "no_unique_match"
        fresh = sample.fresh(clock())
        live = fresh and sample.state == "live"
        result = dict(checked=sample.at, platform=sample.state if fresh else "unknown",
                      reason=sample.reason if fresh else "stale",
                      same_stream=(sample.stream == identity) if live and identity else None,
                      archive=archive if live else "unchecked", playback="unverified",
                      finalization="unverified")
        yield result
        if sample.reason in ("authorization_required", "rate_limited"):
            return
        if live:
            identity = sample.stream


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--home", type=Path, required=True, help="private directory containing delivery-oauth.json")
    p.add_argument("--count", type=int, choices=range(1,6), default=3)
    args = p.parse_args(argv)
    for result in observe(args.home,args.count):
        print(json.dumps(result,sort_keys=True), flush=True)
    return {"unknown": 2, "offline": 3, "live": 0}[result["platform"]]


if __name__ == "__main__":
    raise SystemExit(main())
