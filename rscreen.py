"""Client for the MPC's own screen sharing ("Remote Screen" enhancement, MPC OS 3.10.1 and later).

Protocol version 2 as documented in Akai's MPC SDK (features/protocols/screen-sharing, MIT): one TCP
connection to port 7447 carries the picture, touch/mouse/keyboard input and the main output's audio.

Standard library + Pillow. LZ4 uses the `lz4` package when installed, else a small built-in decoder;
Zstd is requested when Python's `compression.zstd` or the `zstandard` package is available (otherwise the
server sends LZ4); JPEG is decoded by Pillow.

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
try:                                         # Zstd: Python 3.14's compression.zstd, else the zstandard package
    from compression import zstd as _zstd_std
except ImportError:
    _zstd_std = None
try:
    import zstandard as _zstandard
except ImportError:
    _zstandard = None

PORT = 7447
MAGIC = 0x52435352
VERSION = 2
HELLO, AUTH, AUTH_RESULT, SERVER_INIT, FRAME_UPDATE, FRAME_ACK, REFRESH, SET_OPTIONS, PING, PONG, BYE, \
    INPUT, AUDIO_CONTROL, AUDIO_FORMAT, AUDIO = range(1, 16)
RAW, LZ4, ZSTD, SOLID, JPEG = range(5)
CODEC_MASK = (1 << RAW) | (1 << LZ4) | (1 << SOLID) | (1 << JPEG) | \
    ((1 << ZSTD) if (_zstd_std is not None or _zstandard is not None) else 0)
TOUCH_DOWN, TOUCH_MOVE, TOUCH_UP, MOUSE_MOVE, MOUSE_DOWN, MOUSE_UP, WHEEL, RELEASE_ALL, KEY_DOWN, KEY_UP = range(10)
AUDIO_PCM16, AUDIO_ADPCM, AUDIO_LOSSLESS = 0, 1, 2
AUDIO_MASK = (1 << AUDIO_PCM16) | (1 << AUDIO_LOSSLESS)


def zstd_decode(data, size):
    if _zstd_std is not None:
        out = _zstd_std.decompress(data)
    elif _zstandard is not None:
        out = _zstandard.ZstdDecompressor().decompress(data, max_output_size=size)
    else:
        raise RuntimeError("Zstd was not asked for")
    if len(out) != size:
        raise ValueError("Zstd frame decoded to %d bytes, expected %d" % (len(out), size))
    return out


def lossless_decode(data, frames, channels):
    """The MPC's lossless audio block (Rice-coded residuals of a fixed predictor, per channel) -> interleaved
    16-bit PCM bytes. Format: Akai MPC SDK, screen-sharing input-and-audio.md."""
    import array
    chans = []
    off = 0
    for _ in range(channels):
        header = data[off]
        length = data[off + 1] | (data[off + 2] << 8)
        body = data[off + 3:off + 3 + length]
        off += 3 + length
        if header & 0x80:
            if header != 0x80 or length != frames * 2:
                raise ValueError("bad raw channel")
            a = array.array("h")
            a.frombytes(body)
            if array.array("h", [1]).tobytes() != b"\x01\x00":
                a.byteswap()
            chans.append(a)
            continue
        order, k = (header >> 4) & 3, header & 15
        s = [int.from_bytes(body[2 * i:2 * i + 2], "little", signed=True) for i in range(order)]
        bits = int.from_bytes(body[2 * order:], "little")       # the bit stream, LSB of the first byte first
        nbits = (len(body) - 2 * order) * 8
        pos = 0
        out = s[:]
        s1 = s[-1] if order >= 1 else 0
        s2 = s[-2] if order >= 2 else 0
        s3 = s[-3] if order >= 3 else 0
        mask_k = (1 << k) - 1
        for _ in range(frames - order):
            # unary part: count 1-bits up to a 0-bit (max 24)
            window = (bits >> pos) & 0x1FFFFFF
            q = 0
            while q < 24 and (window >> q) & 1:
                q += 1
            if q == 24:
                pos += 24
                u = (bits >> pos) & 0x1FFFFF
                pos += 21
            else:
                pos += q + 1
                u = (q << k) | ((bits >> pos) & mask_k)
                pos += k
            r = (u >> 1) ^ -(u & 1)
            if order == 0:
                v = r
            elif order == 1:
                v = s1 + r
            elif order == 2:
                v = 2 * s1 - s2 + r
            else:
                v = 3 * s1 - 3 * s2 + s3 + r
            if not -32768 <= v <= 32767:
                raise ValueError("lossless sample out of range")
            out.append(v)
            s3, s2, s1 = s2, s1, v
        if pos > nbits:
            raise ValueError("lossless bit stream overran its length")
        chans.append(array.array("h", out))
    if channels == 1:
        return chans[0].tobytes()
    inter = array.array("h", bytes(2 * frames * channels))
    for c, a in enumerate(chans):
        inter[c::channels] = a
    return inter.tobytes()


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


class AuthError(RuntimeError):
    """The MPC refused the login (wrong password): retrying with the same password cannot help, and the MPC
    slows down repeated attempts."""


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
        self.auth_failed = False        # a wrong password: callers should not reconnect with it
        self.bytes_in = 0               # since connecting
        self.level = 0                  # the server's picture quality level, 0 best .. 5
        self.rtt_ms = None
        self.connected_at = None
        self._ping_sent = {}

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

    def running(self):
        return self._thread is not None and self._thread.is_alive()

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
            self._send(AUDIO_CONTROL, bytes([1 if on else 0, AUDIO_MASK]))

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
            raise AuthError("login refused%s" % (": " + reason if reason else " (wrong password?)"))
        if flags & 1:
            want = hmac.new(key, b"RSCR-server" + snonce + cnonce, hashlib.sha256).digest()
            if not hmac.compare_digest(want, p[1:33]):
                raise AuthError("the server did not prove it knows the password")

    def _recv(self):
        mtype, n = struct.unpack("<BI", _recv_exact(self.sock, 5))
        if not 1 <= mtype <= 15 or n > 64 << 20:
            raise RuntimeError("protocol error (message %#x, %d bytes)" % (mtype, n))
        self.bytes_in += 5 + n
        return mtype, _recv_exact(self.sock, n)

    def stats(self):
        """For a status line: frames per second and Mbit/s since the last call, quality level, round trip."""
        now = time.monotonic()
        last = getattr(self, "_stats_last", None)
        self._stats_last = (now, self.frames, self.bytes_in)
        if last is None or now - last[0] <= 0:
            return None
        dt = now - last[0]
        return {"fps": (self.frames - last[1]) / dt, "mbit": (self.bytes_in - last[2]) * 8 / dt / 1e6,
                "level": self.level, "rtt_ms": self.rtt_ms, "audio": self.audio_format}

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
        seq, self.level, count = struct.unpack_from("<IBH", p)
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
                elif codec == ZSTD:
                    raw = zstd_decode(data, size)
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
        if codec == AUDIO_PCM16:
            pcm = p[10:10 + frames * ch * 2]
        elif codec == AUDIO_LOSSLESS:
            try:
                pcm = lossless_decode(p[10:], frames, ch)
            except Exception:
                return                               # a corrupt block is skipped; the next decodes on its own
        else:
            return
        self.on_audio(rate, ch, position, pcm)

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
                elif mtype == PONG:
                    t = self._ping_sent.pop(p[:8], None)
                    if t is not None:
                        self.rtt_ms = (time.perf_counter() - t) * 1000.0
                elif mtype == AUDIO_FORMAT:
                    rate, ch, codec = struct.unpack_from("<IBB", p)
                    self.audio_format = (rate, ch, codec)
                elif mtype == AUDIO:
                    self._audio(p)
                elif mtype == BYE:
                    raise ConnectionError(p[1:1 + p[0]].decode("utf-8", "replace") if p else "bye")
                if time.monotonic() - last_ping > 2:     # keep-alive, and the round trip for the status line
                    tok = struct.pack("<Q", int(time.time() * 1000))
                    self._ping_sent = {tok: time.perf_counter()}
                    self._send(PING, tok)
                    last_ping = time.monotonic()
        except Exception as e:
            if not self._stop.is_set():
                self.error = str(e)
                self.auth_failed = isinstance(e, AuthError)
                self._status("screen sharing: %s" % e)
        finally:
            try:
                if self.sock:
                    self.sock.close()
            except Exception:
                pass
            self.sock = None


class RemoteScreenAudio:
    """The MPC's audio from screen sharing, offered like the app's Link Audio receiver: subscribers get
    queues of 16-byte-header "LA" records (b"LA", channels, 0, frames u16, 0, 0, rate u32, count u32, then
    16-bit samples), so the desktop player, its output picker and the OBS audio stream work unchanged."""

    def __init__(self, client):
        self.client = client
        self._lock = threading.Lock()
        self._subs = set()
        self.rate = 0
        self.nch = 0
        self.last_audio = 0.0
        self._count = 0

    def feed(self, rate, channels, pcm):
        """Called with each decoded audio block (from RemoteScreen's on_audio)."""
        frame_bytes = channels * 2
        with self._lock:
            self.rate, self.nch = rate, channels
            self.last_audio = time.monotonic()
            subs = list(self._subs)
        if not subs:
            return
        max_frames = 8192
        for off in range(0, len(pcm), max_frames * frame_bytes):
            chunk = pcm[off:off + max_frames * frame_bytes]
            frames = len(chunk) // frame_bytes
            self._count = (self._count + 1) & 0xFFFFFFFF
            rec = (b"LA" + bytes([channels, 0]) + struct.pack("<HxxII", frames, rate, self._count) +
                   bytes(chunk[:frames * frame_bytes]))
            for q in subs:
                try:
                    q.put_nowait(rec)
                except Exception:                    # full: drop the oldest, as the Link Audio receiver does
                    try:
                        q.get_nowait()
                        q.put_nowait(rec)
                    except Exception:
                        pass

    def subscribe(self):
        import queue
        q = queue.Queue(maxsize=256)          # same small cap as LinkAudioReceiver (bounded latency)
        with self._lock:
            self._subs.add(q)
            first = len(self._subs) == 1
        if first:
            try:
                self.client.set_audio(True)
            except Exception:
                pass
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs.discard(q)
            last = not self._subs
        if last:
            try:
                self.client.set_audio(False)
            except Exception:
                pass

    def status(self):
        c = self.client
        connected = c.connected()
        offered = bool(c.audio_caps)
        err = ""
        if c.auth_failed:
            err = "the Remote Screen password was refused"
        elif c.error:
            err = c.error
        elif connected and not offered:
            err = "the MPC does not share its audio (Preferences > Enhancements > Remote Screen > Share Audio)"
        with self._lock:
            return {"running": connected and offered, "peers": 1 if connected else 0,
                    "source": "MPC Main (Remote Screen)", "channels": 1 if offered else 0,
                    "rate": self.rate, "nch": self.nch, "via": "rscreen", "remote_error": err}

    def close(self):
        with self._lock:
            self._subs.clear()
