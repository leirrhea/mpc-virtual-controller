"""Offline checks for the MPC Live III and Force models (layouts in devices/<model>/)."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import mpc_virtual_controller as m  # noqa: E402


def load_profile(model):
    names = {}
    with open(os.path.join(ROOT, "devices", model, "buttons.conf"), encoding="ascii") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                k, v = line.split("=", 1)
                names[k] = v.split()
    return names


def build(model):
    app = object.__new__(m.App)
    app.model = model
    app.layout_mode = "square"
    app.profile_path = None
    app.knob_names, app.touch_names = dict(m.KNOB_NAMES), dict(m.TOUCH_NAMES)
    app._build_model()
    return app


class DeviceModelTests(unittest.TestCase):
    EXPECT = {"live3": (60, 16, 4), "force": (60, 64, 8)}

    def test_counts(self):
        for model, (nb, np_, nk) in self.EXPECT.items():
            app = build(model)
            self.assertEqual((len(app.button_defs), len(app.pads), len(app.knob_centers)), (nb, np_, nk), model)
            self.assertEqual(len(app._knob_angles), nk)

    def test_every_control_is_in_the_profile(self):
        for model in self.EXPECT:
            prof = load_profile(model)
            app = build(model)
            for b in app.button_defs:
                self.assertIn(b["name"], prof, "%s %s" % (model, b["name"]))
            for p in app.pads:
                self.assertEqual(prof[p["name"]][1], "10", "%s %s" % (model, p["name"]))
            for i in range(len(app.knob_centers)):
                self.assertTrue(prof[app.knob_names[i]][0].startswith("cc"))
                self.assertEqual(prof[app.touch_names[i]][1], "1")
            self.assertEqual(prof["WHEEL"], ["cc100", "1"])

    def test_notes_match_hardware_captures(self):
        # captured by hand on the devices before Akai's SDK maps were published
        live3 = load_profile("live3")
        for name, note in (("SET", 10), ("EDIT", 12), ("MIXER", 33), ("SHIFT", 49), ("SAVE", 50), ("MAIN", 52),
                           ("REC", 73), ("OVERDUB", 80), ("PLAY", 82), ("SEQ1", 92), ("SEQ16", 107),
                           ("ARRANGE", 112), ("NOTE", 114), ("COPY", 122), ("MENU", 123), ("PAD1", 37),
                           ("PAD4", 82), ("QLINK1", 84)):
            self.assertEqual(int(live3[name][0]), note, name)
        force = load_profile("force")
        for name, note in (("KNOBS", 1), ("MENU", 2), ("MATRIX", 3), ("NOTE", 4), ("CLIP", 9), ("MIXER", 11),
                           ("SAVE", 36), ("EDIT", 37), ("UP", 112), ("RIGHT", 115), ("LAUNCH", 116),
                           ("MUTE", 91), ("ARM", 93), ("COPY", 122)):
            self.assertEqual(int(force[name][0]), note, name)
        # pads: top row 54..61, bottom-right 117 (Force capture), PAD1 = bottom-left
        self.assertEqual(force["PAD57"], ["54", "10"])
        self.assertEqual(force["PAD8"], ["117", "10"])

    def test_hit_test(self):
        app = build("live3")
        x, y, w, h = app.button_rects["PLAY"]
        self.assertEqual(app._hit_test(x + w / 2, y + h / 2)[1]["name"], "PLAY")
        x, y, w, h = app.button_rects["PAD1"]
        self.assertEqual(app._hit_test(x + w / 2, y + h / 2)[1]["num"], 1)
        sx, sy, sw, sh = app.screen_rect
        self.assertEqual(app._hit_test(sx + 5, sy + 5)[0], "screen")
        self.assertAlmostEqual(sw / sh, 1280 / 800, places=2)
        cx, cy = app.knob_centers[0]
        self.assertEqual(app._hit_test(cx, cy), ("knob", 0))
        f = build("force")
        self.assertAlmostEqual(f.screen_rect[2] / f.screen_rect[3], 1280 / 800, places=1)
        x, y, w, h = f.button_rects["PAD64"]
        self.assertLess(y, f.button_rects["PAD1"][1])        # pad 64 is in the top row

    def test_physical_input_mapping(self):
        app = object.__new__(m.App)
        app.model = "live3"
        app.layout_mode = "square"
        app.profile_path = os.path.join(ROOT, "devices", "live3", "buttons.conf")
        app.knob_names, app.touch_names = dict(m.KNOB_NAMES), dict(m.TOUCH_NAMES)
        app._scale = 0          # no canvas: drawing is skipped
        app._build_model()
        app._dial_angle = 0.0
        app._apply_input([[0x90, 82, 127], [0x99, 37, 100]])        # PLAY down, PAD1 hit (channel 10)
        self.assertEqual(app.phys_down, {"PLAY", "PAD1"})
        self.assertTrue(app.press_marks["PLAY"][0] and app.press_marks["PAD1"][0])
        app._apply_input([[0x80, 82, 0], [0x99, 37, 0]])            # both released (note off / velocity 0)
        self.assertEqual(app.phys_down, set())
        self.assertFalse(app.press_marks["PLAY"][0])                # released: ripple
        img, margin = m.press_mark_image(60, 30, False, 0.1)
        self.assertIsNotNone(img)
        self.assertEqual(img.size, (60 + 2 * margin, 30 + 2 * margin))
        self.assertIsNone(m.press_mark_image(60, 30, False, 1.0)[0])   # ripple finished
        app._apply_input([[0xB0, 16, 2], [0xB0, 100, 0x7F]])         # QLINK1 +2, wheel -1
        self.assertEqual(app._knob_angles[0], 10.0)
        self.assertEqual(app._dial_angle, 348.0)

    def test_nothing_overlaps(self):
        for model in self.EXPECT:
            app = build(model)
            rects = [(b["name"], (b["x"], b["y"], b["w"], b["h"])) for b in app.button_defs]
            rects += [(p["name"], p["rect"]) for p in app.pads]
            for i, (na, a) in enumerate(rects):
                for nb, b in rects[i + 1:]:
                    overlap = (a[0] < b[0] + b[2] - 0.5 and b[0] < a[0] + a[2] - 0.5 and
                               a[1] < b[1] + b[3] - 0.5 and b[1] < a[1] + a[3] - 0.5)
                    self.assertFalse(overlap, "%s: %s overlaps %s" % (model, na, nb))


if __name__ == "__main__":
    unittest.main()
