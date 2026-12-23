# TODO / Backlog

## Faster live-screen stream: JPEG or dirty-rectangle updates

**Status:** deferred (not started). Current approach is fine for 30 fps; this is
the next step if we want 45-60 fps and/or lower CPU. Note: `--screen akai` (MPC
Remote Screen, merged from #4) is now an alternative picture source that sends
only changed rectangles and was verified on an MPC One+; the add-in `/stream`
path remains the default/fallback.

**Why:** the add-in's `/stream` sends one full PNG per changed frame
(1280x800, or 640x400 with `half=1`) and captures + encodes it sequentially per
stream client. Measured on an MPC One+ (MPC OS 3.11.0.12):

- Full 1280x800: ~8-9 fps, ~0.73-0.76 MPC core, ~216 KB/frame.
- Fast 640x400 (request 30-60): ~27-31 fps, ~0.62-0.65 MPC core, ~57-64 KB/frame,
  ~24-33 ms wall per frame.
- Windows app at Fast 30 fps: ~0.5-0.6 core.
- App display latency (MENU/MAIN to visible change): ~306 ms at Fast 30 vs
  ~462 ms at the old 10 fps cap and ~678 ms at full resolution (PrintWindow
  measurements; different runs were not perfectly matched).

**Idea:** replace or extend PNG with a faster frame format:

- Option A: JPEG frames (fast encode/decode at 640x400; decide quality/bandwidth).
- Option B: raw RGB with dirty rectangles / tiled deltas (less encode cost,
  bandwidth depends on changed area; needs update protocol).
- Consider exposing effective frames-per-second / max_fps from the add-in so the
  app can report the real cap.

**Scope / steps (when tackled):**

1. Add-in (`mpc-addin-remote` C): add an opt-in stream format while keeping the
   existing PNG `/stream` behaviour compatible. Check which codecs the MPC
   image provides. Avoid extra full-frame work on the MPC UI thread.
2. App: negotiate/fallback, decode the new format, render without queue lag;
   keep main window, Expanded/Big screen, fullscreen and OBS output working.
3. Build/deploy: cross-compile armv7 (and aarch64 if applicable), stage with
   `.new` + `mv`, restart MPC; back up config first. Re-check `max_fps` config.
4. Tests/measurements: parser/unit tests, offline checks, live fps, MPC/PC CPU,
   latency, bandwidth.

**Acceptance target:** >= 45 fps at 640x400 while the screen is changing, with
MPC stream cost <= ~0.65 core and no latency/format regressions; full-resolution
mode and OBS paths still work.

**Open questions:**

- Does the MPC have libjpeg (or another fast codec) available, or would JPEG
  encoding need a bundled dependency?
- At 640x400, is full-frame JPEG cheaper than dirty-rectangle raw/delta updates
  for typical UI motion?
- Where to decode/scale (Pillow already decodes PNG; JPEG decode cost in the app
  is similar, but 60 fps increases PC CPU).

## Follow-ups before the next release

- Hardware smoke-test on Live III / Force after `1fbef80`: sd88me tested screen sharing, audio,
  recordings, wrong password and `_poll_device_state` at `1fbef80` (see `docs/LIVE3_FORCE.md` and
  `docs/REMOTE_SCREEN.md`). Later commits added the A/V audio delay (`c77d3a8`) and moved the Web Audio
  worklet to `linkaudio-worklet.js` (`bd651b5`, Defender false-positive fix); a quick re-check on those
  devices is still worthwhile, plus the hand-tested toolbar Record button and click trail.
- Upstream (`mpc-addin-remote`): expose `max_fps` in `/info` so clients can see the
  effective stream cap (tiny change in `src/remote.c` `serve_info`); also ask the
  maintainer about the default cap of 10 and whether a different default or docs
  note makes sense for half-res screen streaming. Posted as upstream issue #14:
  https://github.com/jacob-sabella/mpc-addin-remote/issues/14 . The app Diagnostics
  side already reads `max_fps` when present and flags a cap below 30; until the
  upstream field ships it reports the value as not reported / default 10.

## Audio output selection / ASIO

- Done: waveOut device picker and installed-ASIO-driver picker in
  Settings -> Audio (`audio_device` in config.json): plain names are waveOut,
  `asio:<registry name>` selects ASIO via bundled `third_party/asio/bin/asio_out.exe`.
  ASIO helper validated end-to-end with a local mock ASIO driver (COM setup,
  callbacks, PCM conversion) and against installed phantom drivers (clean errors).
- Done (2026-12-23): tested ASIO on a real **Focusrite Scarlett 2i2** USB interface
  (`Focusrite USB ASIO`): `asio_out.exe` opened at 44.1 kHz and 48 kHz with the driver's
  128-frame buffer (~2.9 ms, sample type 18 = Int32 LSB), and the app played the MPC
  Remote Screen stream (44.1 kHz stereo) through it with `playing=True`, queue 0 and no
  errors. Config set to `"audio_device": "asio:Focusrite USB ASIO"`.
- Done (2026-12-23): fixed Remote Screen audio crackle on ASIO: `asio_out.exe` now waits for
  a 40 ms prefill before `ASIOStart` and keeps a 300 ms ring-buffer limit (was 60 ms, with
  immediate start); the Remote Screen ~10 ms blocks + initial burst caused underruns and
  dropped frames. Live 6 s direct feed: `underruns=0 overruns=0` (Focusrite 2i2, 44.1 kHz).
- Still open: test lower latency buffer sizing/tuning on real hardware; other ASIO
  interfaces (Focusrite Thunderbolt, UMC, Audio 4 DJ) untested; consider WASAPI backend;
  ASIO output plays only output channels 1/2 and has no driver control panel.
- Link Audio side: the `mpcLinkAudio` tap publishes one stereo channel
  (`MPC Main`, `mpc-link-audio.cfg`: ENABLED/PEER/CHANNEL/PORT=9000); it offers no
  bus/output selection. `linkaudio-rx` itself can subscribe to other announced
  channels if another sender publishes them.

## Force follow-ups from closed PR #2

PR #2 (sunskiefer) was closed as superseded by the merged Force panel; its unique
pieces are preserved here for focused follow-ups:

- Force `usbmon_reader` fallback for button LEDs, pad/track colours and the 8 knob
  displays, for add-ins without `/leds` and `/oleds` (upstream #12 still open).
  Source changes in PR #2's `usbmon_reader.c` / `force_panel.py`; tested there on a
  real Force (OS 3.9.1 + MockbaMod).
- Force Expander/wide layout with smooth-font OLED names (main hides Expand for
  Live III/Force).
- One-click latch/hold UX for Force hold buttons (`SHIFT`, `ASSIGN A/B`, `SELECT`,
  `EDIT`, `COPY`, `DELETE`) with orange bar + Esc release.
- Auto-detect Force + Settings > Hardware model picker (main uses `--model`/config).
- Optional Force art/icon contribution; current panel is generated from layouts.

## Other known gaps

- Only the stereo Link Audio `MPC Main` source is supported; controller-mode
  32-in/32-out USB audio is out of scope.
