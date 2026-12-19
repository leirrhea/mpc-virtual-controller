#!/usr/bin/env python3
"""Build devices/live3/layout.json from Akai's MPC Live III user guide (top-panel diagram).

The guide's "Pad & Q-Link Controls" page (p. 380 of the v3.9 guide) draws the whole panel as one
vector path. This script redraws only that path (no numbered callouts), renders it at 600 dpi,
labels the enclosed white regions and assigns names to them by position, so every cap, pad, knob
and the screen get measured coordinates instead of hand-placed ones.

Usage: extract_live3_layout.py <guide.pdf> [out.json]
Needs PyMuPDF (fitz), numpy, scipy, Pillow. The PDF itself is not part of this repo.
"""
import json
import sys

import numpy as np
from scipy import ndimage

try:
    import pymupdf as fitz
except ImportError:
    import fitz

DPI = 600
UNIT = 4.0          # design units = render px / UNIT  (1 unit ~ 0.17 mm)
PAGE = 380          # 1-based page of the panel diagram
CAP_PAD = 12        # px: the cap outline around the detected face (measured: 2 rings, ~12 px)


def render_clean(pdf):
    src = fitz.open(pdf)[PAGE - 1]
    path = max(src.get_drawings(), key=lambda d: len(d["items"]))
    doc = fitz.open()
    pg = doc.new_page(width=src.rect.width, height=src.rect.height)
    sh = pg.new_shape()
    for it in path["items"]:
        k = it[0]
        if k == "l":
            sh.draw_line(it[1], it[2])
        elif k == "c":
            sh.draw_bezier(it[1], it[2], it[3], it[4])
        elif k == "re":
            sh.draw_rect(it[1])
        elif k == "qu":
            sh.draw_quad(it[1])
    sh.finish(color=(0, 0, 0), width=path["width"] or 0.3, closePath=False)
    sh.commit()
    clip = path["rect"] + (-2, -2, 2, 2)
    pix = pg.get_pixmap(dpi=DPI, clip=clip, alpha=False)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, 0]
    return a


def regions(gray, min_side=8):
    white = gray > 200
    lab, n = ndimage.label(white)
    out = []
    for i, sl in enumerate(ndimage.find_objects(lab)):
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        w, h = x1 - x0, y1 - y0
        if w < min_side or h < min_side:
            continue
        area = int((lab[sl] == i + 1).sum())
        out.append({"x": x0, "y": y0, "w": w, "h": h, "fill": area / float(w * h)})
    return lab, out


def pick(rs, x0, x1, y0, y1, wmin, wmax, hmin, hmax, fill=0.95):
    sel = [r for r in rs if x0 <= r["x"] < x1 and y0 <= r["y"] < y1 and wmin <= r["w"] <= wmax
           and hmin <= r["h"] <= hmax and r["fill"] >= fill]
    return sorted(sel, key=lambda r: (r["y"] // 40, r["x"]))


def main():
    pdf = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else "devices/live3/layout.json"
    g = render_clean(pdf)
    lab, rs = regions(g)

    # panel face = the white region around a point just inside the top-left corner
    ys, xs = np.where(lab == lab[600, 60])
    px0, py0, px1, py1 = xs.min(), ys.min(), xs.max(), ys.max()
    M = 10.0                          # design margin around the faceplate
    def X(v): return round(float((v - px0) / UNIT + M), 1)
    def Y(v): return round(float((v - py0) / UNIT + M), 1)
    def S(v): return round(float(v / UNIT), 1)
    def cap(r):
        return [X(r["x"] - CAP_PAD), Y(r["y"] - CAP_PAD), S(r["w"] + 2 * CAP_PAD), S(r["h"] + 2 * CAP_PAD)]

    buttons = []
    def add(name, label, r, sub=None, style="light", cap_label=None):
        buttons.append({"name": name, "label": label, "sub": sub, "rect": cap(r), "style": style,
                        "cap_label": cap_label})

    # top row: SET, STEP 1-16, PREV, NEXT (short caps)
    top = pick(rs, 400, 4200, 240, 340, 60, 130, 45, 70)
    assert len(top) == 19, len(top)
    add("SET", "SET", top[0])
    seq_subs = ["DRUM SEQ", "NOTE SEQ", "STEP EDIT", "NOTE LENGTH", "LAST STEP", "AUTOMATION", "CLIP LAUNCH",
                "ROW LAUNCH", "TRACK SELECT", "TRACK ARM", "TRACK MUTE", "PAD MUTE", "NEXT SEQ",
                "Q-LINK PAD GRID", "VISUALS", "EDIT ACTIONS"]
    for i in range(16):
        add("SEQ%d" % (i + 1), str(i + 1), top[1 + i], sub=seq_subs[i])
        buttons[-1].update(label_pos="above", sub_pos="below", led="bar")
    add("PREV", "PREV", top[17], sub="FOLLOW")
    add("NEXT", "NEXT", top[18], sub="LOCK")
    for b in buttons[-2:]:
        b["sub_pos"] = "below"

    # second row: 16 wide caps, then the Q-LINK button at the right
    row2 = pick(rs, 500, 3800, 380, 500, 130, 170, 70, 100)
    assert len(row2) == 16, len(row2)
    for r, (name, label, sub) in zip(row2, (
            ("NOTE-REPEAT", "NOTE REPEAT", "LATCH"), ("FULL-LEVEL", "FULL LEVEL", "USER LEVEL"),
            ("16-LEVEL", "16 LEVEL", "TO KEYGROUP"), ("ERASE", "ERASE", "CLEAR TRK"),
            ("PAD-BANK-A", "A", "E"), ("PAD-BANK-B", "B", "F"), ("PAD-BANK-C", "C", "G"), ("PAD-BANK-D", "D", "H"),
            ("COPY", "COPY", "DELETE"), ("NOTE", "NOTES", "NEXT SEQ"), ("TC", "TC", "ON/OFF"),
            ("UNDO", "UNDO", "REDO"), ("LOAD", "LOAD", "PROJECT"), ("SAVE", "SAVE", "SAVE AS"),
            ("SAMPLE-EDIT", "SAMPLE EDIT", "SAMPLER"), ("TRACK-MUTE", "TRACK MUTE", "PAD MUTE"))):
        add(name, label, r, sub=sub)
    for b in buttons:
        if b["name"].startswith("PAD-BANK-"):
            b["sub_pos"] = "right"                 # E-H sit at the bottom right of A-D
    ql = pick(rs, 3800, 4200, 380, 500, 90, 130, 50, 75)
    assert len(ql) == 1
    add("KNOBS", "Q-LINK", ql[0], style="dark")

    # bottom-right cluster: 3 rows of 7, plus +/- at the right
    r1 = pick(rs, 2000, 3600, 1700, 1800, 140, 170, 70, 100)
    r2 = pick(rs, 2000, 3800, 1870, 1960, 100, 170, 50, 75)
    r3 = pick(rs, 2000, 3800, 1980, 2100, 100, 170, 50, 100)
    assert (len(r1), len(r2), len(r3)) == (7, 8, 8), (len(r1), len(r2), len(r3))
    for r, (name, label, sub) in zip(r1, (
            ("MENU", "MENU", None), ("MAIN", "MAIN", "TRACK VIEW"), ("SHIFT", "SHIFT", None),
            ("SOUNDS", "SOUNDS", "FAVORITES"), ("EDIT", "EDIT", "GRID"), ("ARRANGE", "ARRANGE", "MATRIX"),
            ("MIXER", "MIXER", "INPUT"))):
        add(name, label, r, sub=sub)
    for r, (name, label, sub, cl) in zip(r2, (
            ("TAP-TEMPO", "TAP TEMPO", "GLOBAL/SEQ", None), ("LOOP", "LOOP ON", None, None),
            ("STEP-BACK", None, None, "<"), ("STEP-FORWARD", None, None, ">"), ("LOCATE", "LOCATE", None, None),
            ("BAR-BACK", None, None, "<<"), ("BAR-FORWARD", None, None, ">>"), ("PLUS", None, None, "+"))):
        add(name, label, r, sub=sub, style="dark" if cl else "light", cap_label=cl)
    for r, (name, label, sub, style) in zip(r3, (
            ("MIC-ON", "MIC ON", None, "light"), ("REC-TO-ARRANGE", "REC TO ARRANGE", None, "light"),
            ("REC", "RECORD", "RECALL", "red"), ("OVERDUB", "OVER DUB", None, "red"),
            ("STOP", "STOP", "RETURN", "dark"), ("PLAY", "PLAY", None, "dark"),
            ("PLAY-START", "PLAY START", "CLICK", "dark"), ("MINUS", None, None, "dark"))):
        add(name, label, r, sub=sub, style=style, cap_label="\u2212" if name == "MINUS" else None)
        if sub:
            buttons[-1]["sub_pos"] = "below"        # RECALL / RETURN / CLICK are printed under the row

    ts = pick(rs, 100, 400, 1980, 2100, 120, 170, 70, 100)
    assert len(ts) == 1
    add("TOUCH-STRIP-MODE", "TOUCH STRIP", ts[0], sub="CONFIG")

    # pads: 4 x 4 (row 0 = top row = pads 13-16)
    pads_r = pick(rs, 500, 2000, 580, 2000, 280, 320, 280, 320)
    assert len(pads_r) == 16, len(pads_r)
    pads = []
    order = (13, 14, 15, 16, 9, 10, 11, 12, 5, 6, 7, 8, 1, 2, 3, 4)
    for r, num in zip(pads_r, order):
        pads.append({"name": "PAD%d" % num, "num": num,
                     "rect": [X(r["x"] - 8), Y(r["y"] - 8), S(r["w"] + 16), S(r["h"] + 16)]})

    # Q-Link knobs (outer ring regions ~247 px), the volume knob, the data dial
    rings = [r for r in rs if 230 <= r["w"] <= 260 and 230 <= r["h"] <= 260]
    ql_rings = sorted([r for r in rings if r["x"] > 3700], key=lambda r: r["y"])
    vol = [r for r in rings if r["x"] < 500]
    assert len(ql_rings) == 4 and len(vol) == 1, (len(ql_rings), len(vol))
    knobs = []
    for i, r in enumerate(ql_rings):
        # Addin names: QLINKn-TURN = CC 15+n, QLINKn = touch note 83+n. Which physical knob sends CC 16 is
        # not documented by Akai (SDK TODO); top = CC 16 is a guess to verify on the device.
        n = i + 1
        knobs.append({"name": "QLINK%d-TURN" % n, "touch": "QLINK%d" % n,
                      "center": [X(r["x"] + r["w"] / 2), Y(r["y"] + r["h"] / 2)], "r": S(r["w"] / 2)})
    dial_r = [r for r in rs if 360 <= r["w"] <= 400 and 360 <= r["h"] <= 400]
    assert len(dial_r) == 1
    d = dial_r[0]
    leds = sorted([r for r in rs if 20 <= r["w"] <= 30 and 20 <= r["h"] <= 30 and r["x"] > 3800
                   and 500 < r["y"] < 600], key=lambda r: r["x"])
    assert len(leds) == 4, len(leds)

    screen = [r for r in rs if r["w"] > 1400 and r["h"] > 850 and r["h"] < 1000]
    assert len(screen) == 1
    s = screen[0]
    # touch strip (left), its rate-light column, the speaker grille
    strip = [r for r in rs if 140 <= r["w"] <= 160 and 1150 <= r["h"] <= 1260 and r["x"] < 250]
    rate = [r for r in rs if 130 <= r["w"] <= 150 and 1150 <= r["h"] <= 1260 and r["x"] >= 250]
    ys2, xs2 = np.where(lab == lab[2400, 2400])
    gy0 = ys2.min()                                   # top of the speaker grille
    bezel = [X(s["x"] - 123), Y(s["y"] - 80), S(s["w"] + 245), S(s["h"] + 160)]   # measured frame
    bx, by, bw, bh = bezel
    FRAME = 3.0
    sh_ = bh - 2 * FRAME
    sw_ = sh_ * 1.6
    if sw_ > bw - 2 * FRAME:
        sw_ = bw - 2 * FRAME
        sh_ = sw_ / 1.6
    screen_rect = [round(bx + (bw - sw_) / 2, 1), round(by + (bh - sh_) / 2, 1), round(sw_, 1), round(sh_, 1)]

    layout = {
        "model": "live3",
        "title": "MPC LIVE III",
        "source": "Akai MPC Live III / MPC XL User Guide v3.9, p.%d (vector panel diagram), extracted by "
                  "tools/extract_live3_layout.py at %d dpi; 1 design unit = %g render px" % (PAGE, DPI, UNIT),
        # the faceplate ends where the speaker grille starts: the grille is left out on purpose
        "design": [X(px1) + M, Y(gy0) + M],
        "panel": [X(px0), Y(py0), S(px1 - px0), S(gy0 - py0)],
        # live picture enlarged to fill the measured bezel (thin frame left), 1280 x 800 aspect kept;
        # "glass" is the display area as drawn in the guide
        "screen": screen_rect,
        "glass": [X(s["x"]), Y(s["y"]), S(s["w"]), S(s["h"])],
        "bezel": bezel,
        "buttons": buttons,
        "pads": pads,
        "pad_grid": [4, 4],
        "knobs": knobs,
        "qlink_leds": [{"center": [X(r["x"] + r["w"] / 2), Y(r["y"] + r["h"] / 2)], "r": S(r["w"] / 2)}
                       for r in leds],
        "dial": {"name": "WHEEL", "center": [X(d["x"] + d["w"] / 2), Y(d["y"] + d["h"] / 2)], "r": S(d["w"] / 2)},
        "volume": {"center": [X(vol[0]["x"] + vol[0]["w"] / 2), Y(vol[0]["y"] + vol[0]["h"] / 2)],
                   "r": S(vol[0]["w"] / 2)},
        "touch_strip": {"rect": [X(strip[0]["x"]), Y(strip[0]["y"]), S(strip[0]["w"]), S(strip[0]["h"])]}
        if strip else None,
        "rate_lights": {"rect": [X(rate[0]["x"]), Y(rate[0]["y"]), S(rate[0]["w"]), S(rate[0]["h"])]}
        if rate else None,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(layout, f, indent=1)
    print("wrote %s: %d buttons, %d pads, %d knobs, design %s" % (
        out_path, len(buttons), len(pads), len(knobs), layout["design"]))


if __name__ == "__main__":
    main()
