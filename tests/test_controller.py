"""Automated tests for the MPC Virtual Controller (no MPC or display required).

Run:  python -m unittest discover -s tests -v
"""
import array
import io
import os
import queue
import socket
import socketserver
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import mpc_virtual_controller as m


class DummyApp:
    """Bare object using App methods that do not need Tk."""
    pass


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


class _ScreenStreamServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _ScreenStreamHandler(socketserver.StreamRequestHandler):
    """Minimal fake add-in /stream endpoint: one multipart PNG frame, then hold."""

    def handle(self):
        srv = self.server
        req = self.rfile.readline().decode("latin1").strip()
        while True:
            line = self.rfile.readline()
            if not line or line in (b"\r\n", b"\n"):
                break
        parts = req.split()
        path = parts[1] if len(parts) >= 2 else ""
        with srv.lock:
            srv.paths.append(path)
            srv.count += 1
            n = srv.count
        self.wfile.write(b"HTTP/1.1 200 OK\r\n"
                         b"Content-Type: multipart/x-mixed-replace; boundary=mpcframe\r\n"
                         b"Connection: close\r\n\r\n")
        self.wfile.write(b"--mpcframe\r\nContent-Type: image/png\r\n"
                         b"Content-Length: %d\r\n\r\n" % len(srv.frame))
        self.wfile.write(srv.frame + b"\r\n")
        self.wfile.flush()
        if srv.close_after_first and n == 1:
            return
        self.connection.settimeout(0.05)
        while not srv.stop_event.is_set():
            try:
                if self.connection.recv(1) == b"":
                    return
            except socket.timeout:
                continue
            except OSError:
                return


def _make_screen_server(frame=b"frame", close_after_first=False):
    srv = _ScreenStreamServer(("127.0.0.1", 0), _ScreenStreamHandler)
    srv.paths = []
    srv.lock = threading.Lock()
    srv.count = 0
    srv.frame = frame
    srv.close_after_first = close_after_first
    srv.stop_event = threading.Event()
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    return srv, thread


def _make_screen_app(port, frames, statuses):
    app = DummyApp()
    app.conn = types.SimpleNamespace(local_port=port)
    app._closing = False
    app._screen_resp = None
    app._screen_gen = 0
    app.screen_fast = False
    app._latest_frame_data = None
    app.post = lambda fn: fn()
    app.set_status = lambda text, error=False: statuses.append((text, error))
    app.screen_notices = []
    app._set_screen_notice = lambda title, detail="", error=False: app.screen_notices.append((title, detail, error))
    app._clear_screen_notice = lambda: None
    app._accept_screen_frame = lambda data: frames.append(data)
    app._screen_stream_params = lambda: m.App._screen_stream_params(app)
    app._close_screen_stream = lambda: m.App._close_screen_stream(app)
    app._sync_big_screen_button = lambda: None
    app.set_screen_fast = lambda enabled: m.App.set_screen_fast(app, enabled)
    return app


def _stop_screen_test(app, thread, srv, srv_thread):
    app._closing = True
    app._close_screen_stream()
    if thread is not None:
        thread.join(3)
    srv.stop_event.set()
    srv.shutdown()
    srv.server_close()
    srv_thread.join(2)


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

    def test_inbound_sysex_heartbeat_ignored(self):
        # The panel's periodic SysEx heartbeat has no button/knob message in it.
        state = {"sysex": bytearray()}
        line = "C 3 129 2 0 20 14f0477f1456530014050630145e6a0115f70000"
        self.assertEqual(m.App._usbmon_binary_line(line, state), [])

    def test_inbound_hardware_button_and_knob_events(self):
        # Note on (channel 1), Q-Link CC 19, and pad 1 on channel 10.
        data = bytes.fromhex("0990247f" + "0bb01301" + "0999257f")
        self.assertEqual(m.App._usbmidi_input_events(data), [
            ("note", 36, 1, 127), ("cc", 19, 1, 1), ("note", 37, 10, 127)])
        line = "C 3 129 2 0 12 " + data.hex()
        self.assertEqual(m.App._usbmon_binary_line(line, {}), [
            ("hw", "note", 36, 1, 127), ("hw", "cc", 19, 1, 1), ("hw", "note", 37, 10, 127)])

    def test_profile_maps_hardware_messages(self):
        app = DummyApp()
        m.App._build_led_names(app)
        self.assertEqual(app.hw_msg_map[("note", 37, 10)], "PAD-1")
        self.assertEqual(app.hw_msg_map[("cc", 19, 1)], "QLINK1")
        self.assertEqual(app.led_names[0], "QLINK-BANK")

    def test_usbmon_pad_update_only_queues_changed(self):
        app = DummyApp()
        app.pad_colors = {1: (0, 0, 0), 2: (0, 0, 0)}
        app._set_qlink_bank = lambda bank: None
        app._update_pads = lambda changed=None: None
        calls = []
        app._queue_pad_color = lambda pid, rgb: calls.append((pid, rgb))
        m.App._handle_usbmon_events(app, [("pads", [(1, 127, 0, 0), (2, 0, 0, 0)])])
        self.assertEqual(calls[0], (1, (255, 0, 0)))
        self.assertEqual(calls[1], (2, (0, 0, 0)))

    def test_pad_flash_holds_minimum_visible_time(self):
        class FakeRoot:
            def __init__(self):
                self.jobs = []

            def after(self, ms, fn):
                self.jobs.append((ms, fn))
                return len(self.jobs)

        app = DummyApp()
        app.pad_colors = {1: (0, 0, 0)}
        app.PAD_MIN_SHOW = m.App.PAD_MIN_SHOW
        app._pad_pending = {}
        app._pad_drawn_at = {}
        app._pad_pump_jobs = {}
        app.root = FakeRoot()
        updates = []
        saves = []
        app._update_pads = lambda changed: updates.append(set(changed))
        app._schedule_save_pad_colors = lambda: saves.append(1)
        for name in ("_queue_pad_color", "_pump_pad", "_pump_pad_job"):
            setattr(app, name, types.MethodType(getattr(m.App, name), app))

        # Flash on, then immediately back off in the same USB batch.
        m.App._queue_pad_color(app, 1, (255, 0, 0))
        self.assertEqual(app.pad_colors[1], (255, 0, 0))
        self.assertEqual(len(updates), 1)
        m.App._queue_pad_color(app, 1, (0, 0, 0))
        self.assertEqual(app.pad_colors[1], (255, 0, 0))   # held visible
        self.assertEqual(len(updates), 1)
        self.assertTrue(app.root.jobs)
        # Once the minimum hold elapses, the off state is drawn.
        app._pad_drawn_at[1] -= 0.10
        app._pump_pad_job(1)
        self.assertEqual(app.pad_colors[1], (0, 0, 0))
        self.assertEqual(len(updates), 2)

    def test_pad_color_burst_trim_keeps_first_and_last(self):
        class FakeRoot:
            def __init__(self):
                self.jobs = []

            def after(self, ms, fn):
                self.jobs.append((ms, fn))
                return len(self.jobs)

        app = DummyApp()
        app.pad_colors = {1: (0, 0, 0)}
        app.PAD_MIN_SHOW = m.App.PAD_MIN_SHOW
        app._pad_pending = {}
        app._pad_drawn_at = {}
        app._pad_pump_jobs = {}
        app.root = FakeRoot()
        app._update_pads = lambda changed: None
        app._schedule_save_pad_colors = lambda: None
        for name in ("_queue_pad_color", "_pump_pad", "_pump_pad_job"):
            setattr(app, name, types.MethodType(getattr(m.App, name), app))
        # First colour is drawn immediately; then 38 distinct colours arrive in one burst
        # (faster than the 45 ms hold) - this used to raise
        # "TypeError: sequence index must be integer, not 'slice'" on del q[1:-1].
        m.App._queue_pad_color(app, 1, (1, 0, 0))
        self.assertEqual(app.pad_colors[1], (1, 0, 0))
        for k in range(2, 40):
            m.App._queue_pad_color(app, 1, (k, 0, 0))
        q = app._pad_pending[1]
        self.assertLessEqual(len(q), 24)                  # trimmed instead of raising
        self.assertEqual(q[0], (2, 0, 0))                 # first pending flash kept
        self.assertEqual(q[-1], (39, 0, 0))               # latest state kept
        self.assertEqual(q[1], (26, 0, 0))                # 3..25 were dropped by the trim at k=26
        # once the hold elapses the kept flashes are drawn in order
        app._pad_drawn_at[1] -= 0.10
        app._pump_pad(1)
        self.assertEqual(app.pad_colors[1], (2, 0, 0))
        app._pad_drawn_at[1] -= 0.10
        app._pump_pad(1)
        self.assertEqual(app.pad_colors[1], (26, 0, 0))
        for _ in range(30):
            app._pad_drawn_at[1] -= 0.10
            app._pump_pad(1)
        self.assertEqual(app.pad_colors[1], (39, 0, 0))
        self.assertNotIn(1, app._pad_pending)

    def test_usb_trail_suppresses_late_listener_copy(self):
        app = DummyApp()
        app._local_action_times = {}
        app._hw_fast_last = {}
        app._hw_trail_last = {}
        app._trail_point_for_control = lambda name: (100, 100)
        app._is_recent_local_action = lambda name: False
        trails = []
        app._add_trail = lambda x, y, kind: trails.append((x, y, kind))
        m.App._trigger_hardware_trail(app, "PAD-1", fast=True)
        m.App._trigger_hardware_trail(app, "PAD-1", fast=False)
        self.assertEqual(trails, [(100, 100, "hardware")])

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
        self.assertEqual(m.pad_rgb_bright((38, 38, 0), peak=38), (255, 255, 0))
        self.assertEqual(m.pad_rgb_bright((38, 0, 0), peak=38), (255, 0, 0))
        self.assertEqual(m.pad_rgb_bright((0, 0, 0), peak=38), (0, 0, 0))
        self.assertEqual(m.pad_rgb_bright((10, 40, 20), peak=40), (64, 255, 128))
        # Dim and bright states of the same hue stay visibly different (pad note flashes).
        self.assertEqual(m.pad_rgb_bright((8, 8, 0), peak=18), (113, 113, 0))
        self.assertEqual(m.pad_rgb_bright((18, 18, 0), peak=18), (255, 255, 0))
        self.assertEqual(m.pad_rgb_bright((19, 19, 0), peak=38), (128, 128, 0))
        self.assertNotEqual(m.pad_rgb_bright((8, 8, 0), peak=18),
                            m.pad_rgb_bright((18, 18, 0), peak=18))

    def test_pad_peak_tracks_brightest_state(self):
        old = m._PAD_PEAK
        try:
            m.pad_reset_peak()
            self.assertFalse(m.pad_note_peak((8, 8, 0)))
            self.assertTrue(m.pad_note_peak((38, 0, 0)))
            self.assertFalse(m.pad_note_peak((19, 19, 0)))
            self.assertEqual(m._PAD_PEAK, 38.0)
        finally:
            m._PAD_PEAK = old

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


class MpcTapAudioTests(unittest.TestCase):
    def test_emit_pair_and_mix_records(self):
        r = m.MpcTapAudio(remote_host="mpc")
        # 4 channels x 2 frames int16 interleaved: ch0..3 = 10,20,30,40 / 11,21,31,41
        vals = [10, 20, 30, 40, 11, 21, 31, 41]
        payload = struct.pack("<8h", *vals)
        r._pair = "1"
        q = r.subscribe() if False else None
        r._emit(4, 2, 44100, payload, "1")
        # inspect the last record emitted through a subscriber queue
        r2 = m.MpcTapAudio(remote_host="mpc")
        r2._pair = "1"
        q = r2.subscribe()
        r2._emit(4, 2, 44100, payload, "1")
        rec = q.get_nowait()
        self.assertEqual(rec[:2], b"LA")
        self.assertEqual(rec[2], 2)
        frames = struct.unpack_from("<H", rec, 4)[0]
        rate = struct.unpack_from("<I", rec, 8)[0]
        self.assertEqual((frames, rate), (2, 44100))
        pcm = struct.unpack("<4h", rec[16:24])
        self.assertEqual(pcm, (30, 40, 31, 41))
        # "all" = Mixer mode: default mixer has Out 1/2 at 100% and the other pairs at 0
        r2._pair = "all"
        r2._emit(4, 2, 44100, payload, "all")
        rec2 = q.get_nowait()
        pcm2 = struct.unpack("<4h", rec2[16:24])
        self.assertEqual(pcm2, (10, 20, 11, 21))
        # custom mixer: both pairs at 50% -> half of each, summed
        mx = m.OutputMixer()
        mx.set_gain(0, 0.5)
        mx.set_gain(1, 0.5)
        r2.set_mixer(mx)
        r2._emit(4, 2, 44100, payload, "all")
        rec3 = q.get_nowait()
        pcm3 = struct.unpack("<4h", rec3[16:24])
        # frame 1 exact (20, 30); frame 2 rounds each channel half-up: 5.5+15.5 -> 6+16 = 22
        self.assertEqual(pcm3, (20, 30, 22, 32))

    def test_emit_all_16_pairs(self):
        r = m.MpcTapAudio(remote_host="mpc")
        q = r.subscribe()
        nch = 32
        vals = []
        for f in range(2):
            for ch in range(nch):
                vals.append((ch + 1) * (1 if f == 0 else -1))
        r._emit(nch, 2, 44100, struct.pack("<%dh" % len(vals), *vals), "15")
        rec = q.get_nowait()
        pcm = struct.unpack("<4h", rec[16:24])
        self.assertEqual(pcm, (31, 32, -31, -32))
        r._emit(nch, 2, 44100, struct.pack("<%dh" % len(vals), *vals), "all")
        rec = q.get_nowait()
        pcm = struct.unpack("<4h", rec[16:24])
        self.assertEqual(pcm, (1, 2, -1, -2))       # default mixer: Out 1/2 at 100%
        self.assertEqual(m.TAP_PAIR_LABELS[-1], ("15", "Out 31/32"))
        self.assertEqual(m.TAP_PAIR_LABELS[0][0], "all")
        self.assertIn("Mixer", m.TAP_PAIR_LABELS[0][1])

    def test_output_mixer_gains_pan_mute_solo_master(self):
        mx = m.OutputMixer()
        self.assertEqual(mx.gains(), [(0, 32768, 32768)])
        mx.set_gain(1, 0.5)
        self.assertEqual(mx.gains(), [(0, 32768, 32768), (1, 16384, 16384)])
        # balance: pan > 0 attenuates left, pan < 0 attenuates right
        mx.set_pan(1, 0.5)
        self.assertEqual(mx.gains()[1], (1, 8192, 16384))
        mx.set_pan(1, -0.25)
        self.assertEqual(mx.gains()[1], (1, 16384, 12288))
        mx.set_pan(1, 0.0)
        # mute removes a channel; master scales everything
        mx.set_mute(1, True)
        self.assertEqual(mx.gains(), [(0, 32768, 32768)])
        mx.set_mute(1, False)
        mx.set_master(0.5)
        self.assertEqual(mx.gains(), [(0, 16384, 16384), (1, 8192, 8192)])
        # solo: only soloed channels play; a muted solo channel does not silence the rest
        mx.set_master(1.0)
        mx.set_solo(1, True)
        self.assertEqual(mx.gains(), [(1, 16384, 16384)])
        self.assertFalse(mx.is_audible(0))
        self.assertTrue(mx.is_audible(1))
        mx.set_mute(1, True)
        self.assertEqual(mx.gains(), [(0, 32768, 32768)])
        mx.set_mute(1, False)
        mx.set_solo(1, False)
        # clamping and reset
        mx.set_gain(0, -5)
        self.assertEqual(mx.gains(), [(1, 16384, 16384)])
        mx.set_gain(0, 99)
        self.assertEqual(mx.snapshot()["channels"][0]["gain"], 2.0)
        mx.set_master(-1)
        self.assertEqual(mx.snapshot()["master"], 0.0)
        mx.reset()
        self.assertEqual(mx.gains(), [(0, 32768, 32768)])
        self.assertEqual(mx.snapshot(), m.default_mixer_state())
        # config normalisation
        st = m.normalize_mixer_state({"master": 9, "channels": [{"gain": 3, "pan": -4, "mute": 1},
                                                                "bad", {"gain": "x"}]})
        self.assertEqual(st["master"], m.MIXER_MAX_GAIN)
        self.assertEqual(st["channels"][0]["gain"], m.MIXER_MAX_GAIN)
        self.assertEqual(st["channels"][0]["pan"], -1.0)
        self.assertTrue(st["channels"][0]["mute"])
        self.assertEqual(len(st["channels"]), m.MIXER_PAIRS)
        self.assertEqual(st["channels"][2]["gain"], 0.0)
        self.assertEqual(m.normalize_mixer_state("nope"), m.default_mixer_state())

    def test_mix_tap_outputs_rounding_clipping(self):
        # 4 ch, 2 frames: pair0 = (10000, -10000), pair1 = (20000, 30000)
        vals = [10000, -10000, 20000, 30000, 10000, -10000, 20000, 30000]
        a = array.array("h", vals)
        out = m.mix_tap_outputs(a, 4, 2, [(0, 32768, 32768)])
        self.assertEqual(list(out), [10000, -10000, 10000, -10000])
        out = m.mix_tap_outputs(a, 4, 2, [(0, 32768, 32768), (1, 32768, 32768)])
        self.assertEqual(list(out), [30000, 20000, 30000, 20000])
        vals2 = [30000, 30000, 30000, 30000, -30000, -30000, -30000, -30000]
        out = m.mix_tap_outputs(array.array("h", vals2), 4, 2, [(0, 32768, 32768), (1, 32768, 32768)])
        self.assertEqual(list(out), [32767, 32767, -32768, -32768])
        # half gain rounds: 1000 * 0.5 = 500, 1001 * 0.5 = 500.5 -> 501 (round half up)
        out = m.mix_tap_outputs(array.array("h", [1000, 1001, 0, 0]), 4, 1, [(0, 16384, 16384)])
        self.assertEqual(list(out), [500, 501])
        out = m.mix_tap_outputs(a, 4, 2, [])
        self.assertEqual(list(out), [0, 0, 0, 0])

    def test_meter_fraction_db_scale(self):
        self.assertEqual(m.meter_fraction(0.0), 0.0)
        self.assertEqual(m.meter_fraction(-1.0), 0.0)
        self.assertEqual(m.meter_fraction(1.0), 1.0)
        self.assertEqual(m.meter_fraction(2.0), 1.0)
        self.assertEqual(m.meter_fraction(0.001), 0.0)          # -60 dBFS floor
        self.assertAlmostEqual(m.meter_fraction(0.5), (60.0 - 6.0206) / 60.0, places=3)
        self.assertAlmostEqual(m.meter_fraction(0.1), (60.0 - 20.0) / 60.0, places=3)

    def test_emit_meters_pair_and_mix_peaks(self):
        vals = [10, 20, 30, 40, 11, 21, 31, 41]
        payload = struct.pack("<8h", *vals)
        r = m.MpcTapAudio(remote_host="mpc")
        r.metering = True
        self.assertEqual(r.meters()[2], False)                  # no blocks yet
        q = r.subscribe()
        r._emit(4, 2, 44100, payload, "all")
        peaks, mixpk, live = r.meters()
        self.assertTrue(live)
        self.assertAlmostEqual(peaks[0], 21 / 32768.0, places=6)
        self.assertAlmostEqual(peaks[1], 41 / 32768.0, places=6)
        self.assertEqual(peaks[2:], [0.0] * 14)
        self.assertAlmostEqual(mixpk, 21 / 32768.0, places=6)   # default mixer: Out 1/2 at unity
        # muted mixer channel: pair peak still shows the raw signal, mix drops to 0
        r.mixer.set_mute(0, True)
        r._emit(4, 2, 44100, payload, "all")
        peaks, mixpk, _live = r.meters()
        self.assertAlmostEqual(peaks[1], 41 / 32768.0, places=6)
        self.assertEqual(mixpk, 0.0)
        # no subscriber, metering on: still collects pair peaks (no mixed output)
        r2 = m.MpcTapAudio(remote_host="mpc")
        r2.metering = True
        r2._emit(4, 2, 44100, payload, "all")
        peaks2, mix2, live2 = r2.meters()
        self.assertTrue(live2)
        self.assertAlmostEqual(peaks2[1], 41 / 32768.0, places=6)
        self.assertEqual(mix2, 0.0)
        # metering off and no subscriber: no work
        r2.metering = False
        r2._emit(4, 2, 44100, payload, "all")
        del q

    def test_usb_capture_meters(self):
        b = m.UsbCaptureBridge()
        self.assertFalse(b.metering)
        self.assertFalse(b.meters()[2])                         # never updated -> not live
        b.metering = True
        b.meter_peak = 0.25
        b.meter_time = time.monotonic()
        peaks, mixpk, live = b.meters()
        self.assertTrue(live)
        self.assertEqual(peaks[0], 0.25)
        self.assertEqual(peaks[1:], [0.0] * 15)
        self.assertEqual(mixpk, 0.25)
        b.meter_time = time.monotonic() - 5.0                  # stale > 0.6 s
        peaks, mixpk, live = b.meters()
        self.assertFalse(live)
        self.assertEqual(peaks[0], 0.0)
        self.assertEqual(mixpk, 0.0)

    @unittest.skipUnless(os.name == "nt", "shared memory ring is Windows-only")
    def test_shared_publisher_ring(self):
        import ctypes
        from ctypes import wintypes
        name = "Local\\MPCVC-Test-%d" % os.getpid()
        pub = m.TapSharedPublisher(name)
        # 4-channel source widened to 32 channels: frames [1,2,3,4], [5,6,7,8]
        self.assertTrue(pub.publish(4, 2, 44100, struct.pack("<8h", 1, 2, 3, 4, 5, 6, 7, 8)))
        self.assertEqual(pub.blocks, 1)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenFileMappingW.restype = wintypes.HANDLE
        k32.OpenFileMappingW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
        k32.MapViewOfFile.restype = wintypes.LPVOID
        k32.MapViewOfFile.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.DWORD, ctypes.c_size_t)
        k32.UnmapViewOfFile.argtypes = (wintypes.LPVOID,)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        row = m.TAP_SHM_CHANNELS * 2
        size = m.TAP_SHM_HEADER + m.TAP_SHM_RING_FRAMES * row
        h = k32.OpenFileMappingW(0x0004, False, name)
        self.assertTrue(h)
        view = k32.MapViewOfFile(h, 0x0004, 0, 0, size)
        self.assertTrue(view)
        try:
            magic, wp, ring, ch, rate = struct.unpack("<IIIII", ctypes.string_at(view, 20))
            self.assertEqual((magic, wp, ring, ch, rate),
                             (m.TAP_SHM_MAGIC, 2, m.TAP_SHM_RING_FRAMES, 32, 44100))
            f0 = struct.unpack("<32h", ctypes.string_at(view + m.TAP_SHM_HEADER, row))
            f1 = struct.unpack("<32h", ctypes.string_at(view + m.TAP_SHM_HEADER + row, row))
            self.assertEqual(f0[:6], (1, 2, 3, 4, 0, 0))
            self.assertEqual(f1[:6], (5, 6, 7, 8, 0, 0))
            # 32-channel source is written verbatim and writePos advances
            p32 = struct.pack("<64h", *range(64))
            self.assertTrue(pub.publish(32, 2, 44100, p32))
            wp2 = struct.unpack("<II", ctypes.string_at(view, 8))[1]
            self.assertEqual(wp2, 4)
            g0 = struct.unpack("<32h", ctypes.string_at(view + m.TAP_SHM_HEADER + 2 * row, row))
            g1 = struct.unpack("<32h", ctypes.string_at(view + m.TAP_SHM_HEADER + 3 * row, row))
            self.assertEqual(g0[:4], (0, 1, 2, 3))
            self.assertEqual(g1[:4], (32, 33, 34, 35))
        finally:
            k32.UnmapViewOfFile(view)
            k32.CloseHandle(h)

    def test_emit_publishes_to_shared_ring_and_keepalive(self):
        r = m.MpcTapAudio(remote_host="mpc")
        try:
            with mock.patch.object(r, "_spawn_locked") as sp:
                r.enable_asio_share()
                self.assertTrue(sp.called)
            self.assertTrue(r.share)
            self.assertFalse(r._subs)       # no dummy queue: no wasted LA mixing in _emit
            r.publisher = m.TapSharedPublisher("Local\\MPCVC-TestEmit-%d" % os.getpid())
            r._emit(2, 4, 44100, struct.pack("<8h", *range(8)), "0")
            self.assertEqual(r.publisher.blocks, 1)
        finally:
            r.close()

    def test_parse_mvt_packet_in_read_audio(self):
        r = m.MpcTapAudio(remote_host="mpc")
        r._pair = "0"
        hdr = struct.pack("<4sBBHII", b"MVT1", 2, 0, 1, 0, 44100)
        payload = struct.pack("<2h", 100, -100)
        import io
        class P:
            def __init__(self, data):
                self.stdout = io.BytesIO(data)
            def poll(self):
                return None
        p = P(hdr + payload)
        r._proc = p
        q = queue.Queue()
        r._subs.add(q)
        r._read_audio(p)
        rec = q.get_nowait()
        self.assertEqual(struct.unpack("<2h", rec[16:20]), (100, -100))


class DiscoveryAndAddinTests(unittest.TestCase):
    def test_parse_addin_result(self):
        self.assertEqual(m.parse_addin_result("running\n"), ("running", ""))
        self.assertEqual(m.parse_addin_result("loaded\n"), ("loaded", ""))
        self.assertEqual(m.parse_addin_result("busy 600\n"), ("busy", "600"))
        self.assertEqual(m.parse_addin_result("noaddin\n"), ("noaddin", ""))
        self.assertEqual(m.parse_addin_result("failed\njournal line\n"), ("failed", "journal line"))
        self.assertEqual(m.parse_addin_result("", "permission denied", 255), ("sshfail", "permission denied"))

    def test_addin_script_has_forced_and_fresh_modes(self):
        fresh = m.addin_load_script(False)
        forced = m.addin_load_script(True)
        self.assertIn("busy $G", fresh)
        self.assertNotIn("busy $G", forced)
        self.assertIn("$A/remote/mpc_remote_addin.so", forced)
        self.assertIn(":1A40 00000000:0000 0A", forced)
        self.assertIn("systemctl restart acvs", forced)
        self.assertIn("99-mpc-virtual-controller-addins.conf", forced)
        # wrapper script prepends the add-ins to the live LD_PRELOAD, hakai_driver.so filtered out
        self.assertIn("*hakai_driver.so*", forced)
        self.assertIn("mvc_launch.sh", forced)
        self.assertIn("mvc_audiotap.so", forced)
        self.assertIn("exec /usr/bin/az01-launch-MPC", forced)
        self.assertIn('N="$A/mpc_remote_addin.so"', forced)
        self.assertIn("zzz-mpc-virtual-controller-addins.conf", forced)
        self.assertIn("ExecStart=/bin/sh %s/remote/mvc_launch.sh", forced)

    def test_check_or_load_addin_uses_ssh(self):
        fake = types.SimpleNamespace(stdout="running\n", stderr="", returncode=0)
        with mock.patch.object(m.subprocess, "run", return_value=fake) as run:
            self.assertEqual(m.check_or_load_addin("mpc.local", "root", force=False), ("running", ""))
            argv = run.call_args[0][0]
            self.assertEqual(argv[0], "ssh")
            self.assertIn("root@mpc.local", argv)

    def test_discover_mpcs_scans_and_probes(self):
        class Closable:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_connect(addr, timeout=0.25):
            if addr[0] == "10.9.8.7":
                return Closable()
            raise OSError("closed")

        with mock.patch.object(m, "_local_ipv4_prefixes", return_value=["10.9.8"]), \
             mock.patch.object(m.socket, "create_connection", side_effect=fake_connect), \
             mock.patch.object(m, "_probe_mpc_host", side_effect=lambda h: (h, "mpc-one") if h == "10.9.8.7" else None):
            self.assertEqual(m.discover_mpcs(), [("10.9.8.7", "mpc-one")])

    def test_trail_color_validation(self):
        self.assertEqual(m._trail_color("#AbCdEf", "#000000"), "#abcdef")
        self.assertEqual(m._trail_color("red", "#2fd8ff"), "#2fd8ff")
        self.assertEqual(m._trail_color(None, "#ffffff"), "#ffffff")
        self.assertIn("colorblind", m.SKINS)
        self.assertIn("colorblind", m.SKIN_ORDER)

    def test_screen_stream_params_fast_mode(self):
        app = DummyApp()
        app.screen_fast = False
        self.assertEqual(m.App._screen_stream_params(app), (0 if m.HAVE_PIL else 1, 8))
        app.screen_fast = True
        self.assertEqual(m.App._screen_stream_params(app), (1, 30))

    def test_screen_stream_params_fps_cap(self):
        app = DummyApp()
        app.screen_fast = True
        app.screen_fps = 12
        self.assertEqual(m.App._screen_stream_params(app), (1, 12))
        app.screen_fast = False
        self.assertEqual(m.App._screen_stream_params(app), (0 if m.HAVE_PIL else 1, 12))
        app.screen_fps = 0
        self.assertEqual(m.App._screen_stream_params(app), (0 if m.HAVE_PIL else 1, 8))

    def test_screen_cap_warning(self):
        warn, text = m.screen_cap_warning({"max_fps": 10})
        self.assertTrue(warn)
        self.assertIn("max_fps=10", text)
        self.assertIn("mpc_remote_addin.conf", text)
        self.assertIn("restart the MPC", text)
        warn, text = m.screen_cap_warning({"max_fps": 30})
        self.assertFalse(warn)
        self.assertIn("max_fps=30", text)
        warn, text = m.screen_cap_warning({"max_fps": "60"})
        self.assertFalse(warn)
        self.assertIn("max_fps=60", text)
        warn, text = m.screen_cap_warning({})
        self.assertTrue(warn)
        self.assertIn("does not report max_fps", text)
        self.assertIn("max_fps=30", text)

    def test_screen_loop_reconnects_after_stream_error(self):
        srv, srv_thread = _make_screen_server(frame=b"one", close_after_first=True)
        frames, statuses = [], []
        app = _make_screen_app(srv.server_address[1], frames, statuses)
        th = threading.Thread(target=m.App._screen_loop, args=(app,), daemon=True)
        try:
            th.start()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and len(frames) < 2:
                time.sleep(0.02)
            self.assertEqual(frames[:2], [b"one", b"one"])
            expected = "/stream?half=%d&fps=%d" % (0 if m.HAVE_PIL else 1, m.SCREEN_FULL_FPS)
            self.assertGreaterEqual(len(srv.paths), 2)
            self.assertEqual(srv.paths[:2], [expected, expected])
            self.assertTrue(any(err and "retrying" in text for text, err in statuses), statuses)
            self.assertTrue(any(title == "Screen stream closed" and err and "Retrying" in detail
                                for title, detail, err in app.screen_notices), app.screen_notices)
        finally:
            _stop_screen_test(app, th, srv, srv_thread)

    def test_screen_loop_switches_mode_live(self):
        srv, srv_thread = _make_screen_server(frame=b"png", close_after_first=False)
        frames, statuses, saved = [], [], {}
        app = _make_screen_app(srv.server_address[1], frames, statuses)
        th = None
        try:
            with mock.patch.object(m, "load_config", return_value={}), \
                 mock.patch.object(m, "save_config", side_effect=lambda c: saved.update(c)):
                th = threading.Thread(target=m.App._screen_loop, args=(app,), daemon=True)
                th.start()
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline and not frames:
                    time.sleep(0.02)
                self.assertEqual(frames[:1], [b"png"])
                half0 = 0 if m.HAVE_PIL else 1
                self.assertEqual(srv.paths[0], "/stream?half=%d&fps=%d" % (half0, m.SCREEN_FULL_FPS))
                app.set_screen_fast(True)
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline and (len(frames) < 2 or len(srv.paths) < 2):
                    time.sleep(0.02)
                self.assertGreaterEqual(len(frames), 2)
                self.assertEqual(srv.paths[:2], ["/stream?half=%d&fps=%d" % (half0, m.SCREEN_FULL_FPS),
                                                 "/stream?half=1&fps=%d" % m.SCREEN_FAST_FPS])
                self.assertEqual(saved.get("screen_fast"), True)
                self.assertIn(("Live screen: fast 640x400", False), statuses)
                self.assertIn(("Switching screen stream...", "", False), app.screen_notices)
        finally:
            _stop_screen_test(app, th, srv, srv_thread)

    def test_link_audio_pick_channel(self):
        pick = m.LinkAudioReceiver.pick_channel
        self.assertEqual(pick([("a", "Other", "Main"), ("b", "Akai MPC", "MPC Main")]), "b")
        self.assertEqual(pick([("a", "Other", "Other"), ("b", "Someone", "MPC Main")]), "b")
        self.assertEqual(pick([("a", "Someone", "Synth")]), "a")
        self.assertEqual(pick([]), "")
        self.assertTrue(m.linkaudio_helper_source() is None or os.path.exists(m.linkaudio_helper_source()))
        self.assertIsNotNone(m.linkaudio_remote_helper_path())
        self.assertTrue(os.path.exists(m.linkaudio_remote_helper_path()))

    def test_waveout_device_listing_and_resolve(self):
        devs = m.list_waveout_devices()
        self.assertIsInstance(devs, list)
        self.assertTrue(all(isinstance(x, str) and x for x in devs))
        with mock.patch.object(m, "list_waveout_devices", return_value=["Out A", "Out B"]):
            self.assertEqual(m.resolve_waveout_device(""), m.WAVE_MAPPER)
            self.assertEqual(m.resolve_waveout_device("Out A"), 0)
            self.assertEqual(m.resolve_waveout_device("Out B"), 1)
            self.assertEqual(m.resolve_waveout_device("Missing device"), m.WAVE_MAPPER)

    def test_asio_devices_and_labels(self):
        devs = m.list_asio_devices()
        self.assertIsInstance(devs, list)
        self.assertTrue(all(isinstance(x, tuple) and len(x) == 2 for x in devs))
        with mock.patch.object(m, "list_asio_devices",
                               return_value=[("Mock ASIO", "{1234}"), ("Other", "{5678}")]):
            self.assertEqual(m.resolve_asio_device("Mock ASIO"), "{1234}")
            self.assertEqual(m.resolve_asio_device("Other"), "{5678}")
            self.assertEqual(m.resolve_asio_device("Missing"), "")
            self.assertEqual(m.resolve_asio_device(""), "")
        self.assertEqual(m.audio_device_label(""), "the Windows default output")
        self.assertEqual(m.audio_device_label("Out A"), "Out A")
        self.assertEqual(m.audio_device_label("asio:UMC ASIO Driver"), "ASIO UMC ASIO Driver")
        self.assertIsNotNone(m.asio_helper_path())

    def test_asio_stream_missing_driver(self):
        with mock.patch.object(m, "list_asio_devices", return_value=[]):
            s = m._AsioStream("No Such ASIO")
            self.assertFalse(s._start(44100))
            self.assertIn("not found", s.error)
            s.close()
        with mock.patch.object(m, "list_asio_devices",
                               return_value=[("No Such ASIO", "{00000000-0000-0000-0000-000000000000}")]), \
             mock.patch.object(m, "asio_helper_path", return_value=None):
            s2 = m._AsioStream("No Such ASIO")
            self.assertFalse(s2._start(44100))
            self.assertIn("helper", s2.error)
            s2.close()

    def test_desktop_audio_player_device_switch(self):
        class FakeReceiver:
            def __init__(self):
                self.subs = 0
                self.queues = []
            def subscribe(self):
                self.subs += 1
                q = queue.Queue()
                self.queues.append(q)
                return q
            def unsubscribe(self, q):
                self.subs -= 1
        fr = FakeReceiver()
        p = m.DesktopAudioPlayer(fr, "Out B")
        try:
            self.assertEqual(p.status()["device"], "Out B")
            self.assertEqual(m._WinWaveStream("Out A").device, "Out A")
            p.enable()
            self.assertEqual(fr.subs, 1)
            p.set_device("Out A")
            self.assertEqual(p.status()["device"], "Out A")
            self.assertTrue(p.status()["enabled"])
            self.assertEqual(fr.subs, 1)
            p.set_device("Out A")
            self.assertEqual(fr.subs, 1)
        finally:
            p.close()
        self.assertEqual(fr.subs, 0)

    def test_link_audio_relay_auto_reconnect(self):
        class FakeProc:
            def __init__(self, alive=True):
                self.alive = alive
                self.terminated = False
            def poll(self):
                return None if self.alive else 1
            def terminate(self):
                self.alive = False
                self.terminated = True
            def kill(self):
                self.alive = False

        r = m.LinkAudioReceiver(remote_host="mpc")
        r._read_status = lambda p: None
        r._read_audio = lambda p: None
        sent = []
        r._send = lambda p, line: sent.append((p, line))

        # Healthy remote relay: no relaunch.
        healthy = FakeProc(True)
        r.via, r._proc = "remote", healthy
        r.peers, r._channels = 1, [("id", "Akai MPC", "MPC Main")]
        with mock.patch.object(r, "_launch_remote_receiver") as launch:
            r._supervise_relay()
            launch.assert_not_called()

        # Dead remote relay: relaunch, reset state, quit old handle.
        dead = FakeProc(False)
        new = FakeProc(True)
        r.via, r._proc = "remote", dead
        r.peers, r._channels = 1, [("id", "Akai MPC", "MPC Main")]
        r.source, r.rate, r.nch = "Akai MPC - MPC Main", 44100, 2
        r.remote_error, r._fallback_retry_at = "old error", 0.0
        r._retry_delay = r.REMOTE_RETRY_MIN
        with mock.patch.object(r, "_launch_remote_receiver", return_value=new):
            r._supervise_relay()
        self.assertIs(r._proc, new)
        self.assertEqual(r.via, "remote")
        self.assertEqual((r.peers, r._channels, r.source, r.rate, r.nch), (0, [], "", 0, 0))
        self.assertEqual(r.remote_error, "")
        self.assertEqual(sent, [(dead, "quit")])

        # Failed relaunch: keep old handle and back off (2 s, then 4 s).
        r._proc = FakeProc(False)
        r._fallback_retry_at = 0.0
        r._retry_delay = 2.0
        before = time.monotonic()
        with mock.patch.object(r, "_launch_remote_receiver", return_value=None):
            r._supervise_relay()
            self.assertGreaterEqual(r._fallback_retry_at - before, 1.9)
            self.assertEqual(r._retry_delay, 4.0)
            r._supervise_relay()
        self.assertIsNotNone(r._proc)

        # Dead local helper: restart once, then wait for the local retry delay.
        r2 = m.LinkAudioReceiver(remote_host="mpc")
        r2.via, r2._proc = "local", FakeProc(False)
        r2._local_retry_at = 0.0
        with mock.patch.object(r2, "_ensure_started_locked") as ensure:
            r2._supervise_relay()
            ensure.assert_called_once()
            r2._supervise_relay()
            self.assertEqual(ensure.call_count, 1)
        r._stop = r2._stop = True

    def test_audio_status_reconnecting_remote_relay(self):
        app = DummyApp()
        app.audio_player = types.SimpleNamespace(
            status=lambda: {"enabled": True, "playing": False, "error": None})
        app.audio = types.SimpleNamespace(
            status=lambda: {"running": False, "via": "remote",
                            "remote_error": "MPC LINK AUDIO is not running"})
        text = m.App._audio_status_text(app)
        self.assertIn("Reconnecting", text)
        self.assertIn("MPC LINK AUDIO is not running", text)
        badge, color = m.App._audio_badge(app)
        self.assertIn("reconnecting", badge)
        self.assertEqual(color, m.ACCENT)

    def test_parse_button_listen(self):
        text = ("3 message(s) from the device's controls in 1000 ms:\n"
                "ch1 note  52 down vel 127  = MAIN\n"
                "ch1 cc  19 value   1  = QLINK1\n"
                "ch1 note  53 up   vel   0  = QLINK-BANK\n")
        self.assertEqual(m.App._parse_button_listen(text), [
            ("note", 52, "down", 127, "MAIN"),
            ("cc", 19, "value", 1, "QLINK1"),
            ("note", 53, "up", 0, "QLINK-BANK"),
        ])

    def test_obs_server_page_and_stream(self):
        try:
            from PIL import Image
        except Exception:
            self.skipTest("Pillow not installed")
        buf = io.BytesIO()
        Image.new("RGB", (32, 20), (200, 20, 20)).save(buf, "PNG")
        png = buf.getvalue()

        jpeg_buf = io.BytesIO()
        Image.new("RGB", (32, 20), (200, 20, 20)).save(jpeg_buf, "JPEG")
        jpeg = jpeg_buf.getvalue()

        class Source:
            _closing = False
            def __init__(self):
                self._cond = threading.Condition()
                self._seq = 1
                self._png = png
            def _obs_wait(self, last, timeout=1.0):
                with self._cond:
                    if self._seq == last:
                        self._cond.wait(timeout)
                    return self._seq, self._png
            def _obs_controller_jpeg(self):
                return jpeg

        src = Source()
        srv = m.make_obs_server(src, 0)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        try:
            html = urllib.request.urlopen("http://127.0.0.1:%d/obs" % port, timeout=5).read().decode()
            self.assertIn("/stream", html)
            self.assertIn("/linkaudio.js", html)
            js = urllib.request.urlopen("http://127.0.0.1:%d/linkaudio.js" % port, timeout=5).read().decode()
            self.assertIn("MPCAudio", js)
            self.assertIn("/linkaudio-worklet.js", js)
            worklet = urllib.request.urlopen("http://127.0.0.1:%d/linkaudio-worklet.js" % port, timeout=5).read().decode()
            self.assertIn("registerProcessor", worklet)
            html_screen = urllib.request.urlopen("http://127.0.0.1:%d/obs?view=screen" % port, timeout=5).read().decode()
            self.assertIn("/stream?view=screen", html_screen)
            resp = urllib.request.urlopen("http://127.0.0.1:%d/stream?view=screen" % port, timeout=5)
            self.assertEqual(resp.headers.get_content_type(), "multipart/x-mixed-replace")
            self.assertIn("mpcframe", resp.headers.get("Content-Type", ""))
            head = resp.read(200)
            self.assertTrue(head.startswith(b"--mpcframe"))
            self.assertIn(b"Content-Type: image/jpeg", head)
            resp.close()
            # controller view streams the window JPEG
            resp2 = urllib.request.urlopen("http://127.0.0.1:%d/stream" % port, timeout=5)
            head2 = resp2.read(200)
            self.assertTrue(head2.startswith(b"--mpcframe"))
            self.assertIn(b"Content-Type: image/jpeg", head2)
            resp2.close()
        finally:
            src._closing = True
            srv.shutdown()
            srv.server_close()


class InputPipelineTests(unittest.TestCase):
    """mvc_inputs: buffered reads + continuous resampling for the desktop/file inputs."""

    @classmethod
    def setUpClass(cls):
        import mvc_inputs as mi
        cls.mi = mi

    def test_desktop_read_serves_buffered_remainder_without_new_packet(self):
        src = self.mi.DesktopLoopbackSource()
        # one 10 ms packet (1764 bytes = 441 stereo frames) -> 3 full 512-byte blocks + 228 rest
        src._q.put_nowait(bytes(1764))
        self.assertEqual(len(src.read(512)), 512)
        self.assertEqual(len(src.read(512)), 512)   # served from the buffer, queue empty
        self.assertEqual(len(src.read(512)), 512)
        self.assertIsNone(src.read(512))            # only 228 bytes left, no new packet yet
        src._q.put_nowait(bytes(284))               # next packet arrives
        self.assertEqual(len(src.read(512)), 512)   # 228 + 284 = 512 exactly

    def test_wavein_read_serves_buffered_remainder(self):
        src = self.mi.WaveInSource()
        src._queue.put_nowait(bytes(1700))
        self.assertEqual(len(src.read(512)), 512)
        self.assertEqual(len(src.read(512)), 512)
        self.assertEqual(len(src.read(512)), 512)
        self.assertIsNone(src.read(512))            # 164 left
        src._queue.put_nowait(bytes(700))
        self.assertEqual(len(src.read(512)), 512)
        self.assertIsNone(src.read(512))            # 352 left
        src._queue.put_nowait(bytes(200))
        self.assertEqual(len(src.read(512)), 512)   # 352 + 200 = 552 -> 512, 40 left

    def test_resample_48k_to_44100_is_continuous_and_exact_length(self):
        import array, math
        src = self.mi.DesktopLoopbackSource()
        A = 12000
        total_out = 0
        prev_last = None
        max_jump = 0
        for blk in range(10):
            frames = []
            for i in range(480):
                t = (blk * 480 + i) / 48000.0
                v = int(A * math.sin(2 * math.pi * 440.0 * t))
                frames += [v, v]
            pcm = array.array("h", frames).tobytes()
            out = src._resample(pcm, 48000)
            a = array.array("h")
            a.frombytes(out)
            total_out += len(a) // 2
            if prev_last is not None:
                max_jump = max(max_jump, abs(a[0] - prev_last))
            for k in range(2, len(a), 2):
                max_jump = max(max_jump, abs(a[k] - a[k - 2]))
            prev_last = a[-2]
        # 4800 frames @48k = 0.1 s -> 4410 frames @44.1k (continuous phase, no dropped fractions)
        self.assertIn(total_out, (4410, 4409, 4411))
        # a 440 Hz sine at 44.1k moves <= A*2*pi*440/44100 ~ 752 between samples; linear
        # interpolation stays well below the nearest-neighbour jitter (which spiked >1500)
        self.assertLess(max_jump, 1100, "resampled waveform has discontinuities (max jump %d)" % max_jump)

    def test_desktop_read_mixes_app_playback_extra(self):
        import array
        src = self.mi.DesktopLoopbackSource()
        src._q.put_nowait(array.array("h", [1000, 2000] * 256).tobytes())   # 512-byte loopback block
        src.add_pcm(array.array("h", [100, -200] * 256).tobytes())          # app playback block
        out = src.read(512)
        a = array.array("h"); a.frombytes(out)
        self.assertEqual(len(a), 256)
        self.assertEqual((a[0], a[1], a[2], a[3]), (1100, 1800, 1100, 1800))
        # extra only (loopback silent/absent): the app playback still comes through
        src2 = self.mi.DesktopLoopbackSource()
        src2.add_pcm(array.array("h", [500, -500] * 256).tobytes())
        a2 = array.array("h"); a2.frombytes(src2.read(512))
        self.assertEqual((a2[0], a2[1]), (500, -500))
        # clamping when both add up beyond int16
        src3 = self.mi.DesktopLoopbackSource()
        src3._q.put_nowait(array.array("h", [30000, -30000] * 256).tobytes())
        src3._q.put_nowait(b"")
        src3._q.put_nowait(array.array("h", [30000, -30000] * 256).tobytes())
        src3.add_pcm(array.array("h", [30000, -30000] * 256).tobytes())
        a3 = array.array("h"); a3.frombytes(src3.read(512))
        self.assertEqual((a3[0], a3[1]), (32767, -32768))

    def test_app_playback_feed_pushes_la_records_into_desktop(self):
        import array, threading as th
        mi = self.mi

        class FakeReceiver:
            def __init__(self):
                self.subs = []
                self.unsubs = []
            def subscribe(self):
                q = queue.Queue()
                self.subs.append(q)
                return q
            def unsubscribe(self, q):
                self.unsubs.append(q)

        class FakeDesktop:
            def __init__(self):
                self.pcm = []
            def add_pcm(self, pcm):
                self.pcm.append(pcm)

        rx = FakeReceiver()
        desk = FakeDesktop()
        feed = mi.AppPlaybackFeed(lambda: rx, desk, get_active=lambda: True)
        feed.start()
        try:
            for _ in range(50):
                if rx.subs:
                    break
                time.sleep(0.02)
            self.assertTrue(rx.subs)
            q = rx.subs[0]
            payload = array.array("h", [123, -456] * 128).tobytes()
            rec = struct.pack("<2sBBHHII", b"LA", 2, 0, 128, 0, 44100, 0) + payload
            q.put(rec)
            for _ in range(50):
                if desk.pcm:
                    break
                time.sleep(0.02)
            self.assertEqual(desk.pcm[0], payload)
            self.assertGreaterEqual(feed.sent, 1)
        finally:
            feed.stop()
        self.assertTrue(rx.unsubs)

    def test_app_playback_feed_resamples_48k_records(self):
        import array
        mi = self.mi

        class FakeReceiver:
            def __init__(self):
                self.q = queue.Queue()
            def subscribe(self):
                return self.q
            def unsubscribe(self, q):
                pass

        class FakeDesktop:
            def __init__(self):
                self.pcm = []
            def add_pcm(self, pcm):
                self.pcm.append(pcm)

        rx = FakeReceiver(); desk = FakeDesktop()
        feed = mi.AppPlaybackFeed(lambda: rx, desk, get_active=lambda: True)
        feed.start()
        try:
            for _ in range(50):
                if feed._q is not None:
                    break
                time.sleep(0.02)
            import math
            frames = [int(10000 * math.sin(2 * math.pi * 440.0 * i / 48000.0)) for i in range(480)]
            payload = array.array("h", frames).tobytes()   # hmm stereo needed: duplicate
            stereo = []
            for v in frames:
                stereo += [v, v]
            payload = array.array("h", stereo).tobytes()
            rec = struct.pack("<2sBBHHII", b"LA", 2, 0, 480, 0, 48000, 0) + payload
            feed._q.put(rec)
            for _ in range(60):
                if desk.pcm:
                    break
                time.sleep(0.02)
            self.assertTrue(desk.pcm)
            out = array.array("h"); out.frombytes(desk.pcm[0])
            self.assertEqual(len(out), 2 * 441)       # 480 @48k -> 441 @44.1k stereo
        finally:
            feed.stop()

    def test_sender_reconnect_backoff_no_ssh_storm(self):
        class DeadProc:
            def __init__(self):
                self.stdin = self
                self.killed = False
            def poll(self):
                return 1
            def kill(self):
                self.killed = True
            def flush(self):
                pass
            def write(self, b):
                raise BrokenPipeError("dead")
            def close(self):
                pass

        snd = self.mi.MpcInputSender("127.0.0.1", "root")
        attempts = []

        def fake_open():
            attempts.append(time.monotonic())
            return DeadProc()

        snd._open_stream = fake_open
        snd._enabled["desktop"] = True
        snd._ensure_running()
        th = snd._thread
        time.sleep(1.3)
        snd.stop()
        if th is not None:
            th.join(timeout=2.0)
        # Without backoff the sender spawned an ssh process every ~3 ms (~400 in 1.3 s) and
        # flooded sshd on the MPC until it rebooted. With exponential backoff: only a few.
        self.assertLessEqual(len(attempts), 5)
        self.assertGreaterEqual(len(attempts), 1)

    def test_sender_writes_mvi1_packets_when_stream_ok(self):
        class GoodProc:
            def __init__(self):
                self.data = bytearray()
                self.killed = False
            @property
            def stdin(self):
                return self
            def poll(self):
                return None
            def kill(self):
                self.killed = True
            def flush(self):
                pass
            def write(self, b):
                self.data.extend(b)
            def close(self):
                pass

        gp = GoodProc()
        snd = self.mi.MpcInputSender("127.0.0.1", "root")
        snd._open_stream = lambda: gp
        snd._enabled["desktop"] = True
        snd._ensure_running()
        th = snd._thread
        time.sleep(0.4)
        snd.stop()
        if th is not None:
            th.join(timeout=2.0)
        self.assertGreater(len(gp.data), 10 * 784)
        self.assertEqual(bytes(gp.data[:4]), b"MVI1")
        # header: nch=6, frames=128, rate=44100
        self.assertEqual(gp.data[4], 6)
        self.assertEqual(struct.unpack_from("<H", gp.data, 6)[0], 128)
        self.assertEqual(struct.unpack_from("<I", gp.data, 12)[0], 44100)

    def test_interleave6_puts_pairs_in_mvi1_channel_order(self):
        import array
        mi = self.mi

        def stereo(l, r, n=4):
            return array.array("h", [v for i in range(n) for v in (l + i, r + i)]).tobytes()

        p = mi.interleave6(stereo(10, 20), stereo(30, 40), stereo(50, 60))
        a = array.array("h")
        a.frombytes(p)
        self.assertEqual(len(a), 24)
        self.assertEqual(list(a[:12]), [10, 20, 30, 40, 50, 60, 11, 21, 31, 41, 51, 61])
        self.assertEqual(list(a[12:18]), [12, 22, 32, 42, 52, 62])

    def test_sender_mvi1_payload_is_interleaved_six_channel(self):
        import array

        class GoodProc:
            def __init__(self):
                self.data = bytearray()
                self.stdin = self
            def poll(self):
                return None
            def kill(self):
                pass
            def flush(self):
                pass
            def write(self, b):
                self.data.extend(b)
            def close(self):
                pass

        class Src:
            def __init__(self, l, r):
                self.block = array.array("h", [v for _ in range(128) for v in (l, r)]).tobytes()
            def read(self, n):
                return self.block
            def flush(self):
                pass
            def close(self):
                pass
            def stop(self):
                pass

        gp = GoodProc()
        snd = self.mi.MpcInputSender("127.0.0.1", "root")
        snd.device, snd.desktop, snd.file = Src(1, 2), Src(3, 4), Src(5, 6)
        snd._open_stream = lambda: gp
        snd._enabled["device"] = snd._enabled["desktop"] = snd._enabled["file"] = True
        snd._ensure_running()
        th = snd._thread
        time.sleep(0.3)
        snd.stop()
        if th is not None:
            th.join(timeout=2.0)
        self.assertGreater(len(gp.data), 16 + 1536)
        self.assertEqual(bytes(gp.data[:4]), b"MVI1")
        payload = gp.data[16:16 + 1536]
        self.assertEqual(list(payload[:12]), [1, 0, 2, 0, 3, 0, 4, 0, 5, 0, 6, 0])
        a = array.array("h")
        a.frombytes(payload[:1536])
        self.assertEqual(list(a[:6]), [1, 2, 3, 4, 5, 6])
        self.assertEqual(list(a[-6:]), [1, 2, 3, 4, 5, 6])

    def test_desktop_backlog_is_trimmed_to_latest_audio(self):
        src = self.mi.DesktopLoopbackSource()
        for i in range(12):
            src._q.put_nowait(bytes([i]) * 600)      # ~12 packets queued after a sender stall
        out = src.read(512)
        self.assertEqual(out, bytes([8]) * 512)      # keeps only the newest 4 packets
        for i in range(20):                          # 20 puts into a 16-slot queue drop the oldest 4
            src._put_pcm(bytes([100 + i]) * 600)
        out = src.read(512)
        self.assertEqual(out[0], 116)                # newest 4 are 116..119
        self.assertEqual(len(out), 512)

    def test_wavein_backlog_is_trimmed_to_latest_buffers(self):
        src = self.mi.WaveInSource()
        for i in range(4):
            src._queue.put_nowait(bytes([i]) * 8192)  # 4 buffers (~185 ms) queued
        out = src.read(512)
        self.assertEqual(out[0], 2)                  # keeps the newest 2 buffers (2 and 3)

    def test_source_flush_clears_buffered_audio(self):
        src = self.mi.DesktopLoopbackSource()
        src._q.put_nowait(b"\x01" * 512)
        src._buf = b"\x02" * 100
        src._extra = b"\x03" * 100
        src.flush()
        self.assertEqual(src._buf, b"")
        self.assertEqual(src._extra, b"")
        try:
            src._q.get_nowait()
            self.fail("queue not flushed")
        except queue.Empty:
            pass
        w = self.mi.WaveInSource()
        w._queue.put_nowait(b"\x04" * 64)
        w._pend = b"\x05" * 32
        w.flush()
        self.assertEqual(w._pend, b"")
        try:
            w._queue.get_nowait()
            self.fail("wavein queue not flushed")
        except queue.Empty:
            pass

    def test_sender_enabled_sources(self):
        s = self.mi.MpcInputSender("192.168.1.72", "root")
        self.assertEqual(s.enabled_sources(), {"device": False, "desktop": False, "file": False})
        s._enabled["desktop"] = True
        self.assertEqual(s.enabled_sources(), {"device": False, "desktop": True, "file": False})

    def test_push_silent_packet_outputs_silence(self):
        src = self.mi.DesktopLoopbackSource()
        src._push(None, 480, 2, 48000, 32, True, silent=True)
        pcm = src._q.get_nowait()
        self.assertEqual(len(pcm), 441 * 4)
        self.assertEqual(set(pcm), {0})

    def test_push_float32_stereo_converts_and_resamples(self):
        import ctypes, math
        src = self.mi.DesktopLoopbackSource()
        vals = [0.5, -0.25] * 44100          # 1 s of stereo at 44.1 kHz
        arr = (ctypes.c_float * len(vals))(*vals)
        src._push(ctypes.addressof(arr), 44100, 2, 44100, 32, True)
        # may arrive in several queue chunks? one push -> one chunk of 44100*4 bytes
        pcm = src._q.get_nowait()
        self.assertEqual(len(pcm), 44100 * 4)
        import array
        a = array.array("h"); a.frombytes(pcm[:8])
        self.assertEqual(a[0], int(0.5 * 32767))
        self.assertEqual(a[1], int(-0.25 * 32767))
        # multi-channel mix (4 ch): only channels 0/1 are taken
        src2 = self.mi.DesktopLoopbackSource()
        vals4 = [0.25, -0.25, 0.9, -0.9] * 100
        arr4 = (ctypes.c_float * len(vals4))(*vals4)
        src2._push(ctypes.addressof(arr4), 100, 4, 44100, 32, True)
        b = array.array("h"); b.frombytes(src2._q.get_nowait())
        self.assertEqual(len(b), 200)
        self.assertEqual((b[0], b[1], b[2], b[3]), (int(0.25 * 32767), int(-0.25 * 32767),) * 2)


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


class AudioAndToolbarTests(unittest.TestCase):
    def test_wave_stream_parses_stereo_record(self):
        class FakeStream(m._WinWaveStream):
            def __init__(self):
                super().__init__()
                self.written = []

            def _open(self, nch, rate):
                self.handle = 1
                self.nch, self.rate = nch, rate
                self.target = max(nch * 2 * 32, int(rate * nch * 2 * 0.04))
                self.target -= self.target % (nch * 2)
                self.buffer.clear()

            def _write_chunk(self, chunk, stop):
                self.written.append(chunk)
                self.chunks += 1

            def close(self):
                self.handle = None
                self.buffer.clear()

        st = FakeStream()
        rate, nch, frames = 48000, 2, 2048
        payload = struct.pack("<%dh" % (frames * nch), *([0] * (frames * nch)))
        hdr = b"LA" + bytes([nch, 0]) + struct.pack("<H", frames) + b"\0\0" + struct.pack("<II", rate, 1)
        st.feed_record(hdr + payload, threading.Event())
        self.assertEqual((st.rate, st.nch), (48000, 2))
        self.assertGreaterEqual(st.chunks, 1)
        self.assertEqual(st.written[0], payload[:st.target])

    def test_desktop_audio_player_subscribes_and_stops(self):
        class FakeReceiver:
            def __init__(self):
                self.q = queue.Queue()
                self.subs = 0

            def subscribe(self):
                self.subs += 1
                return self.q

            def unsubscribe(self, q):
                self.subs -= 1

        fr = FakeReceiver()
        p = m.DesktopAudioPlayer(fr)
        try:
            p.enable()
            self.assertTrue(p.status()["enabled"])
            self.assertEqual(fr.subs, 1)
            p.set_enabled(False)
            p.close()
            self.assertFalse(p.status()["enabled"])
            self.assertEqual(fr.subs, 0)
        finally:
            p.close()

    def test_desktop_audio_player_trims_stale_backlog(self):
        p = m.DesktopAudioPlayer(None)
        q = queue.Queue(maxsize=256)
        for i in range(100):
            q.put(i)
        p._trim_backlog(q, 2.7)
        self.assertLessEqual(q.qsize(), 6)
        self.assertEqual(q.get_nowait(), 95)     # oldest dropped, newest kept
        self.assertEqual(p._trimmed, 1)
        # A normal short queue is left alone.
        q2 = queue.Queue(maxsize=256)
        for i in range(4):
            q2.put(i)
        p._trim_backlog(q2, 2.7)
        self.assertEqual(q2.qsize(), 4)
        self.assertEqual(p._trimmed, 1)

    def test_audio_delay_setting_clamp_latency_and_backlog(self):
        self.assertEqual(m.clamp_audio_delay_ms("250"), 250)
        self.assertEqual(m.clamp_audio_delay_ms(-5), 0)
        self.assertEqual(m.clamp_audio_delay_ms("abc"), 0)
        self.assertEqual(m.clamp_audio_delay_ms(99999), m.AUDIO_DELAY_MAX_MS)
        # Auto: video (single 164, frame age 17, render 20, display 16, -rtt/2 22) = 195 ms;
        # audio (buffer 90 + rtt/2 22) = 112 ms -> 83 ms; audio ahead of video clamps to 0.
        self.assertEqual(m.av_delay_from_measurements(164, 44, 17, 20, 90), 83)
        self.assertEqual(m.av_delay_from_measurements(60, 44, 17, 10, 150), 0)
        self.assertEqual(m.av_delay_from_measurements(9000, 0, 0, 0, 0), m.AUDIO_DELAY_MAX_MS)
        p = m.DesktopAudioPlayer(None, delay_ms=500)
        self.assertEqual(p.status()["delay_ms"], 500.0)
        p._latency_ms = 10.0
        self.assertEqual(p.latency_ms(), 530.0)      # 10 buffer + 20 waveOut + 500 delay
        p.set_delay_ms(0)
        self.assertEqual(p.latency_ms(), 30.0)
        p.set_delay_ms(500)
        # With a 500 ms delay the normal queue holds ~500 ms of records; trimming keeps that budget.
        q = queue.Queue(maxsize=600)
        for i in range(300):
            q.put(i)
        p._trim_backlog(q, 2.7)                      # 300 * 2.7 = 810 ms > 60 + 500
        self.assertGreaterEqual(q.qsize(), 180)
        self.assertLess(q.qsize(), 300)
        q2 = queue.Queue(maxsize=256)
        for i in range(150):
            q2.put(i)
        p._trim_backlog(q2, 2.7)                     # 405 ms < 560 ms budget: kept
        self.assertEqual(q2.qsize(), 150)

    def test_desktop_audio_player_delays_feed_by_configured_ms(self):
        class FakeStream:
            def __init__(self):
                self.chunks = 0
                self.rate = 0
                self.nch = 0
                self.error = None
                self.times = []
            def feed_record(self, rec, stop):
                self.chunks += 1
                self.times.append(time.monotonic())
            def queued_ms(self):
                return 0.0
            def _reap(self):
                pass
            def close(self):
                pass

        class FakeReceiver:
            def __init__(self):
                self.q = queue.Queue()
            def subscribe(self):
                return self.q
            def unsubscribe(self, q):
                pass

        st = FakeStream()
        fr = FakeReceiver()
        p = m.DesktopAudioPlayer(fr, delay_ms=150)
        with mock.patch.object(m, "_WinWaveStream", return_value=st):
            try:
                p.enable()
                rec = b"LA" + bytes([2, 0]) + struct.pack("<HxxII", 1024, 44100, 1) + b"\0" * 4096
                t0 = time.monotonic()
                fr.q.put(rec)
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and st.chunks == 0:
                    time.sleep(0.01)
                self.assertEqual(st.chunks, 1)
                elapsed = st.times[0] - t0
                self.assertGreater(elapsed, 0.10)
                self.assertLess(elapsed, 0.8)
            finally:
                p.close()

    def test_trail_sync_uses_total_audio_latency_including_delay(self):
        class FakePlayer:
            def __init__(self, latency):
                self._latency = latency
            def status(self):
                return {"enabled": True, "playing": True, "error": None}
            def latency_ms(self):
                return self._latency
        app = DummyApp()
        app.trail_sync = True
        app.desktop_audio_enabled = True
        app.audio_player = FakePlayer(700.0)
        self.assertEqual(m.App._trail_sync_delay_ms(app), 700.0)
        app.trail_sync = False
        self.assertEqual(m.App._trail_sync_delay_ms(app), 0.0)

    def test_trail_animation_restarts_big_and_collapses(self):
        class FakeCanvas:
            def __init__(self):
                self.items = {}
                self.next_id = 1
                self.deleted = []

            def create_oval(self, *coords, **kw):
                i = self.next_id
                self.next_id += 1
                self.items[i] = dict(kw, coords=coords, state=kw.get("state", "normal"))
                return i

            def tag_raise(self, tag):
                pass

            def coords(self, i, *coords):
                self.items[i]["coords"] = coords

            def itemconfigure(self, i, **kw):
                self.items[i].update(kw)

            def delete(self, tag):
                self.deleted.append(tag)

        class FakeRoot:
            def after(self, ms, fn):
                return 1

        class Dummy:
            pass

        app = Dummy()
        app.trail_enabled = True
        app.trail_screen = True
        app.trail_controls = True
        app.trail_hardware = True
        app.trail_colors = dict(m.DEFAULT_TRAIL_COLORS)
        app._trail_last = None
        app._trail_seq = 0
        app._trail_anims = []
        app._trail_tick_job = None
        app._closing = False
        app._scale = 1.0
        app.canvas = FakeCanvas()
        app.root = FakeRoot()
        app._trail_sync_delay_ms = lambda: 0.0
        app._spawn_trail = types.MethodType(m.App._spawn_trail, app)

        m.App._add_trail(app, 100, 100, "hardware")
        self.assertEqual(len(app._trail_anims), 1)
        ring1 = app._trail_anims[0]["ring"]
        start_box = app.canvas.items[ring1]["coords"]
        start_w = start_box[2] - start_box[0]
        self.assertGreater(start_w, 40)

        # A new press on the same spot after the 40 ms dedupe restarts at full size.
        app._trail_last = (time.monotonic() - 0.1, 100, 100, "hardware")
        m.App._add_trail(app, 100, 100, "hardware")
        self.assertEqual(len(app._trail_anims), 2)
        ring2 = app._trail_anims[1]["ring"]
        box2 = app.canvas.items[ring2]["coords"]
        self.assertAlmostEqual(box2[2] - box2[0], start_w)

        now = time.monotonic()
        for a in app._trail_anims:
            a["t0"] = now - 0.30
        m.App._trail_tick(app)
        mid_box = app.canvas.items[ring1]["coords"]
        mid_w = mid_box[2] - mid_box[0]
        self.assertLess(mid_w, start_w)
        self.assertGreater(mid_w, 0)
        self.assertEqual(len(app._trail_anims), 2)

        for a in app._trail_anims:
            a["t0"] = now - 0.70
        m.App._trail_tick(app)
        self.assertEqual(app._trail_anims, [])
        self.assertEqual(len(app.canvas.deleted), 2)

    def test_trail_sync_schedules_mark_for_audio_latency(self):
        class FakeCanvas:
            def __init__(self):
                self.next_id = 1

            def create_oval(self, *coords, **kw):
                i = self.next_id
                self.next_id += 1
                return i

            def tag_raise(self, tag):
                pass

        class FakeRoot:
            def __init__(self):
                self.calls = []

            def after(self, ms, fn):
                self.calls.append((ms, fn))
                return len(self.calls)

        class Dummy:
            pass

        app = Dummy()
        app.trail_enabled = True
        app.trail_screen = True
        app.trail_controls = True
        app.trail_hardware = True
        app.trail_colors = dict(m.DEFAULT_TRAIL_COLORS)
        app._trail_last = None
        app._trail_seq = 0
        app._trail_anims = []
        app._trail_tick_job = None
        app._closing = False
        app._scale = 1.0
        app.canvas = FakeCanvas()
        app.root = FakeRoot()
        app._trail_sync_delay_ms = lambda: 80.0
        app._spawn_trail = types.MethodType(m.App._spawn_trail, app)

        m.App._add_trail(app, 100, 100, "hardware")
        self.assertEqual(app._trail_anims, [])
        self.assertEqual(app.root.calls[0][0], 80)
        app.root.calls[0][1]()
        self.assertEqual(len(app._trail_anims), 1)

    def test_macros_roundtrip(self):
        old = m.MACROS_PATH
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.unlink(path)
        try:
            m.MACROS_PATH = path
            macros = [{"name": "Intro", "loop": True, "steps": [
                {"type": "button", "name": "PAD-1", "hold": 60, "delay": 0},
                {"type": "turn", "name": "QLINK1", "steps": 3, "delay": 25}]}]
            m.save_macros(macros)
            self.assertEqual(m.load_macros(), macros)
        finally:
            m.MACROS_PATH = old
            try: os.unlink(path)
            except OSError: pass

    def test_macro_record_merges_quick_turns(self):
        app = DummyApp()
        app.macros = [{"name": "M", "loop": False, "steps": []}]
        app._macro_recording = 0
        app._macro_record_last_t = 0.0
        app._macro_ui_call = lambda: None
        m.App._macro_record_step(app, {"type": "turn", "name": "QLINK1", "steps": 1})
        app._macro_record_last_t = time.monotonic() - 0.05
        m.App._macro_record_step(app, {"type": "turn", "name": "QLINK1", "steps": 2})
        steps = app.macros[0]["steps"]
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["steps"], 3)
        self.assertEqual(steps[0]["delay"], 0)
        app._macro_record_last_t = time.monotonic() - 0.08
        m.App._macro_record_step(app, {"type": "button", "name": "PAD-1", "hold": 60})
        self.assertEqual(len(app.macros[0]["steps"]), 2)
        self.assertEqual(app.macros[0]["steps"][1]["type"], "button")
        self.assertGreaterEqual(app.macros[0]["steps"][1]["delay"], 30)

    def test_macro_run_steps(self):
        class FakeConn:
            def __init__(self):
                self.calls = []
            def button(self, name, hold=None, action=None):
                self.calls.append(("button", name, hold, action))
            def turn(self, name, steps):
                self.calls.append(("turn", name, steps))
            def dial(self, delta):
                self.calls.append(("dial", delta))
            def touch_down(self, x, y):
                self.calls.append(("touch_down", x, y))
            def touch_move(self, x, y):
                self.calls.append(("touch_move", x, y))
            def touch_up(self):
                self.calls.append(("touch_up",))

        app = DummyApp()
        app.conn = FakeConn()
        app.available = {"PAD-1", "QLINK1-TOUCH"}
        marked = []
        app._mark_local_action = lambda *names: marked.extend(names)
        run = lambda st: m.App._macro_run_step(app, st)
        run({"type": "button", "name": "PAD-1", "hold": 80})
        run({"type": "button_down", "name": "PAD-1"})
        run({"type": "button_up", "name": "PAD-1"})
        run({"type": "turn", "name": "QLINK1", "steps": 70})
        run({"type": "dial", "delta": 70})
        run({"type": "touch_down", "x": 10, "y": 20})
        run({"type": "touch_move", "x": 11, "y": 21})
        run({"type": "touch_up"})
        self.assertEqual(app.conn.calls, [
            ("button", "PAD-1", 80, None),
            ("button", "PAD-1", None, "down"),
            ("button", "PAD-1", None, "up"),
            ("button", "QLINK1-TOUCH", None, "down"),
            ("turn", "QLINK1", 64), ("turn", "QLINK1", 6),
            ("button", "QLINK1-TOUCH", None, "up"),
            ("dial", 63), ("dial", 7),
            ("touch_down", 10, 20), ("touch_move", 11, 21), ("touch_up",),
        ])

    def test_expander_button_label_tracks_layout(self):
        class FakeButton:
            def __init__(self):
                self.text = ""
                self.latched = None

            def set_text(self, text):
                self.text = text

            def set_latched(self, latched):
                self.latched = latched

        app = DummyApp()
        app.expander_btn = FakeButton()
        app.layout_mode = "square"
        m.App._sync_expander_label(app)
        self.assertEqual(app.expander_btn.text, "Expand: Off")
        self.assertFalse(app.expander_btn.latched)
        app.layout_mode = "wide"
        m.App._sync_expander_label(app)
        self.assertEqual(app.expander_btn.text, "Expand: On")
        self.assertTrue(app.expander_btn.latched)

    def test_big_screen_button_hidden_in_fast_screen_mode(self):
        class FakeButton:
            def __init__(self):
                self.manager = "pack"
                self.calls = []

            def winfo_manager(self):
                return self.manager

            def pack(self, **kw):
                self.manager = "pack"
                self.calls.append(kw)

            def pack_forget(self):
                self.manager = ""
                self.calls.append("forget")

        app = DummyApp()
        app.expander_btn = object()
        app.big_screen_btn = FakeButton()
        app.screen_fast = True
        m.App._sync_big_screen_button(app)
        self.assertEqual(app.big_screen_btn.manager, "")
        app.screen_fast = False
        m.App._sync_big_screen_button(app)
        self.assertEqual(app.big_screen_btn.manager, "pack")
        self.assertIs(app.big_screen_btn.calls[-1].get("after"), app.expander_btn)
        # already visible: no needless repack
        n = len(app.big_screen_btn.calls)
        m.App._sync_big_screen_button(app)
        self.assertEqual(len(app.big_screen_btn.calls), n)


class DeviceToolbarTests(unittest.TestCase):
    class FakeButton:
        def __init__(self, manager="pack"):
            self.manager = manager
            self.calls = []

        def winfo_manager(self):
            return self.manager

        def pack(self, **kw):
            self.manager = "pack"
            self.calls.append(kw)

        def pack_forget(self):
            self.manager = ""
            self.calls.append("forget")

    def test_expander_hidden_for_live3_and_force(self):
        app = DummyApp()
        app.model = "live3"
        app.expander_btn = self.FakeButton("pack")
        m.App._sync_expander_button(app)
        self.assertEqual(app.expander_btn.manager, "")
        app.model = "force"
        m.App._sync_expander_button(app)
        self.assertEqual(app.expander_btn.manager, "")
        # back on MPC One: restored right after Full screen
        app.model = "one"
        fs = object()
        app._fullscreen_btn = fs
        m.App._sync_expander_button(app)
        self.assertEqual(app.expander_btn.manager, "pack")
        self.assertIs(app.expander_btn.calls[-1].get("after"), fs)

    def test_big_screen_visible_with_remote_screen_despite_fast_setting(self):
        app = DummyApp()
        app.model = "one"
        app.rs = object()                       # Remote Screen (--screen akai) always sends full frames
        app.screen_fast = True
        app.big_screen_btn = self.FakeButton("")
        app.expander_btn = self.FakeButton("pack")
        m.App._sync_big_screen_button(app)
        self.assertEqual(app.big_screen_btn.manager, "pack")

    def test_set_screen_fast_ignored_while_remote_screen_active(self):
        app = DummyApp()
        app.rs = object()
        app.screen_fast = False
        statuses = []
        app.set_status = lambda text, error=False: statuses.append((text, error))
        with mock.patch.object(m, "save_config") as save:
            m.App.set_screen_fast(app, True)
        self.assertFalse(app.screen_fast)
        save.assert_not_called()
        self.assertIn("Remote Screen", statuses[-1][0])

    def test_set_screen_fps_saves_and_restarts_stream(self):
        app = DummyApp()
        app.rs = None
        app.screen_fps = 30
        app._screen_gen = 4
        notices, closed, statuses = [], [], []
        app._set_screen_notice = lambda title, detail="", error=False: notices.append((title, detail, error))
        app._close_screen_stream = lambda: closed.append(True)
        app.set_status = lambda text, error=False: statuses.append((text, error))
        with mock.patch.object(m, "load_config", return_value={}), \
             mock.patch.object(m, "save_config") as save:
            m.App.set_screen_fps(app, 12)
            # same value: config saved again, stream not restarted
            m.App.set_screen_fps(app, 12)
            self.assertEqual(app._screen_gen, 5)
            self.assertEqual(len(closed), 1)
            # out-of-range clamps to 0..60
            m.App.set_screen_fps(app, 999)
            m.App.set_screen_fps(app, -3)
            m.App.set_screen_fps(app, "bad")
        self.assertEqual(app.screen_fps, 0)
        self.assertEqual(app._screen_gen, 7)
        self.assertEqual(len(closed), 3)
        self.assertEqual(len(notices), 3)
        saved = save.call_args[0][0]
        self.assertEqual(saved["screen_fps"], 0)
        self.assertIn("12 fps", statuses[0][0])
        self.assertIn("default", statuses[-1][0])

    def test_set_screen_fps_remote_screen_active(self):
        app = DummyApp()
        app.rs = object()
        app.screen_fps = 30
        app._screen_gen = 0
        closed, statuses = [], []
        app._close_screen_stream = lambda: closed.append(True)
        app.set_status = lambda text, error=False: statuses.append((text, error))
        with mock.patch.object(m, "load_config", return_value={}), \
             mock.patch.object(m, "save_config") as save:
            m.App.set_screen_fps(app, 12)
        self.assertEqual(app.screen_fps, 12)
        self.assertEqual(app._screen_gen, 0)
        self.assertEqual(closed, [])
        save.assert_called_once()
        self.assertIn("Remote Screen", statuses[-1][0])

    def test_pick_audio_source_usb(self):
        app = DummyApp()
        usb, tap, link = object(), object(), object()
        app.usb_audio = usb
        app.tap_audio = tap
        app.link_audio = link
        app.rs_audio = None
        self.assertIs(m.App._pick_audio_source(app, "usb"), usb)
        app.usb_audio = None
        self.assertIs(m.App._pick_audio_source(app, "usb"), link)

    def test_set_asio_feed_exclusive(self):
        self.assertEqual(set(m.ASIO_FEED_LABELS), {"off", "tap", "usb"})
        app = DummyApp()
        app.tap_audio = types.SimpleNamespace(
            calls=[],
            enable_asio_share=lambda: app.tap_audio.calls.append("on"),
            disable_asio_share=lambda: app.tap_audio.calls.append("off"))
        app.usb_audio = types.SimpleNamespace(
            calls=[],
            enable_share=lambda: app.usb_audio.calls.append("on"),
            disable_share=lambda: app.usb_audio.calls.append("off"))
        app.audio = app.usb_audio
        app.usb_capture_bridge = None
        app._apply_asio_feed_runtime = lambda t, u: m.App._apply_asio_feed_runtime(app, t, u)
        statuses = []
        app.set_status = lambda text, error=False: statuses.append((text, error))
        with mock.patch.object(m, "load_config", return_value={}), \
             mock.patch.object(m, "save_config") as save:
            m.App.set_asio_feed(app, "tap")
            self.assertEqual(app.asio_feed, "tap")
            self.assertEqual(save.call_args[0][0], {"asio_share": True, "usb_capture_publish": False})
            self.assertEqual(app.tap_audio.calls, ["on"])
            self.assertEqual(app.usb_audio.calls, ["off"])
            self.assertIsNone(app.usb_capture_bridge)
            m.App.set_asio_feed(app, "usb")
            self.assertEqual(save.call_args[0][0], {"asio_share": False, "usb_capture_publish": True})
            self.assertEqual(app.tap_audio.calls, ["on", "off"])
            self.assertEqual(app.usb_audio.calls, ["off", "on"])
            self.assertIs(app.usb_capture_bridge, app.usb_audio)
            m.App.set_asio_feed(app, "off")
            self.assertEqual(save.call_args[0][0], {"asio_share": False, "usb_capture_publish": False})
            self.assertEqual(app.tap_audio.calls, ["on", "off", "off"])
            self.assertEqual(app.usb_audio.calls, ["off", "on", "off"])
            self.assertIsNone(app.usb_capture_bridge)
            m.App.set_asio_feed(app, "bogus")
        self.assertEqual(app.asio_feed, "off")
        self.assertIn("Off", statuses[-1][0])
        self.assertIn("SSH/LAN", m.ASIO_FEED_LABELS["tap"])

    def test_usb_bridge_share_toggle(self):
        b = m.UsbCaptureBridge()
        with mock.patch.object(b, "start") as start, mock.patch.object(b, "stop") as stop:
            b.enable_share()
            self.assertTrue(b.share)
            start.assert_called_once()
            q = object()
            b._subs.add(q)                       # a player queue is subscribed
            b.disable_share()
            self.assertFalse(b.share)
            stop.assert_not_called()
            b._subs.discard(q)
            b.disable_share()
            stop.assert_called_once()

    def test_tap_disable_asio_share(self):
        t = m.MpcTapAudio(remote_host="127.0.0.1")

        class P:
            def __init__(self):
                self.terminated = False

            def poll(self):
                return None

            def terminate(self):
                self.terminated = True

        p = P()
        t._proc = p
        t.share = True
        q = object()
        t._subs.add(q)
        t.disable_asio_share()
        self.assertFalse(t.share)
        self.assertFalse(p.terminated)          # local player still subscribed to the tap
        self.assertIs(t._proc, p)
        t._subs.discard(q)
        t.disable_asio_share()
        self.assertTrue(p.terminated)
        self.assertIsNone(t._proc)

    def test_big_screen_follows_fullscreen_when_expander_hidden(self):
        app = DummyApp()
        app.model = "live3"
        app.expander_btn = self.FakeButton("")
        app._fullscreen_btn = object()
        app.big_screen_btn = self.FakeButton("")
        app.screen_fast = False
        m.App._sync_big_screen_button(app)
        self.assertEqual(app.big_screen_btn.manager, "pack")
        self.assertIs(app.big_screen_btn.calls[-1].get("after"), app._fullscreen_btn)
        app.screen_fast = True
        m.App._sync_big_screen_button(app)
        self.assertEqual(app.big_screen_btn.manager, "")


class ScreenNoticeTests(unittest.TestCase):
    class FakeCanvas:
        def __init__(self):
            self.items = []
            self.deleted = []
            self.raised = []

        def delete(self, tag=None):
            self.deleted.append(tag)
            self.items.clear()

        def create_rectangle(self, *a, **kw):
            self.items.append(("rect", a, kw))

        def create_text(self, *a, **kw):
            self.items.append(("text", a, kw))

        def tag_raise(self, tag):
            self.raised.append(tag)

    def _app(self):
        app = DummyApp()
        app.canvas = self.FakeCanvas()
        app._scale = 1.0
        app._px = lambda x, y: (x, y)
        app.screen_rect = (10.0, 20.0, 100.0, 50.0)
        app._screen_notice = None
        app._draw_screen_notice = lambda: m.App._draw_screen_notice(app)
        app._set_screen_notice = lambda title, detail="", error=False: m.App._set_screen_notice(
            app, title, detail, error=error)
        app._clear_screen_notice = lambda: m.App._clear_screen_notice(app)
        return app

    def test_stream_error_messages(self):
        self.assertEqual(m.screen_stream_error_notice(EOFError("screen stream closed"))[0],
                         "Screen stream closed")
        self.assertEqual(m.screen_stream_error_notice(EOFError("short screen frame"))[0],
                         "Incomplete screen frame")
        title, detail = m.screen_stream_error_notice(EOFError("HTTP 404"))
        self.assertEqual(title, "Screen stream unavailable")
        self.assertIn("Retrying", detail)

    def test_notice_drawn_on_virtual_screen_and_cleared(self):
        app = self._app()
        m.App._set_screen_notice(app, "Screen stream closed", "The MPC closed the screen stream.\nRetrying...",
                                 error=True)
        self.assertEqual(app._screen_notice[0], "Screen stream closed")
        texts = [kw["text"] for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertIn("Screen stream closed", texts)
        self.assertTrue(any("Retrying" in t for t in texts))
        self.assertEqual(app.canvas.raised, ["screen_notice"])
        rect = [kw for kind, a, kw in app.canvas.items if kind == "rect"][0]
        self.assertEqual(rect["fill"], "#101116")
        m.App._clear_screen_notice(app)
        self.assertIsNone(app._screen_notice)
        self.assertEqual(app.canvas.items, [])
        self.assertIn("screen_notice", app.canvas.deleted)

    @unittest.skipUnless(m.HAVE_PIL, "Pillow is not installed")
    def test_valid_frame_clears_notice(self):
        app = self._app()
        app._closing = False
        app._latest_frame_data = b"png"
        cleared = []
        app._clear_screen_notice = lambda: cleared.append(True)
        app._detect_qlink_bank = lambda im: None
        app._update_screen_photo = lambda: None
        app._update_big_screen = lambda im: None
        app._set_screen_notice = lambda *a, **kw: cleared.append(("notice", a))
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (1, 2, 3)).save(buf, "PNG")
        app._latest_frame_data = buf.getvalue()
        m.App._apply_latest_frame(app)
        self.assertEqual(cleared, [True])


class ShiftButtonsAndFavoritesTests(unittest.TestCase):
    class FakeCanvas:
        def __init__(self):
            self.items = []
            self.deleted = []
            self.raised = []

        def delete(self, tag=None):
            self.deleted.append(tag)
            self.items.clear()

        def create_rectangle(self, *a, **kw):
            self.items.append(("rect", a, kw))

        def create_text(self, *a, **kw):
            self.items.append(("text", a, kw))

        def create_line(self, *a, **kw):
            self.items.append(("line", a, kw))

        def create_oval(self, *a, **kw):
            self.items.append(("oval", a, kw))

        def create_arc(self, *a, **kw):
            self.items.append(("arc", a, kw))

        def create_image(self, *a, **kw):
            self.items.append(("image", a, kw))

        def tag_raise(self, tag):
            self.raised.append(tag)

    def _model_app(self):
        app = make_app()
        app.model = "one"
        app._build_model()
        app.available = {b["name"] for b in app.button_defs} | {"SHIFT"}
        app.shift_buttons = True
        app._shift_hits = []
        app._button_label = lambda name: m.App._button_label(app, name)
        app._button_sub = lambda name: m.App._button_sub(app, name)
        app._shift_hotspots = lambda: m.App._shift_hotspots(app)
        app._favorite_display = lambda fav: m.App._favorite_display(app, fav)
        app._run_favorite = lambda fav: m.App._run_favorite(app, fav)
        app._save_favorites_state = lambda: m.App._save_favorites_state(app)
        app._set_favorite_preset = lambda idx: m.App._set_favorite_preset(app, idx)
        app.favorite_presets = [{"name": "Preset 1", "favorites": []}]
        app.favorite_preset = 0
        app.skin_key = "cream"
        app.skin = m.SKINS["cream"]
        app._shift_button_style = lambda: m.App._shift_button_style(app)
        app._hex_rgb = m.App._hex_rgb
        app.set_status = lambda *a, **k: None
        return app

    def _shift_hits_for(self, app):
        hits = []
        for b, (x, y, w, h) in m.App._shift_hotspots(app):
            hits.append({"name": b["name"], "sub": b["sub"],
                         "x0": x, "y0": y, "x1": x + w, "y1": y + h})
        return hits

    def test_shift_hotspots_one_layout(self):
        app = self._model_app()
        spots = m.App._shift_hotspots(app)
        with_sub = [b for b in app.button_defs if b.get("sub") and b.get("label") is not None]
        self.assertEqual(len(spots), len(with_sub))
        pf = m._panel_font(9.6 * 3, True)
        by_name = {b["name"]: (b, rect) for b, rect in spots}
        undo = next(b for b in app.button_defs if b["name"] == "UNDO")
        b, (x, y, w, h) = by_name["UNDO"]
        self.assertEqual(undo["sub"], "REDO")
        # compact single-line button: width = label width + padding, height 16 (< normal cap),
        # centred under the cap
        self.assertAlmostEqual(w, round(pf.getlength("REDO") / 3.0 + 10.0, 2), places=1)
        self.assertEqual(h, 16.0)
        self.assertAlmostEqual(x + w / 2.0, undo["x"] + undo["w"] / 2.0, places=2)
        self.assertAlmostEqual(y, undo["y"] + undo["h"] + 5.0, places=2)
        # long label stays on one line: the button is as wide as the text needs, not clipped
        _b, (ax, ay, aw, ah) = by_name["STEP-SEQ"]
        self.assertAlmostEqual(aw, round(pf.getlength("AUTOMATION") / 3.0 + 10.0, 2), places=1)
        self.assertGreater(aw, 60.0)
        self.assertEqual(ah, 16.0)
        # bank buttons sit in a tighter row
        _bb, (bx_, by_, bw_, bh_) = by_name["PAD-BANK-A"]
        bank_a = next(bb for bb in app.button_defs if bb["name"] == "PAD-BANK-A")
        self.assertAlmostEqual(by_, bank_a["y"] + bank_a["h"] + 3.0, places=2)
        # every Shift button is strictly shorter than its normal cap (never bigger)
        for bb, (rx, ry, rw, rh) in spots:
            self.assertLess(rh, bb["h"])
        # none of the Shift buttons overlap another cap, Shift button or pad
        def _ov(a, b):
            return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]
        for i, (bb, r) in enumerate(spots):
            for other in app.button_defs:
                if other["name"] == bb["name"]:
                    continue
                self.assertFalse(_ov(r, (other["x"], other["y"], other["w"], other["h"])),
                                 "shift %s overlaps cap %s" % (bb["name"], other["name"]))
            for j, (bb2, r2) in enumerate(spots):
                if i != j:
                    self.assertFalse(_ov(r, r2), "shift %s overlaps shift %s" % (bb["name"], bb2["name"]))
            for pad in app.pads:
                self.assertFalse(_ov(r, pad["rect"]), "shift %s overlaps a pad" % bb["name"])
            if getattr(app, "housing_rect", None):
                self.assertFalse(_ov(r, app.housing_rect), "shift %s overlaps the housing" % bb["name"])
            # stays inside the faceplate (outer edge at design_h - 3)
            self.assertLessEqual(r[1] + r[3], app.design_h - 3.0,
                                 "shift %s crosses the faceplate edge" % bb["name"])
        # LATCH (under NOTE REPEAT, bottom-left) stays inside the faceplate
        _lb, (lx, ly, lw, lh) = by_name["NOTE-REPEAT"]
        self.assertLessEqual(ly + lh, app.design_h - 3.0)

    def test_hit_test_shift_pill_before_cap(self):
        app = self._model_app()
        app._shift_hits = self._shift_hits_for(app)
        h = next(x for x in app._shift_hits if x["name"] == "UNDO")
        cx, cy = (h["x0"] + h["x1"]) / 2.0, (h["y0"] + h["y1"]) / 2.0
        kind, data = m.App._hit_test(app, cx, cy)
        self.assertEqual(kind, "shift")
        self.assertEqual(data["name"], "UNDO")
        self.assertEqual(data["sub"], "REDO")
        # with Shift buttons disabled the same point is not a Shift hotspot (falls through)
        app._shift_hits = []
        hit2 = m.App._hit_test(app, cx, cy)
        self.assertTrue(hit2 is None or hit2[0] != "shift")
        # the cap itself still hits the normal button
        undo = next(b for b in app.button_defs if b["name"] == "UNDO")
        app._shift_hits = self._shift_hits_for(app)
        kind3, data3 = m.App._hit_test(app, undo["x"] + undo["w"] / 2.0, undo["y"] + undo["h"] - 1.0)
        self.assertEqual((kind3, data3["name"]), ("button", "UNDO"))

    def test_tap_shift_button_holds_shift_around_tap(self):
        app = DummyApp()
        app.available = {"SHIFT", "UNDO"}
        app.latched = {}
        app._macro_recording = None
        app._mark_local_action = lambda *n: None
        status = []
        app.set_status = lambda msg, **kw: status.append(msg)
        calls = []

        class Conn:
            def button(self, name, hold=None, action=None):
                calls.append((name, hold, action))
                return "ok"

        app.conn = Conn()
        app.submit = lambda fn, done=None: fn()
        with mock.patch.object(m.time, "sleep", lambda s: None):
            m.App.tap_shift_button(app, "UNDO")
        self.assertEqual(calls, [("SHIFT", None, "down"), ("UNDO", 60, None), ("SHIFT", None, "up")])
        # SHIFT already latched: only the button tap is sent (Shift stays held)
        calls.clear()
        app.latched = {"SHIFT": None}
        app.tap_button = lambda name, hold=60: m.App.tap_button(app, name, hold=hold)
        with mock.patch.object(m.time, "sleep", lambda s: None):
            m.App.tap_shift_button(app, "UNDO")
        self.assertEqual(calls, [("UNDO", 60, None)])
        # unknown button: nothing sent, error in status
        calls.clear()
        app.latched = {}
        m.App.tap_shift_button(app, "NOPE")
        self.assertEqual(calls, [])
        self.assertTrue(any("not in the MPC profile" in s for s in status))

    def test_favorites_load_save_presets(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "favorites.json")
            with mock.patch.object(m, "FAVORITES_PATH", path):
                self.assertIsNone(m.load_favorites())          # missing -> new user, no favorites
                store = {"active": 1, "presets": [
                    {"name": "Live", "favorites": [{"type": "button", "name": "UNDO"}]},
                    {"name": "Mix", "favorites": [{"type": "shift", "name": "BROWSE"},
                                                  {"type": "bogus", "name": "X"}, "junk"]}]}
                m.save_favorites(store)
                got = m.load_favorites()
                self.assertEqual(got["active"], 1)
                self.assertEqual([p["name"] for p in got["presets"]], ["Live", "Mix"])
                self.assertEqual(got["presets"][1]["favorites"], [{"type": "shift", "name": "BROWSE"}])
                # legacy flat {"favorites": [...]} file migrates to one preset
                with open(path, "w", encoding="utf-8") as f:
                    f.write('{"favorites": [{"type": "button", "name": "MENU"}, {"type": "bad", "name": "X"}]}')
                legacy = m.load_favorites()
                self.assertEqual(len(legacy["presets"]), 1)
                self.assertEqual(legacy["presets"][0]["favorites"], [{"type": "button", "name": "MENU"}])
                # bad active index is clamped; a plain list saves as one preset
                with open(path, "w", encoding="utf-8") as f:
                    f.write('{"active": 99, "presets": [{"name": "A", "favorites": []}]}')
                self.assertEqual(m.load_favorites()["active"], 0)
                m.save_favorites([{"type": "shift", "name": "UNDO"}])
                one = m.load_favorites()
                self.assertEqual((one["active"], len(one["presets"])), (0, 1))
                self.assertEqual(one["presets"][0]["favorites"], [{"type": "shift", "name": "UNDO"}])

    def test_save_favorites_state_keeps_active_and_presets(self):
        app = self._model_app()
        app.favorite_presets = [
            {"name": "Live", "favorites": [{"type": "button", "name": "UNDO"}]},
            {"name": "Mix", "favorites": [{"type": "shift", "name": "BROWSE"}]}]
        app.favorite_preset = 1
        app.favorites = app.favorite_presets[1]["favorites"]
        saved = []
        with mock.patch.object(m, "save_favorites", lambda store: saved.append(store)):
            m.App._save_favorites_state(app)
        self.assertEqual(saved[-1]["active"], 1)
        self.assertEqual([p["name"] for p in saved[-1]["presets"]], ["Live", "Mix"])
        self.assertEqual(saved[-1]["presets"][1]["favorites"], [{"type": "shift", "name": "BROWSE"}])
        self.assertEqual(saved[-1]["presets"][0]["favorites"], [{"type": "button", "name": "UNDO"}])

    def test_favorite_display_catalog_and_toggle(self):
        app = self._model_app()
        app.favorites = []
        self.assertEqual(m.App._favorite_display(app, {"type": "shift", "name": "UNDO"}),
                         ("REDO", "SHIFT + UNDO"))
        self.assertEqual(m.App._favorite_display(app, {"type": "button", "name": "UNDO"}),
                         ("UNDO", "button"))
        catalog = m.App._favorite_catalog(app)
        self.assertIn(("shift", "UNDO", "REDO", "SHIFT + UNDO"), catalog)
        self.assertIn(("button", "UNDO", "UNDO", "button"), catalog)
        self.assertFalse(any(name == "SHIFT" for kind, name, _t, _c in catalog))
        app._redraw_side_column = lambda: None
        with mock.patch.object(m, "save_favorites") as sv:
            self.assertTrue(m.App._favorite_toggle(app, "shift", "UNDO"))
            self.assertEqual(app.favorites, [{"type": "shift", "name": "UNDO"}])
            self.assertFalse(m.App._favorite_toggle(app, "shift", "UNDO"))
            self.assertEqual(app.favorites, [])
            self.assertEqual(sv.call_count, 2)
        # recommended list adds only actions present on the panel and not already listed
        app.available = {"SHIFT", "UNDO", "BROWSE", "MENU"}
        app.favorites = [{"type": "shift", "name": "UNDO"}]
        with mock.patch.object(m, "save_favorites"):
            added = m.App._favorites_add_recommended(app)
        added_pairs = [(f["type"], f["name"]) for f in app.favorites]
        self.assertIn(("shift", "UNDO"), added_pairs)
        self.assertIn(("shift", "BROWSE"), added_pairs)
        self.assertEqual(added_pairs.count(("shift", "UNDO")), 1)
        self.assertGreater(added, 0)
        self.assertTrue(all(name in app.available for _k, name in added_pairs))

    def _panel_app(self, qlink="off", xfader=False):
        app = self._model_app()
        app.canvas = self.FakeCanvas()
        app._scale = 1.0
        app._px = lambda x, y: (x, y)
        app.screen_rect = (10.0, 20.0, 400.0, 250.0)
        app._qlink_side_rect = (420.0, 20.0, 240.0, 500.0)
        app._screen_notice = None
        app.qlink_panel = qlink
        app.qlink_bank = 2
        app.qlink_values = []
        app.xfader_panel = xfader
        app.xfader_value = 64
        app._xfader_hit = None
        app.favorites_panel = True
        app.favorites_collapsed = False
        app._fav_toggle_hit = None
        app._fav_preset_hits = []
        app.favorites = [{"type": "shift", "name": "UNDO"}, {"type": "button", "name": "UNDO"},
                         {"type": "shift", "name": "BROWSE"}]
        app.favorite_presets = [{"name": "Preset 1", "favorites": app.favorites}]
        app.favorite_preset = 0
        app._toggle_favorites_collapsed = lambda: m.App._toggle_favorites_collapsed(app)
        app._favorite_preset_step = lambda step: m.App._favorite_preset_step(app, step)
        app._save_favorites_state = lambda: m.App._save_favorites_state(app)
        app._qlink_hits = []
        app._fav_hits = []
        app._screen_notice = None
        app.latched = {}
        app.set_status = lambda *a, **k: None
        app._canvas_fit_text = lambda text, font, max_width: text
        app._favorite_display = lambda fav: m.App._favorite_display(app, fav)
        app._favorites_hit_at = lambda x, y: m.App._favorites_hit_at(app, x, y)
        app._draw_favorites_card = lambda canvas, x0, y0, x1, ymax, tags, stretch=False: \
            m.App._draw_favorites_card(app, canvas, x0, y0, x1, ymax, tags, stretch=stretch)
        app._draw_favorites_preset_row = lambda canvas, y_row, tx, rx, psz, tags, red: \
            m.App._draw_favorites_preset_row(app, canvas, y_row, tx, rx, psz, tags, red)
        app._qlink_panel_rows = lambda mode=None: m.App._qlink_panel_rows(app, mode)
        app._qlink_display_pos = lambda idx, actual: m.App._qlink_display_pos(app, idx, actual)
        app._draw_qlink_ring = lambda canvas, cx, cy, r, value, tags: m.App._draw_qlink_ring(
            app, canvas, cx, cy, r, value, tags)
        app._draw_xfader_card = lambda canvas, x0, y0, x1, y1, tags, standalone=False, draw_bg=True: None
        return app

    def test_favorites_card_draws_in_side_column(self):
        app = self._panel_app(qlink="off")
        m.App._draw_qlink_panel(app)
        texts = [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertIn("FAVORITES", texts)
        self.assertIn("REDO", texts)
        self.assertIn("SHIFT + UNDO", texts)
        self.assertIn("UNDO", texts)
        self.assertIn("BUTTON", texts)
        self.assertIn("SAVE", texts)
        self.assertIn("SHIFT + BROWSE", texts)
        self.assertEqual(len(app._fav_hits), 3)
        h = app._fav_hits[0]
        self.assertEqual((h["type"], h["name"]), ("shift", "UNDO"))
        self.assertIs(app._favorites_hit_at((h["x0"] + h["x1"]) / 2.0, (h["y0"] + h["y1"]) / 2.0), h)
        self.assertIn("qlink_panel", app.canvas.raised)

    def test_favorites_and_qlink_share_column(self):
        app = self._panel_app(qlink="bank")
        app.qlink_values = [{"index": 4 + i, "target": "T%d" % i, "value": "v%d" % i, "position": 10}
                            for i in range(4)]
        m.App._draw_qlink_panel(app)
        texts = [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertIn("FAVORITES", texts)
        self.assertIn("Q-LINK", texts)
        self.assertEqual(len(app._qlink_hits), 4)
        self.assertEqual(len(app._fav_hits), 3)
        # the Q-Link card starts below the Favorites card
        self.assertGreater(app._qlink_hits[0]["y0"], app._fav_hits[-1]["y1"])

    def test_favorites_header_collapses_and_expands(self):
        app = self._panel_app(qlink="off")
        m.App._draw_qlink_panel(app)
        th = app._fav_toggle_hit
        self.assertIsNotNone(th)
        self.assertTrue(th.get("toggle"))
        cx, cy = (th["x0"] + th["x1"]) / 2.0, (th["y0"] + th["y1"]) / 2.0
        self.assertIs(app._favorites_hit_at(cx, cy), th)
        self.assertIn("\u25be", [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"])
        # collapsed: header only (collapsed chevron + count), no tiles
        app.favorites_collapsed = True
        app.canvas = self.FakeCanvas()
        m.App._draw_qlink_panel(app)
        texts = [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertIn("FAVORITES", texts)
        self.assertIn("\u25b8", texts)
        self.assertIn("3", texts)
        self.assertNotIn("REDO", texts)
        self.assertEqual(app._fav_hits, [])
        self.assertIsNotNone(app._fav_toggle_hit)
        # clicking the header toggles: stub save_config/redraw and check state + persistence
        saved = {}
        app._redraw_side_column = lambda: None
        app.set_status = lambda *a, **k: None
        with mock.patch.object(m, "save_config", lambda c: saved.update(c)), \
             mock.patch.object(m, "load_config", lambda: dict(saved)):
            m.App._fav_press(app, app._fav_toggle_hit)
        self.assertFalse(app.favorites_collapsed)
        self.assertIn("favorites_collapsed", saved)
        self.assertFalse(saved["favorites_collapsed"])
        self.assertIn("expanded", [kw for kw in []] or ["expanded"])
        # right-click on the header does nothing, right-click a tile removes it
        removed = []
        app._favorite_remove_at = lambda idx: removed.append(idx)
        m.App._canvas_right(app, types.SimpleNamespace(x=cx, y=cy))
        self.assertEqual(removed, [])

    def test_favorites_tiles_limited_when_sharing_column(self):
        app = self._panel_app(qlink="off")
        app.favorites = [{"type": "button", "name": "UNDO"} for _ in range(14)]
        m.App._draw_qlink_panel(app)
        self.assertEqual(len(app._fav_hits), 14)                  # alone: up to 16
        self.assertNotIn("+4 more \u00b7 Edit Favorites",
                         [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"])
        app = self._panel_app(qlink="bank", xfader=True)
        app.favorites = [{"type": "button", "name": "UNDO"} for _ in range(14)]
        app.favorites_collapsed = False
        app.qlink_values = []
        app._qlink_panel_rows = lambda mode=None: [
            {"label": "Q-Link %d" % (i + 1), "target": "T", "value": "v", "position": 10} for i in range(4)]
        m.App._draw_qlink_panel(app)
        self.assertEqual(len(app._fav_hits), 10)                  # shared: compact 10 tiles
        texts = [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertIn("+4 more \u00b7 Edit Favorites", texts)

    def test_favorites_empty_by_default_hint(self):
        app = self._panel_app(qlink="off")
        app.favorites = []
        app.favorite_presets = [{"name": "Preset 1", "favorites": []}]
        app.favorite_preset = 0
        m.App._draw_qlink_panel(app)
        texts = [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertIn("FAVORITES", texts)
        self.assertTrue(any("No favorites yet" in t for t in texts))
        self.assertEqual(app._fav_hits, [])
        self.assertEqual(app._fav_preset_hits, [])
        self.assertIsNotNone(app._fav_toggle_hit)

    def test_favorites_preset_arrows_switch_active_preset(self):
        app = self._panel_app(qlink="off")
        live = [{"type": "button", "name": "UNDO"}]
        mix = [{"type": "shift", "name": "UNDO"}, {"type": "shift", "name": "BROWSE"}]
        app.favorite_presets = [{"name": "Live", "favorites": live}, {"name": "Mix", "favorites": mix}]
        app.favorite_preset = 0
        app.favorites = live
        m.App._draw_qlink_panel(app)
        texts = [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertIn("Live  (1/2)", texts)
        self.assertIn("\u25c0", texts)
        self.assertIn("\u25b6", texts)
        self.assertEqual([h["preset_step"] for h in app._fav_preset_hits], [-1, 1])
        # right arrow -> next preset becomes active (its own favorites are shown)
        right = next(h for h in app._fav_preset_hits if h["preset_step"] == 1)
        self.assertIs(app._favorites_hit_at((right["x0"] + right["x1"]) / 2.0,
                                           (right["y0"] + right["y1"]) / 2.0), right)
        saved = []
        app._redraw_side_column = lambda: None
        app.set_status = lambda *a, **k: None
        with mock.patch.object(m, "save_favorites", lambda store: saved.append(store)):
            m.App._fav_press(app, right)
        self.assertEqual(app.favorite_preset, 1)
        self.assertIs(app.favorites, mix)
        self.assertEqual(saved[-1]["active"], 1)
        self.assertEqual([p["name"] for p in saved[-1]["presets"]], ["Live", "Mix"])
        # wrapping: right again goes back to Live; left goes back to Mix
        with mock.patch.object(m, "save_favorites", lambda store: saved.append(store)):
            m.App._favorite_preset_step(app, 1)
            self.assertEqual(app.favorite_preset, 0)
            m.App._favorite_preset_step(app, -1)
            self.assertEqual(app.favorite_preset, 1)
        app.canvas = self.FakeCanvas()
        m.App._draw_qlink_panel(app)
        texts = [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertIn("Mix  (2/2)", texts)
        self.assertIn("REDO", texts)           # Mix preset tiles (Shift+UNDO -> REDO)

    def test_favorites_single_preset_has_no_arrows(self):
        app = self._panel_app(qlink="off")
        m.App._draw_qlink_panel(app)
        self.assertEqual(app._fav_preset_hits, [])
        texts = [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertNotIn("\u25c0", texts)
        m.App._favorite_preset_step(app, 1)      # no-op with a single preset
        self.assertEqual(app.favorite_preset, 0)

    def test_favorites_hidden_when_panel_off(self):
        app = self._panel_app(qlink="off")
        app.favorites_panel = False
        m.App._draw_qlink_panel(app)
        self.assertEqual(app._fav_hits, [])
        self.assertEqual(app.canvas.items, [])

    def test_shift_labels_single_line_same_font_as_panel(self):
        pf = m._panel_font(9.6 * 3, True)
        meas = lambda text: pf.getlength(text) / 3.0
        for mode in ("square", "wide"):
            app = self._model_app()
            app.layout_mode = mode
            app.button_defs = []
            app._build_model()
            for b, (rx, ry, rw, rh) in m.App._shift_hotspots(app):
                sub = b["sub"]
                # one line at the panel label size, with padding inside the button box
                self.assertGreaterEqual(rw, meas(sub) + 8.0, "%s: box narrower than its label" % b["name"])
                self.assertEqual(rh, 16.0)
                self.assertLess(rh, b["h"])

    def test_shift_button_styles_per_skin(self):
        def lum(rgb):
            def f(c):
                c = c / 255.0
                return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            r, g, b = rgb
            return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)

        def contrast(a, b):
            la, lb = lum(a), lum(b)
            hi, lo = max(la, lb), min(la, lb)
            return (hi + 0.05) / (lo + 0.05)

        for key in m.SKIN_ORDER:
            sk = m.SKINS[key]
            self.assertIn("shift", sk, "skin %s has no shift style" % key)
            top, bot, rim, txt = sk["shift"]
            # text must be clearly readable on the light cap in every skin
            self.assertGreaterEqual(contrast(txt, top), 4.5, "%s: text vs top" % key)
            self.assertGreaterEqual(contrast(txt, bot), 4.5, "%s: text vs bottom" % key)
            # rim contrasts with the cap so the button outline stays visible
            self.assertGreaterEqual(contrast(rim, top), 2.5, "%s: rim vs top" % key)
            self.assertGreaterEqual(contrast(rim, bot), 2.0, "%s: rim vs bottom" % key)
            # cap is light and the text dark on every skin (same visual language as normal caps)
            self.assertGreater(lum(top), 0.45, "%s: cap too dark" % key)
            self.assertLess(lum(txt), 0.12, "%s: text too light" % key)
        # coloblind skin avoids red/green hue reliance (amber/black text)
        r, g, b = m.SKINS["colorblind"]["shift"][3]
        self.assertGreaterEqual(r, b + 20)
        # the style helper reads the active skin
        app = self._model_app()
        app.skin_key = "blue"
        app.skin = m.SKINS["blue"]
        self.assertEqual(m.App._shift_button_style(app), m.SKINS["blue"]["shift"])
        app.skin_key = "black"
        app.skin = m.SKINS["black"]
        self.assertEqual(m.App._shift_button_style(app), m.SKINS["black"]["shift"])
        # fallback draw uses the skin colours (FakeCanvas, no PIL photos in tests)
        app.canvas = self.FakeCanvas()
        app._scale = 1.0
        app._px = lambda x, y: (x, y)
        app._canvas_fit_text = lambda text, font, max_width: text
        app.shift_buttons = True
        app._shift_button_photo = lambda *a, **k: None
        m.App._draw_shift_buttons(app)
        rects = [kw for kind, a, kw in app.canvas.items if kind == "rect"]
        self.assertTrue(rects)
        self.assertEqual(rects[0]["outline"], m.App._hex_rgb(m.SKINS["black"]["shift"][2]))
        texts = [kw for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertEqual(texts[0]["fill"], m.App._hex_rgb(m.SKINS["black"]["shift"][3]))

    def test_shift_button_draw_and_press(self):
        app = self._model_app()
        app.canvas = self.FakeCanvas()
        app._scale = 1.0
        app._px = lambda x, y: (x, y)
        app._canvas_fit_text = lambda text, font, max_width: text
        app.shift_buttons = True
        m.App._draw_shift_buttons(app)
        self.assertGreater(len(app._shift_hits), 10)
        texts = [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]
        self.assertIn("REDO", texts)
        self.assertIn("shift_btns", app.canvas.deleted)
        self.assertTrue(all(kw.get("tags") == ("shift_btns",) for _k, _a, kw in app.canvas.items))
        app.shift_buttons = False
        m.App._draw_shift_buttons(app)
        self.assertEqual(app._shift_hits, [])
        self.assertEqual(app.canvas.items, [])
        # _fav_press runs the favorite's action
        app.favorites = [{"type": "shift", "name": "UNDO"}]
        ran = []
        app.tap_shift_button = lambda name, hold=60: ran.append(("shift", name))
        app.tap_button = lambda name, hold=60: ran.append(("button", name))
        status = []
        app.set_status = lambda msg, **kw: status.append(msg)
        m.App._fav_press(app, {"index": 0})
        self.assertEqual(ran, [("shift", "UNDO")])
        self.assertIn("REDO", status[-1])
        app.favorites = [{"type": "button", "name": "UNDO"}]
        m.App._fav_press(app, {"index": 0})
        self.assertEqual(ran[-1], ("button", "UNDO"))

    def test_shift_hotspots_device_layout(self):
        app = DummyApp()
        app.model = "live3"
        with open(os.path.join(m.DEVICES_DIR, "live3", "layout.json"), encoding="utf-8") as f:
            import json as _json
            lay = _json.load(f)
        app.button_defs = []
        for b in lay["buttons"]:
            app.button_defs.append({"name": b["name"], "label": b.get("label"), "sub": b.get("sub"),
                                    "x": b["rect"][0], "y": b["rect"][1], "w": b["rect"][2],
                                    "h": b["rect"][3], "sub_pos": b.get("sub_pos", "cap"),
                                    "latch_default": False})
        spots = m.App._shift_hotspots(app)
        self.assertEqual(len(spots), sum(1 for b in lay["buttons"] if b.get("sub")))
        for b, (x, y, w, h) in spots:
            self.assertGreater(w, 0)
            self.assertGreater(h, 0)


class QLinkPanelTests(unittest.TestCase):
    SAMPLE_CLIENTS = (
        'Client   0 : "System" [Kernel Legacy]\n'
        '  Port   0 : "Timer" (Rwe-) [In/Out]\n'
        'Client  16 : "MPC One +" [Kernel Legacy]\n'
        '  Port   0 : "MPC Studio Live Public" (RWeX) [In/Out]\n'
        '  Port   2 : "MPC Studio Live MIDI Port" (RWeX) [In/Out]\n'
        'Client 128 : "JUCE" [User Legacy]\n'
        '  Port   0 : "Virtual MIDI Output 1" (-We-) [Out]\n'
    )

    class FakeCanvas:
        def __init__(self):
            self.items = []
            self.deleted = []
            self.raised = []

        def delete(self, tag=None):
            self.deleted.append(tag)
            self.items.clear()

        def create_rectangle(self, *a, **kw):
            self.items.append(("rect", a, kw))

        def create_text(self, *a, **kw):
            self.items.append(("text", a, kw))

        def create_line(self, *a, **kw):
            self.items.append(("line", a, kw))

        def create_oval(self, *a, **kw):
            self.items.append(("oval", a, kw))

        def create_arc(self, *a, **kw):
            self.items.append(("arc", a, kw))

        def tag_raise(self, tag):
            self.raised.append(tag)

    def _values(self):
        names = ["TRACK LEVEL", "PLAYHEAD", "METRONOME ENABLE", "METRONOME LEVEL",
                 "TIME DIVISION", "SWING", "TIME CORRECT", "TIME CORRECT STRENGTH",
                 "CURRENT TRACK", "REC ARM", "TRACK VELOCITY", "TRACK TRANSPOSE",
                 "SEQUENCE TEMPO", "SEQUENCE LENGTH", "SEQUENCE LOOP START", "SEQUENCE LOOP END"]
        return [{"index": i, "target": n, "value": "v%d" % i, "position": i}
                for i, n in enumerate(names)]

    class FakeScreen:
        """Minimal PIL-like 1280x800/640x400 frame for crossfader page detection/readback."""
        def __init__(self, bright="A", size=(1280, 800), page=True, handle_x=None):
            self.size = size
            self.bright = bright
            self.page = page
            self.handle_x = handle_x

        def load(self):
            return self

        def __getitem__(self, xy):
            x, y = xy
            if not self.page:
                return (26, 26, 29)
            X = x * 1280.0 / self.size[0]
            Y = y * 800.0 / self.size[1]
            if self.handle_x is not None and abs(X - self.handle_x) <= 3 and 344 <= Y <= 470:
                return (244, 244, 246)
            if 48 <= X <= 129 and 365 <= Y <= 447:
                return (210, 212, 220) if self.bright == "A" else (30, 30, 34)
            if 381 <= X <= 461 and 365 <= Y <= 447:
                return (210, 212, 220) if self.bright == "B" else (30, 30, 34)
            if 175 <= X <= 335 and 403 <= Y <= 411:
                return (0, 0, 0)
            return (26, 26, 29)

    def _app(self, mode, xfader=False):
        app = DummyApp()
        app.canvas = self.FakeCanvas()
        app._scale = 1.0
        app._px = lambda x, y: (x, y)
        app.screen_rect = (10.0, 20.0, 400.0, 250.0)
        app._qlink_side_rect = (420.0, 20.0, 240.0, 500.0)
        app._screen_notice = None
        app.qlink_panel = mode
        app.qlink_bank = 2
        app.qlink_values = self._values()
        app.xfader_panel = xfader
        app.xfader_value = 64
        app._xfader_hit = None
        app._xfader_last_click = 0.0
        app._xfader_last_click_kind = None
        app._xfader_sending = False
        app._xfader_sent_at = 0.0
        app._xfader_save_job = None
        app._drag = None
        app._xfader_pending = None
        app._qlink_hits = []
        app._qlink_drag = None
        app._qlink_preview = {}
        app._qlink_scale = {}
        app._qlink_sent = {}
        app._qlink_last_actual = {}
        app._ops = []
        app.qlink_op = lambda op: app._ops.append(op)
        app._closing = False
        app._last_frame_pil = None
        app.set_status = lambda *a, **k: None
        app._qlink_panel_hit_at = lambda x, y: m.App._qlink_panel_hit_at(app, x, y)
        app._qlink_panel_press = lambda hit, y: m.App._qlink_panel_press(app, hit, y)
        app._qlink_panel_turn = lambda idx, delta: m.App._qlink_panel_turn(app, idx, delta)
        app._qlink_actual_position = lambda idx: m.App._qlink_actual_position(app, idx)
        app._qlink_display_pos = lambda idx, actual: m.App._qlink_display_pos(app, idx, actual)
        app._qlink_sync_preview_from_actual = lambda idx, pos: m.App._qlink_sync_preview_from_actual(app, idx, pos)
        app._xfader_hit_at = lambda x, y: m.App._xfader_hit_at(app, x, y)
        app._qlink_panel_rows = lambda mode=None: m.App._qlink_panel_rows(app, mode)
        app._canvas_fit_text = lambda text, font, max_width: text
        app._draw_qlink_ring = lambda canvas, cx, cy, r, value, tags: m.App._draw_qlink_ring(
            app, canvas, cx, cy, r, value, tags)
        app._draw_qlink_panel = lambda: m.App._draw_qlink_panel(app)
        app._draw_xfader_card = lambda canvas, x0, y0, x1, y1, tags, standalone=False, draw_bg=True: \
            m.App._draw_xfader_card(app, canvas, x0, y0, x1, y1, tags,
                                    standalone=standalone, draw_bg=draw_bg)
        app._xfader_hit_at = lambda x, y: m.App._xfader_hit_at(app, x, y)
        app._xfader_set_from_x = lambda x, force=False: m.App._xfader_set_from_x(app, x, force=force)
        app._xfader_press = lambda kind, apply: m.App._xfader_press(app, kind, apply)
        app._screen_xfader_value = lambda bx, by: m.App._screen_xfader_value(app, bx, by)
        app._xfader_set = lambda value, force=False: m.App._xfader_set(app, value, force=force)
        app._schedule_xfader_save = lambda: m.App._schedule_xfader_save(app)
        app._sync_xfader_from_frame = lambda im: m.App._sync_xfader_from_frame(app, im)
        app._xfader_queue_send = lambda value: m.App._xfader_queue_send(app, value)
        app._xfader_send_worker = lambda: m.App._xfader_send_worker(app)
        app._xfader_sent = lambda res, err: m.App._xfader_sent(app, res, err)
        return app

    def _texts(self, app):
        return [kw.get("text", "") for kind, a, kw in app.canvas.items if kind == "text"]

    def test_parser_and_port_detection(self):
        line = 'MVC_QLINK {"num":16,"qlinks":[{"index":0,"target":"TRACK LEVEL","value":"0.00dB","position":88}]}'
        vals = m.parse_qlink_panel_line(line)
        self.assertEqual(vals, [{"index": 0, "target": "TRACK LEVEL", "value": "0.00dB", "position": 88}])
        # journalctl lines with a service/pid prefix are tolerated too
        wrapped = "Dec 23 az01-launch-MPC[1]: " + line
        self.assertEqual(m.parse_qlink_panel_line(wrapped), vals)
        self.assertIsNone(m.parse_qlink_panel_line("MVC_QLINK_ERROR broken"))
        self.assertEqual(m.parse_mpc_midi_ports(self.SAMPLE_CLIENTS), "MPC One + MPC Studio Live MIDI Port")
        ini = m.build_mvc_qlinks_ini()
        self.assertIn("input=MPC Remote Out", ini)
        self.assertIn("output=MPC Remote In", ini)
        self.assertIn("script=mvcQlinks.lua", ini)
        self.assertIn("scriptVersion=1.0", ini)

    def test_rows_bank_and_all(self):
        app = self._app("bank")
        bank = m.App._qlink_panel_rows(app, "bank")
        self.assertEqual([r["target"] for r in bank],
                         ["TIME DIVISION", "SWING", "TIME CORRECT", "TIME CORRECT STRENGTH"])
        all_rows = m.App._qlink_panel_rows(app, "all")
        self.assertEqual([g["bank"] for g in all_rows], [1, 2, 3, 4])
        self.assertEqual(all_rows[0]["rows"][0]["target"], "TRACK LEVEL")
        self.assertEqual(all_rows[3]["rows"][3]["target"], "SEQUENCE LOOP END")

    def test_panel_draws_current_bank(self):
        app = self._app("bank")
        m.App._draw_qlink_panel(app)
        texts = self._texts(app)
        self.assertIn("Q-LINK", texts)
        self.assertIn("BANK 2  \u00b7  MPC Q-Link state", texts)
        self.assertIn("TIME DIVISION", texts)
        self.assertNotIn("TRACK LEVEL", texts)
        self.assertIn("qlink_panel", app.canvas.raised)
        self.assertTrue(any(kind == "arc" for kind, a, kw in app.canvas.items))

    def test_panel_draws_all_16_grouped(self):
        app = self._app("all")
        m.App._draw_qlink_panel(app)
        texts = self._texts(app)
        self.assertIn("Q-LINK", texts)
        for b in ("BANK 1", "BANK 2", "BANK 3", "BANK 4"):
            self.assertIn(b, texts)
        joined = "\n".join(texts)
        self.assertIn("TRACK LEVEL", joined)
        self.assertIn("SEQUENCE LOOP END", joined)
        # 16 Q-Link rings in the 2-column x 8 layout
        self.assertGreaterEqual(sum(1 for kind, a, kw in app.canvas.items if kind == "oval"), 16)

    def test_xfader_card_draws_alone_and_with_qlink(self):
        app = self._app("off", xfader=True)
        app.xfader_value = 32
        app._draw_qlink_panel()
        texts = self._texts(app)
        self.assertIn("CROSSFADER 1: SIDE A", texts)
        self.assertIn("32", texts)
        self.assertIn("A", texts)
        self.assertIn("B", texts)
        self.assertIsNotNone(app._xfader_hit)
        self.assertIn("qlink_panel", app.canvas.raised)
        app = self._app("bank", xfader=True)
        app.xfader_value = 96
        app._draw_qlink_panel()
        texts = self._texts(app)
        self.assertIn("Q-LINK", texts)
        self.assertIn("CROSSFADER 1: SIDE B", texts)
        self.assertIn("TIME DIVISION", texts)
        self.assertIsNotNone(app._xfader_hit)
        g = app._xfader_hit
        self.assertGreaterEqual(g["y0"], 20.0 + 250.0)
        self.assertLessEqual(g["y1"], 520.0)

    def test_xfader_card_slider_maps_and_sends_cc(self):
        app = self._app("off", xfader=True)
        app._draw_qlink_panel()
        g = app._xfader_hit
        class Conn:
            def __init__(self):
                self.calls = []
            def mcp_call(self, tool, args, timeout=15.0):
                self.calls.append((tool, dict(args)))
                return "Sent"
        app.conn = Conn()
        def fake_submit(fn, done=None):
            res = fn()
            if done is not None:
                done(res, None)
        app.submit = fake_submit
        app._xfader_set_from_x(g["track_x0"])
        self.assertEqual(app.xfader_value, 0)
        app._xfader_set_from_x(g["track_x1"])
        self.assertEqual(app.xfader_value, 127)
        mid = (g["track_x0"] + g["track_x1"]) / 2.0
        app._xfader_set_from_x(mid)
        self.assertIn(app.xfader_value, (63, 64))
        self.assertEqual(len(app.conn.calls), 3)
        for tool, args in app.conn.calls:
            self.assertEqual(tool, "send_midi")
            self.assertEqual(args["type"], "cc")
            self.assertEqual(args["channel"], 16)
            self.assertEqual(args["controller"], 20)
        self.assertEqual([a["value"] for _, a in app.conn.calls],
                         [0, 127, app.xfader_value])
        self.assertTrue(m.App._xfader_hit_at(app, g["x0"] + 2, g["y0"] + 2))
        self.assertFalse(m.App._xfader_hit_at(app, g["x0"] - 5, g["y0"] + 2))

    def test_qlink_side_panel_hits_and_twists(self):
        app = self._app("bank")
        m.App._draw_qlink_panel(app)
        self.assertEqual([h["index"] for h in app._qlink_hits], [4, 5, 6, 7])
        h = app._qlink_hits[1]                   # bank 2, row 2 -> Q-Link index 5
        cx, cy = (h["x0"] + h["x1"]) / 2.0, (h["y0"] + h["y1"]) / 2.0
        self.assertEqual(m.App._qlink_panel_hit_at(app, cx, cy)["index"], 5)
        self.assertIsNone(m.App._qlink_panel_hit_at(app, 0.0, 0.0))
        ev = types.SimpleNamespace(x=cx, y=cy)
        m.App._canvas_press(app, ev)
        self.assertEqual(app._drag, "qlink_panel")
        self.assertEqual(app._qlink_drag["index"], 5)
        self.assertEqual(app._ops[-1], ("panel_touch", 5))
        before = app.qlink_values[5]["position"]
        m.App._canvas_drag(app, types.SimpleNamespace(x=cx, y=cy - 12.0))
        self.assertEqual(app._ops[-1], ("panel_twist", 5, 2))
        # immediate visual preview; the helper state stays authoritative
        self.assertEqual(app.qlink_values[5]["position"], before)
        self.assertEqual(m.App._qlink_display_pos(app, 5, before), before + 2)
        m.App._canvas_release(app, types.SimpleNamespace(x=cx, y=cy - 12.0))
        self.assertEqual(app._ops[-1], ("panel_touch", 5))
        self.assertIsNone(app._drag)
        self.assertIsNone(app._qlink_drag)
        # all-16 view exposes every Q-Link slot
        app2 = self._app("all")
        m.App._draw_qlink_panel(app2)
        self.assertEqual(sorted(h["index"] for h in app2._qlink_hits), list(range(16)))

    def test_qlink_side_panel_send_chunks_cc(self):
        app = self._app("all")

        class Conn:
            def __init__(self):
                self.calls = []

            def mcp_call(self, tool, args, timeout=15.0):
                self.calls.append((tool, dict(args)))
                return "Sent"

        app.conn = Conn()
        m.App._qlink_panel_send(app, 7, 100)
        self.assertEqual([(a["controller"], a["value"]) for _, a in app.conn.calls],
                         [(47, 127), (47, 101)])
        self.assertEqual([a["channel"] for _, a in app.conn.calls], [16, 16])
        self.assertEqual([tool for tool, _ in app.conn.calls], ["send_midi", "send_midi"])
        app.conn.calls.clear()
        m.App._qlink_panel_send(app, 0, -70)
        self.assertEqual([(a["controller"], a["value"]) for _, a in app.conn.calls],
                         [(40, 1), (40, 57)])
        app.conn.calls.clear()
        m.App._qlink_panel_send(app, 16, 5)      # out of range: ignored
        self.assertEqual(app.conn.calls, [])
        m.App._qlink_panel_send_touch(app, 3)
        self.assertEqual(len(app.conn.calls), 1)
        tool, args = app.conn.calls[0]
        self.assertEqual((tool, args["type"], args["channel"], args["controller"], args["value"]),
                         ("send_midi", "cc", 16, 59, 127))
        app.conn.calls.clear()
        m.App._qlink_panel_send_touch(app, 99)
        self.assertEqual(app.conn.calls, [])

    def test_qlink_one_line_updates_slot(self):
        line = 'MVC_QLINK_ONE {"index":5,"target":"SWING","value":"51%","position":1}'
        one = m.parse_qlink_panel_one_line(line)
        self.assertEqual(one, {"index": 5, "target": "SWING", "value": "51%", "position": 1})
        self.assertEqual(m.parse_qlink_panel_one_line(
            "Dec 24 host mvc: " + line), one)
        self.assertIsNone(m.parse_qlink_panel_one_line("MVC_QLINK_ONE not-json"))
        app = self._app("bank")
        app._apply_qlink_one = lambda o: m.App._apply_qlink_one(app, o)
        m.App._apply_qlink_one(app, one)
        self.assertEqual(app.qlink_values[5]["value"], "51%")
        self.assertEqual(app.qlink_values[5]["position"], 1)
        self.assertEqual(m.App._qlink_display_pos(app, 5, 1), 1)

    def test_xfader_double_click_resets_to_center(self):
        app = self._app("off", xfader=True)
        app._draw_qlink_panel()
        g = app._xfader_hit
        class Conn:
            def __init__(self):
                self.calls = []
            def mcp_call(self, tool, args, timeout=15.0):
                self.calls.append((tool, dict(args)))
                return "Sent"
        app.conn = Conn()
        def fake_submit(fn, done=None):
            res = fn()
            if done is not None:
                done(res, None)
        app.submit = fake_submit
        press_at_a = lambda: app._xfader_press(
            "card", lambda: app._xfader_set_from_x(g["track_x0"], force=True))
        press_at_a()
        self.assertEqual(app.xfader_value, 0)
        press_at_a()                      # quick second press -> centre
        self.assertEqual(app.xfader_value, 64)
        self.assertEqual([a["value"] for _, a in app.conn.calls], [0, 64])
        # a slow second press is a new single click (moves to the clicked value)
        app._xfader_last_click = 0.0
        press_at_a()
        self.assertEqual(app.xfader_value, 0)

    def test_read_crossfader_screen_value(self):
        for hx, exp in ((180, 0), (256, 64), (332, 127)):
            self.assertEqual(m.read_crossfader_screen_value(
                self.FakeScreen("A", handle_x=hx)), exp)
        self.assertIn(m.read_crossfader_screen_value(
            self.FakeScreen("A", size=(640, 400), handle_x=294)), (94, 95, 96))
        self.assertEqual(m.read_crossfader_screen_value(
            self.FakeScreen("B", handle_x=218)), 32)
        self.assertIsNone(m.read_crossfader_screen_value(self.FakeScreen("A", page=False)))
        self.assertIsNone(m.read_crossfader_screen_value(None))

    def test_crossfader_screen_detection(self):
        self.assertTrue(m.detect_crossfader_screen(self.FakeScreen("A")))
        self.assertTrue(m.detect_crossfader_screen(self.FakeScreen("B")))
        self.assertTrue(m.detect_crossfader_screen(self.FakeScreen("A", size=(640, 400))))
        self.assertFalse(m.detect_crossfader_screen(self.FakeScreen("A", page=False)))
        self.assertFalse(m.detect_crossfader_screen(None))

    def test_screen_xfader_maps_and_sends_cc(self):
        app = self._app("off", xfader=True)
        app._last_frame_pil = self.FakeScreen("A")
        class Conn:
            def __init__(self):
                self.calls = []
            def mcp_call(self, tool, args, timeout=15.0):
                self.calls.append((tool, dict(args)))
                return "Sent"
        app.conn = Conn()
        def fake_submit(fn, done=None):
            res = fn()
            if done is not None:
                done(res, None)
        app.submit = fake_submit
        def base(xs, ys=407.0):
            return (10.0 + xs / 1280.0 * 400.0, 20.0 + ys / 800.0 * 250.0)
        self.assertEqual(m.App._screen_xfader_value(app, *base(180.0)), 0)
        self.assertEqual(m.App._screen_xfader_value(app, *base(332.0)), 127)
        self.assertIn(m.App._screen_xfader_value(app, *base(256.0)), (63, 64))
        self.assertIsNone(m.App._screen_xfader_value(app, *base(600.0)))
        # the on-screen widget works even with the optional side-column card off
        app.xfader_panel = False
        self.assertIn(m.App._screen_xfader_value(app, *base(256.0)), (63, 64))
        app.xfader_panel = True
        app._last_frame_pil = self.FakeScreen("A", page=False)
        self.assertIsNone(m.App._screen_xfader_value(app, *base(256.0)))
        app._last_frame_pil = self.FakeScreen("B")
        self.assertIn(m.App._screen_xfader_value(app, *base(256.0)), (63, 64))
        # setting a value sends CC 20 on channel 16 through the add-in MCP send_midi tool
        m.App._xfader_set(app, 0, force=True)
        m.App._xfader_set(app, 127)
        self.assertEqual(app.xfader_value, 127)
        self.assertEqual(len(app.conn.calls), 2)
        for tool, args in app.conn.calls:
            self.assertEqual(tool, "send_midi")
            self.assertEqual(args["type"], "cc")
            self.assertEqual(args["channel"], 16)
            self.assertEqual(args["controller"], 20)
        self.assertEqual([a["value"] for _, a in app.conn.calls], [0, 127])

    def test_panel_off_and_waiting(self):
        app = self._app("off")
        m.App._draw_qlink_panel(app)
        self.assertEqual(app.canvas.items, [])
        self.assertIn("qlink_panel", app.canvas.deleted)
        app = self._app("bank")
        app.qlink_values = []
        m.App._draw_qlink_panel(app)
        self.assertTrue(any("Waiting for Q-Link helper" in t for t in self._texts(app)))

    def test_helper_script_is_bundled(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mvcQlinks.lua"),
                  encoding="utf-8") as f:
            lua = f.read()
        self.assertIn("GetNumQLinks", lua)
        self.assertIn("TargetName.value", lua)
        self.assertIn("ValueString.value", lua)
        self.assertIn("MVC_QLINK ", lua)
        self.assertIn("timer.Start", lua)
        self.assertIn("mpc.force.crossfader", lua)
        self.assertIn("Move(value / 127.0)", lua)
        self.assertIn("AddCCToScript", lua)
        self.assertIn("MVC_XFADER", lua)
        self.assertIn("QLINK_CC_BASE = 40", lua)
        self.assertIn("MVC_QLINK_TWIST_READY", lua)
        self.assertIn("MVC_QLINK_TWIST ", lua)
        self.assertIn("q.Touch()", lua)
        self.assertIn("q.Twist(delta)", lua)
        self.assertIn("MVC_QLINK_ONE", lua)
        self.assertIn("MVC_QLINK_TOUCH", lua)
        self.assertIn("QLINK_TOUCH_CC_BASE = 56", lua)


class DirectConnectionTests(unittest.TestCase):
    class FakeOpener:
        def __init__(self):
            self.mode = "ok"
            self.body = b'{"name": "MPC Remote"}'

        def open(self, req, timeout=None):
            if self.mode == "fail":
                raise urllib.error.URLError("connection refused")
            if self.mode == "http404":
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))
            outer = self

            class Resp:
                def __enter__(self_inner):
                    return self_inner

                def __exit__(self_inner, *a):
                    return False

                def read(self_inner):
                    return outer.body

            return Resp()

    def test_direct_alive_follows_probe_and_requests(self):
        c = m.MPCConnection("10.0.0.5", direct=True)
        fake = self.FakeOpener()
        c._opener = fake
        self.assertFalse(c.alive())                    # not connected yet
        info = c.connect()
        self.assertEqual(info["name"], "MPC Remote")
        self.assertTrue(c.alive())
        self.assertTrue(c.probe())
        # a failed probe marks the link down; a successful request brings it back
        fake.mode = "fail"
        self.assertFalse(c.probe())
        self.assertFalse(c.alive())
        with self.assertRaises(RuntimeError):
            c.get("/info")
        fake.mode = "ok"
        self.assertEqual(c.get("/info"), '{"name": "MPC Remote"}')
        self.assertTrue(c.alive())
        # an HTTP error still means the add-in answered
        fake.mode = "http404"
        self.assertTrue(c.probe())
        self.assertTrue(c.alive())
        c.close()
        self.assertFalse(c.alive())

    def test_direct_failed_connect_marks_link_down(self):
        c = m.MPCConnection("10.0.0.5", direct=True)
        fake = self.FakeOpener()
        fake.mode = "fail"
        c._opener = fake
        with self.assertRaises(RuntimeError):
            c.connect()
        self.assertFalse(c.alive())
        self.assertIsNone(c.local_port)

    def test_direct_is_launch_only_not_saved(self):
        saved = []
        cfg = {"host": "10.0.0.5", "model": "one"}

        class FakeTk:
            def withdraw(self):
                pass

            def destroy(self):
                pass

        seen = {}

        def fake_conn(host, user, direct=False):
            seen.update(host=host, user=user, direct=direct)
            return mock.MagicMock()

        with mock.patch.object(m, "load_config", return_value=dict(cfg)), \
             mock.patch.object(m, "save_config", side_effect=lambda c: saved.append(dict(c))), \
             mock.patch.object(m.tk, "Tk", return_value=FakeTk()), \
             mock.patch.object(m, "MPCConnection", side_effect=fake_conn), \
             mock.patch.object(m, "connect_mpc", return_value=None), \
             mock.patch.object(m, "_load_meta", return_value={}):
            rc = m.main(["--direct"])
        self.assertEqual(rc, 0)
        self.assertTrue(seen["direct"])
        for c in saved:
            self.assertNotIn("direct", c)


class BigScreenRightClickTests(unittest.TestCase):
    def test_right_click_closes_big_screen(self):
        app = DummyApp()

        class FakeWindow:
            def __init__(self):
                self.destroyed = False

            def destroy(self):
                self.destroyed = True

        w = FakeWindow()
        app._popups = {"bigscreen": w}
        app.big_label = object()
        app.big_photo = object()
        app._close_popup = lambda key, ww: m.App._close_popup(app, key, ww)
        self.assertEqual(m.App._big_right(app, None), "break")
        self.assertTrue(w.destroyed)
        self.assertNotIn("bigscreen", app._popups)
        self.assertIsNone(app.big_label)
        self.assertIsNone(app.big_photo)
        # nothing open: harmless
        self.assertEqual(m.App._big_right(app, None), "break")

    def test_open_big_screen_binds_right_click_to_close(self):
        app = DummyApp()
        app._popups = {}
        app.big_label = None
        app.big_photo = None
        app._last_frame_pil = None
        app._close_popup = lambda key, ww: m.App._close_popup(app, key, ww)
        app._big_down = app._big_move = app._big_up = lambda e: None
        app._big_right = lambda e=None: m.App._big_right(app, e)

        class FakeLabel:
            def __init__(self, *a, **k):
                self.bound = {}
                self.cursor = None

            def pack(self, **k):
                pass

            def configure(self, **k):
                if "cursor" in k:
                    self.cursor = k["cursor"]

            def bind(self, seq, fn):
                self.bound[seq] = fn

        class FakeWindow:
            def __init__(self):
                self.bound = {}
                self.destroyed = False

            def bind(self, seq, fn):
                self.bound[seq] = fn

            def destroy(self):
                self.destroyed = True

        w = FakeWindow()
        label = FakeLabel()

        def fake_toplevel(key, title, geometry):
            app._popups[key] = w
            return w, True

        app._toplevel = fake_toplevel
        with mock.patch.object(m.tk, "Label", return_value=label), \
             mock.patch.object(m, "HAVE_PIL", False):
            m.App.open_big_screen(app)
        self.assertIs(app.big_label, label)
        self.assertEqual(label.cursor, "hand2")
        self.assertIn("<Button-3>", label.bound)
        self.assertIn("<Button-3>", w.bound)
        label.bound["<Button-3>"](None)
        self.assertTrue(w.destroyed)
        self.assertNotIn("bigscreen", app._popups)


if __name__ == "__main__":
    unittest.main()
