"""Client for Akai's MPC Remote Screen (screen sharing protocol version 2, TCP 7447).

Protocol: inmusic-software/mpc-sdk, features/protocols/screen-sharing/docs/wire-protocol.md.
The MPC sends only the parts of the picture that changed, so this is much lighter on the device than
whole-frame PNGs. Needs Pillow. Zstandard and LZ4 are used when Python has them (Python 3.14's
compression.zstd, or the zstandard / pyzstd / lz4 packages); without them the server is asked for
codecs this client can decode (raw, solid, JPEG).
"""
import hashlib
import hmac
import os
import select
import socket
import struct
import threading

from PIL import Image

PORT = 7447
MAGIC = 0x52435352
HELLO, AUTH, AUTH_RESULT, SERVER_INIT, FRAME_UPDATE, FRAME_ACK = 1, 2, 3, 4, 5, 6
REFRESH, SET_OPTIONS, PING, PONG, BYE, INPUT = 7, 8, 9, 10, 11, 12
CODEC_RAW, CODEC_LZ4, CODEC_ZSTD, CODEC_SOLID, CODEC_JPEG = 0, 1, 2, 3, 4
MAX_PAYLOAD = 64 * 1024 * 1024


def _zstd_decoder():
    try:
        from compression import zstd            # Python 3.14+
        return zstd.decompress
    except Exception:
        pass
    try:
        import zstandard
        return lambda data: zstandard.ZstdDecompressor().decompressobj().decompress(data)
    except Exception:
        pass
    try:
        import pyzstd
        return pyzstd.decompress
    except Exception:
        return None


def _lz4_decoder():
    try:
        import lz4.block
        return lambda data, size: lz4.block.decompress(data, uncompressed_size=size)
    except Exception:
        return None


ZSTD = _zstd_decoder()
LZ4 = _lz4_decoder()


class AuthRefused(Exception):
    pass


class PasswordNeeded(Exception):
    pass


def make_key(password):
    return hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), b"remote-screen/v1", 10000, 32)


def raw_mode(bpp, fmt):
    """Pillow raw decoder mode for the server's pixel format (rs, rb, gs, gb, bs, bb)."""
    rs, rb, gs, gb, bs, bb = fmt
    if (rb, gb, bb) == (8, 8, 8):
        if bpp == 32 and (rs, gs, bs) == (16, 8, 0):
            return "BGRX"
        if bpp == 32 and (rs, gs, bs) == (0, 8, 16):
            return "RGBX"
        if bpp == 24 and (rs, gs, bs) == (16, 8, 0):
            return "BGR"
        if bpp == 24 and (rs, gs, bs) == (0, 8, 16):
            return "RGB"
    if bpp == 16 and (rs, rb, gs, gb, bs, bb) == (11, 5, 5, 6, 0, 5):
        return "BGR;16"
    raise ValueError("unsupported pixel format: %d bpp %r" % (bpp, fmt))


def quant_lut(q):
    mask = (1 << q) - 1
    one = [((v & ~mask) | (v >> (8 - q))) & 0xFF for v in range(256)]
    return one * 3


class RemoteScreen:
    """One connection. run() blocks until the connection ends (raises on errors)."""
    SETTLE_S = 0.35

    def __init__(self, host, password="", port=PORT, on_frame=None, on_init=None):
        self.host, self.port, self.password = host, port, password or ""
        self.on_frame = on_frame            # called with the upright PIL image after each update
        self.on_init = on_init              # called with (width, height, name, input_caps)
        self.sock = None
        self.frame = None
        self.rotation = 0
        self.input_caps = 0
        self.size = (0, 0)
        self._send_lock = threading.Lock()
        self._closing = False

    # ---- wire helpers
    def _recv(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(min(1 << 20, n - len(buf)))
            if not chunk:
                raise ConnectionError("the MPC closed the remote screen connection")
            buf += chunk
        return bytes(buf)

    def _recv_msg(self):
        head = self._recv(5)
        mtype, length = head[0], struct.unpack_from("<I", head, 1)[0]
        if not 1 <= mtype <= 15 or length > MAX_PAYLOAD:
            raise ConnectionError("bad message from the remote screen server")
        return mtype, self._recv(length)

    def _send(self, mtype, payload=b""):
        with self._send_lock:
            self.sock.sendall(bytes([mtype]) + struct.pack("<I", len(payload)) + payload)

    # ---- session
    def connect(self, hello_timeout=25.0):
        """Connect and log in. Raises PasswordNeeded / AuthRefused / OSError."""
        self.sock = socket.create_connection((self.host, self.port), timeout=6.0)
        self.sock.settimeout(hello_timeout)          # the server may only start when a viewer connects
        mtype, p = self._recv_msg()
        if mtype != HELLO or len(p) < 24:
            raise ConnectionError("not a remote screen server")
        magic, version, flags = struct.unpack_from("<IHH", p)
        if magic != MAGIC or version != 2:
            raise ConnectionError("unsupported remote screen protocol (version %d)" % version)
        if flags & 1 and not self.password:
            self.close()
            raise PasswordNeeded()
        server_nonce = p[8:24]
        client_nonce = os.urandom(16)
        key = make_key(self.password)
        proof = hmac.new(key, b"RSCR-client" + server_nonce + client_nonce, hashlib.sha256).digest()
        mask = (1 << CODEC_RAW) | (1 << CODEC_SOLID) | (1 << CODEC_JPEG)
        if ZSTD:
            mask |= 1 << CODEC_ZSTD
        if LZ4:
            mask |= 1 << CODEC_LZ4
        self._send(AUTH, client_nonce + proof + bytes([mask]))
        self.sock.settimeout(20.0)
        mtype, p = self._recv_msg()
        if mtype == BYE:
            raise ConnectionError("remote screen: " + p[1:1 + p[0]].decode("utf-8", "replace"))
        if mtype != AUTH_RESULT or not p:
            raise ConnectionError("unexpected reply to the login")
        if not p[0]:
            reason = p[2:2 + p[1]].decode("utf-8", "replace") if len(p) > 1 else ""
            self.close()
            raise AuthRefused(reason or "wrong password")
        if flags & 1:
            want = hmac.new(key, b"RSCR-server" + server_nonce + client_nonce, hashlib.sha256).digest()
            if not hmac.compare_digest(want, p[1:33]):
                self.close()
                raise ConnectionError("the server did not prove it knows the password")

    def run(self):
        """Receive until the connection ends."""
        self.sock.settimeout(20.0)                    # the server pings after 5 s of silence
        settle = False                                # partial updates arrived since the last whole picture
        idle_since = None
        while not self._closing:
            # Seen on a Force (Remote Screen 3.10.1 run on MPC 3.9.1): after partial updates some tiles keep old
            # content. Once the picture has been still for a moment, ask for the whole screen once.
            if settle:
                ready, _, _ = select.select([self.sock], [], [], self.SETTLE_S)
                if not ready:
                    settle = False
                    self._send(REFRESH)
                    idle_since = True
                    continue
            mtype, p = self._recv_msg()
            if mtype == SERVER_INIT:
                self._server_init(p)
            elif mtype == FRAME_UPDATE and self.frame is not None:
                seq = self._frame_update(p)
                self._send(FRAME_ACK, struct.pack("<I", seq))
                settle = not idle_since               # the answer to our own refresh does not ask for another
                idle_since = None
                if self.on_frame:
                    self.on_frame(self.upright())
            elif mtype == PING:
                self._send(PONG, p)
            elif mtype == BYE:
                raise ConnectionError("remote screen: " + p[1:1 + p[0]].decode("utf-8", "replace"))

    def close(self):
        self._closing = True
        s, self.sock = self.sock, None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    def _server_init(self, p):
        w, h = struct.unpack_from("<HH", p)
        bpp = p[4]
        fmt = tuple(p[5:11])
        n = p[11]
        name = p[12:12 + n].decode("utf-8", "replace")
        rotation, caps = p[12 + n], p[13 + n]
        if not w or not h or rotation > 3:
            raise ConnectionError("bad ServerInit")
        self.mode = raw_mode(bpp, fmt)
        self.bytes_pp = bpp // 8
        self.frame = Image.new("RGB", (w, h))
        self.rotation, self.input_caps = rotation, caps
        self.size = (h, w) if rotation in (1, 3) else (w, h)
        if self.on_init:
            self.on_init(self.size[0], self.size[1], name, caps)

    def _frame_update(self, p):
        seq, _level, count = struct.unpack_from("<IBH", p)
        off = 7
        for _ in range(count):
            x, y, w, h, codec, q, size = struct.unpack_from("<HHHHBBI", p, off)
            data = p[off + 14:off + 14 + size]
            off += 14 + size
            if len(data) != size or not w or not h:
                raise ConnectionError("short rectangle")
            want = w * h * self.bytes_pp
            if codec == CODEC_JPEG:
                import io
                tile = Image.open(io.BytesIO(data)).convert("RGB")
                if tile.size != (w, h):
                    raise ConnectionError("JPEG rectangle of the wrong size")
            else:
                if codec == CODEC_SOLID:
                    data = data[:self.bytes_pp] * (w * h)
                elif codec == CODEC_ZSTD and ZSTD:
                    data = ZSTD(data)
                elif codec == CODEC_LZ4 and LZ4:
                    data = LZ4(data, want)
                elif codec != CODEC_RAW:
                    raise ConnectionError("the server used codec %d, which was not offered" % codec)
                if len(data) != want:
                    raise ConnectionError("rectangle decoded to the wrong size")
                tile = Image.frombuffer("RGB", (w, h), data, "raw", self.mode, 0, 1)
                if q:
                    tile = tile.point(quant_lut(q))
            self.frame.paste(tile, (x, y))
        return seq

    def upright(self):
        """A copy of the picture turned as the user sees it."""
        if self.rotation == 1:
            return self.frame.transpose(Image.ROTATE_270)
        if self.rotation == 2:
            return self.frame.transpose(Image.ROTATE_180)
        if self.rotation == 3:
            return self.frame.transpose(Image.ROTATE_90)
        return self.frame.copy()

    # ---- input (positions in pixels of the upright picture)
    def touch(self, kind, x, y, finger=0):
        """kind: 0 down, 1 move, 2 up. Only when the server accepts touch."""
        if self.sock is None or not self.input_caps & 1:
            return False
        w, h = self.size
        x = max(0, min(w - 1, int(x)))
        y = max(0, min(h - 1, int(y)))
        self._send(INPUT, bytes([1]) + struct.pack("<BBhhh", kind, finger, x, y, 0))
        return True

    def refresh(self):
        if self.sock is not None:
            self._send(REFRESH)
