"""Publish a synthetic test tone into the ASIO shared-memory ring (Local\\MPCVC-Tap).

Channel c (0..31) gets a sine at (200 + 100*c) Hz, amplitude 12000.  Useful to test
mpc_virtual_asio.dll / asio_tap_probe.exe without an MPC:  python tools/virtual_asio/feed_test_tone.py [seconds]
"""
import math
import os
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import mpc_virtual_controller as m

FRAMES = 128
RATE = 44100


def run(pub, stop, nch=32):
    seq = 0
    t0 = time.monotonic()
    vals = [int(12000 * math.sin(2 * math.pi * (200.0 + 100.0 * c) * (i / float(RATE))))
            for i in range(FRAMES) for c in range(nch)]
    pkt = struct.pack("<%dh" % len(vals), *vals)
    while not stop.is_set():
        pub.publish(nch, FRAMES, RATE, pkt)
        seq += 1
        d = t0 + seq * FRAMES / float(RATE) - time.monotonic()
        if d > 0:
            time.sleep(d)


def main():
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 0.0
    pub = m.TapSharedPublisher(m.TAP_SHM_NAME)
    stop = threading.Event()
    th = threading.Thread(target=run, args=(pub, stop), daemon=True)
    th.start()
    try:
        if secs > 0:
            time.sleep(secs)
        else:
            while True:
                time.sleep(1.0)
                print("published", pub.blocks, "blocks", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        th.join(1.0)


if __name__ == "__main__":
    main()
