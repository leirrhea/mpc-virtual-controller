#!/usr/bin/env python3
"""Render the app's panel artwork for a model to a PNG, offline (no MPC, no window).

Usage: render_panel.py <one|live3|force> <out.png> [skin] [width_px] [demo]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    import tkinter  # noqa: F401
except ImportError:          # headless Python without Tk: the panel renderer does not need it
    import types
    tk_stub = types.ModuleType("tkinter")
    tk_stub.Frame = object
    tk_stub.__getattr__ = lambda name: object      # any Tk class the app subclasses at import time
    for sub in ("messagebox", "colorchooser", "font", "simpledialog", "ttk", "filedialog"):
        mod = types.ModuleType("tkinter." + sub)
        setattr(tk_stub, sub, mod)
        sys.modules["tkinter." + sub] = mod
    sys.modules["tkinter"] = tk_stub
import mpc_virtual_controller as mvc  # noqa: E402


def demo_lights(app, img):
    """Paint made-up lights (pads in a colour cycle, some steps, PLAY/SHIFT lit) as the app would."""
    R = img.width / app.design_w
    cols = [(0, 60, 63), (63, 0, 40), (0, 30, 63), (63, 45, 0)]
    for i, p in enumerate(app.pads):
        zones = [mvc.led7(cols[i % 4])] * app.pad_zone_count
        x, y, w, h = p["rect"]
        tile = mvc.pad_zone_image(zones, p["num"] if len(app.pads) <= 16 else None, w * R, h * R)
        img.alpha_composite(tile, (int(x * R), int(y * R)))
    for b in app.button_defs:
        x, y, w, h = b["x"], b["y"], b["w"], b["h"]
        if b.get("led") == "bar":
            n = int(b["name"][3:])
            c = mvc.led7(cols[n % 4])
            mvc.ImageDraw.Draw(img).rectangle(((x + w * .2) * R, (y + h * .3) * R, (x + w * .8) * R, (y + h * .6) * R),
                                              fill=c)
        if b["name"] in ("PLAY", "SHIFT", "MAIN", "MENU", "STOP"):
            level = 1 if b["name"] == "MENU" else 2
            ov = app.device_lit_label_image(b, level, R)
            img.alpha_composite(ov, (int(x * R) - 3, int(y * R) - 3))


def main():
    model, out = sys.argv[1], sys.argv[2]
    skin = sys.argv[3] if len(sys.argv) > 3 else "black"
    width = int(sys.argv[4]) if len(sys.argv) > 4 else 1600
    app = object.__new__(mvc.App)
    app.model = model
    app.layout_mode = "square"
    app.profile_path = mvc.PROFILE_PATH
    app.knob_names, app.touch_names = dict(mvc.KNOB_NAMES), dict(mvc.TOUCH_NAMES)
    app.device_layout = None
    app.skin = mvc.SKINS[skin]
    app._build_model()
    img = app._render_panel_base()
    if len(sys.argv) > 5 and sys.argv[5] == "demo" and app.device_layout:
        demo_lights(app, img)
    h = int(img.height * width / img.width)
    img = img.resize((width, h), mvc._LANCZOS)
    bg = mvc.Image.new("RGB", img.size, (16, 16, 16))
    bg.paste(img, mask=img.split()[3])
    bg.save(out)
    print("wrote", out, bg.size, "buttons", len(app.button_defs), "pads", len(app.pads),
          "knobs", len(app.knob_centers))


if __name__ == "__main__":
    main()
