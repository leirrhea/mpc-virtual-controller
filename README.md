# MPC Virtual Controller

A Windows desktop remote for Akai MPC One / MPC One+ (and other MPC OS 3.x units
using a compatible button profile): it embeds the MPC's live touchscreen, lets you
click the hardware buttons and drag the Q-Link knobs / data dial, and mirrors pads
and LEDs, while the MPC keeps running standalone.

Unofficial companion tool; not affiliated with or endorsed by Akai Professional /
inMusic.

Current release: **1.0.0** ([v1.0.0](https://github.com/leirrhea/mpc-virtual-controller/releases/tag/v1.0.0), first public stable version).

## Screenshots

Real app screenshots from v1.0.0 (MPC One+ live screen embedded in the app):

![MPC Virtual Controller - wide Expander layout](screenshots/controller-wide.png)

![MPC Virtual Controller - square hardware panel layout](screenshots/controller-square.png)

![MPC Virtual Controller - blue Gen2 skin](screenshots/controller-wide-blue.png)

## Teaser

[![MPC Virtual Controller teaser - silent animated preview; click for the 30 s MP4 with sound](media/teaser.gif)](media/teaser.mp4)

[Watch the teaser with sound (MP4, 30 s)](media/teaser.mp4) | [Poster](screenshots/teaser-poster.png) | [Sources & licences](media/SOURCES.md)

## Features

- Live 1280x800 MPC screen stream embedded in the window, click/drag = touch.
  `Big screen` opens a native 1280x800 live window; `Full screen`/F11 toggles
  fullscreen (Esc exits).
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
- Pads: live pad RGB colours from the MPC pad-colour SysEx, normalised to full
  brightness regardless of the MPC's LED brightness setting.
- Q-Link bank LEDs follow hardware Q-LINK presses (usbmon) and the plugin page's
  orange Q-Link highlight.
- Settings (host address, skin), Diagnostics (health report, button capture,
  profile upload), full button list and Q-Link modes windows.
- Standalone Windows exe (bundles Python/Tkinter/Pillow); no console window.

## Akai Force

The same app drives an Akai Force. It picks the Force panel by itself when the add-in
reports the Force's buttons (Settings > Hardware model overrides this; `--model force`
on the command line too).

**Fully tested on a real Akai Force** (MPC OS 3.9.1 with MockbaMod). How to use it: see
[README-FORCE.md](README-FORCE.md).

- Force panel layout: touchscreen, 8 x 8 pads, 8 Q-Link knobs with their 8 knob
  displays, KNOBS, the LAUNCH .. CLIP STOP column, 8 scene LAUNCH buttons, MASTER,
  STOP ALL, track select and track assign rows, MENU / transport / mode buttons,
  NAVIGATE, SHIFT, cursor, data dial with - / +, ASSIGN A / B and the crossfader.
  The 5 panel skins and the **Expander** layout work here too.
- Mirrored from the Force: button LEDs (black caps, the legend lights), pad colours,
  track select / assign colours and the 8 knob displays (usbmon on the Force's own
  panel bus, found by its USB ID 09e8:0040).
- First start: the app offers to copy `buttons_force.conf` to the Force as the
  add-in's `buttons.conf` (the add-in only knows about 20 Force buttons by itself).
  Diagnostics > Upload buttons profile does the same later.
- Picture: taken from Akai's own Remote Screen (port 7447, protocol from the mpc-sdk
  screen-sharing docs) when the Force has it; only what changed is sent, so it is much
  quicker than the add-in's PNG stream. It asks for the Remote Screen password. Without
  Remote Screen (or with `"force_screen": "addin"` in config.json) it uses the add-in's
  picture. Touch always goes through the add-in.
- Crossfader: needs an mpc-addin-remote with the `/cc` route (absolute controller,
  CC 0x20). Without it the app says so and everything else works.
- Master volume is an analogue knob on the Force: it is drawn but cannot be turned
  remotely.
- Control numbers come from Akai's mpc-sdk `force.json` (model ID 0x40). The panel
  art in `force/` is rendered by `tools/gen_force_panel.py` (needs numpy and scipy;
  the app itself only needs Pillow).

## Requirements

- Windows 10/11 x64 (with built-in OpenSSH `ssh.exe` / `scp.exe` in PATH).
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
3. On first run enter the MPC address (IP or hostname); it is stored in
   `config.json` next to the exe and reused.
   Command line: `MPC Virtual Controller.exe --host <mpc-ip> [--user root]`;
   `--version` prints the version; `MPC_HOST` / `MPC_SSH_USER` env vars also work.
4. Toolbar: `Settings` (MPC address, panel skins), `Diagnostics`, `Q-Link modes`,
   `All buttons`, `Big screen`, `Expander`, `Full screen`.

State files created next to the exe (delete to reset): `config.json`,
`qlink_bank.txt`, `pad_colors.json`, `button_leds.json`, `captures/`.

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
profile map, both layout geometries, the cached state loader and config round-trip.
18 tests, all passing. The armv7 `usbmon_reader` helper was additionally tested on
the MPC One+ against live usbmon traffic.

## Credits

- **mpc-addin-remote** by jacob-sabella (MIT): the on-device add-in providing the
  HTTP control API and live screen stream this app drives. Not bundled here.
- **inmusic-software/mpc-sdk** controller-mode MIDI docs/maps: used to build
  `buttons.conf` (MPC One+ button notes and LED CC numbers; see `buttons.conf`).
- Linux **usbmon** binary API for pad-colour/LED state reading.
- Python, Tcl/Tk, Pillow (bundled in the exe) and PyInstaller (build tool).
- App code, panel design, protocol work and the usbmon helper: **Leirrhea / Diogo Leiria**.

See `THIRD_PARTY.txt` and `LICENSE` (MIT).

## Known limitations

- Tested on an MPC One+ (Gen1, 4 Q-Link knobs, MPC OS 3.11.0.12). Other MPC
  models need their own `buttons.conf` profile (from the MPC SDK control map).
- Requires root SSH + the remote add-in on the MPC; stock units without SSH/add-in
  access cannot use it.
- LED/pad state is known only for messages the MPC sends while the collector/app
  runs; pads start dark until reported. Unknown button LEDs stay unlit.
- The screen stream costs about 2.5% of one MPC CPU core while the window is open
  (the collector daemon idles near 0%).
