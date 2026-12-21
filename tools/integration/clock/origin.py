"""Measure decoder delay by cross-correlation on deterministic synthetic stereo PCM."""
import json
from pathlib import Path
import subprocess
import tempfile
import numpy as np


def control():
    pcm = np.random.default_rng(407).integers(-8000, 8000, 48000, dtype=np.int16)
    source = np.repeat(pcm, 2).astype("<i2").tobytes()
    ref = pcm[:8192].astype(float)
    with tempfile.TemporaryDirectory() as tmp:
        for codec, ext, expected in (("pcm_s16le","wav",0), ("aac","flv",1024),
                                     ("aac","aac",1024), ("aac","m4a",0)):
            path = str(Path(tmp)/("control."+ext))
            ff = ["ffmpeg","-nostdin","-loglevel","error"]
            subprocess.run(ff+["-f","s16le","-ar","48000","-ac","2","-i","pipe:0","-c:a",codec,
                               "-b:a","128k",path], input=source, check=True, timeout=30)
            raw = subprocess.check_output(ff+["-i",path,"-ac","2","-ar","48000","-f","s16le","pipe:1"],
                                          timeout=30)
            y = np.frombuffer(raw, dtype="<i2")[::2].astype(float)
            lag = int(np.argmax(np.correlate(y[:10240], ref, "valid")))
            corr = float(np.corrcoef(ref, y[lag:lag+len(ref)])[0,1])
            packet = json.loads(subprocess.check_output(["ffprobe","-v","error","-read_intervals","%+#1",
                                "-show_packets","-of","json",path], timeout=30))["packets"][0]
            print("ORIGIN", ext, lag, round(corr, 4), packet.get("pts_time"), packet.get("side_data_list"))
            if lag != expected or corr < .5:
                raise ValueError("unexpected priming")


if __name__ == "__main__":
    control()
