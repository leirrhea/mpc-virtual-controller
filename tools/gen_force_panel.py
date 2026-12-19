#!/usr/bin/env python3
"""Render the Force panel art in force/ (developer tool; the app itself only needs Pillow).

    python tools/gen_force_panel.py [--font Inter-Bold.otf]

Needs numpy, scipy and Pillow. Lighting: controls are drawn into an albedo map and a height map, then shaded
with one fixed light from above (direction 0, -0.5, 0.866; diffuse + Blinn) and a soft drop shadow, so
every control is lit the same way. Caps are black; a button that is on lights its legend, not its cap.
Knob caps come from tools/force_caps.py.

Per layout (square, wide) it writes:
  <mode>_panel.png      the panel, every legend unlit, pads and track tiles dark
  <mode>_lit.png        the same panel with every legend lit (the app crops a button from it)
  <mode>_plate.png      mask of the bare faceplate (the app tints it for the panel skins)
  <mode>_labels.png     mask of the labels printed on the faceplate (drawn in the skin's label colour)
  <mode>_pad_dark.png   pad 1 + margin switched off, <mode>_pad_glow.png the light a white pad adds to it;
                        sel_glow / asg_glow the light of a track select / track assign button
and force/xfader_cap.png, the crossfader cap.
"""
import argparse
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage as ndi

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import force_layout as FL     # noqa: E402
import force_caps as caps     # noqa: E402

OUT = os.path.join(ROOT, "force")
GLOW_MARGIN = 6

PANEL = (40, 40, 42)          # the app's skin tint divides by this
CAP = (22, 22, 24)
DIM = (165, 163, 156)
PAD_OFF = (34, 34, 36)
PAD_REST = (118, 120, 124)     # a pad at rest: dim white, like the hardware
LIT_FACE = (240, 240, 240)     # a lit pad lights across its whole face, like the hardware
LEGEND_OFF = 0.72              # an unlit legend, as a share of its lit colour

_FONTS = {}
_FONT_PATH = None


def font(size):
    size = max(7, int(round(size)))
    if size not in _FONTS:
        _FONTS[size] = ImageFont.truetype(_FONT_PATH, size)
    return _FONTS[size]


def box(r):
    x, y, w, h = r
    return [x, y, x + w, y + h]


def render(L, lit=False, white=(), dark=()):
    """-> (image float HxWx3 0..1 before knobs/text, cap legends, plate labels)."""
    W, H = L.DESIGN_W, L.DESIGN_H
    alb = Image.new("RGB", (W, H), PANEL)
    da = ImageDraw.Draw(alb)
    hm = Image.new("F", (W, H), 0.0)
    dh = ImageDraw.Draw(hm)
    glow = np.zeros((H, W, 3))
    legends, labels = [], []

    def well(r, rad=10, h=-8.0, fill=(22, 22, 22)):
        da.rounded_rectangle(box(r), rad, fill=fill)
        dh.rounded_rectangle(box(r), rad, fill=h)

    da.rounded_rectangle([6, 6, W - 6, H - 6], 18, fill=PANEL)
    dh.rounded_rectangle([6, 6, W - 6, H - 6], 18, fill=4.0)
    well(L.SLOPE, 4, -4.0, (28, 28, 30))
    well(L.BEZEL, 12, -10.0, (12, 12, 12))
    sx, sy, sw, sh = L.SCREEN_RECT
    da.rectangle([sx, sy, sx + sw, sy + sh], fill=(0, 0, 0))
    for r in L.OLED_WELLS:
        well(r, 4, -6.0, (4, 5, 8))
    well(L.XFADER_SLOT, 4, -10.0, (10, 10, 10))
    yc = L.XFADER_SLOT[1] + L.XFADER_SLOT[3] / 2
    for x, t, s in L.XFADER_LABELS:
        labels.append((x, yc, t, font(16 * s), "mm"))
    mx, my, mt, ms = L.MASTER_LABEL
    labels.append((mx, my, mt, font(13 * ms), "mm"))

    rects = {}
    for b in L.BUTTONS:
        bx = box(b["rect"])
        rects[b["name"]] = b["rect"]
        da.rounded_rectangle(bx, 7, fill=CAP)
        dh.rounded_rectangle(bx, 7, fill=14.0)
        col = FL.LEGEND.get(b["name"], FL.LEGEND_DEFAULT)
        f = font(b["size"] * b["fs"])
        if b["centred"]:
            legends.append(((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2, b["label"], f, col, "mm"))
        else:
            dy = (13 - (7 if "\n" in b["label"] else 0)) * b["fs"]
            legends.append((bx[0] + 8 * b["fs"], bx[1] + dy, b["label"], f, col, "lm"))
    for b in L.BUTTONS:
        if b["name"] in FL.CAP_SUBS:
            x, y, w, h = b["rect"]
            legends.append((x + 8 * b["fs"], y + h - 10 * b["fs"], FL.CAP_SUBS[b["name"]], font(11 * b["fs"]),
                            FL.LEGEND_DEFAULT, "lm"))
    kx, ky = L.MASTER_VOL
    for dx, t in ((-26, "MIN"), (26, "MAX")):
        labels.append((kx + dx * ms, ky + 46 * ms, t, font(11 * ms), "mm"))
    for name, text, s in L.SUBS:
        x, y, w, h = rects[name]
        labels.append((x + w / 2, y + h + 11 * s, text, font(13 * s), "mm"))

    for p in L.PADS:
        bx = box(p["rect"])
        on = p["name"] in white
        rad = 10 * (p["rect"][3] / 60.8)
        da.rounded_rectangle(bx, rad, fill=LIT_FACE if on else (PAD_OFF if p["name"] in dark else PAD_REST))
        dh.rounded_rectangle(bx, rad, fill=10.0)
        if on:
            x0, y0, x1, y1 = (int(round(v)) for v in bx)
            e = max(3, int(round(7 * (y1 - y0) / 61.0)))
            ring = np.ones((y1 - y0, x1 - x0))
            glow[y0:y1, x0:x1] += ring[..., None] * 0.25
    for t in L.TRACK_TILES:
        bx = box(t["rect"])
        on = t["name"] in white
        da.rounded_rectangle(bx, 6 * t["fs"], fill=LIT_FACE if on else PAD_OFF)
        dh.rounded_rectangle(bx, 6 * t["fs"], fill=10.0)
        if on:
            x0, y0, x1, y1 = (int(round(v)) for v in bx)
            glow[y0:y1, x0:x1] += 0.75
        if t["number"]:
            labels.append(((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2, t["number"], font(16 * t["fs"]), "mm"))
        labels.append(((bx[0] + bx[2]) / 2, bx[3] + 9 * t["fs"], t["sub"], font(13 * t["fs"]), "mm"))

    # light it (one top light)
    a = np.asarray(alb).astype(float) / 255
    hgt = ndi.gaussian_filter(np.asarray(hm).astype(float), 2.2)
    gy, gx = np.gradient(hgt)
    nx, ny = -gx * 1.1, -gy * 1.1
    nl = np.sqrt(nx * nx + ny * ny + 1)
    nx, ny, nz = nx / nl, ny / nl, 1 / nl
    Lv = np.array([0, -.5, .866]); Lv /= np.linalg.norm(Lv)
    Hh = Lv + np.array([0, 0, 1.]); Hh /= np.linalg.norm(Hh)
    ndl = np.clip(nx * Lv[0] + ny * Lv[1] + nz * Lv[2], 0, 1)
    ndh = np.clip(nx * Hh[0] + ny * Hh[1] + nz * Hh[2], 0, 1)
    flat = (.33 + .10) + .52 * Lv[2]
    shade = ((.33 + .10 * nz) + .52 * ndl) / flat
    spec = .10 * ndh ** 38 - .10 * (Hh[2] ** 38)
    sh = ndi.shift(ndi.gaussian_filter(np.clip(hgt, 0, None) / 14, 5), (5, 0), order=1)
    out = a * shade[..., None] + spec[..., None] * .9
    out = out * (1 - .45 * np.clip(sh, 0, 1)[..., None] * (hgt < 1)[..., None])
    for ch in range(3):
        out[..., ch] += ndi.gaussian_filter(glow[..., ch], 3)

    if lit:      # the lit legends throw a little light on their caps
        tg = Image.new("RGB", (W, H), (0, 0, 0))
        draw_texts(ImageDraw.Draw(tg), legends)
        g = np.asarray(tg).astype(float) / 255
        for ch in range(3):
            out[..., ch] += ndi.gaussian_filter(g[..., ch], 4) * 0.9
    return out, legends, labels


def draw_texts(d, items):
    for x, y, t, f, fill, an in items:
        if "\n" in t:
            d.multiline_text((x, y - 9 * f.size / 13.0), t, font=f, fill=fill, anchor="la", spacing=1)
        else:
            d.text((x, y), t, font=f, fill=fill, anchor=an)


def knob_layers(L):
    out = [(caps.knob(L.QLINK_PX, False), c) for c in L.QLINKS]
    out.append((caps.knob(L.DIAL_PX, False), L.DIAL))
    out.append((caps.knob(L.MASTER_VOL_PX, True), L.MASTER_VOL))
    return [(im, (int(round(c[0] - im.width / 2)), int(round(c[1] - im.height / 2)))) for im, c in out]


def finish(L, out, legends, labels, lit):
    img = Image.fromarray((np.clip(out, 0, 1) * 255 + .5).astype(np.uint8)).convert("RGBA")
    for im, pos in knob_layers(L):
        img.alpha_composite(im, pos)
    d = ImageDraw.Draw(img)
    k = 1.0 if lit else LEGEND_OFF
    # switched off, every legend is the same dim white; a legend shows its own colour only when lit
    draw_texts(d, [(x, y, t, f, tuple(int(c * k) for c in (col if lit else FL.LEGEND_DEFAULT)), an)
                   for x, y, t, f, col, an in legends])
    draw_texts(d, [(x, y, t, f, DIM, an) for x, y, t, f, an in labels])
    return img.convert("RGB")


def masks(L, labels):
    W, H = L.DESIGN_W, L.DESIGN_H
    plate = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(plate)
    d.rounded_rectangle([6, 6, W - 6, H - 6], 18, fill=255)

    def cut(r, rad):
        x, y, w, h = r
        d.rounded_rectangle([x - 1, y - 1, x + w + 1, y + h + 1], rad, fill=0)

    cut(L.BEZEL, 12)
    for r in L.OLED_WELLS:
        cut(r, 4)
    cut(L.XFADER_SLOT, 4)
    for b in L.BUTTONS:
        cut(b["rect"], 7)
    for p in L.PADS:
        cut(p["rect"], 10)
    for t in L.TRACK_TILES:
        cut(t["rect"], 6)
    pm = np.asarray(plate).astype(float) / 255
    for im, (x, y) in knob_layers(L):
        a = np.asarray(im.getchannel("A")).astype(float) / 255
        pm[y:y + im.height, x:x + im.width] *= (1 - a)
    lab = Image.new("L", (W, H), 0)
    draw_texts(ImageDraw.Draw(lab), [(x, y, t, f, 255, an) for x, y, t, f, an in labels])
    return Image.fromarray((pm * 255 + .5).astype(np.uint8)), lab


def glow_mask(base, white, rect):
    """-> (the tile switched off, the light a white tile adds over it), cropped to rect + margin."""
    x, y, w, h = rect
    m = GLOW_MARGIN
    x0, y0 = int(round(x)) - m, int(round(y)) - m
    x1, y1 = int(round(x + w)) + m, int(round(y + h)) + m
    off = np.clip(base[y0:y1, x0:x1], 0, 1)
    diff = np.clip(white[y0:y1, x0:x1] - off, 0, 1)
    return (Image.fromarray((off * 255 + .5).astype(np.uint8)), Image.fromarray((diff * 255 + .5).astype(np.uint8)))


def main():
    global _FONT_PATH
    ap = argparse.ArgumentParser()
    ap.add_argument("--font", default="/usr/share/fonts/opentype/inter/Inter-Bold.otf")
    _FONT_PATH = ap.parse_args().font
    os.makedirs(OUT, exist_ok=True)
    for mode in FL.MODES:
        L = FL.build(mode)

        def save(im, name):
            im.save(os.path.join(OUT, "%s_%s.png" % (mode, name)))

        base, legends, labels = render(L)
        save(finish(L, base, legends, labels, False), "panel")
        litp, legends2, labels2 = render(L, lit=True)
        save(finish(L, litp, legends2, labels2, True), "lit")
        plate, lab = masks(L, labels)
        save(plate, "plate")
        save(lab, "labels")
        white, _, _ = render(L, white=("PAD-1", "TRACK-SELECT-1", "TRACK-ASSIGN-1"))
        pad1 = next(p for p in L.PADS if p["num"] == 1)
        tiles = {t["name"]: t for t in L.TRACK_TILES}
        off, _, _ = render(L, dark=("PAD-1",))
        for key, rect in (("pad", pad1["rect"]), ("sel", tiles["TRACK-SELECT-1"]["rect"]),
                          ("asg", tiles["TRACK-ASSIGN-1"]["rect"])):
            d, gl = glow_mask(off, white, rect)
            if key == "pad":
                save(d, "pad_dark")
            save(gl, key + "_glow")
    L = FL.build("square")
    w, h = L.XFADER_CAP_SIZE
    caps.slider(h, w, (226, 226, 228), (20, 20, 20)).rotate(90, expand=True).save(os.path.join(OUT, "xfader_cap.png"))
    print("written to", OUT)


if __name__ == "__main__":
    main()
