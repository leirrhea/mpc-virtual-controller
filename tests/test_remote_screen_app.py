"""The app's screen-sharing glue: touch routing, no reconnect after a refused password, closing while recording."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mpc_virtual_controller as m  # noqa: E402


class FakeRoot:
    def __init__(self):
        self.after_calls = []

    def after(self, ms, fn):
        self.after_calls.append((ms, fn))


class FakeRS:
    def __init__(self, connected=True):
        self._connected = connected
        self.sent = []
        self.auth_failed = False
        self.error = None
        self.password = "old"
        self.starts = 0
        self._running = False

    def connected(self):
        return self._connected

    def running(self):
        return self._running

    def start(self):
        self.starts += 1

    def touch(self, f, x, y):
        self.sent.append(("down", x, y))

    def touch_move(self, f, x, y):
        self.sent.append(("move", x, y))

    def touch_up(self, f, x, y):
        self.sent.append(("up", x, y))


class FakeConn:
    def __init__(self):
        self.sent = []
        self.host = "mpc"

    def touch_down(self, x, y):
        self.sent.append(("down", x, y))

    def touch_move(self, x, y):
        self.sent.append(("move", x, y))

    def touch_up(self):
        self.sent.append(("up",))


def bare_app():
    app = object.__new__(m.App)
    app.root = FakeRoot()
    app._closing = False
    app.statuses = []
    app.set_status = lambda text, error=False: app.statuses.append((text, error))
    return app


class RemoteScreenAppTests(unittest.TestCase):
    def test_screen_source_resolution(self):
        self.assertEqual(m.resolve_screen_source(None, {}), "addin")
        self.assertEqual(m.resolve_screen_source("akai", {"screen_source": "addin"}), "akai")
        self.assertEqual(m.resolve_screen_source(None, {"screen_source": "akai"}), "akai")
        self.assertEqual(m.resolve_screen_source(None, {"screen_source": "bogus"}), "addin")

    def test_relaunch_command_drops_screen_override(self):
        cmd = m.relaunch_command(["--host", "1.2.3.4", "--screen", "akai", "--obs"], frozen=True)
        self.assertEqual(cmd, [sys.executable, "--host", "1.2.3.4", "--obs"])
        cmd = m.relaunch_command(["--screen=akai"], frozen=False)
        self.assertEqual(cmd, [sys.executable, os.path.abspath(m.__file__)])

    def test_touch_routing(self):
        app = bare_app()
        app.conn, app.rs = FakeConn(), FakeRS(connected=True)
        app._route_touch_to_rscreen()
        app.conn.touch_down(10, 20)
        app.conn.touch_move(11, 21)
        app.conn.touch_up()
        self.assertEqual(app.rs.sent, [("down", 10, 20), ("move", 11, 21), ("up", 11, 21)])
        self.assertEqual(app.conn.sent, [])
        app.rs._connected = False                      # screen sharing down: the addin takes the touches
        app.conn.touch_down(5, 6)
        app.conn.touch_up()
        self.assertEqual(app.conn.sent, [("down", 5, 6), ("up",)])

    def test_no_reconnect_after_refused_password(self):
        app = bare_app()
        app.conn, app.rs = FakeConn(), FakeRS()
        app.rs.auth_failed = True
        asked = []
        orig = m.ask_password
        m.ask_password = lambda root, host, again=False: asked.append(again) or None   # user cancels
        try:
            app._watch_rscreen()
        finally:
            m.ask_password = orig
        self.assertEqual(asked, [True])
        self.assertEqual(app.rs.starts, 0)             # no retry with the refused password
        self.assertEqual(app.root.after_calls, [])     # and the watcher stops
        self.assertTrue(app.statuses[-1][1])
        # a dropped (not refused) connection is retried
        app.rs.auth_failed = False
        app._watch_rscreen()
        self.assertEqual(app.rs.starts, 1)
        self.assertEqual(len(app.root.after_calls), 1)

    def test_new_password_after_refusal_is_used(self):
        app = bare_app()
        app.conn, app.rs = FakeConn(), FakeRS()
        app.rs.auth_failed = True
        orig_ask, orig_remember = m.ask_password, m.remember_rscreen_password
        m.ask_password = lambda root, host, again=False: "new"
        m.remember_rscreen_password = lambda host, pw: None
        try:
            app._watch_rscreen()
        finally:
            m.ask_password, m.remember_rscreen_password = orig_ask, orig_remember
        self.assertEqual(app.rs.password, "new")
        self.assertEqual(app.rs.starts, 1)

    def test_rs_status_shows_screen_notice_on_error(self):
        app = bare_app()
        app.rs = FakeRS()
        app.rs.auth_failed = True
        app._rs_status("screen sharing: the MPC refused: wrong")
        self.assertEqual(app._screen_notice[0], "Remote Screen password refused")
        self.assertTrue(app._screen_notice[2])
        self.assertTrue(any("Remote Screen:" in s and "refused" in s for s, e in app.statuses))
        app.rs.auth_failed = False
        app._rs_status("screen sharing: connection refused")
        self.assertEqual(app._screen_notice[0], "Remote Screen unavailable")
        app._rs_status("connected: 1280 x 800")
        self.assertTrue(app.statuses[-1][0].startswith("Remote Screen: connected"))

    def test_close_while_recording_does_not_block(self):
        app = bare_app()
        release = threading.Event()

        class SlowRec:
            def finish(self, done):
                t = threading.Thread(target=lambda: (release.wait(5), done("x.mp4", None)))
                t.start()
                return t
        app.recorder = SlowRec()
        closed = []
        t0 = time.monotonic()
        app.on_close()                                 # returns at once, the save runs in the background
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertIsNone(app.recorder)
        self.assertFalse(app._closing)
        self.assertTrue(any("Saving the recording" in s for s, e in app.statuses))
        # while saving, the close is re-checked later instead of waiting
        app.on_close = lambda: closed.append(True)
        app._close_when_saved()
        self.assertEqual(closed, [])
        self.assertEqual(len(app.root.after_calls), 2)
        release.set()
        app._closing_after_record.join(5)
        app._close_when_saved()
        self.assertEqual(closed, [True])


if __name__ == "__main__":
    unittest.main()
