# MPC Virtual Controller — User Manual

MPC Virtual Controller is a Windows desktop remote for Akai MPC One / MPC One+ (and
MPC Live III / Force) running MPC OS 3.x. It embeds the MPC's live touchscreen, lets you
click the hardware buttons and drag the Q-Link knobs / data dial, mirrors pads and LEDs,
and can carry MPC audio to your PC (and desktop audio into the MPC) over USB or Wi-Fi.

Unofficial companion tool; not affiliated with or endorsed by Akai Professional / inMusic.
Current release: **1.2.0**.

---

## 1. Requirements

- Windows 10/11 x64 with the built-in OpenSSH client (`ssh.exe`, `scp.exe` in PATH).
- An MPC running MPC OS 3.x with SSH access (user `root`; passwordless key auth recommended)
  and the free **mpc-addin-remote** add-in installed and running on `127.0.0.1:6720`
  (<https://github.com/jacob-sabella/mpc-addin-remote>).
- Optional ASIO playback/recording: a 64-bit ASIO driver installed on the PC (e.g. an audio
  interface driver). No driver is bundled; Windows waveOut works without one.
- Optional MPC audio over USB: the MPC's **MPC USB Audio** device must be connected and
  visible in Windows (see §9).

The MPC keeps running standalone; no MPC desktop software or controller mode is required.

---

## 2. Starting the app

1. Run `MPC Virtual Controller.exe` (double-click; no console window).
2. On first start a dialog scans the local network for MPCs. Pick one from the list or type
   the MPC address (IP or hostname). The address is saved to `config.json` next to the exe
   and reused on later starts.
3. The app connects over SSH, loads the add-in if needed, uploads a small helper
   (`usbmon_reader`, used for hardware LED/pad mirroring and button capture) and starts the
   live screen stream.

Command line (optional):

```
MPC Virtual Controller.exe --host <mpc-ip> [--user root] [--obs]
                           [--screen addin|akai] [--model one|live3|force]
                           [--direct] [--version]
```

- `--host` / env `MPC_HOST`: MPC address.
- `--user` / env `MPC_SSH_USER`: SSH user (default `root`).
- `--screen akai`: use MPC Remote Screen (official screen sharing) instead of the add-in stream.
- `--model` / env `MPC_MODEL`: panel layout (`one` default, `live3`, `force`).
- `--direct`: connect to the add-in directly over plain HTTP for this launch (trusted networks
  only; never saved).
- `--obs`: open the OBS output dialog/server at launch.

Files written next to the exe (delete to reset): `config.json`, `qlink_bank.txt`,
`pad_colors.json`, `button_leds.json`, `macros.json`, `favorites.json`, `captures/`.

---

## 3. Main window tour

- **Toolbar (top):** `OBS`, `Full screen` (also F11, Esc exits), `Expand: Off/On` (wide
  layout, MPC One only), `Big screen` (live 1280x800 screen, hidden while Fast screen is
  on), `All buttons`, `Macros`, `Favorites`, `Mixer`, `Q-Link modes`, `Settings`,
  `Diagnostics`, `Record`. Clicking a toolbar button opens that panel **inside the app
  window**, below the toolbar; the toolbar stays visible, one panel is open at a time, and
  the panel header has a `← Back` button (Esc also goes back) to return to the main
  screen.
- **Window frame:** the app window has no OS title bar. Its top row is the in-app title
  bar (app name, link dot, `_` minimise, `□` maximise/restore, `✕` close); drag it to move
  the window, double-click it to maximise/restore, and drag the window edges/corners to
  resize. The button is also on the Windows taskbar. `Full screen`/F11 fills the screen.
- **Dialogs:** confirmations, errors, the macro step editor, the colour picker and the
  file/folder pickers (Browse, Record what is sent, folder choices) are drawn inside the
  app, not as native Windows dialogs; the first-run connect dialog and password prompt use
  the same frameless style.
- **Panel (centre):** the MPC hardware layout. Click a button to press it; click-and-hold
  (or right-click to latch) where a hold is needed. Drag Q-Link knobs up/down and the data
  dial left/right/up/down; a click without drag is a press. Pads show live RGB colours from
  the MPC, and pad/button LEDs mirror the hardware.
- **Live screen:** the MPC touchscreen. Click/drag on it to touch/drag on the MPC. Right-click
  the remote screen to open the Big screen panel; right-click inside it (or `← Back` / Esc)
  returns to the main screen. `Full screen`/F11 toggles fullscreen.
- **Side column:** `FAVORITES` (quick-action tiles, empty on first run) and `Q-LINK` (current
  bank or all 16 Q-Links, when enabled in Settings), plus the optional Project A/B crossfader.
- **Status bar (bottom):** connection state on the left (e.g. `Connected to 192.168.1.72 ·
  addin 1.4.0`); on the right the audio info label (sample rate · ASIO buffer · screen fps,
  e.g. `44100 Hz · buffer 128 · screen 12 fps`) and the audio badge (e.g.
  `audio: playing (USB → UMC ASIO Driver)`).

Tap **Shift** to arm Shift + button; with **clickable Shift buttons** enabled, each panel
button has a small red Shift-function button underneath and clicking it sends Shift + that
button in one click. Right-click a Shift button to add/remove it as a Favorite.

---

## 4. Settings

Open **Settings** from the toolbar. The dialog scrolls; changes are saved to `config.json`.
Most options apply immediately; the **Save** button applies the MPC address, the manual
audio delay and the screen fps cap. **Close** dismisses without applying those three.

### 4.1 Connection

- **MPC address (IP or hostname)** — applied on the next start; the current connection stays
  open.

### 4.2 Audio — playback on this PC

- **Play MPC audio on this PC** — master on/off for playing MPC audio through the selected
  output device (`audio`). Off is the "none" choice: the badge shows `audio: off` and no
  MPC audio is played locally.
- **MPC audio source** — where the app takes MPC audio from (`audio_source`):
  - **Auto (direct tap if available)** — uses the direct engine tap when it answers, else
    Link Audio.
  - **MPC outputs (direct tap, SSH)** — all 32 engine output channels (Out 1/2..31/32) over
    SSH (`mvc_audiotap.so`). Pick the pair with **MPC output pair (direct engine tap)**
    (`tap_pair`): **Mixer (all outputs)** mixes the 16 stereo pairs with the faders, balance,
    mute/solo and master in the **Mixer** window; choosing one `Out n/n+1` pair plays it raw.
  - **Link Audio (MPC Main, LAN)** — the MPC's Link Audio multicast stream on the LAN (the app
    bundles `linkaudio-rx`; requires **MPC LINK AUDIO** on the MPC).
  - **USB audio (MPC USB Audio capture)** — MPC audio read from the MPC USB Audio capture
    device over USB; no Wi-Fi audio involved (`audio_source: "usb"`). With the standard
    gadget this is MPC Out 1/2; with the 32-channel USB audio add-in (two capture
    endpoints, `MPC USB Audio` + `MPC USB Audio 2`, 16 channels each) the app merges both
    into 32 channels (Out 1/2..31/32) for the MPC Virtual ASIO ring and the Mixer meters,
    while desktop playback still plays Out 1/2.
  - **Remote Screen audio (screen sharing)** — only shown when Remote Screen is in use; audio
    arrives on the Remote Screen connection (TCP port 7447, needs Share Audio on the MPC).
- **Publish USB capture to MPC Virtual ASIO (MPC outputs over USB)** (`usb_capture_publish`)
  — feeds the MPC Virtual ASIO driver's ring from the USB capture (Out 1/2 with the standard
  gadget, all 32 engine output channels with the 32-channel USB audio add-in). Picking it
  replaces the SSH/LAN engine tap (it is the same setting as **MPC Virtual ASIO feed → USB
  audio capture** in the card below); unticking switches the feed to Off.
- **Output device** — plays the selected source on this PC (`audio_device`): `Windows default
  output`, any `waveOut: ...` device, or an installed ASIO driver `ASIO: ...`. A missing
  waveOut device falls back to the Windows default; ASIO errors are shown under the dropdown.
  The app plays through the bundled `asio_out.exe` helper when an ASIO driver is selected.
- **Audio delay to match video (ms)** — delays desktop playback and recordings so they line up
  with the video (`audio_delay_ms`, 0–2000 ms; 0 = off). **Auto** measures the live screen
  stream and audio output and fills in the difference immediately; a typed value applies when
  you press **Save**. Trails follow the delayed sound when "Align trails with audio output"
  is on.
- The status line under Output device shows the current audio state (source, rate, output).

### 4.3 MPC Virtual ASIO driver

- Shows whether **MPC Virtual ASIO** is registered and lets you **Register ASIO driver**
  (asks for administrator rights once). The driver exposes 32 inputs = Out 1/2..31/32 at
  44.1 kHz for a DAW while the app is running.
- **MPC Virtual ASIO feed** — chooses where the shared ring (`Local\MPCVC-Tap`) gets its
  audio, exclusively, applied immediately:
  - **Off** — nothing is published (`asio_share: false`, `usb_capture_publish: false`).
  - **SSH/LAN engine tap (all 32 channels)** — the MPC-side engine tap over SSH/Wi-Fi
    (`asio_share: true`, `usb_capture_publish: false`); all 16 stereo output pairs.
  - **USB audio capture (MPC outputs over USB)** — the MPC USB Audio capture device over USB
    (`asio_share: false`, `usb_capture_publish: true`); MPC Out 1/2 with a standard gadget,
    all 16 stereo pairs (32 channels) with the 32-channel USB audio add-in, no Wi-Fi audio.
  The Audio card's **Publish USB capture to MPC Virtual ASIO (MPC outputs over USB)** checkbox
  is the same `usb_capture_publish` setting and stays in sync with this selector. If both old keys
  are found true at startup, USB publishing wins so the two publishers never share the ring.

**Standalone use (no app/stream):** `tools/usb_asio/mpc_usb_asio.dll` (**MPC USB ASIO**)
opens the MPC USB audio add-in's endpoints directly: 32 ASIO inputs (Out 1/2..31/32) and 6
ASIO outputs into MPC inputs 3/4, 5/6, 7/8 at 44.1 kHz. Pair it with the 32-channel add-in
package in `tools/usb_audio/` (`install_usb_audio.ps1 -MpcHost <mpc-ip> -Restart`; register
with `tools/usb_asio/register_usb_asio.cmd` as administrator). Any 64-bit ASIO DAW or
Any 64-bit ASIO DAW can then use the MPC without this app, SSH or the virtual-ASIO stream.

### 4.4 MPC inputs (computer → MPC)

Sends audio from the PC into the MPC's inputs. Three independent sources:

- **Input 3/4 — Windows input device** (`input_device_on`): pick a recording device from the
  dropdown (`input_device_index`, `input_device_name`).
- **Input 5/6 — Desktop audio (system loopback)** (`input_desktop_on`): captures the Windows
  default playback device. If the Output device above is ASIO, the MPC audio the app plays
  through ASIO is mixed in as well (WASAPI loopback cannot hear ASIO output directly).
- **Send MPC inputs over USB (MPC USB Audio → MPC inputs 3/4, 5/6, 7/8)**
  (`input_usb_device`): sends the three sources above through the MPC USB Audio playback
  endpoint instead of the Wi-Fi/SSH stream; the Windows default output stays the normal
  speakers. With the 32-channel USB audio add-in the playback endpoint carries 6 channels
  (Windows input device → 3/4, desktop loopback → 5/6, WAV file → 7/8) into
  the MPC engine's inputs 3/4, 5/6, 7/8; inputs 1/2 stay the hardware inputs. With a
  standard 2-channel gadget only Desktop audio is sent (to inputs 1/2). Takes effect
  immediately. Requires the MPC USB Audio device in Windows.
- **Input 7/8 — WAV file (looping)** (`input_file_on`, `input_file`): **Browse…** picks a
  16-bit WAV file to loop into the MPC.
- **Levels** show the current send levels per source.
- **Record what is sent** writes the three source streams to a WAV file you choose (click
  again to stop).

With Wi-Fi/SSH mode and USB mode (32-channel add-in) the MPC sees the sources as inputs
3/4, 5/6, 7/8 (set the MPC audio track's AUDIO IN accordingly); inputs 1/2 stay the
hardware capture. With a standard 2-channel gadget in USB mode only Desktop audio is sent
and lands on inputs 1/2.

### 4.5 Live screen

- **Use MPC Remote Screen (official screen sharing)** (`screen_source`): picture, touch and
  audio from the MPC's own Remote Screen enhancement (MPC OS 3.10.1+; enable Preferences >
  Enhancements > Enable Enhancements, Remote Screen and, for sound, Share Audio). The MPC
  shows a password; connection is direct TCP 7447. Takes effect after restarting the app.
- **Fast screen (640x400, lower latency)** (`screen_fast`): half-resolution 640×400 frames
  instead of full 1280×800; requests 30 fps unless a cap is set. Takes effect immediately.
  (Applies to the add-in stream only; Remote Screen always sends its own rate.)
- **Screen fps cap** (`screen_fps`): caps the frame rate requested from the add-in's
  `/stream`; **0** = mode default (30 fps fast, 8 fps full), **1–60**. Lower values cut MPC
  CPU load while the MPC UI animates (12 works well). Applied when you press **Save**; only
  a changed value restarts the stream. The actual rate is shown in the status bar footer.

### 4.6 Q-Link panel

- **Off / Current bank (4 Q-Links) / All 16 Q-Links (2 columns of 8)** (`qlink_panel`): shows
  Q-Link names and values in the side column even when the MPC's own Q-Link panel is closed.
  The knobs can be dragged to turn the Q-Link in the MPC (CC 40..55 via the helper script).
- **Show Project A/B crossfader in side column** (`xfader_panel`): adds the draggable A/B
  crossfader card (CC 20 on channel 16; double-click resets to the middle, 64).
- **Install Q-Link helper on MPC**: installs `mvcQlinks.lua` / `mvcQlinks.ini` into the MPC's
  Devices folder. Requires Preferences > Enhancements > Unverified Controller Scripts (toggle
  off/on or restart the MPC once after installing).

### 4.7 Panel buttons & Favorites

- **Show clickable Shift buttons under each panel button** (`shift_buttons`): one-click
  Shift + button buttons under the panel.
- **Show Favorites in the side column** (`favorites_panel`): enables the Favorites card;
  **Edit Favorites…** opens the editor (presets, add/remove/reorder actions, "add the
  recommended set"). New users start with none. Click a tile to run it, right-click to
  remove it.

### 4.8 Panel skin

Choose the panel look (`skin`): MPC Red (One+), MPC One Gen2 Blue, MPC Gold, MPC Black (One),
MPC Renaissance, Colorblind-friendly (High Contrast), Cream Retro (Live III). Skins apply
immediately and are saved to `config.json`.

### 4.9 Click trail

For demos/OBS: **Enable trail** (`trail`) draws click marks in the app and the OBS view.
Layers (each with a **Colour…** swatch button):

- **Computer touch trail (MPC touchscreen)** (`trail_screen`, cyan by default)
- **Human touch trail (buttons, pads, knobs, dial)** (`trail_controls`, amber)
- **MPC direct touch trail (real hardware controls)** (`trail_hardware`, green; read from the
  control surface's USB stream, with the add-in button listener as fallback)

**Align trails with audio output** (`trail_sync`, on by default) delays each mark by the
current audio buffering so it lands with the sound. `Colorblind palette` / `Default colours`
set all three at once. Colours save to `config.json`.

---

## 5. In-app panels (toolbar windows)

Every toolbar window opens as a panel inside the main window, covering the content area
below the toolbar. The toolbar stays visible, one panel is open at a time (clicking another
toolbar button switches panels and runs the old panel's cleanup), and the header shows a
`← Back` button plus the panel title; Esc also goes back.


- **All buttons** — searchable list of every button in the hardware profile. Left-click
  sends a press; right-click holds/latches until released.
- **Macros** — record, edit and play sequences of app actions (buttons, pads, holds, Q-Link
  turns, data dial, screen touches) with pauses. **Record** captures actions; **Stop
  recording** saves to `macros.json`; macros can be renamed/copied/deleted, steps edited
  (delay, button name, hold/steps/delta/coordinates) or extended with **Add wait**; **Play**
  runs once or loops until **Stop**.
- **Favorites** — manage presets and quick-action tiles (see §4.7).
- **Mixer** — 16 channel strips for the MPC engine output pairs (Out 1/2 .. Out 31/32) sent
  by the direct tap, plus a master strip: fader 0–200% (double-click = 100%), Mute (**M**),
  Solo (**S**), balance slider (`L…`/`R…`, double-click = centre), **Reset mixer**, and a
  **signal bar** per strip: a vertical peak meter on a −60..0 dBFS scale (green, amber above
  −6 dBFS, red at clip) with a 1.2 s peak-hold line. Channel bars show the raw pair level
  before the fader (so they move even when a channel is muted or its fader is down); the
  master bar shows the mixed stereo output; a status line above the strips names the live
  mix peak and loudest pair (or says no signal / no data when the direct tap is not running).
  With **USB audio** as the active MPC audio source the status line names the USB channel
  count, mix peak and loudest pair (`USB audio live (32 ch): mix -12.0 dBFS · loudest
  Out 1/2 -0.5 dBFS`); all 16 strips show their raw pair levels when the 32-channel USB
  gadget is present, and with the standard 2/4-channel MPC USB Audio only the Out 1/2 strip
  and master strip show signal (`USB audio live (2 ch): ...`). The mixer applies live to the
  stereo playback of both the direct tap (when MPC audio source plays the direct tap and MPC
  output pair = Mixer (all outputs)) and **USB audio** (the 16 USB output pairs are mixed with the
  same faders/balance/M/S/master before desktop playback/OBS/recording; other pairs need the
  32-channel USB gadget and the default Out 1/2 at 100% is unchanged). Saved as `mixer` in
  `config.json`. Default: Out 1/2 at 100%, everything else at 0. Soloed channels play alone
  (mute overrides solo on that channel); the stereo mix clips at full scale. The MPC Virtual
  ASIO ring still receives the raw 32 channels; Link Audio / Remote Screen are stereo links
  with no per-pair meters.
- **Q-Link modes** - one-click buttons for the panel's Q-Link mode buttons (Screen, Program,
  Project, Pad Scene, Pad Param) and Q-LINK bank; the 4 LEDs above the panel's Q-LINK button
  show the current bank.
- **Big screen** — the live 1280x800 screen fitted to the panel (right-click the remote screen
  to open; right-click inside it or `← Back` closes it). Hidden while Fast screen is enabled.
- **Record** — opens the in-app Record panel: recording status with elapsed time, output
  folder (**Change…** opens the in-app folder picker; saved as `record_dir`), **Start
  recording** / **Stop & save**, and the saved path. Records an MP4 of the app window with
  the current audio (requires `ffmpeg` on PATH); the audio delay setting is applied so
  sound stays in sync. Closing the panel does not stop a recording in progress.
- **OBS** — starts a local browser-source page (`http://localhost:6721/obs` full controller
  view; `?view=screen` clean 1280×800 MPC screen only). The page's **Sound** section can carry
  MPC audio to the browser; tick "Control audio via OBS" on the Browser source for that. If
  port 6721 is busy the next free port is shown.
- **Diagnostics** — health report (connection, add-in, stream cap warning, audio), button
  capture and profile upload helpers.

---

## 6. Choosing how audio travels (summary)

| Goal | Setting |
|---|---|
| MPC audio to PC over USB (no Wi-Fi audio) | Settings → Audio → **MPC audio source** = *USB audio (MPC USB Audio capture)*. Playback to ASIO/waveOut device via **Output device**. Keep `"usb_capture_publish": true` in config.json if a DAW uses MPC Virtual ASIO. |
| MPC audio to PC over SSH/Wi-Fi | **MPC audio source** = *MPC outputs (direct tap, SSH)* (choose pair) or *Auto*. |
| MPC audio to PC over Link Audio (LAN) | **MPC audio source** = *Link Audio (MPC Main, LAN)*; enable MPC LINK AUDIO on the MPC. |
| MPC audio from Remote Screen | **MPC audio source** = *Remote Screen audio (screen sharing)*; enable Remote Screen + Share Audio on the MPC, Settings → Live screen → *Use MPC Remote Screen*. |
| No MPC audio on the PC | Untick **Play MPC audio on this PC** (none). |
| Desktop audio into the MPC over USB | Settings → MPC inputs → tick **Input 5/6 — Desktop audio** and **Send MPC inputs over USB (MPC USB Audio → MPC inputs 3/4, 5/6, 7/8)**. |
| Desktop audio into the MPC over Wi-Fi/SSH | Untick the USB option; tick **Input 5/6 — Desktop audio**; the MPC sees it on inputs 5/6 (select Input 5/6 as AUDIO IN). |
| Cap the screen stream rate | Settings → Live screen → **Screen fps cap** = 12, press **Save**. |
| Feed MPC Virtual ASIO (DAW) | Settings → MPC Virtual ASIO driver → **MPC Virtual ASIO feed**: *SSH/LAN engine tap (all 32 channels)* or *USB audio capture (MPC Out 1/2)*, or **Off**. |
| Mix the 16 MPC output pairs | Toolbar → **Mixer** (faders, balance, mute/solo, master). Works in **USB audio** mode (32-channel USB gadget) and in direct-tap mode with MPC audio source = *MPC outputs (direct tap, SSH)* and MPC output pair = **Mixer (all outputs)**. |

The status bar footer always shows the active rate/buffer/fps and the audio badge shows the
live state, e.g. `audio: playing (USB → UMC ASIO Driver)`, `audio: playing`, `audio: off`,
`audio: no Link Audio peers`, `audio: USB capture unavailable`.

---

## 7. Recommended USB audio chain (lowest glitches)

Example configuration (`config.json` next to the exe):

```json
{
 "audio": true,
 "audio_source": "usb",
 "audio_device": "asio:UMC ASIO Driver",
 "audio_delay_ms": 149,
 "input_desktop_on": true,
 "input_usb_device": "MPC USB Audio",
 "usb_capture_publish": true,
 "screen_fast": true,
 "screen_fps": 12
}
```

Signal flow:

1. Windows default playback (e.g. Edge/desktop audio) → app's WASAPI loopback.
2. App `MpcInputSender` → WASAPI render **MPC USB Audio** 6-channel playback endpoint
   (32-channel add-in) → MPC inputs 3/4, 5/6, 7/8 (Windows input device / desktop loopback /
   WAV file); with a standard 2-channel gadget only desktop loopback → MPC inputs 1/2.
   Set the MPC audio track's monitor/input accordingly; the transport can stay stopped.
3. MPC engine outputs → **MPC USB Audio** capture endpoint (standard gadget: channels 1/2 =
   MPC Out 1/2; 32-channel USB audio add-in: `MPC USB Audio` = Out 1/2..15/16 plus
   `MPC USB Audio 2` = Out 17/18..31/32).
4. App `UsbCaptureBridge` (merging both endpoints into 32 channels) → desktop player →
   **Output device** (`asio:...` via `asio_out.exe` or a waveOut device) and, with
   `usb_capture_publish`, to `Local\MPCVC-Tap` for the MPC Virtual ASIO driver.

Notes:

- `audio_delay_ms` compensates the video/audio latency (149 ms in the example; set 0 if you
  only care about audio latency, or use **Auto**).
- `screen_fps: 12` cuts MPC CPU load (screen PNG capture/encode is the heaviest MPC task).
- If Windows does not show **MPC USB Audio** after an MPC reboot, reconnect/re-add the USB
  device; the app retries opening the endpoints automatically and reopens them when the
  capture stream stalls (MPC restart, USB re-enumeration). A watchdog also recovers a wedged
  Windows USB capture stream: after 3 s without capture blocks it reopens the capture
  streams, and if frames still do not flow after 4 s it rebinds the MPC's USB audio gadget
  over SSH (same effect as unplugging/replugging the device). Windows may take up to a
  minute to re-enumerate the device; the status bar shows the recovery step
  (`audio: reopening USB capture`, `audio: resetting MPC USB audio`, `audio: waiting for
  the MPC USB device`). After 2 resets it backs off for 3 minutes and suggests reattaching
  the MPC USB device. Missing endpoints (MPC reboot, USB unplugged) are not reset. With the
  32-channel add-in,
  Windows must enumerate both `MPC USB Audio` and `MPC USB Audio 2`; the add-in uses a
  distinct USB serial (`usb32p3`) so Windows does not reuse stale endpoint formats; the
  primary playback endpoint is 6-channel for the USB MPC inputs (inputs 3/4, 5/6, 7/8).
- On an MPC with the USB audio add-in, the gadget can use larger USB buffers if needed
  (`usbaudio.conf` on the MPC); the app needs no change for that.

---

## 8. Configuration file reference (`config.json`)

| Key | Meaning |
|---|---|
| `host` | MPC address (IP/hostname) |
| `model` | `one` (default), `live3`, `force` |
| `layout` | `square` (default) or `wide` (Expander) |
| `skin` | panel skin key (`red`, `blue`, `gold`, `black`, `renaissance`, `colorblind`, `cream`) |
| `audio` | play MPC audio on this PC (true/false) |
| `audio_source` | `auto`, `tap` (SSH direct tap), `link` (Link Audio LAN), `rscreen`, `usb` |
| `audio_device` | `""` = Windows default, `"asio:<driver>"`, or a waveOut device name |
| `audio_delay_ms` | A/V delay in ms (0–2000) |
| `tap_pair` | direct tap output pair: `all` = Mixer (all outputs), or a pair id `0`..`15` (Out 1/2..31/32 raw) |
| `mixer` | Mixer state: `{"master": 1.0, "channels": [{"gain", "pan", "mute", "solo"} × 16]}` (gain 0..2, pan -1..+1) |
| `record_dir` | output folder for **Record** recordings (default `Videos\MPC Virtual Controller`) |
| `asio_share` / `usb_capture_publish` | MPC Virtual ASIO feed, exclusive: `asio_share: true` = SSH/LAN engine tap (all 32 ch, default when `usb_capture_publish` is false); `usb_capture_publish: true` = USB capture (MPC Out 1/2 with the standard gadget, all 32 ch with the 32-channel USB audio add-in); both false = Off. USB wins if both are true at startup. Set in Settings → MPC Virtual ASIO feed |
| `input_desktop_on` | send desktop loopback to the MPC |
| `input_device_on` / `input_device_index` / `input_device_name` | send a Windows input device |
| `input_file_on` / `input_file` | send a looping WAV file |
| `input_usb_device` | WASAPI render device for MPC inputs over USB (e.g. `"MPC USB Audio"`; empty = Wi-Fi/SSH) |
| `input_playback_bridge` | also mix the app's own MPC playback into the desktop input (default false; can feed the MPC's output back into its inputs) |
| `screen_source` | `addin` (default) or `akai` (Remote Screen) |
| `screen_fast` | half-resolution 640×400 stream (true/false) |
| `screen_fps` | fps cap for the add-in stream: 0 = default (30 fast / 8 full), 1–60 |
| `qlink_panel` | `off`, `bank`, `all` |
| `xfader_panel` | show the Project A/B crossfader card |
| `shift_buttons` | show clickable Shift buttons |
| `favorites_panel` / `favorites_collapsed` | Favorites card |
| `trail`, `trail_screen`, `trail_controls`, `trail_hardware`, `trail_sync` | click trail switches |
| `trail_color_screen`, `trail_color_controls`, `trail_color_hardware` | trail colours |
| `rscreen_passwords` | saved Remote Screen password(s) per MPC (plain text; only if you chose to remember) |

---

## 9. Troubleshooting

- **Audio badge shows `audio: off`** — "Play MPC audio on this PC" is unticked (or `audio` is
  false). Tick it in Settings → Audio.
- **`audio: waiting for USB capture` / `audio: USB capture unavailable`** — the MPC USB Audio
  capture device is missing in Windows. Reconnect/re-add the MPC USB Audio device (after an
  MPC reboot Windows may need it re-added); the app retries every second. If the device is
  present but the capture stream stalls, the watchdog recovers it automatically: it first
  reopens the capture streams, then rebinds the MPC's USB audio gadget over SSH (status
  shows `audio: reopening USB capture` / `audio: resetting MPC USB audio`). If the device
  does not come back within ~1 minute, reattach the MPC USB audio device.
- **`audio: no Link Audio peers`** — MPC LINK AUDIO is not running or LAN multicast is blocked;
  allow `linkaudio-rx` through Windows Firewall on Private networks, or use the direct tap /
  USB audio.
- **`audio: waiting for tap`** — the MPC-side `mvc_audiotap.so` helper is not answering; the
  add-in loader normally uploads it. Try Auto or USB audio.
- **USB audio not reaching the MPC** — check the MPC's input routing/monitor (Audio track
  AUDIO IN should use inputs 3/4, 5/6 or 7/8 with the 32-channel add-in; with a standard
  2-channel gadget only desktop audio on inputs 1/2 works) and that "Send MPC inputs over
  USB" is ticked; the MPC's inputs 1/2 are otherwise the hardware capture.
- **No MPC audio in a DAW** — register **MPC Virtual ASIO** (Settings → MPC Virtual ASIO
  driver), pick "MPC Virtual ASIO" as the ASIO driver in the DAW, keep the app running, and
  enable `usb_capture_publish` (for USB: MPC Out 1/2, or all 32 channels with the
  32-channel USB audio add-in) or `asio_share` (SSH/LAN tap, all channels).
- **Screen stream warning / lower fps than requested** — the MPC add-in clamps requests to its
  `max_fps` setting (default 10; set `max_fps=30` in `mpc_remote_addin.conf` on the MPC and
  restart the MPC to unlock higher rates). `screen_fps` can only lower the requested rate.
- **Choppy audio under heavy CPU load** — close CPU-heavy programs (screen capture, video
  renders); keep the MPC and PC on USB rather than Wi-Fi, and use `screen_fps: 12`.
- **App address change does not apply** — the MPC address is applied on the next start; the
  app offers to restart.
- **Fast screen options greyed out / ignored** — Remote Screen is active; those options apply
  to the add-in screen stream only.
- **Screen stream stuck after sleep/reconnect** — the app reconnects automatically; if not,
  restart it.

---

## 10. Privacy and security

- The app connects to the MPC over SSH (default user `root`) and, in `--direct` mode, plain
  HTTP for that launch only. Use trusted networks.
- Remote Screen uses an unencrypted TCP connection to port 7447; the password is only stored
  in `config.json` if you choose to remember it.
- The app does not upload your data; Diagnostics only shows local checks unless you
  explicitly copy/upload a profile file.
- Not affiliated with Akai Professional / inMusic. Third-party components and licences are
  listed in `THIRD_PARTY.txt` and the README.
