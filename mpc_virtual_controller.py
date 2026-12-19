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
import datetime
import io
import json
import math
import os
import queue
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import tkinter as tk
from tkinter import messagebox

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk
    HAVE_PIL = True
    _LANCZOS = getattr(Image, "Resampling", Image).LANCZOS
except Exception:
    HAVE_PIL = False
    _LANCZOS = None

try:
    import rscreen
    import media
except Exception:            # the One-only build without the new modules
    rscreen = media = None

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
META_PATH = _res("profile_meta.json")
ICON_PATH = _res("mpc_icon.ico")
USBMON_BIN_PATH = _res("usbmon_reader")
BANK_STATE_PATH = os.path.join(HERE, "qlink_bank.txt")
PAD_STATE_PATH = os.path.join(HERE, "pad_colors.json")
LED_STATE_PATH = os.path.join(HERE, "button_leds.json")
USBMON_REMOTE_PATH = "/data/mpc-addins/remote/usbmon_reader"
CAPTURE_DIR = os.path.join(HERE, "captures")
CONFIG_PATH = os.path.join(HERE, "config.json")
REMOTE_PORT = 6720

SSH_OPTS = [
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=" + os.devnull,
    "-o", "ConnectTimeout=8",
    "-o", "ExitOnForwardFailure=yes",
    "-o", "ServerAliveInterval=15",
    "-o", "LogLevel=ERROR",
]

APP_NAME = "MPC Virtual Controller"
APP_VERSION = "1.0.0"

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

# Panel skins (faceplate gradient top/bottom, outer outline, inner highlight, knob shadow,
# dial ring + ring outline). "red" = MPC One+ red, "blue" = MPC One Gen2 blue, "gold" = MPC gold.
SKINS = {
    "red": {
        "name": "MPC Red (One+)",
        "top": (181, 39, 47), "bottom": (133, 19, 26), "outline": (76, 10, 14),
        "inner": (210, 62, 70), "shadow": (82, 13, 17),
        "ring": (125, 19, 26), "ring_outline": (75, 10, 14),
        "label": (255, 243, 233),
    },
    "blue": {
        "name": "MPC One Gen2 Blue",
        "top": (43, 96, 190), "bottom": (22, 58, 128), "outline": (10, 28, 74),
        "inner": (100, 156, 235), "shadow": (16, 42, 96),
        "ring": (26, 66, 146), "ring_outline": (12, 32, 78),
        "label": (255, 243, 233),
    },
    "gold": {
        "name": "MPC Gold",
        "top": (206, 170, 86), "bottom": (150, 112, 42), "outline": (72, 50, 14),
        "inner": (245, 222, 152), "shadow": (104, 76, 26),
        "ring": (168, 126, 48), "ring_outline": (86, 60, 18),
        "label": (255, 243, 233),
    },
    "black": {
        "name": "MPC Black (One)",
        "top": (54, 56, 60), "bottom": (26, 27, 30), "outline": (8, 8, 10),
        "inner": (96, 100, 108), "shadow": (14, 14, 16),
        "ring": (50, 52, 56), "ring_outline": (14, 15, 17),
        "label": (243, 243, 240),
    },
    "renaissance": {
        "name": "MPC Renaissance",
        "top": (226, 224, 216), "bottom": (194, 191, 182), "outline": (108, 106, 98),
        "inner": (250, 249, 244), "shadow": (150, 148, 140),
        "ring": (168, 166, 158), "ring_outline": (92, 91, 86),
        "label": (52, 54, 58),
        "housing": ((96, 114, 130), (72, 88, 102), (44, 56, 66)),
    },
    "cream": {
        "name": "Cream Retro (Live III)",
        "top": (236, 228, 208), "bottom": (214, 204, 180), "outline": (120, 110, 90),
        "inner": (250, 245, 230), "shadow": (168, 158, 134),
        "ring": (196, 186, 162), "ring_outline": (110, 100, 82),
        "label": (58, 54, 48),
        "sub": (120, 112, 98),          # Shift functions printed below the caps
        "grille": ((92, 88, 82), (70, 67, 62), (50, 48, 44)),
    },
}
SKIN_ORDER = ("red", "blue", "gold", "black", "renaissance", "cream")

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


def ask_host(root, current=""):
    """First-run dialog: ask for the MPC address (IP or hostname); returns host or None."""
    dlg = tk.Toplevel(root)
    dlg.title(APP_NAME)
    dlg.configure(bg=BG)
    dlg.resizable(False, False)
    try:
        dlg.attributes("-topmost", True)
    except Exception:
        pass
    tk.Label(dlg, text="MPC address (IP or hostname):", bg=BG, fg=FG,
             font=("Segoe UI", 10)).grid(row=0, column=0, columnspan=2, padx=16, pady=(16, 6), sticky="w")
    var = tk.StringVar(value=current)
    ent = tk.Entry(dlg, textvariable=var, width=28, font=("Segoe UI", 10))
    ent.grid(row=1, column=0, columnspan=2, padx=16, pady=4, sticky="we")
    tk.Label(dlg, text="The PC must be able to reach the MPC over SSH (see README).\n"
                       "Saved in config.json next to the application.",
             bg=BG, fg=DIM, font=("Segoe UI", 8), justify="left").grid(
        row=2, column=0, columnspan=2, padx=16, pady=(0, 10), sticky="w")
    result = {"host": None}

    def ok(event=None):
        h = var.get().strip()
        if h:
            result["host"] = h
            dlg.destroy()

    def cancel(event=None):
        dlg.destroy()

    bf = tk.Frame(dlg, bg=BG)
    bf.grid(row=3, column=0, columnspan=2, padx=16, pady=(0, 14), sticky="e")
    tk.Button(bf, text="Connect", command=ok, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=4)
    tk.Button(bf, text="Cancel", command=cancel, font=("Segoe UI", 9)).pack(side=tk.LEFT)
    ent.bind("<Return>", ok)
    dlg.bind("<Escape>", cancel)
    try:
        dlg.update_idletasks()
        dlg.grab_set()
    except Exception:
        pass
    ent.focus_set()
    root.wait_window(dlg)
    return result["host"]


def ask_password(root, host):
    """The MPC's Remote Screen password (Preferences > Enhancements), or None to use the addin's screen."""
    from tkinter import simpledialog
    try:
        return simpledialog.askstring(APP_NAME, "Remote Screen password of %s\n(MPC: Preferences > Enhancements > "
                                      "Remote Screen; empty if it has none):" % host, show="*", parent=root)
    except Exception:
        return None


def _no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class MPCConnection:
    """SSH tunnel + HTTP client for mpc-addin-remote."""

    def __init__(self, host, user="root", direct=False):
        self.host = host
        self.user = user
        self.direct = direct         # talk to host:6720 straight away (addin listening on the LAN), no SSH tunnel
        self.local_port = None
        self._ssh = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def connect(self):
        self.close()
        if self.direct:
            self.local_port = REMOTE_PORT
            return json.loads(self.get("/info", timeout=4.0))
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

    def alive(self):
        if self.direct:
            return self.local_port is not None
        return self._ssh is not None and self._ssh.poll() is None

    def _request(self, path, data=None, headers=None, timeout=5.0):
        if not self.local_port:
            raise RuntimeError("not connected")
        url = "http://%s:%d%s" % (self.host if self.direct else "127.0.0.1", self.local_port, path)
        req = urllib.request.Request(url, data=data, headers=headers or {})
        try:
            with self._opener.open(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace").strip()
            raise RuntimeError("HTTP %s: %s" % (e.code, body or e.reason))
        except urllib.error.URLError as e:
            raise RuntimeError(str(e.reason))

    def get(self, path, timeout=5.0):
        return self._request(path, timeout=timeout)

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


class ScrollFrame(tk.Frame):
    def __init__(self, parent, bg=BG, **kw):
        super().__init__(parent, bg=bg, **kw)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.vs = tk.Scrollbar(self, orient=tk.VERTICAL, command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.vs.set)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.vs.pack(side=tk.RIGHT, fill=tk.Y)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))


# ---------------------------------------------------------------------------
# Pillow panel renderer helpers (coordinates in actual rendered pixels)
# ---------------------------------------------------------------------------
_FONT_CACHE = {}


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


def pad_rgb_bright(rgb):
    """The MPC sends pad LED colours at the user's LED-brightness level (e.g. 38,38,0 = dim yellow).
    The app shows LEDs at full brightness: scale the colour so its largest channel is 255,
    keeping the hue; an all-zero colour stays off."""
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    m = max(r, g, b)
    if m <= 0:
        return (0, 0, 0)
    scale = 255.0 / m
    return (min(255, int(round(r * scale))), min(255, int(round(g * scale))),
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
    if len(_ZONE_CACHE) > 400:
        _ZONE_CACHE.clear()
    _ZONE_CACHE[key] = out
    return out


TOUCH_COLOUR = (255, 196, 40)        # the press mark: amber, like screen-recording apps


def touch_overlay_image(w_px, h_px, mark, trail, now):
    """Press marks over a w x h picture of the 1280 x 800 MPC screen: a filled dot while touching, a fading
    trail while dragging, a ripple that grows and fades after letting go. None when nothing is showing."""
    if not mark:
        return None
    x, y, down, t = mark
    k = w_px / 1280.0
    S = 2                                                   # drawn at 2x, then smoothed down
    img = Image.new("RGBA", (int(w_px) * S, int(h_px) * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = 30 * k * S                                          # finger-sized dot
    pts = [(px * k * S, py * k * S, pt) for px, py, pt in trail if now - pt <= 0.35]
    for (x0, y0, t0), (x1, y1, t1) in zip(pts, pts[1:]):    # the trail: thick, fading with age
        a = max(0.0, 1.0 - (now - t1) / 0.35)
        d.line((x0, y0, x1, y1), fill=TOUCH_COLOUR + (int(150 * a),), width=max(2, int(r * 0.9 * a)))
    cx, cy = x * k * S, y * k * S
    edge = max(2, int(2 * k * S))                           # a dark edge keeps it visible on bright screens
    if down:
        e = r + edge * 2
        d.ellipse((cx - e, cy - e, cx + e, cy + e), outline=(0, 0, 0, 150), width=edge)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=TOUCH_COLOUR + (150,), outline=(255, 255, 255, 235),
                  width=max(2, int(3 * k * S)))
        d.ellipse((cx - r * .28, cy - r * .28, cx + r * .28, cy + r * .28), fill=(255, 255, 255, 235))
    else:
        age = now - t
        if age > 0.45 and not pts:
            return None
        if age <= 0.45:                                     # ripple
            f = age / 0.45
            rr = r * (1.0 + 1.3 * f)
            a = int(220 * (1.0 - f))
            w5 = max(2, int(5 * k * S))
            d.ellipse((cx - rr - w5, cy - rr - w5, cx + rr + w5, cy + rr + w5), outline=(0, 0, 0, a // 2), width=edge)
            d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=TOUCH_COLOUR + (a,), width=w5)
            d.ellipse((cx - r * (1 - f), cy - r * (1 - f), cx + r * (1 - f), cy + r * (1 - f)),
                      fill=TOUCH_COLOUR + (int(120 * (1 - f)),))
    return img.resize((int(w_px), int(h_px)), _LANCZOS)


RIPPLE_S = 0.45


def press_mark_image(w_px, h_px, down, age, round_=False):
    """A pressed control, like the screen marks: amber fill + white rim while held, a ripple that grows and
    fades after release. Returns (image, margin_px): the image is larger than the control by margin_px on
    each side, for the ripple."""
    w_px, h_px = max(4, int(w_px)), max(4, int(h_px))
    m = int(max(6, 0.5 * min(w_px, h_px)))
    S = 2
    W, H = (w_px + 2 * m) * S, (h_px + 2 * m) * S
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    x0, y0, x1, y1 = m * S, m * S, (m + w_px) * S, (m + h_px) * S
    rad = max(2, int(min(w_px, h_px) * 0.18 * S))
    edge = max(2, int(0.035 * min(w_px, h_px) * S))

    def shape(box, **kw):
        if round_:
            d.ellipse(box, **kw)
        else:
            d.rounded_rectangle(box, radius=rad, **kw)
    if down:
        shape((x0 - edge * 2, y0 - edge * 2, x1 + edge * 2, y1 + edge * 2), outline=(0, 0, 0, 150), width=edge)
        if round_:
            shape((x0, y0, x1, y1), outline=TOUCH_COLOUR + (235,), width=max(3, edge * 2))
        else:
            shape((x0, y0, x1, y1), fill=TOUCH_COLOUR + (80,), outline=(255, 255, 255, 235), width=max(2, edge))
    else:
        if age > RIPPLE_S:
            return None, m
        f = age / RIPPLE_S
        g = int(m * S * 0.9 * f)
        a = int(220 * (1.0 - f))
        shape((x0 - g, y0 - g, x1 + g, y1 + g), outline=TOUCH_COLOUR + (a,), width=max(2, edge * 2))
        if not round_:
            shape((x0, y0, x1, y1), fill=TOUCH_COLOUR + (int(80 * (1 - f)),))
    return img.resize((w_px + 2 * m, h_px + 2 * m), _LANCZOS), m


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

    def __init__(self, root, conn, info, buttons, knobs, meta, model="one", screen_source="addin",
                 rscreen_password=""):
        self.root = root
        self.screen_source = screen_source
        self.rscreen_password = rscreen_password
        self.show_presses = load_config().get("show_presses", True)
        self.touch_mark = None           # (x, y, down, time) in MPC screen pixels
        self.touch_trail = collections.deque(maxlen=40)
        self.press_marks = {}            # control name -> (down, time): hardware presses and app clicks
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
        self._last_frame_pil = None
        self._last_frame_png = None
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
        self.layout_mode = _cfg.get("layout") if _cfg.get("layout") in ("square", "wide") else "square"
        self.pad_colors = {}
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
        self._led_proc = None

        root.title(APP_NAME)
        try:
            root.iconbitmap(default=ICON_PATH)
        except Exception:
            pass
        root.configure(bg=BG)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        if getattr(self, "layout_mode", "square") == "wide":
            w = min(1900, sw - 40)
            h = min(920, sh - 90)
        else:
            w = min(1120, sw - 40)
            h = min(1040, sh - 70)
        root.geometry("%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 2)))
        root.minsize(760, 720)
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
        if HAVE_PIL:
            self._panel_base_img = self._render_panel_base()
        self._poll_ui()
        threading.Thread(target=self._qlink_worker, daemon=True).start()
        self.rs = None                   # Akai screen sharing session (--screen akai)
        self.audio_player = None
        self.recorder = None
        if getattr(self, "screen_source", "addin") == "akai" and rscreen is not None:
            self._start_rscreen()
        else:
            threading.Thread(target=self._screen_loop, daemon=True).start()
        if getattr(self, "model", "one") == "one":      # usbmon LED/pad mirroring is MPC One specific (Live III kernels have no usbmon)
            threading.Thread(target=self._led_monitor_loop, daemon=True).start()
        else:                                           # Live III / Force: the addin's /leds (LED hook build)
            threading.Thread(target=self._device_led_loop, daemon=True).start()
        self.root.after(2000, self._keepalive)

    # ------------------------------------------------------------- model
    def _build_led_names(self):
        """Map the MPC's button-LED CC numbers (channel-0 CC = button note) to profile names."""
        self.led_names = {}
        try:
            with open(getattr(self, "profile_path", None) or PROFILE_PATH, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    name, rhs = line.split("=", 1)
                    parts = rhs.split()
                    if len(parts) != 2 or parts[1] != "1" or parts[0].startswith("cc"):
                        continue
                    try:
                        note = int(parts[0])
                    except ValueError:
                        continue
                    self.led_names[note] = name.strip()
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
        self.phys_down = set()
        self.press_marks = getattr(self, "press_marks", {})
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
        as bright (STOP when stopped, MAIN in Main mode, TC on) - a reading to confirm against the panel."""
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
        bar = tk.Frame(self.root, bg=TOOLBAR_BG, height=34)
        bar.pack(fill=tk.X, side=tk.TOP)
        bar.pack_propagate(False)
        tk.Label(bar, text="%s  v%s" % (APP_NAME.upper(), APP_VERSION), bg=TOOLBAR_BG, fg=ACCENT,
                 font=("Segoe UI", 11, "bold")).pack(side=tk.LEFT, padx=10)
        self.link_label = tk.Label(bar, text="●", bg=TOOLBAR_BG, fg=GREEN, font=("Segoe UI", 12))
        self.link_label.pack(side=tk.RIGHT, padx=(4, 10))
        if media is not None and getattr(self, "device_layout", None):
            self.rec_btn = tk.Button(bar, text="Record", bg="#272727", fg="#e8e8e8", activebackground="#444444",
                                     activeforeground="#ffffff", relief=tk.FLAT, font=("Segoe UI", 9),
                                     command=self.toggle_record)
            self.rec_btn.pack(side=tk.RIGHT, padx=3, pady=5)
            self.conn_info = tk.Label(bar, text="", bg=TOOLBAR_BG, fg=DIM, font=("Segoe UI", 8))
            self.conn_info.pack(side=tk.LEFT, padx=8)
            if True:                     # audio comes from screen sharing; in addin-screen mode it opens a sound-only link
                self.audio_btn = tk.Button(bar, text="Audio", bg="#272727", fg="#e8e8e8", activebackground="#444444",
                                           activeforeground="#ffffff", relief=tk.FLAT, font=("Segoe UI", 9),
                                           command=self.toggle_audio)
                self.audio_btn.pack(side=tk.RIGHT, padx=3, pady=5)
        for text, cmd in (("Diagnostics", self.open_diagnostics),
                          ("Settings", self.open_settings),
                          ("Q-Link modes", self.open_qlink_modes),
                          ("All buttons", self.open_all_buttons),
                          ("Big screen", self.open_big_screen),
                          ("Expander", self.toggle_expander),
                          ("Full screen", self.toggle_fullscreen)):
            tk.Button(bar, text=text, bg="#272727", fg="#e8e8e8", activebackground="#444444",
                      activeforeground="#ffffff", relief=tk.FLAT, font=("Segoe UI", 9),
                      command=cmd).pack(side=tk.RIGHT, padx=3, pady=5)
        tk.Label(bar, text="click / drag controls · right-click holds · F11 fullscreen",
                 bg=TOOLBAR_BG, fg=DIM, font=("Segoe UI", 8)).pack(side=tk.RIGHT, padx=10)

    def _build_canvas(self):
        self.canvas = tk.Canvas(self.root, bg=BG, highlightthickness=0, bd=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<ButtonPress-1>", self._canvas_press)
        self.canvas.bind("<B1-Motion>", self._canvas_drag)
        self.canvas.bind("<ButtonRelease-1>", self._canvas_release)
        self.canvas.bind("<Button-3>", self._canvas_right)
        self.canvas.bind("<Motion>", self._canvas_hover)

    def _build_statusbar(self):
        bar = tk.Frame(self.root, bg="#0a0a0a", height=22)
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        self.status_var = tk.StringVar(value="Connected to %s · addin %s" % (self.conn.host, self.info.get("version", "?")))
        self.status_label = tk.Label(bar, textvariable=self.status_var, bg="#0a0a0a", fg=DIM,
                                     font=("Segoe UI", 8), anchor="w", padx=8)
        self.status_label.pack(fill=tk.X)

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
                if sub:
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
        scale = min((w - 8) / self.design_w, (h - 8) / self.design_h)
        if scale <= 0:
            return
        pw = max(1, int(round(self.design_w * scale)))
        ph = max(1, int(round(self.design_h * scale)))
        self._scale = scale
        self._ox = (w - pw) // 2
        self._oy = (h - ph) // 2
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
        if getattr(self, "device_layout", None):
            self._layout_oleds()
            self._draw_fader()
            self._draw_phys()
        self._update_screen_photo()

    def _px(self, x, y):
        return (self._ox + x * self._scale, self._oy + y * self._scale)

    def _load_pad_colors(self):
        try:
            with open(PAD_STATE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            for k, v in data.items():
                pid = int(k)
                if 1 <= pid <= 64 and isinstance(v, list) and len(v) == 3:
                    self.pad_colors[pid] = tuple(max(0, min(255, int(c))) for c in v)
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
        self._pad_items = []
        self._pad_photos = []
        sc = self._scale
        outside = self._scale <= 0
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
            self._pad_photos.append(photo)
            cx, cy = self._px(x, y)
            item = self.canvas.create_image(cx, cy, anchor="nw", image=photo, tags=("pads",))
            self._pad_items.append(item)
        try:
            self.canvas.tag_raise("screen")
            self.canvas.tag_raise("latched")
            self.canvas.tag_raise("press")
        except Exception:
            pass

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
        for name, val in self.button_leds.items():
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
        try:
            self.canvas.tag_raise("screen")
            self.canvas.tag_raise("latched")
            self.canvas.tag_raise("press")
        except Exception:
            pass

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

    def _device_led_loop(self):
        """Poll the addin's /leds (mpc-addin-remote with the LED hook) and mirror the panel lights."""
        last = None
        last_oled = None
        in_pos = None
        input_ok = True
        oleds_ok = bool(getattr(self, "device_layout", None) and self.device_layout.get("oleds"))
        while not self._closing:
            if oleds_ok:
                try:
                    oj = json.loads(self.conn.get("/oleds", timeout=3.0))
                    if oj.get("serial") != last_oled:
                        last_oled = oj.get("serial")
                        self.post(lambda oj=oj: self._apply_oleds(oj))
                except Exception as e:
                    if "404" in str(e):
                        oleds_ok = False
            if input_ok:
                try:
                    q = "/input" if in_pos is None else "/input?since=%d" % in_pos
                    ij = json.loads(self.conn.get(q, timeout=3.0))
                    in_pos = ij.get("pos", in_pos)
                    if ij.get("events"):
                        self.post(lambda ev=ij["events"]: self._apply_input(ev))
                except Exception as e:
                    if "404" in str(e):
                        input_ok = False
            try:
                js = json.loads(self.conn.get("/leds", timeout=3.0))
            except Exception as e:
                if "404" in str(e):
                    self.post(lambda: self.set_status("Lights: this addin has no /leds (needs the LED hook build)"))
                    return
                time.sleep(1.0)
                continue
            if js.get("serial") != last:
                last = js.get("serial")
                self.post(lambda js=js: self._apply_device_leds(js))
            time.sleep(0.12)

    # ------------------------------------------------- Akai screen sharing, audio, recording
    def _start_rscreen(self):
        def on_frame(im):
            self._rs_frame = im
            self.post(self._apply_rs_frame)

        def on_audio(rate, ch, pos, pcm):
            if self.audio_player is not None:
                self.audio_player.feed(rate, ch, pcm)
            if self.recorder is not None:
                self.recorder.add_audio(rate, ch, pcm)

        def on_status(text):
            self.post(lambda t=text: self.set_status("Screen sharing: " + t.replace("screen sharing: ", "")))

        self.rs = rscreen.RemoteScreen(self.conn.host, self.rscreen_password, on_frame=on_frame,
                                       on_audio=on_audio, on_status=on_status,
                                       max_fps=1 if getattr(self, "_audio_only", False) else 0)
        self.rs.want_audio = False
        self.rs.start()
        if not getattr(self, "_watching_rs", False):
            self._watching_rs = True
            self.root.after(5000, self._watch_rscreen)
            self.root.after(1000, self._update_conn_info)

    def _update_conn_info(self):
        if self._closing:
            return
        st = self.rs.stats() if self.rs is not None else None
        if st is not None and getattr(self, "conn_info", None) is not None:
            if self.rs.connected():
                parts = ["%.0f fps" % st["fps"], "%.1f Mbit/s" % st["mbit"], "quality %d/5" % (5 - st["level"])]
                if st["rtt_ms"] is not None:
                    parts.append("%.0f ms" % st["rtt_ms"])
                if st["audio"] and (self.audio_player is not None or self.recorder is not None):
                    rate, ch, codec = st["audio"]
                    parts.append("audio %.1f kHz %s" % (rate / 1000.0, {0: "PCM", 1: "ADPCM", 2: "lossless"}.get(codec, "?")))
                self.conn_info.configure(text="Remote Screen: " + " · ".join(parts))
            else:
                self.conn_info.configure(text="Remote Screen: connecting...")
        self.root.after(1000, self._update_conn_info)

    def _watch_rscreen(self):
        """Reconnect after a drop (MPC restart, Wi-Fi)."""
        if self._closing:
            return
        if self.rs is not None and self.rs.sock is None and (self.rs._thread is None or not self.rs._thread.is_alive()):
            audio = self.rs.want_audio
            self._start_rscreen()
            if audio:
                self.rs.want_audio = True
        self.root.after(5000, self._watch_rscreen)

    def _audio_when_ready(self, tries=0):
        """After opening a sound-only link: switch audio on once the MPC has said what it offers."""
        if self._closing or self.rs is None:
            return
        if self.rs.error:
            self.set_status("Audio: %s" % self.rs.error, error=True)
            self.rs = None
            return
        if not self.rs.connected():
            if tries < 40:
                self.root.after(250, lambda: self._audio_when_ready(tries + 1))
            else:
                self.set_status("Audio: no answer from the MPC's Remote Screen (is it on?)", error=True)
            return
        self.toggle_audio()

    def _apply_rs_frame(self):
        im = getattr(self, "_rs_frame", None)
        if im is None or self._closing:
            return
        if getattr(self, "_audio_only", False):        # the addin draws the screen in this window
            return
        self._last_frame_pil = im.convert("RGBA")
        self._update_screen_photo()
        self._update_big_screen(self._last_frame_pil)

    def toggle_audio(self):
        if self.rs is None:
            if rscreen is None:
                return
            # addin-screen window: open the MPC's screen sharing for its sound only (picture at 1 frame/s)
            pw = load_config().get("rscreen_passwords", {}).get(self.conn.host)
            if pw is None:
                pw = ask_password(self.root, self.conn.host)
                if pw is None:
                    return
                c = load_config()
                c.setdefault("rscreen_passwords", {})[self.conn.host] = pw
                save_config(c)
            self.rscreen_password = pw
            self._audio_only = True
            self._start_rscreen()
            self.set_status("Audio: connecting to the MPC's Remote Screen...")
            self.root.after(300, self._audio_when_ready)
            return
        if self.audio_player is None:
            if not media.AudioPlayer.available:
                self.set_status("Audio needs the sounddevice package", error=True)
                return
            if not self.rs.audio_caps:
                self.set_status("Audio: this MPC doesn't share its audio - switch on Preferences > Enhancements > "
                                "Remote Screen > Share Audio", error=True)
                return
            self.audio_player = media.AudioPlayer(load_config().get("audio_device", ""))
            self.rs.set_audio(True)
            self.audio_btn.configure(bg=ACCENT)
            self.set_status("Audio on - waiting for sound from the MPC")
            self.root.after(2500, self._audio_check)
        else:
            if self.recorder is None:
                self.rs.set_audio(False)
            self.audio_player.close()
            self.audio_player = None
            self.audio_btn.configure(bg="#272727")
            self.set_status("Audio off")

    def _audio_check(self):
        p = self.audio_player
        if p is None or self._closing:
            return
        if p.stream is None and getattr(p, "last_error", None):
            self.set_status("Audio output failed: %s" % p.last_error, error=True)
        elif p.fmt is None:
            self.set_status("Audio on, but no sound has arrived from the MPC yet", error=True)
        else:
            self.set_status("Audio on: %.1f kHz from the MPC" % (p.fmt[0] / 1000.0))

    def toggle_record(self):
        if self.recorder is None:
            try:
                rec = media.Recorder(lambda: self.compose_frame(1600), name="%s" % (
                    "MPC Live III" if self.model == "live3" else "Force"), on_status=self.set_status)
                if self.rs is not None and self.rs.audio_caps:
                    self.rs.set_audio(True)          # recording takes the MPC's audio too
                rec.start()
            except Exception as e:
                self.set_status("Record failed: %s" % e, error=True)
                return
            self.recorder = rec
            self.rec_btn.configure(bg="#c0392b", text="Stop")
            self.set_status("Recording to %s" % rec.path)
        else:
            rec, self.recorder = self.recorder, None
            self.rec_btn.configure(bg="#272727", text="Record")
            if self.rs is not None and self.audio_player is None:
                self.rs.set_audio(False)
            self.set_status("Saving the recording...")
            self.submit(rec.stop, lambda path, err: self.set_status(
                ("Saved %s" % path) if err is None else ("Recording failed: %s" % err), error=err is not None))

    def compose_frame(self, width=1600):
        """The controller as shown (panel, live screen, lights, presses) as a PIL RGB image, built in
        software so recordings do not depend on the window or display scaling."""
        base = self._panel_base_img
        k = width / float(base.width)
        key = (width, id(base))
        if getattr(self, "_compose_base", (None, None))[0] != key:
            bg = Image.new("RGB", (width, int(base.height * k)), (16, 16, 16))
            small = base.resize(bg.size, _LANCZOS)
            bg.paste(small, mask=small.split()[3])
            self._compose_base = (key, bg)
        img = self._compose_base[1].copy().convert("RGBA")
        sc = width / float(self.design_w)
        d = ImageDraw.Draw(img)

        def R(x, y):
            return int(round(x * sc)), int(round(y * sc))
        if self._last_frame_pil is not None:
            sx, sy, sw, sh = self.screen_rect
            img.paste(self._last_frame_pil.convert("RGB").resize((int(sw * sc), int(sh * sc)), Image.BILINEAR,
                                                                 reducing_gap=2.0), R(sx, sy))
        m = getattr(self, "touch_mark", None)
        if m and getattr(self, "show_presses", True):
            sx, sy, sw, sh = self.screen_rect
            ov = touch_overlay_image(int(sw * sc), int(sh * sc), m, list(getattr(self, "touch_trail", ())),
                                     time.monotonic())
            if ov is not None:
                img.alpha_composite(ov, R(sx, sy))
        for p in self.pads:
            x, y, w, h = p["rect"]
            zones = self.pad_zones.get(p["name"]) or [None] * self.pad_zone_count
            img.alpha_composite(pad_zone_image(zones, p["num"] if len(self.pads) <= 16 else None, w * sc, h * sc),
                                R(x, y))
        defs = {b["name"]: b for b in self.button_defs}
        for name, val in dict(self.dev_button_leds).items():
            b = defs.get(name)
            level = self.device_led_level(val)
            if b and level > 0 and b.get("label_pos") != "above":
                ck = (name, level, round(sc, 4))
                cache = self.__dict__.setdefault("_lit_cache", {})
                if ck not in cache:
                    cache[ck] = self.device_lit_label_image(b, level, sc)
                img.alpha_composite(cache[ck], (R(b["x"], b["y"])[0] - 3, R(b["x"], b["y"])[1] - 3))
        for name, rgb in dict(self.seq_colours).items():
            b = defs.get(name)
            if not b or rgb is None:
                continue
            x, y, w, h = b["x"], b["y"], b["w"], b["h"]
            if b.get("led") == "bar":
                d.rectangle((R(x + w * .2, y + h * .3), R(x + w * .8, y + h * .6)), fill=rgb)
            else:
                ov = Image.new("RGBA", (max(1, int(w * sc)), max(1, int(h * sc))), (0, 0, 0, 0))
                ImageDraw.Draw(ov).rounded_rectangle((0, 0, ov.width - 1, ov.height - 1),
                                                     radius=max(1, int(min(4.0, h * .18) * sc)), fill=tuple(rgb) + (150,))
                img.alpha_composite(ov, R(x, y))
        for i, val in enumerate(self.qlink_dot_values):
            if val > 0 and i < len(self.led_centers):
                cx, cy = self.led_centers[i]
                d.ellipse((R(cx - self.led_r, cy - self.led_r), R(cx + self.led_r, cy + self.led_r)), fill=(255, 40, 30))
        rl = self.device_layout.get("rate_lights")
        if rl and self.strip_light_values:
            x, y, w, h = rl["rect"]
            n = len(self.strip_light_values)
            r = min(w * 0.11, h / n * 0.3)
            for i, val in enumerate(self.strip_light_values):
                if val > 0:
                    cy, cx = y + h - (i + 0.5) * h / n, x + w * 0.22
                    d.ellipse((R(cx - r, cy - r), R(cx + r, cy + r)), fill=(255, 36, 28))
        for pic, o in zip(getattr(self, "oled_pics", []) or [], self.device_layout.get("oleds", [])):
            x, y, w, h = o["rect"]
            kk = min(w / 128.0, h / 32.0) * sc
            t = pic.resize((512, 128), Image.NEAREST).resize((max(1, int(128 * kk)), max(1, int(32 * kk))), _LANCZOS)
            cx, cy = R(x + w / 2.0, y + h / 2.0)
            img.paste(t.convert("RGB"), (cx - t.width // 2, cy - t.height // 2))
        cf = self.device_layout.get("crossfader")
        if cf:
            tx, ty, tw, th = cf["rect"]
            cx_, cy_, cw, ch = cf["cap"]
            x0 = tx + getattr(self, "fader_value", 64) / 127.0 * tw - cw / 2.0
            d.rectangle((R(x0, cy_), R(x0 + cw, cy_ + ch)), fill=(74, 74, 76), outline=(12, 12, 12))
        for i, (cx, cy) in enumerate(self.knob_centers):          # the knob's marker tick at its angle
            a = math.radians(self._knob_angles[i])
            r = self.knob_r
            d.line((R(cx + r * .84 * math.sin(a), cy - r * .84 * math.cos(a)),
                    R(cx + r * .99 * math.sin(a), cy - r * .99 * math.cos(a))), fill=(242, 234, 220), width=max(2, int(sc * 2)))
        now = time.monotonic()
        for name, (down, t) in list(getattr(self, "press_marks", {}).items()):
            mr = self._mark_rect(name)
            if mr is None:
                continue
            x, y, w, h, rnd = mr
            ov, mg = press_mark_image(w * sc, h * sc, down, now - t, rnd)
            if ov is not None:
                X, Y = R(x, y)
                img.alpha_composite(ov, (max(0, X - mg), max(0, Y - mg)))
        return img.convert("RGB")

    def _apply_input(self, events):
        """Physical presses and turns on the hardware: outline held buttons/pads, spin knobs and the wheel."""
        changed = False
        knob_index = {n: i for i, n in self.knob_names.items()}
        for st, d1, d2 in events:
            kind, ch = st >> 4, (st & 15) + 1
            if kind in (8, 9):
                name = self.input_names.get(("note", ch, d1))
                if not name:
                    continue
                if kind == 9 and d2 > 0:
                    self.phys_down.add(name)
                    self.press_marks[name] = (True, time.monotonic())
                else:
                    self.phys_down.discard(name)
                    self.press_marks[name] = (False, time.monotonic())
                changed = True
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
        if changed:
            self._draw_phys()

    def mark_press(self, name, down):
        """Show a control as pressed (down) or start its release ripple."""
        if not hasattr(self, "press_marks"):
            self.press_marks = {}
        self.press_marks[name] = (down, time.monotonic())
        self._draw_phys()

    def _mark_rect(self, name):
        """(x, y, w, h, round) of a control in design units, for its press mark."""
        touch_to_knob = {t: i for i, t in self.touch_names.items()}
        if name in touch_to_knob:
            cx, cy = self.knob_centers[touch_to_knob[name]]
            r = self.knob_r * 1.08
            return cx - r, cy - r, 2 * r, 2 * r, True
        rect = self.button_rects.get(name)
        return (rect + (False,)) if rect else None

    def _draw_phys(self):
        """Press marks on buttons, pads and knobs; keeps itself running while a ripple is fading."""
        if not self._scale or not HAVE_PIL:
            return
        self.canvas.delete("phys")
        self._phys_photos = []
        now = time.monotonic()
        active = False
        for name, (down, t) in list(getattr(self, "press_marks", {}).items()):
            mr = self._mark_rect(name)
            if mr is None:
                continue
            x, y, w, h, rnd = mr
            img, mg = press_mark_image(w * self._scale, h * self._scale, down, now - t, rnd)
            if img is None:
                del self.press_marks[name]
                continue
            active = active or not down
            photo = ImageTk.PhotoImage(img)
            self._phys_photos.append(photo)
            X, Y = self._px(x, y)
            self.canvas.create_image(X - mg, Y - mg, anchor="nw", image=photo, tags=("phys",))
        try:
            self.canvas.tag_raise("phys")
        except Exception:
            pass
        if active and not getattr(self, "_phys_job", None):
            def tick():
                self._phys_job = None
                self._draw_phys()
            self._phys_job = self.root.after(33, tick)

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

    def _fader_to(self, bx):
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
        self.conn.set_value("CROSSFADER", v)
        return v

    def _fader_sent(self, sent, err):
        self._fader_busy = False
        if err is not None:
            self.set_status("Crossfader failed: %s" % err, error=True)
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
            self.set_status("Touch strip failed: %s" % err, error=True)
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
    def _usbmon_binary_line(line, state):
        """Parse one line from the usbmon_reader helper: '<type> <xfer> <ep> <dev> <status> <len> <hex>'."""
        parts = line.split()
        if len(parts) < 7:
            return []
        typ, ep = parts[0], int(parts[2])
        if typ != "S" or (ep & 0x80):
            return []
        try:
            data = bytes.fromhex(parts[6])
        except Exception:
            return []
        return App._usbmidi_events(data, state)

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
        pads_changed = False
        leds_changed = False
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
                    if self.pad_colors.get(pid) != rgb:
                        self.pad_colors[pid] = rgb
                        pads_changed = True
        if pads_changed:
            self._save_pad_colors()
            self._layout_pads()
        if leds_changed:
            self._save_button_leds()
            self._layout_button_leds()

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
    def _screen_loop(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        half = 0 if HAVE_PIL else 1
        reported = False
        while not self._closing:
            port = self.conn.local_port
            if not port:
                time.sleep(0.3)
                continue
            host = self.conn.host if getattr(self.conn, "direct", False) else "127.0.0.1"
            url = "http://%s:%d/stream?half=%d&fps=8" % (host, port, half)
            try:
                # No read timeout: /stream intentionally sends nothing while the screen is unchanged.
                with opener.open(url, timeout=None) as resp:
                    reported = False
                    while not self._closing:
                        line = resp.readline()
                        if not line:
                            raise EOFError("screen stream closed")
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
                        self._accept_screen_frame(data)
            except Exception as e:
                if self._closing:
                    break
                if not reported:
                    reported = True
                    self.post(lambda e=e: self.set_status("Screen stream: %s (retrying)" % e, error=True))
                time.sleep(1.0)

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
        self.post(self._apply_latest_frame)

    def _apply_latest_frame(self):
        if self._closing:
            return
        data = getattr(self, "_latest_frame_data", None)
        if data is None:
            return
        if not HAVE_PIL:
            try:
                self._screen_photo = tk.PhotoImage(data=base64.b64encode(data).decode("ascii"))
                self._update_screen_item()
            except Exception as e:
                self.set_status("Screen frame error: %s" % e, error=True)
            return
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
            if im.mode != "RGBA":
                im = im.convert("RGBA")
            self._last_frame_pil = im
            self._last_frame_png = data
            if im.size == (1280, 800) and getattr(self, "model", "one") == "one":
                bank = self._detect_qlink_bank(im)
                if bank:
                    self._set_qlink_bank(bank)
            self._update_screen_photo()
            self._update_big_screen(im)
        except Exception as e:
            self.set_status("Screen frame error: %s" % e, error=True)

    def _update_screen_item(self):
        if not self._scale or self._screen_photo is None:
            return
        sx, sy = self._px(self.screen_rect[0], self.screen_rect[1])
        if self._screen_item is None:
            self._screen_item = self.canvas.create_image(sx, sy, anchor="nw", image=self._screen_photo,
                                                         tags=("screen",))
        else:
            self.canvas.itemconfigure(self._screen_item, image=self._screen_photo)
            self.canvas.coords(self._screen_item, sx, sy)
        # keep screen above panel background but below dynamic outlines
        try:
            self.canvas.tag_raise("screen")
        except Exception:
            pass

    def _update_screen_photo(self):
        if not HAVE_PIL or not self._scale:
            return
        if self._last_frame_pil is None:
            return
        w = max(1, int(round(self.screen_rect[2] * self._scale)))
        h = max(1, int(round(self.screen_rect[3] * self._scale)))
        im = self._last_frame_pil
        small = im.resize((w, h), _LANCZOS) if im.size != (w, h) else im
        self._screen_photo = ImageTk.PhotoImage(small)
        self._update_screen_item()

    def _update_big_screen(self, im):
        if self.big_label is None:
            return
        try:
            if not self.big_label.winfo_exists():
                self.big_label = None
                return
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
    def _set_touch_mark(self, x, y, down):
        now = time.monotonic()
        if down and (self.touch_mark is None or not self.touch_mark[2]):
            self.touch_trail.clear()
        self.touch_mark = (x, y, down, now)
        if down:
            self.touch_trail.append((x, y, now))
        self._draw_touch_mark()

    def _draw_touch_mark(self):
        """Redraw the press marks; keeps itself running while a ripple or trail is fading."""
        try:
            self.canvas.delete("tmark")
        except Exception:
            return
        m = self.touch_mark
        if not m or not self.show_presses or not self._scale or not HAVE_PIL:
            return
        sx, sy, sw, sh = self.screen_rect
        w, h = int(sw * self._scale), int(sh * self._scale)
        now = time.monotonic()
        img = touch_overlay_image(w, h, m, list(self.touch_trail), now)
        if img is None:
            return
        self._tmark_photo = ImageTk.PhotoImage(img)
        X, Y = self._px(sx, sy)
        self.canvas.create_image(X, Y, anchor="nw", image=self._tmark_photo, tags=("tmark",))
        if not getattr(self, "_tmark_job", None) and (not m[2] or len(self.touch_trail) > 1):
            def tick():
                self._tmark_job = None
                self._draw_touch_mark()
            self._tmark_job = self.root.after(33, tick)

    def _touch_down(self, x, y):
        self._set_touch_mark(x, y, True)
        self._screen_touch_down = True
        self._screen_last_xy = (x, y)
        self._screen_last_t = time.monotonic()
        if self.rs is not None and self.rs.connected():
            self.rs.touch(0, x, y)
            return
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
            self._set_touch_mark(x, y, True)
            if self.rs is not None and self.rs.connected():
                self.rs.touch_move(0, x, y)
                return
            self.submit(lambda x=x, y=y: self.conn.touch_move(x, y))

    def _touch_up(self):
        if not self._screen_touch_down:
            return
        self._screen_touch_down = False
        self._set_touch_mark(self._screen_last_xy[0], self._screen_last_xy[1], False)
        if self.rs is not None and self.rs.connected():
            self.rs.touch_up(0, *self._screen_last_xy)
            return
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
        for b in self.button_defs:
            x, y, w, h = b["x"], b["y"], b["w"], b["h"]
            if x <= bx <= x + w and y <= by <= y + h:
                return ("button", b)
        return None

    def _flash_rect(self, rect):
        if not self._scale:
            return
        x, y, w, h = rect
        x0, y0 = self._px(x - 2, y - 2)
        x1, y1 = self._px(x + w + 2, y + h + 2)
        item = self.canvas.create_rectangle(x0, y0, x1, y1, outline="#ffd28a",
                                            width=max(2, int(round(2.5 * self._scale))), tags=("press",))
        self.root.after(120, lambda it=item: self._safe_delete(it))

    def _safe_delete(self, item):
        try:
            self.canvas.delete(item)
        except Exception:
            pass

    def _canvas_press(self, event):
        bxby = self._canvas_base_xy(event)
        if not bxby:
            return
        bx, by = bxby
        hit = self._hit_test(bx, by)
        if not hit:
            return
        kind, data = hit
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
            self.qlink_down(i)
            if getattr(self, "device_layout", None):
                self.mark_press(self.touch_names[i], True)
                self._click_mark = self.touch_names[i]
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
            self.set_status("Data dial")
        elif kind == "pad":
            name = data["name"]
            self._drag = "pad"
            self.tap_button(name, hold=90)
            if getattr(self, "device_layout", None):
                self.mark_press(name, True)
                self._click_mark = name
            else:
                self._flash_rect(data["rect"])
            self.set_status("Pad %d" % data["num"])
        else:
            b = data
            self._drag = "button"
            if b["latch_default"]:
                self.toggle_latch(b["name"])
            else:
                self.tap_button(b["name"])
            if getattr(self, "device_layout", None):
                self.mark_press(b["name"], True)
                self._click_mark = b["name"]
            else:
                self._flash_rect((b["x"], b["y"], b["w"], b["h"]))
            if not b["latch_default"]:
                self.set_status("Button: %s" % b["name"])

    def _canvas_drag(self, event):
        bxby = self._canvas_base_xy(event)
        if not bxby or not self._drag:
            return
        bx, by = bxby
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
        cm = getattr(self, "_click_mark", None)
        if cm:
            self._click_mark = None
            if cm not in self.latched:                 # held (latched) controls keep their mark
                self.mark_press(cm, False)
        if drag == "screen":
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
            if d["moved"] == 0 and "CURSOR-CENTRE" in self.available:
                self.tap_button("CURSOR-CENTRE", hold=100)

    def _canvas_right(self, event):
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
        elif kind in ("button", "pad"):
            name = data["name"] if kind == "pad" else data["name"]
            self.toggle_latch(name, None)

    def _canvas_hover(self, event):
        if self._drag:
            return
        try:
            bxby = self._canvas_base_xy(event)
            if not bxby:
                return
            hit = self._hit_test(*bxby)
            self.canvas.configure(cursor="hand2" if hit else "")
        except Exception:
            pass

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
        if not self.conn.alive():
            try:
                self.link_label.configure(fg=ERR)
            except Exception:
                pass
        if not self._closing:
            self.root.after(30, self._poll_ui)

    # --------------------------------------------------------- fullscreen
    def toggle_fullscreen(self):
        self._fullscreen = not self._fullscreen
        try:
            self.root.attributes("-fullscreen", self._fullscreen)
        except Exception:
            pass
        if self._fullscreen:
            self.set_status("Fullscreen — press F11 or Esc to exit")

    def _escape(self, event=None):
        if self._fullscreen:
            self.toggle_fullscreen()
        else:
            self.on_close()

    # ---------------------------------------------------------- actions
    def submit(self, fn, done=None):
        self.worker.submit(fn, done)

    def tap_button(self, name, hold=120):
        if name not in self.available:
            self.set_status("%s is not in the MPC profile" % name, error=True)
            return
        if name == "QLINK-BANK":
            self._set_qlink_bank(self.qlink_bank % 4 + 1)
        self.submit(lambda n=name, h=hold: self.conn.button(n, hold=h),
                    lambda r, err: None if err is None else self.set_status("%s failed: %s" % (name, err), error=True))

    def toggle_latch(self, name, widget=None):
        if name in self.latched:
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
        self.root.after(2000, self._keepalive)

    # ---------------------------------------------------------- Q-Links
    def qlink_op(self, op):
        with self._ql_cond:
            self._ql_ops.append(op)
            self._ql_cond.notify()

    def qlink_down(self, idx):
        self._qlink_active.add(idx)
        self.qlink_op(("down", idx))

    def qlink_turn(self, idx, delta):
        if not delta:
            return
        self.qlink_op(("turn", idx, int(delta)))

    def qlink_up(self, idx):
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
            except Exception as e:
                self.post(lambda e=e: self.set_status("Q-Link failed: %s" % e, error=True))

    def do_dial(self, delta):
        if not delta:
            return
        self.submit(lambda d=delta: self.conn.dial(d),
                    lambda r, err: None if err is None else self.set_status("Dial failed: %s" % err, error=True))

    # ------------------------------------------------------------ popups
    def _toplevel(self, key, title, geometry):
        w = self._popups.get(key)
        if w is not None:
            try:
                if w.winfo_exists():
                    w.lift()
                    w.focus_set()
                    return w, False
            except Exception:
                self._popups.pop(key, None)
        w = tk.Toplevel(self.root)
        w.title(title)
        try:
            w.iconbitmap(default=ICON_PATH)
        except Exception:
            pass
        w.configure(bg=BG)
        w.geometry(geometry)
        w.protocol("WM_DELETE_WINDOW", lambda k=key, ww=w: self._close_popup(k, ww))
        self._popups[key] = w
        return w, True

    def _close_popup(self, key, w):
        self._popups.pop(key, None)
        if key == "bigscreen":
            self.big_label = None
            self.big_photo = None
        try:
            w.destroy()
        except Exception:
            pass

    def _plain_button(self, parent, name, label=None):
        text = label or self.meta.get("buttons", {}).get(name, _pretty(name))
        b = tk.Button(parent, text=text, wraplength=150, justify=tk.CENTER, bg="#333333", fg="#ededed",
                      activebackground="#4b4b4b", activeforeground="#ffffff", relief=tk.FLAT,
                      font=("Segoe UI", 9), command=lambda n=name: self.tap_button(n))
        if name not in self.available:
            b.configure(state=tk.DISABLED, bg="#252525", fg="#666666")
        return b

    def open_all_buttons(self):
        w, new = self._toplevel("all", "MPC buttons - full profile", "760x640")
        if not new:
            return
        tk.Label(w, text="All buttons in buttons.conf. Right-click a button to hold/latch.", bg=BG, fg=DIM,
                 font=("Segoe UI", 9)).pack(anchor="w", padx=10, pady=8)
        sf = ScrollFrame(w)
        sf.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))
        grid = tk.Frame(sf.inner, bg=BG)
        grid.pack(fill=tk.X, padx=2, pady=2)
        cols = 3
        for c in range(cols):
            grid.grid_columnconfigure(c, weight=1)
        for i, name in enumerate(self.buttons):
            b = self._plain_button(grid, name)
            b.grid(row=i // cols, column=i % cols, sticky="nsew", padx=4, pady=3)
            b.bind("<Button-3>", lambda e, n=name, ww=b: self.toggle_latch(n, ww))
            if name in self.latched:
                b.configure(bg=ACCENT)

    def open_qlink_modes(self):
        w, new = self._toplevel("qlink", "MPC Q-Link modes", "540x320")
        if not new:
            return
        tk.Label(w, text="Q-Link mode / bank buttons", bg=BG, fg=ACCENT,
                 font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=12, pady=(10, 4))
        tk.Label(w, text="For the Baglama+ screen mapping the MPC project should be in Screen mode.\n"
                         "The 4 LEDs above the panel's Q-LINK button show the current Q-Link bank.",
                 bg=BG, fg=DIM, justify=tk.LEFT, font=("Segoe UI", 9)).pack(anchor="w", padx=12, pady=(0, 8))
        for group, names in (
            ("Modes", ["QLINK-MODE-SCREEN", "QLINK-MODE-PROGRAM", "QLINK-MODE-PROJECT",
                       "QLINK-MODE-PAD-SCENE", "QLINK-MODE-PAD-PARAM"]),
            ("Bank", ["QLINK-BANK"]),
        ):
            lf = tk.LabelFrame(w, text=group, bg=BG, fg=FG, font=("Segoe UI", 9, "bold"))
            lf.pack(fill=tk.X, padx=12, pady=4)
            for name in names:
                text = self.meta.get("buttons", {}).get(name, _pretty(name))
                b = tk.Button(lf, text=text, bg="#333333", fg="#ededed", activebackground="#4b4b4b",
                              activeforeground="#ffffff", relief=tk.FLAT, font=("Segoe UI", 9),
                              command=lambda n=name: self.tap_button(n))
                b.pack(side=tk.LEFT, padx=4, pady=6)

    def open_big_screen(self):
        w, new = self._toplevel("bigscreen", "MPC Live Screen (1280x800)", "1280x800")
        if not new:
            return
        self.big_label = tk.Label(w, bg="#000000", fg="#888888", text="Waiting for MPC screen...",
                                  font=("Segoe UI", 12), bd=0, highlightthickness=0)
        self.big_label.pack(fill=tk.BOTH, expand=True)
        self.big_label.bind("<ButtonPress-1>", self._big_down)
        self.big_label.bind("<B1-Motion>", self._big_move)
        self.big_label.bind("<ButtonRelease-1>", self._big_up)
        self.big_label.configure(cursor="hand2")
        if HAVE_PIL and self._last_frame_pil is not None:
            self._update_big_screen(self._last_frame_pil)

    def toggle_expander(self):
        if getattr(self, "model", "one") != "one":
            self.set_status("The Expander layout is for the MPC One only")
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
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        if mode == "wide":
            w = min(1900, sw - 40)
            h = min(920, sh - 90)
        else:
            w = min(1120, sw - 40)
            h = min(1040, sh - 70)
        self.root.geometry("%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 2)))
        try:
            self.root.update_idletasks()
            self._pending_canvas_size = (max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height()))
            self._do_resize()
        except Exception:
            pass
        self.set_status("Layout: %s" % ("widescreen (expander)" if mode == "wide" else "square panel"))

    def apply_skin(self, key):
        if key not in SKINS:
            return
        self.skin_key = key
        self.skin = SKINS[key]
        cfg = load_config()
        cfg["skin"] = key
        save_config(cfg)
        if HAVE_PIL and self._panel_base_img is not None:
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

    def open_settings(self):
        w, new = self._toplevel("settings", "Settings", "500x360")
        if not new:
            return
        for child in w.winfo_children():
            child.destroy()
        cfg = load_config()
        tk.Label(w, text="MPC address (IP or hostname):", bg=BG, fg=FG,
                 font=("Segoe UI", 10)).pack(anchor="w", padx=14, pady=(14, 4))
        host_var = tk.StringVar(value=cfg.get("host", self.conn.host))
        ent = tk.Entry(w, textvariable=host_var, width=32, font=("Segoe UI", 10))
        ent.pack(anchor="w", padx=14)
        tk.Label(w, text="Applied on the next start (current connection stays open).",
                 bg=BG, fg=DIM, font=("Segoe UI", 8)).pack(anchor="w", padx=14, pady=(2, 10))

        tk.Label(w, text="Panel skin:", bg=BG, fg=FG, font=("Segoe UI", 10)).pack(
            anchor="w", padx=14, pady=(6, 4))
        skin_var = tk.StringVar(value=self.skin_key)
        grid = tk.Frame(w, bg=BG)
        grid.pack(anchor="w", padx=14, pady=(0, 2))
        swatches = {"red": "#a51e25", "blue": "#1e4aa8", "gold": "#b98d3a",
                    "black": "#2b2c2f", "renaissance": "#d6d4cb"}
        for idx, key in enumerate(SKIN_ORDER):
            cell = tk.Frame(grid, bg=BG)
            cell.grid(row=idx // 2, column=idx % 2, sticky="w", padx=(0, 18), pady=2)
            sw = tk.Frame(cell, bg=swatches.get(key, "#444"), width=14, height=14,
                          highlightthickness=1, highlightbackground="#777")
            sw.pack(side=tk.LEFT, padx=(0, 5))
            sw.pack_propagate(False)
            def pick(k=key):
                skin_var.set(k)
                self.apply_skin(k)
                self.set_status("Skin: %s" % SKINS[k]["name"])
            tk.Radiobutton(cell, text=SKINS[key]["name"], variable=skin_var, value=key,
                           command=pick, bg=BG, fg=FG, selectcolor="#333333",
                           activebackground=BG, activeforeground=FG,
                           font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Label(w, text="Skins apply immediately and are saved to config.json.",
                 bg=BG, fg=DIM, font=("Segoe UI", 8)).pack(anchor="w", padx=14, pady=(4, 0))

        marks_var = tk.BooleanVar(value=cfg.get("show_presses", True))
        tk.Checkbutton(w, text="Show screen presses (a mark where you touch; also in recordings)",
                       variable=marks_var, bg=BG, fg=FG, selectcolor="#333333", activebackground=BG,
                       activeforeground=FG, font=("Segoe UI", 9)).pack(anchor="w", padx=10, pady=(10, 0))
        audio_var = tk.StringVar(value=cfg.get("audio_device", ""))
        devices = media.AudioPlayer.output_devices() if media is not None else []
        if devices:
            row = tk.Frame(w, bg=BG)
            row.pack(anchor="w", padx=14, pady=(8, 0))
            tk.Label(row, text="Audio output (screen sharing):", bg=BG, fg=FG, font=("Segoe UI", 9)).pack(side=tk.LEFT)
            opts = ["(system default)"] + devices
            shown = tk.StringVar(value=audio_var.get() or opts[0])
            tk.OptionMenu(row, shown, *opts).pack(side=tk.LEFT, padx=6)
        else:
            shown = None

        def save():
            new_host = host_var.get().strip()
            c = load_config()
            if new_host:
                c["host"] = new_host
            c["skin"] = self.skin_key
            c["show_presses"] = bool(marks_var.get())
            self.show_presses = c["show_presses"]
            if shown is not None:
                dev = shown.get()
                c["audio_device"] = "" if dev.startswith("(") else dev
                if self.audio_player is not None and c["audio_device"] != (self.audio_player.device or ""):
                    self.audio_player.close()
                    self.audio_player = media.AudioPlayer(c["audio_device"])
            save_config(c)
            if new_host and new_host != self.conn.host:
                self.set_status("Settings saved - new MPC address applies on next start")
            else:
                self.set_status("Settings saved")
            self._close_popup("settings", w)

        bf = tk.Frame(w, bg=BG)
        bf.pack(anchor="e", padx=14, pady=(14, 10))
        tk.Button(bf, text="Save", command=save, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=4)
        tk.Button(bf, text="Close", command=lambda: self._close_popup("settings", w),
                  font=("Segoe UI", 9)).pack(side=tk.LEFT)

    def open_diagnostics(self):
        w, new = self._toplevel("diag", "MPC diagnostics", "880x640")
        if not new:
            return
        parent = tk.Frame(w, bg=BG)
        parent.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        tk.Label(parent, text="Q-LINK / CONTROL DIAGNOSTICS", bg=BG, fg=ACCENT,
                 font=("Segoe UI", 10, "bold")).pack(anchor="w")
        tk.Label(parent, text="Capture records the MPC's raw control-surface stream (notes + controllers). To test Q-Links:\n"
                              "1) click Start capture  2) keep hands off ~4 s  3) turn each Q-Link knob slowly, e.g. 10 clicks\n"
                              "clockwise then 10 back  4) touch each Q-Link knob lightly  5) wait for the capture to finish.",
                 bg=BG, fg=DIM, justify=tk.LEFT, font=("Segoe UI", 9)).pack(anchor="w", pady=(4, 8))
        row = tk.Frame(parent, bg=BG)
        row.pack(fill=tk.X)
        tk.Label(row, text="Duration (s):", bg=BG, fg=FG).pack(side=tk.LEFT)
        self._diag_dur_var = tk.StringVar(value="15")
        tk.Entry(row, textvariable=self._diag_dur_var, width=4, bg="#2a2a2a", fg=FG,
                 insertbackground=FG, relief=tk.FLAT).pack(side=tk.LEFT, padx=(4, 10))
        self._diag_capture_btn = tk.Button(row, text="Start capture", bg=ACCENT, fg="#ffffff",
                                           activebackground="#ff9310", activeforeground="#ffffff",
                                           relief=tk.FLAT, command=self.start_capture)
        self._diag_capture_btn.pack(side=tk.LEFT, padx=4)
        tk.Button(row, text="SSH health report", bg="#333333", fg="#ededed", activebackground="#4b4b4b",
                  activeforeground="#ffffff", relief=tk.FLAT, command=self.health_report).pack(side=tk.LEFT, padx=4)
        tk.Button(row, text="Upload buttons profile", bg="#333333", fg="#ededed", activebackground="#4b4b4b",
                  activeforeground="#ffffff", relief=tk.FLAT, command=self.upload_profile).pack(side=tk.LEFT, padx=4)
        self._diag_text = tk.Text(parent, bg="#111111", fg="#d8d8d8", insertbackground=FG,
                                  relief=tk.FLAT, wrap=tk.WORD, font=("Consolas", 9), height=12)
        vs = tk.Scrollbar(parent, orient=tk.VERTICAL, command=self._diag_text.yview)
        self._diag_text.configure(yscrollcommand=vs.set)
        self._diag_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, pady=(10, 0))
        vs.pack(side=tk.RIGHT, fill=tk.Y, pady=(10, 0))
        self._diag_show("Captures are saved in %s\n" % CAPTURE_DIR)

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
            self._diag_capture_btn.configure(state=tk.DISABLED)
        self.set_status("Listening to MPC controls for %d s - turn Q-Links now..." % sec)
        self._diag_show("Listening for %d s... turn the Q-Link knobs slowly, touch them, press a few buttons." % sec)

        def done(text, err):
            if self._diag_capture_btn is not None:
                self._diag_capture_btn.configure(state=tk.NORMAL)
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
    def on_close(self):
        if self._closing:
            return
        self._closing = True
        for stop in (lambda: self.recorder and self.recorder.stop(), lambda: self.audio_player and self.audio_player.close(),
                     lambda: self.rs and self.rs.stop()):
            try:
                stop()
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
            with self._ql_cond:
                self._ql_cond.notify_all()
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


def main(argv=None):
    ap = argparse.ArgumentParser(description="%s %s: remote screen, hardware buttons and Q-Links for MPC One / One+"
                                 % (APP_NAME, APP_VERSION))
    ap.add_argument("--host", default=None,
                    help="MPC address (IP or hostname); defaults to $MPC_HOST or the saved config.json")
    ap.add_argument("--user", default=os.environ.get("MPC_SSH_USER", "root"), help="SSH user (default root)")
    ap.add_argument("--model", choices=sorted(MODELS), default=None,
                    help="panel to show: one, live3 or force (default: saved config, else one)")
    ap.add_argument("--direct", action="store_true", default=None,
                    help="reach the addin at <host>:6720 over the network instead of through an SSH tunnel")
    ap.add_argument("--screen", choices=("addin", "akai"), default=None,
                    help="screen source: the addin's capture (default) or the MPC's own screen sharing "
                         "(Preferences > Enhancements > Remote Screen; brings audio and recording with sound)")
    ap.add_argument("--version", action="version", version="%s %s" % (APP_NAME, APP_VERSION))
    args = ap.parse_args(argv)

    cfg = load_config()
    model = args.model or os.environ.get("MPC_MODEL") or cfg.get("model") or "one"
    direct = bool(args.direct if args.direct is not None else cfg.get("direct", False))
    if model != cfg.get("model") or direct != cfg.get("direct", False):
        cfg["model"] = model
        cfg["direct"] = direct
        save_config(cfg)
    host = args.host or os.environ.get("MPC_HOST") or cfg.get("host")
    root = tk.Tk()
    root.withdraw()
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
        info = conn.connect()
        buttons = conn.list_buttons()
        knobs = conn.list_knobs()
    except Exception as e:
        try:
            messagebox.showerror(APP_NAME,
                                 "Could not connect to %s:\n\n%s\n\n"
                                 "Check that the MPC is on, SSH is enabled, and mpc-addin-remote is loaded.\n"
                                 "(You can change the address by editing config.json next to the application "
                                 "or passing --host.)" % (host, e))
        except Exception:
            pass
        conn.close()
        try:
            root.destroy()
        except Exception:
            pass
        print("connect failed: %s" % e, file=sys.stderr)
        return 1
    root.deiconify()
    screen_source = args.screen or "addin"          # per launch: shortcuts choose it, it is not saved
    rs_password = ""
    if screen_source == "akai":
        pw = cfg.get("rscreen_passwords", {})
        rs_password = pw.get(host)
        if rs_password is None:
            rs_password = ask_password(root, host)
            if rs_password is None:
                screen_source = "addin"
            else:
                pw[host] = rs_password
                cfg["rscreen_passwords"] = pw
                save_config(cfg)
    app = App(root, conn, info, buttons, knobs, meta, model=model, screen_source=screen_source,
              rscreen_password=rs_password or "")
    try:
        root.mainloop()
    finally:
        app.on_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
