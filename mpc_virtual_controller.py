#!/usr/bin/env python3
"""MPC Virtual Controller - a desktop remote for the MPC One / MPC One+ control surface.

Unofficial companion tool; not affiliated with or endorsed by Akai Professional / inMusic.

The panel is drawn with Pillow (crisp at any size / maximised / fullscreen), the MPC screen is
streamed live at full 1280x800 resolution and downscaled with Lanczos, and all controls are clickable:
hardware buttons, pads, Q-Link knobs with touch-note handling, the data dial, button LEDs, pad
colours, and the 4 Q-Link bank LEDs above the Q-LINK button.

Run: MPC Virtual Controller.exe [--host <mpc-address>] [--user root]
Standard library + Pillow (Tkinter).
"""
import argparse
import base64
import collections
import ctypes
import fnmatch
from ctypes import wintypes
import datetime
import hashlib
import http.server
import io
import json
import math
import ipaddress
import array
import os
import queue
import re
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import font as tkfont

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk
    HAVE_PIL = True
    _LANCZOS = getattr(Image, "Resampling", Image).LANCZOS
except Exception:
    HAVE_PIL = False
    _LANCZOS = None

try:                         # MPC screen sharing (Remote Screen) and MP4 recording; optional modules
    import rscreen
    import recorder
except Exception:
    rscreen = recorder = None

try:
    import numpy as _np          # fast WASAPI float32 -> int16 conversion
except Exception:
    _np = None

try:                         # virtual MPC inputs (computer -> MPC input 3/4, 5/6, 7/8)
    import mvc_inputs
except Exception:
    mvc_inputs = None

if getattr(sys, "frozen", False):
    HERE = os.path.dirname(os.path.abspath(sys.executable))       # folder of the .exe
    _BUNDLE = getattr(sys, "_MEIPASS", HERE)                      # read-only resources inside the exe
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
    _BUNDLE = HERE


def _res(name):
    """Read-only resource path: bundled copy when frozen, otherwise next to the script."""
    p = os.path.join(_BUNDLE, name)
    if os.path.exists(p):
        return p
    return os.path.join(HERE, name)


PROFILE_PATH = _res("buttons.conf")       # MPC One profile; other models use devices/<model>/buttons.conf
DEVICES_DIR = _res("devices")
MODELS = {"one": "MPC One / One+", "live3": "MPC Live III", "force": "Force"}
QLINK_PANEL_MODES = {"off": "Off", "bank": "Current bank (4 Q-Links)",
                     "all": "All 16 Q-Links (2 columns of 8)"}
QLINK_HELPER_DIR = "/storage/MPC Documents/Devices"
# MIDI bridge from the app to mvcQlinks.lua (moves the MPC 3 Project Crossfader via Lua).
XFADER_CHANNEL = 16     # MIDI channel 16 (1-based for the add-in's MCP send_midi tool)
XFADER_CC = 20          # CC 20 on channel 16
QLINK_CC_BASE = 40      # CC 40..55 on channel 16: side-panel Q-Link twist (value 64+d)
QLINK_TOUCH_CC_BASE = 56  # CC 56..71 on channel 16: side-panel Q-Link Touch gesture (value 127)
QLINK_RESET_CC_BASE = 72  # CC 72..87 on channel 16: double-click reset to default (value 127)
META_PATH = _res("profile_meta.json")
ICON_PATH = _res("mpc_icon.ico")
USBMON_BIN_PATH = _res("usbmon_reader")
BANK_STATE_PATH = os.path.join(HERE, "qlink_bank.txt")
PAD_STATE_PATH = os.path.join(HERE, "pad_colors.json")
LED_STATE_PATH = os.path.join(HERE, "button_leds.json")
USBMON_REMOTE_PATH = "/data/mpc-addins/remote/usbmon_reader"
CAPTURE_DIR = os.path.join(HERE, "captures")
CONFIG_PATH = os.path.join(HERE, "config.json")
MACROS_PATH = os.path.join(HERE, "macros.json")
FAVORITES_PATH = os.path.join(HERE, "favorites.json")
# Suggested Favorites for the panel: common buttons and Shift functions (filtered to the model).
RECOMMENDED_FAVORITES = [
    {"type": "button", "name": "UNDO"},
    {"type": "shift", "name": "UNDO"},           # REDO
    {"type": "shift", "name": "BROWSE"},         # SAVE
    {"type": "shift", "name": "MENU"},           # PREFS
    {"type": "shift", "name": "MAIN"},           # GRID
    {"type": "button", "name": "TAP-TEMPO"},
    {"type": "button", "name": "ERASE"},
    {"type": "button", "name": "MENU"},
    {"type": "shift", "name": "TRACK-MUTE"},     # PAD MUTE
    {"type": "shift", "name": "CHANNEL-MIXER"},  # PAD MIX
    {"type": "shift", "name": "NEXT-SEQ"},       # XYFX
    {"type": "shift", "name": "STEP-SEQ"},       # AUTOMATION
    {"type": "shift", "name": "SAMPLER"},        # LOOPER
    {"type": "shift", "name": "SAMPLE-EDIT"},    # Q-LINK EDIT
    {"type": "shift", "name": "PROGRAM-EDIT"},   # MIDI CTRL
    {"type": "shift", "name": "COPY"},           # DELETE
    {"type": "shift", "name": "NOTE-REPEAT"},    # LATCH
    {"type": "shift", "name": "TIMING-CORRECT"}, # ON/OFF
]
REMOTE_PORT = 6720
OBS_PORT = 6721
ADDIN_FRESH_SECONDS = 240

SSH_OPTS = [
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=" + os.devnull,
    "-o", "ConnectTimeout=8",
    "-o", "ExitOnForwardFailure=yes",
    "-o", "ServerAliveInterval=15",
    "-o", "LogLevel=ERROR",
]

SSH_PROBE_OPTS = [
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=NUL",
    "-o", "ConnectTimeout=3",
    "-o", "LogLevel=ERROR",
]

APP_NAME = "MPC Virtual Controller"
APP_VERSION = "1.2.0"
WAVE_MAPPER = 0xFFFFFFFF
SCREEN_FULL_FPS = 8
SCREEN_FAST_FPS = 30
ADDIN_DEFAULT_MAX_FPS = 10
AUDIO_DELAY_MAX_MS = 2000


def clamp_audio_delay_ms(value):
    """Audio output/recording delay to match the video (0 = off, up to AUDIO_DELAY_MAX_MS)."""
    try:
        v = int(round(float(value)))
    except (TypeError, ValueError):
        v = 0
    return max(0, min(AUDIO_DELAY_MAX_MS, v))


def av_delay_from_measurements(single_frame_ms, rtt_ms, frame_age_ms, render_ms, audio_buffer_ms):
    """A/V delay (ms) from measured pipeline numbers, all in milliseconds.

    single_frame_ms: a fresh /screen fetch (request + capture + PNG encode + transfer + reply).
    The streamed frame skips the request leg (-rtt/2), adds half a frame interval of content
    age and the app's decode/render + display. Audio reaches the speaker after its output
    buffer plus one network leg (+rtt/2). The result is video latency minus audio latency.
    """
    video = single_frame_ms + frame_age_ms - rtt_ms / 2.0 + render_ms + 16.0
    audio = max(0.0, audio_buffer_ms) + rtt_ms / 2.0
    return max(0, min(AUDIO_DELAY_MAX_MS, int(round(video - audio))))


def screen_cap_warning(info):
    """Return (is_warning, text) for the Diagnostics screen-stream cap line.

    The add-in's /info JSON may include its effective max_fps. Older add-ins do
    not report it, so treat it as unknown and mention the default.
    """
    cap = None
    if isinstance(info, dict):
        raw = info.get("max_fps")
        if isinstance(raw, bool):
            raw = None
        try:
            cap = int(raw) if raw is not None else None
        except (TypeError, ValueError):
            cap = None
    if cap is None:
        return True, (
            "Screen stream: add-in /info does not report max_fps (older add-in; default is %d fps). "
            "Fast screen requests %d fps; set max_fps=%d in mpc_remote_addin.conf on the MPC and "
            "restart the MPC to unlock it."
            % (ADDIN_DEFAULT_MAX_FPS, SCREEN_FAST_FPS, SCREEN_FAST_FPS))
    if cap < SCREEN_FAST_FPS:
        return True, (
            "Screen stream: add-in max_fps=%d is below the %d fps Fast screen requests "
            "(Fast screen is limited to %d fps). Set max_fps=%d in mpc_remote_addin.conf on the "
            "MPC and restart the MPC."
            % (cap, SCREEN_FAST_FPS, cap, SCREEN_FAST_FPS))
    return False, "Screen stream: add-in max_fps=%d (Fast screen requests %d fps)." % (
        cap, SCREEN_FAST_FPS)

def screen_stream_error_notice(err):
    """Return (title, detail) for the message shown on the virtual touch screen while the add-in stream is down."""
    text = str(err).strip()
    low = text.lower()
    if "closed" in low or "ended" in low:
        return ("Screen stream closed", "The MPC closed the screen stream.\nRetrying...")
    if "short" in low or "incomplete" in low:
        return ("Incomplete screen frame", "The screen frame arrived incomplete.\nRetrying...")
    if "refused" in low or "not connected" in low:
        return ("Screen stream unavailable", "The MPC add-in did not accept the connection.\nRetrying...")
    return ("Screen stream unavailable", ((text + "\n") if text else "") + "Retrying...")


BG = "#101010"
TOOLBAR_BG = "#0b0b0b"
PANEL_BG = "#a51e25"
PANEL_EDGE = "#5e0e13"
BUTTON_LABEL_FG = "#fff3e9"
FG = "#e9e9e9"
DIM = "#b8b8b8"
ERR = "#ff7b7b"
GREEN = "#54d46a"
ACCENT = "#e07a00"

# Dialog and control chrome (matches the toolbar buttons)
CARD_BG = "#171a1f"
CARD_EDGE = "#2b3038"
FIELD_BG = "#0e1115"
FIELD_EDGE = "#343b45"
BTN_BG = "#1c1f24"
BTN_EDGE = "#363b44"
BTN_FG = "#e8e8e8"
MUTED = "#8d96a3"

# Panel skins (faceplate gradient top/bottom, outer outline, inner highlight, knob shadow,
# dial ring + ring outline). "red" = MPC One+ red, "blue" = MPC One Gen2 blue, "gold" = MPC gold.
SKINS = {
    "red": {
        "name": "MPC Red (One+)",
        "top": (181, 39, 47), "bottom": (133, 19, 26), "outline": (76, 10, 14),
        "inner": (210, 62, 70), "shadow": (82, 13, 17),
        "ring": (125, 19, 26), "ring_outline": (75, 10, 14),
        "label": (255, 243, 233),
        "shift": ((248, 235, 233), (224, 196, 193), (140, 20, 26), (104, 14, 18)),
    },
    "blue": {
        "name": "MPC One Gen2 Blue",
        "top": (43, 96, 190), "bottom": (22, 58, 128), "outline": (10, 28, 74),
        "inner": (100, 156, 235), "shadow": (16, 42, 96),
        "ring": (26, 66, 146), "ring_outline": (12, 32, 78),
        "label": (255, 243, 233),
        "shift": ((236, 243, 253), (200, 217, 240), (22, 58, 138), (14, 40, 102)),
    },
    "gold": {
        "name": "MPC Gold",
        "top": (206, 170, 86), "bottom": (150, 112, 42), "outline": (72, 50, 14),
        "inner": (245, 222, 152), "shadow": (104, 76, 26),
        "ring": (168, 126, 48), "ring_outline": (86, 60, 18),
        "label": (255, 243, 233),
        "shift": ((251, 244, 221), (225, 205, 158), (122, 82, 14), (86, 56, 10)),
    },
    "black": {
        "name": "MPC Black (One)",
        "top": (54, 56, 60), "bottom": (26, 27, 30), "outline": (8, 8, 10),
        "inner": (96, 100, 108), "shadow": (14, 14, 16),
        "ring": (50, 52, 56), "ring_outline": (14, 15, 17),
        "label": (243, 243, 240),
        "shift": ((242, 240, 236), (206, 203, 198), (156, 34, 34), (104, 18, 18)),
    },
    "renaissance": {
        "name": "MPC Renaissance",
        "top": (226, 224, 216), "bottom": (194, 191, 182), "outline": (108, 106, 98),
        "inner": (250, 249, 244), "shadow": (150, 148, 140),
        "ring": (168, 166, 158), "ring_outline": (92, 91, 86),
        "label": (52, 54, 58),
        "housing": ((96, 114, 130), (72, 88, 102), (44, 56, 66)),
        "shift": ((250, 250, 246), (219, 218, 211), (150, 44, 44), (98, 20, 20)),
    },
    "colorblind": {
        "name": "Colorblind-friendly (High Contrast)",
        "top": (31, 39, 58), "bottom": (12, 17, 28), "outline": (185, 200, 225),
        "inner": (92, 155, 245), "shadow": (4, 6, 12),
        "ring": (28, 42, 70), "ring_outline": (180, 195, 220),
        "label": (255, 236, 150),
        "housing": ((36, 42, 54), (10, 13, 20), (140, 155, 180)),
        # high contrast without red/green hue reliance (amber/black like the trail colours)
        "shift": ((255, 250, 222), (235, 220, 165), (92, 66, 0), (38, 28, 0)),
    },
    "cream": {
        "name": "Cream Retro (Live III)",
        "top": (236, 228, 208), "bottom": (214, 204, 180), "outline": (120, 110, 90),
        "inner": (250, 245, 230), "shadow": (168, 158, 134),
        "ring": (196, 186, 162), "ring_outline": (110, 100, 82),
        "label": (58, 54, 48),
        "sub": (120, 112, 98),          # Shift functions printed below the caps
        "grille": ((92, 88, 82), (70, 67, 62), (50, 48, 44)),
        "shift": ((247, 243, 236), (219, 212, 202), (178, 44, 44), (122, 20, 20)),
    },
}
SKIN_ORDER = ("red", "blue", "gold", "black", "renaissance", "colorblind", "cream")

DEFAULT_TRAIL_COLORS = {
    "screen": "#2fd8ff",      # computer touch on the MPC touchscreen
    "controls": "#ffb000",    # human clicks on the virtual panel
    "hardware": "#7dff6a",    # physical MPC controls
}
COLORBLIND_TRAIL_COLORS = {
    "screen": "#4da3ff",      # blue
    "controls": "#ffb000",    # amber
    "hardware": "#ffffff",    # white (no red/green hue reliance)
}


def _file_places():
    """Quick places for the in-app file dialog: common folders then drive roots."""
    home = os.path.expanduser("~")
    out = []
    for label, path in (("Home", home),
                        ("Desktop", os.path.join(home, "Desktop")),
                        ("Documents", os.path.join(home, "Documents")),
                        ("Downloads", os.path.join(home, "Downloads")),
                        ("Videos", os.path.join(home, "Videos"))):
        if os.path.isdir(path):
            out.append((label, path))
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        root = letter + ":\\"
        if os.path.exists(root):
            out.append((root, root))
    return out


def _file_glob_patterns(filetypes):
    """Lower-case glob patterns from tkinter-style filetypes (ignoring *.* / *)."""
    pats = []
    for entry in (filetypes or []):
        try:
            _label, pattern = entry[0], entry[1]
        except Exception:
            continue
        for part in str(pattern).replace(";", " ").split():
            part = part.lower()
            if part and part not in ("*.*", "*"):
                pats.append(part)
    return pats


def _file_list(directory, patterns=None, include_files=True):
    """(dirs, files, error) for a directory; dirs first; sorted case-insensitively."""
    dirs, files = [], []
    try:
        names = os.listdir(directory)
    except Exception as e:
        return [], [], str(e)
    want_all = not patterns
    for name in names:
        if name.startswith("."):
            continue
        full = os.path.join(directory, name)
        try:
            isdir = os.path.isdir(full)
        except Exception:
            isdir = False
        if isdir:
            dirs.append(name)
        elif include_files and (want_all or any(fnmatch.fnmatch(name.lower(), p) for p in patterns)):
            files.append(name)
    dirs.sort(key=str.lower)
    files.sort(key=str.lower)
    return dirs, files, ""


def _work_area(root=None):
    """Desktop work area in pixels (excludes the Windows taskbar), falling back to the full screen."""
    try:
        class _RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
        r = _RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            w, h = r.right - r.left, r.bottom - r.top
            if w > 0 and h > 0:
                return r.left, r.top, w, h
    except Exception:
        pass
    if root is not None:
        return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()
    return 0, 0, 1920, 1080


def _main_window_geometry(root, wide=False):
    """Client size and position centred in the work area, leaving room for the frame/title bar."""
    wl, wt, ww, wh = _work_area(root)
    if wide:
        w, h = min(1900, max(760, ww - 40)), min(920, max(640, wh - 90))
    else:
        w, h = min(1120, max(760, ww - 40)), min(1040, max(680, wh - 70))
    # Frameless window (custom title bar): client size is the whole window.
    outer_w, outer_h = w, h
    x = wl + max(0, (ww - outer_w) // 2)
    y = wt + max(0, (wh - outer_h) // 2)
    return "%dx%d+%d+%d" % (w, h, x, y)


_PAD_TRACE_PATH = os.environ.get("MVC_PAD_TRACE")


def _pad_trace(msg):
    path = _PAD_TRACE_PATH
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("%.3f %s\n" % (time.time(), msg))
    except Exception:
        pass


def _trail_color(value, default):
    """Validate a #RRGGBB trail colour; fall back to the default."""
    if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value.strip()):
        return value.strip().lower()
    return default

DESIGN_W, DESIGN_H = 1000, 968            # default square faceplate design size (layouts set self.design_w/h)
SCREEN_RECT = (33.4, 80.4, 616.5, 385.3)   # square-layout screen area (defaults; runtime uses self.screen_rect)
# Q-Link bounds of the Baglama+ plugin page (order = bank 1..4); MPC draws the active bank in #ff7f00.
QLINK_BOUNDS = [
    (531, 109, 190, 318),
    (771, 109, 430, 318),
    (44, 456, 454, 140),
    (511, 456, 439, 140),
]

# Shared state names in buttons.conf: visual top-to-bottom hardware knob 1..4 maps to the MPC's
# reverse software numbering (top = software Q-Link 4 = CC 0x10 + touch note 0x54).
KNOB_NAMES = {0: "QLINK4", 1: "QLINK3", 2: "QLINK2", 3: "QLINK1"}
TOUCH_NAMES = {0: "QLINK4-TOUCH", 1: "QLINK3-TOUCH", 2: "QLINK2-TOUCH", 3: "QLINK1-TOUCH"}


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=1)
    except Exception:
        pass


def load_macros():
    """Load saved macros (list of {name, loop, steps}) from macros.json."""
    try:
        with open(MACROS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    items = data.get("macros", []) if isinstance(data, dict) else data
    out = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        steps = []
        for st in item.get("steps", []):
            if isinstance(st, dict) and isinstance(st.get("type"), str):
                steps.append(dict(st))
        out.append({"name": item["name"], "loop": bool(item.get("loop", False)),
                    "steps": steps})
    return out


def save_macros(macros):
    try:
        with open(MACROS_PATH, "w", encoding="utf-8") as f:
            json.dump({"macros": macros}, f, indent=1)
    except Exception:
        pass


def load_favorites():
    """Saved Favorites presets from favorites.json.

    Returns {"active": int, "presets": [{"name": str, "favorites": [{"type", "name"}]}]},
    or None when favorites.json does not exist yet (new user: no favorites, one empty preset).
    A legacy flat {"favorites": [...]} file is migrated to a single preset.
    """
    try:
        with open(FAVORITES_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None

    def clean(items):
        out = []
        if not isinstance(items, list):
            return out
        for it in items:
            if isinstance(it, dict) and it.get("type") in ("button", "shift") and it.get("name"):
                out.append({"type": it["type"], "name": str(it["name"])})
        return out

    presets = []
    if isinstance(data, dict) and isinstance(data.get("presets"), list):
        for p in data["presets"]:
            if isinstance(p, dict):
                name = str(p.get("name") or "").strip() or "Preset %d" % (len(presets) + 1)
                presets.append({"name": name, "favorites": clean(p.get("favorites"))})
    if not presets:
        items = data.get("favorites", []) if isinstance(data, dict) else data
        presets = [{"name": "Preset 1", "favorites": clean(items)}]
    try:
        active = int(data.get("active", 0)) if isinstance(data, dict) else 0
    except Exception:
        active = 0
    active = max(0, min(len(presets) - 1, active))
    return {"active": active, "presets": presets}


def save_favorites(store):
    """Save {"active", "presets"} to favorites.json (a plain list is saved as one preset)."""
    if isinstance(store, list):
        store = {"active": 0, "presets": [{"name": "Preset 1", "favorites": store}]}
    try:
        with open(FAVORITES_PATH, "w", encoding="utf-8") as f:
            json.dump(store, f, indent=1)
    except Exception:
        pass


def _local_ipv4_prefixes():
    """Local /24 prefixes from this PC's IPv4 addresses (for the first-run MPC scan)."""
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    for target in ("10.255.255.255", "8.8.8.8"):
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.2)
            s.connect((target, 80))
            ips.add(s.getsockname()[0])
        except Exception:
            pass
        finally:
            try:
                s.close()
            except Exception:
                pass
    prefixes = set()
    for ip in ips:
        try:
            a = ipaddress.IPv4Address(ip)
        except Exception:
            continue
        if a.is_loopback or a.is_link_local or a.is_unspecified or a.is_multicast:
            continue
        prefixes.add(".".join(ip.split(".")[:3]))
    return sorted(prefixes)


def _probe_mpc_host(host, user="root"):
    """Return (host, hostname) if host answers SSH as root and has the MPC app, else None."""
    try:
        r = subprocess.run(
            ["ssh", *SSH_PROBE_OPTS, "%s@%s" % (user, host), "test -x /usr/bin/MPC && hostname"],
            capture_output=True, text=True, timeout=7, creationflags=_no_window())
        if r.returncode == 0:
            lines = (r.stdout or "").strip().splitlines()
            return (host, lines[0].strip() if lines else host)
    except Exception:
        pass
    return None


def discover_mpcs(progress=None):
    """Find MPCs on local /24 networks: SSH port open, root key login works, /usr/bin/MPC exists.

    Scans like MPC TOOLS' discover package: TCP-22 sweep first, then a short SSH probe.
    """
    prefixes = _local_ipv4_prefixes()
    hosts = ["%s.%d" % (p, i) for p in prefixes for i in range(1, 255)]
    if not hosts:
        return []

    def open22(host):
        try:
            with socket.create_connection((host, 22), timeout=0.25):
                return host
        except OSError:
            return None

    candidates = []
    with ThreadPoolExecutor(max_workers=64) as ex:
        for h in ex.map(open22, hosts):
            if h:
                candidates.append(h)
    if not candidates:
        return []
    if progress:
        try:
            progress("Checking %d SSH host%s..." % (len(candidates), "" if len(candidates) == 1 else "s"))
        except Exception:
            pass
    found = []
    with ThreadPoolExecutor(max_workers=min(16, len(candidates))) as ex:
        for r in ex.map(_probe_mpc_host, candidates):
            if r:
                found.append(r)
    found.sort(key=lambda x: (x[0], x[1]))
    return found


def _standalone_card(root, title, on_close=None):
    """Frameless app-styled window for dialogs shown before the main App exists."""
    win = tk.Toplevel(root)
    try:
        win.withdraw()
    except Exception:
        pass
    try:
        win.overrideredirect(True)
    except Exception:
        pass
    win.configure(bg=BG)
    outer = tk.Frame(win, bg=BG, highlightbackground=CARD_EDGE, highlightthickness=1)
    outer.pack(fill=tk.BOTH, expand=True)
    head = tk.Frame(outer, bg=TOOLBAR_BG)
    head.pack(fill=tk.X, side=tk.TOP)
    tk.Frame(outer, bg=CARD_EDGE, height=1).pack(fill=tk.X, side=tk.TOP)
    tk.Label(head, text=title, bg=TOOLBAR_BG, fg=FG,
             font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT, padx=12, pady=7)
    content = tk.Frame(outer, bg=BG)
    content.pack(fill=tk.BOTH, expand=True)
    state = {"win": win, "closed": False, "result": None}

    def close(result=None):
        if state["closed"]:
            return "break"
        state["closed"] = True
        state["result"] = result
        if on_close is not None:
            try:
                on_close()
            except Exception:
                pass
        try:
            win.grab_release()
        except Exception:
            pass
        try:
            win.destroy()
        except Exception:
            pass
        v = state.get("var")
        if v is not None:
            try:
                v.set(1)
            except Exception:
                pass
        return "break"
    state["close"] = close
    xbtn = TitleBarButton(head, "close", lambda: close(None), bg=TOOLBAR_BG)
    xbtn.pack(side=tk.RIGHT, padx=(0, 4), pady=4)
    drag = {}

    def on_press(e):
        drag["dx"] = e.x_root - win.winfo_x()
        drag["dy"] = e.y_root - win.winfo_y()

    def on_move(e):
        if "dx" in drag:
            try:
                win.geometry("+%d+%d" % (e.x_root - drag["dx"], e.y_root - drag["dy"]))
            except Exception:
                pass
    head.bind("<ButtonPress-1>", on_press)
    head.bind("<B1-Motion>", on_move)
    for ch in head.winfo_children():
        if not isinstance(ch, TitleBarButton):
            try:
                ch.bind("<ButtonPress-1>", on_press)
                ch.bind("<B1-Motion>", on_move)
            except Exception:
                pass
    win.bind("<Escape>", lambda e: close(None))
    return win, head, content, state


def _standalone_center(win, root, maxw=860, maxh=900):
    try:
        win.update_idletasks()
        w = max(240, min(int(win.winfo_reqwidth()), maxw))
        h = max(80, min(int(win.winfo_reqheight()), maxh))
        wl, wt, ww, wh = _work_area(root)
        w = min(w, ww - 24)
        h = min(h, wh - 24)
        win.geometry("%dx%d+%d+%d" % (w, h, wl + max(0, (ww - w) // 2), wt + max(0, (wh - h) // 3)))
    except Exception:
        pass


def _standalone_show(win, root):
    try:
        _standalone_center(win, root)
        win.deiconify()
        win.lift()
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass

        def top_off():
            try:
                win.attributes("-topmost", False)
            except Exception:
                pass
        try:
            win.after(150, top_off)
        except Exception:
            pass
    except Exception:
        pass


def standalone_message(root, title, message, error=False, confirm=False, yes="Yes", no="No"):
    """Frameless Yes/No or OK dialog for startup/connection paths (before the App exists)."""
    win, head, content, state = _standalone_card(root, title)
    var = tk.IntVar(master=win, value=0)
    state["var"] = var
    tk.Label(content, text=message, bg=BG, fg=(ERR if error else FG), justify=tk.LEFT,
             wraplength=480, font=("Segoe UI", 9)).pack(anchor="w", padx=16, pady=(12, 10))
    foot = tk.Frame(content, bg=BG)
    foot.pack(fill=tk.X, padx=16, pady=(0, 12))
    if confirm:
        RoundButton(foot, yes, lambda: state["close"](True), primary=True, bg=BG,
                    width=max(96, 12 + 7 * len(yes)), height=32).pack(side=tk.RIGHT)
        RoundButton(foot, no, lambda: state["close"](False), bg=BG,
                    width=max(88, 12 + 7 * len(no)), height=32).pack(side=tk.RIGHT, padx=(0, 8))
    else:
        RoundButton(foot, "OK", lambda: state["close"](True), primary=True, bg=BG,
                    width=96, height=32).pack(side=tk.RIGHT)
    _standalone_show(win, root)
    try:
        win.grab_set()
        win.focus_set()
    except Exception:
        pass
    try:
        root.wait_variable(var)
    except Exception:
        pass
    return bool(state.get("result"))


def standalone_ask_string(root, title, prompt, show=None):
    win, head, content, state = _standalone_card(root, title)
    var = tk.IntVar(master=win, value=0)
    state["var"] = var
    tk.Label(content, text=prompt, bg=BG, fg=FG, justify=tk.LEFT, wraplength=480,
             font=("Segoe UI", 9)).pack(anchor="w", padx=16, pady=(12, 8))
    svar = tk.StringVar(master=win, value="")
    ent = _ui_entry(content, svar, width=40)
    if show:
        ent.configure(show=show)
    ent.pack(fill=tk.X, padx=16, pady=(0, 10), ipady=5)
    foot = tk.Frame(content, bg=BG)
    foot.pack(fill=tk.X, padx=16, pady=(0, 12))

    def ok():
        state["close"](svar.get())
    RoundButton(foot, "OK", ok, primary=True, bg=BG, width=96, height=32).pack(side=tk.RIGHT)
    RoundButton(foot, "Cancel", lambda: state["close"](None), bg=BG, width=96,
                height=32).pack(side=tk.RIGHT, padx=(0, 8))
    ent.bind("<Return>", lambda e: ok())
    _standalone_show(win, root)
    try:
        win.grab_set()
        win.after(60, ent.focus_set)
    except Exception:
        pass
    try:
        root.wait_variable(var)
    except Exception:
        pass
    return state.get("result")


def ask_password(root, host, again=False):
    """The MPC's Remote Screen password (Preferences > Enhancements > Remote Screen), or None to cancel."""
    msg = ("%sRemote Screen password of %s\n(on the MPC: Preferences > Enhancements > Remote Screen;"
           " leave empty if it has none):" % ("The MPC refused the password. " if again else "", host))
    app = getattr(root, "_mvc_app", None)
    if app is not None and hasattr(app, "_ui_ask_string"):
        try:
            return app._ui_ask_string("Remote Screen password", msg, show="*")
        except Exception:
            pass
    try:
        return standalone_ask_string(root, "Remote Screen password", msg, show="*")
    except Exception:
        return None


def resolve_screen_source(cli_value, cfg):
    """Screen source for this launch: --screen override, else saved screen_source, else add-in."""
    val = cli_value or (cfg or {}).get("screen_source") or "addin"
    return val if val in ("addin", "akai") else "addin"


def relaunch_command(argv=None, frozen=None):
    """Command line that restarts this app without a one-launch --screen override."""
    args = list(sys.argv[1:] if argv is None else argv)
    cleaned = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--screen":
            i += 2
            continue
        if isinstance(a, str) and a.startswith("--screen="):
            i += 1
            continue
        cleaned.append(a)
        i += 1
    if frozen is None:
        frozen = getattr(sys, "frozen", False)
    if frozen:
        return [sys.executable] + cleaned
    return [sys.executable, os.path.abspath(__file__)] + cleaned


def remember_rscreen_password(host, password):
    """Keep a Remote Screen password only if the user chose to remember it (stored in config.json as plain text)."""
    cfg = load_config()
    saved = cfg.get("rscreen_passwords", {})
    if host in saved:                              # remembered before: keep it current
        saved[host] = password
        cfg["rscreen_passwords"] = saved
        save_config(cfg)


def ask_host(root, current=""):
    """First-run dialog: find MPCs on the network, or type an address; returns host or None."""
    win, _shead, content, state = _standalone_card(root, APP_NAME + " - Connect")
    dlg = content
    head = tk.Frame(dlg, bg=BG)
    head.pack(fill=tk.X, padx=20, pady=(18, 12))
    tk.Label(head, text="GET STARTED", bg=BG, fg=ACCENT,
             font=("Segoe UI", 8, "bold")).pack(anchor="w")
    tk.Label(head, text="Connect to your MPC", bg=BG, fg=FG,
             font=("Segoe UI", 15, "bold")).pack(anchor="w", pady=(1, 0))
    tk.Label(head, text="Find an MPC on your network or type its address.\n"
                        "The PC must be able to reach the MPC over SSH (see README).",
             bg=BG, fg=DIM, justify="left", font=("Segoe UI", 9)).pack(anchor="w", pady=(3, 0))

    var = tk.StringVar(value=current)
    result = {"host": None, "found": []}
    q = queue.Queue()
    state = {"closed": False, "scanning": False}

    # ---- Network scan card
    card, body = _ui_card(dlg, "Network scan", {"fill": "x", "padx": 20, "pady": (0, 10)})
    status_var = tk.StringVar(value="Looking for MPCs on your network...")
    tk.Label(body, textvariable=status_var, bg=CARD_BG, fg=ACCENT,
             font=("Segoe UI", 8), justify="left", wraplength=450).pack(anchor="w", pady=(0, 6))
    lb = tk.Listbox(body, height=4, bg=FIELD_BG, fg=FG, selectbackground=ACCENT,
                    selectforeground="#ffffff", relief=tk.FLAT, font=("Consolas", 9),
                    highlightthickness=1, highlightbackground=FIELD_EDGE,
                    activestyle="none", bd=0)
    lb.pack(fill=tk.X, pady=(0, 8))
    scan_btn = RoundButton(body, "Find my MPC", None, accent=True, bg=CARD_BG,
                           width=140, height=30)
    scan_btn.pack(anchor="w")

    # ---- Address card
    card, body = _ui_card(dlg, "MPC address", {"fill": "x", "padx": 20, "pady": (0, 10)})
    tk.Label(body, text="IP address or hostname", bg=CARD_BG, fg=FG,
             font=("Segoe UI", 9)).pack(anchor="w")
    ent = _ui_entry(body, var, width=32)
    ent.pack(fill=tk.X, pady=(6, 4), ipady=5)
    tk.Label(body, text="Saved in config.json next to the application.",
             bg=CARD_BG, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w")

    def pick(event=None):
        sel = lb.curselection()
        if sel and sel[0] < len(result["found"]):
            var.set(result["found"][sel[0]][0])

    def start_scan():
        if state["scanning"] or state["closed"]:
            return
        state["scanning"] = True
        scan_btn.set_enabled(False)
        scan_btn.set_text("Looking...")
        status_var.set("Scanning your network for MPCs...")

        def work():
            try:
                res = discover_mpcs()
            except Exception:
                res = []
            q.put(res)

        threading.Thread(target=work, daemon=True).start()

    def poll():
        if state["closed"]:
            return
        try:
            while True:
                res = q.get_nowait()
                state["scanning"] = False
                result["found"] = res
                scan_btn.set_enabled(True)
                scan_btn.set_text("Find my MPC")
                lb.delete(0, tk.END)
                for h, n in res:
                    lb.insert(tk.END, "%s  \u2014  %s" % (n or "MPC", h))
                if res:
                    status_var.set("Found %d MPC%s \u2014 select one or type an address." %
                                   (len(res), "" if len(res) == 1 else "s"))
                    if not var.get().strip():
                        lb.selection_set(0)
                        pick()
                else:
                    status_var.set("No MPC found. Check it is on, on the same network, with SSH enabled \u2014 or type its address.")
        except queue.Empty:
            pass
        try:
            dlg.after(120, poll)
        except Exception:
            pass

    def cancel(event=None):
        state["close"](None)

    def do_scan():
        start_scan()
    scan_btn.command = do_scan

    def ok(event=None):
        h = var.get().strip()
        if h:
            result["host"] = h
            state["close"](h)

    lb.bind("<<ListboxSelect>>", pick)
    lb.bind("<Double-Button-1>", lambda e: (pick(), ok()))

    footer = tk.Frame(dlg, bg=BG)
    footer.pack(side=tk.BOTTOM, fill=tk.X, padx=20, pady=(4, 16))
    RoundButton(footer, "Connect", ok, primary=True, bg=BG, width=112, height=32).pack(side=tk.RIGHT)
    RoundButton(footer, "Cancel", cancel, bg=BG, width=96, height=32).pack(side=tk.RIGHT, padx=(0, 8))
    ent.bind("<Return>", ok)
    win.bind("<Escape>", cancel)
    _standalone_show(win, root)
    try:
        win.grab_set()
    except Exception:
        pass
    ent.focus_set()
    win.after(120, poll)
    win.after(250, start_scan)
    root.wait_window(win)
    return result["host"]


def _no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def parse_mpc_midi_ports(text):
    """Pick the MPC's built-in MIDI port name from /proc/asound/seq/clients.

    On an MPC One+ the ALSA client is "MPC One +" with a port "MPC Studio Live MIDI Port",
    and MPC's MIDI preferences call that device "MPC One + MPC Studio Live MIDI Port".
    Controller scripts match that exact name.
    """
    client = None
    ports = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        m = re.match(r'^Client\s+\d+\s*:\s*"([^"]+)"', line)
        if m:
            client = m.group(1)
            continue
        m = re.match(r'^Port\s+\d+\s*:\s*"([^"]+)"', line)
        if m and client:
            ports.append((client, m.group(1)))
    for client, port in ports:
        if port.strip().lower() == "mpc studio live midi port":
            return "%s %s" % (client, port)
    for client, port in ports:
        low = port.strip().lower()
        if "studio live" in low and "midi port" in low:
            return "%s %s" % (client, port)
    raise RuntimeError("Could not find the MPC's built-in MIDI port in /proc/asound/seq/clients")


def detect_mpc_midi_port(host, user="root"):
    """SSH query for the port name to put in mvcQlinks.ini."""
    target = "%s@%s" % (user, host)
    r = subprocess.run(["ssh", *SSH_OPTS, target, "cat /proc/asound/seq/clients"],
                       capture_output=True, text=True, timeout=15, creationflags=_no_window())
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout or "ssh failed").strip())
    return parse_mpc_midi_ports(r.stdout)


def build_mvc_qlinks_ini(port_name=None):
    """The controller-script profile for mvcQlinks.lua.

    It listens on the add-in's MIDI port (MPC Remote Out) so the app can send CC 20 on
    channel 16 (Project Crossfader), CC 40..55 (side-panel Q-Link twist, value 64+d) and
    CC 56..71 (side-panel Q-Link Touch gesture, value 127) via the add-in MCP send_midi
    tool. The helper moves the MPC 3 Project Crossfader with mpc.force.crossfader.Move(),
    twists Q-Links with qlinks[i].Touch()/Twist() and keeps exporting Q-Link state.
    (port_name is accepted for backwards compatibility and ignored.)
    """
    return ("[info]\n"
            "device=MPC Virtual Controller Q-Links\n"
            "manufacturer=MPC Virtual Controller\n"
            "input=MPC Remote Out\n"
            "output=MPC Remote In\n"
            "script=mvcQlinks.lua\n"
            "scriptVersion=1.0\n")


def parse_qlink_panel_one_line(line):
    """Parse one 'MVC_QLINK_ONE {...}' journal line into {index,target,value,position} or None."""
    if not isinstance(line, str):
        return None
    prefix = "MVC_QLINK_ONE "
    pos = line.find(prefix)
    if pos < 0:
        return None
    try:
        data = json.loads(line[pos + len(prefix):])
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    try:
        idx = int(data.get("index"))
        posn = int(data.get("position", 0) or 0)
    except (TypeError, ValueError):
        return None
    return {"index": idx, "target": str(data.get("target", "") or ""),
            "value": str(data.get("value", "") or ""), "position": posn}


def parse_qlink_panel_line(line):
    """Parse one 'MVC_QLINK {...}' journal line into [{index,target,value,position}] or None."""
    if not isinstance(line, str):
        return None
    line = line.strip()
    prefix = "MVC_QLINK "
    pos = line.find(prefix)
    if pos < 0:
        return None
    try:
        data = json.loads(line[pos + len(prefix):])
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("qlinks"), list):
        return None
    out = []
    for i, q in enumerate(data["qlinks"]):
        if not isinstance(q, dict):
            continue
        try:
            idx = int(q.get("index", i))
            pos = int(q.get("position", 0) or 0)
        except (TypeError, ValueError):
            continue
        out.append({"index": idx, "target": str(q.get("target", "") or ""),
                    "value": str(q.get("value", "") or ""), "position": pos})
    return out


def detect_crossfader_screen(im):
    """True when a 1280x800 MPC screen frame shows the Q-Link Edit > Crossfader page.

    That page has a bright A or B box (the selected side) at a fixed place and a black track
    line between the two boxes. Used to make the on-screen A/B slider draggable in the app.
    """
    if im is None:
        return False
    try:
        w, h = im.size
        if w < 320 or h < 200:
            return False
        px = im.load()
        sx, sy = w / 1280.0, h / 800.0

        def lum(x, y):
            ix = min(w - 1, max(0, int(x * sx)))
            iy = min(h - 1, max(0, int(y * sy)))
            r, g, b = px[ix, iy][:3]
            return (r + g + b) / 3.0

        a_pts = ((60, 380), (115, 380), (60, 435), (115, 435))
        b_pts = ((395, 380), (450, 380), (395, 435), (450, 435))
        a_bright = sum(1 for x, y in a_pts if lum(x, y) > 170)
        b_bright = sum(1 for x, y in b_pts if lum(x, y) > 170)
        if not ((a_bright == 4 and b_bright == 0) or (b_bright == 4 and a_bright == 0)):
            return False
        # the horizontal track line (except under the small white handle) is black
        dark = sum(1 for x in (190, 205, 305, 320) if lum(x, 407) < 60)
        return dark >= 3
    except Exception:
        return False


def read_crossfader_screen_value(im):
    """Read the Project Crossfader value (0-127) from an MPC Crossfader screen frame, or None.

    The MPC screen's A/B widget has a tall white handle between x=180 (0/A) and x=332 (127/B)
    at 1280x800; this scans that strip for the handle when the Crossfader page is showing.
    """
    if not detect_crossfader_screen(im):
        return None
    try:
        w, h = im.size
        px = im.load()
        sx, sy = w / 1280.0, h / 800.0
        xs = []
        for X in range(170, 342):
            ix = min(w - 1, max(0, int(X * sx)))
            bright = total = 0
            for Y in range(346, 468, 3):
                iy = min(h - 1, max(0, int(Y * sy)))
                r, g, b = px[ix, iy][:3]
                total += 1
                if r > 210 and g > 210 and b > 210 and abs(r - g) < 25 and abs(g - b) < 25:
                    bright += 1
            if bright >= max(3, int(total * 0.5)):
                xs.append(X)
        if not xs:
            return None
        cx = (min(xs) + max(xs)) / 2.0
        frac = max(0.0, min(1.0, (cx - 180.0) / 152.0))
        return int(round(frac * 127.0))
    except Exception:
        return None


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class AddinNeedsRestart(RuntimeError):
    """The remote add-in is installed on the MPC but not loaded; loading it restarts the MPC app."""


def addin_load_script(force=False):
    """Shell script run on the MPC to check/load the add-ins.

    Writes /data/mpc-addins/remote/mvc_launch.sh, a small wrapper that prepends
    mpc_remote_addin.so and mvc_audiotap.so to the LD_PRELOAD the systemd drop-ins set at
    launch time (the jailbreak runtime's drop-in, or the stock add-ins list) and execs the MPC
    launcher, plus a /run drop-in that starts it. Because the wrapper reads $LD_PRELOAD
    live, runtime driver/preload changes (the zz-hakai-gen1.conf drop-in rewritten, driver installed
    removed, mode switch) are picked up at the next MPC app start instead of leaving a
    stale snapshot behind. hakai_driver.so is filtered out: that driver intercepts the
    Private button port and breaks the MPC One+ hardware buttons (observed 2026-12-18).
    Without force it only restarts the app when it started < 240 s ago.
    """
    age_check = ""
    if not force:
        age_check = (
            'T=$(systemctl show acvs -p ActiveEnterTimestampMonotonic --value 2>/dev/null); '
            'G=$(awk -v t="${T:-0}" \'{printf "%%d", $1 - t/1000000}\' /proc/uptime); '
            'if [ "$G" -gt %d ]; then echo busy $G; exit 0; fi; ' % ADDIN_FRESH_SECONDS
        )
    launch = (
        "#!/bin/sh\n"
        "# Generated by MPC Virtual Controller: prepend the add-ins to the live LD_PRELOAD.\n"
        "A=/data/mpc-addins/remote\n"
        'O="$LD_PRELOAD"\n'
        'N="$A/mpc_remote_addin.so"\n'
        '[ -f "$A/mvc_audiotap.so" ] && N="$N:$A/mvc_audiotap.so"\n'
        "OLDIFS=$IFS; IFS=:\n"
        "for p in $O; do\n"
        '  case "$p" in\n'
        '    ""|*mpc_remote_addin.so*|*mvc_audiotap.so*|*hakai_driver.so*) ;;\n'
        '    *) N="$N:$p" ;;\n'
        "  esac\n"
        "done\n"
        "IFS=$OLDIFS\n"
        'export LD_PRELOAD="$N"\n'
        "exec /usr/bin/az01-launch-MPC\n"
    )
    return (
        'up() { cat /proc/net/tcp 2>/dev/null | grep -q \':1A40 00000000:0000 0A\'; }; '
        'if up; then echo running; exit 0; fi; '
        'A=/data/mpc-addins; [ -f $A/remote/mpc_remote_addin.so ] || { echo noaddin; exit 0; }; '
        + age_check +
        'D=/run/systemd/system/acvs.service.d; mkdir -p $D; '
        "cat > $A/remote/mvc_launch.sh <<'MVCEOF'\n" + launch + "MVCEOF\n"
        'chmod 755 $A/remote/mvc_launch.sh; '
        'rm -f $D/99-mpc-virtual-controller-addins.conf $D/zzz-test-nodriver.conf; '
        'printf \'[Service]\\nExecStart=\\nExecStart=/bin/sh %s/remote/mvc_launch.sh\\n\' "$A" '
        '> $D/zzz-mpc-virtual-controller-addins.conf; '
        'systemctl daemon-reload; systemctl restart acvs; '
        'i=0; while [ $i -lt 45 ]; do up && break; sleep 2; i=$((i+1)); done; '
        'if up; then echo loaded; else echo failed; journalctl -u acvs -b --no-pager 2>/dev/null | tail -n 15; fi'
    )


def parse_addin_result(stdout, stderr="", returncode=0):
    """Parse addin_load_script output -> (running|loaded|busy|noaddin|failed|sshfail, detail)."""
    out = (stdout or "").strip()
    if not out:
        return "sshfail", (stderr or "").strip() or ("ssh failed (%s)" % returncode)
    first, _, rest = out.partition("\n")
    word, _, detail = first.strip().partition(" ")
    if word in ("running", "loaded"):
        return word, ""
    if word == "busy":
        return "busy", detail.strip()
    if word == "noaddin":
        return "noaddin", ""
    if word == "failed":
        return "failed", rest.strip()
    return "sshfail", out


def check_or_load_addin(host, user="root", force=False, timeout=150.0):
    """Check the remote add-in on the MPC; auto-loads it if the MPC app just started (or force=True)."""
    argv = ["ssh", *SSH_OPTS, "%s@%s" % (user, host), addin_load_script(force)]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           creationflags=_no_window())
    except Exception as e:
        return "sshfail", str(e)
    return parse_addin_result(r.stdout, r.stderr, r.returncode)


class MPCConnection:
    """SSH tunnel + HTTP client for mpc-addin-remote."""

    def __init__(self, host, user="root", direct=False):
        self.host = host
        self.user = user
        self.direct = direct         # talk to host:6720 straight away (addin listening on the LAN), no SSH tunnel
        self.local_port = None
        self._ssh = None
        self._alive = False          # direct mode: last known reachability (updated by requests/probe)
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def connect(self, force_addin=False):
        self.close()
        self._alive = False
        if self.direct:
            # the addin listens on the network (bind=0.0.0.0): plain HTTP to <host>:6720, no SSH tunnel
            self.local_port = REMOTE_PORT
            try:
                info = json.loads(self.get("/info", timeout=4.0))
                self._alive = True
                return info
            except Exception as e:
                self._alive = False
                self.local_port = None
                raise RuntimeError("No MPC Remote add-in answered at %s:%d (--direct needs bind=0.0.0.0 in its "
                                   "settings): %s" % (self.host, REMOTE_PORT, e))
        state, detail = check_or_load_addin(self.host, self.user, force=force_addin)
        if state == "busy":
            raise AddinNeedsRestart(
                "MPC Remote add-in isn't loaded on the MPC.\n\n"
                "Since the recent MPC firmware the MPC app may not load add-ins by itself. "
                "Load it now? This restarts the MPC app and drops any unsaved project \u2014 save your project first.")
        if state == "noaddin":
            raise RuntimeError("The mpc-addin-remote add-in isn't installed on the MPC.\n\n"
                               "Install it first (see README / mpc-addin-remote), then try again.")
        if state == "failed":
            raise RuntimeError("The MPC app restarted, but MPC Remote still didn't start.\n\n" + (detail or ""))
        if state == "sshfail":
            raise RuntimeError("Could not reach %s over SSH: %s" % (self.host, detail or "no reply"))
        return self._connect_tunnel()

    def _connect_tunnel(self):
        port = _free_port()
        argv = [
            "ssh", "-N", "-L", "127.0.0.1:%d:127.0.0.1:%d" % (port, REMOTE_PORT),
            *SSH_OPTS, "%s@%s" % (self.user, self.host),
        ]
        self._ssh = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, creationflags=_no_window())
        self.local_port = port
        deadline = time.monotonic() + 12.0
        last = "no reply"
        while time.monotonic() < deadline:
            if self._ssh.poll() is not None:
                err = self._ssh.stderr.read().decode("utf-8", "replace") if self._ssh.stderr else ""
                code = self._ssh.returncode
                self.close()
                raise RuntimeError("SSH tunnel closed (%s). %s" % (code, err.strip()))
            try:
                info = json.loads(self.get("/info", timeout=1.5))
                return info
            except Exception as e:
                last = str(e)
                time.sleep(0.15)
        self.close()
        raise RuntimeError("Could not reach the MPC addin through SSH: %s" % last)

    def close(self):
        p = self._ssh
        self._ssh = None
        if p is not None:
            try:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        p.kill()
            except Exception:
                pass
            if p.stderr:
                try:
                    p.stderr.close()
                except Exception:
                    pass
        self.local_port = None
        self._alive = False

    def alive(self):
        if self.direct:
            return bool(self.local_port is not None and self._alive)
        return self._ssh is not None and self._ssh.poll() is None

    def probe(self, timeout=1.5):
        """Direct mode: check that the add-in still answers, updating alive()."""
        if not self.direct or not self.local_port:
            if self.direct:
                self._alive = False
            return False
        try:
            self.get("/info", timeout=timeout)
            self._alive = True
            return True
        except RuntimeError as e:
            # An HTTP error still means the add-in answered (e.g. an older add-in without /info).
            self._alive = str(e).startswith("HTTP ")
            return self._alive
        except Exception:
            self._alive = False
            return False

    def _request(self, path, data=None, headers=None, timeout=5.0):
        if not self.local_port:
            raise RuntimeError("not connected")
        url = "http://%s:%d%s" % (self.host if self.direct else "127.0.0.1", self.local_port, path)
        req = urllib.request.Request(url, data=data, headers=headers or {})
        try:
            with self._opener.open(req, timeout=timeout) as r:
                out = r.read().decode("utf-8", "replace")
            if self.direct:
                self._alive = True
            return out
        except urllib.error.HTTPError as e:
            if self.direct:
                self._alive = True          # the add-in answered, even if this route failed
            try:
                body = e.read().decode("utf-8", "replace").strip()
            finally:
                e.close()
            raise RuntimeError("HTTP %s: %s" % (e.code, body or e.reason))
        except urllib.error.URLError as e:
            if self.direct:
                self._alive = False
            raise RuntimeError(str(e.reason))
        except Exception:
            if self.direct:
                self._alive = False
            raise

    def get(self, path, timeout=5.0):
        return self._request(path, timeout=timeout)

    def get_bytes(self, path, timeout=5.0):
        """GET a binary route (for example a PNG frame from /screen) without text decoding."""
        if not self.local_port:
            raise RuntimeError("not connected")
        url = "http://%s:%d%s" % (self.host if self.direct else "127.0.0.1", self.local_port, path)
        req = urllib.request.Request(url)
        try:
            with self._opener.open(req, timeout=timeout) as r:
                out = r.read()
            if self.direct:
                self._alive = True
            return out
        except urllib.error.URLError as e:
            if self.direct:
                self._alive = False
            raise RuntimeError(str(e.reason))
        except Exception:
            if self.direct:
                self._alive = False
            raise

    def post_json(self, path, obj, timeout=10.0):
        data = json.dumps(obj).encode("utf-8")
        out = self._request(path, data=data, headers={"Content-Type": "application/json"}, timeout=timeout)
        return json.loads(out)

    def list_buttons(self):
        return json.loads(self.get("/buttons"))

    def list_knobs(self):
        return json.loads(self.get("/knobs"))

    def button(self, name, hold=None, action=None):
        q = {"name": name}
        if action:
            q["action"] = action
        elif hold:
            q["hold"] = int(hold)
        return self.get("/button?" + urllib.parse.urlencode(q))

    def turn(self, name, steps):
        steps = int(steps)
        if not steps:
            return "ok"
        steps = max(-64, min(64, steps))
        return self.get("/turn?" + urllib.parse.urlencode({"name": name, "steps": steps}))

    def dial(self, delta):
        delta = max(-63, min(63, int(delta)))
        if not delta:
            return "ok"
        return self.get("/dial?" + urllib.parse.urlencode({"delta": delta}))

    def set_value(self, name, value):
        """An absolute controller (Force crossfader): the addin's /set (LED-hook build)."""
        return self.get("/set?" + urllib.parse.urlencode({"name": name, "value": max(0, min(127, int(value)))}))

    def cc(self, number, value, channel=1):
        """Absolute CC route (/cc) used by some add-in builds (Force crossfader fallback)."""
        return self.get("/cc?" + urllib.parse.urlencode(
            {"n": int(number), "v": max(0, min(127, int(value))), "ch": int(channel)}))

    def touch_down(self, x, y):
        return self.get("/down?" + urllib.parse.urlencode({"x": int(x), "y": int(y)}))

    def touch_move(self, x, y):
        return self.get("/move?" + urllib.parse.urlencode({"x": int(x), "y": int(y)}))

    def touch_up(self):
        return self.get("/up")

    def mcp_call(self, tool, args, timeout=15.0):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": tool, "arguments": args}}
        res = self.post_json("/mcp", body, timeout=timeout)
        if "error" in res:
            raise RuntimeError(res["error"].get("message", str(res["error"])))
        result = res.get("result", {})
        texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
        text = "\n".join(texts).strip()
        if result.get("isError"):
            raise RuntimeError(text or "MCP tool failed")
        return text

    def listen_controls(self, duration_ms):
        return self.mcp_call("button_listen", {"duration_ms": int(duration_ms)},
                             timeout=(duration_ms / 1000.0) + 15.0)

    def ssh_run(self, command, timeout=30.0):
        argv = ["ssh", *SSH_OPTS, "%s@%s" % (self.user, self.host), command]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           creationflags=_no_window())
        return (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr.strip() else "")

    def upload_profile(self, profile_path=None):
        PROFILE_PATH = profile_path or globals()["PROFILE_PATH"]
        if not os.path.exists(PROFILE_PATH):
            raise RuntimeError("buttons.conf is missing beside the script")
        remote = "/data/mpc-addins/remote/buttons.conf"
        base = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=" + os.devnull, "-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR"]
        r = subprocess.run(["scp", *base, PROFILE_PATH, "%s@%s:%s.new" % (self.user, self.host, remote)],
                           capture_output=True, text=True, timeout=25, creationflags=_no_window())
        if r.returncode:
            raise RuntimeError("scp failed: " + (r.stderr or r.stdout).strip())
        r = subprocess.run(["ssh", *base, "%s@%s" % (self.user, self.host), "mv %s.new %s" % (remote, remote)],
                           capture_output=True, text=True, timeout=20, creationflags=_no_window())
        if r.returncode:
            raise RuntimeError("ssh mv failed: " + (r.stderr or r.stdout).strip())
        return "Uploaded buttons.conf (%d lines)." % sum(1 for _ in open(PROFILE_PATH, encoding="ascii"))


def _load_meta():
    try:
        with open(META_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"buttons": {}, "curated": {}}


def _pretty(name):
    return name.replace("-", " ").title()


def capture_window_client(hwnd):
    """Capture a Windows window's client area to a PIL image (PrintWindow, works when covered)."""
    if not HAVE_PIL or os.name != "nt":
        return None
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32.GetWindowDC.argtypes = [wintypes.HWND]
        user32.GetWindowDC.restype = wintypes.HDC
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetClientRect.restype = wintypes.BOOL
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.ClientToScreen.restype = wintypes.BOOL
        user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        user32.PrintWindow.restype = wintypes.BOOL
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                    ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]

        wr = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(wr)):
            return None
        w, h = wr.right - wr.left, wr.bottom - wr.top
        if w <= 0 or h <= 0:
            return None
        cr = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(cr))
        pt = wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        cx, cy = pt.x - wr.left, pt.y - wr.top
        cw, ch = cr.right - cr.left, cr.bottom - cr.top
        hdc_win = user32.GetWindowDC(hwnd)
        if not hdc_win:
            return None
        hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
        old = gdi32.SelectObject(hdc_mem, hbmp)
        try:
            user32.PrintWindow(hwnd, hdc_mem, 2)

            class BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                            ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                            ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                            ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                            ("biClrImportant", wintypes.DWORD)]

            class BITMAPINFO(ctypes.Structure):
                _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0
            buf = ctypes.create_string_buffer(w * h * 4)
            gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
        finally:
            gdi32.SelectObject(hdc_mem, old)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(hwnd, hdc_win)
        im = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
        if cw > 0 and ch > 0 and 0 <= cx < w and 0 <= cy < h:
            im = im.crop((cx, cy, min(w, cx + cw), min(h, cy + ch)))
        return im
    except Exception:
        return None


def linkaudio_helper_source():
    """Path of the bundled Link Audio receiver executable (built from third_party/linkaudio)."""
    if getattr(sys, "frozen", False):
        p = os.path.join(_BUNDLE, "linkaudio-rx.exe")
        if os.path.exists(p):
            return p
    p = os.path.join(HERE, "third_party", "linkaudio", "bin", "linkaudio-rx.exe")
    return p if os.path.exists(p) else None


def linkaudio_remote_helper_path():
    """Path of the armv7 Linux receiver uploaded to the MPC for NAT/VM networks."""
    if getattr(sys, "frozen", False):
        p = os.path.join(_BUNDLE, "linkaudio-rx-armv7")
        if os.path.exists(p):
            return p
    p = os.path.join(HERE, "third_party", "linkaudio", "bin", "linkaudio-rx-armv7")
    return p if os.path.exists(p) else None


REMOTE_LINK_AUDIO_PATH = "/tmp/mvc-linkaudio-rx-armv7"
AUDIOTAP_REMOTE_PATH = "/data/mpc-addins/remote/mvc_audiotap.so"


def audiotap_helper_path():
    """Bundled mvc_audiotap.so (armv7 LD_PRELOAD library for the MPC engine output tap)."""
    p = _res("mvc_audiotap.so")
    if os.path.exists(p):
        return p
    p = os.path.join(HERE, "third_party", "audiotap", "mvc_audiotap.so")
    return p if os.path.exists(p) else ""


def ensure_audiotap(host, user="root"):
    """Upload mvc_audiotap.so to the MPC when missing or a different size; returns True if present."""
    src = audiotap_helper_path()
    if not src or not host:
        return False
    try:
        size = os.path.getsize(src)
    except Exception:
        return False
    target = "%s@%s" % (user or "root", host)
    try:
        r = subprocess.run(["ssh", *SSH_OPTS, target,
                            "stat -c %%s %s 2>/dev/null || echo 0" % AUDIOTAP_REMOTE_PATH],
                           capture_output=True, text=True, timeout=12, creationflags=_no_window())
        if (r.stdout or "").strip() == str(size):
            return True
        with open(src, "rb") as f:
            blob = f.read()
        up = subprocess.run(["ssh", *SSH_OPTS, target,
                             "cat > %s && chmod 755 %s" % (AUDIOTAP_REMOTE_PATH, AUDIOTAP_REMOTE_PATH)],
                            input=blob, capture_output=True, timeout=90, creationflags=_no_window())
        return up.returncode == 0
    except Exception:
        return False


def asio_helper_path():
    """Path of the bundled ASIO output helper executable."""
    p = _res("asio_out.exe")
    if os.path.exists(p):
        return p
    p = os.path.join(HERE, "third_party", "asio", "bin", "asio_out.exe")
    return p if os.path.exists(p) else None


def list_asio_devices():
    """Installed ASIO drivers as [(registry name, CLSID string)] from HKLM and HKCU SOFTWARE\\ASIO."""
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except Exception:
        return []
    out = {}
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            root = winreg.OpenKey(hive, r"SOFTWARE\ASIO", 0,
                                  winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
        except OSError:
            continue
        try:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                try:
                    k = winreg.OpenKey(root, name)
                    clsid = str(winreg.QueryValueEx(k, "CLSID")[0] or "").strip()
                    winreg.CloseKey(k)
                except OSError:
                    continue
                if clsid and name not in out:
                    out[name] = clsid
        finally:
            try:
                winreg.CloseKey(root)
            except Exception:
                pass
    return sorted(out.items(), key=lambda x: x[0].lower())


def resolve_asio_device(name):
    """CLSID string for a saved ASIO driver registry name, or ''."""
    if not name:
        return ""
    for dev_name, clsid in list_asio_devices():
        if dev_name == name:
            return clsid
    return ""


VIRTUAL_ASIO_NAME = "MPC Virtual ASIO"
VIRTUAL_ASIO_CLSID = "{7A3C1B52-4E21-4C9A-9B1D-5A2F6E770142}"


def virtual_asio_dll_path():
    """Path of the bundled virtual ASIO driver DLL (source or install folder)."""
    p = _res("mpc_virtual_asio.dll")
    if os.path.isfile(p):
        return p
    p = os.path.join(HERE, "tools", "virtual_asio", "mpc_virtual_asio.dll")
    return p if os.path.isfile(p) else ""


def virtual_asio_installed():
    """Path of the registered InprocServer32 DLL if it exists, else ''."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg
    except Exception:
        return ""
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Classes\CLSID\%s\InprocServer32" % VIRTUAL_ASIO_CLSID) as k:
                p = str(winreg.QueryValueEx(k, "")[0] or "")
        except OSError:
            continue
        if p and os.path.isfile(p):
            return p
    return ""


def virtual_asio_machine_wide():
    """True when HKLM\\SOFTWARE\\ASIO\\MPC Virtual ASIO exists (what DAWs like REAPER scan)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\ASIO\\" + VIRTUAL_ASIO_NAME):
            return True
    except OSError:
        return False


def _register_asio_hklm_elevated(dll):
    """Run the HKLM registration elevated (one UAC prompt). Returns True if it was launched."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        clsid = VIRTUAL_ASIO_CLSID
        name = VIRTUAL_ASIO_NAME
        desc = "MPC Virtual ASIO (MPC Virtual Controller engine tap)"
        cmd = ('/c reg add "HKLM\\SOFTWARE\\ASIO\\%s" /v CLSID /t REG_SZ /d "%s" /f & '
               'reg add "HKLM\\SOFTWARE\\ASIO\\%s" /v Description /t REG_SZ /d "%s" /f & '
               'reg add "HKLM\\SOFTWARE\\Classes\\CLSID\\%s\\InprocServer32" /ve /t REG_SZ /d "%s" /f & '
               'reg add "HKLM\\SOFTWARE\\Classes\\CLSID\\%s\\InprocServer32" /v ThreadingModel /t REG_SZ /d Apartment /f'
               % (name, clsid, name, desc, clsid, dll, clsid))
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", cmd, None, 0)
        return int(rc) > 32
    except Exception:
        return False


def register_virtual_asio(source=None, elevate=False):
    """Install and register "MPC Virtual ASIO" (32 inputs = Out 1/2..31/32, 44.1 kHz).

    Copies the bundled DLL to %LOCALAPPDATA%\\MPC Virtual Controller\\mpc_virtual_asio.dll
    (a stable path for InprocServer32) and writes HKCU\\SOFTWARE\\ASIO + HKCU\\SOFTWARE\\Classes
    always, and HKLM\\SOFTWARE\\ASIO too when the process is elevated. With elevate=True
    and no HKLM entry yet, asks Windows (UAC) to add the machine-wide entries that hosts
    like REAPER scan. Returns (ok, message).
    """
    if sys.platform != "win32":
        return False, "Windows only"
    dll = source or virtual_asio_dll_path()
    if not dll or not os.path.isfile(dll):
        return False, "mpc_virtual_asio.dll not found"
    try:
        import shutil
        import winreg
        base = os.path.join(os.environ.get("LOCALAPPDATA") or HERE, "MPC Virtual Controller")
        os.makedirs(base, exist_ok=True)
        target = os.path.join(base, "mpc_virtual_asio.dll")
        if os.path.abspath(dll) != os.path.abspath(target):
            try:
                shutil.copyfile(dll, target)
            except PermissionError:
                pass
        dll = target
    except Exception as e:
        return False, "install failed: %s" % e

    def write(hive):
        with winreg.CreateKeyEx(hive, "SOFTWARE\\ASIO\\" + VIRTUAL_ASIO_NAME, 0, winreg.KEY_WRITE) as k:
            winreg.SetValueEx(k, "CLSID", 0, winreg.REG_SZ, VIRTUAL_ASIO_CLSID)
            winreg.SetValueEx(k, "Description", 0, winreg.REG_SZ,
                              "MPC Virtual ASIO (MPC Virtual Controller engine tap)")
        with winreg.CreateKeyEx(hive, "SOFTWARE\\Classes\\CLSID\\" + VIRTUAL_ASIO_CLSID + "\\InprocServer32",
                                0, winreg.KEY_WRITE) as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, dll)
            winreg.SetValueEx(k, "ThreadingModel", 0, winreg.REG_SZ, "Apartment")

    try:
        write(winreg.HKEY_CURRENT_USER)
    except OSError as e:
        return False, "registry write failed: %s" % e
    try:
        write(winreg.HKEY_LOCAL_MACHINE)
        return True, "registered for all users: " + dll
    except OSError:
        pass
    if elevate and _register_asio_hklm_elevated(dll):
        return True, ("registered for this user (%s); approve the administrator prompt to add "
                      "the machine-wide ASIO entry" % dll)
    return True, ("registered for this user (%s); DAWs that only scan HKLM\\SOFTWARE\\ASIO need "
                  "the machine-wide entry: click Register again and approve the administrator "
                  "prompt (or run tools\\virtual_asio\\register_asio.cmd as administrator)" % dll)


def audio_device_label(value):
    """Human-readable output name for status text."""
    value = value or ""
    if value.startswith("asio:"):
        return "ASIO " + value[5:]
    if value:
        return value
    return "the Windows default output"


def linkaudio_helper_path():
    """Stable path for linkaudio-rx.exe (same path each run, so Windows Firewall asks once)."""
    src = linkaudio_helper_source()
    if not src:
        return None
    if not getattr(sys, "frozen", False):
        return src
    try:
        blob = open(src, "rb").read()
        digest = hashlib.sha256(blob).hexdigest()[:8]
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.cache")
        folder = os.path.join(base, "MPC Virtual Controller")
        os.makedirs(folder, exist_ok=True)
        dst = os.path.join(folder, "linkaudio-rx.exe")
        try:
            if os.path.exists(dst) and open(dst, "rb").read() == blob:
                return dst
            with open(dst, "wb") as f:
                f.write(blob)
            return dst
        except OSError:
            alt = os.path.join(folder, "linkaudio-rx-%s.exe" % digest)
            if not os.path.exists(alt):
                with open(alt, "wb") as f:
                    f.write(blob)
            return alt
    except Exception:
        return None


class LinkAudioReceiver:
    """Run linkaudio-rx (GPL helper) and fan its PCM records out to local /audio/stream clients."""

    REMOTE_RETRY_MIN = 2.0
    REMOTE_RETRY_MAX = 15.0

    def __init__(self, remote_host=None, remote_user="root"):
        self._lock = threading.Lock()
        self._subs = set()
        self._proc = None
        self._stop = False
        self._channels = []
        self._current = ""
        self.peers = 0
        self.source = ""
        self.rate = 0
        self.nch = 0
        self.last_audio = 0.0
        self.remote_host = remote_host
        self.remote_user = remote_user or "root"
        self.via = "local"
        self.remote_error = ""
        self._watchdog_started = False
        self._local_ok_since = 0.0
        self._fallback_retry_at = 0.0
        self._local_retry_at = 0.0
        self._retry_delay = self.REMOTE_RETRY_MIN
        self._deploying = False

    @staticmethod
    def pick_channel(channels):
        """Pick MPC Main from Akai MPC, else a channel with Main in its name, else the first."""
        for c in channels:
            if "akai" in c[1].lower() and "mpc" in c[2].lower():
                return c[0]
        for c in channels:
            if "main" in c[2].lower():
                return c[0]
        return channels[0][0] if channels else ""

    def subscribe(self):
        q = queue.Queue(maxsize=256)      # ~0.7 s at 44.1 kHz stereo; the player trims tighter
        with self._lock:
            self._subs.add(q)
            self._ensure_started_locked()
            self._ensure_watchdog_locked()
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs.discard(q)

    def status(self):
        with self._lock:
            return {"running": self._proc is not None and self._proc.poll() is None,
                    "peers": self.peers, "source": self.source, "channels": len(self._channels),
                    "rate": self.rate, "nch": self.nch, "via": self.via,
                    "remote_error": self.remote_error}

    def _ensure_started_locked(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        exe = linkaudio_helper_path()
        if not exe:
            return
        try:
            p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, creationflags=_no_window())
        except Exception:
            return
        self._proc = p
        self.via = "local"
        self._current = ""
        self._local_ok_since = time.monotonic()
        self._fallback_retry_at = 0.0
        self._local_retry_at = 0.0
        self._retry_delay = self.REMOTE_RETRY_MIN
        threading.Thread(target=self._read_status, args=(p,), daemon=True).start()
        threading.Thread(target=self._read_audio, args=(p,), daemon=True).start()

    def _ensure_watchdog_locked(self):
        if self._watchdog_started or not self.remote_host or self._stop:
            return
        self._watchdog_started = True
        if not self._local_ok_since:
            self._local_ok_since = time.monotonic()
        threading.Thread(target=self._remote_watchdog, daemon=True).start()

    def _remote_ssh_target(self):
        return "%s@%s" % (self.remote_user or "root", self.remote_host)

    def _launch_remote_receiver(self):
        """Upload/run the armv7 receiver on the MPC; used when local LAN multicast sees no peers."""
        if not self.remote_host:
            return None
        src = linkaudio_remote_helper_path()
        if not src:
            self.remote_error = "MPC-side receiver helper is missing"
            return None
        try:
            local_size = os.path.getsize(src)
        except Exception:
            return None
        target = self._remote_ssh_target()
        try:
            cmd = ("echo ARCH:$(uname -m); echo SEND:$(pidof mpcLinkAudio 2>/dev/null); "
                   "echo SIZE:$(stat -c %%s %s 2>/dev/null || echo 0)" % REMOTE_LINK_AUDIO_PATH)
            r = subprocess.run(["ssh", *SSH_OPTS, target, cmd], capture_output=True,
                               timeout=12, creationflags=_no_window())
            text = (r.stdout or b"").decode("utf-8", "replace")
            info = {}
            for line in text.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    info[k.strip()] = v.strip()
            arch = info.get("ARCH", "")
            if not (arch.startswith("armv7") or arch.startswith("armv8l")):
                self.remote_error = "MPC-side receiver needs an armv7 MPC (found %s)" % (arch or "unknown")
                return None
            if not info.get("SEND"):
                self.remote_error = "MPC LINK AUDIO is not running on the MPC"
                return None
            if info.get("SIZE") != str(local_size):
                with open(src, "rb") as f:
                    blob = f.read()
                up = subprocess.run(["ssh", *SSH_OPTS, target,
                                     "cat > %s && chmod +x %s" % (REMOTE_LINK_AUDIO_PATH, REMOTE_LINK_AUDIO_PATH)],
                                    input=blob, capture_output=True, timeout=45,
                                    creationflags=_no_window())
                if up.returncode != 0:
                    self.remote_error = "could not upload the MPC-side receiver"
                    return None
            return subprocess.Popen(["ssh", *SSH_OPTS, target, "exec " + REMOTE_LINK_AUDIO_PATH],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, creationflags=_no_window())
        except Exception as e:
            self.remote_error = "MPC-side receiver failed: %s" % e
            return None

    def _supervise_relay(self):
        """One watchdog pass: restart a dead local helper, fall back, or reconnect the remote relay."""
        now = time.monotonic()
        with self._lock:
            if self._stop or self._deploying:
                return
            p = self._proc
            alive = p is not None and p.poll() is None
            if self.via == "remote":
                if alive or now < self._fallback_retry_at:
                    return
                # The SSH relay or its remote receiver exited: relaunch it below.
                self._deploying = True
            else:
                if not alive:
                    # The local helper exited: restart it on a short delay.
                    if now >= self._local_retry_at:
                        self._local_retry_at = now + 2.0
                        self._ensure_started_locked()
                    return
                if self.peers > 0 or self._channels:
                    self._local_ok_since = now
                    return
                if now < self._fallback_retry_at or now - self._local_ok_since < 5.0:
                    return
                self._deploying = True
        err = None
        try:
            new_p = self._launch_remote_receiver()
        except Exception as e:
            new_p = None
            err = str(e)
        old = None
        with self._lock:
            self._deploying = False
            if new_p is None:
                if err:
                    self.remote_error = "MPC-side receiver failed: %s" % err
                delay = self._retry_delay
                self._fallback_retry_at = time.monotonic() + delay
                self._retry_delay = min(self.REMOTE_RETRY_MAX, delay * 2.0)
                return
            if self._stop:
                try:
                    new_p.terminate()
                except Exception:
                    pass
                return
            old = self._proc
            self._proc = new_p
            self.via = "remote"
            self.remote_error = ""
            self._channels = []
            self._current = ""
            self.peers = 0
            self.source = ""
            self.rate = 0
            self.nch = 0
            self._fallback_retry_at = 0.0
            self._local_retry_at = 0.0
            self._retry_delay = self.REMOTE_RETRY_MIN
        if old is not None and old is not new_p:
            try:
                self._send(old, "quit")
            except Exception:
                pass
            try:
                if old.poll() is None:
                    old.terminate()
            except Exception:
                pass
            self._dispose_proc(old)
        threading.Thread(target=self._read_status, args=(new_p,), daemon=True).start()
        threading.Thread(target=self._read_audio, args=(new_p,), daemon=True).start()

    def _remote_watchdog(self):
        while not self._stop:
            time.sleep(0.5)
            try:
                self._supervise_relay()
            except Exception as e:
                with self._lock:
                    self._deploying = False
                    self.remote_error = "MPC-side receiver failed: %s" % e
                time.sleep(1.0)

    @staticmethod
    def _dispose_proc(p):
        if p is None:
            return
        for f in (getattr(p, "stdin", None), getattr(p, "stdout", None), getattr(p, "stderr", None)):
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass

    def _send(self, p, line):
        try:
            p.stdin.write((line + "\n").encode("ascii"))
            p.stdin.flush()
        except Exception:
            pass

    @staticmethod
    def _read_exact(f, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = f.read(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _read_status(self, p):
        in_list = False
        chans = []
        try:
            while not self._stop:
                raw = p.stderr.readline()
                if not raw:
                    break
                if p is not self._proc:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("peers "):
                    try:
                        self.peers = int(line.split(None, 1)[1])
                    except Exception:
                        pass
                elif line == "chs":
                    in_list = True
                    chans = []
                elif in_list and line.startswith("ch "):
                    parts = line[3:].split("\t")
                    if len(parts) >= 3:
                        chans.append((parts[0].strip(), parts[1].strip(), parts[2].strip()))
                elif line == "end":
                    in_list = False
                    self._channels = chans
                    pick = self.pick_channel(chans)
                    if pick and pick != self._current:
                        self._current = pick
                        self._send(p, "sub " + pick)
                        self.source = next(("%s - %s" % (c[1], c[2]) for c in chans if c[0] == pick), pick)
                    elif not pick and self._current:
                        self._current = ""
                        self.source = ""
                        self._send(p, "off")
                elif line.startswith("sub "):
                    self._current = line[4:].strip()
        except Exception:
            pass

    def _read_audio(self, p):
        out = p.stdout
        try:
            while not self._stop:
                hdr = self._read_exact(out, 16)
                if hdr is None:
                    break
                if p is not self._proc:
                    break
                if hdr[0:2] != b"LA":
                    continue
                nch = hdr[2]
                frames = struct.unpack_from("<H", hdr, 4)[0]
                rate = struct.unpack_from("<I", hdr, 8)[0]
                size = nch * frames * 2
                if size > 4 * 1024 * 1024:
                    break
                payload = self._read_exact(out, size) if size else b""
                if payload is None:
                    break
                rec = hdr + payload
                with self._lock:
                    self.rate, self.nch = rate, nch
                    self.last_audio = time.monotonic()
                    subs = list(self._subs)
                for q in subs:
                    try:
                        q.put_nowait(rec)
                    except queue.Full:
                        try:
                            q.get_nowait()
                            q.put_nowait(rec)
                        except Exception:
                            pass
        except Exception:
            pass

    def close(self):
        self._stop = True
        p = self._proc
        self._proc = None
        if p is not None:
            try:
                self._send(p, "quit")
            except Exception:
                pass
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        self._dispose_proc(p)


class _WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", ctypes.c_uint16),
        ("nChannels", ctypes.c_uint16),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_uint16),
        ("wBitsPerSample", ctypes.c_uint16),
        ("cbSize", ctypes.c_uint16),
    ]


class _WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", ctypes.c_uint32),
        ("dwBytesRecorded", ctypes.c_uint32),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", ctypes.c_uint32),
        ("dwLoops", ctypes.c_uint32),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


class _WAVEOUTCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.c_uint16),
        ("wPid", ctypes.c_uint16),
        ("vDriverVersion", ctypes.c_uint32),
        ("szPname", ctypes.c_wchar * 32),
        ("dwFormats", ctypes.c_uint32),
        ("wChannels", ctypes.c_uint16),
        ("wReserved1", ctypes.c_uint16),
        ("dwSupport", ctypes.c_uint32),
    ]


_WINMM = None
_WINMM_ERROR = None


def _load_winmm():
    global _WINMM, _WINMM_ERROR
    if _WINMM is not None or _WINMM_ERROR:
        return _WINMM
    try:
        w = ctypes.WinDLL("winmm")
        u32 = ctypes.c_uint32
        w.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint,
                                  ctypes.POINTER(_WAVEFORMATEX), ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_uint]
        w.waveOutOpen.restype = ctypes.c_uint
        w.waveOutPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), ctypes.c_uint]
        w.waveOutPrepareHeader.restype = ctypes.c_uint
        w.waveOutWrite.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), ctypes.c_uint]
        w.waveOutWrite.restype = ctypes.c_uint
        w.waveOutUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), ctypes.c_uint]
        w.waveOutUnprepareHeader.restype = ctypes.c_uint
        w.waveOutReset.argtypes = [ctypes.c_void_p]
        w.waveOutReset.restype = ctypes.c_uint
        w.waveOutClose.argtypes = [ctypes.c_void_p]
        w.waveOutClose.restype = ctypes.c_uint
        w.waveOutSetVolume.argtypes = [ctypes.c_void_p, u32]
        w.waveOutSetVolume.restype = ctypes.c_uint
        w.waveOutGetNumDevs.argtypes = []
        w.waveOutGetNumDevs.restype = ctypes.c_uint
        w.waveOutGetDevCapsW.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        w.waveOutGetDevCapsW.restype = ctypes.c_uint
        _WINMM = w
    except Exception as e:
        _WINMM_ERROR = str(e)
    return _WINMM


def list_waveout_devices():
    """Names of the Windows waveOut output devices, in device-index order."""
    w = _load_winmm()
    if w is None:
        return []
    try:
        count = int(w.waveOutGetNumDevs())
    except Exception:
        return []
    names = []
    for i in range(max(0, count)):
        caps = _WAVEOUTCAPSW()
        try:
            rc = w.waveOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps))
        except Exception:
            continue
        if rc == 0:
            name = caps.szPname.strip()
            if name:
                names.append(name)
    return names


def resolve_waveout_device(name):
    """waveOut device index for a saved device name; WAVE_MAPPER when default/absent."""
    if not name:
        return WAVE_MAPPER
    names = list_waveout_devices()
    try:
        return names.index(name)
    except ValueError:
        return WAVE_MAPPER


class _WinWaveStream:
    """Stream 16-bit PCM to a Windows waveOut output device."""

    WHDR_DONE = 0x00000001
    CALLBACK_NULL = 0x00000000
    WAVE_MAPPER = WAVE_MAPPER

    def __init__(self, device=""):
        self.device = device or ""
        self.handle = None
        self.pending = []
        self.buffer = bytearray()
        self.nch = 0
        self.rate = 0
        self.error = None
        self.chunks = 0
        self.last_write = 0.0
        self.target = 0
        self.chunk_ms = 0.0
        self.play_end = 0.0

    def _open(self, nch, rate):
        w = _load_winmm()
        if w is None:
            self.error = _WINMM_ERROR or "winmm unavailable"
            return
        h = ctypes.c_void_p()
        fmt = _WAVEFORMATEX()
        fmt.wFormatTag = 1  # WAVE_FORMAT_PCM
        fmt.nChannels = nch
        fmt.nSamplesPerSec = rate
        fmt.wBitsPerSample = 16
        fmt.nBlockAlign = nch * 2
        fmt.nAvgBytesPerSec = rate * fmt.nBlockAlign
        fmt.cbSize = 0
        dev_id = resolve_waveout_device(self.device)
        rc = w.waveOutOpen(ctypes.byref(h), dev_id, ctypes.byref(fmt), None, None, self.CALLBACK_NULL)
        if rc != 0:
            self.error = "waveOutOpen failed (code %d)" % rc
            return
        self.handle = h
        self.nch, self.rate = nch, rate
        self.target = max(nch * 2 * 32, int(rate * nch * 2 * 0.04))
        self.target -= self.target % (nch * 2)
        if self.target < nch * 2:
            self.target = nch * 2
        self.chunk_ms = self.target * 1000.0 / float(rate * nch * 2)
        self.play_end = 0.0
        self.buffer.clear()
        self.error = None

    def _reap(self):
        if self.handle is None:
            return
        w = _WINMM
        keep = []
        for hdr, buf, end in self.pending:
            if hdr.dwFlags & self.WHDR_DONE:
                try:
                    w.waveOutUnprepareHeader(self.handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                except Exception:
                    pass
            else:
                keep.append((hdr, buf, end))
        self.pending = keep

    def _write_chunk(self, chunk, stop):
        w = _WINMM
        self._reap()
        while len(self.pending) >= 4:
            if stop.is_set():
                return
            time.sleep(0.004)
            self._reap()
        if stop.is_set() or self.handle is None or w is None:
            return
        try:
            buf = ctypes.create_string_buffer(chunk, len(chunk))
            hdr = _WAVEHDR()
            hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
            hdr.dwBufferLength = len(chunk)
            rc = w.waveOutPrepareHeader(self.handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
            if rc != 0:
                self.error = "waveOutPrepareHeader failed (code %d)" % rc
                return
            rc = w.waveOutWrite(self.handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
            if rc != 0:
                self.error = "waveOutWrite failed (code %d)" % rc
                try:
                    w.waveOutUnprepareHeader(self.handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                except Exception:
                    pass
                return
            now = time.monotonic()
            start = max(now, self.play_end)
            self.play_end = start + self.chunk_ms / 1000.0
            self.pending.append((hdr, buf, self.play_end))
            self.chunks += 1
            self.last_write = now
        except Exception as e:
            self.error = "waveOut error: %s" % e

    def queued_ms(self):
        """Estimated audio currently buffered between arriving records and the speaker."""
        now = time.monotonic()
        q = max(0.0, self.play_end - now) * 1000.0
        if self.rate and self.nch:
            q += len(self.buffer) * 1000.0 / float(self.rate * self.nch * 2)
        return q

    def feed_record(self, rec, stop):
        if len(rec) < 16 or rec[:2] != b"LA":
            return
        nch = rec[2]
        frames = struct.unpack_from("<H", rec, 4)[0]
        rate = struct.unpack_from("<I", rec, 8)[0]
        size = nch * frames * 2
        if nch < 1 or rate < 8000 or size <= 0 or len(rec) < 16 + size:
            return
        payload = rec[16:16 + size]
        if nch > 2:
            # Keep the first two channels (Link Audio Main is stereo).
            try:
                arr = struct.unpack("<%dh" % (nch * frames), payload)
                out = []
                for i in range(0, len(arr), nch):
                    out.append(arr[i])
                    out.append(arr[i + 1])
                payload = struct.pack("<%dh" % len(out), *out)
                nch = 2
            except Exception:
                return
        if self.handle is None or self.nch != nch or self.rate != rate:
            self.close()
            self._open(nch, rate)
            if self.handle is None:
                return
        self.buffer.extend(payload)
        block = nch * 2
        while len(self.buffer) >= self.target:
            cut = self.target - (self.target % block)
            if cut <= 0:
                cut = self.target
            chunk = bytes(self.buffer[:cut])
            del self.buffer[:cut]
            self._write_chunk(chunk, stop)
            if stop.is_set():
                return

    def close(self):
        w = _WINMM
        h = self.handle
        if h is None:
            self.pending = []
            self.buffer.clear()
            self.handle = None
            return
        if w is not None:
            try:
                w.waveOutReset(h)
            except Exception:
                pass
            self._reap()
            for hdr, buf, end in self.pending:
                try:
                    w.waveOutUnprepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                except Exception:
                    pass
            self.pending = []
            try:
                w.waveOutClose(h)
            except Exception:
                pass
        self.handle = None
        self.buffer.clear()


class _AsioStream:
    """Stream stereo 16-bit PCM to an ASIO driver through the bundled asio_out helper."""

    def __init__(self, device):
        self.device = device or ""
        self.proc = None
        self.error = None
        self.chunks = 0
        self.rate = 0
        self.nch = 0
        self.buffer = 0
        self.last_write = 0.0
        self._latency_ms = 0.0
        self._ready = None
        self._line_thread = None
        self._closed = False

    def _start(self, rate):
        self.close()
        self.error = None
        self.chunks = 0
        self.rate = 0
        self.nch = 0
        self._latency_ms = 0.0
        self._closed = False
        clsid = resolve_asio_device(self.device)
        if not clsid:
            self.error = "ASIO driver not found: %s" % self.device
            return False
        exe = asio_helper_path()
        if not exe:
            self.error = "ASIO helper (asio_out.exe) is missing"
            return False
        try:
            p = subprocess.Popen([exe, clsid, "%d" % int(rate)], stdin=subprocess.PIPE,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                 creationflags=_no_window())
        except Exception as e:
            self.error = "ASIO helper failed to start: %s" % e
            return False
        self.proc = p
        ready = threading.Event()
        self._ready = ready
        self._line_thread = threading.Thread(target=self._read_lines, args=(p, ready), daemon=True)
        self._line_thread.start()
        if not ready.wait(5.0):
            if p.poll() is None:
                self.error = "ASIO driver did not start"
                try:
                    p.kill()
                except Exception:
                    pass
            elif not self.error:
                self.error = "ASIO helper exited (%s)" % p.returncode
            self.close()
            return False
        if self.error:
            self.close()
            return False
        self.rate = int(rate)
        self.nch = 2
        return True

    def _read_lines(self, p, ready):
        try:
            for raw in iter(p.stderr.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                if line.startswith("READY"):
                    fields = {}
                    for part in line.split()[1:]:
                        if "=" in part:
                            k, v = part.split("=", 1)
                            fields[k] = v
                    try:
                        buf = float(fields.get("buffer", "0"))
                        r = float(fields.get("rate", "0"))
                        pref = float(fields.get("prefill", "0"))
                        if buf > 0:
                            self.buffer = int(buf)
                        if buf > 0 and r > 0:
                            self._latency_ms = (buf + max(0.0, pref)) * 1000.0 / r
                    except Exception:
                        pass
                    ready.set()
                elif line.startswith("ERROR"):
                    self.error = line[5:].strip() or "ASIO device error"
                    ready.set()
        except Exception:
            pass
        finally:
            try:
                p.stderr.close()
            except Exception:
                pass
            if ready is not None and not ready.is_set():
                if not self.error:
                    code = p.poll()
                    self.error = "ASIO helper exited%s" % ((" (%s)" % code) if code is not None else "")
                ready.set()
            elif not self._closed and self.error is None:
                code = p.poll()
                if code is not None:
                    self.error = "ASIO helper exited (%s)" % code

    def _reap(self):
        if self.proc is not None and self.proc.poll() is not None and not self._closed and self.error is None:
            self.error = "ASIO helper exited (%s)" % self.proc.returncode

    def queued_ms(self):
        return max(0.0, float(self._latency_ms))

    def feed_record(self, rec, stop):
        if len(rec) < 16 or rec[:2] != b"LA":
            return
        nch = rec[2]
        frames = struct.unpack_from("<H", rec, 4)[0]
        rate = struct.unpack_from("<I", rec, 8)[0]
        size = nch * frames * 2
        if nch < 1 or rate < 8000 or size <= 0 or len(rec) < 16 + size:
            return
        payload = rec[16:16 + size]
        if nch == 1:
            try:
                arr = struct.unpack("<%dh" % frames, payload)
                out = []
                for s in arr:
                    out.append(s)
                    out.append(s)
                payload = struct.pack("<%dh" % (frames * 2), *out)
            except Exception:
                return
        elif nch > 2:
            try:
                arr = struct.unpack("<%dh" % (nch * frames), payload)
                out = []
                for i in range(0, len(arr), nch):
                    out.append(arr[i])
                    out.append(arr[i + 1])
                payload = struct.pack("<%dh" % len(out), *out)
            except Exception:
                return
        if self.error:
            return
        if self.proc is None or self.proc.poll() is not None:
            if self.proc is not None:
                self.error = "ASIO helper exited (%s)" % self.proc.returncode
                return
            if not self._start(rate):
                return
        elif self.rate != int(rate):
            if not self._start(rate):
                return
        if self.error or self.proc is None:
            return
        try:
            self.proc.stdin.write(payload)
            self.proc.stdin.flush()
            self.chunks += 1
            self.last_write = time.monotonic()
        except Exception as e:
            self.error = self.error or ("ASIO write failed: %s" % e)

    def close(self):
        self._closed = True
        p = self.proc
        self.proc = None
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.close()
            except Exception:
                pass
            try:
                p.wait(timeout=1.0)
            except Exception:
                try:
                    p.terminate()
                except Exception:
                    pass
                try:
                    p.wait(timeout=1.0)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
            t = self._line_thread
            if t is not None and t is not threading.current_thread():
                try:
                    t.join(timeout=1.0)
                except Exception:
                    pass
            try:
                if p.stderr:
                    p.stderr.close()
            except Exception:
                pass


TAP_PORT = 9105
TAP_PAIR_LABELS = [("all", "Mixer (all outputs)")] + [
    (str(i), "Out %d/%d" % (2 * i + 1, 2 * i + 2)) for i in range(16)]

# Virtual mixer for the 16 stereo engine output pairs (Out 1/2..31/32) the direct tap sends.
MIXER_PAIRS = 16
MIXER_MAX_GAIN = 2.0            # 0..200% per channel and master; 1.0 = 0 dB (unity)


def default_mixer_state():
    """Fresh mixer state: Out 1/2 (main out) at unity, every other pair at 0."""
    chans = [{"gain": 0.0, "pan": 0.0, "mute": False, "solo": False} for _ in range(MIXER_PAIRS)]
    chans[0]["gain"] = 1.0
    return {"master": 1.0, "channels": chans}


def normalize_mixer_state(data):
    """Validate a config.json "mixer" value and fill missing fields with defaults."""
    st = default_mixer_state()
    if not isinstance(data, dict):
        return st
    try:
        st["master"] = max(0.0, min(MIXER_MAX_GAIN, float(data.get("master", 1.0))))
    except (TypeError, ValueError):
        pass
    chans = data.get("channels")
    if isinstance(chans, list):
        for i in range(min(MIXER_PAIRS, len(chans))):
            c = chans[i]
            if not isinstance(c, dict):
                continue
            try:
                st["channels"][i]["gain"] = max(0.0, min(MIXER_MAX_GAIN,
                                                         float(c.get("gain", st["channels"][i]["gain"]))))
            except (TypeError, ValueError):
                pass
            try:
                st["channels"][i]["pan"] = max(-1.0, min(1.0, float(c.get("pan", 0.0))))
            except (TypeError, ValueError):
                pass
            st["channels"][i]["mute"] = bool(c.get("mute", False))
            st["channels"][i]["solo"] = bool(c.get("solo", False))
    return st


class OutputMixer:
    """Stereo mixdown of the 16 MPC engine output pairs for local playback (direct tap).

    Per pair: gain (0..2), balance/pan (-1 = left .. +1 = right), mute, solo; plus a master
    gain. The gains exposed to the audio thread are Q15 fixed-point ints (32768 = unity) for
    the currently audible channels only, recomputed whenever the state changes. The raw 32
    channels are still what the MPC Virtual ASIO ring receives; the mixer only affects the
    stereo stream played/recorded locally from the direct tap.
    """

    def __init__(self, state=None):
        self._lock = threading.Lock()
        self._state = normalize_mixer_state(state)
        self.revision = 0
        self._gains = []
        with self._lock:
            self._recompute_locked()

    def _recompute_locked(self):
        chans = self._state["channels"]
        any_solo = any(c["solo"] and not c["mute"] for c in chans)
        master = float(self._state["master"])
        gains = []
        for i, c in enumerate(chans):
            if c["mute"] or (any_solo and not c["solo"]):
                continue
            g = float(c["gain"]) * master
            if g <= 0.0:
                continue
            pan = float(c["pan"])
            gl = g * (1.0 if pan <= 0 else 1.0 - pan)
            gr = g * (1.0 if pan >= 0 else 1.0 + pan)
            il = int(round(gl * 32768))
            ir = int(round(gr * 32768))
            if il > 0 or ir > 0:
                gains.append((i, il, ir))
        self._gains = gains
        self.revision += 1

    def gains(self):
        """List of (pair_index, gainL_q15, gainR_q15) for the audible channels."""
        with self._lock:
            return list(self._gains)

    def snapshot(self):
        with self._lock:
            return {"master": self._state["master"],
                    "channels": [dict(c) for c in self._state["channels"]]}

    def is_audible(self, idx):
        with self._lock:
            return any(k == idx for (k, _l, _r) in self._gains)

    def set_gain(self, idx, gain):
        with self._lock:
            self._state["channels"][idx]["gain"] = max(0.0, min(MIXER_MAX_GAIN, float(gain)))
            self._recompute_locked()

    def set_pan(self, idx, pan):
        with self._lock:
            self._state["channels"][idx]["pan"] = max(-1.0, min(1.0, float(pan)))
            self._recompute_locked()

    def set_mute(self, idx, mute):
        with self._lock:
            self._state["channels"][idx]["mute"] = bool(mute)
            self._recompute_locked()

    def set_solo(self, idx, solo):
        with self._lock:
            self._state["channels"][idx]["solo"] = bool(solo)
            self._recompute_locked()

    def set_master(self, gain):
        with self._lock:
            self._state["master"] = max(0.0, min(MIXER_MAX_GAIN, float(gain)))
            self._recompute_locked()

    def reset(self):
        with self._lock:
            self._state = default_mixer_state()
            self._recompute_locked()


def mix_tap_outputs(samples, nch, nframes, gains):
    """Mix the 16 stereo pairs in an int16 array (nch interleaved channels) to stereo.

    gains: iterable of (pair_index, gainL_q15, gainR_q15), 32768 = unity. Returns an
    array('h') of 2*nframes samples, clipped to int16. Uses numpy when available (the
    all-16-pairs USB mix took ~35 % of a core in pure Python per-sample loops), with a
    pure-stdlib fallback.
    """
    if _np is not None and nframes > 0:
        try:
            arr = _np.frombuffer(samples, dtype="<i2")
            if arr.size >= nframes * nch:
                arr = arr[:nframes * nch].reshape(nframes, nch).astype(_np.int64)
                L = _np.zeros(nframes, dtype=_np.int64)
                R = _np.zeros(nframes, dtype=_np.int64)
                for (k, gl, gr) in gains:
                    base = 2 * k
                    if base >= nch:
                        continue
                    if gl == 32768:
                        L += arr[:, base]
                    elif gl:
                        L += (arr[:, base] * int(gl) + 16384) >> 15
                    if base + 1 < nch:
                        if gr == 32768:
                            R += arr[:, base + 1]
                        elif gr:
                            R += (arr[:, base + 1] * int(gr) + 16384) >> 15
                out = _np.empty((nframes, 2), dtype=_np.int16)
                out[:, 0] = _np.clip(L, -32768, 32767)
                out[:, 1] = _np.clip(R, -32768, 32767)
                res = array.array("h")
                res.frombytes(out.tobytes())
                return res
        except Exception:
            pass
    acc = [0] * (nframes * 2)
    for (k, gl, gr) in gains:
        base = 2 * k
        if base >= nch:
            continue
        has_r = base + 1 < nch
        if gl == 32768 and gr == 32768:
            for i in range(nframes):
                j = i * nch + base
                o = 2 * i
                acc[o] += samples[j]
                if has_r:
                    acc[o + 1] += samples[j + 1]
        else:
            for i in range(nframes):
                j = i * nch + base
                o = 2 * i
                if gl:
                    acc[o] += (samples[j] * gl + 16384) >> 15
                if has_r and gr:
                    acc[o + 1] += (samples[j + 1] * gr + 16384) >> 15
    return array.array("h", [max(-32768, min(32767, v)) for v in acc])


def meter_fraction(peak, floor_db=-60.0):
    """Map a linear peak (0..1) to a 0..1 meter bar length on a dBFS scale (floor_db..0 dB)."""
    try:
        p = float(peak)
    except (TypeError, ValueError):
        return 0.0
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    db = 20.0 * math.log10(p)
    if db <= floor_db:
        return 0.0
    return min(1.0, (db - floor_db) / (0.0 - floor_db))

# MPC Virtual ASIO ring (Local\MPCVC-Tap) feed: exclusive choice, saved as asio_share (tap) and
# usb_capture_publish (usb); both false = off.
ASIO_FEED_LABELS = {
    "off": "Off",
    "tap": "SSH/LAN engine tap (all 32 channels)",
    "usb": "USB audio capture (MPC outputs over USB)",
}

# Shared memory ring read by the virtual ASIO driver (tools/virtual_asio/mpc_virtual_asio.cpp).
TAP_SHM_NAME = "Local\\MPCVC-Tap"
TAP_SHM_RING_FRAMES = 88200
TAP_SHM_CHANNELS = 32
TAP_SHM_MAGIC = 0x3153564D          # 'MVS1'
TAP_SHM_HEADER = 32


class TapSharedPublisher:
    """Publish 32-channel engine tap blocks into Local\\MPCVC-Tap for mpc_virtual_asio.dll.

    Layout: 32-byte header (magic u32, writePos u32 volatile, ringFrames u32, channels u32,
    rate u32, pad[3]) followed by int16 ring[ringFrames][channels] interleaved; channel 0
    is Out 1 L. writePos is the frame index of the next frame to write (wraps at
    ringFrames). Taps with fewer than 32 channels are widened with zeroes.
    """

    def __init__(self, name=TAP_SHM_NAME):
        self._name = name
        self._lock = threading.Lock()
        self._handle = None
        self._view = None
        self._ring = 0
        self._wp = None
        self._write_pos = 0
        self.blocks = 0
        self.error = "" if os.name == "nt" else "shared memory needs Windows"

    def _open(self):
        if self._view is not None:
            return True
        if os.name != "nt":
            return False
        try:
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateFileMappingW.restype = wintypes.HANDLE
            k32.CreateFileMappingW.argtypes = (wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                                               wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR)
            k32.MapViewOfFile.restype = wintypes.LPVOID
            k32.MapViewOfFile.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                          wintypes.DWORD, ctypes.c_size_t)
            row = TAP_SHM_CHANNELS * 2
            size = TAP_SHM_HEADER + TAP_SHM_RING_FRAMES * row
            h = k32.CreateFileMappingW(wintypes.HANDLE(-1), None, 0x04, 0, size, self._name)
            if not h:
                self.error = "CreateFileMapping failed (%d)" % ctypes.get_last_error()
                return False
            view = k32.MapViewOfFile(h, 0x0002 | 0x0004, 0, 0, size)
            if not view:
                self.error = "MapViewOfFile failed (%d)" % ctypes.get_last_error()
                k32.CloseHandle(h)
                return False
            hdr = struct.pack("<IIIII", TAP_SHM_MAGIC, 0, TAP_SHM_RING_FRAMES, TAP_SHM_CHANNELS, 44100)
            ctypes.memmove(view, hdr, len(hdr))
            self._handle, self._view, self._write_pos = h, view, 0
            self._wp = ctypes.c_uint32.from_address(view + 4)
            self._ring = view + TAP_SHM_HEADER
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def publish(self, nch, frames, rate, payload):
        """Write one interleaved int16 block (nch channels x frames) into the ring."""
        with self._lock:
            if not self._open():
                return False
            if frames < 1 or frames > TAP_SHM_RING_FRAMES or nch < 1 or nch > TAP_SHM_CHANNELS:
                return False
            row = TAP_SHM_CHANNELS * 2
            if nch == TAP_SHM_CHANNELS:
                data = payload
            else:
                src = nch * 2
                wide = bytearray(frames * row)
                mv = memoryview(wide)
                for i in range(frames):
                    mv[i * row:i * row + src] = payload[i * src:(i + 1) * src]
                data = bytes(wide)
            if len(data) != frames * row:
                return False
            pos = self._write_pos
            first = min(frames, TAP_SHM_RING_FRAMES - pos)
            ctypes.memmove(self._ring + pos * row, data, first * row)
            rest = frames - first
            if rest:
                ctypes.memmove(self._ring, data[first * row:], rest * row)
            pos = (pos + frames) % TAP_SHM_RING_FRAMES
            self._write_pos = pos
            self._wp.value = pos
            self.blocks += 1
            return True


class UsbCaptureBridge:
    """Publish the MPC USB Audio capture (engine output pairs over USB) into Local\\MPCVC-Tap.

    With the 32-channel USB gadget two capture endpoints exist: "MPC USB Audio" (engine
    Out 1/2..15/16, 16 ch) and "MPC USB Audio 2" (Out 17/18..31/32, 16 ch). Both are opened
    (WASAPI shared, float 44.1 kHz) and merged into 32 interleaved int16 channels for the
    MPC Virtual ASIO ring and the Mixer meters; channels 0/1 (Out 1/2) feed the stereo
    DesktopAudioPlayer. Older single-endpoint gadgets (2/4/16 ch) still work (a 4-channel
    gadget carries out1,out2,in1,in2: only its first two channels are used).
    """

    # USB capture watchdog: reopen the WASAPI streams after a stall, then (if the Windows
    # capture endpoint is still dead but present) rebind the MPC's USB gadget over SSH.
    WATCH_STALL = 3.0
    WATCH_RESTART_WAIT = 4.0
    WATCH_RESET_COOLDOWN = 90.0
    WATCH_RESET_GRACE = 8.0
    WATCH_MAX_RESETS = 2
    WATCH_BACKOFF = 180.0

    def __init__(self):
        self.running = False
        self.error = ""
        self.blocks = 0
        self.peak = 0.0
        self.channels = 0
        self.rate = 0
        self.device = ""
        self.publisher = TapSharedPublisher()
        self.share = True                       # publish the 32-ch ring for MPC Virtual ASIO
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._subs = set()                      # queues of LA PCM records for DesktopAudioPlayer
        self.metering = False                   # set by the Mixer window for signal bars
        self.meter_peak = 0.0
        self.meter_peaks = [0.0] * MIXER_PAIRS
        self.meter_time = 0.0
        self.mixer = None           # OutputMixer: stereo playback mix of the 16 USB output pairs
        self.gadget_reset = None    # callable: rebind the MPC USB gadget (SSH), set by the App
        self.recovery = ""          # status text while the capture watchdog is recovering
        self.last_block_time = 0.0
        self._started_at = 0.0
        self._life_lock = threading.Lock()
        self._watch_stop = threading.Event()
        self._watch_thread = None
        self._rec_state = "idle"
        self._rec_t0 = 0.0
        self._last_restart = 0.0
        self._last_gadget_reset = 0.0
        self._gadget_resets = 0

    def meters(self):
        """(per_pair_peaks[16], mix_peak, live) for the Mixer window when USB audio plays."""
        age = time.monotonic() - self.meter_time if self.meter_time else 999.0
        if age > 0.6:
            return [0.0] * MIXER_PAIRS, 0.0, False
        peaks = list(getattr(self, "meter_peaks", None) or [])
        if len(peaks) < MIXER_PAIRS:
            peaks += [0.0] * (MIXER_PAIRS - len(peaks))
        if not any(peaks) and self.meter_peak:
            peaks[0] = float(self.meter_peak)
        mixpk = max(peaks) if peaks else 0.0
        return peaks, mixpk, True

    def subscribe(self):
        q = queue.Queue(maxsize=256)
        with self._lock:
            self._subs.add(q)
        self.start()
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs.discard(q)

    def enable_share(self):
        """Publish the USB capture (MPC outputs) into Local\\MPCVC-Tap for MPC Virtual ASIO."""
        self.share = True
        self.start()

    def disable_share(self):
        """Stop publishing to the virtual ASIO ring; stop the capture thread too when no
        player is subscribed to the USB source."""
        self.share = False
        with self._lock:
            has_subs = bool(self._subs)
        if not has_subs:
            self.stop()

    def probe(self, timeout=1.5):
        """Start the bridge and report True once USB capture frames flow."""
        self.start()
        deadline = time.monotonic() + max(0.2, float(timeout))
        b0 = self.blocks
        while time.monotonic() < deadline:
            if self.blocks > b0 or (self.running and self.rate):
                return True
            if self.error:
                return False
            time.sleep(0.05)
        return False

    def start(self):
        with self._life_lock:
            if self._thread is not None and self._thread.is_alive():
                self._ensure_watchdog_locked()
                return
            self._stop = threading.Event()
            self._started_at = time.monotonic()
            self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
            self._thread.start()
            self._ensure_watchdog_locked()

    def _ensure_watchdog_locked(self):
        if self._watch_thread is not None and self._watch_thread.is_alive():
            return
        self._watch_stop = threading.Event()
        self._watch_thread = threading.Thread(target=self._watchdog_loop,
                                              args=(self._watch_stop,), daemon=True)
        self._watch_thread.start()

    def stop(self):
        self._watch_stop.set()
        self._stop.set()
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=1.5)
        w, self._watch_thread = self._watch_thread, None
        if w is not None and w is not threading.current_thread():
            w.join(timeout=1.5)
        self.running = False
        self.recovery = ""
        self._rec_state = "idle"

    def _restart_capture(self):
        """Abandon the current capture thread (it may be stuck in a WASAPI COM call) and
        start a fresh one. The old thread exits when its call returns (its stop event is set)."""
        with self._life_lock:
            old_stop, old_thread = self._stop, self._thread
            old_stop.set()
            if old_thread is not None and old_thread is not threading.current_thread():
                old_thread.join(timeout=1.0)
            self._stop = threading.Event()
            if self.blocks == 0:
                self._started_at = time.monotonic()
            self.running = False
            self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
            self._thread.start()

    def _watchdog_expected(self):
        if self.share:
            return True
        with self._lock:
            return bool(self._subs)

    def _watchdog_loop(self, stop):
        while not stop.is_set():
            stop.wait(1.0)
            if stop.is_set():
                break
            try:
                self._watchdog_tick(time.monotonic())
            except Exception:
                pass

    def _watchdog_tick(self, now):
        """One USB capture watchdog step; returns the action name (exposed for tests).

        When WASAPI capture frames stop while an MPC USB Audio capture endpoint is present:
        1) restart the capture streams in-process;
        2) if they are still dead, rebind the MPC's USB audio gadget over SSH (same effect as
           unplugging/replugging the MPC USB audio device), then let the retry loop reopen.
        Missing endpoints (MPC reboot, USB detached) are not reset; the capture loop retries.
        """
        if not self._watchdog_expected():
            self._rec_state = "idle"
            self.recovery = ""
            return ""
        last = self.last_block_time or self._started_at or now
        if now - last <= self.WATCH_STALL:
            # frames are flowing (or still within the startup grace)
            if self.blocks > 0 and (self._rec_state != "idle" or self.recovery):
                self._rec_state = "idle"
                self.recovery = ""
                self._gadget_resets = 0
                if self.error and "capture" in self.error.lower():
                    self.error = ""
            return ""
        # stalled: no capture block for more than WATCH_STALL seconds
        if self._rec_state == "idle":
            if not self._find_endpoints():
                self.recovery = "waiting for the MPC USB device"
                return ""
            self._rec_state = "restart_wait"
            self._rec_t0 = now
            self._last_restart = now
            self.recovery = "reopening USB capture"
            self._restart_capture()
            return "restart"
        if self._rec_state == "restart_wait":
            if now - self._rec_t0 < self.WATCH_RESTART_WAIT:
                return ""
            if not self._find_endpoints():
                self._rec_state = "reset_wait"
                self._rec_t0 = now
                self.recovery = "waiting for the MPC USB device"
                return ""
            can_reset = (callable(self.gadget_reset)
                         and self._gadget_resets < self.WATCH_MAX_RESETS
                         and now - self._last_gadget_reset >= self.WATCH_RESET_COOLDOWN)
            if can_reset:
                self._gadget_resets += 1
                self._last_gadget_reset = now
                self._rec_state = "reset_wait"
                self._rec_t0 = now
                self.recovery = "resetting MPC USB audio"
                try:
                    self.gadget_reset()
                except Exception as e:
                    self.recovery = "USB audio reset failed: %s" % e
                return "gadget_reset"
            self._rec_state = "backoff"
            self._rec_t0 = now
            if self._gadget_resets >= self.WATCH_MAX_RESETS:
                self.recovery = "USB capture stalled - reattach the MPC USB device"
                self.error = "MPC USB Audio capture stalled"
            else:
                self.recovery = "USB capture stalled"
            return "backoff"
        if self._rec_state == "reset_wait":
            # Give the USB device time to re-enumerate and the capture streams to restart.
            if now - self._rec_t0 < self.WATCH_RESET_GRACE:
                return ""
            if not self._find_endpoints():
                self.recovery = "waiting for the MPC USB device"
                if now - self._rec_t0 >= self.WATCH_RESET_COOLDOWN:
                    self._rec_state = "idle"
                return ""
            self._restart_capture()
            self._rec_state = "restart_wait"
            self._rec_t0 = now
            self.recovery = "reopening USB capture"
            return "restart"
        if self._rec_state == "backoff":
            if now - self._rec_t0 >= self.WATCH_BACKOFF:
                self._rec_state = "idle"
                self._gadget_resets = 0
                self.recovery = ""
            return ""
        return ""

    def status(self):
        return {"running": self.running, "error": self.error, "blocks": self.blocks,
                "peak": round(self.peak, 4), "channels": self.channels, "rate": self.rate,
                "device": self.device, "via": "usb",
                "source": "MPC USB Audio capture (MPC outputs over USB)",
                "nch": 2, "peers": 1 if self.running else 0,
                "remote_error": self.error,
                "recovery": self.recovery}

    @staticmethod
    def _find_endpoints():
        """Active capture endpoints of the MPC USB Audio gadget, primary first.

        Returns dicts {devid, name, desc, role}: role 0 = "MPC USB Audio" (Out 1/2..15/16),
        role 1 = "MPC USB Audio 2" (Out 17/18..31/32, optional second USB function).
        """
        import winreg
        root = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture"
        try:
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root)
        except Exception:
            return []
        prim, sec = [], []
        for i in range(winreg.QueryInfoKey(k)[0]):
            g = winreg.EnumKey(k, i)
            try:
                with winreg.OpenKey(k, g) as ek:
                    if winreg.QueryValueEx(ek, "DeviceState")[0] != 1:
                        continue
                with winreg.OpenKey(k, g + r"\Properties") as pk:
                    desc = winreg.QueryValueEx(pk, "{b3f8fa53-0004-438e-9003-51a46e139bfc},6")[0]
                    name = winreg.QueryValueEx(pk, "{a45c254e-df1c-4efd-8020-67d146a850e0},2")[0]
                if "MPC USB Audio" not in desc:
                    continue
                ep = {"devid": "{0.0.1.00000000}.%s" % g, "name": name, "desc": desc}
                if "MPC USB Audio 2" in desc:
                    sec.append(dict(ep, role=1))
                else:
                    prim.append(dict(ep, role=0))
            except Exception:
                continue
        out = []
        if prim:
            out.append(prim[0])
        if sec:
            out.append(sec[0])
        return out

    def _run(self, stop):
        while not stop.is_set():
            try:
                if self._capture_loop(stop):
                    break
            except Exception as e:
                if not stop.is_set():
                    self.error = str(e)
            if not stop.is_set():
                stop.wait(1.0)
        if self._stop is stop:
            self.running = False

    def _capture_loop(self, stop=None):
        """Returns True when stopped normally (or device missing is a retry: returns False)."""
        if stop is None:
            stop = self._stop
        eps = self._find_endpoints()
        if not eps:
            self.error = "MPC USB Audio capture endpoint not found"
            return False
        import mvc_inputs as mi_
        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx(None, 0)
        enum = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(mi_._guid(mi_._CLSID_MMDEVICE_ENUM)), None, 23,
                                    ctypes.byref(mi_._guid(mi_._IID_MMDEVICE_ENUM)), ctypes.byref(enum))
        if hr != 0 or not enum.value:
            self.error = "CoCreateInstance failed 0x%08x" % (hr & 0xffffffff)
            return False
        k32 = ctypes.windll.kernel32
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.WaitForMultipleObjects.restype = wintypes.DWORD
        k32.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        def open_one(ep):
            dev = ctypes.c_void_p()
            hr = mi_._com_call(enum, 5, ctypes.c_long, [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)],
                               ep["devid"], ctypes.byref(dev))
            if hr != 0 or not dev.value:
                raise RuntimeError("GetDevice failed 0x%08x" % (hr & 0xffffffff))
            client = ctypes.c_void_p()
            iid = mi_._guid(mi_._IID_IAUDIO_CLIENT)
            hr = mi_._com_call(dev, 3, ctypes.c_long,
                               [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                               ctypes.byref(iid), 23, None, ctypes.byref(client))
            if hr != 0 or not client.value:
                raise RuntimeError("Activate(IAudioClient) failed 0x%08x" % (hr & 0xffffffff))
            pfmt = ctypes.c_void_p()
            hr = mi_._com_call(client, 8, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(pfmt))
            if hr != 0 or not pfmt.value:
                raise RuntimeError("GetMixFormat failed 0x%08x" % (hr & 0xffffffff))
            wf = ctypes.cast(pfmt, ctypes.POINTER(mi_._WAVEFORMATEX)).contents
            tag, nch, rate, bps = wf.wFormatTag, wf.nChannels, wf.nSamplesPerSec, wf.wBitsPerSample
            is_float = (tag == 3)
            if tag == 0xFFFE:
                sub = ctypes.string_at(ctypes.cast(pfmt, ctypes.c_void_p).value + 24, 16)
                is_float = (bytes(sub) == bytes(mi_._guid(mi_._SUBTYPE_FLOAT)))
            ev = k32.CreateEventW(None, False, False, None)
            use_events = False
            if ev:
                hr = mi_._com_call(client, 3, ctypes.c_long,
                                   [ctypes.c_int, ctypes.c_uint32, ctypes.c_longlong, ctypes.c_longlong,
                                    ctypes.c_void_p, ctypes.c_void_p], 0, 0x00040000, 0, 0, pfmt, None)
                if hr == 0:
                    hr = mi_._com_call(client, 13, ctypes.c_long, [wintypes.HANDLE], ev)
                    use_events = (hr == 0)
            if not use_events:
                hr = mi_._com_call(client, 3, ctypes.c_long,
                                   [ctypes.c_int, ctypes.c_uint32, ctypes.c_longlong, ctypes.c_longlong,
                                    ctypes.c_void_p, ctypes.c_void_p], 0, 0, 10000000, 0, pfmt, None)
                if hr != 0:
                    if ev:
                        k32.CloseHandle(ev)
                    raise RuntimeError("IAudioClient.Initialize(capture) failed 0x%08x" % (hr & 0xffffffff))
            cap = ctypes.c_void_p()
            iid = mi_._guid(mi_._IID_IAUDIO_CAPTURE)
            hr = mi_._com_call(client, 14, ctypes.c_long, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                               ctypes.byref(iid), ctypes.byref(cap))
            if hr != 0 or not cap.value:
                if ev:
                    k32.CloseHandle(ev)
                raise RuntimeError("GetService(IAudioCaptureClient) failed 0x%08x" % (hr & 0xffffffff))
            mi_._com_call(client, 10, ctypes.c_long, [])          # Start
            return {"ep": ep, "dev": dev, "client": client, "cap": cap, "ev": ev,
                    "use_events": use_events, "nch": int(nch), "rate": int(rate),
                    "bps": int(bps), "is_float": is_float, "pend": array.array("h")}

        def close_clients(cl):
            for c in cl:
                try:
                    mi_._com_call(c["client"], 11, ctypes.c_long, [])   # Stop
                except Exception:
                    pass
                if c.get("ev"):
                    try:
                        k32.CloseHandle(c["ev"])
                    except Exception:
                        pass
                for key in ("cap", "client", "dev"):
                    obj = c.get(key)
                    if obj:
                        try:
                            mi_._com_call(obj, 2, ctypes.c_long, [])        # Release
                        except Exception:
                            pass

        def conv_packet(c, raw):
            nch = c["nch"]
            bps_b = c["bps"] // 8
            try:
                if _np is not None:
                    # Vectorised conversion (the pure-Python per-sample loop took ~43% of a core
                    # for two 16-channel endpoints and starved this thread -> USB capture throttled).
                    if c["is_float"] and bps_b == 4:
                        a = _np.frombuffer(raw, dtype="<f4")
                        h = _np.nan_to_num(a, nan=0.0, posinf=1.0, neginf=-1.0)
                        h = _np.clip(h, -1.0, 1.0) * 32767.0
                        c["pend"].frombytes(h.astype("<i2").tobytes())
                    elif bps_b == 2:
                        c["pend"].frombytes(raw)
                    elif bps_b == 4:
                        a = _np.frombuffer(raw, dtype="<i4")
                        c["pend"].frombytes((a >> 16).astype("<i2").tobytes())
                    return
                if c["is_float"] and bps_b == 4:
                    a = array.array("f")
                    a.frombytes(raw)
                    try:
                        h = array.array("h", [32767 if v > 1.0 else (-32768 if v < -1.0 else int(v * 32767.0))
                                              for v in a])
                    except (ValueError, OverflowError):
                        def f2h(v):
                            if v != v:
                                return 0
                            return 32767 if v > 1.0 else (-32768 if v < -1.0 else int(v * 32767.0))
                        h = array.array("h", [f2h(v) for v in a])
                    c["pend"].extend(h)
                elif bps_b == 2:
                    a = array.array("h")
                    a.frombytes(raw)
                    c["pend"].extend(a)
                elif bps_b == 4:
                    a = array.array("i")
                    a.frombytes(raw)
                    c["pend"].extend(array.array("h", [v >> 16 for v in a]))
            except Exception:
                pass

        clients = []
        try:
            for ep in eps:
                try:
                    clients.append(open_one(ep))
                except Exception as e:
                    if ep.get("role") == 0:
                        raise
                    self.error = str(e)     # second function unavailable: carry on with primary
            if not clients:
                raise RuntimeError(self.error or "no capture endpoint")
            if stop.is_set() or self._stop is not stop:
                return True
            prim = clients[0]
            sec = clients[1] if len(clients) > 1 else None
            pn0, sn0 = prim["nch"], (sec["nch"] if sec else 0)
            p_map = 2 if pn0 < 16 else 16
            s_map = min(sn0, 16) if sec else 0
            self.rate = prim["rate"]
            self.channels = p_map + s_map
            self.device = prim["ep"]["name"] + ((" + " + sec["ep"]["name"]) if sec else "")
            self.running = True
            self.error = ""
            ev_list = [c["ev"] for c in clients if c["use_events"] and c["ev"]]
            n_ev = len(ev_list)
            handles = (wintypes.HANDLE * max(1, n_ev))(*ev_list) if n_ev else None
            idle_ms = 0
            mmcss = None
            try:
                if mvc_inputs is not None and hasattr(mvc_inputs, "mmcss_enter"):
                    mmcss = mvc_inputs.mmcss_enter("Pro Audio")
            except Exception:
                mmcss = None
            try:
                while not stop.is_set():
                    if self._stop is not stop:
                        break
                    got = 0
                    if n_ev:
                        k32.WaitForMultipleObjects(n_ev, handles, False, 20)
                    for c in clients:
                        cap = c["cap"]
                        nch = c["nch"]
                        bps_b = c["bps"] // 8
                        for _ in range(50):
                            pn = wintypes.UINT(0)
                            mi_._com_call(cap, 5, ctypes.c_long, [ctypes.POINTER(wintypes.UINT)], ctypes.byref(pn))
                            if pn.value == 0:
                                break
                            data = ctypes.c_void_p()
                            nf = wintypes.UINT(0)
                            flags = wintypes.DWORD(0)
                            dpos = ctypes.c_ulonglong(0)
                            qpc = ctypes.c_ulonglong(0)
                            hr = mi_._com_call(cap, 3, ctypes.c_long,
                                               [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT),
                                                ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_ulonglong),
                                                ctypes.POINTER(ctypes.c_ulonglong)],
                                               ctypes.byref(data), ctypes.byref(nf), ctypes.byref(flags),
                                               ctypes.byref(dpos), ctypes.byref(qpc))
                            if hr != 0:
                                break
                            if nf.value:
                                if flags.value & 0x2 or not data.value:
                                    c["pend"].extend(array.array("h", bytes(nf.value * nch * 2)))
                                else:
                                    conv_packet(c, ctypes.string_at(data.value, nf.value * nch * bps_b))
                                got += nf.value
                            mi_._com_call(cap, 4, ctypes.c_long, [wintypes.UINT], nf.value)
                    if got:
                        idle_ms = 0
                    else:
                        idle_ms += 20 if n_ev else 4
                        if idle_ms > 1500:
                            # Endpoint unplugged / stream invalidated: return False so _run reopens
                            # the (possibly new) MPC USB Audio endpoints.
                            self.error = "MPC USB Audio capture stalled; reopening"
                            return False
                    if sec is not None:
                        f0 = len(prim["pend"]) // pn0
                        f1 = len(sec["pend"]) // sn0
                        if f0 - f1 > 4096:
                            del prim["pend"][:(f0 - f1 - 1024) * pn0]
                        elif f1 - f0 > 4096:
                            del sec["pend"][:(f1 - f0 - 1024) * sn0]
                    for _ in range(16):
                        if len(prim["pend"]) // pn0 < 128:
                            break
                        if sec is not None and len(sec["pend"]) // sn0 < 128:
                            break
                        n0 = 128 * pn0
                        p0 = prim["pend"][:n0]
                        del prim["pend"][:n0]
                        p1 = None
                        if sec is not None:
                            n1 = 128 * sn0
                            p1 = sec["pend"][:n1]
                            del sec["pend"][:n1]
                        blk = array.array("h", bytes(128 * 4))
                        if pn0 >= 2:
                            lch = p0[0::pn0]
                            rch = p0[1::pn0]
                        else:
                            lch = rch = p0
                        blk[0::2] = lch
                        blk[1::2] = rch
                        out = array.array("h", bytes(128 * 32 * 2))
                        if p_map == 16 and pn0 == 16:
                            for ch in range(16):
                                out[ch::32] = p0[ch::16]
                        else:
                            out[0::32] = lch
                            out[1::32] = rch
                        if sec is not None and s_map == 16 and sn0 == 16:
                            for ch in range(16):
                                out[16 + ch::32] = p1[ch::16]
                        self.peak = max(max(blk), -min(blk)) / 32768.0
                        # The stereo playback stream (DesktopAudioPlayer / OBS / recorder) is the
                        # OutputMixer mix of the 16 USB output pairs, same as the direct tap: the
                        # default state (Out 1/2 at 100%, others 0) passes Out 1/2 unchanged; move
                        # faders / mute / solo / master in the Mixer window to change what plays.
                        mix = self.mixer
                        if mix is not None:
                            try:
                                gains = mix.gains()
                                if not (len(gains) == 1 and gains[0] == (0, 32768, 32768)):
                                    blk = mix_tap_outputs(out, 32, 128, gains)
                            except Exception:
                                pass
                        if self.metering:
                            peaks = [0.0] * MIXER_PAIRS
                            for k in range(MIXER_PAIRS):
                                ac = out[2 * k::32]
                                bc = out[2 * k + 1::32]
                                pk = max(max(ac), -min(ac), max(bc), -min(bc))
                                peaks[k] = min(1.0, pk / 32768.0)
                            self.meter_peaks = peaks
                            self.meter_peak = max(peaks) if peaks else 0.0
                            self.meter_time = time.monotonic()
                        if self.share:
                            try:
                                self.publisher.publish(32, 128, prim["rate"], out.tobytes())
                            except Exception as e:
                                self.error = str(e)
                        if self._stop is stop:
                            self.last_block_time = time.monotonic()
                            self.blocks += 1
                        with self._lock:
                            subs = list(self._subs)
                        if subs:
                            rec = struct.pack("<2sBBHHII", b"LA", 2, 0, 128, 0,
                                              int(prim["rate"] or 44100), 0) + blk.tobytes()
                            for q in subs:
                                try:
                                    q.put_nowait(rec)
                                except queue.Full:
                                    try:
                                        q.get_nowait()
                                        q.put_nowait(rec)
                                    except Exception:
                                        pass
                    if not n_ev:
                        time.sleep(0.002 if got else 0.004)
            finally:
                try:
                    if mmcss is not None and mvc_inputs is not None:
                        mvc_inputs.mmcss_leave(mmcss)
                except Exception:
                    pass
        finally:
            close_clients(clients)
        return True


class MpcTapAudio:
    """Receive the engine output tap (mvc_audiotap.so in the MPC) over SSH.

    The tap streams 8 (or more) int16 interleaved engine output channels as MVT1 packets
    on 127.0.0.1:9105 of the MPC; this receiver picks the selected stereo pair (or mixes
    all pairs) and emits the same 16-byte 'LA' PCM records as linkaudio-rx so the existing
    desktop player, OBS stream and recorder all work unchanged.
    """

    REMOTE_RETRY_MIN = 1.0
    REMOTE_RETRY_MAX = 6.0

    def __init__(self, remote_host=None, remote_user="root", pair="all", mixer=None):
        self._lock = threading.Lock()
        self._subs = set()
        self._proc = None
        self._stop = False
        self._pair = str(pair if pair is not None else "all")
        self._watchdog_started = False
        self._retry_delay = self.REMOTE_RETRY_MIN
        self._next_start = 0.0
        self._stderr_last = ""
        self.peers = 0
        self.source = ""
        self.rate = 0
        self.nch = 0
        self.tap_ch = 0
        self.last_audio = 0.0
        self.remote_host = remote_host
        self.remote_user = remote_user or "root"
        self.via = "tap"
        self.remote_error = ""
        self.publisher = TapSharedPublisher()
        self.share = False
        self._asio_q = None
        self.mixer = mixer if mixer is not None else OutputMixer()
        self.metering = False            # set by the Mixer window to collect per-pair peaks
        self.meter_peaks = [0.0] * MIXER_PAIRS
        self.meter_mix = 0.0
        self.meter_time = 0.0
        self._update_source()

    def set_mixer(self, mixer):
        """Use this OutputMixer for pair == "all" (Mixer) mode; read thread-safely per block."""
        self.mixer = mixer if mixer is not None else OutputMixer()

    def meters(self):
        """(per_pair_peaks[16], mixed_output_peak, live) for the Mixer window signal bars."""
        age = time.monotonic() - self.meter_time if self.meter_time else 999.0
        if age > 0.6:
            return [0.0] * MIXER_PAIRS, 0.0, False
        return list(self.meter_peaks), float(self.meter_mix), True

    def _update_meters(self, a, nch, n, out=None):
        """Peak per engine output pair (0..1) plus the mixed stereo peak, from one tap block."""
        peaks = [0.0] * MIXER_PAIRS
        npairs = min(MIXER_PAIRS, nch // 2)
        for k in range(npairs):
            ch = 2 * k
            try:
                left = a[ch::nch]
                right = a[ch + 1::nch]
                if not left:
                    continue
                pk = max(max(left), -min(left), max(right), -min(right))
                peaks[k] = min(1.0, pk / 32768.0)
            except Exception:
                continue
        mixpk = 0.0
        if out is not None and len(out):
            try:
                mixpk = min(1.0, max(max(out), -min(out)) / 32768.0)
            except Exception:
                mixpk = 0.0
        self.meter_peaks = peaks
        self.meter_mix = mixpk
        self.meter_time = time.monotonic()

    def pair_label(self):
        for val, label in TAP_PAIR_LABELS:
            if val == self._pair:
                return label
        return self._pair

    def _update_source(self):
        self.source = "MPC %s (direct tap)" % self.pair_label()

    def set_pair(self, pair):
        pair = str(pair if pair is not None else "all")
        with self._lock:
            if pair == self._pair:
                return
            self._pair = pair
            self._update_source()

    def _ssh_target(self):
        return "%s@%s" % (self.remote_user or "root", self.remote_host)

    def subscribe(self):
        q = queue.Queue(maxsize=256)
        with self._lock:
            self._subs.add(q)
            self._ensure_started_locked()
            self._ensure_watchdog_locked()
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs.discard(q)

    def enable_asio_share(self):
        """Keep the tap running and publish all engine channels to shared memory for the
        virtual ASIO driver, even when local playback is off.

        No dummy subscriber queue: that made _emit build the 32-channel "mix all" LA record
        (16 * 128 pure-Python adds per block, ~700k/s) only to drop it, which starved the
        reader and the virtual-input sender when both ran in this process (GIL).
        """
        self.share = True
        with self._lock:
            self._ensure_started_locked()
            self._ensure_watchdog_locked()

    def disable_asio_share(self):
        """Stop publishing to the virtual ASIO ring; also drop the SSH tap stream when
        nothing else (local playback) is subscribed to it."""
        self.share = False
        with self._lock:
            if self._subs:
                return                      # local player still uses the tap
            p = self._proc
            self._proc = None
        if p is not None:
            try:
                if p.poll() is None:
                    p.terminate()
            except Exception:
                pass

    def status(self):
        with self._lock:
            p = self._proc
            running = p is not None and p.poll() is None
            err = self.remote_error
        return {"running": running, "peers": self.peers, "source": self.source,
                "channels": (self.tap_ch // 2) if self.tap_ch else 0, "rate": self.rate, "nch": self.nch,
                "via": "tap", "remote_error": err, "tap_ch": self.tap_ch}

    def _ensure_started_locked(self):
        if not self.remote_host:
            self.remote_error = "No MPC host"
            return
        if self._proc is not None and self._proc.poll() is None:
            return
        if time.monotonic() < self._next_start:
            return
        self._spawn_locked()

    def _spawn_locked(self):
        try:
            p = subprocess.Popen(
                ["ssh", *SSH_OPTS, self._ssh_target(), "exec nc 127.0.0.1 %d" % TAP_PORT],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=_no_window())
        except Exception as e:
            self.remote_error = "Tap helper failed to start: %s" % e
            return
        self._proc = p
        self._stderr_last = ""
        threading.Thread(target=self._read_audio, args=(p,), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(p,), daemon=True).start()

    def _read_stderr(self, p):
        try:
            for raw in p.stderr:
                if p is not self._proc:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    self._stderr_last = line[:200]
        except Exception:
            pass

    def _ensure_watchdog_locked(self):
        if self._watchdog_started or self._stop:
            return
        self._watchdog_started = True
        threading.Thread(target=self._watchdog, daemon=True).start()

    def _watchdog(self):
        while not self._stop:
            time.sleep(0.5)
            try:
                with self._lock:
                    p = self._proc
                    dead = p is None or p.poll() is not None
                    stalled = self.last_audio > 0 and (time.monotonic() - self.last_audio) > 2.5
                    active = bool(self._subs) or self.share
                    if active and (dead or stalled) and time.monotonic() >= self._next_start:
                        if p is not None and p.poll() is None:
                            try:
                                p.terminate()
                            except Exception:
                                pass
                        self._proc = None
                        if self._stderr_last:
                            self.remote_error = self._stderr_last
                        self.peers = 0
                        self._spawn_locked()
                        self._next_start = time.monotonic() + self._retry_delay
                        self._retry_delay = min(self.REMOTE_RETRY_MAX, self._retry_delay * 1.5)
                    elif active and not dead and not stalled:
                        self._retry_delay = self.REMOTE_RETRY_MIN
            except Exception as e:
                with self._lock:
                    self.remote_error = str(e)

    def probe(self, timeout=1.5):
        """Start the tap and return True if packets arrive within timeout seconds."""
        with self._lock:
            self._ensure_started_locked()
        deadline = time.monotonic() + max(0.2, float(timeout))
        ok = False
        while time.monotonic() < deadline:
            if self.last_audio and (time.monotonic() - self.last_audio) < 1.0:
                ok = True
                break
            time.sleep(0.05)
        if not ok:
            with self._lock:
                p = self._proc
                self._proc = None
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass
        return ok

    def close(self):
        self._stop = True
        p = self._proc
        self._proc = None
        if p is not None:
            try:
                if p.poll() is None:
                    p.terminate()
            except Exception:
                pass
            for f in (getattr(p, "stdout", None), getattr(p, "stderr", None)):
                try:
                    if f is not None:
                        f.close()
                except Exception:
                    pass

    @staticmethod
    def _read_exact(f, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = f.read(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _emit(self, nch, frames, rate, payload, pair):
        if self.share:
            try:
                self.publisher.publish(nch, frames, rate, payload)
            except Exception:
                pass
        with self._lock:
            self.rate = int(rate or 44100)
            self.nch = 2
            self.last_audio = time.monotonic()
            self.peers = 1
            self.tap_ch = nch
            self._update_source()
            subs = list(self._subs)
        meter_on = bool(self.metering)
        if not subs and not meter_on:
            return
        try:
            a = array.array("h")
            a.frombytes(payload)
            if len(a) < nch * frames:
                return
            n = frames
            if not subs:
                # Mixer window open but local playback off: only collect signal-bar peaks
                self._update_meters(a, nch, n, None)
                return
            if pair == "all":
                # Mixer: per-pair faders/pan/mute/solo/master, Q15 fixed-point, clipped to int16
                mixer = self.mixer
                gains = mixer.gains() if mixer is not None else [(0, 32768, 32768)]
                out = mix_tap_outputs(a, nch, n, gains)
            else:
                idx = int(pair)
                l = 2 * idx
                r = l + 1 if l + 1 < nch else l
                if l >= nch:
                    return
                out = array.array("h", bytes(n * 4))
                for i in range(n):
                    out[2 * i] = a[i * nch + l]
                    out[2 * i + 1] = a[i * nch + r]
            if meter_on:
                self._update_meters(a, nch, n, out)
            rec = struct.pack("<2sBBHHII", b"LA", 2, 0, n, 0, int(rate or 44100), 0) + out.tobytes()
        except Exception:
            return
        for q in subs:
            try:
                q.put_nowait(rec)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(rec)
                except Exception:
                    pass

    def _read_audio(self, p):
        out = p.stdout
        try:
            while not self._stop and p is self._proc:
                hdr = self._read_exact(out, 16)
                if hdr is None or len(hdr) < 16:
                    break
                if hdr[0:4] != b"MVT1":
                    continue
                nch = hdr[4]
                frames = struct.unpack_from("<H", hdr, 6)[0]
                rate = struct.unpack_from("<I", hdr, 12)[0]
                if nch < 1 or nch > 32 or frames < 1 or frames > 1024:
                    break
                payload = self._read_exact(out, nch * frames * 2)
                if payload is None:
                    break
                with self._lock:
                    pair = self._pair
                self._emit(nch, frames, rate, payload, pair)
        except Exception:
            pass
        finally:
            with self._lock:
                if self._proc is p:
                    self.peers = 0
                    if self._stderr_last:
                        self.remote_error = self._stderr_last
                    elif not self.remote_error:
                        self.remote_error = "tap stream ended"


class DesktopAudioPlayer:
    """Play the Link Audio receiver stream directly through a Windows output."""

    MAX_BACKLOG_MS = 60.0
    KEEP_BACKLOG_MS = 15.0

    def __init__(self, receiver, device="", delay_ms=0):
        self.receiver = receiver
        self._device = device or ""
        self._delay_ms = max(0.0, float(delay_ms or 0.0))
        self._lock = threading.Lock()
        self._enabled = False
        self._trimmed = 0
        self._q = None
        self._stop = None
        self._thread = None
        self._rate = 0
        self._nch = 0
        self._last_audio = 0.0
        self._last_error = None
        self._latency_ms = 0.0
        self._buffer = 0

    def enable(self):
        with self._lock:
            if self._enabled:
                return
            self._enabled = True
            stop = threading.Event()
            q = self.receiver.subscribe()
            self._q, self._stop = q, stop
            t = threading.Thread(target=self._run, args=(q, stop, self._device), daemon=True)
            self._thread = t
        t.start()

    def disable(self, wait=False):
        with self._lock:
            self._enabled = False
            stop, q, t = self._stop, self._q, self._thread
            self._stop = self._q = self._thread = None
        if stop is not None:
            stop.set()
        if q is not None:
            self.receiver.unsubscribe(q)
            try:
                q.put_nowait(None)
            except Exception:
                pass
        if wait and t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)

    def set_enabled(self, enabled):
        if enabled:
            self.enable()
        else:
            self.disable(wait=False)

    def set_device(self, device):
        device = device or ""
        with self._lock:
            if device == self._device:
                return
            self._device = device
            was_enabled = self._enabled
        if was_enabled:
            self.disable(wait=False)
            self.enable()

    def set_receiver(self, receiver):
        """Swap the PCM source (Link Audio receiver or MPC direct tap) keeping playback enabled."""
        with self._lock:
            was_enabled = self._enabled
        if was_enabled:
            self.disable(wait=False)
        with self._lock:
            self.receiver = receiver
        if was_enabled:
            self.enable()

    def set_delay_ms(self, delay_ms):
        delay_ms = max(0.0, min(float(AUDIO_DELAY_MAX_MS), float(delay_ms or 0.0)))
        with self._lock:
            if delay_ms == self._delay_ms:
                return
            self._delay_ms = delay_ms
            was_enabled = self._enabled
        if was_enabled:
            self.disable(wait=False)
            self.enable()

    def close(self):
        self.disable(wait=True)

    def latency_ms(self):
        """Estimated total audio latency: buffer/device latency plus the A/V audio delay."""
        return max(0.0, float(self._latency_ms)) + 20.0 + self._delay_ms

    def status(self):
        with self._lock:
            enabled = self._enabled
            t = self._thread
            running = bool(t is not None and t.is_alive())
        playing = bool(enabled and (time.monotonic() - self._last_audio) < 1.0)
        with self._lock:
            q = self._q
        try:
            qsize = q.qsize() if q is not None else 0
        except Exception:
            qsize = 0
        return {"enabled": enabled, "running": running, "playing": playing,
                "rate": self._rate, "nch": self._nch, "buffer": int(getattr(self, "_buffer", 0) or 0),
                "error": self._last_error,
                "last_audio": self._last_audio, "latency_ms": round(self.latency_ms(), 1),
                "delay_ms": round(self._delay_ms, 1),
                "device": self._device, "queue": qsize, "trimmed": self._trimmed}

    def _trim_backlog(self, q, rec_ms):
        """Drop stale queued records if a burst/reconnect built up audible delay."""
        if rec_ms <= 0:
            return
        try:
            qs = q.qsize()
        except Exception:
            return
        # A configured A/V delay normally leaves delay_ms of records queued; only trim the excess.
        if qs * rec_ms <= self.MAX_BACKLOG_MS + self._delay_ms:
            return
        keep = max(1, int((self.KEEP_BACKLOG_MS + self._delay_ms) / rec_ms))
        dropped = 0
        while qs > keep:
            try:
                q.get_nowait()
                dropped += 1
                qs -= 1
            except Exception:
                break
        if dropped:
            self._trimmed += 1

    def _note_record(self, rec, q):
        if len(rec) >= 16 and rec[:2] == b"LA":
            frames = struct.unpack_from("<H", rec, 4)[0]
            rate = struct.unpack_from("<I", rec, 8)[0]
            if rate > 0:
                self._trim_backlog(q, frames * 1000.0 / rate)

    def _feed_record(self, rec, stream, stop):
        before = stream.chunks
        stream.feed_record(rec, stop)
        if stream.error:
            self._last_error = stream.error
        if stream.chunks != before:
            self._last_audio = time.monotonic()
        if stream.rate:
            self._rate = stream.rate
        buf = int(getattr(stream, "buffer", 0) or 0)
        if buf > 0:
            self._buffer = buf
        if stream.nch:
            self._nch = stream.nch

    def _idle_stream(self, stream):
        stream._reap()
        self._latency_ms = stream.queued_ms()
        if stream.error:
            self._last_error = stream.error

    def _run(self, q, stop, device=""):
        device = device or ""
        if device.startswith("asio:"):
            stream = _AsioStream(device[5:])
        else:
            stream = _WinWaveStream(device)
        self._last_error = None
        delay_s = max(0.0, self._delay_ms) / 1000.0
        pending = collections.deque()       # (release time, record) when A/V delay is on
        try:
            while not stop.is_set():
                if delay_s <= 0:
                    try:
                        rec = q.get(timeout=0.25)
                    except queue.Empty:
                        self._idle_stream(stream)
                        continue
                    if rec is None or stop.is_set():
                        break
                    self._note_record(rec, q)
                    self._feed_record(rec, stream, stop)
                    self._idle_stream(stream)
                    continue
                # A/V delay: delay each record by delay_s from when it arrives, holding it in `pending`.
                now = time.monotonic()
                while True:
                    try:
                        rec = q.get_nowait()
                    except queue.Empty:
                        break
                    if rec is None:
                        stop.set()
                        break
                    self._note_record(rec, q)
                    pending.append((now + delay_s, rec))
                fed = False
                while pending and pending[0][0] <= time.monotonic() and not stop.is_set():
                    _, rec = pending.popleft()
                    self._feed_record(rec, stream, stop)
                    fed = True
                if fed or pending:
                    stream._reap()
                    self._latency_ms = stream.queued_ms()
                wait = (pending[0][0] - time.monotonic()) if pending else 0.25
                if wait <= 0:
                    continue
                try:
                    rec = q.get(timeout=min(0.25, wait))
                except queue.Empty:
                    if not pending:
                        self._idle_stream(stream)
                    continue
                if rec is None or stop.is_set():
                    break
                self._note_record(rec, q)
                pending.append((time.monotonic() + delay_s, rec))
        finally:
            stream.close()
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None


def make_obs_server(app, port=OBS_PORT):
    """Local HTTP server for OBS Browser Source.

    /obs                 full virtual controller window (buttons/LEDs + click trail when enabled)
    /obs?view=screen     clean 1280x800 MPC screen only (previous behaviour)
    /stream              matching MJPEG stream
    """
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            path = u.path
            qs = urllib.parse.parse_qs(u.query)
            view = "screen" if qs.get("view", [""])[0] == "screen" else "controller"
            if path in ("/", "/obs", "/obs/"):
                stream_url = "/stream?view=screen" if view == "screen" else "/stream"
                body = ("<!doctype html><html><head><meta charset='utf-8'>"
                        "<title>MPC Virtual Controller - OBS</title>"
                        "<style>html,body{margin:0;background:#000;width:100%;height:100%;overflow:hidden}"
                        "img{display:block;width:100vw;height:100vh;object-fit:contain}</style>"
                        "</head><body><img src='{STREAM}' alt='MPC Virtual Controller'>"
                        "<script src='/linkaudio.js'></script>"
                        "<script>(function(){var a=null;function start(){if(a)return;a=new MPCAudio({volume:1});a.start();}"
                        "window.addEventListener('load',function(){try{start();}catch(e){}setTimeout(start,600);});"
                        "window.addEventListener('pointerdown',function(){try{start();}catch(e){}});"
                        "})();</script></body></html>"
                        ).replace("{STREAM}", stream_url).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path in ("/linkaudio.js", "/linkaudio-worklet.js"):
                try:
                    with open(_res(path[1:]), "rb") as _f:
                        body = _f.read()
                except Exception:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/audio/stream":
                audio = getattr(app, "audio", None)
                if audio is None:
                    self.send_error(503)
                    return
                q = audio.subscribe()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    while not app._closing:
                        try:
                            rec = q.get(timeout=1.0)
                        except queue.Empty:
                            continue
                        self.wfile.write(rec)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    audio.unsubscribe(q)
                return
            if path == "/stream":
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=mpcframe")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(b"--mpcframe\r\n")
                    self.wfile.flush()
                    if view == "controller":
                        while not app._closing:
                            t0 = time.monotonic()
                            data = app._obs_controller_jpeg()
                            if data:
                                part = ("Content-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" %
                                        len(data)).encode("ascii")
                                self.wfile.write(part + data + b"\r\n--mpcframe\r\n")
                                self.wfile.flush()
                            delay = 0.16 - (time.monotonic() - t0)
                            if delay > 0:
                                time.sleep(delay)
                        return
                    last = 0
                    last_part = None
                    resent = True
                    while not app._closing:
                        seq, png = app._obs_wait(last, 0.25)
                        if png is None:
                            continue
                        if seq == last:
                            # A browser displays an MJPEG part only once the next part arrives.
                            # If the MPC screen is static, resend the last frame once.
                            if last_part is not None and not resent:
                                self.wfile.write(last_part)
                                self.wfile.flush()
                                resent = True
                            continue
                        last = seq
                        resent = False
                        try:
                            if HAVE_PIL:
                                im = Image.open(io.BytesIO(png)).convert("RGB")
                                buf = io.BytesIO()
                                im.save(buf, "JPEG", quality=85)
                                data = buf.getvalue()
                                ctype = "image/jpeg"
                            else:
                                data = png
                                ctype = "image/png"
                        except Exception:
                            continue
                        part = ("Content-Type: %s\r\nContent-Length: %d\r\n\r\n" %
                                (ctype, len(data))).encode("ascii")
                        last_part = part + data + b"\r\n--mpcframe\r\n"
                        self.wfile.write(last_part)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return
            self.send_error(404)

    class Server(http.server.ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    return Server(("127.0.0.1", port), Handler)


class Worker:
    """One background thread for HTTP/SSH work; results come back on the Tk thread."""

    def __init__(self, post):
        self.post = post
        self.q = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def submit(self, fn, done=None):
        self.q.put((fn, done))

    def _run(self):
        while True:
            fn, done = self.q.get()
            try:
                res = fn()
                err = None
            except Exception as e:
                res, err = None, e
            if done:
                self.post(lambda res=res, err=err, done=done: done(res, err))


class DarkScrollbar(tk.Canvas):
    """Thin dark vertical scrollbar drawn on a Canvas (classic tk.Scrollbar ignores colours on Windows)."""

    def __init__(self, parent, command, width=14, bg=FIELD_BG):
        super().__init__(parent, width=width, bg=bg, highlightthickness=0, bd=0, cursor="arrow")
        self.command = command
        self._first = 0.0
        self._last = 1.0
        self._drag_offset = None
        self._hover = False
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))

    def set(self, first, last):
        try:
            self._first, self._last = float(first), float(last)
        except Exception:
            self._first, self._last = 0.0, 1.0
        self._draw()

    def _size(self):
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1:
            w = 14
        if h <= 1:
            h = 100
        return w, h

    def _thumb_box(self):
        w, h = self._size()
        span = max(0.0, self._last - self._first)
        if span >= 0.999 or h <= 2:
            return None
        th = max(24, int(round(span * h)))
        y0 = int(round(self._first * h))
        y0 = max(0, min(h - th, y0))
        return 3, y0 + 2, w - 3, y0 + th - 2

    def _draw(self):
        self.delete("all")
        w, h = self._size()
        self.create_rectangle(0, 0, w, h, fill=FIELD_BG, outline="")
        box = self._thumb_box()
        if box:
            fill = ("#5d6878" if self._hover else "#3a4350")
            if self._drag_offset is not None:
                fill = ACCENT
            x0, y0, x1, y1 = box
            r = max(1, (x1 - x0) // 2)
            pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
                   x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
            self.create_polygon(pts, smooth=True, splinesteps=12, fill=fill, outline="")

    def _set_hover(self, hover):
        self._hover = hover
        self._draw()

    def _press(self, event):
        box = self._thumb_box()
        if not box:
            return
        x0, y0, x1, y1 = box
        h = max(1, self._size()[1])
        if y0 <= event.y <= y1:
            self._drag_offset = event.y - y0
        else:
            thumb_h = y1 - y0
            self._drag_offset = thumb_h // 2
            self._drag_to(event.y)
        self._draw()

    def _motion(self, event):
        if self._drag_offset is not None:
            self._drag_to(event.y)

    def _release(self, _event):
        self._drag_offset = None
        self._draw()

    def _drag_to(self, y):
        h = max(1, self._size()[1])
        box = self._thumb_box()
        if not box:
            return
        thumb_h = box[3] - box[1]
        top = max(0, min(h - thumb_h, y - self._drag_offset))
        span = max(0.0001, self._last - self._first)
        max_first = max(0.0, 1.0 - span)
        frac = 0.0 if (h - thumb_h) <= 0 else (top / float(h - thumb_h)) * max_first
        try:
            self.command("moveto", frac)
        except Exception:
            pass


class ScrollFrame(tk.Frame):
    def __init__(self, parent, bg=BG, **kw):
        super().__init__(parent, bg=bg, **kw)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.vs = DarkScrollbar(self, command=self.canvas.yview, width=14,
                                bg=(FIELD_BG if bg == CARD_BG else BG))
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.vs.set)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.vs.pack(side=tk.RIGHT, fill=tk.Y, padx=(2, 0))
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))


# ---------------------------------------------------------------------------
# Pillow panel renderer helpers (coordinates in actual rendered pixels)
# ---------------------------------------------------------------------------
_FONT_CACHE = {}


class RoundButton(tk.Canvas):
    """Rounded canvas button with hover/press states, used by the toolbar and dialogs."""

    def __init__(self, parent, text, command=None, accent=False, primary=False,
                 bg=TOOLBAR_BG, height=26, width=None, pad=22, min_width=34,
                 radius=7, font_size=9, bold=False, wrap=None):
        self.command = command
        self.text = text
        self.accent = accent
        self.primary = primary
        self._hover = False
        self._pressed = False
        self._enabled = True
        self._latched = False
        self._wrap = wrap
        self._pad = pad
        self._min_width = min_width
        self._radius = radius
        self._fixed_width = width is not None
        self._font = tkfont.Font(family="Segoe UI", size=font_size, weight=("bold" if bold else "normal"))
        if width is None:
            width = max(min_width, self._font.measure(text) + pad)
        super().__init__(parent, width=width, height=height, bg=bg,
                         highlightthickness=0, bd=0, cursor="hand2", takefocus=0)
        self._draw()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _palette(self):
        if not self._enabled:
            return "#15181d", "#252a32", "#59616d"
        if self._pressed:
            return ("#b85e00" if self.primary else "#e07a00"), "#ffcf89", ("#fff7ec" if self.primary else "#1b1206")
        if self.primary:
            if self._hover:
                return "#f08412", "#ffc36b", "#ffffff"
            return "#d86e00", "#e78a22", "#fff7ec"
        if self.accent or self._latched:
            if self._hover:
                return "#3a2a14", "#ffb347", "#ffe2b3"
            return "#2a1f11", "#9a6522", "#ffc66d"
        if self._hover:
            return "#2b3038", "#5d6675", "#ffffff"
        return BTN_BG, BTN_EDGE, BTN_FG

    def _draw(self):
        self.delete("all")
        fill, outline, fg = self._palette()
        w, h = int(self["width"]), int(self["height"])
        r = min(self._radius, max(1, w // 2 - 1), max(1, h // 2 - 1))
        x0, y0, x1, y1 = 1, 1, w - 1, h - 1
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
               x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        self.create_polygon(pts, smooth=True, splinesteps=24, fill=fill,
                            outline=outline, width=1)
        opts = {"text": self.text, "font": self._font, "fill": fg}
        if self._wrap:
            opts["width"] = max(10, w - 16)
            opts["justify"] = "center"
        self.create_text(w / 2.0, h / 2.0, **opts)

    def _on_enter(self, _event=None):
        if not self._enabled:
            return
        self._hover = True
        self._draw()

    def _on_leave(self, _event=None):
        self._hover = False
        self._pressed = False
        self._draw()

    def _on_press(self, _event=None):
        if not self._enabled:
            return
        self._pressed = True
        self._draw()

    def _on_release(self, event=None):
        was_pressed = self._pressed
        self._pressed = False
        self._draw()
        if not self._enabled:
            return
        if was_pressed and event is not None and 0 <= event.x <= int(self["width"]) and 0 <= event.y <= int(self["height"]):
            if self.command is not None:
                try:
                    self.command()
                except Exception:
                    pass

    def set_text(self, text):
        self.text = text
        if not self._fixed_width:
            self.configure(width=max(self._min_width, self._font.measure(text) + self._pad))
        self._draw()

    def set_enabled(self, enabled):
        self._enabled = bool(enabled)
        self._pressed = False
        self.configure(cursor=("hand2" if enabled else "arrow"))
        self._draw()

    def set_latched(self, latched):
        self._latched = bool(latched)
        self._draw()


ToolbarButton = RoundButton


class RoundCheck(tk.Canvas):
    """Checkbox drawn on a Canvas, matching the rounded dialog style."""

    def __init__(self, parent, text, variable, command=None, bg=CARD_BG, font_size=9):
        self.variable = variable
        self.command = command
        self._bg = bg
        self._hover = False
        self._font = tkfont.Font(family="Segoe UI", size=font_size)
        w = self._font.measure(text) + 30
        super().__init__(parent, width=w, height=24, bg=bg, highlightthickness=0,
                         bd=0, cursor="hand2", takefocus=0)
        self._text = text
        self._draw()
        self.bind("<ButtonPress-1>", self._toggle)
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))

    def _set_hover(self, hover):
        self._hover = hover
        self._draw()

    def _toggle(self, _event=None):
        self.variable.set(not bool(self.variable.get()))
        self._draw()
        if self.command is not None:
            try:
                self.command()
            except Exception:
                pass

    def _draw(self):
        self.delete("all")
        on = bool(self.variable.get())
        w, h = int(self["width"]), int(self["height"])
        y = (h - 16) / 2.0
        box_fill = ACCENT if on else FIELD_BG
        box_edge = "#ffb347" if (on and self._hover) else (ACCENT if on else ("#5d6675" if self._hover else "#4a5260"))
        self.create_rectangle(1, y, 17, y + 16, fill=box_fill, outline=box_edge, width=1)
        if on:
            self.create_line(4, y + 8, 7.5, y + 12, 14, y + 4, fill="#ffffff", width=2,
                             capstyle=tk.ROUND, joinstyle=tk.ROUND)
        self.create_text(24, h / 2.0, text=self._text, anchor="w", font=self._font,
                         fill=("#ffffff" if (self._hover or on) else BTN_FG))


class TitleBarButton(tk.Canvas):
    """Custom minimise / maximise / close button for the in-app title bar."""

    def __init__(self, parent, kind, command=None, bg=TOOLBAR_BG, width=34, height=24):
        self.kind = kind
        self.command = command
        self._hover = False
        self._pressed = False
        super().__init__(parent, width=width, height=height, bg=bg, highlightthickness=0,
                         bd=0, cursor="hand2", takefocus=0)
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self._draw()

    def _enter(self, _e=None):
        self._hover = True
        self._draw()

    def _leave(self, _e=None):
        self._hover = False
        self._pressed = False
        self._draw()

    def _press(self, _e=None):
        self._pressed = True
        self._draw()

    def _release(self, e=None):
        was = self._pressed
        self._pressed = False
        self._draw()
        if was and self.command is not None and e is not None:
            if 0 <= e.x <= int(self["width"]) and 0 <= e.y <= int(self["height"]):
                try:
                    self.command()
                except Exception:
                    pass

    def set_kind(self, kind):
        self.kind = kind
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h = int(self["width"]), int(self["height"])
        if self._hover or self._pressed:
            fill = "#c42b1c" if self.kind == "close" else "#2b3038"
            self.create_rectangle(0, 0, w, h, fill=fill, outline="")
        fg = "#ffffff" if (self._hover or self._pressed) else "#c9ced6"
        cx, cy = w / 2.0, h / 2.0
        if self.kind == "minimize":
            self.create_line(cx - 4, cy + 4, cx + 4, cy + 4, fill=fg, width=1.2)
        elif self.kind == "maximize":
            self.create_rectangle(cx - 4, cy - 4, cx + 4, cy + 4, outline=fg, width=1.2)
        elif self.kind == "restore":
            self.create_rectangle(cx - 4, cy - 2, cx + 2, cy + 4, outline=fg, width=1.2)
            self.create_line(cx - 2, cy - 2, cx - 2, cy - 4, cx + 4, cy - 4, cx + 4, cy + 2,
                             cx + 2, cy + 2, fill=fg, width=1.2)
        else:  # close
            self.create_line(cx - 4, cy - 4, cx + 4, cy + 4, fill=fg, width=1.4)
            self.create_line(cx - 4, cy + 4, cx + 4, cy - 4, fill=fg, width=1.4)


class _PanelBody(tk.Frame):
    """Body of an in-app panel. Supports ``protocol("WM_DELETE_WINDOW", fn)`` so the
    existing popup code can register its own close/cleanup handler (Back button, Esc,
    switching panels)."""

    def __init__(self, parent, **kw):
        super().__init__(parent, **kw)
        self.close_handler = None
        self._panel_outer = None
        self._panel_key = None
        self._panel_title = None

    def protocol(self, name, fn):
        if name == "WM_DELETE_WINDOW":
            self.close_handler = fn


class MixerStrip(tk.Canvas):
    """One vertical channel strip of the direct-tap mixer (or the master strip).

    Fader: 0-200% linear gain (double-click = 100%). M / S buttons toggle mute / solo.
    Balance bar: -1..+1 pan (double-click = centre). Changes apply live to OutputMixer.
    """

    W, H = 50, 322
    TRACK_X, TRACK_TOP, TRACK_BOT = 18, 50, 206
    METER_X0, METER_X1 = 34, 43
    MS_Y0, MS_Y1 = 218, 236
    PAN_Y, PAN_X0, PAN_X1 = 258, 8, 42

    def __init__(self, parent, label, mixer, idx=None, on_commit=None):
        super().__init__(parent, width=self.W, height=self.H, bg=CARD_BG, highlightthickness=0,
                         bd=0, cursor="hand2")
        self.label = label
        self.mixer = mixer
        self.idx = idx                    # None = master strip
        self.on_commit = on_commit
        self._drag = None
        self._disp = 0.0                  # smoothed meter level (0..1 peak)
        self._hold = 0.0                  # peak-hold line
        self._hold_t = 0.0
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._drag_move)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Double-Button-1>", self._double)
        self.redraw()

    # --- signal bar
    def update_meter(self, raw_peak, now=None):
        """Feed a raw linear peak (0..1); attacks instantly, decays smoothly, holds peaks ~1.2 s."""
        if now is None:
            now = time.monotonic()
        try:
            p = max(0.0, min(1.0, float(raw_peak or 0.0)))
        except (TypeError, ValueError):
            p = 0.0
        if p >= self._disp:
            self._disp = p
        else:
            self._disp = max(p, self._disp * 0.86)
        if p >= self._hold:
            self._hold = p
            self._hold_t = now
        elif now - self._hold_t > 1.2:
            self._hold = max(p, self._hold * 0.92)
        self._paint_meter()

    def _paint_meter(self):
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        top, bot = self.TRACK_TOP, self.TRACK_BOT
        x0, x1 = self.METER_X0, self.METER_X1
        frac = meter_fraction(self._disp)
        if frac > 0.0:
            y = bot - frac * (bot - top)
            color = (ERR if self._disp >= 0.98 else (ACCENT if self._disp >= 0.5 else GREEN))
            self.coords("meter_fill", x0 + 1, y, x1 - 1, bot - 1)
            self.itemconfigure("meter_fill", state="normal", fill=color)
        else:
            self.itemconfigure("meter_fill", state="hidden")
        if self._hold > 0.0:
            hy = bot - meter_fraction(self._hold) * (bot - top)
            self.coords("meter_hold", x0 + 1, hy, x1 - 1, hy)
            self.itemconfigure("meter_hold", state="normal",
                               fill=(ERR if self._hold >= 0.98 else "#ffffff"))
        else:
            self.itemconfigure("meter_hold", state="hidden")

    # --- state helpers
    def _state(self):
        snap = self.mixer.snapshot()
        if self.idx is None:
            return {"gain": snap["master"], "pan": 0.0, "mute": False, "solo": False}, snap
        return snap["channels"][self.idx], snap

    def _commit(self):
        if callable(self.on_commit):
            try:
                self.on_commit()
            except Exception:
                pass

    @staticmethod
    def _db_text(g):
        if g <= 0.0005:
            return "-inf"
        v = 20.0 * math.log10(g)
        if abs(v) < 0.05:
            v = 0.0
        return ("%+.1f" % v if v != 0.0 else "0.0") + "dB"

    # --- events
    def _press(self, event):
        x, y = event.x, event.y
        if self.idx is not None:
            if self.MS_Y0 <= y <= self.MS_Y1:
                ch, _snap = self._state()
                if 3 <= x <= 24:
                    self.mixer.set_mute(self.idx, not ch["mute"])
                    self._commit()
                    self.redraw()
                    return
                if 25 <= x <= 47:
                    self.mixer.set_solo(self.idx, not ch["solo"])
                    self._commit()
                    self.redraw()
                    return
            if abs(y - self.PAN_Y) <= 10 and self.PAN_X0 - 5 <= x <= self.PAN_X1 + 5:
                self._drag = "pan"
                self._set_pan_from_x(x)
                return
        if self.TRACK_TOP - 12 <= y <= self.TRACK_BOT + 10:
            self._drag = "gain"
            self._set_gain_from_y(y)

    def _drag_move(self, event):
        if self._drag == "gain":
            self._set_gain_from_y(event.y)
        elif self._drag == "pan":
            self._set_pan_from_x(event.x)

    def _release(self, _event=None):
        if self._drag is not None:
            self._drag = None
            self._commit()
            self.redraw()

    def _double(self, event):
        x, y = event.x, event.y
        if self.idx is not None and abs(y - self.PAN_Y) <= 10:
            self.mixer.set_pan(self.idx, 0.0)
        elif self.TRACK_TOP - 12 <= y <= self.TRACK_BOT + 10:
            if self.idx is None:
                self.mixer.set_master(1.0)
            else:
                self.mixer.set_gain(self.idx, 1.0)
        else:
            return
        self._commit()
        self.redraw()

    def _set_gain_from_y(self, y):
        span = float(self.TRACK_BOT - self.TRACK_TOP)
        g = max(0.0, min(MIXER_MAX_GAIN, (self.TRACK_BOT - y) / span * MIXER_MAX_GAIN))
        g = round(g, 3)
        if self.idx is None:
            self.mixer.set_master(g)
        else:
            self.mixer.set_gain(self.idx, g)
        self.redraw()

    def _set_pan_from_x(self, x):
        mid = (self.PAN_X0 + self.PAN_X1) / 2.0
        half = (self.PAN_X1 - self.PAN_X0) / 2.0
        pan = max(-1.0, min(1.0, (x - mid) / half))
        if abs(pan) < 0.06:
            pan = 0.0
        self.mixer.set_pan(self.idx, round(pan, 2))
        self.redraw()

    # --- drawing
    def redraw(self):
        self.delete("all")
        ch, _snap = self._state()
        g = float(ch["gain"])
        master = self.idx is None
        audible = True if master else self.mixer.is_audible(self.idx)
        top, bot, tx = self.TRACK_TOP, self.TRACK_BOT, self.TRACK_X
        # label + dB value
        self.create_text(self.W / 2.0, 12, text=self.label, font=("Segoe UI", 8, "bold"),
                         fill=(ACCENT if audible else MUTED))
        self.create_text(self.W / 2.0, 30, text=self._db_text(g), font=("Segoe UI", 7),
                         fill=(FG if audible else MUTED))
        # fader track, unity tick, fill, handle
        self.create_rectangle(tx - 3, top, tx + 3, bot, fill=FIELD_BG, outline=FIELD_EDGE)
        yu = bot - (1.0 / MIXER_MAX_GAIN) * (bot - top)
        self.create_line(tx - 9, yu, tx + 9, yu, fill=FIELD_EDGE)
        y = bot - (g / MIXER_MAX_GAIN) * (bot - top)
        if g > 0:
            self.create_line(tx, y, tx, bot, fill=ACCENT, width=2)
        self.create_rectangle(tx - 11, y - 5, tx + 11, y + 5,
                              fill=("#e6e9ee" if audible else "#7d8590"), outline="#14171b")
        # signal meter bar (raw pair peak; master shows the mixed output peak)
        mx0, mx1 = self.METER_X0, self.METER_X1
        self.create_rectangle(mx0, top, mx1, bot, fill=FIELD_BG, outline=FIELD_EDGE, tags="meter_bg")
        self.create_rectangle(mx0 + 1, bot - 1, mx1 - 1, bot - 1, fill=GREEN, outline="",
                              tags="meter_fill", state="hidden")
        self.create_line(mx0 + 1, bot, mx1 - 1, bot, fill="#ffffff", tags="meter_hold", state="hidden")
        self._paint_meter()
        if master:
            self.create_text(self.W / 2.0, self.MS_Y0 + 22, text="master", font=("Segoe UI", 7), fill=MUTED)
            return
        # Mute / Solo
        for txt, x0, active, on_fill, on_edge in (
                ("M", 4, ch["mute"], "#6b2a2a", ERR),
                ("S", 26, ch["solo"], "#6b4a12", ACCENT)):
            self.create_rectangle(x0, self.MS_Y0, x0 + 20, self.MS_Y1,
                                  fill=(on_fill if active else FIELD_BG),
                                  outline=(on_edge if active else FIELD_EDGE))
            self.create_text(x0 + 10, (self.MS_Y0 + self.MS_Y1) / 2.0, text=txt,
                             font=("Segoe UI", 8, "bold"), fill=("#ffffff" if active else MUTED))
        # balance / pan
        pan = float(ch["pan"])
        py = self.PAN_Y
        self.create_line(self.PAN_X0, py, self.PAN_X1, py, fill=FIELD_EDGE, width=2)
        mid = (self.PAN_X0 + self.PAN_X1) / 2.0
        self.create_line(mid, py - 4, mid, py + 4, fill=CARD_EDGE)
        px = mid + pan * (self.PAN_X1 - self.PAN_X0) / 2.0
        self.create_rectangle(px - 2.5, py - 7, px + 2.5, py + 7,
                              fill=("#e6e9ee" if abs(pan) > 0.001 else "#8a929e"), outline="#14171b")
        if abs(pan) < 0.005:
            ptxt = "C"
        elif pan < 0:
            ptxt = "L%d" % int(round(-pan * 100))
        else:
            ptxt = "R%d" % int(round(pan * 100))
        self.create_text(self.W / 2.0, py + 18, text=ptxt, font=("Segoe UI", 7), fill=MUTED)


def _ui_entry(parent, textvariable, width=28, font=("Segoe UI", 10)):
    return tk.Entry(parent, textvariable=textvariable, width=width, font=font,
                    bg=FIELD_BG, fg=FG, insertbackground=ACCENT, relief=tk.FLAT,
                    highlightthickness=1, highlightbackground=FIELD_EDGE,
                    highlightcolor=ACCENT, bd=0)


def _ui_card(parent, title=None, pack_kw=None):
    """Bordered section card; returns (outer frame, inner body frame)."""
    outer = tk.Frame(parent, bg=CARD_BG, highlightbackground=CARD_EDGE,
                     highlightthickness=1, bd=0)
    if pack_kw:
        outer.pack(**pack_kw)
    inner = tk.Frame(outer, bg=CARD_BG)
    if title:
        head = tk.Frame(outer, bg=CARD_BG)
        head.pack(fill=tk.X, padx=14, pady=(10, 0))
        tk.Frame(head, bg=ACCENT, width=3, height=11).pack(side=tk.LEFT, padx=(0, 7))
        tk.Label(head, text=title.upper(), bg=CARD_BG, fg=ACCENT,
                 font=("Segoe UI", 8, "bold")).pack(side=tk.LEFT)
        inner.pack(fill=tk.BOTH, expand=True, padx=14, pady=(7, 12))
    else:
        inner.pack(fill=tk.BOTH, expand=True, padx=14, pady=12)
    return outer, inner


def _panel_font(size, bold=True):
    if not HAVE_PIL:
        return None
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    candidates = []
    if bold:
        candidates += ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/seguisb.ttf", "C:/Windows/Fonts/arialbd.ttf"]
    else:
        candidates += ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]
    # the same fonts seen from WSL, then common Linux fonts (offline renders, Linux runs)
    candidates += [c.replace("C:/", "/mnt/c/") for c in candidates]
    candidates += ["/usr/share/fonts/truetype/dejavu/DejaVuSans%s.ttf" % ("-Bold" if bold else ""),
                   "DejaVuSans%s.ttf" % ("-Bold" if bold else "")]
    font = None
    for path in candidates:
        if os.path.exists(path):
            try:
                font = ImageFont.truetype(path, int(round(size)))
                break
            except Exception:
                pass
    if font is None:
        try:
            font = ImageFont.load_default()
        except Exception:
            font = None
    _FONT_CACHE[key] = font
    return font


def _draw_round_gradient(img, box, radius, top, bottom, outline, outline_w, shadow=True):
    """Draw a rounded vertical-gradient rectangle onto an RGBA image (local tile, fast)."""
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    w, h = x1 - x0, y1 - y0
    if w <= 1 or h <= 1:
        return
    radius = max(1, min(int(round(radius)), w // 2, h // 2))
    d = ImageDraw.Draw(img)
    if shadow:
        off = max(2, int(round(h * 0.055)))
        sc = tuple(shadow) if isinstance(shadow, (tuple, list)) else (74, 11, 15)   # True = the red panel's shadow
        d.rounded_rectangle((x0, y0 + off, x1, y1 + off), radius=radius, fill=sc + (255,))
    tile = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    td = ImageDraw.Draw(tile)
    for yy in range(h):
        t = yy / max(1, h - 1)
        col = tuple(int(round(top[i] * (1 - t) + bottom[i] * t)) for i in range(3)) + (255,)
        td.line((0, yy, w, yy), fill=col)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    tile.putalpha(mask)
    img.alpha_composite(tile, (x0, y0))
    if outline is not None:
        d.rounded_rectangle((x0, y0, x1 - 1, y1 - 1), radius=radius, outline=outline + (255,),
                            width=max(1, int(round(outline_w))))


def _ellipse(d, cx, cy, r, fill=None, outline=None, width=1):
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill, outline=outline, width=max(1, int(round(width))))


_PAD_TILE_CACHE = {}


PAD_PEAK_FLOOR = 18.0
_PAD_PEAK = PAD_PEAK_FLOOR


def pad_reset_peak():
    global _PAD_PEAK
    _PAD_PEAK = PAD_PEAK_FLOOR


def pad_note_peak(rgb):
    """Track the brightest pad channel seen so dim/bright note pulses keep their ratio."""
    global _PAD_PEAK
    try:
        m = max(float(c) for c in rgb)
    except Exception:
        return False
    if m > _PAD_PEAK:
        _PAD_PEAK = m
        return True
    return False


def pad_rgb_bright(rgb, peak=None):
    """Map an MPC pad LED colour to display RGB while preserving its brightness level.

    The MPC sends raw 0..127 colours scaled by its LED-brightness setting; the app stores
    them 0..255. Normalising every state to full brightness hid note flashes (dim yellow
    4,4,0 and bright yellow 9,9,0 looked identical). Scale relative to the brightest
    channel seen (at least PAD_PEAK_FLOOR), so active/flash states stay bright and dim
    rests become visibly dimmer while keeping the hue."""
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    m = max(r, g, b)
    if m <= 0:
        return (0, 0, 0)
    ref = max(float(peak if peak is not None else _PAD_PEAK), float(m), 1.0)
    scale = 255.0 / ref
    return (min(255, int(round(r * scale))),
            min(255, int(round(g * scale))),
            min(255, int(round(b * scale))))


def pad_tile_photo(rgb, w_px, h_px):
    """Render one pad tile (rounded coloured LED outline + dark cap) at the requested display size."""
    if not HAVE_PIL:
        return None
    col = pad_rgb_bright(rgb)
    key = (col, int(w_px), int(h_px))
    if key in _PAD_TILE_CACHE:
        return _PAD_TILE_CACHE[key]
    S = 3
    W, H = max(9, int(round(w_px)) * S), max(9, int(round(h_px)) * S)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    m = min(W, H)
    margin = max(1, int(round(0.03 * m)))
    radius = max(2, int(round(0.14 * m)))
    outer = (margin, margin, W - margin, H - margin)
    _draw_round_gradient(img, outer, radius, col, tuple(int(c * 0.55) for c in col),
                         (15, 15, 15), max(1, int(round(0.018 * m))), shadow=False)
    inset = margin + max(2, int(round(0.055 * m)))
    inner = (inset, inset, W - inset, H - inset)
    inner_r = max(2, int(round(0.09 * m)))
    _draw_round_gradient(img, inner, inner_r, (44, 44, 44), (18, 18, 18),
                         (10, 10, 10), max(1, int(round(0.012 * m))), shadow=False)
    ImageDraw.Draw(img).rounded_rectangle(inner, radius=inner_r,
                                          outline=tuple(int(c * 0.62) for c in col) + (255,),
                                          width=max(1, int(round(0.014 * m))))
    out = img.resize((max(1, int(w_px)), max(1, int(h_px))), _LANCZOS)
    photo = ImageTk.PhotoImage(out)
    if len(_PAD_TILE_CACHE) > 300:
        _PAD_TILE_CACHE.clear()
    _PAD_TILE_CACHE[key] = photo
    return photo


def led7(rgb):
    """A 7-bit colour from the surface sysex as 8-bit; a gamma lifts the low values (the Force shows empty
    clip slots at a few percent of the track colour) without turning dim colours into full ones."""
    if not any(rgb):
        return None
    # LEDs look much brighter than their PWM value: MPC's "white" is only 25/127 but reads as white on the pads
    return tuple(min(255, int(round(255.0 * 1.35 * (max(0, int(c)) / 127.0) ** 0.4))) for c in rgb)


_ZONE_CACHE = {}


def pad_zone_image(zones, num, w_px, h_px):
    """A Live III / Force pad: grey cap, pad number, and its LEDs (1 = whole edge, 4 = the four corners)."""
    key = (tuple(zones), num, int(w_px), int(h_px))
    if key in _ZONE_CACHE:
        return _ZONE_CACHE[key]
    if len(_ZONE_CACHE) > 400:              # colours change all the time: keep the cache bounded (both pad styles)
        _ZONE_CACHE.clear()
    S = 3
    W, H = max(9, int(round(w_px)) * S), max(9, int(round(h_px)) * S)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    m = min(W, H)
    rad = max(2, int(0.05 * m))
    d.rounded_rectangle((0, 0, W - 1, H - 1), radius=rad, fill=(20, 20, 22, 255))
    ring = max(2, int(0.075 * m))
    inset = max(1, int(0.03 * m))
    off = (58, 58, 62)
    if len(zones) == 4:
        # corners: 0 bottom-left, 1 bottom-right, 2 top-right, 3 top-left is a guess to check on the device
        aw, ah = int(W * 0.40), int(H * 0.40)
        x0, y0, x1, y1 = inset, inset, W - 1 - inset, H - 1 - inset
        boxes = {   # each corner = a horizontal and a vertical arm
            3: [(x0, y0, x0 + aw, y0 + ring), (x0, y0, x0 + ring, y0 + ah)],
            2: [(x1 - aw, y0, x1, y0 + ring), (x1 - ring, y0, x1, y0 + ah)],
            1: [(x1 - aw, y1 - ring, x1, y1), (x1 - ring, y1 - ah, x1, y1)],
            0: [(x0, y1 - ring, x0 + aw, y1), (x0, y1 - ah, x0 + ring, y1)],
        }
        for z, rects in boxes.items():
            col = zones[z] or off
            for r in rects:
                d.rectangle(r, fill=col + (255,))
    else:
        # Force: the whole pad lights up; unlit pads are the grey cap
        col = zones[0]
        fill = col if col else (62, 62, 66)
        d.rounded_rectangle((inset, inset, W - 1 - inset, H - 1 - inset), radius=rad, fill=fill + (255,))
        d.rounded_rectangle((inset, inset, W - 1 - inset, H - 1 - inset), radius=rad, outline=(10, 10, 10, 255),
                            width=max(1, int(0.02 * m)))
        out = img.resize((max(1, int(w_px)), max(1, int(h_px))), _LANCZOS)
        _ZONE_CACHE[key] = out
        return out
    cap = inset + ring + max(1, int(0.02 * m))
    d.rounded_rectangle((cap, cap, W - 1 - cap, H - 1 - cap), radius=max(1, rad // 2), fill=(74, 74, 78, 255))
    if num is not None:
        f = _panel_font(max(6, int(0.10 * m)), True)
        d.text((cap + int(0.05 * m), cap + int(0.03 * m)), "%02d" % num, font=f, fill=(200, 200, 200, 255))
    out = img.resize((max(1, int(w_px)), max(1, int(h_px))), _LANCZOS)
    _ZONE_CACHE[key] = out
    return out


def lit_overlay_image(rgb, alpha, w_px, h_px, radius_px):
    img = Image.new("RGBA", (max(1, int(w_px)), max(1, int(h_px))), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((0, 0, img.width - 1, img.height - 1), radius=max(1, int(radius_px)),
                                          fill=tuple(rgb) + (int(alpha),), outline=tuple(rgb) + (255,),
                                          width=max(1, int(round(min(w_px, h_px) * 0.06))))
    return img


_LED_TILE_CACHE = {}


def led_colour(value, name=None):
    """Map the MPC's button-LED CC value to an overlay colour; None = unlit/default cap.

    Per the MPC SDK controller-mode-midi docs (buttons-and-leds.md), MPC One+ button LEDs are
    single/two-colour with a dim state:
        0x00 off, 0x01 first colour dim, 0x02 second colour dim,
        0x03 first colour full, 0x04 second colour full.
    On the MPC One+ the first colour is white and the second is red (16 LEVELS turns red while
    the Notes page is open = value 4; SHIFT-held UNDO/REDO is dim red = value 2)."""
    v = int(value)
    # Value 2 = second colour dim, 4 = second colour full. On the MPC One+ the pad-bank
    # buttons (A/B/C/D - i.e. their E/F/G/H Shift labels) are red LEDs: all four glow dim red
    # and the selected bank is bright red.
    return {
        2: (156, 42, 38),          # second colour dim: dim red (REDO during Shift, unselected banks)
        3: (255, 252, 242),        # first colour full: bright white (with glow)
        4: (255, 72, 58),          # second colour full: red (16 LEVELS in Notes, TC, selected bank)
    }.get(v)


def button_led_photo(rgb, w_px, h_px, radius_px):
    """Lit button cap: a full-size glossy rounded tile with a soft glow halo behind it."""
    if not HAVE_PIL:
        return None
    glow_px = max(2, int(round(min(w_px, h_px) * 0.16)))
    key = (tuple(rgb), int(w_px), int(h_px), int(round(radius_px)), glow_px)
    if key in _LED_TILE_CACHE:
        return _LED_TILE_CACHE[key]
    S = 3
    cw, ch = max(9, int(round(w_px)) * S), max(9, int(round(h_px)) * S)
    pad = glow_px * S
    W, H = cw + 2 * pad, ch + 2 * pad
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    r = max(2, min(int(round(radius_px * S)), cw // 2, ch // 2))

    # soft glow halo behind the cap
    gl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(gl)
    for i in range(pad, 0, -1):
        a = int(10 + 55 * (1.0 - i / float(pad)) ** 2)
        gd.rounded_rectangle((pad - i, pad - i, pad + cw + i - 1, pad + ch + i - 1),
                             radius=r + i, fill=tuple(rgb) + (a,))
    img.alpha_composite(gl)

    def mix(c, f, add=0):
        return tuple(max(0, min(255, int(round(c * f + add)))) for c in rgb)

    # glossy 3-stop vertical gradient (bright top, saturated middle, slightly darker bottom)
    tile = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    td = ImageDraw.Draw(tile)
    top, mid, bot = mix(rgb, 0.80, 48), rgb, mix(rgb, 0.78, 0)
    for yy in range(ch):
        t = yy / max(1, ch - 1)
        if t < 0.45:
            k = t / 0.45
            col = tuple(int(round(top[i] * (1 - k) + mid[i] * k)) for i in range(3))
        else:
            k = (t - 0.45) / 0.55
            col = tuple(int(round(mid[i] * (1 - k) + bot[i] * k)) for i in range(3))
        td.line((0, yy, cw, yy), fill=col + (255,))
    mask = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, cw - 1, ch - 1), radius=r, fill=255)
    tile.putalpha(mask)
    img.alpha_composite(tile, (pad, pad))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((pad, pad, pad + cw - 1, pad + ch - 1), radius=r,
                        outline=mix(rgb, 0.55, 0) + (255,),
                        width=max(1, int(round(0.02 * min(cw, ch)))))
    inset = max(2, int(round(0.10 * min(cw, ch))))
    if cw - 2 * inset > 4 and ch - 2 * inset > 4:
        hl = mix(rgb, 0.9, 30) + (170,)
        d.rounded_rectangle((pad + inset, pad + inset,
                             pad + cw - 1 - inset, pad + max(inset + 2, int(ch * 0.62))),
                            radius=max(2, r - inset), outline=hl,
                            width=max(1, int(round(0.018 * min(cw, ch)))))
    out = img.resize((cw // S + 2 * glow_px, ch // S + 2 * glow_px), _LANCZOS)
    photo = ImageTk.PhotoImage(out)
    if len(_LED_TILE_CACHE) > 300:
        _LED_TILE_CACHE.clear()
    _LED_TILE_CACHE[key] = photo
    return photo


# ---------------------------------------------------------------------------
class App:
    model = "one"            # class defaults, so partly built instances (tests, tools) act as the MPC One
    device_layout = None
    profile_path = None
    dial_press_name = "CURSOR-CENTRE"   # button sent when the data dial is clicked without turning

    def __init__(self, root, conn, info, buttons, knobs, meta, model="one",
                 screen_source="addin", rscreen_password=""):
        self.screen_source = screen_source if rscreen is not None else "addin"
        self.rscreen_password = rscreen_password
        self.rs = None
        self.recorder = None
        self.root = root
        self.model = model if model in MODELS else "one"
        self.profile_path = PROFILE_PATH if getattr(self, "model", "one") == "one" else os.path.join(DEVICES_DIR, self.model, "buttons.conf")
        self.knob_names = dict(KNOB_NAMES)     # knob index -> turn name; device models replace these
        self.touch_names = dict(TOUCH_NAMES)   # knob index -> touch-note button name
        self.device_layout = None
        self.conn = conn
        self.info = info
        self.meta = meta
        self.buttons = buttons
        self.knobs = knobs
        self.available = set(buttons)
        self.latched = {}            # name -> popup widget (or None for canvas controls)
        self._closing = False
        self._fullscreen = False
        self.ui_calls = queue.Queue()
        self.worker = Worker(self.post)
        self._ql_ops = collections.deque()
        self._ql_cond = threading.Condition()
        self._ql_sent_touch = set()
        self._qlink_active = set()
        self._popups = {}
        self.macros = load_macros()
        self.macro_selected = 0
        self._macro_recording = None
        self._macro_record_last_t = 0.0
        self._macro_ui_refresh = None
        self._macro_playing = False
        self._macro_play_stop = None
        self._macro_play_thread = None
        self._macro_play_text = ""
        self._diag_text = None
        self._diag_capture_btn = None
        self._diag_dur_var = None

        # screen / canvas state
        self._scale = 0.0
        self._ox = 0
        self._oy = 0
        self._panel_base_img = None
        self._panel_photo = None
        self._bg_item = None
        self._screen_item = None
        self._screen_photo = None
        self._screen_notice = None    # (title, detail, error) drawn over the virtual touch screen
        self._last_frame_pil = None
        self._last_frame_png = None
        self._screen_recv_ts = 0.0
        self._screen_render_ms = 0.0
        self._resize_job = None
        self._pending_canvas_size = None
        self.big_label = None
        self.big_photo = None
        self._big_popup = None
        self._drag = None
        self._knob_drag = None
        self._dial_drag = None
        self._knob_lines = []
        self._dial_line = None
        self._led_items = []
        self._knob_ticks = []
        self._dial_ticks = []
        self._dial_marker = None
        self._btn_led_photos = []
        self.button_leds = {}        # button name -> MPC LED CC value (channel 0, CC = note)
        _cfg = load_config()
        self.skin_key = _cfg.get("skin") if _cfg.get("skin") in SKINS else "red"
        self.skin = SKINS[self.skin_key]
        # The wide ("Expand") layout is the MPC One panel only; Live III/Force have one panel size.
        self.layout_mode = (_cfg.get("layout") if _cfg.get("layout") in ("square", "wide") else "square") \
            if getattr(self, "model", "one") == "one" else "square"
        self.trail_enabled = bool(_cfg.get("trail", False))
        self.trail_screen = bool(_cfg.get("trail_screen", True))
        self.trail_controls = bool(_cfg.get("trail_controls", True))
        self.trail_hardware = bool(_cfg.get("trail_hardware", True))
        self.trail_sync = bool(_cfg.get("trail_sync", True))
        self.trail_colors = {
            "screen": _trail_color(_cfg.get("trail_color_screen"), DEFAULT_TRAIL_COLORS["screen"]),
            "controls": _trail_color(_cfg.get("trail_color_controls"), DEFAULT_TRAIL_COLORS["controls"]),
            "hardware": _trail_color(_cfg.get("trail_color_hardware"), DEFAULT_TRAIL_COLORS["hardware"]),
        }
        self._trail_seq = 0
        self._trail_last = None
        self._trail_anims = []
        self._trail_tick_job = None
        self._local_action_times = {}
        self._hw_trail_last = {}
        self._hw_fast_last = {}
        self.pad_colors = {}
        self._pad_save_job = None
        self._pad_pending = {}
        self._pad_drawn_at = {}
        self._pad_pump_jobs = {}
        self._knob_angles = [0.0] * 8
        self._dial_angle = 0.0
        self._screen_touch_down = False
        self._screen_last_xy = (0, 0)
        self._screen_last_t = 0.0
        self.qlink_bank = 1
        try:
            with open(BANK_STATE_PATH, encoding="ascii") as _f:
                _b = int(_f.read().strip())
                if 1 <= _b <= 4:
                    self.qlink_bank = _b
        except Exception:
            pass
        self.qlink_panel = _cfg.get("qlink_panel") if _cfg.get("qlink_panel") in QLINK_PANEL_MODES else "off"
        self.qlink_values = []
        self.xfader_panel = bool(_cfg.get("xfader_panel", False))
        try:
            self.xfader_value = max(0, min(127, int(_cfg.get("xfader_value", 64))))
        except (TypeError, ValueError):
            self.xfader_value = 64
        self._xfader_hit = None
        self._xfader_last_click = 0.0
        self._xfader_last_click_kind = None
        self._xfader_sending = False
        self._xfader_sent_at = 0.0
        self._xfader_save_job = None
        self._xfader_pending = None
        self._qlink_hits = []
        self._fav_hits = []
        self._shift_hits = []
        self.shift_buttons = bool(_cfg.get("shift_buttons", True))
        self.favorites_panel = bool(_cfg.get("favorites_panel", True))
        self.favorites_collapsed = bool(_cfg.get("favorites_collapsed", False))
        self._fav_toggle_hit = None
        self._fav_preset_hits = []
        _fs = load_favorites()
        if not isinstance(_fs, dict) or not _fs.get("presets"):
            # New user: no favorites yet, one empty preset (add actions as needed).
            _fs = {"active": 0, "presets": [{"name": "Preset 1", "favorites": []}]}
        self.favorite_presets = _fs["presets"]
        try:
            self.favorite_preset = max(0, min(len(self.favorite_presets) - 1, int(_fs.get("active", 0) or 0)))
        except Exception:
            self.favorite_preset = 0
        self.favorites = self.favorite_presets[self.favorite_preset].setdefault("favorites", [])
        self._qlink_drag = None
        self._qlink_preview = {}
        self._qlink_scale = {}
        self._qlink_sent = {}
        self._qlink_last_actual = {}
        self._qlink_side_rect = None
        self._qlink_proc = None
        self._led_proc = None
        self._obs_cond = threading.Condition()
        self._obs_seq = 0
        self._obs_png = None
        self._obs_server = None
        self._obs_url = None
        if self.screen_source == "akai":
            # picture, touch and audio from the MPC's own screen sharing (port 7447); the audio feeds the same
            # desktop player, output picker and OBS audio as Link Audio does
            def on_rs_status(t):
                self.post(lambda t=t: self._rs_status(t))
            self.rs = rscreen.RemoteScreen(self.conn.host, self.rscreen_password,
                                           on_frame=self._rs_frame, on_audio=self._rs_audio,
                                           on_status=on_rs_status)
            self.rs.want_audio = False
            self.rs_audio = rscreen.RemoteScreenAudio(self.rs)
            self._route_touch_to_rscreen()
        else:
            self.rs = None
            self.rs_audio = None
        self.link_audio = LinkAudioReceiver(remote_host=self.conn.host,
                                            remote_user=getattr(self.conn, "user", "root"))
        self.mixer = OutputMixer(state=_cfg.get("mixer"))
        self.tap_audio = MpcTapAudio(remote_host=self.conn.host,
                                     remote_user=getattr(self.conn, "user", "root"),
                                     pair=str(_cfg.get("tap_pair", "all") or "all"),
                                     mixer=self.mixer)
        self.usb_audio = UsbCaptureBridge() if os.name == "nt" else None
        if self.usb_audio is not None:
            self.usb_audio.mixer = self.mixer
            self.usb_audio.gadget_reset = self._reset_mpc_usb_gadget
        self.audio_source_pref = str(_cfg.get("audio_source", "auto") or "auto")
        self.tap_pair = str(_cfg.get("tap_pair", "all") or "all")
        # MPC Virtual ASIO feed (exclusive): USB capture publishing wins when both keys are
        # set, otherwise asio_share (default true) selects the SSH/LAN engine tap.
        self.asio_feed = "usb" if bool(_cfg.get("usb_capture_publish", False)) else (
            "tap" if bool(_cfg.get("asio_share", True)) else "off")
        if os.name == "nt" and self.asio_feed == "tap":
            try:                     # feed Local\\MPCVC-Tap for the virtual ASIO driver
                self.tap_audio.enable_asio_share()
            except Exception:
                pass
        self.audio = self._pick_audio_source(self.audio_source_pref)
        self.desktop_audio_enabled = bool(_cfg.get("audio", True))
        self.audio_device = str(_cfg.get("audio_device", "") or "")
        self.audio_delay_ms = clamp_audio_delay_ms(_cfg.get("audio_delay_ms", 0))
        self.screen_fast = bool(_cfg.get("screen_fast", False))
        # Optional cap on the screen stream rate sent to the MPC add-in (0 = mode default:
        # 30 fps fast / 8 fps full). Each streamed frame costs the MPC ~12 ms capture +
        # ~18 ms PNG encode, so 30 fps is heavy on the MPC CPU while its UI animates.
        try:
            self.screen_fps = max(0, int(_cfg.get("screen_fps", 0) or 0))
        except (TypeError, ValueError):
            self.screen_fps = 0
        self._screen_gen = 0
        self._screen_resp = None
        self._screen_notice = ("Connecting to MPC screen...", "", False)
        self.audio_player = DesktopAudioPlayer(self.audio, self.audio_device, delay_ms=self.audio_delay_ms)
        self.input_sender = None
        if mvc_inputs is not None:
            try:
                self.input_sender = mvc_inputs.MpcInputSender(self.conn.host, getattr(self.conn, "user", "root"))
                self.input_sender.configure(
                    device_on=bool(_cfg.get("input_device_on", False)),
                    device_index=int(_cfg.get("input_device_index", 0) or 0),
                    device_name=str(_cfg.get("input_device_name", "") or ""),
                    desktop_on=bool(_cfg.get("input_desktop_on", False)),
                    file_on=bool(_cfg.get("input_file_on", False)),
                    file_path=str(_cfg.get("input_file", "") or ""),
                    usb_device=str(_cfg.get("input_usb_device", "") or ""))
            except Exception:
                self.input_sender = None
        self._app_audio_feed = None
        # Optional (off by default): mix the app's own MPC playback into the desktop input.
        # Off avoids feeding the MPC's own output back into its inputs (feedback tail).
        self.input_playback_bridge = bool(_cfg.get("input_playback_bridge", False))
        self._audio_badge_next = 0.0
        self._obs_capture_lock = threading.Lock()
        self._top_hwnd = None

        root.title(APP_NAME)
        try:
            root.iconbitmap(default=ICON_PATH)
        except Exception:
            pass
        root.configure(bg=BG)
        try:
            root.overrideredirect(True)     # frameless: in-app title bar and window buttons
        except Exception:
            pass
        self._fullscreen = False
        self._maximized = False
        self._pre_max_geom = ""
        self._fs_geom = ""
        self._win_hwnd = None
        self._drag_state = None
        self._resize_state = None
        self._panel_active = None
        self._modal_close = None
        self._modal = None
        self._modals = []
        try:
            root._mvc_app = self
        except Exception:
            pass
        root.geometry(_main_window_geometry(root, getattr(self, "layout_mode", "square") == "wide"))
        root.minsize(760, 700)
        root.resizable(True, True)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<F11>", lambda e: self.toggle_fullscreen())
        root.bind("<Escape>", self._escape)

        self._build_model()
        self._build_led_names()
        self._load_pad_colors()
        self._load_button_leds()
        self._build_toolbar()
        self._build_canvas()
        self._build_statusbar()
        self._build_window_grips()
        for _ms in (60, 600, 1800):
            try:
                self.root.after(_ms, self._apply_frameless_style)
            except Exception:
                pass
        if HAVE_PIL:
            self._panel_base_img = self._render_panel_base()
        self._poll_ui()
        threading.Thread(target=self._qlink_worker, daemon=True).start()
        threading.Thread(target=self._qlink_panel_loop, daemon=True).start()
        if self.rs is not None:
            self.rs.start()
            self.root.after(5000, self._watch_rscreen)
        else:
            threading.Thread(target=self._screen_loop, daemon=True).start()
        if getattr(self, "model", "one") == "one":      # usbmon LED/pad mirroring is MPC One specific (Live III kernels have no usbmon)
            threading.Thread(target=self._led_monitor_loop, daemon=True).start()
            threading.Thread(target=self._hardware_listen_loop, daemon=True).start()
        else:                                           # Live III / Force: the addin's /leds and /input
            threading.Thread(target=self._device_led_loop, daemon=True).start()
        if self.desktop_audio_enabled:
            self.audio_player.enable()
        self.root.after(2000, self._keepalive)
        threading.Thread(target=self._addin_watchdog_loop, daemon=True).start()
        self.usb_capture_bridge = None
        if self.usb_audio is not None and getattr(self, "asio_feed", "off") == "usb":
            try:
                self.usb_audio.share = True
                self.usb_audio.start()
                self.usb_capture_bridge = self.usb_audio
            except Exception:
                self.usb_capture_bridge = None
        if mvc_inputs is not None:
            threading.Thread(target=self._input_bridge_loop, daemon=True).start()
        threading.Thread(target=ensure_audiotap, args=(self.conn.host, getattr(self.conn, "user", "root")),
                         daemon=True).start()
        if getattr(self, "device_layout", None):
            self.root.after(1500, self._check_profile)

    def _input_level_text(self):
        ins = getattr(self, "input_sender", None)
        if ins is None:
            return ""
        try:
            st = ins.status()
        except Exception:
            return ""
        lv = st.get("levels", {})
        def bar(v):
            n = int(max(0.0, min(1.0, float(v) * 1.6)) * 10)
            return "\u2588" * n + "\u00b7" * (10 - n)
        s = "In 3/4 %s %3.0f%%   In 5/6 %s %3.0f%%   In 7/8 %s %3.0f%%" % (
            bar(lv.get("device", 0)), lv.get("device", 0) * 100,
            bar(lv.get("desktop", 0)), lv.get("desktop", 0) * 100,
            bar(lv.get("file", 0)), lv.get("file", 0) * 100)
        if st.get("recording"):
            s += "   REC " + os.path.basename(st.get("record_path") or "")
        if st.get("error"):
            s += "   " + str(st["error"])[:60]
        return s

    def _input_playback_bridge_wanted(self):
        """True when the "Desktop audio" input should also carry the app's own playback.

        WASAPI loopback captures Windows shared-mode render endpoints only. When the app plays
        the MPC audio through an ASIO driver (e.g. "ASIO: Focusrite USB ASIO"), ASIO bypasses
        the Windows mixer so the loopback hears silence; the app's own played stream is then
        mixed into the desktop input via AppPlaybackFeed.
        """
        try:
            ins = getattr(self, "input_sender", None)
            if ins is None or mvc_inputs is None:
                return False
            if not bool(getattr(self, "input_playback_bridge", False)):
                return False
            dev = str(getattr(self, "audio_device", "") or "")
            if not dev.lower().startswith("asio:"):
                return False
            if not bool(getattr(self, "desktop_audio_enabled", False)):
                return False
            return bool(ins.enabled_sources().get("desktop"))
        except Exception:
            return False

    def _sync_input_playback_bridge(self):
        ins = getattr(self, "input_sender", None)
        if ins is None or mvc_inputs is None:
            return
        want = self._input_playback_bridge_wanted()
        feed = getattr(self, "_app_audio_feed", None)
        if want and feed is None:
            try:
                feed = mvc_inputs.AppPlaybackFeed(
                    lambda: getattr(self, "audio", None), ins.desktop,
                    get_active=lambda: bool(getattr(self, "desktop_audio_enabled", False)))
                feed.start()
                self._app_audio_feed = feed
            except Exception:
                self._app_audio_feed = None
        elif not want and feed is not None:
            try:
                feed.stop()
            except Exception:
                pass
            self._app_audio_feed = None

    def _input_bridge_loop(self):
        while not getattr(self, "_closing", False):
            try:
                self._sync_input_playback_bridge()
            except Exception:
                pass
            time.sleep(1.0)

    # ------------------------------------------------------------- audio source
    def _pick_audio_source(self, pref):
        """Choose the audio receiver: direct engine tap (Out 1/2..7/8) or Link Audio.

        pref: "tap" (MPC outputs), "link" (MPC Main over Link Audio) or "auto" (use the
        direct tap when the MPC-side mvc_audiotap.so answers, else Link Audio).
        """
        link = getattr(self, "link_audio", None)
        tap = getattr(self, "tap_audio", None)
        rs_audio = getattr(self, "rs_audio", None)
        usb = getattr(self, "usb_audio", None)
        if tap is None:
            return getattr(self, "audio", rs_audio or link)
        pref = (pref or "auto").lower()
        if pref == "usb":
            return usb if usb is not None else (rs_audio or link or tap)
        if pref == "tap":
            return tap
        if pref == "link":
            return link
        if pref == "rscreen" and rs_audio is not None:
            return rs_audio
        try:
            if tap.probe(1.5):
                return tap
        except Exception:
            pass
        return rs_audio if rs_audio is not None else link

    def _apply_audio_source_pref(self, pref):
        self.audio_source_pref = (pref or "auto").lower()
        try:
            new = self._pick_audio_source(self.audio_source_pref)
        except Exception:
            new = getattr(self, "audio", None)
        if new is None or new is getattr(self, "audio", None):
            return
        self.audio = new
        try:
            if getattr(self, "audio_player", None) is not None:
                self.audio_player.set_receiver(new)
        except Exception:
            pass

    def _apply_asio_feed_runtime(self, tap_on, usb_on):
        """Start/stop the two Local\\MPCVC-Tap publishers to match the ASIO feed choice."""
        ta = getattr(self, "tap_audio", None)
        if ta is not None:
            try:
                if tap_on:
                    if hasattr(ta, "enable_asio_share"):
                        ta.enable_asio_share()
                    else:
                        ta.share = True
                elif hasattr(ta, "disable_asio_share"):
                    ta.disable_asio_share()
                else:
                    ta.share = False
            except Exception:
                pass
        ua = getattr(self, "usb_audio", None)
        if ua is not None:
            try:
                if usb_on:
                    if hasattr(ua, "enable_share"):
                        ua.enable_share()
                    else:
                        ua.share = True
                        ua.start()
                    self.usb_capture_bridge = ua
                else:
                    if hasattr(ua, "disable_share"):
                        ua.disable_share()
                    else:
                        ua.share = False
                    self.usb_capture_bridge = None
            except Exception:
                pass

    def set_asio_feed(self, mode):
        """Choose the MPC Virtual ASIO ring feed: "tap" (SSH/LAN, 32 ch), "usb" (Out 1/2) or "off".

        Saves asio_share (tap) and usb_capture_publish (usb) exclusively and applies at once.
        """
        mode = str(mode or "off").lower()
        if mode not in ASIO_FEED_LABELS:
            mode = "off"
        self.asio_feed = mode
        c = load_config()
        c["asio_share"] = mode == "tap"
        c["usb_capture_publish"] = mode == "usb"
        save_config(c)
        self._apply_asio_feed_runtime(mode == "tap", mode == "usb")
        self.set_status("MPC Virtual ASIO feed: %s" % ASIO_FEED_LABELS[mode])

    def _reset_mpc_usb_gadget(self):
        """Rebind the MPC's USB audio gadget (recovery for a wedged Windows USB capture
        stream). Unbinding/rebinding the UDC makes Windows re-enumerate the device; the
        add-in detects the recreated gadget and restarts its ALSA session automatically."""
        if not getattr(self.conn, "host", ""):
            raise RuntimeError("MPC connection not available")
        cmd = ("G=/sys/kernel/config/usb_gadget/mpcusbaudio; "
               "if [ -d \"$G\" ]; then U=$(cat \"$G/UDC\" 2>/dev/null); "
               "if [ -n \"$U\" ]; then echo '' > \"$G/UDC\" && sleep 1 && echo \"$U\" > \"$G/UDC\" && echo reset:$U; "
               "else echo no-udc; exit 3; fi; else echo no-gadget; exit 3; fi")
        out = self.conn.ssh_run(cmd, timeout=15.0)
        if "reset:" not in (out or ""):
            raise RuntimeError((out or "no output").strip()[:160])
        return out.strip()

    def _addin_watchdog_loop(self):
        """Recover the add-in / SSH tunnel when the MPC restarts or its preload changes
        (hardware-driver toggle, launcher mode switch, MPC app restart)."""
        fails = 0
        while not self._closing:
            time.sleep(3.0)
            if self._closing or getattr(self.conn, "direct", False):
                continue
            try:
                alive = self.conn.alive()
            except Exception:
                alive = False
            if not alive:
                try:
                    info = self.conn.connect()
                    self.post(lambda info=info: self._addin_recovered(info, "Reconnected to the MPC"))
                except AddinNeedsRestart:
                    self.post(self._ask_reload_addin)
                except Exception:
                    pass
                continue
            ok = False
            try:
                self.conn.get("/info", timeout=2.5)
                ok = True
            except Exception as e:
                ok = str(e).startswith("HTTP ")
            if ok:
                fails = 0
                continue
            fails += 1
            if fails < 2:
                continue
            fails = 0
            try:
                state, detail = check_or_load_addin(self.conn.host, getattr(self.conn, "user", "root"),
                                                    force=False, timeout=90.0)
            except Exception:
                state = "sshfail"
            if state in ("running", "loaded"):
                try:
                    info = json.loads(self.conn.get("/info", timeout=4.0))
                except Exception:
                    info = None
                if info:
                    msg = "MPC add-in reloaded" if state == "loaded" else "Connected to the MPC"
                    self.post(lambda info=info, msg=msg: self._addin_recovered(info, msg))
            elif state == "busy":
                self.post(self._ask_reload_addin)

    def _addin_recovered(self, info, msg):
        self.info = info or getattr(self, "info", {})
        self.set_status(msg)

    def _ask_reload_addin(self):
        if getattr(self, "_addin_asking", False) or self._closing:
            return
        self._addin_asking = True
        try:
            yes = self._ui_confirm(
                "The MPC add-in stopped answering (the MPC app may have restarted after a "
                "driver/mode change).\n\nLoad the add-in again now? This restarts the MPC app and "
                "drops unsaved project changes \u2014 save your project first.",
                title="Reload add-in", yes="Reload add-in", no="Not now")
        finally:
            self._addin_asking = False
        if not yes:
            return

        def work():
            try:
                state, detail = check_or_load_addin(self.conn.host, getattr(self.conn, "user", "root"),
                                                    force=True, timeout=150.0)
                if state in ("running", "loaded"):
                    try:
                        info = json.loads(self.conn.get("/info", timeout=4.0))
                    except Exception:
                        info = None
                    if info:
                        self.post(lambda info=info: self._addin_recovered(info, "MPC add-in reloaded"))
                else:
                    self.post(lambda detail=detail, state=state: self.set_status(
                        "MPC add-in reload failed (%s) %s" % (state, detail or ""), error=True))
            except Exception as e:
                self.post(lambda e=e: self.set_status("MPC add-in reload failed: %s" % e, error=True))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------- model
    def _build_led_names(self):
        """Map the MPC's button-LED CC numbers and control-surface messages to profile names."""
        self.led_names = {}
        self.hw_msg_map = {}
        try:
            with open(getattr(self, "profile_path", None) or PROFILE_PATH, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    name, rhs = line.split("=", 1)
                    parts = rhs.split()
                    if len(parts) != 2:
                        continue
                    name = name.strip()
                    tok = parts[0]
                    try:
                        channel = int(parts[1])
                    except ValueError:
                        continue
                    if tok.startswith("cc"):
                        try:
                            number = int(tok[2:])
                        except ValueError:
                            continue
                        self.hw_msg_map[("cc", number, channel)] = name
                    else:
                        try:
                            note = int(tok)
                        except ValueError:
                            continue
                        self.hw_msg_map[("note", note, channel)] = name
                        if channel == 1:
                            self.led_names[note] = name
        except Exception:
            pass

    def _build_model(self):
        self.button_defs = []
        self.button_rects = {}

        def add_btn(name, label, x, y, w, h, style="light", latch_default=False, cap_label=None, sub=None):
            b = {"name": name, "label": label, "sub": sub, "x": x, "y": y, "w": w, "h": h,
                 "style": style, "latch_default": latch_default, "cap_label": cap_label}
            self.button_defs.append(b)
            self.button_rects[name] = (x, y, w, h)

        if getattr(self, "model", "one") != "one":
            self._build_model_device(add_btn)
            return
        if getattr(self, "layout_mode", "square") == "wide":
            self._build_model_wide(add_btn)
            return

        # Geometry follows the official MPC One / MPC One+ top-panel diagram (272 x 272 mm square
        # body), mapped to a square 1000 x 990 design panel. Hardware body reference: x 8..1583,
        # y 25..1584 in the diagram; design = (px - 8) * 1000/1575, (py - 25) * 990/1559.
        cols = (615.0, 697.0, 778.5, 860.5, 942.0)      # 5-column button grid centres

        # Q-LINK button (top) and the 4 pad-bank buttons (A/B, C/D) at the right edge
        add_btn("QLINK-BANK", "Q-LINK", 874.9, 215.3, 52.1, 26.7, style="dark")
        for name, label, sub, bx, by in (
                ("PAD-BANK-A", "A", "E", 834.3, 367.0), ("PAD-BANK-B", "B", "F", 916.2, 367.0),
                ("PAD-BANK-C", "C", "G", 834.3, 436.9), ("PAD-BANK-D", "D", "H", 916.2, 436.9)):
            add_btn(name, label, bx, by, 51.4, 26.7, sub=sub)

        # left column (FULL LEVEL .. NOTE REPEAT): FULL LEVEL starts at the top of pad 13,
        # NOTE REPEAT ends at the bottom of pad 1 (cap bottom = pad bottom 934.7),
        # ERASE sits near NOTE REPEAT with a gap after COPY.
        left_y = (517.5, 600.5, 683.5, 820.0, 908.0)
        for i, (name, label, sub) in enumerate((
                ("FULL-LEVEL", "FULL LEVEL", "HALF LEVEL"),
                ("SIXTEEN-LEVELS", "16 LEVELS", "NOTES"),
                ("COPY", "COPY", "DELETE"),
                ("ERASE", "ERASE", None),
                ("NOTE-REPEAT", "NOTE REPEAT", "LATCH"))):
            add_btn(name, label, 47.6, left_y[i], 44.4, 26.7, sub=sub)

        # mode row (MAIN .. NEXT SEQ), 5 buttons right of the screen
        for cx, (name, label, sub) in zip(cols, (
                ("MAIN", "MAIN", "GRID"), ("BROWSE", "BROWSE", "SAVE"),
                ("CHANNEL-MIXER", "TRACK\nMIX", "PAD MIX"), ("TRACK-MUTE", "TRACK\nMUTE", "PAD MUTE"),
                ("NEXT-SEQ", "NEXT\nSEQ", "XYFX"))):
            add_btn(name, label, cx - 24.8, 516.2, 49.5, 24.0, sub=sub)

        # MENU / SHIFT under the mode row
        add_btn("MENU", "MENU", 588.6, 598.2, 38.7, 26.7, sub="PREFS")
        add_btn("SHIFT", "SHIFT", 588.6, 680.0, 38.7, 26.7, latch_default=True)

        # TAP TEMPO with UNDO / REDO directly below it in the right-most column
        add_btn("TAP-TEMPO", "TAP\nTEMPO", cols[4] - 24.8, 595.0, 49.5, 24.0, sub="GLOBAL")
        add_btn("UNDO", "UNDO", cols[4] - 24.8, 676.0, 49.5, 24.0, sub="REDO")

        # data - / + caps below the data dial
        add_btn("DATA-MINUS", None, 716.1, 728.4, 30.5, 24.8, style="dark", cap_label="−")
        add_btn("DATA-PLUS", None, 814.1, 728.4, 30.5, 24.8, style="dark", cap_label="+")

        # step / mode row (square-ish caps, 2-line labels for the long names)
        for cx, (name, label, sub) in zip(cols, (
                ("STEP-SEQ", "STEP\nSEQ", "AUTOMATION"), ("TIMING-CORRECT", "TC", "ON/OFF"),
                ("SAMPLER", "SAMPLER", "LOOPER"), ("SAMPLE-EDIT", "SAMPLE EDIT", "Q-LINK EDIT"),
                ("PROGRAM-EDIT", "PROGRAM\nEDIT", "MIDI CTRL"))):
            add_btn(name, label, cx - 24.5, 788.6, 49.0, 40.0, sub=sub)

        # transport row (REC .. PLAY START) in the black housing at the bottom
        for cx, (name, label, style) in zip(cols, (
                ("RECORD", "REC", "red"), ("OVERDUB", "OVER DUB", "red"), ("STOP", "STOP", "dark"),
                ("PLAY", "PLAY", "dark"), ("PLAY-START", "PLAY START", "dark"))):
            add_btn(name, label, cx - 21.0, 898.0, 42.0, 33.0, style=style)

        # pads (hardware 4 x 4 grid)
        pad_colours = {
            1: "#ee4040", 2: "#e2bd45", 3: "#f08b28", 4: "#f08b28",
            5: "#ee4040", 6: "#e2bd45", 7: "#38c96a", 8: "#27b8cc",
            9: "#9950e8", 10: "#e2bd45", 11: "#2d6ee8", 12: "#2d6ee8",
            13: "#9950e8", 14: "#9950e8", 15: "#38c96a", 16: "#2d6ee8",
        }
        pad_x = (131.4, 240.7, 349.9, 458.5)
        pad_y = (517.5, 625.5, 734.1, 841.4)
        pad_w, pad_h = 94.0, 93.3
        self.pads = []
        for row, pads in enumerate(((13, 14, 15, 16), (9, 10, 11, 12), (5, 6, 7, 8), (1, 2, 3, 4))):
            for col, num in enumerate(pads):
                name = "PAD-%d" % num
                rect = (pad_x[col], pad_y[row], pad_w, pad_h)
                hx = pad_colours[num].lstrip("#")
                rgb = tuple(int(hx[i:i + 2], 16) for i in (0, 2, 4))
                self.pads.append({"name": name, "num": num, "colour": pad_colours[num], "rgb": rgb, "rect": rect})
                self.button_rects[name] = rect
        # Q-Link knobs (top-to-bottom hardware 1..4) on the right of the screen
        self.knob_centers = [(740.8, 106.4), (740.8, 218.4), (740.8, 330.2), (740.8, 442.0)]
        self.knob_r = 36.2
        self.knob_hit_r = 42.0
        self.dial_center = (780.0, 640.0)
        self.dial_r = 49.5
        self.dial_hit_r = 66.0
        # Q-Link bank LEDs above the Q-LINK button (left to right = banks 1..4)
        self.led_centers = [(868.6, 181.3), (890.2, 181.3), (911.8, 181.3), (934.1, 181.3)]
        self.led_r = 4.6

        # square layout geometry (screen enlarged into the bezel borders)
        self.design_w, self.design_h = 1000, 968
        self.screen_rect = (33.4, 80.4, 616.5, 385.3)
        self.bezel = (21.0, 72.4, 641.3, 401.3)
        self.caption_pos = (330.0, 38.0)
        self.caption_size = 17
        self.caption_text = "MPC CONTROLLER"
        self.brand_pos = (895.0, 80.0)
        self.brand_sub_pos = (895.0, 99.0)
        self.brand_size = 21
        self.bank_pos = (901.0, 326.0)
        self.bank_rules = ((822.0, 868.0), (934.0, 980.0))
        self.housing_rect = (581.0, 876.0, 403.0, 65.0)

    def _build_model_device(self, add_btn):
        """Live III / Force: geometry from devices/<model>/layout.json (see tools/ and docs/LIVE3_FORCE.md)."""
        with open(os.path.join(DEVICES_DIR, self.model, "layout.json"), encoding="utf-8") as f:
            lay = json.load(f)
        self.device_layout = lay
        # Force's data wheel has a capacitive touch sensor (Note 111 on channel 1; Akai calls it
        # Keypad Enter) instead of a centre click; Live III has no dial press.
        self.dial_press_name = "WHEEL-TOUCH" if self.model == "force" else None
        self.design_w, self.design_h = int(round(lay["design"][0])), int(round(lay["design"][1]))
        self.screen_rect = tuple(lay["screen"])
        self.bezel = tuple(lay["bezel"])
        for b in lay["buttons"]:
            x, y, w, h = b["rect"]
            add_btn(b["name"], b.get("label"), x, y, w, h, style=b.get("style", "light"),
                    latch_default=(b["name"] == "SHIFT"), cap_label=b.get("cap_label"), sub=b.get("sub"))
            self.button_defs[-1].update(label_pos=b.get("label_pos", "cap"), sub_pos=b.get("sub_pos", "cap"),
                                        led=b.get("led"))
        self.pads = []
        for p in lay["pads"]:
            self.pads.append({"name": p["name"], "num": p["num"], "colour": "#000000", "rgb": (0, 0, 0),
                              "rect": tuple(p["rect"])})
            self.button_rects[p["name"]] = tuple(p["rect"])
        self.knob_centers = [tuple(k["center"]) for k in lay["knobs"]]
        self.knob_r = lay["knobs"][0]["r"]
        self.knob_hit_r = self.knob_r * 1.15
        self.knob_names = {i: k["name"] for i, k in enumerate(lay["knobs"])}
        self.touch_names = {i: k["touch"] for i, k in enumerate(lay["knobs"])}
        self._knob_angles = [0.0] * len(self.knob_centers)
        try:
            with open(os.path.join(DEVICES_DIR, self.model, "leds.json"), encoding="utf-8") as f:
                self.led_map = json.load(f)
        except Exception:
            self.led_map = {}
        self.pad_zone_count = 4 if self.model == "live3" else 1
        # physical input (the addin's /input): (kind, channel, number) -> profile name
        self.input_names = {}
        try:
            with open(self.profile_path, encoding="ascii") as f:
                for line in f:
                    line = line.split("#", 1)[0].strip()
                    if "=" not in line:
                        continue
                    name, rhs = (t.strip() for t in line.split("=", 1))
                    parts = rhs.split()
                    ch = int(parts[1]) if len(parts) > 1 else 1
                    if parts[0].startswith("cc"):
                        self.input_names[("cc", ch, int(parts[0][2:]))] = name
                    else:
                        self.input_names[("note", ch, int(parts[0]))] = name
        except Exception:
            pass
        self.pad_zones, self.seq_colours, self.dev_button_leds = {}, {}, {}
        self.qlink_dot_values, self.strip_light_values = [], []
        self.dial_center = tuple(lay["dial"]["center"])
        # layout r = outer ring; the renderer draws the ring at 67/49.5 of dial_r
        self.dial_r = lay["dial"]["r"] * 49.5 / 67.0
        self.dial_hit_r = lay["dial"]["r"]
        self.led_centers = [tuple(l["center"]) for l in lay.get("qlink_leds", [])]
        self.led_r = lay["qlink_leds"][0]["r"] if lay.get("qlink_leds") else 4.0
        px, py, pw, ph = lay["panel"]
        self.caption_pos = (px + pw / 2.0, py + 18.0) if self.model == "live3" else (px + pw / 2.0, py + 30.0)
        self.caption_size = 14
        self.caption_text = ""          # the real panels print the model name elsewhere; keep the top clear
        self.brand_pos = self.brand_sub_pos = None
        self.brand_size = 0
        self.bank_pos = None
        self.bank_rules = ()
        self.housing_rect = None

    DEVICE_TEXT = {"REC": (235, 64, 64), "OVERDUB": (235, 64, 64), "STOP": (244, 150, 40),
                   "PLAY": (84, 204, 96), "PLAY-START": (84, 204, 96)}

    def device_label_colour(self, name, level):
        """Colour of a cap's printed name: level None = no LED behind it, 0 unlit, 1 dim, 2 bright."""
        full = self.DEVICE_TEXT.get(name, (236, 236, 232))
        if level is None:
            return full
        k = (0.5 if name not in self.DEVICE_TEXT else 0.62, 0.78, 1.0)[max(0, min(2, level))]
        return tuple(int(c * k) for c in full)

    @staticmethod
    def device_led_level(value):
        """MPC's LED value as 0 off / 1 dim / 2 bright. Seen on the Live III: 0, 1, 2, 3, 4, 5, 7; 3, 5 and 7 show
        as bright (STOP when stopped, MAIN in Main mode, TC on) - a reading to confirm against the panel.
        The Force MIDI map documents 0 off, 1 dim, 3 full, 2/4 second colour; 2/4 are drawn as dim here
        (the second colour is not modelled)."""
        if value <= 0:
            return 0
        return 2 if value in (3, 5, 7) or value >= 8 else 1

    def _draw_device_label(self, d, R, b, ox, oy, colour):
        """The name printed on a cap, at design offset (ox, oy) and scale R; used for the panel and the lit text."""
        x, y, w, h = b["x"] - ox, b["y"] - oy, b["w"], b["h"]
        col = tuple(colour) + (255,)
        def fit(text, size, maxw):
            while size > 3.2:
                f = _panel_font(size * R, True)
                if d.textlength(text, font=f) <= maxw * R:
                    return f
                size -= 0.3
            return _panel_font(3.2 * R, True)
        label = b.get("label")
        lp = b.get("label_pos", "cap")
        if label is None:
            cl = b.get("cap_label") or ""
            if cl:
                f = fit(cl, min(12.0, h * 0.62), w - 4)
                if cl in ("+", "\u2212"):
                    d.text(((x + w / 2) * R, (y + h / 2) * R), cl, font=f, fill=col, anchor="mm")
                else:
                    d.text(((x + 3.0) * R, (y + 1.0) * R), cl, font=f, fill=col, anchor="la")
        elif lp == "center":
            d.text(((x + w / 2) * R, (y + h / 2) * R), label, font=fit(label, 7.0, w - 4), fill=col, anchor="mm")
        elif lp == "cap":
            words = label.split()
            size = min(5.6, h * 0.22)
            f = fit(label, size, w - 5)
            if len(words) > 1 and f.size < 4.0 * R and h > 18:   # too small on one line: use two lines
                half = (len(words) + 1) // 2
                l1, l2 = " ".join(words[:half]), " ".join(words[half:])
                f = fit(max(l1, l2, key=len), size, w - 5)
                d.text(((x + 2.5) * R, (y + 2.0) * R), l1, font=f, fill=col, anchor="la")
                d.text(((x + 2.5) * R, (y + 2.0) * R + f.size * 1.05), l2, font=f, fill=col, anchor="la")
            else:
                d.text(((x + 2.5) * R, (y + 2.0) * R), label, font=f, fill=col, anchor="la")

    def device_lit_label_image(self, b, level, sc):
        """The cap's name lit (dim or bright, with a soft glow when bright), cap-sized, transparent elsewhere."""
        from PIL import ImageFilter
        pad = 3
        W, H = int(b["w"] * sc) + 2 * pad, int(b["h"] * sc) + 2 * pad
        txt = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        self._draw_device_label(ImageDraw.Draw(txt), sc, b, b["x"] - pad / sc, b["y"] - pad / sc,
                                self.device_label_colour(b["name"], level))
        if level < 2:
            return txt
        glow = txt.filter(ImageFilter.GaussianBlur(max(1.0, sc * 1.2)))
        out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        out.alpha_composite(glow)
        out.alpha_composite(glow)
        out.alpha_composite(txt)
        return out

    def _draw_device_cap(self, img, d, R, rect_px, b, sk, lbl):
        """Live III / Force caps as printed on the hardware: black caps, name in white at the top left,
        Shift function in red at the bottom; step numbers above and step functions below their caps."""
        x, y, w, h = b["x"], b["y"], b["w"], b["h"]
        radius = min(4.0, h * 0.18) * R
        if b["style"] == "dark" and b.get("cap_label") == "":
            top, bot = (30, 30, 32), (12, 12, 14)          # Force track-assign bars
        else:
            top, bot = (58, 58, 60), (26, 26, 28)
        _draw_round_gradient(img, rect_px(x, y, w, h), radius, top, bot, (6, 6, 6), 1.2 * R,
                             shadow=tuple(int(c * 0.55) for c in sk["bottom"]))
        white = (236, 236, 232, 255)
        red = (226, 58, 52, 255)
        def fit(text, size, maxw):
            while size > 3.2:
                f = _panel_font(size * R, True)
                if d.textlength(text, font=f) <= maxw * R:
                    return f
                size -= 0.3
            return _panel_font(3.2 * R, True)
        label, sub = b.get("label"), b.get("sub")
        lp, sp = b.get("label_pos", "cap"), b.get("sub_pos", "cap")
        if b.get("led") == "bar":                          # step buttons: unlit LED window in the cap
            d.rounded_rectangle(rect_px(x + w * 0.2, y + h * 0.3, w * 0.6, h * 0.3), radius=1.2 * R,
                                fill=(16, 16, 16, 255))
        if lp == "above":
            d.text(((x + w / 2) * R, (y - 4.0) * R), label, font=fit(label, 5.4, w), fill=lbl + (255,), anchor="mm")
        else:
            lit_able = b["name"] in getattr(self, "led_map", {}).get("cc", {})
            self._draw_device_label(d, R, b, 0.0, 0.0, self.device_label_colour(b["name"], 0 if lit_able else None))
        if sub:
            if sp == "below":
                d.text(((x + w / 2) * R, (y + h + 4.2) * R), sub, font=fit(sub, 4.6, w + 14),
                       fill=sk.get("sub", lbl) + (255,), anchor="mm")
            elif sp == "right":
                d.text(((x + w - 2.5) * R, (y + h - 2.0) * R), sub, font=fit(sub, 5.0, w - 5), fill=red, anchor="rd")
            else:
                d.text(((x + 2.5) * R, (y + h - 2.0) * R), sub, font=fit(sub, min(5.0, h * 0.2), w - 5), fill=red,
                       anchor="ld")

    def _render_device_extras(self, img, d, R, rect_px, sk, lbl):
        """Non-interactive parts of the Live III / Force panels: volume knob, OLED strip, touch strip,
        crossfader, speaker grille."""
        lay = getattr(self, "device_layout", None)
        if not lay:
            return
        if lay.get("grille"):
            gt, gb, go = sk.get("grille", ((30, 30, 32), (18, 18, 20), (60, 60, 62)))
            _draw_round_gradient(img, rect_px(*lay["grille"]), 10 * R, gt, gb, go, 1.5 * R, shadow=False)
        if lay.get("oled_strip"):
            _draw_round_gradient(img, rect_px(*lay["oled_strip"]), 6 * R, (24, 24, 24), (12, 12, 12),
                                 (60, 60, 60), 1.5 * R, shadow=False)
        for o in lay.get("oleds", []):
            d.rectangle(rect_px(*o["rect"]), fill=(0, 0, 0, 255), outline=(70, 70, 70, 255), width=R)
        for key in ("touch_strip", "rate_lights"):
            if lay.get(key):
                _draw_round_gradient(img, rect_px(*lay[key]["rect"]), 5 * R, (36, 36, 38), (20, 20, 22),
                                     (70, 70, 72), 1.5 * R, shadow=False)
        if lay.get("rate_lights") and getattr(self, "led_map", {}).get("strip_lights"):
            x, y, w, h = lay["rate_lights"]["rect"]       # the strip's 25 light sockets, light 1 at the bottom
            n = len(self.led_map["strip_lights"])
            r = min(w * 0.11, h / n * 0.3)
            for i in range(n):
                cy = y + h - (i + 0.5) * h / n
                _ellipse(d, (x + w * 0.22) * R, cy * R, r * R, fill=(58, 20, 18, 255))
        if lay.get("crossfader"):
            cf = lay["crossfader"]
            d.rounded_rectangle(rect_px(*cf["rect"]), radius=3 * R, fill=(10, 10, 10, 255))
            d.text((rect_px(*cf["rect"])[0] - 8 * R, rect_px(*cf["rect"])[1] + 2 * R), "A",
                   font=_panel_font(7 * R, True), fill=lbl + (255,), anchor="rm")
            d.text((rect_px(*cf["rect"])[2] + 8 * R, rect_px(*cf["rect"])[1] + 2 * R), "B",
                   font=_panel_font(7 * R, True), fill=lbl + (255,), anchor="lm")   # the cap is drawn live
        if lay.get("volume"):
            (cx, cy), r = lay["volume"]["center"], lay["volume"]["r"]
            _ellipse(d, cx * R, cy * R, r * R, fill=(25, 25, 25, 255), outline=(108, 108, 108, 255), width=2 * R)
            _ellipse(d, cx * R, cy * R, r * 0.7 * R, fill=(50, 50, 50, 255))
            d.text((cx * R, (cy + r + 7) * R), "VOLUME", font=_panel_font(7 * R, True), fill=lbl + (255,),
                   anchor="mm")

    def _build_model_wide(self, add_btn):
        """Widescreen ("expander") layout: 2000 x 900 design px; big screen centred, controls at the sides."""
        self.design_w, self.design_h = 2000, 840
        # centred vertically with the side control columns (FULL LEVEL top .. STEP SEQ bottom)
        self.screen_rect = (488.0, 112.0, 1024.0, 640.0)
        self.bezel = (466.0, 90.0, 1068.0, 688.0)
        self.caption_pos = (1000.0, 28.0)
        self.caption_size = 20
        self.caption_text = "MPC CONTROLLER"
        self.brand_pos = (1895.0, 52.0)
        self.brand_sub_pos = (1895.0, 71.0)
        self.brand_size = 20
        self.bank_pos = (1766.0, 300.0)
        self.bank_rules = ((1694.0, 1742.0), (1790.0, 1838.0))
        self.housing_rect = (54.0, 556.0, 402.0, 96.0)

        # left column buttons to the left of the pads (nudged right so the long labels fit)
        left_y = (120.0, 206.0, 292.0, 372.0, 472.0)
        for i, (name, label, sub) in enumerate((
                ("FULL-LEVEL", "FULL LEVEL", "HALF LEVEL"),
                ("SIXTEEN-LEVELS", "16 LEVELS", "NOTES"),
                ("COPY", "COPY", "DELETE"),
                ("ERASE", "ERASE", None),
                ("NOTE-REPEAT", "NOTE REPEAT", "LATCH"))):
            add_btn(name, label, 26.0, left_y[i], 42.0, 26.0, sub=sub)

        # pads 4 x 4 at the left of the screen (nudged right to leave room for the labels)
        pad_x = (88.0, 184.0, 280.0, 376.0)
        pad_y = (120.0, 218.0, 316.0, 414.0)
        pad_w, pad_h = 84.0, 84.0
        self.pads = []
        for row, pads in enumerate(((13, 14, 15, 16), (9, 10, 11, 12), (5, 6, 7, 8), (1, 2, 3, 4))):
            for col, num in enumerate(pads):
                name = "PAD-%d" % num
                rect = (pad_x[col], pad_y[row], pad_w, pad_h)
                self.pads.append({"name": name, "num": num, "colour": "#000000",
                                  "rgb": (0, 0, 0), "rect": rect})
                self.button_rects[name] = rect

        # transport row inside the dark housing under the pads
        tcols = (105.0, 183.0, 261.0, 339.0, 417.0)
        for cx, (name, label, style) in zip(tcols, (
                ("RECORD", "REC", "red"), ("OVERDUB", "OVER DUB", "red"), ("STOP", "STOP", "dark"),
                ("PLAY", "PLAY", "dark"), ("PLAY-START", "PLAY START", "dark"))):
            add_btn(name, label, cx - 24.0, 592.0, 48.0, 34.0, style=style)

        # step / mode row under the housing
        for cx, (name, label, sub) in zip(tcols, (
                ("STEP-SEQ", "STEP\nSEQ", "AUTOMATION"), ("TIMING-CORRECT", "TC", "ON/OFF"),
                ("SAMPLER", "SAMPLER", "LOOPER"), ("SAMPLE-EDIT", "SAMPLE EDIT", "Q-LINK EDIT"),
                ("PROGRAM-EDIT", "PROGRAM\nEDIT", "MIDI CTRL"))):
            add_btn(name, label, cx - 24.5, 700.0, 49.0, 40.0, sub=sub)

        # right zone: Q-Link knobs in a row at the top, then the Q-LINK button + LEDs centred,
        # then the pad-bank A/B/C/D centred below them; the remaining buttons go around the dial.
        rcols = (1602.0, 1684.0, 1766.0, 1848.0, 1930.0)

        self.knob_centers = [(1634.0 + i * 88.0, 150.0) for i in range(4)]
        self.knob_r = 30.0
        self.knob_hit_r = 37.0

        self.led_centers = [(1766.0 + (i - 1.5) * 22.0, 215.0) for i in range(4)]
        self.led_r = 4.6
        add_btn("QLINK-BANK", "Q-LINK", 1740.0, 240.0, 52.0, 26.0, style="dark")
        add_btn("PAD-BANK-A", "A", 1694.3, 320.0, 51.4, 26.7, sub="E")
        add_btn("PAD-BANK-B", "B", 1786.3, 320.0, 51.4, 26.7, sub="F")
        add_btn("PAD-BANK-C", "C", 1694.3, 386.0, 51.4, 26.7, sub="G")
        add_btn("PAD-BANK-D", "D", 1786.3, 386.0, 51.4, 26.7, sub="H")

        # mode row across the 5 columns
        for cx, (name, label, sub) in zip(rcols, (
                ("MAIN", "MAIN", "GRID"), ("BROWSE", "BROWSE", "SAVE"),
                ("CHANNEL-MIXER", "TRACK\nMIX", "PAD MIX"), ("TRACK-MUTE", "TRACK\nMUTE", "PAD MUTE"),
                ("NEXT-SEQ", "NEXT\nSEQ", "XYFX"))):
            add_btn(name, label, cx - 24.8, 470.0, 49.5, 24.0, sub=sub)

        # MENU/SHIFT left of the dial, TAP TEMPO/UNDO right of it
        add_btn("MENU", "MENU", rcols[0] - 19.35, 575.0, 38.7, 26.7, sub="PREFS")
        add_btn("SHIFT", "SHIFT", rcols[0] - 19.35, 648.0, 38.7, 26.7, latch_default=True)
        add_btn("TAP-TEMPO", "TAP\nTEMPO", rcols[4] - 24.75, 575.0, 49.5, 24.0, sub="GLOBAL")
        add_btn("UNDO", "UNDO", rcols[4] - 24.75, 648.0, 49.5, 24.0, sub="REDO")

        # data dial + +/- centred in the right zone
        self.dial_center = (1766.0, 615.0)
        self.dial_r = 48.0
        self.dial_hit_r = 64.0
        add_btn("DATA-MINUS", None, 1696.0, 730.0, 34.0, 24.0, style="dark", cap_label="\u2212")
        add_btn("DATA-PLUS", None, 1802.0, 730.0, 34.0, 24.0, style="dark", cap_label="+")

    # ------------------------------------------------------------- UI
    def _build_toolbar(self):
        self.toolbar = tk.Frame(self.root, bg=TOOLBAR_BG)
        self.toolbar.pack(fill=tk.X, side=tk.TOP)
        self.tb_main = tk.Frame(self.toolbar, bg=TOOLBAR_BG)
        self.tb_buttons = tk.Frame(self.toolbar, bg=TOOLBAR_BG)
        self.tb_title = tk.Label(self.tb_main, text="%s  v%s" % (APP_NAME.upper(), APP_VERSION),
                                 bg=TOOLBAR_BG, fg=ACCENT, font=("Segoe UI", 11, "bold"))
        self.tb_title.pack(side=tk.LEFT, padx=10, pady=4)
        # In-app window controls (the native title bar is disabled: overrideredirect window).
        self._win_close_btn = TitleBarButton(self.tb_main, "close", self.on_close)
        self._win_max_btn = TitleBarButton(self.tb_main, "maximize", self.toggle_maximize)
        self._win_min_btn = TitleBarButton(self.tb_main, "minimize", self.minimize_window)
        self._win_close_btn.pack(side=tk.RIGHT, padx=(0, 3), pady=3)
        self._win_max_btn.pack(side=tk.RIGHT, padx=1, pady=3)
        self._win_min_btn.pack(side=tk.RIGHT, padx=1, pady=3)
        self.link_label = tk.Label(self.tb_main, text="\u25cf", bg=TOOLBAR_BG, fg=GREEN, font=("Segoe UI", 12))
        self.link_label.pack(side=tk.RIGHT, padx=(8, 10))
        self.tb_hint = tk.Label(self.tb_main, text="right-click holds \u00b7 F11 fullscreen",
                                bg=TOOLBAR_BG, fg=DIM, font=("Segoe UI", 8))
        self.tb_hint.pack(side=tk.RIGHT, padx=10)
        for _wdg in (self.toolbar, self.tb_main, self.tb_title, self.tb_hint):
            try:
                _wdg.bind("<ButtonPress-1>", self._window_drag_start, add="+")
                _wdg.bind("<B1-Motion>", self._window_drag_move, add="+")
                _wdg.bind("<ButtonRelease-1>", self._window_drag_end, add="+")
                _wdg.bind("<Double-Button-1>", self._title_double_click, add="+")
            except Exception:
                pass
        self.expander_btn = None
        self.big_screen_btn = None
        self._fullscreen_btn = None
        for text, cmd in (("OBS", self.open_obs),
                          ("Full screen", self.toggle_fullscreen),
                          ("Expand: Off", self.toggle_expander),
                          ("Big screen", self.open_big_screen),
                          ("All buttons", self.open_all_buttons),
                          ("Macros", self.open_macros),
                          ("Favorites", self.open_favorites),
                          ("Mixer", self.open_mixer),
                          ("Q-Link modes", self.open_qlink_modes),
                          ("Settings", self.open_settings),
                          ("Diagnostics", self.open_diagnostics)):
            if text == "Expand: Off":
                self.expander_btn = ToolbarButton(self.tb_buttons, text, cmd, width=96)
                self.expander_btn.pack(side=tk.LEFT, padx=2, pady=4)
            else:
                btn = ToolbarButton(self.tb_buttons, text, cmd, accent=(text == "OBS"))
                btn.pack(side=tk.LEFT, padx=2, pady=4)
                if text == "Full screen":
                    self._fullscreen_btn = btn
                elif text == "Big screen":
                    self.big_screen_btn = btn
        self.record_btn = None
        if recorder is not None:
            self.record_btn = ToolbarButton(self.tb_buttons, "Record", self.open_record_panel)
            self.record_btn.pack(side=tk.LEFT, padx=2, pady=4)
        self._sync_expander_button()
        self._sync_expander_label()
        self._sync_big_screen_button()
        self._toolbar_compact = None
        self.root.bind("<Configure>", self._toolbar_configure, add="+")
        initial_compact = getattr(self, "layout_mode", "square") != "wide"
        self._apply_toolbar_layout(initial_compact)
        self._toolbar_compact = initial_compact
        self.root.after(50, self._toolbar_check_compact)

    def _sync_expander_button(self):
        btn = getattr(self, "expander_btn", None)
        if btn is None:
            return
        want = getattr(self, "model", "one") == "one"
        try:
            managed = bool(btn.winfo_manager())
            if want and not managed:
                anchor = getattr(self, "_fullscreen_btn", None)
                if anchor is not None:
                    btn.pack(side=tk.LEFT, padx=2, pady=4, after=anchor)
                else:
                    btn.pack(side=tk.LEFT, padx=2, pady=4)
            elif not want and managed:
                btn.pack_forget()
        except Exception:
            pass

    def _sync_expander_label(self):
        try:
            if self.expander_btn is not None:
                on = self.layout_mode == "wide"
                self.expander_btn.set_text("Expand: On" if on else "Expand: Off")
                self.expander_btn.set_latched(on)
        except Exception:
            pass

    def _sync_big_screen_button(self):
        """Big screen offers no extra detail over Fast screen, so hide it while that is on."""
        btn = getattr(self, "big_screen_btn", None)
        if btn is None:
            return
        # Remote Screen (rs) always delivers full frames, so Fast screen does not hide Big screen there.
        want = getattr(self, "rs", None) is not None or not bool(getattr(self, "screen_fast", False))
        try:
            managed = bool(btn.winfo_manager())
            if want and not managed:
                # Expand/Contract is MPC One only; Live III/Force have one panel size.
                anchor = None
                if getattr(self, "model", "one") == "one":
                    exp = getattr(self, "expander_btn", None)
                    if exp is not None:
                        try:
                            shown = bool(exp.winfo_manager())
                        except Exception:
                            shown = True        # dummy widget in tests
                        if shown:
                            anchor = exp
                if anchor is None:
                    anchor = getattr(self, "_fullscreen_btn", None)
                if anchor is not None:
                    btn.pack(side=tk.LEFT, padx=2, pady=4, after=anchor)
                else:
                    btn.pack(side=tk.LEFT, padx=2, pady=4)
            elif not want and managed:
                btn.pack_forget()
        except Exception:
            pass

    def _toolbar_configure(self, event):
        if event.widget is not self.root:
            return
        compact = event.width < 1240
        if compact != self._toolbar_compact:
            self._toolbar_compact = compact
            self._apply_toolbar_layout(compact)

    def _toolbar_check_compact(self):
        try:
            compact = self.root.winfo_width() < 1240
        except Exception:
            return
        if compact != self._toolbar_compact:
            self._toolbar_compact = compact
            self._apply_toolbar_layout(compact)

    def _apply_toolbar_layout(self, compact):
        # The top row is the in-app title bar (app name, hint, link dot, window buttons); keep it
        # full width at every window size so the window buttons stay at the top-right corner.
        try:
            self.tb_main.pack_forget()
            self.tb_buttons.pack_forget()
        except Exception:
            pass
        self.tb_main.pack(side=tk.TOP, fill=tk.X)
        self.tb_buttons.pack(side=tk.TOP, fill=tk.X)

    def _build_canvas(self):
        self.content_host = tk.Frame(self.root, bg=BG)
        self.content_host.pack(fill=tk.BOTH, expand=True)
        self.canvas = tk.Canvas(self.content_host, bg=BG, highlightthickness=0, bd=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.panel_host = tk.Frame(self.content_host, bg=BG)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<ButtonPress-1>", self._canvas_press)
        self.canvas.bind("<B1-Motion>", self._canvas_drag)
        self.canvas.bind("<ButtonRelease-1>", self._canvas_release)
        self.canvas.bind("<Button-3>", self._canvas_right)
        self.canvas.bind("<Motion>", self._canvas_hover)

    def _build_statusbar(self):
        bar = tk.Frame(self.root, bg="#0a0a0c")
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        tk.Frame(bar, bg=CARD_EDGE, height=1).pack(fill=tk.X, side=tk.TOP)
        self.status_var = tk.StringVar(value="Connected to %s · addin %s" % (self.conn.host, self.info.get("version", "?")))
        self.status_label = tk.Label(bar, textvariable=self.status_var, bg="#0a0a0c", fg="#a9b0ba",
                                     font=("Segoe UI", 8), anchor="w", padx=10, pady=3)
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.audio_status_var = tk.StringVar(value="audio: starting")
        self.audio_status_label = tk.Label(bar, textvariable=self.audio_status_var, bg="#0a0a0c",
                                           fg=MUTED, font=("Segoe UI", 8), anchor="e",
                                           padx=10, pady=3)
        self.audio_status_label.pack(side=tk.RIGHT)
        self.info_status_var = tk.StringVar(value="")
        self.info_status_label = tk.Label(bar, textvariable=self.info_status_var, bg="#0a0a0c",
                                          fg=MUTED, font=("Segoe UI", 8), anchor="e",
                                          padx=10, pady=3)
        self.info_status_label.pack(side=tk.RIGHT)

    # ------------------------------------------------------- panel renderer
    def _render_panel_base(self):
        R = 3
        W, H = self.design_w * R, self.design_h * R
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        def F(size, bold=True):
            return _panel_font(size * R, bold)

        def rect_px(x, y, w, h):
            return (x * R, y * R, (x + w) * R, (y + h) * R)

        LABEL_SIZE = 9.6       # primary labels and Shift pills (same size)
        LINE_H = 10.2

        # MPC faceplate (skin-dependent): near-rectangular plate ending below the transport row
        sk = self.skin
        lbl = sk.get("label", (255, 243, 233))
        outer = (3 * R, 3 * R, W - 3 * R, H - 3 * R)
        _draw_round_gradient(img, outer, 7 * R, sk["top"], sk["bottom"], sk["outline"], 3 * R, shadow=True)
        d.rounded_rectangle((9 * R, 9 * R, W - 9 * R, H - 9 * R), radius=5 * R,
                            outline=sk["inner"] + (255,), width=max(1, R // 2))

        # screen bezel + inner display area (the live screen image is drawn dynamically)
        bx, by, bw, bh = self.bezel
        if getattr(self, "device_layout", None):   # Live III / Force: a thin square frame around the picture
            sx0, sy0, sw0, sh0 = self.screen_rect
            bx, by, bw, bh = sx0 - 3.0, sy0 - 3.0, sw0 + 6.0, sh0 + 6.0
            _draw_round_gradient(img, rect_px(bx, by, bw, bh), 1.5 * R, (26, 26, 26), (12, 12, 12),
                                 (65, 65, 65), 1.2 * R, shadow=False)
        else:
            _draw_round_gradient(img, rect_px(bx, by, bw, bh), 12 * R, (26, 26, 26), (12, 12, 12),
                                 (65, 65, 65), 2 * R, shadow=False)
        sx, sy, sw_, sh_ = self.screen_rect
        d.rectangle(rect_px(sx, sy, sw_, sh_), fill=(0, 0, 0, 255))

        # panel caption (no third-party brand wordmark)
        d.text((self.caption_pos[0] * R, self.caption_pos[1] * R), self.caption_text,
               font=F(self.caption_size), fill=lbl + (255,), anchor="mm")

        # Q-Link knobs (the hardware mounts them directly on the panel, no backing plate)
        kk = self.knob_r / 36.2
        for i, (cx, cy) in enumerate(self.knob_centers):
            CX, CY = cx * R, cy * R
            r = self.knob_r * R
            _ellipse(d, CX + 2 * R, CY + 3 * R, r + 4 * kk * R, fill=sk["shadow"] + (255,))
            _ellipse(d, CX, CY, r, fill=(25, 25, 25, 255), outline=(108, 108, 108, 255), width=2 * R)
            _ellipse(d, CX, CY, r - 4 * kk * R, fill=(37, 37, 37, 255), outline=(10, 10, 10, 255), width=2 * R)
            _ellipse(d, CX, CY, r - 8 * kk * R, fill=(57, 57, 57, 255), outline=(14, 14, 14, 255), width=1.5 * R)
            _ellipse(d, CX - 2 * R, CY - 3 * R, r - 13 * kk * R, fill=(86, 86, 86, 255))
            _ellipse(d, CX + 1 * R, CY + 2 * R, r - 16 * kk * R, fill=(57, 57, 57, 255))
            _ellipse(d, CX + 2 * R, CY + 3 * R, r - 21 * kk * R, fill=(43, 43, 43, 255))
            _ellipse(d, CX, CY, 4.5 * kk * R, fill=(128, 128, 128, 255), outline=(42, 42, 42, 255), width=R)

        # Q-Link bank LEDs (sockets; highlighted dynamically) and the BANK caption
        for lx, ly in self.led_centers:
            _ellipse(d, lx * R, ly * R, (self.led_r + 1.1) * R,
                     fill=tuple(int(c * 0.8) for c in sk["outline"]) + (255,),
                     outline=tuple(int(c * 0.75) for c in sk["top"]) + (255,), width=1.5 * R)
        if self.bank_pos:
            bpx, bpy = self.bank_pos
            d.text((bpx * R, bpy * R), "BANK", font=F(9.0), fill=lbl + (255,), anchor="mm")
            for xa, xb in self.bank_rules:
                d.line((xa * R, bpy * R, xb * R, bpy * R), fill=lbl + (255,), width=max(1, int(1.4 * R)))
        self._render_device_extras(img, d, R, rect_px, sk, lbl)

        # housing behind the transport row (optional per layout)
        _ht, _hb, _ho = sk.get("housing", ((20, 20, 20), (8, 8, 8), (52, 52, 52)))
        if self.housing_rect is not None:
            hx, hy, hw, hh = self.housing_rect
            _draw_round_gradient(img, rect_px(hx, hy, hw, hh), 9 * R, _ht, _hb,
                                 _ho, 1.5 * R, shadow=False)

        # buttons: the cap sits at its measured rect; the primary label is above the cap and the
        # Shift function (black pill with red text, same font size) below it
        cap_styles = {
            "light": ((244, 239, 233), (198, 191, 184), (112, 107, 101)),
            "dark": ((86, 86, 86), (40, 40, 40), (12, 12, 12)),
            "red": ((132, 42, 42), (78, 24, 24), (26, 8, 8)),
        }
        cap_text = {"light": (23, 23, 23, 255), "dark": (240, 240, 240, 255), "red": (255, 217, 217, 255)}
        lfont = F(LABEL_SIZE)
        for b in self.button_defs:
            x, y, w, h = b["x"], b["y"], b["w"], b["h"]
            style = b["style"]
            top, bot, outl = cap_styles[style]
            radius = min(7.0, h * 0.28) * R
            if getattr(self, "model", "one") == "one":
                _draw_round_gradient(img, rect_px(x, y, w, h), radius, top, bot, outl, 1.5 * R, shadow=True)
            if getattr(self, "model", "one") != "one":
                self._draw_device_cap(img, d, R, rect_px, b, sk, lbl)
                continue
            if b["label"] is not None:
                lines = b["label"].split("\n")
                for k, line in enumerate(lines):
                    ly = y - 8.6 - (len(lines) - 1 - k) * LINE_H
                    _lc = (255, 243, 233) if b["name"] in (
                        "RECORD", "OVERDUB", "STOP", "PLAY", "PLAY-START") else lbl
                    d.text(((x + w / 2) * R, ly * R), line, font=lfont,
                           fill=_lc + (255,), anchor="mm")
                sub = b.get("sub")
                if sub and not getattr(self, "shift_buttons", False):
                    cx = (x + w / 2) * R
                    cy = (y + h + 9.6) * R
                    bbox = d.textbbox((0, 0), sub, font=lfont, anchor="mm")
                    tw = bbox[2] - bbox[0]
                    pill_w = min(80.0 * R, max(24.0 * R, tw + 9.0 * R))
                    pill_h = 13.2 * R
                    d.rounded_rectangle((cx - pill_w / 2, cy - pill_h / 2,
                                         cx + pill_w / 2, cy + pill_h / 2),
                                        radius=3.4 * R, fill=(8, 8, 8, 255))
                    d.text((cx, cy - 0.4 * R), sub, font=lfont, fill=(255, 68, 68, 255), anchor="mm")
            else:
                d.text(((x + w / 2) * R, (y + h / 2) * R), b["cap_label"] or "", font=F(11.5),
                       fill=cap_text[style], anchor="mm")

        # pads: the coloured LED tiles are dynamic canvas images; the static base carries the labels
        pfont = F(8.4)
        for p in (self.pads if getattr(self, "model", "one") == "one" else ()):
            x, y, w, h = p["rect"]
            d.text(((x + w / 2) * R, (y + h + 8.0) * R), "PAD %d" % p["num"], font=pfont,
                   fill=lbl + (255,), anchor="mm")

        # data dial (infinite encoder, no pointer)
        dcx, dcy = self.dial_center[0] * R, self.dial_center[1] * R
        dk = self.dial_r / 49.5
        _ellipse(d, dcx + 2 * R, dcy + 4 * R, 69 * dk * R, fill=sk["shadow"] + (255,))
        _ellipse(d, dcx, dcy, 67 * dk * R, fill=sk["ring"] + (255,), outline=sk["ring_outline"] + (255,),
                 width=2.5 * R)
        _ellipse(d, dcx, dcy, 60 * dk * R, fill=(44, 44, 44, 255), outline=(112, 112, 112, 255), width=2 * R)
        _ellipse(d, dcx, dcy, 52 * dk * R, fill=(27, 27, 27, 255), outline=(9, 9, 9, 255), width=3 * R)
        _ellipse(d, dcx - 3 * R, dcy - 4 * R, 43 * dk * R, fill=(58, 58, 58, 255))
        _ellipse(d, dcx + 2 * R, dcy + 3 * R, 39 * dk * R, fill=(38, 38, 38, 255))
        _ellipse(d, dcx + 3 * R, dcy + 4 * R, 31 * dk * R, fill=(32, 32, 32, 255))
        _ellipse(d, dcx, dcy, 5.5 * dk * R, fill=(120, 120, 120, 255), outline=(35, 35, 35, 255),
                 width=1.2 * R)
        for i in range(16):
            a = math.radians(i * 22.5)
            d.line((dcx + 52 * dk * R * math.sin(a), dcy - 52 * dk * R * math.cos(a),
                    dcx + 59 * dk * R * math.sin(a), dcy - 59 * dk * R * math.cos(a)),
                   fill=(72, 72, 72, 255), width=max(1, int(1.4 * R)))
        return img

    # ------------------------------------------------------- canvas resize/layout
    def _on_canvas_configure(self, event):
        self._pending_canvas_size = (event.width, event.height)
        if self._resize_job is None:
            self._resize_job = self.root.after(40, self._do_resize)

    def _do_resize(self):
        self._resize_job = None
        if not self._pending_canvas_size:
            return
        w, h = self._pending_canvas_size
        if w < 20 or h < 20:
            return
        qmode = getattr(self, "qlink_panel", "off")
        xf = bool(getattr(self, "xfader_panel", False))
        fav = self._favorites_visible()
        side_w = 0
        if qmode in ("bank", "all") or xf or fav:
            # Reserve a column on the black side background for Favorites, the Q-Link panel and/or A/B card.
            if qmode == "all":
                frac = 0.31
            elif qmode in ("bank", "all") or fav:
                frac = 0.23
            else:
                frac = 0.21
            side_w = int(round(min(370.0, max(220.0, w * frac))))
        avail_w = max(80, w - side_w - 12)
        scale = min(avail_w / self.design_w, (h - 8) / self.design_h)
        if scale <= 0:
            return
        pw = max(1, int(round(self.design_w * scale)))
        ph = max(1, int(round(self.design_h * scale)))
        self._scale = scale
        self._ox = max(4, (avail_w - pw) // 2 + 4)
        self._oy = (h - ph) // 2
        if side_w:
            side_x = max(self._ox + pw + 4, w - side_w - 4)
            self._qlink_side_rect = (float(side_x), float(self._oy),
                                     float(max(40, w - side_x - 4)), float(ph))
        else:
            self._qlink_side_rect = None
        if self._panel_base_img is not None and HAVE_PIL:
            resized = self._panel_base_img.resize((pw, ph), _LANCZOS)
            self._panel_photo = ImageTk.PhotoImage(resized)
            if self._bg_item is None:
                self._bg_item = self.canvas.create_image(self._ox, self._oy, anchor="nw",
                                                         image=self._panel_photo, tags=("bg",))
            else:
                self.canvas.itemconfigure(self._bg_item, image=self._panel_photo)
                self.canvas.coords(self._bg_item, self._ox, self._oy)
        self._layout_pads()
        self._layout_button_leds()
        self._layout_dynamic()
        self._draw_shift_buttons()
        if getattr(self, "device_layout", None):
            self._layout_oleds()
            self._draw_fader()
        self._update_screen_photo()
        self._draw_qlink_panel()
        self._draw_screen_notice()

    def _px(self, x, y):
        return (self._ox + x * self._scale, self._oy + y * self._scale)

    def _load_pad_colors(self):
        pad_reset_peak()
        try:
            with open(PAD_STATE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            for k, v in data.items():
                pid = int(k)
                if 1 <= pid <= 64 and isinstance(v, list) and len(v) == 3:
                    rgb = tuple(max(0, min(255, int(c))) for c in v)
                    self.pad_colors[pid] = rgb
                    pad_note_peak(rgb)
        except Exception:
            pass

    def _load_button_leds(self):
        try:
            with open(LED_STATE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            for k, v in data.items():
                if k in self.button_rects:
                    self.button_leds[k] = int(v)
        except Exception:
            pass

    def _save_button_leds(self):
        try:
            with open(LED_STATE_PATH, "w", encoding="utf-8") as f:
                json.dump(dict(self.button_leds), f, indent=1)
        except Exception:
            pass

    def _save_pad_colors(self):
        try:
            with open(PAD_STATE_PATH, "w", encoding="utf-8") as f:
                json.dump({str(k): list(v) for k, v in self.pad_colors.items()}, f, indent=1)
        except Exception:
            pass

    def _layout_pads(self):
        if not HAVE_PIL or not self._scale:
            return
        self.canvas.delete("pads")
        self._pad_items = {}
        self._pad_photos = {}
        sc = self._scale
        for p in self.pads:
            x, y, w, h = p["rect"]
            w_px = max(8, int(round(w * sc)))
            h_px = max(8, int(round(h * sc)))
            if getattr(self, "device_layout", None):
                zones = self.pad_zones.get(p["name"]) or [None] * self.pad_zone_count
                photo = ImageTk.PhotoImage(pad_zone_image(zones, p["num"] if len(self.pads) <= 16 else None,
                                                          w_px, h_px))
            else:
                rgb = self.pad_colors.get(p["num"], (0, 0, 0))
                photo = pad_tile_photo(rgb, w_px, h_px)
            if photo is None:
                continue
            cx, cy = self._px(x, y)
            item = self.canvas.create_image(cx, cy, anchor="nw", image=photo, tags=("pads",))
            self._pad_items[p["num"]] = item
            self._pad_photos[p["num"]] = photo
        try:
            self.canvas.tag_raise("screen")
            self.canvas.tag_raise("latched")
            self.canvas.tag_raise("press")
            self.canvas.tag_raise("trail")
            self.canvas.tag_raise("qlink_panel")
            self.canvas.tag_raise("screen_notice")
        except Exception:
            pass

    def _update_pads(self, changed=None):
        """Update only the changed pad tiles instead of rebuilding all 16 images."""
        if not HAVE_PIL or not self._scale:
            return
        items = getattr(self, "_pad_items", None)
        if not isinstance(items, dict) or len(items) != len(self.pads):
            self._layout_pads()
            return
        sc = self._scale
        changed = set(changed) if changed is not None else None
        for p in self.pads:
            pid = p["num"]
            if changed is not None and pid not in changed:
                continue
            item = items.get(pid)
            if item is None:
                continue
            x, y, w, h = p["rect"]
            w_px = max(8, int(round(w * sc)))
            h_px = max(8, int(round(h * sc)))
            rgb = self.pad_colors.get(pid, (0, 0, 0))
            photo = pad_tile_photo(rgb, w_px, h_px)
            if photo is None:
                continue
            try:
                self.canvas.itemconfigure(item, image=photo)
                self._pad_photos[pid] = photo
            except Exception:
                pass

    def _schedule_save_pad_colors(self):
        if getattr(self, "_pad_save_job", None) is not None:
            return
        try:
            self._pad_save_job = self.root.after(200, self._flush_save_pad_colors)
        except Exception:
            pass

    def _flush_save_pad_colors(self):
        self._pad_save_job = None
        self._save_pad_colors()

    PAD_MIN_SHOW = 0.045

    def _queue_pad_color(self, pid, rgb):
        """Queue a pad colour, keeping each transient flash visible for >=45 ms."""
        _pad_trace("QUEUE pad=%d rgb=%s" % (pid, rgb))
        q = self._pad_pending.get(pid)
        last_target = q[-1] if q else self.pad_colors.get(pid, (0, 0, 0))
        if rgb == last_target:
            return
        if q is None:
            q = collections.deque()
            self._pad_pending[pid] = q
        q.append(rgb)
        if len(q) > 24:
            # Pathological burst: keep the first pending flash and the latest state.
            # (collections.deque has no slice indexing/deletion, so rebuild it.)
            first = q[0]
            q.clear()
            q.append(first)
            q.append(rgb)
        self._pump_pad(pid)

    def _pump_pad(self, pid):
        q = self._pad_pending.get(pid)
        if not q:
            self._pad_pending.pop(pid, None)
            return
        now = time.monotonic()
        last = self._pad_drawn_at.get(pid)
        if last is None or now - last >= self.PAD_MIN_SHOW:
            color = q.popleft()
            self.pad_colors[pid] = color
            self._pad_drawn_at[pid] = now
            self._update_pads({pid})
            _pad_trace("DRAW pad=%d rgb=%s" % (pid, color))
            self._schedule_save_pad_colors()
        if q:
            last = self._pad_drawn_at.get(pid, now)
            wait = max(0.001, self.PAD_MIN_SHOW - (time.monotonic() - last))
            if pid not in self._pad_pump_jobs:
                try:
                    self._pad_pump_jobs[pid] = self.root.after(
                        max(1, int(wait * 1000)), lambda p=pid: self._pump_pad_job(p))
                except Exception:
                    pass
        else:
            self._pad_pending.pop(pid, None)

    def _pump_pad_job(self, pid):
        self._pad_pump_jobs.pop(pid, None)
        self._pump_pad(pid)

    def _layout_button_leds(self):
        """Draw the lit overlays for buttons whose MPC LED CC state is active (2..7)."""
        if not HAVE_PIL or not self._scale:
            return
        self.canvas.delete("btleds")
        self._btn_led_photos = []
        sc = self._scale
        if getattr(self, "device_layout", None):
            self._layout_device_leds(sc)
            return
        # Transport LEDs sit above the REC / OVER DUB / PLAY buttons (red, red, green); they
        # use CC values 73/80/82 directly, so skip the generic cap overlay for those buttons.
        transport_names = {"RECORD", "OVERDUB", "PLAY"}
        for name, val in self.button_leds.items():
            if name in transport_names:
                continue
            rgb = led_colour(val, name)
            rect = self.button_rects.get(name)
            if rgb is None or not rect:
                continue
            x, y, w, h = rect
            w_px = max(8, int(round(w * sc)))
            h_px = max(8, int(round(h * sc)))
            radius_px = min(7.0, h * 0.28) * sc
            photo = button_led_photo(rgb, w_px, h_px, radius_px)
            if photo is None:
                continue
            self._btn_led_photos.append(photo)
            cx, cy = self._px(x + w / 2.0, y + h / 2.0)
            try:
                self.canvas.create_image(cx, cy, anchor="center", image=photo, tags=("btleds",))
            except Exception:
                return
        self._draw_transport_leds(sc)
        try:
            self.canvas.tag_raise("screen")
            self.canvas.tag_raise("latched")
            self.canvas.tag_raise("press")
            self.canvas.tag_raise("trail")
            self.canvas.tag_raise("qlink_panel")
            self.canvas.tag_raise("screen_notice")
        except Exception:
            pass

    TRANSPORT_LEDS = (
        ("RECORD", (255, 62, 48), "red"),      # LED above REC
        ("OVERDUB", (255, 62, 48), "red"),     # LED above OVER DUB
        ("PLAY", (64, 228, 96), "green"),      # LED above PLAY
    )

    def _draw_transport_leds(self, sc):
        """Draw the three MPC One transport LEDs (red above REC and OVER DUB, green above PLAY).

        The MPC reports their state as button LED CCs 73 (RECORD), 80 (OVERDUB), 82 (PLAY):
        0 = off, 1/2 = dim, 3/4 = bright (REC/OVER DUB also blink while armed/recording, and
        the CC stream updates the same way).
        """
        if getattr(self, "model", "one") != "one" or getattr(self, "device_layout", None):
            return
        bg = (14, 13, 13)

        def hexc(rgb):
            return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(v)))) for v in rgb)

        def blend(rgb, a):
            return hexc(tuple(rgb[i] * a + bg[i] * (1.0 - a) for i in range(3)))
        for name, rgb, _label in self.TRANSPORT_LEDS:
            rect = self.button_rects.get(name)
            if not rect:
                continue
            x, y, w, h = rect
            # The hardware transport LEDs sit above the black housing that holds the five transport
            # buttons (and their labels), not inside it.
            hr = getattr(self, "housing_rect", None)
            led_y = (hr[1] - 16.0) if hr else (y - 27.0)
            cx, cy = self._px(x + w / 2.0, led_y)
            r = max(2.0, 3.2 * sc)
            try:
                val = int(self.button_leds.get(name, 0) or 0)
            except Exception:
                val = 0
            level = 1.0 if val >= 3 else (0.55 if val in (1, 2) else 0.0)
            if level <= 0.0:
                # unlit lens (still visible, like the hardware)
                self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#231c19",
                                        outline="#453832", width=max(1.0, 0.8 * sc), tags=("btleds",))
                self.canvas.create_oval(cx - r * 0.45, cy - r * 0.55, cx + r * 0.05, cy - r * 0.05,
                                        fill="#2e2521", outline="", tags=("btleds",))
                continue
            core = tuple(rgb[i] * (0.72 + 0.28 * level) for i in range(3))
            # glow halo (small blended discs, Tk canvas has no alpha)
            for rad, a in ((2.05, 0.10), (1.6, 0.20), (1.2, 0.36)):
                rr = r * rad
                self.canvas.create_oval(cx - rr, cy - rr, cx + rr, cy + rr,
                                        fill=blend(core, a * level), outline="", tags=("btleds",))
            self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=hexc(core),
                                    outline=hexc(tuple(min(255, c * 1.15 + 30) for c in core)),
                                    width=max(1.0, 0.7 * sc), tags=("btleds",))
            self.canvas.create_oval(cx - r * 0.45, cy - r * 0.55, cx + r * 0.05, cy - r * 0.05,
                                    fill=hexc(tuple(255 - (255 - c) * 0.35 for c in core)),
                                    outline="", tags=("btleds",))

    LIT = {"REC": (255, 60, 50), "OVERDUB": (255, 60, 50), "STOP": (255, 150, 30), "PLAY": (70, 230, 90),
           "PLAY-START": (70, 230, 90)}

    def _layout_device_leds(self, sc):
        """Live III / Force: lit buttons (MPC's LED value 1 dim, 2+ bright) and the step buttons' colour LEDs."""
        defs = {b["name"]: b for b in self.button_defs}
        for name, val in self.dev_button_leds.items():
            b = defs.get(name)
            level = self.device_led_level(val)
            if not b or level <= 0 or b.get("label_pos") == "above":
                continue
            photo = ImageTk.PhotoImage(self.device_lit_label_image(b, level, sc))
            self._btn_led_photos.append(photo)
            X, Y = self._px(b["x"], b["y"])
            self.canvas.create_image(X - 3, Y - 3, anchor="nw", image=photo, tags=("btleds",))
        for name, rgb in self.seq_colours.items():
            rect = self.button_rects.get(name)
            if not rect or rgb is None:
                continue
            x, y, w, h = rect
            if defs.get(name, {}).get("led") != "bar":     # a colour button: the cap lights up, text stays readable
                img = Image.new("RGBA", (max(1, int(w * sc)), max(1, int(h * sc))), (0, 0, 0, 0))
                ImageDraw.Draw(img).rounded_rectangle((0, 0, img.width - 1, img.height - 1),
                                                      radius=max(1, int(min(4.0, h * 0.18) * sc)),
                                                      fill=tuple(rgb) + (150,))
                photo = ImageTk.PhotoImage(img)
                self._btn_led_photos.append(photo)
                X, Y = self._px(x, y)
                self.canvas.create_image(X, Y, anchor="nw", image=photo, tags=("btleds",))
                continue
            X0, Y0 = self._px(x + w * 0.2, y + h * 0.3)
            X1, Y1 = self._px(x + w * 0.8, y + h * 0.6)
            self.canvas.create_rectangle(X0, Y0, X1, Y1, fill="#%02x%02x%02x" % rgb, outline="", tags=("btleds",))
        for i, val in enumerate(self.qlink_dot_values):
            if val > 0 and i < len(self.led_centers):
                cx, cy = self.led_centers[i]
                r = self.led_r
                k = 0.45 + 0.55 * min(1.0, val / 3.0) if val <= 3 else 0.45 + 0.55 * min(1.0, val / 127.0)
                X0, Y0 = self._px(cx - r, cy - r)
                X1, Y1 = self._px(cx + r, cy + r)
                self.canvas.create_oval(X0, Y0, X1, Y1, fill="#%02x%02x%02x" % (int(255 * k), int(40 * k), int(30 * k)),
                                        outline="", tags=("btleds",))
        rl = self.device_layout.get("rate_lights")
        if rl and self.strip_light_values:
            x, y, w, h = rl["rect"]
            n = len(self.strip_light_values)
            r = min(w * 0.11, h / n * 0.3)
            for i, val in enumerate(self.strip_light_values):        # light 1 at the bottom
                if val <= 0:
                    continue
                cy = y + h - (i + 0.5) * h / n
                cx = x + w * 0.22
                k = 0.35 + 0.65 * min(1.0, val / 127.0)
                X0, Y0 = self._px(cx - r, cy - r)
                X1, Y1 = self._px(cx + r, cy + r)
                self.canvas.create_oval(X0, Y0, X1, Y1, fill="#%02x%02x%02x" % (int(255 * k), int(36 * k), int(28 * k)),
                                        outline="", tags=("btleds",))
        try:
            self.canvas.tag_raise("latched")
            self.canvas.tag_raise("press")
        except Exception:
            pass

    NO_PANEL_ROUTES = ("This MPC Remote add-in has no panel-state routes: buttons, pads and knobs work, but the "
                       "lights, Q-Link displays, crossfader, touch strip and hardware trail need mpc-addin-remote with "
                       "/leds, /input, /oleds and /set (jacob-sabella/mpc-addin-remote#12)")

    def _device_led_loop(self):
        """Live III / Force: poll the addin's /leds, /input and /oleds and mirror the panel."""
        st = {"leds": None, "oled": None, "pos": None, "input": True,
              "oleds": bool(getattr(self, "device_layout", None) and self.device_layout.get("oleds"))}
        while not self._closing:
            wait = self._poll_device_state(st)
            if wait is None:
                return
            time.sleep(wait)

    def _poll_device_state(self, st):
        """One polling round. Returns the seconds to wait before the next, or None to stop (no such routes)."""
        if st["oleds"]:
            try:
                oj = json.loads(self.conn.get("/oleds", timeout=3.0))
                if oj.get("serial") != st["oled"]:
                    st["oled"] = oj.get("serial")
                    self.post(lambda oj=oj: self._apply_oleds(oj))
            except Exception as e:
                if "404" in str(e):
                    st["oleds"] = False
        if st["input"]:
            try:
                q = "/input" if st["pos"] is None else "/input?since=%d" % st["pos"]
                ij = json.loads(self.conn.get(q, timeout=3.0))
                st["pos"] = ij.get("pos", st["pos"])
                if ij.get("events"):
                    self.post(lambda ev=ij["events"]: self._apply_input(ev))
            except Exception as e:
                if "404" in str(e):
                    st["input"] = False
        try:
            js = json.loads(self.conn.get("/leds", timeout=3.0))
        except Exception as e:
            if "404" in str(e):
                self.panel_routes = False
                self.post(lambda: self.set_status(self.NO_PANEL_ROUTES, error=True))
                return None
            return 1.0
        self.panel_routes = True
        if js.get("serial") != st["leds"]:
            st["leds"] = js.get("serial")
            self.post(lambda js=js: self._apply_device_leds(js))
        return 0.12

    def _apply_input(self, events):
        """Live III / Force: physical presses and turns from the addin's /input. Presses draw the hardware
        click trail (Settings > Click trail); turns spin the knobs and the data wheel."""
        knob_index = {n: i for i, n in self.knob_names.items()}
        now = time.monotonic()
        for st, d1, d2 in events:
            kind, ch = st >> 4, (st & 15) + 1
            if kind in (8, 9):
                name = self.input_names.get(("note", ch, d1))
                if name and kind == 9 and d2 > 0 and self.trail_enabled and self.trail_hardware:
                    self._trigger_hardware_trail(name, fast=True, now=now)
            elif kind == 11:
                name = self.input_names.get(("cc", ch, d1))
                delta = d2 if d2 <= 0x40 else d2 - 0x80
                if name in knob_index:
                    i = knob_index[name]
                    self._knob_angles[i] = (self._knob_angles[i] + delta * 5.0) % 360.0
                    self._update_knob_pointer(i)
                elif name == "WHEEL":
                    self._dial_angle = (self._dial_angle + delta * 12.0) % 360.0
                    self._update_dial_pointer()
                elif name == "CROSSFADER":
                    # Force crossfader is absolute CC 32 (0 = A, 127 = B); follow the hardware fader.
                    if now - getattr(self, "_fader_drag_at", 0.0) >= 0.4:
                        self._apply_hw_crossfader(d2)
                if name and self.trail_enabled and self.trail_hardware:
                    self._trigger_hardware_trail(name, fast=True, now=now)

    def _apply_oleds(self, oj):
        """The Force's Q-Link displays: 4 pages x 128 column bytes each (bit 0 = top row) -> 128 x 32 pictures."""
        pics = []
        for hexs in oj.get("pages", []):
            raw = bytes.fromhex(hexs.strip())
            img = Image.new("L", (128, 32), 0)
            px = img.load()
            for p in range(4):
                for x in range(128):
                    v = raw[p * 128 + x] if p * 128 + x < len(raw) else 0
                    if v:
                        for b in range(8):
                            if v >> b & 1:
                                px[x, p * 8 + b] = 235
            pics.append(img)
        self.oled_pics = pics
        self._layout_oleds()

    def _apply_hw_crossfader(self, value):
        """Force's own crossfader moved (absolute CC 32): update the virtual cap without echoing it."""
        v = max(0, min(127, int(value)))
        if v == getattr(self, "fader_value", None):
            return
        self.fader_value = v
        self._draw_fader()
        self.set_status("Crossfader %d (MPC)" % v)

    def _fader_to(self, bx):
        self._fader_drag_at = time.monotonic()
        cf = self.device_layout["crossfader"]
        tx, ty, tw, th = cf["rect"]
        v = int(round(max(0.0, min(1.0, (bx - tx) / tw)) * 127))
        if v == getattr(self, "fader_value", None):
            return
        self.fader_value = v
        self._draw_fader()
        self.set_status("Crossfader %d" % v)
        self._fader_pending = v
        if not getattr(self, "_fader_busy", False):
            self._fader_busy = True
            self.submit(self._fader_send, self._fader_sent)

    def _fader_send(self):
        v = self._fader_pending
        try:
            self.conn.set_value("CROSSFADER", v)
        except RuntimeError as e:
            # Some add-in builds expose absolute controllers on /cc instead of /set.
            if "404" not in str(e) or not hasattr(self.conn, "cc"):
                raise
            self.conn.cc(0x20, v, 1)
        return v

    def _fader_sent(self, sent, err):
        self._fader_busy = False
        if err is not None:
            self.set_status(self.NO_PANEL_ROUTES if "404" in str(err) else "Crossfader failed: %s" % err, error=True)
        elif self._fader_pending != sent:          # moved on while sending: send the latest
            self._fader_busy = True
            self.submit(self._fader_send, self._fader_sent)

    def _strip_to(self, by):
        """Touch strip: bottom = 0, top = 16383 (Akai's docs leave the direction open), MSB then LSB."""
        tx, ty, tw, th = self.device_layout["touch_strip"]["rect"]
        pos = int(round(max(0.0, min(1.0, (ty + th - by) / th)) * 16383))
        pos &= 0x3FF0                                  # MPC uses the top 10 bits only
        if pos == getattr(self, "strip_value", None):
            return
        self.strip_value = pos
        self.canvas.delete("strip")
        X0, Y = self._px(tx, ty + th - pos / 16383.0 * th)
        X1, _ = self._px(tx + tw, ty)
        self.canvas.create_line(X0 + 2, Y, X1 - 2, Y, fill="#f2eadc", width=max(2, int(self._scale * 1.5)),
                                tags=("strip",))
        self._strip_pending = pos
        if not getattr(self, "_strip_busy", False):
            self._strip_busy = True
            self.submit(self._strip_send, self._strip_sent)

    def _strip_send(self):
        v = self._strip_pending
        self.conn.set_value("TOUCH-STRIP", v >> 7)
        self.conn.set_value("TOUCH-STRIP-LSB", v & 127)
        return v

    def _strip_sent(self, sent, err):
        self._strip_busy = False
        if err is not None:
            self.set_status(self.NO_PANEL_ROUTES if "404" in str(err) else "Touch strip failed: %s" % err, error=True)
        elif self._strip_pending != sent:
            self._strip_busy = True
            self.submit(self._strip_send, self._strip_sent)

    def _draw_fader(self):
        cf = (getattr(self, "device_layout", None) or {}).get("crossfader")
        if not cf or not self._scale:
            return
        self.canvas.delete("fader")
        tx, ty, tw, th = cf["rect"]
        cx, cy, cw, ch = cf["cap"]
        v = getattr(self, "fader_value", 64)
        x0 = tx + v / 127.0 * tw - cw / 2.0
        X0, Y0 = self._px(x0, cy)
        X1, Y1 = self._px(x0 + cw, cy + ch)
        self.canvas.create_rectangle(X0, Y0, X1, Y1, fill="#4a4a4c", outline="#0c0c0c",
                                     width=max(1, int(self._scale)), tags=("fader",))
        XM, _ = self._px(x0 + cw / 2.0, cy)
        self.canvas.create_line(XM, Y0 + 3, XM, Y1 - 3, fill="#d8d8d8", width=max(1, int(self._scale)), tags=("fader",))

    def _layout_oleds(self):
        if not HAVE_PIL or not self._scale or not getattr(self, "oled_pics", None):
            return
        self.canvas.delete("oleds")
        self._oled_photos = []
        for pic, o in zip(self.oled_pics, self.device_layout.get("oleds", [])):
            x, y, w, h = o["rect"]
            W, H = max(1, int(w * self._scale)), max(1, int(h * self._scale))
            # 128 x 32 is 4:1; the drawn window is wider: keep the aspect, centred
            k = min(W / 128.0, H / 32.0)
            # pixel text: blow up with hard edges first, then smooth down to the window, so it stays crisp
            big = pic.resize((512, 128), Image.NEAREST)
            img = big.resize((max(1, int(128 * k)), max(1, int(32 * k))), _LANCZOS).convert("RGB")
            photo = ImageTk.PhotoImage(img)
            self._oled_photos.append(photo)
            X, Y = self._px(x + w / 2.0, y + h / 2.0)
            self.canvas.create_image(X, Y, anchor="center", image=photo, tags=("oleds",))

    def _apply_device_leds(self, js):
        cc = js.get("cc", {})
        rgb = js.get("rgb", {})
        m = self.led_map
        self.dev_button_leds = {name: int(cc.get("1:%d" % n, 0)) for name, n in m.get("cc", {}).items()}
        self.pad_zones = {name: [led7(rgb[str(i)]) if str(i) in rgb else None for i in ids]
                          for name, ids in m.get("pad_ids", {}).items()}
        self.seq_colours = {name: led7(rgb[str(i)]) if str(i) in rgb else None
                            for name, i in m.get("seq_ids", {}).items()}
        self.qlink_dot_values = [int(cc.get("1:%d" % n, 0)) for n in m.get("qlink_dots", [])]
        self.strip_light_values = [int(cc.get("1:%d" % n, 0)) for n in m.get("strip_lights", [])]
        self._layout_pads()
        self._layout_button_leds()

    def _layout_dynamic(self):
        if not self._scale:
            return
        self.canvas.delete("dyn")
        self.canvas.delete("latched")
        self._knob_lines = []
        self._dial_line = None
        self._led_items = []
        self._knob_ticks = []
        self._dial_ticks = []
        self._dial_marker = None
        sc = self._scale
        sk = self.skin
        sock_fill = "#%02x%02x%02x" % tuple(int(c * 0.8) for c in sk["outline"])
        sock_outl = "#%02x%02x%02x" % tuple(int(c * 0.75) for c in sk["top"])
        for i in range(len(self.led_centers)):
            lx, ly = self._px(*self.led_centers[i])
            r = max(2.0, self.led_r * sc)
            item = self.canvas.create_oval(lx - r, ly - r, lx + r, ly + r, fill=sock_fill,
                                           outline=sock_outl, width=max(1, int(round(1.2 * sc))), tags=("dyn",))
            self._led_items.append(item)
        self._update_leds()

        # Q-Link knobs: infinite encoders, so show motion instead of an absolute pointer:
        # rotating knurl ridges + a bright marker tick that spins with the drag.
        ridge_col = "#5a5a5a"
        for i, (cx, cy) in enumerate(self.knob_centers):
            X, Y = self._px(cx, cy)
            n = 14
            items = []
            for k in range(n):
                it = self.canvas.create_line(X, Y, X, Y, fill=ridge_col,
                                             width=max(1, int(round(1.8 * sc))), capstyle=tk.ROUND, tags=("dyn",))
                items.append(it)
            mk = self.canvas.create_line(X, Y, X, Y, fill="#f2eadc",
                                         width=max(1, int(round(2.4 * sc))), capstyle=tk.ROUND, tags=("dyn",))
            self._knob_ticks.append((items, mk))
            self._update_knob_pointer(i)

        # data dial: same idea, 16 rotating ticks + bright marker
        X, Y = self._px(*self.dial_center)
        for k in range(16):
            it = self.canvas.create_line(X, Y, X, Y, fill="#6a6a6a",
                                         width=max(1, int(round(1.6 * sc))), capstyle=tk.ROUND, tags=("dyn",))
            self._dial_ticks.append(it)
        self._dial_marker = self.canvas.create_line(X, Y, X, Y, fill="#f2eadc",
                                                    width=max(1, int(round(2.6 * sc))), capstyle=tk.ROUND, tags=("dyn",))
        self._update_dial_pointer()
        self._refresh_latched_outlines()

    def _update_knob_pointer(self, i):
        if not self._scale or i >= len(self._knob_ticks):
            return
        items, mk = self._knob_ticks[i]
        cx, cy = self.knob_centers[i]
        X, Y = self._px(cx, cy)
        r = self.knob_r * self._scale
        a0 = self._knob_angles[i]
        n = len(items)
        for k, it in enumerate(items):
            a = math.radians(a0 + k * 360.0 / n)
            self.canvas.coords(it, X + r * 0.66 * math.sin(a), Y - r * 0.66 * math.cos(a),
                               X + r * 0.90 * math.sin(a), Y - r * 0.90 * math.cos(a))
        a = math.radians(a0)
        self.canvas.coords(mk, X + r * 0.84 * math.sin(a), Y - r * 0.84 * math.cos(a),
                           X + r * 0.99 * math.sin(a), Y - r * 0.99 * math.cos(a))

    def _update_dial_pointer(self):
        if not self._scale or not self._dial_ticks:
            return
        X, Y = self._px(*self.dial_center)
        r = self.dial_r * self._scale
        a0 = self._dial_angle
        for k, it in enumerate(self._dial_ticks):
            a = math.radians(a0 + k * 22.5)
            self.canvas.coords(it, X + r * 1.05 * math.sin(a), Y - r * 1.05 * math.cos(a),
                               X + r * 1.19 * math.sin(a), Y - r * 1.19 * math.cos(a))
        if self._dial_marker is not None:
            a = math.radians(a0)
            self.canvas.coords(self._dial_marker, X + r * 1.04 * math.sin(a), Y - r * 1.04 * math.cos(a),
                               X + r * 1.20 * math.sin(a), Y - r * 1.20 * math.cos(a))

    def _update_leds(self):
        for i, item in enumerate(self._led_items):
            if self.qlink_bank == i + 1:
                self.canvas.itemconfigure(item, fill="#ff3b30", outline="#ff9b94")
            else:
                self.canvas.itemconfigure(item, fill="#3a0b0e", outline="#7a1a1e")

    def _set_qlink_bank(self, bank):
        if bank not in (1, 2, 3, 4):
            return
        if bank != self.qlink_bank:
            self.qlink_bank = bank
            try:
                with open(BANK_STATE_PATH, "w", encoding="ascii") as f:
                    f.write("%d\n" % bank)
            except Exception:
                pass
        self._update_leds()
        try:
            self._draw_qlink_panel()
        except Exception:
            pass

    @staticmethod
    def _parse_usbmon_line(line):
        """Compatibility helper: bank LED CC (0x5A..0x5D) from one USB-MIDI CC packet."""
        ev = App._usbmon_events(line, {"sysex": bytearray()})
        for e in ev:
            if e[0] == "bank":
                return e[1]
        return None

    @staticmethod
    def _parse_pad_color_sysex(msg):
        # F0 47 7F <model> 65 <len MSB> <len LSB> [ID R G B]... F7
        if len(msg) < 12 or msg[0] != 0xF0 or msg[1] != 0x47 or msg[4] != 0x65:
            return None
        length = (msg[5] << 7) | msg[6]
        data = msg[7:7 + length]
        out = []
        for i in range(0, len(data) - 3, 4):
            pid = data[i] + 1
            r = data[i + 1] & 0x7F
            g = data[i + 2] & 0x7F
            b = data[i + 3] & 0x7F
            if 1 <= pid <= 64:
                out.append((pid, r, g, b))
        return out or None

    @staticmethod
    def _usbmon_events(line, state):
        """Decode one usbmon OUT line into ('bank', n) / ('pads', [(pad,r,g,b), ...]) events."""
        events = []
        if " Bo:" not in line or "=" not in line:
            return events
        data = line.split("=", 1)[1].strip().replace(" ", "").lower()
        for i in range(0, len(data) - 7, 8):
            tok = data[i:i + 8]
            if len(tok) != 8:
                continue
            try:
                b0 = int(tok[0:2], 16)
            except Exception:
                continue
            cin = b0 & 0x0F
            try:
                if cin == 4:
                    state["sysex"].extend(bytes.fromhex(tok[2:8]))
                elif cin in (5, 6, 7):
                    n = {5: 1, 6: 2, 7: 3}[cin]
                    state["sysex"].extend(bytes.fromhex(tok[2:2 + 2 * n]))
                    msg = bytes(state["sysex"])
                    state["sysex"].clear()
                    pads = App._parse_pad_color_sysex(msg)
                    if pads:
                        events.append(("pads", pads))
                elif cin == 0x0B:
                    st = int(tok[2:4], 16)
                    cc = int(tok[4:6], 16)
                    val = int(tok[6:8], 16)
                    if st == 0xB0 and 90 <= cc <= 93 and val > 0:
                        events.append(("bank", cc - 89))
            except Exception:
                state["sysex"].clear()
        return events

    @staticmethod
    def _usbmidi_events(data, state):
        """Decode USB-MIDI 4-byte event packets (binary usbmon data) into bank/pad events."""
        events = []
        for i in range(0, len(data) - 3, 4):
            b0, b1, b2, b3 = data[i], data[i + 1], data[i + 2], data[i + 3]
            cin = b0 & 0x0F
            try:
                if cin == 4:
                    state["sysex"].extend((b1, b2, b3))
                elif cin in (5, 6, 7):
                    n = cin - 4
                    state["sysex"].extend((b1, b2, b3)[:n])
                    msg = bytes(state["sysex"])
                    state["sysex"].clear()
                    pads = App._parse_pad_color_sysex(msg)
                    if pads:
                        events.append(("pads", pads))
                elif cin == 0x0B:
                    if b1 == 0xB0:
                        events.append(("cc", b2, b3))
                        if 90 <= b2 <= 93 and b3 > 0:
                            events.append(("bank", b2 - 89))
            except Exception:
                state["sysex"].clear()
        return events

    @staticmethod
    def _usbmidi_input_events(data):
        """Decode USB-MIDI packets from the control surface into ('kind', number, ch, value)."""
        out = []
        for i in range(0, len(data) - 3, 4):
            b0, b1, b2, b3 = data[i], data[i + 1], data[i + 2], data[i + 3]
            cin = b0 & 0x0F
            if cin == 0x0B and (b1 & 0xF0) == 0xB0:
                out.append(("cc", b2, (b1 & 0x0F) + 1, b3))
            elif cin == 0x09 and (b1 & 0xF0) == 0x90 and b3 > 0:
                out.append(("note", b2, (b1 & 0x0F) + 1, b3))
        return out

    @staticmethod
    def _usbmon_binary_line(line, state):
        """Parse one usbmon_reader line: OUT (S) LED/pad writes or IN (C) hardware controls."""
        parts = line.split()
        if len(parts) < 7:
            return []
        typ = parts[0]
        try:
            ep = int(parts[2])
            status = int(parts[4])
            data = bytes.fromhex(parts[6])
        except Exception:
            return []
        if typ == "S" and not (ep & 0x80):
            return App._usbmidi_events(data, state)
        if typ == "C" and (ep & 0x80) and status == 0:
            return [("hw",) + ev for ev in App._usbmidi_input_events(data)]
        return []

    def _apply_state_dump(self, text):
        """Apply the daemon's cached LED/pad state (lines 'L cc val' / 'P id r g b')."""
        leds_changed = False
        pads_changed = False
        bank = None
        for line in text.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0] == "L":
                try:
                    cc, val = int(parts[1]), int(parts[2])
                except ValueError:
                    continue
                if 90 <= cc <= 93 and val > 0:
                    bank = cc - 89
                name = self.led_names.get(cc)
                if name and name in self.button_rects:
                    if self.button_leds.get(name) != val:
                        self.button_leds[name] = val
                        leds_changed = True
            elif len(parts) == 5 and parts[0] == "P":
                try:
                    pid, r, g, b = (int(x) for x in parts[1:5])
                except ValueError:
                    continue
                if 1 <= pid <= 64:
                    rgb = (min(255, int(round(r * 255 / 127.0))),
                           min(255, int(round(g * 255 / 127.0))),
                           min(255, int(round(b * 255 / 127.0))))
                    if self.pad_colors.get(pid) != rgb:
                        self.pad_colors[pid] = rgb
                        pad_note_peak(rgb)
                        pads_changed = True
        if bank:
            self._set_qlink_bank(bank)
        if pads_changed:
            self._save_pad_colors()
            self._layout_pads()
        if leds_changed:
            self._save_button_leds()
            self._layout_button_leds()

    def _sync_remote_state(self):
        """On startup fetch the full LED/pad state from the MPC-side collector daemon.

        The MPC only sends LED CCs / pad colours when they change, so the app alone cannot
        know the state at launch. A tiny daemon (same usbmon_reader binary, --daemon) keeps
        listening on the MPC all the time and caches the latest state in /tmp/mpc_ctrl_state;
        the app starts it if needed and reads the snapshot, then continues live.
        """
        target = "%s@%s" % (self.conn.user, self.conn.host)
        cmd = ("S=/tmp/mpc_ctrl_state; P=$S.pid; "
               "if [ ! -f $P ] || ! kill -0 $(cat $P) 2>/dev/null; then "
               "nohup %s --daemon $S >/dev/null 2>&1 & echo $! > $P; sleep 0.3; fi; "
               "%s --dump $S 2>/dev/null" % (USBMON_REMOTE_PATH, USBMON_REMOTE_PATH))
        try:
            r = subprocess.run(["ssh", *SSH_OPTS, target, cmd], capture_output=True,
                               timeout=15, creationflags=_no_window())
            text = (r.stdout or b"").decode("utf-8", "ignore")
            if text.strip():
                self.post(lambda t=text: self._apply_state_dump(t))
        except Exception:
            pass

    def _ensure_usbmon_reader(self):
        """Upload the usbmon binary-API reader helper to the MPC once (or when its size changes)."""
        try:
            local_size = os.path.getsize(USBMON_BIN_PATH)
        except Exception:
            return False
        target = "%s@%s" % (self.conn.user, self.conn.host)
        try:
            out = subprocess.run(["ssh", *SSH_OPTS, target,
                                  "stat -c %%s %s 2>/dev/null || echo 0" % USBMON_REMOTE_PATH],
                                 capture_output=True, timeout=15,
                                 creationflags=_no_window()).stdout.decode("ascii", "ignore").strip()
            if out == str(local_size):
                return True
        except Exception:
            pass
        try:
            with open(USBMON_BIN_PATH, "rb") as f:
                blob = f.read()
            proc = subprocess.run(["ssh", *SSH_OPTS, target,
                                   "kill $(cat /tmp/mpc_ctrl_state.pid) 2>/dev/null; "
                                   "rm -f /tmp/mpc_ctrl_state.pid /tmp/mpc_ctrl_state; "
                                   "cat > %s && chmod +x %s" % (USBMON_REMOTE_PATH, USBMON_REMOTE_PATH)],
                                  input=blob, capture_output=True, timeout=30,
                                  creationflags=_no_window())
            return proc.returncode == 0
        except Exception:
            return False

    def _handle_usbmon_events(self, events):
        leds_changed = False
        peak_changed = False
        for e in events:
            if e[0] == "bank":
                self._set_qlink_bank(e[1])
            elif e[0] == "cc":
                name = self.led_names.get(e[1])
                if name and name in self.button_rects:
                    if self.button_leds.get(name) != e[2]:
                        self.button_leds[name] = e[2]
                        leds_changed = True
            elif e[0] == "pads":
                for pid, r, g, b in e[1]:
                    rgb = (min(255, int(round(r * 255 / 127.0))),
                           min(255, int(round(g * 255 / 127.0))),
                           min(255, int(round(b * 255 / 127.0))))
                    if pad_note_peak(rgb):
                        peak_changed = True
                    self._queue_pad_color(pid, rgb)
            elif e[0] == "hw":
                kind, number, channel, value = e[1], e[2], e[3], e[4]
                name = getattr(self, "hw_msg_map", {}).get((kind, number, channel), "")
                if name:
                    self._trigger_hardware_trail(name, fast=True)
        if peak_changed:
            self._update_pads()
        if leds_changed:
            self._save_button_leds()
            self._layout_button_leds()

    # ------------------------------------------------- hardware trail
    def _mark_local_action(self, *names):
        now = time.monotonic()
        for n in names:
            if n:
                self._local_action_times[n] = now

    def _is_recent_local_action(self, name):
        t = self._local_action_times.get(name)
        if t is None:
            return False
        # button_listen batches a 1 s window before replying, so allow for that delay
        if time.monotonic() - t > 1.6:
            self._local_action_times.pop(name, None)
            return False
        return True

    def _trail_point_for_control(self, name):
        """Canvas coordinates for a panel control named like buttons.conf / button_listen output."""
        if not self._scale:
            return None
        rect = self.button_rects.get(name)
        if rect:
            x, y, w, h = rect
            return self._px(x + w / 2.0, y + h / 2.0)
        if name.startswith("PAD-"):
            try:
                num = int(name[4:])
            except ValueError:
                return None
            for p in self.pads:
                if p["num"] == num:
                    x, y, w, h = p["rect"]
                    return self._px(x + w / 2.0, y + h / 2.0)
            return None
        base = name[:-6] if name.endswith("-TOUCH") else name
        for idx, kn in KNOB_NAMES.items():
            if base == kn and getattr(self, "model", "one") == "one":
                cx, cy = self.knob_centers[idx]
                return self._px(cx, cy)
        if getattr(self, "device_layout", None):          # Live III / Force names: QLINKn (touch), QLINKn-TURN
            for idx in range(len(self.knob_centers)):
                if name in (self.knob_names.get(idx), self.touch_names.get(idx)):
                    cx, cy = self.knob_centers[idx]
                    return self._px(cx, cy)
            if name == "WHEEL":
                cx, cy = self.dial_center
                return self._px(cx, cy)
        if base in ("DIAL", "CURSOR-CENTRE", "CURSOR-CENTRE-2"):
            cx, cy = self.dial_center
            return self._px(cx, cy)
        return None

    @staticmethod
    def _parse_button_listen(text):
        """Parse mpc-addin-remote button_listen text into (kind, number, action, value, name) tuples."""
        out = []
        for line in (text or "").splitlines():
            s = line.strip()
            m = re.match(r'^ch(\d+)\s+(note|cc)\s+(\d+)\s+(down|up|value)\s+(?:vel\s+)?(\d+)'
                         r'(?:\s+=\s+(.+?))?\s*$', s)
            if not m:
                continue
            out.append((m.group(2), int(m.group(3)), m.group(4), int(m.group(5)),
                        (m.group(6) or "").strip()))
        return out

    def _trigger_hardware_trail(self, name, fast=False, now=None):
        """Draw the hardwire trail marker for one physical control event."""
        if not name:
            return
        now = time.monotonic() if now is None else now
        if self._is_recent_local_action(name):
            return
        base = name[:-6] if name.endswith("-TOUCH") else name
        if base != name and self._is_recent_local_action(base):
            return
        if fast:
            self._hw_fast_last[name] = now
        elif now - self._hw_fast_last.get(name, 0.0) < 1.4:
            return  # the live USB tap already showed this press; skip the 1 s listener copy
        last = self._hw_trail_last.get(name, 0.0)
        if now - last < 0.06:
            return
        pt = self._trail_point_for_control(name)
        if not pt:
            return
        self._hw_trail_last[name] = now
        self._add_trail(pt[0], pt[1], "hardware")

    def _handle_hardware_events(self, events):
        now = time.monotonic()
        for kind, number, action, value, name in events:
            if not name:
                continue
            if kind == "note" and (action != "down" or value <= 0):
                continue
            if kind == "cc" and action != "value":
                continue
            self._trigger_hardware_trail(name, fast=False, now=now)

    def _hardware_listen_loop(self):
        """Fallback listener for real hardware controls; the live USB tap draws trails first."""
        while not self._closing:
            if not (self.trail_enabled and self.trail_hardware):
                time.sleep(0.4)
                continue
            try:
                text = self.conn.mcp_call("button_listen", {"duration_ms": 1000}, timeout=8.0)
            except Exception:
                time.sleep(1.5)
                continue
            evs = self._parse_button_listen(text)
            if evs and not self._closing:
                self.post(lambda e=evs: self._handle_hardware_events(e))

    def _led_monitor_loop(self):
        """Read MPC front-panel LED/pad USB-MIDI writes: Q-Link bank and pad RGB colours.

        Uses the usbmon binary API helper (usbmon_reader) because the debugfs text API truncates
        URB data (only the first 32 bytes of a 64-byte transfer), which dropped pad-colour SysEx
        messages beyond the first two per URB. Falls back to the text API if the helper is missing.
        """
        target = "%s@%s" % (self.conn.user, self.conn.host)
        have_bin = self._ensure_usbmon_reader()
        if have_bin:
            self._sync_remote_state()
        while not self._closing:
            proc = None
            try:
                if have_bin:
                    argv = ["ssh", *SSH_OPTS, target, USBMON_REMOTE_PATH]
                else:
                    argv = ["ssh", *SSH_OPTS, target, "cat /sys/kernel/debug/usb/usbmon/1u"]
                proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        creationflags=_no_window())
                self._led_proc = proc
                state = {"sysex": bytearray()}
                for raw in proc.stdout:
                    if self._closing:
                        break
                    line = raw.decode("utf-8", "ignore")
                    if have_bin:
                        events = self._usbmon_binary_line(line, state)
                    else:
                        events = self._usbmon_events(line, state)
                    if events:
                        self.post(lambda evs=events: self._handle_usbmon_events(evs))
                if have_bin and not self._closing:
                    # helper exited (e.g. /dev/usbmon1 unavailable): fall back to the text API
                    have_bin = False
            except Exception:
                pass
            finally:
                if proc is not None:
                    try:
                        if proc.poll() is None:
                            proc.terminate()
                    except Exception:
                        pass
                self._led_proc = None
            if not self._closing:
                time.sleep(0.2)

    def _refresh_latched_outlines(self):
        try:
            self.canvas.delete("latched")
        except Exception:
            return
        if not self._scale:
            return
        sc = self._scale
        for name in list(self.latched):
            rect = self.button_rects.get(name)
            if not rect:
                continue
            x, y, w, h = rect
            x0, y0 = self._px(x - 2, y - 2)
            x1, y1 = self._px(x + w + 2, y + h + 2)
            self.canvas.create_rectangle(x0, y0, x1, y1, outline="#ffab3d",
                                         width=max(2, int(round(2.5 * sc))), tags=("latched",))

    # ------------------------------------------------------- screen stream
    def _screen_stream_params(self):
        fast = bool(getattr(self, "screen_fast", False))
        half = 1 if (fast or not HAVE_PIL) else 0
        fps = SCREEN_FAST_FPS if fast else SCREEN_FULL_FPS
        cap = int(getattr(self, "screen_fps", 0) or 0)
        if cap > 0:
            fps = max(1, min(60, cap))
        return half, fps

    def _close_screen_stream(self):
        resp = getattr(self, "_screen_resp", None)
        if resp is None:
            return
        try:
            sock = resp.fp.raw._sock
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            sock.close()
        except Exception:
            pass
        try:
            resp.close()
        except Exception:
            pass

    def _set_screen_notice(self, title, detail="", error=False):
        """Show a message over the virtual touch screen (connection/stream errors)."""
        self._screen_notice = (title, detail, bool(error))
        self._draw_screen_notice()

    def _clear_screen_notice(self):
        self._screen_notice = None
        self._draw_screen_notice()

    def _draw_screen_notice(self):
        canvas = getattr(self, "canvas", None)
        if canvas is None:
            return
        try:
            canvas.delete("screen_notice")
        except Exception:
            return
        notice = getattr(self, "_screen_notice", None)
        scale = getattr(self, "_scale", None)
        if not notice or not scale:
            return
        title, detail, error = notice
        try:
            sx, sy = self._px(self.screen_rect[0], self.screen_rect[1])
            sw = max(1.0, self.screen_rect[2] * scale)
            sh = max(1.0, self.screen_rect[3] * scale)
            canvas.create_rectangle(sx, sy, sx + sw, sy + sh, fill="#101116", outline="",
                                    tags=("screen_notice",))
            cx, cy = sx + sw / 2.0, sy + sh / 2.0
            wrap = max(60, int(sw * 0.86))
            tsize = max(10, int(round(min(sw, sh) * 0.085)))
            dsize = max(8, int(round(min(sw, sh) * 0.048)))
            title_fill = ERR if error else FG
            if detail:
                canvas.create_text(cx, cy - dsize * 1.3, text=title, fill=title_fill,
                                   font=("Segoe UI", tsize, "bold"), width=wrap, justify="center",
                                   anchor="center", tags=("screen_notice",))
                canvas.create_text(cx, cy + dsize * 2.3, text=detail, fill="#ffd0d0" if error else DIM,
                                   font=("Segoe UI", dsize), width=wrap, justify="center",
                                   anchor="center", tags=("screen_notice",))
            else:
                canvas.create_text(cx, cy, text=title, fill=title_fill,
                                   font=("Segoe UI", tsize, "bold"), width=wrap, justify="center",
                                   anchor="center", tags=("screen_notice",))
            canvas.tag_raise("screen_notice")
        except Exception:
            pass

    # ------------------------------------------- Shift buttons + Favorites
    def _button_label(self, name):
        for b in getattr(self, "button_defs", []) or []:
            if b.get("name") == name:
                lbl = b.get("label")
                if lbl:
                    return str(lbl)
                return str(b.get("cap_label") or name)
        return ""

    def _button_sub(self, name):
        for b in getattr(self, "button_defs", []) or []:
            if b.get("name") == name and b.get("sub"):
                return str(b.get("sub"))
        return ""

    def _shift_hotspots(self):
        """Clickable Shift-function rects (design coords): [(button, (x, y, w, h))].

        One / One+ layouts: the pill drawn under the cap. Live III / Force: the small red
        Shift label printed below, inside (bottom-left/right) the cap.
        """
        out = []
        R = 3
        one = getattr(self, "model", "one") == "one"

        def measure(text, size, maxw):
            """Fit a font size (like the base renderer) and return (size, width) in design px."""
            sz = size
            f = None
            while sz > 3.2:
                try:
                    f = _panel_font(sz * R, True)
                    if f.getlength(text) <= maxw * R:
                        break
                except Exception:
                    f = None
                    break
                sz -= 0.3
            try:
                tw = (f.getlength(text) / float(R)) if f is not None else 6.0 * len(text)
            except Exception:
                tw = 6.0 * len(text)
            return sz, min(float(maxw), tw + 2.5)

        for b in getattr(self, "button_defs", []) or []:
            sub = b.get("sub")
            if not sub:
                continue
            x, y, w, h = b["x"], b["y"], b["w"], b["h"]
            txt = str(sub)
            if one:
                if b.get("label") is None:
                    continue
                # Compact single-line Shift button under the cap: one line at the panel label
                # font/size, box width = label width + padding (centred on the cap), height
                # 16 design px (smaller than every normal cap) so nothing overlaps and the
                # last buttons stay inside the faceplate.
                try:
                    tw = _panel_font(9.6 * 3, True).getlength(txt) / 3.0
                except Exception:
                    tw = 6.2 * len(txt)
                sw = round(tw + 10.0, 2)
                sh = 16.0
                name = str(b.get("name", ""))
                gap = 3.0 if name.startswith("PAD-BANK-") else 5.0
                rect = (x + (w - sw) / 2.0, y + h + gap, sw, sh)
            else:
                sp = b.get("sub_pos", "cap")
                if sp == "below":
                    sz, tw = measure(txt, 4.6, w + 14.0)
                    tw = max(18.0, tw + 3.0)
                    cy = y + h + 4.2
                    rh = max(9.0, sz * 1.7)
                    rect = (x + w / 2.0 - tw / 2.0, cy - rh / 2.0, tw, rh)
                elif sp == "right":
                    sz, tw = measure(txt, 5.0, w - 5.0)
                    tw = max(9.0, tw + 2.0)
                    rh = max(7.0, sz * 1.5)
                    rect = (x + w - 2.5 - tw, y + h - 2.0 - rh + 1.0, tw, rh)
                else:                                    # "cap": red label bottom-left inside the cap
                    sz, tw = measure(txt, min(5.0, h * 0.2), w - 5.0)
                    tw = max(9.0, tw + 2.0)
                    rh = max(7.0, sz * 1.5)
                    rect = (x + 2.5, y + h - 2.0 - rh + 1.0, tw, rh)
            out.append((b, rect))
        return out

    def _shift_button_style(self):
        """(top, bottom, rim, text) RGB colours for Shift buttons from the active skin."""
        sk = getattr(self, "skin", None)
        st = sk.get("shift") if isinstance(sk, dict) else None
        if not st:
            st = SKINS["cream"]["shift"]
        return tuple(tuple(int(c) for c in col) for col in st)

    @staticmethod
    def _hex_rgb(rgb):
        return "#%02x%02x%02x" % tuple(max(0, min(255, int(c))) for c in rgb)

    def _shift_button_photo(self, sub, w_px, h_px, sc):
        """PIL image of a compact Shift button: light cap, red rim, dark red single-line label."""
        cache = getattr(self, "_shift_img_cache", None)
        if cache is None:
            cache = self._shift_img_cache = {}
        key = (str(sub), int(w_px), int(h_px), int(round(float(sc) * 1000)),
               str(getattr(self, "skin_key", "")))
        if key in cache:
            return cache[key]
        if not HAVE_PIL:
            return None
        top, bot, rim, txt = self._shift_button_style()
        R = 3
        W3, H3 = max(6, int(w_px)) * R, max(6, int(h_px)) * R
        img = Image.new("RGBA", (W3, H3), (0, 0, 0, 0))
        rad = min(7.0, max(3.0, min(w_px, h_px) * 0.30)) * R
        _draw_round_gradient(img, (0, 0, W3 - 1, H3 - 1), rad, top, bot, rim,
                             max(2.0, 1.5 * R), shadow=False)
        try:
            f = _panel_font(9.6 * R * float(sc), True)       # same font/size as panel labels
            d = ImageDraw.Draw(img)
            d.text((W3 / 2.0, H3 / 2.0 - 0.3 * R * float(sc)), str(sub), font=f,
                   fill=txt + (255,), anchor="mm")
        except Exception:
            pass
        out = img.resize((max(6, int(w_px)), max(6, int(h_px))), _LANCZOS)
        try:
            photo = ImageTk.PhotoImage(out)
        except Exception:
            return None
        cache[key] = photo
        return photo

    def _draw_shift_buttons(self):
        """Draw clickable Shift-function buttons/pills on the panel (optional, config shift_buttons)."""
        canvas = getattr(self, "canvas", None)
        if canvas is None:
            return
        try:
            canvas.delete("shift_btns")
        except Exception:
            return
        self._shift_hits = []
        if not getattr(self, "shift_buttons", True) or not getattr(self, "_scale", None):
            return
        try:
            sc = self._scale
            one = getattr(self, "model", "one") == "one"
            for b, (rx, ry, rw, rh) in self._shift_hotspots():
                X0, Y0 = self._px(rx, ry)
                X1, Y1 = self._px(rx + rw, ry + rh)
                sub = str(b.get("sub") or "")
                if one:
                    # Compact single-line Shift button (photo drawn with the panel label font so
                    # the text is the same size/type as normal labels, never wrapped or clipped).
                    w_px = max(8, int(round(X1 - X0)))
                    h_px = max(8, int(round(Y1 - Y0)))
                    photo = None
                    try:
                        photo = self._shift_button_photo(sub, w_px, h_px, sc)
                    except Exception:
                        photo = None
                    if photo is not None:
                        canvas.create_image((X0 + X1) / 2.0, (Y0 + Y1) / 2.0, image=photo,
                                            tags=("shift_btns",))
                    else:
                        top, bot, rim, txt = self._shift_button_style()
                        canvas.create_rectangle(X0, Y0, X1, Y1, fill=self._hex_rgb(bot),
                                                outline=self._hex_rgb(rim),
                                                width=max(1, int(round(1.6 * sc))), tags=("shift_btns",))
                        canvas.create_line(X0 + 2, Y0 + 2, X1 - 2, Y0 + 2, fill=self._hex_rgb(top),
                                           width=1, tags=("shift_btns",))
                        fs = -max(6, int(round(9.6 * sc)))
                        canvas.create_text((X0 + X1) / 2.0, (Y0 + Y1) / 2.0, text=sub,
                                           fill=self._hex_rgb(txt), font=("Segoe UI", fs, "bold"),
                                           anchor="center", tags=("shift_btns",))
                else:
                    canvas.create_rectangle(X0, Y0, X1, Y1, outline="#ff5252", width=1,
                                            tags=("shift_btns",))
                self._shift_hits.append({"name": b["name"], "sub": sub,
                                         "x0": rx, "y0": ry, "x1": rx + rw, "y1": ry + rh})
            for tag in ("screen", "latched", "press", "trail", "qlink_panel", "screen_notice"):
                try:
                    canvas.tag_raise(tag)
                except Exception:
                    pass
        except Exception:
            pass

    def _favorites_visible(self):
        return bool(getattr(self, "favorites_panel", False))

    def _save_favorites_state(self):
        """Persist the presets and the active preset (also works for a bare favorites list)."""
        presets = getattr(self, "favorite_presets", None)
        active = int(getattr(self, "favorite_preset", 0) or 0)
        if not presets:
            presets = [{"name": "Preset 1", "favorites": list(getattr(self, "favorites", []) or [])}]
            active = 0
        else:
            try:
                presets[active]["favorites"] = self.favorites
            except Exception:
                pass
        active = max(0, min(len(presets) - 1, active))
        save_favorites({"active": active, "presets": [
            {"name": str(p.get("name") or "Preset"),
             "favorites": [dict(f) for f in (p.get("favorites") or [])]}
            for p in presets]})

    def _favorite_preset_names(self):
        return [str(p.get("name") or "Preset") for p in (getattr(self, "favorite_presets", None) or [])]

    def _set_favorite_preset(self, idx):
        """Make preset `idx` active (switching self.favorites to that preset's list)."""
        presets = getattr(self, "favorite_presets", None) or []
        if not presets:
            return False
        idx = max(0, min(len(presets) - 1, int(idx)))
        self.favorite_preset = idx
        self.favorite_presets[idx].setdefault("favorites", [])
        self.favorites = self.favorite_presets[idx]["favorites"]
        return True

    def _favorite_preset_step(self, step):
        """Previous/next Favorites preset (the left/right arrows in the Favorites card)."""
        presets = getattr(self, "favorite_presets", None) or []
        if len(presets) < 2:
            return
        cur = int(getattr(self, "favorite_preset", 0) or 0) % len(presets)
        self._set_favorite_preset((cur + (1 if int(step) > 0 else -1)) % len(presets))
        self._save_favorites_state()
        name = str(presets[self.favorite_preset].get("name") or "Preset")
        self.set_status("Favorites preset: %s (%d/%d)" % (name, self.favorite_preset + 1, len(presets)))
        self._redraw_side_column()

    def _favorite_display(self, fav):
        """(title, caption) for one favorite: e.g. ("REDO", "SHIFT + UNDO") or ("UNDO", "button")."""
        kind = (fav or {}).get("type", "button")
        name = (fav or {}).get("name", "")
        if kind == "shift":
            sub = self._button_sub(name) or name
            label = (self._button_label(name) or name).replace("\n", " ")
            return str(sub), "SHIFT + " + str(label)
        label = (self._button_label(name) or name).replace("\n", " ")
        return str(label), "button"

    def _favorite_catalog(self):
        """All actions that can be put in Favorites for the current panel: [(type, name, title, caption)]."""
        avail = getattr(self, "available", None)
        out = []
        for b in getattr(self, "button_defs", []) or []:
            name = b.get("name")
            if not name or b.get("latch_default"):
                continue
            if avail and name not in avail:
                continue
            label = str(b.get("label") or "").replace("\n", " ")
            if label:
                out.append(("button", name, label, "button"))
            sub = b.get("sub")
            if sub:
                out.append(("shift", name, str(sub), "SHIFT + " + (label or name)))
        return out

    def _favorites_hit_at(self, x, y):
        hits = []
        th = getattr(self, "_fav_toggle_hit", None)
        if th:
            hits.append(th)
        hits.extend(getattr(self, "_fav_preset_hits", []) or [])
        hits.extend(getattr(self, "_fav_hits", []) or [])
        for h in hits:
            try:
                if h["x0"] <= x <= h["x1"] and h["y0"] <= y <= h["y1"]:
                    return h
            except Exception:
                continue
        return None

    def _run_favorite(self, fav):
        if not isinstance(fav, dict):
            return
        if fav.get("type") == "shift":
            self.tap_shift_button(fav.get("name"))
        else:
            self.tap_button(fav.get("name"))

    def _fav_press(self, hit):
        if hit.get("toggle"):
            self._toggle_favorites_collapsed()
            return
        if hit.get("preset_step"):
            self._favorite_preset_step(int(hit["preset_step"]))
            return
        idx = int(hit.get("index", -1))
        favs = getattr(self, "favorites", []) or []
        if not (0 <= idx < len(favs)):
            return
        fav = favs[idx]
        title, caption = self._favorite_display(fav)
        self._run_favorite(fav)
        self.set_status("Favorites: %s (%s)" % (title, caption))

    def _toggle_favorites_collapsed(self):
        """Collapse / expand the Favorites card in the side column (click its header)."""
        self.favorites_collapsed = not bool(getattr(self, "favorites_collapsed", False))
        c = load_config()
        c["favorites_collapsed"] = self.favorites_collapsed
        save_config(c)
        self.set_status("Favorites: %s (click the header to %s)" % (
            "collapsed" if self.favorites_collapsed else "expanded",
            "expand" if self.favorites_collapsed else "collapse"))
        self._redraw_side_column()

    def _redraw_side_column(self):
        """Reflow the canvas after Favorites / side-panel changes."""
        try:
            cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
            if cw > 20 and ch > 20:
                self._pending_canvas_size = (cw, ch)
                self._do_resize()
                return
        except Exception:
            pass
        try:
            self._draw_qlink_panel()
        except Exception:
            pass

    def _favorite_toggle(self, kind, name):
        """Add or remove one action from Favorites (right-click on a Shift pill). Returns True if added."""
        kind = "shift" if kind == "shift" else "button"
        name = str(name or "")
        if not name:
            return False
        favs = self.favorites
        for i, f in enumerate(favs):
            if f.get("type") == kind and f.get("name") == name:
                favs.pop(i)
                save_favorites(favs)
                self.set_status("Favorites: removed %s" % self._favorite_display({"type": kind, "name": name})[0])
                self._redraw_side_column()
                return False
        favs.append({"type": kind, "name": name})
        save_favorites(favs)
        self.set_status("Favorites: added %s" % self._favorite_display({"type": kind, "name": name})[0])
        self._redraw_side_column()
        return True

    def _favorite_remove_at(self, idx):
        favs = getattr(self, "favorites", []) or []
        if 0 <= idx < len(favs):
            fav = favs.pop(idx)
            save_favorites(favs)
            self.set_status("Favorites: removed %s" % self._favorite_display(fav)[0])
            self._redraw_side_column()

    def _favorites_add_recommended(self):
        """Append recommended actions that exist on this panel and are not in Favorites yet."""
        added = 0
        avail = getattr(self, "available", None)
        for f in RECOMMENDED_FAVORITES:
            kind, name = f.get("type"), f.get("name")
            if kind == "shift" and not self._button_sub(name):
                continue
            if kind == "button" and not self._button_label(name):
                continue
            if avail and name not in avail:
                continue
            if any(x.get("type") == kind and x.get("name") == name for x in self.favorites):
                continue
            self.favorites.append({"type": kind, "name": name})
            added += 1
        if added:
            self._save_favorites_state()
            self._redraw_side_column()
        return added

    def _draw_favorites_preset_row(self, canvas, y_row, tx, rx, psz, tags, red):
        """Quick preset switcher row inside the Favorites card: [\u25c0]  Name (i/N)  [\u25b6]."""
        presets = getattr(self, "favorite_presets", None) or []
        idx = int(getattr(self, "favorite_preset", 0) or 0)
        cy = y_row + psz * 0.85
        name = str(presets[idx].get("name") or "Preset") if 0 <= idx < len(presets) else "Preset"
        canvas.create_text(tx + psz * 1.1, cy, text="\u25c0", fill="#c9ced6",
                           font=("Segoe UI", psz, "bold"), anchor="w", tags=tags)
        canvas.create_text(rx - psz * 1.1, cy, text="\u25b6", fill="#c9ced6",
                           font=("Segoe UI", psz, "bold"), anchor="e", tags=tags)
        label = "%s  (%d/%d)" % (name, idx + 1, len(presets))
        label = self._canvas_fit_text(label, ("Segoe UI", psz, "bold"), max(30.0, (rx - tx) - psz * 5.6))
        canvas.create_text((tx + rx) / 2.0, cy, text=label, fill=red,
                           font=("Segoe UI", psz, "bold"), anchor="center", tags=tags)
        self._fav_preset_hits = [
            {"preset_step": -1, "x0": tx, "x1": tx + psz * 2.4, "y0": y_row, "y1": y_row + psz * 1.7},
            {"preset_step": 1, "x0": rx - psz * 2.4, "x1": rx, "y0": y_row, "y1": y_row + psz * 1.7}]

    def _draw_favorites_card(self, canvas, x0, y0, x1, ymax, tags, stretch=False):
        """Draw the Favorites card at the top of the side column; returns the height used (px).

        Header toggles collapsed/expanded (click it). With more than one Favorites preset the
        card shows quick left/right arrows to switch presets. Expanded shows up to 16 tiles
        when alone in the column, or up to 10 compact tiles when the Q-Link / crossfader cards
        share it; "+N more" points to the Favorites editor.
        """
        red = "#e83657"
        pw = x1 - x0
        pad = max(8.0, pw * 0.045)
        title_sz = max(10, min(18, int(round(pw * 0.068))))
        accent_w = max(2.0, pw * 0.016)
        favs_all = list(getattr(self, "favorites", []) or [])
        presets = getattr(self, "favorite_presets", None) or []
        multi = len(presets) > 1
        collapsed = bool(getattr(self, "favorites_collapsed", False))
        gap = 4.0 if not stretch else 5.0
        head_h = pad * 0.8 + title_sz * 1.9
        psz = max(8, min(title_sz - 2, int(round(pw * 0.044))))
        preset_h = (psz * 1.75 + 2.0) if multi else 0.0
        tx = x0 + pad + accent_w
        rx = x1 - pad
        head_cy = y0 + pad * 0.8 + title_sz * 0.62
        content_top = y0 + head_h + preset_h
        csz = max(6, min(9, int(round(pw * 0.030))))

        if collapsed:
            height = content_top - y0 + pad * 0.30
            canvas.create_rectangle(x0, y0, x1, y0 + height, fill="#0c0d10", outline="#2b2d33",
                                    width=1, tags=tags)
            canvas.create_rectangle(x0, y0, x0 + accent_w, y0 + height, fill=red, outline="", tags=tags)
            canvas.create_text(tx, head_cy, text="FAVORITES", fill="#f2f5fa",
                               font=("Segoe UI", title_sz, "bold"), anchor="w", tags=tags)
            canvas.create_text(rx - title_sz * 1.25, head_cy, text="%d" % len(favs_all),
                               fill="#8d96a3", font=("Segoe UI", csz, "bold"), anchor="e", tags=tags)
            canvas.create_text(rx, head_cy, text="\u25b8", fill="#f2f5fa",
                               font=("Segoe UI", title_sz, "bold"), anchor="e", tags=tags)
            self._fav_toggle_hit = {"toggle": True, "index": -1,
                                    "x0": x0, "x1": x1, "y0": y0, "y1": y0 + head_h}
            if multi:
                self._draw_favorites_preset_row(canvas, y0 + head_h, tx, rx, psz, tags, red)
            return height + gap

        if not favs_all:
            if stretch:
                height = ymax - y0
            else:
                height = min(ymax - y0, content_top - y0 + csz * 6.2 + pad * 0.5)
            canvas.create_rectangle(x0, y0, x1, y0 + height, fill="#0c0d10", outline="#2b2d33",
                                    width=1, tags=tags)
            canvas.create_rectangle(x0, y0, x0 + accent_w, y0 + height, fill=red, outline="", tags=tags)
            canvas.create_text(tx, head_cy, text="FAVORITES", fill="#f2f5fa",
                               font=("Segoe UI", title_sz, "bold"), anchor="w", tags=tags)
            canvas.create_text(rx, head_cy, text="\u25be", fill="#f2f5fa",
                               font=("Segoe UI", title_sz, "bold"), anchor="e", tags=tags)
            self._fav_toggle_hit = {"toggle": True, "index": -1,
                                    "x0": x0, "x1": x1, "y0": y0, "y1": y0 + head_h}
            if multi:
                self._draw_favorites_preset_row(canvas, y0 + head_h, tx, rx, psz, tags, red)
            canvas.create_text(tx, content_top + 2.0,
                               text="No favorites yet. Open the Favorites editor (toolbar Favorites) or right-click a "
                                    "Shift button on the panel to add buttons / Shift functions here.",
                               fill="#8d96a3", font=("Segoe UI", csz), anchor="nw",
                               width=max(40.0, rx - tx), justify="left", tags=tags)
            return height + gap

        favs = favs_all[:16 if stretch else 10]
        more = len(favs_all) - len(favs)
        rows = max(1, (len(favs) + 1) // 2)
        foot_h = (title_sz * 1.5) if more > 0 else 0.0
        avail = max(0.0, ymax - content_top - foot_h - pad)
        if stretch:
            tile_h = max(24.0, min(60.0, avail / rows - gap))
            height = ymax - y0
        else:
            tile_h = max(18.0, min(26.0, avail / rows - gap))
            height = min(ymax - y0, (content_top - y0) + rows * (tile_h + gap) + foot_h + 2.0)
        col_gap = max(5.0, pw * 0.03)
        tile_w = max(30.0, (rx - tx - col_gap) / 2.0)
        canvas.create_rectangle(x0, y0, x1, y0 + height, fill="#0c0d10", outline="#2b2d33",
                                width=1, tags=tags)
        canvas.create_rectangle(x0, y0, x0 + accent_w, y0 + height, fill=red, outline="", tags=tags)
        canvas.create_text(tx, head_cy, text="FAVORITES", fill="#f2f5fa",
                           font=("Segoe UI", title_sz, "bold"), anchor="w", tags=tags)
        canvas.create_text(rx, head_cy, text="\u25be", fill="#f2f5fa",
                           font=("Segoe UI", title_sz, "bold"), anchor="e", tags=tags)
        self._fav_toggle_hit = {"toggle": True, "index": -1,
                                "x0": x0, "x1": x1, "y0": y0, "y1": y0 + head_h}
        if multi:
            self._draw_favorites_preset_row(canvas, y0 + head_h, tx, rx, psz, tags, red)
        tsz = max(7, min(10, int(round(pw * 0.034))))
        for i, fav in enumerate(favs):
            r, c = divmod(i, 2)
            bx0 = tx + c * (tile_w + col_gap)
            bx1 = bx0 + tile_w
            by0 = content_top + r * (tile_h + gap)
            by1 = by0 + tile_h
            title, caption = self._favorite_display(fav)
            is_shift = fav.get("type") == "shift"
            canvas.create_rectangle(bx0, by0, bx1, by1, fill="#17191d", outline="#3b3f48",
                                    width=1, tags=tags)
            t = self._canvas_fit_text(str(title).upper(), ("Segoe UI", tsz, "bold"), tile_w - 6)
            canvas.create_text((bx0 + bx1) / 2.0, by0 + tile_h * 0.36, text=t,
                               fill=("#ff6a6a" if is_shift else "#f2f2f4"),
                               font=("Segoe UI", tsz, "bold"), anchor="center", tags=tags)
            cap = self._canvas_fit_text(str(caption).upper(), ("Segoe UI", csz), tile_w - 6)
            canvas.create_text((bx0 + bx1) / 2.0, by0 + tile_h * 0.74, text=cap,
                               fill="#8d96a3", font=("Segoe UI", csz), anchor="center", tags=tags)
            self._fav_hits.append({
                "index": i, "x0": bx0, "x1": bx1, "y0": by0, "y1": by1,
                "type": fav.get("type"), "name": fav.get("name")})
        if more > 0:
            canvas.create_text(tx, y0 + height - pad * 0.35,
                               text="+%d more \u00b7 Edit Favorites" % more, fill="#6a7684",
                               font=("Segoe UI", csz), anchor="sw", tags=tags)
        return height + gap

    # ------------------------------------------------------ Q-Link panel
    def _qlink_panel_rows(self, mode=None):
        """Rows for the optional virtual Q-Link side panel (bank: 4 rows, all: 4 bank groups)."""
        mode = mode or getattr(self, "qlink_panel", "off")
        vals = {}
        for i, v in enumerate(getattr(self, "qlink_values", []) or []):
            if not isinstance(v, dict):
                continue
            try:
                vals[int(v.get("index", i))] = v
            except (TypeError, ValueError):
                continue

        def rows_for(bank):
            base = (bank - 1) * 4
            rows = []
            for n in range(4):
                q = vals.get(base + n, {})
                try:
                    pos = int(q.get("position", 0) or 0)
                except (TypeError, ValueError):
                    pos = 0
                rows.append({"label": "Q-Link %d" % (n + 1),
                             "target": str(q.get("target") or "\u2014"),
                             "value": str(q.get("value") or ""),
                             "position": max(0, min(127, pos))})
            return rows

        if mode == "bank":
            bank = max(1, min(4, int(getattr(self, "qlink_bank", 1) or 1)))
            return rows_for(bank)
        if mode == "all":
            return [{"bank": b, "rows": rows_for(b)} for b in range(1, 5)]
        return []

    def _qlink_panel_hit_at(self, x, y):
        """The side-panel Q-Link row under canvas point (x, y), or None."""
        for h in getattr(self, "_qlink_hits", []) or []:
            try:
                if h["x0"] <= x <= h["x1"] and h["y0"] <= y <= h["y1"]:
                    return h
            except Exception:
                continue
        return None

    def _qlink_actual_position(self, idx):
        for row in getattr(self, "qlink_values", []) or []:
            if not isinstance(row, dict):
                continue
            try:
                if int(row.get("index", -1)) == int(idx):
                    return max(0, min(127, int(row.get("position", 0) or 0)))
            except (TypeError, ValueError):
                continue
        return None

    def _qlink_display_pos(self, idx, actual):
        prev = getattr(self, "_qlink_preview", None) or {}
        if idx in prev:
            try:
                return max(0.0, min(127.0, float(prev[idx])))
            except (TypeError, ValueError):
                pass
        return actual

    def _qlink_sync_preview_from_actual(self, idx, pos):
        """Feed helper-reported position into the drag preview and scale estimate."""
        try:
            idx = int(idx)
            pos = max(0, min(127, int(pos)))
        except (TypeError, ValueError):
            return
        preview = getattr(self, "_qlink_preview", None)
        if preview is None:
            preview = self._qlink_preview = {}
        sent = getattr(self, "_qlink_sent", None)
        if sent is None:
            sent = self._qlink_sent = {}
        scales = getattr(self, "_qlink_scale", None)
        if scales is None:
            scales = self._qlink_scale = {}
        last = getattr(self, "_qlink_last_actual", None)
        if last is None:
            last = self._qlink_last_actual = {}
        d = sent.get(idx, 0)
        prev_actual = last.get(idx)
        if d and prev_actual is not None:
            dp = pos - prev_actual
            if dp != 0:
                sc = dp / float(d)
                if 0.2 <= abs(sc) <= 4.0:
                    old_sc = scales.get(idx, 1.0)
                    scales[idx] = max(0.2, min(4.0, 0.5 * old_sc + 0.5 * sc))
            elif abs(d) >= 2:
                scales[idx] = max(0.25, scales.get(idx, 1.0) * 0.6)
        sent[idx] = 0
        last[idx] = pos
        drag = getattr(self, "_qlink_drag", None)
        if drag is not None and int(drag.get("index", -1)) == idx:
            pv = preview.get(idx)
            if pv is None or abs(float(pv) - float(pos)) > 3.0:
                preview[idx] = pos
            # otherwise keep the smooth preview led by the drag; it is reconciled
            # when the gesture ends or diverges by more than a few steps
        else:
            preview.pop(idx, None)

    def _qlink_panel_press(self, hit, y):
        idx = int(hit["index"])
        self._drag = "qlink_panel"
        self._qlink_drag = {"index": idx, "last_y": float(y), "accum": 0.0}
        actual = self._qlink_actual_position(idx)
        if actual is not None:
            self._qlink_preview[idx] = actual
            self._qlink_last_actual[idx] = actual
        self._qlink_sent[idx] = 0
        self._xfader_last_click = 0.0
        self.qlink_op(("panel_touch", idx))
        tgt = str(hit.get("target") or "\u2014")
        self.set_status("Q-Link %d (%s): hold and drag up/down" % (idx + 1, tgt))
        try:
            self.canvas.configure(cursor="hand2")
        except Exception:
            pass

    def _qlink_panel_turn(self, idx, delta):
        """Twist one Q-Link from the side panel via mvcQlinks.lua (all 16 slots)."""
        if not delta:
            return
        idx, delta = int(idx), int(delta)
        if idx < 0 or idx >= 16:
            return
        # Move the ring immediately for a responsive drag, using a per-Q-Link scale
        # learned from the helper's real positions (Twist position steps vary by target).
        preview = getattr(self, "_qlink_preview", None)
        if preview is None:
            preview = self._qlink_preview = {}
        scales = getattr(self, "_qlink_scale", None)
        if scales is None:
            scales = self._qlink_scale = {}
        sent = getattr(self, "_qlink_sent", None)
        if sent is None:
            sent = self._qlink_sent = {}
        actual = self._qlink_actual_position(idx)
        cur = preview.get(idx, actual if actual is not None else 0)
        scale = scales.get(idx, 1.0) or 1.0
        try:
            preview[idx] = max(0.0, min(127.0, float(cur) + float(delta) * float(scale)))
        except (TypeError, ValueError):
            pass
        sent[idx] = sent.get(idx, 0) + delta
        try:
            self._draw_qlink_panel()
        except Exception:
            pass
        self.qlink_op(("panel_twist", idx, delta))
        self.set_status("Q-Link %d: %s%d  (hold and drag up/down)" % (
            idx + 1, "+" if delta > 0 else "", delta))

    def _canvas_fit_text(self, text, font, max_width):
        text = str(text or "")
        try:
            f = tkfont.Font(font=font)
            if f.measure(text) <= max_width:
                return text
            ell = "\u2026"
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if f.measure(text[:mid].rstrip() + ell) <= max_width:
                    lo = mid
                else:
                    hi = mid - 1
            return (text[:lo].rstrip() + ell) if lo else ell
        except Exception:
            return text[:max(1, int(max_width / 7))]

    def _draw_qlink_ring(self, canvas, cx, cy, r, value, tags):
        """A small circular Q-Link gauge like the MPC's Q-Link panel (red arc on a dark ring)."""
        r = max(3.0, float(r))
        width = max(2.0, r * 0.20)
        canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#16171a",
                           outline="#30333a", width=width, tags=tags)
        frac = max(0.0, min(1.0, float(value) / 127.0))
        if frac > 0.0:
            canvas.create_arc(cx - r, cy - r, cx + r, cy + r, start=225, extent=-270.0 * frac,
                              style=tk.ARC, outline="#e83657", width=width, tags=tags)

    def _draw_xfader_card(self, canvas, x0, y0, x1, y1, tags, standalone=False, draw_bg=True):
        """A side-column A/B crossfader styled after the MPC's Project Crossfader screen.

        A box (left), black track line, tall white handle, B box (right); the side the
        crossfader leans to is filled light like the MPC screen's selected side.
        """
        red = "#e83657"
        pad = max(8.0, (x1 - x0) * 0.045)
        accent_w = max(2.0, (x1 - x0) * 0.016)
        tx = x0 + pad + (accent_w if standalone else 0.0)
        rx = x1 - pad
        title_sz = max(8, min(12, int(round((x1 - x0) * 0.040))))
        small_sz = max(7, min(10, int(round((x1 - x0) * 0.032))))
        value_sz = max(8, min(12, int(round((x1 - x0) * 0.042))))
        if draw_bg:
            canvas.create_rectangle(x0, y0, x1, y1, fill="#17181c", outline="", tags=tags)
        if not standalone:
            canvas.create_line(tx, y0, rx, y0, fill="#26282d", tags=tags)
        top = y0 + (pad * 0.55 if not standalone else pad * 0.75)
        try:
            val = int(getattr(self, "xfader_value", 64))
        except (TypeError, ValueError):
            val = 64
        val = max(0, min(127, val))
        active_side = "A" if val <= 63 else "B"
        title = "CROSSFADER 1: SIDE %s" % active_side
        avail_title = max(40.0, rx - tx - value_sz * 2.2)
        fit = getattr(self, "_canvas_fit_text", None)
        if fit:
            title = fit(title, ("Segoe UI", title_sz, "bold"), avail_title)
        canvas.create_text(tx, top, text=title, fill=red,
                           font=("Segoe UI", title_sz, "bold"), anchor="nw", tags=tags)
        canvas.create_text(rx, top, text="%d" % val, fill="#f2f2f4",
                           font=("Segoe UI", value_sz, "bold"), anchor="ne", tags=tags)
        usable = max(40.0, rx - tx)
        box_w = max(20.0, min(66.0, usable * (0.20 if standalone else 0.195)))
        if standalone:
            mid_y = y0 + (y1 - y0) * 0.52
        else:
            mid_y = y0 + (y1 - y0) * 0.64
        box_h = box_w * 1.02
        ax0, ax1 = tx, min(tx + box_w, rx - 20.0)
        bx1, bx0 = rx, max(rx - box_w, ax1 + 20.0)
        span = max(1.0, bx0 - ax1)
        gap = span * (0.21 if standalone else 0.19)
        track_x0 = ax1 + gap
        track_x1 = bx0 - gap
        if track_x1 <= track_x0:
            track_x0, track_x1 = ax1, bx0
        ty0, ty1 = mid_y - box_h / 2.0, mid_y + box_h / 2.0
        for side, bx_0, bx_1, active in (("A", ax0, ax1, active_side == "A"),
                                         ("B", bx0, bx1, active_side == "B")):
            canvas.create_rectangle(bx_0, ty0, bx_1, ty1,
                                    fill=("#c7cde1" if active else "#17191d"),
                                    outline=("#c7cde1" if active else "#4a4e56"),
                                    width=1, tags=tags)
            canvas.create_text((bx_0 + bx_1) / 2.0, mid_y, text=side,
                               fill=("#181a20" if active else "#8a8f99"),
                               font=("Segoe UI", max(8, small_sz), "bold"), tags=tags)
        canvas.create_line(track_x0, mid_y, track_x1, mid_y, fill="#000000",
                           width=max(2.0, box_h * 0.08), tags=tags)
        frac = val / 127.0
        fx = track_x0 + (track_x1 - track_x0) * frac
        hw = max(1.5, min(3.2, box_w * 0.065))
        hh = box_h * 1.52
        canvas.create_rectangle(fx - hw, mid_y - hh / 2.0, fx + hw, mid_y + hh / 2.0,
                                fill="#f4f4f6", outline="", tags=tags + ("xfader_handle",))
        self._xfader_hit = {"x0": x0, "y0": y0, "x1": x1, "y1": y1,
                            "track_x0": track_x0, "track_x1": track_x1}
        if standalone:
            canvas.create_text(tx, y1 - pad * 0.55,
                               text="Project Crossfader 1  \u00b7  drag A \u2194 B",
                               fill="#6a7684", font=("Segoe UI", small_sz),
                               anchor="sw", tags=tags)

    def _draw_qlink_panel(self):
        """Draw the optional side column: Q-Link panel and/or Project A/B crossfader card.

        The bank layout mirrors the MPC's own Q-Link panel: four circular value gauges with the
        target name and value string under each. The all-16 layout groups them by bank with small
        gauges. When the optional A/B crossfader is on, a card styled after the MPC's Project
        Crossfader screen sits at the bottom of the column (or fills it when Q-Link is off).
        """
        canvas = getattr(self, "canvas", None)
        if canvas is None:
            return
        self._qlink_hits = []
        self._fav_hits = []
        self._fav_toggle_hit = None
        self._fav_preset_hits = []
        try:
            canvas.delete("qlink_panel")
        except Exception:
            return
        self._xfader_hit = None
        mode = getattr(self, "qlink_panel", "off")
        xf = bool(getattr(self, "xfader_panel", False))
        fav = bool(getattr(self, "favorites_panel", False))
        qon = mode in ("bank", "all")
        rect = getattr(self, "_qlink_side_rect", None)
        if (not qon and not xf and not fav) or not rect:
            return
        red = "#e83657"
        try:
            x0, y0, pw, ph = [float(v) for v in rect]
            x1, y1 = x0 + pw, y0 + ph
            if pw < 40 or ph < 60:
                return
            tags = ("qlink_panel",)
            pad = max(8.0, pw * 0.045)
            title_sz = max(10, min(18, int(round(pw * 0.068))))
            head_sz = max(8, min(12, int(round(pw * 0.040))))
            row_sz = max(8, min(11, int(round(pw * 0.036))))
            small_sz = max(7, min(10, int(round(pw * 0.032))))
            value_sz = max(9, min(13, int(round(pw * 0.054))))
            accent_w = max(2.0, pw * 0.016)
            bank = max(1, min(4, int(getattr(self, "qlink_bank", 1) or 1)))
            tx = x0 + pad + accent_w
            rx = x1 - pad
            if fav:
                fh = self._draw_favorites_card(canvas, x0, y0, x1, y1, tags,
                                               stretch=(not qon and not xf))
                if not qon and not xf:
                    try:
                        canvas.tag_raise("qlink_panel")
                    except Exception:
                        pass
                    if getattr(self, "_screen_notice", None):
                        try:
                            canvas.tag_raise("screen_notice")
                        except Exception:
                            pass
                    return
                y0 = min(y1 - 80.0, y0 + fh)
            if mode in ("bank", "all"):
                gap = max(6.0, ph * 0.012) if xf else 0.0
                xf_h = 0.0
                if xf:
                    xf_h = max(92.0, min(145.0, ph * 0.24))
                    if ph - xf_h - gap < 140:
                        xf_h = max(70.0, ph * 0.30)
                y1_q = y1 - (xf_h + gap if xf else 0.0)
                canvas.create_rectangle(x0, y0, x1, y1, fill="#0c0d10", outline="#2b2d33",
                                        width=1, tags=tags)
                canvas.create_rectangle(x0, y0, x0 + accent_w, y1, fill=red,
                                        outline="", tags=tags)
                canvas.create_text(tx, y0 + pad * 0.8, text="Q-LINK", fill="#f2f5fa",
                                   font=("Segoe UI", title_sz, "bold"), anchor="nw", tags=tags)
                dots_r = max(2.5, min(5.0, pw * 0.016))
                dot_x = rx - dots_r
                dot_y = y0 + pad * 0.8 + title_sz * 0.55
                for b in (4, 3, 2, 1):
                    if mode == "bank" and b == bank:
                        col = red
                    elif mode == "all":
                        col = "#7a2535"
                    else:
                        col = "#30333a"
                    canvas.create_oval(dot_x - dots_r, dot_y - dots_r, dot_x + dots_r, dot_y + dots_r,
                                       fill=col, outline="", tags=tags)
                    dot_x -= dots_r * 2.6
                header_y = y0 + pad * 0.8 + title_sz * 1.9
                canvas.create_line(x0 + pad, header_y, x1 - pad, header_y, fill="#26282d", tags=tags)
                has_data = bool(getattr(self, "qlink_values", []))
                if not has_data:
                    canvas.create_text((x0 + x1) / 2.0, (y0 + y1_q) / 2.0,
                                       text="Waiting for Q-Link helper...\nInstall it in Settings > Q-Link panel, then reload scripts.",
                                       fill=DIM, font=("Segoe UI", small_sz), width=max(60, int(pw - 2 * pad)),
                                       justify="center", anchor="center", tags=tags)
                elif mode == "bank":
                    body_top = header_y + pad * 0.4
                    avail = y1_q - body_top - pad * 0.6
                    row_h = avail / 4.0
                    cx = (x0 + x1) / 2.0
                    ring_r = max(10.0, min(pw * 0.21, row_h * 0.27))
                    for n, row in enumerate(self._qlink_panel_rows("bank")):
                        qidx = (bank - 1) * 4 + n
                        shown_pos = self._qlink_display_pos(qidx, row["position"])
                        cy = body_top + n * row_h + ring_r + 2.0
                        self._draw_qlink_ring(canvas, cx, cy, ring_r, shown_pos, tags)
                        ty = cy + ring_r + 5.0
                        tgt = self._canvas_fit_text(row["target"].upper(), ("Segoe UI", small_sz), pw - 2 * pad)
                        canvas.create_text(cx, ty, text=tgt, fill="#b9bcc2",
                                           font=("Segoe UI", small_sz), anchor="n", tags=tags)
                        val = self._canvas_fit_text(row["value"], ("Segoe UI", value_sz), pw - 2 * pad)
                        canvas.create_text(cx, ty + small_sz * 1.9, text=val, fill="#f2f2f4",
                                           font=("Segoe UI", value_sz), anchor="n", tags=tags)
                        self._qlink_hits.append({
                            "index": qidx, "x0": tx, "x1": rx,
                            "y0": body_top + n * row_h, "y1": body_top + (n + 1) * row_h,
                            "cx": cx, "cy": cy, "r": ring_r, "target": row["target"]})
                    canvas.create_text(tx, y1_q - pad * 0.45, text="BANK %d  \u00b7  MPC Q-Link state" % bank,
                                       fill="#6a7684", font=("Segoe UI", small_sz), anchor="sw", tags=tags)
                else:
                    # All 16 Q-Links: two columns of 8 compact knobs (banks 1-2 left, 3-4 right).
                    body_top = header_y + pad * 0.35
                    avail = max(80.0, y1_q - body_top - pad * 0.35)
                    head_font = ("Segoe UI", head_sz, "bold")
                    cell_sz = max(7, min(9, int(round(pw * 0.028))))
                    tgt_font = ("Segoe UI", cell_sz, "bold")
                    val_font = ("Segoe UI", cell_sz)
                    col_gap = max(6.0, pw * 0.035)
                    col_w = max(30.0, (rx - tx - col_gap) / 2.0)
                    head_h = max(13.0, min(19.0, avail * 0.042))
                    row_h = max(16.0, (avail - head_h * 2.0) / 8.0)
                    groups = self._qlink_panel_rows("all")
                    for col in (0, 1):
                        cx0 = tx + col * (col_w + col_gap)
                        cx1 = cx0 + col_w
                        ring_r = max(6.0, min(col_w * 0.20, row_h * 0.31))
                        ring_x = cx0 + ring_r + 1.0
                        text_x = cx0 + ring_r * 2.0 + 6.0
                        text_w = max(20.0, cx1 - text_x)
                        y = body_top
                        for bi in (0, 1):
                            grp = groups[col * 2 + bi]
                            canvas.create_text(cx0, y + head_h * 0.55, text="BANK %d" % grp["bank"],
                                               fill=red, font=head_font, anchor="w", tags=tags)
                            y += head_h
                            for n, row in enumerate(grp["rows"]):
                                qidx = (grp["bank"] - 1) * 4 + n
                                shown_pos = self._qlink_display_pos(qidx, row["position"])
                                cy = y + row_h * 0.5
                                self._draw_qlink_ring(canvas, ring_x, cy, ring_r,
                                                      shown_pos, tags)
                                has_val = bool(row["value"])
                                tgt = row["target"].upper() or "\u2014"
                                canvas.create_text(text_x, y + 2.0, text=tgt, fill="#d7d9de",
                                                   font=tgt_font, anchor="nw", width=text_w,
                                                   justify="left", tags=tags)
                                if has_val:
                                    canvas.create_text(text_x, y + row_h - 2.0,
                                                       text=row["value"], fill="#f2f2f4",
                                                       font=val_font, anchor="sw", width=text_w,
                                                       justify="left", tags=tags)
                                self._qlink_hits.append({
                                    "index": qidx,
                                    "x0": cx0, "x1": cx1, "y0": y, "y1": y + row_h,
                                    "cx": ring_x, "cy": cy, "r": ring_r,
                                    "target": row["target"]})
                                y += row_h
                    canvas.create_line(tx + col_w + col_gap / 2.0, body_top + 1.0,
                                       tx + col_w + col_gap / 2.0, body_top + avail - 1.0,
                                       fill="#1c1f24", tags=tags)
                if xf:
                    self._draw_xfader_card(canvas, x0, y1_q + gap, x1, y1, tags, standalone=False)
            elif xf:
                canvas.create_rectangle(x0, y0, x1, y1, fill="#17181c", outline="#2b2d33",
                                        width=1, tags=tags)
                canvas.create_rectangle(x0, y0, x0 + accent_w, y1, fill=red,
                                        outline="", tags=tags)
                self._draw_xfader_card(canvas, x0, y0, x1, y1, tags, standalone=True, draw_bg=False)
            try:
                canvas.tag_raise("qlink_panel")
            except Exception:
                pass
            if getattr(self, "_screen_notice", None):
                try:
                    canvas.tag_raise("screen_notice")
                except Exception:
                    pass
        except Exception:
            pass

    def _xfader_hit_at(self, x, y):
        g = getattr(self, "_xfader_hit", None)
        if not g:
            return False
        try:
            return g["x0"] <= x <= g["x1"] and g["y0"] <= y <= g["y1"]
        except Exception:
            return False

    def _xfader_set_from_x(self, x, force=False):
        g = getattr(self, "_xfader_hit", None)
        if not g:
            return
        t0, t1 = g.get("track_x0", 0.0), g.get("track_x1", 0.0)
        if t1 <= t0:
            return
        frac = max(0.0, min(1.0, (float(x) - t0) / (t1 - t0)))
        self._xfader_set(int(round(frac * 127.0)), force=force)

    def _xfader_press(self, kind, apply):
        """Crossfader press (side card or MPC screen widget); a double-press resets to centre."""
        now = time.monotonic()
        prev_t = getattr(self, "_xfader_last_click", 0.0)
        prev_kind = getattr(self, "_xfader_last_click_kind", None)
        self._drag = "xfader_card" if kind == "card" else "xfader_screen"
        if kind == prev_kind and 0.0 <= now - prev_t <= 0.45:
            self._xfader_last_click = 0.0
            self._xfader_last_click_kind = None
            self._xfader_set(64, force=True)
            return
        self._xfader_last_click = now
        self._xfader_last_click_kind = kind
        apply()

    def _screen_xfader_value(self, bx, by):
        """Value 0-127 when (bx, by) is on the MPC screen's Project Crossfader A/B widget.

        Active whenever the current MPC screen frame is the Q-Link Edit > Crossfader page
        (its A/B boxes and slider are detected in the frame). The drag region covers the A
        box, the track and the B box.
        """
        sx, sy, sw, sh = getattr(self, "screen_rect", (0.0, 0.0, 0.0, 0.0))
        if sw <= 0 or sh <= 0:
            return None
        if not (sx <= bx <= sx + sw and sy <= by <= sy + sh):
            return None
        if not detect_crossfader_screen(getattr(self, "_last_frame_pil", None)):
            return None
        x = (bx - sx) / sw * 1280.0
        y = (by - sy) / sh * 800.0
        if not (40.0 <= x <= 470.0 and 335.0 <= y <= 480.0):
            return None
        frac = max(0.0, min(1.0, (x - 180.0) / 152.0))
        return int(round(frac * 127.0))

    def _xfader_set(self, value, force=False):
        try:
            v = max(0, min(127, int(round(float(value)))))
        except (TypeError, ValueError):
            return
        if v == getattr(self, "xfader_value", None) and not force:
            return
        self.xfader_value = v
        self._xfader_sent_at = time.monotonic()
        self._draw_qlink_panel()
        self.set_status("Project A/B: %d" % v)
        self._schedule_xfader_save()
        self._xfader_queue_send(v)

    def _sync_xfader_from_frame(self, im):
        """Follow the MPC Crossfader page's own handle when it changes elsewhere."""
        if getattr(self, "_drag", None) in ("xfader_card", "xfader_screen"):
            return
        if time.monotonic() - getattr(self, "_xfader_sent_at", 0.0) < 0.35:
            return
        val = read_crossfader_screen_value(im)
        if val is None or val == getattr(self, "xfader_value", None):
            return
        self.xfader_value = val
        self._draw_qlink_panel()
        self._schedule_xfader_save()

    def _schedule_xfader_save(self):
        root = getattr(self, "root", None)
        after = getattr(root, "after", None)
        if after is None or getattr(self, "_closing", False):
            return
        try:
            if getattr(self, "_xfader_save_job", None) is not None:
                root.after_cancel(self._xfader_save_job)
            self._xfader_save_job = root.after(700, self._save_xfader_config)
        except Exception:
            self._xfader_save_job = None

    def _save_xfader_config(self):
        self._xfader_save_job = None
        try:
            c = load_config()
            c["xfader_value"] = int(getattr(self, "xfader_value", 64))
            save_config(c)
        except Exception:
            pass

    def _xfader_queue_send(self, value):
        self._xfader_pending = int(value)
        if getattr(self, "_xfader_sending", False):
            return
        self._xfader_sending = True
        self.submit(self._xfader_send_worker, self._xfader_sent)

    def _xfader_send_worker(self):
        last = None
        while not getattr(self, "_closing", False):
            v = getattr(self, "_xfader_pending", None)
            if v is None:
                break
            self._xfader_pending = None
            self.conn.mcp_call("send_midi", {"type": "cc", "channel": XFADER_CHANNEL,
                                             "controller": XFADER_CC, "value": int(v)}, timeout=4.0)
            last = v
        return last

    def _xfader_sent(self, res, err):
        self._xfader_sending = False
        if err is not None and not getattr(self, "_closing", False):
            self.set_status("Project A/B: %s" % err, error=True)
        if getattr(self, "_xfader_pending", None) is not None and not getattr(self, "_closing", False):
            self._xfader_sending = True
            self.submit(self._xfader_send_worker, self._xfader_sent)

    def _restart_qlink_panel_stream(self):
        proc = getattr(self, "_qlink_proc", None)
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        if getattr(self, "qlink_panel", "off") == "off":
            self.qlink_values = []
        # The side panel changes the canvas layout (panel + side column), so reflow it.
        try:
            cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
            if cw > 20 and ch > 20:
                self._pending_canvas_size = (cw, ch)
                self._do_resize()
                return
        except Exception:
            pass
        self._draw_qlink_panel()

    def _apply_qlink_values(self, vals):
        self.qlink_values = vals
        for row in vals or []:
            if isinstance(row, dict):
                try:
                    self._qlink_sync_preview_from_actual(row.get("index"), row.get("position", 0))
                except Exception:
                    pass
        self._draw_qlink_panel()

    def _apply_qlink_one(self, one):
        """Patch one Q-Link from an MVC_QLINK_ONE line and repaint the side panel."""
        if not isinstance(one, dict):
            return
        try:
            idx = int(one.get("index"))
        except (TypeError, ValueError):
            return
        vals = getattr(self, "qlink_values", None) or []
        found = False
        for row in vals:
            if not isinstance(row, dict):
                continue
            try:
                if int(row.get("index", -1)) != idx:
                    continue
            except (TypeError, ValueError):
                continue
            row.update(one)
            found = True
            break
        if not found:
            if not vals:
                return
            vals.append(dict(one))
        try:
            self._qlink_sync_preview_from_actual(idx, one.get("position", 0))
        except Exception:
            pass
        self._draw_qlink_panel()

    def _qlink_panel_loop(self):
        while not self._closing:
            if getattr(self, "qlink_panel", "off") == "off":
                time.sleep(0.5)
                continue
            proc = None
            try:
                target = "%s@%s" % (getattr(self.conn, "user", "root"), self.conn.host)
                proc = subprocess.Popen(
                    ["ssh", *SSH_OPTS, target, "journalctl -u acvs -n 0 -f -o cat"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace",
                    creationflags=_no_window())
                self._qlink_proc = proc
                for line in proc.stdout:
                    if self._closing or getattr(self, "qlink_panel", "off") == "off":
                        break
                    one = parse_qlink_panel_one_line(line)
                    if one is not None:
                        self.post(lambda one=one: self._apply_qlink_one(one))
                        continue
                    vals = parse_qlink_panel_line(line)
                    if vals is not None:
                        self.post(lambda vals=vals: self._apply_qlink_values(vals))
            except Exception:
                pass
            finally:
                if proc is not None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        pass
                if getattr(self, "_qlink_proc", None) is proc:
                    self._qlink_proc = None
            if not self._closing and getattr(self, "qlink_panel", "off") != "off":
                time.sleep(1.0)

    def install_qlink_helper(self):
        self.set_status("Installing Q-Link helper on the MPC...")

        def done(res, err):
            if err is not None:
                self.set_status("Q-Link helper: %s" % err, error=True)
            else:
                self.set_status(res)
                self._draw_qlink_panel()
        self.submit(self._install_qlink_helper_worker, done)

    def _install_qlink_helper_worker(self):
        host = self.conn.host
        user = getattr(self.conn, "user", "root")
        ini = build_mvc_qlinks_ini()
        try:
            with open(_res("mvcQlinks.lua"), encoding="utf-8") as f:
                lua = f.read()
        except Exception as e:
            raise RuntimeError("mvcQlinks.lua is missing: %s" % e)
        target = "%s@%s" % (user, host)
        base = QLINK_HELPER_DIR

        def ssh(cmd, data=None, timeout=20):
            r = subprocess.run(["ssh", *SSH_OPTS, target, cmd], input=data,
                               capture_output=True, timeout=timeout, creationflags=_no_window())
            if r.returncode:
                msg = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()
                raise RuntimeError(msg or "ssh command failed")
            return (r.stdout or b"").decode("utf-8", "replace")

        clients = ssh("cat /proc/asound/seq/clients 2>/dev/null || true", timeout=15)
        if clients and ("MPC Remote Out" not in clients or "MPC Remote In" not in clients):
            raise RuntimeError("The MPC Remote add-in MIDI ports are not present on the MPC. "
                               "Start the app connection (which loads the add-in), then install the helper again.")
        ssh("mkdir -p '%s'" % base, timeout=15)
        for name, text in (("mvcQlinks.lua", lua), ("mvcQlinks.ini", ini)):
            ssh("cat > '%s/%s.new'" % (base, name), data=text.encode("utf-8"))
        ssh("cd '%s' && mv -f mvcQlinks.lua.new mvcQlinks.lua && mv -f mvcQlinks.ini.new mvcQlinks.ini" % base,
            timeout=15)
        settings = ssh("cat /data/Settings/MPC/MPC.settings 2>/dev/null || true", timeout=15)
        off = []
        if 'name="Enhancements.Enabled" val="0"' in settings:
            off.append("Enable Enhancements")
        if 'name="Enhancements.UnverifiedControllerScripts" val="0"' in settings:
            off.append("Unverified Controller Scripts")
        if off:
            return ("Q-Link helper installed on the MPC, but switch on %s in Preferences > Enhancements "
                    "(and reload scripts) to load it." % " and ".join(off))
        return ("Q-Link helper installed on the MPC. Toggle Preferences > Enhancements > "
                "Unverified Controller Scripts off/on (or restart the MPC) to load it.")

    def set_screen_fast(self, enabled):
        if getattr(self, "rs", None) is not None:
            self.set_status("Fast screen applies to the add-in stream only (Remote Screen is active)")
            return
        enabled = bool(enabled)
        if enabled == getattr(self, "screen_fast", False):
            return
        self.screen_fast = enabled
        c = load_config()
        c["screen_fast"] = enabled
        save_config(c)
        self._screen_gen = getattr(self, "_screen_gen", 0) + 1
        self._set_screen_notice("Switching screen stream...", "", error=False)
        self._close_screen_stream()
        self._sync_big_screen_button()
        self.set_status("Live screen: %s" % ("fast 640x400" if enabled else "full 1280x800"))

    def set_screen_fps(self, cap):
        """Cap the fps requested from the add-in /stream (0 = mode default: 30 fast / 8 full).

        Saves screen_fps to config.json and restarts the add-in stream immediately when it
        changed. Remote Screen ignores the cap (the MPC's own sharing decides the rate).
        """
        try:
            cap = int(round(float(cap)))
        except (TypeError, ValueError):
            return
        cap = max(0, min(60, cap))
        old = int(getattr(self, "screen_fps", 0) or 0)
        self.screen_fps = cap
        c = load_config()
        c["screen_fps"] = cap
        save_config(c)
        if cap == old:
            return
        if getattr(self, "rs", None) is not None:
            self.set_status("Screen fps cap: %s (add-in stream only; Remote Screen is active)"
                            % ("default" if cap == 0 else "%d fps" % cap))
            return
        self._screen_gen = getattr(self, "_screen_gen", 0) + 1
        self._set_screen_notice("Switching screen stream...", "", error=False)
        self._close_screen_stream()
        self.set_status("Screen fps cap: %s" % ("default" if cap == 0 else "%d fps" % cap))

    def _screen_loop(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        reported = False
        while not self._closing:
            port = self.conn.local_port
            if not port:
                time.sleep(0.3)
                continue
            gen = getattr(self, "_screen_gen", 0)
            half, fps = self._screen_stream_params()
            host = self.conn.host if getattr(self.conn, "direct", False) else "127.0.0.1"
            url = "http://%s:%d/stream?half=%d&fps=%d" % (host, port, half, fps)
            resp = None
            try:
                # No read timeout: /stream intentionally sends nothing while the screen is unchanged.
                resp = opener.open(url, timeout=None)
                self._screen_resp = resp
                if gen != getattr(self, "_screen_gen", 0):
                    raise EOFError("screen mode changed")
                reported = False
                with resp:
                    while not self._closing:
                        line = resp.readline()
                        if not line:
                            raise EOFError("screen stream closed")
                        if gen != getattr(self, "_screen_gen", 0):
                            raise EOFError("screen mode changed")
                        if not line.lower().startswith(b"content-length:"):
                            continue
                        try:
                            length = int(line.split(b":", 1)[1].strip())
                        except Exception:
                            continue
                        while True:
                            l2 = resp.readline()
                            if not l2:
                                raise EOFError("screen stream ended")
                            if l2.lower().startswith(b"content-length:"):
                                try:
                                    length = int(l2.split(b":", 1)[1].strip())
                                except Exception:
                                    pass
                            if l2 in (b"\r\n", b"\n"):
                                break
                        data = resp.read(length)
                        if len(data) != length:
                            raise EOFError("short screen frame")
                        if gen != getattr(self, "_screen_gen", 0):
                            raise EOFError("screen mode changed")
                        self._accept_screen_frame(data)
            except Exception as e:
                if self._closing:
                    break
                if gen != getattr(self, "_screen_gen", 0):
                    if resp is not None:
                        try:
                            resp.close()
                        except Exception:
                            pass
                    if self._screen_resp is resp:
                        self._screen_resp = None
                    continue
                if not reported:
                    reported = True
                    title, detail = screen_stream_error_notice(e)
                    self.post(lambda e=e: self.set_status("Screen stream: %s (retrying)" % e, error=True))
                    self.post(lambda title=title, detail=detail: self._set_screen_notice(
                        title, detail, error=True))
                time.sleep(1.0)
            finally:
                if resp is not None and self._screen_resp is resp:
                    self._screen_resp = None

    def _accept_screen_frame(self, data):
        if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 24:
            return
        try:
            w, h = struct.unpack(">II", data[16:24])
        except Exception:
            return
        if (w, h) not in ((1280, 800), (640, 400)):
            return
        self._latest_frame_data = data
        self._screen_recv_ts = time.perf_counter()
        with self._obs_cond:
            self._obs_seq += 1
            self._obs_png = data
            self._obs_cond.notify_all()
        self.post(self._apply_latest_frame)

    def _obs_wait(self, last_seq, timeout=1.0):
        """Wait for a newer screen frame for an OBS stream client; returns (seq, png or None)."""
        with self._obs_cond:
            if self._obs_seq == last_seq and not self._closing:
                self._obs_cond.wait(timeout)
            if self._closing:
                return last_seq, None
            return self._obs_seq, self._obs_png

    def _obs_controller_jpeg(self):
        """Capture the whole app window (panel + live screen + any trail) as JPEG for OBS."""
        if not HAVE_PIL or os.name != "nt":
            return None
        with self._obs_capture_lock:
            try:
                if not self._top_hwnd:
                    h = self.root.winfo_id()
                    parent = ctypes.windll.user32.GetParent(h)
                    self._top_hwnd = parent or h
                im = capture_window_client(self._top_hwnd)
                if im is None or im.width < 10 or im.height < 10:
                    return None
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=84)
                return buf.getvalue()
            except Exception:
                return None

    def measure_av_delay(self):
        """Measure the live screen and desktop-audio pipelines; return (delay_ms, detail).

        Screen (add-in stream): a fresh /screen fetch times one request/response round trip
        plus capture (capture_ms), PNG encode (encode_ms) and the transfer; a streamed frame
        adds half a frame interval of content age and the app's decode/render, minus the
        request leg that the stream does not pay.
        Audio: the desktop player's buffered latency (queue + device, from
        DesktopAudioPlayer.latency_ms without the current A/V delay) plus one network leg.
        The delay to add is video latency minus audio latency.
        """
        if getattr(self, "rs", None) is not None:
            raise RuntimeError("Auto sync measures the add-in screen stream; Remote Screen sends "
                               "picture and audio on the same connection, so 0 ms is right there")
        st = self.audio_player.status()
        if not (st.get("enabled") and st.get("playing") and not st.get("error")):
            raise RuntimeError("turn on desktop audio playback and play some MPC audio first")
        base_audio = max(0.0, float(st.get("latency_ms", 0.0)) - float(st.get("delay_ms", 0.0)))
        half, fps = self._screen_stream_params()
        rtts, caps, encs = [], [], []
        for _ in range(5):
            t0 = time.perf_counter()
            info = json.loads(self.conn.get("/info", timeout=4.0))
            rtts.append((time.perf_counter() - t0) * 1000.0)
            try:
                caps.append(float(info.get("capture_ms") or 0.0))
                encs.append(float(info.get("encode_ms") or 0.0))
            except Exception:
                pass
        rtt = statistics.median(rtts)
        cap = statistics.median(caps) if caps else 0.0
        enc = statistics.median(encs) if encs else 0.0
        singles, png = [], None
        for _ in range(5):
            t0 = time.perf_counter()
            png = self.conn.get_bytes("/screen?half=%d" % half, timeout=5.0)
            singles.append((time.perf_counter() - t0) * 1000.0)
        single = statistics.median(singles)
        decode_ms = 0.0
        if HAVE_PIL and png:
            try:
                t0 = time.perf_counter()
                im = Image.open(io.BytesIO(png))
                im.load()
                if im.mode != "RGBA":
                    im = im.convert("RGBA")
                try:
                    w = max(1, int(round(self.screen_rect[2] * self._scale)))
                    h = max(1, int(round(self.screen_rect[3] * self._scale)))
                    if im.size != (w, h):
                        im = im.resize((w, h), _LANCZOS)
                except Exception:
                    pass
                decode_ms = (time.perf_counter() - t0) * 1000.0
            except Exception:
                decode_ms = 0.0
        # the live frame path's own queue+decode+PhotoImage time, when frames have arrived
        render_ms = max(float(getattr(self, "_screen_render_ms", 0.0) or 0.0), decode_ms + 10.0)
        frame_age = 500.0 / max(1, int(fps))
        delay = av_delay_from_measurements(single, rtt, frame_age, render_ms, base_audio)
        video_ms = single + frame_age - rtt / 2.0 + render_ms + 16.0
        audio_ms = base_audio + rtt / 2.0
        detail = ("video ~%.0f ms (capture %.0f, encode %.0f, frame age %.0f, transfer/render %.0f), "
                  "audio ~%.0f ms (output %.0f + network %.0f)"
                  % (video_ms, cap, enc, frame_age, max(0.0, single - rtt - cap - enc) + render_ms + 16.0,
                     audio_ms, base_audio, rtt / 2.0))
        return delay, detail

    def _apply_latest_frame(self):
        if self._closing:
            return
        data = getattr(self, "_latest_frame_data", None)
        if data is None:
            return

        def _note_render():
            t_recv = getattr(self, "_screen_recv_ts", 0.0)
            if t_recv:
                dt = (time.perf_counter() - t_recv) * 1000.0
                if 0.0 <= dt < 2000.0:
                    old = float(getattr(self, "_screen_render_ms", 0.0) or 0.0)
                    self._screen_render_ms = dt if old <= 0.0 else (old * 0.8 + dt * 0.2)

        if not HAVE_PIL:
            try:
                self._screen_photo = tk.PhotoImage(data=base64.b64encode(data).decode("ascii"))
                self._clear_screen_notice()
                self._update_screen_item()
                _note_render()
            except Exception as e:
                self.set_status("Screen frame error: %s" % e, error=True)
                self._set_screen_notice("Screen frame error", str(e), error=True)
            return
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
            if im.mode != "RGBA":
                im = im.convert("RGBA")
            self._last_frame_pil = im
            self._last_frame_png = data
            self._clear_screen_notice()
            if im.size == (1280, 800) and getattr(self, "model", "one") == "one":
                bank = self._detect_qlink_bank(im)
                if bank:
                    self._set_qlink_bank(bank)
            if im.size in ((1280, 800), (640, 400)):
                sync = getattr(self, "_sync_xfader_from_frame", None)
                if sync is not None:
                    sync(im)
            self._update_screen_photo()
            self._update_big_screen(im)
            _note_render()
        except Exception as e:
            self.set_status("Screen frame error: %s" % e, error=True)
            self._set_screen_notice("Screen frame error", str(e), error=True)

    def _update_screen_item(self):
        if not self._scale or self._screen_photo is None:
            return
        sx, sy = self._px(self.screen_rect[0], self.screen_rect[1])
        created = False
        if self._screen_item is None:
            self._screen_item = self.canvas.create_image(sx, sy, anchor="nw", image=self._screen_photo,
                                                         tags=("screen",))
            created = True
        else:
            if getattr(self, "_screen_item_image", None) is not self._screen_photo:
                self.canvas.itemconfigure(self._screen_item, image=self._screen_photo)
                self._screen_item_image = self._screen_photo
            if getattr(self, "_screen_item_pos", None) != (sx, sy):
                self.canvas.coords(self._screen_item, sx, sy)
                self._screen_item_pos = (sx, sy)
        if created:
            self._screen_item_image = self._screen_photo
            self._screen_item_pos = (sx, sy)
            # Only raise when the item is first created: raising the layers every frame made Tk
            # redraw the whole canvas and cost ~20% of a core while the screen stream was live.
            try:
                self.canvas.tag_raise("screen")
                self.canvas.tag_raise("trail")
                self.canvas.tag_raise("qlink_panel")
                self.canvas.tag_raise("screen_notice")
            except Exception:
                pass

    _SCREEN_RESAMPLE = None

    def _update_screen_photo(self):
        if not HAVE_PIL or not self._scale:
            return
        if self._last_frame_pil is None:
            return
        w = max(1, int(round(self.screen_rect[2] * self._scale)))
        h = max(1, int(round(self.screen_rect[3] * self._scale)))
        im = self._last_frame_pil
        if self._SCREEN_RESAMPLE is None:
            try:
                self.__class__._SCREEN_RESAMPLE = getattr(Image, "Resampling", Image).BILINEAR
            except Exception:
                self.__class__._SCREEN_RESAMPLE = 2
        small = im.resize((w, h), self._SCREEN_RESAMPLE) if im.size != (w, h) else im
        ph = getattr(self, "_screen_photo", None)
        if ph is not None and getattr(self, "_screen_photo_size", None) == (w, h):
            # Reuse the existing Tk photo: paste() updates it in place instead of creating and
            # destroying a PhotoImage every screen frame.
            try:
                ph.paste(small)
            except Exception:
                ph = None
        if ph is None or getattr(self, "_screen_photo_size", None) != (w, h):
            self._screen_photo = ImageTk.PhotoImage(small)
            self._screen_photo_size = (w, h)
        self._update_screen_item()

    def _update_big_screen(self, im):
        if self.big_label is None:
            return
        try:
            if not self.big_label.winfo_exists():
                self.big_label = None
                return
            fw, fh = getattr(self, "_big_fit", (0, 0)) or (0, 0)
            if fw > 1 and fh > 1 and im.size != (fw, fh):
                im = im.resize((fw, fh), _LANCZOS)
            self.big_photo = ImageTk.PhotoImage(im)
            self.big_label.configure(image=self.big_photo, text="")
        except Exception:
            self.big_label = None

    def _detect_qlink_bank(self, im):
        """Detect the active Q-Link bank from the orange (#ff7f00) bounds highlight on the plugin page."""
        if im.size != (1280, 800):
            return None
        try:
            px = im.load()
        except Exception:
            return None

        def orange(x, y):
            if x < 0 or x >= 1280 or y < 0 or y >= 800:
                return False
            r, g, b = px[x, y][:3]
            return r >= 246 and 116 <= g <= 138 and b <= 24

        def h_edge(xa, xb, y, inward):
            total = hits = 0
            for x in range(xa, xb, 2):
                total += 1
                for d in range(4):
                    if orange(x, y + inward * d):
                        hits += 1
                        break
            return (hits / total) if total else 0.0

        def v_edge(ya, yb, x, inward):
            total = hits = 0
            for y in range(ya, yb, 2):
                total += 1
                for d in range(4):
                    if orange(x + inward * d, y):
                        hits += 1
                        break
            return (hits / total) if total else 0.0

        best, best_score = None, 0.0
        for idx, (x, y, w, h) in enumerate(QLINK_BOUNDS):
            x0, y0, x1, y1 = x, y, x + w - 1, y + h - 1
            # Straight part of each edge, avoiding rounded corners.
            inset = 14
            ratios = [
                h_edge(x0 + inset, x1 - inset, y0, +1),
                h_edge(x0 + inset, x1 - inset, y1, -1),
                v_edge(y0 + inset, y1 - inset, x0, +1),
                v_edge(y0 + inset, y1 - inset, x1, -1),
            ]
            score = min(ratios)
            if score >= 0.30 and sum(ratios) > best_score:
                best, best_score = idx, sum(ratios)
        if best is not None:
            return best + 1
        return None

    # ------------------------------------------------------- touch helpers
    def _touch_down(self, x, y):
        if self._macro_recording is not None:
            self._macro_record_step({"type": "touch_down", "x": int(x), "y": int(y)})
        self._screen_touch_down = True
        self._screen_last_xy = (x, y)
        self._screen_last_t = time.monotonic()
        self.submit(lambda x=x, y=y: self.conn.touch_down(x, y),
                    lambda r, err: None if err is None else self.set_status("Screen touch failed: %s" % err, error=True))

    def _touch_move(self, x, y):
        if not self._screen_touch_down:
            return
        now = time.monotonic()
        lx, ly = self._screen_last_xy
        if (abs(x - lx) >= 2 or abs(y - ly) >= 2) and now - self._screen_last_t >= 0.03:
            self._screen_last_xy = (x, y)
            self._screen_last_t = now
            if self._macro_recording is not None:
                self._macro_record_step({"type": "touch_move", "x": int(x), "y": int(y)})
            self.submit(lambda x=x, y=y: self.conn.touch_move(x, y))

    def _touch_up(self):
        if not self._screen_touch_down:
            return
        self._screen_touch_down = False
        if self._macro_recording is not None:
            self._macro_record_step({"type": "touch_up"})
        self.submit(lambda: self.conn.touch_up())

    def _widget_xy(self, widget, event):
        w = max(1, widget.winfo_width())
        h = max(1, widget.winfo_height())
        x = max(0, min(1279, int(round(event.x * 1280.0 / w))))
        y = max(0, min(799, int(round(event.y * 800.0 / h))))
        return x, y

    def _big_down(self, event):
        x, y = self._widget_xy(event.widget, event)
        self._touch_down(x, y)

    def _big_move(self, event):
        x, y = self._widget_xy(event.widget, event)
        self._touch_move(x, y)

    def _big_up(self, event):
        self._touch_up()

    def _big_right(self, event=None):
        """Right-click in the Big screen window closes it (the gesture that opens it)."""
        w = self._popups.get("bigscreen")
        if w is not None:
            self._close_popup("bigscreen", w)
        return "break"

    # ------------------------------------------------------- canvas input
    def _canvas_base_xy(self, event):
        if not self._scale:
            return None
        return ((event.x - self._ox) / self._scale, (event.y - self._oy) / self._scale)

    def _hit_test(self, bx, by):
        sx, sy, sw, sh = self.screen_rect
        if sx <= bx <= sx + sw and sy <= by <= sy + sh:
            return ("screen", None)
        for i, (cx, cy) in enumerate(self.knob_centers):
            if (bx - cx) ** 2 + (by - cy) ** 2 <= self.knob_hit_r ** 2:
                return ("knob", i)
        ts = (getattr(self, "device_layout", None) or {}).get("touch_strip")
        if ts and "TOUCH-STRIP" in getattr(self, "available", ()):
            tx, ty, tw, th = ts["rect"]
            if tx <= bx <= tx + tw and ty <= by <= ty + th:
                return ("strip", None)
        cf = (getattr(self, "device_layout", None) or {}).get("crossfader")
        if cf:
            tx, ty, tw, th = cf["rect"]
            ch = cf["cap"][3]
            if tx - 6 <= bx <= tx + tw + 6 and ty + th / 2 - ch / 2 <= by <= ty + th / 2 + ch / 2:
                return ("fader", None)
        dx, dy = self.dial_center
        if (bx - dx) ** 2 + (by - dy) ** 2 <= self.dial_hit_r ** 2:
            return ("dial", None)
        for p in self.pads:
            x, y, w, h = p["rect"]
            if x <= bx <= x + w and y <= by <= y + h:
                return ("pad", p)
        for sh in getattr(self, "_shift_hits", []) or []:
            if sh["x0"] <= bx <= sh["x1"] and sh["y0"] <= by <= sh["y1"]:
                return ("shift", sh)
        for b in self.button_defs:
            x, y, w, h = b["x"], b["y"], b["w"], b["h"]
            if x <= bx <= x + w and y <= by <= y + h:
                return ("button", b)
        return None

    def _schedule_delete(self, items, ms):
        def gone():
            for it in items:
                self._safe_delete(it)
        try:
            self.root.after(ms, gone)
        except Exception:
            pass

    def _flash_rect(self, rect):
        """Layered, vivid press cue: translucent orange wash + bright orange halo + white inner edge."""
        if not self._scale:
            return
        x, y, w, h = rect
        sc = self._scale
        x0, y0 = self._px(x - 1, y - 1)
        x1, y1 = self._px(x + w + 1, y + h + 1)
        items = []
        try:
            items.append(self.canvas.create_rectangle(
                x0, y0, x1, y1, fill="#ff8a00", outline="", stipple="gray25", tags=("press",)))
            items.append(self.canvas.create_rectangle(
                x0 - 2, y0 - 2, x1 + 2, y1 + 2, outline="#ff8a00",
                width=max(4, int(round(5.0 * sc))), tags=("press",)))
            items.append(self.canvas.create_rectangle(
                x0, y0, x1, y1, outline="#fff4d6",
                width=max(2, int(round(2.2 * sc))), tags=("press",)))
            self.canvas.tag_raise("press")
            self.canvas.tag_raise("trail")
            self.canvas.tag_raise("qlink_panel")
            self.canvas.tag_raise("screen_notice")
        except Exception:
            pass
        self._schedule_delete(items, 150)

    def _flash_circle(self, center, radius, inner=0.0):
        """Layered press cue for a knob / dial."""
        if not self._scale:
            return
        cx, cy = self._px(center[0], center[1])
        r = radius * self._scale
        items = []
        try:
            items.append(self.canvas.create_oval(
                cx - r - 4, cy - r - 4, cx + r + 4, cy + r + 4, outline="#ff8a00",
                width=max(4, int(round(5.0 * self._scale))), tags=("press",)))
            items.append(self.canvas.create_oval(
                cx - r, cy - r, cx + r, cy + r, outline="#fff4d6",
                width=max(2, int(round(2.2 * self._scale))), tags=("press",)))
            self.canvas.tag_raise("press")
            self.canvas.tag_raise("trail")
            self.canvas.tag_raise("qlink_panel")
            self.canvas.tag_raise("screen_notice")
        except Exception:
            pass
        self._schedule_delete(items, 150)

    def _safe_delete(self, item):
        try:
            self.canvas.delete(item)
        except Exception:
            pass

    def _trail_sync_delay_ms(self):
        """Delay trail marks to match the current desktop audio output latency."""
        if not getattr(self, "trail_sync", True):
            return 0.0
        if not getattr(self, "desktop_audio_enabled", True):
            return 0.0
        player = getattr(self, "audio_player", None)
        if player is None:
            return 0.0
        try:
            st = player.status()
            if not (st.get("enabled") and st.get("playing") and not st.get("error")):
                return 0.0
            return max(0.0, min(220.0 + AUDIO_DELAY_MAX_MS, float(player.latency_ms())))
        except Exception:
            return 0.0

    def _add_trail(self, x, y, kind):
        """Queue an inward-collapsing click/touch cue, aligned to audio when enabled."""
        if not self.trail_enabled:
            return
        if kind == "screen":
            if not self.trail_screen:
                return
            color = self.trail_colors["screen"]
        elif kind == "hardware":
            if not self.trail_hardware:
                return
            color = self.trail_colors["hardware"]
        else:
            if not self.trail_controls:
                return
            color = self.trail_colors["controls"]
        now = time.monotonic()
        if self._trail_last:
            lt, lx, ly, lk = self._trail_last
            if lk == kind and now - lt < 0.04 and abs(x - lx) < 3 and abs(y - ly) < 3:
                return
        self._trail_last = (now, x, y, kind)
        delay_ms = self._trail_sync_delay_ms()
        if delay_ms >= 12.0:
            try:
                self.root.after(int(round(delay_ms)), lambda: self._spawn_trail(x, y, color))
                return
            except Exception:
                pass
        self._spawn_trail(x, y, color)

    def _spawn_trail(self, x, y, color):
        if getattr(self, "_closing", False) or not self.trail_enabled:
            return
        self._trail_seq += 1
        tag = "trail%d" % self._trail_seq
        now = time.monotonic()
        try:
            scale = max(0.8, min(1.8, self._scale or 1.0))
            r0 = 26.0 * scale
            rd0 = max(3.0, 4.2 * scale)
            w0 = max(2.0, 3.0 * scale)
            ring = self.canvas.create_oval(x - r0, y - r0, x + r0, y + r0,
                                           outline=color, width=int(round(w0)),
                                           tags=("trail", tag))
            dot = self.canvas.create_oval(x - rd0, y - rd0, x + rd0, y + rd0,
                                          fill=color, outline="",
                                          tags=("trail", tag))
            self.canvas.tag_raise("trail")
            self.canvas.tag_raise("qlink_panel")
            self.canvas.tag_raise("screen_notice")
            self._trail_anims.append({"ring": ring, "dot": dot, "x": x, "y": y,
                                      "r0": r0, "rd0": rd0, "w0": w0, "tag": tag,
                                      "t0": now, "dur": 0.60})
            if self._trail_tick_job is None and not self._closing:
                self._trail_tick_job = self.root.after(16, self._trail_tick)
        except Exception:
            pass

    def _trail_tick(self):
        """Animate active trail cues: collapse big -> small, then remove."""
        self._trail_tick_job = None
        now = time.monotonic()
        keep = []
        for a in getattr(self, "_trail_anims", []):
            t = (now - a["t0"]) / a["dur"]
            if t >= 1.0:
                try:
                    self.canvas.delete(a["tag"])
                except Exception:
                    pass
                continue
            t = max(0.0, t)
            ease = 1.0 - t
            r = max(1.0, a["r0"] * (ease ** 1.25))
            rd = a["rd0"] * (ease ** 1.6)
            w = max(1.0, a["w0"] * (0.35 + 0.65 * ease))
            try:
                x, y = a["x"], a["y"]
                self.canvas.coords(a["ring"], x - r, y - r, x + r, y + r)
                self.canvas.itemconfigure(a["ring"], width=max(1, int(round(w))))
                if rd >= 0.6:
                    self.canvas.coords(a["dot"], x - rd, y - rd, x + rd, y + rd)
                    self.canvas.itemconfigure(a["dot"], state="normal")
                else:
                    self.canvas.itemconfigure(a["dot"], state="hidden")
                keep.append(a)
            except Exception:
                pass
        self._trail_anims = keep
        if keep and not self._closing:
            try:
                self._trail_tick_job = self.root.after(16, self._trail_tick)
            except Exception:
                self._trail_tick_job = None

    def _canvas_press(self, event):
        if getattr(self, "xfader_panel", False) and self._xfader_hit_at(event.x, event.y):
            self._xfader_press("card", lambda: self._xfader_set_from_x(event.x, force=True))
            return
        if getattr(self, "qlink_panel", "off") in ("bank", "all"):
            qhit = self._qlink_panel_hit_at(event.x, event.y)
            if qhit is not None:
                idx = int(qhit.get("index", -1))
                now = time.monotonic()
                prev = getattr(self, "_qlink_last_click", None)
                if prev is not None and prev[0] == idx and 0.0 <= now - prev[1] <= 0.45:
                    self._qlink_last_click = None
                    self._drag = None
                    self._qlink_drag = None
                    self.qlink_op(("panel_reset", idx))
                    self.set_status("Q-Link %d (%s): reset to default" % (
                        idx + 1, qhit.get("target") or "\u2014"))
                    return
                self._qlink_last_click = (idx, now)
                self._qlink_panel_press(qhit, event.y)
                return
        favhit = self._favorites_hit_at(event.x, event.y)
        if favhit is not None:
            self._drag = None
            self._fav_press(favhit)
            return
        bxby = self._canvas_base_xy(event)
        if not bxby:
            self._xfader_last_click = 0.0
            return
        bx, by = bxby
        hit = self._hit_test(bx, by)
        if not hit:
            self._xfader_last_click = 0.0
            return
        kind, data = hit
        if kind == "screen":
            xf_v = self._screen_xfader_value(bx, by)
            if xf_v is not None:
                self._xfader_press("screen", lambda: self._xfader_set(xf_v, force=True))
                return
        self._xfader_last_click = 0.0
        self._add_trail(event.x, event.y, "screen" if kind == "screen" else "control")
        if kind == "screen":
            sx, sy, sw, sh = self.screen_rect
            x = int(round((bx - sx) / sw * 1280.0))
            y = int(round((by - sy) / sh * 800.0))
            self._drag = "screen"
            self._touch_down(max(0, min(1279, x)), max(0, min(799, y)))
            self.set_status("Touch")
        elif kind == "knob":
            i = data
            self._drag = "knob"
            self._knob_drag = {"i": i, "last_y": by, "accum": 0.0}
            self._flash_circle(self.knob_centers[i], self.knob_r)
            self.qlink_down(i)
            self.set_status("Q-Link %d (%s)" % (i + 1, self.knob_names[i]))
        elif kind == "fader":
            self._drag = "fader"
            self._fader_to(bx)
        elif kind == "strip":
            self._drag = "strip"
            if "TOUCH-STRIP-PRESS" in self.available:
                self.submit(lambda: self.conn.button("TOUCH-STRIP-PRESS", action="down"))
            self._strip_to(by)
        elif kind == "dial":
            self._drag = "dial"
            self._dial_drag = {"last_y": by, "accum": 0.0, "moved": 0}
            self._flash_circle(self.dial_center, self.dial_r)
            self.set_status("Data dial")
        elif kind == "pad":
            name = data["name"]
            self._drag = "pad"
            self._flash_rect(data["rect"])
            self.tap_button(name, hold=60)
            self.set_status("Pad %d" % data["num"])
        elif kind == "shift":
            self._drag = None
            self._flash_rect((data["x0"], data["y0"], data["x1"] - data["x0"], data["y1"] - data["y0"]))
            self.set_status("Shift + %s (%s)" % (data["name"], data.get("sub") or ""))
            self.tap_shift_button(data["name"])
        else:
            b = data
            self._drag = "button"
            self._flash_rect((b["x"], b["y"], b["w"], b["h"]))
            if b["latch_default"]:
                self.toggle_latch(b["name"])
            else:
                self.tap_button(b["name"])
            if not b["latch_default"]:
                self.set_status("Button: %s" % b["name"])

    def _canvas_drag(self, event):
        if self._drag == "qlink_panel" and getattr(self, "_qlink_drag", None):
            d = self._qlink_drag
            dy = d["last_y"] - event.y
            d["last_y"] = event.y
            d["accum"] += dy
            steps = int(d["accum"] / 6.0)
            if steps:
                d["accum"] -= steps * 6.0
                self._qlink_panel_turn(d["index"], steps)
            return
        if self._drag == "xfader_card":
            self._xfader_set_from_x(event.x)
            return
        if self._drag == "xfader_screen":
            bxby = self._canvas_base_xy(event)
            if bxby:
                xf_v = self._screen_xfader_value(*bxby)
                if xf_v is not None:
                    self._xfader_set(xf_v)
            return
        bxby = self._canvas_base_xy(event)
        if not bxby or not self._drag:
            return
        bx, by = bxby
        self._add_trail(event.x, event.y, "screen" if self._drag == "screen" else "control")
        if self._drag == "screen":
            sx, sy, sw, sh = self.screen_rect
            x = int(round((bx - sx) / sw * 1280.0))
            y = int(round((by - sy) / sh * 800.0))
            self._touch_move(max(0, min(1279, x)), max(0, min(799, y)))
        elif self._drag == "knob" and self._knob_drag:
            d = self._knob_drag
            dy = d["last_y"] - by
            d["last_y"] = by
            d["accum"] += dy
            steps = int(d["accum"] / 6.0)
            if steps:
                d["accum"] -= steps * 6.0
                i = d["i"]
                self._knob_angles[i] = (self._knob_angles[i] + steps * 5.0) % 360.0
                self._update_knob_pointer(i)
                self.set_status("Q-Link %d: %s%d  (hold and drag up/down)" % (
                    i + 1, "+" if steps > 0 else "", steps))
                self.qlink_turn(i, steps)
        elif self._drag == "fader":
            self._fader_to(bx)
        elif self._drag == "strip":
            self._strip_to(by)
        elif self._drag == "dial" and self._dial_drag:
            d = self._dial_drag
            dy = d["last_y"] - by
            d["last_y"] = by
            d["accum"] += dy
            steps = int(d["accum"] / 8.0)
            if steps:
                d["accum"] -= steps * 8.0
                d["moved"] += abs(steps)
                self._dial_angle = (self._dial_angle + steps * 12.0) % 360.0
                self._update_dial_pointer()
                self.set_status("Data dial: %s%d" % ("+" if steps > 0 else "", steps))
                self.do_dial(steps)

    def _canvas_release(self, event):
        drag = self._drag
        self._drag = None
        if drag == "qlink_panel":
            d = getattr(self, "_qlink_drag", None)
            self._qlink_drag = None
            if d is not None:
                idx = int(d["index"])
                self.qlink_op(("panel_touch", idx))
                after = getattr(getattr(self, "root", None), "after", None)
                if after is not None:
                    def clear_preview(i=idx):
                        prev = getattr(self, "_qlink_preview", None)
                        if prev and i in prev:
                            prev.pop(i, None)
                            try:
                                self._draw_qlink_panel()
                            except Exception:
                                pass
                    try:
                        after(700, clear_preview)
                    except Exception:
                        pass
        elif drag == "screen":
            self._touch_up()
        elif drag == "strip":
            self.canvas.delete("strip")
            if "TOUCH-STRIP-PRESS" in self.available:
                self.submit(lambda: self.conn.button("TOUCH-STRIP-PRESS", action="up"))
        elif drag == "knob" and self._knob_drag:
            i = self._knob_drag["i"]
            self._knob_drag = None
            self.qlink_up(i)
        elif drag == "dial" and self._dial_drag:
            d = self._dial_drag
            self._dial_drag = None
            press = getattr(self, "dial_press_name", "CURSOR-CENTRE")
            if d["moved"] == 0 and press and press in self.available:
                self.tap_button(press, hold=100)

    def _canvas_right(self, event):
        favhit = self._favorites_hit_at(event.x, event.y)
        if favhit is not None:
            if not favhit.get("toggle"):
                self._favorite_remove_at(int(favhit.get("index", -1)))
            return
        bxby = self._canvas_base_xy(event)
        if not bxby:
            return
        bx, by = bxby
        hit = self._hit_test(bx, by)
        if not hit:
            return
        kind, data = hit
        if kind == "screen":
            self.open_big_screen()
        elif kind == "shift":
            self._favorite_toggle("shift", data["name"])
        elif kind in ("button", "pad"):
            name = data["name"] if kind == "pad" else data["name"]
            self.toggle_latch(name, None)

    def _canvas_hover(self, event):
        if self._drag:
            return
        if getattr(self, "xfader_panel", False) and self._xfader_hit_at(event.x, event.y):
            try:
                self.canvas.configure(cursor="hand2")
            except Exception:
                pass
            return
        if self._favorites_hit_at(event.x, event.y) is not None:
            try:
                self.canvas.configure(cursor="hand2")
            except Exception:
                pass
            return
        if getattr(self, "qlink_panel", "off") in ("bank", "all") and \
                self._qlink_panel_hit_at(event.x, event.y) is not None:
            try:
                self.canvas.configure(cursor="hand2")
            except Exception:
                pass
            return
        try:
            bxby = self._canvas_base_xy(event)
            if not bxby:
                return
            hit = self._hit_test(*bxby)
            over_xf = bool(hit and hit[0] == "screen" and
                           self._screen_xfader_value(*bxby) is not None)
            self.canvas.configure(cursor="hand2" if (hit or over_xf) else "")
        except Exception:
            pass

    def offer_restart(self, message):
        """Ask whether to restart the app now (for settings applied on next launch)."""
        try:
            yes = self._ui_confirm(message + "\n\nRestart MPC Virtual Controller now?",
                                   title="Restart MPC Virtual Controller",
                                   yes="Restart now", no="Later")
        except Exception:
            yes = False
        if not yes:
            return False
        self.set_status("Restarting MPC Virtual Controller...")
        self._restart_requested = True
        try:
            self.root.after(60, self.on_close)
        except Exception:
            self.on_close()
        return True

    # ------------------------------------------------------------- status
    def set_status(self, text, error=False):
        self.status_var.set(text)
        try:
            self.status_label.configure(fg=ERR if error else DIM)
        except Exception:
            pass

    def post(self, fn):
        self.ui_calls.put(fn)

    def _poll_ui(self):
        while True:
            try:
                fn = self.ui_calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as e:
                self.set_status("UI error: %s" % e, error=True)
        up = self.conn.alive()
        if up != getattr(self, "_link_up", None):
            self._link_up = up
            try:
                self.link_label.configure(fg=GREEN if up else ERR)
            except Exception:
                pass
        now = time.monotonic()
        if now >= self._audio_badge_next:
            self._audio_badge_next = now + 1.0
            self._update_audio_badge()
        if not self._closing:
            self.root.after(16, self._poll_ui)

    # --------------------------------------------------- window chrome (frameless)
    def _apply_frameless_style(self, _event=None):
        """Give the frameless window a taskbar button (WS_EX_APPWINDOW, drop WS_EX_TOOLWINDOW).

        Tk creates an inner TkChild window inside a TkTopLevel wrapper; the wrapper is what
        EnumWindows/taskbar see. Apply the style to the whole Tk ancestor chain and re-run a
        few times after mapping in case Tk reparents the window while starting up.
        """
        try:
            u = ctypes.windll.user32
            u.GetParent.restype = ctypes.c_void_p
            u.GetParent.argtypes = [ctypes.c_void_p]
            u.GetClassNameW.restype = ctypes.c_int
            u.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
            u.GetWindowLongW.restype = ctypes.c_long
            u.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
            u.SetWindowLongW.restype = ctypes.c_long
            u.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
            cur = self.root.winfo_id()
            chain = []
            for _ in range(6):
                if not cur:
                    break
                chain.append(cur)
                p = u.GetParent(cur)
                if not p or p == cur:
                    break
                buf = ctypes.create_unicode_buffer(64)
                try:
                    u.GetClassNameW(p, buf, 64)
                except Exception:
                    break
                if not str(buf.value).startswith("Tk"):
                    break
                cur = p
            changed = False
            for x in chain:
                ex = u.GetWindowLongW(x, -20) & 0xffffffff
                new_ex = (ex | 0x00040000) & ~0x00000080
                if new_ex != ex:
                    u.SetWindowLongW(x, -20, ctypes.c_long(new_ex))
                    changed = True
            if chain:
                self._win_hwnd = chain[-1]
            if changed and getattr(self, "_window_shown", False) and self._win_hwnd:
                # WS_EX_APPWINDOW was added after the window was already mapped: Explorer only
                # creates the taskbar button on a show, so hide/show the top-level once.
                try:
                    u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
                    u.ShowWindow(ctypes.c_void_p(self._win_hwnd), 0)   # SW_HIDE
                    u.ShowWindow(ctypes.c_void_p(self._win_hwnd), 5)   # SW_SHOW
                except Exception:
                    pass
            return changed
        except Exception:
            return False

    def _show_main_window(self):
        """Map the frameless window with WS_EX_APPWINDOW already set, then bring it to the front.

        Applying the taskbar style after the window is shown made Explorer create the taskbar
        button only later (when the app was focused), and the overrideredirect window could open
        behind the current foreground window.
        """
        try:
            self._apply_frameless_style()          # while still withdrawn (usually a no-op mask)
        except Exception:
            pass
        try:
            self.root.deiconify()
            self.root.update_idletasks()
        except Exception:
            pass
        self._window_shown = True
        try:
            self._apply_frameless_style()
        except Exception:
            pass
        self._bring_to_foreground()
        try:
            self.root.after(120, self._bring_to_foreground)
            self.root.after(500, self._bring_to_foreground)
        except Exception:
            pass

    def _bring_to_foreground(self):
        self._apply_frameless_style()
        hwnd = self._win_hwnd
        try:
            self.root.deiconify()
            self.root.lift()
        except Exception:
            pass
        if not hwnd:
            return
        try:
            u = ctypes.windll.user32
            k = ctypes.windll.kernel32
            u.GetForegroundWindow.restype = ctypes.c_void_p
            u.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            u.GetWindowThreadProcessId.restype = ctypes.c_ulong
            u.AttachThreadInput.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int]
            u.BringWindowToTop.argtypes = [ctypes.c_void_p]
            u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            k.GetCurrentThreadId.restype = ctypes.c_ulong
            u.ShowWindow(ctypes.c_void_p(hwnd), 9)           # SW_RESTORE (also shows it)
            fg = u.GetForegroundWindow()
            me = k.GetCurrentThreadId()
            fg_tid = u.GetWindowThreadProcessId(ctypes.c_void_p(fg), None) if fg else 0
            attached = False
            if fg_tid and fg_tid != me:
                attached = bool(u.AttachThreadInput(me, fg_tid, 1))
            u.BringWindowToTop(ctypes.c_void_p(hwnd))
            u.SetForegroundWindow(ctypes.c_void_p(hwnd))
            if attached:
                u.AttachThreadInput(me, fg_tid, 0)
        except Exception:
            pass
        try:
            self.root.focus_force()
        except Exception:
            pass
        # brief topmost pulse (cleared again) guarantees the window comes to the front even if
        # Windows refused SetForegroundWindow because another app had foreground rights
        try:
            if not getattr(self, "_fullscreen", False):
                self.root.attributes("-topmost", True)
                self.root.lift()

                def drop():
                    if not getattr(self, "_fullscreen", False):
                        try:
                            self.root.attributes("-topmost", False)
                        except Exception:
                            pass
                self.root.after(180, drop)
        except Exception:
            pass

    def minimize_window(self, _event=None):
        self._apply_frameless_style()
        try:
            if self._win_hwnd:
                u = ctypes.windll.user32
                u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
                u.ShowWindow(ctypes.c_void_p(self._win_hwnd), 6)   # SW_MINIMIZE
                return "break"
        except Exception:
            pass
        try:
            self.root.iconify()
        except Exception:
            pass
        return "break"

    def _geom_string(self):
        try:
            return "%dx%d+%d+%d" % (self.root.winfo_width(), self.root.winfo_height(),
                                    self.root.winfo_x(), self.root.winfo_y())
        except Exception:
            return ""

    def _max_geometry(self):
        wl, wt, ww, wh = _work_area(self.root)
        return "%dx%d+%d+%d" % (ww, wh, wl, wt)

    def _set_max_icon(self):
        btn = getattr(self, "_win_max_btn", None)
        if btn is not None:
            try:
                btn.set_kind("restore" if self._maximized else "maximize")
            except Exception:
                pass

    def toggle_maximize(self, _event=None):
        if self._fullscreen:
            return "break"
        if self._maximized:
            self._maximized = False
            geom = self._pre_max_geom or _main_window_geometry(
                self.root, getattr(self, "layout_mode", "square") == "wide")
            try:
                self.root.geometry(geom)
            except Exception:
                pass
        else:
            self._pre_max_geom = self._geom_string()
            self._maximized = True
            try:
                self.root.geometry(self._max_geometry())
            except Exception:
                pass
        self._set_max_icon()
        return "break"

    def _title_double_click(self, _event=None):
        return self.toggle_maximize()

    def _window_drag_start(self, event):
        if self._fullscreen:
            return
        if self._maximized:
            self._maximized = False
            self._set_max_icon()
            geom = self._pre_max_geom or _main_window_geometry(
                self.root, getattr(self, "layout_mode", "square") == "wide")
            try:
                self.root.geometry(geom)
                self.root.update_idletasks()
            except Exception:
                pass
            dx, dy = max(40, self.root.winfo_width() // 2), 14
            try:
                self.root.geometry("+%d+%d" % (event.x_root - dx, max(0, event.y_root - dy)))
            except Exception:
                pass
            self._drag_state = (dx, dy)
            return
        self._drag_state = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _window_drag_move(self, event):
        if self._fullscreen or not self._drag_state or self._resize_state:
            return
        dx, dy = self._drag_state
        try:
            self.root.geometry("+%d+%d" % (event.x_root - dx, event.y_root - dy))
        except Exception:
            pass

    def _window_drag_end(self, _event=None):
        self._drag_state = None

    def _resize_start(self, which, event):
        if self._fullscreen:
            return "break"
        if self._maximized:
            self._maximized = False
            self._set_max_icon()
        self._resize_state = (which, event.x_root, event.y_root,
                              self.root.winfo_x(), self.root.winfo_y(),
                              self.root.winfo_width(), self.root.winfo_height())
        return "break"

    def _resize_move(self, event):
        st = self._resize_state
        if not st:
            return
        which, sx, sy, x0, y0, w0, h0 = st
        dx, dy = event.x_root - sx, event.y_root - sy
        w, h = w0, h0
        if "e" in which:
            w = w0 + dx
        if "w" in which:
            w = w0 - dx
        if "s" in which:
            h = h0 + dy
        if "n" in which:
            h = h0 - dy
        minw, minh = 760, 700
        if w < minw:
            w = minw
        if h < minh:
            h = minh
        x = x0 + (w0 - w) if "w" in which else x0
        y = y0 + (h0 - h) if "n" in which else y0
        try:
            self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))
        except Exception:
            pass

    def _resize_end(self, _event=None):
        self._resize_state = None

    def _build_window_grips(self):
        """Thin resize grips along the edges/corners of the frameless window."""
        try:
            r = self.root
            specs = [
                ("n", dict(x=0, y=0, relwidth=1.0, height=4), "sb_v_double_arrow"),
                ("s", dict(x=0, rely=1.0, y=-4, relwidth=1.0, height=4), "sb_v_double_arrow"),
                ("w", dict(x=0, y=0, relheight=1.0, width=4), "sb_h_double_arrow"),
                ("e", dict(relx=1.0, x=-4, y=0, relheight=1.0, width=4), "sb_h_double_arrow"),
                ("nw", dict(x=0, y=0, width=8, height=8), "size_nw_se"),
                ("ne", dict(relx=1.0, x=-8, y=0, width=8, height=8), "size_ne_sw"),
                ("sw", dict(x=0, rely=1.0, y=-8, width=8, height=8), "size_ne_sw"),
                ("se", dict(relx=1.0, x=-8, rely=1.0, y=-8, width=8, height=8), "size_nw_se"),
            ]
            self._grips = []
            for which, kw, cur in specs:
                g = tk.Frame(r, bg=BG, highlightthickness=0, bd=0)
                g.place(**kw)
                try:
                    g.configure(cursor=cur)
                except Exception:
                    pass
                g.bind("<ButtonPress-1>", lambda e, w=which: self._resize_start(w, e))
                g.bind("<B1-Motion>", self._resize_move)
                g.bind("<ButtonRelease-1>", self._resize_end)
                self._grips.append(g)
        except Exception:
            pass

    # --------------------------------------------------------- fullscreen
    def toggle_fullscreen(self):
        if self._fullscreen:
            self._fullscreen = False
            try:
                self.root.attributes("-topmost", False)
            except Exception:
                pass
            geom = self._max_geometry() if self._maximized else (
                self._fs_geom or _main_window_geometry(
                    self.root, getattr(self, "layout_mode", "square") == "wide"))
            try:
                self.root.geometry(geom)
            except Exception:
                pass
            self.set_status("Fullscreen off")
            return "break"
        self._fs_geom = self._geom_string()
        self._fullscreen = True
        try:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            if not self._win_hwnd:
                self._apply_frameless_style()
            hwnd = self._win_hwnd
            if hwnd and os.name == "nt":
                # Tk's wm geometry ignores the +0+0 part when the size equals the screen; ask
                # Windows directly to move and size the top-level window to the whole screen.
                u = ctypes.windll.user32
                u.SetWindowPos.restype = ctypes.c_int
                u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
                u.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, int(sw), int(sh), 0x0004 | 0x0010)
            else:
                self.root.geometry("%dx%d+0+0" % (sw, sh))
            self.root.update_idletasks()
            self.root.attributes("-topmost", True)
            self.root.lift()
        except Exception:
            pass
        self.set_status("Fullscreen - press F11 or Esc to exit")
        return "break"

    def _escape(self, event=None):
        close_modal = getattr(self, "_modal_close", None)
        if close_modal is not None:
            try:
                close_modal()
            except Exception:
                pass
            return "break"
        if self._fullscreen:
            self.toggle_fullscreen()
            return "break"
        try:
            fw = self.root.focus_get()
            if fw is not None and fw.winfo_toplevel() is not self.root:
                return "break"
        except Exception:
            pass
        if getattr(self, "_panel_active", None):
            self._close_active_panel()
            return "break"
        if getattr(self, "_popups", None):
            return "break"
        self.on_close()
        return "break"

    # ---------------------------------------------------------- actions
    def submit(self, fn, done=None):
        self.worker.submit(fn, done)

    def tap_button(self, name, hold=60):
        if name not in self.available:
            self.set_status("%s is not in the MPC profile" % name, error=True)
            return
        if self._macro_recording is not None:
            self._macro_record_step({"type": "button", "name": name, "hold": int(hold)})
        self._mark_local_action(name)
        if name == "QLINK-BANK":
            self._set_qlink_bank(self.qlink_bank % 4 + 1)
        self.submit(lambda n=name, h=hold: self.conn.button(n, hold=h),
                    lambda r, err: None if err is None else self.set_status("%s failed: %s" % (name, err), error=True))

    def tap_shift_button(self, name, hold=60):
        """Send Shift + <button> in one press (the red Shift function printed under the cap).

        Holds the SHIFT button down, taps the button, releases SHIFT - the same state as
        holding SHIFT on the MPC while pressing it. If SHIFT is already latched (right-click
        hold), just presses the button.
        """
        if name not in self.available:
            self.set_status("%s is not in the MPC profile" % name, error=True)
            return
        if "SHIFT" not in self.available:
            self.set_status("SHIFT is not in the MPC profile", error=True)
            return
        self._mark_local_action("SHIFT", name)
        if "SHIFT" in self.latched:
            self.tap_button(name, hold=hold)
            return
        if self._macro_recording is not None:
            self._macro_record_step({"type": "button_down", "name": "SHIFT"})
            self._macro_record_step({"type": "button", "name": name, "hold": int(hold)})
            self._macro_record_step({"type": "button_up", "name": "SHIFT"})

        def work():
            self.conn.button("SHIFT", action="down")
            time.sleep(0.04)
            try:
                return self.conn.button(name, hold=hold)
            finally:
                time.sleep(0.02)
                self.conn.button("SHIFT", action="up")

        self.submit(work, lambda r, err: None if err is None else self.set_status(
            "Shift + %s failed: %s" % (name, err), error=True))

    def toggle_latch(self, name, widget=None):
        self._mark_local_action(name)
        if name in self.latched:
            if self._macro_recording is not None:
                self._macro_record_step({"type": "button_up", "name": name})
            self.latched.pop(name, None)
            if widget is not None:
                try:
                    if hasattr(widget, "set_latched"):
                        widget.set_latched(False)
                    else:
                        widget.configure(bg="#333333")
                except Exception:
                    pass
            self.submit(lambda n=name: self.conn.button(n, action="up"),
                        lambda r, err: None if err is None else self.set_status("Release %s failed: %s" % (name, err), error=True))
            self.set_status("Released %s" % name)
        else:
            if name not in self.available:
                self.set_status("%s is not in the MPC profile" % name, error=True)
                return
            if self._macro_recording is not None:
                self._macro_record_step({"type": "button_down", "name": name})
            self.latched[name] = widget
            if widget is not None:
                try:
                    if hasattr(widget, "set_latched"):
                        widget.set_latched(True)
                    else:
                        widget.configure(bg=ACCENT)
                except Exception:
                    pass
            self.submit(lambda n=name: self.conn.button(n, action="down"),
                        lambda r, err: None if err is None else self.set_status("Hold %s failed: %s" % (name, err), error=True))
            self.set_status("Holding %s (right-click or click again to release)" % name)
        self._refresh_latched_outlines()

    def _keepalive(self):
        if self._closing:
            return
        for name in list(self.latched):
            self.submit(lambda n=name: self.conn.button(n, action="down"))
        for idx in list(self._qlink_active):
            self.qlink_op(("down", idx))
        if getattr(self.conn, "direct", False) and getattr(self.conn, "local_port", None):
            threading.Thread(target=self.conn.probe, daemon=True).start()
        self.root.after(2000, self._keepalive)

    # ---------------------------------------------------------- Q-Links
    def qlink_op(self, op):
        with self._ql_cond:
            self._ql_ops.append(op)
            self._ql_cond.notify()

    def qlink_down(self, idx):
        self._mark_local_action(KNOB_NAMES[idx], TOUCH_NAMES[idx])
        self._qlink_active.add(idx)
        self.qlink_op(("down", idx))

    def qlink_turn(self, idx, delta):
        if not delta:
            return
        if self._macro_recording is not None:
            self._macro_record_step({"type": "turn", "name": KNOB_NAMES[idx],
                                     "steps": int(delta)})
        self._mark_local_action(KNOB_NAMES[idx], TOUCH_NAMES[idx])
        self.qlink_op(("turn", idx, int(delta)))

    def qlink_up(self, idx):
        self._mark_local_action(KNOB_NAMES[idx], TOUCH_NAMES[idx])
        self._qlink_active.discard(idx)
        self.qlink_op(("up", idx))

    def _qlink_worker(self):
        while not self._closing:
            with self._ql_cond:
                while not self._ql_ops and not self._closing:
                    self._ql_cond.wait(0.5)
                if self._closing:
                    return
                op = self._ql_ops.popleft()
                if op[0] == "turn":
                    idx, total = op[1], op[2]
                    while self._ql_ops and self._ql_ops[0][0] == "turn" and self._ql_ops[0][1] == idx:
                        total += self._ql_ops.popleft()[2]
                    op = ("turn", idx, total)
                elif op[0] == "panel_twist":
                    idx, total = op[1], op[2]
                    while (self._ql_ops and self._ql_ops[0][0] == "panel_twist"
                           and self._ql_ops[0][1] == idx):
                        total += self._ql_ops.popleft()[2]
                    op = ("panel_twist", idx, total)
            try:
                kind = op[0]
                if kind == "down":
                    idx = op[1]
                    self.conn.button(self.touch_names[idx], action="down")
                    self._ql_sent_touch.add(idx)
                elif kind == "turn":
                    idx, total = op[1], op[2]
                    touch = self.touch_names[idx]
                    if idx not in self._ql_sent_touch:
                        self.conn.button(touch, action="down")
                        self._ql_sent_touch.add(idx)
                    while total:
                        step = max(-64, min(64, total))
                        self.conn.turn(self.knob_names[idx], step)
                        total -= step
                elif kind == "up":
                    idx = op[1]
                    self.conn.button(self.touch_names[idx], action="up")
                    self._ql_sent_touch.discard(idx)
                elif kind == "panel_twist":
                    self._qlink_panel_send(op[1], op[2])
                elif kind == "panel_touch":
                    self._qlink_panel_send_touch(op[1])
                elif kind == "panel_reset":
                    self._qlink_panel_send_reset(op[1])
            except Exception as e:
                self.post(lambda e=e: self.set_status("Q-Link failed: %s" % e, error=True))

    def _qlink_panel_send_touch(self, idx):
        """Signal the start/end of a side-panel Q-Link drag: CC 56+idx with value 127."""
        idx = int(idx)
        if idx < 0 or idx >= 16:
            return
        self.conn.mcp_call("send_midi", {"type": "cc", "channel": XFADER_CHANNEL,
                                         "controller": QLINK_TOUCH_CC_BASE + idx,
                                         "value": 127}, timeout=4.0)

    def _qlink_panel_send(self, idx, total):
        """Send a side-panel Q-Link twist to mvcQlinks.lua as CC 40+idx (64=0, 64+d)."""
        idx, total = int(idx), int(total)
        if idx < 0 or idx >= 16:
            return
        while total:
            step = max(-63, min(63, total))
            self.conn.mcp_call("send_midi", {"type": "cc", "channel": XFADER_CHANNEL,
                                             "controller": QLINK_CC_BASE + idx,
                                             "value": 64 + step}, timeout=4.0)
            total -= step

    def _qlink_panel_send_reset(self, idx):
        """Double-click reset: CC 72+idx on channel 16 asks mvcQlinks.lua to restore the
        Q-Link's default value (factory default when known, else the value it had when the
        helper first saw the target)."""
        idx = int(idx)
        if idx < 0 or idx >= 16:
            return
        self.conn.mcp_call("send_midi", {"type": "cc", "channel": XFADER_CHANNEL,
                                         "controller": QLINK_RESET_CC_BASE + idx,
                                         "value": 127}, timeout=4.0)

    def do_dial(self, delta):
        if not delta:
            return
        if self._macro_recording is not None:
            self._macro_record_step({"type": "dial", "delta": int(delta)})
        self._mark_local_action("DIAL", "CURSOR-CENTRE", "CURSOR-CENTRE-2")
        self.submit(lambda d=delta: self.conn.dial(d),
                    lambda r, err: None if err is None else self.set_status("Dial failed: %s" % err, error=True))

    # ------------------------------------------------------------ popups
    # --------------------------------------------------- in-app dialogs (modal cards)
    def _open_modal(self, title, width=None, height=None, on_cancel=None, var=None):
        """Open an in-app modal card over the content area (stackable). Returns its state."""
        stack = getattr(self, "_modals", None)
        if stack is None:
            stack = []
            self._modals = stack
        host = getattr(self, "content_host", None) or getattr(self, "root", None)
        layer = tk.Frame(host, bg=BG)
        try:
            layer.place(x=0, y=0, relwidth=1.0, relheight=1.0)
        except Exception:
            try:
                layer.pack(fill=tk.BOTH, expand=True)
            except Exception:
                pass
        try:
            layer.lift()
        except Exception:
            pass
        card = tk.Frame(layer, bg=CARD_BG, highlightbackground=CARD_EDGE, highlightthickness=1, bd=0)
        fixed = width is not None or height is not None
        if width is not None:
            card.configure(width=int(width))
        if height is not None:
            card.configure(height=int(height))
        if fixed:
            card.pack_propagate(False)
        card.place(relx=0.5, rely=0.5, anchor="center")
        state = {"layer": layer, "card": card, "done": False, "result": None, "var": var,
                 "title": title, "fixed": fixed}
        head = tk.Frame(card, bg=CARD_BG)
        head.pack(fill=tk.X, padx=16, pady=(12, 2))
        tk.Label(head, text=title, bg=CARD_BG, fg=FG, font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT)

        def cancel():
            cb = on_cancel
            if cb is not None:
                try:
                    cb()
                except Exception:
                    pass
            close(None)
        xbtn = TitleBarButton(head, "close", cancel, bg=CARD_BG)
        xbtn.pack(side=tk.RIGHT)
        body = tk.Frame(card, bg=CARD_BG)
        body.pack(fill=tk.BOTH, expand=True, padx=16, pady=(2, 8))
        state["body"] = body
        state["head"] = head

        def close(result=None):
            if state["done"]:
                return "break"
            state["done"] = True
            state["result"] = result
            try:
                layer.destroy()
            except Exception:
                pass
            try:
                stack.remove(state)
            except Exception:
                pass
            top = stack[-1] if stack else None
            self._modal = top
            self._modal_close = top["cancel"] if top is not None else None
            v = state.get("var")
            if v is not None:
                try:
                    v.set(1)
                except Exception:
                    pass
            return "break"
        state["close"] = close
        state["cancel"] = cancel
        stack.append(state)
        self._modal = state
        self._modal_close = cancel
        if fixed:
            try:
                self.root.after(10, lambda st=state: self._fit_modal(st))
            except Exception:
                pass
        return state

    def _fit_modal(self, state):
        try:
            layer = state["layer"]
            card = state["card"]
            lw, lh = layer.winfo_width(), layer.winfo_height()
            if lw > 80 and lh > 80:
                cw = min(int(card.winfo_reqwidth()), max(320, lw - 28))
                ch = min(int(card.winfo_reqheight()), max(200, lh - 28))
                if cw > 50 and ch > 50:
                    card.configure(width=cw, height=ch)
        except Exception:
            pass

    def _ui_confirm(self, message, title="Confirm", yes="Yes", no="No"):
        """Synchronous in-app Yes/No dialog; returns True/False."""
        var = tk.IntVar(master=self.root, value=0)
        st = self._open_modal(title, var=var)
        body = st["body"]
        tk.Label(body, text=message, bg=CARD_BG, fg=FG, justify=tk.LEFT, wraplength=430,
                 font=("Segoe UI", 9)).pack(anchor="w", padx=2, pady=(4, 8))
        foot = tk.Frame(st["card"], bg=CARD_BG)
        foot.pack(fill=tk.X, padx=16, pady=(4, 14))
        RoundButton(foot, yes, lambda: st["close"](True), primary=True, bg=CARD_BG,
                    width=max(96, 12 + 7 * len(yes)), height=32).pack(side=tk.RIGHT)
        RoundButton(foot, no, lambda: st["close"](False), bg=CARD_BG,
                    width=max(88, 12 + 7 * len(no)), height=32).pack(side=tk.RIGHT, padx=(0, 8))
        try:
            self.root.wait_variable(var)
        except Exception:
            pass
        return bool(st.get("result"))

    def _ui_notice(self, message, title=APP_NAME, error=False):
        var = tk.IntVar(master=self.root, value=0)
        st = self._open_modal(title, var=var)
        body = st["body"]
        tk.Label(body, text=message, bg=CARD_BG, fg=(ERR if error else FG), justify=tk.LEFT,
                 wraplength=440, font=("Segoe UI", 9)).pack(anchor="w", padx=2, pady=(4, 8))
        foot = tk.Frame(st["card"], bg=CARD_BG)
        foot.pack(fill=tk.X, padx=16, pady=(4, 14))
        RoundButton(foot, "OK", lambda: st["close"](True), primary=True, bg=CARD_BG,
                    width=96, height=32).pack(side=tk.RIGHT)
        try:
            self.root.wait_variable(var)
        except Exception:
            pass
        return True

    def _ui_error(self, message, title=APP_NAME):
        return self._ui_notice(message, title=title, error=True)

    def _ui_info(self, message, title=APP_NAME):
        return self._ui_notice(message, title=title, error=False)

    def _ui_ask_string(self, title, prompt, initial="", show=None):
        var = tk.IntVar(master=self.root, value=0)
        st = self._open_modal(title, var=var)
        body = st["body"]
        tk.Label(body, text=prompt, bg=CARD_BG, fg=FG, justify=tk.LEFT, wraplength=440,
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(4, 8))
        svar = tk.StringVar(master=self.root, value=initial)
        ent = _ui_entry(body, svar, width=40)
        if show:
            ent.configure(show=show)
        ent.pack(fill=tk.X, pady=(0, 8), ipady=5)
        foot = tk.Frame(st["card"], bg=CARD_BG)
        foot.pack(fill=tk.X, padx=16, pady=(4, 14))

        def ok():
            st["close"](svar.get())
        RoundButton(foot, "OK", ok, primary=True, bg=CARD_BG, width=96, height=32).pack(side=tk.RIGHT)
        RoundButton(foot, "Cancel", lambda: st["close"](None), bg=CARD_BG, width=96,
                    height=32).pack(side=tk.RIGHT, padx=(0, 8))
        ent.bind("<Return>", lambda e: ok())
        try:
            self.root.after(60, lambda: ent.focus_set())
        except Exception:
            pass
        try:
            self.root.wait_variable(var)
        except Exception:
            pass
        return st.get("result")

    def _ui_file_dialog(self, title, mode="open", initialdir=None, initialfile="",
                        defaultextension="", filetypes=None):
        """In-app file browser (open / save / folder). Returns the chosen path or ''."""
        if mode not in ("open", "save", "folder"):
            mode = "open"
        pats = _file_glob_patterns(filetypes)
        cur = initialdir or ""
        if not cur or not os.path.isdir(cur):
            cur = os.path.expanduser("~")
        cur = os.path.abspath(cur)
        hw, hh = 820, 540
        try:
            host = getattr(self, "content_host", None) or self.root
            lw, lh = int(host.winfo_width()), int(host.winfo_height())
            if lw > 100 and lh > 100:
                hw = max(340, min(860, lw - 28))
                hh = max(300, min(580, lh - 28))
        except Exception:
            pass
        var = tk.IntVar(master=self.root, value=0)
        st = self._open_modal(title, width=hw, height=hh, var=var)
        body = st["body"]
        path_var = tk.StringVar(master=self.root, value=cur)
        err_var = tk.StringVar(master=self.root, value="")
        state = {"dir": cur, "entries": []}
        show_all = tk.BooleanVar(master=self.root, value=not bool(pats))

        top = tk.Frame(body, bg=CARD_BG)
        top.pack(fill=tk.X, pady=(2, 6))
        RoundButton(top, "Up", lambda: navigate(os.path.dirname(state["dir"]) or state["dir"]),
                    bg=CARD_BG, width=56, height=28).pack(side=tk.LEFT)
        RoundButton(top, "Home", lambda: navigate(os.path.expanduser("~")),
                    bg=CARD_BG, width=68, height=28).pack(side=tk.LEFT, padx=(4, 6))
        pent = _ui_entry(top, path_var, width=40, font=("Segoe UI", 9))
        pent.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=3)
        RoundButton(top, "Go", lambda: navigate(path_var.get()),
                    bg=CARD_BG, width=52, height=28).pack(side=tk.LEFT, padx=(4, 0))

        mid = tk.Frame(body, bg=CARD_BG)
        mid.pack(fill=tk.BOTH, expand=True)
        left = tk.Frame(mid, bg=CARD_BG)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 8))
        tk.Label(left, text="PLACES", bg=CARD_BG, fg=ACCENT,
                 font=("Segoe UI", 7, "bold")).pack(anchor="w", pady=(0, 2))
        places = _file_places()
        plb = tk.Listbox(left, width=18, height=8, bg=FIELD_BG, fg=FG, selectbackground=ACCENT,
                         selectforeground="#ffffff", relief=tk.FLAT, font=("Segoe UI", 9),
                         highlightthickness=1, highlightbackground=FIELD_EDGE, activestyle="none",
                         exportselection=False, bd=0)
        plb.pack(fill=tk.Y, expand=True)
        for _lbl, _pth in places:
            plb.insert(tk.END, _lbl)
        right = tk.Frame(mid, bg=CARD_BG)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        lhead = tk.Frame(right, bg=CARD_BG)
        lhead.pack(fill=tk.X)
        tk.Label(lhead, text="FOLDERS / FILES", bg=CARD_BG, fg=ACCENT,
                 font=("Segoe UI", 7, "bold")).pack(side=tk.LEFT)
        count_var = tk.StringVar(master=self.root, value="")
        tk.Label(lhead, textvariable=count_var, bg=CARD_BG, fg=MUTED,
                 font=("Segoe UI", 7)).pack(side=tk.RIGHT)
        lwrap = tk.Frame(right, bg=CARD_BG)
        lwrap.pack(fill=tk.BOTH, expand=True, pady=(2, 0))
        flb = tk.Listbox(lwrap, bg=FIELD_BG, fg=FG, selectbackground=ACCENT, selectforeground="#ffffff",
                         relief=tk.FLAT, font=("Segoe UI", 9), highlightthickness=1,
                         highlightbackground=FIELD_EDGE, activestyle="none", exportselection=False, bd=0)
        fvs = DarkScrollbar(lwrap, command=flb.yview, width=14, bg=FIELD_BG)
        flb.configure(yscrollcommand=fvs.set)
        flb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        fvs.pack(side=tk.RIGHT, fill=tk.Y, padx=(4, 0))

        frow = tk.Frame(body, bg=CARD_BG)
        frow.pack(fill=tk.X, pady=(6, 2))
        nent = None
        if mode in ("open", "save"):
            if pats:
                RoundCheck(frow, "Show all files (%s)" % (filetypes[0][0] if filetypes else "all"),
                           show_all, lambda: refresh(), bg=CARD_BG, font_size=8).pack(side=tk.LEFT)
            tk.Label(frow, text="File name", bg=CARD_BG, fg=DIM,
                     font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=((10 if pats else 0), 6))
            name_var = tk.StringVar(master=self.root, value=os.path.basename(initialfile or ""))
            nent = _ui_entry(frow, name_var, width=34, font=("Segoe UI", 9))
            nent.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=3)
        else:
            name_var = tk.StringVar(master=self.root, value="")
            tk.Label(frow, text="Open a folder from the list, then click Select folder.",
                     bg=CARD_BG, fg=DIM, font=("Segoe UI", 8)).pack(side=tk.LEFT)
        err_lbl = tk.Label(body, textvariable=err_var, bg=CARD_BG, fg=ERR, anchor="w",
                           font=("Segoe UI", 8))
        err_lbl.pack(fill=tk.X, pady=(2, 0))

        def set_err(msg):
            err_var.set(msg or "")

        def refresh():
            cur_dir = state["dir"]
            dirs, files, err = _file_list(cur_dir, None if show_all.get() else pats,
                                          include_files=(mode != "folder"))
            flb.delete(0, tk.END)
            state["entries"] = []
            try:
                parent = os.path.dirname(cur_dir)
                if parent and parent != cur_dir:
                    flb.insert(tk.END, "..")
                    state["entries"].append(("..", parent, True))
            except Exception:
                pass
            for nm in dirs:
                flb.insert(tk.END, nm + os.sep)
                state["entries"].append((nm, os.path.join(cur_dir, nm), True))
            for nm in files:
                flb.insert(tk.END, nm)
                state["entries"].append((nm, os.path.join(cur_dir, nm), False))
            count_var.set("%d folder%s, %d file%s" % (
                len(dirs), "" if len(dirs) == 1 else "s", len(files), "" if len(files) == 1 else "s"))
            path_var.set(cur_dir)
            if err:
                set_err(err)

        def navigate(path):
            path = (path or "").strip().strip('"')
            if not path:
                return
            if not os.path.isabs(path):
                path = os.path.join(state["dir"], path)
            path = os.path.abspath(path)
            if os.path.isfile(path):
                name_var.set(os.path.basename(path))
                state["dir"] = os.path.dirname(path)
                set_err("")
                refresh()
                return
            if not os.path.isdir(path):
                set_err("Folder not found: %s" % path)
                return
            state["dir"] = path
            set_err("")
            refresh()

        def place_click(_e=None):
            sel = plb.curselection()
            if sel and sel[0] < len(places):
                navigate(places[sel[0]][1])

        def file_click(_e=None):
            sel = flb.curselection()
            if not sel or sel[0] >= len(state["entries"]):
                return
            nm, full, isdir = state["entries"][sel[0]]
            if not isdir and nent is not None:
                name_var.set(nm)
            set_err("")

        def file_double(_e=None):
            sel = flb.curselection()
            if not sel or sel[0] >= len(state["entries"]):
                return
            nm, full, isdir = state["entries"][sel[0]]
            if isdir:
                navigate(full)
            else:
                name_var.set(nm)
                accept()

        def accept(_e=None):
            if mode == "folder":
                st["close"](state["dir"])
                return
            name = name_var.get().strip().strip('"')
            if not name:
                set_err("Type or select a file name.")
                return
            full = name if os.path.isabs(name) else os.path.join(state["dir"], name)
            full = os.path.abspath(full)
            if os.path.isdir(full):
                navigate(full)
                return
            if mode == "open":
                if not os.path.exists(full):
                    set_err("File not found: %s" % full)
                    return
                st["close"](full)
                return
            if defaultextension and not os.path.splitext(os.path.basename(full))[1]:
                full += defaultextension
            if os.path.exists(full):
                if not self._ui_confirm("The file already exists. Replace it?\n\n%s" % full,
                                        title="Confirm Save As", yes="Replace", no="Cancel"):
                    return
            st["close"](full)

        plb.bind("<<ListboxSelect>>", place_click)
        flb.bind("<<ListboxSelect>>", file_click)
        flb.bind("<Double-Button-1>", file_double)
        pent.bind("<Return>", lambda e: navigate(path_var.get()))
        if nent is not None:
            nent.bind("<Return>", lambda e: accept())
        foot = tk.Frame(st["card"], bg=CARD_BG)
        foot.pack(fill=tk.X, padx=16, pady=(4, 12))
        ok_label = {"open": "Open", "save": "Save", "folder": "Select folder"}[mode]
        RoundButton(foot, ok_label, accept, primary=True, bg=CARD_BG, width=116,
                    height=32).pack(side=tk.RIGHT)
        RoundButton(foot, "Cancel", lambda: st["close"](""), bg=CARD_BG, width=92,
                    height=32).pack(side=tk.RIGHT, padx=(0, 8))
        refresh()
        try:
            self.root.after(80, lambda: (nent or flb).focus_set())
        except Exception:
            pass
        try:
            self.root.wait_variable(var)
        except Exception:
            pass
        res = st.get("result")
        return res if isinstance(res, str) else ""

    def _ui_pick_open(self, title, initialdir=None, filetypes=None):
        return self._ui_file_dialog(title, mode="open", initialdir=initialdir, filetypes=filetypes)

    def _ui_pick_save(self, title, initialdir=None, initialfile="", defaultextension="", filetypes=None):
        return self._ui_file_dialog(title, mode="save", initialdir=initialdir, initialfile=initialfile,
                                    defaultextension=defaultextension, filetypes=filetypes)

    def _ui_pick_folder(self, title="Select folder", initialdir=None):
        return self._ui_file_dialog(title, mode="folder", initialdir=initialdir)

    def _ui_color_dialog(self, initial="#ffffff", title="Pick colour"):
        palette = [
            "#ffffff", "#d8d8d8", "#a9b0ba", "#5d6675", "#2b3038", "#0a0a0c", "#000000", "#c42b1c",
            "#ff5a4d", "#ff8c1a", "#ffb000", "#ffd166", "#fff275", "#c6e34e", "#7dff6a", "#2fd8ff",
            "#4da3ff", "#7c6cff", "#c06cff", "#ff6cc4", "#e13232", "#a61d1d", "#8a5a00", "#5a3b00",
            "#2b5d2b", "#1d3f5a", "#2b2f5d", "#4a2b5d", "#5d2b45", "#6b6b6b", "#b8b8b8", "#f2f2f2",
        ]
        var = tk.IntVar(master=self.root, value=0)
        st = self._open_modal(title, var=var)
        body = st["body"]
        chosen = {"color": _trail_color(initial, "#ffffff")}
        preview = tk.Frame(body, bg=chosen["color"], width=64, height=22, highlightthickness=1,
                           highlightbackground=CARD_EDGE)
        preview.pack(anchor="w", pady=(2, 6))
        grid = tk.Frame(body, bg=CARD_BG)
        grid.pack(anchor="w")
        hex_var = tk.StringVar(master=self.root, value=chosen["color"])

        def pick(c):
            chosen["color"] = c
            try:
                preview.configure(bg=c)
                hex_var.set(c)
            except Exception:
                pass
        for i, c in enumerate(palette):
            sw = tk.Frame(grid, bg=c, width=24, height=20, highlightthickness=1,
                          highlightbackground=CARD_EDGE, cursor="hand2")
            sw.grid(row=i // 8, column=i % 8, padx=2, pady=2)
            sw.bind("<Button-1>", lambda e, cc=c: pick(cc))
        row = tk.Frame(body, bg=CARD_BG)
        row.pack(fill=tk.X, pady=(8, 4))
        tk.Label(row, text="Hex", bg=CARD_BG, fg=DIM, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(0, 6))
        ent = _ui_entry(row, hex_var, width=12, font=("Consolas", 10))
        ent.pack(side=tk.LEFT, ipady=3)

        def typed(*_a):
            c = _trail_color(hex_var.get(), chosen["color"])
            chosen["color"] = c
            try:
                preview.configure(bg=c)
            except Exception:
                pass
        hex_var.trace_add("write", typed)
        foot = tk.Frame(st["card"], bg=CARD_BG)
        foot.pack(fill=tk.X, padx=16, pady=(4, 14))
        RoundButton(foot, "OK", lambda: st["close"](chosen["color"]), primary=True, bg=CARD_BG,
                    width=96, height=32).pack(side=tk.RIGHT)
        RoundButton(foot, "Cancel", lambda: st["close"](None), bg=CARD_BG, width=96,
                    height=32).pack(side=tk.RIGHT, padx=(0, 8))
        try:
            self.root.wait_variable(var)
        except Exception:
            pass
        return st.get("result")

    def _toplevel(self, key, title, geometry=None):
        """In-app panel (the toolbar stays visible, one panel at a time).

        Returns (body, new). ``body`` is a Frame filling the content area below the panel header
        (Back button + title); existing dialog code builds its widgets into ``body``. Only one
        panel is open at a time: opening another panel closes the previous one (running its
        registered WM_DELETE_WINDOW cleanup handler, if any).
        """
        w = self._popups.get(key)
        if w is not None:
            try:
                if w.winfo_exists():
                    return w, False
            except Exception:
                self._popups.pop(key, None)
        # one panel at a time: close any other open panel cleanly first
        for other in list(self._popups.keys()):
            if other != key:
                self._panel_active = other
                self._close_active_panel()
        host = getattr(self, "panel_host", None)
        if host is None:
            # Fallback for tests / very early calls: behave like a plain frame in the root
            body = _PanelBody(self.root, bg=BG)
            body.pack(fill=tk.BOTH, expand=True)
            self._popups[key] = body
            self._panel_active = key
            return body, True
        try:
            if host.winfo_manager():
                # stale layer without a registered panel: clear it
                for ch in list(host.winfo_children()):
                    try:
                        ch.destroy()
                    except Exception:
                        pass
        except Exception:
            pass
        outer = tk.Frame(host, bg=BG)
        outer.pack(fill=tk.BOTH, expand=True)
        head = tk.Frame(outer, bg=TOOLBAR_BG)
        head.pack(fill=tk.X, side=tk.TOP)
        tk.Frame(outer, bg=CARD_EDGE, height=1).pack(fill=tk.X, side=tk.TOP)
        back = RoundButton(head, "\u2190 Back", lambda k=key: self._back_to_main(k),
                           accent=True, bg=TOOLBAR_BG, width=88, height=26, font_size=9)
        back.pack(side=tk.LEFT, padx=(10, 10), pady=6)
        tk.Label(head, text=title, bg=TOOLBAR_BG, fg=FG,
                 font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)
        body = _PanelBody(outer, bg=BG)
        body.pack(fill=tk.BOTH, expand=True)
        body._panel_outer = outer
        body._panel_key = key
        body._panel_title = title
        self._popups[key] = body
        self._panel_active = key
        try:
            host.place(relx=0, rely=0, relwidth=1.0, relheight=1.0)
            host.lift()
        except Exception:
            pass
        return body, True

    def _close_popup(self, key, w=None):
        cur = self._popups.pop(key, None)
        if key == "bigscreen":
            self.big_label = None
            self.big_photo = None
        if cur is not None:
            if getattr(self, "_panel_active", None) == key:
                self._panel_active = None
            outer = getattr(cur, "_panel_outer", None)
            try:
                if outer is not None and outer.winfo_exists():
                    outer.destroy()
                else:
                    cur.destroy()
            except Exception:
                pass
        if not self._popups:
            if getattr(self, "_panel_active", None) == key:
                self._panel_active = None
            host = getattr(self, "panel_host", None)
            if host is not None:
                try:
                    host.place_forget()
                except Exception:
                    pass

    def _close_active_panel(self):
        """Close the open panel using its registered cleanup handler when it has one."""
        key = getattr(self, "_panel_active", None)
        if not key:
            # fall back to whatever is in _popups
            keys = list(getattr(self, "_popups", {}) or {})
            if not keys:
                return "break"
            key = keys[-1]
        body = self._popups.get(key)
        if body is None:
            self._panel_active = None
            return "break"
        handler = getattr(body, "close_handler", None)
        if handler is not None:
            try:
                handler()
            except Exception:
                pass
        if self._popups.get(key) is body:
            self._close_popup(key, body)
        return "break"

    def _back_to_main(self, key=None):
        if key is not None and getattr(self, "_panel_active", None) not in (None, key):
            return "break"
        if getattr(self, "_panel_active", None) == key or key is None:
            return self._close_active_panel()
        return "break"

    def _plain_button(self, parent, name, label=None):
        text = label or self.meta.get("buttons", {}).get(name, _pretty(name))
        b = tk.Button(parent, text=text, wraplength=150, justify=tk.CENTER, bg="#333333", fg="#ededed",
                      activebackground="#4b4b4b", activeforeground="#ffffff", relief=tk.FLAT,
                      font=("Segoe UI", 9), command=lambda n=name: self.tap_button(n))
        if name not in self.available:
            b.configure(state=tk.DISABLED, bg="#252525", fg="#666666")
        return b

    # ------------------------------------------------------------ macros
    def _macro_ui_call(self):
        cb = getattr(self, "_macro_ui_refresh", None)
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def _macro_record_step(self, step):
        """Append one recorded action to the active macro (merging quick knob/dial turns)."""
        idx = self._macro_recording
        if idx is None or not (0 <= idx < len(self.macros)):
            return
        now = time.monotonic()
        delay = 0 if not self._macro_record_last_t else int(round((now - self._macro_record_last_t) * 1000))
        delay = max(0, min(10000, delay))
        m = self.macros[idx]
        steps = m.setdefault("steps", [])
        typ = step.get("type")
        prev = steps[-1] if steps else None
        merged = False
        if prev is not None and delay <= 200 and typ in ("turn", "dial") and prev.get("type") == typ:
            if typ == "turn" and prev.get("name") == step.get("name"):
                prev["steps"] = int(prev.get("steps", 0)) + int(step.get("steps", 0))
                merged = True
            elif typ == "dial":
                prev["delta"] = int(prev.get("delta", 0)) + int(step.get("delta", 0))
                merged = True
        if not merged:
            item = dict(step)
            item["delay"] = delay
            steps.append(item)
        if len(steps) > 2000:
            del steps[:len(steps) - 2000]
        self._macro_record_last_t = now
        self._macro_ui_call()

    def _macro_start_recording(self, idx=None):
        if self._macro_playing:
            self._macro_stop_playback()
        if idx is None:
            idx = self.macro_selected
        if not (0 <= idx < len(self.macros)):
            return
        self._macro_recording = idx
        self._macro_record_last_t = 0.0
        self.set_status("Recording macro '%s' - use the controls, then click Macros to stop" %
                        self.macros[idx].get("name", ""))
        self._macro_ui_call()

    def _macro_stop_recording(self, save=True):
        if self._macro_recording is None:
            return
        idx = self._macro_recording
        self._macro_recording = None
        self._macro_record_last_t = 0.0
        if save:
            save_macros(self.macros)
        if 0 <= idx < len(self.macros):
            name = self.macros[idx].get("name", "")
            n = len(self.macros[idx].get("steps", []))
            self.set_status("Macro '%s': %d step%s" % (name, n, "" if n == 1 else "s"))
        self._macro_ui_call()

    def _macro_stop_playback(self):
        stop = getattr(self, "_macro_play_stop", None)
        if stop is not None:
            stop.set()
            self.set_status("Stopping macro...")

    def _macro_play_selected(self, idx=None):
        if self._macro_recording is not None:
            self._macro_stop_recording(save=True)
        if self._macro_playing:
            return
        if idx is None:
            idx = self.macro_selected
        if not (0 <= idx < len(self.macros)):
            return
        macro = json.loads(json.dumps(self.macros[idx]))
        if not macro.get("steps"):
            self.set_status("Macro '%s' has no steps" % macro.get("name", ""))
            return
        stop = threading.Event()
        self._macro_play_stop = stop
        self._macro_playing = True
        self._macro_play_text = "Playing '%s'..." % macro.get("name", "")
        self.set_status("Playing macro: %s" % macro.get("name", ""))
        t = threading.Thread(target=self._macro_play_worker, args=(macro, stop), daemon=True)
        self._macro_play_thread = t
        self._macro_ui_call()
        t.start()

    def _macro_run_step(self, step):
        typ = step.get("type")
        if typ == "wait":
            return
        if typ == "button":
            name = str(step.get("name", ""))
            hold = max(1, min(10000, int(step.get("hold", 60) or 60)))
            self._mark_local_action(name)
            self.conn.button(name, hold=hold)
        elif typ == "button_down":
            name = str(step.get("name", ""))
            self._mark_local_action(name)
            self.conn.button(name, action="down")
        elif typ == "button_up":
            name = str(step.get("name", ""))
            self._mark_local_action(name)
            self.conn.button(name, action="up")
        elif typ == "turn":
            name = str(step.get("name", ""))
            steps = int(step.get("steps", 0) or 0)
            if not steps:
                return
            touch = name + "-TOUCH"
            has_touch = touch in getattr(self, "available", set())
            self._mark_local_action(name, touch if has_touch else "")
            if has_touch:
                self.conn.button(touch, action="down")
            try:
                remain = steps
                while remain:
                    chunk = max(-64, min(64, remain))
                    self.conn.turn(name, chunk)
                    remain -= chunk
            finally:
                if has_touch:
                    self.conn.button(touch, action="up")
        elif typ == "dial":
            remain = int(step.get("delta", 0) or 0)
            self._mark_local_action("DIAL", "CURSOR-CENTRE", "CURSOR-CENTRE-2")
            while remain:
                chunk = max(-63, min(63, remain))
                self.conn.dial(chunk)
                remain -= chunk
        elif typ == "touch_down":
            x = max(0, min(1279, int(step.get("x", 0) or 0)))
            y = max(0, min(799, int(step.get("y", 0) or 0)))
            self.conn.touch_down(x, y)
        elif typ == "touch_move":
            x = max(0, min(1279, int(step.get("x", 0) or 0)))
            y = max(0, min(799, int(step.get("y", 0) or 0)))
            self.conn.touch_move(x, y)
        elif typ == "touch_up":
            self.conn.touch_up()
        else:
            raise RuntimeError("Unknown macro step type: %r" % (typ,))

    def _macro_play_worker(self, macro, stop):
        name = macro.get("name", "")
        steps = macro.get("steps", [])
        loop = bool(macro.get("loop"))
        error = None
        try:
            while not stop.is_set():
                for i, step in enumerate(steps):
                    if stop.is_set():
                        break
                    try:
                        delay = max(0, min(60000, int(step.get("delay", 0) or 0))) / 1000.0
                    except Exception:
                        delay = 0.0
                    if delay and stop.wait(delay):
                        break
                    if stop.is_set():
                        break
                    self._macro_play_text = "Playing '%s' - step %d/%d" % (name, i + 1, len(steps))
                    self.post(self._macro_ui_call)
                    self._macro_run_step(step)
                if stop.is_set() or not loop:
                    break
                if stop.wait(0.05):
                    break
        except Exception as e:
            error = str(e)
        stopped = stop.is_set()
        self.post(lambda: self._macro_play_finished(name, error, stopped))

    def _macro_play_finished(self, name, error, stopped):
        self._macro_playing = False
        self._macro_play_stop = None
        self._macro_play_thread = None
        self._macro_play_text = ""
        if error:
            self.set_status("Macro '%s' failed: %s" % (name, error), error=True)
        elif stopped:
            self.set_status("Macro stopped: %s" % name)
        else:
            self.set_status("Macro finished: %s" % name)
        self._macro_ui_call()

    def _dialog_header(self, w, kicker, title, subtitle=None):
        head = tk.Frame(w, bg=BG)
        head.pack(fill=tk.X, padx=18, pady=(16, 12))
        tk.Label(head, text=kicker.upper(), bg=BG, fg=ACCENT,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w")
        tk.Label(head, text=title, bg=BG, fg=FG,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w", pady=(1, 0))
        if subtitle:
            tk.Label(head, text=subtitle, bg=BG, fg=DIM, justify=tk.LEFT,
                     font=("Segoe UI", 9)).pack(anchor="w", pady=(3, 0))
        return head

    def open_all_buttons(self):
        w, new = self._toplevel("all", "MPC buttons - full profile", "840x700")
        if not new:
            return
        for child in w.winfo_children():
            child.destroy()
        self._dialog_header(w, "Hardware profile", "All MPC buttons",
                            "Every button in buttons.conf. Left-click sends a press; right-click holds/latches "
                            "until released. Use the search box to filter by name.")
        card, body = _ui_card(w, None, {"fill": "both", "expand": True, "padx": 18, "pady": (0, 16)})
        srow = tk.Frame(body, bg=CARD_BG)
        srow.pack(fill=tk.X, pady=(0, 8))
        tk.Label(srow, text="Search", bg=CARD_BG, fg=FG, font=("Segoe UI", 9)).pack(side=tk.LEFT)
        query_var = tk.StringVar()
        search_ent = _ui_entry(srow, query_var, width=30, font=("Segoe UI", 10))
        search_ent.pack(side=tk.LEFT, padx=(8, 0), ipady=4)
        count_var = tk.StringVar()
        tk.Label(srow, textvariable=count_var, bg=CARD_BG, fg=MUTED,
                 font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(10, 0))
        sf = ScrollFrame(body, bg=CARD_BG)
        sf.pack(fill=tk.BOTH, expand=True)
        grid = tk.Frame(sf.inner, bg=CARD_BG)
        grid.pack(fill=tk.X, padx=0, pady=0)
        cols = 3
        for c in range(cols):
            grid.grid_columnconfigure(c, weight=1, uniform="btn")
        items = []
        for name in self.buttons:
            text = self.meta.get("buttons", {}).get(name, _pretty(name))
            b = RoundButton(grid, text, lambda n=name: self.tap_button(n), bg=CARD_BG,
                            width=250, height=44, wrap=230, accent=(name in self.latched))
            if name not in self.available:
                b.set_enabled(False)
            b.bind("<Button-3>", lambda e, n=name, ww=b: self.toggle_latch(n, ww))
            b.bind("<MouseWheel>", lambda e, sf=sf: sf.canvas.yview_scroll(int(-e.delta / 120), "units"))
            items.append((name, str(text), b))

        def apply_filter(*_a):
            q = query_var.get().strip().lower()
            row = col = shown = 0
            for name, text, b in items:
                hay = (name + " " + text).lower()
                if q and q not in hay:
                    b.grid_remove()
                    continue
                b.grid(row=row, column=col, sticky="ew", padx=4, pady=3)
                shown += 1
                col += 1
                if col >= cols:
                    col = 0
                    row += 1
            count_var.set("%d / %d buttons" % (shown, len(items)))

        query_var.trace_add("write", apply_filter)
        apply_filter()
        sf.canvas.bind("<MouseWheel>", lambda e: sf.canvas.yview_scroll(int(-e.delta / 120), "units"), add="+")
        grid.bind("<MouseWheel>", lambda e: sf.canvas.yview_scroll(int(-e.delta / 120), "units"), add="+")
        try:
            search_ent.focus_set()
        except Exception:
            pass

    def open_qlink_modes(self):
        w, new = self._toplevel("qlink", "MPC Q-Link modes", "740x390")
        if not new:
            return
        self._dialog_header(w, "Q-Link bank", "Q-Link modes",
                            "For the Baglama+ screen mapping the MPC project should be in Screen mode.\n"
                            "The 4 LEDs above the panel's Q-LINK button show the current Q-Link bank.")
        for group, names in (
            ("Modes", ["QLINK-MODE-SCREEN", "QLINK-MODE-PROGRAM", "QLINK-MODE-PROJECT",
                       "QLINK-MODE-PAD-SCENE", "QLINK-MODE-PAD-PARAM"]),
            ("Bank", ["QLINK-BANK"]),
        ):
            card, body = _ui_card(w, group, {"fill": "x", "padx": 18, "pady": (0, 10)})
            for c in range(3):
                body.grid_columnconfigure(c, weight=1, uniform="qbtn")
            for i, name in enumerate(names):
                text = self.meta.get("buttons", {}).get(name, _pretty(name))
                b = RoundButton(body, text, lambda n=name: self.tap_button(n), bg=CARD_BG,
                                width=215, height=34, wrap=195)
                if name not in self.available:
                    b.set_enabled(False)
                b.grid(row=i // 3, column=i % 3, sticky="ew", padx=4, pady=4)

    @staticmethod
    def _format_macro_step(step, idx):
        delay = int(step.get("delay", 0) or 0)
        pre = "%dms  " % delay if delay else ""
        typ = step.get("type", "?")
        if typ == "button":
            desc = "Button %s (%d ms)" % (step.get("name", "?"), int(step.get("hold", 60) or 60))
        elif typ == "button_down":
            desc = "Hold %s" % step.get("name", "?")
        elif typ == "button_up":
            desc = "Release %s" % step.get("name", "?")
        elif typ == "turn":
            desc = "Turn %s %+d" % (step.get("name", "?"), int(step.get("steps", 0) or 0))
        elif typ == "dial":
            desc = "Data dial %+d" % int(step.get("delta", 0) or 0)
        elif typ == "touch_down":
            desc = "Touch down (%d, %d)" % (int(step.get("x", 0) or 0), int(step.get("y", 0) or 0))
        elif typ == "touch_move":
            desc = "Touch move (%d, %d)" % (int(step.get("x", 0) or 0), int(step.get("y", 0) or 0))
        elif typ == "touch_up":
            desc = "Touch up"
        elif typ == "wait":
            desc = "Wait"
        else:
            desc = str(typ)
        return "%2d. %s%s" % (idx + 1, pre, desc)

    def open_mixer(self):
        w, new = self._toplevel("mixer", "Mixer", "980x630")
        if not new:
            return
        for child in w.winfo_children():
            child.destroy()
        self._dialog_header(w, "Direct engine tap", "Mixer",
                            "Stereo mix of the MPC engine's 16 output pairs (Out 1/2..Out 31/32) for local playback "
                            "from the direct tap.")
        mixer = getattr(self, "mixer", None)
        if mixer is None:
            mixer = OutputMixer()
            self.mixer = mixer
            ta = getattr(self, "tap_audio", None)
            if ta is not None:
                try:
                    ta.set_mixer(mixer)
                except Exception:
                    pass

        def commit():
            c = load_config()
            c["mixer"] = mixer.snapshot()
            save_config(c)

        # Footer first: pack(side=BOTTOM) after the tall card got squeezed and cropped.
        foot = tk.Frame(w, bg=BG)
        foot.pack(side=tk.BOTTOM, fill=tk.X, padx=18, pady=(0, 14))

        card, body = _ui_card(w, "Output pairs  (MPC Out 1/2 .. Out 31/32)",
                              {"fill": "x", "padx": 18, "pady": (0, 10)})
        meter_var = tk.StringVar(value="Direct tap signal: waiting for data...")
        meter_label = tk.Label(body, textvariable=meter_var, bg=CARD_BG, fg=DIM, anchor="w",
                               font=("Consolas", 8))
        meter_label.pack(fill=tk.X, pady=(0, 4))
        row = tk.Frame(body, bg=CARD_BG)
        row.pack(anchor="w")
        strips = []
        for i in range(MIXER_PAIRS):
            s = MixerStrip(row, "%d/%d" % (2 * i + 1, 2 * i + 2), mixer, i, commit)
            s.pack(side=tk.LEFT, padx=1)
            strips.append(s)
        tk.Frame(row, bg=CARD_EDGE, width=1, height=MixerStrip.H).pack(side=tk.LEFT, padx=(8, 8), fill=tk.Y)
        ms = MixerStrip(row, "MASTER", mixer, None, commit)
        ms.pack(side=tk.LEFT, padx=1)
        strips.append(ms)
        tk.Label(body, text="Faders 0-200% (double-click = 100%), M = mute, S = solo, balance slider "
                            "(double-click = centre). Signal bars show each pair's peak before the fader "
                            "(master shows the mixed output), with peak-hold. Used when MPC audio source plays "
                            "the direct tap and MPC output pair = Mixer (all outputs); the MPC Virtual ASIO ring "
                            "still gets the raw 32 channels. USB audio and Link Audio carry a stereo mix only, "
                            "so this mixer applies to the direct tap.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=900,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(8, 0))

        def set_metering(on):
            for name in ("tap_audio", "usb_audio"):
                obj = getattr(self, name, None)
                if obj is not None:
                    try:
                        obj.metering = bool(on)
                    except Exception:
                        pass

        set_metering(True)
        poll = {"job": None, "alive": True}

        def tick():
            if not poll["alive"]:
                return
            try:
                if not w.winfo_exists():
                    poll["alive"] = False
                    return
            except Exception:
                poll["alive"] = False
                return
            now = time.monotonic()
            peaks, mixpk, live = ([0.0] * MIXER_PAIRS, 0.0, False)
            src = getattr(self, "audio", None)
            ta_ = getattr(self, "tap_audio", None)
            ua_ = getattr(self, "usb_audio", None)
            mode = "tap" if (src is ta_ and ta_ is not None) else ("usb" if (src is ua_ and ua_ is not None) else "other")
            # The mixer's own meters (tap: per-pair peaks; USB: stereo Out 1/2 on pair 0)
            if mode == "usb" and ua_ is not None and hasattr(ua_, "meters"):
                try:
                    peaks, mixpk, live = ua_.meters()
                except Exception:
                    pass
            elif mode == "tap" and ta_ is not None and hasattr(ta_, "meters"):
                try:
                    peaks, mixpk, live = ta_.meters()
                except Exception:
                    pass
            else:
                # Auto/other source: use whichever receiver has live meter data
                for name, obj in (("tap", ta_), ("usb", ua_)):
                    if obj is not None and hasattr(obj, "meters"):
                        try:
                            p_, x_, l_ = obj.meters()
                        except Exception:
                            continue
                        if l_:
                            peaks, mixpk, live, mode = p_, x_, True, name
                            break
            for i in range(MIXER_PAIRS):
                strips[i].update_meter(peaks[i], now)
            strips[MIXER_PAIRS].update_meter(mixpk, now)
            if mode == "usb":
                if live:
                    top = max(range(MIXER_PAIRS), key=lambda k: peaks[k])
                    loud = max(peaks[top] if peaks else 0.0, mixpk)
                    if loud > 0.0006:
                        ch_usb = int(getattr(ua_, "channels", 0) or 0) or 2
                        if peaks and peaks[top] > 0.0006:
                            top_txt = "Out %d/%d %.1f dBFS" % (2 * top + 1, 2 * top + 2,
                                                               20 * math.log10(peaks[top]))
                        else:
                            top_txt = "no pair signal"
                        meter_var.set("USB audio live (%d ch): mix %+.1f dBFS  \u00b7  loudest %s"
                                      % (ch_usb, 20 * math.log10(mixpk) if mixpk > 0.0006 else -120.0, top_txt))
                        meter_label.configure(fg=GREEN)
                    else:
                        meter_var.set("USB audio capture: no signal")
                        meter_label.configure(fg=MUTED)
                else:
                    meter_var.set("USB audio capture: no data yet - check MPC USB Audio capture / Output device")
                    meter_label.configure(fg=ACCENT)
            elif mode == "tap":
                if live:
                    top = max(range(MIXER_PAIRS), key=lambda k: peaks[k])
                    loud = max(peaks[top] if peaks else 0.0, mixpk)
                    if loud > 0.0006:
                        top_txt = ("%d/%d %.1f dBFS" % (2 * top + 1, 2 * top + 2, 20 * math.log10(peaks[top]))
                                   if peaks and peaks[top] > 0.0006 else "%d/%d silent" % (2 * top + 1, 2 * top + 2))
                        meter_var.set("Direct tap live (32 ch): mix %+.1f dBFS  ·  loudest Out %s"
                                      % (20 * math.log10(mixpk) if mixpk > 0.0006 else -120.0, top_txt))
                        meter_label.configure(fg=GREEN)
                    else:
                        meter_var.set("Direct tap live (32 ch): no signal on any pair")
                        meter_label.configure(fg=MUTED)
                else:
                    meter_var.set("Direct tap: no data - use MPC audio source = MPC outputs (direct tap, SSH) "
                                  "with playback on")
                    meter_label.configure(fg=ACCENT)
            else:
                meter_var.set("Audio source is a stereo link (Link Audio / Remote Screen): pair meters need "
                              "direct tap or USB audio")
                meter_label.configure(fg=ACCENT)
            try:
                poll["job"] = w.after(60, tick)
            except Exception:
                poll["alive"] = False

        def on_close():
            poll["alive"] = False
            try:
                if poll.get("job"):
                    w.after_cancel(poll["job"])
            except Exception:
                pass
            set_metering(False)
            self._close_popup("mixer", w)

        def reset():
            mixer.reset()
            commit()
            for s in strips:
                s.redraw()
            self.set_status("Mixer reset (Out 1/2 at 100%)")

        RoundButton(foot, "Reset mixer", reset, bg=BG, width=120, height=30).pack(side=tk.LEFT)
        RoundButton(foot, "Close", on_close, bg=BG, width=96, height=30).pack(side=tk.RIGHT)
        tk.Label(foot, text="Solo overrides mute on other channels; the mix clips at full scale. "
                            "Saved in config.json (mixer).",
                 bg=BG, fg=MUTED, font=("Segoe UI", 8), wraplength=680, justify=tk.LEFT).pack(side=tk.LEFT, padx=(12, 0))
        try:
            w.protocol("WM_DELETE_WINDOW", on_close)
        except Exception:
            pass
        tick()

    def open_favorites(self):
        w, new = self._toplevel("favorites", "Favorites", "980x700")
        if not new:
            return
        for child in w.winfo_children():
            child.destroy()
        self._dialog_header(w, "Panel", "Favorites",
                            "Quick actions shown as tiles in the side column, grouped into presets. Switch presets with "
                            "the left/right arrows on the Favorites card; click a tile to run it, right-click it to remove it.")
        body = tk.Frame(w, bg=BG)
        body.pack(fill=tk.BOTH, expand=True, padx=18, pady=(0, 14))
        left = tk.Frame(body, bg=BG)
        left.configure(width=430)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 10))
        left.pack_propagate(False)

        # ---- Presets card
        pc, pbody = _ui_card(left, "Presets", {"fill": "x", "pady": (0, 8)})
        pw_ = tk.Frame(pbody, bg=CARD_BG)
        pw_.pack(fill=tk.X)
        preset_lb = tk.Listbox(pw_, bg=FIELD_BG, fg=FG, selectbackground=ACCENT,
                               selectforeground="#ffffff", relief=tk.FLAT, font=("Segoe UI", 9),
                               highlightthickness=1, highlightbackground=FIELD_EDGE,
                               activestyle="none", exportselection=False, height=4)
        preset_lb.pack(fill=tk.X)
        pctl = tk.Frame(pbody, bg=CARD_BG)
        pctl.pack(fill=tk.X, pady=(6, 0))
        pname_var = tk.StringVar()
        pname_ent = _ui_entry(pctl, pname_var, width=16, font=("Segoe UI", 9))
        pname_ent.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=3)
        pbtns = tk.Frame(pbody, bg=CARD_BG)
        pbtns.pack(fill=tk.X, pady=(6, 0))
        for c in range(3):
            pbtns.grid_columnconfigure(c, weight=1, uniform="pbtn")
        tk.Label(pbody, text="Selecting a preset makes it the active one shown in the side column. Rename edits the "
                             "selected preset's name.", bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=390,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(6, 0))

        # ---- Favorites in the active preset
        fc, fbody = _ui_card(left, "Favorites in this preset", {"fill": "both", "expand": True})
        fwrap = tk.Frame(fbody, bg=CARD_BG)
        fwrap.pack(fill=tk.BOTH, expand=True)
        fav_lb = tk.Listbox(fwrap, bg=FIELD_BG, fg=FG, selectbackground=ACCENT,
                            selectforeground="#ffffff", relief=tk.FLAT, font=("Segoe UI", 9),
                            highlightthickness=1, highlightbackground=FIELD_EDGE,
                            activestyle="none", exportselection=False)
        lvs = DarkScrollbar(fwrap, command=fav_lb.yview, width=14, bg=FIELD_BG)
        fav_lb.configure(yscrollcommand=lvs.set)
        fav_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        lvs.pack(side=tk.RIGHT, fill=tk.Y, padx=(4, 0))
        lbtns = tk.Frame(fbody, bg=CARD_BG)
        lbtns.pack(fill=tk.X, pady=(8, 0))
        for c in range(4):
            lbtns.grid_columnconfigure(c, weight=1, uniform="favbtn")

        right, rbody = _ui_card(body, "Available actions", {"side": tk.LEFT, "fill": tk.BOTH, "expand": True})
        rwrap = tk.Frame(rbody, bg=CARD_BG)
        rwrap.pack(fill=tk.BOTH, expand=True)
        cat_lb = tk.Listbox(rwrap, bg=FIELD_BG, fg=FG, selectbackground=ACCENT,
                            selectforeground="#ffffff", relief=tk.FLAT, font=("Segoe UI", 9),
                            highlightthickness=1, highlightbackground=FIELD_EDGE,
                            activestyle="none", exportselection=False)
        rvs = DarkScrollbar(rwrap, command=cat_lb.yview, width=14, bg=FIELD_BG)
        cat_lb.configure(yscrollcommand=rvs.set)
        cat_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        rvs.pack(side=tk.RIGHT, fill=tk.Y, padx=(4, 0))
        rbtns = tk.Frame(rbody, bg=CARD_BG)
        rbtns.pack(fill=tk.X, pady=(8, 0))
        cat_items = []

        def select_preset(idx, save=True):
            if self._set_favorite_preset(idx):
                if save:
                    self._save_favorites_state()
                    self._redraw_side_column()

        def refresh_presets():
            preset_lb.delete(0, tk.END)
            names = self._favorite_preset_names()
            for i, name in enumerate(names):
                preset_lb.insert(tk.END, "%d. %s" % (i + 1, name))
            idx = int(getattr(self, "favorite_preset", 0) or 0)
            if names:
                idx = max(0, min(len(names) - 1, idx))
                preset_lb.selection_set(idx)
                preset_lb.see(idx)
                pname_var.set(names[idx])

        def refresh_favorites():
            fav_lb.delete(0, tk.END)
            for fav in self.favorites:
                title, cap = self._favorite_display(fav)
                fav_lb.insert(tk.END, "%s   (%s)" % (title, cap))

        def refresh_actions():
            cat_lb.delete(0, tk.END)
            cat_items.clear()
            for kind, name, title, cap in self._favorite_catalog():
                is_fav = any(f.get("type") == kind and f.get("name") == name for f in self.favorites)
                cat_lb.insert(tk.END, ("\u2713 " if is_fav else "    ") + "%s   (%s)" % (title, cap))
                cat_items.append((kind, name))

        def refresh_all():
            refresh_presets()
            refresh_favorites()
            refresh_actions()

        def preset_selected(event=None):
            cur = preset_lb.curselection()
            if not cur:
                return
            idx = int(cur[0])
            if idx != getattr(self, "favorite_preset", 0):
                select_preset(idx)
            pname_var.set(self._favorite_preset_names()[max(0, min(len(self._favorite_preset_names()) - 1, idx))])
            refresh_favorites()
            refresh_actions()

        def preset_new():
            names = self._favorite_preset_names()
            n = len(names) + 1
            used = {x.lower() for x in names}
            while ("preset %d" % n).lower() in used:
                n += 1
            nm = "Preset %d" % n
            self.favorite_presets.append({"name": nm, "favorites": []})
            self._set_favorite_preset(len(self.favorite_presets) - 1)
            self._save_favorites_state()
            self._redraw_side_column()
            self.set_status("Favorites preset added: %s" % nm)
            refresh_all()

        def preset_rename():
            try:
                idx = int(preset_lb.curselection()[0])
            except Exception:
                return
            name = pname_var.get().strip()
            if not name or not (0 <= idx < len(self.favorite_presets)):
                return
            self.favorite_presets[idx]["name"] = name
            self._save_favorites_state()
            self._redraw_side_column()
            self.set_status("Favorites preset renamed: %s" % name)
            refresh_presets()

        def preset_delete():
            presets = self.favorite_presets
            if len(presets) <= 1:
                self.set_status("Favorites: at least one preset is kept", error=True)
                return
            try:
                idx = int(preset_lb.curselection()[0])
            except Exception:
                idx = int(getattr(self, "favorite_preset", 0) or 0)
            idx = max(0, min(len(presets) - 1, idx))
            removed = presets.pop(idx)
            self._set_favorite_preset(min(idx, len(presets) - 1))
            self._save_favorites_state()
            self._redraw_side_column()
            self.set_status("Favorites preset removed: %s" % removed.get("name", ""))
            refresh_all()

        def add_selected(event=None):
            cur = cat_lb.curselection()
            if not cur:
                return
            kind, name = cat_items[int(cur[0])]
            if not any(f.get("type") == kind and f.get("name") == name for f in self.favorites):
                self.favorites.append({"type": kind, "name": name})
                self._save_favorites_state()
                self.set_status("Favorites: added %s" % self._favorite_display({"type": kind, "name": name})[0])
                self._redraw_side_column()
            refresh_favorites()
            refresh_actions()
            if self.favorites:
                fav_lb.selection_clear(0, tk.END)
                fav_lb.selection_set(len(self.favorites) - 1)
                fav_lb.see(len(self.favorites) - 1)

        def remove_selected():
            cur = fav_lb.curselection()
            if not cur:
                return
            idx = int(cur[0])
            if 0 <= idx < len(self.favorites):
                self.favorites.pop(idx)
                self._save_favorites_state()
                self._redraw_side_column()
            refresh_favorites()
            refresh_actions()
            if self.favorites:
                fav_lb.selection_set(min(idx, len(self.favorites) - 1))

        def move_selected(delta):
            cur = fav_lb.curselection()
            if not cur:
                return
            idx = int(cur[0])
            new_i = idx + delta
            if 0 <= new_i < len(self.favorites):
                self.favorites[idx], self.favorites[new_i] = self.favorites[new_i], self.favorites[idx]
                self._save_favorites_state()
                self._redraw_side_column()
            refresh_favorites()
            if 0 <= new_i < len(self.favorites):
                fav_lb.selection_clear(0, tk.END)
                fav_lb.selection_set(new_i)

        def run_selected(event=None):
            cur = fav_lb.curselection()
            if not cur:
                return
            idx = int(cur[0])
            if 0 <= idx < len(self.favorites):
                fav = self.favorites[idx]
                title, cap = self._favorite_display(fav)
                self._run_favorite(fav)
                self.set_status("Favorites: %s (%s)" % (title, cap))

        def add_recommended():
            n = self._favorites_add_recommended()
            refresh_favorites()
            refresh_actions()
            self.set_status("Favorites: added %d recommended action(s)" % n if n else
                            "Favorites: all recommended actions are already listed")

        def clear_all():
            if self.favorites:
                self.favorites.clear()
                self._save_favorites_state()
                self._redraw_side_column()
            refresh_favorites()
            refresh_actions()
            self.set_status("Favorites: cleared this preset")

        RoundButton(pbtns, "New preset", preset_new, accent=True, bg=CARD_BG, width=120, height=28).grid(
            row=0, column=0, sticky="ew", padx=2)
        RoundButton(pbtns, "Rename", preset_rename, bg=CARD_BG, width=110, height=28).grid(
            row=0, column=1, sticky="ew", padx=2)
        RoundButton(pbtns, "Delete", preset_delete, bg=CARD_BG, width=100, height=28).grid(
            row=0, column=2, sticky="ew", padx=2)
        RoundButton(lbtns, "Run", run_selected, primary=True, bg=CARD_BG, width=70, height=28).grid(
            row=0, column=0, sticky="ew", padx=2, pady=2)
        RoundButton(lbtns, "Remove", remove_selected, bg=CARD_BG, width=70, height=28).grid(
            row=0, column=1, sticky="ew", padx=2, pady=2)
        RoundButton(lbtns, "Up", lambda: move_selected(-1), bg=CARD_BG, width=70, height=28).grid(
            row=0, column=2, sticky="ew", padx=2, pady=2)
        RoundButton(lbtns, "Down", lambda: move_selected(1), bg=CARD_BG, width=70, height=28).grid(
            row=0, column=3, sticky="ew", padx=2, pady=2)
        RoundButton(rbtns, "Add selected", add_selected, accent=True, bg=CARD_BG, width=110, height=28).pack(
            side=tk.LEFT, padx=(0, 6))
        RoundButton(rbtns, "Add recommended", add_recommended, bg=CARD_BG, width=130, height=28).pack(
            side=tk.LEFT, padx=(0, 6))
        RoundButton(rbtns, "Clear all", clear_all, bg=CARD_BG, width=80, height=28).pack(
            side=tk.LEFT, padx=(0, 6))
        RoundButton(rbtns, "Close", lambda: self._close_popup("favorites", w), bg=CARD_BG, width=70, height=28).pack(
            side=tk.RIGHT)
        tk.Label(rbody, text="Double-click an action to add it to the selected preset. \u2713 marks actions already in "
                             "it. Shift functions are the red labels printed under (or on) each panel button. New users "
                             "start with no favorites; Add recommended fills the usual ones.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=440,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(6, 0))
        preset_lb.bind("<<ListboxSelect>>", preset_selected)
        fav_lb.bind("<Double-Button-1>", run_selected)
        cat_lb.bind("<Double-Button-1>", add_selected)
        refresh_all()

    def open_macros(self):
        w, new = self._toplevel("macros", "Macros", "940x680")
        if not new:
            return
        if not self.macros:
            self.macros = [{"name": "Macro 1", "loop": False, "steps": []}]
            self.macro_selected = 0
            save_macros(self.macros)
        self.macro_selected = max(0, min(self.macro_selected, len(self.macros) - 1))
        self._dialog_header(w, "Automation", "Macros",
                            "Record a sequence of controls, play it back, and remove or edit steps.")

        body = tk.Frame(w, bg=BG)
        body.pack(fill=tk.BOTH, expand=True, padx=18, pady=(0, 14))
        left, lbody = _ui_card(body, "Macros", {"side": tk.LEFT, "fill": tk.Y, "padx": (0, 10)})
        left.configure(width=232)
        left.pack_propagate(False)
        lwrap = tk.Frame(lbody, bg=CARD_BG)
        lwrap.pack(fill=tk.BOTH, expand=True)
        macro_lb = tk.Listbox(lwrap, bg=FIELD_BG, fg=FG, selectbackground=ACCENT,
                              selectforeground="#ffffff", relief=tk.FLAT, font=("Segoe UI", 9),
                              highlightthickness=1, highlightbackground=FIELD_EDGE,
                              activestyle="none", exportselection=False)
        lvs = DarkScrollbar(lwrap, command=macro_lb.yview, width=14, bg=FIELD_BG)
        macro_lb.configure(yscrollcommand=lvs.set)
        macro_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        lvs.pack(side=tk.RIGHT, fill=tk.Y, padx=(4, 0))
        lbtns = tk.Frame(lbody, bg=CARD_BG)
        lbtns.pack(fill=tk.X, pady=(8, 0))
        for c in range(3):
            lbtns.grid_columnconfigure(c, weight=1)

        right = tk.Frame(body, bg=BG)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        top, tbody = _ui_card(right, "Selected macro", {"fill": "x", "pady": (0, 10)})
        name_row = tk.Frame(tbody, bg=CARD_BG)
        name_row.pack(fill=tk.X)
        tk.Label(name_row, text="Name", bg=CARD_BG, fg=FG, font=("Segoe UI", 9)).pack(side=tk.LEFT)
        name_var = tk.StringVar()
        name_ent = _ui_entry(name_row, name_var, width=26, font=("Segoe UI", 10))
        name_ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 0), ipady=4)

        ctl = tk.Frame(tbody, bg=CARD_BG)
        ctl.pack(fill=tk.X, pady=(8, 0))
        record_btn = RoundButton(ctl, "Record", None, primary=True, bg=CARD_BG, width=122, height=30)
        play_btn = RoundButton(ctl, "Play", None, accent=True, bg=CARD_BG, width=72, height=30)
        stop_btn = RoundButton(ctl, "Stop", None, bg=CARD_BG, width=64, height=30)
        close_btn = RoundButton(ctl, "Close", None, bg=CARD_BG, width=72, height=30)
        loop_var = tk.BooleanVar(value=False)
        record_btn.pack(side=tk.LEFT, padx=(0, 6))
        play_btn.pack(side=tk.LEFT, padx=(0, 6))
        stop_btn.pack(side=tk.LEFT, padx=(0, 6))
        RoundCheck(ctl, "Loop", loop_var, None, bg=CARD_BG).pack(side=tk.LEFT, padx=(4, 0))
        close_btn.pack(side=tk.RIGHT)

        macro_status_var = tk.StringVar()
        tk.Label(tbody, textvariable=macro_status_var, bg=CARD_BG, fg=DIM, justify=tk.LEFT,
                 wraplength=620, font=("Segoe UI", 8)).pack(anchor="w", pady=(6, 0))

        steps_card, sbody = _ui_card(right, "Steps", {"fill": "both", "expand": True})
        swrap = tk.Frame(sbody, bg=CARD_BG)
        swrap.pack(fill=tk.BOTH, expand=True)
        step_lb = tk.Listbox(swrap, bg=FIELD_BG, fg=FG, selectbackground=ACCENT,
                             selectforeground="#ffffff", relief=tk.FLAT, font=("Consolas", 9),
                             highlightthickness=1, highlightbackground=FIELD_EDGE,
                             activestyle="none", exportselection=False)
        svs = DarkScrollbar(swrap, command=step_lb.yview, width=14, bg=FIELD_BG)
        step_lb.configure(yscrollcommand=svs.set)
        step_lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        svs.pack(side=tk.RIGHT, fill=tk.Y, padx=(4, 0))
        sbtns = tk.Frame(sbody, bg=CARD_BG)
        sbtns.pack(fill=tk.X, pady=(8, 0))

        syncing = {"v": False}

        def current_macro():
            if 0 <= self.macro_selected < len(self.macros):
                return self.macros[self.macro_selected]
            return None

        def selected_step():
            cur = step_lb.curselection()
            return int(cur[0]) if cur else None

        def refresh_macro_list():
            syncing["v"] = True
            macro_lb.delete(0, tk.END)
            for i, m in enumerate(self.macros):
                prefix = "REC  " if self._macro_recording == i else ""
                macro_lb.insert(tk.END, prefix + m.get("name", "Macro"))
            if self.macros:
                idx = max(0, min(len(self.macros) - 1, self.macro_selected))
                macro_lb.selection_set(idx)
                macro_lb.see(idx)
            syncing["v"] = False

        def refresh_steps(select_idx=None, select_last=False):
            step_lb.delete(0, tk.END)
            m = current_macro()
            steps = m.get("steps", []) if m else []
            for i, st in enumerate(steps):
                step_lb.insert(tk.END, self._format_macro_step(st, i))
            if select_idx is not None and 0 <= select_idx < len(steps):
                step_lb.selection_set(select_idx)
                step_lb.see(select_idx)
            elif select_last and steps:
                step_lb.selection_set(len(steps) - 1)
                step_lb.see(len(steps) - 1)

        def update_controls():
            m = current_macro()
            n = len(m.get("steps", [])) if m else 0
            record_btn.set_text("Stop recording" if self._macro_recording is not None else "Record")
            record_btn.set_enabled(not self._macro_playing and bool(self.macros))
            play_btn.set_enabled(bool(m) and n > 0 and not self._macro_playing)
            stop_btn.set_enabled(self._macro_playing)
            if self._macro_recording is not None and 0 <= self._macro_recording < len(self.macros):
                rm = self.macros[self._macro_recording]
                text = "Recording '%s' - %d step(s). Use the controls, then click Stop recording." % (
                    rm.get("name", ""), len(rm.get("steps", [])))
            elif self._macro_playing:
                text = self._macro_play_text or "Playing..."
            elif m:
                text = "%d step(s), %s." % (n, "looping" if m.get("loop") else "play once")
            else:
                text = "No macro selected."
            macro_status_var.set(text)

        def load_selected():
            m = current_macro()
            syncing["v"] = True
            if m:
                name_var.set(m.get("name", ""))
                loop_var.set(bool(m.get("loop", False)))
            else:
                name_var.set("")
                loop_var.set(False)
            syncing["v"] = False
            refresh_macro_list()
            refresh_steps()
            update_controls()

        def ui_refresh():
            try:
                if not w.winfo_exists():
                    return
            except Exception:
                return
            refresh_macro_list()
            refresh_steps(select_last=(self._macro_recording is not None))
            update_controls()

        self._macro_ui_refresh = ui_refresh

        def on_select(event=None):
            if syncing["v"]:
                return
            cur = macro_lb.curselection()
            if not cur:
                return
            idx = int(cur[0])
            if idx == self.macro_selected:
                return
            if self._macro_recording is not None:
                self._macro_stop_recording(save=True)
            self.macro_selected = idx
            load_selected()

        def unique_name(base):
            names = {m.get("name", "") for m in self.macros}
            if base not in names:
                return base
            k = 2
            while "%s %d" % (base, k) in names:
                k += 1
            return "%s %d" % (base, k)

        def new_macro():
            if self._macro_recording is not None:
                self._macro_stop_recording(save=True)
            if self._macro_playing:
                self._macro_stop_playback()
            self.macros.append({"name": unique_name("Macro 1"), "loop": False, "steps": []})
            self.macro_selected = len(self.macros) - 1
            save_macros(self.macros)
            load_selected()
            name_ent.focus_set()

        def copy_macro():
            m = current_macro()
            if not m:
                return
            if self._macro_recording is not None:
                self._macro_stop_recording(save=True)
            if self._macro_playing:
                self._macro_stop_playback()
            self.macros.append({"name": unique_name(m.get("name", "Macro") + " copy"),
                                "loop": bool(m.get("loop")),
                                "steps": json.loads(json.dumps(m.get("steps", [])))})
            self.macro_selected = len(self.macros) - 1
            save_macros(self.macros)
            load_selected()

        def delete_macro():
            if not current_macro():
                return
            name = self.macros[self.macro_selected].get("name", "")
            if not self._ui_confirm("Delete macro '%s'?" % name, title="Delete macro",
                                    yes="Delete", no="Cancel"):
                return
            if self._macro_recording is not None:
                self._macro_stop_recording(save=True)
            if self._macro_playing:
                self._macro_stop_playback()
            del self.macros[self.macro_selected]
            self.macro_selected = max(0, min(self.macro_selected, len(self.macros) - 1))
            save_macros(self.macros)
            refresh_macro_list()
            load_selected()

        def name_changed(event=None):
            if syncing["v"]:
                return
            m = current_macro()
            if not m:
                return
            nm = name_var.get().strip()
            if not nm:
                return
            m["name"] = nm
            save_macros(self.macros)
            idx = self.macro_selected
            if 0 <= idx < len(self.macros):
                syncing["v"] = True
                macro_lb.delete(idx)
                prefix = "REC  " if self._macro_recording == idx else ""
                macro_lb.insert(idx, prefix + nm)
                macro_lb.selection_set(idx)
                syncing["v"] = False
            update_controls()

        def loop_changed():
            if syncing["v"]:
                return
            m = current_macro()
            if not m:
                return
            m["loop"] = bool(loop_var.get())
            save_macros(self.macros)
            update_controls()

        def record_click():
            if self._macro_recording is not None:
                self._macro_stop_recording(save=True)
            else:
                if self._macro_playing:
                    self._macro_stop_playback()
                if not self.macros:
                    new_macro()
                self._macro_start_recording(self.macro_selected)
                try:
                    w.withdraw()
                except Exception:
                    pass
            update_controls()

        def play_click():
            if not current_macro():
                return
            if self._macro_recording is not None:
                self._macro_stop_recording(save=True)
            if not self._macro_playing:
                self._macro_play_selected(self.macro_selected)
            update_controls()

        def stop_click():
            if self._macro_recording is not None:
                self._macro_stop_recording(save=True)
            if self._macro_playing:
                self._macro_stop_playback()
            update_controls()

        def remove_steps():
            if self._macro_recording is not None:
                return
            m = current_macro()
            if not m:
                return
            cur = list(step_lb.curselection())
            if not cur:
                return
            steps = m.get("steps", [])
            for i in reversed(cur):
                if 0 <= i < len(steps):
                    del steps[i]
            save_macros(self.macros)
            refresh_steps()
            update_controls()

        def move_step(delta):
            if self._macro_recording is not None:
                return
            m = current_macro()
            if not m:
                return
            cur = step_lb.curselection()
            if len(cur) != 1:
                return
            i = int(cur[0])
            steps = m.get("steps", [])
            j = i + delta
            if not (0 <= j < len(steps)):
                return
            steps[i], steps[j] = steps[j], steps[i]
            save_macros(self.macros)
            refresh_steps(select_idx=j)
            update_controls()

        def add_wait():
            if self._macro_recording is not None:
                return
            m = current_macro()
            if not m:
                return
            steps = m.setdefault("steps", [])
            steps.append({"type": "wait", "delay": 500})
            save_macros(self.macros)
            refresh_steps(select_last=True)
            update_controls()

        def open_step_editor(step_index):
            if self._macro_recording is not None:
                return
            m = current_macro()
            if not m:
                return
            steps = m.get("steps", [])
            if not (0 <= step_index < len(steps)):
                return
            step = steps[step_index]
            typ = step.get("type", "")
            mst = self._open_modal("Edit macro step")
            ed = mst["body"]
            head = tk.Frame(ed, bg=CARD_BG)
            head.pack(fill=tk.X, pady=(2, 8))
            tk.Label(head, text="STEP %d" % (step_index + 1), bg=CARD_BG, fg=ACCENT,
                     font=("Segoe UI", 8, "bold")).pack(anchor="w")
            tk.Label(head, text=self._format_macro_step(step, step_index), bg=CARD_BG, fg=FG,
                     font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(2, 0))
            card, ebody = _ui_card(ed, "Values", {"fill": "x", "pady": (0, 10)})
            vars_ = {}
            entries = []

            def add_field(label, key, value):
                v = tk.StringVar(value=str(value))
                vars_[key] = v
                tk.Label(ebody, text=label, bg=CARD_BG, fg=DIM,
                         font=("Segoe UI", 8)).pack(anchor="w", pady=(4, 1))
                e = _ui_entry(ebody, v, width=24, font=("Segoe UI", 10))
                e.pack(fill=tk.X, ipady=4)
                entries.append(e)
                return e

            add_field("Delay before this step (ms)", "delay", step.get("delay", 0))
            if typ == "button":
                add_field("Button profile name", "name", step.get("name", ""))
                add_field("Hold time (ms)", "hold", step.get("hold", 60))
            elif typ in ("button_down", "button_up"):
                add_field("Button profile name", "name", step.get("name", ""))
            elif typ == "turn":
                add_field("Knob profile name", "name", step.get("name", "QLINK1"))
                add_field("Steps (positive or negative)", "steps", step.get("steps", 1))
            elif typ == "dial":
                add_field("Dial delta (positive or negative)", "delta", step.get("delta", 1))
            elif typ in ("touch_down", "touch_move"):
                add_field("Screen X (0-1279)", "x", step.get("x", 0))
                add_field("Screen Y (0-799)", "y", step.get("y", 0))
            if typ in ("button", "button_down", "button_up", "turn"):
                tk.Label(ebody, text="Names come from buttons.conf, e.g. PAD-1, ERASE, QLINK1.",
                         bg=CARD_BG, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(4, 0))
            bf = tk.Frame(ed, bg=CARD_BG)
            bf.pack(fill=tk.X, pady=(0, 2))

            def save_step():
                try:
                    delay = int(float(vars_["delay"].get().strip() or "0"))
                except Exception:
                    self._ui_error("Delay must be a whole number of milliseconds.", title="Edit macro step")
                    return
                ns = dict(step)
                ns["delay"] = max(0, min(60000, delay))
                try:
                    if typ == "button":
                        ns["name"] = vars_["name"].get().strip()
                        ns["hold"] = max(1, min(10000, int(float(vars_["hold"].get().strip() or "60"))))
                        if not ns["name"]:
                            raise ValueError("button name")
                    elif typ in ("button_down", "button_up"):
                        ns["name"] = vars_["name"].get().strip()
                        if not ns["name"]:
                            raise ValueError("button name")
                    elif typ == "turn":
                        ns["name"] = vars_["name"].get().strip()
                        ns["steps"] = max(-10000, min(10000, int(float(vars_["steps"].get().strip() or "0"))))
                        if not ns["name"]:
                            raise ValueError("knob name")
                    elif typ == "dial":
                        ns["delta"] = max(-10000, min(10000, int(float(vars_["delta"].get().strip() or "0"))))
                    elif typ in ("touch_down", "touch_move"):
                        ns["x"] = max(0, min(1279, int(float(vars_["x"].get().strip() or "0"))))
                        ns["y"] = max(0, min(799, int(float(vars_["y"].get().strip() or "0"))))
                except Exception:
                    self._ui_error("Check the step values (numbers / profile name).", title="Edit macro step")
                    return
                steps[step_index] = ns
                save_macros(self.macros)
                mst["close"](True)
                refresh_steps(select_idx=step_index)
                update_controls()

            RoundButton(bf, "Save", save_step, primary=True, bg=CARD_BG, width=100, height=32).pack(side=tk.RIGHT)
            RoundButton(bf, "Cancel", lambda: mst["close"](None), bg=CARD_BG, width=92,
                        height=32).pack(side=tk.RIGHT, padx=(0, 8))
            for e in entries:
                e.bind("<Return>", lambda ev: save_step())
            if entries:
                try:
                    self.root.after(70, lambda: entries[0].focus_set())
                except Exception:
                    pass

        def edit_selected():
            idx = selected_step()
            if idx is not None:
                open_step_editor(idx)

        def close_macros():
            try:
                if self._macro_recording is not None:
                    self._macro_stop_recording(save=True)
                if self._macro_playing:
                    self._macro_stop_playback()
            except Exception:
                pass
            self._macro_ui_refresh = None
            self._close_popup("macros", w)
            return "break"

        macro_lb.bind("<<ListboxSelect>>", on_select)
        step_lb.bind("<Double-Button-1>", lambda e: edit_selected())
        name_ent.bind("<KeyRelease>", name_changed)
        # Loop checkbox needs the real handler after creation
        try:
            for child in ctl.winfo_children():
                if isinstance(child, RoundCheck):
                    child.command = loop_changed
        except Exception:
            pass
        record_btn.command = record_click
        play_btn.command = play_click
        stop_btn.command = stop_click
        close_btn.command = close_macros

        new_btn = RoundButton(lbtns, "New", new_macro, bg=CARD_BG, width=62, height=26)
        copy_btn = RoundButton(lbtns, "Copy", copy_macro, bg=CARD_BG, width=62, height=26)
        del_btn = RoundButton(lbtns, "Delete", delete_macro, bg=CARD_BG, width=62, height=26)
        new_btn.grid(row=0, column=0, sticky="ew", padx=(0, 2))
        copy_btn.grid(row=0, column=1, sticky="ew", padx=2)
        del_btn.grid(row=0, column=2, sticky="ew", padx=(2, 0))
        rm_btn = RoundButton(sbtns, "Remove", remove_steps, bg=CARD_BG, height=28)
        up_btn = RoundButton(sbtns, "Up", lambda: move_step(-1), bg=CARD_BG, height=28)
        dn_btn = RoundButton(sbtns, "Down", lambda: move_step(1), bg=CARD_BG, height=28)
        ed_btn = RoundButton(sbtns, "Edit...", edit_selected, bg=CARD_BG, height=28)
        wt_btn = RoundButton(sbtns, "Add wait", add_wait, bg=CARD_BG, height=28)
        for b in (rm_btn, up_btn, dn_btn, ed_btn, wt_btn):
            b.pack(side=tk.LEFT, padx=(0, 5))

        w.protocol("WM_DELETE_WINDOW", close_macros)
        w.bind("<Escape>", lambda e: close_macros())
        load_selected()

    def open_big_screen(self):
        w, new = self._toplevel("bigscreen", "MPC Live Screen (1280x800)", "1280x800")
        if not new:
            return
        self._big_fit = (0, 0)
        self.big_label = tk.Label(w, bg="#000000", fg="#888888", text="Waiting for MPC screen...",
                                  font=("Segoe UI", 12), bd=0, highlightthickness=0)
        self.big_label.pack(expand=True)
        self.big_label.bind("<ButtonPress-1>", self._big_down)
        self.big_label.bind("<B1-Motion>", self._big_move)
        self.big_label.bind("<ButtonRelease-1>", self._big_up)
        self.big_label.bind("<Button-3>", self._big_right)
        w.bind("<Button-3>", self._big_right)
        try:
            w.bind("<Configure>", lambda e: self._fit_big_screen(e.width, e.height), add="+")
        except Exception:
            pass
        self.big_label.configure(cursor="hand2")
        if HAVE_PIL and self._last_frame_pil is not None:
            self._update_big_screen(self._last_frame_pil)

    def _fit_big_screen(self, w, h):
        """Fit the 1280x800 Big screen centred in the panel, keeping its aspect ratio."""
        try:
            aw, ah = max(64, int(w) - 8), max(40, int(h) - 8)
            scale = min(aw / 1280.0, ah / 800.0)
            fw, fh = max(1, int(1280 * scale)), max(1, int(800 * scale))
        except Exception:
            return
        if getattr(self, "_big_fit", None) != (fw, fh):
            self._big_fit = (fw, fh)
            try:
                self.big_label.configure(width=fw, height=fh)
            except Exception:
                pass
            if getattr(self, "_last_frame_pil", None) is not None:
                try:
                    self._update_big_screen(self._last_frame_pil)
                except Exception:
                    pass

    def open_obs(self):
        if self._obs_server is None:
            server = None
            for port in (OBS_PORT, 0):
                try:
                    server = make_obs_server(self, port)
                    break
                except OSError:
                    server = None
            if server is None:
                self._ui_error("Could not start the local OBS output server.", title="OBS output")
                return
            self._obs_server = server
            actual = server.server_address[1]
            self._obs_url = "http://localhost:%d/obs" % actual
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2},
                             daemon=True).start()
        w, new = self._toplevel("obs", "OBS output", "760x540")
        if not new:
            return
        self._dialog_header(w, "Streaming output", "OBS browser source",
                            "In OBS: Sources \u2192 + \u2192 Browser, then paste one of these URLs. Keep MPC Virtual Controller open.")

        def add_url_row(title, url, hint):
            card, body = _ui_card(w, None, {"fill": "x", "padx": 18, "pady": (0, 10)})
            tk.Label(body, text=title, bg=CARD_BG, fg=FG,
                     font=("Segoe UI", 10, "bold")).pack(anchor="w")
            row = tk.Frame(body, bg=CARD_BG)
            row.pack(fill=tk.X, pady=(6, 4))
            var = tk.StringVar(value=url)
            ent = _ui_entry(row, var, width=54, font=("Consolas", 10))
            ent.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=5, padx=(0, 8))

            def copy_it():
                try:
                    self.root.clipboard_clear()
                    self.root.clipboard_append(var.get())
                    self.set_status("OBS URL copied: %s" % var.get())
                except Exception as e:
                    self.set_status("Clipboard failed: %s" % e, error=True)

            RoundButton(row, "Copy", copy_it, accent=True, bg=CARD_BG,
                        width=82, height=31).pack(side=tk.LEFT)
            tk.Label(body, text=hint, bg=CARD_BG, fg=MUTED,
                     font=("Segoe UI", 8)).pack(anchor="w")

        base = self._obs_url or ""
        add_url_row("Full controller view", base,
                    "Buttons, pads/LEDs, live screen and click trail. Use 1280 x 800 in the Browser source.")
        add_url_row("Clean MPC screen only", base + "?view=screen",
                    "The clean 1280 x 800 screen stream, with no panel or trail overlay.")

        card, body = _ui_card(w, "Sound", {"fill": "x", "padx": 18, "pady": (0, 10)})
        tk.Label(body, text="With MPC LINK AUDIO running on hakai, tick Control audio via OBS in the Browser source.\n"
                            "On first use allow linkaudio-rx through Windows Firewall. Without a Link Audio sender the page is silent.",
                 bg=CARD_BG, fg=DIM, justify=tk.LEFT, font=("Segoe UI", 9)).pack(anchor="w")
        bf = tk.Frame(w, bg=BG)
        bf.pack(anchor="e", padx=18, pady=(4, 14))
        RoundButton(bf, "Close", lambda: self._close_popup("obs", w), primary=True,
                    bg=BG, width=110, height=32).pack()

    def toggle_expander(self):
        if getattr(self, "model", "one") != "one":
            self.set_status("Expand/Contract is for the MPC One panel only")
            return
        self.set_layout("square" if self.layout_mode == "wide" else "wide")

    def set_layout(self, mode):
        if mode not in ("square", "wide") or mode == self.layout_mode:
            return
        self.layout_mode = mode
        cfg = load_config()
        cfg["layout"] = mode
        save_config(cfg)
        pad_colors = dict(self.pad_colors)
        button_leds = dict(self.button_leds)
        self._build_model()
        self.pad_colors = pad_colors
        self.button_leds = button_leds
        if HAVE_PIL:
            self._panel_base_img = self._render_panel_base()
        self.root.geometry(_main_window_geometry(self.root, mode == "wide"))
        try:
            self.root.update_idletasks()
            self._pending_canvas_size = (max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height()))
            self._do_resize()
        except Exception:
            pass
        self._sync_expander_label()
        self.set_status("Layout: %s" % ("widescreen (expanded)" if mode == "wide" else "square panel"))

    def _refresh_panel_image(self):
        """Re-render the static panel image and refresh the dynamic layers (skin / Shift buttons)."""
        if HAVE_PIL and getattr(self, "_panel_base_img", None) is not None:
            self._panel_base_img = self._render_panel_base()
            if self._scale:
                pw = max(1, int(round(self.design_w * self._scale)))
                ph = max(1, int(round(self.design_h * self._scale)))
                resized = self._panel_base_img.resize((pw, ph), _LANCZOS)
                self._panel_photo = ImageTk.PhotoImage(resized)
                if self._bg_item is not None:
                    self.canvas.itemconfigure(self._bg_item, image=self._panel_photo)
                self._layout_pads()
                self._layout_button_leds()
                self._layout_dynamic()
                self._update_screen_photo()
        try:
            self._draw_shift_buttons()
        except Exception:
            pass

    def apply_skin(self, key):
        if key not in SKINS:
            return
        self.skin_key = key
        self.skin = SKINS[key]
        cfg = load_config()
        cfg["skin"] = key
        save_config(cfg)
        self._refresh_panel_image()

    def _audio_status_text(self):
        player = getattr(self, "audio_player", None)
        rec = getattr(self, "audio", None)
        if player is None or rec is None:
            return "Desktop playback is not available."
        st = player.status()
        rs = rec.status()
        if not st.get("enabled"):
            return "Desktop playback is off."
        if st.get("error"):
            return "Audio device error: %s" % st["error"]
        via = rs.get("via", "local")
        via_note = " via the MPC-side receiver (SSH)" if via == "remote" else ""
        if via == "usb":
            if st.get("playing"):
                rate = st.get("rate") or rs.get("rate") or 0
                out_name = audio_device_label(getattr(self, "audio_device", ""))
                nch = rs.get("channels") or 2
                return "Playing MPC USB audio capture (MPC outputs over USB, %d ch, %d Hz) on %s." % (nch, rate, out_name)
            if rs.get("error"):
                return "MPC USB Audio capture: %s" % str(rs["error"]).rstrip(".") + "."
            return "Waiting for the MPC USB Audio capture..."
        if via == "tap":
            if st.get("playing"):
                src = rs.get("source") or "MPC outputs"
                rate = st.get("rate") or rs.get("rate") or 0
                nch = st.get("nch") or rs.get("nch") or 0
                out_name = audio_device_label(getattr(self, "audio_device", ""))
                return "Playing %s (%d Hz, %d ch) on %s." % (src, rate, nch, out_name)
            if not rs.get("running"):
                msg = "Connecting to the MPC audio tap (mvc_audiotap.so) over SSH..."
                if rs.get("remote_error"):
                    msg += " " + str(rs["remote_error"]).rstrip(".") + "."
                return msg
            return "Waiting for the MPC audio tap (Out 1/2..7/8)..."
        if via == "rscreen" and not st.get("playing"):
            if rs.get("remote_error"):
                return "Remote Screen audio: %s." % rs["remote_error"]
            if not rs.get("running"):
                return "Connecting to the MPC's Remote Screen..."
            return "Remote Screen connected; waiting for audio samples..."
        if st.get("playing"):
            src = rs.get("source") or "Link Audio"
            rate = st.get("rate") or rs.get("rate") or 0
            nch = st.get("nch") or rs.get("nch") or 0
            out_name = audio_device_label(getattr(self, "audio_device", ""))
            return "Playing %s%s (%d Hz, %d ch) on %s." % (src, via_note, rate, nch, out_name)
        if not rs.get("running"):
            if via == "remote":
                msg = "Reconnecting the MPC-side Link Audio receiver (SSH)..."
                if rs.get("remote_error"):
                    msg += " " + str(rs["remote_error"]).rstrip(".") + "."
                return msg
            return "Waiting for the Link Audio receiver to start..."
        peers = rs.get("peers", 0)
        channels = rs.get("channels", 0)
        if peers == 0:
            msg = ("Waiting for Link Audio peers (0 found). MPC LINK AUDIO must be on and this PC "
                   "must share the MPC's LAN with multicast allowed.")
            if rs.get("remote_error"):
                msg += " " + str(rs["remote_error"]).rstrip(".") + "."
            return msg
        if channels == 0:
            return "Link Audio peers: %d; waiting for channels..." % peers
        src = rs.get("source")
        if src:
            return "Subscribed to %s%s; waiting for audio samples..." % (src, via_note)
        return "Link Audio peers: %d; waiting for MPC Main..." % peers

    def _audio_badge(self):
        player = getattr(self, "audio_player", None)
        rec = getattr(self, "audio", None)
        if player is None or rec is None:
            return "audio: n/a", MUTED
        st = player.status()
        rs = rec.status()
        if not st.get("enabled"):
            return "audio: off", MUTED
        if st.get("error"):
            return "audio: device error", ERR
        via = rs.get("via")
        if via == "usb":
            out = audio_device_label(getattr(self, "audio_device", "") or "")
            if out.startswith("ASIO ") and "ASIO" in out[5:]:
                out = out[5:]                    # "UMC ASIO Driver", not "ASIO UMC ASIO Driver"
            recov = rs.get("recovery") or ""
            if st.get("playing"):
                return "audio: playing (USB → %s)" % out, GREEN
            if recov:
                return "audio: %s → %s" % (recov, out), ACCENT
            if rs.get("error"):
                return "audio: USB capture unavailable", ACCENT
            return "audio: waiting for USB capture → %s" % out, ACCENT
        if st.get("playing"):
            return ("audio: playing (MPC relay)" if via == "remote" else "audio: playing"), GREEN
        if via == "tap":
            if st.get("playing"):
                return "audio: playing (tap)", GREEN
            if rs.get("remote_error"):
                return "audio: tap unavailable", ACCENT
            return "audio: waiting for tap", ACCENT
        if rs.get("via") == "rscreen":                 # audio from the MPC's screen sharing
            if rs.get("remote_error"):
                return "audio: Remote Screen - %s" % ("no Share Audio" if "Share Audio" in rs["remote_error"]
                                                      else "not connected"), ACCENT
            return ("audio: waiting for samples" if rs.get("running") else "audio: connecting"), ACCENT
        if not rs.get("running"):
            if rs.get("via") == "remote":
                return "audio: reconnecting (MPC relay)", ACCENT
            return "audio: starting", MUTED
        if rs.get("peers", 0) == 0:
            return "audio: no Link Audio peers", ACCENT
        if rs.get("channels", 0) == 0:
            return "audio: waiting for channels", ACCENT
        if rs.get("source"):
            return "audio: waiting for samples", ACCENT
        return "audio: connected", ACCENT

    def _info_status_text(self):
        """Footer info: active audio sample rate and screen stream fps."""
        parts = []
        rate = 0
        try:
            player = getattr(self, "audio_player", None)
            rec = getattr(self, "audio", None)
            st = player.status() if player is not None else {}
            rs = rec.status() if rec is not None else {}
            rate = int(st.get("rate") or rs.get("rate") or 0)
        except Exception:
            rate = 0
        if rate > 0:
            parts.append("%d Hz" % rate)
        try:
            player = getattr(self, "audio_player", None)
            buf = int((player.status() if player is not None else {}).get("buffer", 0) or 0)
            if buf > 0:
                parts.append("buffer %d" % buf)
        except Exception:
            pass
        try:
            _half, fps = self._screen_stream_params()
            parts.append("screen %d fps" % int(fps))
        except Exception:
            pass
        return " · ".join(parts)

    def _update_audio_badge(self):
        try:
            text, color = self._audio_badge()
            self.audio_status_var.set(text)
            self.audio_status_label.configure(fg=color)
        except Exception:
            pass
        try:
            info = self._info_status_text()
            if info and info != self.info_status_var.get():
                self.info_status_var.set(info)
        except Exception:
            pass

    def open_settings(self):
        w, new = self._toplevel("settings", "Settings", "660x860")
        if not new:
            return
        for child in w.winfo_children():
            child.destroy()
        cfg = load_config()
        self._dialog_header(w, "Application", "Settings",
                            "Connection, audio, MPC inputs, live screen, panel and click-trail options. "
                            "Changes are saved in config.json.")
        footer = tk.Frame(w, bg=BG)
        footer.pack(side=tk.BOTTOM, fill=tk.X, padx=18, pady=(8, 14))
        content = ScrollFrame(w, bg=BG)
        content.pack(fill=tk.BOTH, expand=True)
        cards_parent = content.inner

        # ---- Connection card
        card, body = _ui_card(cards_parent, "Connection", {"fill": "x", "padx": 18, "pady": (0, 10)})
        tk.Label(body, text="MPC address (IP or hostname)", bg=CARD_BG, fg=FG,
                 font=("Segoe UI", 9)).pack(anchor="w")
        host_var = tk.StringVar(value=cfg.get("host", self.conn.host))
        ent = _ui_entry(body, host_var, width=36)
        ent.pack(fill=tk.X, pady=(6, 4), ipady=5)
        tk.Label(body, text="Applied on the next start (the current connection stays open).",
                 bg=CARD_BG, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w")

        # ---- Audio card
        card, body = _ui_card(cards_parent, "Audio", {"fill": "x", "padx": 18, "pady": (0, 10)})
        audio_var = tk.BooleanVar(value=bool(getattr(self, "desktop_audio_enabled", True)))
        audio_status_var = tk.StringVar(value=self._audio_status_text())

        def audio_changed():
            self.desktop_audio_enabled = bool(audio_var.get())
            try:
                self.audio_player.set_enabled(self.desktop_audio_enabled)
            except Exception:
                pass
            c = load_config()
            c["audio"] = self.desktop_audio_enabled
            save_config(c)
            self.set_status("Desktop audio: %s" % ("on" if self.desktop_audio_enabled else "off"))
            try:
                self._sync_input_playback_bridge()
            except Exception:
                pass
            audio_status_var.set(self._audio_status_text())

        RoundCheck(body, "Play MPC audio on this PC", audio_var, audio_changed,
                   bg=CARD_BG).pack(anchor="w")

        def _audio_option(parent, var, labels, command):
            omx = tk.OptionMenu(parent, var, *labels, command=command)
            omx.configure(bg=FIELD_BG, fg=FG, activebackground=CARD_EDGE, activeforeground=FG,
                          relief=tk.FLAT, bd=0, highlightthickness=1, highlightbackground=CARD_EDGE,
                          font=("Segoe UI", 9), anchor="w", padx=6, pady=4)
            omx["menu"].configure(bg=FIELD_BG, fg=FG, activebackground=ACCENT, activeforeground="#000000",
                                  font=("Segoe UI", 9))
            return omx

        src_labels = ["Auto (direct tap if available)", "MPC outputs (direct tap, SSH)",
                      "Link Audio (MPC Main, LAN)", "USB audio (MPC USB Audio capture)"]
        src_vals = {src_labels[0]: "auto", src_labels[1]: "tap", src_labels[2]: "link",
                    src_labels[3]: "usb"}
        if getattr(self, "rs_audio", None) is not None:
            src_labels.append("Remote Screen audio (screen sharing)")
            src_vals[src_labels[-1]] = "rscreen"
        cur_src = getattr(self, "audio_source_pref", "auto") or "auto"
        cur_src_label = next((l for l in src_labels if src_vals[l] == cur_src), src_labels[0])
        src_var = tk.StringVar(value=cur_src_label)

        def src_selected(label):
            val = src_vals.get(label, "auto")
            self._apply_audio_source_pref(val)
            c = load_config()
            c["audio_source"] = val
            save_config(c)
            self.set_status("MPC audio source: %s" % label)
            audio_status_var.set(self._audio_status_text())

        tk.Label(body, text="MPC audio source", bg=CARD_BG, fg=FG,
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(10, 0))
        _audio_option(body, src_var, src_labels, src_selected).pack(fill=tk.X, pady=(6, 4))
        tk.Label(body, text="USB audio reads the MPC USB Audio capture device (Out 1/2; with the 32-channel USB "
                            "audio add-in also Out 3/4..31/32 from its second endpoint), no Wi-Fi audio. "
                            "Direct tap and Link Audio use SSH or the LAN; Auto picks the direct tap when available.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w")

        feed_ui = {}
        usb_pub_var = tk.BooleanVar(value=bool(cfg.get("usb_capture_publish", False)))
        feed_ui["usb_pub"] = usb_pub_var

        def usb_pub_changed():
            on = bool(usb_pub_var.get())
            self.set_asio_feed("usb" if on else "off")
            fv = feed_ui.get("feed_var")
            if fv is not None:
                fv.set(ASIO_FEED_LABELS.get(getattr(self, "asio_feed", "off"), ASIO_FEED_LABELS["off"]))
            audio_status_var.set(self._audio_status_text())

        RoundCheck(body, "Publish USB capture to MPC Virtual ASIO (MPC outputs over USB)", usb_pub_var,
                   usb_pub_changed, bg=CARD_BG).pack(anchor="w", pady=(6, 0))
        tk.Label(body, text="Feeds the MPC Virtual ASIO driver's ring from the USB capture; picking it replaces "
                            "the SSH/LAN engine tap (also in the MPC Virtual ASIO driver card).",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 2))

        pair_labels = [lbl for _v, lbl in TAP_PAIR_LABELS]
        pair_vals = {lbl: val for val, lbl in TAP_PAIR_LABELS}
        cur_pair = getattr(self, "tap_pair", "all") or "all"
        cur_pair_label = next((lbl for lbl, v in pair_vals.items() if v == cur_pair), pair_labels[0])
        pair_var = tk.StringVar(value=cur_pair_label)

        def pair_selected(label):
            val = pair_vals.get(label, "all")
            self.tap_pair = val
            ta = getattr(self, "tap_audio", None)
            if ta is not None:
                try:
                    ta.set_pair(val)
                except Exception:
                    pass
            c = load_config()
            c["tap_pair"] = val
            save_config(c)
            self.set_status("MPC output pair (direct tap): %s" % label)
            audio_status_var.set(self._audio_status_text())

        tk.Label(body, text="MPC output pair (direct engine tap)", bg=CARD_BG, fg=FG,
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(8, 0))
        _audio_option(body, pair_var, pair_labels, pair_selected).pack(fill=tk.X, pady=(6, 4))
        tk.Label(body, text="Direct tap reads all 32 engine output channels Out 1/2..31/32 from the "
                            "MPC-side mvc_audiotap.so (loaded by the add-in loader). Mixer (all outputs) "
                            "mixes the sixteen stereo pairs with the faders, balance, mute/solo in the "
                            "Mixer window (toolbar); choosing one pair plays it raw.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w")

        tk.Label(body, text="Output device", bg=CARD_BG, fg=FG,
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(10, 0))
        default_label = "Windows default output"
        devices = list_waveout_devices()
        asio_devices = [name for name, _clsid in list_asio_devices() if name != VIRTUAL_ASIO_NAME]
        device_labels = [default_label]
        label_to_device = {default_label: ""}
        for d in devices:
            label = "waveOut: " + d
            if label not in label_to_device:
                device_labels.append(label)
                label_to_device[label] = d
        for name in asio_devices:
            label = "ASIO: " + name
            if label not in label_to_device:
                device_labels.append(label)
                label_to_device[label] = "asio:" + name
        cur_device = getattr(self, "audio_device", "") or ""
        if cur_device:
            matching = [lbl for lbl, val in label_to_device.items() if val == cur_device]
            if matching:
                cur_label = matching[0]
            else:
                if cur_device.startswith("asio:"):
                    cur_label = "ASIO: %s (not found)" % cur_device[5:]
                else:
                    cur_label = "waveOut: %s (not connected)" % cur_device
                device_labels.append(cur_label)
                label_to_device[cur_label] = cur_device
        else:
            cur_label = default_label
        device_var = tk.StringVar(value=cur_label)

        def device_selected(label):
            dev = label_to_device.get(label, "")
            self.audio_device = dev
            try:
                self.audio_player.set_device(dev)
            except Exception:
                pass
            c = load_config()
            c["audio_device"] = dev
            save_config(c)
            self.set_status("Audio output: %s" % (label,))
            try:
                self._sync_input_playback_bridge()
            except Exception:
                pass
            audio_status_var.set(self._audio_status_text())

        om = tk.OptionMenu(body, device_var, *device_labels, command=device_selected)
        om.configure(bg=FIELD_BG, fg=FG, activebackground=CARD_EDGE, activeforeground=FG,
                     relief=tk.FLAT, bd=0, highlightthickness=1, highlightbackground=CARD_EDGE,
                     font=("Segoe UI", 9), anchor="w", padx=6, pady=4)
        om["menu"].configure(bg=FIELD_BG, fg=FG, activebackground=ACCENT, activeforeground="#000000",
                             font=("Segoe UI", 9))
        om.pack(fill=tk.X, pady=(6, 4))
        tk.Label(body, textvariable=audio_status_var, bg=CARD_BG, fg=DIM,
                 justify=tk.LEFT, wraplength=560, font=("Segoe UI", 8)).pack(anchor="w", pady=(4, 2))
        tk.Label(body, text="Windows waveOut or installed ASIO driver on this PC. Default follows the Windows "
                            "default output; a disconnected waveOut device falls back to it; ASIO errors are shown "
                            "above. The source is chosen under MPC audio source (USB audio, SSH direct tap, "
                            "Link Audio on the LAN or Remote Screen audio).",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w")
        tk.Label(body, text="Audio delay to match video (ms)", bg=CARD_BG, fg=FG,
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(8, 0))
        delay_row = tk.Frame(body, bg=CARD_BG)
        delay_row.pack(anchor="w", pady=(4, 2))
        audio_delay_var = tk.StringVar(value=str(getattr(self, "audio_delay_ms", 0)))
        delay_entry = _ui_entry(delay_row, audio_delay_var, width=8)
        delay_entry.pack(side=tk.LEFT, ipady=3)
        auto_delay_note_var = tk.StringVar(value="")

        def auto_delay_click():
            auto_btn.set_enabled(False)
            auto_delay_note_var.set("Auto: measuring screen and audio latency...")

            def work():
                try:
                    delay, detail = self.measure_av_delay()
                    err = None
                except Exception as e:
                    delay, detail, err = None, "", e

                def done():
                    try:
                        if not w.winfo_exists():
                            return
                        auto_btn.set_enabled(True)
                        if err is not None:
                            auto_delay_note_var.set("Auto: %s" % err)
                            self.set_status("Audio delay auto: %s" % err)
                            return
                        audio_delay_var.set(str(delay))
                        self.audio_delay_ms = delay
                        try:
                            self.audio_player.set_delay_ms(delay)
                        except Exception:
                            pass
                        c = load_config()
                        c["audio_delay_ms"] = delay
                        save_config(c)
                        auto_delay_note_var.set("Auto: set %d ms and saved. %s" % (delay, detail))
                        self.set_status("Audio delay auto: %d ms" % delay)
                    except Exception:
                        pass

                self.post(done)

            threading.Thread(target=work, daemon=True).start()

        auto_btn = RoundButton(delay_row, "Auto", auto_delay_click, bg=CARD_BG, height=28)
        auto_btn.pack(side=tk.LEFT, padx=(8, 0))
        tk.Label(body, textvariable=auto_delay_note_var, bg=CARD_BG, fg=DIM, justify=tk.LEFT,
                 wraplength=560, font=("Segoe UI", 8)).pack(anchor="w")
        tk.Label(body, text="0 = off (up to %d ms). Delays desktop audio and recordings so they line up with the "
                            "video; trails follow the delayed sound. Auto measures the live screen stream and the "
                            "desktop audio output and fills in the difference (saved at once); manual values apply "
                            "when you press Save." % AUDIO_DELAY_MAX_MS,
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w")

        # ---- Virtual ASIO driver (DAWs can record all 16 output pairs while the app is connected)
        card, body = _ui_card(cards_parent, "MPC Virtual ASIO driver", {"fill": "x", "padx": 18, "pady": (0, 10)})

        def asio_status_text():
            inst = virtual_asio_installed()
            if inst:
                return ("MPC Virtual ASIO is registered: 32 inputs = Out 1/2..31/32, 44.1 kHz. "
                        "Pick \"MPC Virtual ASIO\" as the ASIO driver in your DAW while this app is running.")
            if not virtual_asio_dll_path():
                return "MPC Virtual ASIO driver (mpc_virtual_asio.dll) is not bundled with this build."
            return ("MPC Virtual ASIO is not registered yet: register it to record all 16 MPC output "
                    "pairs as 32 ASIO inputs in a DAW while the app is running.")

        asio_var = tk.StringVar(value=asio_status_text())

        def asio_register():
            ok, msg = register_virtual_asio(elevate=True)
            asio_var.set(("MPC Virtual ASIO: %s" % msg) if ok else ("MPC Virtual ASIO error: %s" % msg))
            self.set_status("MPC Virtual ASIO: %s" % msg)

        tk.Label(body, textvariable=asio_var, bg=CARD_BG, fg=FG, anchor="w", justify=tk.LEFT,
                 wraplength=560, font=("Segoe UI", 9)).pack(anchor="w", pady=(0, 4))
        RoundButton(body, "Register ASIO driver", asio_register, bg=CARD_BG, width=170,
                    height=28).pack(anchor="w")
        tk.Label(body, text="Registers %LOCALAPPDATA%\\MPC Virtual Controller\\mpc_virtual_asio.dll; "
                            "asks for administrator rights once for the machine-wide ASIO entry. "
                            "Keep this app running with the MPC connected while the DAW records.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(2, 0))
        cur_feed = getattr(self, "asio_feed", None)
        if cur_feed not in ASIO_FEED_LABELS:
            cur_feed = "usb" if bool(cfg.get("usb_capture_publish", False)) else (
                "tap" if bool(cfg.get("asio_share", True)) else "off")
        feed_var = tk.StringVar(value=ASIO_FEED_LABELS[cur_feed])
        feed_ui["feed_var"] = feed_var

        def feed_selected(label):
            mode = next((k for k, v in ASIO_FEED_LABELS.items() if v == label), "off")
            self.set_asio_feed(mode)
            pv = feed_ui.get("usb_pub")
            if pv is not None:
                pv.set(mode == "usb")
            audio_status_var.set(self._audio_status_text())

        tk.Label(body, text="MPC Virtual ASIO feed", bg=CARD_BG, fg=FG,
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(10, 0))
        _audio_option(body, feed_var, list(ASIO_FEED_LABELS.values()), feed_selected).pack(fill=tk.X, pady=(6, 4))
        tk.Label(body, text="Where the shared ring (Local\\MPCVC-Tap) gets the audio: the SSH/LAN engine tap "
                            "(all 32 output pairs; needs the Wi-Fi/SSH add-in), USB audio capture (MPC outputs "
                            "over USB: Out 1/2, all 32 channels with the 32-channel USB audio add-in; no Wi-Fi "
                            "audio) or Off. Saved as asio_share / usb_capture_publish and applied immediately.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w")

        # ---- MPC inputs card (computer -> MPC input 3/4, 5/6, 7/8)
        card, body = _ui_card(cards_parent, "MPC inputs  (computer \u2192 MPC)", {"fill": "x", "padx": 18, "pady": (0, 10)})
        ins = getattr(self, "input_sender", None)
        if ins is None or mvc_inputs is None:
            tk.Label(body, text="Virtual MPC inputs are unavailable (needs Windows).", bg=CARD_BG, fg=DIM,
                     font=("Segoe UI", 9)).pack(anchor="w")
        else:
            def _save_in(**kw):
                c = load_config()
                c.update(kw)
                save_config(c)

            in_dev_var = tk.BooleanVar(value=bool(cfg.get("input_device_on", False)))
            in_desk_var = tk.BooleanVar(value=bool(cfg.get("input_desktop_on", False)))
            in_file_var = tk.BooleanVar(value=bool(cfg.get("input_file_on", False)))
            in_file_cur = str(cfg.get("input_file", "") or "")
            in_level_var = tk.StringVar(value=self._input_level_text())

            def in_dev_toggle():
                on = bool(in_dev_var.get())
                ins.configure(device_on=on)
                _save_in(input_device_on=on)

            RoundCheck(body, "Input 3/4 \u2014 Windows input device", in_dev_var, in_dev_toggle, bg=CARD_BG).pack(anchor="w")
            in_devices = mvc_inputs.list_wavein_devices()
            cur_idx = int(cfg.get("input_device_index", 0) or 0)
            dev_labels = in_devices or ["(no recording devices found)"]
            cur_label = dev_labels[cur_idx] if 0 <= cur_idx < len(dev_labels) else dev_labels[0]
            dev_var = tk.StringVar(value=cur_label)

            def dev_changed(label):
                try:
                    idx = dev_labels.index(label)
                except ValueError:
                    idx = 0
                ins.configure(device_index=idx, device_name=label)
                _save_in(input_device_index=idx, input_device_name=label)

            _audio_option(body, dev_var, dev_labels, dev_changed).pack(fill=tk.X, pady=(4, 2))

            def in_desk_toggle():
                on = bool(in_desk_var.get())
                ins.configure(desktop_on=on)
                _save_in(input_desktop_on=on)
                try:
                    self._sync_input_playback_bridge()
                except Exception:
                    pass

            RoundCheck(body, "Input 5/6 \u2014 Desktop audio (system loopback)", in_desk_var, in_desk_toggle,
                       bg=CARD_BG).pack(anchor="w", pady=(8, 0))
            tk.Label(body, text="Captures the Windows default playback device. When the Output device above is an "
                                "ASIO driver (e.g. Focusrite USB ASIO), the MPC audio this app plays through ASIO is "
                                "mixed in too, because WASAPI loopback cannot hear ASIO output.",
                     bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                     font=("Segoe UI", 8)).pack(anchor="w")

            usb_send_var = tk.BooleanVar(value=bool(str(cfg.get("input_usb_device", "") or "").strip()))

            def in_usb_toggle():
                on = bool(usb_send_var.get())
                dev = "MPC USB Audio" if on else ""
                ins.configure(usb_device=dev)
                _save_in(input_usb_device=dev)
                self.set_status("MPC inputs: %s" % ("over USB (MPC inputs 3/4, 5/6, 7/8)" if on
                                                    else "Wi-Fi/SSH stream (inputs 3/4, 5/6, 7/8)"))

            RoundCheck(body, "Send MPC inputs over USB (MPC USB Audio \u2192 MPC inputs 3/4, 5/6, 7/8)", usb_send_var,
                       in_usb_toggle, bg=CARD_BG).pack(anchor="w", pady=(8, 0))
            tk.Label(body, text="With the 32-channel USB audio add-in the three sources above (Windows input device, "
                                "desktop loopback, WAV file) are sent over the 6-channel MPC USB Audio playback "
                                "endpoint to MPC inputs 3/4, 5/6 and 7/8; MPC inputs 1/2 stay the hardware inputs. "
                                "With an older 2-channel gadget only Desktop audio is sent (to inputs 1/2). Takes "
                                "effect immediately.",
                     bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                     font=("Segoe UI", 8)).pack(anchor="w")

            def in_file_toggle():
                on = bool(in_file_var.get())
                ins.configure(file_on=on)
                _save_in(input_file_on=on)

            RoundCheck(body, "Input 7/8 \u2014 WAV file (looping)", in_file_var, in_file_toggle,
                       bg=CARD_BG).pack(anchor="w", pady=(8, 0))
            file_row = tk.Frame(body, bg=CARD_BG)
            file_row.pack(fill=tk.X, pady=(4, 2))
            file_var = tk.StringVar(value=os.path.basename(in_file_cur) if in_file_cur else "")
            file_lbl = tk.Label(file_row, text=file_var.get() or "(no file selected)", bg=FIELD_BG, fg=FG,
                                anchor="w", font=("Segoe UI", 9), padx=8, pady=5,
                                highlightthickness=1, highlightbackground=FIELD_EDGE)

            def in_browse():
                nonlocal in_file_cur
                path = self._ui_pick_open("Choose a 16-bit WAV file for MPC input 7/8",
                                          initialdir=(os.path.dirname(in_file_cur) if in_file_cur else None),
                                          filetypes=[("WAV audio", "*.wav"), ("All files", "*.*")])
                if not path:
                    return
                in_file_cur = path
                file_var.set(os.path.basename(path))
                file_lbl.configure(text=file_var.get())
                ins.configure(file_path=path, file_on=True)
                in_file_var.set(True)
                _save_in(input_file=path, input_file_on=True)

            file_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
            RoundButton(file_row, "Browse\u2026", in_browse, bg=CARD_BG, width=90, height=28).pack(side=tk.LEFT, padx=(6, 0))

            tk.Label(body, textvariable=in_level_var, bg=CARD_BG, fg=ACCENT, anchor="w",
                     font=("Consolas", 8)).pack(anchor="w", pady=(6, 2))

            rec_row = tk.Frame(body, bg=CARD_BG)
            rec_row.pack(fill=tk.X, pady=(2, 0))
            in_rec_state = {"path": ""}

            def in_rec_toggle():
                if ins.recording:
                    ins.stop_record()
                    if self.record_btn is not None:
                        pass
                    return
                path = self._ui_pick_save("Record what is sent to the MPC inputs",
                                          initialdir=(os.path.dirname(in_file_cur) if in_file_cur else None),
                                          initialfile="mpc_inputs.wav", defaultextension=".wav",
                                          filetypes=[("WAV audio", "*.wav")])
                if path:
                    ins.start_record(path)

            RoundButton(rec_row, "\u25cf Record what is sent", in_rec_toggle, accent=True, bg=CARD_BG,
                        width=180, height=28).pack(side=tk.LEFT)
            tk.Label(rec_row, text="  MPC inputs 3/4, 5/6, 7/8 (USB mode: desktop \u2192 1/2)",
                     bg=CARD_BG, fg=MUTED, font=("Segoe UI", 8), anchor="w").pack(side=tk.LEFT, padx=(8, 0))

        # ---- Live screen card
        card, body = _ui_card(cards_parent, "Live screen", {"fill": "x", "padx": 18, "pady": (0, 10)})
        using_rs = getattr(self, "rs", None) is not None
        rs_pref_var = tk.BooleanVar(value=(cfg.get("screen_source") or ("akai" if using_rs else "addin")) == "akai")

        def rs_pref_changed():
            val = "akai" if rs_pref_var.get() else "addin"
            c = load_config()
            c["screen_source"] = val
            save_config(c)
            label = "MPC Remote Screen" if val == "akai" else "add-in stream"
            if val == ("akai" if using_rs else "addin"):
                self.set_status("Screen source: %s" % label)
                return
            if not self.offer_restart("The screen source will change to %s after restarting." % label):
                self.set_status("Screen source: %s (restart the app to apply)" % label)

        RoundCheck(body, "Use MPC Remote Screen (official screen sharing)", rs_pref_var,
                   rs_pref_changed, bg=CARD_BG).pack(anchor="w", pady=(0, 2))
        tk.Label(body, text="Official MPC Remote Screen enhancement (MPC OS 3.10.1+); no community firmware needed. On the MPC "
                            "enable Preferences > Enhancements > Enable Enhancements and Remote Screen (and Share "
                            "Audio for sound). The MPC shows the password; connection is direct TCP port 7447. "
                            "Takes effect after restarting the app (you will be asked for the password if it is not "
                            "remembered).",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w")
        screen_fps_var = tk.StringVar(value=str(int(getattr(self, "screen_fps", 0) or 0)))
        if using_rs:
            tk.Label(body, text="Currently using Remote Screen. The Fast screen and Screen fps cap options apply to "
                                "the add-in screen stream only.",
                     bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                     font=("Segoe UI", 8)).pack(anchor="w", pady=(6, 0))
        else:
            screen_fast_var = tk.BooleanVar(value=bool(getattr(self, "screen_fast", False)))

            def screen_fast_changed():
                self.set_screen_fast(bool(screen_fast_var.get()))

            RoundCheck(body, "Fast screen (640x400, lower latency)", screen_fast_var,
                       screen_fast_changed, bg=CARD_BG).pack(anchor="w", pady=(6, 2))
            tk.Label(body, text="Streams half-resolution frames (640x400, default 30 fps) instead of full 1280x800 "
                                "(8 fps), cutting MPC PNG time and network traffic. Takes effect immediately.",
                     bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                     font=("Segoe UI", 8)).pack(anchor="w")
            fps_row = tk.Frame(body, bg=CARD_BG)
            fps_row.pack(anchor="w", pady=(8, 2))
            tk.Label(fps_row, text="Screen fps cap", bg=CARD_BG, fg=FG,
                     font=("Segoe UI", 9)).pack(side=tk.LEFT)
            fps_entry = _ui_entry(fps_row, screen_fps_var, width=5)
            fps_entry.pack(side=tk.LEFT, padx=(8, 0), ipady=2)
            tk.Label(fps_row, text="0 = default (30 fast / 8 full), 1-60", bg=CARD_BG, fg=MUTED,
                     font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(8, 0))
            tk.Label(body, text="Caps the fps asked from the add-in /stream; lower values cut MPC CPU load "
                                "(12 works well). Applied when you press Save; Fast screen still picks the resolution.",
                     bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                     font=("Segoe UI", 8)).pack(anchor="w")

        # ---- Q-Link panel card
        card, body = _ui_card(cards_parent, "Q-Link panel", {"fill": "x", "padx": 18, "pady": (0, 10)})
        tk.Label(body, text="Always show the Q-Link names and values on the virtual screen, even when the "
                            "Q-Link panel is closed on the MPC.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 4))
        qlink_mode_var = tk.StringVar(value=getattr(self, "qlink_panel", "off"))

        def qlink_mode_changed():
            mode = qlink_mode_var.get()
            if mode not in QLINK_PANEL_MODES:
                mode = "off"
            self.qlink_panel = mode
            c = load_config()
            c["qlink_panel"] = mode
            save_config(c)
            self.set_status("Q-Link panel: %s" % QLINK_PANEL_MODES[mode])
            self._restart_qlink_panel_stream()

        for key in ("off", "bank", "all"):
            tk.Radiobutton(body, text=QLINK_PANEL_MODES[key], variable=qlink_mode_var, value=key,
                           command=qlink_mode_changed, bg=CARD_BG, fg=FG, selectcolor="#333333",
                           activebackground=BG, activeforeground=FG,
                           font=("Segoe UI", 9)).pack(anchor="w")
        xfader_var = tk.BooleanVar(value=bool(getattr(self, "xfader_panel", False)))

        def xfader_changed():
            self.xfader_panel = bool(xfader_var.get())
            c = load_config()
            c["xfader_panel"] = self.xfader_panel
            save_config(c)
            self.set_status("Project A/B crossfader: %s" % ("shown" if self.xfader_panel else "hidden"))
            self._restart_qlink_panel_stream()

        RoundCheck(body, "Show Project A/B crossfader in side column", xfader_var, xfader_changed,
                   bg=CARD_BG).pack(anchor="w", pady=(4, 0))
        tk.Label(body, text="Adds the optional draggable A/B crossfader card to the side column, styled "
                            "after the MPC's Project Crossfader screen (Crossfader 1). The A/B widget on "
                            "the MPC's Q-Link Edit > Crossfader page is always draggable in the virtual "
                            "screen too. Both move the Project Crossfader through the Q-Link helper "
                            "(needs the helper installed and loaded).",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 2))
        RoundButton(body, "Install Q-Link helper on MPC", self.install_qlink_helper,
                    bg=CARD_BG, height=28).pack(anchor="w", pady=(6, 2))
        tk.Label(body, text="Installs a small read-only controller script (mvcQlinks.lua) into the MPC's Devices "
                            "folder. Requires Preferences > Enhancements > Unverified Controller Scripts; toggle "
                            "that enhancement off/on or restart the MPC once after installing.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w")

        # ---- Panel buttons & Favorites card
        card, body = _ui_card(cards_parent, "Panel buttons & Favorites", {"fill": "x", "padx": 18, "pady": (0, 10)})
        tk.Label(body, text="Each panel button has its Shift function printed in red under (or on) the cap. "
                            "Show those as clickable buttons so you can run Shift + button with one click, "
                            "without holding SHIFT first.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 4))
        shift_btn_var = tk.BooleanVar(value=bool(getattr(self, "shift_buttons", True)))

        def shift_btn_changed():
            self.shift_buttons = bool(shift_btn_var.get())
            c = load_config()
            c["shift_buttons"] = self.shift_buttons
            save_config(c)
            self.set_status("Shift buttons: %s" % ("shown (same size as buttons)" if self.shift_buttons
                                                   else "hidden (printed labels only)"))
            self._refresh_panel_image()

        RoundCheck(body, "Show clickable Shift buttons under each panel button", shift_btn_var,
                   shift_btn_changed, bg=CARD_BG).pack(anchor="w")
        fav_panel_var = tk.BooleanVar(value=bool(getattr(self, "favorites_panel", True)))

        def fav_panel_changed():
            self.favorites_panel = bool(fav_panel_var.get())
            c = load_config()
            c["favorites_panel"] = self.favorites_panel
            save_config(c)
            self.set_status("Favorites panel: %s" % ("shown in the side column" if self.favorites_panel else "hidden"))
            self._redraw_side_column()

        RoundCheck(body, "Show Favorites in the side column", fav_panel_var, fav_panel_changed,
                   bg=CARD_BG).pack(anchor="w", pady=(6, 0))
        RoundButton(body, "Edit Favorites\u2026", self.open_favorites, bg=CARD_BG, width=150,
                    height=28).pack(anchor="w", pady=(6, 2))
        tk.Label(body, text="Favorites holds quick actions (buttons like UNDO or Shift functions like REDO, SAVE, "
                            "PAD MUTE) shown as tiles beside the panel, grouped into presets (switch presets with "
                            "the left/right arrows on the card). New users start with none: click a tile to run it, "
                            "right-click to remove it, right-click a Shift button to add/remove it, or open Edit "
                            "Favorites to add buttons/Shift functions, add the recommended set, and manage presets.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=560,
                 font=("Segoe UI", 8)).pack(anchor="w")

        # ---- Panel skin card
        card, body = _ui_card(cards_parent, "Panel skin", {"fill": "x", "padx": 18, "pady": (0, 10)})
        skin_var = tk.StringVar(value=self.skin_key)
        swatches = {"red": "#a51e25", "blue": "#1e4aa8", "gold": "#b98d3a",
                    "black": "#2b2c2f", "renaissance": "#d6d4cb", "colorblind": "#1f273a", "cream": "#e6dcc4"}
        grid = tk.Frame(body, bg=CARD_BG)
        grid.pack(fill=tk.X)
        grid.grid_columnconfigure(0, weight=1, uniform="skin")
        grid.grid_columnconfigure(1, weight=1, uniform="skin")
        skin_cards = {}

        def paint_skin_cards():
            chosen = skin_var.get()
            for k, (f, cv, lbl) in skin_cards.items():
                sel = (k == chosen)
                col = "#20242b" if sel else CARD_BG
                f.configure(bg=col, highlightbackground=(ACCENT if sel else CARD_EDGE))
                cv.configure(bg=col)
                lbl.configure(bg=col, fg=("#ffffff" if sel else BTN_FG))

        for idx, key in enumerate(SKIN_ORDER):
            cell = tk.Frame(grid, bg=CARD_BG, highlightthickness=1,
                            highlightbackground=CARD_EDGE, cursor="hand2")
            cell.grid(row=idx // 2, column=idx % 2, sticky="ew", padx=4, pady=3)
            cv = tk.Canvas(cell, width=24, height=24, bg=CARD_BG,
                           highlightthickness=0, bd=0, cursor="hand2")
            cv.pack(side=tk.LEFT, padx=(9, 8), pady=6)
            cv.create_oval(3, 3, 21, 21, fill=swatches.get(key, "#444"),
                           outline="#888888", width=1)
            lbl = tk.Label(cell, text=SKINS[key]["name"], bg=CARD_BG, fg=BTN_FG,
                           font=("Segoe UI", 9), anchor="w", cursor="hand2")
            lbl.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))

            def pick(k=key):
                skin_var.set(k)
                paint_skin_cards()
                self.apply_skin(k)
                self.set_status("Skin: %s" % SKINS[k]["name"])

            for part in (cell, cv, lbl):
                part.bind("<ButtonPress-1>", lambda e, p=pick: p())
            skin_cards[key] = (cell, cv, lbl)
        paint_skin_cards()
        tk.Label(body, text="Skins apply immediately and are saved to config.json.",
                 bg=CARD_BG, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(4, 0))

        # ---- Click trail card
        card, body = _ui_card(cards_parent, "Click trail", {"fill": "x", "padx": 18, "pady": (0, 10)})
        tk.Label(body, text="Shown in the app and in the OBS controller view.",
                 bg=CARD_BG, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 4))
        trail_var = tk.BooleanVar(value=self.trail_enabled)
        trail_screen_var = tk.BooleanVar(value=self.trail_screen)
        trail_controls_var = tk.BooleanVar(value=self.trail_controls)
        trail_hardware_var = tk.BooleanVar(value=self.trail_hardware)
        trail_sync_var = tk.BooleanVar(value=getattr(self, "trail_sync", True))

        def trail_changed():
            self.trail_enabled = bool(trail_var.get())
            self.trail_screen = bool(trail_screen_var.get())
            self.trail_controls = bool(trail_controls_var.get())
            self.trail_hardware = bool(trail_hardware_var.get())
            c = load_config()
            c["trail"] = self.trail_enabled
            c["trail_screen"] = self.trail_screen
            c["trail_controls"] = self.trail_controls
            c["trail_hardware"] = self.trail_hardware
            save_config(c)
            self.set_status("Click trail: %s" % ("on" if self.trail_enabled else "off"))

        RoundCheck(body, "Enable trail", trail_var, trail_changed, bg=CARD_BG).pack(anchor="w", pady=(0, 4))

        def trail_sync_changed():
            self.trail_sync = bool(trail_sync_var.get())
            c = load_config()
            c["trail_sync"] = self.trail_sync
            save_config(c)
            self.set_status("Trail audio sync: %s" % ("on" if self.trail_sync else "off"))

        RoundCheck(body, "Align trails with audio output", trail_sync_var,
                   trail_sync_changed, bg=CARD_BG).pack(anchor="w", pady=(0, 1))
        tk.Label(body, text="Delays each mark by the current audio buffering so it lands with the sound (turn off for instant marks).",
                 bg=CARD_BG, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 4))
        tk.Frame(body, bg=CARD_EDGE, height=1).pack(fill=tk.X, pady=(2, 5))

        swatch_labels = {}

        def save_trail_colors():
            c = load_config()
            c["audio"] = self.desktop_audio_enabled
            c["trail_color_screen"] = self.trail_colors["screen"]
            c["trail_color_controls"] = self.trail_colors["controls"]
            c["trail_color_hardware"] = self.trail_colors["hardware"]
            save_config(c)

        def set_trail_color(key, color):
            self.trail_colors[key] = color
            sw = swatch_labels.get(key)
            if sw is not None:
                try:
                    sw.configure(bg=color)
                except Exception:
                    pass
            save_trail_colors()

        def pick_trail_color(key, label):
            color = self._ui_color_dialog(self.trail_colors[key], title="Trail colour - " + label)
            if color:
                set_trail_color(key, color.lower())

        def apply_palette(palette):
            for k in ("screen", "controls", "hardware"):
                self.trail_colors[k] = palette[k]
                sw = swatch_labels.get(k)
                if sw is not None:
                    try:
                        sw.configure(bg=palette[k])
                    except Exception:
                        pass
            save_trail_colors()
            self.set_status("Trail colours: %s" % ("colorblind-friendly" if palette is COLORBLIND_TRAIL_COLORS else "default"))

        for text, var, key, label in (
                ("Computer touch trail (MPC touchscreen)", trail_screen_var, "screen", "screen"),
                ("Human touch trail (buttons, pads, knobs, dial)", trail_controls_var, "controls", "panel"),
                ("MPC direct touch trail (real hardware controls)", trail_hardware_var, "hardware", "hardware")):
            row = tk.Frame(body, bg=CARD_BG)
            row.pack(fill=tk.X, pady=2)
            RoundCheck(row, text, var, trail_changed, bg=CARD_BG).pack(side=tk.LEFT)
            RoundButton(row, "Colour...", lambda k=key, t=label: pick_trail_color(k, t),
                        bg=CARD_BG, width=88, height=26, pad=10, min_width=60).pack(side=tk.RIGHT)
            sw = tk.Label(row, text="", width=4, bg=self.trail_colors[key],
                          highlightthickness=1, highlightbackground="#6a7380", bd=0,
                          cursor="hand2")
            sw.pack(side=tk.RIGHT, padx=(0, 8))
            sw.bind("<ButtonPress-1>", lambda e, k=key, t=label: pick_trail_color(k, t))
            swatch_labels[key] = sw
        tk.Label(body, text="Colours save to config.json. Hardware trail reads physical controls via the USB monitor.",
                 bg=CARD_BG, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(5, 5))
        pal_row = tk.Frame(body, bg=CARD_BG)
        pal_row.pack(anchor="w")
        RoundButton(pal_row, "Colorblind palette", lambda: apply_palette(COLORBLIND_TRAIL_COLORS),
                    bg=CARD_BG, height=26).pack(side=tk.LEFT)
        RoundButton(pal_row, "Default colours", lambda: apply_palette(DEFAULT_TRAIL_COLORS),
                    bg=CARD_BG, height=26).pack(side=tk.LEFT, padx=(8, 0))

        def save():
            new_host = host_var.get().strip()
            try:
                audio_delay = int(round(float(audio_delay_var.get().strip() or "0")))
            except ValueError:
                self._ui_error("Audio delay must be a number of milliseconds (0-%d)."
                               % AUDIO_DELAY_MAX_MS, title="Settings")
                return
            if audio_delay < 0 or audio_delay > AUDIO_DELAY_MAX_MS:
                self._ui_error("Audio delay must be between 0 and %d ms." % AUDIO_DELAY_MAX_MS,
                               title="Settings")
                return
            try:
                fps_cap = int(round(float(screen_fps_var.get().strip() or "0")))
            except ValueError:
                self._ui_error("Screen fps cap must be a whole number (0-60).", title="Settings")
                return
            if fps_cap < 0 or fps_cap > 60:
                self._ui_error("Screen fps cap must be between 0 and 60.", title="Settings")
                return
            self.set_screen_fps(fps_cap)
            self.audio_delay_ms = audio_delay
            try:
                self.audio_player.set_delay_ms(audio_delay)
            except Exception:
                pass
            c = load_config()
            if new_host:
                c["host"] = new_host
            c["skin"] = self.skin_key
            c["audio_delay_ms"] = audio_delay
            c["trail"] = self.trail_enabled
            c["trail_screen"] = self.trail_screen
            c["trail_controls"] = self.trail_controls
            c["trail_hardware"] = self.trail_hardware
            c["trail_sync"] = getattr(self, "trail_sync", True)
            c["screen_fast"] = bool(getattr(self, "screen_fast", False))
            c["qlink_panel"] = getattr(self, "qlink_panel", "off")
            c["xfader_panel"] = bool(getattr(self, "xfader_panel", False))
            c["trail_color_screen"] = self.trail_colors["screen"]
            c["trail_color_controls"] = self.trail_colors["controls"]
            c["trail_color_hardware"] = self.trail_colors["hardware"]
            save_config(c)
            self._close_popup("settings", w)
            if new_host and new_host != self.conn.host:
                if not self.offer_restart("Saved. The new MPC address (%s) will be used after restarting." % new_host):
                    self.set_status("Settings saved - new MPC address applies on next start")
            else:
                self.set_status("Settings saved")

        RoundButton(footer, "Save", save, primary=True, bg=BG, width=108, height=32).pack(side=tk.RIGHT)
        RoundButton(footer, "Close", lambda: self._close_popup("settings", w),
                    bg=BG, width=96, height=32).pack(side=tk.RIGHT, padx=(0, 8))

        def _bind_wheel(widget):
            widget.bind("<MouseWheel>", lambda e: content.canvas.yview_scroll(int(-e.delta / 120), "units"), add="+")
            for ch in widget.winfo_children():
                _bind_wheel(ch)
        _bind_wheel(w)

        def refresh_audio_status():
            try:
                if not w.winfo_exists():
                    return
                audio_status_var.set(self._audio_status_text())
                try:
                    in_level_var.set(self._input_level_text())
                except Exception:
                    pass
                w.after(800, refresh_audio_status)
            except Exception:
                pass
        refresh_audio_status()

    def open_diagnostics(self):
        w, new = self._toplevel("diag", "MPC diagnostics", "940x700")
        if not new:
            return
        try:
            fresh = json.loads(self.conn.get("/info", timeout=1.0))
            if isinstance(fresh, dict):
                self.info = fresh
        except Exception:
            pass
        self._dialog_header(w, "Connection tools", "Diagnostics",
                            "Capture raw control-surface events from the MPC and inspect connection health.")
        card, body = _ui_card(w, "Capture", {"fill": "x", "padx": 18, "pady": (0, 10)})
        tk.Label(body, text="Capture records notes and controllers from the MPC control surface. To test Q-Links:\n"
                            "1) click Start capture   2) keep hands off ~4 s   3) turn each Q-Link knob slowly, e.g. 10 clicks\n"
                            "clockwise then 10 back   4) touch each Q-Link knob lightly   5) wait for the capture to finish.",
                 bg=CARD_BG, fg=DIM, justify=tk.LEFT, font=("Segoe UI", 9)).pack(anchor="w", pady=(0, 8))
        row = tk.Frame(body, bg=CARD_BG)
        row.pack(fill=tk.X)
        tk.Label(row, text="Duration (s)", bg=CARD_BG, fg=FG,
                 font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(0, 6))
        self._diag_dur_var = tk.StringVar(value="15")
        dur = _ui_entry(row, self._diag_dur_var, width=4, font=("Segoe UI", 10))
        dur.pack(side=tk.LEFT, ipady=4, padx=(0, 12))
        self._diag_capture_btn = RoundButton(row, "Start capture", self.start_capture, primary=True,
                                             bg=CARD_BG, width=140, height=32)
        self._diag_capture_btn.pack(side=tk.LEFT, padx=(0, 6))
        RoundButton(row, "SSH health report", self.health_report, bg=CARD_BG,
                    height=32).pack(side=tk.LEFT, padx=(0, 6))
        RoundButton(row, "Upload buttons profile", self.upload_profile, bg=CARD_BG,
                    height=32).pack(side=tk.LEFT)

        card, body = _ui_card(w, "Output", {"fill": "both", "expand": True, "padx": 18, "pady": (0, 14)})
        text_wrap = tk.Frame(body, bg=CARD_BG)
        text_wrap.pack(fill=tk.BOTH, expand=True)
        self._diag_text = tk.Text(text_wrap, bg=FIELD_BG, fg="#d8d8d8", insertbackground=FG,
                                  relief=tk.FLAT, wrap=tk.WORD, font=("Consolas", 9), height=12,
                                  highlightthickness=1, highlightbackground=CARD_EDGE, bd=0,
                                  padx=10, pady=8)
        vs = DarkScrollbar(text_wrap, command=self._diag_text.yview, width=14, bg=FIELD_BG)
        self._diag_text.configure(yscrollcommand=vs.set)
        self._diag_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vs.pack(side=tk.RIGHT, fill=tk.Y, padx=(6, 0))
        if getattr(self, "rs", None) is not None:
            cap_line = "Screen stream: MPC Remote Screen (screen sharing), full resolution."
        else:
            cap_warn, cap_text = screen_cap_warning(getattr(self, "info", {}))
            cap_line = ("WARNING: " if cap_warn else "") + cap_text
        self._diag_show("Captures are saved in %s\n\nAudio: %s\n%s\n" % (
            CAPTURE_DIR, self._audio_status_text(), cap_line))

    def _diag_show(self, text, save_prefix=None):
        try:
            if self._diag_text is None or not self._diag_text.winfo_exists():
                return
        except Exception:
            return
        if save_prefix:
            try:
                os.makedirs(CAPTURE_DIR, exist_ok=True)
                fn = os.path.join(CAPTURE_DIR, "%s_%s.txt" % (save_prefix, datetime.datetime.now().strftime("%Y%m%d_%H%M%S")))
                with open(fn, "w", encoding="utf-8") as f:
                    f.write(text)
                text = text + "\n\n[saved to %s]" % fn
            except Exception as e:
                text = text + "\n\n[save failed: %s]" % e
        self._diag_text.configure(state=tk.NORMAL)
        self._diag_text.delete("1.0", tk.END)
        self._diag_text.insert("1.0", text)
        self._diag_text.configure(state=tk.DISABLED)

    def start_capture(self):
        try:
            sec = max(3, min(30, int(float(self._diag_dur_var.get()))))
        except Exception:
            sec = 15
        if self._diag_capture_btn is not None:
            self._diag_capture_btn.set_enabled(False)
        self.set_status("Listening to MPC controls for %d s - turn Q-Links now..." % sec)
        self._diag_show("Listening for %d s... turn the Q-Link knobs slowly, touch them, press a few buttons." % sec)

        def done(text, err):
            if self._diag_capture_btn is not None:
                self._diag_capture_btn.set_enabled(True)
            if err is not None:
                self._diag_show("Capture failed: %s" % err)
                self.set_status("Capture failed: %s" % err, error=True)
            else:
                self._diag_show(text, save_prefix="qlink_capture")
                self.set_status("Capture complete (%d s)." % sec)
        self.submit(lambda: self.conn.listen_controls(sec * 1000), done)

    def health_report(self):
        self.set_status("Collecting SSH health report...")
        cmd = (
            "date; uptime; uname -a; pidof MPC; "
            "echo '--- power ---'; cat /sys/class/power_supply/az01-ac-power/online 2>/dev/null; "
            "for h in /sys/class/hwmon/hwmon*; do echo \"$h: $(cat $h/name 2>/dev/null)\"; "
            "cat $h/in*_input 2>/dev/null; done; "
            "echo '--- asound midi0 ---'; cat /proc/asound/card0/midi0; "
            "echo '--- usb 1-1 ---'; cat /sys/bus/usb/devices/1-1/idVendor /sys/bus/usb/devices/1-1/idProduct "
            "/sys/bus/usb/devices/1-1/manufacturer /sys/bus/usb/devices/1-1/product "
            "/sys/bus/usb/devices/1-1/speed /sys/bus/usb/devices/1-1/bMaxPower 2>/dev/null; "
            "echo '--- usb errors in kernel log ---'; dmesg | grep -i -E 'usb|midi|overrun|xrun|reset|disconnect|error|fail' | tail -n 80; "
            "echo '--- acvs errors ---'; journalctl -u acvs --no-pager 2>&1 | grep -i -E 'error|fail|midi|qlink|usb|overrun' | tail -n 80; "
            "echo '--- seq clients ---'; cat /proc/asound/seq/clients"
        )

        def done(text, err):
            if err is not None:
                self._diag_show("Health report failed: %s" % err)
                self.set_status("Health report failed: %s" % err, error=True)
            else:
                self._diag_show(text, save_prefix="health")
                self.set_status("Health report complete.")
        self.submit(lambda: self.conn.ssh_run(cmd), done)

    def profile_missing(self):
        """Names of this model's buttons.conf that the MPC's addin does not know (not uploaded yet, or a profile
        for another model)."""
        want = []
        try:
            with open(self.profile_path, encoding="ascii") as f:
                for line in f:
                    line = line.split("#", 1)[0].strip()
                    if "=" in line:
                        want.append(line.split("=", 1)[0].strip())
        except Exception:
            return []
        have = set(self.buttons) | set(self.knobs or [])
        return [n for n in want if n not in have]

    def _check_profile(self):
        """Live III / Force: offer to upload the model's button profile when the addin lacks it."""
        if self._closing:
            return
        missing = self.profile_missing()
        if not missing:
            return
        title = MODELS.get(self.model, self.model)
        if not self._ui_confirm(
                "The MPC Remote add-in on %s doesn't have the %s button profile yet (%d of its controls are "
                "missing, e.g. %s).\n\nUpload it now? This replaces /data/mpc-addins/remote/buttons.conf on the "
                "MPC (over SSH). You can also do it later from Diagnostics." % (
                    self.conn.host, title, len(missing), ", ".join(missing[:3])),
                title="Upload button profile", yes="Upload now", no="Not now"):
            self.set_status("%s profile not uploaded: some buttons won't work (Diagnostics > Upload profile)" % title)
            return
        self.set_status("Uploading the %s profile..." % title)

        def done(text, err):
            if err is not None:
                self.set_status("Profile upload failed: %s" % err, error=True)
                return
            try:
                self.buttons = self.conn.list_buttons()
                self.available = set(self.buttons)
                self.knobs = self.conn.list_knobs()
            except Exception:
                pass
            left = self.profile_missing()
            self.set_status(text + (" All %s controls are available." % title if not left else
                                    " Still missing: %s" % ", ".join(left[:4])), error=bool(left))
        self.submit(lambda: self.conn.upload_profile(self.profile_path), done)

    def upload_profile(self):
        self.set_status("Uploading buttons.conf...")

        def done(text, err):
            if err is not None:
                self.set_status("Profile upload failed: %s" % err, error=True)
            else:
                self.set_status(text)
                try:
                    self.buttons = self.conn.list_buttons()
                    self.available = set(self.buttons)
                    self.knobs = self.conn.list_knobs()
                    self._diag_show(text + "\nButtons: %d\nKnobs: %s" % (len(self.buttons), ", ".join(self.knobs)))
                except Exception as e:
                    self._diag_show(text + "\n(reload failed: %s)" % e)
        self.submit(lambda: self.conn.upload_profile(self.profile_path or PROFILE_PATH), done)

    # ------------------------------------------------------------- close
    def _close_when_saved(self):
        t = getattr(self, "_closing_after_record", None)
        if t is not None and t.is_alive():
            self.root.after(200, self._close_when_saved)
            return
        self._closing_after_record = None
        self.on_close()

    # ------------------------------------------------- MPC screen sharing (--screen akai)
    def _rs_frame(self, im):
        """A screen-sharing frame (on its thread): hand it to the normal frame path as PNG, so the canvas,
        big screen and OBS screen view work as with the addin's stream."""
        buf = io.BytesIO()
        im.save(buf, "PNG", compress_level=1)
        self._accept_screen_frame(buf.getvalue())

    def _rs_audio(self, rate, channels, position, pcm):
        if isinstance(self.audio, rscreen.RemoteScreenAudio):
            self.audio.feed(rate, channels, pcm)

    def _route_touch_to_rscreen(self):
        """Send screen touches over screen sharing while it is connected (else through the addin as before)."""
        conn, rs = self.conn, self.rs
        orig = (conn.touch_down, conn.touch_move, conn.touch_up)
        last = [0, 0]

        def down(x, y):
            last[:] = [x, y]
            return rs.touch(0, x, y) if rs.connected() else orig[0](x, y)

        def move(x, y):
            last[:] = [x, y]
            return rs.touch_move(0, x, y) if rs.connected() else orig[1](x, y)

        def up():
            return rs.touch_up(0, *last) if rs.connected() else orig[2]()
        conn.touch_down, conn.touch_move, conn.touch_up = down, move, up

    def _rs_status(self, text):
        """Remote Screen connection status on the UI thread: status bar plus a notice on the screen."""
        msg = text.replace("screen sharing: ", "")
        self.set_status("Remote Screen: " + msg)
        if text.startswith("screen sharing: "):
            if getattr(self, "rs", None) is not None and self.rs.auth_failed:
                self._set_screen_notice("Remote Screen password refused", msg + "\nWaiting for the password...",
                                        error=True)
            else:
                self._set_screen_notice("Remote Screen unavailable", msg + "\nReconnecting...", error=True)

    def _watch_rscreen(self):
        """Reconnect after a drop (MPC restart, network), but not with a password the MPC refused."""
        if self._closing or self.rs is None:
            return
        if not self.rs.running():
            if self.rs.auth_failed:
                self._set_screen_notice("Remote Screen password refused", "Enter the password to reconnect.",
                                        error=True)
                pw = ask_password(self.root, self.conn.host, again=True)
                if pw is None:
                    self.set_status("Remote Screen: password refused; screen sharing stopped", error=True)
                    self._set_screen_notice("Remote Screen password refused", "Screen sharing stopped.", error=True)
                    return
                self.rs.password = pw
                remember_rscreen_password(self.conn.host, pw)
            else:
                err = getattr(self.rs, "error", None)
                if err:
                    self._set_screen_notice("Remote Screen disconnected", str(err) + "\nReconnecting...", error=True)
            self.rs.auth_failed = False
            self.rs.error = None
            self.rs.start()
        self.root.after(5000, self._watch_rscreen)

    # ------------------------------------------------- recording
    def _grab_window(self):
        with self._obs_capture_lock:
            if not self._top_hwnd:
                h = self.root.winfo_id()
                parent = ctypes.windll.user32.GetParent(h)
                self._top_hwnd = parent or h
            return capture_window_client(self._top_hwnd)

    def _record_dir(self):
        try:
            d = str(load_config().get("record_dir") or "").strip()
            if d:
                os.makedirs(d, exist_ok=True)
                return d
        except Exception:
            pass
        try:
            return recorder.videos_dir() if recorder is not None else os.path.expanduser("~")
        except Exception:
            return os.path.expanduser("~")

    def _record_start(self):
        """Start an MP4 recording of the window; returns (ok, error)."""
        if self.recorder is not None:
            return True, ""
        if recorder is None:
            return False, "Recording needs the bundled recorder module."
        if os.name != "nt":
            return False, "Recording captures the window and needs Windows."
        out_dir = self._record_dir()
        rec = recorder.Recorder(self._grab_window, self.audio, name="MPC", out_dir=out_dir,
                                delay_ms=getattr(self, "audio_delay_ms", 0))
        try:
            rec.start()
        except Exception as e:
            return False, str(e)
        self.recorder = rec
        self._record_started_at = time.monotonic()
        if self.record_btn is not None:
            try:
                self.record_btn.set_latched(True)
            except Exception:
                pass
        self.set_status("Recording the window %s to %s" % (
            "with audio" if self.audio is not None else "without audio", rec.path))
        return True, ""

    def _record_stop(self, done_cb=None):
        """Stop recording and save in the background; done_cb(path, err) runs on the UI thread."""
        rec, self.recorder = self.recorder, None
        if rec is None:
            if done_cb is not None:
                try:
                    done_cb(None, None)
                except Exception:
                    pass
            return
        if self.record_btn is not None:
            try:
                self.record_btn.set_latched(False)
            except Exception:
                pass
        self.set_status("Saving the recording...")

        def _done(path, err):
            def fin():
                self.set_status(("Saved %s" % path) if err is None else ("Recording failed: %s" % err),
                                error=err is not None)
                if done_cb is not None:
                    try:
                        done_cb(path, err)
                    except Exception:
                        pass
            self.post(fin)
        rec.finish(_done)

    def open_record_panel(self):
        w, new = self._toplevel("record", "Record", "760x540")
        if not new:
            return
        self._dialog_header(w, "Window capture", "Record",
                            "Records this window to an MP4 with the current MPC audio. Needs ffmpeg on the "
                            "PATH (the file is muxed when you stop).")
        folder_holder = {"dir": self._record_dir()}
        card, body = _ui_card(w, "Recording", {"fill": "x", "padx": 18, "pady": (0, 10)})
        srow = tk.Frame(body, bg=CARD_BG)
        srow.pack(fill=tk.X, pady=(0, 6))
        dot = tk.Canvas(srow, width=14, height=14, bg=CARD_BG, highlightthickness=0, bd=0)
        dot.pack(side=tk.LEFT, padx=(0, 6))
        status_var = tk.StringVar(master=self.root, value="Idle")
        tk.Label(srow, textvariable=status_var, bg=CARD_BG, fg=FG,
                 font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)
        path_var = tk.StringVar(master=self.root, value="")
        path_lbl = tk.Label(body, textvariable=path_var, bg=CARD_BG, fg=DIM, anchor="w",
                            justify=tk.LEFT, wraplength=820, font=("Segoe UI", 8))
        path_lbl.pack(fill=tk.X, pady=(0, 8))

        frow = tk.Frame(body, bg=CARD_BG)
        frow.pack(fill=tk.X, pady=(0, 8))
        tk.Label(frow, text="Folder", bg=CARD_BG, fg=DIM, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(0, 8))
        folder_var = tk.StringVar(master=self.root, value=folder_holder["dir"])
        tk.Label(frow, textvariable=folder_var, bg=FIELD_BG, fg=FG, anchor="w",
                 font=("Segoe UI", 9), padx=8, pady=4, highlightthickness=1,
                 highlightbackground=FIELD_EDGE).pack(side=tk.LEFT, fill=tk.X, expand=True)

        def change_folder():
            if self.recorder is not None:
                return
            chosen = self._ui_pick_folder("Choose recording folder", initialdir=folder_holder["dir"])
            if chosen and os.path.isdir(chosen):
                folder_holder["dir"] = chosen
                folder_var.set(chosen)
                try:
                    c = load_config()
                    c["record_dir"] = chosen
                    save_config(c)
                except Exception:
                    pass
        RoundButton(frow, "Change\u2026", change_folder, bg=CARD_BG, width=96,
                    height=28).pack(side=tk.LEFT, padx=(6, 0))

        bf = tk.Frame(body, bg=CARD_BG)
        bf.pack(fill=tk.X, pady=(6, 0))
        btn_holder = {"btn": None, "saving": False}

        def start_rec():
            ok, err = self._record_start()
            if not ok:
                self._ui_error(err or "Could not start recording.", title="Record")
            tick()

        def stop_rec():
            if self.recorder is None:
                return
            btn_holder["saving"] = True
            try:
                btn_holder["btn"].set_enabled(False)
            except Exception:
                pass
            status_var.set("Saving the recording...")
            path_var.set("Finishing the MP4 (ffmpeg) - this can take a few seconds.")

            def done(path, err):
                btn_holder["saving"] = False
                if err is None:
                    status_var.set("Saved")
                    path_var.set(path or "")
                else:
                    status_var.set("Recording failed")
                    path_var.set(str(err))
                tick()
            self._record_stop(done)

        def on_btn():
            if btn_holder["saving"]:
                return
            if self.recorder is not None:
                stop_rec()
            else:
                start_rec()

        btn = RoundButton(bf, "Start recording", on_btn, primary=True, bg=CARD_BG,
                          width=170, height=34)
        btn.pack(side=tk.LEFT)
        btn_holder["btn"] = btn

        def draw_dot(color):
            try:
                dot.delete("all")
                dot.create_oval(2, 2, 12, 12, fill=color, outline="")
            except Exception:
                pass

        def tick():
            try:
                if not w.winfo_exists():
                    return
            except Exception:
                return
            try:
                if btn_holder["saving"]:
                    btn.set_enabled(False)
                elif self.recorder is not None:
                    btn.set_enabled(True)
                    btn.set_text("Stop & save")
                    el = max(0, int(time.monotonic() - getattr(self, "_record_started_at",
                                                               time.monotonic())))
                    status_var.set("Recording  %02d:%02d" % (el // 60, el % 60))
                    path_var.set(getattr(self.recorder, "path", ""))
                    draw_dot(ERR)
                else:
                    btn.set_enabled(True)
                    btn.set_text("Start recording")
                    if status_var.get().startswith("Recording"):
                        status_var.set("Idle")
                    draw_dot("#4a5260")
            except Exception:
                pass
            try:
                self.root.after(500, tick)
            except Exception:
                pass
        tick()

        tk.Label(body, text="Audio comes from the active MPC audio source (linkaudio-recorder / Remote Screen). "
                            "A/V delay uses Settings > Audio > Audio delay to match video (ms). The recording "
                            "captures the whole window, including this panel. Closing the panel or the app while "
                            "recording finishes and saves the file.",
                 bg=CARD_BG, fg=MUTED, justify=tk.LEFT, wraplength=820,
                 font=("Segoe UI", 8)).pack(anchor="w", pady=(10, 0))
        note = tk.Frame(w, bg=BG)
        note.pack(fill=tk.X, padx=18, pady=(0, 14))
        tk.Label(note, text="Output folder and file name: MPC YYYY-MM-DD HH.MM.SS.mp4", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8)).pack(side=tk.LEFT)

    def toggle_record(self):
        if self.recorder is None:
            if os.name != "nt":
                self.set_status("Recording captures the window and needs Windows", error=True)
                return
            name = "MPC"
            rec = recorder.Recorder(self._grab_window, self.audio, name=name,
                                    delay_ms=getattr(self, "audio_delay_ms", 0))
            try:
                rec.start()
            except Exception as e:
                self.set_status("Record failed: %s" % e, error=True)
                return
            self.recorder = rec
            if self.record_btn is not None:
                self.record_btn.set_text("Stop")
            self.set_status("Recording the window %s to %s" % (
                "with audio" if self.audio is not None else "without audio", rec.path))
        else:
            rec, self.recorder = self.recorder, None
            if self.record_btn is not None:
                self.record_btn.set_text("Record")
            self.set_status("Saving the recording...")
            rec.finish(lambda path, err: self.post(lambda: self.set_status(
                ("Saved %s" % path) if err is None else ("Recording failed: %s" % err), error=err is not None)))

    def on_close(self):
        if self._closing:
            return
        pending = getattr(self, "_closing_after_record", None)
        if self.recorder is None and pending is not None and pending.is_alive():
            return                                   # the save worker calls _close_when_saved() when done
        if self.recorder is not None:                # finish the file in the background, then close
            rec, self.recorder = self.recorder, None
            self.set_status("Saving the recording before closing...")
            self._closing_after_record = rec.finish(lambda path, err: None)
            self._close_when_saved()
            return
        self._closing = True
        try:
            c = load_config()
            c["xfader_value"] = int(getattr(self, "xfader_value", 64))
            save_config(c)
        except Exception:
            pass
        if self.rs is not None:
            try:
                self.rs.stop()
            except Exception:
                pass
        try:
            if self._macro_recording is not None:
                self._macro_recording = None
                save_macros(self.macros)
            if self._macro_play_stop is not None:
                self._macro_play_stop.set()
        except Exception:
            pass
        try:
            if self._screen_touch_down:
                self.conn.touch_up()
            for name in list(self.latched):
                self.conn.button(name, action="up")
            for idx in list(self._qlink_active):
                try:
                    self.conn.button(self.touch_names[idx], action="up")
                except Exception:
                    pass
        except Exception:
            pass
        self.latched.clear()
        self._qlink_active.clear()
        try:
            if self._led_proc is not None and self._led_proc.poll() is None:
                self._led_proc.terminate()
        except Exception:
            pass
        try:
            if getattr(self, "_qlink_proc", None) is not None:
                self._qlink_proc.terminate()
        except Exception:
            pass
        try:
            with self._ql_cond:
                self._ql_cond.notify_all()
        except Exception:
            pass
        try:
            with self._obs_cond:
                self._obs_cond.notify_all()
        except Exception:
            pass
        try:
            if self._obs_server is not None:
                self._obs_server.shutdown()
                self._obs_server.server_close()
                self._obs_server = None
        except Exception:
            pass
        try:
            if getattr(self, "_app_audio_feed", None) is not None:
                self._app_audio_feed.stop()
                self._app_audio_feed = None
        except Exception:
            pass
        try:
            if getattr(self, "input_sender", None) is not None:
                self.input_sender.stop()
        except Exception:
            pass
        try:
            self.audio_player.close()
        except Exception:
            pass
        for _rec in (getattr(self, "audio", None), getattr(self, "tap_audio", None),
                     getattr(self, "link_audio", None)):
            if _rec is None:
                continue
            try:
                _rec.close()
            except Exception:
                pass
        try:
            self.conn.close()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass


def connect_mpc(root, conn):
    """Connect; if the add-in needs loading on new firmware, ask before restarting the MPC app."""
    try:
        return conn.connect()
    except AddinNeedsRestart as e:
        if not standalone_message(root, APP_NAME, str(e), confirm=True,
                                  yes="Restart MPC app", no="Cancel"):
            return None
        win, head, content, state = _standalone_card(root, APP_NAME)
        tk.Label(content, text="LOADING ADD-INS", bg=BG, fg=ACCENT,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=18, pady=(14, 0))
        tk.Label(content, text="Connecting to the MPC...", bg=BG, fg=FG,
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=18, pady=(2, 0))
        tk.Label(content, text="The MPC app is restarting; this can take up to a minute.",
                 bg=BG, fg=DIM, font=("Segoe UI", 9)).pack(anchor="w", padx=18, pady=(4, 14))
        _standalone_show(win, root)
        try:
            win.update_idletasks()
            win.update()
        except Exception:
            pass
        try:
            return conn.connect(force_addin=True)
        finally:
            try:
                state["close"](None)
            except Exception:
                pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="%s %s: remote screen, hardware buttons and Q-Links for MPC One / One+"
                                 % (APP_NAME, APP_VERSION))
    ap.add_argument("--host", default=None,
                    help="MPC address (IP or hostname); defaults to $MPC_HOST or the saved config.json")
    ap.add_argument("--user", default=os.environ.get("MPC_SSH_USER", "root"), help="SSH user (default root)")
    ap.add_argument("--screen", choices=("addin", "akai"), default=None,
                    help="screen source for this launch (overrides the Settings > Live screen choice): the "
                         "addin's stream (default) or the MPC's own screen sharing, which also brings touch and "
                         "audio (Preferences > Enhancements > Remote Screen; a direct TCP connection to the MPC's "
                         "port 7447, outside the SSH tunnel)")
    ap.add_argument("--obs", action="store_true",
                    help="open the OBS output dialog/server at launch (same as the OBS toolbar button)")
    ap.add_argument("--model", choices=sorted(MODELS), default=None,
                    help="panel to show: one, live3 or force (default: saved config, else one)")
    ap.add_argument("--direct", action="store_true",
                    help="reach the addin at <host>:6720 over the network for this launch (not saved)")
    ap.add_argument("--version", action="version", version="%s %s" % (APP_NAME, APP_VERSION))
    args = ap.parse_args(argv)

    cfg = load_config()
    model = args.model or os.environ.get("MPC_MODEL") or cfg.get("model") or "one"
    direct = bool(args.direct)          # this launch only; never saved to config.json
    if model != cfg.get("model"):
        cfg["model"] = model
        save_config(cfg)
    host = args.host or os.environ.get("MPC_HOST") or cfg.get("host")
    root = tk.Tk()
    root.withdraw()
    try:
        root.overrideredirect(True)         # custom in-app title bar instead of the OS one
    except Exception:
        pass
    if not host:
        host = ask_host(root, "")
        if not host:
            try:
                root.destroy()
            except Exception:
                pass
            return 1
    if host != cfg.get("host"):
        cfg["host"] = host
        save_config(cfg)

    meta = _load_meta()
    conn = MPCConnection(host, args.user, direct=direct)
    try:
        info = connect_mpc(root, conn)
        if info is None:
            conn.close()
            try:
                root.destroy()
            except Exception:
                pass
            return 0
        buttons = conn.list_buttons()
        knobs = conn.list_knobs()
    except Exception as e:
        try:
            standalone_message(root, APP_NAME,
                               "Could not connect to %s:\n\n%s\n\n"
                               "Check that the MPC is on, SSH is enabled, and mpc-addin-remote is loaded.\n"
                               "(You can change the address by editing config.json next to the application "
                               "or passing --host.)" % (host, e), error=True)
        except Exception:
            pass
        conn.close()
        try:
            root.destroy()
        except Exception:
            pass
        print("connect failed: %s" % e, file=sys.stderr)
        return 1
    screen_source = resolve_screen_source(args.screen, cfg)
    rs_password = ""
    if screen_source == "akai" and rscreen is not None:
        saved = cfg.get("rscreen_passwords", {})
        if host in saved:
            rs_password = saved[host]
        else:
            rs_password = ask_password(root, host)
            if rs_password is None:
                screen_source = "addin"
            elif standalone_message(root, APP_NAME,
                                    "Remember this Remote Screen password on this computer?\n\n"
                                    "It is stored as plain text in config.json next to the app.",
                                    confirm=True, yes="Remember", no="Don't remember"):
                saved[host] = rs_password
                cfg["rscreen_passwords"] = saved
                save_config(cfg)
    app = App(root, conn, info, buttons, knobs, meta, model=model, screen_source=screen_source,
              rscreen_password=rs_password or "")
    app._show_main_window()
    if args.obs:
        root.after(250, app.open_obs)
    try:
        root.mainloop()
    finally:
        app.on_close()
    if getattr(app, "_restart_requested", False):
        try:
            subprocess.Popen(relaunch_command(), cwd=HERE, creationflags=_no_window())
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
