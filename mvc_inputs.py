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
import array
import ctypes
import os
import queue
import struct
import subprocess
import threading
import time
import uuid
try:
    import numpy as _np
except Exception:
    _np = None
import wave
from ctypes import wintypes

BLOCK_FRAMES = 128
RATE = 44100
BLOCK_BYTES = BLOCK_FRAMES * 2 * 2          # stereo int16


def mmcss_enter(task="Pro Audio"):
    """Enter a Windows MMCSS task on the calling thread; returns a token or None.

    The USB sender feeds waveOut in 2.9 ms ticks / 11.6 ms buffers; under CPU load
    (video decode, builds, tools) normal-priority threads can be delayed past the
    tiny 256-frame gadget buffer and the MPC input underruns (audible ticks). The
    "Pro Audio" profile raises that one thread ahead of ordinary work.
    """
    if os.name != "nt":
        return None
    try:
        avrt = ctypes.WinDLL("avrt")
        avrt.AvSetMmThreadCharacteristicsW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        avrt.AvSetMmThreadCharacteristicsW.restype = wintypes.HANDLE
        avrt.AvRevertMmThreadCharacteristics.argtypes = [wintypes.HANDLE]
        avrt.AvRevertMmThreadCharacteristics.restype = wintypes.BOOL
        idx = wintypes.DWORD(0)
        h = avrt.AvSetMmThreadCharacteristicsW(str(task), ctypes.byref(idx))
        return (avrt, h) if h else None
    except Exception:
        return None


def mmcss_leave(tok):
    if not tok:
        return
    try:
        tok[0].AvRevertMmThreadCharacteristics(tok[1])
    except Exception:
        pass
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
_WINMM = None


def _get_winmm():
    """winmm with proper 64-bit prototypes (without argtypes ctypes truncates LPARAM to
    32 bits, so waveInAddBuffer failed in the WIM_DATA callback and capture stopped after
    the first few buffers - ~0.5 s of audio)."""
    global _WINMM
    if _WINMM is None:
        wm = ctypes.windll.winmm
        wm.waveInOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT, ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
        wm.waveInOpen.restype = wintypes.UINT
        wm.waveInPrepareHeader.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.UINT]
        wm.waveInPrepareHeader.restype = wintypes.UINT
        wm.waveInAddBuffer.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.UINT]
        wm.waveInAddBuffer.restype = wintypes.UINT
        wm.waveInStart.argtypes = [wintypes.HANDLE]
        wm.waveInStart.restype = wintypes.UINT
        wm.waveInStop.argtypes = [wintypes.HANDLE]
        wm.waveInStop.restype = wintypes.UINT
        wm.waveInReset.argtypes = [wintypes.HANDLE]
        wm.waveInReset.restype = wintypes.UINT
        wm.waveInUnprepareHeader.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.UINT]
        wm.waveInUnprepareHeader.restype = wintypes.UINT
        wm.waveInClose.argtypes = [wintypes.HANDLE]
        wm.waveInClose.restype = wintypes.UINT
        _WINMM = wm
    return _WINMM


class WaveInSource:
    """Capture from a Windows input device via winmm waveIn (44.1 kHz stereo 16-bit)."""

    BUF_BYTES = 8192
    BUF_COUNT = 8

    def __init__(self):
        self._bufs = []
        self._hdrs = []
        self._cq = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.UINT,
                                      ctypes.c_size_t, ctypes.c_size_t)
        # Each 8 KB buffer is ~46 ms of 44.1 kHz stereo; 4 buffers bound the queue to ~185 ms
        # (it was 200 buffers = 9 s, so any stall became a permanent seconds-long delay).
        self._queue = queue.Queue(maxsize=4)
        self._lock = threading.Lock()
        self._h = None
        self._cb = None
        self.error = ""
        self.device = ""

    def _on_data(self, hwi, uMsg, dwInstance, dwParam1):
        try:
            if uMsg == 0x3C0:                 # WIM_DATA
                hdr = ctypes.cast(ctypes.c_void_p(dwParam1), ctypes.POINTER(_WAVEHDR)).contents
                data = ctypes.string_at(hdr.lpData, hdr.dwBytesRecorded)
                try:
                    self._queue.put_nowait(bytes(data))
                except queue.Full:             # keep the newest audio, drop the oldest buffer
                    try:
                        self._queue.get_nowait()
                        self._queue.put_nowait(bytes(data))
                    except Exception:
                        pass
                h = self._h
                if h is not None:
                    rc = _get_winmm().waveInAddBuffer(h, ctypes.c_void_p(dwParam1),
                                                      ctypes.sizeof(_WAVEHDR))
                    if rc != 0:
                        self.error = "waveInAddBuffer failed (%d)" % rc
        except Exception as e:
            self.error = "waveIn callback: %s" % e

    def open(self, device_index=0, name=""):
        self.close()
        if os.name != "nt":
            self.error = "waveIn needs Windows"
            return False
        try:
            winmm = _get_winmm()
            fmt = _WAVEFORMATEX(1, 2, RATE, RATE * 4, 4, 16, 0)
            h = wintypes.HANDLE()
            self._cb = self._cq(self._on_data)
            rc = winmm.waveInOpen(ctypes.byref(h), wintypes.UINT(device_index), ctypes.byref(fmt),
                                  ctypes.cast(self._cb, ctypes.c_void_p), 0, 0x00030000)  # CALLBACK_FUNCTION
            if rc != 0:
                self.error = "waveInOpen failed (%d)" % rc
                return False
            self._h = h
            self._hdrs = []
            self._bufs = []
            for _ in range(self.BUF_COUNT):
                buf = ctypes.create_string_buffer(self.BUF_BYTES)
                hdr = _WAVEHDR()
                hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
                hdr.dwBufferLength = self.BUF_BYTES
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

    def flush(self):
        with self._lock:
            self._pend = b""
            try:
                while True:
                    self._queue.get_nowait()
            except queue.Empty:
                pass

    def read(self, nbytes):
        # Serve the pending remainder first; only pull from the callback queue when needed.
        with self._lock:
            pend = getattr(self, "_pend", b"")
            if self._queue.qsize() > 2:       # backlog (sender stalled): keep only the newest ~90 ms
                while self._queue.qsize() > 2:
                    try:
                        self._queue.get_nowait()
                    except queue.Empty:
                        break
                pend = b""
                self._pend = b""
            while len(pend) < nbytes:
                try:
                    pend += self._queue.get_nowait()
                except queue.Empty:
                    break
            if len(pend) >= nbytes:
                out, self._pend = pend[:nbytes], pend[nbytes:]
                return out
            self._pend = pend[-32768:]
        return None

    def close(self):
        h = self._h
        self._h = None
        if h is not None and os.name == "nt":
            try:
                winmm = _get_winmm()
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
_IID_IAUDIO_RENDER = "F294ACFC-3146-4483-A7BF-ADDCA7C260E2"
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
        # WASAPI packets are ~10 ms; 16 packets bound this source (it was 400 = 4 s, and a
        # backlog never drained because read() and the capture run at the same real-time rate,
        # so a single stall left the MPC seconds behind).
        self._q = queue.Queue(maxsize=16)
        self._buf = b""
        self._rs_buf = array.array("h")        # pending stereo int16 frames at the device rate
        self._rs_pos = 0.0                      # fractional read position inside _rs_buf (frames)
        self._packets = 0
        self._silent = 0
        self._extra = b""                       # app-playback PCM mixed in (44.1 kHz stereo int16)
        self.extra_blocks = 0

    def start(self):
        self.stop()
        if os.name != "nt":
            self.error = "desktop audio needs Windows"
            return False
        self.error = ""
        self._buf = b""
        self._rs_buf = array.array("h")
        self._rs_pos = 0.0
        self._packets = 0
        self._silent = 0
        with self._lock:
            self._extra = b""
            self.extra_blocks = 0
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if self.running or self.error:
                break
            time.sleep(0.05)
        if self.running:
            # The poll interval above (up to 50 ms) can leave several loopback packets
            # queued before the reader starts; keep only the newest ~2 (~20 ms) so the
            # stream starts with little latency while still having a little cushion.
            with self._lock:
                while self._q.qsize() > 2:
                    try:
                        self._q.get_nowait()
                    except queue.Empty:
                        break
        return bool(self.running)

    def stop(self):
        st, t = self._stop, self._thread
        self._stop = None
        self._thread = None
        if st is not None:
            st.set()
        if t is not None and t.ident is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        self.running = False

    def _run(self, stop):
        k32 = ctypes.windll.kernel32
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        ev = None
        use_events = False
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
            # Event-driven loopback: block in WaitForSingleObject until the engine has a
            # packet instead of polling every 2-4 ms; fall back to the polling buffer.
            ev = k32.CreateEventW(None, False, False, None)
            if ev:
                hr = _com_call(client, 3, ctypes.c_long, [ctypes.c_int, ctypes.c_uint32, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_void_p, ctypes.c_void_p], 0, 0x60000, 1000000, 0, pfmt, None)
                if hr == 0:
                    hr = _com_call(client, 13, ctypes.c_long, [wintypes.HANDLE], ev)
                    use_events = (hr == 0)
            if not use_events:
                hr = _com_call(client, 3, ctypes.c_long, [ctypes.c_int, ctypes.c_uint32, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_void_p, ctypes.c_void_p], 0, 0x20000, 1000000, 0, pfmt, None)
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
                if use_events:
                    k32.WaitForSingleObject(ev, 20)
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
                    if nf.value:
                        is_silent = bool(flags.value & 0x2)      # AUDCLNT_BUFFERFLAGS_SILENT
                        if is_silent or not data.value:
                            self._push(None, nf.value, nch, rate, bps, is_float, silent=True)
                        else:
                            self._push(data.value, nf.value, nch, rate, bps, is_float)
                        got += nf.value
                    _com_call(cap, 4, ctypes.c_long, [wintypes.UINT], nf.value)
                # Polling fallback only: always yield a little (a tight GetNextPacketSize loop
                # burned a core between device periods and starved the sender thread).
                if not use_events:
                    time.sleep(0.002 if got else 0.004)
            _com_call(client, 11, ctypes.c_long, [])     # Stop
        except Exception as e:
            self.error = str(e)
        finally:
            if ev:
                try:
                    k32.CloseHandle(ev)
                except Exception:
                    pass
            self.running = False

    def _put_pcm(self, pcm):
        if pcm:
            try:
                self._q.put_nowait(pcm)
            except queue.Full:                # keep the newest audio, drop the oldest packet
                try:
                    self._q.get_nowait()
                    self._q.put_nowait(pcm)
                except Exception:
                    pass

    def _resample(self, pcm, rate):
        """Linear-interpolation resample of stereo int16 from `rate` to 44100 with continuous
        phase across chunks (nearest-neighbour per packet jittered the pitch and cracked)."""
        if rate == RATE:
            return pcm
        a = array.array("h")
        a.frombytes(pcm)
        buf = self._rs_buf
        buf.extend(a)
        step = float(rate) / float(RATE)          # input frames per output frame
        pos = self._rs_pos
        n = len(buf) // 2
        out = array.array("h")
        append = out.append
        while int(pos) + 1 < n:
            i = int(pos)
            fr = pos - i
            o = i * 2
            l0, r0 = buf[o], buf[o + 1]
            l1, r1 = buf[o + 2], buf[o + 3]
            append(int(l0 + (l1 - l0) * fr + (0.5 if l1 >= l0 else -0.5)))
            append(int(r0 + (r1 - r0) * fr + (0.5 if r1 >= r0 else -0.5)))
            pos += step
        if len(buf) > 2 * 8192:                   # keep memory bounded on long stalls
            drop = max(0, int(pos) - 2)
            del buf[:drop * 2]
            pos -= drop
        self._rs_pos = pos
        return out.tobytes()

    def _push(self, ptr, nframes, nch, rate, bps, is_float, silent=False):
        try:
            self._packets += 1
            if silent or not ptr:
                self._silent += 1
                if rate == RATE:
                    self._put_pcm(bytes(nframes * 4))
                else:
                    out_n = int(round(nframes * RATE / float(rate)))
                    self._put_pcm(bytes(max(1, out_n) * 4))
                return
            bps_b = (bps // 8) if bps else (4 if is_float else 2)
            raw = ctypes.string_at(ptr, nframes * nch * bps_b)
            out = array.array("h")
            append = out.append
            if is_float and bps_b == 4:
                a = array.array("f")
                a.frombytes(raw)
                if nch >= 2:
                    vals = a
                    i = 0
                    ln = len(vals)
                    while i + 1 < ln:
                        l = vals[i]
                        r = vals[i + 1]
                        i += nch
                        if l != l:
                            l = 0.0
                        elif l > 1.0:
                            l = 1.0
                        elif l < -1.0:
                            l = -1.0
                        if r != r:
                            r = 0.0
                        elif r > 1.0:
                            r = 1.0
                        elif r < -1.0:
                            r = -1.0
                        append(int(l * 32767.0))
                        append(int(r * 32767.0))
                else:
                    for v in a:
                        if v != v:
                            v = 0.0
                        elif v > 1.0:
                            v = 1.0
                        elif v < -1.0:
                            v = -1.0
                        s = int(v * 32767.0)
                        append(s)
                        append(s)
            elif bps_b == 2:
                a = array.array("h")
                a.frombytes(raw)
                if nch >= 2:
                    for i in range(0, len(a) - 1, nch):
                        append(a[i])
                        append(a[i + 1])
                else:
                    for v in a:
                        append(v)
                        append(v)
            elif bps_b == 4:                      # 32-bit int PCM
                a = array.array("i")
                a.frombytes(raw)
                if nch >= 2:
                    for i in range(0, len(a) - 1, nch):
                        append(a[i] >> 16)
                        append(a[i + 1] >> 16)
                else:
                    for v in a:
                        s = v >> 16
                        append(s)
                        append(s)
            else:
                return
            if len(out) & 1:
                out.pop()
            self._put_pcm(self._resample(out.tobytes(), rate))
        except Exception:
            pass

    def add_pcm(self, pcm):
        """Mix in PCM the WASAPI loopback cannot see (the app's own ASIO playback), 44.1 kHz stereo."""
        if not pcm:
            return
        with self._lock:
            self._extra += pcm
            if len(self._extra) > 2 * BLOCK_BYTES:
                self._extra = self._extra[-2 * BLOCK_BYTES:]
            self.extra_blocks += 1

    @staticmethod
    def _mix_pcm(a, b):
        aa = array.array("h")
        bb = array.array("h")
        aa.frombytes(a)
        bb.frombytes(b)
        out = array.array("h", [0] * len(aa))
        for i in range(len(aa)):
            v = aa[i] + bb[i]
            if v > 32767:
                v = 32767
            elif v < -32768:
                v = -32768
            out[i] = v
        return out.tobytes()

    def flush(self):
        """Drop buffered audio (used when the sender (re)connects so nothing stale plays)."""
        with self._lock:
            self._buf = b""
            self._extra = b""
            self._rs_buf = array.array("h")
            self._rs_pos = 0.0
            try:
                while True:
                    self._q.get_nowait()
            except queue.Empty:
                pass

    def read(self, nbytes):
        # Serve the pending remainder first; only pull new chunks when the buffer is short.
        # (The old version returned silence whenever the WASAPI queue happened to be empty,
        # chopping the stream into gaps between device periods -> crackle / low level.)
        # When the local output is an ASIO driver the loopback cannot hear the app's own
        # playback; that PCM arrives via add_pcm() and is mixed in here.
        with self._lock:
            if self._q.qsize() > 4:           # backlog (sender stalled): keep only the newest ~40 ms
                while self._q.qsize() > 4:
                    try:
                        self._q.get_nowait()
                    except queue.Empty:
                        break
                self._buf = b""
            while len(self._buf) < nbytes:
                try:
                    self._buf += self._q.get_nowait()
                except queue.Empty:
                    break
            base = None
            if len(self._buf) >= nbytes:
                base, self._buf = self._buf[:nbytes], self._buf[nbytes:]
            ex = None
            if len(self._extra) >= nbytes:
                ex, self._extra = self._extra[:nbytes], self._extra[nbytes:]
        if base is None:
            return ex
        if ex is None:
            return base
        return self._mix_pcm(base, ex)


# ---------------------------------------------------------------- app playback bridge
class AppPlaybackFeed:
    """Feed the app's own played audio into a DesktopLoopbackSource.

    WASAPI loopback only captures Windows shared-mode render endpoints; audio the app plays
    through an ASIO driver (e.g. "ASIO: Focusrite USB ASIO") bypasses the Windows mixer, so
    the loopback hears silence while the MPC audio is clearly playing. This bridge subscribes
    to the app's active audio receiver (the same 'LA' PCM records the desktop player sends to
    the ASIO helper) and adds that PCM to the DesktopLoopbackSource, so "Desktop audio
    (system loopback)" carries it as well.
    """

    def __init__(self, get_receiver, desktop, get_active=None):
        self.get_receiver = get_receiver
        self.desktop = desktop
        self.get_active = get_active
        self.sent = 0
        self._stop = None
        self._thread = None
        self._q = None
        self._receiver = None
        self._rs_buf = array.array("h")
        self._rs_pos = 0.0

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
        self._thread.start()

    def stop(self):
        st, t = self._stop, self._thread
        self._stop = None
        self._thread = None
        if st is not None:
            st.set()
        q, rx = self._q, self._receiver
        self._q = None
        self._receiver = None
        if rx is not None and q is not None:
            try:
                rx.unsubscribe(q)
            except Exception:
                pass
        if t is not None and t is not threading.current_thread():
            t.join(timeout=1.0)

    def _resample(self, pcm, rate):
        if rate == RATE:
            return pcm
        a = array.array("h")
        a.frombytes(pcm)
        buf = self._rs_buf
        buf.extend(a)
        step = float(rate) / float(RATE)
        pos = self._rs_pos
        n = len(buf) // 2
        out = array.array("h")
        append = out.append
        while int(pos) + 1 < n:
            i = int(pos)
            fr = pos - i
            o = i * 2
            l0, r0 = buf[o], buf[o + 1]
            l1, r1 = buf[o + 2], buf[o + 3]
            append(int(l0 + (l1 - l0) * fr + (0.5 if l1 >= l0 else -0.5)))
            append(int(r0 + (r1 - r0) * fr + (0.5 if r1 >= r0 else -0.5)))
            pos += step
        if len(buf) > 2 * 8192:
            drop = max(0, int(pos) - 2)
            del buf[:drop * 2]
            pos -= drop
        self._rs_pos = pos
        return out.tobytes()

    def _run(self, stop):
        while not stop.is_set():
            try:
                rx = self.get_receiver() if callable(self.get_receiver) else self.get_receiver
            except Exception:
                rx = None
            if rx is not self._receiver:
                old, oldq = self._receiver, self._q
                self._receiver, self._q = rx, None
                if old is not None and oldq is not None:
                    try:
                        old.unsubscribe(oldq)
                    except Exception:
                        pass
                if rx is not None:
                    try:
                        self._q = rx.subscribe()
                    except Exception:
                        self._q = None
                self._rs_buf = array.array("h")
                self._rs_pos = 0.0
            q = self._q
            if q is None:
                time.sleep(0.1)
                continue
            try:
                rec = q.get(timeout=0.25)
            except queue.Empty:
                continue
            except Exception:
                time.sleep(0.05)
                continue
            try:
                if callable(self.get_active):
                    try:
                        if not self.get_active():
                            continue
                    except Exception:
                        pass
                if not rec or len(rec) < 20 or rec[:2] != b"LA":
                    continue
                nch = rec[2]
                frames = struct.unpack_from("<H", rec, 4)[0]
                rate = struct.unpack_from("<I", rec, 8)[0] or RATE
                if nch != 2 or frames < 1 or rate < 8000:
                    continue
                size = frames * 4
                if len(rec) < 16 + size:
                    continue
                pcm = self._resample(rec[16:16 + size], rate)
                if pcm:
                    self.desktop.add_pcm(pcm)
                    self.sent += 1
            except Exception:
                continue


class _WAVEOUTCAPSW(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD),
                ("vDriverVersion", wintypes.UINT), ("szPname", wintypes.WCHAR * 32),
                ("dwFormats", wintypes.DWORD), ("wChannels", wintypes.WORD),
                ("wReserved1", wintypes.WORD), ("dwSupport", wintypes.DWORD)]


def _find_render_endpoint(name_hint):
    """Active WASAPI render endpoint matching name_hint (registry lookup), primary endpoint first."""
    import winreg
    root = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root)
    except Exception:
        return None
    hint = (name_hint or "").lower()
    prim, sec = [], []
    try:
        n = winreg.QueryInfoKey(k)[0]
    except Exception:
        return None
    for i in range(n):
        g = winreg.EnumKey(k, i)
        try:
            with winreg.OpenKey(k, g) as ek:
                state = winreg.QueryValueEx(ek, "DeviceState")[0]
            if state != 1:
                continue
            with winreg.OpenKey(k, g + r"\Properties") as pk:
                desc = winreg.QueryValueEx(pk, "{b3f8fa53-0004-438e-9003-51a46e139bfc},6")[0]
                nm = winreg.QueryValueEx(pk, "{a45c254e-df1c-4efd-8020-67d146a850e0},2")[0]
            dl = str(desc).lower()
            nl = str(nm).lower()
            if hint and hint not in dl and hint not in nl:
                continue
            ep = {"devid": "{0.0.0.00000000}.%s" % g, "name": nm, "desc": desc}
            if "audio 2" in dl or " 2)" in dl:
                sec.append(ep)
            else:
                prim.append(ep)
        except Exception:
            continue
    if prim:
        return prim[0]
    if sec:
        return sec[0]
    return None


class WasapiRenderSink:
    """Send interleaved int16 PCM (channels x 44.1 kHz) to a Windows WASAPI render endpoint.

    The 32-channel USB audio add-in exposes a 6-channel playback endpoint; those six channels are
    the virtual MPC inputs 3/4, 5/6, 7/8 (same order as the old MVI1 stream: L34,R34,L56,R56,L78,R78).
    Shared-mode WASAPI; the endpoint's own mix format (usually float32) is written directly.
    """

    def __init__(self, name_hint="MPC USB Audio", channels=6, rate=44100):
        self.name_hint = name_hint
        self.channels = int(channels)
        self.rate = int(rate)
        self.device = ""
        self.error = ""
        self.running = False
        self._client = None
        self._render = None
        self._bufsize = 0
        self._nch = 0
        self._rate = 0
        self._is_float = False
        self._bps = 32
        self._block_align = 0
        self._frame_bytes = self.channels * 2
        self._pending = bytearray()
        self._lock = threading.Lock()
        self._max_backlog_bytes = 0

    def open(self):
        if os.name != "nt":
            self.error = "WASAPI render needs Windows"
            return False
        ep = _find_render_endpoint(self.name_hint)
        if not ep:
            self.error = "render device %r not found" % self.name_hint
            return False
        try:
            ole32 = ctypes.windll.ole32
            ole32.CoInitializeEx(None, 0)
            enum = ctypes.c_void_p()
            hr = ole32.CoCreateInstance(ctypes.byref(_guid(_CLSID_MMDEVICE_ENUM)), None, 23,
                                        ctypes.byref(_guid(_IID_MMDEVICE_ENUM)), ctypes.byref(enum))
            if hr != 0 or not enum.value:
                self.error = "CoCreateInstance failed 0x%08x" % (hr & 0xffffffff)
                return False
            dev = ctypes.c_void_p()
            hr = _com_call(enum, 5, ctypes.c_long, [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)],
                           ep["devid"], ctypes.byref(dev))
            if hr != 0 or not dev.value:
                self.error = "GetDevice failed 0x%08x" % (hr & 0xffffffff)
                return False
            client = ctypes.c_void_p()
            hr = _com_call(dev, 3, ctypes.c_long,
                           [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                           ctypes.byref(_guid(_IID_IAUDIO_CLIENT)), 23, None, ctypes.byref(client))
            if hr != 0 or not client.value:
                self.error = "Activate(IAudioClient) failed 0x%08x" % (hr & 0xffffffff)
                return False
            pfmt = ctypes.c_void_p()
            hr = _com_call(client, 8, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(pfmt))
            if hr != 0 or not pfmt.value:
                self.error = "GetMixFormat failed 0x%08x" % (hr & 0xffffffff)
                return False
            wf = ctypes.cast(pfmt, ctypes.POINTER(_WAVEFORMATEX)).contents
            tag, nch, rate, bps = wf.wFormatTag, int(wf.nChannels), int(wf.nSamplesPerSec), int(wf.wBitsPerSample)
            is_float = (tag == 3)
            if tag == 0xFFFE:
                sub = ctypes.string_at(ctypes.cast(pfmt, ctypes.c_void_p).value + 24, 16)
                is_float = (bytes(sub) == bytes(_guid(_SUBTYPE_FLOAT)))
            if nch < self.channels:
                self.error = "endpoint %r has %d channels, need %d (update the MPC USB input gadget)" % (
                    ep["desc"], nch, self.channels)
                return False
            if rate != self.rate:
                self.error = "endpoint %r runs at %d Hz, need %d" % (ep["desc"], rate, self.rate)
                return False
            hr = _com_call(client, 3, ctypes.c_long,
                           [ctypes.c_int, ctypes.c_uint32, ctypes.c_longlong, ctypes.c_longlong,
                            ctypes.c_void_p, ctypes.c_void_p], 0, 0, 0, 0, pfmt, None)
            if hr != 0:
                hr = _com_call(client, 3, ctypes.c_long,
                               [ctypes.c_int, ctypes.c_uint32, ctypes.c_longlong, ctypes.c_longlong,
                                ctypes.c_void_p, ctypes.c_void_p], 0, 0, 100000, 0, pfmt, None)
            if hr != 0:
                self.error = "IAudioClient.Initialize(render) failed 0x%08x" % (hr & 0xffffffff)
                return False
            bufsize = ctypes.c_uint32(0)
            hr = _com_call(client, 4, ctypes.c_long, [ctypes.POINTER(ctypes.c_uint32)], ctypes.byref(bufsize))
            if hr != 0 or bufsize.value < 32:
                self.error = "GetBufferSize failed 0x%08x" % (hr & 0xffffffff)
                return False
            render = ctypes.c_void_p()
            hr = _com_call(client, 14, ctypes.c_long, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                           ctypes.byref(_guid(_IID_IAUDIO_RENDER)), ctypes.byref(render))
            if hr != 0 or not render.value:
                self.error = "GetService(IAudioRenderClient) failed 0x%08x" % (hr & 0xffffffff)
                return False
            hr = _com_call(client, 10, ctypes.c_long, [])       # Start
            if hr != 0:
                self.error = "IAudioClient.Start failed 0x%08x" % (hr & 0xffffffff)
                return False
            self._client, self._render = client, render
            self._bufsize = int(bufsize.value)
            self._nch, self._rate, self._is_float, self._bps = nch, rate, is_float, bps
            self._block_align = self._nch * (bps // 8)
            self._max_backlog_bytes = int(self.rate * self._frame_bytes * 0.15)
            self.device = "%s (%s)" % (ep["name"], ep["desc"])
            self.error = ""
            self.running = True
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def close(self):
        self.running = False
        client, render = self._client, self._render
        self._client = self._render = None
        try:
            if client:
                _com_call(client, 11, ctypes.c_long, [])       # Stop
        except Exception:
            pass
        for obj in (render, client):
            try:
                if obj:
                    _com_call(obj, 2, ctypes.c_long, [])       # Release
            except Exception:
                pass
        with self._lock:
            self._pending.clear()

    def _convert(self, data, frames):
        """int16 interleaved (self.channels) -> endpoint mix format bytes."""
        if self._is_float and self._bps == 32:
            if _np is not None:
                x = _np.frombuffer(data, dtype="<i2").astype(_np.float32)
                x *= (1.0 / 32768.0)
                if self._nch == self.channels:
                    return x.reshape(frames, self._nch).tobytes()
                out = _np.zeros((frames, self._nch), dtype=_np.float32)
                out[:, :self.channels] = x.reshape(frames, self.channels)
                return out.tobytes()
            a = array.array("h")
            a.frombytes(data)
            vals = [v / 32768.0 for v in a]
            if self._nch > self.channels:
                rows = []
                for i in range(frames):
                    row = vals[i * self.channels:(i + 1) * self.channels]
                    rows.extend(row + [0.0] * (self._nch - self.channels))
                vals = rows
            return array.array("f", vals).tobytes()
        if self._bps == 16 and not self._is_float:
            if self._nch == self.channels:
                return bytes(data)
            a = array.array("h")
            a.frombytes(data)
            out = array.array("h", bytes(frames * self._nch * 2))
            for i in range(frames):
                out[i * self._nch:i * self._nch + self.channels] = a[i * self.channels:(i + 1) * self.channels]
            return out.tobytes()
        return None

    def write(self, pcm):
        client, render = self._client, self._render
        if not self.running or not client or not render or not pcm:
            return bool(self.running)
        try:
            with self._lock:
                self._pending.extend(pcm)
                if len(self._pending) > self._max_backlog_bytes:
                    # stalled: keep only the newest ~30 ms
                    keep = int(self.rate * self._frame_bytes * 0.03)
                    del self._pending[:len(self._pending) - keep]
            # drain what the shared-mode endpoint has room for
            for _ in range(8):
                pad = wintypes.UINT(0)
                hr = _com_call(client, 6, ctypes.c_long, [ctypes.POINTER(wintypes.UINT)], ctypes.byref(pad))
                if hr != 0:
                    return False
                free = self._bufsize - int(pad.value)
                with self._lock:
                    have = len(self._pending) // self._frame_bytes
                    if free <= 0 or have <= 0:
                        break
                    n = min(free, have, 2048)
                    take = n * self._frame_bytes
                    data = bytes(self._pending[:take])
                    del self._pending[:take]
                ptr = ctypes.c_void_p()
                hr = _com_call(render, 3, ctypes.c_long, [wintypes.UINT, ctypes.POINTER(ctypes.c_void_p)],
                               n, ctypes.byref(ptr))
                if hr != 0 or not ptr.value:
                    break
                raw = self._convert(data, n)
                if raw is None:
                    break
                nbytes = min(len(raw), n * self._block_align)
                ctypes.memmove(ptr.value, raw, nbytes)
                hr = _com_call(render, 4, ctypes.c_long, [wintypes.UINT, wintypes.DWORD], n, 0)
                if hr != 0:
                    break
            return True
        except Exception as e:
            self.error = str(e)
            return False


class WaveOutSink:
    """Play stereo 44.1 kHz int16 PCM to a Windows waveOut device found by name hint.

    Used for the MPC USB Audio playback endpoint: the desktop loopback is played to the
    MPC's USB audio gadget (which adds it to the MPC's inputs 1/2 - see usbaudio.conf
    to_mpc_in=host1,host2) while Windows' default output stays on the normal speakers.
    """

    def __init__(self, name_hint="MPC USB Audio"):
        self.name_hint = name_hint or "MPC USB Audio"
        self.handle = None
        self.error = ""
        self.pending = []
        self.device = ""
        self._w = None

    def _winmm(self):
        if self._w is not None:
            return self._w
        w = ctypes.windll.winmm
        w.waveOutGetNumDevs.restype = wintypes.UINT
        w.waveOutGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.c_void_p, wintypes.UINT]
        w.waveOutGetDevCapsW.restype = wintypes.UINT
        w.waveOutOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT, ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
        w.waveOutOpen.restype = wintypes.UINT
        w.waveOutPrepareHeader.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.UINT]
        w.waveOutWrite.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.UINT]
        w.waveOutUnprepareHeader.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.UINT]
        w.waveOutReset.argtypes = [wintypes.HANDLE]
        w.waveOutClose.argtypes = [wintypes.HANDLE]
        self._w = w
        return w

    def open(self):
        if self.handle is not None:
            return True
        if os.name != "nt":
            self.error = "waveOut needs Windows"
            return False
        w = self._winmm()
        idx = None
        hint = self.name_hint.lower()
        cands = []
        for i in range(int(w.waveOutGetNumDevs())):
            c = _WAVEOUTCAPSW()
            if w.waveOutGetDevCapsW(i, ctypes.byref(c), ctypes.sizeof(c)) == 0:
                nm = c.szPname.lower()
                if hint in nm:
                    cands.append((i, c.szPname, nm))
        # The 32-channel prototype has a second UAC2 function ("MPC USB Audio 2"); prefer the
        # primary endpoint (Out 1/2..15/16, the one mapped to MPC inputs 1/2).
        for i, name, nm in cands:
            if "audio 2" not in nm and " 2)" not in nm:
                idx, self.device = i, name
                break
        if idx is None and cands:
            idx, self.device = cands[0][0], cands[0][1]
        if idx is None:
            self.error = "device %r not found" % self.name_hint
            return False
        fmt = _WAVEFORMATEX(1, 2, RATE, RATE * 4, 4, 16, 0)
        h = wintypes.HANDLE()
        rc = w.waveOutOpen(ctypes.byref(h), wintypes.UINT(idx), ctypes.byref(fmt), None, None, 0)
        if rc != 0:
            self.error = "waveOutOpen(%s) failed (%d)" % (self.device, rc)
            return False
        self.handle, self.pending, self.error = h, [], ""
        return True

    def _reap(self):
        if self.handle is None:
            return
        keep = []
        for hdr, buf in self.pending:
            if hdr.dwFlags & 0x1:                 # WHDR_DONE
                try:
                    self._w.waveOutUnprepareHeader(self.handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                except Exception:
                    pass
            else:
                keep.append((hdr, buf))
        self.pending = keep

    def write(self, pcm):
        if self.handle is None or not pcm:
            return False
        if len(pcm) & 3:
            pcm = pcm[:len(pcm) & ~3]
        if not pcm:
            return False
        self._reap()
        if len(self.pending) >= 12:               # device stalled: do not queue forever
            return True
        try:
            buf = ctypes.create_string_buffer(pcm, len(pcm))
            hdr = _WAVEHDR()
            hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
            hdr.dwBufferLength = len(pcm)
            if self._w.waveOutPrepareHeader(self.handle, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
                return False
            if self._w.waveOutWrite(self.handle, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
                try:
                    self._w.waveOutUnprepareHeader(self.handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                except Exception:
                    pass
                return False
            self.pending.append((hdr, buf))
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def close(self):
        h, self.handle = self.handle, None
        if h is not None and self._w is not None:
            try:
                self._w.waveOutReset(h)
            except Exception:
                pass
            for hdr, buf in self.pending:
                try:
                    self._w.waveOutUnprepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(hdr))
                except Exception:
                    pass
            self.pending = []
            try:
                self._w.waveOutClose(h)
            except Exception:
                pass


def interleave6(a, b, c):
    """Interleave three stereo int16 blocks into the 6-channel MVI1 payload.

    The MVI1 wire format is frame-interleaved L34,R34,L56,R56,L78,R78; the sources
    produce one contiguous stereo block each (planar per pair). mvc_audiotap.so reads
    the payload as interleaved 6-channel, so concatenating the blocks scrambled the
    audio (1/3 of every 128-frame block silent, 3x decimated samples, 344.5 Hz
    block-rate sidebands around 300/388 Hz).
    """
    aa = array.array("h"); aa.frombytes(a)
    bb = array.array("h"); bb.frombytes(b)
    cc = array.array("h"); cc.frombytes(c)
    n = min(len(aa), len(bb), len(cc)) // 2
    out = array.array("h", bytes(n * 12))
    out[0::6] = aa[0:2 * n:2]
    out[1::6] = aa[1:2 * n:2]
    out[2::6] = bb[0:2 * n:2]
    out[3::6] = bb[1:2 * n:2]
    out[4::6] = cc[0:2 * n:2]
    out[5::6] = cc[1:2 * n:2]
    return out.tobytes()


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
        self.usb_device = ""                    # when set: play desktop to this waveOut device (MPC USB Audio) instead of SSH

    # --- configuration ---
    def configure(self, device_on=None, device_index=None, device_name=None,
                  desktop_on=None, file_on=None, file_path=None,
                  gain=None, usb_device=None):
        changed = False
        with self._lock:
            if usb_device is not None and str(usb_device) != self.usb_device:
                self.usb_device = str(usb_device)
                changed = True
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

    def enabled_sources(self):
        with self._lock:
            return dict(self._enabled)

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
        if self.usb_device:
            return self._run_usb(stop)
        seq = 0
        nxt = time.monotonic()
        proc = None
        zeros = bytes(BLOCK_BYTES)
        dt = BLOCK_FRAMES / float(RATE)
        next_open = 0.0
        open_delay = 0.4
        ok_writes = 0

        def drop_proc(pr):
            if pr is not None:
                try:
                    pr.kill()
                except Exception:
                    pass
                try:
                    if pr.stdin is not None:
                        pr.stdin.close()
                except Exception:
                    pass

        while not stop.is_set():
            now = time.monotonic()
            if proc is not None and proc.poll() is not None:
                drop_proc(proc)
                proc = None
                next_open = now + open_delay
            if proc is None:
                if now < next_open:
                    # exponential backoff: never spawn ssh in a tight loop while the MPC app
                    # is down/restarting (that floods sshd on the MPC and can crash it)
                    stop.wait(min(0.05, max(0.005, next_open - now)))
                    continue
                try:
                    proc = self._open_stream()
                except Exception as e:
                    proc = None
                    self.error = str(e)
                if proc is None:
                    next_open = time.monotonic() + open_delay
                    open_delay = min(5.0, open_delay * 1.7)
                    stop.wait(0.1)
                    continue
                nxt = time.monotonic()               # fresh pacing clock for the new stream
                ok_writes = 0
                for src in (self.device, self.desktop):
                    try:
                        src.flush()
                    except Exception:
                        pass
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
            payload = interleave6(parts[0], parts[1], parts[2])
            try:
                pkt = (b"MVI1" + struct.pack("<BBHII", 6, 0, BLOCK_FRAMES, seq & 0xFFFFFFFF, RATE) +
                       payload)
                if proc.poll() is not None:
                    raise IOError("input stream closed")
                proc.stdin.write(pkt)
                proc.stdin.flush()
                seq += 1
                self.sent += 1
                self.error = ""
                ok_writes += 1
                if ok_writes >= 40:                  # ~115 ms of good audio: reset backoff
                    open_delay = 0.4
            except Exception as e:
                self.error = str(e)
                drop_proc(proc)
                proc = None
                next_open = time.monotonic() + open_delay
                open_delay = min(5.0, open_delay * 1.7)
                stop.wait(0.05)
            self._record_block(parts, payload)
            nxt += dt
            wait = nxt - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            elif wait < -0.05:                       # long stall (sleep/blocked): resync the clock
                nxt = time.monotonic()
        try:
            if proc is not None:
                drop_proc(proc)
        except Exception:
            pass

    def _source_stereo(self, name, en, gain):
        """One 128-frame stereo block (int16 bytes) for a source, applying its gain."""
        src = {"device": self.device, "desktop": self.desktop, "file": self.file}[name]
        data = None
        if en.get(name):
            try:
                data = src.read(BLOCK_BYTES)
            except Exception:
                data = None
        if data is None or len(data) != BLOCK_BYTES:
            self.levels[name] = 0.0
            return bytes(BLOCK_BYTES)
        try:
            g = float(gain.get(name, 1.0))
            if g == 1.0:
                vals = struct.unpack("<%dh" % (len(data) // 2), data)
            else:
                vals = [max(-32768, min(32767, int(v * g)))
                        for v in struct.unpack("<%dh" % (len(data) // 2), data)]
                data = struct.pack("<%dh" % len(vals), *vals)
            mv = max(max(vals), -min(vals))
            self.levels[name] = mv / 32768.0
        except Exception:
            self.levels[name] = 0.0
        return data

    @staticmethod
    def _interleave6(parts):
        """[device L/R][desktop L/R][file L/R] stereo blocks -> 6-ch interleaved block."""
        nf = BLOCK_FRAMES
        if _np is not None:
            cols = [_np.frombuffer(p, dtype="<i2").reshape(nf, 2) for p in parts]
            return _np.column_stack(cols).astype("<i2").tobytes()
        arrs = []
        for p in parts:
            a = array.array("h")
            a.frombytes(p)
            arrs.append(a)
        out = array.array("h", bytes(nf * 6 * 2))
        for i in range(nf):
            o = i * 6
            for s_i, a in enumerate(arrs):
                out[o + s_i * 2] = a[i * 2]
                out[o + s_i * 2 + 1] = a[i * 2 + 1]
        return out.tobytes()

    def _run_usb(self, stop):
        """USB virtual inputs 3/4, 5/6, 7/8: 6-channel WASAPI render to the 32-ch USB gadget.

        Channels: L34,R34 (Windows input device), L56,R56 (desktop loopback), L78,R78 (WAV file).
        Falls back to the old 2-channel waveOut desktop->inputs 1/2 path for stock 2-ch gadgets.
        """
        dt = BLOCK_FRAMES / float(RATE)
        nxt = time.monotonic()
        sink = None
        mmcss = mmcss_enter("Pro Audio")
        while not stop.is_set():
            if sink is None:
                sink = WasapiRenderSink(self.usb_device, channels=6, rate=RATE)
                if not sink.open():
                    err = sink.error or "cannot open"
                    sink = None
                    if "channels" in err.lower():
                        # legacy 2-channel gadget: only desktop loopback -> MPC inputs 1/2
                        mmcss_leave(mmcss)
                        return self._run_usb_legacy(stop)
                    self.error = "USB audio: " + err
                    stop.wait(1.0)
                    continue
                self.error = ""
            with self._lock:
                en = dict(self._enabled)
                gain = dict(self._gain)
            parts = [self._source_stereo(n, en, gain) for n in ("device", "desktop", "file")]
            block6 = self._interleave6(parts)
            if not sink.write(block6):
                self.error = "USB audio: " + (sink.error or "write failed")
                try:
                    sink.close()
                except Exception:
                    pass
                sink = None
            else:
                self.error = ""
            self.sent += 1
            nxt += dt
            wait = nxt - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            elif wait < -0.05:
                nxt = time.monotonic()
        if sink is not None:
            try:
                sink.close()
            except Exception:
                pass
        mmcss_leave(mmcss)

    def _run_usb_legacy(self, stop):
        """USB audio path: desktop loopback -> waveOut "MPC USB Audio" (MPC inputs 1/2).

        No SSH stream is opened: the MPC USB Audio gadget's playback endpoint feeds the
        MPC's inputs 1,2 directly (usbaudio.conf to_mpc_in=host1,host2, input_mode=sum).
        """
        dt = BLOCK_FRAMES / float(RATE)
        zeros = bytes(BLOCK_BYTES)
        nxt = time.monotonic()
        acc = bytearray()
        sink = None
        prefill = True
        desk_retry = 0.0
        mmcss = mmcss_enter("Pro Audio")
        while not stop.is_set():
            with self._lock:
                en0 = dict(self._enabled)
            if en0.get("desktop") and not self.desktop.running and time.monotonic() >= desk_retry:
                # WASAPI loopback can fail to start if the app launches while audio endpoints are
                # changing (e.g. the MPC USB gadget re-enumerating); retry so the source recovers
                # without restarting the app.
                try:
                    self.desktop.start()
                except Exception as e:
                    self.error = "desktop audio: %s" % e
                desk_retry = time.monotonic() + 2.0
            if sink is None:
                sink = WaveOutSink(self.usb_device)
                if not sink.open():
                    self.error = "USB audio: " + (sink.error or "cannot open")
                    stop.wait(1.0)
                    sink = None
                    continue
                acc.clear()
                prefill = True
            with self._lock:
                en = dict(self._enabled)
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
                    try:
                        mv = max(abs(v) for v in struct.unpack("<%dh" % (len(data) // 2), data))
                        pk = mv / 32768.0
                    except Exception:
                        pk = 0.0
                self.levels[name] = pk
                parts.append(data)
            # The gadget playback is stereo and lands on MPC inputs 1/2; the desktop
            # source is the one that goes there (Windows default output stays on speakers).
            acc.extend(parts[1] if en.get("desktop") else zeros)
            # First write queues two ~11.6 ms chunks: that leaves one chunk (~11.6 ms)
            # queued in waveOut, so a short Python/OS stall in this thread does not let
            # the device starve between writes (later writes are one chunk each, which
            # keeps the same lead: writes and playback both run at 44.1 k frames/s).
            need = 4096 if prefill else 2048
            if len(acc) >= need:
                n = len(acc) // 4 * 4
                if not sink.write(bytes(acc[:n])):
                    self.error = "USB audio: " + (sink.error or "write failed")
                    sink.close()
                    sink = None
                del acc[:n]
                prefill = False
            self.sent += 1
            if sink is not None:
                self.error = ""
            nxt += dt
            wait = nxt - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            elif wait < -0.05:
                nxt = time.monotonic()
        if sink is not None:
            sink.close()
        mmcss_leave(mmcss)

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

    def _record_block(self, parts, payload=None):
        with self._lock:
            w = self._rec_w
        if w is None:
            return
        try:
            if payload is None:                 # 6 interleaved channels, same layout as MVI1
                payload = interleave6(parts[0], parts[1], parts[2])
            w.writeframes(payload)
        except Exception:
            pass

    def status(self):
        return {"active": self.active(), "sent": self.sent,
                "levels": dict(self.levels), "recording": self.recording,
                "record_path": self.record_path, "error": self.error}
