"""Virtual MPC inputs (computer -> MPC): Input 3/4, 5/6 and 7/8.

Three independent sources can be enabled at once and are mixed into the 6-channel
MVI1 stream that mvc_audiotap.so listens for on 127.0.0.1:9106 of the MPC (over SSH
`nc`).  Channel order in the stream: L34 R34 L56 R56 L78 R78 (int16, 44.1 kHz, 128
frames per packet):
    Windows input device (waveIn)  -> MPC Input 3/4
    Desktop audio (WASAPI loopback) -> MPC Input 5/6
    WAV file (looping)             -> MPC Input 7/8
Inputs 1/2 are the MPC's hardware capture and are not touched.
"""
import ctypes
import os
import queue
import struct
import subprocess
import threading
import time
import uuid
import wave
from ctypes import wintypes

BLOCK_FRAMES = 128
RATE = 44100
BLOCK_BYTES = BLOCK_FRAMES * 2 * 2          # stereo int16
PACKET_HDR = 16
SSH_TARGET_FMT = "%s@%s"
_IN_PORT = 9106

_SSH_OPTS = [
    "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=" + os.devnull, "-o", "ConnectTimeout=8",
    "-o", "ServerAliveInterval=15", "-o", "LogLevel=ERROR",
]


def _no_window():
    try:
        return subprocess.CREATE_NO_WINDOW
    except AttributeError:
        return 0


# ---------------------------------------------------------------- waveIn devices
class _WAVEINCAPSW(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD),
                ("vDriverVersion", wintypes.UINT), ("szPname", wintypes.WCHAR * 32),
                ("dwFormats", wintypes.DWORD), ("wChannels", wintypes.WORD),
                ("wReserved1", wintypes.WORD)]


class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
                ("nSamplesPerSec", wintypes.DWORD), ("nAvgBytesPerSec", wintypes.DWORD),
                ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD),
                ("cbSize", wintypes.WORD)]


class _WAVEHDR(ctypes.Structure):
    pass


_WAVEHDR._fields_ = [
    ("lpData", ctypes.c_void_p), ("dwBufferLength", wintypes.DWORD),
    ("dwBytesRecorded", wintypes.DWORD), ("dwUser", ctypes.c_void_p),
    ("dwFlags", wintypes.DWORD), ("dwLoops", wintypes.DWORD),
    ("lpNext", ctypes.POINTER(_WAVEHDR)), ("reserved", ctypes.c_void_p)]


def list_wavein_devices():
    """Names of Windows recording devices (waveIn), in device-index order."""
    if os.name != "nt":
        return []
    try:
        winmm = ctypes.windll.winmm
        n = winmm.waveInGetNumDevs()
        out = []
        for i in range(int(n)):
            caps = _WAVEINCAPSW()
            if winmm.waveInGetDevCapsW(ctypes.c_size_t(i), ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                out.append(caps.szPname)
        return out
    except Exception:
        return []


# ---------------------------------------------------------------- WAV-file source
class FileSource:
    def __init__(self):
        self._lock = threading.Lock()
        self._data = b""
        self._pos = 0
        self.path = ""
        self.error = ""

    def open(self, path):
        with self._lock:
            self._data = b""
            self._pos = 0
            self.path = path or ""
            self.error = ""
            try:
                with wave.open(path, "rb") as w:
                    ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
                    raw = w.readframes(n)
                if width != 2:
                    self.error = "only 16-bit WAV is supported"
                    return False
                if ch == 1:
                    out = bytearray(len(raw) * 2)
                    for i in range(0, len(raw), 2):
                        out[i * 2:i * 2 + 4] = raw[i:i + 2] * 2
                    pcm, ch = bytes(out), 2
                elif ch >= 2:
                    out = bytearray((len(raw) // (2 * ch)) * 4)
                    for f in range(len(raw) // (2 * ch)):
                        src = f * 2 * ch
                        out[f * 4:f * 4 + 4] = raw[src:src + 4]
                    pcm, ch = bytes(out), 2
                else:
                    return False
                if rate != RATE and len(pcm) >= 4:
                    frames = len(pcm) // 4
                    newn = max(1, int(frames * RATE / float(rate)))
                    out = bytearray(newn * 4)
                    for i in range(newn):
                        a = i * rate / float(RATE)
                        j = int(a)
                        fr = (a - j)
                        if j + 1 >= frames:
                            out[i * 4:i * 4 + 4] = pcm[j * 4:j * 4 + 4]
                            continue
                        for c in range(2):
                            s0 = struct.unpack_from("<h", pcm, j * 4 + c * 2)[0]
                            s1 = struct.unpack_from("<h", pcm, (j + 1) * 4 + c * 2)[0]
                            struct.pack_into("<h", out, i * 4 + c * 2, int(s0 + (s1 - s0) * fr))
                    pcm = bytes(out)
                self._data = pcm
                return bool(pcm)
            except Exception as e:
                self.error = str(e)
                return False

    def read(self, nbytes):
        with self._lock:
            d = self._data
            if not d:
                return None
            p = self._pos
            if p + nbytes > len(d):
                out = d[p:] + d[0:p + nbytes - len(d)]
                self._pos = (p + nbytes - len(d)) % len(d)
                return out
            self._pos = p + nbytes
            return d[p:p + nbytes]

    def close(self):
        with self._lock:
            self._data = b""
            self._pos = 0


# ---------------------------------------------------------------- waveIn capture
class WaveInSource:
    """Capture from a Windows input device via winmm waveIn (44.1 kHz stereo 16-bit)."""

    def __init__(self):
        self._bufs = []
        self._hdrs = []
        self._cq = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.UINT,
                                      ctypes.c_void_p, ctypes.c_void_p)
        self._queue = queue.Queue(maxsize=200)
        self._lock = threading.Lock()
        self._h = None
        self._cb = None
        self.error = ""
        self.device = ""

    def _on_data(self, hwi, uMsg, dwInstance, dwParam1):
        try:
            if uMsg == 0x3C0:                 # WIM_DATA
                hdr = ctypes.cast(dwParam1, ctypes.POINTER(_WAVEHDR)).contents
                data = ctypes.string_at(hdr.lpData, hdr.dwBytesRecorded)
                try:
                    self._queue.put_nowait(bytes(data))
                except queue.Full:
                    pass
                if self._h:
                    ctypes.windll.winmm.waveInAddBuffer(wintypes.HANDLE(self._h.value), dwParam1, ctypes.sizeof(_WAVEHDR))
        except Exception:
            pass

    def open(self, device_index=0, name=""):
        self.close()
        if os.name != "nt":
            self.error = "waveIn needs Windows"
            return False
        try:
            winmm = ctypes.windll.winmm
            fmt = _WAVEFORMATEX(1, 2, RATE, RATE * 4, 4, 16, 0)
            h = wintypes.HANDLE()
            self._cb = self._cq(self._on_data)
            rc = winmm.waveInOpen(ctypes.byref(h), wintypes.UINT(device_index), ctypes.byref(fmt),
                                  self._cb, 0, 0x00030000)          # CALLBACK_FUNCTION
            if rc != 0:
                self.error = "waveInOpen failed (%d)" % rc
                return False
            self._h = h
            self._hdrs = []
            self._bufs = []
            for _ in range(6):
                buf = ctypes.create_string_buffer(16384)
                hdr = _WAVEHDR()
                hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
                hdr.dwBufferLength = 16384
                hdr.dwFlags = 0
                winmm.waveInPrepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR))
                winmm.waveInAddBuffer(h, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR))
                self._bufs.append(buf)
                self._hdrs.append(hdr)
            rc = winmm.waveInStart(h)
            if rc != 0:
                self.error = "waveInStart failed (%d)" % rc
                self.close()
                return False
            self.device = name
            self.error = ""
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def read(self, nbytes):
        try:
            chunk = self._queue.get_nowait()
        except queue.Empty:
            return None
        # keep one pending remainder
        with self._lock:
            pend = getattr(self, "_pend", b"") + chunk
            if len(pend) >= nbytes:
                out, self._pend = pend[:nbytes], pend[nbytes:]
                return out
            self._pend = pend[-8192:]
        return None

    def close(self):
        h = self._h
        self._h = None
        if h is not None and os.name == "nt":
            try:
                winmm = ctypes.windll.winmm
                winmm.waveInStop(h)
                winmm.waveInReset(h)
                for hdr in self._hdrs:
                    winmm.waveInUnprepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR))
                winmm.waveInClose(h)
            except Exception:
                pass
        self._hdrs = []
        self._bufs = []
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break


# ---------------------------------------------------------------- WASAPI loopback
def _guid(s):
    b = uuid.UUID(s).bytes_le
    return (ctypes.c_ubyte * 16)(*b)


def _com_call(iface, idx, restype, argtypes, *args):
    vt = ctypes.cast(iface, ctypes.POINTER(ctypes.c_void_p))
    fnptr = ctypes.cast(vt[0], ctypes.POINTER(ctypes.c_void_p))[idx]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fnptr)(iface, *args)


_CLSID_MMDEVICE_ENUM = "BCDE0395-E52F-467C-8E3D-C4579291692E"
_IID_MMDEVICE_ENUM = "A95664D2-9614-4F35-A746-DE8DB63617E6"
_IID_IAUDIO_CLIENT = "1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"
_IID_IAUDIO_CAPTURE = "C8ADBD64-E71E-48a0-A4DE-185C395CD317"
_SUBTYPE_FLOAT = "00000003-0000-0010-8000-00aa00389b71"
_SUBTYPE_PCM = "00000001-0000-0010-8000-00aa00389b71"


class DesktopLoopbackSource:
    """Capture the PC's default playback device via WASAPI loopback (44.1 kHz stereo)."""

    def __init__(self):
        self.error = ""
        self.running = False
        self._stop = None
        self._thread = None
        self._lock = threading.Lock()
        self._q = queue.Queue(maxsize=400)
        self._buf = b""

    def start(self):
        self.stop()
        if os.name != "nt":
            self.error = "desktop audio needs Windows"
            return False
        self.error = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if self.running or self.error:
                break
            time.sleep(0.05)
        return bool(self.running)

    def stop(self):
        st, t = self._stop, self._thread
        self._stop = None
        self._thread = None
        if st is not None:
            st.set()
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        self.running = False

    def _run(self, stop):
        try:
            ole32 = ctypes.windll.ole32
            ole32.CoInitializeEx(None, 0)
            enum = ctypes.c_void_p()
            clsid = _guid(_CLSID_MMDEVICE_ENUM)
            iid = _guid(_IID_MMDEVICE_ENUM)
            hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 23, ctypes.byref(iid), ctypes.byref(enum))
            if hr != 0 or not enum.value:
                self.error = "CoCreateInstance failed 0x%08x" % (hr & 0xFFFFFFFF)
                return
            dev = ctypes.c_void_p()
            hr = _com_call(enum, 4, ctypes.c_long, [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)], 0, 0, ctypes.byref(dev))
            if hr != 0 or not dev.value:
                self.error = "GetDefaultAudioEndpoint failed 0x%08x" % (hr & 0xFFFFFFFF)
                return
            client = ctypes.c_void_p()
            iid = _guid(_IID_IAUDIO_CLIENT)
            hr = _com_call(dev, 3, ctypes.c_long, [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(iid), 23, None, ctypes.byref(client))
            if hr != 0 or not client.value:
                self.error = "Activate(IAudioClient) failed 0x%08x" % (hr & 0xFFFFFFFF)
                return
            pfmt = ctypes.c_void_p()
            hr = _com_call(client, 8, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(pfmt))
            if hr != 0 or not pfmt.value:
                self.error = "GetMixFormat failed 0x%08x" % (hr & 0xFFFFFFFF)
                return
            wf = ctypes.cast(pfmt, ctypes.POINTER(_WAVEFORMATEX)).contents
            tag, nch, rate, bps = wf.wFormatTag, wf.nChannels, wf.nSamplesPerSec, wf.wBitsPerSample
            is_float = (tag == 3)
            if tag == 0xFFFE:                       # WAVE_FORMAT_EXTENSIBLE: SubFormat at offset 24
                sub = ctypes.string_at(ctypes.cast(pfmt, ctypes.c_void_p).value + 24, 16)
                is_float = (bytes(sub) == bytes(_guid(_SUBTYPE_FLOAT)))
            hr = _com_call(client, 3, ctypes.c_long, [ctypes.c_int, ctypes.c_uint32, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_void_p, ctypes.c_void_p], 0, 0x20000, 10000000, 0, pfmt, None)
            if hr != 0:
                self.error = "IAudioClient.Initialize(loopback) failed 0x%08x" % (hr & 0xFFFFFFFF)
                return
            cap = ctypes.c_void_p()
            iid = _guid(_IID_IAUDIO_CAPTURE)
            hr = _com_call(client, 14, ctypes.c_long, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(iid), ctypes.byref(cap))
            if hr != 0 or not cap.value:
                self.error = "GetService(IAudioCaptureClient) failed 0x%08x" % (hr & 0xFFFFFFFF)
                return
            _com_call(client, 10, ctypes.c_long, [])     # Start
            self.running = True
            frames_per = 1024 if rate > 48000 else 512
            while not stop.is_set():
                got = 0
                for _ in range(50):
                    n = wintypes.UINT(0)
                    _com_call(cap, 5, ctypes.c_long, [ctypes.POINTER(wintypes.UINT)], ctypes.byref(n))
                    if n.value == 0:
                        break
                    data = ctypes.c_void_p()
                    nf = wintypes.UINT(0)
                    flags = wintypes.DWORD(0)
                    devpos = ctypes.c_ulonglong(0)
                    qpc = ctypes.c_ulonglong(0)
                    hr = _com_call(cap, 3, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_ulonglong), ctypes.POINTER(ctypes.c_ulonglong)], ctypes.byref(data), ctypes.byref(nf), ctypes.byref(flags), ctypes.byref(devpos), ctypes.byref(qpc))
                    if hr != 0:
                        break
                    if nf.value and data.value:
                        self._push(data.value, nf.value, nch, rate, bps, is_float)
                        got += nf.value
                    _com_call(cap, 4, ctypes.c_long, [wintypes.UINT], nf.value)
                if got == 0:
                    time.sleep(0.004)
            _com_call(client, 11, ctypes.c_long, [])     # Stop
        except Exception as e:
            self.error = str(e)
        finally:
            self.running = False

    def _push(self, ptr, nframes, nch, rate, bps, is_float):
        try:
            bps_b = (bps // 8) if bps else (4 if is_float else 2)
            raw = ctypes.string_at(ptr, nframes * nch * bps_b)
            # to stereo int16 at source rate
            out = bytearray(nframes * 4)
            if is_float and bps_b == 4:
                for i in range(nframes):
                    for c in range(2):
                        sc = c if c < nch else 0
                        v = struct.unpack_from("<f", raw, (i * nch + sc) * 4)[0]
                        if not (v == v):
                            v = 0.0
                        v = max(-1.0, min(1.0, v))
                        struct.pack_into("<h", out, i * 4 + c * 2, int(v * 32767))
            elif bps_b == 2:
                for i in range(nframes):
                    for c in range(2):
                        sc = c if c < nch else 0
                        struct.pack_into("<h", out, i * 4 + c * 2, struct.unpack_from("<h", raw, (i * nch + sc) * 2)[0])
            else:
                return
            pcm = bytes(out)
            if rate != RATE and len(pcm) >= 4:
                frames = len(pcm) // 4
                newn = max(1, int(frames * RATE / float(rate)))
                res = bytearray(newn * 4)
                for i in range(newn):
                    a = i * rate / float(RATE)
                    j = int(a)
                    if j >= frames:
                        j = frames - 1
                    res[i * 4:i * 4 + 4] = pcm[j * 4:j * 4 + 4]
                pcm = bytes(res)
            try:
                self._q.put_nowait(pcm)
            except queue.Full:
                pass
        except Exception:
            pass

    def read(self, nbytes):
        try:
            chunk = self._q.get_nowait()
        except queue.Empty:
            return None
        with self._lock:
            pend = self._buf + chunk
            if len(pend) >= nbytes:
                out, self._buf = pend[:nbytes], pend[nbytes:]
                self._buf = self._buf[-32768:]
                return out
            self._buf = pend[-32768:]
        return None


# ---------------------------------------------------------------- sender
class MpcInputSender:
    """Sends the enabled sources to MPC inputs 3/4, 5/6, 7/8 as 6-ch MVI1 packets."""

    def __init__(self, remote_host=None, remote_user="root"):
        self.remote_host = remote_host
        self.remote_user = remote_user or "root"
        self.device = WaveInSource()
        self.desktop = DesktopLoopbackSource()
        self.file = FileSource()
        self.levels = {"device": 0.0, "desktop": 0.0, "file": 0.0}
        self.record_path = ""
        self.recording = False
        self.sent = 0
        self.error = ""
        self._enabled = {"device": False, "desktop": False, "file": False}
        self._gain = {"device": 1.0, "desktop": 1.0, "file": 1.0}
        self._proc = None
        self._thread = None
        self._stop = None
        self._lock = threading.Lock()
        self._rec_w = None
        self._file_path = ""
        self._dev_index = 0

    # --- configuration ---
    def configure(self, device_on=None, device_index=None, device_name=None,
                  desktop_on=None, file_on=None, file_path=None,
                  gain=None):
        changed = False
        with self._lock:
            if device_on is not None and bool(device_on) != self._enabled["device"]:
                self._enabled["device"] = bool(device_on); changed = True
            if desktop_on is not None and bool(desktop_on) != self._enabled["desktop"]:
                self._enabled["desktop"] = bool(desktop_on); changed = True
            if file_on is not None and bool(file_on) != self._enabled["file"]:
                self._enabled["file"] = bool(file_on); changed = True
            if device_index is not None:
                self._dev_index = int(device_index)
                self._pending_dev = (int(device_index), device_name or "")
                changed = True
            if file_path is not None and file_path != self._file_path:
                self._file_path = file_path
                self._pending_file = file_path
                changed = True
            if gain:
                for k, v in gain.items():
                    if k in self._gain:
                        self._gain[k] = float(v)
            any_on = any(self._enabled.values())
        if any_on:
            self._ensure_running()
        self._apply_sources()
        return changed

    def active(self):
        with self._lock:
            return any(self._enabled.values())

    def _apply_sources(self):
        with self._lock:
            en = dict(self._enabled)
            pend_dev = getattr(self, "_pending_dev", None); self._pending_dev = None
            pend_file = getattr(self, "_pending_file", None); self._pending_file = None
        if en["device"]:
            if pend_dev is not None or not self.device._h:
                idx, name = pend_dev or (self._dev_index, "")
                if not self.device.open(idx, name):
                    self.error = "input device: " + (self.device.error or "open failed")
        else:
            self.device.close()
        if en["desktop"]:
            if not self.desktop.running:
                if not self.desktop.start():
                    self.error = "desktop audio: " + (self.desktop.error or "unavailable")
        else:
            self.desktop.stop()
        if en["file"]:
            if pend_file is not None or not self.file._data:
                if not self.file.open(self._file_path):
                    self.error = "file: " + (self.file.error or "cannot open")
        else:
            self.file.close()

    def _ensure_running(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
            self._thread.start()

    def stop(self):
        with self._lock:
            st = self._stop
            self._stop = None
            self._thread = None
        if st is not None:
            st.set()
        self.device.close()
        self.desktop.stop()
        self.file.close()
        self._stop_record()

    def _open_stream(self):
        target = SSH_TARGET_FMT % (self.remote_user, self.remote_host)
        try:
            return subprocess.Popen(
                ["ssh", *_SSH_OPTS, target, "exec nc 127.0.0.1 %d" % _IN_PORT],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=_no_window())
        except Exception as e:
            self.error = str(e)
            return None

    def _run(self, stop):
        seq = 0
        nxt = time.monotonic()
        proc = None
        zeros = bytes(BLOCK_BYTES)
        dt = BLOCK_FRAMES / float(RATE)
        while not stop.is_set():
            if proc is None or proc.poll() is not None:
                proc = self._open_stream()
                if proc is None:
                    time.sleep(0.5)
                    continue
            with self._lock:
                en = dict(self._enabled)
                gain = dict(self._gain)
            parts = []
            for name in ("device", "desktop", "file"):
                src = {"device": self.device, "desktop": self.desktop, "file": self.file}[name]
                data = None
                if en.get(name):
                    try:
                        data = src.read(BLOCK_BYTES)
                    except Exception:
                        data = None
                if data is None or len(data) != BLOCK_BYTES:
                    data = zeros
                    pk = 0.0
                else:
                    pk = 0.0
                    g = gain.get(name, 1.0)
                    if g != 1.0:
                        vals = struct.unpack("<%dh" % (len(data) // 2), data)
                        vals = [max(-32768, min(32767, int(v * g))) for v in vals]
                        data = struct.pack("<%dh" % len(vals), *vals)
                    try:
                        mv = max(abs(v) for v in struct.unpack("<%dh" % (len(data) // 2), data))
                        pk = mv / 32768.0
                    except Exception:
                        pk = 0.0
                self.levels[name] = pk
                parts.append(data)
            try:
                pkt = (b"MVI1" + struct.pack("<BBHII", 6, 0, BLOCK_FRAMES, seq & 0xFFFFFFFF, RATE) +
                       parts[0] + parts[1] + parts[2])
                proc.stdin.write(pkt)
                proc.stdin.flush()
                seq += 1
                self.sent += 1
                self.error = ""
            except Exception as e:
                self.error = str(e)
                try:
                    proc.kill()
                except Exception:
                    pass
                proc = None
            self._record_block(parts)
            nxt += dt
            wait = nxt - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            else:
                nxt = time.monotonic()
        try:
            if proc is not None:
                proc.kill()
        except Exception:
            pass

    # --- recording of what is sent (6-ch WAV) ---
    def start_record(self, path):
        self._stop_record()
        try:
            w = wave.open(path, "wb")
            w.setnchannels(6)
            w.setsampwidth(2)
            w.setframerate(RATE)
            with self._lock:
                self._rec_w = w
            self.record_path = path
            self.recording = True
            return True
        except Exception as e:
            self.error = "record: %s" % e
            return False

    def _stop_record(self):
        with self._lock:
            w = self._rec_w
            self._rec_w = None
        self.recording = False
        if w is not None:
            try:
                w.close()
            except Exception:
                pass

    def stop_record(self):
        self._stop_record()

    def _record_block(self, parts):
        with self._lock:
            w = self._rec_w
        if w is None:
            return
        try:
            # de-interleave the three stereo blocks into 6 interleaved channels
            a, b, c = parts
            out = bytearray(BLOCK_FRAMES * 12)
            for i in range(BLOCK_FRAMES):
                out[i * 12:i * 12 + 4] = a[i * 4:i * 4 + 4]
                out[i * 12 + 4:i * 12 + 8] = b[i * 4:i * 4 + 4]
                out[i * 12 + 8:i * 12 + 12] = c[i * 4:i * 4 + 4]
            w.writeframes(bytes(out))
        except Exception:
            pass

    def status(self):
        return {"active": self.active(), "sent": self.sent,
                "levels": dict(self.levels), "recording": self.recording,
                "record_path": self.record_path, "error": self.error}
