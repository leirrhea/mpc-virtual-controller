# MPC Virtual Controller

[![Latest release](https://img.shields.io/github/v/release/leirrhea/mpc-virtual-controller?label=release&color=FF7A1A&style=for-the-badge&sort=semver)](https://github.com/leirrhea/mpc-virtual-controller/releases/latest)
[![Platforms](https://img.shields.io/badge/Windows%20x64%20%C2%B7%20MPC%20One%20%2F%20One%2B%20%C2%B7%20MPC%20OS%203.x-2C2C32?style=for-the-badge)](#requirements)
[![CI](https://img.shields.io/github/actions/workflow/status/leirrhea/mpc-virtual-controller/ci.yml?branch=main&label=tests&style=for-the-badge)](https://github.com/leirrhea/mpc-virtual-controller/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2C2C32?style=for-the-badge)](LICENSE)

[**⬇&nbsp;Download**](https://github.com/leirrhea/mpc-virtual-controller/releases/latest) &nbsp;·&nbsp;
[**📖&nbsp;User manual**](docs/USER_MANUAL.md) &nbsp;·&nbsp;
[**🖼&nbsp;Screenshots**](#screenshots) &nbsp;·&nbsp;
[**🎬&nbsp;Teaser**](media/teaser.mp4) &nbsp;·&nbsp;
[**🧪&nbsp;Tests**](#tests) &nbsp;·&nbsp;
[**☕&nbsp;Support**](https://buymeacoffee.com/leirrhea)

A Windows desktop remote for Akai MPC One / MPC One+ (and other MPC OS 3.x units
using a compatible button profile): it embeds the MPC's live touchscreen, lets you
click the hardware buttons and drag the Q-Link knobs / data dial, and mirrors pads
and LEDs, while the MPC keeps running standalone.

Unofficial companion tool; not affiliated with or endorsed by Akai Professional /
inMusic.

Current release: **1.2.0** ([v1.2.0](https://github.com/leirrhea/mpc-virtual-controller/releases/tag/v1.2.0)). See [CHANGELOG.md](CHANGELOG.md) for what changed.

**New here?** See the [User Manual](docs/USER_MANUAL.md) for setup, every Settings option, audio routing (USB / Wi-Fi / Link Audio / none) and troubleshooting.

## Screenshots

Real app screenshots from v1.1.0 and v1.0.0 (MPC One+ live screen embedded in the app):

![MPC Virtual Controller - Q-Link side panel and Project A/B crossfader card](screenshots/controller-qlinks.png)

![MPC Virtual Controller - Q-Link Edit Crossfader 1 page moved by MIDI CC](screenshots/controller-crossfader.png)

Collapsed (square) layout with the Q-Link side panel and Project A/B crossfader card:

![MPC Virtual Controller - collapsed layout with Q-Link side panel and Project A/B crossfader card](screenshots/controller-qlinks-square.png)

![MPC Virtual Controller - collapsed layout on the Q-Link Edit Crossfader 1 page](screenshots/controller-crossfader-square.png)

![MPC Virtual Controller - wide Expander layout](screenshots/controller-wide.png)

![MPC Virtual Controller - square hardware panel layout](screenshots/controller-square.png)

![MPC Virtual Controller - blue Gen2 skin](screenshots/controller-wide-blue.png)

## Teaser

[![MPC Virtual Controller teaser - silent animated preview; click for the 30 s MP4 with sound](media/teaser.gif)](media/teaser.mp4)

[Watch the teaser with sound (MP4, 30 s)](media/teaser.mp4) | [Poster](screenshots/teaser-poster.png) | [Sources & licences](media/SOURCES.md)

## Features

- Live 1280x800 MPC screen stream embedded in the window, click/drag = touch.
  `Big screen` opens the live screen inside the app as a panel (fitted to 16:10);
  right-clicking the remote screen opens it too, and right-clicking inside the Big screen
  (or `← Back` / Esc) returns to the main screen. `Full screen`/F11 toggles fullscreen
  (Esc exits). The app window is frameless with in-app title-bar controls (minimise,
  maximise/restore, close), drag-to-move and resize grips on all edges/corners.
- **Everything inside one window:** Settings, Mixer, Big screen, All buttons, Q-Link modes,
  Macros, Favorites, OBS output, Diagnostics and Record open as in-app panels below the
  always-visible toolbar, one at a time, with a `← Back` header; confirmations, errors, the
  macro step editor, the colour picker and the file/folder pickers are in-app modal cards
  (no native OS dialogs or popup windows).
- Measured MPC One+ panel layout: screen, 4x4 pads, Q-Link knob column, Q-LINK
  button + 4 bank LEDs, pad-bank A/B/C/D (+ E/F/G/H), left column (FULL LEVEL ..
  NOTE REPEAT), MAIN/BROWSE/TRACK MIX/TRACK MUTE/NEXT SEQ, MENU/SHIFT, TAP TEMPO
  with UNDO/REDO below it, data dial + -/+ caps, STEP SEQ..PROGRAM EDIT and the
  transport row (REC..PLAY START). 5 panel skins and a widescreen **Expander**
  layout (big centre screen, controls on both sides).
- Q-Link knobs (drag up/down): each drag holds the matching Q-Link touch note
  while turning (the MPC ignores plain encoder CCs without touch); rotating knurl
  ridges + marker tick and a status-bar step count show the infinite encoder
  turning. Data dial likewise (click without drag = wheel press).
- Button LEDs: the MPC's LED CCs (channel 0, CC = button note) are mirrored as
  glossy lit caps with a glow; values: 0 off, 1 first colour dim, 2 second colour
  dim, 3 first colour full (white), 4 second colour full (red); pad-bank A/B/C/D
  show red with the active bank brighter.
- **Standalone MPC USB ASIO driver (no controller app / stream needed):**
  `tools/usb_asio/mpc_usb_asio.dll` is a self-contained 64-bit ASIO driver ("MPC USB ASIO")
  that opens the MPC USB audio add-in's two 16-channel capture endpoints and 6-channel
  playback endpoint directly through WASAPI: 32 ASIO inputs (Out 1/2..31/32) and 6 ASIO
  outputs into MPC inputs 3/4, 5/6, 7/8. `tools/usb_audio/` packages the 32-channel
  `libmpc_usb32.so` add-in (MIT fork of jacob-sabella/mpc-addin-usb-audio) with
  `install_usb_audio.ps1` / `uninstall_usb_audio.ps1` (persistent systemd drop-in under
  `/etc` or its writable overlay upper layer), and `tools/usb_asio/register_usb_asio.cmd`
  registers the driver. A ready-to-copy package (Windows driver + MPC add-in) is built as
  `MPC-USB-ASIO-Driver` in the workspace; use it in any 64-bit ASIO DAW without
  running this app or an SSH stream.
- **Virtual MPC inputs (computer → MPC):** Settings > Audio > "MPC inputs" sends three
  independently enable-able sources into MPC Input 3/4 (Windows input device), Input 5/6
  (Desktop audio, WASAPI loopback of the Windows default playback device) and Input 7/8
  (WAV file, looping) over the MPC-side `mvc_audiotap.so` (6-channel stream on port 9106,
  written into the engine's input buffer; Inputs 1/2 stay the hardware capture), with
  the wire format frame-interleaved `L34,R34,L56,R56,L78,R78` (set the MPC audio track's
  AUDIO IN to match: Input 5/6 for Desktop audio, Input 3/4 for the Windows device, Input
  7/8 for the WAV file), with
  live level readouts and "Record what is sent". In USB audio mode the same three
  sources go over the 32-channel USB audio add-in's 6-channel `MPC USB Audio` playback
  endpoint into MPC inputs 3/4, 5/6, 7/8 (no Wi-Fi/SSH stream needed; inputs 1/2 stay the
  hardware capture; a standard 2-channel gadget still only sends desktop audio to inputs
  1/2). The source queues keep only the newest
  40-90 ms (WASAPI: at most 4 packets, ~100 ms client buffer; waveIn: newest 2 buffers), so
  a stall can never leave a permanent seconds-long delay: measured desktop loopback -> MPC
  input (tap) lag is ~0.5 s with a click-pattern test (it was 2.6-5.4 s when the queues
  could hold 4-9 s and never drained). Mixing the app's own MPC playback (the tap audio the
  app plays through an ASIO output) into the desktop input is **off by default**: that would
  send the MPC's own output back into its inputs as a delayed feedback tail (audio kept
  replaying after pausing the desktop source). Set `"input_playback_bridge": true` in
  `config.json` if you need that bridge (WASAPI loopback cannot hear ASIO; other apps' ASIO
  output still bypasses loopback).
- **Optional clickable Shift buttons:** each red Shift function is a compact single-line
  button directly under its panel button (panel label font/size, width fitted to the label,
  never wrapped or overlapping; tinted to the active skin - every skin has its own readable
  cap/rim/text palette, colorblind uses amber/black without red/green reliance); one click
  sends Shift + that button (no need to hold SHIFT first). Settings > Panel buttons &
  Favorites toggles it (on by default).
- **Favorites (presets, collapsible):** quick-action tiles in the side column, grouped into
  presets. New users start with no favorites; add any button / Shift function in the
  Favorites editor (toolbar or Settings), or right-click a Shift button on the panel.
  Click a tile to run it, right-click to remove it; click the FAVORITES header to
  collapse/expand the card, and use the left/right arrows to switch presets when more than
  one exists (presets and the active one are saved in favorites.json). The editor manages
  presets (New/Rename/Delete), adds the recommended set, removes, reorders and runs actions.
- **All buttons search:** the All buttons window filters buttons by name/label.
- Pads: live pad RGB colours from the MPC pad-colour SysEx, preserving the MPC's
  dim/bright LED levels so dim pads stay visibly dimmer than bright note flashes
  (see *Pad LED updates* below).
- Q-Link bank LEDs follow hardware Q-LINK presses (usbmon) and the plugin page's
  orange Q-Link highlight.
- **Optional Q-Link panel + Project A/B crossfader:** Settings > Q-Link panel can show
  the current bank's 4 Q-Links or all 16 Q-Links as two columns of eight compact knobs in a
  dark column on
  the black background beside the MPC panel (not over the virtual screen), drawn from
  live MPC OS 3.11 Q-Link state (via a small controller script installed from
  Settings), so the MPC's own Q-Link panel can stay closed. The optional **Show Project
  A/B crossfader in side column** checkbox adds a draggable A/B crossfader card to that
  column styled after the MPC's Project Crossfader screen. The A/B widget on the MPC's
  Q-Link Edit > Crossfader page is also draggable in the virtual screen. Both send MIDI
  CC 20 on channel 16 through the add-in's MCP `send_midi` to the helper, which calls
  `mpc.force.crossfader.Move(value / 127)`; a double-click on the crossfader resets it to
  the middle (64). The side-panel Q-Link knobs can be dragged up/down to twist that Q-Link in
  both Current bank and All 16 views; CC 40..55 on channel 16 drive
  `mpc.controlSurface.qlinks[i].Touch()` + `.Twist(delta)` in `mvcQlinks.lua`, so any of the 16
  slots can be turned without switching the MPC's bank (reinstall/reload the helper once after
  updating). The same Project Crossfader control is also available as a standalone
  generator/script for any MIDI controller (no add-in needed):
  https://github.com/leirrhea/mpc-crossfader. See [docs/QLINK_PANEL.md](docs/QLINK_PANEL.md).
- **First-run MPC discovery:** the first-run dialog scans the local /24 network(s)
  for MPCs (SSH open, root key login works, MPC app present) and lists what it finds;
  you can still type an address by hand.
- **Auto-loads the add-in on new firmware:** if MPC Remote is installed but not loaded
  after a power-on, the app loads it through a temporary `/run` service drop-in and
  restarts the MPC app. It does this automatically only when the MPC app has just
  started (< 240 s); otherwise it asks first, because restarting drops unsaved work.
- **HAKAI runtime:** the loader detects HAKAI's preload drop-in and builds a HAKAI-safe one: `mpc_remote_addin.so` first, HAKAI libs after, and **`hakai_driver.so` excluded** (that driver intercepts the Private button port and breaks MPC One+ hardware buttons; observed 2026-12-18).
- **OBS output:** the `OBS` toolbar button starts a local browser-source page
  (picture, plus MPC audio when Link Audio is available):
  - `http://localhost:6721/obs` — full controller view (panel buttons, pads/LEDs,
    live screen and the click trail when enabled);
  - `http://localhost:6721/obs?view=screen` — clean 1280×800 MPC screen only.
  If port 6721 is busy the dialog shows the next free port. `--obs` opens the same
  dialog/server at launch.
  **Desktop audio:** the app also plays the MPC Main Link Audio stream through the
  selected PC output (enabled by default; toggle in Settings -> Audio, saved as
  `audio` in config.json). The Audio card also has an **Output device** dropdown
  listing the Windows default output, Windows waveOut outputs (`waveOut: ...`) and
  installed ASIO drivers (`ASIO: ...`). It defaults to the Windows default output;
  the choice is saved as `audio_device` in config.json (a missing/disconnected
  waveOut device falls back to the default). ASIO output uses the bundled
  `asio_out.exe` helper and plays the stereo stream on the first two output
  channels of the selected driver; ASIO setup errors appear in the Audio card and
  the status bar. The **MPC audio source** dropdown also offers **USB audio (MPC USB Audio
  capture)** (`"audio_source": "usb"`), which plays MPC Out 1/2 from the MPC USB Audio
  capture device instead of the SSH tap or Link Audio (with the 32-channel USB audio add-in
  two capture endpoints exist, `MPC USB Audio` + `MPC USB Audio 2`; the app merges them
  into all 32 engine output channels for the MPC Virtual ASIO ring and the Mixer's USB
  meters), and Settings > MPC inputs has
  **Send MPC inputs over USB (MPC USB Audio → MPC inputs 3/4, 5/6, 7/8)**
  (`"input_usb_device": "MPC USB Audio"`, no Wi-Fi/SSH audio; the Windows default output
  stays the normal speakers; with a standard 2-channel gadget only desktop audio goes to
  inputs 1/2). A USB capture watchdog recovers stalls automatically: if capture frames stop
  for >3 s it reopens the WASAPI capture streams, and if they still do not flow it rebinds
  the MPC's USB audio gadget over SSH (Windows re-enumerates the device; the status bar
  shows `audio: reopening USB capture` / `audio: resetting MPC USB audio`). The bottom
  status bar shows `audio: playing`, `audio: no Link Audio peers`, or `audio: device error`.
  **Sound in OBS/browser:** the `/obs` page plays the same stream through Web Audio.
  On the MPC enable **MPC LINK AUDIO**; the app bundles the separate GPL
  `linkaudio-rx` receiver and auto-selects the `MPC Main` channel. For OBS tick
  **Control audio via OBS** in the Browser source. On first use allow
  `linkaudio-rx` through Windows Firewall on Private networks. Link Audio uses LAN
  multicast, so a PC on the same LAN normally uses the local receiver. If no peer
  appears within about 5 s while MPC LINK AUDIO is running on an armv7 MPC, the app
  falls back automatically: it uploads its bundled armv7 receiver to `/tmp` over
  SSH and streams the PCM back over that SSH connection. The status bar then shows
  `audio: playing (MPC relay)`. This makes desktop sound work on NAT-isolated VMs
  where LAN multicast cannot reach the PC. Wait a few seconds after launch for the
  fallback to connect before playing. If the SSH relay or its MPC-side receiver
  exits (network drop, MPC restart), the app automatically relaunches it with a
  short backoff and resumes playback; the status bar shows
  `audio: reconnecting (MPC relay)` while it reconnects. A backlog guard trims
  stale queued audio above ~60 ms down to ~15 ms, so a network burst or reconnect
  cannot leave playback seconds behind the MPC.
- **Pad LED updates:** the live USB monitor updates only the pad tiles whose colour
  changed, coalesces disk state writes, and the UI poll runs at ~60 Hz, so pad flashes
  during fast note playback track the MPC instead of rebuilding all 16 pads per event.
  Each transient pad flash is held visible for at least 45 ms even when the MPC's on/off
  USB updates arrive together or in one SSH burst. Pad colours also preserve LED
  brightness now: instead of normalising every state to full brightness (which made a
  dim pad and its note flash look identical), the display scales relative to the
  brightest channel seen so dim rests and bright flashes stay visibly different.
- **Macros:** the `Macros` toolbar button opens the macro editor. `Record` captures
  actions made in the app window (buttons/pads, latched holds, Q-Link turns, data dial
  and screen touches) with their pauses; `Stop recording` saves the sequence to
  `macros.json`. Macros can be renamed, copied or deleted, their steps removed, moved
  up/down, edited (delay, button/knob name, hold/steps/delta/coordinates) or extended
  with `Add wait`; `Play` runs them once or with `Loop` until `Stop`. Quick consecutive
  Q-Link/dial turns are merged into single steps. Playback sends the same control API
  calls as the panel, including Q-Link touch down/up around turns.
- **Click trail for demos/OBS:** Settings → *Click trail* adds an `Enable trail`
  switch with three independent layers: **Computer touch trail** (MPC touchscreen
  clicks/drags, cyan), **Human touch trail** (buttons, pads, knobs and data dial
  clicked in the app, amber), and **MPC direct touch trail** (real hardware buttons,
  pads, knobs and data dial used on the MPC, green, read live from the control
  surface's USB-MIDI bulk IN stream by `usbmon_reader`, with the add-in's
  `button_listen` as a fallback). The USB tap draws the hardware marker within
  tens of milliseconds, instead of waiting for the add-in's 1 s listen batch. Every mark
  starts as a large ring that collapses inward to a small dot and disappears over ~0.6 s,
  so repeated presses in the same spot are clearly visible again. **Align trails with
  audio output** (on by default in Settings; `trail_sync` in config.json) delays each
  mark by the current desktop audio buffering (including the A/V audio delay below) so
  it appears with the sound; turn it off for zero-delay visual marks. Trails are visible both in the app window and in the OBS
  full-controller view. The hardware layer only covers
  the control surface; direct touches on the MPC's own touchscreen are not reported
  by the add-in. Each trail colour is customizable in Settings (swatch + Colour...) and saved in
  `config.json`; a one-click **Colorblind palette** sets blue / amber / white.
  The app cannot tell a human mouse click from an automated click at
  OS level; the screen/panel split is by zone.
- Responsive toolbar: on windows narrower than ~1050 px the toolbar buttons wrap
  onto a second row so OBS, Full screen, Expand/Contract (MPC One only), Big screen, All buttons,
  Q-Link modes, Settings and Diagnostics all stay visible.
- **Fast live screen (Settings > Live screen):** off by default, streams 1280x800
  at 8 fps. Ticking *Fast screen (640x400, lower latency)* switches immediately to
  the addin's half-resolution stream and requests 30 fps. The addin clamps requests
  to its own `max_fps` (default 10; set `max_fps=30` in `mpc_remote_addin.conf` and
  restart MPC to unlock the extra rate; the MPC sustains about 30 fps at 640x400,
  while full 1280x800 tops out around 8-9 fps regardless). On a test MPC One+,
  screen-change latency in the app was ~0.3 s in Fast 30 fps mode versus ~0.7 s at
  full resolution. Saved as `screen_fast` in config.json. A **Screen fps cap** field in the
  same card (saved as `screen_fps`, 0 = mode default 30/8, 1–60; applied on Save) caps the
  fps requested from the add-in — `12` cuts MPC CPU load while its UI animates. Diagnostics shows the
  add-in's effective cap when its `/info` reports `max_fps` and warns when it is
  below 30. See [Raising the add-in stream cap](#raising-the-add-in-stream-cap) for
  the one-time MPC config edit and what happens after an add-in update.
- **Redesigned panels:** Settings, OBS output, Diagnostics, the MPC address chooser,
  All buttons and Q-Link modes share card sections, rounded buttons with hover/pressed
  states, custom checkboxes and dark scrollbars. Settings scrolls when needed. They open
  inside the main window (toolbar stays visible, `← Back` header, Esc backs out) and fit
  the current window size.
- Settings (host address, skin, click trail options), Diagnostics (health report,
  button capture, profile upload), full button list and Q-Link modes windows.
- Standalone Windows exe (bundles Python/Tkinter/Pillow); no console window.

## Raising the add-in stream cap

`max_fps` is an **mpc-addin-remote** setting on the MPC, not an app setting. Its
default is 10 fps; Fast screen asks for 30 fps but the add-in clamps the request
to `max_fps` and reads the file only when it starts. To raise it (once per
install; an add-in update/reinstall can reset it):

```sh
ssh root@<mpc-ip>
cd /data/mpc-addins/remote             # add-in folder used by the standard install
cp -p mpc_remote_addin.conf mpc_remote_addin.conf.bak
sed -i 's/^max_fps=.*/max_fps=30/' mpc_remote_addin.conf
```

Then restart the MPC (power-cycle it, or restart the MPC app) so the add-in
reloads the file. `max_fps` accepts 1-60; 30 is the practical setting for
640x400 because the MPC's PNG stream tops out around 30 fps. Full 1280x800
stays around 8-9 fps whatever the cap. The app cannot change this file itself.
Diagnostics shows the add-in's effective cap when `/info` reports `max_fps` and
warns if it is below 30; older add-ins that do not report the field are shown as
unknown/default (10 fps).

## MPC Live III and Force

`--model live3` and `--model force` show those panels instead of the MPC One, with their own button
profiles, lights and (Force) Q-Link displays and crossfader. `--direct` connects to the addin over the
network without an SSH tunnel for that launch only (plain HTTP, never saved in `config.json`; trusted
networks only). The link dot then tracks real reachability through background `/info` probes. Lights,
displays, the crossfader and the touch strip need mpc-addin-remote with the routes from
jacob-sabella/mpc-addin-remote#12. See [docs/LIVE3_FORCE.md](docs/LIVE3_FORCE.md).

## MPC screen sharing and recording

**Settings > Live screen > Use MPC Remote Screen** (or `--screen akai`) takes the picture, touch and
audio from the MPC's own official screen sharing (MPC OS 3.10.1+, Preferences > Enhancements > Remote
Screen and Share Audio; no community firmware needed): a direct, unencrypted TCP connection to port 7447,
outside the SSH tunnel; saving its password is opt-in (plain text in `config.json`). Works with any panel
(MPC One, Live III, Force). The toolbar's **Record** button opens an in-app **Record** panel: pick the
output folder (saved as `record_dir`), start/stop the MP4 recording of the window (needs ffmpeg) and see
the elapsed time and output path. Verified on an MPC One+ (MPC OS 3.11.0.12): screen, lossless audio, touch and
MP4 recording. Picture and audio come over the same Remote Screen connection; for the add-in stream
and Link Audio (or when a recording is still out of sync) use **Audio delay to match video (ms)** in
Settings > Audio (`audio_delay_ms`), which delays desktop playback and the recorded audio track.
The **Auto** button beside it measures the live pipeline instead of guessing: add-in `/info`
(capture/encode ms and RTT), timed `/screen` fetches, half a stream frame interval and the app's
own decode/render give the video latency; the desktop player's output buffer plus one network leg
gives the audio latency; the difference is filled in and saved at once (the note shows the
breakdown). Remote Screen carries picture and audio over one connection, so Auto explains that
0 ms is right there.
See [docs/REMOTE_SCREEN.md](docs/REMOTE_SCREEN.md).

## Requirements

- Windows 10/11 x64 (with built-in OpenSSH `ssh.exe` / `scp.exe` in PATH).
- Optional ASIO output: a 64-bit Windows ASIO driver installed and its hardware
  connected (no driver is bundled; waveOut works without it).
- An MPC running MPC OS 3.x with SSH access (root; passwordless key auth
  recommended) and the free **mpc-addin-remote** add-in installed and running on
  `127.0.0.1:6720`:
  https://github.com/jacob-sabella/mpc-addin-remote
  (listed in the Open MPC add-in catalog / installer).
- The app uploads a small armv7 helper (`usbmon_reader`) to
  `/data/mpc-addins/remote/usbmon_reader` on first connect and starts a background
  collector daemon (`usbmon_reader --daemon /tmp/mpc_ctrl_state`, about 1.2 MB RAM,
  ~0% CPU) that caches button-LED and pad-colour states between sessions. It stays
  until the MPC reboots. The helper reads the Linux usbmon binary API
  (`/dev/usbmon1`); the debugfs text API truncates URBs and loses pad-colour SysEx.
- The remote works with the MPC in normal standalone mode; no MPC desktop
  software or controller mode is needed.

## Run

1. Download the release zip/exe (or build from source below).
2. Double-click `MPC Virtual Controller.exe`.
3. On first run the dialog scans your network for MPCs; pick one or type the MPC
   address (IP or hostname). It is stored in `config.json` next to the exe and reused.
   Command line: `MPC Virtual Controller.exe --host <mpc-ip> [--user root] [--obs]`;
   `--version` prints the version; `MPC_HOST` / `MPC_SSH_USER` env vars also work.
4. Toolbar: `Settings` (MPC address, audio, Q-Link panel, panel skins), `Diagnostics`,
   `Q-Link modes`, `Mixer` (16-strip stereo mixer for the direct-tap MPC output pairs
   Out 1/2..31/32: fader, balance, mute/solo, master), `Macros`, `All buttons`,
   `Big screen` (hidden while Fast screen is enabled), `Expand: Off` / `Expand: On`
   (lit when the wide layout is active; hidden on the MPC Live III and Force panels,
   which have a single size), `Full screen`, `OBS`, `Record`. Panels open inside the
   main window; `← Back` (or Esc) returns to the main screen.

State files created next to the exe (delete to reset): `config.json`,
`qlink_bank.txt`, `pad_colors.json`, `button_leds.json`, `macros.json`, `captures/`.

## Build from source

Needs Python 3.11+ with Tkinter and Pillow (`pip install -r requirements.txt`),
and PyInstaller for the exe (`pip install pyinstaller`).

```powershell
python mpc_virtual_controller.py --host <mpc-ip>   # run from source
build_exe.cmd                                      # builds release\dist\MPC Virtual Controller.exe
```

`usbmon_reader` is the prebuilt armv7 helper; rebuild it with Zig on PATH:

```powershell
zig cc -target arm-linux-gnueabihf.2.31 -O2 -o usbmon_reader usbmon_reader.c
```

On Windows run `build_usbmon_reader.cmd`; see the header of `usbmon_reader.c` for details.

## Tests

Automated tests run offline (no MPC or display required):

```powershell
python -m unittest discover -s tests -v
```

Covers the usbmon binary/hex USB-MIDI parser (multi-pad 64-byte URBs, split SysEx,
bank LEDs, button LED CCs), pad-brightness scaling, LED colour mapping, the button
profile map, both layout geometries, the cached state loader and config round-trip,
plus the new MPC discovery, add-in loader, OBS HTTP output helpers and hardware
button-listener parsing, USB hardware-control decoding, Link Audio channel selection, wave-stream parsing, desktop audio player lifecycle, trail animation/alignment, incremental pad updates, macro recording/editing/playback, pad brightness scaling, fast-screen mode, screen-cap Diagnostics warning, live screen-loop mode switching/reconnect, Link Audio relay auto-reconnect, waveOut/ASIO device selection, expander button state/visibility and Fast-screen toolbar visibility, audio backlog trimming, Live III/Force
device layouts/profiles/light maps, direct-mode connection liveness, Remote Screen screen sharing/audio and MP4 recording, the on-screen stream status notices, the audio/video sync delay, the Force data-wheel touch mapping, and the virtual Q-Link panel + A/B crossfader card / on-screen widget detection/mapping/CC bridge, double-click reset, crossfader screen read-back, the saved Remote Screen source preference, the restart-relaunch helper, the Big screen right-click close, and the side-panel Q-Link twist hit-test/CC send/per-slot state updates, the USB audio source / MPC inputs USB / screen fps cap / Virtual ASIO feed settings, the USB capture bridge / tap feed toggles, the in-app file-browser helpers, the no-native-dialogs guard and the USB capture watchdog (stall detection, capture reopen, MPC USB gadget reset, cooldown/backoff). 176 tests, all passing. The armv7 `usbmon_reader` helper was additionally tested on
the MPC One+ against live usbmon traffic; the add-in check returned `running` on
the MPC, the OBS output stream was fetched live, and discovery was verified with a
mock network (the build VM is behind NAT, not on the MPC's LAN).

## Related projects

- **[MPC TOOLS](https://github.com/PotentialBreakfast/mpc-tools)** by PotentialBreakfast
  (MIT): a broader second-screen dashboard for the MPC (Remote tab, OBS output, Link
  Audio monitor, file browser, PC folders, Save last 60 s, plugin manager, drum
  sorting). MPC Virtual Controller deliberately stays focused on being a full virtual
  MPC panel. The first-run network scan and the temporary add-in loader are adapted
  from MPC TOOLS; many thanks.
- **[mpc-addin-remote](https://github.com/jacob-sabella/mpc-addin-remote)** by
  Jacob Sabella (MIT): the on-device add-in that provides the HTTP control API, screen
  stream and hardware button presses this app drives. Both projects build on it.

## Credits

- **mpc-addin-remote** by jacob-sabella (MIT): the on-device add-in providing the
  HTTP control API and live screen stream this app drives. Not bundled here.
- **MPC TOOLS** by PotentialBreakfast (MIT): its `addins.go` and network discovery
  approach inspired/are adapted for the add-in auto-loader and MPC scan here.
- **inmusic-software/mpc-sdk** controller-mode MIDI docs/maps: used to build
  `buttons.conf` (MPC One+ button notes and LED CC numbers; see `buttons.conf`).
- Linux **usbmon** binary API for pad-colour/LED state reading.
- **linkaudio-rx** (separate GPL-2.0-or-later helper, source in `third_party/linkaudio/`) and **linkaudio.js** / **linkaudio-worklet.js** adapted from MPC TOOLS (MIT): Link Audio receiver / Web Audio playback.
- **asio_out** (separate GPL-3.0-or-later helper, source in `third_party/asio/`): ASIO output host built on the public Steinberg ASIO host API; no ASIO drivers are bundled.
- Python, Tcl/Tk, Pillow (bundled in the exe) and PyInstaller (build tool).
- **sd88me**: MPC Live III and Akai Force panels (PR #3), Remote Screen screen-sharing/touch/audio
  client and MP4 recording (PR #4), and hardware verification on Live III and Force.
- **sunskiefer (L'Cronx)**: Akai Force MIDI map (channels, notes and CCs), used for the Force
  data-wheel touch mapping (`WHEEL-TOUCH`, Note 111) and the free-MIDI notes in
  `docs/LIVE3_FORCE.md`; source of the Force follow-up ideas recorded in `TODO.md` (PR #2).
- App code, panel design, protocol work and the usbmon helper: **Leirrhea / Diogo Leiria**.

See `THIRD_PARTY.txt` and `LICENSE` (MIT).

## Known limitations

- Tested on an MPC One+ (Gen1, 4 Q-Link knobs, MPC OS 3.11.0.12). Other MPC
  models need their own `buttons.conf` profile (from the MPC SDK control map).
- Requires root SSH + the remote add-in on the MPC; stock units without SSH/add-in
  access cannot use it.
- LED/pad state is known only for messages the MPC sends while the collector/app
  runs; pads start dark until reported. Unknown button LEDs stay unlit. The MPC
  only lights pads used by the current sequence/program; very short pad flashes
  are mirrored as they arrive.
- OBS sound requires HAKAI's **MPC LINK AUDIO** sender on the MPC and network access
  for Link Audio multicast; without it the OBS page is silent.
- First-run discovery scans the PC's local /24 networks; if the MPC is routed through
  another subnet/VPN, type its address manually (or pass `--host`).
- ASIO output supports installed 64-bit Windows ASIO drivers and their preferred
  buffer size; only the first two output channels are played and the driver's
  control panel is not exposed. Verified on a **Focusrite Scarlett 2i2** with the
  `Focusrite USB ASIO` driver: the helper opened at 44.1 kHz and 48 kHz with the
  driver's preferred buffer (128 or 256 frames), and the app played the MPC Remote
  Screen stream (44.1 kHz stereo) through it with no errors. Other interfaces are
  untested; if hardware is disconnected the Audio card shows the driver's error.
  WaveOut device selection was tested on the build PC's default device.
- **ASIO crackle fix (Remote Screen audio):** Remote Screen audio arrives in ~10 ms
  network blocks with jitter and an initial burst. `asio_out.exe` now waits for a 40 ms
  prefill before starting ASIO and uses a 300 ms ring-buffer limit; live tests on the
  Focusrite 2i2 reported `underruns=0 overruns=0`. The app includes the prefill in its
  reported ASIO latency.
- The live screen stream is the main CPU cost on the MPC: on a test MPC One+ the
  add-in's capture/PNG stream used about 0.73-0.76 of one MPC core at full
  1280x800 / 8 fps and about 0.62-0.65 core at 640x400 / 30 fps (the collector
  daemon idles near 0%). On the PC the app used about 0.5-0.6 of one core while
  showing Fast 30 fps.
