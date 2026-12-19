#!/usr/bin/env python3
"""Connect to an MPC's screen sharing, save the screen as PNG and report frames / audio for a few seconds.

Usage: rscreen_shot.py <host> <out.png> [seconds] [--audio out.wav]
The password is read from the MPC_RSCREEN_PASSWORD environment variable (never put it on the command line).
"""
import os
import sys
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rscreen  # noqa: E402


def main():
    args = [a for a in sys.argv[1:]]
    wav_path = None
    if "--audio" in args:
        i = args.index("--audio")
        wav_path = args[i + 1]
        del args[i:i + 2]
    host, out = args[0], args[1]
    secs = float(args[2]) if len(args) > 2 else 3.0
    audio = {"blocks": 0, "frames": 0, "fmt": None, "data": bytearray()}

    def on_audio(rate, ch, pos, pcm):
        audio["blocks"] += 1
        audio["fmt"] = (rate, ch)
        audio["data"] += pcm

    c = rscreen.RemoteScreen(host, os.environ.get("MPC_RSCREEN_PASSWORD", ""),
                             on_audio=on_audio if wav_path else None, on_status=print)
    t0 = time.monotonic()
    c.start()
    while time.monotonic() - t0 < secs and not c.error:
        time.sleep(0.1)
    c.stop()
    if c.error:
        print("error:", c.error)
    print("audio format:", c.audio_format, "level:", c.level, "rtt ms:", c.rtt_ms)
    print("frames %d in %.1f s, screen %dx%d, input caps %s, audio caps %s, audio blocks %d" % (
        c.frames, secs, c.width, c.height, c.input_caps, c.audio_caps, audio["blocks"]))
    if c.frame is not None and c.frames:
        c.frame.save(out)
        print("saved", out)
    if wav_path and audio["fmt"]:
        with wave.open(wav_path, "wb") as w:
            w.setnchannels(audio["fmt"][1])
            w.setsampwidth(2)
            w.setframerate(audio["fmt"][0])
            w.writeframes(bytes(audio["data"]))
        print("saved", wav_path, audio["fmt"])


if __name__ == "__main__":
    main()
