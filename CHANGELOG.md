# Changelog

## Unreleased

- **Standalone MPC USB ASIO driver + packagable MPC USB audio add-in (no app/stream):**
  `tools/usb_asio/mpc_usb_asio.cpp` builds a self-contained 64-bit ASIO driver ("MPC USB
  ASIO", CLSID `{B7E4C2A1-9D63-4F1B-8A55-2C7E6F0D9A31}`) that opens the two 16-channel MPC
  USB Audio capture endpoints directly via WASAPI (32 ASIO inputs = Out 1/2..31/32) and a
  6-channel WASAPI render stream (6 ASIO outputs -> MPC inputs 3/4, 5/6, 7/8), with its own
  clock pacing, ~186 ms cushion and endpoint retry. No `Local\MPCVC-Tap`, app or SSH is
  needed. `tools/usb_asio/` also has `register_usb_asio.cmd`/`unregister_usb_asio.cmd`
  (HKLM + HKCU, copies DLL to `%LOCALAPPDATA%\MPC USB ASIO`) and `asio_usb_test.exe`
  (`asio_usb_test <clsid> <secs> [out.wav] [out_amp]`, plays 330/550/770 Hz into the three
  input pairs and records 32 ch). `tools/usb_audio/` packages the 32-channel add-in (MIT fork
  of jacob-sabella/mpc-addin-usb-audio) with `install_usb_audio.ps1` (SSH/SFTP staging +
  persistent systemd drop-in in `/etc` or the writable upper layer of MPC OS's stacked
  read-only `/etc` overlay, `drop_caches`, boot reload unit already present) and
  `uninstall_usb_audio.ps1`. Verified on the MPC: all 32 channels capture a 1 kHz test tone
  at 0.25 peak (memory-checked injection works too), the 6 outputs land on MPC inputs
  3/4, 5/6, 7/8 at 0.15 peak with the expected 330/550/770 Hz tones, and the installer
  placed the persistent drop-in (`systemctl cat acvs` shows `91-mpc-usb-audio.conf`). Ready
  package + zip assembled in the workspace (`MPC-USB-ASIO-Driver`, 1.0.0) for MixPlexus /
  any ASIO DAW without the controller app.
- **USB capture watchdog (automatic recovery):** the MPC→PC USB Audio capture stream could
  wedge on the Windows side (the app stayed on `audio: waiting for USB capture` and the
  endpoints delivered no frames, e.g. after the 03:11 UTC stall until the USB device was
  reattached). `UsbCaptureBridge` now runs a watchdog: if no capture block arrives for 3 s
  while an MPC USB Audio capture endpoint is present, it abandons/restarts the WASAPI capture
  clients (generation-safe: an old thread stuck inside a COM call can no longer clobber the
  new stream's state, and WASAPI interfaces are released); if frames still do not flow 4 s
  later, it rebinds the MPC's USB audio gadget over SSH (`/sys/kernel/config/usb_gadget/
  mpcusbaudio` UDC unbind/rebind), which makes Windows re-enumerate the device and the
  add-in restart its ALSA session automatically. Resets are rate-limited (90 s cooldown, max
  2 per stall), then a 180 s backoff reports a reattach hint; missing endpoints (MPC reboot
  or unplugged USB) are never reset. The status bar shows the recovery step (`audio:
  reopening USB capture → …`, `audio: resetting MPC USB audio → …`, `audio: waiting
  for the MPC USB device → …`) and `audio` status exposes `recovery`. 9 new watchdog
  tests (176 total).
- **MPC inputs over USB (32-channel add-in):** the three PC→MPC sources (Windows input
  device, desktop loopback, looping WAV) now travel over USB instead of the Wi-Fi/SSH stream.
  The 32-channel USB audio add-in's primary UAC2 playback endpoint is now 6 channels
  (serial `usb32p3`, so Windows enumerates a fresh endpoint) carrying `L34,R34,L56,R56,L78,R78`
  into MPC inputs 3/4, 5/6, 7/8; inputs 1/2 stay the hardware capture. `libmpc_usb32.so` also
  patches `MpcJuceFilter::processBlock` and injects a lock-free 6-channel ring into engine IO
  channels 2..7 (the codec-capture injection is off, `input_mode=off`). `MpcInputSender._run_usb`
  mixes all enabled sources and writes them through a new shared-mode WASAPI render sink
  (`WasapiRenderSink`, faster than waveOut); standard 2-channel gadgets keep the old
  desktop-only → inputs 1/2 fallback. Settings label updated to **Send MPC inputs over USB
  (MPC USB Audio → MPC inputs 3/4, 5/6, 7/8)**. Verified on the MPC: desktop audio is heard
  on MPC Input 5/6 over USB and the add-in runs at 44.1 kfr/s with no input underruns.
- **Startup foreground/taskbar fix:** the frameless window could open behind the current window and
  its taskbar button only appeared after the app was focused, because `WS_EX_APPWINDOW` was applied
  after the window had already been shown. The Tk root now stays hidden until the UI is built,
  `WS_EX_APPWINDOW` is set on the Tk wrapper chain before the first map (a hide/show refresh handles
  the case where it is fixed later), and the app brings itself to the foreground at startup
  (`AttachThreadInput`/`SetForegroundWindow` plus a brief topmost pulse). The main window now opens
  in front with its taskbar button immediately.
- **MPC One transport LEDs in the UI:** the three hardware transport LEDs are now drawn above the
  transport-button housing: red above **REC**, red above **OVER DUB**, green above **PLAY**. They
  follow the MPC's button-LED CCs 73/80/82 (off = dark lens, dim, bright; REC/OVER DUB blink while
  armed/recording just like the hardware). The generic white button-cap overlay no longer covers
  those three caps.
- **Faster USB mixer:** `mix_tap_outputs` now uses numpy when available (all 16 pair faders at once
  took ~35 % of a core in pure Python; now ~2 %), with the pure-stdlib fallback kept.
- **USB audio quality fixes (32-channel capture path):** the 32-channel USB capture was dropping
  large parts of the stream when the MPC project was playing. Profile: `UsbCaptureBridge` converted
  WASAPI float32 samples to int16 in a pure-Python per-sample loop (~43 % of a core for the two
  16-channel endpoints) and the UI thread spent ~30-45 % of a core redrawing the live screen
  (`canvas.tag_raise` on four tags every frame plus a fresh Lanczos-resized `PhotoImage` every
  frame). The capture thread fell behind, Windows' USB capture demand slowed to ~35 kfr/s, the MPC
  forwarder's engine ring overflowed and the tap truncated blocks, so the audio was full of gaps
  (worse on channels with continuous content). Fixes: numpy-vectorised float32→int16 conversion in
  `conv_packet` (fallback to the pure-Python path if numpy is missing), MMCSS "Pro Audio" on the
  capture thread, the screen image item is raised only when created and its object/coords updated
  only when they change, bilinear resize and one reused `PhotoImage` (`paste`) per frame. App CPU
  while playing dropped from ~60-75 % to ~20 %, and the USB endpoints run at the full 44.1 kfr/s.
  `mvc_inputs.DesktopLoopbackSource.stop` also guards against joining a thread that never started
  (rare crash in the USB desktop sender's loopback retry).
- **Mixer now applies to USB audio playback too:** `UsbCaptureBridge` builds the stereo stream for
  the desktop player / OBS / recorder with `OutputMixer` + `mix_tap_outputs` over the 16 USB output
  pairs, exactly like the direct tap. The default state (Out 1/2 at 100 %, others 0) still passes
  Out 1/2 unchanged; moving faders, balance, M/S or Master in the **Mixer** window now changes what
  is heard in USB mode as well (Out 3/4..31/32 need the 32-channel USB gadget). Raw 32 channels to
  the MPC Virtual ASIO ring and the pre-fader signal bars are unchanged.
- **MPC USB add-in forwarder fixes (prototype add-in):** the forwarder thread was SCHED_OTHER on the
  same CPU 0 as the MPC app; during project playback the MPC audio thread saturates CPU 0, starving
  the forwarder so the gadget ALSA buffer underran (to-computer fell to ~35 kfr/s and the engine
  tap ring dropped ~20 % of the frames). It now moves itself to a free online CPU (CPU 2/3 on the
  MPC One+) with SCHED_FIFO priority 1, pulls from the engine ring on the primary card's demand
  only (the old `max(avail1, avail2)` piled frames into the pending queues and truncated them),
  includes pending frames in the drift fill (the pitch control no longer sits at its clamp) and its
  `test_tone` sends the same 1 kHz frames to both UAC2 functions. `max_ppm` raised to 3000.
- **In-app panels and custom window chrome:** the app now uses one frameless window with its own
  title bar drawn in-app (app name, link dot, minimise / maximise-restore / close buttons,
  drag the title bar to move, double-click to maximise, resize grips on every edge/corner;
  `WS_EX_APPWINDOW` keeps the taskbar button). The native OS title bar is gone. Settings,
  Mixer, Big screen, All buttons, Q-Link modes, Macros, Favorites, OBS output, Diagnostics and
  the new Record panel open **inside the main window**: they cover the content area below the
  toolbar (the toolbar stays visible), one panel at a time, with a header showing a `← Back`
  button (return to the main screen) and the panel title; Esc also goes back. Switching to
  another toolbar panel runs the previous panel's cleanup (Mixer metering, Macros recording).
  Big screen now fits its 16:10 aspect inside the panel instead of opening a 1280x800 OS
  window; right-clicking the remote screen still opens it and right-click still closes it.
- **In-app dialogs (no native OS dialogs):** confirmations and errors (reload add-in, restart,
  delete macro, upload profile, OBS server error, Settings validation), the macro step editor,
  the trail-colour picker (palette + hex field) and the file/folder pickers (WAV file Browse,
  "Record what is sent" save dialog, recording folder) are drawn inside the app in the same
  dark card style. The file picker has Places (Home/Desktop/Documents/Downloads/Videos and
  drives), an editable path bar, Up/Home/Go, folder/file list, WAV filter checkbox, filename
  entry and Open/Save/Select folder buttons. The startup dialogs (first-run MPC chooser,
  add-in reload prompt/loading note, Remote Screen password prompt, connect error, remember
  password) are frameless app-styled cards. `messagebox`, `filedialog`, `colorchooser` and
  `simpledialog` are no longer used.
- **Record panel:** the toolbar Record button now opens an in-app **Record** panel instead of
  starting silently: recording status with elapsed time, output folder with **Change…** (in-app
  folder picker, saved as `record_dir`), **Start recording** / **Stop & save**, and the output
  path. Recording continues if the panel is closed; closing the app while recording still
  finishes and saves the file.
- **32-channel USB capture (dual-function MPC USB Audio add-in):** `UsbCaptureBridge` now opens
  both capture endpoints of the 32-channel USB gadget (`MPC USB Audio` = engine Out 1/2..15/16
  and `MPC USB Audio 2` = Out 17/18..31/32, 16 ch each) and merges them into 32 interleaved
  int16 channels for `Local\MPCVC-Tap` (the MPC Virtual ASIO driver now receives all 16 stereo
  engine output pairs over USB) and for the Mixer's USB-source meters (all 16 strips). If the
  second endpoint cannot be opened the primary keeps running; standard 2/4-channel gadgets
  still work (Out 1/2 only). A stalled/disconnected capture endpoint (MPC restart, USB
  re-enumeration) now makes the bridge reopen the endpoints instead of waiting forever.
  `WaveOutSink` now prefers the primary `MPC USB Audio` render endpoint over `MPC USB Audio 2`,
  so desktop audio sent over USB lands on MPC inputs 1/2. UI labels updated: "USB audio
  capture (MPC outputs over USB)".
- **Direct-tap mixer (16 output pairs):** new **Mixer** toolbar window (`mixer` in config.json)
  mixes the MPC engine's 16 stereo output pairs (Out 1/2..31/32) from the direct tap with a
  per-pair fader (0-200%, double-click = 100%), balance (-100..+100, double-click = centre),
  Mute (**M**), Solo (**S**) and a Master fader, replacing the old "Mix all outputs" average
  (which simply averaged the 16 pairs). Default state: Out 1/2 (main out) at 100%, the other
  pairs at 0. Applied on the tap's local stereo playback path (`MpcTapAudio._emit` via
  `OutputMixer` + `mix_tap_outputs`, Q15 fixed-point, clipped to int16) when MPC audio source
  uses the direct tap and MPC output pair = Mixer (all outputs); the MPC Virtual ASIO ring
  still receives the raw 32 channels. Settings > Audio's pair label is now "Mixer (all
  outputs)". USB audio and Link Audio carry a stereo mix only, so the mixer applies to the
  direct tap. "Reset mixer" restores the default state.
- **Mixer signal bars (track activity / loudness):** each mixer strip now has a vertical
  peak meter next to the fader (dB scale, -60..0 dBFS; green < -6 dBFS, amber above, red at
  clip) with a 1.2 s peak-hold line, showing the raw pair level before the fader; the master
  strip meters the mixed output. A status line above the strips reads e.g.
  `Direct tap live (32 ch): mix -12.0 dBFS · loudest Out 7/8 -0.9 dBFS`, `no signal on any
  pair` or `no data` when the direct tap is not running. Peaks are collected in
  `MpcTapAudio._emit` only while the Mixer window is open (`metering` flag, `_update_meters`,
  `meters()`), so there is no cost when it is closed. The meters also follow the active USB
  audio source (`UsbCaptureBridge.meters()`): with the 32-channel USB gadget all 16 strips
  show the raw pair levels and the status line reads e.g. `USB audio live (32 ch): mix
  -12.0 dBFS · loudest Out 1/2 -0.5 dBFS`; with a standard 2/4-channel MPC USB Audio only the Out 1/2
  strip and master strip show it. Mixer footer
  is packed before the strips card and the window is 630 px tall so Reset mixer / Close are
  no longer cropped.

## 1.2.0 - 2026-12-24

Desktop companion for Akai MPC One / One+ / MPC Live III / Akai Force / other MPC OS 3.x units
with a compatible button profile. Adds the USB audio signal path (no Wi-Fi audio: desktop audio
into MPC inputs 1/2 through the MPC USB Audio gadget, MPC Out 1/2 back to the PC and the MPC
Virtual ASIO ring), event-driven WASAPI capture for the desktop loopback and the USB capture,
an MMCSS Pro Audio USB sender with a waveOut cushion, the `asio_out.exe` stdin read fix, a
status-bar footer with sample rate / ASIO buffer / screen fps, the `screen_fps` preview load
cap, Settings controls for USB audio, USB desktop input, screen fps cap and the MPC Virtual
ASIO feed, and the User Manual (`docs/USER_MANUAL.md`). Verified on an MPC One+ (Gen1, MPC OS
3.11.0.12) with a UMC 1820 ASIO output; a 365 s 1 kHz USB-chain soak was clean apart from one
0.4 ms dropout and two short additive bursts in the first 40 s, with zero new MPC input
underruns during the capture.

- **MPC Virtual ASIO feed selector + USB publish toggle:** the MPC Virtual ASIO driver card
  has a **MPC Virtual ASIO feed** dropdown choosing the `Local\MPCVC-Tap` ring source
  exclusively — **Off**, **SSH/LAN engine tap (all 32 channels)** (`asio_share: true`) or
  **USB audio capture (MPC Out 1/2)** (`usb_capture_publish: true`). Saved and applied
  immediately by `set_asio_feed()` (stops the SSH tap stream when nothing else uses it,
  starts/stops the USB publisher; new `MpcTapAudio.disable_asio_share()` and
  `UsbCaptureBridge.enable_share()` / `disable_share()`). The Audio card also has a
  **Publish USB capture to MPC Virtual ASIO (MPC Out 1/2)** checkbox (`usb_capture_publish`)
  kept in sync with the selector. On start, USB publishing wins if both old keys are set, so
  the two publishers never write the ring at the same time.
- **Settings dialog: USB audio, USB desktop input, screen fps cap (and tidier cards):**
  the Audio card's **MPC audio source** dropdown now offers **USB audio (MPC USB Audio
  capture)** (`audio_source: "usb"`, previously config-only) next to Auto / direct tap
  (SSH) / Link Audio (LAN) / Remote Screen audio; the MPC inputs card has **Send Desktop
  audio over USB (MPC USB Audio → MPC inputs 1/2)** (`input_usb_device: "MPC USB Audio"`
  vs Wi-Fi/SSH) and Live screen has a **Screen fps cap** field (0–60, 0 = mode default;
  `screen_fps`, applied on Save through the new `set_screen_fps()`, which restarts the
  add-in stream only when the value changed). The Virtual ASIO driver moved into its own
  card, help texts name the actual routes, and the MPC-inputs footer hint no longer clips.
- **Footer shows audio sample rate, buffer size and screen fps:** the status bar now has
  a muted info label left of the audio badge: `44100 Hz · buffer 128 · screen 12 fps`
  (rate/buffer from the ASIO helper's READY line via the player status, fps from
  `_screen_stream_params` incl. `screen_fps`). Buffer is hidden while unknown.
- **USB sender: one-chunk waveOut cushion:** after opening the sink, the first write
  queues 4096 bytes (~23 ms, two 2048-byte chunks) instead of 2048; later writes stay
  one chunk (~11.6 ms), leaving one chunk (~11.6 ms) permanently queued in waveOut so
  a short Python/OS stall no longer lets the device starve (adds ~11.6 ms to the
  desktop→MPC leg). 110 s quiet soak: `input underruns` +15 total (mostly +0..+2 per
  10 s) vs +40 for the previous run with bursts of +9/+12/+17; chain check clean
  (9/9 corr 1.000, 0 glitch windows).
- **Screen preview load cap (`screen_fps`):** new optional config key caps the fps the app
  asks the MPC add-in's `/stream` for (0 = mode default, 30 fps fast / 8 fps full).
  Each streamed frame costs the MPC ~12 ms capture + ~18 ms PNG encode, so 30 fps is
  heavy while the MPC UI animates. With `screen_fps: 12` measured: MPC CPU busy over a
  4 s sample dropped from ~38% to ~25%, app CPU steady ~6% of a core (was ~14%), preview
  verified live, chain check unchanged (9/9 corr 1.000).
- **Desktop loopback: event-driven capture + smaller startup backlog:**
  `DesktopLoopbackSource` opens the default render loopback with
  `AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK` and blocks in
  `WaitForSingleObject` (20 ms cap) instead of polling every 2-4 ms (packets measured
  arriving every ~10.2 ms, 448 frames; polling fallback kept). `start()` (which polls
  for up to 50 ms) now trims packets queued during startup to the newest 2 (~20 ms)
  instead of leaving up to 4 (~40 ms); reader queue then stays at 1-2 packets
  (max 2, avg 1.1 in a 10 s read test, 0 short reads).
- **UsbCaptureBridge: event-driven WASAPI capture:** the MPC USB capture endpoint is
  opened with `AUDCLNT_STREAMFLAGS_EVENTCALLBACK` + `SetEventHandle` and the thread
  blocks in `WaitForSingleObject` (20 ms cap) instead of re-polling
  `GetNextPacketSize` every 2-4 ms; falls back to the old polling path if the event
  setup fails. Fewer GIL wakeups and no poll-delay on the MPC→PC leg (chain check
  desktop→MPC→PC ~112 ms, corr 1.000 all windows).
- **USB sender: MMCSS "Pro Audio" priority + status badge says USB and output:**
  `MpcInputSender._run_usb` enters the Windows MMCSS "Pro Audio" task for its thread
  (`mmcss_enter`/`mmcss_leave` in `mvc_inputs.py`), so the 2.9 ms waveOut feed is
  scheduled ahead of ordinary CPU load. Under a stress load of CPU-bound Python
  burners the MPC-side `input underruns` counter went from +17 / +19 (4 burners,
  30 s) and +31 (6 burners, 20 s) before to mostly +0..+4 after. Audio status badge
  now reads `audio: playing (USB → UMC ASIO Driver)` (USB source + output device)
  instead of `audio: playing`.
- **ASIO output helper: read stdin without stdio buffering:** `asio_out.c` used
  `fread(buf, 1, 8192, stdin)`, which on a pipe waits for the full 8192 bytes
  (2048 frames = 46 ms) before returning; the app writes 128-frame records as they
  arrive, so that much audio sat in the CRT buffer and the ring ran empty between
  reads. Now `_read()` returns whatever is available. A/B of the same 9 s feed
  (128-frame records in ~10 ms bursts, i.e. the app's USB capture cadence): old
  12 underruns / 0 overruns, new **0 / 0**; a 30 ms feeder pause: 13 → 3 underruns;
  50 ms: 21 → 11. Also removes the up-to-46 ms CRT buffering from the playback
  latency. (This is the only change kept from the latency/crackle attempt; the
  sender/bridge rewrites were reverted — the waveOut `in_flight()` pacing gated the
  render stream and are not in the tree.)
- **USB audio path (no Wi-Fi audio):** config keys make the MPC USB Audio gadget carry
  the audio in both directions while Windows' default output stays on the normal speakers:
  `input_usb_device: "MPC USB Audio"` makes `MpcInputSender` play the desktop loopback
  through a waveOut sink (`WaveOutSink` in `mvc_inputs.py`) to the MPC USB Audio playback
  endpoint (MPC inputs 1/2) instead of the SSH MVI1 stream; no 9106 connection is opened.
  `UsbCaptureBridge` (the new audio source) reads the MPC USB Audio capture endpoint
  (WASAPI shared capture, 4 ch float 44.1 kHz; ch 0/1 = MPC Out 1/2 per
  `to_host=out1,out2,in1,in2`), packs 128-frame stereo blocks and (a) feeds
  `DesktopAudioPlayer` as LA records when `audio_source: "usb"` (so the app plays the
  MPC's USB capture to the selected output, e.g. `asio:UMC ASIO Driver`, without
  MixPlexus or the Wi-Fi tap) and (b) with `usb_capture_publish: true` publishes to
  `Local\MPCVC-Tap` so the MPC Virtual ASIO driver still gets MPC audio over USB. The
  audio-status tooltip/badge know the `usb` source. Verified live: `usbaudio.log`
  `from computer`/`to computer` both ~44.1 kframes/s, 2 kHz in→out gain 0.994 (unity),
  MPC screen responsive, asio_out helper playing, ring 44.1 kframes/s, **zero
  nc 9105/9106 connections on the MPC**.
- **MPC Virtual ASIO stability + app CPU:** `MpcTapAudio.enable_asio_share()` no longer
  adds a dummy subscriber queue: that made `_emit` build the 32-channel "mix all" LA record
  (16*128 Python adds per block, ~700k/s) and drop it, which starved both the 32-ch tap
  publisher and the virtual-input sender when desktop audio input was on (app used ~1.1
  cores; tap input fell to ~93 blocks/s). Now the LA record is only built when real
  subscribers exist; `_emit` still publishes to `Local\MPCVC-Tap` and updates the keepalive.
  The virtual ASIO driver (`tools/virtual_asio`) now paces callbacks at the wall clock
  (sleep + 1 ms yield-spin, matching the UMC master ~344.7/s), with a 0.5 s cushion in the
  ring (was 93 ms) to ride through the app's tap-publisher pauses (measured 135 gaps >20 ms,
  up to 99 ms in 8 s), 250 ms starve limit; callbacks that used to burst on every SSH block
  now stay steady. Deployed as `mpc_virtual_asio_v4.dll` (HKCU CLSID points to it).
- **Virtual MPC inputs - fix the seconds-long desktop -> MPC lag (now ~0.5 s):**
  `DesktopLoopbackSource._q` held up to 400 WASAPI packets (~4 s) and `WaveInSource._queue`
  up to 200 waveIn buffers (~9 s), and because the sender consumes at the same real-time
  rate a backlog never drains: one stall (GIL, SSH hiccup, project load) left the MPC
  permanently seconds behind (click-pattern test: desktop loopback -> tap input 2.65 s,
  up to 5.4 s at the MPC output; pausing YouTube kept audio flowing for 3-4 s). Queues are
  now bounded: WASAPI 16 packets max, `read()` trims to the newest 4 (~40 ms), drop-oldest on
  overflow, loopback client buffer 100 ms (was 1 s); waveIn 4 buffers max, `read()` keeps the
  newest 2 (~90 ms), drop-oldest on overflow. Measured desktop loopback -> tap input:
  **0.46 s** (corr 0.992), tap input -> engine written: 0.06 s (70 ms FIFO prefill), 0
  drops/underruns in the capture window.
- **`AppPlaybackFeed` off by default (feedback tail):** with Output device = ASIO the app
  mixed the MPC audio it plays (tap) into the desktop input, which went straight back to the
  MPC inputs: the MPC's own output re-entered its inputs as a delayed copy, so audio kept
  sounding after the desktop source paused. The bridge now needs `"input_playback_bridge": true`
  in `config.json`; desktop input carries the real desktop loopback only.
- **Virtual MPC inputs - fix scrambled MVI1 channel layout (distortion):** `MpcInputSender`
  concatenated the three stereo source blocks (planar per pair) where `mvc_audiotap.so` and
  the documented wire format expect frame-interleaved `L34,R34,L56,R56,L78,R78`. The tap
  therefore wrote a 3x time-compressed / 1-in-3-samples signal into every input pair, which
  the MPC heard as distortion with 344.5 Hz block-rate sidebands around ~300/388 Hz (and
  made audio appear on In 3/4 and 7/8 even when only Desktop audio was on). New
  `interleave6()` builds the correct 6-channel payload (also reused by the 6-ch recording);
  verified against the tap's rx/tx capture: In 5/6 = clean desktop loopback, In 3/4 and 7/8
  silent. Note: the MPC audio track must listen to **Input 5/6** for Desktop audio (Input
  3/4 is the Windows input-device source, Input 7/8 the WAV file).
- **Audio delay to match video - Auto button:** Settings > Audio now has an **Auto** button
  that measures the live pipelines and sets/saves the delay (`av_delay_from_measurements`):
  a fresh add-in `/screen` fetch + `capture_ms`/`encode_ms`/RTT from `/info` + half a screen
  frame interval + the app's measured decode/render (and display) give the video latency;
  the desktop player's output buffer (`latency_ms` without the current delay) + one network
  leg give the audio latency; delay = video - audio (clamped 0..2000 ms). The note under the
  field shows the breakdown (e.g. video ~355 ms, audio ~206 ms -> 149 ms on UMC waveOut).
- **Virtual MPC inputs - glitch-free injection on the MPC + capture tooling:**
  `mvc_audiotap.so` now queues incoming `MVI1` blocks in a FIFO and writes exactly one block
  per engine `processBlock` (the old hook used the "latest" block, so SSH/TCP/timer jitter
  made it repeat or skip 128-frame chunks every few ms -> crackle on the MPC). Jitter buffer:
  70 ms prefill (24 blocks), soft cap at 40 blocks (116 ms, excess dropped one block at a time),
  drift trimmed every 64 callbacks by a single 2.9 ms block skip/repeat when depth leaves the
  +/-6..8 block band; clean zeros when no sender is connected; client-close log now reports
  blocks/drops/underruns. Optional diagnostic capture (inert unless `/tmp/mvc-incap` exists):
  the next ~1300 blocks of network input and of engine-written blocks go to
  `/tmp/mvc-in-rx.raw` / `/tmp/mvc-in-tx.raw` plus `/tmp/mvc-in-stats.txt`.
- **Sender reconnect backoff + flush:** `MpcInputSender` retries the SSH stream with
  exponential backoff (0.4 s -> 5 s) and drops stale buffered source audio on (re)connect;
  previously it spawned an ssh process every ~3 ms while the MPC app was down (an sshd storm
  on the MPC). `WaveInSource` got proper 64-bit winmm prototypes: `waveInAddBuffer` in the
  `WIM_DATA` callback was called without argtypes, truncating the LPARAM and failing
  silently, so "Input 3/4 - Windows input device" captured only ~0.5 s and then went silent;
  it now keeps 8 x 8 KB buffers rotating continuously.
- **Virtual MPC inputs - desktop audio crackle fix + ASIO playback bridge:** the WASAPI
  loopback input source had three bugs that chopped/crackled the sound: `read()` returned
  silence whenever the packet queue was momentarily empty even when buffered samples were
  left (the stream was cut into gaps between device periods - same fix for the waveIn
  device source); the loopback thread spun on `GetNextPacketSize` between device periods
  (CPU starvation); and 48 kHz -> 44.1 kHz used per-packet nearest-neighbour resampling
  (pitch jitter / clicks) - now a continuous-phase linear resampler, `AUDCLNT_BUFFERFLAGS
  _SILENT` packets produce clean zeros, and the sender catches up instead of resetting its
  clock. **ASIO output:** WASAPI loopback cannot hear audio played through an ASIO driver
  (e.g. "ASIO: Focusrite USB ASIO"), so "Desktop audio (system loopback)" heard silence
  while the app was playing the MPC audio to ASIO. A new `AppPlaybackFeed` now subscribes
  to the app's active audio receiver and mixes the app's own played stream into the desktop
  input while the Output device is ASIO (and "Play MPC audio on this PC" is on), so Input
  5/6 carries it. Other applications' ASIO output still bypasses WASAPI loopback (route
  those through the Windows default/Focusrite USB WASAPI device to capture them).
- **Clickable Shift buttons (optional, compact single line):** each panel button's red
  Shift function is drawn as its own rounded button directly under the cap: one line at the
  exact panel label font/size (Segoe UI Bold 9.6 px, rendered with the panel's own font so
  long labels such as AUTOMATION / Q-LINK EDIT stay on one line and are never wrapped,
  clipped or shrunk), button width fitted to the label + padding, height 16 px (smaller
  than every normal cap). Colours follow the active skin (each of the 7 skins has its own
  Shift-button tint: light-tinted cap, matching dark rim + text; colorblind uses amber/black
  with no red/green hue reliance, cream keeps the light cream cap with red rim/dark red
  text, red/blue/gold are tinted to their faceplates, dark skins keep the readable light
  cap). Positions/widths are checked so no Shift button overlaps another cap, Shift button,
  pad, housing or the faceplate edge (LATCH under NOTE REPEAT stays inside the faceplate). While enabled the
  small printed Shift pills are hidden from the panel image; disabling (Settings > "Panel
  buttons & Favorites", config `shift_buttons`, default on) restores them. Right-click a
  Shift button adds/removes it in Favorites.
- **Favorites side panel + presets + editor:** quick-action tiles in the side column, grouped
  into presets (favorites.json: `active` + `presets` with their own favorites). **New users
  start with no favorites** (one empty "Preset 1" and a short hint on the card); settings and
  presets are saved and recalled on the next run. Click the FAVORITES header to
  collapse/expand the card (chevron; saved as config `favorites_collapsed`). When more than
  one preset exists the card shows quick **left/right arrows** (`< Preset name (i/N) >`) to
  switch the active preset. Expanded tiles: up to 16 alone in the column, up to 10 compact
  tiles when the Q-Link panel / crossfader share it, plus "+N more"; click a tile to run it,
  right-click to remove it; right-click a Shift button on the panel to add/remove it. The
  **Favorites** toolbar button / Settings > Edit Favorites opens the editor: manage presets
  (New preset, Rename, Delete; selecting one makes it active), add any panel button or
  Shift function, Add recommended (UNDO, REDO, SAVE, PREFS, GRID, TAP TEMPO, ...), Remove,
  Up/Down, Run and Clear all (config `favorites_panel`).
- **All MPC buttons search:** the All buttons window has a search box that filters the
  button list by name/label as you type, with a shown/total count.
- **Fix:** a pad-colour burst (more than 24 updates faster than the 45 ms hold) raised
  `TypeError: sequence index must be integer, not 'slice'`: `del q[1:-1]` on a
  `collections.deque` (deques do not support slice deletion). `_queue_pad_color` now
  rebuilds the queue keeping the first pending flash and the latest state.
- **Direct engine audio tap (all 16 pairs, Out 1/2..31/32):** a new armv7 LD_PRELOAD library
  (`mvc_audiotap.so`, `tools/audiotap/mvc_audiotap.c`) is prepended to the MPC app's
  `LD_PRELOAD` by the add-in loader. It hooks `snd_pcm_writei` and copies the engine's
  32-channel output buffer (rendered by `MpcJuceFilter::processBlock`) to a local TCP
  port; the app's new `MpcTapAudio` receiver pulls it over SSH (`nc`) and plays the
  chosen stereo pair (Out 1/2 .. Out 31/32) or a mix of all pairs through
  the existing desktop player / OBS / recorder. Settings > Audio has "MPC audio source"
  (Auto / direct tap / Link Audio / Remote Screen audio) and "MPC output pair".
- **Virtual MPC inputs (computer → MPC):** `mvc_audiotap.so` also listens on the MPC's
  `127.0.0.1:9106` for a 6-channel `MVI1` stream (L/R for inputs 3/4, 5/6, 7/8) and patches
  `MpcJuceFilter::processBlock`'s vtable slot to write those channels into the engine's
  32-channel IO buffer (channels 2..7); inputs 1/2 stay the hardware capture. A new
  `mvc_inputs.py` + Settings > Audio "MPC inputs (computer → MPC)" card offers three
  independent, enable/disable-able sources: Windows input device (waveIn) → Input 3/4,
  Desktop audio (WASAPI loopback) → Input 5/6, WAV file (looping) → Input 7/8, with
  live level readouts and "Record what is sent" (6-channel WAV). Sent over SSH `nc`
  `127.0.0.1 9106`.
- **Virtual ASIO driver ("MPC Virtual ASIO", x64):** `tools/virtual_asio/mpc_virtual_asio.dll`
  is an in-process COM ASIO driver that exposes the 32 engine output channels of the direct
  tap as 32 ASIO inputs (Out 1/2 .. Out 31/32, 44.1 kHz float32, 2 silent outputs). The app
  publishes every tap block into the shared-memory ring `Local\\MPCVC-Tap`
  (`TapSharedPublisher`; `MpcTapAudio.enable_asio_share()` keeps the tap running for it even
  when local playback is off); the driver is self-clocked on the tap stream (wall-clock
  fallback zero blocks when the tap is silent) and copies frames into the host's ASIO
  buffers. Settings > Audio has "Register ASIO driver" (copies the DLL to
  `%LOCALAPPDATA%\\MPC Virtual Controller`, writes HKCU entries and asks for admin once for
  the HKLM\\SOFTWARE\\ASIO entries that hosts like REAPER scan); `tools/virtual_asio/`
  also has `build_asio.cmd`, `register_asio.cmd`, `asio_tap_probe.cpp` (COM test host that
  records all 32 inputs to WAV) and `feed_test_tone.py` (synthetic tones without an MPC).
- **Adaptive add-in loader + reconnect watchdog:** the loader now writes
  `/data/mpc-addins/remote/mvc_launch.sh` (prepends the add-ins to the live
  `LD_PRELOAD` and execs the MPC launcher) instead of snapshotting the hakai preload
  list, so driver/preload changes are picked up at every MPC start; the app watches
  `/info` and SSH tunnel, re-runs the loader and reconnects by itself when the MPC app
  restarts after a driver/mode change.
- **Q-Link double-click reset:** double-click a side-panel Q-Link row to reset it
  (CC 72..87 to `mvcQlinks.lua`): measured factory knob positions for the built-in
  project/track targets (Track Level 0 dB, Track Velocity 100, Swing 50 %, Time
  Division 1/16, Time Correct, Metronome Level, ...) else the value the helper first
  saw for that target; the helper steps there with `Twist()` (the Lua API exposes no
  default value and `SetValue` units are inconsistent).

- **Interactive Q-Link side panel:** drag a Q-Link knob/row in the side panel (Current bank
  or All 16) up/down to twist that Q-Link. All 16 slots can be turned without switching the
  MPC's selected bank: the app sends CC 40..55 on channel 16 (value 64 + delta) through the
  add-in's MCP `send_midi` to `mvcQlinks.lua`, which calls
  `mpc.controlSurface.qlinks[i].Touch()` (CC 56..71 bracket the drag) + `.Twist(delta)`.
  Each twist prints `MVC_QLINK_ONE` with that Q-Link's real target/value/position, and the
  app moves the ring immediately while dragging using a per-Q-Link scale learned from those
  real positions, then reconciles with the helper state (Twist's position scale varies by
  target). The helper must be reinstalled/reloaded once (Settings > Q-Link panel > Install
  Q-Link helper on MPC; the new helper prints `MVC_QLINK_TWIST_READY base=40 touch=56
  count=16`).
- **Big screen:** right-click inside the Big screen window now closes it (the same gesture
  that opens it by right-clicking the remote screen).

## 1.1.0 - 2026-12-24

Desktop companion for Akai MPC One / One+ / MPC Live III / Akai Force / other MPC OS 3.x units
with a compatible button profile. Adds the optional Q-Link side panel and Project A/B crossfader
(MPC OS 3.11 Lua helper, draggable side card and on-screen A/B widget), the in-app Remote Screen
setting, a restart prompt when a setting needs a relaunch, and the Remote Screen ASIO audio crackle
fix. Verified on an MPC One+ (Gen1, MPC OS 3.11.0.12); ASIO output verified on a Focusrite Scarlett 2i2.

- Optional **Q-Link side panel** (Settings > Q-Link panel): Off, Current bank
  (4 Q-Links), or All 16 Q-Links as two columns of eight compact knobs (banks 1-2 left,
  3-4 right), drawn as a dark column on the black
  background beside the MPC panel (does not cover the virtual screen; the panel area
  narrows slightly while it is shown). The current-bank view uses the MPC Q-Link UI
  style: circular value gauges (red arc from GetPosition) with target and value under
  each ring; all-16 uses two columns of eight compact knobs (banks 1-2 left, 3-4 right). It reads live Q-Link target names, value
  strings and positions from MPC OS 3.11 through a small controller script
  (`mvcQlinks.lua`, installed to the MPC's Devices folder from Settings) and the
  existing SSH connection; the MPC's own Q-Link panel can stay closed. Needs
  **Unverified Controller Scripts** enabled; reload scripts (toggle that enhancement
  off/on) or restart the MPC after installing. The helper `.ini` now binds to the add-in's
  MIDI ports (`MPC Remote Out` / `MPC Remote In`).
- **Crossfader sync/polish:** the app remembers the last A/B value in `config.json`
  (`xfader_value`) and, whenever the MPC shows the Q-Link Edit > Crossfader page, reads the
  handle position from the screen frames to re-sync with changes made elsewhere. Long
  Q-Link target names in the 2-column all-16 view wrap instead of ellipsizing, and the
  helper installer checks the add-in MIDI ports and enhancement settings, reporting what is
  missing instead of failing silently.
- Optional **Project A/B crossfader in the side column** (Settings > Q-Link panel > Show
  Project A/B crossfader in side column, `xfader_panel` in `config.json`, default off):
  a draggable card in the Q-Link side column styled after the MPC's Project Crossfader
  screen (Crossfader 1: Side A/B header, A/B boxes with the leaning side filled light,
  black track, tall white handle, 0-127 value). Independently, when the MPC is on Q-Link
  Edit > Crossfader, the A/B widget on the virtual screen itself is always draggable in
  the app (the page is recognised from the screen frame and the drag is intercepted
  instead of sending touch). Both send MIDI CC 20 on channel 16 through the add-in's
  MCP `send_midi`; the helper calls `mpc.force.crossfader.Move(value / 127)` (normalised
  0.0-1.0), which works on the MPC One+ as well as other MPC OS 3.11 models. 0 = all A,
  127 = all B. A double-click on the crossfader (side card or on-screen widget) resets it
  to the middle (64). Verified live on an MPC One+ (0/32/64/96/127 moved the Project
  Crossfader linearly).
- **ASIO crackle fix for Remote Screen audio:** `asio_out.exe` now waits for a 40 ms prefill
  before starting ASIO and allows a 300 ms jitter buffer (was a 60 ms ring started immediately).
  Remote Screen audio arrives in ~10 ms blocks with jitter and an initial burst, which caused
  underruns/dropped frames (audible crackle) on ASIO; live tests on a Focusrite Scarlett 2i2
  now report `underruns=0 overruns=0`. The app's reported ASIO latency includes the prefill.
- **Restart prompt:** changing a setting that needs a relaunch (the screen source, or saving a new
  MPC address) now asks whether to restart MPC Virtual Controller now; Yes closes the app and
  relaunches it automatically without a one-launch `--screen` override.
- **Remote Screen as an in-app setting:** Settings > Live screen now has **Use MPC Remote Screen
  (official screen sharing)**, saved as `screen_source` in `config.json` (applies on the next
  launch; `--screen akai` still overrides for one launch). It uses Akai's official Remote Screen
  enhancement (MPC OS 3.10.1+, Enable Enhancements + Remote Screen + Share Audio) and needs no
  community firmware. The screen-sharing audio path feeds desktop playback/ASIO and
  recording as before.
- Force crossfader (absolute CC 32, channel 1): the Force panel's virtual fader also
  follows the physical Force crossfader from the add-in `/input` stream now, and
  sending it from the app falls back from `/set` to the older `/cc` route. MPC One /
  One+ has no physical crossfader or touch strip; the optional Project A/B crossfader
  above drives the MPC's Project Crossfader via Lua instead.

## 1.0.2 - 2026-12-23

Desktop companion for Akai MPC One / One+ / MPC Live III / Akai Force / other MPC OS 3.x units
with a compatible button profile. Adds the MPC Live III and Akai Force panels, Akai Remote Screen
(`--screen akai`) picture/touch/audio, MP4 recording, on-screen stream status messages, an
audio/video sync delay, the Link Audio worklet Defender false-positive fix, and Force MIDI map
updates. Tested on an MPC One+ (Gen1, MPC OS 3.11.0.12), MPC Live III and Akai Force (stock MPC
OS 3.10.1; Live III/Force lights, OLEDs and crossfader routes still need `mpc-addin-remote#12`).

- Credits for 1.0.2: **sd88me** for the Live III/Force panels, Remote Screen client and
  recording, and Live III/Force hardware verification; **sunskiefer (L'Cronx)** for the
  Akai Force MIDI map and Force follow-up ideas.
- Force: clicking the virtual data dial without turning now sends the Force data
  wheel touch note (`WHEEL-TOUCH`, Note 111 on channel 1, Akai's Keypad Enter),
  which was the only missing entry from sunskiefer's Force MIDI map. Docs now
  include the map's free MIDI numbers and related Force notes.
- The Web Audio playback worklet moved from a generated Blob inside `linkaudio.js`
  to a separate plain `linkaudio-worklet.js` loaded with `audioWorklet.addModule()`.
  This removes the script-from-string pattern that made Windows Defender flag
  `linkaudio.js` as `Trojan:Script/ObfusScript.A!ml` (a false positive) and block
  the build / quarantine the extracted file.
- New **Audio delay to match video (ms)** setting (`audio_delay_ms` in
  `config.json`, 0-2000 ms, default 0) in Settings > Audio. It delays desktop
  playback and Record's audio track so sound lines up with the picture; click
  trails follow the same total delay. With `--screen akai`, picture and audio
  already share the Remote Screen connection.
- The virtual touch screen now shows a message over the screen area when the
  picture is unavailable: connecting at start, switching Fast/Full stream, and
  `Screen stream closed` / `Screen stream unavailable` / `Remote Screen
  disconnected` (with the error and `Retrying...`) when the feed closes or fails;
  the message clears as soon as a frame arrives.
- `--screen akai` (MPC OS 3.10.1+ Remote Screen): picture, touch and audio from the
  MPC's own screen sharing instead of the add-in stream and Link Audio. Works with
  any panel; the password is asked at launch and saved only if opted in (plain text
  in `config.json`). Audio uses the existing desktop/waveOut/ASIO/OBS paths.
- Toolbar `Record`: writes an MP4 of the app window with the current audio to
  `Videos\MPC Virtual Controller\` (needs ffmpeg on PATH); stop/save runs in the
  background and closing the app while recording finishes the file first.
- `--screen akai` hides the add-in-only Fast screen option, keeps `Big screen`
  available, and its audio queue uses the same 256-record cap as Link Audio.
- `--direct` is now per-launch only (never saved to `config.json`), and in direct
  mode the link indicator follows real reachability: failed requests turn it red,
  and a background `/info` probe restores it when the add-in answers again.
- The toolbar `Expand` button is hidden on the MPC Live III and Akai Force panels
  (only the MPC One panel has a wide layout), and a previously saved `wide` layout
  no longer changes the window size for those models.
- MPC Live III and Akai Force panels (`--model live3|force`), device profiles/light
  maps, hardware input on the click trail, add-in `/leds` `/oleds` `/set` `/input`
  routes, profile-upload prompt and optional `--direct` connection (PR #3).
- Toolbar: `Expand` now reads `Expand: Off` / `Expand: On` and stays lit while the
  expanded layout is active. The `Big screen` button is hidden while Fast screen is
  enabled (the 640x400 stream gives it no extra detail).
- Audio latency fix: the Link Audio player now trims stale queued records when the
  backlog exceeds ~60 ms (keeping ~15 ms), and the subscriber queue is capped at
  256 records instead of 1500 (~4 s), so bursts/reconnects can no longer leave
  playback seconds behind the MPC.
- Link Audio SSH fallback now auto-reconnects when the SSH relay or the MPC-side
  receiver exits (network drop, MPC restart): it relaunches with backoff and shows
  `audio: reconnecting (MPC relay)` until samples flow again. Dead local helpers
  are restarted too, and old relay pipes are cleaned up.
- Settings -> Audio now has an **Output device** picker: Windows waveOut devices
  (`waveOut: ...`, `audio_device` in config.json; default follows Windows, a
  disconnected device falls back to the default) and installed ASIO drivers
  (`ASIO: ...`) through the bundled `asio_out.exe` helper (stereo on the first
  two output channels). ASIO errors appear in the Audio card and status bar.
- Tests for live screen-stream mode switching/reconnect, Link Audio relay
  auto-reconnect and waveOut/ASIO device selection.

## 1.0.1 - 2026-12-19

Desktop companion for Akai MPC One / MPC One+ / other MPC OS 3.x units with a
compatible button profile. Tested on an MPC One+ (Gen1, MPC OS 3.11.0.12) with
the free **mpc-addin-remote** add-in (127.0.0.1:6720) and root SSH.

### Added

- **OBS output:** `OBS` toolbar button starts a local browser-source page at
  `http://localhost:6721/obs` (full controller view or `?view=screen` clean
  1280x800 screen) with the click trail when enabled.
- **Desktop / OBS audio:** plays the MPC Main Link Audio stream on the Windows
  default output and in OBS via Web Audio. Bundles `linkaudio-rx`; when LAN
  multicast cannot reach the PC (NAT), it automatically uploads/run an armv7
  receiver over SSH and relays PCM back (`audio: playing (MPC relay)`).
- **Click trail for demos/OBS:** layered computer-touch, human-input and
  MPC-direct (live USB-MIDI) markers; large ring collapsing inward (~0.6 s);
  optional alignment to the desktop audio buffering; customizable colours and a
  colorblind palette.
- **Macros:** record in-app button/pad/Q-Link/dial/screen actions with pauses,
  then edit, reorder, add waits, play once or loop. Saved in `macros.json`.
- **Fast live screen (Settings > Live screen):** half-resolution 640x400
  stream (up to 30 fps requested) for lower latency and less data than full
  1280x800 (8 fps).
- Diagnostics now reports the add-in screen stream cap when `/info` exposes
  `max_fps`, and warns when it is below 30.

### Changed / Improved

- **Pad LEDs:** incremental 60 Hz updates, 45 ms minimum flash visibility and
  preserved dim/bright LED levels (dim pads stay visibly dimmer than flashes).
- **UI:** responsive wrapping toolbar, redesigned card-based dialogs with
  rounded controls and dark scrollbars, dialogs centred in the work area, and
  Expand/Contract naming.
- **Loader:** puts the remote add-in first in `LD_PRELOAD` and excludes the
  problematic `hakai_driver.so`.
- **Discovery / loading:** first-run MPC network discovery and automatic add-in
  loading on new firmware (asks before restarting the MPC when it might drop
  unsaved work).
- **OBS static screen:** resends the last frame so browsers display an unchanged
  screen.

### Fast screen note

`Settings > Live screen > Fast screen` asks for 30 fps at 640x400, but the
add-in clamps stream requests to its `max_fps` setting. The add-in default is
**10 fps**, so Fast screen only exceeds 10 fps after raising the cap on the MPC:

```sh
ssh root@<mpc-ip>
cd /data/mpc-addins/remote
cp -p mpc_remote_addin.conf mpc_remote_addin.conf.bak
sed -i 's/^max_fps=.*/max_fps=30/' mpc_remote_addin.conf
```

Then restart the MPC so the add-in reloads the file (updating/reinstalling the
add-in can reset it to 10). The app cannot change this file itself. Full
1280x800 remains limited to about 8-9 fps regardless of the cap.

### Requirements

- Windows 10/11 x64.
- Root SSH access to the MPC and the free **mpc-addin-remote** add-in running
  on `127.0.0.1:6720`.
- Full-resolution screen streaming needs Pillow (bundled in the standalone exe).

MIT-licensed source; not affiliated with or endorsed by Akai Professional /
inMusic. See `README.md`, `LICENSE` and `THIRD_PARTY.txt`.
