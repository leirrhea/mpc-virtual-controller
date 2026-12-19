"""Automated tests for the MPC Virtual Controller (no MPC or display required).

Run:  python -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import mpc_virtual_controller as m


class DummyApp:
    """Bare object using App methods that do not need Tk."""
    PROFILE = m.App.PROFILE
    PAD_STATE = m.App.PAD_STATE
    LED_STATE = m.App.LED_STATE


def make_app():
    app = DummyApp()
    app.layout_mode = "square"
    app.pad_colors = {}
    app.button_leds = {}
    app.button_defs = []
    app.button_rects = {}
    app.led_names = {}
    app._logs = []
    app._build_model = lambda: m.App._build_model(app)
    app._build_model_wide = lambda add_btn: m.App._build_model_wide(app, add_btn)
    app._build_led_names = lambda: m.App._build_led_names(app)
    app._set_qlink_bank = lambda bank: app._logs.append(("bank", bank))
    app._save_pad_colors = lambda: app._logs.append("save_pads")
    app._layout_pads = lambda: app._logs.append("layout_pads")
    app._save_button_leds = lambda: app._logs.append("save_leds")
    app._layout_button_leds = lambda: app._logs.append("layout_leds")
    app._build_led_names()
    return app


def usbmidi_packet(cin, b1, b2, b3):
    return bytes([(1 << 4) | (cin & 0x0F), b1, b2, b3])


def pad_message(pid0, r, g, b):
    """One pad-colour SysEx F0 47 7F 56 65 00 04 <id> <r> <g> <b> F7 as USB-MIDI."""
    msg = bytes([0xF0, 0x47, 0x7F, 0x56, 0x65, 0x00, 0x04, pid0, r, g, b, 0xF7])
    return (usbmidi_packet(4, msg[0], msg[1], msg[2]) +
            usbmidi_packet(4, msg[3], msg[4], msg[5]) +
            usbmidi_packet(4, msg[6], msg[7], msg[8]) +
            usbmidi_packet(7, msg[9], msg[10], msg[11]))


class UsbMidiParsingTests(unittest.TestCase):
    def test_pad_message_single(self):
        state = {"sysex": bytearray()}
        data = pad_message(1, 19, 19, 0)           # pad 2, yellow
        ev = m.App._usbmidi_events(data, state)
        self.assertEqual(ev, [("pads", [(2, 19, 19, 0)])])

    def test_four_pad_messages_in_one_urb(self):
        # 64-byte URB with 4 pad messages (the text usbmon API truncated 32 bytes).
        state = {"sysex": bytearray()}
        data = (pad_message(1, 19, 19, 0) +       # pad 2
                pad_message(3, 19, 19, 0) +       # pad 4
                pad_message(6, 19, 0, 0) +        # pad 7
                pad_message(13, 0, 0, 0))         # pad 14
        ev = m.App._usbmidi_events(data, state)
        ids = [p[0] for e in ev if e[0] == "pads" for p in e[1]]
        self.assertEqual(ids, [2, 4, 7, 14])
        self.assertEqual(state["sysex"], bytearray())

    def test_binary_line_four_pad_urb(self):
        # Reproduce a usbmon_reader binary line: S 3 1 2 -115 64 <hex>
        state = {"sysex": bytearray()}
        data = pad_message(1, 19, 19, 0) + pad_message(3, 19, 19, 0) + pad_message(6, 19, 19, 0) + pad_message(13, 19, 19, 0)
        line = "S 3 1 2 -115 64 " + data.hex()
        ev = m.App._usbmon_binary_line(line, state)
        ids = [p[0] for e in ev if e[0] == "pads" for p in e[1]]
        self.assertEqual(ids, [2, 4, 7, 14])

    def test_sysex_split_across_urbs(self):
        # A pad message split over two usbmon lines (state persists).
        state = {"sysex": bytearray()}
        data = pad_message(14, 19, 19, 0)         # pad 15
        ev1 = m.App._usbmidi_events(data[:8], state)
        ev2 = m.App._usbmidi_events(data[8:], state)
        self.assertEqual(ev1, [])
        self.assertEqual(ev2, [("pads", [(15, 19, 19, 0)])])

    def test_inbound_callback_ignored(self):
        # CIN line from the panel (type C, ep 0x81): not processed by binary_line
        state = {"sysex": bytearray()}
        line = "C 3 129 2 0 20 14f0477f1456530014050630145e6a0115f70000"
        self.assertEqual(m.App._usbmon_binary_line(line, state), [])

    def test_heartbeat_sysex_ignored(self):
        state = {"sysex": bytearray()}
        data = bytes.fromhex("04f047000456520004040630075e6af7")
        self.assertEqual(m.App._usbmidi_events(data, state), [])
        self.assertEqual(state["sysex"], bytearray())

    def test_bank_cc_events(self):
        state = {"sysex": bytearray()}
        # CC 0x5A=90 val 3 then 0x5B=91 val 3
        data = bytes.fromhex("1bb05a031bb05b03")
        ev = m.App._usbmidi_events(data, state)
        self.assertIn(("bank", 1), ev)
        self.assertIn(("bank", 2), ev)
        self.assertIn(("cc", 90, 3), ev)
        self.assertIn(("cc", 91, 3), ev)

    def test_button_led_cc_event(self):
        state = {"sysex": bytearray()}
        # CC 40 (16 LEVELS) value 4, CC 35 (PAD-BANK-A) value 3
        ev = m.App._usbmidi_events(bytes.fromhex("1bb028041bb02303"), state)
        self.assertEqual(ev, [("cc", 40, 4), ("cc", 35, 3)])

    def test_zero_value_bank_cc_not_bank(self):
        state = {"sysex": bytearray()}
        ev = m.App._usbmidi_events(bytes.fromhex("1bb05a00"), state)
        self.assertNotIn(("bank", 1), ev)


class ColourAndNameTests(unittest.TestCase):
    def test_pad_rgb_bright(self):
        self.assertEqual(m.pad_rgb_bright((38, 38, 0)), (255, 255, 0))
        self.assertEqual(m.pad_rgb_bright((38, 0, 0)), (255, 0, 0))
        self.assertEqual(m.pad_rgb_bright((0, 0, 0)), (0, 0, 0))
        self.assertEqual(m.pad_rgb_bright((10, 40, 20)), (64, 255, 128))
        self.assertEqual(m.pad_rgb_bright((19, 19, 0)), (255, 255, 0))

    def test_led_colour_values(self):
        self.assertIsNone(m.led_colour(0))
        self.assertIsNone(m.led_colour(1))
        self.assertEqual(m.led_colour(2), (156, 42, 38))      # second colour dim: red
        self.assertEqual(m.led_colour(3), (255, 252, 242))    # first colour full: white
        self.assertEqual(m.led_colour(4), (255, 72, 58))      # second colour full: red
        # pad-bank buttons are red too: chosen bank bright, others dim
        self.assertEqual(m.led_colour(4, "PAD-BANK-A"), (255, 72, 58))
        self.assertEqual(m.led_colour(2, "PAD-BANK-B"), (156, 42, 38))

    def test_led_names_from_profile(self):
        app = make_app()
        expect = {40: "SIXTEEN-LEVELS", 11: "NOTE-REPEAT", 127: "PAD-PERFORM",
                  116: "CHANNEL-MIXER", 35: "PAD-BANK-A", 36: "PAD-BANK-B",
                  37: "PAD-BANK-C", 38: "PAD-BANK-D", 52: "MAIN", 50: "BROWSE",
                  123: "MENU", 49: "SHIFT", 73: "RECORD", 80: "OVERDUB",
                  81: "STOP", 82: "PLAY", 83: "PLAY-START", 53: "TAP-TEMPO",
                  67: "UNDO", 42: "NEXT-SEQ", 43: "TRACK-MUTE", 41: "STEP-SEQ",
                  12: "TIMING-CORRECT", 125: "SAMPLER", 6: "SAMPLE-EDIT",
                  2: "PROGRAM-EDIT"}
        for cc, name in expect.items():
            self.assertEqual(app.led_names.get(cc), name, "CC %d" % cc)
        # relative-encoder cc entries must not be treated as LED note CCs
        self.assertNotIn(19, app.led_names)
        self.assertNotIn(16, app.led_names)


class LayoutAndStateTests(unittest.TestCase):
    def test_square_layout_geometry(self):
        app = make_app()
        m.App._build_model(app)
        self.assertEqual((app.design_w, app.design_h), (1000, 968))
        self.assertEqual(len(app.pads), 16)
        self.assertEqual(len(app.button_defs), 31)
        sx, sy, sw, sh = app.screen_rect
        self.assertAlmostEqual(sw / sh, 1.6, places=2)
        self.assertGreater(sw, 600)   # enlarged into the bezel borders
        for b in app.button_defs:
            self.assertGreater(b["w"], 0); self.assertGreater(b["h"], 0)
            self.assertGreaterEqual(b["x"], 0); self.assertGreaterEqual(b["y"], 0)
            self.assertLessEqual(b["x"] + b["w"], app.design_w)
            self.assertLessEqual(b["y"] + b["h"], app.design_h)
        for p in app.pads:
            x, y, w, h = p["rect"]
            self.assertGreaterEqual(x, 0); self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + w, app.design_w)
            self.assertLessEqual(y + h, app.design_h)

    def test_wide_layout_geometry(self):
        app = make_app()
        app.layout_mode = "wide"
        m.App._build_model(app)
        self.assertEqual((app.design_w, app.design_h), (2000, 840))
        self.assertEqual(len(app.pads), 16)
        self.assertEqual(len(app.button_defs), 31)
        sx, sy, sw, sh = app.screen_rect
        self.assertAlmostEqual(sw / sh, 1.6, places=2)
        self.assertGreaterEqual(sw, 1000)
        # knobs are a horizontal row in the right zone (to the right of the screen)
        ys = [cy for cx, cy in app.knob_centers]
        xs = [cx for cx, cy in app.knob_centers]
        self.assertEqual(len(set(round(y, 3) for y in ys)), 1)
        self.assertEqual(len(set(xs)), 4)
        self.assertGreater(min(xs) - app.knob_r, sx + sw)
        # every button lies inside the panel
        for b in app.button_defs:
            self.assertGreaterEqual(b["x"], 0); self.assertGreaterEqual(b["y"], 0)
            self.assertLessEqual(b["x"] + b["w"], app.design_w)
            self.assertLessEqual(b["y"] + b["h"], app.design_h)
        # no control overlaps the screen area
        for b in app.button_defs:
            x, y, w, h = b["x"], b["y"], b["w"], b["h"]
            self.assertFalse(x < sx + sw and x + w > sx and y < sy + sh and y + h > sy,
                             "button %s overlaps screen" % b["name"])

    def test_apply_state_dump(self):
        app = make_app()
        m.App._build_model(app)
        m.App._apply_state_dump(app, "L 40 4\nL 90 3\nP 14 0 0 0\nP 15 19 0 0\n")
        self.assertEqual(app.button_leds.get("SIXTEEN-LEVELS"), 4)
        self.assertEqual(app.pad_colors.get(14), (0, 0, 0))
        self.assertEqual(app.pad_colors.get(15), (38, 0, 0))
        self.assertIn(("bank", 1), app._logs)
        self.assertIn("save_pads", app._logs)
        self.assertIn("layout_pads", app._logs)
        self.assertIn("save_leds", app._logs)
        self.assertIn("layout_leds", app._logs)

    def test_apply_state_dump_invalid_lines_ignored(self):
        app = make_app()
        m.App._build_model(app)
        m.App._apply_state_dump(app, "garbage\nL x y\nP 99 1 2 3\nL 40 3\n")
        self.assertEqual(app.button_leds.get("SIXTEEN-LEVELS"), 3)

    def test_config_roundtrip(self):
        old = m.CONFIG_PATH
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.unlink(path)
        try:
            m.CONFIG_PATH = path
            self.assertEqual(m.load_config(), {})
            m.save_config({"host": "mpc.local", "skin": "blue", "layout": "wide"})
            self.assertEqual(m.load_config()["host"], "mpc.local")
            self.assertEqual(m.load_config()["skin"], "blue")
        finally:
            m.CONFIG_PATH = old
            try: os.unlink(path)
            except OSError: pass

    def test_hask_no_legacy_brand_in_sources(self):
        # Guard against accidental re-branding / personal data in public files.
        bad = ["HAKAI", "Hakai", "morgandiogohunter", "192.168.1."]
        files = []
        for base in ("", "previews"):
            for name in os.listdir(os.path.join(ROOT, base)):
                p = os.path.join(ROOT, base, name)
                if os.path.isfile(p):
                    files.append(p)
        for p in files:
            if os.path.basename(p) in ("LICENSE", "README.md", "THIRD_PARTY.txt"):
                continue  # reviewed docs may describe removed names
            try:
                with open(p, "rb") as _f:
                    txt = _f.read().decode("utf-8", "ignore")
            except OSError:
                continue
            for s in bad:
                self.assertNotIn(s, txt, "%s in %s" % (s, os.path.basename(p)))


if __name__ == "__main__":
    unittest.main()
