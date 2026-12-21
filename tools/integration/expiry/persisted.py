"""Synthetic 10 fps / 48 kHz fixture only. Count decoded media, including padding."""
import csv
import json
import subprocess


def persisted(case, recorder, end, sid):
    case.assertFalse(recorder.relay.is_alive())
    case.assertIsNotNone(recorder.source.poll())
    case.assertIsNotNone(recorder.proc.poll())
    store = case.home.store()
    session = store.require(sid)
    video = audio = 0
    with recorder.list_path.open() as src:
        mux_end = max(float(row[2]) for row in csv.reader(src))
    last = {}
    for seg in store.segments(sid):
        path = store.segment_path(session, seg)
        data = subprocess.check_output([
            "ffprobe", "-v", "error", "-show_frames", "-show_entries",
            "frame=media_type,best_effort_timestamp_time,nb_samples", "-of", "json", str(path)
        ], timeout=10)
        frames = json.loads(data)["frames"]
        for f in frames:
            kind = f["media_type"]
            pts = float(f["best_effort_timestamp_time"])
            if kind == "audio":
                audio += int(f["nb_samples"])
            elif kind == "video":
                video += 1
            last[kind] = pts
    elapsed = end-recorder.source_start
    print("PERSISTED", dict(elapsed=elapsed, mux_end=mux_end, frames=video, samples=audio, last_segment_pts=last,
          video_end_ms=round((video/10-elapsed)*1000, 3),
          audio_end_ms=round((audio/48000-elapsed)*1000, 3)), flush=True)
    case.assertLessEqual(mux_end, elapsed)
    case.assertGreater(video, 0)
    case.assertGreater(audio, 0)
    case.assertLessEqual(video/10, elapsed)
    case.assertLessEqual(audio/48000, elapsed)
