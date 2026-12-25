"""USB capture watchdog: stall detection, stream reopen, MPC gadget reset and cooldown."""
import types
import unittest

import mpc_virtual_controller as m


class UsbCaptureWatchdogTests(unittest.TestCase):
    def _bridge(self):
        b = m.UsbCaptureBridge()
        b.share = True
        b.blocks = 10
        b.last_block_time = 100.0
        b._started_at = 90.0
        b.recovery = ""
        b.error = ""
        self.calls = {"restart": 0, "reset": 0}
        b._restart_capture = lambda: self.calls.__setitem__("restart", self.calls["restart"] + 1)
        b.gadget_reset = lambda: self.calls.__setitem__("reset", self.calls["reset"] + 1)
        b._find_endpoints = lambda: [{"devid": "x", "role": 0}]
        return b

    def test_healthy_no_action(self):
        b = self._bridge()
        self.assertEqual(b._watchdog_tick(102.0), "")
        self.assertEqual(self.calls, {"restart": 0, "reset": 0})
        self.assertEqual(b.recovery, "")

    def test_stall_restarts_then_resets_gadget(self):
        b = self._bridge()
        self.assertEqual(b._watchdog_tick(104.0), "restart")
        self.assertEqual(self.calls["restart"], 1)
        self.assertEqual(b._rec_state, "restart_wait")
        self.assertTrue(b.recovery)
        self.assertEqual(b._watchdog_tick(106.0), "")
        self.assertEqual(b._watchdog_tick(108.1), "gadget_reset")
        self.assertEqual(self.calls["reset"], 1)
        self.assertEqual(b._rec_state, "reset_wait")

    def test_missing_endpoint_waits_without_restart(self):
        b = self._bridge()
        b._find_endpoints = lambda: []
        self.assertEqual(b._watchdog_tick(110.0), "")
        self.assertEqual(self.calls, {"restart": 0, "reset": 0})
        self.assertIn("MPC USB device", b.recovery)

    def test_recovery_clears_state(self):
        b = self._bridge()
        b._watchdog_tick(104.0)
        b.error = "MPC USB Audio capture stalled; reopening"
        b.blocks = 11
        b.last_block_time = 105.0
        self.assertEqual(b._watchdog_tick(105.5), "")
        self.assertEqual(b._rec_state, "idle")
        self.assertEqual(b.recovery, "")
        self.assertEqual(b._gadget_resets, 0)
        self.assertEqual(b.error, "")

    def test_not_expected_no_action(self):
        b = self._bridge()
        b.share = False
        self.assertEqual(b._watchdog_tick(110.0), "")
        self.assertEqual(self.calls, {"restart": 0, "reset": 0})

    def test_reset_wait_reopens_when_device_returns(self):
        b = self._bridge()
        b._watchdog_tick(104.0)              # restart
        b._watchdog_tick(108.1)              # gadget reset
        self.assertEqual(b._rec_state, "reset_wait")
        # device still absent: keeps waiting
        b._find_endpoints = lambda: []
        self.assertEqual(b._watchdog_tick(117.0), "")
        self.assertEqual(b._rec_state, "reset_wait")
        # device back, still no capture frames: one reopen attempt, then backoff (cooldown)
        b._find_endpoints = lambda: [{"devid": "x", "role": 0}]
        self.assertEqual(b._watchdog_tick(120.0), "restart")
        self.assertEqual(b._rec_state, "restart_wait")
        self.assertEqual(b._watchdog_tick(125.0), "backoff")
        self.assertEqual(b._rec_state, "backoff")
        self.assertEqual(self.calls["restart"], 2)
        self.assertEqual(self.calls["reset"], 1)

    def test_max_resets_then_reattach_hint(self):
        b = self._bridge()
        b._last_gadget_reset = 0.0
        b._gadget_resets = b.WATCH_MAX_RESETS
        b._watchdog_tick(104.0)              # restart
        self.assertEqual(b._watchdog_tick(108.1), "backoff")
        self.assertIn("reattach", b.recovery.lower())
        self.assertEqual(self.calls["reset"], 0)

    def test_status_reports_recovery(self):
        b = self._bridge()
        b.recovery = "resetting MPC USB audio"
        self.assertEqual(b.status().get("recovery"), "resetting MPC USB audio")

    def test_app_gadget_reset_command(self):
        calls = []

        class Conn:
            host = "192.168.1.72"

            def ssh_run(self, cmd, timeout=30.0):
                calls.append(cmd)
                return "reset:ff580000.usb\n"

        stub = types.SimpleNamespace(conn=Conn())
        out = m.App._reset_mpc_usb_gadget(stub)
        self.assertIn("reset:ff580000.usb", out)
        self.assertIn("mpcusbaudio", calls[0])
        self.assertIn("UDC", calls[0])

        class BadConn(Conn):
            def ssh_run(self, cmd, timeout=30.0):
                return "[stderr]\nno gadget"

        stub2 = types.SimpleNamespace(conn=BadConn())
        with self.assertRaises(RuntimeError):
            m.App._reset_mpc_usb_gadget(stub2)


if __name__ == "__main__":
    unittest.main()
