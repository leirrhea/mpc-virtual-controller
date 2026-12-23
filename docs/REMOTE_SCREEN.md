# MPC screen sharing (Remote Screen) and recording

## `--screen akai`

```
python mpc_virtual_controller.py --host <mpc-address> --screen akai
```

takes the picture, touch and audio from the MPC's own screen sharing instead of the add-in's screen
stream. Buttons, pads, knobs and LEDs still go through the add-in as before. Works with any panel.

- On the MPC (MPC OS 3.10.1 or later): Preferences > Enhancements > Enable Enhancements and
  **Remote Screen**; **Share Audio** for sound. The MPC shows its password when Remote Screen is
  switched on.
- **Network:** this is a **direct TCP connection to port 7447 on the MPC**, outside the SSH tunnel.
  The login is a challenge-response (PBKDF2 + HMAC, the password itself is not sent) and the MPC
  proves it knows the password too, but the picture, touches and audio are **not encrypted**. Use it
  on a network you trust.
- **Password:** asked for at start. Saving it is **opt-in**: the app asks "Remember this Remote Screen
  password on this computer?" (default No). If you say yes it is stored **as plain text** in
  `config.json` next to the app, under `rscreen_passwords`; delete that entry to forget it.
- If the MPC refuses the password, the app does not retry with it (the MPC delays repeated attempts):
  it asks for the password again, or stops screen sharing if you cancel. Dropped connections (MPC
  restart, Wi-Fi) are retried every 5 s.
- One viewer at a time: while the app is connected, Akai's Remote Screen Viewer cannot connect to
  that MPC, and the reverse.
- In the app: **Settings > Live screen > Use MPC Remote Screen (official screen sharing)** saves
  `screen_source: "akai"` in `config.json`; the app then asks whether to restart now to apply it
  (choosing No keeps the old source for this session; the password is asked on the next launch unless
  already remembered). **Settings > Live screen** also offers the add-in stream (`"addin"`, the
  default). `--screen akai` / `--screen addin` overrides the saved choice for that launch only.
- This uses the MPC's official **Remote Screen** enhancement only; no community firmware or HAKAI
  installation is needed (HAKAI is only relevant to the separate Link Audio sender).
- If screen sharing drops or fails, the virtual touch screen shows a short
  `Remote Screen ...` / `Retrying...` message until a frame arrives again; the
  same notice appears for add-in stream errors (`Screen stream closed` /
  `unavailable`) and while connecting or switching stream mode.
- `Fast screen` (Settings > Live screen) applies to the add-in stream only; with
  `--screen akai` the checkbox is hidden and `Big screen` stays available (Remote
  Screen always sends full-resolution frames).

The protocol is documented in Akai's MPC SDK (features/protocols/screen-sharing, MIT); `rscreen.py`
implements version 2: Raw, Solid, LZ4, Zstd and JPEG rectangles (Zstd and fast LZ4 when the optional
`zstandard` / `lz4` packages are installed; a built-in LZ4 decoder otherwise), lossless or PCM audio,
keep-alive, the server's quality level and round-trip time.

### Audio

The screen-sharing audio is offered with the same interface as the Link Audio receiver
(`rscreen.RemoteScreenAudio`), so desktop playback, the output picker (waveOut / ASIO), the toolbar audio
badge and the OBS page's audio all work with it unchanged. In `--screen akai` mode it replaces Link
Audio as the source, and picture and audio travel over the same Remote Screen connection.

For the default add-in stream + separate Link Audio source, or if a recording still has the sound
ahead of the picture, set **Audio delay to match video (ms)** in Settings > Audio
(`audio_delay_ms`, 0-2000, default 0). It delays desktop audio playback and the recorded audio track;
trails include that delay when **Align trails with audio output** is on.

## Record

The toolbar's **Record** button writes an MP4 of the app window to `Videos\MPC Virtual Controller\`:
the frames come from the same window capture as the OBS controller view (so it shows exactly what the
window shows: panel, live screen, LEDs, click trails), at 25 fps in real time, with the current audio
source (Link Audio, or the MPC's audio in `--screen akai` mode). It needs **ffmpeg** on the PATH
(`winget install ffmpeg` or `scoop install ffmpeg`) and Windows.

Stopping writes the file in the background (ffmpeg finalising takes a few seconds); closing the app
while recording finishes the file first, without blocking the window.

## Verified on hardware

On an MPC One+ (MPC OS 3.11.0.12, Remote Screen enabled, Share Audio on):

- `rscreen_shot.py` and the app connected at 1280x800 with input and audio offered; lossless stereo
  44.1 kHz audio blocks arrived (silent because the MPC was not playing at the time);
- touch input worked both directly and through the app's `--screen akai` routing (tapped the
  Arrangement tab and back to Plugin 004);
- a real window+audio recording with ffmpeg produced an H.264 1120x850 25 fps + AAC stereo 44.1 kHz
  MP4 that decoded cleanly.

Also verified by sd88me on current `main` (`1fbef80`) on **MPC Live III** and an **Akai Force (stock
MPC OS 3.10.1)**: Remote Screen 1280x800 with input offered, lossless 44.1 kHz stereo audio via
`DesktopAudioPlayer` (waveOut) without errors, 6 s real ffmpeg recordings (H.264 1280x800 + AAC stereo
44.1 kHz), and a refused wrong password (`auth_failed` set, no retry) on the Live III.

The password-refused / reconnect paths were not exercised on the MPC One+ here; the toolbar Record
button and click trail were not exercised by hand on the Live III/Force.

## Tests

- `tests/test_rscreen.py`: a session against a fake screen-sharing server (login proof both ways,
  frames, acks, ping/pong, input), a refused password, the LZ4 decoder, Zstd, a lossless-audio round
  trip against a reference encoder (all predictor orders, raw channels, escape codes, real-time check),
  and the audio records against the Link Audio record format.
- `tests/test_recorder.py`: the recorder with a stand-in ffmpeg (frames in real time, audio muxed,
  no audio, ffmpeg missing).
- `tests/test_remote_screen_app.py`: touch routing, no reconnect after a refused password, a new
  password after a refusal, closing while recording without blocking.
- `tools/rscreen_shot.py <host> <out.png> [seconds] [--audio out.wav]`: screen sharing from the command
  line (password in `MPC_RSCREEN_PASSWORD`).
