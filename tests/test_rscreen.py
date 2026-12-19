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


def lossless_encode(chans, order=2, k=4):
    """A reference encoder for the MPC's lossless audio block (spec: input-and-audio.md), for the tests."""
    out = bytearray()
    for samples in chans:
        if order is None:                                    # raw channel
            body = b"".join(struct.pack("<h", v) for v in samples)
            out += bytes([0x80]) + struct.pack("<H", len(body)) + body
            continue
        bits, nbits = 0, 0

        def put(v, n):
            nonlocal bits, nbits
            bits |= (v & ((1 << n) - 1)) << nbits
            nbits += n
        for i in range(order, len(samples)):
            s1, s2, s3 = samples[i - 1], samples[i - 2] if i >= 2 else 0, samples[i - 3] if i >= 3 else 0
            pred = (0, s1, 2 * s1 - s2, 3 * s1 - 3 * s2 + s3)[order]
            r = samples[i] - pred
            u = (r << 1) ^ (r >> 31) if r < 0 else r << 1      # zigzag
            if r < 0:
                u = ((-r) << 1) - 1
            q = u >> k
            if q >= 24:
                put((1 << 24) - 1, 24)
                put(u, 21)
            else:
                put((1 << q) - 1, q)
                put(0, 1)
                put(u & ((1 << k) - 1), k)
        body = b"".join(struct.pack("<h", v) for v in samples[:order]) + bits.to_bytes((nbits + 7) // 8, "little")
        out += bytes([(order << 4) | k]) + struct.pack("<H", len(body)) + body
    return bytes(out)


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
        c = None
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
        finally:
            for sock in (c, self.srv):
                try:
                    if sock is not None:
                        sock.close()
                except Exception:
                    pass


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

    def test_zstd(self):
        data = bytes(range(256)) * 40
        if rscreen._zstd_std is not None:
            blob = rscreen._zstd_std.compress(data)
        elif rscreen._zstandard is not None:
            blob = rscreen._zstandard.ZstdCompressor().compress(data)
        else:
            self.assertFalse(rscreen.CODEC_MASK & (1 << rscreen.ZSTD), "Zstd must not be asked for without a decoder")
            return
        self.assertTrue(rscreen.CODEC_MASK & (1 << rscreen.ZSTD))
        self.assertEqual(rscreen.zstd_decode(blob, len(data)), data)

    def test_lossless_audio(self):
        import math
        n = 1024
        left = [int(12000 * math.sin(i / 7.0)) for i in range(n)]
        right = [int(9000 * math.sin(i / 3.0) + (i % 5) * 300) for i in range(n)]
        right[500] = 32000                                     # a big jump: the 24-bit escape path
        right[501] = -32000
        want = b"".join(struct.pack("<hh", a, b) for a, b in zip(left, right))
        for order in (0, 1, 2, 3):
            blk = lossless_encode([left, right], order=order, k=6)
            self.assertEqual(rscreen.lossless_decode(blk, n, 2), want, "order %d" % order)
        raw = lossless_encode([left, right], order=None)
        self.assertEqual(rscreen.lossless_decode(raw, n, 2), want)
        t = time.perf_counter()
        blk = lossless_encode([left, right], order=2, k=8)
        for _ in range(43):                                    # one second of 44.1 kHz stereo
            rscreen.lossless_decode(blk, n, 2)
        self.assertLess(time.perf_counter() - t, 1.5, "decoding must keep up with real time")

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

    def test_audio_records_match_link_audio(self):
        class Client:
            audio_caps, auth_failed, error = 7, False, None
            asked = []

            def connected(self):
                return True

            def set_audio(self, on):
                Client.asked.append(on)
        src = rscreen.RemoteScreenAudio(Client())
        q = src.subscribe()
        self.assertEqual(q.maxsize, 256)                             # same bounded queue as Link Audio
        self.assertEqual(Client.asked, [True])                       # the first listener turns MPC audio on
        pcm = struct.pack("<4h", 1, -2, 3, -4)                         # 2 stereo frames
        src.feed(44100, 2, pcm)
        rec = q.get_nowait()
        # parse it the way the app's waveOut stream and linkaudio.js do
        self.assertEqual(rec[:2], b"LA")
        self.assertEqual(rec[2], 2)
        self.assertEqual(struct.unpack_from("<H", rec, 4)[0], 2)
        self.assertEqual(struct.unpack_from("<I", rec, 8)[0], 44100)
        self.assertEqual(rec[16:], pcm)
        big = bytes(4 * 9000)                                          # longer than one record: split
        src.feed(48000, 2, big)
        sizes = [struct.unpack_from("<H", q.get_nowait(), 4)[0] for _ in range(2)]
        self.assertEqual(sizes, [8192, 9000 - 8192])
        st = src.status()
        self.assertTrue(st["running"])
        self.assertEqual((st["rate"], st["nch"], st["via"]), (48000, 2, "rscreen"))
        src.unsubscribe(q)
        self.assertEqual(Client.asked, [True, False])                # the last listener turns it off
        Client.audio_caps = None
        self.assertIn("Share Audio", rscreen.RemoteScreenAudio(Client()).status()["remote_error"])

    def test_wrong_password(self):
        srv = FakeServer()
        srv.start()
        c = rscreen.RemoteScreen("127.0.0.1", "nope", port=srv.port)
        c.start()
        deadline = time.time() + 5
        while time.time() < deadline and not c.error:
            time.sleep(0.02)
        self.assertIn("wrong", c.error or "")
        self.assertTrue(c.auth_failed)                       # the app must not retry this password


if __name__ == "__main__":
    unittest.main()
