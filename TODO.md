# TODO / Backlog

## Faster live-screen stream: JPEG or dirty-rectangle updates

**Status:** deferred (not started). Current approach is fine for 30 fps; this is
the next step if we want 45-60 fps and/or lower CPU.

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

- README: the early "Pads" bullet still says pad colours are normalised to full
  brightness; later text and code preserve dim/bright LED levels. Fix the stale
  bullet.
- README known limitations still says the screen stream costs about 2.5% of one
  MPC core; replace with the measured figures (~0.6-0.76 core depending on mode,
  see above).
- Fast screen needs `max_fps` >= 30 in `mpc_remote_addin.conf` (read only when the
  add-in starts, so an MPC restart is required). The app does not detect or warn
  when the add-in is still capped lower (e.g. after reinstalling the add-in
  resets it to default 10); consider a diagnostics check or status note.
- Add small unit/integration coverage for `_screen_loop` stream reconnect and
  mode switching (currently only `_screen_stream_params` is unit-tested).

## Other known gaps

- SSH Link Audio fallback does not automatically reconnect if the remote
  receiver stream dies; relaunching/restarting audio recovers. Needs a soak test.
- Only the stereo Link Audio `MPC Main` source is supported; controller-mode
  32-in/32-out USB audio is out of scope.
