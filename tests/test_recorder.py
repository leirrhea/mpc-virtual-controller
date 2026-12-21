"""recorder.py with a stand-in ffmpeg (a small Python script), so it runs without ffmpeg installed."""
import os
import queue
import shutil
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import recorder  # noqa: E402

try:
    from PIL import Image
except ImportError:
    Image = None

# A fake ffmpeg: "-i -" copies stdin to the last argument (the video); a mux call (two -i files) copies the
# first input to the output and appends the WAV, so the test can see both went in.
FAKE = r'''
import sys, shutil
a = sys.argv[1:]
out = a[-1]
ins = [a[i + 1] for i, x in enumerate(a) if x == "-i"]
if ins == ["-"]:
    with open(out, "wb") as f:
        shutil.copyfileobj(sys.stdin.buffer, f)
else:
    with open(out, "wb") as f:
        for p in ins:
            with open(p, "rb") as g:
                f.write(b"[" + p.encode() + b"]" + g.read())
'''


class Source:
    """An audio source with the Link Audio receiver's interface."""
    def __init__(self):
        self.q = None
        self.unsubscribed = False

    def subscribe(self):
        self.q = queue.Queue()
        return self.q

    def unsubscribe(self, q):
        self.unsubscribed = True


@unittest.skipIf(Image is None, "Pillow is not installed")
class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        script = os.path.join(self.dir, "fake_ffmpeg.py")
        with open(script, "w") as f:
            f.write(FAKE)
        if os.name == "nt":
            self.ffmpeg = os.path.join(self.dir, "ffmpeg.cmd")
            with open(self.ffmpeg, "w") as f:
                f.write('@"%s" "%s" %%*\n' % (sys.executable, script))
        else:
            self.ffmpeg = os.path.join(self.dir, "ffmpeg")
            with open(self.ffmpeg, "w") as f:
                f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, script))
            os.chmod(self.ffmpeg, 0o755)

    def test_video_and_audio(self):
        frame = Image.new("RGB", (11, 8), (10, 20, 30))         # odd width: cut to even
        src = Source()
        rec = recorder.Recorder(lambda: frame, src, name="test", fps=25, ffmpeg=self.ffmpeg, out_dir=self.dir)
        rec.start()
        pcm = struct.pack("<4h", 1, 2, 3, 4)
        src.q.put(b"LA" + bytes([2, 0]) + struct.pack("<HxxII", 2, 44100, 1) + pcm)
        time.sleep(0.5)
        done = []
        rec.finish(lambda path, err: done.append((path, err))).join(10)
        self.assertEqual(done[0][1], None)
        path = done[0][0]
        self.assertTrue(os.path.exists(path))
        with open(path, "rb") as f:
            data = f.read()
        self.assertIn(b"video.mp4]", data)
        self.assertIn(b"audio.wav]RIFF", data)                    # muxed with the WAV
        self.assertGreaterEqual(rec.frames, 10)                   # ~25 fps for 0.5 s, repeated as needed
        self.assertEqual(rec.size, (10, 8))
        video = data[data.index(b"video.mp4]") + 10:data.index(b"[", 10)]
        self.assertEqual(len(video), rec.frames * 10 * 8 * 3)    # every frame reached ffmpeg
        self.assertTrue(src.unsubscribed)
        self.assertEqual(rec.stop(), path)                        # a second stop is harmless

    def test_no_audio(self):
        frame = Image.new("RGB", (8, 6))
        rec = recorder.Recorder(lambda: frame, None, ffmpeg=self.ffmpeg, out_dir=self.dir)
        rec.start()
        time.sleep(0.2)
        path = rec.stop()
        with open(path, "rb") as f:
            self.assertNotIn(b"audio.wav", f.read())

    def test_audio_delay_shifts_mux_offset(self):
        rec = recorder.Recorder(lambda: None, None, ffmpeg=self.ffmpeg, out_dir=self.dir, delay_ms=250)
        try:
            rec.audio_start = 1.25
            self.assertAlmostEqual(rec._audio_offset_s(), 1.5)
            rec.audio_start = None
            self.assertAlmostEqual(rec._audio_offset_s(), 0.25)
        finally:
            shutil.rmtree(rec.tmpdir, ignore_errors=True)

    def test_without_ffmpeg(self):
        rec = recorder.Recorder(lambda: None, None, ffmpeg=None, out_dir=self.dir)
        rec.ffmpeg = None
        with self.assertRaises(RuntimeError) as cm:
            rec.start()
        self.assertIn("ffmpeg", str(cm.exception))
        self.assertFalse(os.path.exists(rec.tmpdir))              # no temp folder left behind


if __name__ == "__main__":
    unittest.main()
