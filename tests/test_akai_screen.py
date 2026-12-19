"""Tests for the Akai Remote Screen client against a small in-process server (no MPC needed)."""
import hashlib
import hmac
import io
import os
import socket
import struct
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from PIL import Image

import akai_screen as rs

W, H = 64, 40


def msg(t, payload=b""):
    return bytes([t]) + struct.pack("<I", len(payload)) + payload


def rect(x, y, w, h, codec, q, data):
    return struct.pack("<HHHHBBI", x, y, w, h, codec, q, len(data)) + data


class FakeServer(threading.Thread):
    def __init__(self, password, rotation=0):
        super().__init__(daemon=True)
        self.password, self.rotation = password, rotation
        self.lsock = socket.socket()
        self.lsock.bind(("127.0.0.1", 0))
        self.lsock.listen(1)
        self.port = self.lsock.getsockname()[1]
        self.acks, self.inputs, self.auth_ok = [], [], None

    def recv(self, c, n):
        b = b""
        while len(b) < n:
            d = c.recv(n - len(b))
            if not d:
                raise ConnectionError
            b += d
        return b

    def recv_msg(self, c):
        h = self.recv(c, 5)
        return h[0], self.recv(c, struct.unpack_from("<I", h, 1)[0])

    def run(self):
        c, _ = self.lsock.accept()
        nonce = os.urandom(16)
        c.sendall(msg(rs.HELLO, struct.pack("<IHH", rs.MAGIC, 2, 1 if self.password else 0) + nonce))
        t, p = self.recv_msg(c)
        key = rs.make_key(self.password)
        want = hmac.new(key, b"RSCR-client" + nonce + p[:16], hashlib.sha256).digest()
        self.auth_ok = (t == rs.AUTH and (not self.password or p[16:48] == want))
        self.mask = p[48] if len(p) > 48 else 0xFF
        if not self.auth_ok:
            c.sendall(msg(rs.AUTH_RESULT, b"\x00" + bytes([5]) + b"wrong"))
            c.close()
            return
        c.sendall(msg(rs.AUTH_RESULT, b"\x01" + hmac.new(key, b"RSCR-server" + nonce + p[:16], hashlib.sha256).digest()))
        fmt = bytes([32, 16, 8, 8, 8, 0, 8])
        c.sendall(msg(rs.SERVER_INIT, struct.pack("<HH", W, H) + fmt + bytes([3]) + b"MPC" + bytes([self.rotation, 7])))
        red = bytes([0, 0, 255, 0])            # B G R X
        full = rect(0, 0, W, H, rs.CODEC_SOLID, 0, red)
        c.sendall(msg(rs.FRAME_UPDATE, struct.pack("<IBH", 1, 0, 1) + full))
        raw = bytes([10, 20, 30, 0]) * (4 * 2)
        quant = bytes([0xF0, 0x00, 0x80, 0]) * 4                 # q = 4: F0 -> FF, 80 -> 88
        j = io.BytesIO()
        Image.new("RGB", (8, 8), (0, 255, 0)).save(j, "JPEG", quality=95)
        body = rect(1, 1, 4, 2, rs.CODEC_RAW, 0, raw) + rect(10, 10, 2, 2, rs.CODEC_RAW, 4, quant) \
            + rect(20, 20, 8, 8, rs.CODEC_JPEG, 0, j.getvalue())
        c.sendall(msg(rs.FRAME_UPDATE, struct.pack("<IBH", 2, 0, 3) + body))
        c.sendall(msg(rs.PING, struct.pack("<Q", 77)))
        try:
            while True:
                t, p = self.recv_msg(c)
                if t == rs.FRAME_ACK:
                    self.acks.append(struct.unpack("<I", p)[0])
                elif t == rs.PONG:
                    self.pong = struct.unpack("<Q", p)[0]
                    c.sendall(msg(rs.BYE, bytes([4]) + b"done"))
                elif t == rs.INPUT:
                    self.inputs.append(p)
        except Exception:
            pass
        c.close()


class ClientTests(unittest.TestCase):
    def run_client(self, password, server_password, rotation=0):
        srv = FakeServer(server_password, rotation)
        srv.start()
        frames = []
        c = rs.RemoteScreen("127.0.0.1", password, port=srv.port, on_frame=frames.append)
        c.on_init = lambda w, h, name, caps: c.touch(0, 5, 6)
        c.connect(hello_timeout=5)
        with self.assertRaises(ConnectionError):
            c.run()
        c.close()
        srv.join(3)
        return srv, c, frames

    def test_login_picture_ack_ping(self):
        srv, c, frames = self.run_client("secret", "secret")
        self.assertTrue(srv.auth_ok)
        self.assertEqual(srv.acks, [1, 2])
        self.assertEqual(srv.pong, 77)
        self.assertFalse(srv.mask & (1 << rs.CODEC_LZ4)) if not rs.LZ4 else None
        im = frames[-1]
        self.assertEqual(im.size, (W, H))
        self.assertEqual(im.getpixel((0, 0)), (255, 0, 0))            # solid, BGRX -> RGB
        self.assertEqual(im.getpixel((1, 1)), (30, 20, 10))           # raw
        self.assertEqual(im.getpixel((10, 10)), (0x88, 0x00, 0xFF))   # reduced colour precision refilled
        g = im.getpixel((23, 23))
        self.assertTrue(g[1] > 240 and g[0] < 15 and g[2] < 15)       # JPEG
        self.assertEqual(srv.inputs[0], bytes([1]) + struct.pack("<BBhhh", 0, 0, 5, 6, 0))

    def test_wrong_password(self):
        srv = FakeServer("secret")
        srv.start()
        c = rs.RemoteScreen("127.0.0.1", "nope", port=srv.port)
        with self.assertRaises(rs.AuthRefused):
            c.connect(hello_timeout=5)

    def test_password_needed(self):
        srv = FakeServer("secret")
        srv.start()
        c = rs.RemoteScreen("127.0.0.1", "", port=srv.port)
        with self.assertRaises(rs.PasswordNeeded):
            c.connect(hello_timeout=5)

    def test_rotation(self):
        srv, c, frames = self.run_client("", "", rotation=1)
        self.assertEqual(frames[-1].size, (H, W))
        self.assertEqual(c.size, (H, W))


if __name__ == "__main__":
    unittest.main()
