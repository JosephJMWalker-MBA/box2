"""One read-only Twitch check from an operator machine. No stream service, network listener or settings writes."""
from __future__ import annotations

import argparse
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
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


def _shape(path, raw, now):
    """Diagnostic only. Return fixed labels, never provider text, headers, IDs or URLs."""
    endpoint = path.partition("?")[0]
    if endpoint != "/helix/streams":
        return "validation_response" if endpoint == "/oauth2/validate" else "other_response"
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):
        return "streams_json"
    if not isinstance(obj, dict) or not isinstance(obj.get("data"), list):
        return "streams_schema"
    if obj.get("error"):
        return "streams_error"
    if "pagination" not in obj:
        return "pagination_missing"
    if obj["pagination"] != {}:
        return "pagination_unexpected"
    if len(obj["data"]) > 1:
        return "multiple_streams"
    if not obj["data"]:
        return "empty_response"
    row = obj["data"][0]
    if not isinstance(row, dict):
        return "row_schema"
    uid = parse_qs(urlsplit(path).query).get("user_id")
    if (not isinstance(row.get("user_login"), str) or row["user_login"].lower() != H.LOGIN
            or [row.get("user_id")] != uid):
        return "channel_mismatch"
    if row.get("type") != "live" or not H.numeric(row.get("id")):
        return "stream_identity"
    try:
        start = datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))
        if not start.tzinfo or start.timestamp() > now + 5:
            return "start_time"
    except (KeyError, ValueError, AttributeError, TypeError, OverflowError, OSError):
        return "start_time"
    return "unclassified"


def observe(folder, count=3, *, clock=time.time, sleep=time.sleep, call=read_only):
    if type(count) is not int or not 1 <= count <= 5:
        raise ValueError("one to five checks")
    def inspect(host, method, path, headers, body):
        nonlocal detail
        response = call(host, method, path, headers, body)
        # Inspect only the bounded response already requested. Helix alone decides status.
        try:
            if response[0] == 200 and len(response[2]) <= 131072:
                detail = _shape(path, response[2], started)
        except Exception:
            detail = "unclassified"
        return response

    api = H.Helix(folder, call=inspect, clock=clock)
    identity = None
    for i in range(count):
        if i:
            sleep(H.POLL)
        detail = "unclassified"
        started = clock()
        sample = api.poll()
        poll_detail = detail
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
        if result["reason"] == "invalid_response":
            result["diagnostic"] = poll_detail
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
