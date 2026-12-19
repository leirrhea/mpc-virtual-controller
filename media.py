"""Audio playback and video recording for the virtual controller.

AudioPlayer plays the MPC's audio from screen sharing (16-bit PCM blocks) through `sounddevice` when it
is installed, with a short jitter buffer. Recorder writes an MP4 with ffmpeg: frames come from a
callable at a fixed rate (late frames are repeated so the video keeps real time), audio blocks are
written to a WAV beside it and muxed in when the recording stops.
"""
import collections
import datetime
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave

try:
    import sounddevice as _sd
except Exception:            # not installed, or no PortAudio: playback is unavailable
    _sd = None


def _no_window():
    return 0x08000000 if sys.platform == "win32" else 0      # CREATE_NO_WINDOW


def find_ffmpeg():
    p = shutil.which("ffmpeg")
    if p:
        return p
    home = os.path.expanduser("~")
    for c in (os.path.join(home, "scoop", "shims", "ffmpeg.exe"),
              r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
              r"C:\ffmpeg\bin\ffmpeg.exe"):
        if os.path.exists(c):
            return c
    return None


def videos_dir():
    d = os.path.join(os.path.expanduser("~"), "Videos", "MPC Virtual Controller")
    os.makedirs(d, exist_ok=True)
    return d


class AudioPlayer:
    """Plays interleaved 16-bit PCM blocks; ~80 ms of buffering absorbs network jitter."""

    available = _sd is not None

    @staticmethod
    def output_devices():
        """The audio outputs as "name (host API)" labels: a name alone can match several of Windows'
        audio systems (MME, DirectSound, WASAPI), which sounddevice refuses as ambiguous."""
        if _sd is None:
            return []
        labels = []
        try:
            apis = [h["name"] for h in _sd.query_hostapis()]
            for d in _sd.query_devices():
                if d.get("max_output_channels", 0) > 0:
                    label = "%s (%s)" % (d["name"], apis[d["hostapi"]])
                    if label not in labels:
                        labels.append(label)
        except Exception:
            pass
        return labels

    @staticmethod
    def resolve(label):
        """Device indexes to try for a label (or a bare name from older settings), best first."""
        if _sd is None or not label:
            return []
        try:
            apis = [h["name"] for h in _sd.query_hostapis()]
            devs = list(enumerate(_sd.query_devices()))
        except Exception:
            return []
        exact = [i for i, d in devs if d.get("max_output_channels", 0) > 0
                 and "%s (%s)" % (d["name"], apis[d["hostapi"]]) == label]
        name = label.rsplit(" (", 1)[0] if exact else label
        same = [i for i, d in devs if d.get("max_output_channels", 0) > 0 and d["name"] == name
                and i not in exact]
        # MME resamples for us; WASAPI shared mode needs the device's own rate
        same.sort(key=lambda i: 0 if apis[devs[i][1]["hostapi"]] == "MME" else 1)
        return exact + same

    def __init__(self, device=""):
        self.device = device or None
        self.stream = None
        self.fmt = None
        self.buf = collections.deque()
        self.buffered = 0
        self.lock = threading.Lock()
        self.started = False

    def feed(self, rate, channels, pcm):
        if _sd is None:
            return
        if self.fmt != (rate, channels):
            self.close()
            self.fmt = (rate, channels)
            self.stream = None
            for dev in self.resolve(self.device) + [None]:   # the chosen output, its other APIs, the default
                try:
                    self.stream = _sd.RawOutputStream(samplerate=rate, channels=channels, dtype="int16",
                                                      callback=self._callback, blocksize=0, latency="low",
                                                      device=dev)
                    self.device_used = dev
                    break
                except Exception as e:
                    self.last_error = str(e)
            if self.stream is None:
                return
            self.started = False
        with self.lock:
            self.buf.append(bytes(pcm))
            self.buffered += len(pcm)
            limit = rate * channels * 2 // 2            # never more than 0.5 s queued: drop the oldest
            while self.buffered > limit and self.buf:
                self.buffered -= len(self.buf.popleft())
        if not self.started and self.buffered >= rate * channels * 2 * 0.08:
            self.stream.start()
            self.started = True

    def _callback(self, outdata, frames, _time, _status):
        need = len(outdata)
        out = bytearray()
        with self.lock:
            while len(out) < need and self.buf:
                chunk = self.buf.popleft()
                take = need - len(out)
                out += chunk[:take]
                if len(chunk) > take:
                    self.buf.appendleft(chunk[take:])
                self.buffered -= min(len(chunk), take)
        out += b"\0" * (need - len(out))
        outdata[:] = bytes(out)

    def close(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
        self.stream = None
        self.started = False
        with self.lock:
            self.buf.clear()
            self.buffered = 0


class Recorder:
    """MP4 recording: video from make_frame() (a PIL RGB image), audio from add_audio()."""

    def __init__(self, make_frame, name="mpc", fps=25, on_status=None):
        self.make_frame, self.fps, self.on_status = make_frame, fps, on_status
        self.ffmpeg = find_ffmpeg()
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H.%M.%S")
        self.path = os.path.join(videos_dir(), "%s %s.mp4" % (name, stamp))
        self.tmpdir = tempfile.mkdtemp(prefix="mvc-rec-")
        self.video_tmp = os.path.join(self.tmpdir, "video.mp4")
        self.wav = None
        self.wav_path = os.path.join(self.tmpdir, "audio.wav")
        self.proc = None
        self.size = None
        self._stop = threading.Event()
        self._thread = None
        self.frames = 0
        self.error = None
        self.audio_start = None
        self.t0 = None

    def start(self):
        if not self.ffmpeg:
            raise RuntimeError("ffmpeg was not found (install it, e.g. `scoop install ffmpeg`)")
        first = self.make_frame()
        w, h = first.size
        w, h = w - w % 2, h - h % 2                       # H.264 needs even sizes
        self.size = (w, h)
        self.proc = subprocess.Popen(
            [self.ffmpeg, "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-s", "%dx%d" % (w, h), "-r", str(self.fps), "-i", "-",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", self.video_tmp],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=_no_window())
        self.t0 = time.monotonic()
        self._last = first
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def add_audio(self, rate, channels, pcm):
        if self.t0 is None or self._stop.is_set():
            return
        if self.wav is None:
            self.wav = wave.open(self.wav_path, "wb")
            self.wav.setnchannels(channels)
            self.wav.setsampwidth(2)
            self.wav.setframerate(rate)
            self.audio_start = time.monotonic() - self.t0      # where the audio starts in the video
        self.wav.writeframes(pcm)

    def _run(self):
        try:
            while not self._stop.is_set():
                due = int((time.monotonic() - self.t0) * self.fps) + 1
                if self.frames < due:
                    try:
                        self._last = self.make_frame()
                    except Exception:
                        pass                                    # keep the previous frame
                    im = self._last
                    if im.size != self.size:
                        im = im.resize(self.size)
                    data = im.convert("RGB").tobytes()
                    due = int((time.monotonic() - self.t0) * self.fps) + 1
                    while self.frames < due:                    # catch up: repeat the frame
                        self.proc.stdin.write(data)
                        self.frames += 1
                else:
                    time.sleep(0.004)
        except Exception as e:
            self.error = str(e)

    def stop(self):
        """Finish the file; returns its path. Blocks while ffmpeg finalises (seconds)."""
        self._stop.set()
        if self._thread:
            self._thread.join(3)
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        err = b""
        try:
            err = self.proc.stderr.read()
            self.proc.wait(60)
        except Exception:
            pass
        if self.wav is not None:
            self.wav.close()
            delay = max(0.0, self.audio_start or 0.0)
            r = subprocess.run([self.ffmpeg, "-loglevel", "error", "-y", "-i", self.video_tmp,
                                "-itsoffset", "%.3f" % delay, "-i", self.wav_path,
                                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", self.path],
                               capture_output=True, creationflags=_no_window())
            if r.returncode:
                err += r.stderr
                shutil.copy(self.video_tmp, self.path)
        else:
            shutil.copy(self.video_tmp, self.path)
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        if err.strip() and not os.path.exists(self.path):
            raise RuntimeError(err.decode("utf-8", "replace").strip()[-300:])
        return self.path
