"""Tests for the Force panel (no Force or display required).

Run:  python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import force_layout as FL
import force_panel as fp
import mpc_virtual_controller as m


def profile():
    out = {}
    with open(m.FORCE_PROFILE_PATH, encoding="ascii") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name, rhs = line.split("=", 1)
            out[name] = rhs.split()
    return out


def usb(msg, cable=1):
    """A MIDI message as USB-MIDI event packets."""
    pk, i = bytearray(), 0
    if msg[0] != 0xF0:
        return bytes([(cable << 4) | (msg[0] >> 4)]) + bytes(msg)
    while len(msg) - i > 3:
        pk += bytes([(cable << 4) | 4]) + bytes(msg[i:i + 3])
        i += 3
    r = len(msg) - i
    return bytes(pk + bytes([(cable << 4) | (4 + r)]) + bytes(msg[i:]) + bytes(3 - r))


def pack(data):
    """mpc-sdk oled-displays.md packing: 8-bit bytes as a bit stream cut into 7-bit groups."""
    out, acc, bits = [], 0, 0
    for b in data:
        acc = (acc << 8) | b
        bits += 8
        while bits >= 7:
            bits -= 7
            out.append((acc >> bits) & 0x7F)
    if bits:
        out.append((acc << (7 - bits)) & 0x7F)
    return out


class ProfileTests(unittest.TestCase):
    def test_pads_match_akai_map(self):
        p = profile()
        self.assertEqual(p["PAD-1"], ["54", "10"])      # top left, note 0x36
        self.assertEqual(p["PAD-8"], ["61", "10"])
        self.assertEqual(p["PAD-57"], ["110", "10"])    # bottom left, note 0x6E
        self.assertEqual(p["PAD-64"], ["117", "10"])

    def test_buttons_and_knobs(self):
        p = profile()
        for name, note in (("NAVIGATE", 0), ("KNOBS", 1), ("MENU", 2), ("MATRIX", 3), ("NOTE", 4),
                           ("MASTER", 5), ("CLIP", 9), ("MIXER", 11), ("LOAD", 35), ("SAVE", 36),
                           ("EDIT", 37), ("DELETE", 38), ("TRACK-ASSIGN-1", 41), ("TRACK-ASSIGN-8", 48),
                           ("SHIFT", 49), ("SELECT", 52), ("TAP-TEMPO", 53), ("DATA-PLUS", 54),
                           ("DATA-MINUS", 55), ("SCENE-LAUNCH-1", 56), ("SCENE-LAUNCH-8", 63),
                           ("UNDO", 67), ("REC", 73), ("STOP", 81), ("PLAY", 82), ("QLINK1-TOUCH", 83),
                           ("QLINK8-TOUCH", 90), ("MUTE", 91), ("SOLO", 92), ("ARM", 93), ("CLIP-STOP", 94),
                           ("STOP-ALL", 95), ("TRACK-SELECT-1", 96), ("TRACK-SELECT-8", 103), ("UP", 112),
                           ("DOWN", 113), ("LEFT", 114), ("RIGHT", 115), ("LAUNCH", 116), ("STEP-SEQ", 117),
                           ("ARP", 118), ("COPY", 122), ("ASSIGN-A", 123), ("ASSIGN-B", 124)):
            self.assertEqual(p[name], [str(note), "1"], name)
        self.assertEqual(p["QLINK1"], ["cc16", "1"])
        self.assertEqual(p["QLINK8"], ["cc23", "1"])

    def test_profile_fits_the_addin(self):
        self.assertLessEqual(len(profile()), 160)       # mpc-addin-remote keeps at most 160 entries

    def test_every_panel_control_is_in_the_profile(self):
        p = profile()
        for mode in FL.MODES:
            lay = FL.build(mode)
            names = [b["name"] for b in lay.BUTTONS] + [x["name"] for x in lay.PADS + lay.TRACK_TILES]
            self.assertEqual(len(names), len(set(names)))
            for n in names:
                self.assertIn(n, p, n)
        for i in range(8):
            self.assertIn(fp.ForceApp.KNOB_NAMES[i], p)
            self.assertIn(fp.ForceApp.TOUCH_NAMES[i], p)


class LayoutTests(unittest.TestCase):
    def test_both_layouts(self):
        for mode in FL.MODES:
            lay = FL.build(mode)
            self.assertEqual(len(lay.PADS), 64)
            self.assertEqual(len(lay.QLINKS), 8)
            self.assertEqual(len(lay.OLEDS), 8)
            self.assertAlmostEqual(lay.SCREEN_RECT[2] / lay.SCREEN_RECT[3], 1.6, places=3)
            for item in lay.BUTTONS + lay.PADS + lay.TRACK_TILES:
                x, y, w, h = item["rect"]
                self.assertTrue(0 <= x and x + w <= lay.DESIGN_W and 0 <= y and y + h <= lay.DESIGN_H,
                                (mode, item["name"]))

    def test_pad_numbering(self):
        lay = FL.build("square")
        by_num = {p["num"]: p for p in lay.PADS}
        self.assertLess(by_num[1]["rect"][0], by_num[8]["rect"][0])     # 1 left of 8
        self.assertLess(by_num[1]["rect"][1], by_num[57]["rect"][1])     # 1 above 57 (top row first)
        self.assertEqual(by_num[64]["rgb_id"], 63)

    def test_art_exists(self):
        for mode in FL.MODES:
            for part in ("panel", "lit", "plate", "labels", "pad_glow", "sel_glow", "asg_glow",
                         "pad_dark"):
                self.assertTrue(os.path.exists(os.path.join(fp.FORCE_ART, "%s_%s.png" % (mode, part))))


class DecodeTests(unittest.TestCase):
    def test_pad_and_track_colours(self):
        st = {"sysex": bytearray()}
        data = usb([0xF0, 0x47, 0x7F, 0x40, 0x65, 0, 4, 63, 127, 0, 64, 0xF7])
        data += usb([0xF0, 0x47, 0x7F, 0x40, 0x65, 0, 4, 72, 1, 2, 3, 0xF7])
        ev = fp.usbmidi_events(data, st)
        self.assertEqual(ev, [("rgb", [(63, 127, 0, 64)]), ("rgb", [(72, 1, 2, 3)])])

    def test_led_cc_and_din_cable_ignored(self):
        st = {"sysex": bytearray()}
        ev = fp.usbmidi_events(usb([0xB0, 3, 3]) + usb([0xB0, 4, 3], cable=fp.MIDI_DIN_CABLE), st)
        self.assertEqual(ev, [("cc", 3, 3)])

    def test_sysex_split_across_transfers(self):
        st = {"sysex": bytearray()}
        data = usb([0xF0, 0x47, 0x7F, 0x40, 0x65, 0, 4, 5, 10, 20, 30, 0xF7])
        self.assertEqual(fp.usbmidi_events(data[:8], st), [])
        self.assertEqual(fp.usbmidi_events(data[8:], st), [("rgb", [(5, 10, 20, 30)])])

    def test_oled_packed(self):
        raw = [0xFF, 0x01, 0x80, 0xAA, 0x55, 0x00, 0x81]
        pk = pack(raw)
        msg = bytes([0xF0, 0x47, 0x7F, 0x40, 0x0B, 0, 5 + len(pk), 3, 1, 1, 10, 16] + pk + [0xF7])
        disp, cells = fp.decode_oled(msg)
        self.assertEqual(disp, 3)
        self.assertEqual(cells, {128 + 10 + i: v for i, v in enumerate(raw)})

    def test_oled_full_display_packed(self):
        raw = [(i * 7 + 3) & 0xFF for i in range(512)]
        pk = pack(raw)
        self.assertEqual(len(pk), 586)
        n = 5 + len(pk)
        msg = bytes([0xF0, 0x47, 0x7F, 0x40, 0x0B, n >> 7, n & 127, 0, 0, 3, 0, 127] + pk + [0xF7])
        disp, cells = fp.decode_oled(msg)
        self.assertEqual([cells[i] for i in range(512)], raw)

    def test_oled_unpacked_and_fill(self):
        msg = bytes([0xF0, 0x47, 0x7F, 0x40, 0x0C, 0, 9, 7, 2, 2, 0, 1, 0xA, 0x5, 0x0, 0xF, 0xF7])
        self.assertEqual(fp.decode_oled(msg), (7, {256: 0xA5, 257: 0x0F}))
        msg = bytes([0xF0, 0x47, 0x7F, 0x40, 0x0A, 0, 7, 5, 0, 3, 0, 127, 0, 0, 0xF7])
        disp, cells = fp.decode_oled(msg)
        self.assertEqual((disp, len(cells), set(cells.values())), (5, 512, {0}))

    def test_oled_other_display_ignored(self):
        msg = bytes([0xF0, 0x47, 0x7F, 0x40, 0x0A, 0, 7, 16, 0, 3, 0, 127, 0, 0, 0xF7])
        self.assertIsNone(fp.decode_oled(msg))

    def test_stream_lines(self):
        line = b"S 3 2 4 -115 4 1bb00303\n"
        self.assertEqual(fp.reader_line_data(line, 4), bytes.fromhex("1bb00303"))
        self.assertIsNone(fp.reader_line_data(line, 5))
        self.assertIsNone(fp.reader_line_data(b"S 3 130 4 0 4 1bb00303\n", 4))
        text = b"ffff8881 123456 S Bo:2:004:2 -115 4 = 1bb00303\n"
        self.assertEqual(fp.text_line_data(text, 4), bytes.fromhex("1bb00303"))
        self.assertIsNone(fp.text_line_data(text, 3))


class ModelTests(unittest.TestCase):
    def test_detect_model(self):
        self.assertEqual(m.detect_model(["PLAY", "MATRIX", "LAUNCH", "CLIP"]), "force")
        self.assertEqual(m.detect_model(["PLAY", "MAIN", "PAD-BANK-A"]), "one")
        self.assertEqual(m.detect_model([]), "one")


if __name__ == "__main__":
    unittest.main()
