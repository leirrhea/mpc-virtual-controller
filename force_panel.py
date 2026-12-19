"""Akai Force panel for MPC Virtual Controller.

Same connection, screen stream, touch, buttons, Q-Links and LED mirroring as the MPC One panel, with the
Force's layout: 64 pads, 8 Q-Links with their displays, scene launch column, track select/assign rows,
crossfader assign buttons. Control numbers: buttons_force.conf (from Akai's mpc-sdk force.json).

What the Force sends to its panel is read with usbmon on the Force's own USB bus:
  button LEDs (CC = button note), pad and track-button colours (SysEx 65, RGB IDs 0-79), and the
  8 knob displays (SysEx 0A/0B/0C, 128 x 32 each).
"""
import os
import subprocess
import threading
import time
import tkinter as tk
from tkinter import messagebox

import akai_screen
import force_layout as FL

FORCE_VERSION = "0.1.1"   # the Force panel; every changed build gets a new number
from force_font5x7 import read_line
import mpc_virtual_controller as m
from mpc_virtual_controller import App, HAVE_PIL, _LANCZOS, SSH_OPTS, _no_window

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageTk
except Exception:                      # the app already reports a missing Pillow
    Image = ImageChops = ImageTk = None

FORCE_ART = m._res("force")
FORCE_PAD_STATE = os.path.join(m.HERE, "force_pad_colors.json")
FORCE_LED_STATE = os.path.join(m.HERE, "force_button_leds.json")
FORCE_MODEL_ID = 0x40
FORCE_USB_ID = ("09e8", "0040")       # the Force's panel (Akai Pro Force) on its internal USB bus
GLOW_MARGIN = 6                        # matches tools/gen_force_panel.py
OLED_RGB = (220, 232, 255)
MIDI_DIN_CABLE = 2                     # USB-MIDI cable of the Force's MIDI port (not the panel)
PLATE_RGB = (40, 40, 42)               # faceplate colour of the art (tools/gen_force_panel.py PANEL)
# Buttons the Force uses held down together with another control (hold ASSIGN A + a track button, hold COPY +
# a pad ...): a click holds them, a second click lets go, like SHIFT.
HOLD_BUTTONS = ("SHIFT", "ASSIGN-A", "ASSIGN-B", "SELECT", "EDIT", "COPY", "DELETE")
XFADER_CC = 0x20                       # crossfader: absolute, 0 = fully A, 127 = fully B


def decode_oled(msg):
    """Knob display SysEx -> (display, {offset: byte}) or None.
    F0 47 7F <model> 0A|0B|0C <len MSB> <len LSB> <display> <p0> <p1> <c0> <c1> <data...> F7"""
    if len(msg) < 13 or msg[0] != 0xF0 or msg[1] != 0x47 or msg[4] not in (0x0A, 0x0B, 0x0C):
        return None
    length = (msg[5] << 7) | msg[6]
    d = msg[7:7 + length]
    if length < 5 or len(d) < length:
        return None
    disp, p0, p1, c0, c1 = d[0], d[1], d[2], d[3], d[4]
    if not (0 <= disp < 8 and p0 <= p1 <= 3 and c0 <= c1 <= 127):
        return None
    n = (p1 - p0 + 1) * (c1 - c0 + 1)
    src = d[5:]
    if msg[4] == 0x0A:
        if len(src) < 2:
            return None
        data = bytes([((src[0] & 15) << 4) | (src[1] & 15)]) * n
    elif msg[4] == 0x0C:
        if len(src) < 2 * n:
            return None
        data = bytes(((src[2 * i] & 15) << 4) | (src[2 * i + 1] & 15) for i in range(n))
    else:
        out, acc, bits = bytearray(), 0, 0
        for b in src:
            acc = (acc << 7) | (b & 0x7F)
            bits += 7
            if bits >= 8:
                bits -= 8
                out.append((acc >> bits) & 0xFF)
                acc &= (1 << bits) - 1
            if len(out) >= n:
                break
        if len(out) < n:
            return None
        data = bytes(out[:n])
    cells, k = {}, 0
    for p in range(p0, p1 + 1):
        for c in range(c0, c1 + 1):
            cells[p * 128 + c] = data[k]
            k += 1
    return disp, cells


def decode_rgb(msg):
    """Pad / RGB-button colour SysEx 65 -> [(rgb_id, r, g, b), ...] (raw 0..127) or None."""
    if len(msg) < 12 or msg[0] != 0xF0 or msg[1] != 0x47 or msg[4] != 0x65:
        return None
    length = (msg[5] << 7) | msg[6]
    data = msg[7:7 + length]
    out = []
    for i in range(0, len(data) - 3, 4):
        if data[i] < 80:
            out.append((data[i], data[i + 1] & 0x7F, data[i + 2] & 0x7F, data[i + 3] & 0x7F))
    return out or None


def usbmidi_events(data, state):
    """USB-MIDI packets the MPC sends the Force panel -> ('cc', n, v) / ('rgb', [...]) / ('oled', d, cells)."""
    events = []
    for i in range(0, len(data) - 3, 4):
        b0, b1, b2, b3 = data[i], data[i + 1], data[i + 2], data[i + 3]
        if (b0 >> 4) == MIDI_DIN_CABLE:
            continue
        cin = b0 & 0x0F
        if cin == 4:
            state["sysex"].extend((b1, b2, b3))
        elif cin in (5, 6, 7):
            state["sysex"].extend((b1, b2, b3)[:cin - 4])
            msg = bytes(state["sysex"])
            state["sysex"].clear()
            rgb = decode_rgb(msg)
            if rgb:
                events.append(("rgb", rgb))
                continue
            ol = decode_oled(msg)
            if ol:
                events.append(("oled", ol[0], ol[1]))
        elif cin == 0x0B and b1 == 0xB0:
            events.append(("cc", b2, b3))
    return events


def reader_line_data(raw, dev):
    """One line of usbmon_reader's stream ('S <xfer> <ep> <dev> <status> <len> <hex>') -> bytes sent to dev."""
    parts = raw.decode("ascii", "ignore").split()
    if len(parts) < 7 or parts[0] != "S" or not parts[3].isdigit() or int(parts[3]) != dev:
        return None
    try:
        if int(parts[2]) & 0x80:
            return None
        return bytes.fromhex(parts[6])
    except ValueError:
        return None


def text_line_data(raw, dev):
    """One line of the usbmon text API ('... S Bo:<bus>:<dev>:<ep> <status> <len> = <hex words>') -> bytes."""
    line = raw.decode("ascii", "ignore")
    if " S Bo:" not in line or "=" not in line:
        return None
    try:
        addr = line.split(" S Bo:", 1)[1].split()[0].split(":")
        if int(addr[1]) != dev:
            return None
        return bytes.fromhex(line.split("=", 1)[1].strip().replace(" ", ""))
    except (ValueError, IndexError):
        return None


_TEXT_FONT = None


def _smooth_text(text):
    """The name as a large, smooth bold font image (white on black), cropped to the letters; resized later."""
    global _TEXT_FONT
    if _TEXT_FONT is None:
        _TEXT_FONT = False
        for f in ("seguisb.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf",
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
            try:
                _TEXT_FONT = ImageFont.truetype(f, 64)
                break
            except Exception:
                continue
    if not _TEXT_FONT:
        return Image.new("L", (1, 1), 0)
    probe = Image.new("L", (1, 1))
    x0, y0, x1, y1 = ImageDraw.Draw(probe).textbbox((0, 0), text, font=_TEXT_FONT)
    im = Image.new("L", (x1 - x0 + 4, y1 - y0 + 4), 0)
    ImageDraw.Draw(im).text((2 - x0, 2 - y0), text, font=_TEXT_FONT, fill=255)
    im.smooth = True
    return im


class ForceApp(App):
    MODEL = "force"
    PROFILE = m.FORCE_PROFILE_PATH
    PAD_STATE = FORCE_PAD_STATE
    LED_STATE = FORCE_LED_STATE
    KNOB_NAMES = {i: "QLINK%d" % (i + 1) for i in range(8)}
    TOUCH_NAMES = {i: "QLINK%d-TOUCH" % (i + 1) for i in range(8)}
    DIAL_PRESS = None
    DIAL_DRAG_PX = 5.0
    SKIN_KEY = "force_skin"
    DEFAULT_SKIN = "black"            # the Force's own dark faceplate

    def __init__(self, *a, **kw):
        self._rs = None                   # akai_screen.RemoteScreen while the Akai picture is in use
        self._rs_password = None
        self._rs_answer = threading.Event()
        self._rs_frame = None
        self._rs_pending = False
        super().__init__(*a, **kw)
        self.root.title("%s - Force %s" % (m.APP_NAME, FORCE_VERSION))
        self.root.after(600, self._check_profile)
        self.root.after(2500, self._show_route)

    def _window_size(self, sw, sh):
        if getattr(self, "layout_mode", "square") == "wide":
            w = min(2602 + 20, sw - 40)
            return w, min(int(w * 860 / 2602.0) + 80, sh - 90)
        lay = FL.build("square")
        h = min(lay.DESIGN_H + 70, sh - 70)
        w = int(h * lay.DESIGN_W / lay.DESIGN_H) + 20
        return min(w, sw - 40), h

    def _toolbar_items(self):
        # no "Q-Link modes": the Force has no Q-Link mode buttons (its KNOBS button is on the panel)
        return (("Diagnostics", self.open_diagnostics),
                ("Settings", self.open_settings),
                ("All buttons", self.open_all_buttons),
                ("Big screen", self.open_big_screen),
                ("Expander", self.toggle_expander),
                ("Full screen", self.toggle_fullscreen))

    # ------------------------------------------------------------- model
    def _build_model(self):
        if getattr(self, "layout_mode", "square") not in FL.MODES:
            self.layout_mode = "square"
        self.L = L = FL.build(self.layout_mode)
        self.button_defs = []
        self.button_rects = {}
        for b in self.L.BUTTONS:
            x, y, w, h = b["rect"]
            self.button_defs.append({"name": b["name"], "label": b["label"], "sub": None, "x": x, "y": y,
                                     "w": w, "h": h, "style": "dark", "latch_default": b["name"] in HOLD_BUTTONS,
                                     "cap_label": None})
            self.button_rects[b["name"]] = b["rect"]
        self.track_tiles = self.L.TRACK_TILES
        for t in self.track_tiles:
            x, y, w, h = t["rect"]
            self.button_defs.append({"name": t["name"], "label": None, "sub": None, "x": x, "y": y, "w": w,
                                     "h": h, "style": "dark", "latch_default": False, "cap_label": None})
            self.button_rects[t["name"]] = t["rect"]
        self.pads = [{"name": p["name"], "num": p["num"], "rect": p["rect"], "colour": "#000000",
                      "rgb": (0, 0, 0)} for p in self.L.PADS]
        for p in self.pads:
            self.button_rects[p["name"]] = p["rect"]
        self.knob_centers = list(self.L.QLINKS)
        self.knob_r = self.L.QLINK_PX / 2.0
        self.knob_hit_r = self.knob_r + 6
        self.dial_center = self.L.DIAL
        self.dial_r = self.L.DIAL_PX / 2.0
        self.dial_hit_r = self.dial_r + 8
        self.led_centers = []
        self.led_r = 0
        self.design_w, self.design_h = self.L.DESIGN_W, self.L.DESIGN_H
        self.screen_rect = self.L.SCREEN_RECT
        self.bezel = self.L.BEZEL
        self._knob_angles = [0.0] * 8
        self._knob_lines = []
        if not hasattr(self, "oled"):
            self.oled = [bytearray(512) for _ in range(8)]
            self._oled_photos = [None] * 8
            self._oled_items = [None] * 8
            self._oled_job = None
            self._tile_cache = {}
            self._usb = None          # (bus, devnum) of the Force panel once found
            self._xfader = 64         # shown position (the hardware fader's own position can't be read)
            self._xfader_item = None
            self._xfader_sent = None

    def _load_art(self):
        """Panel art of the current layout, with the faceplate tinted to the current skin."""
        self._art = {}
        self._tile_cache = {}
        if not HAVE_PIL:
            return
        mode = self.layout_mode

        def load(name, conv):
            try:
                im = Image.open(os.path.join(FORCE_ART, name + ".png"))
                im.load()
                return im.convert(conv)
            except Exception:
                return None

        for key, conv in (("panel", "RGB"), ("lit", "RGB"), ("plate", "L"), ("labels", "L"),
                          ("pad_glow", "RGB"), ("sel_glow", "RGB"), ("asg_glow", "RGB"),
                          ("pad_dark", "RGB")):
            im = load("%s_%s" % (mode, key), conv)
            if im is not None:
                self._art[key] = im
        cap = load("xfader_cap", "RGBA")
        if cap is not None:
            self._art["xfader_cap"] = cap
        skin = getattr(self, "skin", None)
        plate, labels = self._art.get("plate"), self._art.get("labels")
        if skin and getattr(self, "skin_key", "black") != "black" and plate is not None:
            col = [(a + b) / 2.0 for a, b in zip(skin["top"], skin["bottom"])]
            lut = []
            for c, base_c in zip(col, PLATE_RGB):
                lut += [min(255, int(round(v * c / base_c))) for v in range(256)]
            for key in ("panel", "lit"):
                im = self._art.get(key)
                if im is None:
                    continue
                out = Image.composite(im.point(lut), im, plate)
                if labels is not None:
                    out = Image.composite(Image.new("RGB", im.size, tuple(skin.get("label", (236, 234, 228)))),
                                          out, labels)
                self._art[key] = out

    def _render_panel_base(self):
        self._load_art()
        base = self._art.get("panel")
        if base is None:
            return Image.new("RGBA", (self.L.DESIGN_W, self.L.DESIGN_H), (40, 40, 42, 255))
        return base.convert("RGBA")

    def _check_profile(self):
        """The addin knows only ~20 Force buttons by itself; pads, Q-Links etc. come from buttons_force.conf."""
        if "PAD-1" in self.available and "QLINK1" in self.knobs:
            return
        if not messagebox.askyesno(
                m.APP_NAME,
                "The Force profile is not on the Force yet, so pads, Q-Links, scene and track buttons "
                "can't be pressed.\n\nCopy buttons_force.conf to the Force now?\n"
                "(It becomes /data/mpc-addins/remote/buttons.conf and replaces that file, including "
                "buttons recorded there with learn_button.)", parent=self.root):
            self.set_status("Force profile not uploaded: only the addin's built-in Force buttons work", error=True)
            return
        self.upload_profile()

    # ------------------------------------------------------------- make failures impossible to miss
    # ---- held buttons: always shown, released by the next panel button, Esc releases all
    def _held_banner(self):
        if self.latched:
            self._banner("HELD DOWN: %s   (click it again, or press Esc, to release)"
                         % ", ".join(sorted(self.latched)), "#b36b00", ms=None)
        else:
            try:
                self.canvas.delete("banner")
            except Exception:
                pass

    def toggle_latch(self, name, widget=None):
        super().toggle_latch(name, widget)
        self._held_banner()

    def _escape(self, event=None):
        if self.latched:
            self.release_all_held()
            return
        return super()._escape(event)

    def release_all_held(self, event=None):
        for name in list(self.latched):
            super().toggle_latch(name, None)
        self._held_banner()

    def tap_button(self, name, hold=120):
        super().tap_button(name, hold)
        # a held SHIFT / SELECT / EDIT / COPY / DELETE / ASSIGN is let go after the button it was held for
        if self.latched and not name.startswith(("PAD-", "TRACK-", "QLINK")):
            self.root.after(350, self.release_all_held)

    def set_status(self, text, error=False):
        super().set_status(text, error)
        if error:
            self._banner(text, "#b3261e")

    def _banner(self, text, colour="#2d2d30", ms=9000):
        """A bar across the top of the panel (the status line at the bottom is easy to overlook)."""
        try:
            self.canvas.delete("banner")
            w = max(200, self.canvas.winfo_width())
            self.canvas.create_rectangle(0, 0, w, 30, fill=colour, outline="", tags=("banner",))
            self.canvas.create_text(10, 15, anchor="w", text=text, fill="#ffffff", font=("Segoe UI", 10, "bold"),
                                    width=w - 20, tags=("banner",))
            job = getattr(self, "_banner_job", None)
            if job is not None:
                self.root.after_cancel(job)
            self._banner_job = None if ms is None else self.root.after(ms, self._held_banner)
        except Exception:
            pass

    def _show_route(self):
        """Ask the add-in where it sends the controls (its own status line) and show it once at start."""
        def work():
            text = self.conn.mcp_call("list_buttons", {})
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            return next((ln for ln in lines if ln.startswith(("Sent to", "MPC's button input", "Buttons reach"))),
                        lines[-1] if lines else "")

        def done(text, err):
            if err is not None:
                self._banner("Could not ask the add-in where it sends controls: %s" % err, "#b3261e", 15000)
            elif text:
                bad = "wasn't found" in text or "No profile" in text
                self._banner("Controls: " + text, "#b3261e" if bad else "#2d2d30", 15000)
        self.submit(work, done)

    # ------------------------------------------------------------- picture: Akai Remote Screen
    def _screen_loop(self):
        """Take the picture from Akai's Remote Screen (port 7447: only what changed is sent, so it is far
        quicker than the add-in's whole-frame PNGs). Falls back to the add-in's picture when the Force has
        no Remote Screen, the password is not given, or config.json has "force_screen": "addin"."""
        cfg = m.load_config()
        if cfg.get("force_screen", "akai") != "akai":
            return super()._screen_loop()
        self._rs_password = os.environ.get("MPC_SCREEN_PASSWORD") or cfg.get("force_screen_password") or ""
        failures = 0
        while not self._closing:
            rs = akai_screen.RemoteScreen(self.conn.host, self._rs_password, on_frame=self._rs_on_frame,
                                          on_init=self._rs_on_init)
            try:
                rs.connect()
                self._rs = rs
                failures = 0
                rs.run()
            except akai_screen.PasswordNeeded:
                if not self._rs_ask_password("The Force's Remote Screen asks for its password."):
                    break
                continue
            except akai_screen.AuthRefused as e:
                self._rs_password = ""
                if not self._rs_ask_password("The Force refused the Remote Screen password (%s)." % e):
                    break
                time.sleep(2.0)
                continue
            except Exception as e:
                failures += 1
                if self._closing:
                    return
                self.post(lambda e=e: self.set_status("Akai Remote Screen: %s" % e, error=True))
                if failures >= 3:
                    break
                time.sleep(2.0)
            finally:
                self._rs = None
                rs.close()
        if not self._closing:
            self.post(lambda: self.set_status("Picture: the add-in's stream (Akai Remote Screen not in use)"))
            super()._screen_loop()

    def _rs_ask_password(self, why):
        """Ask on the Tk thread; the screen thread waits. False = the user cancelled."""
        self._rs_answer.clear()
        self.post(lambda: self._rs_password_dialog(why))
        while not self._rs_answer.wait(0.5):
            if self._closing:
                return False
        return bool(self._rs_password)

    def _rs_password_dialog(self, why):
        w = tk.Toplevel(self.root)
        w.title("Remote Screen password")
        w.configure(bg=m.BG)
        w.transient(self.root)
        tk.Label(w, text=why + "\nIt is the password you use in the MPC Remote Screen Viewer.", bg=m.BG, fg=m.FG,
                 justify=tk.LEFT, font=("Segoe UI", 10)).pack(anchor="w", padx=14, pady=(14, 6))
        var = tk.StringVar()
        ent = tk.Entry(w, textvariable=var, show="*", width=30, font=("Segoe UI", 10))
        ent.pack(anchor="w", padx=14)
        keep = tk.IntVar(value=0)
        tk.Checkbutton(w, text="Remember it on this PC (saved as plain text in config.json)", variable=keep,
                       bg=m.BG, fg=m.FG, selectcolor="#333333", activebackground=m.BG, activeforeground=m.FG,
                       font=("Segoe UI", 9)).pack(anchor="w", padx=12, pady=(6, 0))
        tk.Label(w, text="Cancel uses the add-in's slower picture instead.", bg=m.BG, fg=m.DIM,
                 font=("Segoe UI", 8)).pack(anchor="w", padx=14, pady=(4, 0))

        def done(ok):
            self._rs_password = var.get() if ok else ""
            if ok and keep.get() and self._rs_password:
                c = m.load_config()
                c["force_screen_password"] = self._rs_password
                m.save_config(c)
            try:
                w.destroy()
            except Exception:
                pass
            self._rs_answer.set()

        row = tk.Frame(w, bg=m.BG)
        row.pack(anchor="e", padx=14, pady=12)
        tk.Button(row, text="OK", width=8, command=lambda: done(True)).pack(side=tk.LEFT, padx=4)
        tk.Button(row, text="Cancel", width=8, command=lambda: done(False)).pack(side=tk.LEFT)
        ent.bind("<Return>", lambda e: done(True))
        w.protocol("WM_DELETE_WINDOW", lambda: done(False))
        ent.focus_set()

    def _rs_on_init(self, width, height, name, caps):
        self.post(lambda: self.set_status("Picture: Akai Remote Screen (%d x %d)" % (width, height)))

    def _rs_on_frame(self, im):
        self._rs_frame = im
        if not self._rs_pending:          # one redraw queued at a time: a busy window skips frames, no backlog
            self._rs_pending = True
            self.post(self._rs_apply)

    def _rs_apply(self):
        self._rs_pending = False
        im = self._rs_frame
        if im is None or self._closing:
            return
        self._last_frame_pil = im
        self._update_screen_photo()
        self._update_big_screen(im)

    def _update_screen_photo(self, final=False):
        """The Force's screen on the panel. While the picture is changing it is scaled the quick way and written
        into the same image (no new image per frame); once it has been still for a moment it is scaled once more
        at full quality, so a still screen is as sharp as before."""
        if not HAVE_PIL or not self._scale or self._last_frame_pil is None:
            return
        w = max(1, int(round(self.screen_rect[2] * self._scale)))
        h = max(1, int(round(self.screen_rect[3] * self._scale)))
        im = self._last_frame_pil
        if im.size != (w, h):
            im = im.resize((w, h), _LANCZOS if final else Image.BILINEAR)
        photo = self._screen_photo
        if isinstance(photo, ImageTk.PhotoImage) and (photo.width(), photo.height()) == (w, h):
            photo.paste(im)                                   # same image, new pixels: no flicker, less work
        else:
            self._screen_photo = ImageTk.PhotoImage(im)
            self._update_screen_item()
        job = getattr(self, "_sharp_job", None)
        if job is not None:
            self.root.after_cancel(job)
            self._sharp_job = None
        if not final:
            self._sharp_job = self.root.after(250, lambda: self._update_screen_photo(final=True))

    # ------------------------------------------------------------- colours / state files
    def _load_pad_colors(self):
        try:
            import json
            with open(self.PAD_STATE, encoding="utf-8") as f:
                data = json.load(f)
            for k, v in data.items():
                pid = int(k)
                if 1 <= pid <= 80 and isinstance(v, list) and len(v) == 3:
                    self.pad_colors[pid] = tuple(max(0, min(255, int(c))) for c in v)
        except Exception:
            pass

    def _set_qlink_bank(self, bank):
        pass

    def _update_leds(self):
        pass

    def _detect_qlink_bank(self, im):
        return None

    # ------------------------------------------------------------- drawing
    def _tile_photo(self, key, rect, mask_name, rgb):
        """A lit pad / track tile: the unlit panel under it plus the light a coloured tile adds."""
        sc = self._scale
        ck = (key, rgb, round(sc, 4))
        hit = self._tile_cache.get(ck)
        if hit is not None:
            return hit
        base = self._art.get("panel")
        mask = self._art.get(mask_name)
        if base is None or mask is None:
            return None
        x, y, w, h = rect
        x0, y0 = int(round(x)) - GLOW_MARGIN, int(round(y)) - GLOW_MARGIN
        box = (x0, y0, x0 + mask.width, y0 + mask.height)
        light = ImageChops.multiply(mask, Image.new("RGB", mask.size, rgb))
        # pads rest dim white, so a lit pad starts from the switched-off pad; track tiles keep their number
        dark = self._art.get("pad_dark") if mask_name == "pad_glow" else None
        under = dark if dark is not None else base.crop(box)
        tile = ImageChops.add(under, light)
        plate = self._art.get("plate")
        if plate is not None:      # around the tile keep the (skin-tinted) faceplate, plus the tile's glow on it
            tile = Image.composite(ImageChops.add(base.crop(box), light), tile, plate.crop(box))
        tw = max(4, int(round(mask.width * sc)))
        th = max(4, int(round(mask.height * sc)))
        photo = ImageTk.PhotoImage(tile.resize((tw, th), _LANCZOS))
        if len(self._tile_cache) > 600:
            self._tile_cache.clear()
        self._tile_cache[ck] = photo
        return photo

    def _shown_colour(self, rgb, peak=None):
        """The Force uses brightness as information (a dim pad and a bright pad of the same colour mean
        different things), so a colour is shown at the level the Force sends it: full only when the Force sends
        full (127), dim when it sends dim. Low levels are lifted slightly so a dim pad still shows its colour."""
        top = max(rgb)
        if top <= 0:
            return (0, 0, 0)
        k = ((top / 255.0) ** 0.6) * 255.0 / top          # lift the level, keep the hue
        return tuple(min(255, int(round(c * k))) for c in rgb)

    def _layout_pads(self):
        if not HAVE_PIL or not self._scale:
            return
        self.canvas.delete("pads")
        self._pad_photos = []
        peak = None
        tiles = [(p["name"], p["rect"], "pad_glow", p["num"]) for p in self.L.PADS]
        tiles += [(t["name"], t["rect"], "sel_glow" if "SELECT" in t["name"] else "asg_glow", t["rgb_id"] + 1)
                  for t in self.track_tiles]
        for name, rect, mask, pid in tiles:
            rgb = self.pad_colors.get(pid, (0, 0, 0))
            if not any(rgb):
                continue
            photo = self._tile_photo(name, rect, mask, self._shown_colour(rgb, peak))
            if photo is None:
                continue
            self._pad_photos.append(photo)
            px, py = self._px(int(round(rect[0])) - GLOW_MARGIN, int(round(rect[1])) - GLOW_MARGIN)
            self.canvas.create_image(px, py, anchor="nw", image=photo, tags=("pads",))
        self._raise_top()

    def _raise_top(self):
        for tag in ("pads", "btleds", "dyn", "oled", "screen", "latched", "press", "banner"):
            try:
                self.canvas.tag_raise(tag)
            except Exception:
                pass

    def _layout_button_leds(self):
        """Lit buttons: the same cap cropped from the lit panel art (value 1/2 = dim, 3/4 = full)."""
        if not HAVE_PIL or not self._scale:
            return
        self.canvas.delete("btleds")
        self._btn_led_photos = []
        base, lit = self._art.get("panel"), self._art.get("lit")
        if base is None or lit is None:
            return
        sc = self._scale
        mg = 4
        for name, val in self.button_leds.items():
            rect = self.button_rects.get(name)
            # 0 off, 1/2 dim (how the MPC shows an available button: the unlit art), 3/4 full
            if not rect or val < 3 or name.startswith(("PAD-", "TRACK-")):
                continue
            level = 1.0
            x, y, w, h = rect
            box = (int(round(x)) - mg, int(round(y)) - mg, int(round(x + w)) + mg, int(round(y + h)) + mg)
            ck = ("led", name, level, round(sc, 4))
            photo = self._tile_cache.get(ck)
            if photo is None:
                im = lit.crop(box) if level >= 1.0 else Image.blend(base.crop(box), lit.crop(box), level)
                tw = max(4, int(round((box[2] - box[0]) * sc)))
                th = max(4, int(round((box[3] - box[1]) * sc)))
                photo = ImageTk.PhotoImage(im.resize((tw, th), _LANCZOS))
                self._tile_cache[ck] = photo
            self._btn_led_photos.append(photo)
            px, py = self._px(box[0], box[1])
            self.canvas.create_image(px, py, anchor="nw", image=photo, tags=("btleds",))
        self._raise_top()

    def _layout_dynamic(self):
        if not self._scale:
            return
        self.canvas.delete("dyn")
        self.canvas.delete("latched")
        sc = self._scale
        self._knob_ticks = []
        top = 0.265 * self.L.QLINK_PX                          # aluminium top radius of the knob cap
        width = max(1, int(round(0.028 * self.L.QLINK_PX * sc)))
        for i, (cx, cy) in enumerate(self.knob_centers):
            X, Y = self._px(cx, cy)
            it = self.canvas.create_line(X, Y, X, Y, fill="#0a0a0a", width=width, capstyle=tk.ROUND, tags=("dyn",))
            self._knob_ticks.append((top, it))
            self._update_knob_pointer(i)
        cap = self._art.get("xfader_cap")
        if cap is not None:
            w = max(4, int(round(cap.width * sc)))
            h = max(4, int(round(cap.height * sc)))
            self._xfader_photo = ImageTk.PhotoImage(cap.resize((w, h), _LANCZOS))
            X, Y = self._px(self._xfader_x(), self.L.XFADER_CAP[1])
            self._xfader_item = self.canvas.create_image(X, Y, anchor="center", image=self._xfader_photo,
                                                         tags=("dyn",))
        self._dial_ticks = []
        self._dial_marker = None
        self._dial_dot = self.canvas.create_oval(0, 0, 0, 0, fill="#3a3a3c", outline="#1c1c1e", tags=("dyn",))
        self._update_dial_pointer()
        self._draw_oleds(force=True)
        self._refresh_latched_outlines()
        self._raise_top()

    def _update_knob_pointer(self, i):
        if not self._scale or i >= len(self._knob_ticks):
            return
        top, it = self._knob_ticks[i]
        X, Y = self._px(*self.knob_centers[i])
        r = top * self._scale
        a = m.math.radians(self._knob_angles[i])
        s, c = m.math.sin(a), m.math.cos(a)
        self.canvas.coords(it, X + r * 0.28 * s, Y - r * 0.28 * c, X + r * 0.97 * s, Y - r * 0.97 * c)

    def _update_dial_pointer(self):
        """The data dial is endless: a small dimple on its top turns with it so the movement shows."""
        it = getattr(self, "_dial_dot", None)
        if not self._scale or it is None:
            return
        X, Y = self._px(*self.dial_center)
        r = 0.265 * self.L.DIAL_PX * self._scale
        a = m.math.radians(self._dial_angle)
        cx, cy = X + r * 0.62 * m.math.sin(a), Y - r * 0.62 * m.math.cos(a)
        d = max(2.0, r * 0.16)
        self.canvas.coords(it, cx - d, cy - d, cx + d, cy + d)

    # mouse wheel: one notch = one click of the data dial, or one step of the Q-Link under the pointer
    def _build_canvas(self):
        super()._build_canvas()
        self.canvas.bind("<MouseWheel>", self._canvas_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._canvas_wheel(e, 1))
        self.canvas.bind("<Button-5>", lambda e: self._canvas_wheel(e, -1))
        self._wheel_release = {}

    def _canvas_wheel(self, event, steps=None):
        if steps is None:
            steps = int(event.delta / 120) or (1 if event.delta > 0 else -1)
        bxby = self._canvas_base_xy(event)
        hit = self._hit_test(*bxby) if bxby else None
        if not hit:
            return
        if hit[0] == "dial":
            self._dial_angle = (self._dial_angle + steps * 15.0) % 360.0
            self._update_dial_pointer()
            self.set_status("Data dial: %s%d" % ("+" if steps > 0 else "", steps))
            self.do_dial(steps)
        elif hit[0] == "knob":
            i = hit[1]
            job = self._wheel_release.pop(i, None)
            if job is not None:
                self.root.after_cancel(job)
            else:
                self.qlink_down(i)           # the MPC wants the knob touched while it turns
            self._knob_angles[i] = (self._knob_angles[i] + steps * 5.0) % 360.0
            self._update_knob_pointer(i)
            self.set_status("Q-Link %d: %s%d" % (i + 1, "+" if steps > 0 else "", steps))
            self.qlink_turn(i, steps)
            self._wheel_release[i] = self.root.after(500, lambda i=i: self._wheel_done(i))

    def _wheel_done(self, i):
        self._wheel_release.pop(i, None)
        self.qlink_up(i)

    def _xfader_x(self):
        x, y, w, h = self.L.XFADER_SLOT
        half = self.L.XFADER_CAP_SIZE[0] / 2.0 - 8
        return x + half + (w - 2 * half) * self._xfader / 127.0

    def _xfader_set(self, bx):
        x, y, w, h = self.L.XFADER_SLOT
        half = self.L.XFADER_CAP_SIZE[0] / 2.0 - 8
        v = int(round((bx - x - half) / (w - 2 * half) * 127.0))
        v = max(0, min(127, v))
        self._xfader = v
        if self._xfader_item is not None:
            X, Y = self._px(self._xfader_x(), self.L.XFADER_CAP[1])
            self.canvas.coords(self._xfader_item, X, Y)
        if v == self._xfader_sent:
            return
        self._xfader_sent = v
        self.set_status("Crossfader: %d  (0 = A, 127 = B)" % v)

        def done(r, err):
            if err is None:
                return
            if "404" in str(err) or "Not Found" in str(err):
                self.set_status("Crossfader needs an mpc-addin-remote with the /cc route (absolute controller); "
                                "this addin doesn't have it.", error=True)
            else:
                self.set_status("Crossfader failed: %s" % err, error=True)
        self.submit(lambda v=v: self.conn.cc(XFADER_CC, v), done)

    def _oled_image(self, i):
        buf = self.oled[i]
        raw = bytearray(128 * 32)
        for p in range(4):
            row0 = p * 8
            for c in range(128):
                b = buf[p * 128 + c]
                if b:
                    for bit in range(8):
                        if b >> bit & 1:
                            raw[(row0 + bit) * 128 + c] = 255
        mono = Image.frombytes("L", (128, 32), bytes(raw))
        x, y, w, h = self.L.OLEDS[i]
        tw = max(4, int(round(w * self._scale)))
        th = max(2, int(round(h * self._scale)))
        # The display is shown smaller than its 128 x 32 pixels, so use all of it for what is lit:
        # drop the empty border around the content and fit the rest (same proportions) to the area.
        if self.layout_mode == "wide":   # Expander: name and value bar fitted separately, the name drawn large
            mono = self._oled_bands(mono, tw, th)
        else:
            bbox = mono.getbbox()
            if bbox:
                mono = mono.crop((max(0, bbox[0] - 1), max(0, bbox[1] - 1), min(128, bbox[2] + 1), min(32, bbox[3] + 1)))
            k = min(tw / float(mono.width), th / float(mono.height))
            fit = mono.resize((max(1, int(mono.width * k)), max(1, int(mono.height * k))), _LANCZOS)
            fit = fit.point(lambda v: min(255, int(v * 1.7)))      # lift thin strokes back up
            mono = Image.new("L", (tw, th), 0)
            mono.paste(fit, ((tw - fit.width) // 2, (th - fit.height) // 2))
        rgb = Image.merge("RGB", [mono.point(lambda v, k=k: v * k // 255) for k in OLED_RGB])
        return ImageTk.PhotoImage(rgb)

    @staticmethod
    def _oled_bands(mono, tw, th):
        """Expander layout: the display's lines (rows of lit pixels with empty rows between them, e.g. the name
        and the value bar) are each fitted on their own, so a short name is drawn large instead of at the size
        the full-width bar would allow. Every line keeps its proportions; together they fill the height."""
        px = mono.load()
        lit = [any(px[x, y] for x in range(128)) for y in range(32)]
        bands, y = [], 0
        while y < 32:
            if lit[y]:
                y0 = y
                while y < 32 and lit[y]:
                    y += 1
                bands.append((y0, y))
            y += 1
        out = Image.new("L", (tw, th), 0)
        if not bands:
            return out
        crops = []
        for y0, y1 in bands:
            text = None
            if y1 - y0 <= 8:      # one line of the Force's 5x7 letters: read it and draw it in a smooth font
                cols = [sum((1 << (r - y0)) for r in range(y0, y1) if px[x, r]) for x in range(128)]
                text = read_line(cols)
            if text:
                crops.append(_smooth_text(text))
                continue
            b = mono.crop((0, y0, 128, y1))
            bb = b.getbbox()
            crops.append(b.crop((max(0, bb[0] - 1), 0, min(128, bb[2] + 1), b.height)))
        gap = max(1, th // 12)
        heights = [c.height * tw / float(c.width) for c in crops]          # each line at full width
        cap = [th * 0.62 if c.height > 3 else th * 0.22 for c in crops]    # a text line may take most of the height
        heights = [min(h, m) for h, m in zip(heights, cap)]
        total = sum(heights) + gap * (len(crops) - 1)
        if total > th:
            f = (th - gap * (len(crops) - 1)) / float(sum(heights))
            heights = [h * f for h in heights]
            total = th
        y = (th - total) / 2.0
        for c, h in zip(crops, heights):
            k = h / float(c.height)
            w = min(tw, max(1, int(round(c.width * k))))
            hh = max(1, int(round(c.height * k)))
            # enlarged: hard pixel edges like the real display (smoothing an enlarged 5x7 font smears it)
            if getattr(c, "smooth", False):
                fit = c.resize((w, hh), _LANCZOS)
            elif k >= 1:
                fit = c.resize((w, hh), Image.NEAREST)
            else:
                fit = c.resize((w, hh), _LANCZOS).point(lambda v: min(255, int(v * 1.7)))
            out.paste(fit, ((tw - w) // 2, int(round(y))))
            y += h + gap
        return out

    def _draw_oleds(self, force=False, which=None):
        if not HAVE_PIL or not self._scale:
            return
        if force:
            self.canvas.delete("oled")
            self._oled_items = [None] * 8
        for i in (which if which is not None else range(8)):
            if not any(self.oled[i]) and self._oled_items[i] is None:
                continue
            photo = self._oled_image(i)
            self._oled_photos[i] = photo
            if self._oled_items[i] is None:
                X, Y = self._px(self.L.OLEDS[i][0], self.L.OLEDS[i][1])
                self._oled_items[i] = self.canvas.create_image(X, Y, anchor="nw", image=photo, tags=("oled",))
            else:
                self.canvas.itemconfigure(self._oled_items[i], image=photo)

    def _oled_changed(self, i):
        self._oled_dirty = getattr(self, "_oled_dirty", set())
        self._oled_dirty.add(i)
        if self._oled_job is None:
            self._oled_job = self.root.after(40, self._flush_oleds)

    def _flush_oleds(self):
        self._oled_job = None
        dirty, self._oled_dirty = getattr(self, "_oled_dirty", set()), set()
        self._draw_oleds(which=sorted(dirty))
        self._raise_top()

    # ------------------------------------------------------------- input
    def _hit_test(self, bx, by):
        mx, my = self.L.MASTER_VOL
        if (bx - mx) ** 2 + (by - my) ** 2 <= (self.L.MASTER_VOL_PX / 2 + 4) ** 2:
            return ("mastervol", None)
        x, y, w, h = self.L.XFADER_SLOT
        if x - 34 <= bx <= x + w + 34 and y - 30 <= by <= y + h + 30:
            return ("xfader", None)
        return super()._hit_test(bx, by)

    def _canvas_press(self, event):
        bxby = self._canvas_base_xy(event)
        hit = self._hit_test(*bxby) if bxby else None
        if hit and hit[0] == "mastervol":
            self.set_status("Master volume is an analogue knob on the Force: it can't be turned from here.")
            return
        if hit and hit[0] == "xfader":
            self._drag = "xfader"
            self._xfader_set(bxby[0])
            return
        super()._canvas_press(event)
        if hit and hit[0] == "pad":
            self.set_status("Pad %d" % hit[1]["num"])

    def _canvas_drag(self, event):
        if self._drag == "xfader":
            bxby = self._canvas_base_xy(event)
            if bxby:
                self._xfader_set(bxby[0])
            return
        super()._canvas_drag(event)

    # ------------------------------------------------------------- LED / colour / display mirroring
    def _find_panel_usb(self):
        """Bus and device number of the Force's panel (USB 09e8:0040), from sysfs."""
        cmd = ("for d in /sys/bus/usb/devices/*; do "
               "[ \"$(cat $d/idVendor 2>/dev/null)\" = %s ] && [ \"$(cat $d/idProduct 2>/dev/null)\" = %s ] "
               "&& echo $(cat $d/busnum) $(cat $d/devnum); done" % FORCE_USB_ID)
        try:
            out = self.conn.ssh_run(cmd, timeout=15)
            for line in out.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    return int(parts[0]), int(parts[1])
        except Exception:
            pass
        return None

    def _reader_args(self):
        bus, dev = self._usb
        return "--dev /dev/usbmon%d --devnum %d --skip-cable %d" % (bus, dev, MIDI_DIN_CABLE)

    def _sync_remote_state(self):
        target = "%s@%s" % (self.conn.user, self.conn.host)
        r = m.USBMON_REMOTE_PATH
        cmd = ("S=/tmp/mpc_ctrl_state; P=$S.pid; "
               "if [ ! -f $P ] || ! kill -0 $(cat $P) 2>/dev/null; then "
               "nohup %s %s --daemon $S >/dev/null 2>&1 & echo $! > $P; sleep 0.3; fi; "
               "%s --dump $S 2>/dev/null" % (r, self._reader_args(), r))
        try:
            res = subprocess.run(["ssh", *SSH_OPTS, target, cmd], capture_output=True, timeout=15,
                                 creationflags=_no_window())
            text = (res.stdout or b"").decode("utf-8", "ignore")
            if text.strip():
                self.post(lambda t=text: self._apply_state_dump(t))
        except Exception:
            pass

    def _apply_state_dump(self, text):
        events = []
        for line in text.splitlines():
            p = line.split()
            try:
                if len(p) == 3 and p[0] == "L":
                    events.append(("cc", int(p[1]), int(p[2])))
                elif len(p) == 5 and p[0] == "P":
                    events.append(("rgb", [(int(p[1]) - 1, int(p[2]), int(p[3]), int(p[4]))]))
                elif len(p) == 3 and p[0] == "O" and len(p[2]) == 1024:
                    data = bytes.fromhex(p[2])
                    events.append(("oled", int(p[1]), {k: data[k] for k in range(512)}))
            except ValueError:
                continue
        self._handle_usbmon_events(events)

    def _handle_usbmon_events(self, events):
        pads_changed = leds_changed = False
        for e in events:
            if e[0] == "cc":
                name = self.led_names.get(e[1])
                if name and name in self.button_rects and self.button_leds.get(name) != e[2]:
                    self.button_leds[name] = e[2]
                    leds_changed = True
            elif e[0] == "rgb":
                for rid, r, g, b in e[1]:
                    if not 0 <= rid < 80:
                        continue
                    rgb = (min(255, round(r * 255 / 127.0)), min(255, round(g * 255 / 127.0)),
                           min(255, round(b * 255 / 127.0)))
                    if self.pad_colors.get(rid + 1) != rgb:
                        self.pad_colors[rid + 1] = rgb
                        pads_changed = True
            elif e[0] == "oled":
                i, cells = e[1], e[2]
                if 0 <= i < 8:
                    buf = self.oled[i]
                    for k, v in cells.items():
                        buf[k] = v
                    self._oled_changed(i)
        if pads_changed:
            self._save_pad_colors()
            self._layout_pads()
        if leds_changed:
            self._save_button_leds()
            self._layout_button_leds()

    def _led_monitor_loop(self):
        """Mirror the Force's button LEDs, pad/track colours and knob displays (usbmon on the panel's bus)."""
        target = "%s@%s" % (self.conn.user, self.conn.host)
        self._usb = self._find_panel_usb()
        if self._usb is None:
            self.post(lambda: self.set_status("Force panel USB device not found: lights and knob displays "
                                              "are not mirrored", error=True))
            return
        if not self._ensure_usbmon_reader():
            self.post(lambda: self.set_status("Could not copy the usbmon helper to the Force: lights are "
                                              "not mirrored", error=True))
            return
        self._sync_remote_state()
        bus, dev = self._usb
        binary = True
        while not self._closing:
            proc = None
            got = 0
            started = time.monotonic()
            try:
                if binary:
                    argv = ["ssh", *SSH_OPTS, target, "%s --dev /dev/usbmon%d" % (m.USBMON_REMOTE_PATH, bus)]
                else:       # usbmon text API: shorter data per transfer, but needs no /dev/usbmonN
                    argv = ["ssh", *SSH_OPTS, target, "cat /sys/kernel/debug/usb/usbmon/%du" % bus]
                proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        creationflags=_no_window())
                self._led_proc = proc
                state = {"sysex": bytearray()}
                for raw in proc.stdout:
                    if self._closing:
                        break
                    got += 1
                    data = (reader_line_data(raw, dev) if binary else text_line_data(raw, dev))
                    if not data:
                        continue
                    events = usbmidi_events(data, state)
                    if events:
                        self.post(lambda evs=events: self._handle_usbmon_events(evs))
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
            if binary and not got and time.monotonic() - started < 5 and not self._closing:
                binary = False          # the helper could not open /dev/usbmonN: use the text API
            if not self._closing:
                time.sleep(1.0)
