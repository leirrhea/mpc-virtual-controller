"""rscreen.py against a fake MPC screen-sharing server (protocol version 2, per Akai's MPC SDK docs)."""
import hashlib
import hmac
import os
import socket
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rscreen  # noqa: E402

PASSWORD = "secret"


def lz4_literals_block(data):
    """An LZ4 block holding only literals (valid LZ4; exercises the decoder's literal path)."""
    n = len(data)
    if n < 15:
        return bytes([n << 4]) + data
    out = bytearray([0xF0])
    rest = n - 15
    while rest >= 255:
        out.append(255)
        rest -= 255
    out.append(rest)
    return bytes(out) + data


def lz4_match_block():
    """'abc' then a match copying 9 bytes from offset 3 (overlapping), then 'Z' (12 + 1 bytes)."""
    return bytes([0x35]) + b"abc" + struct.pack("<H", 3) + bytes([0x10]) + b"Z"


class FakeServer(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.got = []
        self.error = None

    def send(self, c, t, p=b""):
        c.sendall(struct.pack("<BI", t, len(p)) + p)

    def recv(self, c):
        h = b""
        while len(h) < 5:
            h += c.recv(5 - len(h))
        t, n = struct.unpack("<BI", h)
        p = b""
        while len(p) < n:
            p += c.recv(n - len(p))
        return t, p

    def run(self):
        try:
            c, _ = self.srv.accept()
            snonce = os.urandom(16)
            self.send(c, 1, struct.pack("<IHH", 0x52435352, 2, 1) + snonce)
            t, p = self.recv(c)
            cnonce, proof = p[:16], p[16:48]
            key = hashlib.pbkdf2_hmac("sha256", PASSWORD.encode(), b"remote-screen/v1", 10000, 32)
            ok = hmac.compare_digest(proof, hmac.new(key, b"RSCR-client" + snonce + cnonce, hashlib.sha256).digest())
            self.got.append(("auth", ok, p[48] if len(p) > 48 else None))
            if not ok:
                self.send(c, 3, b"\x00" + bytes([5]) + b"wrong")
                return
            self.send(c, 3, b"\x01" + hmac.new(key, b"RSCR-server" + snonce + cnonce, hashlib.sha256).digest())
            # 4 x 2 screen, BGRX 32-bit, name "MPC", rotation 0, input 7, audio 7
            self.send(c, 4, struct.pack("<HH", 4, 2) + bytes([32, 16, 8, 8, 8, 0, 8]) + b"\x03MPC" + bytes([0, 7, 7]))
            red = bytes([0, 0, 255, 0])                                   # B G R X
            row2 = bytes([255, 0, 0, 0, 0, 255, 0, 0]) * 2               # blue, green, blue, green
            rects = (struct.pack("<HHHHBBI", 0, 0, 4, 1, 3, 0, 4) + red +                       # solid row 1
                     struct.pack("<HHHHBBI", 0, 1, 4, 1, 1, 0, len(lz4_literals_block(row2))) +
                     lz4_literals_block(row2))                                                 # LZ4 row 2
            self.send(c, 5, struct.pack("<IBH", 7, 0, 2) + rects)
            self.send(c, 9, struct.pack("<Q", 1234))
            deadline = time.time() + 3
            while time.time() < deadline and len(self.got) < 4:
                t, p = self.recv(c)
                self.got.append((t, p))
        except Exception as e:
            self.error = e


class RemoteScreenTests(unittest.TestCase):
    def test_lz4_decoder(self):
        data = bytes(range(256)) * 3
        self.assertEqual(rscreen.lz4_block_decode(lz4_literals_block(data), len(data)), data)
        saved = rscreen._lz4block
        rscreen._lz4block = None                         # the built-in decoder, overlapping match included
        try:
            self.assertEqual(rscreen.lz4_block_decode(lz4_match_block(), 13), b"abcabcabcabcZ")
            self.assertEqual(rscreen.lz4_block_decode(lz4_literals_block(data), len(data)), data)
        finally:
            rscreen._lz4block = saved

    def test_session(self):
        if rscreen.Image is None:
            self.skipTest("Pillow is not installed")
        srv = FakeServer()
        srv.start()
        frames = []
        c = rscreen.RemoteScreen("127.0.0.1", PASSWORD, port=srv.port, on_frame=frames.append)
        c.start()
        deadline = time.time() + 5
        while time.time() < deadline and not frames:
            time.sleep(0.02)
        c.touch(0, 2, 1)
        time.sleep(0.3)
        c.stop()
        srv.join(3)
        self.assertIsNone(srv.error)
        self.assertEqual(srv.got[0][:2], ("auth", True))
        self.assertEqual(srv.got[0][2], rscreen.CODEC_MASK)
        self.assertTrue(frames)
        im = frames[-1]
        self.assertEqual(im.size, (4, 2))
        self.assertEqual(im.getpixel((0, 0)), (255, 0, 0))
        self.assertEqual([im.getpixel((x, 1)) for x in range(4)],
                         [(0, 0, 255), (0, 255, 0), (0, 0, 255), (0, 255, 0)])
        types = [g[0] for g in srv.got[1:]]
        self.assertIn(6, types)                              # FrameAck
        ack = [p for t, p in srv.got[1:] if t == 6][0]
        self.assertEqual(struct.unpack("<I", ack)[0], 7)
        pong = [p for t, p in srv.got[1:] if t == 10]
        self.assertTrue(pong and struct.unpack("<Q", pong[0])[0] == 1234)
        inp = [p for t, p in srv.got[1:] if t == 12]
        self.assertTrue(inp and inp[0] == bytes([1]) + struct.pack("<BBhhh", 0, 0, 2, 1, 0))

    def test_wrong_password(self):
        srv = FakeServer()
        srv.start()
        c = rscreen.RemoteScreen("127.0.0.1", "nope", port=srv.port)
        c.start()
        deadline = time.time() + 5
        while time.time() < deadline and not c.error:
            time.sleep(0.02)
        self.assertIn("wrong", c.error or "")


if __name__ == "__main__":
    unittest.main()
