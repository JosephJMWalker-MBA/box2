#!/usr/bin/env python3
"""Offline test of the Box2 Friday kit in a real OBS (Linux, virtual display, no network output).

It is not part of CI: it needs OBS Studio 30+ with obs-websocket and Lua, Xvfb, GStreamer's RTSP server
(python3-gi, gir1.2-gst-rtsp-server-1.0, plugins good/ugly/libav) and the obsws-python package. It never streams: the profile has no
stream key and the test fails if any stream output becomes active. It records locally to a scratch folder.

    python3 tools/obs_friday/offline_obs_test.py --kit KIT_DIR --package PACKAGE_DIR --work WORK_DIR

KIT_DIR is a kit built by build_kit.py; PACKAGE_DIR is the media package that the kit's current/ was built
from (its MANIFEST.json, cards and images are the expected pictures). Picture This pictures are compared as
numbers only: no Picture This frame or image is written to disk or shown.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import obsws_python as obsws
from PIL import Image

RESULTS = []
RTSP_PORT = 8554
WS_PORT = 4466


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}", flush=True)
    return ok


def rtsp_server_cmd():
    code = r'''
import gi, sys
gi.require_version("Gst", "1.0"); gi.require_version("GstRtspServer", "1.0")
from gi.repository import Gst, GstRtspServer, GLib
Gst.init(None)
srv = GstRtspServer.RTSPServer(); srv.set_service("%d")
f = GstRtspServer.RTSPMediaFactory()
f.set_launch("( videotestsrc pattern=ball is-live=true ! video/x-raw,width=1280,height=720,framerate=30/1 ! "
             "x264enc tune=zerolatency speed-preset=ultrafast key-int-max=30 bitrate=2000 ! "
             "rtph264pay name=pay0 pt=96  audiotestsrc wave=sine freq=1000 volume=0.3 is-live=true ! "
             "audioconvert ! audioresample ! avenc_aac ! rtpmp4gpay name=pay1 pt=97 )")
f.set_shared(True)
srv.get_mount_points().add_factory("/stage", f)
srv.attach(None)
print("rtsp ready", flush=True)
GLib.MainLoop().run()
''' % RTSP_PORT
    # python3-gi is built for one Python version; use the first interpreter that can load it.
    for py in ("/usr/bin/python3.12", "/usr/bin/python3"):
        if Path(py).exists() and subprocess.run([py, "-c", "import gi"], capture_output=True).returncode == 0:
            return [py, "-c", code]
    sys.exit("no Python with python3-gi found for the RTSP stand-in")


def img_from(resp):
    data = resp.image_data.split(",", 1)[1]
    return Image.open(io.BytesIO(base64.b64decode(data))).convert("RGBA")


def rgb_on_black(im):
    bg = Image.new("RGBA", im.size, (0, 0, 0, 255))
    return Image.alpha_composite(bg, im).convert("RGB")


def mad(a, b):
    a = np.asarray(a.convert("RGB").resize((320, 180)), dtype=np.int16)
    b = np.asarray(b.convert("RGB").resize((320, 180)), dtype=np.int16)
    return float(np.abs(a - b).mean())


def mean_level(im):
    return float(np.asarray(im.convert("RGB"), dtype=np.int16).mean())


class Harness:
    def __init__(self, kit: Path, package: Path, work: Path):
        self.kit, self.package, self.work = kit, package, work
        self.procs = []
        self.manifest = json.loads((package / "MANIFEST.json").read_text())
        self.seg = {s["id"]: s for s in self.manifest["segments"]}
        self.timeline = []  # (monotonic, program scene)

    # --- setup ---------------------------------------------------------------------------------
    def prepare(self, t0: datetime):
        cfg = self.work / "config" / "obs-studio"
        (cfg / "basic" / "scenes").mkdir(parents=True)
        (cfg / "basic" / "profiles" / "Box2_Friday").mkdir(parents=True)
        (cfg / "plugin_config" / "obs-websocket").mkdir(parents=True)
        self.rec_dir = self.work / "recordings"
        self.rec_dir.mkdir()
        (cfg / "global.ini").write_text(
            "[General]\nFirstRun=false\nLastVersion=503316482\nEnableAutoUpdates=false\nConfirmOnExit=false\n"
            "[Basic]\nProfile=Box2 Friday\nProfileDir=Box2_Friday\nSceneCollection=Box2 Friday\n"
            "SceneCollectionFile=Box2_Friday\nConfigOnNewProfile=false\n"
            # obs-websocket 5.3 (OBS 30.0) reads its settings here; later versions use plugin_config below.
            "[OBSWebSocket]\nFirstLoad=false\nServerEnabled=true\nServerPort=%d\nAlertsEnabled=false\n"
            "AuthRequired=false\nServerPassword=\n" % WS_PORT)
        (cfg / "basic" / "profiles" / "Box2_Friday" / "basic.ini").write_text(
            "[General]\nName=Box2 Friday\n[Video]\nBaseCX=1280\nBaseCY=720\nOutputCX=1280\nOutputCY=720\n"
            "FPSType=0\nFPSCommon=30\n[Audio]\nSampleRate=48000\nChannelSetup=Stereo\n"
            "[Output]\nMode=Simple\n[SimpleOutput]\nFilePath=%s\nRecFormat2=mkv\nRecQuality=Stream\n"
            "VBitrate=2500\nABitrate=160\nStreamEncoder=x264\nRecEncoder=x264\nPreset=ultrafast\n" % self.rec_dir)
        (cfg / "plugin_config" / "obs-websocket" / "config.json").write_text(json.dumps({
            "alerts_enabled": False, "auth_required": False, "first_load": False, "server_enabled": True,
            "server_password": "", "server_port": WS_PORT}))
        coll = json.loads((self.kit / "obs" / "Box2_Friday.json").read_text())
        for s in coll["sources"]:
            if s["name"] == "Stage Camera":  # the operator's step: enter the camera's address in OBS
                s["settings"]["input"] = f"rtsp://user:pass@127.0.0.1:{RTSP_PORT}/stage"
        self.t = {k: (t0 + timedelta(seconds=v)).strftime("%H:%M:%S")
                  for k, v in (("t_opening", 20), ("t_newsroom", 40), ("t_roasts", 80))}
        self.t_epoch = {k: (t0 + timedelta(seconds=v)).timestamp() for k, v in (("t_opening", 20), ("t_newsroom", 40), ("t_roasts", 80))}
        coll["modules"]["scripts-tool"][0]["settings"] = dict(self.t, window_seconds=15)
        (cfg / "basic" / "scenes" / "Box2_Friday.json").write_text(json.dumps(coll))
        self.cfg = cfg

    def start(self):
        env = dict(os.environ, DISPLAY=":97", XDG_CONFIG_HOME=str(self.work / "config"), LIBGL_ALWAYS_SOFTWARE="1")
        self.procs.append(subprocess.Popen(["Xvfb", ":97", "-screen", "0", "1920x1080x24", "-nolisten", "tcp"],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1.5)
        self.rtsp = subprocess.Popen(rtsp_server_cmd(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.rtsp.stdout.readline()
        self.obs = subprocess.Popen(["obs", "--disable-shutdown-check", "--disable-updater", "--disable-missing-files-check",
                                     "--collection", "Box2 Friday", "--profile", "Box2 Friday"],
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            try:
                self.cl = obsws.ReqClient(host="127.0.0.1", port=WS_PORT, timeout=5)
                return
            except Exception:
                time.sleep(0.5)
        raise SystemExit("OBS websocket did not come up")

    def stop(self):
        try:
            self.cl.disconnect()
        except Exception:
            pass
        for p in [self.obs, self.rtsp] + self.procs:
            try:
                p.send_signal(signal.SIGTERM)
                p.wait(timeout=10)
            except Exception:
                p.kill()

    # --- helpers ---------------------------------------------------------------------------------
    def program(self):
        return self.cl.get_current_program_scene().current_program_scene_name

    def shot(self, source, w=640, h=360):
        return rgb_on_black(img_from(self.cl.get_source_screenshot(source, "png", w, h, -1)))

    KEYS = {"box2_arm": "OBS_KEY_A", "box2_disarm": "OBS_KEY_D", "box2_privacy": "OBS_KEY_P",
            "box2_prompt_next": "OBS_KEY_RIGHT", "box2_prompt_prev": "OBS_KEY_LEFT", "box2_prompt_hold": "OBS_KEY_H",
            "box2_news_clear": "OBS_KEY_0"}
    KEYS.update({f"box2_news_{i:02d}": f"OBS_KEY_{i}" for i in range(1, 9)})

    def hotkey(self, name):
        """Press the operator's key combination (Control+Option/Alt + key) as the keyboard would."""
        self.cl.trigger_hotkey_by_key_sequence(self.KEYS[name], False, True, True, False)
        time.sleep(0.6)

    def media(self, name):
        st = self.cl.get_media_input_status(name)
        return st.media_state, st.media_cursor, st.media_duration

    def wait_scene(self, name, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if self.program() == name:
                return time.time()
            time.sleep(0.1)
        return None

    def asset(self, seg, idx, kind):
        a = self.seg[seg]["assets"][idx]
        return Image.open(self.package / a["card" if kind == "card" else "image"]).convert("RGB")

    def news_visible(self):
        return [i["sourceName"] for i in self.cl.get_scene_item_list("Prompt · Newsroom").scene_items if i["sceneItemEnabled"]]

    def log_text(self):
        logs = sorted((self.cfg / "logs").glob("*.txt"))
        return logs[-1].read_text(errors="replace") if logs else ""

    # --- the run ---------------------------------------------------------------------------------
    def run(self):
        cl = self.cl
        time.sleep(4)
        scenes = [s["sceneName"] for s in cl.get_scene_list().scenes]
        check("T1 collection loads with all scenes", all(n in scenes for n in (
            "0 PRIVACY", "1 Standby", "2 Opening", "3 Newsroom", "4 Yurrmom Roasts", "5 Picture This", "6 After Hours",
            "7 Intermission", "8 Closing", "APPLE TV · Stage Display")), f"{len(scenes)} scenes")
        special = cl.get_special_inputs()
        globals_ = [getattr(special, k) for k in ("desktop1", "desktop2", "mic1", "mic2", "mic3", "mic4")]
        check("T1 no global desktop audio or microphone inputs", not any(globals_), str(globals_))
        log = self.log_text()
        check("T1 control script loaded", "Box2: control script loaded (disarmed)" in log)
        check("T1 starts on 1 Standby, disarmed", self.program() == "1 Standby")
        check("T1 stream output inactive", not cl.get_stream_status().output_active)

        sd = self.shot("APPLE TV · Stage Display")
        check("T2 Apple TV display is black before any segment", mean_level(sd) < 1.0, f"mean {mean_level(sd):.2f}")
        pt_prompt = self.shot("Prompt · Picture This")
        check("T2 no Picture This frame exists before its segment", mean_level(pt_prompt) < 1.0,
              f"mean {mean_level(pt_prompt):.2f} (numeric only)")

        cl.start_record()
        rec_t0 = time.time()
        self.marks = [(0.0, "1 Standby")]

        # Guard: the 20 s step must not fire from the wrong scene.
        cl.set_current_program_scene("7 Intermission")
        self.marks.append((time.time() - rec_t0, "7 Intermission"))
        self.hotkey("box2_arm")
        check("T3 arm accepted", "Box2: show ARMED" in self.log_text())
        while time.time() < self.t_epoch["t_opening"] + 4:
            time.sleep(0.2)
        check("T3 schedule does not override a manual scene", self.program() == "7 Intermission", self.program())
        cl.set_current_program_scene("1 Standby")
        self.marks.append((time.time() - rec_t0, "1 Standby"))
        t_open = self.wait_scene("2 Opening", 8)
        check("T3 step fires once its expected scene is back, inside the window", t_open is not None)
        self.marks.append((time.time() - rec_t0, "2 Opening"))
        cd = cl.get_input_settings("Text · Countdown").input_settings.get("text", "")
        check("T3 countdown text runs", cd.startswith("Starts in 00:"), repr(cd))

        t_news = self.wait_scene("3 Newsroom", self.t_epoch["t_newsroom"] - time.time() + 3)
        check("T3 2 Opening -> 3 Newsroom on time", t_news is not None and abs(t_news - self.t_epoch["t_newsroom"]) < 1.5,
              f"{(t_news or 0) - self.t_epoch['t_newsroom']:+.2f} s")
        self.marks.append((time.time() - rec_t0, "3 Newsroom"))

        time.sleep(1.5)
        self.hotkey("box2_news_03")
        check("T4 news 03 shown alone", self.news_visible() == ["News 03"], str(self.news_visible()))
        ref = Image.open(self.kit / "current" / "news" / "03.jpg")
        sd = self.shot("APPLE TV · Stage Display")
        check("T4 Apple TV shows news 03", mad(sd, ref) < 6, f"diff {mad(sd, ref):.2f}")
        prog = self.shot("3 Newsroom", 1280, 720).crop((696, 24, 696 + 560, 24 + 315))
        check("T4 program panel shows the same graphic", mad(prog, ref) < 8, f"diff {mad(prog, ref):.2f}")
        self.hotkey("box2_news_05")
        check("T4 news 05 replaces 03", self.news_visible() == ["News 05"], str(self.news_visible()))
        self.hotkey("box2_news_clear")
        check("T4 clear hides all graphics", self.news_visible() == [], str(self.news_visible()))
        self.hotkey("box2_news_08")
        check("T4 cue for an empty slot (no graphic 08 this week) is refused", self.news_visible() == []
              and "news 08 ignored: no graphic in this week's set" in self.log_text(), str(self.news_visible()))
        self.hotkey("box2_news_02")

        t_ro = self.wait_scene("4 Yurrmom Roasts", self.t_epoch["t_roasts"] - time.time() + 3)
        check("T3 3 Newsroom -> 4 Yurrmom Roasts on time", t_ro is not None and abs(t_ro - self.t_epoch["t_roasts"]) < 1.5,
              f"{(t_ro or 0) - self.t_epoch['t_roasts']:+.2f} s")
        self.marks.append((time.time() - rec_t0, "4 Yurrmom Roasts"))
        time.sleep(0.8)
        check("T4 graphic cleared when the Newsroom ended", self.news_visible() == [], str(self.news_visible()))
        self.hotkey("box2_news_01")
        check("T4 news cue ignored outside the Newsroom", self.news_visible() == [], str(self.news_visible()))

        st, cur, dur = self.media("Media · Roasts")
        check("T5 Roasts video starts from the beginning on entry", st == "OBS_MEDIA_STATE_PLAYING" and cur < 4000 and dur == 1800000,
              f"{st} {cur} ms of {dur}")
        while self.media("Media · Roasts")[1] < 1200:
            time.sleep(0.1)
        sd = self.shot("APPLE TV · Stage Display")
        check("T5 Apple TV shows Roasts card 1", mad(sd, self.asset("roasts", 0, "card")) < 6, f"diff {mad(sd, self.asset('roasts', 0, 'card')):.2f}")
        time.sleep(3.0)
        sd, prog = self.shot("APPLE TV · Stage Display"), self.shot("4 Yurrmom Roasts", 1280, 720).crop((648, 189, 648 + 608, 189 + 342))
        img1 = self.asset("roasts", 0, "image")
        check("T5 Apple TV and program show the same Roasts image 1", mad(sd, img1) < 6 and mad(prog, img1) < 8,
              f"display {mad(sd, img1):.2f}, program {mad(prog, img1):.2f}")
        pt_prompt = self.shot("Prompt · Picture This")
        check("T5 Picture This still closed during Roasts", mean_level(pt_prompt) < 1.0, "numeric only")
        self.prog_roasts = self.shot("4 Yurrmom Roasts", 1280, 720)

        self.hotkey("box2_prompt_next")
        _, cur, _ = self.media("Media · Roasts")
        check("T6 next prompt jumps to prompt 2", 120000 <= cur < 124000, f"{cur} ms")
        time.sleep(0.8)
        sd = self.shot("APPLE TV · Stage Display")
        check("T6 Apple TV shows card 2", mad(sd, self.asset("roasts", 1, "card")) < 6, f"diff {mad(sd, self.asset('roasts', 1, 'card')):.2f}")
        self.hotkey("box2_prompt_prev")
        _, cur, _ = self.media("Media · Roasts")
        check("T6 previous prompt returns to prompt 1", cur < 4000, f"{cur} ms")
        time.sleep(4)
        self.hotkey("box2_prompt_hold")
        st, c1, _ = self.media("Media · Roasts")
        time.sleep(2)
        _, c2, _ = self.media("Media · Roasts")
        check("T6 hold pauses the video", st == "OBS_MEDIA_STATE_PAUSED" and abs(c2 - c1) < 100, f"{st} {c1}->{c2}")
        self.hotkey("box2_prompt_hold")
        check("T6 hold again resumes", self.media("Media · Roasts")[0] == "OBS_MEDIA_STATE_PLAYING")
        # Leave for privacy well past the first keyframe, so a lost resume (restart at 0) cannot pass.
        cl.set_media_input_cursor("Media · Roasts", 135000)
        time.sleep(2)
        before = self.media("Media · Roasts")[1]

        self.hotkey("box2_privacy")
        self.marks.append((time.time() - rec_t0, "0 PRIVACY"))
        check("T7 privacy hotkey cuts to 0 PRIVACY", self.program() == "0 PRIVACY")
        check("T7 privacy disarms the schedule", "Box2: show DISARMED (0 PRIVACY on air)" in self.log_text())
        time.sleep(3)
        cl.set_current_program_scene("4 Yurrmom Roasts")
        self.marks.append((time.time() - rec_t0, "4 Yurrmom Roasts"))
        time.sleep(4)
        _, after, _ = self.media("Media · Roasts")
        # OBS seeks to the keyframe at or before the target (keyframes 10 s apart in this package).
        check("T7 back from privacy, the video resumes where it was (keyframe precision)",
              before - 11000 <= after <= before + 4000, f"left at {before} ms, now {after} ms after 4 s")

        self.hotkey("box2_arm")
        cl.set_media_input_cursor("Media · Roasts", 1797000)
        t_pt = self.wait_scene("5 Picture This", 25)
        check("T8 Roasts video end -> 5 Picture This (armed)", t_pt is not None)
        self.marks.append((time.time() - rec_t0, "5 Picture This"))
        time.sleep(1.0)
        st, cur, dur = self.media("Media · Picture This")
        check("T8 Picture This starts from the beginning", st == "OBS_MEDIA_STATE_PLAYING" and cur < 4000 and dur == 1800000,
              f"{st} {cur} ms of {dur}")
        while self.media("Media · Picture This")[1] < 1200:
            time.sleep(0.1)
        sd, prog = self.shot("APPLE TV · Stage Display"), self.shot("5 Picture This", 1280, 720).crop((648, 189, 648 + 608, 189 + 342))
        c = self.asset("picture-this", 0, "card")
        check("T8 Apple TV and program show Picture This card 1 (numbers only)", mad(sd, c) < 6 and mad(prog, c) < 8,
              f"display {mad(sd, c):.2f}, program {mad(prog, c):.2f}")
        time.sleep(3.0)
        sd = self.shot("APPLE TV · Stage Display")
        i1 = self.asset("picture-this", 0, "image")
        check("T8 Apple TV shows Picture This image 1 (numbers only)", mad(sd, i1) < 6, f"diff {mad(sd, i1):.2f}")
        rp = self.shot("Prompt · Roasts")
        check("T8 Roasts closed after its segment", mean_level(rp) < 1.0)
        del sd, prog, c, i1

        cl.set_media_input_cursor("Media · Picture This", 1797000)
        t_ah = self.wait_scene("6 After Hours", 25)
        check("T8 Picture This end -> 6 After Hours", t_ah is not None)
        self.marks.append((time.time() - rec_t0, "6 After Hours"))
        time.sleep(1.5)
        sd = self.shot("APPLE TV · Stage Display")
        check("T8 Apple TV black again after the segments", mean_level(sd) < 1.0, f"mean {mean_level(sd):.2f}")

        a = self.shot("Stage Camera", 320, 180)
        time.sleep(1)
        b = self.shot("Stage Camera", 320, 180)
        check("T9 camera stand-in is live over RTSP", mad(a, b) > 0.5, f"frame change {mad(a, b):.2f}")
        self.rtsp.send_signal(signal.SIGTERM)
        self.rtsp.wait(timeout=10)
        time.sleep(6)
        self.rtsp = subprocess.Popen(rtsp_server_cmd(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.rtsp.stdout.readline()
        recovered = False
        for _ in range(30):
            time.sleep(1)
            a = self.shot("Stage Camera", 320, 180)
            time.sleep(0.5)
            b = self.shot("Stage Camera", 320, 180)
            if mad(a, b) > 0.5:
                recovered = True
                break
        check("T9 camera reconnects by itself after a 6 s outage", recovered)

        cl.set_current_program_scene("8 Closing")
        self.marks.append((time.time() - rec_t0, "8 Closing"))
        time.sleep(3)
        self.rec_path = cl.stop_record().output_path
        check("T10 stream output never active", not cl.get_stream_status().output_active)
        self.final_log = self.log_text()

    def analyse_recording(self):
        """Program audio: the camera's tone (the stand-in microphone) only in stage scenes."""
        wav = self.work / "rec.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", self.rec_path, "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", str(wav)],
                       check=True)
        pcm = np.frombuffer(wav.read_bytes(), dtype=np.int16).astype(np.float32)
        stage = {"3 Newsroom", "4 Yurrmom Roasts", "5 Picture This", "6 After Hours"}
        marks = self.marks + [(len(pcm) / 8000.0, "end")]
        bad = []
        for (t1, scene), (t2, _) in zip(marks, marks[1:]):
            a, b = int((t1 + 1.0) * 8000), int((t2 - 1.0) * 8000)  # skip 1 s around each transition
            if b - a < 4000:
                continue
            rms = float(np.sqrt(np.mean(pcm[a:b] ** 2)))
            dbfs = 20 * np.log10(max(rms, 1e-3) / 32768.0)
            expect_sound = scene in stage
            ok = (dbfs > -40) if expect_sound else (dbfs < -70)
            print(f"    {t1:7.1f}-{t2:7.1f} s  {scene:<18} {dbfs:7.1f} dBFS  {'sound' if expect_sound else 'silence'} expected  {'ok' if ok else 'WRONG'}")
            if not ok:
                bad.append(scene)
        check("T10 microphone audio only in stage scenes (local recording)", not bad, ", ".join(bad))
        wav.unlink()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kit", type=Path, required=True)
    ap.add_argument("--package", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    a = ap.parse_args()
    if a.work.exists():
        shutil.rmtree(a.work)
    a.work.mkdir(parents=True)
    h = Harness(a.kit.resolve(), a.package.resolve(), a.work.resolve())
    h.prepare(datetime.now() + timedelta(seconds=35))
    h.start()
    try:
        h.run()
        h.analyse_recording()
    finally:
        h.stop()
    log = getattr(h, "final_log", "")
    box2_lines = [ln for ln in log.splitlines() if "Box2:" in ln or "[Lua]" in ln and "error" in ln.lower()]
    (a.work / "box2_log_lines.txt").write_text("\n".join(box2_lines) + "\n")
    errors = [ln for ln in log.splitlines() if "box2_friday.lua" in ln and ("error" in ln.lower() or "attempt to" in ln)]
    check("T11 no Lua errors in the OBS log", not errors, "; ".join(errors[:3]))
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    (a.work / "results.json").write_text(json.dumps([{"check": n, "pass": ok, "detail": d} for n, ok, d in RESULTS], indent=1))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
