#!/usr/bin/env python3
"""BOX2 stream box: NVR stage camera, stage mic + auto-ducking show mixer → Twitch + SSD clip buffer.

Supports two streaming modes:
1. "director" (default): Intelligent Stage Director AI framing, close-up tracking,
   floor/pet rejection, Box 2 privacy standby, auto-ducking show audio mixer,
   uninterrupted marathon streaming, and instant lossless SSD set clipping at 720p.
2. "passthrough": Original untouched raw camera feed.

Core commands:
  box2-stream on | test | off           set desired stream state (kept across reboots)
  box2-stream status                    show live stream, view, audio mix & clip status
  box2-stream marathon | vod-mode       longest uninterrupted stream vs 3-hour VOD drops
  box2-stream showtime                  9PM show mode: stage active + auto-ducking music
  box2-stream rehearse --public [min]   PUBLIC rehearsal: stage camera and mic ON AIR now (auto-reverts)
  box2-stream rehearse --private [min] [--title T] [--guest-consent REF]
                                        PRIVATE rehearsal: stage camera and mic recorded and transcribed on
                                        this device only; Twitch keeps house programming (nothing from the room)
  box2-stream finish [--then standby|auto|private] | cancel | save [SESSION] [--title T]
                                        end the rehearsal or recording (kept) / discard it / keep it for good
  box2-stream record start|stop         record a PUBLIC performance (public modes only)
  box2-stream restore-standby           end any session and put standby on air
  box2-stream session | sessions [list|show|restore|delete|purge]   active session, timers, archive
  box2-stream transcript SESSION [--filtered] [--format txt|srt|vtt|jsonl]   original or filtered text
  box2-stream transcribe SESSION [--retry-failed] | search WORDS | highlight SESSION START END [LABEL]
  box2-stream export SESSION [--dest DIR] [--no-media] [--zip] | verify-export FOLDER
  box2-stream preserve MINUTES [--ending-minutes-ago N]   keep recent broadcast before the ring expires
  box2-stream import-clips              register earlier saved clips as sessions (files unchanged)
  box2-stream capture-selftest [--asr] [--speech]   offline check of the session recorder (synthetic sources, temp folder)
  box2-stream audio-check SESSION [--all] [--json]   what a session's recorded audio contains, beside its transcript
  box2-stream audio-path [--json]       where the capture and the broadcast microphone take their audio (opens nothing)
  box2-stream acceptance-report [--out FILE]   read-only M5 acceptance evidence (no titles or transcript text)
  box2-stream sign [status|preview|save|list|restore V|clear]   wall-sign calibration (never moves the camera)
  box2-stream camera-probe [--json] [--raw] [--show-names] [--compare FILE] [--out FILE]
                                       read-only NVR/camera capabilities (every preset, monitor point, focus, light)
  box2-stream gateway [status|off|on|grant|revoke|grants|capabilities|try]   website/chat/agent command policy
  box2-stream link [status|once|run] | link key [new|list|revoke K]   outbound website link (no open port)
  box2-stream console-password          set the Director Console password (scrypt hash, mode 600)
  box2-stream console [--bind A --port N]   run the Director Console (127.0.0.1:8765 by default)
  box2-stream show status|arm|start [--end-rehearsal]|hold|end [--json]
                                        owner show controls (Issue #14): readiness, ARM before the show,
                                        START SHOW (verified on air), SAFE HOLD (private card), END (standby)
  box2-stream auto | done               resume the nightly schedule (9PM-2AM stage, otherwise standby)
  box2-stream stage | privacy           manual view lock without dropping stream (privacy = standby)
  box2-stream private                   room camera and microphone not acquired; house programming stays on air
  box2-stream nvr-ack                   record that you checked the NVR is not recording the room independently
  box2-stream select largest|left|right|center   choose the performer when two people are framed
  box2-stream mode                      current operating mode, authorities and next live window
  box2-stream audit [n]                 last n audit-log entries (mode and authority changes, commands)
  box2-stream music [auto|on|off|next|undertone|bed|walkup|vol <0..1>|onstage-vol <0..1>]   live music & mix control
  box2-stream sync-catalog              pull any new YurrMom.Com releases into rotation live
  box2-stream dj [status|spotify|rotate|suno|house|ad-every <m|off>|ad-now|skip-ad|launch]  Spotify Connect + Ad Scheduler
  box2-stream joke [list|add "text"|remove <n>]   manage live rotating stream & ticker jokes
  box2-stream theme [black_friday|thanksgiving|classic]   set broadcast seasonal theme live
  box2-stream mark-set                  mark start of a comedy set right now
  box2-stream clip [dur|--last-set] [label]   save lossless .mp4 clip without dropping stream
  box2-stream clips                     list recent detected sets and saved .mp4 clips
  box2-stream run                       the service loop (systemd runs this)
  box2-stream preflight [--json]        read-only installation check (no camera, NVR or Twitch access)
  box2-stream dry-run [--seconds N] [--view stage|privacy|private|private-rehearsal] [--keep]
                                        full pipeline on a synthetic source into a local file
                                        (no camera, microphone, NVR, Twitch, Spotify or network)

Secrets (NVR login, Twitch key) live only in config.json (mode 600) and in
process memory; nothing here prints or logs them.
"""
import collections
import concurrent.futures
import dataclasses
from datetime import datetime, timezone, timedelta, time as dtime
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# Code and data locations. Production keeps both in ~/box2-stream (the script's own folder);
# BOX2_HOME moves the data files (config, state, status, ticker, jokes, audit) for tests and dry runs.
CODE_DIR = Path(__file__).resolve().parent
HOME = Path(os.environ.get('BOX2_HOME') or CODE_DIR).expanduser()
CONFIG, STATE, STATUS = HOME / 'config.json', HOME / 'state.json', HOME / 'status.json'
JOKES_FILE = HOME / 'jokes.json'
TICKER_FILE = HOME / 'ticker.json'
AUDIT_FILE = HOME / 'audit.jsonl'
STALL_SECONDS = 20


def _find_tool(name):
    default = f'/usr/bin/{name}'
    return default if os.path.exists(default) else (shutil.which(name) or default)


FFMPEG = _find_tool('ffmpeg')
FFPROBE = _find_tool('ffprobe')

DEFAULT_SSD_ROOT = Path('/mnt/ssd')
DEFAULT_CLIP_BASE = (DEFAULT_SSD_ROOT / 'box2-clips') if DEFAULT_SSD_ROOT.exists() else (HOME / 'clips')
DEFAULT_MUSIC_DIR = (DEFAULT_SSD_ROOT / 'media' / 'box2-music') if DEFAULT_SSD_ROOT.exists() else (HOME / 'music')
DEFAULT_STAGE_BEDS_DIR = (DEFAULT_SSD_ROOT / 'media' / 'box2-stage-beds') if DEFAULT_SSD_ROOT.exists() else (HOME / 'stage-beds')
DEFAULT_ADS_DIR = (DEFAULT_SSD_ROOT / 'media' / 'box2-ads') if DEFAULT_SSD_ROOT.exists() else (HOME / 'ads')
AUDIO_EXTS = ('.mp3', '.wav', '.flac', '.m4a', '.aac', '.ogg', '.opus', '.mp4')

if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

try:
    import box2_radio
except ImportError:
    from tools.jetson import box2_radio

try:
    import box2_chessheat
except ImportError:
    from tools.jetson import box2_chessheat

try:
    import box2_captions
except ImportError:
    from tools.jetson import box2_captions

try:
    import box2_control
    import box2_session_cli
    import box2_sessions
    import box2_standby
    import box2_standby_cli
    import box2_presentation
    import box2_profiles
    import box2_stage
    import box2_promo
    import box2_layouts
except ImportError:  # pragma: no cover - package-style import in tests
    from tools.jetson import box2_control, box2_session_cli, box2_sessions, box2_standby, box2_standby_cli
    from tools.jetson import box2_presentation, box2_profiles, box2_stage, box2_promo, box2_layouts

try:
    import box2_authority
    import box2_showstart
except ImportError:
    from tools.jetson import box2_authority, box2_showstart

# The data files above, for the shared command layer (state lock, audit, sessions).
PATHS = box2_control.Paths.from_home(HOME)

# Stage Director integration


def resolve_stage_dir():
    """Folder that contains the `stage_director` package.

    Order: BOX2_STAGE_DIR, a copy installed beside this script (install_service.sh),
    the repository root when run from a checkout, then the legacy ~/stage-director.
    """
    candidates = []
    if os.environ.get('BOX2_STAGE_DIR'):
        candidates.append(Path(os.environ['BOX2_STAGE_DIR']).expanduser())
    candidates.append(CODE_DIR)
    if CODE_DIR.parent.name == 'tools':
        candidates.append(CODE_DIR.parent.parent)
    candidates.append(Path.home() / 'stage-director')
    for cand in candidates:
        if (cand / 'stage_director' / '__init__.py').exists():
            return cand
    return Path.home() / 'stage-director'


STAGE_DIR = resolve_stage_dir()
if str(STAGE_DIR) not in sys.path:
    sys.path.insert(0, str(STAGE_DIR))

from stage_director.cinematography import (
    OpticalSlewConcealer,
    ShotDirector,
    ShotType,
    ShotVocabularyConfig,
    build_stage_isp_payload,
)
from stage_director.signal_integrity import (
    AudioAuthorityPolicy,
    ProvenanceVerdict,
    SignalIntegrityMonitor,
    discover_authorized_usb_mic,
    measure_visual_quality,
    verify_audio_provenance,
)

try:
    import cv2
    import numpy as np
    from stage_director.adapter import StageFramingAdapter
    from stage_director.core import BookingSnapshot, Mode
    from stage_director.framing import FramingConfig
    from stage_director.geometry import BoundingBox, StagePolygon
    from stage_director.tracking import PerformerTracker
    STAGE_DIRECTOR_AVAILABLE = True
except Exception:
    try:
        import numpy as np  # still enable audio/clip math tests if stage_director path differs
    except Exception:
        np = None
    STAGE_DIRECTOR_AVAILABLE = False


def now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def log(message):
    print(f'{now()} {message}', flush=True)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, indent=1) + '\n')
    tmp.replace(path)


def read_state():
    try:
        data = json.loads(STATE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _state_paths():
    """PATHS, following STATE if a caller (a test, a dry run) points it at another file."""
    if Path(STATE) == PATHS.state:
        return PATHS
    return dataclasses.replace(PATHS, home=Path(STATE).parent, state=Path(STATE))


def update_state(**updates):
    """Change state.json under the shared lock (the CLI, the console and the service all write it)."""
    return box2_control.update_state(_state_paths(), **updates)


def desired():
    return read_state().get('desired', 'off')


def effective_refresh_hours(cfg=None, state_data=None):
    """Resolve scheduled VOD rollover interval (0 = uninterrupted marathon stream)."""
    st = state_data if state_data is not None else read_state()
    cadence = st.get('cadence')
    if cadence == 'marathon':
        return 0
    if cadence == 'vod':
        vod_h = int((cfg or {}).get('vod_refresh_hours', 3))
        return vod_h if vod_h > 0 else 3
    # Default to 0 (uninterrupted marathon mode) unless explicitly configured > 0
    return int((cfg or {}).get('scheduled_refresh_hours', 0))


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _utc_from(now_dt=None, now_epoch=None):
    """Aware UTC instant. Naive datetimes are New York wall-clock time (the venue's schedule)."""
    if now_dt is not None:
        return box2_authority.localize_naive(now_dt)
    if now_epoch is not None:
        return datetime.fromtimestamp(float(now_epoch), timezone.utc)
    return datetime.now(timezone.utc)


def show_schedule(cfg=None, start_hour=None, end_hour=None):
    """The configured nightly live-stage schedule (America/New_York, DST-safe)."""
    cfg = dict(cfg if cfg is not None else _read_json(CONFIG))
    if start_hour is not None:
        cfg.setdefault('show_start_hour', start_hour)
    if end_hour is not None:
        cfg.setdefault('show_end_hour', end_hour)
    return box2_authority.ShowSchedule.from_config(cfg)


def is_within_show_hours(now_dt=None, start_hour=21, end_hour=2):
    """True inside the nightly live-stage window (default 9:00 PM - 2:00 AM New York time)."""
    return show_schedule({}, start_hour, end_hour).is_live(_utc_from(now_dt))


def seconds_until_showtime(now_dt=None, start_hour=21, end_hour=2, schedule=None):
    """Seconds until the next window opens (0.0 inside a window); real elapsed seconds across DST."""
    sched = schedule or show_schedule({}, start_hour, end_hour)
    secs = sched.seconds_until_live(_utc_from(now_dt))
    return 0.0 if secs is None else float(secs)


def current_decision(now_utc=None, state_data=None, cfg=None, ticker=None):
    """Resolve the single operating mode and its authorities from state, schedule and config."""
    cfg = cfg if cfg is not None else _read_json(CONFIG)
    schedule = box2_authority.ShowSchedule.from_config(cfg)
    policy = box2_authority.AuthorityPolicy.from_config(cfg)
    st = state_data if state_data is not None else read_state()
    tk = ticker if ticker is not None else _read_json(TICKER_FILE)
    decision = box2_authority.resolve_mode(st, now_utc or datetime.now(timezone.utc), schedule, policy,
                                           ticker_privacy_forced=box2_authority.ticker_privacy_forced(tk))
    return decision, box2_authority.authorities_for(decision.mode, policy), schedule, policy


def normalize_seasonal_theme(raw_theme, default="black_friday"):
    t = str(raw_theme or "").strip().lower().replace("-", "_").replace(" ", "_")
    if t in ("black_friday", "blackfriday", "bf"):
        return "black_friday"
    if t in ("thanksgiving", "tg"):
        return "thanksgiving"
    if t in ("classic", "none", "default", "standard"):
        return "classic"
    return t or default


def _local_today():
    from zoneinfo import ZoneInfo
    return datetime.now(timezone.utc).astimezone(ZoneInfo(box2_authority.DEFAULT_TZ)).date()


def seasonal_theme_now(raw_theme, today=None):
    """Issue #14: the configured theme, retired to classic outside its season (no Black Friday in December)."""
    return box2_showstart.effective_seasonal_theme(normalize_seasonal_theme(raw_theme), today or _local_today())


def load_jokes_data(jokes_path=None):
    p = Path(jokes_path) if jokes_path else JOKES_FILE
    if not p.exists():
        return {"seasonal_greeting": "", "jokes": []}
    try:
        data = json.loads(p.read_text())
        if isinstance(data, list):
            return {"seasonal_greeting": "", "jokes": [str(x).strip() for x in data if str(x).strip()]}
        if isinstance(data, dict):
            jokes = [str(x).strip() for x in data.get("jokes", []) if str(x).strip()]
            return {"seasonal_greeting": str(data.get("seasonal_greeting", "")), "jokes": jokes}
    except Exception:
        pass
    return {"seasonal_greeting": "", "jokes": []}


def format_now_playing_label(raw_track, audio_source="house_ssd", ad_shield_active=False):
    """Format clean (badge_tag, display_title) for the attached Now Playing tab beneath the ticker."""
    src = str(audio_source or "").lower()
    t = str(raw_track or "").strip()
    if ad_shield_active or src == "box2_ads_swap" or t.upper().startswith("SPONSOR:"):
        promo_lbl = t.split(":", 1)[1].strip() if ":" in t else "YurrMom.Com"
        return "SPONSOR", (promo_lbl or "YurrMom.Com")
    if not t:
        return "", ""
    # Strip leading numeric track indices like '01_' or '04 - '
    t = re.sub(r'^\d{1,3}[\s_.-]+', '', t).strip()
    if " - " not in t and "_" in t:
        t = t.replace("_", " ").strip()
    if len(t) > 52:
        t = t[:49].rstrip() + "..."

    if src == "dj_spotify":
        return "SPOTIFY", t
    if src == "dj_suno":
        return "SUNO", t
    if src == "stage_bed" or t.lower().startswith("stage groove -"):
        bed_lbl = re.sub(r'^stage groove\s*-\s*', '', t, flags=re.I).strip()
        return "STAGE GROOVE", (bed_lbl or t)
    return "NOW PLAYING", t


def view_policy(now_epoch=None, state_data=None):
    """Return ('privacy' | 'stage' | 'rehearse' | 'auto'). Timed rehearse overrides auto-expire."""
    st = state_data if state_data is not None else read_state()
    v = st.get('view', 'auto')
    if box2_authority.is_private_state(st):
        return 'private'  # private never expires on a timer
    until = st.get('view_until')
    if until is not None:
        cur_ts = float(now_epoch if now_epoch is not None else time.time())
        try:
            if cur_ts >= float(until):
                return 'auto'
        except (TypeError, ValueError):
            return 'auto'
    if v in ('privacy', 'standby', 'brb'):
        return 'privacy'
    if v == 'rehearse':
        return 'rehearse'
    if v == 'stage':
        return 'stage'
    return 'auto'


def desired_view(ticker_path=str(TICKER_FILE), now_dt=None, start_hour=21, end_hour=2, now_epoch=None):
    """Legacy view name ('stage' | 'privacy') for the mode resolved by box2_authority.

    'privacy' covers both standby and private mode; use current_decision() for the precise mode.
    """
    st = dict(read_state())
    if view_policy(now_epoch=now_epoch, state_data=st) == 'auto':
        st['view'] = 'auto'
    st.pop('view_until', None)  # expiry already evaluated (honours now_epoch for callers and tests)
    cfg = _read_json(CONFIG)
    decision = box2_authority.resolve_mode(
        st, _utc_from(now_dt, now_epoch), show_schedule(cfg, start_hour, end_hour),
        box2_authority.AuthorityPolicy.from_config(cfg),
        ticker_privacy_forced=box2_authority.ticker_privacy_forced(_read_json(ticker_path) if ticker_path else {}),
    )
    return decision.view


# ----- finding and logging in to the NVR -----
def wifi_network():
    route = subprocess.run(['ip', '-4', 'route', 'show', 'default'], capture_output=True, text=True).stdout
    device = re.search(r'dev (\S+)', route.splitlines()[0]).group(1)
    addr = subprocess.run(['ip', '-4', '-o', 'addr', 'show', 'dev', device], capture_output=True, text=True).stdout
    return ipaddress.ip_interface(re.search(r'inet (\S+)', addr).group(1)).network


def mac_of(ip):
    out = subprocess.run(['ip', 'neigh', 'show', str(ip)], capture_output=True, text=True).stdout
    match = re.search(r'lladdr ([0-9a-f:]+)', out)
    return match.group(1) if match else None


def find_nvr(mac, last_ip=None):
    mac = mac.lower()
    ping = lambda host: subprocess.run(['ping', '-c', '1', '-W', '1', str(host)], capture_output=True)
    if last_ip:
        ping(last_ip)
        if mac_of(last_ip) == mac:
            return last_ip
    with concurrent.futures.ThreadPoolExecutor(64) as pool:
        list(pool.map(ping, wifi_network().hosts()))
    out = subprocess.run(['ip', 'neigh'], capture_output=True, text=True).stdout
    for ip, found in re.findall(r'^(\S+) .*lladdr ([0-9a-f:]+)', out, re.M):
        if found == mac:
            return ip
    return None


def legacy_tls():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # the NVR's self-signed LAN certificate
    context.set_ciphers('DEFAULT:@SECLEVEL=0')  # its firmware offers only legacy suites
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))


def nvr_call(ip, query, body, timeout=8):
    request = urllib.request.Request(f'https://{ip}/api.cgi?{query}', data=json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json'}, method='POST')
    with legacy_tls().open(request, timeout=timeout) as response:
        return json.loads(response.read(1 << 20))[0]


def nvr_login(ip, cfg):
    reply = nvr_call(ip, 'cmd=Login', [{'cmd': 'Login', 'action': 0, 'param': {'User': {
        'Version': '0', 'userName': cfg['nvr_user'], 'password': cfg['nvr_password']}}}])
    if reply.get('code') != 0:
        raise RuntimeError(f"NVR login refused (rspCode {reply.get('error', {}).get('rspCode')})")
    return reply['value']['Token']['name']


def nvr_logout(ip, token):
    try:
        nvr_call(ip, f'cmd=Logout&token={token}', [{'cmd': 'Logout', 'action': 0, 'param': {}}], timeout=4)
    except Exception:
        pass


PRESET_RECALL_CHANNEL = 0  # _move_ptz and start-up recall presets on this channel (nvr_goto_preset's default)


def nvr_goto_preset(ip, token, preset_id, channel=PRESET_RECALL_CHANNEL, speed=32, settle_confirm=False):
    """Recall a saved optical PTZ preset on the Reolink NVR (with optional backlash settle pass)."""
    if not ip or not token or not preset_id:
        return False
    body = [{'cmd': 'PtzCtrl', 'action': 0, 'param': {'channel': int(channel), 'op': 'ToPos', 'id': int(preset_id), 'speed': int(speed)}}]
    try:
        res = nvr_call(ip, f'cmd=PtzCtrl&token={token}', body, timeout=5)
        ok = res.get('code') == 0
        if ok and settle_confirm:
            time.sleep(3.2)
            nvr_call(ip, f'cmd=PtzCtrl&token={token}', body, timeout=5)
        return ok
    except Exception:
        return False


def nvr_set_zoom_pos(ip, token, zoom_pos, channel=0):
    """Command absolute closed-loop optical zoom position (`0..34`) on Reolink RLC-823A."""
    if not ip or not token:
        return False
    pos_clamped = max(0, min(34, int(zoom_pos)))
    body = [{'cmd': 'StartZoomFocus', 'action': 0, 'param': {'ZoomFocus': {'channel': int(channel), 'op': 'ZoomPos', 'pos': pos_clamped}}}]
    try:
        res = nvr_call(ip, f'cmd=StartZoomFocus&token={token}', body, timeout=5)
        return res.get('code') == 0
    except Exception:
        return False


def nvr_set_focus_pos(ip, token, focus_pos, channel=0):
    """Absolute focus position (StartZoomFocus/FocusPos). Used only by the standby focus corrector, which is off
    unless the owner enables it after the read-only camera probe has confirmed the capability."""
    if not ip or not token:
        return False
    body = [{'cmd': 'StartZoomFocus', 'action': 0, 'param': {'ZoomFocus': {'channel': int(channel), 'op': 'FocusPos', 'pos': int(focus_pos)}}}]
    try:
        res = nvr_call(ip, f'cmd=StartZoomFocus&token={token}', body, timeout=5)
        return res.get('code') == 0
    except Exception:
        return False


def nvr_get_zoom_focus(ip, token, channel=0):
    """Read-only: the lens zoom and focus positions ({'zoom_pos', 'focus_pos'}), or None."""
    if not ip or not token:
        return None
    try:
        res = nvr_call(ip, f'cmd=GetZoomFocus&token={token}', [{'cmd': 'GetZoomFocus', 'action': 0, 'param': {'channel': int(channel)}}], timeout=4)
        zf = (res.get('value') or {}).get('ZoomFocus') or {}
        if res.get('code') == 0 and zf:
            return {'zoom_pos': (zf.get('zoom') or {}).get('pos'), 'focus_pos': (zf.get('focus') or {}).get('pos')}
    except Exception:
        pass
    return None


def nvr_get_channel_osd(ip, token, channel=0):
    """Return NVR channel OSD room/camera name for P1/#I provenance verification."""
    if not ip or not token:
        return None
    try:
        res = nvr_call(ip, f'cmd=GetOsd&token={token}', [{'cmd': 'GetOsd', 'action': 0, 'param': {'channel': int(channel)}}], timeout=4)
        if res.get('code') == 0:
            return res.get('value', {}).get('Osd', {}).get('osdChannel', {}).get('name')
    except Exception:
        pass
    return None


def nvr_configure_stage_optics(ip, token, channel=0, face_luma=70.0, jukebox_luma=190.0):
    """Enforce exclusive PTZ ownership (`aiTrack=0`) and face-optimized ISP (`60HZ` + DRC against jukebox glare)."""
    if not ip or not token:
        return False
    ok_any = False
    try:
        # 1. Assert exclusive PTZ control: disable onboard firmware AI auto-tracking if enabled
        ai_res = nvr_call(ip, f'cmd=GetAiCfg&token={token}', [{'cmd': 'GetAiCfg', 'action': 0, 'param': {'channel': int(channel)}}], timeout=4)
        ai_val = ai_res.get('value', {})
        if ai_val.get('aiTrack', 0) != 0:
            ai_off = dict(ai_val)
            ai_off['channel'] = int(channel)
            ai_off['aiTrack'] = 0
            nvr_call(ip, f'cmd=SetAiCfg&token={token}', [{'cmd': 'SetAiCfg', 'action': 0, 'param': ai_off}], timeout=4)
        ok_any = True
    except Exception:
        pass

    try:
        # 2. Optimize ISP exposure for stage skin tones rather than the illuminated jukebox
        isp_res = nvr_call(ip, f'cmd=GetIsp&token={token}', [{'cmd': 'GetIsp', 'action': 0, 'param': {'channel': int(channel)}}], timeout=4)
        cur_isp = isp_res.get('value', {}).get('Isp')
        if isinstance(cur_isp, dict):
            target_isp = dict(cur_isp)
            patch = build_stage_isp_payload(channel=channel, face_luma=face_luma, jukebox_luma=jukebox_luma)['Isp']
            target_isp['antiFlicker'] = patch['antiFlicker']
            target_isp['backLight'] = patch['backLight']
            target_isp['drc'] = patch['drc']
            r = nvr_call(ip, f'cmd=SetIsp&token={token}', [{'cmd': 'SetIsp', 'action': 0, 'param': {'Isp': target_isp}}], timeout=5)
            ok_any = ok_any or (r.get('code') == 0)
    except Exception:
        pass
    return ok_any


def probe_stage_video_source(ip, token, cfg):
    """Auto-detect native 4K RTSP main stream once NVR firmware/password supports it; fallback cleanly to FLV."""
    fallback = flv_url(ip, token, cfg)
    if not ip or not cfg.get('prefer_4k_ingest', True) or not os.path.exists(FFPROBE):
        return fallback, False
    ch = int(cfg.get('nvr_channel', 0)) + 1
    u = urllib.parse.quote(str(cfg.get('nvr_user', '')), safe='')
    p = urllib.parse.quote(str(cfg.get('nvr_password', '')), safe='')
    for suffix in (f'Preview_{ch:02d}_main', f'/h265Preview_{ch:02d}_main', f'h265Preview_{ch:02d}_main'):
        cand = f"rtsp://{u}:{p}@{ip}:554/{suffix.lstrip('/')}" if not suffix.startswith('/') else f"rtsp://{u}:{p}@{ip}:554/{suffix}"
        try:
            pr = subprocess.run(
                [FFPROBE, '-rtsp_transport', 'tcp', '-probesize', '1000000', '-analyzeduration', '1000000',
                 '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height', '-of', 'json', cand],
                capture_output=True, text=True, timeout=2.5,
            )
            if pr.returncode == 0 and pr.stdout.strip():
                meta = json.loads(pr.stdout)
                streams = meta.get('streams') or []
                if streams and int(streams[0].get('width', 0)) >= 2560:
                    log(f"Stage Director P3: Unlocked native {streams[0]['width']}x{streams[0]['height']} main stream -> upgrading broadcast to 1080p30 @ 6 Mbps!")
                    return cand, True
        except Exception:
            continue
    return fallback, False


def flv_url(ip, token, cfg):
    return f"http://{ip}/flv?port=1935&app=bcs&stream=channel{cfg['nvr_channel']}_{cfg['nvr_stream']}.bcs&token={token}"


def flv_url_ch(ip, token, channel, stream='sub'):
    return f"http://{ip}/flv?port=1935&app=bcs&stream=channel{channel}_{stream}.bcs&token={token}"


def rtsp_url_ch(ip, cfg, channel=None, stream=None):
    ch = int(cfg.get('nvr_channel', 0) if channel is None else channel) + 1
    st = (cfg.get('nvr_stream', 'sub') if stream is None else stream)
    u = urllib.parse.quote(str(cfg.get('nvr_user', '')), safe='')
    p = urllib.parse.quote(str(cfg.get('nvr_password', '')), safe='')
    return f"rtsp://{u}:{p}@{ip}:554/h264Preview_{ch:02d}_{st}"


def rtmp_url(cfg, mode):
    return f"{cfg['twitch_server'].rstrip('/')}/{cfg['twitch_key']}" + ('?bandwidthtest=true' if mode == 'test' else '')


def scrub(text, secrets):
    for secret in secrets:
        if secret:
            text = text.replace(secret, '<hidden>')
            text = text.replace(urllib.parse.quote(str(secret), safe=''), '<hidden>')
    text = re.sub(r'rtsp://[^@\s]+@', 'rtsp://<hidden>@', text)
    return re.sub(r'(token|password|user)=[^&\s]+', r'\1=<hidden>', re.sub(r'rtmps?://\S+', '<twitch>', text))


# ----- broadcast audio mixing, auto-ducking & playlist engine -----
class AutoDuckEnvelope:
    """Broadcast voice/stage auto-ducking sidechain + soft limiter.

    - High-passes stage mic (<90 Hz rumble/hum removal) before measuring voice RMS.
    - Fast sidechain attack (~60ms) when speech exceeds `voice_threshold_dbfs` (-35 dBFS).
    - Hold timer (`hold_seconds` = 1.8s) + smooth release (`release_tau` = 1.2s) prevents
      pumping between words or sentences.
    - Stage-presence awareness (`is_performer_onstage`):
      * In `"undertone"` mode (default): keeps the live Spotify / YurrMom.Com songs streaming
        underneath the comedian at an audible undertone (`onstage_volume` = 0.18, tucking to
        `onstage_speech_volume` = 0.11 while speaking) with a real-time Mid-channel vocal-pocket
        carve (~300-3400 Hz) so punchlines cut through crystal-clear over the groove.
      * In `"bed"` mode: crossfades onstage into an instrumental Stage Attention Bed.
      * In `"walkup"` mode: plays walk-up intro for `walkup_seconds` (8.0s) when someone
        steps onto the stage (ducking immediately if they speak), then fades completely to
        0.0 for a clean dry comedy set until they step off stage.
    """

    def __init__(
        self,
        idle_volume=0.34,
        ducked_volume=0.08,
        onstage_volume=0.18,
        onstage_speech_volume=None,
        walkup_volume=0.24,
        walkup_seconds=8.0,
        onstage_mode="undertone",
        mic_gain=1.85,
        voice_threshold_dbfs=-35.0,
        hold_seconds=1.8,
        attack_tau=0.06,
        onstage_fade_tau=0.45,
        release_tau=1.20,
        hp_window=320,
    ):
        self.idle_volume = float(idle_volume)
        self.ducked_volume = float(ducked_volume)
        self.onstage_volume = float(onstage_volume)
        if onstage_speech_volume is None:
            self.onstage_speech_volume = round(float(onstage_volume) * (0.11 / 0.18), 4)
        else:
            self.onstage_speech_volume = float(onstage_speech_volume)
        self.walkup_volume = float(walkup_volume)
        self.walkup_seconds = float(walkup_seconds)
        self.onstage_mode = str(onstage_mode)
        self.mic_gain = float(mic_gain)
        self.voice_threshold_dbfs = float(voice_threshold_dbfs)
        self.hold_seconds = float(hold_seconds)
        self.attack_tau = float(attack_tau)
        self.onstage_fade_tau = float(onstage_fade_tau)
        self.release_tau = float(release_tau)
        self.hp_window = max(8, int(hp_window))

        self.current_gain = 0.0
        self.voice_hold_until = -1e9
        self.onstage_since = None
        self._hp_tail = None
        self._vp_tail_lo = None
        self._vp_tail_hi = None
        self._vp_delay_mid = None
        self._vp_delay_side = None

    def highpass_rumble_cut(self, mono_f32):
        """Fast causal moving-average subtraction cutting <90 Hz rumble & DC offset."""
        if mono_f32.size == 0:
            return mono_f32
        w = self.hp_window
        if self._hp_tail is None or self._hp_tail.size != w - 1:
            self._hp_tail = np.zeros(w - 1, dtype=np.float32)
        padded = np.concatenate([self._hp_tail, mono_f32])
        self._hp_tail = padded[-(w - 1):].copy()
        csum = np.cumsum(np.insert(padded, 0, 0.0, axis=0), dtype=np.float64)
        lowpass = ((csum[w:] - csum[:-w]) / float(w)).astype(np.float32)
        return mono_f32 - lowpass

    @staticmethod
    def compute_rms_dbfs(samples_f32):
        if samples_f32.size == 0:
            return -100.0
        rms = float(np.sqrt(np.mean(np.square(samples_f32, dtype=np.float64))))
        return 20.0 * math.log10(max(rms, 1e-5))

    def step(self, mic_rms_dbfs, is_performer_onstage, music_enabled, now_mono, dt=0.05):
        dt = max(0.001, float(dt))
        if mic_rms_dbfs >= self.voice_threshold_dbfs:
            self.voice_hold_until = float(now_mono) + self.hold_seconds
        voice_active = float(now_mono) < self.voice_hold_until

        if is_performer_onstage:
            if self.onstage_since is None:
                self.onstage_since = float(now_mono)
            onstage_dur = float(now_mono) - self.onstage_since
        else:
            self.onstage_since = None
            onstage_dur = 0.0

        if not music_enabled:
            target = 0.0
        elif voice_active:
            if is_performer_onstage and self.onstage_mode == "walkup" and onstage_dur > self.walkup_seconds:
                target = 0.02
            elif is_performer_onstage and self.onstage_mode in ("undertone", "bed"):
                # Undertone / vocal-carved bed stays warmly audible while never exceeding onstage_volume
                target = min(self.onstage_volume, self.onstage_speech_volume)
            else:
                target = self.ducked_volume
        elif is_performer_onstage:
            if self.onstage_mode == "walkup":
                target = self.walkup_volume if onstage_dur <= self.walkup_seconds else 0.0
            else:
                target = self.onstage_volume
        else:
            target = self.idle_volume

        if target < self.current_gain:
            tau = self.attack_tau if voice_active else self.onstage_fade_tau
        else:
            tau = self.release_tau

        alpha = 1.0 - math.exp(-dt / max(0.005, tau))
        self.current_gain += alpha * (target - self.current_gain)
        if self.current_gain < 0.0005 and target == 0.0:
            self.current_gain = 0.0
        return self.current_gain, voice_active

    def apply_undertone_vocal_pocket(self, stereo_f32, carve_strength=0.60):
        """Linear-phase Mid-channel vocal-pocket carve (~300 Hz - 3.2 kHz) keeping bass, air & stereo Sides lush."""
        if stereo_f32.size == 0:
            return stereo_f32
        mid = 0.5 * (stereo_f32[:, 0] + stereo_f32[:, 1])
        side = 0.5 * (stereo_f32[:, 0] - stereo_f32[:, 1])
        w_hi = 15    # odd length -> exact 7-sample group delay (~3.2 kHz low-pass @ 48 kHz)
        d_hi = (w_hi - 1) // 2
        w_lo = 161   # ~300 Hz low-pass @ 48 kHz
        if self._vp_tail_hi is None or self._vp_tail_hi.size != w_hi - 1:
            self._vp_tail_hi = np.zeros(w_hi - 1, dtype=np.float32)
        if self._vp_tail_lo is None or self._vp_tail_lo.size != w_lo - 1:
            self._vp_tail_lo = np.zeros(w_lo - 1, dtype=np.float32)
        if self._vp_delay_mid is None or self._vp_delay_mid.size != d_hi:
            self._vp_delay_mid = np.zeros(d_hi, dtype=np.float32)
            self._vp_delay_side = np.zeros(d_hi, dtype=np.float32)

        p_hi = np.concatenate([self._vp_tail_hi, mid])
        self._vp_tail_hi = p_hi[-(w_hi - 1):].copy()
        c_hi = np.cumsum(np.insert(p_hi, 0, 0.0, axis=0), dtype=np.float64)
        lp_hi = ((c_hi[w_hi:] - c_hi[:-w_hi]) / float(w_hi)).astype(np.float32)

        p_lo = np.concatenate([self._vp_tail_lo, mid])
        self._vp_tail_lo = p_lo[-(w_lo - 1):].copy()
        c_lo = np.cumsum(np.insert(p_lo, 0, 0.0, axis=0), dtype=np.float64)
        lp_lo = ((c_lo[w_lo:] - c_lo[:-w_lo]) / float(w_lo)).astype(np.float32)

        # Delay dry Mid and Side by exact 7 samples (0.146 ms) so lp_hi subtraction is zero-phase (no comb filter!)
        mid_all = np.concatenate([self._vp_delay_mid, mid])
        side_all = np.concatenate([self._vp_delay_side, side])
        self._vp_delay_mid = mid_all[-d_hi:].copy()
        self._vp_delay_side = side_all[-d_hi:].copy()
        mid_aligned = mid_all[:-d_hi]
        side_aligned = side_all[:-d_hi]

        vocal_band = lp_hi - lp_lo
        carved_mid = mid_aligned - float(carve_strength) * vocal_band
        return np.column_stack([carved_mid + side_aligned, carved_mid - side_aligned]).astype(np.float32)

    def mix_and_limit(self, mic_stereo_f32, music_stereo_f32, music_gain):
        """Combine gained stage mic + ducked stereo music with soft-knee tanh broadcast limiting."""
        mixed = mic_stereo_f32 * self.mic_gain + music_stereo_f32 * float(music_gain)
        # Transparent linear pass below 0.70, smooth soft-knee saturation ceiling at 0.96
        abs_m = np.abs(mixed)
        over = abs_m > 0.70
        if np.any(over):
            sign = np.sign(mixed[over])
            excess = (abs_m[over] - 0.70) / 0.26
            mixed = mixed.copy()
            mixed[over] = sign * (0.70 + 0.26 * np.tanh(excess))
        return np.clip(mixed * 32767.0, -32767.0, 32767.0).astype(np.int16)


def resolve_effective_dj_mode(cur_view: str, dj_mode: str, stage_dj_mode: str = "beds") -> str:
    """Resolve active DJ source by view window.

    - Off-hours (`privacy`, 2 AM - 9 PM): runs `dj_mode` (`spotify` / `rotate` / `house`) so Spotify & YurrMom.Com tracks play.
    - Showtime (`stage`, 9 PM - 2 AM): defaults to `stage_dj_mode` (`beds`), pausing Spotify & vocal songs and airing the vocal-carved Stage Groove bed.
    """
    djm = str(dj_mode or "spotify").lower()
    st_djm = str(stage_dj_mode or "beds").lower()
    if cur_view == "stage":
        return st_djm if st_djm in ("beds", "rotate", "suno", "spotify", "house") else "beds"
    if cur_view == "privacy" and djm == "rotate":
        return "spotify"
    return djm


def shot_config_for(base, framing):
    """Issue #11 Oration: the shot director's cadence for a program's framing. dynamic is the stand-up show's
    own; steady holds medium shots far longer and rarely cuts closer; still holds one shot at the resting zoom
    (no live optical moves), for readings and addresses."""
    if framing == "steady":
        return dataclasses.replace(base, min_medium_dwell_seconds=max(base.min_medium_dwell_seconds, 45.0),
                                   closeup_cooldown_seconds=max(base.closeup_cooldown_seconds, 90.0),
                                   max_closeup_seconds=min(base.max_closeup_seconds, 10.0))
    if framing == "still":
        return dataclasses.replace(base, entrance_wide_seconds=min(base.entrance_wide_seconds, 3.0),
                                   min_medium_dwell_seconds=1e9, enable_live_optical_shot_moves=False)
    return base


def program_allows_ads(policy):
    """Issue #11 Oration: sponsor breaks run only when no live program says otherwise."""
    return not (isinstance(policy, dict) and policy.get("ads") is False)


def _layout_runtime(stream):
    """The stream's layout runtime when Issue #11 layouts are on, else None (also for a stream without one)."""
    rt = getattr(stream, 'layouts', None)
    return rt if rt is not None and getattr(rt, 'enabled', False) else None


def program_music_policy(policy, restrained_gain=0.05):
    """(music gain cap, instrumental beds only) for a live program's sound policy. None or standard: (1.0, False),
    the stand-up show's normal mixing. restrained: a quiet instrumental stage bed at most. silence: no music.
    beds: BOX 2's own generated instrumental stage beds at the normal level (house layouts: Chess & Chill)."""
    music = policy.get("music") if isinstance(policy, dict) else None
    if music == "silence":
        return 0.0, True
    if music == "beds":
        return 1.0, True
    if music == "restrained":
        return float(restrained_gain), True
    return 1.0, False


def program_cap_step(current, target, dt, per_second=1.0):
    """Move the program music cap toward ``target`` at ``per_second`` (gain units per second)."""
    step = per_second * dt
    if current < target:
        return min(target, current + step)
    return max(target, current - step)


class BroadcastAudioMixer:
    """Real-time 48kHz stereo PCM broadcast mixer feeding FFmpeg via local OS pipe.

    Decouples FFmpeg completely from NVR network sockets so NVR audio hiccups or
    playlist track transitions never stall or drop the Twitch RTMP stream.
    """

    SAMPLE_RATE = 48000
    CHANNELS = 2
    CHUNK_SEC = 0.05  # 20 chunks/sec = 2400 stereo samples = 9600 bytes per tick
    CHUNK_FRAMES = int(SAMPLE_RATE * CHUNK_SEC)
    CHUNK_BYTES = CHUNK_FRAMES * CHANNELS * 2

    def __init__(
        self,
        cfg,
        ip=None,
        cam0_url_getter=None,
        view_getter=None,
        policy_getter=None,
        onstage_getter=None,
        caption_engine=None,
        secrets=None,
        ticker_path=str(TICKER_FILE),
        authority_getter=None,
        program_audio_getter=None,
    ):
        self.cfg = cfg or {}
        self.ip = ip
        # Issue #11 Oration: a live program's sound policy (None: the stand-up show's normal mixing).
        # {"music": "standard"|"restrained"|"silence", "ads": bool}; it can only lower the music, never raise it.
        self.program_audio_getter = program_audio_getter or (lambda: None)
        self.program_restrained_gain = max(0.0, min(0.25, float(self.cfg.get("program_restrained_music_gain", 0.05))))
        self._program_cap = 1.0
        # M2: room audio and ASR are acquired only while the current authorities grant them.
        self.authority_getter = authority_getter or (lambda: box2_authority.DENY_ALL)
        self.mic_open_count = 0
        # Delivery health (P1): what a listener would hear as choppy audio.
        self.audio_health = {"mic_chunks_dropped": 0, "mic_underruns": 0, "mixer_resyncs": 0,
                             "write_stalls": 0, "write_stall_s": 0.0, "samples_written": 0}
        self._ignored_privacy_keys_logged = False
        # Off switches (default on). A dry run turns both off so it can never touch the production
        # Spotify Connect speaker, MPRIS players, the PipeWire DJ bus or the stage microphone.
        self.radio_control_enabled = bool(self.cfg.get("radio_control_enabled", True))
        self.stage_mic_enabled = bool(self.cfg.get("stage_mic_enabled", True))
        self.cam0_url_getter = cam0_url_getter
        self.view_getter = view_getter or (lambda: "stage")
        self.policy_getter = policy_getter or (lambda: "auto")
        self.onstage_getter = onstage_getter or (lambda: False)
        self.caption_engine = caption_engine
        self.secrets = secrets or []
        self.ticker_path = ticker_path

        # P1 Audio Source Authority: pin strictly to Box 2 Stage (auto-prefer USB stage receiver; fail-closed on CH 0)
        self.audio_policy = AudioAuthorityPolicy(
            room_id="box2_stage",
            preferred_usb_alsa_match=self.cfg.get("usb_stage_mic_match", "StageMic"),
            authorized_nvr_mac=str(self.cfg.get("nvr_mac", "")),
            authorized_nvr_channel=int(self.cfg.get("nvr_channel", 0)),
            expected_osd_name=str(self.cfg.get("expected_stage_osd", "Camera1")),
            mic_stall_timeout_s=float(self.cfg.get("mic_stall_timeout_s", 3.0)),
        )
        self._verified_nvr_mac = mac_of(self.ip) if self.ip else self.audio_policy.authorized_nvr_mac
        self._verified_osd_name = str(self.cfg.get("verified_stage_osd", self.audio_policy.expected_osd_name))
        self._active_mic_kind = "nvr_channel"
        self._active_mic_id = f"nvr://{self.ip or 'local'}/ch{self.audio_policy.authorized_nvr_channel}"
        self._last_mic_chunk_mono = time.monotonic()
        self._raw_pre_mix_dbfs = -90.0
        self.mic_verdict = verify_audio_provenance(
            self.audio_policy,
            source_kind="nvr_channel",
            source_id=self._active_mic_id,
            nvr_mac=self._verified_nvr_mac,
            nvr_channel=self.audio_policy.authorized_nvr_channel,
            osd_name=self._verified_osd_name,
            last_audio_age_s=0.0,
        )

        self.music_dir = Path(self.cfg.get("music_dir", str(DEFAULT_MUSIC_DIR)))
        self.music_dir.mkdir(parents=True, exist_ok=True)
        self.stage_beds_dir = Path(self.cfg.get("stage_beds_dir", str(DEFAULT_STAGE_BEDS_DIR)))
        self.stage_beds_dir.mkdir(parents=True, exist_ok=True)
        self.ads_dir = Path(self.cfg.get("ads_dir", str(DEFAULT_ADS_DIR)))
        self.ads_dir.mkdir(parents=True, exist_ok=True)

        self.envelope = AutoDuckEnvelope(
            idle_volume=float(self.cfg.get("music_idle_volume", 0.34)),
            ducked_volume=float(self.cfg.get("music_ducked_volume", 0.08)),
            onstage_volume=float(self.cfg.get("music_onstage_volume", 0.18)),
            onstage_speech_volume=float(self.cfg.get("music_onstage_speech_volume", 0.11)),
            walkup_volume=float(self.cfg.get("music_walkup_volume", 0.24)),
            walkup_seconds=float(self.cfg.get("music_walkup_seconds", 8.0)),
            onstage_mode=str(self.cfg.get("music_onstage_mode", "undertone")),
            mic_gain=float(self.cfg.get("mic_gain", 1.85)),
            voice_threshold_dbfs=float(self.cfg.get("voice_threshold_dbfs", -35.0)),
        )

        self.read_fd, self.write_fd = os.pipe()
        self._fd_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._mic_queue = collections.deque(maxlen=5)   # max 250ms buffer for tight lip-sync
        self._music_queue = collections.deque(maxlen=16)
        self._stage_bed_queue = collections.deque(maxlen=16)
        self._dj_bus_queue = collections.deque(maxlen=6)
        self._ads_queue = collections.deque(maxlen=16)
        self._mic_lock = threading.Lock()
        self._music_lock = threading.Lock()
        self._stage_bed_lock = threading.Lock()
        self._dj_bus_lock = threading.Lock()
        self._ads_lock = threading.Lock()
        self._mic_proc = None
        self._music_proc = None
        self._stage_bed_proc = None
        self._dj_bus_proc = None
        self._ads_proc = None

        self._music_mode = "auto"  # "auto" (on during standby & showtime), "on", "off"
        self._dj_mode = str(self.cfg.get("dj_mode", "spotify"))  # "spotify", "rotate", "suno", "house", "beds"
        self._stage_dj_mode = str(self.cfg.get("stage_dj_mode", "beds"))  # 9PM-2AM showtime default: pause Spotify & play Stage Groove bed
        self._effective_dj_mode = resolve_effective_dj_mode(self.view_getter(), self._dj_mode, self._stage_dj_mode)
        self._suno_block_tracks = int(self.cfg.get("suno_tracks_per_block", 3))
        self._spotify_block_tracks = int(self.cfg.get("spotify_tracks_per_block", 3))
        self._test_ad_until_epoch = 0.0
        self._ad_interval_minutes = float(self.cfg.get("ad_interval_minutes", 30.0))
        self._next_scheduled_ad_mono = (
            time.monotonic() + self._ad_interval_minutes * 60.0
            if self._ad_interval_minutes > 0.0
            else 0.0
        )
        self._scheduled_ad_active = False
        self._ad_now_seq = 0
        self._mute_mic_in_privacy = bool(self.cfg.get("mute_mic_in_privacy", True))
        self._gate_mic_offstage = bool(self.cfg.get("gate_mic_offstage", True))
        self._offstage_mic_scale = float(self.cfg.get("offstage_mic_scale", 0.0))
        self._mic_stage_gate = 0.0
        self._skip_seq = 0
        self._ad_skip_seq = 0
        self._last_cfg_poll = 0.0
        self._last_mpris_poll = 0.0
        self._current_track = ""
        self._current_stage_bed = ""
        self._current_ad_track = ""
        self._bed_mix_ratio = 0.0  # 0.0 = YurrMom/DJ radio, 1.0 = Vocal-carved Stage Attention Bed
        self._music_desired_now = False
        self._ad_swap_desired_now = False
        self._dj_bus_last_audible_mono = -1e9
        self._radio_decision = box2_radio.TrackDecision(action="idle", reason="init")
        self._radio_ctrl = box2_radio.MprisRadioController(
            allowed_spotify_artists=self.cfg.get("allowed_spotify_artists", box2_radio.DEFAULT_ALLOWED_SPOTIFY_ARTISTS)
        ) if self.radio_control_enabled else None
        if self.radio_control_enabled:
            box2_radio.ensure_pipewire_dj_bus()

        self.stats = {
            "audio_mixer": "active",
            "mic_dbfs": -60.0,
            "voice_ducking": False,
            "music_mode": "auto",
            "dj_mode": self._dj_mode,
            "audio_source": "house_ssd",
            "ad_shield_active": False,
            "music_playing": False,
            "music_track": "",
            "now_playing_banner": "",
            "music_gain": 0.0,
            "music_onstage_mode": self.envelope.onstage_mode,
        }

        self._poll_live_controls(force=True)
        self._mic_thread = threading.Thread(target=self._mic_reader_worker, daemon=True)
        self._dj_bus_thread = threading.Thread(target=self._dj_bus_reader_worker, daemon=True)
        self._ads_thread = threading.Thread(target=self._ads_reader_worker, daemon=True)
        self._stage_bed_thread = threading.Thread(target=self._stage_bed_reader_worker, daemon=True)
        self._music_thread = threading.Thread(target=self._music_reader_worker, daemon=True)
        self._mix_thread = threading.Thread(target=self._mixer_loop, daemon=True)
        self._mic_thread.start()
        self._dj_bus_thread.start()
        self._ads_thread.start()
        self._stage_bed_thread.start()
        self._music_thread.start()
        self._mix_thread.start()

    def _poll_live_controls(self, force=False):
        now_mono = time.monotonic()
        if not force and (now_mono - self._last_cfg_poll < 1.0):
            return
        self._last_cfg_poll = now_mono

        # 1. Optional ticker.json audio_mixer overrides
        if self.ticker_path and os.path.exists(self.ticker_path):
            try:
                tk = json.loads(Path(self.ticker_path).read_text())
                am = tk.get("audio_mixer", {})
                if isinstance(am, dict) and am:
                    if "idle_volume" in am:
                        self.envelope.idle_volume = float(am["idle_volume"])
                    if "ducked_volume" in am:
                        self.envelope.ducked_volume = float(am["ducked_volume"])
                    if "onstage_volume" in am:
                        self.envelope.onstage_volume = float(am["onstage_volume"])
                    if "onstage_speech_volume" in am:
                        self.envelope.onstage_speech_volume = float(am["onstage_speech_volume"])
                    if "onstage_mode" in am and am["onstage_mode"] in ("undertone", "bed", "walkup"):
                        self.envelope.onstage_mode = str(am["onstage_mode"])
                    if "mic_gain" in am:
                        self.envelope.mic_gain = float(am["mic_gain"])
                    if "voice_threshold_dbfs" in am:
                        self.envelope.voice_threshold_dbfs = float(am["voice_threshold_dbfs"])
                    # M2: privacy settings no longer hot-reload from ticker.json; set them in config.json,
                    # where they are read at start-up and recorded in the audit log.
                    ignored = box2_authority.ignored_ticker_privacy_keys(tk)
                    if ignored and not self._ignored_privacy_keys_logged:
                        self._ignored_privacy_keys_logged = True
                        log(f"Privacy: ignored ticker.json audio_mixer keys {ignored} (set them in config.json)")
                    if "stage_dj_mode" in am and str(am["stage_dj_mode"]).lower() in ("beds", "rotate", "suno", "spotify", "house"):
                        self._stage_dj_mode = str(am["stage_dj_mode"]).lower()
            except Exception:
                pass

        # 2. Live CLI state.json music controls
        st = read_state()
        m_cfg = st.get("music", {})
        if isinstance(m_cfg, dict):
            mode = m_cfg.get("mode", "auto")
            if mode in ("auto", "on", "off"):
                self._music_mode = mode
            if "idle_volume" in m_cfg:
                self.envelope.idle_volume = max(0.0, min(1.0, float(m_cfg["idle_volume"])))
            if "onstage_volume" in m_cfg:
                self.envelope.onstage_volume = max(0.0, min(1.0, float(m_cfg["onstage_volume"])))
            if "onstage_speech_volume" in m_cfg:
                self.envelope.onstage_speech_volume = max(0.0, min(1.0, float(m_cfg["onstage_speech_volume"])))
            if "onstage_mode" in m_cfg and m_cfg["onstage_mode"] in ("undertone", "bed", "walkup"):
                self.envelope.onstage_mode = m_cfg["onstage_mode"]
            new_skip = int(m_cfg.get("skip_seq", 0))
            if new_skip != self._skip_seq:
                self._skip_seq = new_skip
                self._terminate_proc(self._music_proc)

        dj_cfg = st.get("dj", {})
        if isinstance(dj_cfg, dict):
            djm = str(dj_cfg.get("mode", self._dj_mode)).lower()
            if djm in ("rotate", "suno", "spotify", "house", "beds"):
                self._dj_mode = djm
            if "stage_mode" in dj_cfg and str(dj_cfg["stage_mode"]).lower() in ("beds", "rotate", "suno", "spotify", "house"):
                self._stage_dj_mode = str(dj_cfg["stage_mode"]).lower()
            if "suno_tracks" in dj_cfg:
                self._suno_block_tracks = max(1, int(dj_cfg["suno_tracks"]))
            if "spotify_tracks" in dj_cfg:
                self._spotify_block_tracks = max(1, int(dj_cfg["spotify_tracks"]))
            self._test_ad_until_epoch = float(dj_cfg.get("test_ad_until_epoch", 0.0) or 0.0)
            if "ad_interval_minutes" in dj_cfg:
                new_iv = max(0.0, float(dj_cfg.get("ad_interval_minutes", 0.0) or 0.0))
                if abs(new_iv - self._ad_interval_minutes) > 1e-3:
                    self._ad_interval_minutes = new_iv
                    self._next_scheduled_ad_mono = (now_mono + new_iv * 60.0) if new_iv > 0.0 else 0.0
            new_ad_now = int(dj_cfg.get("ad_now_seq", 0))
            if new_ad_now != self._ad_now_seq:
                if self._ad_now_seq != 0 or new_ad_now > 0:
                    # Only trigger immediately when ad_now_seq advances after startup, or if explicitly requested now
                    if self._last_mpris_poll > 0.0:
                        self._scheduled_ad_active = True
                self._ad_now_seq = new_ad_now
            new_ad_skip = int(dj_cfg.get("ad_skip_seq", 0))
            if new_ad_skip != self._ad_skip_seq:
                self._ad_skip_seq = new_ad_skip
                self._terminate_proc(self._ads_proc)

        cur_view = self.view_getter()
        cur_pol = self.policy_getter()
        self._effective_dj_mode = resolve_effective_dj_mode(cur_view, self._dj_mode, self._stage_dj_mode)
        if self._music_mode == "on":
            self._music_desired_now = True
        elif self._music_mode == "off":
            self._music_desired_now = False
        else:
            # "auto": play Spotify/YurrMom.Com in privacy standby (2 AM - 9 PM) and Stage Groove bed during 9 PM - 2 AM showtime.
            self._music_desired_now = (cur_pol != "rehearse")

        if self._radio_ctrl is not None and (force or (now_mono - self._last_mpris_poll >= 1.0)):
            self._last_mpris_poll = now_mono
            try:
                dec, _ = self._radio_ctrl.poll_and_step(
                    music_desired_now=self._music_desired_now,
                    dj_mode=self._effective_dj_mode,
                    suno_tracks=self._suno_block_tracks,
                    spotify_tracks=self._spotify_block_tracks,
                )
                self._radio_decision = dec
            except Exception:
                self._radio_decision = box2_radio.TrackDecision(action="idle", reason="mpris_err")

        cur_view = self.view_getter()
        is_onstage_now = bool(self.onstage_getter()) if cur_view == "stage" else False
        if (
            cur_view == "privacy"
            and self._ad_interval_minutes > 0.0
            and self._music_desired_now
            and not self._scheduled_ad_active
            and self._next_scheduled_ad_mono > 0.0
            and now_mono >= self._next_scheduled_ad_mono
        ):
            # Comedian-first guard: never interrupt a live performer on stage; wait until between sets / standby
            if not is_onstage_now:
                if self._list_tracks(self.ads_dir):
                    self._scheduled_ad_active = True
                else:
                    self._next_scheduled_ad_mono = now_mono + self._ad_interval_minutes * 60.0

        test_ad_now = time.time() < self._test_ad_until_epoch
        self._ad_swap_desired_now = bool(
            self._music_desired_now
            and (
                test_ad_now
                or self._scheduled_ad_active
                or self._radio_decision.action in ("ad_break_swap", "dmca_shield_swap")
            )
            and program_allows_ads(self.program_audio_getter())
        )

    @staticmethod
    def _terminate_proc(proc):
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _mic_reader_worker(self):
        """P1 Authoritative Stage Microphone Reader.

        1. Auto-prefers a dedicated USB/XLR wireless stage receiver plugged into the Jetson (`usb_stage_mic`).
        2. Otherwise binds strictly to verified NVR `CH 0` (`Box 2 Stage`, never `CH 1-7` other rooms).
        3. Fails closed if provenance fails or audio disconnects (`STAGE_MIC_INTERRUPTED`).
        """
        if not self.stage_mic_enabled:
            log("Stage mic disabled by configuration (stage_mic_enabled=false); not opened")
            return
        use_rtsp = bool(self.ip and self.cfg.get("nvr_user") and self.cfg.get("nvr_password"))
        auth_ch = int(self.audio_policy.authorized_nvr_channel)
        fail_streak = 0
        while not self._stop_event.is_set():
            if not self._room_audio_allowed():
                # M2: not authorized -> the room microphone is not opened at all (not merely gated).
                with self._mic_lock:
                    self._mic_queue.clear()
                time.sleep(0.2)
                continue
            src = None
            input_args = []

            # 1. Check for dedicated USB stage microphone receiver on Jetson ALSA bus
            alsa_cards = ""
            if os.path.exists("/proc/asound/cards"):
                try:
                    alsa_cards = Path("/proc/asound/cards").read_text()
                except OSError:
                    alsa_cards = ""
            usb_match = discover_authorized_usb_mic(alsa_cards, self.audio_policy.preferred_usb_alsa_match)
            if usb_match is not None:
                card_idx, card_desc = usb_match
                self._active_mic_kind = "usb_stage_mic"
                self._active_mic_id = f"alsa:hw:{card_idx},0 ({card_desc})"
                src = f"hw:{card_idx},0"
                input_args = ["-f", "alsa", "-i", src]
            else:
                # 2. Strict NVR CH 0 stage provenance check (never substitute CH 1-7)
                self._active_mic_kind = "nvr_channel"
                self._active_mic_id = f"nvr://{self.ip or 'local'}/ch{auth_ch}"
                if self.ip:
                    live_mac = mac_of(self.ip)
                    if live_mac:
                        self._verified_nvr_mac = live_mac
                pre_check = verify_audio_provenance(
                    self.audio_policy,
                    source_kind="nvr_channel",
                    source_id=self._active_mic_id,
                    nvr_mac=self._verified_nvr_mac,
                    nvr_channel=auth_ch,
                    osd_name=self._verified_osd_name,
                    last_audio_age_s=0.0,
                )
                if not pre_check.authorized:
                    self.mic_verdict = pre_check
                    log(f"Stage Director P1 FAIL-CLOSED: rejected audio source ({pre_check.reason})")
                    time.sleep(2.0)
                    continue
                if use_rtsp and fail_streak < 3:
                    src = rtsp_url_ch(self.ip, self.cfg, channel=auth_ch, stream="sub")
                    input_args = ["-rtsp_transport", "tcp", "-timeout", "8000000", "-i", src]
                elif self.cam0_url_getter and auth_ch == 0:
                    src = self.cam0_url_getter()
                    if src:
                        input_args = ["-rw_timeout", "10000000", "-i", src]

            if not src or not input_args:
                time.sleep(1.5)
                continue

            cmd = [
                FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error",
                *input_args,
                "-vn", "-ac", "2", "-ar", str(self.SAMPLE_RATE), "-f", "s16le", "pipe:1",
            ]
            proc = None
            got_audio = False
            try:
                if not self._room_audio_allowed():
                    continue
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self.mic_open_count += 1
                self._mic_proc = proc
                while not self._stop_event.is_set():
                    if not self._room_audio_allowed():
                        with self._mic_lock:
                            self._mic_queue.clear()
                        break
                    buf = proc.stdout.read(self.CHUNK_BYTES)
                    if not buf or len(buf) < self.CHUNK_BYTES:
                        break
                    got_audio = True
                    fail_streak = 0
                    self._last_mic_chunk_mono = time.monotonic()
                    with self._mic_lock:
                        if len(self._mic_queue) >= (self._mic_queue.maxlen or 1 << 30):
                            self.audio_health["mic_chunks_dropped"] += 1  # the oldest chunk is discarded
                        self._mic_queue.append(buf)
            except Exception as exc:
                log(f"Audio mixer mic reader warning: {scrub(str(exc), self.secrets)}")
            finally:
                self._terminate_proc(proc)
                self._mic_proc = None

            if not got_audio:
                fail_streak += 1
            if not self._stop_event.is_set():
                time.sleep(1.0)

    def _room_audio_allowed(self):
        try:
            return bool(self.authority_getter().room_audio)
        except Exception:
            return False

    def _asr_allowed(self):
        try:
            return bool(self.authority_getter().asr)
        except Exception:
            return False

    def _list_tracks(self, folder=None):
        target_dir = Path(folder) if folder is not None else self.music_dir
        if not target_dir.exists():
            return []
        tracks = [
            p for p in sorted(target_dir.iterdir())
            if p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
        ]
        return tracks

    def _dj_bus_reader_worker(self):
        """Capture stereo 48kHz PCM from PipeWire virtual sink `box2_dj_bus.monitor`."""
        while not self._stop_event.is_set():
            if (not self.radio_control_enabled or not self._music_desired_now
                    or self._effective_dj_mode in ("house", "beds")):
                with self._dj_bus_lock:
                    self._dj_bus_queue.clear()
                time.sleep(0.4)
                continue

            box2_radio.ensure_pipewire_dj_bus()
            env = box2_radio.discover_desktop_env()
            cmd = [
                FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error",
                "-f", "pulse", "-i", box2_radio.DJ_BUS_MONITOR,
                "-ac", "2", "-ar", str(self.SAMPLE_RATE), "-f", "s16le", "pipe:1",
            ]
            proc = None
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
                self._dj_bus_proc = proc
                while not self._stop_event.is_set() and self._music_desired_now and self._effective_dj_mode not in ("house", "beds"):
                    buf = proc.stdout.read(self.CHUNK_BYTES)
                    if not buf or len(buf) < self.CHUNK_BYTES:
                        break
                    if np is not None:
                        s_f32 = np.frombuffer(buf, dtype=np.int16).astype(np.float32) / 32768.0
                        if self.envelope.compute_rms_dbfs(s_f32) > -62.0:
                            self._dj_bus_last_audible_mono = time.monotonic()
                    with self._dj_bus_lock:
                        self._dj_bus_queue.append(buf)
            except Exception:
                pass
            finally:
                self._terminate_proc(proc)
                self._dj_bus_proc = None
            if not self._stop_event.is_set():
                time.sleep(1.5)

    def _ads_reader_worker(self):
        """On-demand decoder for custom sponsor & house promos in `/mnt/ssd/media/box2-ads/`."""
        ad_idx = 0
        while not self._stop_event.is_set():
            if not self._ad_swap_desired_now:
                self._current_ad_track = ""
                with self._ads_lock:
                    self._ads_queue.clear()
                time.sleep(0.15)
                continue

            ads = self._list_tracks(self.ads_dir)
            if not ads:
                self._current_ad_track = ""
                time.sleep(0.5)
                continue

            ad_path = ads[ad_idx % len(ads)]
            ad_idx = (ad_idx + 1) % max(1, len(ads))
            self._current_ad_track = ad_path.stem
            local_skip = self._ad_skip_seq
            was_scheduled_spot = bool(self._scheduled_ad_active)
            finished_cleanly = False

            cmd = [
                FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error",
                "-i", str(ad_path),
                "-vn",
                "-af", "dynaudnorm=f=200:g=11:p=0.88",
                "-ac", "2", "-ar", str(self.SAMPLE_RATE), "-f", "s16le", "pipe:1",
            ]
            proc = None
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self._ads_proc = proc
                while not self._stop_event.is_set() and self._ad_swap_desired_now and local_skip == self._ad_skip_seq:
                    with self._ads_lock:
                        q_len = len(self._ads_queue)
                    if q_len >= 12:
                        time.sleep(0.03)
                        continue
                    buf = proc.stdout.read(self.CHUNK_BYTES)
                    if not buf:
                        finished_cleanly = True
                        break
                    if len(buf) < self.CHUNK_BYTES:
                        buf = buf + b"\x00" * (self.CHUNK_BYTES - len(buf))
                    with self._ads_lock:
                        self._ads_queue.append(buf)
                if was_scheduled_spot and (finished_cleanly or local_skip != self._ad_skip_seq):
                    # Wait for buffered chunks of this single scheduled spot to finish playing out before returning to music
                    while not self._stop_event.is_set() and local_skip == self._ad_skip_seq:
                        with self._ads_lock:
                            if not self._ads_queue:
                                break
                        time.sleep(0.04)
                    self._scheduled_ad_active = False
                    if self._ad_interval_minutes > 0.0:
                        self._next_scheduled_ad_mono = time.monotonic() + self._ad_interval_minutes * 60.0
            except Exception as exc:
                log(f"Audio mixer ads reader warning: {exc}")
            finally:
                self._terminate_proc(proc)
                self._ads_proc = None

    def _stage_bed_reader_worker(self):
        """Ready-buffered decoder for psychoacoustic vocal-carved Stage Attention Beds (`/mnt/ssd/media/box2-stage-beds/`).

        Stays idle (0% CPU) during daytime privacy standby unless `dj_mode == 'beds'`;
        pre-buffers 600ms whenever `view == 'stage'` so crossfade on performer arrival is instantaneous.
        """
        bed_deck = []
        rng = random.Random()
        last_bed = None
        while not self._stop_event.is_set():
            want_bed_ready = self._music_desired_now and (self.view_getter() == "stage" or self._dj_mode == "beds" or self._bed_mix_ratio > 0.01)
            if not want_bed_ready:
                self._current_stage_bed = ""
                with self._stage_bed_lock:
                    self._stage_bed_queue.clear()
                time.sleep(0.3)
                continue

            beds = self._list_tracks(self.stage_beds_dir)
            if not beds:
                self._current_stage_bed = ""
                time.sleep(2.0)
                continue

            valid_set = set(beds)
            bed_deck = [p for p in bed_deck if p in valid_set]
            if not bed_deck:
                bed_deck = list(beds)
                rng.shuffle(bed_deck)
                if len(bed_deck) > 1 and bed_deck[0] == last_bed:
                    bed_deck.append(bed_deck.pop(0))
            bed_path = bed_deck.pop(0)
            last_bed = bed_path
            self._current_stage_bed = bed_path.stem
            local_skip = self._skip_seq

            cmd = [
                FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error",
                "-i", str(bed_path),
                "-vn",
                "-ac", "2", "-ar", str(self.SAMPLE_RATE), "-f", "s16le", "pipe:1",
            ]
            proc = None
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self._stage_bed_proc = proc
                while not self._stop_event.is_set() and local_skip == self._skip_seq:
                    if not (self._music_desired_now and (self.view_getter() == "stage" or self._dj_mode == "beds" or self._bed_mix_ratio > 0.01)):
                        break
                    with self._stage_bed_lock:
                        q_len = len(self._stage_bed_queue)
                    if q_len >= 12:
                        time.sleep(0.03)
                        continue
                    buf = proc.stdout.read(self.CHUNK_BYTES)
                    if not buf:
                        break
                    if len(buf) < self.CHUNK_BYTES:
                        buf = buf + b"\x00" * (self.CHUNK_BYTES - len(buf))
                    with self._stage_bed_lock:
                        self._stage_bed_queue.append(buf)
            except Exception as exc:
                log(f"Audio mixer stage bed reader warning: {exc}")
            finally:
                self._terminate_proc(proc)
                self._stage_bed_proc = None

    def _music_reader_worker(self):
        deck = []
        played_since_promo = 0
        promo_every_n = int(self.cfg.get("house_promo_every_tracks", 12))
        rng = random.Random()
        last_path = None

        while not self._stop_event.is_set():
            bed_only_idle = (self._effective_dj_mode == "beds" and self._bed_mix_ratio >= 0.99 and not self._ad_swap_desired_now)
            if (not self._music_desired_now and self.envelope.current_gain <= 0.001) or bed_only_idle:
                self._current_track = ""
                with self._music_lock:
                    self._music_queue.clear()
                time.sleep(0.25)
                continue

            tracks = self._list_tracks()
            if not tracks:
                self._current_track = ""
                time.sleep(2.0)
                continue

            # Periodically weave in a sponsor/house promo from /mnt/ssd/media/box2-ads/ every N previews
            ads = self._list_tracks(self.ads_dir) if promo_every_n > 0 else []
            if ads and played_since_promo >= promo_every_n:
                played_since_promo = 0
                track_path = rng.choice(ads)
                is_promo_spot = True
            else:
                # Shuffled non-repeating deck across the entire YurrMom.Com preview catalog
                valid_set = set(tracks)
                deck = [p for p in deck if p in valid_set]
                if not deck:
                    deck = list(tracks)
                    rng.shuffle(deck)
                    if len(deck) > 1 and deck[0] == last_path:
                        deck.append(deck.pop(0))
                track_path = deck.pop(0)
                last_path = track_path
                played_since_promo += 1
                is_promo_spot = False

            self._current_track = "SPONSOR: YurrMom.Com" if is_promo_spot else track_path.stem
            local_skip = self._skip_seq

            cmd = [
                FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error",
                "-i", str(track_path),
                "-vn",
                "-af", "dynaudnorm=f=250:g=15:p=0.85",
                "-ac", "2", "-ar", str(self.SAMPLE_RATE), "-f", "s16le", "pipe:1",
            ]
            proc = None
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                self._music_proc = proc
                while not self._stop_event.is_set() and local_skip == self._skip_seq:
                    if (not self._music_desired_now and self.envelope.current_gain <= 0.001) or (
                        self._effective_dj_mode == "beds" and self._bed_mix_ratio >= 0.99 and not self._ad_swap_desired_now
                    ):
                        break
                    with self._music_lock:
                        q_len = len(self._music_queue)
                    if q_len >= 12:
                        time.sleep(0.03)
                        continue
                    buf = proc.stdout.read(self.CHUNK_BYTES)
                    if not buf:
                        break
                    if len(buf) < self.CHUNK_BYTES:
                        buf = buf + b"\x00" * (self.CHUNK_BYTES - len(buf))
                    with self._music_lock:
                        self._music_queue.append(buf)
            except Exception as exc:
                log(f"Audio mixer track reader warning: {exc}")
            finally:
                self._terminate_proc(proc)
                self._music_proc = None

    def _mixer_loop(self):
        zero_stereo = np.zeros((self.CHUNK_FRAMES, 2), dtype=np.float32)
        zero_bytes = b"\x00" * self.CHUNK_BYTES
        next_tick = time.monotonic()

        try:
            while not self._stop_event.is_set():
                now_mono = time.monotonic()
                if now_mono < next_tick:
                    time.sleep(min(0.02, next_tick - now_mono))
                    continue
                next_tick += self.CHUNK_SEC
                if now_mono - next_tick > 0.25:
                    next_tick = now_mono + self.CHUNK_SEC
                    self.audio_health["mixer_resyncs"] += 1

                self._poll_live_controls()

                with self._mic_lock:
                    mic_raw = self._mic_queue.popleft() if self._mic_queue else None
                if mic_raw is None and now_mono - self._last_mic_chunk_mono < 1.0:
                    self.audio_health["mic_underruns"] += 1  # the microphone is live but its queue ran dry
                if not self._room_audio_allowed():
                    mic_raw = None  # M2 belt and braces: never mix unauthorized room audio

                # P1 Fail-Closed Audio Provenance Check on every mixer tick
                mic_age_s = max(0.0, now_mono - self._last_mic_chunk_mono)
                self.mic_verdict = verify_audio_provenance(
                    self.audio_policy,
                    source_kind=self._active_mic_kind,
                    source_id=self._active_mic_id,
                    nvr_mac=self._verified_nvr_mac,
                    nvr_channel=self.audio_policy.authorized_nvr_channel,
                    osd_name=self._verified_osd_name,
                    last_audio_age_s=mic_age_s,
                )
                if not self.mic_verdict.authorized:
                    # Fail-closed: never feed unverified or stalled audio to broadcast or ASR!
                    mic_raw = None

                cur_view = self.view_getter()
                is_onstage = bool(self.onstage_getter()) if cur_view == "stage" else False

                # Smooth camera-mic stage gate:
                # - 2 AM - 9 PM (`privacy`): 100% muted when `mute_mic_in_privacy` is True (0.12x otherwise).
                # - 9 PM - 2 AM (`stage`): gated down to `offstage_mic_scale` (default 0.0) whenever nobody is on stage
                #   so ambient desk typing, speakers, or across-the-room voices never bleed onto Twitch; ramps smoothly
                #   in 80 ms to 1.0 the instant a performer steps onto the stage.
                if not self.mic_verdict.authorized:
                    target_mic_gate = 0.0
                elif cur_view == "privacy":
                    target_mic_gate = 0.0 if self._mute_mic_in_privacy else 0.12
                elif is_onstage or not self._gate_mic_offstage:
                    target_mic_gate = 1.0
                else:
                    target_mic_gate = self._offstage_mic_scale

                if target_mic_gate > self._mic_stage_gate:
                    gate_alpha = 1.0 - math.exp(-self.CHUNK_SEC / 0.08)
                else:
                    gate_alpha = 1.0 - math.exp(-self.CHUNK_SEC / 0.65)
                self._mic_stage_gate += gate_alpha * (target_mic_gate - self._mic_stage_gate)
                if self._mic_stage_gate < 0.0005 and target_mic_gate == 0.0:
                    self._mic_stage_gate = 0.0

                if mic_raw is not None and np is not None:
                    mic_i16 = np.frombuffer(mic_raw, dtype=np.int16).reshape(-1, 2)
                    mic_f32 = mic_i16.astype(np.float32) / 32768.0
                    mono = 0.5 * (mic_f32[:, 0] + mic_f32[:, 1])
                    mono_hp = self.envelope.highpass_rumble_cut(mono)
                    self._raw_pre_mix_dbfs = self.envelope.compute_rms_dbfs(mono_hp)
                    if self._mic_stage_gate > 0.0005:
                        # Broadcast stereo vocal cleanup: apply rumble cut to both channels
                        rumble = (mono - mono_hp)[:, None]
                        mic_clean = (mic_f32 - rumble) * self._mic_stage_gate
                        mic_dbfs = self.envelope.compute_rms_dbfs(mono_hp * self._mic_stage_gate)
                        # Strictly pre-mix, provenance-verified speech routed to ASR before any music track!
                        if (self.caption_engine is not None and is_onstage and self.mic_verdict.authorized
                                and self._asr_allowed()):
                            self.caption_engine.push_mic_pcm48_mono(mono_hp * self.envelope.mic_gain, is_onstage=True)
                    else:
                        mic_clean = zero_stereo
                        mic_dbfs = -90.0
                else:
                    self._raw_pre_mix_dbfs = -90.0
                    mic_clean = zero_stereo
                    mic_dbfs = -90.0

                duck_mic_dbfs = mic_dbfs if is_onstage else -90.0
                dj_bus_hot = (now_mono - self._dj_bus_last_audible_mono) < 3.0
                dec = self._radio_decision
                ad_swap_active = self._ad_swap_desired_now
                prog_cap, beds_only = program_music_policy(self.program_audio_getter(), self.program_restrained_gain)
                dj_air_active = (
                    not ad_swap_active
                    and not beds_only
                    and self._effective_dj_mode not in ("house", "beds")
                    and dec.action == "air_bus"
                    and dj_bus_hot
                )

                # Smoothly crossfade (~0.9s) into the vocal-carved Stage Attention Bed throughout
                # 9 PM - 2 AM showtime (`effective_dj_mode == 'beds'`) or when pinned on stage
                want_stage_bed = bool(
                    self._current_stage_bed
                    and not ad_swap_active
                    and (beds_only or self._effective_dj_mode == "beds"
                         or (is_onstage and self.envelope.onstage_mode == "bed"))
                )
                target_bed_ratio = 1.0 if want_stage_bed else 0.0
                bed_step = self.CHUNK_SEC / 0.90
                if self._bed_mix_ratio < target_bed_ratio:
                    self._bed_mix_ratio = min(1.0, self._bed_mix_ratio + bed_step)
                elif self._bed_mix_ratio > target_bed_ratio:
                    self._bed_mix_ratio = max(0.0, self._bed_mix_ratio - bed_step)

                has_program_audio = bool(ad_swap_active or dj_air_active or self._current_track or self._current_stage_bed)
                music_gain, voice_active = self.envelope.step(
                    mic_rms_dbfs=duck_mic_dbfs,
                    is_performer_onstage=is_onstage,
                    music_enabled=(self._music_desired_now and has_program_audio),
                    now_mono=now_mono,
                    dt=self.CHUNK_SEC,
                )
                # A live program may only lower the music (spoken word: silence or a quiet instrumental bed);
                # the cap moves over about a second so beginning or ending a program never clicks.
                if beds_only and not self._current_stage_bed:
                    prog_cap = 0.0
                self._program_cap = program_cap_step(self._program_cap, prog_cap, self.CHUNK_SEC)
                music_gain = min(music_gain, self._program_cap)

                music_raw = None
                bed_raw = None
                active_source = "off"
                active_track_label = ""
                banner_str = ""

                # Always drain _dj_bus_queue during ad swaps so Spotify/browser plays silently without stale lag
                if ad_swap_active:
                    with self._dj_bus_lock:
                        if self._dj_bus_queue:
                            self._dj_bus_queue.popleft()
                    if music_gain > 0.0005:
                        with self._ads_lock:
                            music_raw = self._ads_queue.popleft() if self._ads_queue else None
                        if music_raw is None:
                            with self._music_lock:
                                music_raw = self._music_queue.popleft() if self._music_queue else None
                    active_source = "box2_ads_swap"
                    active_track_label = self._current_ad_track or self._current_track
                    banner_str = dec.ticker_banner or "SPONSOR BREAK: YURRMOM.COM -- BOOK STAGE TIME AT HTTPS://BOX2.YURRMOM.COM"
                else:
                    if music_gain > 0.0005 and self._bed_mix_ratio > 0.001:
                        with self._stage_bed_lock:
                            bed_raw = self._stage_bed_queue.popleft() if self._stage_bed_queue else None

                    if self._bed_mix_ratio < 0.999:
                        if dj_air_active:
                            if music_gain > 0.0005:
                                with self._dj_bus_lock:
                                    music_raw = self._dj_bus_queue.popleft() if self._dj_bus_queue else None
                            active_source = f"dj_{dec.source_role or 'bus'}"
                            active_track_label = f"{dec.artist} - {dec.title}".strip(" -") if (dec.artist or dec.title) else dec.source_role
                            banner_str = dec.ticker_banner
                        elif self._music_desired_now and not beds_only:
                            if music_gain > 0.0005:
                                with self._music_lock:
                                    music_raw = self._music_queue.popleft() if self._music_queue else None
                            active_source = "house_ssd"
                            active_track_label = self._current_track

                    if self._bed_mix_ratio >= 0.5 and bed_raw is not None:
                        active_source = "stage_bed"
                        active_track_label = self._current_stage_bed

                if np is not None:
                    m_f32 = (np.frombuffer(music_raw, dtype=np.int16).reshape(-1, 2).astype(np.float32) / 32768.0) if music_raw is not None else zero_stereo
                    if is_onstage and self.envelope.onstage_mode == "undertone" and not ad_swap_active and music_raw is not None:
                        # Carve center vocal frequency pocket (~300-3400 Hz) so comedian's mic cuts cleanly over Spotify song
                        m_f32 = self.envelope.apply_undertone_vocal_pocket(m_f32)
                    b_f32 = (np.frombuffer(bed_raw, dtype=np.int16).reshape(-1, 2).astype(np.float32) / 32768.0) if bed_raw is not None else zero_stereo
                    if bed_raw is not None and music_raw is not None and 0.001 < self._bed_mix_ratio < 0.999:
                        # Equal-power crossfade between vocal YurrMom radio and vocal-carved Stage Attention Bed
                        w_bed = math.sin(0.5 * math.pi * self._bed_mix_ratio)
                        w_mus = math.cos(0.5 * math.pi * self._bed_mix_ratio)
                        music_f32 = m_f32 * w_mus + b_f32 * w_bed
                    elif self._bed_mix_ratio >= 0.5 and bed_raw is not None:
                        music_f32 = b_f32
                    else:
                        music_f32 = m_f32
                else:
                    music_f32 = zero_stereo

                any_prog_chunk = (music_raw is not None) or (bed_raw is not None)

                if np is not None:
                    out_i16 = self.envelope.mix_and_limit(mic_clean, music_f32, music_gain)
                    out_bytes = out_i16.tobytes()
                else:
                    # No NumPy: never pass raw room audio (the gate cannot be applied).
                    out_bytes = zero_bytes

                next_ad_s = (
                    max(0, int(round(self._next_scheduled_ad_mono - now_mono)))
                    if (self._ad_interval_minutes > 0.0 and self._next_scheduled_ad_mono > 0.0)
                    else None
                )
                self.stats.update(
                    mic_dbfs=round(mic_dbfs, 1),
                    mic_gated=bool(self._mic_stage_gate < 0.05),
                    mic_authority=self.mic_verdict.status_code,
                    mic_source_id=self.mic_verdict.source_id,
                    voice_ducking=bool(voice_active),
                    music_mode=self._music_mode,
                    dj_mode=self._dj_mode,
                    effective_dj_mode=self._effective_dj_mode,
                    audio_source=active_source if self._music_desired_now else "off",
                    ad_shield_active=bool(ad_swap_active),
                    ad_interval_minutes=self._ad_interval_minutes,
                    next_scheduled_ad_in_s=next_ad_s,
                    music_playing=bool(music_gain > 0.005 and any_prog_chunk),
                    music_track=active_track_label if self._music_desired_now else "",
                    now_playing_banner=banner_str if self._music_desired_now else "",
                    music_gain=round(music_gain, 3),
                    music_onstage_mode=self.envelope.onstage_mode,
                    program_music_cap=round(self._program_cap, 3),
                )

                try:
                    w0 = time.monotonic()
                    os.write(self.write_fd, out_bytes)
                    waited = time.monotonic() - w0
                    self.audio_health["samples_written"] += len(out_bytes) // (2 * self.CHANNELS)
                    if waited > self.CHUNK_SEC:
                        # The encoder is not taking audio as fast as it is made (it waits for video or output).
                        self.audio_health["write_stalls"] += 1
                        self.audio_health["write_stall_s"] = round(self.audio_health["write_stall_s"] + waited, 3)
                except OSError:
                    break
        finally:
            self.close_fd("write_fd")

    def close_fd(self, attr):
        """Close a pipe end exactly once. Closing an fd number twice can close an unrelated file
        that has since reused the number (seen in M2 integration tests)."""
        with self._fd_lock:
            fd = getattr(self, attr, None)
            setattr(self, attr, None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def stop(self):
        self._stop_event.set()
        self._terminate_proc(self._mic_proc)
        self._terminate_proc(self._dj_bus_proc)
        self._terminate_proc(self._ads_proc)
        self._terminate_proc(self._stage_bed_proc)
        self._terminate_proc(self._music_proc)
        # The mixer loop owns write_fd and closes it on exit; close it here only if the loop is gone,
        # so the loop can never write into a reused descriptor number.
        if self._mix_thread.is_alive() and threading.current_thread() is not self._mix_thread:
            self._mix_thread.join(timeout=2.0)
        if not self._mix_thread.is_alive():
            self.close_fd("write_fd")
        self.close_fd("read_fd")


# ----- non-blocking primary camera capture -----
class FrameClock:
    """Absolute frame schedule for the broadcast render loop.

    The loop used to sleep ``interval - elapsed`` after each frame. A frame that took longer than its slot,
    and every oversleep, was lost for good: the encoder got fewer frames per second than its input rate
    states, so the broadcast ran slower than real time, Twitch players drained their buffers, and the
    real-time audio mixer backed up behind the video until the stage-microphone queue overflowed.

    Each frame now has a deadline ``t0 + n * interval``. When the loop is a full slot or more behind, the
    last picture is repeated (at most ``max_repeats`` at a time) until the schedule is met. A stall longer
    than ``max_catchup_s`` restarts the schedule instead: the audio mixer skips such a stall as well, so
    catching the video up would put sound and picture out of step.
    """

    def __init__(self, interval, max_catchup_s=1.0, max_repeats=4, clock=time.monotonic):
        self.interval = float(interval)
        self.max_catchup_s = float(max_catchup_s)
        self.max_repeats = int(max_repeats)
        self.clock = clock
        self.next_due = None
        self.rendered = 0
        self.repeated = 0
        self.resets = 0
        self.overruns = 0
        self.worst_render_ms = 0.0

    def after_frame(self, render_s=0.0):
        """Call after a rendered frame was written. Returns how many repeats of it to write now."""
        now = self.clock()
        self.rendered += 1
        if render_s > self.interval:
            self.overruns += 1
        self.worst_render_ms = max(self.worst_render_ms, render_s * 1000.0)
        if self.next_due is None:
            self.next_due = now
        self.next_due += self.interval
        behind = now - self.next_due
        if behind > self.max_catchup_s:
            self.resets += 1
            self.next_due = now
            return 0
        if behind < self.interval:
            return 0
        repeats = min(self.max_repeats, int(behind // self.interval))
        self.next_due += repeats * self.interval
        self.repeated += repeats
        return repeats

    def sleep_s(self):
        """Seconds to wait before rendering the next frame (0 when it is already due)."""
        if self.next_due is None:
            return 0.0
        return max(0.0, self.next_due - self.clock())

    def snapshot(self):
        return {"rendered": self.rendered, "repeated": self.repeated, "resets": self.resets,
                "overruns": self.overruns, "worst_render_ms": round(self.worst_render_ms, 1)}


class PrimaryCameraReader:
    """Dedicated background reader for NVR Channel 0 so DirectorStream never blocks on TCP stalls."""

    def __init__(self, initial_url, url_getter=None, on_reconnect=None, pace_fps=None, start_paused=False):
        self.url_getter = url_getter or (lambda: initial_url)
        self.on_reconnect = on_reconnect
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._paused = threading.Event()
        self.latest_frame = None
        self.last_frame_mono = 0.0
        self.frame_seq = 0
        # File sources (dry run) decode faster than real time; live cameras pace themselves.
        self.pace_s = (1.0 / float(pace_fps)) if pace_fps else 0.0
        self.open_count = 0
        self._cap = None

        if start_paused:
            # M2: room video not authorized -> never open the camera.
            self._paused.set()
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()
            return

        cap = self._open_capture(initial_url)
        self.open_count += 1
        if not cap.isOpened():
            raise RuntimeError("PrimaryCameraReader: Failed to open initial video source")
        ret, frame = cap.read()
        if not ret or frame is None:
            cap.release()
            raise RuntimeError("PrimaryCameraReader: Failed to read initial frame from camera")

        self._cap = cap
        self.latest_frame = frame.copy()
        self.last_frame_mono = time.monotonic()
        self.frame_seq = 1
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    @staticmethod
    def _open_capture(url):
        cap = cv2.VideoCapture()
        for prop_name, val in (("CAP_PROP_OPEN_TIMEOUT_MSEC", 5000), ("CAP_PROP_READ_TIMEOUT_MSEC", 5000)):
            prop = getattr(cv2, prop_name, None)
            if prop is not None:
                try:
                    cap.set(prop, val)
                except Exception:
                    pass
        cap.open(url)
        return cap

    @property
    def paused(self):
        return self._paused.is_set()

    def pause(self):
        """Stop acquiring room video now: drop the latest frame; the worker releases the capture."""
        self._paused.set()
        with self._lock:
            self.latest_frame = None
            self.last_frame_mono = 0.0

    def resume(self):
        self._paused.clear()

    def _worker(self):
        fail_count = 0
        while not self._stop_event.is_set():
            if self._paused.is_set():
                if self._cap is not None:
                    try:
                        self._cap.release()
                    except Exception:
                        pass
                    self._cap = None
                with self._lock:
                    self.latest_frame = None
                time.sleep(0.05)
                continue
            if self._cap is None and self.last_frame_mono == 0.0:
                fail_count = 99  # resumed (or never opened): open immediately
            cap = self._cap
            if cap is None or not cap.isOpened():
                fail_count = 99
            else:
                try:
                    ret, frame = cap.read()
                except Exception:
                    ret, frame = False, None

                if ret and frame is not None and not self._paused.is_set():
                    fail_count = 0
                    with self._lock:
                        self.latest_frame = frame
                        self.last_frame_mono = time.monotonic()
                        self.frame_seq += 1
                    if self.pace_s:
                        time.sleep(self.pace_s)
                    continue
                fail_count += 1

            if fail_count >= 12 or (time.monotonic() - self.last_frame_mono > 4.0):
                try:
                    if cap is not None:
                        cap.release()
                except Exception:
                    pass
                self._cap = None
                if self.on_reconnect:
                    try:
                        self.on_reconnect()
                    except Exception:
                        pass
                url = self.url_getter()
                if url and not self._stop_event.is_set() and not self._paused.is_set():
                    new_cap = self._open_capture(url)
                    self.open_count += 1
                    if new_cap.isOpened():
                        ret, frame = new_cap.read()
                        if ret and frame is not None:
                            self._cap = new_cap
                            fail_count = 0
                            with self._lock:
                                self.latest_frame = frame
                                self.last_frame_mono = time.monotonic()
                                self.frame_seq += 1
                            log("Stage Director: Camera connection recovered seamlessly (zero Twitch dropped frames)")
                            continue
                        new_cap.release()
                time.sleep(1.0)
            else:
                time.sleep(0.05)

        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass

    def get_frame(self):
        """Non-blocking (<0.01ms) access to latest camera frame and freshness flag."""
        if self._paused.is_set():
            return None, False
        with self._lock:
            age = time.monotonic() - self.last_frame_mono
            frame = self.latest_frame.copy() if self.latest_frame is not None else None
        return frame, (age < 1.5)

    def stop(self):
        self._stop_event.set()


# ----- rolling SSD clip ring buffer & set logger -----
def parse_duration_seconds(spec, default_seconds=600.0):
    """Parse flexible clip duration strings ('10m', '90s', '1h15m', '12') into seconds."""
    if spec is None or str(spec).strip() == "":
        return float(default_seconds)
    s = str(spec).strip().lower()
    if re.fullmatch(r'\d+(\.\d+)?', s):
        return max(5.0, float(s) * 60.0)  # bare number defaults to minutes (e.g. `clip 10` = 10 minutes)
    total = 0.0
    matched = False
    for val, unit in re.findall(r'(\d+(?:\.\d+)?)\s*([hms])', s):
        matched = True
        v = float(val)
        if unit == 'h':
            total += v * 3600.0
        elif unit == 'm':
            total += v * 60.0
        elif unit == 's':
            total += v
    if not matched:
        raise ValueError(f"Unrecognized duration '{spec}' (examples: 10m, 90s, 15, --last-set)")
    return max(5.0, total)


def record_set_event(sets_file, start_epoch, end_epoch, event_type="auto_set", label=""):
    dur = max(0.0, float(end_epoch) - float(start_epoch))
    entry = {
        "type": event_type,
        "label": label,
        "start_epoch": round(float(start_epoch), 2),
        "end_epoch": round(float(end_epoch), 2),
        "duration_s": round(dur, 1),
        "start_local": datetime.fromtimestamp(start_epoch).strftime('%Y-%m-%d %I:%M:%S %p'),
        "end_local": datetime.fromtimestamp(end_epoch).strftime('%Y-%m-%d %I:%M:%S %p'),
    }
    p = Path(sets_file)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def load_recent_sets(sets_file, limit=15):
    p = Path(sets_file)
    if not p.exists():
        return []
    out = []
    try:
        for line in p.read_text().splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
    except Exception:
        pass
    return out[-limit:]


def select_ring_segments(ring_dir, start_epoch, end_epoch, seg_seconds=15.0):
    """Select contiguous .ts ring segments covering [start_epoch, end_epoch], handling wrap-around via mtime."""
    ring_path = Path(ring_dir)
    if not ring_path.exists():
        return [], 0.0

    items = []
    for p in ring_path.glob("seg_*.ts"):
        try:
            st = p.stat()
            if st.st_size > 1024:
                items.append((st.st_mtime, p))
        except OSError:
            continue

    if not items:
        return [], 0.0

    # Sort chronologically by mtime (handles segment_wrap seg_2879 -> seg_0000 seamlessly)
    items.sort(key=lambda t: t[0])

    # Keep only the latest contiguous stream run if there is a multi-minute gap from an old boot
    contiguous = [items[-1]]
    max_gap = max(45.0, seg_seconds * 3.5)
    for idx in range(len(items) - 2, -1, -1):
        newer_mtime = contiguous[-1][0]
        cur_mtime = items[idx][0]
        if newer_mtime - cur_mtime > max_gap:
            break
        contiguous.append(items[idx])
    contiguous.reverse()

    # Each segment file's mtime is when that segment finished writing (~seg_end); seg_start ~= mtime - seg_seconds
    selected = []
    for mtime, p in contiguous:
        seg_start = mtime - seg_seconds
        seg_end = mtime
        if seg_end >= (start_epoch - 2.0) and seg_start <= (end_epoch + seg_seconds):
            selected.append((mtime, p))

    if not selected:
        return [], 0.0

    first_seg_start = selected[0][0] - seg_seconds
    trim_offset = max(0.0, float(start_epoch) - first_seg_start)
    return [p for _, p in selected], trim_offset


def resolve_last_set_window(sets_file, status_file=STATUS, state_data=None, now_epoch=None, pre_roll=10.0, post_roll=6.0):
    """Determine [start_epoch, end_epoch, source_desc] for `box2-stream clip --last-set`."""
    now_ts = float(now_epoch if now_epoch is not None else time.time())
    st = state_data if state_data is not None else read_state()

    # 1. Explicit manual `mark-set` marker if within last 2 hours
    mark_ts = st.get("manual_set_start_epoch")
    if mark_ts is not None and 5.0 <= (now_ts - float(mark_ts)) <= 7200.0:
        return float(mark_ts) - pre_roll, now_ts, "manual set marker"

    # 2. Currently active onstage set in status.json (e.g. comic just stepped off <25s ago)
    try:
        if status_file and Path(status_file).exists():
            live_st = json.loads(Path(status_file).read_text())
            act_start = live_st.get("active_set_start_epoch")
            if act_start is not None and 8.0 <= (now_ts - float(act_start)) <= 7200.0:
                return float(act_start) - pre_roll, now_ts, "active onstage set"
    except Exception:
        pass

    # 3. Most recent completed onstage set in sets.jsonl within last 90 minutes
    recent = load_recent_sets(sets_file, limit=10)
    if recent:
        last = recent[-1]
        end_ts = float(last["end_epoch"])
        start_ts = float(last["start_epoch"])
        if (now_ts - end_ts) <= 5400.0:
            return start_ts - pre_roll, min(now_ts, end_ts + post_roll), f"detected set ({int(last.get('duration_s', 0))}s)"

    # 4. Fallback: last 10 minutes
    return now_ts - 600.0, now_ts, "last 10m fallback (no recent set marker)"


def extract_clip(
    duration_or_mode=None,
    label=None,
    clip_base=DEFAULT_CLIP_BASE,
    status_file=STATUS,
    seg_seconds=15.0,
):
    """Losslessly extract an .mp4 clip from the rolling .ts ring buffer without interrupting Twitch."""
    clip_base = Path(clip_base)
    ring_dir = clip_base / "ring"
    saved_dir = clip_base / "saved"
    sets_file = clip_base / "sets.jsonl"
    saved_dir.mkdir(parents=True, exist_ok=True)

    now_ts = time.time()
    mode_str = str(duration_or_mode or "").strip().lower()
    if mode_str in ("", "--last-set", "last-set", "set"):
        start_epoch, end_epoch, source_desc = resolve_last_set_window(
            sets_file=sets_file, status_file=status_file, now_epoch=now_ts
        )
        # Clear one-shot manual set marker once clipped
        if source_desc == "manual set marker":
            update_state(manual_set_start_epoch=None)
    else:
        dur_s = parse_duration_seconds(duration_or_mode, default_seconds=600.0)
        start_epoch = now_ts - dur_s
        end_epoch = now_ts
        source_desc = f"last {int(round(dur_s))}s"

    segs, trim_offset = select_ring_segments(ring_dir, start_epoch, end_epoch, seg_seconds=seg_seconds)
    if not segs:
        raise RuntimeError(f"No rolling clip segments found in {ring_dir} yet (give stream ~15-30s after start).")

    target_dur = max(5.0, end_epoch - start_epoch)
    safe_label = re.sub(r'[^a-zA-Z0-9_-]+', '_', str(label or 'set')).strip('_') or 'set'
    ts_str = datetime.fromtimestamp(now_ts).strftime('%Y%m%d_%H%M%S')
    out_mp4 = saved_dir / f"clip_{ts_str}_{safe_label}.mp4"

    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as tf:
        concat_path = tf.name
        for seg in segs:
            escaped = str(seg).replace("'", "'\\''")
            tf.write(f"file '{escaped}'\n")

    try:
        cmd = [
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "concat", "-safe", "0", "-i", concat_path,
        ]
        if trim_offset >= 2.0:
            cmd.extend(["-ss", f"{trim_offset:.2f}"])
        cmd.extend([
            "-t", f"{target_dur + 4.0:.2f}",
            "-c", "copy",
            "-bsf:a", "aac_adtstoasc",
            "-movflags", "+faststart",
            str(out_mp4),
        ])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg clip remux failed: {res.stderr.strip()}")
    finally:
        try:
            os.unlink(concat_path)
        except OSError:
            pass

    size_mb = out_mp4.stat().st_size / (1024.0 * 1024.0)
    actual_dur = target_dur
    if os.path.exists(FFPROBE):
        try:
            pr = subprocess.run(
                [FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(out_mp4)],
                capture_output=True, text=True, timeout=5,
            )
            if pr.returncode == 0 and pr.stdout.strip():
                actual_dur = float(pr.stdout.strip())
        except Exception:
            pass

    first_seg_start = segs[0].stat().st_mtime - seg_seconds
    clip_actual_start = first_seg_start + (trim_offset if trim_offset >= 2.0 else 0.0)
    srt_out = box2_captions.export_srt_for_clip(
        mp4_path=out_mp4,
        clip_start_epoch=clip_actual_start,
        clip_end_epoch=clip_actual_start + actual_dur,
        captions_log=clip_base / "captions.jsonl",
    )

    return {
        "path": str(out_mp4),
        "srt_path": str(srt_out) if srt_out else None,
        "duration_s": round(actual_dur, 1),
        "size_mb": round(size_mb, 2),
        "segments_used": len(segs),
        "source": source_desc,
    }


# ----- streaming implementations -----
class Stream:
    """Original passthrough ffmpeg run with a progress watchdog."""

    def __init__(self, source, target, secrets, cfg=None):
        self.secrets = secrets
        self.started = time.monotonic()
        self.last_progress = self.started
        self.stats = {'frame': 0, 'fps': 0.0, 'bitrate': '', 'out_time': '00:00:00', 'mode': 'passthrough'}
        self.errors = []
        self.proc = subprocess.Popen(
            [FFMPEG, '-hide_banner', '-nostdin', '-loglevel', 'error', '-nostats', '-progress', 'pipe:1',
             '-reconnect', '1', '-reconnect_at_eof', '1', '-reconnect_streamed', '1',
             '-reconnect_on_network_error', '1', '-reconnect_delay_max', '2',
             '-rw_timeout', '15000000', '-i', source,
             '-map', '0:v:0', '-map', '0:a:0', '-c:v', 'copy',
             '-c:a', 'aac', '-b:a', '128k', '-ar', '48000', '-ac', '2',
             '-f', 'flv', '-flvflags', 'no_duration_filesize', target],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        threading.Thread(target=self.read_progress, daemon=True).start()
        threading.Thread(target=self.read_errors, daemon=True).start()

    def read_progress(self):
        for line in self.proc.stdout:
            key, _, value = line.strip().partition('=')
            if key == 'frame' and value.isdigit():
                if int(value) > self.stats['frame']:
                    self.last_progress = time.monotonic()
                self.stats['frame'] = int(value)
            elif key == 'fps':
                self.stats['fps'] = float(value or 0)
            elif key in ('bitrate', 'out_time'):
                self.stats[key] = value

    def read_errors(self):
        for line in self.proc.stderr:
            line = scrub(line.strip(), self.secrets)
            if line:
                self.errors = (self.errors + [line])[-5:]
                log(f'ffmpeg: {line}')

    def stalled(self):
        if time.monotonic() - self.started < 30.0:
            return False
        return time.monotonic() - self.last_progress > STALL_SECONDS

    def stop(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)


def next_scheduled_refresh_time(interval_hours=0):
    """Calculates the next top-of-the-hour timestamp divisible by interval_hours (None in marathon mode)."""
    if not interval_hours or interval_hours <= 0:
        return None
    now_dt = datetime.now()
    cand = now_dt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while cand.hour % interval_hours != 0 or cand <= now_dt:
        cand += timedelta(hours=1)
    return cand


class TickerOverlay:
    """Renders broadcast header banner with live moving timestamp, scrolling ticker tape,
    centered STAGE STANDBY badge, and optional warnings when 3-hour VOD mode is active.
    """

    def __init__(self, config_path=str(TICKER_FILE), top_h=110, refresh_hours=0, jokes_path=None):
        self.config_path = config_path
        self.jokes_path = str(jokes_path or JOKES_FILE)
        self.top_h = top_h
        self.refresh_hours = int(refresh_hours)
        self.last_load = 0.0
        self.last_countdown_update = 0.0
        self.current_rem_sec = None
        self.next_time_str = ""
        self.jokes_data = load_jokes_data(self.jokes_path)
        self.data = {
            "title": "BOX 2  |  CANTON REFINERY",
            "seasonal_theme": "black_friday",
            "messages": [
                "NOW ON STAGE: Open Mic Comedy Session",
                "BOOK STAGE TIME: https://box2.yurrmom.com",
                "SPONSOR: YURRMOM.COM",
                "UP NEXT: Comedians In The Box",
            ],
            "scroll_speed": 4,
        }
        self.scroll_x = 0
        self.live_banner = ""
        self.full_ticker_str = ""
        self.plan = None  # Issue #11 V4: box2_presentation.Plan from DirectorStream; None = legacy behaviour
        self._np_cache_key = None
        self._np_bgr = None
        self._np_alpha = None
        self._np_font_tag = None
        self._np_font_song = None
        self._update_full_str()

    def set_live_banner(self, banner_text):
        b = str(banner_text or "").strip()
        if b != self.live_banner:
            self.live_banner = b
            self._update_full_str()

    def set_plan(self, plan):
        """The presentation plan (messages, theme, badge) for the current mode; None restores the legacy ticker."""
        old = self.plan
        self.plan = plan
        if plan is None or old is None or (plan.messages, plan.theme, plan.badge) != (old.messages, old.theme, old.badge):
            self._update_full_str()

    def theme(self):
        if self.plan is not None:
            return self.plan.theme
        return seasonal_theme_now(self.data.get("seasonal_theme", "black_friday"))

    def set_refresh_hours(self, refresh_hours):
        rh = int(refresh_hours)
        if rh != self.refresh_hours:
            self.refresh_hours = rh
            self._update_full_str()

    def _update_full_str(self, test_rem_sec=None):
        base_msgs = list(self.data.get("messages", []))
        if self.refresh_hours <= 0 and test_rem_sec is None:
            # Strip static 3-hour VOD drop notices automatically when running in uninterrupted marathon mode
            base_msgs = [m for m in base_msgs if "3-hour vod" not in m.lower()]

        # Interleave seasonal greeting & jokes cleanly into ticker rotation
        jokes = list(self.jokes_data.get("jokes", []))
        greeting = self.jokes_data.get("seasonal_greeting", "").strip()
        theme = seasonal_theme_now(self.data.get("seasonal_theme", "black_friday"))
        raw_msgs = []
        if greeting and theme != "classic" and not box2_showstart.mentions_retired_theme(greeting, _local_today()):
            raw_msgs.append(greeting)
        if jokes:
            # Weave core venue messages with seasonal & Yurrmom.com jokes in the scrolling ticker
            max_len = max(len(base_msgs), len(jokes))
            for i in range(max_len):
                if i < len(base_msgs):
                    raw_msgs.append(base_msgs[i])
                if i < len(jokes):
                    raw_msgs.append(jokes[i])
        else:
            raw_msgs.extend(base_msgs)

        if self.plan is not None:
            raw_msgs = [m for m in self.plan.messages
                        if self.refresh_hours > 0 or test_rem_sec is not None or "3-hour vod" not in m.lower()]
        if self.live_banner:
            raw_msgs = [self.live_banner] + raw_msgs
        if not raw_msgs:
            raw_msgs = ["BOX 2 LIVE"]

        rem_sec = test_rem_sec
        next_time_str = ""
        if rem_sec is None and self.refresh_hours > 0:
            next_ref = next_scheduled_refresh_time(self.refresh_hours)
            if next_ref:
                now_dt = datetime.now()
                rem_sec = (next_ref - now_dt).total_seconds()
                next_time_str = next_ref.strftime("%I:%M %p").lstrip("0")
        elif rem_sec is not None:
            next_time_str = "3:00 AM"

        self.current_rem_sec = rem_sec
        self.next_time_str = next_time_str

        if rem_sec is not None:
            if rem_sec <= 60:
                s = max(1, int(rem_sec))
                alert = f"*** SCHEDULED RESET IN {s}s -- REFRESHING IN 7s FOR VOD CLIPPING ARCHIVE ***"
                msgs = [alert, alert]
            elif rem_sec <= 300:
                m = int(rem_sec // 60)
                s = int(rem_sec % 60)
                alert = f"WARNING: SCHEDULED 3-HOUR RESET IN {m}m {s:02d}s (AT {next_time_str}) FOR VOD CLIPPING ARCHIVE -- BACK IN 7s"
                msgs = [alert] + raw_msgs
            elif rem_sec <= 600:
                m = int(rem_sec // 60)
                notice = f"NOTICE: 3-Hour VOD reset in {m} min (at {next_time_str}) for clipping archive"
                msgs = [notice] + raw_msgs
            else:
                schedule_msg = f"RESET SCHEDULE: Next 3-hour clipping VOD rollover at {next_time_str} (brief 7s pause)"
                msgs = raw_msgs + [schedule_msg]
        else:
            msgs = raw_msgs

        new_ticker_str = "      *      ".join(msgs) + "      *      "
        if new_ticker_str != self.full_ticker_str:
            self.full_ticker_str = new_ticker_str

    @staticmethod
    def _draw_autumn_leaf_cv2(img, cx, cy, scale=1.0, color_bgr=(35, 130, 240)):
        """Draw an unmistakable 3-lobe autumn maple leaf with a bottom stem."""
        blade = np.array([
            [cx, int(cy - 10 * scale)],                    # top center point
            [int(cx + 3 * scale), int(cy - 4 * scale)],
            [int(cx + 10 * scale), int(cy - 6 * scale)],   # upper-right lobe tip
            [int(cx + 7 * scale), int(cy + 0 * scale)],
            [int(cx + 9 * scale), int(cy + 3 * scale)],    # lower-right lobe tip
            [int(cx + 2 * scale), int(cy + 5 * scale)],    # leaf base right
            [int(cx - 2 * scale), int(cy + 5 * scale)],    # leaf base left
            [int(cx - 9 * scale), int(cy + 3 * scale)],    # lower-left lobe tip
            [int(cx - 7 * scale), int(cy + 0 * scale)],
            [int(cx - 10 * scale), int(cy - 6 * scale)],   # upper-left lobe tip
            [int(cx - 3 * scale), int(cy - 4 * scale)],
        ], dtype=np.int32)
        cv2.fillPoly(img, [blade], color_bgr, lineType=cv2.LINE_AA)
        # Stem + central midrib vein
        stem_bgr = tuple(max(0, int(c * 0.65)) for c in color_bgr)
        cv2.line(img, (cx, int(cy - 5 * scale)), (cx, int(cy + 10 * scale)), stem_bgr, max(1, int(round(1.6 * scale))), cv2.LINE_AA)
        cv2.line(img, (cx, int(cy + 10 * scale)), (int(cx + 2 * scale), int(cy + 11 * scale)), color_bgr, max(1, int(round(1.5 * scale))), cv2.LINE_AA)

    @staticmethod
    def _draw_price_tag_cv2(img, cx, cy, scale=1.0):
        """Draw a crisp angled Black Friday deal tag (crimson body, gold border & punch hole)."""
        pts = np.array([
            [int(cx - 9 * scale), int(cy - 2 * scale)],
            [int(cx - 2 * scale), int(cy - 9 * scale)],
            [int(cx + 8 * scale), int(cy + 1 * scale)],
            [int(cx + 1 * scale), int(cy + 8 * scale)],
        ], dtype=np.int32)
        cv2.fillPoly(img, [pts], (45, 32, 218), lineType=cv2.LINE_AA)
        cv2.polylines(img, [pts], True, (55, 200, 255), max(1, int(round(1.3 * scale))), cv2.LINE_AA)
        cv2.circle(img, (int(cx - 4 * scale), int(cy - 4 * scale)), max(1, int(round(1.8 * scale))), (12, 12, 16), -1, cv2.LINE_AA)

    def reload_if_needed(self):
        now_mono = time.monotonic()
        if now_mono - self.last_load > 2.0:
            self.last_load = now_mono
            changed = False
            if os.path.exists(self.config_path):
                try:
                    with open(self.config_path) as f:
                        loaded = json.load(f)
                    if loaded != self.data:
                        self.data = loaded
                        changed = True
                except Exception:
                    pass
            new_jokes = load_jokes_data(self.jokes_path)
            if new_jokes != self.jokes_data:
                self.jokes_data = new_jokes
                changed = True
            if changed:
                self._update_full_str()

        if now_mono - self.last_countdown_update >= 1.0:
            self.last_countdown_update = now_mono
            self._update_full_str()

    def draw(self, frame_bgr, standby_mode=False):
        h, w = frame_bgr.shape[:2]
        self.reload_if_needed()
        theme = self.theme()
        is_tg = (theme == "thanksgiving")
        is_bf = (theme == "black_friday")
        # A live public program's palette (programming profiles); None keeps the theme colours exactly.
        pal = self.plan.palette if (self.plan is not None and getattr(self.plan, "palette", None)) else None

        # 1. Solid matte banner background (y=0 to top_h)
        if pal:
            frame_bgr[:self.top_h, :] = pal["matte"]
            sep_color = pal["rule"]
        else:
            frame_bgr[:self.top_h, :] = (10, 10, 14) if is_bf else ((12, 14, 20) if is_tg else (15, 15, 18))
            sep_color = (48, 188, 250) if is_bf else ((40, 115, 205) if is_tg else (70, 70, 80))
        cv2.line(frame_bgr, (0, self.top_h - 1), (w, self.top_h - 1), sep_color, 2)

        # 2. [● LIVE] badge
        cv2.rectangle(frame_bgr, (20, 12), (120, 42), (30, 30, 190), -1)
        cv2.circle(frame_bgr, (38, 27), 4, (255, 255, 255), -1)
        cv2.putText(frame_bgr, "LIVE", (52, 33), cv2.FONT_HERSHEY_DUPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)

        # 3. Stage title (+ seasonal accent icon)
        title = self.data.get("title", "BOX 2  |  CANTON REFINERY")
        title_x = 140
        if is_bf:
            self._draw_price_tag_cv2(frame_bgr, 143, 27, scale=1.0)
            title_x = 160
        elif is_tg:
            self._draw_autumn_leaf_cv2(frame_bgr, 142, 27, scale=0.95, color_bgr=(30, 135, 245))
            title_x = 160
        cv2.putText(frame_bgr, title, (title_x, 33), cv2.FONT_HERSHEY_DUPLEX, 0.6, pal["text"] if pal else (225, 232, 242),
                    1, cv2.LINE_AA)

        # 4. Imminent reset warning badge (<= 180s) OR centered STAGE STANDBY badge
        rem_sec = self.current_rem_sec
        if rem_sec is not None and rem_sec <= 180:
            if rem_sec <= 60:
                badge_text = f"RESET IN {max(1, int(rem_sec))}s"
                badge_bg = (15, 35, 90)
                badge_border = (0, 180, 255)
                text_color = (0, 220, 255)
            else:
                m = int(rem_sec // 60)
                s = int(rem_sec % 60)
                badge_text = f"RESET IN {m}m {s:02d}s"
                badge_bg = (20, 45, 100)
                badge_border = (0, 160, 230)
                text_color = (0, 210, 255)

            (tw, th), _ = cv2.getTextSize(badge_text, cv2.FONT_HERSHEY_DUPLEX, 0.55, 1)
            bx1, by1 = 500, 12
            bx2, by2 = max(730, bx1 + tw + 32), 42
            tx = bx1 + ((bx2 - bx1) - tw) // 2
            ty = by1 + ((by2 - by1) + th) // 2
            cv2.rectangle(frame_bgr, (bx1, by1), (bx2, by2), badge_bg, -1)
            cv2.rectangle(frame_bgr, (bx1, by1), (bx2, by2), badge_border, 1)
            cv2.putText(frame_bgr, badge_text, (tx, ty), cv2.FONT_HERSHEY_DUPLEX, 0.55, text_color, 1, cv2.LINE_AA)
        elif (standby_mode or (self.plan is not None and self.plan.phase != "house")) and \
                self.data.get("privacy_placeholder", {}).get("show_standby_badge", True):
            default_standby = (
                "BLACK FRIDAY | STANDBY"
                if is_bf
                else ("HAPPY THANKSGIVING | STANDBY" if is_tg else "STAGE STANDBY")
            )
            standby_label = self.plan.badge if self.plan is not None else \
                self.data.get("privacy_placeholder", {}).get("badge_label", default_standby)
            if box2_showstart.mentions_retired_theme(standby_label, _local_today()):
                standby_label = "STAGE STANDBY"  # Issue #14: an expired seasonal label is not shown
            (tw, th), _ = cv2.getTextSize(standby_label, cv2.FONT_HERSHEY_DUPLEX, 0.50, 1)
            bx1, by1 = (490 if is_bf else (478 if is_tg else 500)), 12
            bx2, by2 = max(710, bx1 + tw + 30), 42
            tx = bx1 + ((bx2 - bx1) - tw) // 2
            ty = by1 + ((by2 - by1) + th) // 2
            bg_c = (18, 16, 36) if is_bf else ((18, 28, 48) if is_tg else (32, 34, 42))
            bd_c = (55, 195, 255) if is_bf else ((45, 145, 235) if is_tg else (110, 115, 130))
            tx_c = (105, 222, 255) if is_bf else ((120, 205, 255) if is_tg else (205, 210, 220))
            if pal:
                bg_c, bd_c, tx_c = pal["badge_bg"], pal["accent"], pal["badge_text"]
            cv2.rectangle(frame_bgr, (bx1, by1), (bx2, by2), bg_c, -1)
            cv2.rectangle(frame_bgr, (bx1, by1), (bx2, by2), bd_c, 1)
            cv2.putText(frame_bgr, standby_label, (tx, ty), cv2.FONT_HERSHEY_DUPLEX, 0.50, tx_c, 1, cv2.LINE_AA)

        # 5. Live moving timestamp (updates each second)
        now_str = datetime.now(box2_authority.ZoneInfo(box2_authority.DEFAULT_TZ)).strftime("%m/%d/%Y  %I:%M:%S %p")
        cv2.putText(frame_bgr, now_str, (w - 380, 33), cv2.FONT_HERSHEY_DUPLEX, 0.58, (220, 225, 230), 1, cv2.LINE_AA)

        # 6. Ticker tape box (y=50 to 96)
        is_imminent = rem_sec is not None and rem_sec <= 300
        if is_imminent:
            box_border_color = (0, 180, 255)
            ticker_text_color = (0, 220, 255)
            box_bg_color = (28, 28, 34)
        elif is_bf:
            box_border_color = (48, 185, 248)   # crisp Black Friday deal gold in BGR
            ticker_text_color = (75, 218, 255)  # high-contrast Black Friday gold (#FFDA4B) in BGR
            box_bg_color = (12, 13, 18)         # deep matte obsidian
        elif is_tg:
            box_border_color = (42, 125, 218)   # warm harvest copper-gold in BGR
            ticker_text_color = (75, 198, 255)  # rich warm Thanksgiving gold (#FFC64B) in BGR
            box_bg_color = (18, 22, 32)
        elif pal:
            box_border_color = pal["accent"]
            ticker_text_color = pal["ticker_text"]
            box_bg_color = pal["ticker_bg"]
        else:
            box_border_color = (60, 60, 70)
            ticker_text_color = (0, 230, 255)
            box_bg_color = (28, 28, 34)

        box_x1, box_y1, box_x2, box_y2 = 20, 50, w - 20, 96
        cv2.rectangle(frame_bgr, (box_x1, box_y1), (box_x2, box_y2), box_bg_color, -1)
        cv2.rectangle(frame_bgr, (box_x1, box_y1), (box_x2, box_y2), box_border_color, 1)

        # 7. Smooth scrolling text clipped inside ROI
        ticker_roi = frame_bgr[box_y1 + 1:box_y2 - 1, box_x1 + 2:box_x2 - 2]
        roi_h, roi_w = ticker_roi.shape[:2]

        font = cv2.FONT_HERSHEY_DUPLEX
        font_scale = 0.58
        font_thick = 1
        (tw, _), _ = cv2.getTextSize(self.full_ticker_str, font, font_scale, font_thick)

        speed = self.data.get("scroll_speed", 4)
        self.scroll_x = (self.scroll_x + speed) % max(1, tw)

        start_x = -self.scroll_x
        cv2.putText(ticker_roi, self.full_ticker_str, (start_x, 30), font, font_scale, ticker_text_color, font_thick, cv2.LINE_AA)
        if start_x + tw < roi_w:
            cv2.putText(ticker_roi, self.full_ticker_str, (start_x + tw, 30), font, font_scale, ticker_text_color, font_thick, cv2.LINE_AA)

    def _get_np_fonts(self):
        if self._np_font_tag is not None or not HAS_PIL:
            return self._np_font_tag, self._np_font_song
        for fp in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/Library/Fonts/Arial Bold.ttf",
        ):
            if os.path.exists(fp):
                try:
                    self._np_font_tag = ImageFont.truetype(fp, 11)
                    self._np_font_song = ImageFont.truetype(fp, 13)
                    return self._np_font_tag, self._np_font_song
                except Exception:
                    pass
        self._np_font_tag = ImageFont.load_default()
        self._np_font_song = ImageFont.load_default()
        return self._np_font_tag, self._np_font_song

    def _build_now_playing_tab(self, tag_str, song_str, theme):
        is_tg = (theme == "thanksgiving")
        is_bf = (theme == "black_friday")
        tab_h = 30
        if not HAS_PIL:
            full_s = f"{tag_str}: {song_str}"
            (tw, _), _ = cv2.getTextSize(full_s, cv2.FONT_HERSHEY_DUPLEX, 0.45, 1)
            tab_w = min(560, max(220, tw + 46))
            bgr = np.full((tab_h, tab_w, 3), (12, 12, 16) if is_bf else (16, 20, 30), dtype=np.uint8)
            alpha = np.full((tab_h, tab_w, 1), 0.90, dtype=np.float32)
            bd = (50, 190, 245) if is_bf else ((42, 130, 225) if is_tg else (90, 110, 140))
            cv2.line(bgr, (0, 0), (0, tab_h - 1), bd, 1)
            cv2.line(bgr, (tab_w - 1, 0), (tab_w - 1, tab_h - 1), bd, 1)
            cv2.line(bgr, (0, tab_h - 1), (tab_w - 1, tab_h - 1), bd, 1)
            cv2.putText(bgr, full_s, (34, 20), cv2.FONT_HERSHEY_DUPLEX, 0.44, (230, 240, 250), 1, cv2.LINE_AA)
            return bgr, alpha

        f_tag, f_song = self._get_np_fonts()
        dummy = Image.new("RGBA", (10, 10))
        d0 = ImageDraw.Draw(dummy)
        tb = d0.textbbox((0, 0), tag_str, font=f_tag)
        sb = d0.textbbox((0, 0), song_str, font=f_song)
        tag_w = tb[2] - tb[0]
        song_w = sb[2] - sb[0]
        # Layout: [12px pad] [18px eq bars] [8px gap] [tag pill] [10px gap] [song title] [14px pad]
        tab_w = min(620, max(230, 12 + 18 + 8 + (tag_w + 14) + 10 + song_w + 16))

        img = Image.new("RGBA", (tab_w, tab_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        bg_rgba = (12, 12, 16, 238) if is_bf else ((24, 15, 10, 232) if is_tg else (18, 20, 28, 230))
        border_rgba = (245, 190, 50, 240) if is_bf else ((225, 128, 42, 235) if is_tg else (90, 130, 175, 220))
        # Docked tab shape: square top corners flush against y=top_h-1, rounded bottom corners
        draw.rounded_rectangle([(0, -8), (tab_w - 1, tab_h - 1)], radius=9, fill=bg_rgba, outline=border_rgba, width=1)

        pill_x1 = 38
        pill_x2 = pill_x1 + tag_w + 14
        if tag_str == "SPOTIFY":
            pill_fill = (24, 135, 68, 235)
            pill_txt = (240, 255, 245, 255)
        elif is_bf:
            pill_fill = (175, 28, 42, 245)
            pill_txt = (255, 232, 135, 255)
        elif is_tg:
            pill_fill = (78, 36, 14, 245)
            pill_txt = (255, 210, 108, 255)
        else:
            pill_fill = (32, 46, 68, 240)
            pill_txt = (120, 225, 255, 255)

        draw.rounded_rectangle([(pill_x1, 6), (pill_x2, tab_h - 6)], radius=5, fill=pill_fill)
        draw.text((pill_x1 + 7, 8), tag_str, font=f_tag, fill=pill_txt)

        song_x = pill_x2 + 10
        draw.text((song_x + 1, 8), song_str, font=f_song, fill=(0, 0, 0, 180))
        draw.text((song_x, 7), song_str, font=f_song, fill=(255, 246, 230, 255))

        arr = np.array(img)
        bgr = arr[:, :, [2, 1, 0]].copy()
        alpha = (arr[:, :, 3:4].astype(np.float32)) / 255.0
        return bgr, alpha

    def draw_now_playing_tab(self, frame_bgr, music_stats):
        """Draw compact docked 'Now Playing' tab right beneath the ticker bar when music is playing."""
        if not music_stats or not music_stats.get("music_playing"):
            return
        np_cfg = self.data.get("now_playing_tab", {})
        if isinstance(np_cfg, dict) and not np_cfg.get("enabled", True):
            return

        tag_str, song_str = format_now_playing_label(
            raw_track=music_stats.get("music_track", ""),
            audio_source=music_stats.get("audio_source", "house_ssd"),
            ad_shield_active=bool(music_stats.get("ad_shield_active", False)),
        )
        if not song_str:
            return

        theme = self.theme()
        is_tg = (theme == "thanksgiving")
        is_bf = (theme == "black_friday")
        ckey = (tag_str, song_str, theme)
        if ckey != self._np_cache_key or self._np_bgr is None:
            self._np_bgr, self._np_alpha = self._build_now_playing_tab(tag_str, song_str, theme)
            self._np_cache_key = ckey

        fh, fw = frame_bgr.shape[:2]
        tab_h, tab_w = self._np_bgr.shape[:2]
        align = str((np_cfg or {}).get("align", "right")).lower()
        x1 = 20 if align == "left" else max(20, (fw - 20) - tab_w)
        y1 = self.top_h - 1
        x2, y2 = min(fw, x1 + tab_w), min(fh, y1 + tab_h)
        if y2 - y1 != tab_h or x2 - x1 != tab_w:
            return

        roi = frame_bgr[y1:y2, x1:x2].astype(np.float32)
        frame_bgr[y1:y2, x1:x2] = (
            roi * (1.0 - self._np_alpha) + self._np_bgr.astype(np.float32) * self._np_alpha
        ).astype(np.uint8)

        # Animated 4-bar mini audio equalizer on left side of tab
        t = time.monotonic()
        bar_color = (
            (95, 215, 50)
            if tag_str == "SPOTIFY"
            else ((55, 205, 255) if is_bf else ((65, 195, 255) if is_tg else (0, 225, 255)))
        )
        for bi, freq in enumerate((5.2, 7.1, 4.3, 6.4)):
            bh = int(4 + 11 * (0.5 + 0.5 * math.sin(t * freq + bi * 1.3)))
            bx = x1 + 13 + bi * 5
            by2 = y1 + tab_h - 7
            by1 = by2 - bh
            cv2.rectangle(frame_bgr, (bx, by1), (bx + 2, by2), bar_color, -1)


class ShowtimeCountdownOverlay:
    """Large bottom-right Showtime Countdown + Seasonal Cheer + Rotating Joke Spotlight card.

    - Displays a big, high-contrast PIL-rendered countdown (`HH : MM : SS`) to 9:00 PM EST
      in the bottom-right corner alongside a rotating comedy/YurrMom.com joke spotlight.
    - Re-renders the card image only once per second (cached RGBA array), keeping per-frame
      blending under 0.3ms on Jetson Orin Nano.
    - Adds subtle drifting autumn harvest leaves in the dark standby side margins when
      `seasonal_theme == "thanksgiving"`.
    """

    def __init__(
        self,
        config_path=str(TICKER_FILE),
        jokes_path=None,
        base_w=1280,
        base_h=720,
        start_hour=21,
        end_hour=2,
    ):
        self.config_path = config_path
        self.jokes_path = str(jokes_path or JOKES_FILE)
        self.base_w = base_w
        self.base_h = base_h
        self.start_hour = int(start_hour)
        self.end_hour = int(end_hour)
        self.schedule = None  # box2_authority.ShowSchedule, set by DirectorStream
        self.theme_override = None  # Issue #11 V4: the presentation plan's (retired-aware) theme
        self.target_epoch = None    # Issue #11 V4: the next real show; None = the nightly schedule

        self.enabled = True
        self.theme = "black_friday"
        # 15% more compact (382x142 vs 450x166), vertically center-aligned with Parking Lot PIP (y=495..686 -> mid_y=590.5)
        self.card_w = 382
        self.card_h = 142
        self.timer_font_size = 52
        self.x = base_w - self.card_w - 26  # x = 872 on 1280x720 (matches 26px left margin of Parking Lot PIP)
        self.y = int(round((495 + 191 / 2.0) - self.card_h / 2.0))  # y = 520 -> mid_y = 591.0 (matches PIP mid_y = 590.5)
        self.show_falling_leaves = False

        self.last_check = 0.0
        self._fonts = {}
        self._cached_key = None
        self._cached_bgr = None
        self._cached_alpha = None
        self._leaf_particles = [
            {"x": 42.0, "y": 140.0, "vy": 1.6, "phase": 0.0, "color": (30, 125, 240), "scale": 1.0},
            {"x": 355.0, "y": 290.0, "vy": 1.3, "phase": 1.8, "color": (35, 70, 210), "scale": 0.85},
            {"x": 850.0, "y": 180.0, "vy": 1.5, "phase": 3.1, "color": (55, 185, 250), "scale": 0.95},
            {"x": 1225.0, "y": 260.0, "vy": 1.8, "phase": 4.5, "color": (28, 110, 235), "scale": 1.05},
            {"x": 1060.0, "y": 130.0, "vy": 1.4, "phase": 2.2, "color": (45, 160, 245), "scale": 0.80},
        ]
        self._reload(force=True)

    def _start_minute(self):
        return int(self.schedule.start.minute) if self.schedule is not None else 0

    def _get_font(self, size):
        if size in self._fonts:
            return self._fonts[size]
        if not HAS_PIL:
            return None
        for fp in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/Library/Fonts/Arial Bold.ttf",
        ):
            if os.path.exists(fp):
                try:
                    f = ImageFont.truetype(fp, size)
                    self._fonts[size] = f
                    return f
                except Exception:
                    pass
        f = ImageFont.load_default()
        self._fonts[size] = f
        return f

    def _reload(self, force=False):
        now_m = time.monotonic()
        if not force and (now_m - self.last_check < 2.0):
            return
        self.last_check = now_m
        if os.path.exists(self.config_path):
            try:
                tk = json.loads(Path(self.config_path).read_text())
                self.theme = normalize_seasonal_theme(tk.get("seasonal_theme", "black_friday"))
                p_cfg = tk.get("privacy_placeholder", {})
                cam_cfg = tk.get("parking_lot_camera", {})
                pip_x = int(p_cfg.get("cam2_x", 26))
                pip_y = int(p_cfg.get("cam2_y", 495))
                pip_h = int(cam_cfg.get("height", 191))
                pip_mid_y = pip_y + pip_h / 2.0

                c_cfg = tk.get("showtime_countdown", {})
                if isinstance(c_cfg, dict):
                    self.enabled = bool(c_cfg.get("enabled", True))
                    new_w = int(c_cfg.get("width", 382))
                    new_h = int(c_cfg.get("height", 142))
                    new_fs = int(c_cfg.get("timer_font_size", 52))
                    if (new_w, new_h, new_fs) != (self.card_w, self.card_h, self.timer_font_size):
                        self.card_w, self.card_h, self.timer_font_size = new_w, new_h, new_fs
                        self._cached_key = None
                    default_x = self.base_w - self.card_w - pip_x
                    default_y = int(round(pip_mid_y - self.card_h / 2.0))
                    self.x = int(c_cfg.get("x", default_x))
                    self.y = int(c_cfg.get("y", default_y))
                    self.show_falling_leaves = bool(c_cfg.get("falling_leaves", self.theme == "thanksgiving"))
                else:
                    self.x = self.base_w - self.card_w - pip_x
                    self.y = int(round(pip_mid_y - self.card_h / 2.0))
            except Exception:
                pass

    @staticmethod
    def _wrap_text(draw, text, font, max_w, max_lines=3):
        words = str(text or "").split()
        if not words:
            return []
        lines = []
        cur = words[0]
        for w in words[1:]:
            test = f"{cur} {w}"
            bbox = draw.textbbox((0, 0), test, font=font)
            if (bbox[2] - bbox[0]) <= max_w:
                cur = test
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            if len(lines[-1]) > 3:
                lines[-1] = lines[-1].rstrip(" .,") + "..."
        return lines

    @staticmethod
    def _draw_pil_maple_leaf(draw, cx, cy, r, fill_rgba):
        """Draw a crisp 3-lobed autumn maple leaf with visible petiole stem & veins."""
        pts = [
            (cx, cy - r * 1.05),                 # crown tip
            (cx + r * 0.22, cy - r * 0.45),
            (cx + r * 0.52, cy - r * 0.72),
            (cx + r * 0.48, cy - r * 0.30),
            (cx + r * 1.02, cy - r * 0.42),      # right main lobe
            (cx + r * 0.68, cy + r * 0.05),
            (cx + r * 0.85, cy + r * 0.28),      # right lower flare
            (cx + r * 0.16, cy + r * 0.42),      # base right
            (cx - r * 0.16, cy + r * 0.42),      # base left
            (cx - r * 0.85, cy + r * 0.28),      # left lower flare
            (cx - r * 0.68, cy + r * 0.05),
            (cx - r * 1.02, cy - r * 0.42),      # left main lobe
            (cx - r * 0.48, cy - r * 0.30),
            (cx - r * 0.52, cy - r * 0.72),
            (cx - r * 0.22, cy - r * 0.45),
        ]
        draw.polygon(pts, fill=fill_rgba)
        # Stem extending below leaf base + darker midrib vein
        vein_rgba = (max(0, fill_rgba[0] - 75), max(0, fill_rgba[1] - 55), max(0, fill_rgba[2] - 25), fill_rgba[3])
        draw.line([(cx, cy + r * 0.40), (cx + r * 0.18, cy + r * 1.05)], fill=fill_rgba, width=2)
        draw.line([(cx, cy - r * 0.55), (cx, cy + r * 0.42)], fill=vein_rgba, width=1)
        draw.line([(cx, cy + r * 0.10), (cx + r * 0.55, cy - r * 0.20)], fill=vein_rgba, width=1)
        draw.line([(cx, cy + r * 0.10), (cx - r * 0.55, cy - r * 0.20)], fill=vein_rgba, width=1)

    @staticmethod
    def _draw_pil_price_tag(draw, cx, cy, r):
        """Draw a crisp angled Black Friday deal tag icon with gold outline and punch hole."""
        pts = [
            (cx - r * 0.90, cy - r * 0.20),
            (cx - r * 0.20, cy - r * 0.90),
            (cx + r * 0.85, cy + r * 0.15),
            (cx + r * 0.15, cy + r * 0.85),
        ]
        draw.polygon(pts, fill=(220, 34, 48, 255), outline=(255, 208, 72, 255))
        hr = max(1.4, r * 0.18)
        hx, hy = cx - r * 0.40, cy - r * 0.40
        draw.ellipse([(hx - hr, hy - hr), (hx + hr, hy + hr)], fill=(20, 14, 18, 255))

    def _build_card(self, rem_sec_int, theme, when=None):
        """``when``: (long, compact) labels of the real next show (Issue #11 V4); None keeps the legacy "9PM"."""
        is_tg = (theme == "thanksgiving")
        is_bf = (theme == "black_friday")
        w, h = self.card_w, self.card_h
        if not HAS_PIL:
            bgr = np.full((h, w, 3), (12, 12, 16) if is_bf else (18, 22, 32), dtype=np.uint8)
            alpha = np.full((h, w, 1), 0.88, dtype=np.float32)
            hrs = rem_sec_int // 3600
            mins = (rem_sec_int % 3600) // 60
            secs = rem_sec_int % 60
            txt = f"{hrs:02d}:{mins:02d}:{secs:02d}" if rem_sec_int > 0 else "SHOW LIVE!"
            cv2.rectangle(bgr, (0, 0), (w - 1, h - 1), (48, 190, 245) if is_bf else (45, 145, 240), 2)
            cv2.putText(bgr, "BLACK FRIDAY SHOWTIME" if is_bf else "SHOWTIME COUNTDOWN", (22, 34), cv2.FONT_HERSHEY_DUPLEX, 0.65, (80, 215, 255), 1, cv2.LINE_AA)
            cv2.putText(bgr, txt, (32, 114), cv2.FONT_HERSHEY_DUPLEX, 2.0, (255, 255, 255), 3, cv2.LINE_AA)
            return bgr, alpha

        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        bg_rgba = (12, 12, 16, 238) if is_bf else ((26, 15, 10, 232) if is_tg else (18, 20, 28, 228))
        outer_border = (245, 190, 48, 248) if is_bf else ((238, 134, 42, 248) if is_tg else (0, 195, 255, 225))
        inner_border = (230, 48, 62, 150) if is_bf else ((255, 204, 96, 130) if is_tg else (90, 140, 190, 100))
        header_fill = (24, 16, 20, 250) if is_bf else ((62, 29, 13, 248) if is_tg else (28, 34, 48, 245))

        draw.rounded_rectangle([(0, 0), (w - 1, h - 1)], radius=12, fill=bg_rgba, outline=outer_border, width=2)
        draw.rounded_rectangle([(4, 4), (w - 5, h - 5)], radius=9, outline=inner_border, width=1)
        hdr_h = 35
        draw.rounded_rectangle([(2, 2), (w - 3, hdr_h)], radius=10, fill=header_fill)
        draw.line([(6, hdr_h), (w - 7, hdr_h)], fill=outer_border, width=1)

        f_hdr = self._get_font(12)
        f_timer = self._get_font(self.timer_font_size)
        f_unit = self._get_font(10)
        f_sub = self._get_font(11)

        if is_bf:
            self._draw_pil_price_tag(draw, 22, 18, 8)
            self._draw_pil_price_tag(draw, w - 22, 18, 8)
            hdr_text = f"BLACK FRIDAY  •  SHOWTIME {when[1]}" if when else "BLACK FRIDAY  •  SHOWTIME @ 9PM"
            hdr_color = (255, 218, 92, 255)
        elif is_tg:
            self._draw_pil_maple_leaf(draw, 20, 18, 8, (248, 145, 40, 255))
            self._draw_pil_maple_leaf(draw, w - 20, 18, 8, (224, 78, 45, 255))
            hdr_text = f"THANKSGIVING  •  SHOWTIME {when[1]}" if when else "HAPPY THANKSGIVING  •  SHOWTIME @ 9PM"
            hdr_color = (255, 212, 110, 255)
        else:
            if when:
                hdr_text = f"LIVE STAGE  •  SCHEDULED {when[0]}"
            else:
                _, sched_words = box2_showstart.countdown_words(1, self.start_hour, self._start_minute())
                hdr_text = "LIVE STAGE  •  " + sched_words.split("  •  ")[0]
            hdr_color = (120, 225, 255, 255)

        hb = draw.textbbox((0, 0), hdr_text, font=f_hdr)
        draw.text(((w - (hb[2] - hb[0])) // 2, 11), hdr_text, font=f_hdr, fill=hdr_color)

        unit_fill = (235, 198, 115, 240) if is_bf else ((235, 185, 122, 240) if is_tg else (175, 195, 215, 230))
        if rem_sec_int > 0:
            hrs = rem_sec_int // 3600
            mins = (rem_sec_int % 3600) // 60
            secs = rem_sec_int % 60
            digit_fill = (255, 248, 232, 255) if rem_sec_int > 60 else (255, 198, 72, 255)

            # Render HH, MM, SS in proportional columns with HOURS / MINUTES / SECONDS centered below each pair
            col_step = int(round(w * 0.27))
            col_centers = (w // 2 - col_step, w // 2, w // 2 + col_step)
            parts = ((f"{hrs:02d}", "HOURS"), (f"{mins:02d}", "MINUTES"), (f"{secs:02d}", "SECONDS"))
            if hrs >= 100:  # a show four or more days away: days, hours, minutes (never a 3-digit column)
                parts = ((f"{hrs // 24:02d}", "DAYS"), (f"{hrs % 24:02d}", "HOURS"), (f"{mins:02d}", "MINUTES"))
            ty = 41
            unit_y = h - 24
            for cx, (val_s, lbl_s) in zip(col_centers, parts):
                vb = draw.textbbox((0, 0), val_s, font=f_timer)
                vx = cx - (vb[2] - vb[0]) // 2
                draw.text((vx + 2, ty + 2), val_s, font=f_timer, fill=(0, 0, 0, 200))
                draw.text((vx, ty), val_s, font=f_timer, fill=digit_fill)

                lb = draw.textbbox((0, 0), lbl_s, font=f_unit)
                lx = cx - (lb[2] - lb[0]) // 2
                draw.text((lx, unit_y), lbl_s, font=f_unit, fill=unit_fill)

            colon_fill = (245, 190, 55, 245) if is_bf else ((245, 175, 75, 245) if is_tg else digit_fill)
            for sep_x in (w // 2 - col_step // 2, w // 2 + col_step // 2):
                cb = draw.textbbox((0, 0), ":", font=f_timer)
                cx_s = sep_x - (cb[2] - cb[0]) // 2
                draw.text((cx_s + 2, ty + 2), ":", font=f_timer, fill=(0, 0, 0, 180))
                draw.text((cx_s, ty - 2), ":", font=f_timer, fill=colon_fill)
        else:
            # Issue #14: this card is drawn only while the stage is NOT on air, so at or after the start it
            # says the show is delayed. It never claims SHOWTIME.
            t_str, sub_str = box2_showstart.countdown_words(rem_sec_int, self.start_hour, self._start_minute())
            size = self.timer_font_size
            tb = draw.textbbox((0, 0), t_str, font=f_timer)
            while tb[2] - tb[0] > w - 28 and size > 20:
                size -= 4
                f_timer = self._get_font(size)
                tb = draw.textbbox((0, 0), t_str, font=f_timer)
            tx = (w - (tb[2] - tb[0])) // 2
            draw.text((tx + 2, 46), t_str, font=f_timer, fill=(0, 0, 0, 200))
            draw.text((tx, 44), t_str, font=f_timer, fill=(255, 205, 85, 255))
            sb = draw.textbbox((0, 0), sub_str, font=f_sub)
            draw.text(((w - (sb[2] - sb[0])) // 2, h - 25), sub_str, font=f_sub, fill=unit_fill)

        arr = np.array(img)
        bgr = arr[:, :, [2, 1, 0]].copy()
        alpha = (arr[:, :, 3:4].astype(np.float32)) / 255.0
        return bgr, alpha

    def _draw_falling_leaves(self, frame_bgr, top_matte_h=110):
        t = time.monotonic()
        fh, fw = frame_bgr.shape[:2]
        for p in self._leaf_particles:
            p["y"] += p["vy"]
            if p["y"] > fh - 235:
                p["y"] = float(top_matte_h + 14)
            sway_x = int(p["x"] + 14.0 * math.sin(t * 1.4 + p["phase"]))
            ly = int(p["y"])
            if top_matte_h + 8 < ly < fh - 230 and 12 < sway_x < fw - 12:
                roi = frame_bgr[ly - 12:ly + 12, sway_x - 12:sway_x + 12]
                if roi.shape[:2] == (24, 24):
                    overlay = roi.copy()
                    TickerOverlay._draw_autumn_leaf_cv2(overlay, 12, 12, scale=p["scale"], color_bgr=p["color"])
                    cv2.addWeighted(overlay, 0.52, roi, 0.48, 0, roi)

    def draw(self, frame_bgr, standby_mode=True, top_matte_h=110, now_dt=None):
        self._reload()
        if not self.enabled or not standby_mode:
            return

        theme = seasonal_theme_now(self.theme_override or self.theme)
        if theme == "thanksgiving" and self.show_falling_leaves:
            self._draw_falling_leaves(frame_bgr, top_matte_h=top_matte_h)

        if self.target_epoch is not None and now_dt is None:
            rem_sec = max(0, int(round(self.target_epoch - time.time())))
        else:
            rem_sec = int(round(seconds_until_showtime(now_dt=now_dt, start_hour=self.start_hour,
                                                       end_hour=self.end_hour, schedule=self.schedule)))
        when = None
        if self.target_epoch is not None and now_dt is None:
            tz = self.schedule.tz if self.schedule is not None else box2_authority.ZoneInfo(box2_authority.DEFAULT_TZ)
            now_e = time.time()
            when = (box2_presentation.showtime_label(self.target_epoch, now_e, tz),
                    box2_presentation.showtime_label(self.target_epoch, now_e, tz, compact=True))
        cache_key = (rem_sec, theme, when)
        if cache_key != self._cached_key or self._cached_bgr is None:
            self._cached_bgr, self._cached_alpha = self._build_card(rem_sec, theme, when)
            self._cached_key = cache_key

        fh, fw = frame_bgr.shape[:2]
        x1 = max(0, min(fw - self.card_w, self.x))
        y1 = max(top_matte_h + 4, min(fh - self.card_h, self.y))
        x2, y2 = x1 + self.card_w, y1 + self.card_h
        roi = frame_bgr[y1:y2, x1:x2].astype(np.float32)
        frame_bgr[y1:y2, x1:x2] = (
            roi * (1.0 - self._cached_alpha) + self._cached_bgr.astype(np.float32) * self._cached_alpha
        ).astype(np.uint8)


class WallOverlay:
    """Subtle painted wall branding displayed on the dark stage wall when stage is empty."""

    def __init__(self, config_path=str(TICKER_FILE), base_w=1280, base_h=720):
        self.config_path = config_path
        self.w = base_w
        self.h = base_h
        self.last_mtime = 0
        self.last_check = 0
        self.enabled = True
        self.lines = ["PARKING LOT", "CENTER"]
        self.x = 210
        self.y = 170
        self.font_size = 32
        self.letter_spacing = 6
        self.max_opacity = 0.55
        self.fade_speed = 0.04
        self.color = (220, 222, 225)
        self.style = "stacked"

        self.current_opacity = 0.55
        self.roi_x1 = 0
        self.roi_y1 = 0
        self.roi_x2 = 0
        self.roi_y2 = 0
        self.alpha_mask_roi = None
        self.color_bgr = None
        self._load_config(force=True)

    def reload_if_needed(self, force=False):
        now_m = time.monotonic()
        if not force and (now_m - self.last_check < 2.0):
            return
        self.last_check = now_m
        if not os.path.exists(self.config_path):
            return
        try:
            mtime = os.path.getmtime(self.config_path)
            if force or mtime > self.last_mtime:
                self.last_mtime = mtime
                self._load_config(force=force)
        except OSError:
            pass

    def _load_config(self, force=False):
        try:
            with open(self.config_path, "r") as f:
                data = json.load(f)
            wall_cfg = data.get("wall_overlay", {})
            self.enabled = wall_cfg.get("enabled", True)
            self.lines = wall_cfg.get("lines", ["PARKING LOT", "CENTER"])
            self.x = wall_cfg.get("x", 210)
            self.y = wall_cfg.get("y", 170)
            self.font_size = wall_cfg.get("font_size", 32)
            self.letter_spacing = wall_cfg.get("letter_spacing", 6)
            self.max_opacity = float(wall_cfg.get("max_opacity", 0.55))
            self.fade_speed = float(wall_cfg.get("fade_speed", 0.04))
            self.style = wall_cfg.get("style", "stacked")
            raw_color = wall_cfg.get("color", [220, 222, 225])
            self.color = tuple(raw_color)
            self._precompute_overlay()
        except Exception:
            pass

    def _precompute_overlay(self):
        if not HAS_PIL:
            return
        font_paths = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/Library/Fonts/Arial Bold.ttf",
        ]
        font = None
        for fp in font_paths:
            if os.path.exists(fp):
                try:
                    font = ImageFont.truetype(fp, self.font_size)
                    break
                except Exception:
                    pass
        if font is None:
            font = ImageFont.load_default()

        overlay = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        lines_to_render = [" ".join(self.lines)] if self.style == "single_line" else self.lines

        curr_y = self.y
        total_w = 0
        line_bboxes = []
        for line in lines_to_render:
            chars = list(line)
            line_w = 0
            char_widths = []
            for ch in chars:
                bbox = font.getbbox(ch)
                cw = bbox[2] - bbox[0] + self.letter_spacing
                char_widths.append(cw)
                line_w += cw
            line_w -= self.letter_spacing
            line_bboxes.append((line, line_w, char_widths))
            total_w = max(total_w, line_w)

        for line, line_w, char_widths in line_bboxes:
            curr_x = self.x + (total_w - line_w) // 2
            for ch, cw in zip(list(line), char_widths):
                draw.text((curr_x, curr_y), ch, font=font, fill=(self.color[0], self.color[1], self.color[2], 255))
                curr_x += cw
            curr_y += self.font_size + 14

        if self.style == "stencil_lines":
            draw.line([(self.x - 15, self.y - 12), (self.x + total_w + 15, self.y - 12)], fill=(self.color[0], self.color[1], self.color[2], 200), width=2)
            draw.line([(self.x - 15, curr_y - 2), (self.x + total_w + 15, curr_y - 2)], fill=(self.color[0], self.color[1], self.color[2], 200), width=2)

        overlay_np = np.array(overlay)
        alpha_raw = overlay_np[:, :, 3].astype(float) / 255.0
        alpha_blur = cv2.GaussianBlur(alpha_raw, (3, 3), 0.6)

        y_indices, x_indices = np.where(alpha_blur > 0.005)
        if len(y_indices) > 0:
            self.roi_y1, self.roi_y2 = max(0, int(y_indices.min()) - 2), min(self.h, int(y_indices.max()) + 3)
            self.roi_x1, self.roi_x2 = max(0, int(x_indices.min()) - 2), min(self.w, int(x_indices.max()) + 3)
            self.alpha_mask_roi = alpha_blur[self.roi_y1:self.roi_y2, self.roi_x1:self.roi_x2, np.newaxis]
            self.color_bgr = np.array([self.color[2], self.color[1], self.color[0]], dtype=float)
        else:
            self.alpha_mask_roi = None

    def draw(self, frame_bgr, is_performer_framed=False):
        if not self.enabled or self.alpha_mask_roi is None:
            return
        self.reload_if_needed()

        target_opacity = 0.0 if is_performer_framed else self.max_opacity
        if self.current_opacity < target_opacity:
            self.current_opacity = min(target_opacity, self.current_opacity + self.fade_speed)
        elif self.current_opacity > target_opacity:
            self.current_opacity = max(target_opacity, self.current_opacity - self.fade_speed)

        if self.current_opacity > 0.005:
            eff_alpha = self.alpha_mask_roi * self.current_opacity
            roi = frame_bgr[self.roi_y1:self.roi_y2, self.roi_x1:self.roi_x2]
            frame_bgr[self.roi_y1:self.roi_y2, self.roi_x1:self.roi_x2] = (
                (1.0 - eff_alpha) * roi + eff_alpha * self.color_bgr
            ).astype(np.uint8)


class CameraFeedWallOverlay:
    """Live secondary camera feed (Parking Lot Center) projected onto dark stage wall or privacy PIP."""

    def __init__(self, cam_url, config_path=str(TICKER_FILE), base_w=1280, base_h=720):
        self.cam_url_getter = cam_url if callable(cam_url) else (lambda: cam_url)
        self.config_path = config_path
        self.base_w = base_w
        self.base_h = base_h

        self.enabled = True
        self.x = 120
        self.y = 135
        self.width = 340
        self.height = 191
        self.max_opacity = 0.65
        self.fade_speed = 0.04
        self.style = "feathered"
        self.show_label = True
        self.label = "PARKING LOT CENTER"
        self.crop_osd = True
        self.src_crop_norm = (0.105, 0.144, 0.894, 0.933)
        self.temporal_smooth = True

        self.current_opacity = 0.65
        self.latest_frame = None
        self._ema_frame = None
        self._lock = threading.Lock()
        self._running = True
        self.active = True       # M2: exterior_camera authority; inactive = feed not opened
        self.open_count = 0
        self.last_check = 0
        self.last_mtime = 0

        self._feather_mask = None
        self._build_feather_mask()
        self._reload_config(force=True)

        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def _build_feather_mask(self):
        edge_feather = 14
        mask = np.ones((self.height, self.width), dtype=float)
        for i in range(min(edge_feather, self.height // 2, self.width // 2)):
            f = float(i) / edge_feather
            mask[i, :] *= f
            mask[self.height - 1 - i, :] *= f
            mask[:, i] *= f
            mask[:, self.width - 1 - i] *= f
        self._feather_mask = mask[:, :, np.newaxis]

    def _preprocess_cam_frame(self, raw_frame):
        fh, fw = raw_frame.shape[:2]
        if self.crop_osd and fw >= 160 and fh >= 90:
            nx1, ny1, nx2, ny2 = self.src_crop_norm
            cx1 = max(0, min(fw - 16, int(round(fw * nx1))))
            cy1 = max(0, min(fh - 9, int(round(fh * ny1))))
            cx2 = max(cx1 + 16, min(fw, int(round(fw * nx2))))
            cy2 = max(cy1 + 9, min(fh, int(round(fh * ny2))))
            raw_frame = raw_frame[cy1:cy2, cx1:cx2]

        resized = cv2.resize(raw_frame, (self.width, self.height), interpolation=cv2.INTER_AREA)
        if not self.temporal_smooth:
            self._ema_frame = None
            return resized

        resized_f = resized.astype(np.float32)
        if self._ema_frame is None or self._ema_frame.shape != resized_f.shape:
            self._ema_frame = resized_f
        else:
            diff = np.max(np.abs(resized_f - self._ema_frame), axis=2, keepdims=True)
            alpha = np.where(diff > 22.0, 1.0, np.where(diff > 12.0, 0.65, 0.28)).astype(np.float32)
            self._ema_frame = self._ema_frame + alpha * (resized_f - self._ema_frame)
        return np.clip(self._ema_frame, 0.0, 255.0).astype(np.uint8)

    def set_active(self, active):
        self.active = bool(active)
        if not self.active:
            with self._lock:
                self.latest_frame = None
                self._ema_frame = None

    def _worker(self):
        time.sleep(2.0)
        fail_count = 0
        while self._running:
            try:
                if not self.active:
                    time.sleep(0.2)
                    continue
                url = self.cam_url_getter()
                if not url:
                    time.sleep(2.0)
                    continue
                cap = PrimaryCameraReader._open_capture(url)
                self.open_count += 1
                if not cap.isOpened():
                    time.sleep(2.0)
                    continue
                while self._running and self.active:
                    ret, frame = cap.read()
                    if not ret or frame is None:
                        fail_count += 1
                        if fail_count > 20:
                            break
                        time.sleep(0.05)
                        continue
                    fail_count = 0
                    if not self.active:
                        break
                    processed = self._preprocess_cam_frame(frame)
                    with self._lock:
                        self.latest_frame = processed
                cap.release()
            except Exception:
                time.sleep(2.0)

    def reload_if_needed(self, force=False):
        now_m = time.monotonic()
        if not force and (now_m - self.last_check < 2.0):
            return
        self.last_check = now_m
        if not os.path.exists(self.config_path):
            return
        try:
            mtime = os.path.getmtime(self.config_path)
            if force or mtime > self.last_mtime:
                self.last_mtime = mtime
                self._reload_config(force=force)
        except OSError:
            pass

    def _reload_config(self, force=False):
        try:
            with open(self.config_path, "r") as f:
                data = json.load(f)
            cfg = data.get("parking_lot_camera", {})
            self.enabled = cfg.get("enabled", True)
            self.x = cfg.get("x", 120)
            self.y = cfg.get("y", 135)
            new_w = cfg.get("width", 340)
            new_h = cfg.get("height", 191)
            if new_w != self.width or new_h != self.height:
                self.width = new_w
                self.height = new_h
                self._ema_frame = None
                self._build_feather_mask()
            self.max_opacity = float(cfg.get("max_opacity", 0.65))
            self.fade_speed = float(cfg.get("fade_speed", 0.04))
            self.style = cfg.get("style", "feathered")
            self.show_label = cfg.get("show_label", True)
            self.label = cfg.get("label", "PARKING LOT CENTER")
            self.crop_osd = bool(cfg.get("crop_osd", True))
            if "src_crop_norm" in cfg and len(cfg["src_crop_norm"]) == 4:
                self.src_crop_norm = tuple(float(v) for v in cfg["src_crop_norm"])
            self.temporal_smooth = bool(cfg.get("temporal_smooth", True))
        except Exception:
            pass

    def draw(self, frame_bgr, is_performer_framed=False, pos_override=None, opacity_override=None):
        if not self.enabled or not self.active:
            return
        self.reload_if_needed()

        if opacity_override is not None:
            eff_opacity = float(opacity_override)
        else:
            target_opacity = 0.0 if is_performer_framed else self.max_opacity
            if self.current_opacity < target_opacity:
                self.current_opacity = min(target_opacity, self.current_opacity + self.fade_speed)
            elif self.current_opacity > target_opacity:
                self.current_opacity = max(target_opacity, self.current_opacity - self.fade_speed)
            eff_opacity = self.current_opacity

        if eff_opacity <= 0.005:
            return

        with self._lock:
            cam_frame = self.latest_frame.copy() if self.latest_frame is not None else None
        if cam_frame is None:
            return

        x1, y1 = pos_override if pos_override is not None else (self.x, self.y)
        x2, y2 = x1 + self.width, y1 + self.height
        if x1 < 0 or y1 < 0 or x2 > frame_bgr.shape[1] or y2 > frame_bgr.shape[0]:
            return

        if cam_frame.shape[1] != self.width or cam_frame.shape[0] != self.height:
            cam_resized = cv2.resize(cam_frame, (self.width, self.height), interpolation=cv2.INTER_AREA)
        else:
            cam_resized = cam_frame

        if self.style == "feathered":
            eff_alpha = self._feather_mask * eff_opacity
            wall_slice = frame_bgr[y1:y2, x1:x2]
            frame_bgr[y1:y2, x1:x2] = ((1.0 - eff_alpha) * wall_slice + eff_alpha * cam_resized).astype(np.uint8)

            if self.show_label and y1 >= 26:
                font = cv2.FONT_HERSHEY_DUPLEX
                (tw, th), _ = cv2.getTextSize(self.label, font, 0.45, 1)
                label_x = max(0, x1 + (self.width - tw) // 2)
                label_y = y1 - 8
                ly1 = max(0, label_y - th - 6)
                ly2 = min(frame_bgr.shape[0], label_y + 6)
                lx1 = max(0, label_x - 4)
                lx2 = min(frame_bgr.shape[1], label_x + tw + 6)
                if ly2 > ly1 and lx2 > lx1:
                    label_alpha = min(1.0, eff_opacity * 1.3)
                    label_roi = frame_bgr[ly1:ly2, lx1:lx2].copy()
                    cv2.putText(label_roi, self.label, (label_x - lx1, label_y - ly1), font, 0.45, (200, 205, 210), 1)
                    cv2.addWeighted(label_roi, label_alpha, frame_bgr[ly1:ly2, lx1:lx2], 1.0 - label_alpha, 0, frame_bgr[ly1:ly2, lx1:lx2])

        elif self.style == "framed":
            wall_slice = frame_bgr[y1:y2, x1:x2]
            frame_bgr[y1:y2, x1:x2] = cv2.addWeighted(cam_resized, eff_opacity, wall_slice, 1.0 - eff_opacity, 0)
            cv2.rectangle(frame_bgr, (x1 - 1, y1 - 1), (x2 + 1, y2 + 1), (70, 70, 80), 1)
            if self.show_label:
                font = cv2.FONT_HERSHEY_DUPLEX
                cv2.rectangle(frame_bgr, (x1, y1 - 22), (x1 + 230, y1), (25, 25, 30), -1)
                cv2.putText(frame_bgr, f"CAM 2 : {self.label}", (x1 + 6, y1 - 6), font, 0.42, (0, 230, 255), 1)


class DirectorStream:
    """Stage Director AI framing stream with marathon resilience, auto-ducking show mixer & SSD clipper."""

    SET_GRACE_SECONDS = 25.0
    MIN_SET_SECONDS = 15.0

    def __init__(self, source, target, secrets, cfg, cam2_url=None, ip=None, token=None):
        self.ip = ip
        self.cfg = cfg
        self.secrets = secrets
        self.target = target
        self.started = time.monotonic()
        self.last_progress = self.started
        # P1: for the watchdog's journal line, which side stopped (see stall_detail).
        self.write_blocked_since = None
        self.last_write_done = self.started
        self.stage_preset_id = int(cfg.get("stage_resting_preset_id", 16))
        self.privacy_preset_id = int(cfg.get("privacy_preset_id", 17))
        self.show_start_hour = int(cfg.get("show_start_hour", 21))
        self.show_end_hour = int(cfg.get("show_end_hour", 2))
        # M2: exactly one operating mode with separate authorities; every change is audited.
        self.audit = box2_authority.AuditLog(Path(cfg.get("audit_log", str(AUDIT_FILE))))
        # Issue #11 Oration: the live program (program.json) as the broadcast shows it; it changes how the show
        # looks and sounds on the public stage, never whether the room is on air, recorded or transcribed.
        self._program_audio = None
        self._program_framing = "dynamic"
        self._stage_preset_recalled = None
        self._last_role_recall_mono = -1e9
        self.program_runtime = box2_profiles.ProgramRuntime(HOME, CONFIG, on_end=self._program_ended_by_service)
        start_state = read_state()
        self._decision, self.authorities, self.schedule, self.auth_policy = current_decision(
            state_data=start_state, cfg=cfg)
        self.current_mode = self._decision.mode
        self.current_view_mode = self._decision.view
        self._ptz_target = self._ptz_target_for(self._decision)
        # Overlays label the show time from the schedule (show_schedule wins over the legacy hour keys).
        self.show_start_hour = self.schedule.start.hour
        self.show_end_hour = self.schedule.end.hour
        self._current_policy = view_policy(state_data=start_state)
        self._weakening = box2_authority.privacy_weakening_settings(cfg)
        self._nvr_ack_epoch = start_state.get('nvr_ack_epoch')
        # Issue #14: requested vs actual on-air, with a bounded deadline (see _watch_show_start).
        self._show_watch = {'requested_mono': None, 'requested_epoch': None, 'verified': False, 'late': False}
        self._last_room_frame_mono = None
        _ss = cfg.get('show_start') if isinstance(cfg.get('show_start'), dict) else {}
        try:
            self._show_deadline_s = min(120.0, max(5.0, float(_ss.get('deadline_s', box2_showstart.START_DEADLINE_S))))
        except (TypeError, ValueError):
            self._show_deadline_s = box2_showstart.START_DEADLINE_S
        self._director_key = None
        self._last_arm_attempt_mono = -1e9
        # Subject selections made before this start are stale: only newer ones are honoured.
        self._subject_select_seq = int((start_state.get('subject_select') or {}).get('seq', 0) or 0)
        self._pending_select = None
        self._private_canvas = None
        self.audit.record(
            "service_start", **self._decision.as_dict(), authorities=self.authorities.as_dict(),
            schedule=self.schedule.describe(), privacy_weakening_settings=self._weakening,
            ignored_ticker_privacy_keys=box2_authority.ignored_ticker_privacy_keys(_read_json(TICKER_FILE)))
        log(f"Authority: mode={self.current_mode.value} ({self._decision.reason}); "
            f"room video={'on' if self.authorities.room_video else 'OFF'}, "
            f"room audio={'on' if self.authorities.room_audio else 'OFF'}; schedule {self.schedule.describe()}")
        for item in self._weakening:
            log(f"Authority: privacy-weakening setting {item['key']}={item['value']}: {item['effect']}")
        self._is_performer_framed = False
        self._last_view_check = 0.0
        self._ptz_slew_until = 0.0
        self._held_canvas = None

        # Onstage set tracking for instant post-set clipping
        self.clip_base = Path(cfg.get("clip_dir", str(DEFAULT_CLIP_BASE)))
        self.ring_dir = self.clip_base / "ring"
        self.sets_file = self.clip_base / "sets.jsonl"
        self.enable_clip_buffer = bool(cfg.get("enable_clip_buffer", True))
        self.clip_seg_seconds = int(cfg.get("clip_segment_seconds", 15))
        self.clip_seg_wrap = int(cfg.get("clip_segment_wrap", 2880))  # 2880 * 15s = 12 hours rolling SSD history
        if self.enable_clip_buffer:
            try:
                self.ring_dir.mkdir(parents=True, exist_ok=True)
                (self.clip_base / "saved").mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                log(f"Clip ring buffer disabled (storage path error): {exc}")
                self.enable_clip_buffer = False

        self._active_set_start_epoch = None
        self._active_set_last_seen_epoch = None

        self.stats = {
            'frame': 0,
            'fps': 0.0,
            'bitrate': '',
            'out_time': '00:00:00',
            'mode': 'director',
            'view': self.current_view_mode,
            'operating_mode': self.current_mode.value,
            'view_policy': f"{self._current_policy} ({self.schedule.describe()})",
            'clip_buffer': str(self.ring_dir) if self.enable_clip_buffer else 'disabled',
            'active_set_start_epoch': None,
        }
        self.errors = []
        self._stop_event = threading.Event()

        self.token = token
        self.token_lock = threading.Lock()
        self.last_token_renew = time.monotonic()

        # P1/P3: Verify stage channel OSD provenance & auto-probe native 4K RTSP stream if unlocked on NVR
        self._high_res_rtsp_url = None
        self._high_res_ingest = False
        if self.ip and self.token:
            osd_live = nvr_get_channel_osd(self.ip, self.token, channel=int(cfg.get("nvr_channel", 0)))
            if osd_live:
                cfg = dict(cfg)
                cfg["verified_stage_osd"] = osd_live
            if self.authorities.room_video:
                probed_url, is_hi = probe_stage_video_source(self.ip, self.token, cfg)
                if is_hi:
                    self._high_res_rtsp_url = probed_url
                    self._high_res_ingest = True
            else:
                # Probing opens the room camera stream: not while room video is not authorized.
                log("Authority: room video not authorized at start; 4K source probe skipped (sub stream geometry)")

        default_out_w = 1920 if self._high_res_ingest else 1280
        default_out_h = 1080 if self._high_res_ingest else 720
        self.out_w = int(cfg.get("output_width", default_out_w))
        self.out_h = int(cfg.get("output_height", default_out_h))
        self.fps = cfg.get("output_fps", 15.0 if self._high_res_ingest else 10.0)
        out_scale = self.out_h / 720.0
        self.top_matte_h = cfg.get("top_matte_h", int(round(110 * out_scale)))
        refresh_hours = effective_refresh_hours(cfg)
        self.ticker = TickerOverlay(config_path=str(TICKER_FILE), top_h=self.top_matte_h, refresh_hours=refresh_hours)
        # Standby wall-sign validation (Issue #11 V1). Calibration lives in <BOX2_HOME>/standby; nothing here moves
        # the camera. Until the owner calibrates, standby.uncalibrated decides: the deployed fixed crop, or the card.
        self.standby_store = box2_standby.CalibrationStore(PATHS.home / "standby")
        # A calibration counts only for the preset it was saved on (Issue #11: 17 legacy, 18 candidate).
        self.standby = box2_standby.StandbyValidator(self.standby_store, cfg, preset_id=self.privacy_preset_id)
        self.standby_cfg = box2_standby.settings(cfg)
        self.standby_focus = box2_standby.FocusCorrector(
            cfg, self._standby_focus_actuator if self.standby_cfg["focus_correction"] != "off" else None)
        self._standby_verdict = None
        self._standby_slew_until = 0.0
        self._standby_last_reload = 0.0
        self._standby_pending = None
        self._standby_req_seq = int(((read_state().get('standby_request') or {}).get('seq', 0)) or 0)
        # Issue #11 V4: one presentation plan per mode and stage state drives the ticker, badge, countdown and
        # lower third (box2_presentation); the overlays only draw it.
        self.presentation_settings = cfg.get('presentation') if isinstance(cfg.get('presentation'), dict) else {}
        self.presenter_messages = box2_presentation.MessageStore(
            PATHS.home / 'messages.json',
            link_domains=self.presentation_settings.get('link_domains') or box2_presentation.DEFAULT_LINK_DOMAINS)
        self.lower_third = box2_presentation.LowerThird()
        self._plan = None
        self._plan_mono = -1e9
        self._plan_error_logged = False
        self._lower_rect_key = None
        self._lower_rect = None
        # Issue #11 V5: the stage manager (line-up, set timer, performer cues). Cues start on the fake actuator;
        # a physical one only by the owner's configuration after the validation procedure.
        self.stage_settings = box2_stage.settings(cfg)
        actuator = box2_stage.make_actuator(self.stage_settings, camera_call=self._camera_set,
                                            channel=int(cfg.get('nvr_channel', 0)), workdir=PATHS.home / 'stage')
        self.stage_worker = box2_stage.CueWorker(actuator, brightness=self.stage_settings['brightness'],
                                                 volume=self.stage_settings['chime_volume'])
        self.stage_worker.clear()  # whatever a previous run left on goes off first
        self.stage_worker.start()
        self.stage_manager = box2_stage.StageManager(
            self.stage_settings, self.stage_worker, path=PATHS.home / 'stage' / 'stage.json',
            audit=lambda event, **kw: self.audit.record(event, **kw))
        self._stage_seq = int(read_state().get('stage_seq', 0) or 0)
        # Issue #11 V6: tonight's booked line-up from the website link (lineup.json); synced when it changes
        self.lineup = box2_promo.cache_for(PATHS)
        self._lineup_digest = None
        self._stage_presence = None
        self._stage_error_logged = False
        if getattr(actuator, 'physical', False):
            log(f"Stage cues: physical actuator {actuator.name} (owner configured)")
        self.countdown_overlay = ShowtimeCountdownOverlay(
            config_path=str(TICKER_FILE),
            base_w=self.out_w,
            base_h=self.out_h,
            start_hour=self.show_start_hour,
            end_hour=self.show_end_hour,
        )
        self.countdown_overlay.schedule = self.schedule
        # Issue #11 adaptive layouts (config.json "layouts", off by default): house programming only. When on,
        # the ChessHeat feed replaces the legacy self-play card, whose engine worker is then not started.
        self.layouts = box2_layouts.LayoutRuntime(HOME, cfg, self.out_w, self.out_h, self.top_matte_h)
        self._between_composer = box2_layouts.Composer(self.out_w, self.out_h, self.top_matte_h, "cut", 0.0)
        self._between_content = None
        self._layout_error_logged = False
        if self.layouts.enabled:
            log("Layouts: house-programming rotation on (config.json layouts); live sets stay stage-first")
        self.chessheat_overlay = box2_chessheat.ChessHeatLiveOverlay(
            start_worker=bool(cfg.get("chessheat_enabled", True)) and not self.layouts.enabled,
            config_path=str(TICKER_FILE),
            card_w=self.countdown_overlay.card_w,
            card_h=int(round(362 * out_scale)),
            x=self.countdown_overlay.x,
            y=int(round(148 * out_scale)),
        )
        self.wall_overlay = WallOverlay(config_path=str(TICKER_FILE), base_w=self.out_w, base_h=self.out_h)
        self.caption_engine = box2_captions.LiveCaptionEngine(
            enabled=bool(cfg.get("live_captions_enabled", True)),
            model_name=str(cfg.get("asr_model", "base.en")),
            captions_log=self.clip_base / "captions.jsonl",
        )
        self.caption_overlay = box2_captions.LiveCaptionOverlay(
            engine=self.caption_engine,
            config_path=str(TICKER_FILE),
            state_path=str(STATE),
            base_w=self.out_w,
            base_h=self.out_h,
        )

        cam2_getter = self.get_cam2_url if (self.ip and self.token) else cam2_url
        self.cam2_overlay = CameraFeedWallOverlay(cam2_getter, config_path=str(TICKER_FILE), base_w=self.out_w, base_h=self.out_h) if (cam2_url or self.ip) else None
        if self.cam2_overlay is not None:
            self.cam2_overlay.set_active(self.authorities.exterior_camera)

        initial_url = self.get_cam0_url() if (self.ip and self.token) else source
        self.cam_reader = PrimaryCameraReader(
            initial_url=initial_url,
            url_getter=(self.get_cam0_url if self.ip else (lambda: source)),
            on_reconnect=(self._renew_nvr_token if self.ip else None),
            pace_fps=cfg.get("source_pace_fps"),
            start_paused=not self.authorities.room_video,
        )
        if self.cam_reader.paused:
            # Room video not authorized: geometry from configuration; the camera is never opened.
            src_w = int(cfg.get("stage_source_width", 640))
            src_h = int(cfg.get("stage_source_height", 360))
        else:
            test_frame, _ = self.cam_reader.get_frame()
            src_h, src_w = test_frame.shape[:2]

        scale_x = src_w / 640.0
        scale_y = src_h / 360.0
        floor_cutoff_y = int(cfg.get("floor_cutoff_y_640", 315) * scale_y)
        stage_left_x = int(cfg.get("stage_left_x_640", 12) * scale_x)
        stage_right_x = int(cfg.get("stage_right_x_640", 515) * scale_x)
        stage_top_y = int(cfg.get("stage_top_y_640", 20) * scale_y)
        stage_vertices = [
            (stage_left_x, stage_top_y),
            (stage_right_x, stage_top_y),
            (stage_right_x, floor_cutoff_y),
            (stage_left_x, floor_cutoff_y),
        ]
        self.stage_polygon = StagePolygon(vertices=stage_vertices)
        self.exclusion_boxes = [
            BoundingBox(
                x=float(530 * scale_x),
                y=float(105 * scale_y),
                width=float(110 * scale_x),
                height=float(145 * scale_y),
            )
        ]
        self.floor_cutoff_y = floor_cutoff_y
        self.src_w = src_w
        self.src_h = src_h

        cascade_path = "/usr/share/opencv4/haarcascades/haarcascade_frontalface_default.xml"
        if not os.path.exists(cascade_path):
            cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        self.face_cascade = cv2.CascadeClassifier(cascade_path)

        prof_path = "/usr/share/opencv4/haarcascades/haarcascade_profileface.xml"
        if not os.path.exists(prof_path):
            prof_path = cv2.data.haarcascades + "haarcascade_profileface.xml"
        self.profile_cascade = cv2.CascadeClassifier(prof_path) if os.path.exists(prof_path) else None

        self._empty_stage_gray = None
        self._torso_hold_started_mono = None
        self.max_torso_hold_seconds = float(cfg.get("max_torso_hold_seconds", 90.0))
        self.torso_diff_threshold = float(cfg.get("torso_diff_threshold", 18.0))

        framing_config = FramingConfig(
            canvas_width=src_w,
            canvas_height=src_h,
            target_face_fraction=cfg.get("target_face_fraction", 0.25),
            headroom_fraction=cfg.get("headroom_fraction", 0.55),
            max_zoom=cfg.get("max_zoom", 2.25),
            periodic_room_view_enabled=cfg.get("periodic_room_view_enabled", False),
            room_view_interval_s=cfg.get("room_view_interval_s", 90.0),
            room_view_duration_s=cfg.get("room_view_duration_s", 5.0),
            pacing_pullback_speed_threshold_px_s=cfg.get("pacing_pullback_speed_threshold_px_s", 0.0),
            pacing_pullback_factor=cfg.get("pacing_pullback_factor", 0.0),
            face_size_smoothing_tau=float(cfg.get("face_size_smoothing_tau", 5.0)),
            deadzone_x_px=cfg.get("deadzone_x_px", 18.0),
            deadzone_y_px=cfg.get("deadzone_y_px", 15.0),
            deadzone_zoom_px=cfg.get("deadzone_zoom_px", 58.0),
            smoothing_tau=cfg.get("smoothing_tau", 0.85),
            max_pan_speed_px_s=cfg.get("max_pan_speed_px_s", 140.0 * scale_x),
            max_tilt_speed_px_s=cfg.get("max_tilt_speed_px_s", 95.0 * scale_y),
            max_zoom_speed_px_s=cfg.get("max_zoom_speed_px_s", 55.0 * scale_x),
        )
        tracker = PerformerTracker(
            stage_polygon=self.stage_polygon,
            loss_hold_seconds=cfg.get("loss_hold_seconds", 14.0),
            base_match_radius_px=cfg.get("base_match_radius_px", 95.0 * scale_x),
            max_performer_speed_px_s=cfg.get("max_performer_speed_px_s", 260.0 * scale_x),
            allow_proximity_reacquisition=True,
            require_confirmation_after_loss=False,
            max_performer_y=float(floor_cutoff_y),
            exclusion_boxes=self.exclusion_boxes,
            acquisition_confirm_frames=int(cfg.get("acquisition_confirm_frames", 4)),
            acquisition_window_seconds=float(cfg.get("acquisition_window_seconds", 1.2)),
            reacquire_confirm_frames=int(cfg.get("reacquire_confirm_frames", 1)),
        )
        self.adapter = StageFramingAdapter(
            config=framing_config,
            tracker=tracker,
            allow_proximity_reacquisition=True,
        )

        self._last_logged_state = None
        now_utc = datetime.now(timezone.utc)
        self._sync_director_authorization(now_utc, time.monotonic())

        # Start real-time local audio mixer (stage mic + auto-ducked show music -> local OS pipe)
        self.audio_mixer = BroadcastAudioMixer(
            cfg=cfg,
            ip=self.ip,
            cam0_url_getter=(self.get_cam0_flv_url if self.ip else (lambda: source)),
            view_getter=(lambda: self.current_view_mode),
            policy_getter=(lambda: self._current_policy),
            onstage_getter=(lambda: self._is_performer_framed),
            caption_engine=self.caption_engine,
            secrets=secrets,
            authority_getter=(lambda: self.authorities),
            program_audio_getter=(lambda: self._program_audio),
        )

        # P2/#C/#I: Autonomous Shot Director, Optical Slew Concealer & Signal Integrity Monitor
        shot_cfg = ShotVocabularyConfig(
            enable_live_optical_shot_moves=bool(cfg.get("enable_live_optical_shot_moves", True)),
            optical_zoom_wide_pos=int(cfg.get("optical_zoom_wide_pos", 5)),
            optical_zoom_medium_pos=int(cfg.get("optical_zoom_medium_pos", 10)),
            optical_zoom_closeup_pos=int(cfg.get("optical_zoom_closeup_pos", 14)),
        )
        self.shot_director = ShotDirector(config=shot_cfg, canvas_width=src_w)
        self._base_shot_cfg = shot_cfg
        self.slew_concealer = OpticalSlewConcealer()
        self.integrity_monitor = SignalIntegrityMonitor(
            policy=self.audio_mixer.audio_policy,
            integrity_log_path=self.clip_base / "integrity.jsonl",
        )
        self._active_optical_zoom_pos = shot_cfg.optical_zoom_wide_pos
        self._last_utterance_seen = 0
        self._last_visual_report = None
        self._last_visual_eval_mono = 0.0
        self._last_integrity_eval_mono = 0.0
        self._last_rendered_stage_frame = None

        default_br = "6000k" if self.out_w >= 1920 else "2500k"
        bitrate = cfg.get("bitrate_1080p", default_br) if self.out_w >= 1920 else cfg.get("bitrate", default_br)
        bufsize = "12000k" if self.out_w >= 1920 else "5000k"
        if self.enable_clip_buffer:
            tee_spec = (
                f"[f=flv:flvflags=no_duration_filesize]{target}|"
                f"[f=segment:onfail=ignore:segment_time={self.clip_seg_seconds}:"
                f"segment_wrap={self.clip_seg_wrap}:reset_timestamps=1:bsfs/v=dump_extra]"
                f"{self.ring_dir}/seg_%04d.ts"
            )
            output_args = ["-flags", "+global_header", "-f", "tee", tee_spec]
        else:
            output_args = ["-f", "flv", "-flvflags", "no_duration_filesize", target]

        self.proc = subprocess.Popen(
            [FFMPEG, '-hide_banner', '-loglevel', 'error', '-nostats', '-progress', 'pipe:1',
             '-thread_queue_size', '256', '-probesize', '32768', '-analyzeduration', '0',
             '-f', 'rawvideo', '-vcodec', 'rawvideo',
             '-s', f'{self.out_w}x{self.out_h}',
             '-pix_fmt', 'bgr24',
             '-r', str(int(self.fps)),
             '-i', 'pipe:0',
             '-thread_queue_size', '512', '-probesize', '32768', '-analyzeduration', '0',
             '-f', 's16le', '-ar', '48000', '-ac', '2',
             '-i', f'pipe:{self.audio_mixer.read_fd}',
             '-map', '0:v:0',
             '-map', '1:a:0',
             '-r', '30',
             '-c:v', 'libx264',
             '-preset', 'veryfast',
             '-tune', 'zerolatency',
             '-threads', '4',
             '-g', '60', '-keyint_min', '60', '-sc_threshold', '0',
             '-b:v', bitrate,
             '-maxrate', bitrate,
             '-bufsize', bufsize,
             '-pix_fmt', 'yuv420p',
             '-c:a', 'aac',
             '-b:a', '128k',
             '-ar', '48000',
             '-ac', '2',
             *output_args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            pass_fds=(self.audio_mixer.read_fd,), start_new_session=True)

        # Parent closes its duplicate of read_fd now that FFmpeg child owns it (exactly once)
        self.audio_mixer.close_fd("read_fd")

        self.last_progress = time.monotonic()
        if self.ip and self.token:
            init_preset = self.stage_preset_id if self._ptz_target == 'stage' else self.privacy_preset_id
            def _init_cam_hw():
                nvr_goto_preset(self.ip, self.get_token(), init_preset)
                if self._ptz_target == 'stage':
                    nvr_configure_stage_optics(self.ip, self.get_token(), channel=int(self.cfg.get('nvr_channel', 0)))
            threading.Thread(target=_init_cam_hw, daemon=True).start()
        threading.Thread(target=self.run_worker, daemon=True).start()
        threading.Thread(target=self.read_progress, daemon=True).start()
        threading.Thread(target=self.read_errors, daemon=True).start()
        if self.ip and self.token:
            threading.Thread(target=self._keepalive_worker, daemon=True).start()

    def _render_privacy_canvas(self, src_frame):
        """Render the 5x optically zoomed Box 2 wall sign (Preset 17) into full output canvas."""
        vis_h = max(16, self.out_h - self.top_matte_h)
        sx = self.src_w / 640.0
        sy = self.src_h / 360.0
        p_cfg = self.ticker.data.get("privacy_placeholder", {})
        style = p_cfg.get("style", "fullbleed")

        out = np.full((self.out_h, self.out_w, 3), (10, 10, 12), dtype=np.uint8)
        if style == "spotlight":
            x1, y1, x2, y2 = int(72 * sx), int(38 * sy), int(282 * sx), int(246 * sy)
            sub = src_frame[max(0, y1):min(self.src_h, y2), max(0, x1):min(self.src_w, x2)].copy()
            spot_w = min(self.out_w, int(round(vis_h * (210.0 / 208.0))))
            vis = cv2.resize(sub, (spot_w, vis_h), interpolation=cv2.INTER_LANCZOS4)
            mask = np.ones((vis_h, spot_w), dtype=np.float32)
            fx, fy = min(75, spot_w // 4), min(45, vis_h // 4)
            for i in range(fx):
                f = 0.5 - 0.5 * np.cos(np.pi * i / max(1, fx))
                mask[:, i] *= f
                mask[:, spot_w - 1 - i] *= f
            for j in range(fy):
                f = 0.5 - 0.5 * np.cos(np.pi * j / max(1, fy))
                mask[j, :] *= f
                mask[vis_h - 1 - j, :] *= f
            xo = (self.out_w - spot_w) // 2
            roi_bg = out[self.top_matte_h:self.out_h, xo:xo + spot_w].astype(np.float32)
            out[self.top_matte_h:self.out_h, xo:xo + spot_w] = (
                roi_bg * (1.0 - mask[:, :, None]) + vis.astype(np.float32) * mask[:, :, None]
            ).astype(np.uint8)
        else:
            cx1 = int(p_cfg.get("crop_x1", 0))
            cy1 = int(p_cfg.get("crop_y1", 54))
            cx2 = int(p_cfg.get("crop_x2", 356))
            cy2 = int(p_cfg.get("crop_y2", 224))
            x1, y1, x2, y2 = int(cx1 * sx), int(cy1 * sy), int(cx2 * sx), int(cy2 * sy)
            sub = src_frame[max(0, y1):min(self.src_h, y2), max(0, x1):min(self.src_w, x2)].copy()
            sw = sub.shape[1]
            r_start, r_zero = int(285 * sx), int(320 * sx)
            l_end = int(50 * sx)
            x_idx = np.arange(sw, dtype=np.float32)
            w_mask = np.ones(sw, dtype=np.float32)
            if l_end > 0:
                w_mask = np.minimum(w_mask, np.clip(x_idx / float(l_end), 0.15, 1.0))
            if r_zero > r_start:
                w_mask = np.minimum(w_mask, np.clip(1.0 - (x_idx - r_start) / float(r_zero - r_start), 0.0, 1.0))
            bg_px = np.array([10.0, 10.0, 12.0], dtype=np.float32)
            sub = (sub.astype(np.float32) * w_mask[None, :, None] + bg_px * (1.0 - w_mask[None, :, None])).astype(np.uint8)
            out[self.top_matte_h:self.out_h, :] = cv2.resize(sub, (self.out_w, vis_h), interpolation=cv2.INTER_LANCZOS4)
        return out

    def _render_stage_box2_fallback(self, wide_frame):
        """Instant crop onto Box 2 from wide Stage view used during the 2.6s PTZ motor slew to Preset 17."""
        vis_h = max(16, self.out_h - self.top_matte_h)
        sx = self.src_w / 640.0
        sy = self.src_h / 360.0
        x1, y1, x2, y2 = int(435 * sx), int(52 * sy), int(548 * sx), int(148 * sy)
        sub = wide_frame[max(0, y1):min(self.src_h, y2), max(0, x1):min(self.src_w, x2)].copy()
        out = np.full((self.out_h, self.out_w, 3), (10, 10, 12), dtype=np.uint8)
        if sub.size > 0:
            spot_w = min(self.out_w, int(round(vis_h * (sub.shape[1] / max(1.0, float(sub.shape[0]))))))
            vis = cv2.resize(sub, (spot_w, vis_h), interpolation=cv2.INTER_CUBIC)
            xo = (self.out_w - spot_w) // 2
            out[self.top_matte_h:self.out_h, xo:xo + spot_w] = vis
        return out

    def get_token(self):
        with self.token_lock:
            return self.token

    def get_cam0_flv_url(self):
        token = self.get_token()
        if self.ip and token:
            return flv_url(self.ip, token, self.cfg)
        return None

    def get_cam0_url(self):
        if self._high_res_rtsp_url:
            return self._high_res_rtsp_url
        return self.get_cam0_flv_url()

    def get_cam2_url(self):
        token = self.get_token()
        if self.ip and token:
            return flv_url_ch(self.ip, token, 1, 'sub')
        return None

    def _renew_nvr_token(self):
        if not self.ip:
            return
        try:
            new_token = nvr_login(self.ip, self.cfg)
            with self.token_lock:
                self.token = new_token
                self.last_token_renew = time.monotonic()
            log("Stage Director: renewed NVR session token for camera recovery")
        except Exception as exc:
            log(f"Stage Director token renewal warning: {scrub(str(exc), self.secrets)}")

    def _keepalive_worker(self):
        """Active NVR session heartbeat and proactive token renewal every 30m."""
        while not self._stop_event.is_set():
            time.sleep(60.0)
            if self._stop_event.is_set() or not self.ip:
                break
            try:
                token = self.get_token()
                if token:
                    nvr_call(self.ip, f"cmd=GetTime&token={token}", [{"cmd": "GetTime", "action": 0, "param": {}}], timeout=5)
            except Exception as exc:
                log(f"Stage Director keepalive warning: {scrub(str(exc), self.secrets)}")

            if time.monotonic() - self.last_token_renew > 1800.0:
                self._renew_nvr_token()

    def _update_set_tracker(self, is_onstage, force_close=False):
        now_ts = time.time()
        if is_onstage and not force_close:
            if self._active_set_start_epoch is None:
                self._active_set_start_epoch = now_ts
                log("Stage Director: performer onstage session started (auto-clip tracking active)")
            self._active_set_last_seen_epoch = now_ts
            self.stats["active_set_start_epoch"] = round(self._active_set_start_epoch, 2)
        elif self._active_set_start_epoch is not None:
            last_seen = self._active_set_last_seen_epoch or now_ts
            if force_close or (now_ts - last_seen >= self.SET_GRACE_SECONDS):
                dur = last_seen - self._active_set_start_epoch
                if dur >= self.MIN_SET_SECONDS and self.enable_clip_buffer:
                    entry = record_set_event(self.sets_file, self._active_set_start_epoch, last_seen, event_type="auto_set")
                    log(f"Stage Director: logged {entry['duration_s']}s onstage set ({entry['start_local']} - {entry['end_local']})")
                self._active_set_start_epoch = None
                self._active_set_last_seen_epoch = None
                self.stats["active_set_start_epoch"] = None

    # ----- M2 authority enforcement --------------------------------------------------------------
    def _director_key_for(self, decision, fields):
        if decision.reason == "nightly_live_window":
            return (decision.mode.value, decision.reason, fields["booking_id"])
        if decision.mode == box2_authority.OperatingMode.PUBLIC_REHEARSAL and decision.window:
            return (decision.mode.value, decision.reason, int(decision.window[1].timestamp()))
        return (decision.mode.value, decision.reason, None)

    def _sync_director_authorization(self, now_utc, cur_mono):
        """Arm the Stage Director only for the interval the current public mode authorizes.

        Replaces the former perpetual 7-day synthetic consent. Outside public modes the director is
        stopped (tracking disabled). The snapshot is the owner's authorization for house
        programming (nightly window or an operator command), not a guest performer's consent.
        """
        decision = self._decision
        fields = box2_authority.house_snapshot_fields(decision, now_utc)
        if fields is None:
            if self.adapter.director.mode != Mode.OFF:
                self.adapter.stop(reason=f"authority_{self.current_mode.value}", now_utc=now_utc,
                                  monotonic_seconds=cur_mono)
                self.audit.record("director_disarmed", mode=self.current_mode.value, reason=decision.reason)
                log(f"Stage Director: disarmed ({self.current_mode.value}: {decision.reason}); tracking off")
            self._director_key = None
            return
        key = self._director_key_for(decision, fields)
        live = self.adapter.director.mode == Mode.LIVE
        if key == self._director_key and (live or cur_mono - self._last_arm_attempt_mono < 5.0):
            return
        self._last_arm_attempt_mono = cur_mono
        if live:
            self.adapter.stop(reason="authorization_changed", now_utc=now_utc, monotonic_seconds=cur_mono)
        self.adapter.arm(BookingSnapshot(**fields), now_utc)
        self.adapter.start_set(now_utc, cur_mono, host_confirmed=True)
        ok = self.adapter.director.mode == Mode.LIVE
        self._director_key = key
        self.audit.record("director_armed" if ok else "director_arm_failed", mode=decision.mode.value,
                          reason=decision.reason, authorization=decision.authorization,
                          booking_id=fields["booking_id"], valid_until_utc=fields["slot_end_utc"].isoformat())
        log(f"Stage Director: {'armed' if ok else 'ARM FAILED'} for {decision.mode.value} ({decision.reason}) "
            f"until {fields['slot_end_utc'].astimezone(self.schedule.tz).strftime('%Y-%m-%d %H:%M %Z')}")

    # ----- standby wall sign (Issue #11 V1) -----
    def _render_standby(self, frame, cur_mono):
        """The wall sign only when the validator has positively found it; otherwise the synthetic card."""
        if cur_mono - self._standby_last_reload >= 2.0:
            self._standby_last_reload = cur_mono
            if self.standby.reload():
                log(f"Standby: calibration {'loaded ' + self.standby.calibration.version if self.standby.calibration else 'cleared'}")
        v = self.standby.evaluate(frame, cur_mono, slew_until=self._standby_slew_until)
        self._note_standby(v)
        if self._standby_pending is not None:
            self._handle_standby_request(frame, v)
        if self.standby_focus.enabled and self.current_mode == box2_authority.OperatingMode.STANDBY:
            allowed = self._ptz_target == 'privacy' and not self.schedule.is_live(datetime.now(timezone.utc))
            ev = self.standby_focus.consider(v, time.time(), allowed)
            if ev:
                self.audit.record(ev.pop("event"), **ev)
        if not v.show_sign or frame is None:
            return self._render_private_canvas()
        if v.legacy:
            return self._render_privacy_canvas(frame)
        return box2_standby.compose(frame, v.roi_px, self.out_w, self.out_h, self.top_matte_h,
                                    style=self.standby_cfg["style"], max_upscale=float(self.standby_cfg["max_upscale"]),
                                    sharpen=float(self.standby_cfg["sharpen"]))

    def _standby_canvas_for(self, frame):
        """Held picture while the camera turns from the sign to the stage: the last verified sign, else the card."""
        v = self._standby_verdict
        if v is not None and v.show_sign and not v.legacy and v.roi_px:
            return box2_standby.compose(frame, v.roi_px, self.out_w, self.out_h, self.top_matte_h,
                                        style=self.standby_cfg["style"], max_upscale=float(self.standby_cfg["max_upscale"]))
        if self.standby.legacy_allowed and v is not None and v.show_sign and v.legacy:
            return self._render_privacy_canvas(frame)
        return self._render_private_canvas()

    def _note_standby(self, v):
        prev = self._standby_verdict
        self._standby_verdict = v
        self.stats['standby'] = dict(v.as_dict(), focus_attempts=self.standby_focus.attempts,
                                     focus_correction=self.standby_cfg["focus_correction"])
        if prev is None or prev.state != v.state:
            log(f"Standby: {v.state} ({v.reason}){' -> synthetic BOX 2 card' if not v.show_sign else ''}")
            self.audit.record("standby_framing", state=v.state, on_air=("sign" if v.show_sign else "card"),
                              reason=v.reason, score=v.score, sharpness_ratio=v.sharpness_ratio,
                              calibration=v.calibration)

    def _standby_respond(self, req, ok, message, **extra):
        d = PATHS.home / "standby"
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = d / ".response.json.tmp"
        tmp.write_text(json.dumps(dict(seq=req.get("seq"), op=req.get("op"), ok=ok, message=message,
                                       epoch=time.time(), **extra)))
        os.chmod(tmp, 0o600)
        os.replace(tmp, d / "response.json")

    def _handle_standby_request(self, frame, v):
        """Owner calibration preview/save. Never moves the camera; STANDBY only, after the camera settled."""
        req, self._standby_pending = self._standby_pending, None
        op = req.get("op")
        if self.current_mode != box2_authority.OperatingMode.STANDBY or self._ptz_target != 'privacy':
            return self._standby_respond(req, False, f"the room camera is not on the wall sign (mode {self.current_mode.value}); "
                                                      "run this in standby")
        if frame is None or v.state == box2_standby.SETTLING:
            return self._standby_respond(req, False, "no settled picture yet (camera moving or not connected); try again in 10 seconds")
        cal = self.standby.calibration
        try:
            roi = (box2_standby.parse_roi(req["roi"]) if req.get("roi")
                   else cal.roi if cal else box2_standby.legacy_roi(self.ticker.data.get("privacy_placeholder", {})))
        except ValueError as exc:
            return self._standby_respond(req, False, str(exc))
        d = PATHS.home / "standby"
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        if op == "preview":
            img = box2_standby.preview_image(frame, v, roi)
            cv2.imwrite(str(d / "preview.jpg"), img, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
            os.chmod(d / "preview.jpg", 0o600)
            return self._standby_respond(req, True, "preview written", preview="standby/preview.jpg",
                                         verdict=v.as_dict(), roi=list(roi))
        if op == "save":
            snapshot = frame.copy()

            def _save():  # the lens read is a network call: off the render loop
                camera = nvr_get_zoom_focus(self.ip, self.get_token(), int(self.cfg.get('nvr_channel', 0))) if self.ip else None
                try:
                    new = self.standby_store.save(snapshot, roi, created_by=str(req.get("operator", "owner"))[:40],
                                                  preset_id=self.privacy_preset_id, camera=camera or {},
                                                  note=str(req.get("note", ""))[:200])
                except ValueError as exc:
                    return self._standby_respond(req, False, str(exc))
                self.audit.record("standby_calibration_saved", version=new.version, roi=list(new.roi),
                                  baseline=new.baseline_sharpness, lens=bool(camera), origin=req.get("origin", "cli"))
                self._standby_respond(req, True, f"calibration {new.version} saved", version=new.version)
            threading.Thread(target=_save, daemon=True).start()
            return None
        return self._standby_respond(req, False, f"unknown request {op!r}")

    def _standby_focus_actuator(self):
        cal = self.standby.calibration
        pos = (cal.camera or {}).get("focus_pos") if cal else None
        if pos is None or not self.ip:
            return False
        return nvr_set_focus_pos(self.ip, self.get_token(), int(pos), channel=int(self.cfg.get('nvr_channel', 0)))

    def _stage_view(self):
        """What the stage manager reports for the presentation (V5); idle until a stage manager is attached."""
        sm = getattr(self, 'stage_manager', None)
        if sm is None:
            return box2_presentation.StageView()
        try:
            return sm.presentation_view(time.time())
        except Exception:
            return box2_presentation.StageView()

    def _camera_set(self, cmd, param):
        """One NVR set command for the physical cue actuator (only ever SetWhiteLed)."""
        if cmd != 'SetWhiteLed':
            raise ValueError(f"{cmd} is not a cue command")
        token = self.get_token()
        if not self.ip or not token:
            raise ConnectionError("camera not connected")
        res = nvr_call(self.ip, f'cmd={cmd}&token={token}', [{'cmd': cmd, 'action': 0, 'param': param}], timeout=3)
        if res.get('code') != 0:
            raise RuntimeError(f"camera refused {cmd}")
        return res

    def _tick_stage(self, cur_mono):
        try:
            public = self.current_mode in box2_authority.PUBLIC_MODES
            present = self._stage_presence if (public and self.current_view_mode != "privacy") else None
            mic_ok = bool(self.authorities.room_audio and self.audio_mixer.stage_mic_enabled)
            dbfs = self.audio_mixer._raw_pre_mix_dbfs if mic_ok else None
            self.stage_manager.tick(cur_mono, public, present, dbfs, mic_ok)
        except Exception as exc:
            self.stage_manager.fault(type(exc).__name__)
            if not self._stage_error_logged:
                log(f"Stage manager fault ({type(exc).__name__}: {exc}); cues cleared")
                self._stage_error_logged = True

    def _update_plan(self, cur_mono):
        if cur_mono - self._plan_mono < 0.5:
            return self._plan
        self._plan_mono = cur_mono
        now_e = time.time()
        try:
            program = self.program_runtime.tick(self.current_mode, now_e)
            stage = self._stage_view()
            phase = box2_presentation.phase_for(self.current_mode, stage, program)
            rt = _layout_runtime(self)
            segment = rt.content.segment if (rt is not None and rt.content is not None) else None
            messages = (box2_profiles.program_messages(self.presenter_messages, now_e, program) if program is not None
                        else self.presenter_messages.active(now_e, phase, segment=segment))
            plan = box2_presentation.plan(
                now_e, self.current_mode, stage, self.ticker.data, self.ticker.jokes_data,
                messages, self.schedule,
                next_show_epoch=getattr(self, '_next_show_epoch', None), settings=self.presentation_settings,
                program=program)
            self._apply_program(program, cur_mono)
            if rt is not None:
                plan = self._apply_layouts(plan, stage, program, now_e)
        except Exception as exc:
            # Fail neutral, never back to texts that could claim someone is on stage.
            if not self._plan_error_logged:
                log(f"Presentation plan failed ({type(exc).__name__}: {exc}); showing neutral house programming")
                self._plan_error_logged = True
            plan = box2_presentation.Plan("house", "STAGE STANDBY", ["BOX 2"], "classic")
            self._program_audio = {"music": "silence", "ads": False} if self.program_runtime.view else None
        prev = self._plan
        self._plan = plan
        self.ticker.set_plan(plan)
        self.countdown_overlay.theme_override = plan.theme
        self.countdown_overlay.target_epoch = plan.countdown_epoch
        self.stats['presentation'] = plan.as_dict()
        try:
            self.stats['stage_manager'] = self.stage_manager.snapshot()
        except Exception:
            self.stats['stage_manager'] = {"state": "fault"}
        try:
            self.stats['lineup'] = self.lineup.summary()
        except Exception:
            self.stats['lineup'] = {"present": False}
        if prev is None or (prev.phase, prev.theme) != (plan.phase, plan.theme):
            if plan.theme_note and (prev is None or prev.theme_note != plan.theme_note):
                log(f"Presentation: {plan.theme_note}")
        return plan

    def _apply_layouts(self, plan, stage, program, now_e):
        """Issue #11 layouts: advance the house rotation (whatever the mode: the timing never reveals a
        rehearsal), lead the house ticker with the segment, choose the between-sets composition, and the
        Chess & Chill music policy (house programming only; a live program's own policy always wins)."""
        if _layout_runtime(self) is None:
            return plan
        try:
            content = self.layouts.update(now_e, plan.countdown_epoch, self.schedule.tz)
            house = plan.phase == box2_presentation.HOUSE
            if house:
                plan = box2_layouts.decorate_plan(plan, content, self.layouts.guide)
            self._between_content = box2_layouts.between_content(
                self.layouts.settings, stage, self._is_performer_framed,
                self.current_mode == box2_authority.OperatingMode.PUBLIC_STAGE, program is not None
            ) if plan.phase == box2_presentation.BETWEEN else None
            if (self._program_audio is None and house and content is not None and content.available
                    and content.music == "chill"):
                self._program_audio = {"music": "beds"}
            self.stats['layout'] = self.layouts.status()
        except Exception as exc:  # the plan without layouts; the composition falls back to the safe canvas
            if not self._layout_error_logged:
                log(f"Layouts failed ({type(exc).__name__}: {exc}); house programming without layouts")
                self._layout_error_logged = True
            self._between_content = None
        return plan

    def _layout_exterior(self):
        """The exterior frame for an inset, only while the authority allows the exterior camera."""
        c2 = self.cam2_overlay
        if c2 is None or not self.authorities.exterior_camera or not getattr(c2, 'active', False):
            return None
        with c2._lock:
            f = c2.latest_frame
            return None if f is None else f.copy()

    def _layout_base_pip(self):
        """Whether the exterior PIP goes on the base canvas: always without layouts; with them, only for a
        composition that asks for it (the composer draws an inset itself, or none)."""
        if _layout_runtime(self) is None or self._plan is None or self._plan.phase != box2_presentation.HOUSE:
            return True
        c = self.layouts.content
        return c is None or not c.available or c.exterior == "base"

    def _compose_house(self, rendered, cur_mono, private_canvas):
        """The house composition over the already-safe canvas; ``rendered`` itself when layouts are off, in a
        live or between phase, or on any failure. ``private_canvas``: the base holds no room pixels (private,
        private rehearsal), so a fade never carries room pixels into it."""
        if _layout_runtime(self) is None or self._plan is None or self._plan.phase != box2_presentation.HOUSE:
            return rendered
        c = self.layouts.content
        ext = self._layout_exterior() if (c is not None and c.exterior == "inset") else None
        out = self.layouts.compose(rendered, cur_mono, "none" if private_canvas else "room", ext)
        if self.layouts.last_error and not self._layout_error_logged:
            log(f"Layouts: composition failed ({self.layouts.last_error}); showing the house canvas")
            self._layout_error_logged = True
        return out

    def _apply_program(self, program, cur_mono):
        """The live program's sound, cues, captions, framing and camera role (stand-up: the show's own)."""
        self._program_audio = self.program_runtime.audio_policy()
        self.stage_manager.set_program_cues(program.stage_cues if program is not None else True)
        self.caption_overlay.set_program_style(program.captions if program is not None else None)
        self._apply_program_framing(program.framing if program is not None else "dynamic", cur_mono)
        self._apply_program_camera(cur_mono)
        self.stats['program'] = program.as_dict() if program is not None else None

    def _apply_program_framing(self, framing, cur_mono):
        framing = framing if framing in box2_profiles.FRAMINGS else "dynamic"
        if framing == self._program_framing:
            return
        self._program_framing = framing
        cfg = shot_config_for(self._base_shot_cfg, framing)
        self.shot_director.config = cfg
        wide = cfg.optical_zoom_wide_pos
        if not cfg.enable_live_optical_shot_moves and self._active_optical_zoom_pos != wide:
            # A still program holds the resting zoom: return to it once (the same move the director makes).
            self._active_optical_zoom_pos = wide
            if self.ip and self.current_view_mode == "stage":
                self.slew_concealer.notify_optical_move_started(self._last_rendered_stage_frame, cur_mono)
                threading.Thread(target=nvr_set_zoom_pos, args=(self.ip, self.get_token(), wide,
                                                                int(self.cfg.get('nvr_channel', 0))), daemon=True).start()
        self.shot_director.reset(monotonic_seconds=cur_mono)
        log(f"Program framing: {framing}")

    def _apply_program_camera(self, cur_mono):
        """A program's camera role preset, only where the owner verified one (config.json camera_preset_roles,
        empty by default): recalled once when the program begins or ends while the stage is on air."""
        if self._stage_preset_recalled is None:
            self._stage_preset_recalled = self.stage_preset_id
        preset, why = self.program_runtime.camera_preset(self.stage_preset_id)
        if (preset == self._stage_preset_recalled or not self.ip or self.current_view_mode != "stage"
                or self._ptz_target != "stage" or cur_mono - self._last_role_recall_mono < 5.0):
            return
        self._last_role_recall_mono = cur_mono
        self._stage_preset_recalled = preset
        self._active_optical_zoom_pos = self.shot_director.config.optical_zoom_wide_pos
        self.shot_director.reset(monotonic_seconds=cur_mono)
        log(f"Program camera: preset {preset} ({why})")
        self.audit.record("program_camera", preset=preset, role=why)
        threading.Thread(target=nvr_goto_preset, args=(self.ip, self.get_token(), preset), daemon=True).start()

    def _program_ended_by_service(self, ended, reason):
        log(f"Program ended ({ended.get('label')}, {ended.get('audience')}): {reason}")
        self.audit.record("program_end", program=ended.get("id"), profile=ended.get("profile"),
                          audience=ended.get("audience"), session_id=ended.get("session_id") or None,
                          reason=reason, by="stream service")

    def _lower_third_rect(self, frame):
        fh, fw = frame.shape[:2]
        co = self.caption_overlay
        pip = None
        c2 = self.cam2_overlay
        if c2 is not None and getattr(c2, 'enabled', False):
            try:
                pip = (int(c2.x), int(c2.y), int(c2.x + c2.width), int(c2.y + c2.height))
            except (AttributeError, TypeError, ValueError):
                pip = None
        key = (fw, fh, self.top_matte_h, co.font_size, co.bottom_margin, pip)
        if key != self._lower_rect_key:
            band = box2_presentation.caption_band(fw, fh, co.font_size, co.bottom_margin)
            self._lower_rect = box2_presentation.lower_third_rect(fw, fh, self.top_matte_h, band, avoid=[pip])
            self._lower_rect_key = key
        return self._lower_rect

    def _render_private_canvas(self):
        """House-programming background for PRIVATE (and while the room camera connects): no room pixels."""
        if self._private_canvas is None:
            ramp = np.linspace(8.0, 30.0, self.out_h, dtype=np.float32)[:, None, None]
            base = np.array([14.0, 10.0, 10.0], dtype=np.float32)[None, None, :]
            canvas = np.clip(base + ramp * np.array([0.6, 0.5, 0.9], dtype=np.float32), 0, 255).astype(np.uint8)
            canvas = np.ascontiguousarray(np.broadcast_to(canvas, (self.out_h, self.out_w, 3)))
            font = cv2.FONT_HERSHEY_DUPLEX
            scale = self.out_h / 200.0
            thick = max(2, int(round(scale * 2.2)))
            (tw, th), _ = cv2.getTextSize("BOX 2", font, scale, thick)
            vis_mid = self.top_matte_h + (self.out_h - self.top_matte_h) // 2
            cv2.putText(canvas, "BOX 2", ((self.out_w - tw) // 2 - int(self.out_w * 0.08), vis_mid - th // 4),
                        font, scale, (64, 150, 240), thick, cv2.LINE_AA)
            sub_scale = scale * 0.28
            (sw, _), _ = cv2.getTextSize("CANTON REFINERY", font, sub_scale, max(1, thick // 3))
            cv2.putText(canvas, "CANTON REFINERY", ((self.out_w - sw) // 2 - int(self.out_w * 0.08), vis_mid + th // 2),
                        font, sub_scale, (190, 190, 200), max(1, thick // 3), cv2.LINE_AA)
            self._private_canvas = canvas
        return self._private_canvas.copy()

    def _draw_exterior_pip(self, rendered):
        if self.cam2_overlay is None or not self.authorities.exterior_camera:
            return
        p_cfg = self.ticker.data.get("privacy_placeholder", {})
        if p_cfg.get("show_cam2_in_privacy", True):
            self.cam2_overlay.draw(rendered, pos_override=(int(p_cfg.get("cam2_x", 26)), int(p_cfg.get("cam2_y", 495))),
                                   opacity_override=float(p_cfg.get("cam2_opacity", 0.78)))

    def _pending_subject_rule(self):
        """Operator choice for an ambiguous stage (two or more people framed), or None to keep waiting."""
        if not self.auth_policy.operator_confirmation_required:
            return "largest"  # legacy behaviour, recorded as a privacy-weakening setting at start
        sel = self._pending_select
        if not sel:
            return None
        return sel.get("rule") if sel.get("rule") in box2_authority.SELECT_RULES else None

    def _consume_subject_rule(self, rule):
        if self._pending_select:
            self._subject_select_seq = int(self._pending_select.get("seq", self._subject_select_seq))
        self._pending_select = None
        self.audit.record("subject_confirmed", rule=rule, mode=self.current_mode.value)
        log(f"Stage Director: operator subject selection '{rule}' confirmed")

    @staticmethod
    def _ptz_target_for(decision):
        """Where the PTZ camera points: the stage for public modes and private rehearsal (the camera records
        the set locally while the broadcast shows house programming), the wall sign otherwise."""
        return 'stage' if decision.mode in box2_authority.CAPTURE_MODES else 'privacy'

    def _record_ptz(self, target, ok):
        # Issue #14: what the camera confirmed, so "on air" is never inferred from the request alone.
        self.stats['ptz'] = {'target': target, 'ok': bool(ok), 'epoch': round(time.time(), 1)}

    def _move_ptz(self, target):
        self._ptz_target = target
        if not self.ip:
            return
        if target == 'stage':
            preset = self.program_runtime.camera_preset(self.stage_preset_id)[0]
            self._stage_preset_recalled = preset

            def _stage_hw():
                ok = nvr_goto_preset(self.ip, self.get_token(), preset)
                self._record_ptz('stage', ok)
                nvr_configure_stage_optics(self.ip, self.get_token(), channel=int(self.cfg.get('nvr_channel', 0)))
            threading.Thread(target=_stage_hw, daemon=True).start()
        else:
            def _standby_hw():
                self._record_ptz(target, nvr_goto_preset(self.ip, self.get_token(), self.privacy_preset_id,
                                                         settle_confirm=True))
            threading.Thread(target=_standby_hw, daemon=True).start()

    def _watch_show_start(self, cur_utc, cur_mono):
        """Issue #14: compare the requested mode with what is actually on air, with a bounded deadline, and
        leave a timestamped, reason-coded audit record for every scheduled start: blocked, verified or not
        verified. It only reports; it never changes the mode (the authority kernel alone does that)."""
        w = self._show_watch
        d = self._decision
        win = self.schedule.current_window(cur_utc) if self.auth_policy.nightly_live_stage else None
        win_key = win[0].isoformat() if win else None
        public = d.mode in box2_authority.PUBLIC_MODES
        room_ok = self._last_room_frame_mono is not None and cur_mono - self._last_room_frame_mono <= 3.0
        on_stage = public and self.current_view_mode == "stage" and room_ok
        if public and w['requested_mono'] is None:
            w.update(requested_mono=cur_mono, requested_epoch=round(time.time(), 1), verified=False, late=False)
        elif not public:
            w.update(requested_mono=None, requested_epoch=None, verified=False, late=False)
        if win and not public and w.get('blocked_window') != win_key:
            w['blocked_window'] = win_key
            self.audit.record("show_start_blocked", window_start=win_key, mode=d.mode.value, reason=d.reason)
            log(f"SHOW START BLOCKED: the show window opened at {win_key} but the mode is "
                f"{d.mode.value} ({d.reason}). Owner: box2-stream show status")
        if public and on_stage and not w['verified']:
            w['verified'] = True
            self.audit.record("show_start_verified", mode=d.mode.value, reason=d.reason, window_start=win_key,
                              latency_s=round(cur_mono - w['requested_mono'], 1))
            log(f"Show start verified on this device: {d.mode.value} ({d.reason}), stage view with camera pictures")
        if public and not w['verified'] and not w['late'] and cur_mono - w['requested_mono'] > self._show_deadline_s:
            w['late'] = True
            problems = []
            if self.current_view_mode != "stage":
                problems.append(f"on-air view {self.current_view_mode}")
            if not room_ok:
                problems.append("no stage camera pictures (house card on air)")
            ptz = self.stats.get('ptz') or {}
            if ptz.get('target') == 'stage' and ptz.get('ok') is False:
                problems.append("stage preset not confirmed by the camera")
            self.audit.record("show_start_not_verified", mode=d.mode.value, reason=d.reason, window_start=win_key,
                              deadline_s=self._show_deadline_s, problems=problems)
            log(f"SHOW START NOT VERIFIED after {self._show_deadline_s:.0f} s: {', '.join(problems) or 'unknown'}. "
                "Owner: box2-stream show status (SAFE HOLD: box2-stream show hold)")
        self.stats['show'] = {
            'window_open': bool(win), 'window_start': win_key, 'requested_mode': d.mode.value,
            'reason': d.reason, 'on_air_view': self.current_view_mode, 'room_frames': room_ok if public else None,
            'verified': bool(w['verified']) if public else False, 'requested_since_epoch': w.get('requested_epoch'),
        }

    def _sync_lineup(self, now=None):
        """Booked sets, check-ins, cancellations and approved promotions into the stage manager (V6). Only when
        the line-up changed; a stale line-up keeps the sets but drops names and links (box2_promo)."""
        try:
            rows = self.lineup.stage_rows(time.time() if now is None else now)
            if rows is None:
                return False
            digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
            if digest == self._lineup_digest:
                return False
            self.stage_manager.sync_bookings(rows)
            self._lineup_digest = digest
            return True
        except Exception as exc:
            log(f"Line-up sync: {type(exc).__name__}: {exc}")
            return False

    def _poll_authority(self, cur_utc, cur_mono):
        """Re-resolve the operating mode; revoke first, then grant; audit every change."""
        st = read_state()
        pol = view_policy(state_data=st)
        self._current_policy = pol
        decision, auths, schedule, policy = current_decision(now_utc=cur_utc, state_data=st, cfg=self.cfg)
        self.schedule, self.auth_policy = schedule, policy
        self.countdown_overlay.schedule = schedule
        self._nvr_ack_epoch = st.get('nvr_ack_epoch')
        try:  # Issue #11 V5: stage ops from the gateway (stale ones are answered, never run)
            self._stage_seq = box2_stage.drain(self.stage_manager, PATHS.home, st, self._stage_seq)
        except Exception as exc:
            log(f"Stage inbox: {type(exc).__name__}: {exc}")
        self._sync_lineup()
        sel = st.get('subject_select') if isinstance(st.get('subject_select'), dict) else None
        if sel and int(sel.get('seq', 0) or 0) > self._subject_select_seq and time.time() - float(sel.get('epoch', 0) or 0) <= 120.0:
            self._pending_select = sel
        else:
            self._pending_select = None

        prev_decision, prev_auth = self._decision, self.authorities
        if (decision.mode, decision.reason) != (prev_decision.mode, prev_decision.reason):
            self.audit.record("mode_change", previous=prev_decision.mode.value, previous_reason=prev_decision.reason,
                              **decision.as_dict())
            log(f"Authority: {prev_decision.mode.value} -> {decision.mode.value} ({decision.reason})")
        changes = prev_auth.diff(auths)
        if changes:
            self.audit.record("authority_change", mode=decision.mode.value,
                              changes={k: {"from": a, "to": b} for k, (a, b) in changes.items()})
        # The mixer reads self.authorities on every 50 ms tick, so room audio stops at once.
        self._decision, self.authorities, self.current_mode = decision, auths, decision.mode
        if not auths.room_video and not self.cam_reader.paused:
            self.cam_reader.pause()
            log("Authority: room camera released (not authorized)")
        if self.cam2_overlay is not None and self.cam2_overlay.active != auths.exterior_camera:
            self.cam2_overlay.set_active(auths.exterior_camera)
        if auths.room_video and self.cam_reader.paused:
            self.cam_reader.resume()
            log("Authority: room camera authorized; connecting")

        target_view = decision.view
        if target_view != self.current_view_mode:
            log(f"Stage Director view transition: {self.current_view_mode} -> {target_view}")
            live_frame, _ = self.cam_reader.get_frame() if auths.room_video else (None, False)
            if live_frame is not None and live_frame.shape[:2] != (self.src_h, self.src_w):
                live_frame = cv2.resize(live_frame, (self.src_w, self.src_h))
            if target_view == "privacy":
                self._is_performer_framed = False
                self._update_set_tracker(False, force_close=True)
                self._standby_slew_until = cur_mono + 2.8
                self.standby.reset()
                if live_frame is not None and decision.mode != box2_authority.OperatingMode.PRIVATE \
                        and self.standby.legacy_allowed:
                    self._held_canvas = self._render_stage_box2_fallback(live_frame)
                    self._ptz_slew_until = cur_mono + 2.8
                else:
                    self._held_canvas = None
                    self._ptz_slew_until = 0.0
                self._move_ptz(self._ptz_target_for(decision))
            else:
                self._held_canvas = (self._standby_canvas_for(live_frame) if live_frame is not None
                                     else self._render_private_canvas())
                self._ptz_slew_until = cur_mono + 2.8
                self._empty_stage_gray = None
                self._torso_hold_started_mono = None
                self._active_optical_zoom_pos = self.shot_director.config.optical_zoom_wide_pos
                self.shot_director.reset(monotonic_seconds=cur_mono)
                self.adapter.framing.reset(monotonic_seconds=cur_mono)
                self._move_ptz('stage')
            self.current_view_mode = target_view
        else:
            if (decision.mode in (box2_authority.OperatingMode.PRIVATE, box2_authority.OperatingMode.PRIVATE_REHEARSAL)
                    and self._held_canvas is not None):
                self._held_canvas = None  # never hold a room-derived canvas on air in PRIVATE or PRIVATE_REHEARSAL
                self._ptz_slew_until = 0.0
            # Same on-air view, different camera aim (standby/private <-> private rehearsal).
            target = self._ptz_target_for(decision)
            if target != self._ptz_target:
                log(f"Authority: camera aim {self._ptz_target} -> {target} ({decision.mode.value}); on air unchanged")
                self._move_ptz(target)
                self._standby_slew_until = cur_mono + 2.8
                self.standby.reset()
        req = st.get('standby_request')
        if isinstance(req, dict) and int(req.get('seq', 0) or 0) > self._standby_req_seq:
            self._standby_req_seq = int(req.get('seq', 0) or 0)
            if time.time() - float(req.get('epoch', 0) or 0) <= 60.0:
                self._standby_pending = req
        if self._standby_pending is not None and (decision.mode != box2_authority.OperatingMode.STANDBY
                                                  or self._ptz_target != 'privacy' or not auths.room_video):
            req, self._standby_pending = self._standby_pending, None
            self._standby_respond(req, False, f"the room camera is not on the wall sign (mode {decision.mode.value}); "
                                              "run this in standby")

        self.stats['view'] = self.current_view_mode
        self.stats['operating_mode'] = decision.mode.value
        self.stats['view_policy'] = f"{pol} ({schedule.describe()})"
        self.stats['authority'] = box2_authority.AuthorityState(
            decision=decision, authorities=auths, policy=policy, schedule=schedule,
            nvr_ack_epoch=self._nvr_ack_epoch, weakening=self._weakening).as_status(cur_utc)

    def run_worker(self):
        frame_interval = 1.0 / max(1.0, float(self.fps))
        frame_clock = FrameClock(frame_interval)
        # P1: the render path decides the per-frame load (high-res ingest: 4K decode, 1080p at 15 fps).
        self.stats['render'] = {'fps': float(self.fps), 'size': f'{self.out_w}x{self.out_h}',
                                'high_res_ingest': bool(getattr(self, '_high_res_ingest', False))}
        self.frame_clock = frame_clock
        proposal = None

        try:
            while not self._stop_event.is_set() and self.proc.poll() is None:
                loop_start = time.monotonic()
                cur_mono = time.monotonic()
                cur_utc = datetime.now(timezone.utc)

                # M2: resolve mode and authorities (every 0.5 s) BEFORE reading a frame, so a revocation
                # never lets one more room frame through.
                if cur_mono - self._last_view_check >= 0.5:
                    self._last_view_check = cur_mono
                    self.ticker.set_refresh_hours(effective_refresh_hours(self.cfg))
                    self._poll_authority(cur_utc, cur_mono)
                    self._watch_show_start(cur_utc, cur_mono)
                self._sync_director_authorization(cur_utc, cur_mono)

                frame, is_fresh = self.cam_reader.get_frame() if self.authorities.room_video else (None, False)
                room_frame = frame is not None
                if room_frame:
                    self._last_room_frame_mono = cur_mono
                if frame is None:
                    frame = np.zeros((self.src_h, self.src_w, 3), dtype=np.uint8)
                elif frame.shape[:2] != (self.src_h, self.src_w):
                    frame = cv2.resize(frame, (self.src_w, self.src_h), interpolation=cv2.INTER_AREA)

                if self.current_mode in (box2_authority.OperatingMode.PRIVATE,
                                         box2_authority.OperatingMode.PRIVATE_REHEARSAL) or not room_frame:
                    # PRIVATE / PRIVATE_REHEARSAL (or the room camera still connecting): synthetic house canvas,
                    # no room pixels.
                    self._is_performer_framed = False
                    private_canvas = True
                    if cur_mono < self._ptz_slew_until and self._held_canvas is not None and room_frame:
                        rendered = self._held_canvas.copy()
                        private_canvas = False
                    else:
                        rendered = self._render_private_canvas()
                    if self._layout_base_pip():
                        self._draw_exterior_pip(rendered)
                elif cur_mono < self._ptz_slew_until and self._held_canvas is not None:
                    private_canvas = False
                    rendered = self._held_canvas.copy()
                    if self.current_view_mode == "privacy" and self._layout_base_pip():
                        self._draw_exterior_pip(rendered)
                elif self.current_view_mode == "privacy":
                    private_canvas = False
                    self._is_performer_framed = False
                    rendered = self._render_standby(frame if is_fresh else None, cur_mono)
                    if self._layout_base_pip():
                        self._draw_exterior_pip(rendered)
                else:
                    private_canvas = False
                    candidate_boxes = []
                    onstage_count = 0
                    if is_fresh and self.authorities.face_tracking:
                        if (self.src_w, self.src_h) == (640, 360):
                            det_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                            sx = 1.0
                            sy = 1.0
                        else:
                            det_frame = cv2.resize(frame, (640, 360), interpolation=cv2.INTER_LINEAR)
                            det_gray = cv2.cvtColor(det_frame, cv2.COLOR_BGR2GRAY)
                            sx = self.src_w / 640.0
                            sy = self.src_h / 360.0

                        # Scale Haar maxSize dynamically with optical zoom so close-up faces (up to 150px) stay locked
                        if self._active_optical_zoom_pos <= 6:
                            max_face_640 = 62
                        elif self._active_optical_zoom_pos <= 12:
                            max_face_640 = 110
                        else:
                            max_face_640 = 158
                        check_right_wall_exclusion = (self._active_optical_zoom_pos <= 8)

                        raw_faces = self.face_cascade.detectMultiScale(
                            det_gray, scaleFactor=1.15, minNeighbors=4, minSize=(22, 22), maxSize=(max_face_640, max_face_640)
                        )

                        for (fx, fy, fw, fh) in raw_faces:
                            bbox = BoundingBox(
                                x=float(fx * sx),
                                y=float(fy * sy),
                                width=float(fw * sx),
                                height=float(fh * sy),
                            )
                            if (
                                bbox.center_y <= self.floor_cutoff_y
                                and (not check_right_wall_exclusion or not self.adapter.tracker._is_excluded(bbox))
                                and self.stage_polygon.contains_box(bbox)
                            ):
                                candidate_boxes.append(bbox)
                                onstage_count += 1

                        # Active Performer Continuity Fallbacks (solves zoom-out drops when looking down at notes,
                        # holding mic over mouth/beard, or turning head in profile):
                        anchor = self.adapter.tracker._held_subject or self.adapter.tracker.active_subject
                        is_locked_state = self.adapter.tracker.state.value in ("tracking", "holding")

                        # 1) Local ROI profile-face check (~3ms) when frontal cascade misses an active performer
                        if not candidate_boxes and is_locked_state and anchor is not None and self.profile_cascade is not None:
                            ax, ay = int(anchor.center_x / sx), int(anchor.center_y / sy)
                            rx1, ry1 = max(0, ax - 95), max(0, ay - 85)
                            rx2, ry2 = min(640, ax + 95), min(360, ay + 85)
                            roi_g = det_gray[ry1:ry2, rx1:rx2]
                            if roi_g.shape[0] >= 36 and roi_g.shape[1] >= 36:
                                p_faces = self.profile_cascade.detectMultiScale(
                                    roi_g, scaleFactor=1.15, minNeighbors=4, minSize=(22, 22), maxSize=(max_face_640, max_face_640)
                                )
                                if len(p_faces) == 0:
                                    roi_flip = cv2.flip(roi_g, 1)
                                    p_flip = self.profile_cascade.detectMultiScale(
                                        roi_flip, scaleFactor=1.15, minNeighbors=4, minSize=(22, 22), maxSize=(max_face_640, max_face_640)
                                    )
                                    if len(p_flip) > 0:
                                        fx_f, fy_f, fw_f, fh_f = p_flip[0]
                                        p_faces = [(roi_g.shape[1] - fx_f - fw_f, fy_f, fw_f, fh_f)]
                                for (pfx, pfy, pfw, pfh) in p_faces[:1]:
                                    pbbox = BoundingBox(
                                        x=float((rx1 + pfx) * sx),
                                        y=float((ry1 + pfy) * sy),
                                        width=float(pfw * sx),
                                        height=float(pfh * sy),
                                    )
                                    if (
                                        pbbox.center_y <= self.floor_cutoff_y
                                        and (not check_right_wall_exclusion or not self.adapter.tracker._is_excluded(pbbox))
                                        and self.stage_polygon.contains_box(pbbox)
                                    ):
                                        candidate_boxes.append(pbbox)
                                        onstage_count += 1

                        # 2) Empty-stage reference update & Torso Presence Anchor Hold:
                        # Never zoom out to wide room shot while performer's body is still occupying the stage spot!
                        if not is_locked_state and not candidate_boxes and cur_mono > self._ptz_slew_until + 2.0:
                            if self._empty_stage_gray is None or self._empty_stage_gray.shape != det_gray.shape:
                                self._empty_stage_gray = det_gray.astype(np.float32)
                            else:
                                # Slowly adapt empty-stage background to gradual room lighting changes
                                self._empty_stage_gray = 0.98 * self._empty_stage_gray + 0.02 * det_gray.astype(np.float32)
                            self._torso_hold_started_mono = None
                        elif candidate_boxes:
                            self._torso_hold_started_mono = None
                        elif is_locked_state and anchor is not None and self._empty_stage_gray is not None:
                            tx1 = max(12, int((anchor.center_x / sx) - 44))
                            tx2 = min(512, int((anchor.center_x / sx) + 44))
                            ty1 = max(24, int((anchor.bottom / sy)))
                            ty2 = min(int(self.floor_cutoff_y / sy), ty1 + 92)
                            if tx2 > tx1 + 16 and ty2 > ty1 + 16:
                                torso_diff = float(np.mean(np.abs(
                                    det_gray[ty1:ty2, tx1:tx2].astype(np.float32) - self._empty_stage_gray[ty1:ty2, tx1:tx2]
                                )))
                                if torso_diff >= self.torso_diff_threshold:
                                    if self._torso_hold_started_mono is None:
                                        self._torso_hold_started_mono = cur_mono
                                    if (cur_mono - self._torso_hold_started_mono) <= self.max_torso_hold_seconds:
                                        # Performer torso is still right there (e.g. reading phone notes / mic occlusion): hold lock!
                                        candidate_boxes.append(anchor)
                                        onstage_count = 1
                                else:
                                    self._torso_hold_started_mono = None

                        if self.adapter.tracker.state.value == "ambiguous" and candidate_boxes:
                            # M2: never auto-pick between two framed people; the operator chooses
                            # (`box2-stream select largest|left|right|center`).
                            rule = self._pending_subject_rule()
                            primary = box2_authority.choose_subject(candidate_boxes, rule, self.src_w) if rule else None
                            self.stats['operator_action'] = (
                                None if rule else "two or more people framed: run `box2-stream select largest|left|right|center`")
                            if primary is not None and self.adapter.tracker._check_acquisition_persistence(primary, cur_mono):
                                if self.adapter.confirm_subject(primary, cur_mono):
                                    self._consume_subject_rule(rule)
                        elif self.stats.get('operator_action'):
                            self.stats['operator_action'] = None

                        proposal = self.adapter.process_frame(candidate_boxes, cur_utc, cur_mono)

                        # #I Visual Quality + P2 Autonomous Shot Direction
                        active_face = self.adapter.tracker.active_subject or self.adapter.tracker._held_subject
                        if self.slew_concealer.is_active or (cur_mono - self._last_visual_eval_mono >= 0.5):
                            self._last_visual_eval_mono = cur_mono
                            face_640 = (
                                BoundingBox(active_face.x / sx, active_face.y / sy, active_face.width / sx, active_face.height / sy)
                                if active_face is not None
                                else None
                            )
                            self._last_visual_report = measure_visual_quality(det_gray, face_box=face_640)

                        cap_snap = self.caption_engine.get_snapshot()
                        utt_committed = bool(cap_snap.is_final and cap_snap.utterance_id > 0 and cap_snap.utterance_id != self._last_utterance_seen)
                        if utt_committed:
                            self._last_utterance_seen = cap_snap.utterance_id
                        speech_age = (cur_mono - cap_snap.last_speech_mono) if cap_snap.last_speech_mono > 0.0 else 99.0

                        directive = self.shot_director.step(
                            monotonic_seconds=cur_mono,
                            tracking_state=proposal.tracking_state,
                            face_box=active_face,
                            is_speaking=bool(self.audio_mixer.stats.get("voice_ducking", False)),
                            recent_speech_age_s=speech_age,
                            utterance_just_committed=utt_committed,
                        )
                        self.adapter.framing.set_shot_framing(
                            target_face_fraction=directive.target_face_fraction,
                            headroom_fraction=directive.target_headroom_fraction,
                        )
                        if directive.request_optical_move and self.ip:
                            self._active_optical_zoom_pos = directive.desired_optical_zoom_pos
                            # Reset empty-stage background when optical zoom changes field of view
                            self._empty_stage_gray = None
                            self.slew_concealer.notify_optical_move_started(self._last_rendered_stage_frame, cur_mono)
                            log(
                                f"Stage Director P2 shot: {directive.shot.value} ({directive.reason}) "
                                f"-> optical zoom.pos={directive.desired_optical_zoom_pos} (#C conceal active)"
                            )
                            threading.Thread(
                                target=nvr_set_zoom_pos,
                                args=(self.ip, self.get_token(), directive.desired_optical_zoom_pos, int(self.cfg.get('nvr_channel', 0))),
                                daemon=True,
                            ).start()
                        self.stats['shot'] = directive.shot.value
                        self.stats['shot_reason'] = directive.reason
                        self.stats['optical_zoom_pos'] = self._active_optical_zoom_pos

                        current_state = (proposal.tracking_state, proposal.camera_action)
                        if current_state != self._last_logged_state:
                            log(f"Stage Director state: {proposal.tracking_state}, action: {proposal.camera_action}, candidates: {onstage_count}")
                            self._last_logged_state = current_state

                    if proposal is None:
                        proposal = self.adapter.process_frame([], cur_utc, cur_mono)

                    crop = proposal.obs_crop
                    if crop and proposal.camera_action == "track_face":
                        x1 = max(0, crop["left"])
                        y1 = max(0, crop["top"])
                        x2 = min(self.src_w, self.src_w - crop["right"])
                        y2 = min(self.src_h, self.src_h - crop["bottom"])
                        if x2 > x1 + 10 and y2 > y1 + 10:
                            cropped = frame[y1:y2, x1:x2]
                            rendered = cv2.resize(cropped, (self.out_w, self.out_h), interpolation=cv2.INTER_LINEAR)
                        else:
                            rendered = cv2.resize(frame, (self.out_w, self.out_h), interpolation=cv2.INTER_AREA)
                    else:
                        rendered = cv2.resize(frame, (self.out_w, self.out_h), interpolation=cv2.INTER_AREA)

                    # #C Conceal optical zoom & autofocus hunting until Laplacian sharpness settles
                    cur_sharp = self._last_visual_report.focus_sharpness if self._last_visual_report else 40.0
                    if self.slew_concealer.is_active:
                        rendered = self.slew_concealer.blend_if_concealing(rendered, cur_sharp, cur_mono)
                    else:
                        self._last_rendered_stage_frame = rendered.copy()
                    self.stats['slew_concealing'] = self.slew_concealer.is_active

                    zoom_factor = (proposal.framing or {}).get("zoom_factor", 1.0)
                    is_performer_framed = (
                        proposal.tracking_state in ("tracking", "holding")
                        or zoom_factor > 1.15
                        or self._active_optical_zoom_pos > self.shot_director.config.optical_zoom_wide_pos
                    )
                    self._is_performer_framed = is_performer_framed
                    self._stage_presence = proposal.tracking_state in ("tracking", "holding")
                    self._update_set_tracker(is_performer_framed)

                    if self.cam2_overlay is not None and self.cam2_overlay.enabled and self.cam2_overlay.active:
                        self.cam2_overlay.draw(rendered, is_performer_framed=is_performer_framed)
                    else:
                        self.wall_overlay.draw(rendered, is_performer_framed=is_performer_framed)

                    # Issue #11 V4: performer name and set timer, placed above the caption band (never over it)
                    plan = self._update_plan(cur_mono)
                    if plan is not None and plan.lower_third:
                        self.lower_third.draw(rendered, plan.lower_third, self._lower_third_rect(rendered))

                    # Big punchy live stand-up captions at bottom-center (only when performer is onstage)
                    self.caption_overlay.draw(rendered, is_performer_framed=is_performer_framed, now_mono=cur_mono)

                    # Issue #11 layouts: between sets only (public stage, nobody framed, no set timer running,
                    # no live program, approved promotion content); otherwise the stage picture is untouched.
                    if (self._between_content is not None and not is_performer_framed
                            and plan is not None and plan.phase == box2_presentation.BETWEEN):
                        try:
                            rendered = self._between_composer.compose(rendered, self._between_content, cur_mono,
                                                                      "room")
                        except Exception:
                            self._between_content = None

                if self.current_view_mode == "privacy":
                    composed = self._compose_house(rendered, cur_mono, private_canvas)
                    composition = (self.layouts.content.composition
                                   if composed is not rendered and self.layouts.content is not None else None)
                    rendered = composed
                    if composition in (None, box2_layouts.HOUSE_SIGN):
                        self.countdown_overlay.draw(rendered, standby_mode=True, top_matte_h=self.top_matte_h)
                    if _layout_runtime(self) is None:
                        self.chessheat_overlay.x = self.countdown_overlay.x
                        self.chessheat_overlay.draw(rendered, standby_mode=True, top_matte_h=self.top_matte_h)

                self._tick_stage(cur_mono)
                self._update_plan(cur_mono)
                if self.top_matte_h > 0:
                    # Only push sponsor break alerts into scrolling ticker text; song titles display in the dedicated tab below!
                    banner_override = self.audio_mixer.stats.get("now_playing_banner", "") if self.audio_mixer.stats.get("ad_shield_active") else ""
                    self.ticker.set_live_banner(banner_override)
                    self.ticker.draw(rendered, standby_mode=(self.current_view_mode == "privacy"))
                    self.ticker.draw_now_playing_tab(rendered, self.audio_mixer.stats)

                self.stats.update(self.audio_mixer.stats)
                self.stats.update(self.caption_engine.stats)

                # #I Continuous Signal Integrity evaluation (1 Hz)
                if cur_mono - self._last_integrity_eval_mono >= 1.0:
                    self._last_integrity_eval_mono = cur_mono
                    self.integrity_monitor.update_speech_rms(
                        self.audio_mixer._raw_pre_mix_dbfs,
                        is_onstage=self._is_performer_framed,
                    )
                    with self.audio_mixer._mic_lock:
                        mic_q_ms = max(0.0, (len(self.audio_mixer._mic_queue) - 2) * 50.0)
                    cap_snap_i = self.caption_engine.get_snapshot()
                    asr_lag = max(0.0, (cur_mono - cap_snap_i.updated_mono) * 1000.0) if (self._is_performer_framed and cap_snap_i.updated_mono > 0) else 0.0
                    sig_snap = self.integrity_monitor.evaluate(
                        now_epoch=time.time(),
                        now_mono=cur_mono,
                        camera_verified=bool(is_fresh and room_frame),
                        camera_source_id=f"nvr://{self.ip or 'local'}/ch{int(self.cfg.get('nvr_channel', 0))} ({self.src_w}x{self.src_h})",
                        video_fresh=bool(is_fresh),
                        audio_verdict=self.audio_mixer.mic_verdict,
                        visual_report=self._last_visual_report,
                        av_drift_ms=mic_q_ms,
                        asr_lag_ms=min(2500.0, asr_lag),
                        pre_mix_speech_isolated=True,
                        mic_expected=bool(self.authorities.room_audio),
                    )
                    self.stats['signal_integrity'] = {
                        'status': sig_snap.status_code,
                        'camera_source': sig_snap.camera_source_id,
                        'mic_source': sig_snap.mic_source_id,
                        'mic_verified': sig_snap.mic_verified,
                        'pre_mix_isolated': sig_snap.pre_mix_speech_isolated,
                        'focus_sharpness': sig_snap.focus_sharpness,
                        'face_luma': sig_snap.face_luma,
                        'jukebox_luma': sig_snap.jukebox_luma,
                        'speech_snr_db': sig_snap.speech_snr_db,
                        'av_drift_ms': sig_snap.av_drift_ms,
                        'mic_interruptions': sig_snap.mic_interruption_count,
                    }

                try:
                    payload = rendered.tobytes()
                    self.write_blocked_since = time.monotonic()
                    self.proc.stdin.write(payload)
                    # P1: keep the encoder's clock on the wall clock; repeat the picture after a slow frame.
                    for _ in range(frame_clock.after_frame(time.monotonic() - loop_start)):
                        self.proc.stdin.write(payload)
                    self.proc.stdin.flush()
                    self.write_blocked_since = None
                    self.last_write_done = self.last_progress = time.monotonic()
                except (BrokenPipeError, OSError, ValueError):
                    break
                self.stats['frame_clock'] = frame_clock.snapshot()
                health = dict(self.audio_mixer.audio_health)
                video_s = (frame_clock.rendered + frame_clock.repeated) * frame_interval
                health['av_writer_offset_ms'] = round((health['samples_written'] / 48000.0 - video_s) * 1000.0)
                self.stats['audio_health'] = health

                sleep_needed = frame_clock.sleep_s()
                if sleep_needed > 0.002:
                    time.sleep(sleep_needed)
        finally:
            self._update_set_tracker(False, force_close=True)
            self.stage_worker.stop()  # every cue off before the service goes
            self.cam_reader.stop()
            self.audio_mixer.stop()
            self.caption_engine.stop()
            try:
                self.proc.stdin.close()
            except Exception:
                pass

    def read_progress(self):
        while not self._stop_event.is_set():
            try:
                line = self.proc.stdout.readline()
                if not line:
                    break
                line_str = line.decode('utf-8', errors='ignore').strip() if isinstance(line, (bytes, bytearray)) else str(line).strip()
                key, _, value = line_str.partition('=')
                if key == 'frame' and value.isdigit():
                    v_int = int(value)
                    if v_int > self.stats['frame']:
                        self.last_progress = time.monotonic()
                    self.stats['frame'] = v_int
                elif key == 'fps':
                    self.stats['fps'] = float(value or 0)
                elif key in ('bitrate', 'out_time'):
                    self.stats[key] = value
                    if key == 'out_time':
                        self._note_speed(value)
            except Exception:
                pass

    def _note_speed(self, out_time, now_mono=None):
        """Encoded media seconds per wall second over the last minute (1.00 = real time)."""
        try:
            h, m, s = str(out_time).split(':')
            media_s = int(h) * 3600 + int(m) * 60 + float(s)
        except ValueError:
            return
        now_mono = time.monotonic() if now_mono is None else now_mono
        win = getattr(self, '_speed_window', None)
        if win is None:
            win = self._speed_window = collections.deque()
        win.append((now_mono, media_s))
        while len(win) > 2 and now_mono - win[0][0] > 60.0:
            win.popleft()
        span = win[-1][0] - win[0][0]
        if span >= 10.0:
            self.stats['speed_60s'] = round((win[-1][1] - win[0][1]) / span, 4)

    def read_errors(self):
        while not self._stop_event.is_set():
            try:
                line = self.proc.stderr.readline()
                if not line:
                    break
                line_str = line.decode('utf-8', errors='ignore').strip() if isinstance(line, (bytes, bytearray)) else str(line).strip()
                line_scrubbed = scrub(line_str, self.secrets)
                if line_scrubbed:
                    self.errors = (self.errors + [line_scrubbed])[-5:]
                    log(f'ffmpeg: {line_scrubbed}')
            except Exception:
                pass

    def stalled(self):
        if time.monotonic() - self.started < 30.0:
            return False
        return time.monotonic() - self.last_progress > STALL_SECONDS

    def stall_detail(self):
        """P1: which side stopped. A frame write that never returns means FFmpeg stopped reading (its
        Twitch output or the encoder is blocked); no write at all means the renderer itself hung."""
        now = time.monotonic()
        if self.write_blocked_since is not None:
            return (f"encoder input blocked {now - self.write_blocked_since:.0f} s: FFmpeg is not reading "
                    "(its output or the encoder stalled)")
        return f"renderer wrote no frame for {now - self.last_write_done:.0f} s"

    def stop(self):
        self._stop_event.set()
        self.stage_worker.stop()
        self.cam_reader.stop()
        self.audio_mixer.stop()
        self.caption_engine.stop()
        self.chessheat_overlay.stop()
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
        if self.cam2_overlay is not None:
            self.cam2_overlay._running = False
        token = self.get_token()
        if self.ip and token:
            threading.Thread(target=nvr_logout, args=(self.ip, token), daemon=True).start()


def passthrough_allowed(decision):
    """The raw passthrough stream bypasses every privacy control: only in public stage modes."""
    return decision.mode in box2_authority.PUBLIC_MODES


class _NvrCaptureSource:
    """The session recorder's own NVR login (never the broadcast's token); called on every (re)start."""

    def __init__(self, cfg, status):
        self.cfg, self.status = cfg, status
        self.ip = self.token = None

    def __call__(self):
        ip = self.status.get('nvr_ip') or find_nvr(self.cfg['nvr_mac'])
        if not ip:
            raise RuntimeError('NVR not found on the network')
        self.release()
        self.token, self.ip = nvr_login(ip, self.cfg), ip
        stream = box2_control.session_settings(self.cfg)['source_stream']
        return flv_url_ch(ip, self.token, int(self.cfg.get('nvr_channel', 0)), stream)

    def release(self):
        if self.token and self.ip:
            nvr_logout(self.ip, self.token)
        self.token = None


def _start_capture(cfg, status, secrets):
    """M5 session capture runs beside the broadcast; a failure here never stops the broadcast."""
    try:
        try:
            import box2_capture
        except ImportError:  # pragma: no cover
            from tools.jetson import box2_capture
        source = _NvrCaptureSource(cfg, status)
        ctl = box2_capture.CaptureController(PATHS, source, cfg=cfg, log=log, secrets=secrets)
        ctl.start()
        log(f"capture: ready (sessions in {ctl.sessions_dir})")
        return ctl, source
    except Exception as exc:
        log(f"capture: unavailable ({exc.__class__.__name__}: {scrub(str(exc), secrets)}); "
            "rehearsals and recordings cannot be captured until this is fixed")
        return None, None


def run():
    cfg = json.loads(CONFIG.read_text())
    secrets = [cfg['nvr_password'], cfg['twitch_key']]
    status = {'state': 'starting', 'since': now(), 'restarts': 0, 'nvr_ip': None, 'last_error': None}
    backoff = 3
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    last_refreshed_slot = None
    capture, capture_source = _start_capture(cfg, status, secrets)
    try:
        _run_loop(cfg, secrets, status, backoff, stop, last_refreshed_slot)
    finally:
        if capture is not None:
            capture.stop('service stopped')  # the request stays: a restart resumes the same session
        if capture_source is not None:
            capture_source.release()


def _run_loop(cfg, secrets, status, backoff, stop, last_refreshed_slot):
    while not stop.is_set():
        mode = desired()
        if mode not in ('on', 'test'):
            write_json(STATUS, {**status, 'state': 'off', 'updated': now()})
            stop.wait(2)
            continue
        token = ip = stream = None
        scheduled_rollover = False
        try:
            ip = find_nvr(cfg['nvr_mac'], status.get('nvr_ip'))
            if not ip:
                raise RuntimeError('NVR not found on the network (is it powered and on this Wi-Fi?)')
            status['nvr_ip'] = ip
            token = nvr_login(ip, cfg)

            stream_mode = cfg.get('stream_mode', 'director')
            if stream_mode == 'director' and STAGE_DIRECTOR_AVAILABLE:
                log(f"streaming (Stage Director {'live' if mode == 'on' else 'Twitch bandwidth test'}) from NVR at {ip}")
                cam2_url = flv_url_ch(ip, token, 1, 'sub')
                stream = DirectorStream(flv_url(ip, token, cfg), rtmp_url(cfg, mode), secrets + [token], cfg, cam2_url=cam2_url, ip=ip, token=token)
            else:
                decision = current_decision(cfg=cfg)[0]
                if not passthrough_allowed(decision):
                    box2_authority.AuditLog(AUDIT_FILE).record("passthrough_blocked", **decision.as_dict())
                    raise RuntimeError(f'passthrough stream blocked in {decision.mode.value} mode (it bypasses privacy); '
                                       'use stream_mode "director"')
                box2_authority.AuditLog(AUDIT_FILE).record("passthrough_start", **decision.as_dict())
                log(f"streaming (Passthrough {'live' if mode == 'on' else 'Twitch bandwidth test'}) from NVR at {ip}")
                stream = Stream(flv_url(ip, token, cfg), rtmp_url(cfg, mode), secrets + [token], cfg)

            status.update(state='live' if mode == 'on' else 'testing', since=now(), last_error=None)
            while not stop.is_set() and stream.proc.poll() is None and desired() == mode:
                if isinstance(stream, Stream) and not passthrough_allowed(current_decision(cfg=cfg)[0]):
                    raise RuntimeError('passthrough stopped: no longer in a public stage mode')
                if stream.stalled():
                    detail = stream.stall_detail() if hasattr(stream, 'stall_detail') else ''
                    raise RuntimeError(f'no new video for {STALL_SECONDS} s'
                                       + (f' ({detail})' if detail else '') + '; restarting')
                if time.monotonic() - stream.started > 60:
                    backoff = 3

                refresh_hours = effective_refresh_hours(cfg)
                now_dt = datetime.now()
                if (
                    refresh_hours > 0
                    and now_dt.hour % refresh_hours == 0
                    and now_dt.minute == 0
                    and (now_dt.year, now_dt.month, now_dt.day, now_dt.hour) != last_refreshed_slot
                    and (time.monotonic() - stream.started > 300)
                ):
                    last_refreshed_slot = (now_dt.year, now_dt.month, now_dt.day, now_dt.hour)
                    log(f"Scheduled {refresh_hours}-hour VOD rollover at {now_dt.strftime('%I:%M %p')} for Twitch clip archiving")
                    scheduled_rollover = True
                    break

                next_ref = next_scheduled_refresh_time(refresh_hours)
                next_ref_str = next_ref.strftime('%Y-%m-%d %I:%M:%S %p') if next_ref else 'marathon (uninterrupted)'
                write_json(STATUS, {
                    **status,
                    **stream.stats,
                    'stream_cadence': 'marathon' if refresh_hours <= 0 else f'vod-{refresh_hours}h',
                    'next_scheduled_refresh': next_ref_str,
                    'updated': now(),
                })
                stop.wait(1)

            if scheduled_rollover:
                stream.stop()
                status.update(last_error=None)
                stop.wait(7)
                continue

            if stream.proc.poll() is not None and desired() == mode and not stop.is_set():
                raise RuntimeError('ffmpeg exited: ' + (stream.errors[-1] if stream.errors else f'code {stream.proc.returncode}'))
        except Exception as exc:
            status.update(state='recovering', last_error=scrub(str(exc), secrets + ([token] if token else [])),
                          restarts=status['restarts'] + 1)
            wait_s = max(backoff, 6)
            log(f"problem: {status['last_error']} (retrying in {wait_s} s)")
            write_json(STATUS, {**status, 'updated': now()})
            stop.wait(wait_s)
            backoff = min(backoff * 2, 30)
        finally:
            if stream:
                stream.stop()
            elif token and ip:
                nvr_logout(ip, token)
    write_json(STATUS, {**status, 'state': 'stopped', 'updated': now()})


# ----- installation checks (read-only) and a local dry run ---------------------------------------
PREFLIGHT_REQUIRED_KEYS = ('nvr_mac', 'nvr_user', 'nvr_password', 'nvr_channel', 'nvr_stream',
                           'twitch_server', 'twitch_key')
PREFLIGHT_SECRET_KEYS = ('nvr_password', 'twitch_key')


def _home_relative(path):
    """Display form of a path that does not reveal the account name."""
    text = str(path)
    home = str(Path.home())
    return '~' + text[len(home):] if home and text.startswith(home) else text


def _is_placeholder(value):
    text = str(value)
    return (not text.strip()) or 'YOUR' in text.upper() or 'XXXX' in text.upper()


def _session_preflight(cfg, config_path):
    """M5 checks: session storage, its free space and the transcription model. Read-only."""
    out = []
    try:
        policy = box2_authority.AuthorityPolicy.from_config(cfg)
        settings = box2_control.session_settings(cfg)
        sdir = box2_control.Paths.from_home(Path(config_path).parent).sessions_dir(cfg)
        probe = sdir
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        writable = os.access(probe, os.W_OK)
        free = box2_control.disk_free_gb(sdir)
        status = 'FAIL' if not writable else ('WARN' if free < settings['min_free_gb_to_start'] else 'PASS')
        out.append((status, 'session-storage',
                    f"{_home_relative(sdir)} ({'exists' if sdir.exists() else 'created at first use'}) "
                    f"writable={writable} free={free:.1f} GB; a session needs {settings['min_free_gb_to_start']:g} GB "
                    f"to start and stops below {settings['stop_free_gb']:g} GB"))
        out.append(('INFO', 'session-policy',
                    f"private rehearsal {'on' if policy.private_rehearsal else 'OFF'} (max "
                    f"{policy.private_rehearsal_max_minutes} min); public capture "
                    f"{'on' if policy.public_session_capture else 'OFF'}; transcription "
                    f"{'on' if policy.session_transcription else 'OFF'}; source stream {settings['source_stream']}"))
        try:
            import box2_transcribe
        except ImportError:  # pragma: no cover
            from tools.jetson import box2_transcribe
        try:
            engine = box2_transcribe.engine_from_config(cfg)
        except box2_transcribe.TranscriptionUnavailable as exc:
            out.append(('WARN', 'session-asr', str(exc)))
            engine = None
        if engine is None:
            out.append(('INFO', 'session-asr', 'transcription engine switched off (sessions.asr_engine)'))
        elif policy.session_transcription:
            try:
                import faster_whisper  # noqa: F401
                present = engine.model_files_present()
                out.append(('PASS' if present else 'WARN', 'session-asr',
                            f"model {engine.model} {'found' if present else 'NOT found'} in "
                            f"{_home_relative(engine.model_dir)}" + ('' if present else
                            '; sessions are recorded but marked "transcript unavailable" until it is installed')))
            except Exception:
                out.append(('WARN', 'session-asr', 'faster-whisper not installed; sessions are recorded without '
                            'transcripts until it is'))
    except Exception as exc:
        out.append(('FAIL', 'session-storage', f'cannot check: {type(exc).__name__}: {exc}'))
    return out


def _standby_preflight(cfg, config_path):
    """Issue #11 V1: is the wall sign calibrated, and what standby shows if it is not. Read-only."""
    try:
        s = box2_standby.settings(cfg)
        store = box2_standby.CalibrationStore(Path(config_path).parent / 'standby')
        cal = store.current()
        preset = int(cfg.get('privacy_preset_id', 17))
        stage = int(cfg.get('stage_resting_preset_id', 16))
        candidate = int(cfg.get('standby_candidate_preset_id', 18))
        if stage in (preset, candidate):
            return [('FAIL', 'standby-sign', f'preset {stage} is both the stage and a standby preset '
                     f'(stage_resting_preset_id {stage}, privacy_preset_id {preset}, standby_candidate_preset_id '
                     f'{candidate}): standby would aim at the stage. Give each role its own preset')]
        if cal is None:
            shown = ('the deployed fixed crop while the camera stays where the Director placed it, unverified'
                     if s['uncalibrated'] == 'legacy' else 'the synthetic BOX 2 card')
            return [('WARN', 'standby-sign', f'not calibrated: standby shows {shown}. In standby, run '
                     '"box2-stream sign preview" then "box2-stream sign save" (OWNER_COMMANDS section 11)')]
        if cal.preset_id is not None and int(cal.preset_id) != preset:
            return [('WARN', 'standby-sign', f'calibration {cal.version} was saved on preset {cal.preset_id}, but '
                     f'standby uses preset {preset}: standby shows the synthetic BOX 2 card until a calibration is '
                     f'saved on preset {preset} (the old one is kept: "box2-stream sign list")')]
        ref_ok = store.reference(cal) is not None
        return [('PASS' if ref_ok else 'FAIL', 'standby-sign',
                 f"calibration {cal.version}{'' if ref_ok else ' has no readable reference image (sign restore or save)'}"
                 f"; focus correction {s['focus_correction']}")]
    except Exception as exc:
        return [('WARN', 'standby-sign', f'not checked: {type(exc).__name__}')]


def _gateway_preflight(cfg):
    """Issue #11 V2: which remote command sources are on, and configuration the gateway ignored. Read-only."""
    try:
        import box2_gateway
    except ImportError:  # pragma: no cover
        from tools.jetson import box2_gateway
    try:
        gcfg = box2_gateway.GatewayConfig.from_config(cfg)
    except Exception as exc:
        return [('WARN', 'gateway', f'not checked: {type(exc).__name__}')]
    on = [k for k, v in sorted(gcfg.sources.items()) if v['enabled']]
    out = [('INFO', 'gateway', 'remote command sources on: ' + (', '.join(on) if on else 'none (website, Twitch and '
            'agents cannot send commands; the CLI and console always can)'))]
    out += [('WARN', 'gateway-config', p) for p in gcfg.problems]
    return out


def _profiles_preflight(cfg):
    """Issue #11 Oration: the programming profiles the owner can choose, and configuration the catalog ignored.
    Read-only."""
    try:
        cat = box2_profiles.load_catalog(cfg)
    except Exception as exc:
        return [('WARN', 'profiles', f'not checked: {type(exc).__name__}')]
    on = [p for p in cat.ids() if cat.profiles[p].available]
    roles = ', '.join(f'{r}={n}' for r, n in sorted(cat.camera_roles.items())) or 'none (every program uses the stage preset)'
    out = [('INFO', 'profiles', f"{len(on)} available ({', '.join(on)}); default {cat.default}; camera roles: {roles}")]
    out += [('WARN', 'profiles-config', p) for p in cat.problems]
    return out


def _stage_preflight(cfg):
    """Issue #11 V5: which cue actuator the stage manager would use, and its bounds. Read-only; switches nothing."""
    s = box2_stage.settings(cfg)
    act = s['actuator']
    if act in ('fake', 'none'):
        detail = (f"{act}: no physical light or sound is switched (cues are recorded only). The physical spotlight "
                  "and chime are enabled by the owner after docs/runbooks/ISSUE11_PHYSICAL_VALIDATION.md")
        out = [('INFO', 'stage-cues', detail)]
    elif act == 'camera_spotlight':
        out = [('WARN', 'stage-cues', f"camera_spotlight (physical): brightness {s['brightness']}, pulse "
                f"{s['spot_pulse_s']:g} s every {s['spot_every_s']:g} s, wrap-up light at most {s['wrap_max_s']:g} s; "
                "confirm the validation procedure was signed off")]
    else:
        out = [('WARN', 'stage-cues', f"unknown actuator {act!r}: the fake actuator is used")]
    if s['chime'] == 'local':
        out.append(('WARN', 'stage-chime', f"local chime on {s['chime_device'] or 'the default audio output'}, "
                    f"volume {s['chime_volume']} of 100 (capped at 60), at most {s['chime_max']} per set"))
    return out


def preflight_checks(config_path=None, code_dir=None):
    """Read-only checks of this installation. Returns [(PASS|WARN|FAIL|INFO, name, detail)].

    Never contacts the NVR, the cameras, Twitch, Spotify or any network host, never opens a
    microphone, never writes a file, and never prints a credential.
    """
    config_path = Path(config_path or CONFIG)
    code_dir = Path(code_dir or CODE_DIR)
    out = []
    add = lambda status, name, detail: out.append((status, name, detail))

    vi = sys.version_info
    add('PASS' if vi >= (3, 10) else 'FAIL', 'python', f'{vi.major}.{vi.minor}.{vi.micro} (need >= 3.10)')
    try:
        import numpy as _np
        add('PASS', 'numpy', _np.__version__)
    except Exception as exc:
        add('FAIL', 'numpy', f'not importable: {type(exc).__name__}')
    try:
        import cv2 as _cv2
        major = int(_cv2.__version__.split('.')[0])
        ok = major == 4 and hasattr(_cv2, 'CascadeClassifier')
        add('PASS' if ok else 'FAIL', 'opencv', f'{_cv2.__version__} (need 4.x with CascadeClassifier)')
    except Exception as exc:
        add('FAIL', 'opencv', f'not importable: {type(exc).__name__}')
    add('PASS' if HAS_PIL else 'FAIL', 'pillow', 'importable' if HAS_PIL else 'not importable')
    add('PASS' if STAGE_DIRECTOR_AVAILABLE else 'FAIL', 'stage_director',
        f'package at {_home_relative(STAGE_DIR)}' if STAGE_DIRECTOR_AVAILABLE else
        f'not importable from {_home_relative(STAGE_DIR)} (re-run install_service.sh)')
    for opt, why in (('faster_whisper', 'live captions'), ('chess', 'ChessHeat standby card')):
        try:
            __import__(opt)
            add('PASS', f'optional:{opt}', 'importable')
        except Exception:
            add('WARN', f'optional:{opt}', f'not installed; {why} disabled')

    for name, path in (('ffmpeg', FFMPEG), ('ffprobe', FFPROBE)):
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            add('FAIL', name, f'not found ({path})')
            continue
        try:
            ver = subprocess.run([path, '-hide_banner', '-version'], capture_output=True, text=True,
                                 timeout=10).stdout.splitlines()
            add('PASS', name, ver[0] if ver else path)
        except Exception as exc:
            add('FAIL', name, f'does not run: {type(exc).__name__}')
    if os.path.isfile(FFMPEG):
        try:
            muxers = subprocess.run([FFMPEG, '-hide_banner', '-muxers'], capture_output=True, text=True, timeout=10).stdout
            encoders = subprocess.run([FFMPEG, '-hide_banner', '-encoders'], capture_output=True, text=True, timeout=10).stdout
            need = {'tee muxer': re.search(r'\btee\b', muxers), 'flv muxer': re.search(r'\bflv\b', muxers),
                    'segment muxer': re.search(r'\bsegment\b', muxers),
                    'libx264 encoder': 'libx264' in encoders, 'aac encoder': re.search(r'\baac\b', encoders)}
            missing = [k for k, v in need.items() if not v]
            add('FAIL' if missing else 'PASS', 'ffmpeg-features', ('missing: ' + ', '.join(missing)) if missing
                else 'tee, flv, segment, libx264, aac')
        except Exception as exc:
            add('WARN', 'ffmpeg-features', f'not checked: {type(exc).__name__}')

    cascade = '/usr/share/opencv4/haarcascades/haarcascade_frontalface_default.xml'
    if not os.path.exists(cascade):
        try:
            cascade = cv2.data.haarcascades + 'haarcascade_frontalface_default.xml'
        except Exception:
            cascade = ''
    add('PASS' if cascade and os.path.exists(cascade) else 'FAIL', 'face-cascade',
        'found' if cascade and os.path.exists(cascade) else 'haarcascade_frontalface_default.xml missing')

    cfg = {}
    if not config_path.exists():
        add('FAIL', 'config.json', f'missing at {_home_relative(config_path)} (copy config.json.example, chmod 600)')
    else:
        try:
            cfg = json.loads(config_path.read_text())
            if not isinstance(cfg, dict):
                raise ValueError('not a JSON object')
            add('PASS', 'config.json', 'valid JSON')
        except (OSError, ValueError) as exc:
            add('FAIL', 'config.json', f'unreadable: {type(exc).__name__}')
            cfg = {}
        try:
            mode = config_path.stat().st_mode & 0o777
            add('WARN' if mode & 0o077 else 'PASS', 'config.json-permissions',
                f'{mode:03o}' + (' (readable by other accounts; run chmod 600)' if mode & 0o077 else ''))
        except OSError:
            pass
    if cfg:
        missing = [k for k in PREFLIGHT_REQUIRED_KEYS if k not in cfg]
        placeholders = [k for k in PREFLIGHT_REQUIRED_KEYS if k in cfg and _is_placeholder(cfg[k])]
        if missing or placeholders:
            add('FAIL', 'config-keys', '; '.join(filter(None, [
                ('missing ' + ', '.join(missing)) if missing else '',
                ('placeholder/empty ' + ', '.join(placeholders)) if placeholders else ''])))
        else:
            add('PASS', 'config-keys', 'all required keys set (values not shown)')
        if str(cfg.get('twitch_server', '')).startswith('rtmp://') is False and 'twitch_server' in cfg:
            add('WARN', 'twitch_server', 'does not start with rtmp://')

    for name, path, required in (('ticker.json', TICKER_FILE, False), ('jokes.json', JOKES_FILE, False),
                                 ('state.json', STATE, False)):
        if not path.exists():
            add('WARN' if name != 'state.json' else 'INFO', name, 'absent (defaults apply)')
            continue
        try:
            data = json.loads(path.read_text())
            add('PASS', name, 'valid JSON')
            if name == 'state.json' and isinstance(data, dict):
                add('INFO', 'desired', f"desired={data.get('desired', 'off')} view={data.get('view', 'auto')}")
        except (OSError, ValueError) as exc:
            add('FAIL', name, f'invalid: {type(exc).__name__}')

    try:
        sched = box2_authority.ShowSchedule.from_config(cfg)
        sched.next_window(datetime.now(timezone.utc))
        add('PASS', 'show-schedule', sched.describe())
    except Exception as exc:
        add('FAIL', 'show-schedule', f'invalid show_schedule: {type(exc).__name__}: {exc}')
    try:
        decision, auths, _, policy = current_decision(cfg=cfg)
        add('INFO', 'operating-mode', f'{decision.mode.value} ({decision.reason}); room video '
            f"{'on' if auths.room_video else 'off'}, room audio {'on' if auths.room_audio else 'off'}, "
            f"parking lot {'on' if auths.exterior_camera else 'off'}; nightly live stage "
            f"{'on' if policy.nightly_live_stage else 'OFF'}")
    except Exception as exc:
        add('FAIL', 'operating-mode', f'cannot resolve: {type(exc).__name__}: {exc}')
    for item in box2_authority.privacy_weakening_settings(cfg):
        add('WARN', 'privacy-setting', f"{item['key']}={item['value']}: {item['effect']}")
    ignored = box2_authority.ignored_ticker_privacy_keys(_read_json(TICKER_FILE))
    if ignored:
        add('WARN', 'ticker-privacy-keys', f"ticker.json audio_mixer {', '.join(ignored)} are ignored now; "
            'set them in config.json')
    audit_path = Path(cfg.get('audit_log', str(AUDIT_FILE)))
    audit_dir = audit_path.parent
    add('PASS' if os.access(audit_dir if audit_dir.exists() else audit_dir.parent, os.W_OK) else 'FAIL',
        'audit-log', f'{_home_relative(audit_path)}' + (' (exists)' if audit_path.exists() else ' (created at start)'))

    clip_base = Path(cfg.get('clip_dir', str(DEFAULT_CLIP_BASE)))
    if clip_base.exists():
        writable = os.access(clip_base, os.W_OK)
        try:
            free_gb = shutil.disk_usage(clip_base).free / 1e9
        except OSError:
            free_gb = -1
        status = 'FAIL' if not writable else ('WARN' if 0 <= free_gb < 20 else 'PASS')
        add(status, 'clip-storage', f'{_home_relative(clip_base)} writable={writable} free={free_gb:.1f} GB')
    else:
        add('WARN', 'clip-storage', f'{_home_relative(clip_base)} absent (created at start; check the SSD is mounted)')
    music_dir = Path(cfg.get('music_dir', str(DEFAULT_MUSIC_DIR)))
    n_tracks = len([q for q in music_dir.iterdir() if q.suffix.lower() in AUDIO_EXTS]) if music_dir.is_dir() else 0
    add('PASS' if n_tracks else 'WARN', 'music-library', f'{n_tracks} local tracks in {_home_relative(music_dir)}')
    for status, name, detail in _session_preflight(cfg, config_path):
        add(status, name, detail)
    for status, name, detail in _standby_preflight(cfg, config_path):
        add(status, name, detail)
    for status, name, detail in _gateway_preflight(cfg):
        add(status, name, detail)
    for status, name, detail in _stage_preflight(cfg):
        add(status, name, detail)
    for status, name, detail in _profiles_preflight(cfg):
        add(status, name, detail)

    provenance = code_dir / 'INSTALLED_FROM.txt'
    if provenance.exists():
        drift = []
        checked = 0
        for line in provenance.read_text().splitlines():
            if not line.strip() or line.startswith('#'):
                continue
            digest, _, rel = line.partition('  ')
            local = code_dir / (rel[len('tools/jetson/'):] if rel.startswith('tools/jetson/') else rel)
            checked += 1
            try:
                import hashlib
                if hashlib.sha256(local.read_bytes()).hexdigest() != digest.strip():
                    drift.append(rel)
            except OSError:
                drift.append(rel + ' (missing)')
        add('WARN' if drift else 'PASS', 'installed-files',
            (f'{len(drift)} of {checked} differ from INSTALLED_FROM.txt: ' + ', '.join(drift[:6])) if drift
            else f'{checked} files match INSTALLED_FROM.txt')
    else:
        add('INFO', 'installed-files', 'no INSTALLED_FROM.txt (not installed by install_service.sh)')
    return out


def run_camera_probe(args, cfg, transport=None):
    """``box2-stream camera-probe``: read-only Get* commands to the NVR (box2_camera_probe.READ_ONLY), redacted.

    ``transport`` (tests) replaces the NVR: a function (cmd, body) -> reply. The live path finds the NVR by its
    MAC, opens one API session, sends only allow-listed reads and logs out. Nothing moves or switches.
    """
    try:
        import box2_camera_probe as probe
    except ImportError:  # pragma: no cover
        from tools.jetson import box2_camera_probe as probe
    out_path = _parse_flag(args, '--out')
    if out_path and Path(out_path).exists():
        print(f'Refused: {out_path} exists; choose another file.', file=sys.stderr)
        return 2
    previous = None
    compare_path = _parse_flag(args, '--compare')
    if compare_path:
        try:
            previous = json.loads(Path(compare_path).read_text())
            if not isinstance(previous, dict):
                raise ValueError('not a JSON object')
        except (OSError, ValueError) as exc:
            print(f'Refused: {compare_path} is not an earlier "camera-probe --json" report ({type(exc).__name__}).',
                  file=sys.stderr)
            return 2
    channel = int(cfg.get('nvr_channel', 0))
    ip = token = None
    if transport is None:
        missing = [k for k in ('nvr_mac', 'nvr_user', 'nvr_password') if _is_placeholder(cfg.get(k, ''))]
        if missing:
            print(f"Refused: config.json has no {', '.join(missing)}.", file=sys.stderr)
            return 2
        last = _read_json(STATUS).get('nvr_ip') if STATUS.exists() else None
        ip = find_nvr(cfg['nvr_mac'], last)
        if not ip:
            print('NOT RUN: the NVR was not found on this network (it answers by its MAC address).', file=sys.stderr)
            return 3
        try:
            token = nvr_login(ip, cfg)
        except Exception as exc:
            print(f'NOT RUN: NVR login failed ({type(exc).__name__}).', file=sys.stderr)
            return 3

        def transport(cmd, body):
            probe.guard(cmd)
            return nvr_call(ip, f'cmd={cmd}&token={token}', body, timeout=6)
    try:
        # The service recalls presets with nvr_goto_preset's default channel (0): row C16 compares it with
        # nvr_channel. The standby candidate (Issue #11 owner comment, 2026-12-05) is reported, never used.
        report = probe.run(transport, channel=channel, user=str(cfg.get('nvr_user', '')),
                           privacy_preset=int(cfg.get('privacy_preset_id', 17)),
                           stage_preset=int(cfg.get('stage_resting_preset_id', 16)),
                           candidate_preset=int(cfg.get('standby_candidate_preset_id', 18)),
                           show_names='--show-names' in args, previous=previous,
                           recall_channel=PRESET_RECALL_CHANNEL)
    finally:
        if ip and token:
            nvr_logout(ip, token)
    secrets = [str(cfg.get(k)) for k in ('nvr_user', 'nvr_password', 'nvr_mac', 'twitch_key') if cfg.get(k)]
    if ip:
        secrets.append(ip)
    if '--json' in args:
        text = json.dumps({k: v for k, v in report.items() if k != 'raw' or '--raw' in args}, indent=1)
    else:
        text = probe.render(report)
        if '--raw' in args:
            text += '\n```json\n' + json.dumps(report['raw'], indent=1) + '\n```\n'
    text = scrub(text, secrets)
    _audit_command('camera-probe', channel=channel, found=[r['id'] for r in report['summary'] if r['status'] == 'FOUND'])
    if out_path:
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as fh:
            fh.write(text)
        print(f'Written to {out_path} (mode 600).')
    else:
        print(text)
    return 0


def run_preflight(args):
    results = preflight_checks()
    if '--json' in args:
        print(json.dumps([{'status': s, 'check': n, 'detail': d} for s, n, d in results], indent=2))
    else:
        for status, name, detail in results:
            print(f'{status:<5} {name:<24} {detail}')
    failed = [n for s, n, _ in results if s == 'FAIL']
    if '--json' not in args:
        print(f"\npreflight: {'FAIL (' + ', '.join(failed) + ')' if failed else 'PASS'} (read-only; nothing was changed)")
    return 1 if failed else 0


DRY_RUN_DISABLE = {
    # Never reach production devices or services from a dry run.
    'radio_control_enabled': False,   # Spotify Connect speaker, MPRIS players, PipeWire DJ bus
    'stage_mic_enabled': False,       # USB stage receiver or NVR microphone
    'chessheat_enabled': False,       # local Stockfish worker (CPU)
    'live_captions_enabled': False,   # faster-whisper model (download and CPU)
}
DRY_RUN_DROP_KEYS = ('nvr_mac', 'nvr_user', 'nvr_password', 'twitch_key', 'twitch_server')


def _parse_flag(args, name, default=None, cast=str):
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            return cast(args[i + 1])
    return default


def run_dry_run(args):
    """Parent: build an isolated BOX2_HOME with a synthetic source and re-run this script inside it."""
    seconds = max(5.0, min(600.0, _parse_flag(args, '--seconds', 20.0, float)))
    view = _parse_flag(args, '--view', None)
    if view not in (None, 'stage', 'privacy', 'private', 'private-rehearsal'):
        sys.exit('--view must be stage, privacy (standby), private or private-rehearsal')
    work = Path(tempfile.mkdtemp(prefix='box2-dryrun-'))
    os.chmod(work, 0o700)
    base_cfg = _read_json_file(CONFIG) or _read_json_file(CODE_DIR / 'config.json.example')
    cfg = {k: v for k, v in base_cfg.items() if k not in DRY_RUN_DROP_KEYS}
    cfg.update(DRY_RUN_DISABLE)
    cfg.update(stream_mode='director', clip_dir=str(work / 'clips'), clip_segment_wrap=64, source_pace_fps=10)
    # Sessions recorded by a private-rehearsal dry run stay in the throw-away folder; no transcription.
    sessions_cfg = cfg.get('sessions') if isinstance(cfg.get('sessions'), dict) else {}
    cfg['sessions'] = dict(sessions_cfg, dir=str(work / 'sessions'), asr_engine='none', min_free_gb_to_start=0,
                           stop_free_gb=0, segment_seconds=4)
    for key, default in (('music_dir', DEFAULT_MUSIC_DIR), ('ads_dir', DEFAULT_ADS_DIR),
                         ('stage_beds_dir', DEFAULT_STAGE_BEDS_DIR)):
        # Local media is read, never written; a folder that does not exist is not created outside `work`.
        if not Path(cfg.get(key, str(default))).is_dir():
            cfg[key] = str(work / 'media' / key)
    write_json(work / 'config.json', cfg)
    for name in ('ticker.json', 'jokes.json'):
        src = HOME / name
        data = _read_json_file(src) if src.exists() else None
        if data is not None:
            if name == 'ticker.json':
                data.setdefault('live_captions', {})
                if isinstance(data['live_captions'], dict):
                    data['live_captions']['enabled'] = False
            write_json(work / name, data)
    state = dict(read_state())
    state['desired'] = 'on'
    state['captions'] = {'enabled': False}
    state.pop('private', None)
    if view == 'stage':
        state.update(view='stage', view_until=None)
    elif view == 'privacy':
        state.update(view='privacy', view_until=None)
    elif view == 'private':
        state.update(view='privacy', private=True, view_until=None)
    elif view == 'private-rehearsal':
        started = time.time()
        state.update(view='privacy', private=True, view_until=None, private_rehearsal={
            'session_id': box2_sessions.new_session_id(box2_sessions.KIND_PRIVATE_REHEARSAL, started),
            'started_epoch': started, 'until_epoch': started + seconds + 300, 'subject': 'owner', 'consent_ref': '', 'authorized_by': 'dry-run', 'origin': 'dry-run'})
    state = {k: v for k, v in state.items() if v is not None}
    write_json(work / 'state.json', state)

    source = work / 'synthetic_source.mp4'
    gen = subprocess.run(
        [FFMPEG, '-hide_banner', '-loglevel', 'error', '-nostdin',
         '-f', 'lavfi', '-i', f'testsrc2=size=1280x720:rate=10:duration={seconds + 15:.0f}',
         '-f', 'lavfi', '-i', f'sine=frequency=330:sample_rate=48000:duration={seconds + 15:.0f}',
         '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-g', '20',
         '-c:a', 'aac', '-shortest', '-y', str(source)],
        capture_output=True, text=True, timeout=120)
    if gen.returncode != 0:
        sys.exit(f'dry-run: could not generate the synthetic source: {gen.stderr.strip()[-300:]}')

    env = dict(os.environ, BOX2_HOME=str(work), BOX2_DRY_RUN='1')
    child = subprocess.run([sys.executable, str(Path(__file__).resolve()), 'dry-run-child',
                            '--seconds', str(seconds), '--work', str(work)], env=env)
    report_path = work / 'dry_run_report.json'
    report = _read_json_file(report_path) or {'result': 'FAIL', 'reason': f'child exited {child.returncode}'}
    keep = '--keep' in args
    report['work_dir'] = _home_relative(work) if keep else 'removed (use --keep to inspect)'
    if not keep:
        shutil.rmtree(work, ignore_errors=True)
    print(json.dumps(report, indent=2))
    return 0 if report.get('result') == 'PASS' else 1


def _read_json_file(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def run_dry_run_child(args):
    """Child: run DirectorStream on the synthetic source into a local FLV file and the local ring."""
    seconds = float(_parse_flag(args, '--seconds', 20.0, float))
    work = Path(_parse_flag(args, '--work', ''))
    if os.environ.get('BOX2_DRY_RUN') != '1' or not work.is_dir() or HOME.resolve() != work.resolve():
        sys.exit('dry-run-child is internal; run "box2_stream.py dry-run"')
    cfg = json.loads(CONFIG.read_text())
    for key, val in DRY_RUN_DISABLE.items():
        if cfg.get(key) != val:
            sys.exit(f'dry-run safety check failed: {key} is not {val}')
    source = str(work / 'synthetic_source.mp4')
    target = str(work / 'dry_run_output.flv')
    if '://' in target or not STAGE_DIRECTOR_AVAILABLE:
        sys.exit('dry-run: stage_director unavailable or non-local target')
    report = {'result': 'FAIL', 'seconds_requested': seconds, 'network': 'none (local files only)',
              'disabled': sorted(DRY_RUN_DISABLE)}
    stream = capture = None
    t0 = time.monotonic()
    try:
        if read_state().get('private_rehearsal'):
            # M5: the session recorder runs beside the broadcast on the same synthetic "camera".
            import box2_capture
            capture = box2_capture.CaptureController(PATHS, lambda: source, cfg=cfg, realtime_source=True,
                                                     loop_source=True, transcribe_launcher=lambda sid: None, log=log)
            capture.start()
        stream = DirectorStream(source, target, [], cfg, cam2_url=None, ip=None, token=None)
        views = set()
        while time.monotonic() - t0 < seconds:
            if stream.proc.poll() is not None:
                report['reason'] = 'encoder exited early: ' + (stream.errors[-1] if stream.errors else str(stream.proc.returncode))
                break
            views.add(stream.stats.get('view'))
            time.sleep(0.5)
        report['views_seen'] = sorted(v for v in views if v)
        report['operating_mode'] = stream.stats.get('operating_mode')
        report['room_camera_opens'] = stream.cam_reader.open_count
        report['room_microphone_opens'] = stream.audio_mixer.mic_open_count
        report['encoder_frames'] = stream.stats.get('frame', 0)
    except Exception as exc:
        report['reason'] = f'{type(exc).__name__}: {exc}'
    finally:
        if stream is not None:
            stream.stop()
        if capture is not None:
            s = capture.close_active('dry run ended')
            capture.stop('dry run ended')
            if s is not None:
                summary = capture.store.summary(s)
                report['session'] = {'kind': s['kind'], 'state': s['state'], 'segments': summary['segments'],
                                     'recorded_s': summary['recorded_s'], 'interrupted': bool(s['interrupted']),
                                     'recorder_starts': capture.recorder_starts}
            else:
                report['session'] = {'state': 'not started', 'error': capture.last_error}
    report['elapsed_s'] = round(time.monotonic() - t0, 1)
    if Path(target).exists():
        probe = subprocess.run([FFPROBE, '-v', 'error', '-show_entries', 'stream=codec_type,codec_name,width,height',
                                '-show_entries', 'format=duration', '-of', 'json', target],
                               capture_output=True, text=True, timeout=60)
        try:
            info = json.loads(probe.stdout or '{}')
        except ValueError:
            info = {}
        streams = info.get('streams', [])
        duration = float(info.get('format', {}).get('duration') or 0.0)
        report['output'] = {
            'bytes': Path(target).stat().st_size,
            'duration_s': round(duration, 2),
            'streams': [{k: s_.get(k) for k in ('codec_type', 'codec_name', 'width', 'height') if s_.get(k)} for s_ in streams],
        }
        ring = sorted((work / 'clips' / 'ring').glob('seg_*.ts'))
        report['ring_segments'] = len(ring)
        has_v = any(s_.get('codec_type') == 'video' for s_ in streams)
        has_a = any(s_.get('codec_type') == 'audio' for s_ in streams)
        if has_v and has_a and duration >= 0.5 * seconds and 'reason' not in report:
            report['result'] = 'PASS'
        elif 'reason' not in report:
            report['reason'] = f'output video={has_v} audio={has_a} duration={duration:.1f}s'
    elif 'reason' not in report:
        report['reason'] = 'no output file'
    sess = report.get('session')
    if report['result'] == 'PASS' and sess is not None:
        # Private rehearsal: the recorder captured locally while the broadcast stayed on house programming.
        problems = []
        if sess.get('state') != 'finished' or not sess.get('segments'):
            problems.append(f"session {sess.get('state')} with {sess.get('segments', 0)} segments")
        if report.get('room_camera_opens') or report.get('room_microphone_opens'):
            problems.append('the broadcast opened a room camera or microphone during a private rehearsal')
        if report.get('operating_mode') != 'private_rehearsal':
            problems.append(f"broadcast reported mode {report.get('operating_mode')}")
        if problems:
            report['result'], report['reason'] = 'FAIL', '; '.join(problems)
    write_json(work / 'dry_run_report.json', report)
    return 0 if report['result'] == 'PASS' else 1


def _handle_music_cli(args):
    st = read_state()
    m_cfg = dict(st.get('music', {})) if isinstance(st.get('music'), dict) else {}
    sub = args[0].lower() if args else 'status'

    if sub in ('on', 'play', 'start'):
        m_cfg['mode'] = 'on'
        update_state(music=m_cfg)
        print(f"Music ON (playing from {DEFAULT_MUSIC_DIR} with automatic voice & stage ducking).")
    elif sub in ('off', 'stop', 'mute'):
        m_cfg['mode'] = 'off'
        update_state(music=m_cfg)
        print("Music OFF (smooth fade out; stage mic stays live).")
    elif sub == 'auto':
        m_cfg['mode'] = 'auto'
        update_state(music=m_cfg)
        print("Music AUTO (plays 24/7 in standby — prioritizing YurrMom.Com Spotify to cover room dead air — and auto-ducks during 9PM-2AM stage sets; quiet only during rehearsal).")
    elif sub in ('next', 'skip'):
        m_cfg['skip_seq'] = int(m_cfg.get('skip_seq', 0)) + 1
        update_state(music=m_cfg)
        print("Skipping to next track in playlist.")
    elif sub in ('undertone', 'bed', 'walkup'):
        m_cfg['onstage_mode'] = sub
        update_state(music=m_cfg)
        desc = {
            'undertone': "live Spotify / YurrMom.Com songs stay audible underneath comedian (0.18 gain, 0.11 + vocal-pocket EQ when speaking)",
            'bed': "crossfades into instrumental Stage Groove bed during onstage sets",
            'walkup': "8-second walk-up intro when taking stage, then fades to 0.0 for dry set",
        }[sub]
        print(f"Onstage music mix mode set to '{sub}': {desc}.")
    elif sub in ('onstage-vol', 'undertone-vol') and len(args) >= 2:
        vol = max(0.0, min(1.0, float(args[1])))
        m_cfg['onstage_volume'] = vol
        m_cfg['onstage_speech_volume'] = round(vol * 0.62, 3)
        update_state(music=m_cfg)
        print(f"Onstage undertone volume set to {vol:.2f} (tucks to {m_cfg['onstage_speech_volume']:.2f} during speech).")
    elif sub in ('vol', 'volume') and len(args) >= 2:
        vol = max(0.0, min(1.0, float(args[1])))
        m_cfg['idle_volume'] = vol
        update_state(music=m_cfg)
        print(f"Idle music volume set to {vol:.2f} (auto-ducks when speaking/onstage).")
    else:
        tracks = sorted([p.name for p in DEFAULT_MUSIC_DIR.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS]) if DEFAULT_MUSIC_DIR.exists() else []
        ads = sorted([p.name for p in DEFAULT_ADS_DIR.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS]) if DEFAULT_ADS_DIR.exists() else []
        print(json.dumps({
            "music_state": m_cfg,
            "dj_state": st.get("dj", {}),
            "music_dir": str(DEFAULT_MUSIC_DIR),
            "tracks_available": tracks,
            "ads_dir": str(DEFAULT_ADS_DIR),
            "ads_available": ads,
        }, indent=2))


def _handle_dj_cli(args):
    st = read_state()
    dj_cfg = dict(st.get('dj', {})) if isinstance(st.get('dj'), dict) else {}
    sub = args[0].lower() if args else 'status'

    if sub in ('launch', 'open', 'browsers'):
        target = args[1].lower() if len(args) >= 2 else 'both'
        launched = box2_radio.launch_dj_browsers(target=target)
        print(json.dumps({
            "pipewire_sink": box2_radio.DJ_BUS_SINK,
            "browsers": launched,
            "note": "Sign into Suno & Spotify Free once on the Jetson desktop and hit Play; BOX 2 auto-rotates & swaps ads with /mnt/ssd/media/box2-ads/.",
        }, indent=2))
    elif sub == 'rotate':
        if len(args) >= 2:
            dj_cfg['suno_tracks'] = max(1, int(args[1]))
        if len(args) >= 3:
            dj_cfg['spotify_tracks'] = max(1, int(args[2]))
        dj_cfg['mode'] = 'rotate'
        update_state(dj=dj_cfg)
        sn = dj_cfg.get('suno_tracks', 3)
        sp = dj_cfg.get('spotify_tracks', 3)
        print(f"DJ Rotation ON: Alternating {sn} Suno Discover songs -> {sp} YurrMom.Com Spotify songs (Spotify ads auto-swapped with {DEFAULT_ADS_DIR}).")
    elif sub in ('suno', 'spotify', 'house', 'beds'):
        dj_cfg['mode'] = sub
        update_state(dj=dj_cfg)
        print(f"DJ source pinned to '{sub}'.")
    elif sub in ('ad-every', 'ads-every', 'ad-schedule') and len(args) >= 2:
        raw_v = str(args[1]).strip().lower()
        mins = 0.0 if raw_v in ('0', 'off', 'none', 'disable', 'disabled') else max(1.0, float(raw_v))
        dj_cfg['ad_interval_minutes'] = mins
        update_state(dj=dj_cfg)
        if mins <= 0.0:
            print("Scheduled house ads OFF (only manual `dj ad-now` or ad-shield swaps will play).")
        else:
            print(f"Scheduled house ads ON: 1 promo from {DEFAULT_ADS_DIR} every {mins:g} min (auto-deferred if a comedian is on stage).")
    elif sub in ('ad-now', 'run-ad', 'play-ad'):
        dj_cfg['ad_now_seq'] = int(dj_cfg.get('ad_now_seq', 0)) + 1
        update_state(dj=dj_cfg)
        print(f"Queued immediate house promo spot from {DEFAULT_ADS_DIR}!")
    elif sub in ('test-ad', 'ad-test'):
        secs = float(args[1]) if len(args) >= 2 else 15.0
        dj_cfg['test_ad_until_epoch'] = round(time.time() + max(3.0, secs), 2)
        update_state(dj=dj_cfg)
        print(f"Simulating {int(secs)}s ad-break takeover: playing {DEFAULT_ADS_DIR} over Twitch stream while muting DJ bus!")
    elif sub == 'skip-ad':
        dj_cfg['ad_skip_seq'] = int(dj_cfg.get('ad_skip_seq', 0)) + 1
        update_state(dj=dj_cfg)
        print("Skipped current promo spot in box2-ads.")
    else:
        ctrl = box2_radio.MprisRadioController()
        players = ctrl.list_players()
        ls_ready, _ = box2_radio.poll_librespot_status()
        ads = sorted([p.name for p in DEFAULT_ADS_DIR.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS]) if DEFAULT_ADS_DIR.exists() else []
        print(json.dumps({
            "dj_config": dj_cfg,
            "pipewire_bus_ready": box2_radio.ensure_pipewire_dj_bus(),
            "spotify_connect_speaker": {
                "device_name": "BOX 2 Stream",
                "daemon_listening": ls_ready,
                "how_to_connect": "Open Spotify on your phone or Mac -> Devices icon -> select 'BOX 2 Stream'",
            },
            "spotify_artist_url": box2_radio.SPOTIFY_ARTIST_URL,
            "suno_discover_url": box2_radio.SUNO_DISCOVER_URL,
            "detected_mpris_players": {
                role: {
                    "bus_name": p.bus_name,
                    "status": p.playback_status,
                    "title": p.title,
                    "artist": p.artist,
                    "pid": p.pid,
                }
                for role, p in players.items()
            },
            "ads_dir": str(DEFAULT_ADS_DIR),
            "ads_available": ads,
        }, indent=2))


def _handle_joke_cli(args):
    sub = args[0].lower() if args else 'list'
    cur = load_jokes_data(JOKES_FILE)
    jokes = list(cur.get('jokes', []))

    if sub == 'add' and len(args) >= 2:
        new_joke = " ".join(args[1:]).strip()
        if new_joke:
            jokes.insert(0, new_joke)
            cur['jokes'] = jokes
            write_json(JOKES_FILE, cur)
            print(f"Added joke #1 (now live on stream & ticker within 2s): {new_joke}")
    elif sub in ('remove', 'rm', 'del') and len(args) >= 2:
        idx = int(args[1]) - 1
        if 0 <= idx < len(jokes):
            removed = jokes.pop(idx)
            cur['jokes'] = jokes
            write_json(JOKES_FILE, cur)
            print(f"Removed joke #{idx + 1}: {removed}")
        else:
            print(f"Invalid joke index {idx + 1} (1..{len(jokes)}).")
    else:
        print(json.dumps({
            "jokes_file": str(JOKES_FILE),
            "seasonal_greeting": cur.get("seasonal_greeting", ""),
            "count": len(jokes),
            "jokes": [f"{i + 1}. {j}" for i, j in enumerate(jokes)],
        }, indent=2))


def _handle_captions_cli(args):
    st = read_state()
    cc = dict(st.get('captions', {})) if isinstance(st.get('captions'), dict) else {}
    sub = args[0].lower() if args else 'status'
    if sub in ('on', 'enable', 'start'):
        cc['enabled'] = True
        update_state(captions=cc)
        print("Live onstage stand-up captions ON (bottom-center punchy overlay + automatic .srt export on clips).")
    elif sub in ('off', 'disable', 'stop'):
        cc['enabled'] = False
        update_state(captions=cc)
        print("Live onstage stand-up captions OFF (hot-reloaded with zero stream drop).")
    elif sub == 'transcribe' and len(args) >= 2:
        src_mp4 = Path(args[1]).expanduser()
        srt_p = box2_captions.transcribe_media_to_srt(src_mp4, ffmpeg_bin=FFMPEG)
        if srt_p is None:
            raise SystemExit(f"Could not transcribe {src_mp4} (check file path and faster-whisper installation).")
        print(json.dumps({"mp4": str(src_mp4), "srt": str(srt_p), "bytes": srt_p.stat().st_size}, indent=2))
    else:
        live_st = {}
        if STATUS.exists():
            try:
                live_st = json.loads(STATUS.read_text())
            except Exception:
                pass
        print(json.dumps({
            "captions_enabled": cc.get("enabled", True),
            "captions_engine": live_st.get("captions_engine", "ready"),
            "last_caption": live_st.get("last_caption", ""),
            "captions_log": str(DEFAULT_CLIP_BASE / "captions.jsonl"),
        }, indent=2))


def render_presentation_preview(p, out_w=1280, out_h=720, caption_font=None, caption_margin=None):
    """A still of what the overlays draw for a presentation plan (owner preview; nothing goes on air).

    The caption band is outlined so the owner can see that the lower third never covers captions."""
    scale = out_h / 720.0
    top_h = int(round(110 * scale))
    frame = np.full((out_h, out_w, 3), 38, np.uint8)
    ticker = TickerOverlay(top_h=top_h)
    ticker.set_plan(p)
    if p.phase == box2_presentation.HOUSE:
        cd = ShowtimeCountdownOverlay(base_w=out_w, base_h=out_h)
        cd.theme_override, cd.target_epoch = p.theme, p.countdown_epoch
        cd.draw(frame, standby_mode=True, top_matte_h=top_h)
    font = caption_font or int(round(38 * scale))
    margin = caption_margin if caption_margin is not None else int(round(28 * scale))
    band = box2_presentation.caption_band(out_w, out_h, font, margin)
    if p.phase != box2_presentation.HOUSE:
        cv2.rectangle(frame, band[:2], band[2:], (90, 90, 90), 1)
        cv2.putText(frame, "captions", (band[0] + 8, band[3] - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5 * scale,
                    (120, 120, 120), 1, cv2.LINE_AA)
    rect = box2_presentation.lower_third_rect(out_w, out_h, top_h, band)
    box2_presentation.LowerThird().draw(frame, p.lower_third, rect)
    ticker.draw(frame, standby_mode=(p.phase == box2_presentation.HOUSE))
    return frame



def render_layout_preview(plan, content=None, base_kind="sign", out_w=1280, out_h=720, extra_rows=(),
                          exterior=None):
    """A still of a composition with its ticker (owner preview; nothing goes on air). The room is a labelled
    synthetic stand-in ("sign", "private" or "stage"): no camera pixel is read."""
    scale = out_h / 720.0
    top_h = int(round(110 * scale))
    base = box2_layouts.synthetic_canvas(base_kind, out_w, out_h, top_h)
    frame = base.copy()
    if content is not None and content.available and content.exterior == "base" and exterior is not None:
        pw, ph = int(300 * scale), int(169 * scale)  # where the parking-lot PIP sits on the house canvas
        frame[int(495 * scale):int(495 * scale) + ph, int(26 * scale):int(26 * scale) + pw] = cv2.resize(
            exterior, (pw, ph), interpolation=cv2.INTER_AREA)
    if content is not None and content.available:
        frame = box2_layouts.Composer(out_w, out_h, top_h).render(
            frame, content, extra_rows, exterior if content.exterior == "inset" else None)
        frame = frame.copy()
    ticker = TickerOverlay(top_h=top_h)
    ticker.set_plan(plan)
    house = plan.phase == box2_presentation.HOUSE
    if house and (content is None or not content.available or content.composition == box2_layouts.HOUSE_SIGN):
        cd = ShowtimeCountdownOverlay(base_w=out_w, base_h=out_h)
        cd.theme_override, cd.target_epoch = plan.theme, plan.countdown_epoch
        cd.draw(frame, standby_mode=True, top_matte_h=top_h)
    if plan.phase == box2_presentation.LIVE:
        band = box2_presentation.caption_band(out_w, out_h, int(round(38 * scale)), int(round(28 * scale)))
        cv2.rectangle(frame, band[:2], band[2:], (90, 90, 90), 1)
        cv2.putText(frame, "captions", (band[0] + 8, band[3] - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5 * scale,
                    (120, 120, 120), 1, cv2.LINE_AA)
        rect = box2_presentation.lower_third_rect(out_w, out_h, top_h, band)
        box2_presentation.LowerThird().draw(frame, plan.lower_third, rect)
    ticker.draw(frame, standby_mode=house)
    return frame


def render_layout_previews(home, cfg, out_dir, plan_for, now=None, out_w=1280, out_h=720, kinds=("sign", "private")):
    """Stills of every composition from the owner's real ChessHeat folder and guide (``home``), with the room
    replaced by labelled synthetic stand-ins, plus a contact sheet. ``plan_for(phase, stage, segment)`` gives the
    presentation plan. Returns [(name, path or None, note)]. Nothing goes on air."""
    now = time.time() if now is None else now
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    lcfg = dict(cfg.get("layouts") or {}) if isinstance(cfg.get("layouts"), dict) else {}
    s = box2_layouts.settings({"layouts": dict(lcfg, enabled=True, between_sets=True)})
    feed = box2_layouts.cf.ChessFeed(home, s).poll(now, force=True)
    store = box2_layouts.LayoutStore(Path(home) / box2_layouts.STATE_FILE)
    rotation = store.effective(s, now)["rotation"]
    tz = box2_authority.ShowSchedule.from_config(cfg).tz
    exterior = box2_layouts.synthetic_canvas("exterior", 640, 360, 0)
    avail = {sid: box2_layouts.segment_content(sid, s, feed, now, now).available for sid in box2_layouts.SEGMENTS}
    results, thumbs = [], []

    def save(name, img, note):
        path = out_dir / f"{name}.png"
        if not cv2.imwrite(str(path), img):
            raise box2_control.CommandError(f"could not write {path}")
        results.append((name, path, note))
        thumbs.append((name, img))

    order = [sid for sid, _ in rotation] + [sid for sid in box2_layouts.SEGMENTS if sid not in dict(rotation)]
    for sid in dict.fromkeys(order):
        since = now - 45.0
        c = box2_layouts.segment_content(sid, s, feed, now, since)
        if not c.available:
            results.append((sid, None, f"unavailable: {c.reason}"))
            continue
        ids = [x for x, _ in rotation]
        nxt = None
        if sid in ids:
            i = ids.index(sid)
            nxt = next((ids[(i + k) % len(ids)] for k in range(1, len(ids) + 1)
                        if avail.get(ids[(i + k) % len(ids)]) and ids[(i + k) % len(ids)] != sid), None)
        base_plan = plan_for(box2_presentation.HOUSE, None, sid)
        guide = box2_layouts.guide_lines(store.guide(), box2_layouts.Tick(sid, since, nxt, None, "rotation"),
                                         base_plan.countdown_epoch, now, tz)
        plan = box2_layouts.decorate_plan(base_plan, c, guide)
        for kind in kinds:
            img = render_layout_preview(plan, c, kind, out_w, out_h, [("extra", g) for g in guide[:4]], exterior)
            save(f"{sid}-{'standby' if kind == 'sign' else 'private'}", img,
                 f"{c.composition}; {'standby (wall sign)' if kind == 'sign' else 'private and private rehearsal'}"
                 + ("; SYNTHETIC ChessHeat data" if c.synthetic else ""))
    live = plan_for(box2_presentation.LIVE, box2_presentation.StageView(
        "performing", "Synthetic Performer", elapsed_s=192, allotted_s=600))
    save("stage_first-live", render_layout_preview(live, None, "stage", out_w, out_h),
         "stage_first: every live set and reading (unchanged by layouts)")
    stage = box2_presentation.StageView("between", next_performer="Synthetic Performer",
                                        promos=["New album out Friday (synthetic promo)"])
    btw = box2_layouts.between_content(s, stage, False, True, False)
    save("between_sets-public", render_layout_preview(plan_for(box2_presentation.BETWEEN, stage), btw, "stage",
                                                      out_w, out_h),
         "between_sets: public stage, nobody framed, approved promotions (off unless layouts.between_sets)")
    if thumbs:
        tw, th = 640, 360
        cols = 3
        rows = (len(thumbs) + cols - 1) // cols
        sheet = np.full((rows * (th + 34) + 10, cols * (tw + 10) + 10, 3), 24, np.uint8)
        for i, (name, img) in enumerate(thumbs):
            r, c_ = divmod(i, cols)
            x, y = 10 + c_ * (tw + 10), 10 + r * (th + 34)
            sheet[y:y + th, x:x + tw] = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
            cv2.putText(sheet, name, (x, y + th + 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (230, 230, 230), 1, cv2.LINE_AA)
        path = out_dir / "contact-sheet.jpg"
        cv2.imwrite(str(path), sheet, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        results.append(("contact-sheet", path, f"{len(thumbs)} stills"))
    return results


def _handle_layout_cli(command, args):
    """box2-stream layout ... / guide ... (box2_layout_cli); ``layout preview SEGMENT --png FILE`` and
    ``layout previews --dir DIR`` render stills here (synthetic stand-ins for the room; nothing goes on air)."""
    try:
        import box2_layout_cli
        import box2_message_cli
    except ImportError:  # pragma: no cover
        from tools.jetson import box2_layout_cli, box2_message_cli
    control = box2_control.Control(PATHS, origin='cli')

    def plan_for(phase, stage=None, segment=None):
        plan = box2_message_cli.preview_plan(control, phase, segment=segment)
        if stage is not None and phase != box2_presentation.HOUSE:
            plan = box2_presentation.plan(time.time(), box2_authority.OperatingMode.PUBLIC_STAGE, stage,
                                          {}, {}, [], box2_authority.ShowSchedule.from_config(control.cfg))
        return plan
    try:
        if command == 'layout' and args[:1] == ['previews']:
            p = box2_layout_cli._Parser(prog='box2-stream layout previews', add_help=False)
            p.add_argument('--dir', required=True)
            a = p.parse_args(args[1:])
            out = Path(a.dir).expanduser()
            if out.exists() and any(out.iterdir()):
                raise box2_control.CommandError(f"{out} is not empty; choose a new folder")
            for name, path, note in render_layout_previews(control.paths.home, control.cfg, out, plan_for):
                print(f"{name}: {path if path else '-'} ({note})")
            print("Nothing was put on air. The room is a labelled synthetic stand-in in every still.")
            return 0
        if command == 'layout' and args[:1] == ['preview'] and '--png' in args:
            p = box2_layout_cli._Parser(prog='box2-stream layout preview', add_help=False)
            p.add_argument('segment')
            p.add_argument('--png', required=True)
            p.add_argument('--room', choices=('standby', 'private'), default='standby')
            a = p.parse_args(args[1:])
            if a.segment not in box2_layouts.SEGMENTS:
                raise box2_control.CommandError(f"segments: {', '.join(box2_layouts.SEGMENTS)}")
            out = Path(a.png).expanduser()
            if out.exists():
                raise box2_control.CommandError(f"{out} exists; choose a new file name")
            s = box2_layouts.settings({"layouts": dict(control.cfg.get('layouts') or {}, enabled=True)})
            now = time.time()
            c = box2_layouts.segment_content(a.segment, s, box2_layouts.cf.ChessFeed(control.paths.home, s).poll(
                now, force=True), now, now - 45)
            store = box2_layouts.LayoutStore(control.paths.home / box2_layouts.STATE_FILE)
            base_plan = plan_for(box2_presentation.HOUSE, None, a.segment)
            guide = box2_layouts.guide_lines(store.guide(), None, base_plan.countdown_epoch, now,
                                             box2_authority.ShowSchedule.from_config(control.cfg).tz)
            img = render_layout_preview(box2_layouts.decorate_plan(base_plan, c, guide), c,
                                        'sign' if a.room == 'standby' else 'private',
                                        extra_rows=[("extra", g) for g in guide[:4]],
                                        exterior=box2_layouts.synthetic_canvas("exterior", 640, 360, 0))
            if not cv2.imwrite(str(out), img):
                raise box2_control.CommandError(f"could not write {out}")
            print(f"{box2_layouts.SEGMENTS[a.segment]['label']}: {c.composition}"
                  + ("" if c.available else f" (unavailable: {c.reason}; the still shows the house sign)")
                  + (" [SYNTHETIC DATA]" if c.synthetic else ""))
            print(f"Preview written to {out} (nothing was put on air; the room is a synthetic stand-in).")
            return 0
        return box2_layout_cli.main(command, args, control)
    except box2_control.CommandError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return exc.code

def _handle_message_cli(args):
    try:
        import box2_message_cli
    except ImportError:  # pragma: no cover
        from tools.jetson import box2_message_cli
    control = box2_control.Control(PATHS, origin='cli')
    try:
        if not args or args[0] != 'preview':
            return box2_message_cli.main(args, control)
        p = box2_message_cli._Parser(prog='box2-stream message preview', add_help=False)
        p.add_argument('--phase', default='house')
        p.add_argument('--performer', default='')
        p.add_argument('--next', dest='next_performer', default='')
        p.add_argument('--png', default='')
        a = p.parse_args(args[1:])
        plan = box2_message_cli.preview_plan(control, a.phase, a.performer, a.next_performer)
        print(f"Phase {plan.phase}: badge \"{plan.badge}\", theme {plan.theme}"
              + (f" ({plan.theme_note})" if plan.theme_note else ""))
        if plan.countdown_epoch:
            tz = box2_authority.ShowSchedule.from_config(control.cfg).tz
            print(f"Countdown to {datetime.fromtimestamp(plan.countdown_epoch, timezone.utc).astimezone(tz):%a %b %d %H:%M %Z}")
        if plan.lower_third:
            lt = plan.lower_third
            print(f"Lower third: {lt['name']}  {lt['elapsed']}" + (f" / {lt['allotted']}" if lt['allotted'] else ""))
        print("Ticker, in order:")
        for m in plan.messages:
            print(f"  * {m}")
        if a.png:
            out = Path(a.png).expanduser()
            if out.exists():
                raise box2_control.CommandError(f"{out} exists; choose a new file name")
            if not cv2.imwrite(str(out), render_presentation_preview(plan)):
                raise box2_control.CommandError(f"could not write {out}")
            print(f"Preview written to {out} (nothing was put on air).")
        return 0
    except box2_control.CommandError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return exc.code


def _handle_profile_cli(args):
    """box2-stream profile ...: programming profiles (box2_profile_cli); ``preview --png`` renders a still here."""
    try:
        import box2_profile_cli
    except ImportError:  # pragma: no cover
        from tools.jetson import box2_profile_cli
    control = box2_control.Control(PATHS, origin='cli')
    try:
        if not args or args[0] != 'preview':
            return box2_profile_cli.main(args, control)
        p = box2_profile_cli._Parser(prog='box2-stream profile preview', add_help=False)
        p.add_argument('--png', default='')
        a = p.parse_args(args[1:])
        plan, view = box2_profile_cli.preview_plan(control)
        if plan is None:
            print('Stand-up uses the comedy presentation: box2-stream message preview --phase live')
            return 0
        print(box2_profile_cli.preview_text(plan, view))
        if a.png:
            out = Path(a.png).expanduser()
            if out.exists():
                raise box2_control.CommandError(f"{out} exists; choose a new file name")
            if not cv2.imwrite(str(out), render_presentation_preview(plan)):
                raise box2_control.CommandError(f"could not write {out}")
            print(f"Preview written to {out} (nothing was put on air).")
        return 0
    except box2_control.CommandError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return exc.code


def _handle_theme_cli(args):
    theme = normalize_seasonal_theme(args[0] if args else 'black_friday')
    tk_path = HOME / 'ticker.json'
    tk = {}
    if tk_path.exists():
        try:
            tk = json.loads(tk_path.read_text())
        except Exception:
            tk = {}
    tk['seasonal_theme'] = theme
    write_json(tk_path, tk)
    print(f"Broadcast seasonal theme set to '{theme}' (live hot-reload in <=2s, zero stream drop).")


def _handle_clips_list():
    sets_file = DEFAULT_CLIP_BASE / "sets.jsonl"
    saved_dir = DEFAULT_CLIP_BASE / "saved"
    ring_dir = DEFAULT_CLIP_BASE / "ring"
    recent_sets = load_recent_sets(sets_file, limit=10)
    saved = []
    if saved_dir.exists():
        for p in sorted(saved_dir.glob("*.mp4"))[-15:]:
            st = p.stat()
            saved.append({
                "file": str(p),
                "size_mb": round(st.st_size / (1024 * 1024), 2),
                "created": datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %I:%M:%S %p'),
            })
    ring_count = len(list(ring_dir.glob("seg_*.ts"))) if ring_dir.exists() else 0
    print(json.dumps({
        "ring_buffer_segments": ring_count,
        "approx_ring_history_minutes": round(ring_count * 15.0 / 60.0, 1),
        "recent_onstage_sets": recent_sets,
        "saved_clips": saved,
    }, indent=2))


def _audit_command(command, **details):
    entry = box2_authority.AuditLog(AUDIT_FILE).record("operator_command", command=command, **details)
    if entry is None:
        print(f"warning: could not write the audit log at {AUDIT_FILE}", file=sys.stderr)


def _handle_mode_cli():
    decision, auths, schedule, policy = current_decision()
    st = read_state()
    live = _read_json(STATUS)
    out = box2_authority.AuthorityState(decision=decision, authorities=auths, policy=policy, schedule=schedule,
                                        nvr_ack_epoch=st.get('nvr_ack_epoch'),
                                        weakening=box2_authority.privacy_weakening_settings(_read_json(CONFIG))
                                        ).as_status(datetime.now(timezone.utc))
    out['service'] = {k: live.get(k) for k in ('state', 'operating_mode', 'updated', 'operator_action') if k in live}
    try:  # M5: the active session, its timers and whether a recorder is attached (read-only)
        sess = box2_control.Control(PATHS).status(create_store=False)
        out.update({k: sess[k] for k in ('session', 'recording', 'capture', 'disk_free_gb', 'sessions_dir')})
    except Exception as exc:
        out['session_status_error'] = f"{exc.__class__.__name__}: {exc}"
    print(json.dumps(out, indent=2))


def _handle_show_cli(args, control):
    """Issue #14 owner show controls. Exit 0: ready / live / verified; 3: blocked or delayed; 4: not verified;
    2: refused (nothing changed)."""
    sub = args[0] if args else 'status'
    as_json = '--json' in args
    try:
        if sub == 'status':
            pf = control.show_preflight()
            print(json.dumps(pf, indent=2) if as_json else "\n".join(box2_showstart.preflight_lines(pf)))
            return 0 if pf['verdict'] in (box2_showstart.READY, box2_showstart.LIVE) else 3
        if sub == 'arm':
            out = control.show_arm()
            print(out)
            return 0 if 'SHOW: READY' in out else 3
        if sub == 'start':
            out = control.show_start(end_rehearsal='--end-rehearsal' in args)
            print(out)
            return 0 if 'VERIFIED on this device' in out else 4
        if sub == 'hold':
            print(control.show_hold())
            return 0
        if sub == 'end':
            print(control.show_end())
            return 0
    except box2_control.CommandError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    print("usage: box2-stream show status|arm|start [--end-rehearsal]|hold|end [--json]", file=sys.stderr)
    return 2


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else 'status'

    control = box2_control.Control(PATHS, origin='cli')
    if command in ('on', 'test', 'off', 'auto', 'done', 'privacy', 'standby', 'brb', 'stage'):
        # One command layer for the CLI and the console; any private rehearsal is finished first.
        print(control.set_view(command, audit_as=command))
    elif command == 'private':
        # "privacy" + flag: a pre-M2 rollback reads this as standby, never as the schedule (see is_private_state).
        print(control.set_view('private'))
        st = read_state()
        if not st.get('nvr_ack_epoch'):
            print('NOTE: this service does not control the NVR. If the NVR, camera SD cards or a cloud plan record '
                  'the room on their own, they keep recording. Check, then run "box2-stream nvr-ack".')
    elif command == 'nvr-ack':
        update_state(nvr_ack_epoch=time.time())
        _audit_command(command, note="owner checked NVR/SD/cloud recording for the room")
        print('Recorded: you checked that the NVR, camera SD cards and cloud are not recording the room independently.')
    elif command == 'select':
        rule = (sys.argv[2] if len(sys.argv) > 2 else '').lower()
        if rule not in box2_authority.SELECT_RULES:
            sys.exit(f"usage: box2-stream select {'|'.join(box2_authority.SELECT_RULES)}")
        prev = read_state().get('subject_select') or {}
        update_state(subject_select={'rule': rule, 'seq': int(prev.get('seq', 0) or 0) + 1, 'epoch': time.time()})
        _audit_command(command, rule=rule)
        print(f"Subject selection '{rule}' sent; it applies to the next ambiguous stage moment within 2 minutes.")
    elif command == 'mode':
        _handle_mode_cli()
    elif command == 'show':
        sys.exit(_handle_show_cli(sys.argv[2:], control))
    elif command == 'audit':
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 20
        for entry in box2_authority.AuditLog(AUDIT_FILE).tail(n):
            print(json.dumps(entry))
    elif command in ('console', 'console-password'):
        try:
            import box2_console
        except ImportError:  # pragma: no cover
            from tools.jetson import box2_console
        if command == 'console':
            sys.exit(box2_console.main(sys.argv[2:], paths=PATHS))
        sys.exit(box2_console.password_command(sys.argv[2:], paths=PATHS))
    elif command in box2_session_cli.COMMANDS:
        # rehearse --public|--private, finish, cancel, save, record, sessions, transcript, export, ...
        sys.exit(box2_session_cli.main(sys.argv[1:], paths=PATHS))
    elif command == 'sign':
        try:
            sys.exit(box2_standby_cli.main(sys.argv[2:], box2_control.Control(PATHS, origin='cli')))
        except box2_control.CommandError as exc:
            print(f"Refused: {exc}", file=sys.stderr)
            sys.exit(exc.code)
    elif command == 'gateway':
        try:
            import box2_gateway_cli
        except ImportError:  # pragma: no cover
            from tools.jetson import box2_gateway_cli
        try:
            sys.exit(box2_gateway_cli.main(sys.argv[2:], box2_control.Control(PATHS, origin='cli')))
        except box2_control.CommandError as exc:
            print(f"Refused: {exc}", file=sys.stderr)
            sys.exit(exc.code)
    elif command == 'link':
        try:
            import box2_link
        except ImportError:  # pragma: no cover
            from tools.jetson import box2_link
        try:
            sys.exit(box2_link.main(sys.argv[2:], box2_control.Control(PATHS, origin='cli')))
        except box2_control.CommandError as exc:
            print(f"Refused: {exc}", file=sys.stderr)
            sys.exit(exc.code)
    elif command == 'twitch':
        try:
            import box2_twitch
        except ImportError:  # pragma: no cover
            from tools.jetson import box2_twitch
        try:
            sys.exit(box2_twitch.main(sys.argv[2:], box2_control.Control(PATHS, origin='cli')))
        except box2_control.CommandError as exc:
            print(f"Refused: {exc}", file=sys.stderr)
            sys.exit(exc.code)
    elif command == 'camera-probe':
        sys.exit(run_camera_probe(sys.argv[2:], control.cfg))
    elif command == 'showtime':
        st = read_state()
        m_cfg = dict(st.get('music', {})) if isinstance(st.get('music'), dict) else {}
        if m_cfg.get('mode') == 'off':
            m_cfg['mode'] = 'auto'
        control.set_view('stage', extra={'music': m_cfg}, audit_as='showtime')
        print('SHOWTIME ON: stage camera ON AIR + warm-up music with auto-ducking whenever you take the stage or speak into the mic!')
    elif command == 'marathon':
        update_state(cadence='marathon')
        print('Marathon mode ON: Uninterrupted continuous stream (3-hour VOD drops disabled; 12-hour SSD rolling clip buffer active).')
    elif command in ('vod', 'vod-mode'):
        update_state(cadence='vod')
        print('VOD mode ON: Stream will briefly refresh every 3 hours at the top of the hour for Twitch VOD archiving.')
    elif command == 'music':
        _handle_music_cli(sys.argv[2:])
    elif command in ('sync-catalog', 'sync-music'):
        import sync_yurrmom_previews
        print(json.dumps(sync_yurrmom_previews.sync_catalog(DEFAULT_MUSIC_DIR), indent=2))
    elif command == 'dj':
        _handle_dj_cli(sys.argv[2:])
    elif command in ('joke', 'jokes'):
        _handle_joke_cli(sys.argv[2:])
    elif command == 'theme':
        _handle_theme_cli(sys.argv[2:])
    elif command in ('message', 'messages'):
        sys.exit(_handle_message_cli(sys.argv[2:]))
    elif command in ('profile', 'profiles', 'program'):
        sys.exit(_handle_profile_cli(sys.argv[2:]))
    elif command in ('layout', 'layouts', 'guide'):
        sys.exit(_handle_layout_cli('guide' if command == 'guide' else 'layout', sys.argv[2:]))
    elif command in ('lineup', 'timer', 'cue'):
        try:
            import box2_stage_cli
        except ImportError:  # pragma: no cover
            from tools.jetson import box2_stage_cli
        try:
            sys.exit(box2_stage_cli.main(command, sys.argv[2:], box2_control.Control(PATHS, origin='cli')))
        except box2_control.CommandError as exc:
            print(f"Refused: {exc}", file=sys.stderr)
            sys.exit(exc.code)
    elif command in ('captions', 'caption', 'subtitles'):
        _handle_captions_cli(sys.argv[2:])
    elif command in ('integrity', 'signal', 'cinematography'):
        live_st = json.loads(STATUS.read_text()) if STATUS.exists() else {}
        print(json.dumps({
            "state": live_st.get("state"),
            "view": live_st.get("view"),
            "shot": live_st.get("shot", "wide"),
            "shot_reason": live_st.get("shot_reason", ""),
            "optical_zoom_pos": live_st.get("optical_zoom_pos", 5),
            "slew_concealing": live_st.get("slew_concealing", False),
            "signal_integrity": live_st.get("signal_integrity", {}),
        }, indent=2))
    elif command == 'mark-set':
        update_state(manual_set_start_epoch=time.time())
        print(f'Set start marker recorded at {now()}. Run "box2-stream clip [label]" right after your set!')
    elif command == 'clip':
        arg1 = sys.argv[2] if len(sys.argv) > 2 else None
        arg2 = sys.argv[3] if len(sys.argv) > 3 else None
        # Allow `box2-stream clip my_set_name` (single non-duration label) -> clips --last-set with label!
        if arg1 and arg2 is None and arg1 not in ('--last-set', 'last-set', 'set'):
            try:
                parse_duration_seconds(arg1)
                dur_arg, lbl_arg = arg1, None
            except ValueError:
                dur_arg, lbl_arg = '--last-set', arg1
        else:
            dur_arg, lbl_arg = arg1, arg2
        info = extract_clip(duration_or_mode=dur_arg, label=lbl_arg)
        print(json.dumps(info, indent=2))
    elif command == 'clips':
        _handle_clips_list()
    elif command == 'status':
        try:
            print(STATUS.read_text())
        except OSError:
            print('{"state": "unknown: service has not written a status yet"}')
    elif command == 'run':
        run()
    elif command == 'preflight':
        sys.exit(run_preflight(sys.argv[2:]))
    elif command == 'dry-run':
        sys.exit(run_dry_run(sys.argv[2:]))
    elif command == 'dry-run-child':
        sys.exit(run_dry_run_child(sys.argv[2:]))
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main()
