"""Client for the MPC's own screen sharing ("Remote Screen" enhancement, MPC OS 3.10.1 and later).

Protocol version 2 as documented in Akai's MPC SDK (features/protocols/screen-sharing, MIT): one TCP
connection to port 7447 carries the picture, touch/mouse/keyboard input and the main output's audio.

Standard library + Pillow. LZ4 uses the `lz4` package when installed, else a small built-in decoder;
JPEG is decoded by Pillow. Zstd is not requested (the server then sends LZ4).

    c = RemoteScreen("<mpc-address>", "<password>", on_frame=show, on_audio=play)
    c.start(); c.touch(0, 640, 400); c.touch_up(0, 640, 400); c.stop()
"""
import hashlib
import hmac
import io
import os
import socket
import struct
import threading
import time

try:
    from PIL import Image
except ImportError:          # the module still imports; frames then cannot be decoded
    Image = None
try:
    import lz4.block as _lz4block
except ImportError:
    _lz4block = None

PORT = 7447
MAGIC = 0x52435352
VERSION = 2
HELLO, AUTH, AUTH_RESULT, SERVER_INIT, FRAME_UPDATE, FRAME_ACK, REFRESH, SET_OPTIONS, PING, PONG, BYE, \
    INPUT, AUDIO_CONTROL, AUDIO_FORMAT, AUDIO = range(1, 16)
RAW, LZ4, ZSTD, SOLID, JPEG = range(5)
CODEC_MASK = (1 << RAW) | (1 << LZ4) | (1 << SOLID) | (1 << JPEG)
TOUCH_DOWN, TOUCH_MOVE, TOUCH_UP, MOUSE_MOVE, MOUSE_DOWN, MOUSE_UP, WHEEL, RELEASE_ALL, KEY_DOWN, KEY_UP = range(10)
AUDIO_PCM16 = 0


def lz4_block_decode(src, size):
    """Decode one LZ4 block (not a frame) into exactly `size` bytes."""
    if _lz4block is not None:
        return _lz4block.decompress(src, uncompressed_size=size)
    dst = bytearray()
    i, n = 0, len(src)
    while i < n:
        token = src[i]
        i += 1
        lit = token >> 4
        if lit == 15:
            while True:
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        dst += src[i:i + lit]
        i += lit
        if i >= n:
            break
        off = src[i] | (src[i + 1] << 8)
        i += 2
        ml = token & 15
        if ml == 15:
            while True:
                b = src[i]
                i += 1
                ml += b
                if b != 255:
                    break
        ml += 4
        start = len(dst) - off
        if off >= ml:
            dst += dst[start:start + ml]
        else:                                   # overlapping copy: repeat the pattern
            for k in range(ml):
                dst.append(dst[start + k])
    if len(dst) != size:
        raise ValueError("LZ4 block decoded to %d bytes, expected %d" % (len(dst), size))
    return bytes(dst)


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("the MPC closed the connection")
        buf += chunk
    return bytes(buf)


class RemoteScreen:
    """One screen-sharing session in a background thread. Callbacks run on that thread."""

    def __init__(self, host, password="", on_frame=None, on_audio=None, on_status=None, port=PORT, max_fps=0):
        self.host, self.port, self.password = host, port, password or ""
        self.on_frame, self.on_audio, self.on_status = on_frame, on_audio, on_status
        self.max_fps = max_fps
        self.sock = None
        self.width = self.height = 0
        self.input_caps = 0
        self.audio_caps = None
        self.audio_format = None            # (rate, channels, codec)
        self.frame = None                   # PIL RGB image of the whole screen
        self.frames = 0
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._fmt = None
        self.want_audio = on_audio is not None
        self.error = None

    # ---------------------------------------------------------------- public
    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        try:
            if self.sock:
                self._send(BYE, bytes([4]) + b"bye!")
        except Exception:
            pass
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass

    def connected(self):
        return self.sock is not None and self.width > 0

    def touch(self, finger, x, y, kind=TOUCH_DOWN):
        self._input([(kind, finger, x, y, 0)])

    def touch_move(self, finger, x, y):
        self._input([(TOUCH_MOVE, finger, x, y, 0)])

    def touch_up(self, finger, x, y):
        self._input([(TOUCH_UP, finger, x, y, 0)])

    def key(self, code):
        """A Linux KEY_* code (letters, digits, arrows, Enter, Esc, Backspace ...)."""
        self._input([(KEY_DOWN, 0, code, 0, 0), (KEY_UP, 0, code, 0, 0)])

    def release_all(self):
        self._input([(RELEASE_ALL, 0, 0, 0, 0)])

    def set_audio(self, on):
        """Ask for (or stop) the MPC's audio, as PCM16. Needs Share Audio on the MPC."""
        self.want_audio = on
        if self.audio_caps:
            self._send(AUDIO_CONTROL, bytes([1 if on else 0, 1 << AUDIO_PCM16]))

    # ---------------------------------------------------------------- internals
    def _status(self, text):
        if self.on_status:
            try:
                self.on_status(text)
            except Exception:
                pass

    def _send(self, mtype, payload=b""):
        with self._send_lock:
            if self.sock is None:
                raise ConnectionError("not connected")
            self.sock.sendall(struct.pack("<BI", mtype, len(payload)) + payload)

    def _input(self, events):
        if not self.input_caps or self.sock is None:
            return
        body = bytes([len(events)]) + b"".join(
            struct.pack("<BBhhh", k, i, int(x), int(y), int(d)) for k, i, x, y, d in events)
        try:
            self._send(INPUT, body)
        except Exception:
            pass

    def _login(self):
        mtype, p = self._recv()
        if mtype != HELLO:
            raise RuntimeError("expected Hello, got message %#x" % mtype)
        magic, version, flags = struct.unpack_from("<IHH", p)
        snonce = p[8:24]
        if magic != MAGIC or version < VERSION:
            raise RuntimeError("not an MPC screen-sharing server (or an older protocol)")
        cnonce = os.urandom(16)
        key = hashlib.pbkdf2_hmac("sha256", self.password.encode("utf-8"), b"remote-screen/v1", 10000, 32)
        proof = hmac.new(key, b"RSCR-client" + snonce + cnonce, hashlib.sha256).digest()
        self._send(AUTH, cnonce + proof + bytes([CODEC_MASK]))
        mtype, p = self._recv()
        if mtype == BYE:
            raise RuntimeError("the MPC refused: %s" % p[1:1 + p[0]].decode("utf-8", "replace"))
        if mtype != AUTH_RESULT:
            raise RuntimeError("expected AuthResult, got message %#x" % mtype)
        if not p or not p[0]:
            reason = p[2:2 + p[1]].decode("utf-8", "replace") if len(p) > 1 else ""
            raise RuntimeError("login refused%s" % (": " + reason if reason else " (wrong password?)"))
        if flags & 1:
            want = hmac.new(key, b"RSCR-server" + snonce + cnonce, hashlib.sha256).digest()
            if not hmac.compare_digest(want, p[1:33]):
                raise RuntimeError("the server did not prove it knows the password")

    def _recv(self):
        mtype, n = struct.unpack("<BI", _recv_exact(self.sock, 5))
        if not 1 <= mtype <= 15 or n > 64 << 20:
            raise RuntimeError("protocol error (message %#x, %d bytes)" % (mtype, n))
        return mtype, _recv_exact(self.sock, n)

    def _server_init(self, p):
        w, h = struct.unpack_from("<HH", p)
        fmt = p[4:11]
        nlen = p[11]
        rest = p[12 + nlen:]
        rot, caps = rest[0], rest[1]
        self.audio_caps = rest[2] if len(rest) > 2 else None
        if not w or not h or rot > 3 or fmt[0] not in (16, 24, 32):
            raise RuntimeError("bad ServerInit")
        self.width, self.height, self.input_caps, self._fmt = w, h, caps, fmt
        self.frame = Image.new("RGB", (w, h)) if Image else None
        if self.max_fps:
            self._send(SET_OPTIONS, bytes([self.max_fps]))
        if self.want_audio and self.audio_caps:
            self.set_audio(True)
        self._status("connected: %d x %d, input %s, audio %s" % (
            w, h, "yes" if caps else "no", "offered" if self.audio_caps else "off on the MPC"))

    def _pixels_to_image(self, data, w, h, q):
        bpp, rs, rb, gs, gb, bs, bb = self._fmt
        if bpp == 32 and (rs, gs, bs) == (16, 8, 0) and (rb, gb, bb) == (8, 8, 8) and not q:
            return Image.frombuffer("RGB", (w, h), data, "raw", "BGRX", 0, 1)
        if bpp == 32 and (rs, gs, bs) == (16, 8, 0) and (rb, gb, bb) == (8, 8, 8):
            # reduced precision: refill the low q bits of each channel from its top bits
            lut = bytes(((v & ~((1 << q) - 1)) | (v >> (8 - q))) & 255 for v in range(256))
            return Image.frombuffer("RGB", (w, h), data, "raw", "BGRX", 0, 1).point(list(lut) * 3)
        # any other format: per pixel (slow, but general)
        step = bpp // 8
        out = bytearray(w * h * 3)
        for i in range(w * h):
            word = int.from_bytes(data[i * step:(i + 1) * step], "little")
            for c, (s, b) in enumerate(((rs, rb), (gs, gb), (bs, bb))):
                v = (word >> s) & ((1 << b) - 1)
                out[i * 3 + c] = (v * 255) // ((1 << b) - 1)
        return Image.frombytes("RGB", (w, h), bytes(out))

    def _frame_update(self, p):
        seq, _level, count = struct.unpack_from("<IBH", p)
        off = 7
        bpp = self._fmt[0] // 8
        for _ in range(count):
            x, y, w, h, codec, q, dlen = struct.unpack_from("<HHHHBBI", p, off)
            off += 14
            data = p[off:off + dlen]
            off += dlen
            if Image is None or self.frame is None:
                continue
            if codec == JPEG:
                tile = Image.open(io.BytesIO(data)).convert("RGB")
            else:
                size = w * h * bpp
                if codec == RAW:
                    raw = data
                elif codec == LZ4:
                    raw = lz4_block_decode(data, size)
                elif codec == SOLID:
                    raw = data[:bpp] * (w * h)
                else:
                    raise RuntimeError("codec %d was not asked for" % codec)
                if len(raw) != size:
                    raise RuntimeError("rectangle decoded to the wrong size")
                tile = self._pixels_to_image(raw, w, h, q)
            self.frame.paste(tile, (x, y))
        self._send(FRAME_ACK, struct.pack("<I", seq))
        self.frames += 1
        if self.on_frame and self.frame is not None:
            self.on_frame(self.frame.copy())

    def _audio(self, p):
        if not self.audio_format or not self.on_audio:
            return
        position, frames = struct.unpack_from("<QH", p)
        rate, ch, codec = self.audio_format
        if codec != AUDIO_PCM16:
            return                                   # only PCM16 is asked for
        self.on_audio(rate, ch, position, p[10:10 + frames * ch * 2])

    def _run(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=8)
            self.sock.settimeout(20)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._login()
            last_ping = time.monotonic()
            while not self._stop.is_set():
                mtype, p = self._recv()
                if mtype == SERVER_INIT:
                    self._server_init(p)
                elif mtype == FRAME_UPDATE:
                    self._frame_update(p)
                elif mtype == PING:
                    self._send(PONG, p[:8])
                elif mtype == AUDIO_FORMAT:
                    rate, ch, codec = struct.unpack_from("<IBB", p)
                    self.audio_format = (rate, ch, codec)
                elif mtype == AUDIO:
                    self._audio(p)
                elif mtype == BYE:
                    raise ConnectionError(p[1:1 + p[0]].decode("utf-8", "replace") if p else "bye")
                if time.monotonic() - last_ping > 5:     # keep the link alive when the screen is still
                    self._send(PING, struct.pack("<Q", int(time.time() * 1000)))
                    last_ping = time.monotonic()
        except Exception as e:
            if not self._stop.is_set():
                self.error = str(e)
                self._status("screen sharing: %s" % e)
        finally:
            try:
                if self.sock:
                    self.sock.close()
            except Exception:
                pass
            self.sock = None
