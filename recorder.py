"""Record the controller window to an MP4 with ffmpeg.

Frames come from a callable (the app passes its OBS window capture, so the recording shows exactly what
the window shows) at a fixed rate; late frames are repeated so the video keeps real time. Audio comes
from an audio source with the Link Audio receiver's interface (subscribe() gives a queue of "LA"
records): Link Audio or the MPC's Remote Screen. It is written to a WAV and muxed in when the
recording stops. stop() can run on a worker thread; finish() does that and reports back.
"""
import datetime
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave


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


class Recorder:
    def __init__(self, grab_frame, audio_source=None, name="MPC", fps=25, ffmpeg=None, out_dir=None, delay_ms=0):
        self.grab_frame, self.audio_source, self.fps = grab_frame, audio_source, fps
        self.delay_ms = max(0.0, float(delay_ms or 0.0))
        self.ffmpeg = ffmpeg or find_ffmpeg()
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H.%M.%S")
        self.path = os.path.join(out_dir or videos_dir(), "%s %s.mp4" % (name, stamp))
        self.tmpdir = tempfile.mkdtemp(prefix="mvc-rec-")
        self.video_tmp = os.path.join(self.tmpdir, "video.mp4")
        self.wav_path = os.path.join(self.tmpdir, "audio.wav")
        self.wav = None
        self.audio_start = None
        self.proc = None
        self.size = None
        self.frames = 0
        self.t0 = None
        self.error = None
        self._stop = threading.Event()
        self._threads = []
        self._audio_q = None
        self._stopped = False

    # ---------------------------------------------------------------- control
    def start(self):
        try:
            self._start()
        except Exception:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            raise

    def _start(self):
        if not self.ffmpeg:
            raise RuntimeError("ffmpeg was not found: install it (for example `winget install ffmpeg` or "
                               "`scoop install ffmpeg`) and make sure it is on the PATH")
        first = self.grab_frame()
        if first is None:
            raise RuntimeError("could not capture the window")
        w, h = first.size
        self.size = (w - w % 2, h - h % 2)                    # H.264 needs even sizes
        self.proc = subprocess.Popen(
            [self.ffmpeg, "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-s", "%dx%d" % self.size, "-r", str(self.fps), "-i", "-",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", self.video_tmp],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=_no_window())
        self.t0 = time.monotonic()
        self._last = first
        if self.audio_source is not None:
            self._audio_q = self.audio_source.subscribe()
            self._threads.append(threading.Thread(target=self._audio_run, daemon=True))
        self._threads.append(threading.Thread(target=self._video_run, daemon=True))
        for t in self._threads:
            t.start()

    def _audio_offset_s(self):
        """Where the WAV starts in the video: first-audio arrival plus the configured A/V delay."""
        return max(0.0, float(self.audio_start or 0.0) + self.delay_ms / 1000.0)

    def stop(self):
        """Finish the file and return its path. Takes seconds (ffmpeg finalising): call it off the UI thread,
        or use finish()."""
        if self._stopped:
            return self.path
        self._stopped = True
        self._stop.set()
        for t in self._threads:
            t.join(3)
        if self._audio_q is not None:
            try:
                self.audio_source.unsubscribe(self._audio_q)
            except Exception:
                pass
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        err = b""
        try:
            err = self.proc.stderr.read() or b""
            self.proc.stderr.close()
            self.proc.wait(120)
        except Exception:
            pass
        try:
            if self.wav is not None:
                self.wav.close()
                r = subprocess.run([self.ffmpeg, "-loglevel", "error", "-y", "-i", self.video_tmp,
                                    "-itsoffset", "%.3f" % self._audio_offset_s(), "-i", self.wav_path,
                                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", self.path],
                                   capture_output=True, creationflags=_no_window())
                if r.returncode:
                    err += r.stderr
                    shutil.copy(self.video_tmp, self.path)
            elif os.path.exists(self.video_tmp):
                shutil.copy(self.video_tmp, self.path)
        finally:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
        if not os.path.exists(self.path):
            raise RuntimeError((err.decode("utf-8", "replace").strip() or "ffmpeg wrote no file")[-300:])
        return self.path

    def finish(self, done):
        """stop() on a worker thread; then done(path, error) is called on that thread."""
        def run():
            try:
                done(self.stop(), None)
            except Exception as e:
                done(None, e)
        t = threading.Thread(target=run, daemon=False)          # not a daemon: the file must be finished
        t.start()
        return t

    # ---------------------------------------------------------------- workers
    def _video_run(self):
        try:
            while not self._stop.is_set():
                due = int((time.monotonic() - self.t0) * self.fps) + 1
                if self.frames >= due:
                    time.sleep(0.004)
                    continue
                try:
                    im = self.grab_frame()
                    if im is not None:
                        self._last = im
                except Exception:
                    pass
                im = self._last
                if im.size != self.size:
                    im = im.resize(self.size)
                data = im.convert("RGB").tobytes()
                due = int((time.monotonic() - self.t0) * self.fps) + 1
                while self.frames < due and not self._stop.is_set():   # catch up: repeat the frame
                    self.proc.stdin.write(data)
                    self.frames += 1
        except Exception as e:
            self.error = str(e)

    def _audio_run(self):
        while not self._stop.is_set():
            try:
                rec = self._audio_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if not rec or len(rec) < 16 or rec[:2] != b"LA":
                continue
            nch = rec[2]
            frames = struct.unpack_from("<H", rec, 4)[0]
            rate = struct.unpack_from("<I", rec, 8)[0]
            pcm = rec[16:16 + nch * frames * 2]
            if self.wav is None:
                self.wav = wave.open(self.wav_path, "wb")
                self.wav.setnchannels(nch)
                self.wav.setsampwidth(2)
                self.wav.setframerate(rate)
                self.audio_start = time.monotonic() - self.t0   # where the audio starts in the video
                self._wav_fmt = (nch, rate)
            if (nch, rate) == self._wav_fmt:                    # a format change mid-recording is skipped
                self.wav.writeframes(pcm)
