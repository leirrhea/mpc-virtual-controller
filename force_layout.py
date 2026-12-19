"""Akai Force panel geometry for the virtual controller (shared by the app and tools/gen_force_panel.py).

Positions follow a top-down picture of the Force's top panel ("reference" coordinates below). The panel is
four blocks, each keeping the Force's own arrangement:
    L  left of the screen: master volume, MENU, transport / mode buttons, NAVIGATE, SHIFT, cursor
    R  right of the screen: data dial, - / +, ASSIGN A / B, crossfader
    S  the touchscreen
    P  the lower section: knob displays, KNOBS + 8 Q-Links, 8 x 8 pads, side columns, track rows
build("square") places them as on the hardware; build("wide") is the Expander layout (big screen in the
middle, L and R at its left, P at its right). Everything returned is in design pixels of that layout's
panel art (force/<mode>_panel.png). Control numbers: buttons_force.conf (Akai mpc-sdk force.json).
"""

MODES = ("square", "wide")

# Legend colours of the caps, from a photo of a Force in the dark: black caps, the legend is the light.
# Every legend glows dimly in its own colour and gets brighter when the button is on.
AMBER, GREEN, RED, BLUE = (255, 150, 40), (60, 230, 80), (255, 60, 50), (70, 110, 255)
LEGEND = {"PLAY": GREEN, "REC": RED, "SHIFT": RED, "ARM": RED, "STOP-ALL": RED, "SOLO": BLUE,
          "CLIP-STOP": GREEN}
LEGEND.update({"SCENE-LAUNCH-%d" % i: GREEN for i in range(1, 9)})
LEGEND_DEFAULT = AMBER
# Second line printed on the cap (hold the button for its settings)
CAP_SUBS = {"LAUNCH": "CONFIG", "NOTE": "CONFIG", "STEP-SEQ": "CONFIG", "ARP": "CONFIG"}


class Layout:
    pass


def build(mode="square"):
    if mode == "wide":
        # The screen at its full 1280 x 800 in the middle; both upper control blocks stacked at its left,
        # the pad section at its right.
        blocks = {"L": (1.3, 20 - 160 * 1.3, 30 - 180 * 1.3),
                  "R": (1.3, 30 - 815 * 1.3, 455 - 190 * 1.3),
                  "P": (1.2, 1580 - 160 * 1.2, 60 - 503 * 1.2)}
        design = (2602, 860)
        screen = (280.0, 30.0, 1280.0, 800.0)
        slope_ref = (245, 505, 925, 570)
    else:
        mode = "square"
        o = 20 - 145 * 1.6
        # The two upper control blocks sit a little further out than on the hardware, which leaves room for a
        # larger screen between them (the screen is what has to stay readable).
        blocks = {"L": (1.6, o - 33, o), "R": (1.6, o + 35, o), "P": (1.6, o, o)}
        design = (int((1015 - 145) * 1.6 + 40), int((1090 - 145) * 1.6 + 40))
        sx, sw = 321.0, 781.0
        screen = (sx, 92.0, sw, sw / 1.6)
        slope_ref = (145, 503, 1015, 572)

    def R(blk, x0, y0, x1, y1):
        s, ox, oy = blocks[blk]
        return (x0 * s + ox, y0 * s + oy, (x1 - x0) * s, (y1 - y0) * s)

    def P(blk, x, y):
        s, ox, oy = blocks[blk]
        return (x * s + ox, y * s + oy)

    def fs(blk):
        return blocks[blk][0] / 1.6

    lay = Layout()
    lay.MODE = mode
    lay.DESIGN_W, lay.DESIGN_H = design
    lay.SCREEN_RECT = screen
    lay.BEZEL = (screen[0] - 10, screen[1] - 10, screen[2] + 20, screen[3] + 20)

    # name in buttons_force.conf, label printed on the cap, rect, label size, centred label, font scale
    lay.BUTTONS = []

    def b(blk, name, label, box, size=16, centred=False):
        lay.BUTTONS.append({"name": name, "label": label, "rect": R(blk, *box), "size": size,
                            "centred": centred, "fs": fs(blk)})

    b("L", "MENU", "MENU", (288, 196, 340, 232))
    cols = ((167, 220), (226, 280), (286, 340))
    for r, row in enumerate((("PLAY", "STOP", "REC"), ("UNDO", "LOAD", "SAVE"), ("MATRIX", "CLIP", "MIXER"))):
        for c, name in enumerate(row):
            b("L", name, name, (cols[c][0], 268 + r * 43, cols[c][1], 303 + r * 43))
    b("L", "NAVIGATE", "NAVIGATE", (167, 397, 220, 432), 13)
    b("L", "SHIFT", "SHIFT", (167, 440, 220, 475))
    b("L", "UP", "\u25b2", (258, 400, 308, 428), 15, True)
    b("L", "LEFT", "\u25c0", (228, 428, 256, 462), 15, True)
    b("L", "RIGHT", "\u25b6", (310, 428, 338, 462), 15, True)
    b("L", "DOWN", "\u25bc", (258, 462, 308, 490), 15, True)
    b("R", "DATA-MINUS", "\u2212", (850, 310, 902, 345), 22, True)
    b("R", "DATA-PLUS", "+", (912, 310, 964, 345), 22, True)
    b("R", "ASSIGN-A", "ASSIGN\nA", (850, 352, 902, 393), 13)
    b("R", "ASSIGN-B", "ASSIGN\nB", (912, 352, 964, 393), 13)
    b("P", "KNOBS", "KNOBS", (168, 593, 236, 628))
    for name, label, y0, y1 in (
            ("LAUNCH", "LAUNCH", 648, 685), ("NOTE", "NOTE", 693, 730), ("STEP-SEQ", "STEP SEQ", 738, 775),
            ("SELECT", "SELECT", 784, 805), ("EDIT", "EDIT", 809, 830), ("COPY", "COPY", 836, 857),
            ("DELETE", "DELETE", 861, 882), ("ARP", "ARP", 888, 919), ("TAP-TEMPO", "TAP TEMPO", 928, 950),
            ("MUTE", "MUTE", 962, 983), ("SOLO", "SOLO", 988, 1009), ("ARM", "REC ARM", 1013, 1034),
            ("CLIP-STOP", "CLIP STOP", 1043, 1064)):
        b("P", name, label, (168, y0, 236, y1), 13 if y1 - y0 < 30 else 16)
    pad_x = [253 + c * 82 for c in range(8)]
    pad_y = [648 + r * 45.1 for r in range(8)]
    for r in range(8):
        b("P", "SCENE-LAUNCH-%d" % (r + 1), "LAUNCH", (925, pad_y[r], 990, pad_y[r] + 37), 13)
    b("P", "MASTER", "MASTER", (925, 1013, 990, 1034), 13)
    b("P", "STOP-ALL", "STOP ALL", (925, 1043, 990, 1064), 13)

    # Shift labels printed under some caps: (button name, text, font scale)
    lay.SUBS = [("ASSIGN-A", "CLEAR", fs("R")), ("ASSIGN-B", "CLEAR", fs("R"))]

    # 64 pads: PAD-1 is TOP left (note 0x36, RGB ID 0), numbered left to right then downwards. Akai's map lists
    # the rows the other way up; a photo of a Force next to the app showed the colours mirrored top to bottom,
    # and the Force emulator work found the same for the notes.
    lay.PADS = []
    for r in range(8):
        for c in range(8):
            num = r * 8 + c + 1
            lay.PADS.append({"name": "PAD-%d" % num, "num": num, "rgb_id": num - 1,
                             "rect": R("P", pad_x[c], pad_y[r], pad_x[c] + 74, pad_y[r] + 38)})

    # Track select (RGB IDs 72-79, numbered caps) and track assign (RGB IDs 64-71) rows.
    sel_subs = ("NONE", "8 BARS", "4 BARS", "2 BARS", "1 BAR", "1/4", "1/8", "1/16")
    asg_subs = ("QUANTIZE", "LENGTH", "DOUBLE", "CLEAR AUTO", "METRONOME", "TC", "OCT\u2212", "OCT+")
    lay.TRACK_TILES = []
    for c in range(8):
        lay.TRACK_TILES.append({"name": "TRACK-SELECT-%d" % (c + 1), "rgb_id": 72 + c, "number": str(c + 1),
                                "sub": sel_subs[c], "rect": R("P", pad_x[c], 1013, pad_x[c] + 74, 1033),
                                "fs": fs("P")})
    for c in range(8):
        lay.TRACK_TILES.append({"name": "TRACK-ASSIGN-%d" % (c + 1), "rgb_id": 64 + c, "number": "",
                                "sub": asg_subs[c], "rect": R("P", pad_x[c], 1043, pad_x[c] + 74, 1061),
                                "fs": fs("P")})

    # Knobs: design centre + cap size in px
    qx = [290 + i * 82.9 for i in range(8)]
    lay.QLINKS = [P("P", x, 608) for x in qx]
    lay.QLINK_PX = int(round(78 * fs("P")))
    lay.DIAL = P("R", 880, 230)
    lay.DIAL_PX = 146
    lay.MASTER_VOL = P("L", 185, 213)       # analogue knob: drawn, cannot be turned remotely
    lay.MASTER_VOL_PX = 66
    lay.MASTER_LABEL = (lay.MASTER_VOL[0], lay.MASTER_VOL[1] - 45, "MASTER VOL", fs("L"))

    # Knob displays (128 x 32 OLEDs), one above each Q-Link: lit area and the well around it
    lay.OLEDS = []
    lay.OLED_WELLS = []
    if mode == "wide":
        # Expander: there is room, so each display fills almost its whole column and is taller; the name and the
        # value bar are fitted separately (force_panel._oled_image) so the name is shown large.
        s = blocks["P"][0]
        ow, oh = 76 * s, 30 * s
        for x in qx:
            cx, cy = P("P", x, 534)
            lay.OLEDS.append((cx - ow / 2, cy - oh / 2, ow, oh))
            lay.OLED_WELLS.append(R("P", x - 40, 516, x + 40, 552))
    else:
        ow = 64 * blocks["P"][0]
        for x in qx:
            cx, cy = P("P", x, 538)
            lay.OLEDS.append((cx - ow / 2, cy - ow / 8, ow, ow / 4))
            lay.OLED_WELLS.append(R("P", x - 34, 522, x + 34, 554))
    lay.SLOPE = R("P", *slope_ref)

    # Crossfader slot and cap
    lay.XFADER_SLOT = R("R", 835, 450, 978, 460)
    lay.XFADER_CAP = P("R", 905, 455)
    lay.XFADER_CAP_SIZE = (62, 46)
    lay.XFADER_LABELS = [(lay.XFADER_SLOT[0] - 16, "A", fs("R")),
                         (lay.XFADER_SLOT[0] + lay.XFADER_SLOT[2] + 16, "B", fs("R"))]
    return lay
