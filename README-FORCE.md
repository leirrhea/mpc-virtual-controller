# Force Virtual Controller: how to use it

The Akai Force version of MPC Virtual Controller: the Force's whole top panel on your
Windows PC, with the Force's own screen live in the middle. Everything you click goes to
the Force as if you had pressed it on the hardware, and the Force's lights, pad colours
and knob displays come back to the panel.

**Status: fully tested on a real Akai Force** (MPC OS 3.9.1 with MockbaMod), December 2026, version 0.1.4
(`Force Virtual Controller.exe`):
every button, pad, Q-Link, the data dial, the crossfader, NAVIGATE and the arrows, the lights and the
screen.

Unofficial; not affiliated with or endorsed by Akai Professional / inMusic.

## What you need

- An Akai Force on your network with SSH access as `root` using a key (no password
  prompts). Tested on MPC OS 3.9.1 with MockbaMod.
- Windows 10/11 with its built-in `ssh` / `scp` and Python 3.11+ (with Tkinter).
- The Python packages in `requirements.txt` (Pillow, zstandard, lz4). The start file
  installs zstandard and lz4 by itself if they are missing; without them the Force sends
  its screen uncompressed and the picture is slow.
- For the screen picture: Akai's Remote Screen running on the Force (port 7447) and its
  password. Without it the app falls back to the add-in's picture, which is slower.

## Start

### With the program (no windows besides the panel)

Double-click **`Force Virtual Controller.exe`**. It does everything the start file below does:
copies and starts the add-in on the Force, opens the panel, and stops the add-in again when you
close the panel. The first time, it asks for the Force address and saves it in `config.json` next
to the program.

To make the program from this folder: double-click **`build_force_exe.cmd`** (it installs
PyInstaller if missing). The program appears in `release\dist\`. It holds everything it needs,
so you can copy it anywhere.

### With the start file

1. Double-click **`START-FORCE-CONTROLLER.bat`**.
2. The first time, it asks for your **Force address** (its IP on your network). It is saved
   in `config.json` next to the app and not asked again.
3. Two windows open:
   - **"Force add-in - leave open"**: the add-in running on the Force. Leave it open while
     you use the panel; you can minimise it.
   - **the panel** (window title *MPC Virtual Controller - Force* and the version).
4. If the Force asks for the Remote Screen password, type it. Tick *Remember* to have it
   saved in `config.json` (plain text, on your PC only).

To stop: close the panel, then close the add-in window.

### What the start file does on the Force

Nothing is installed and nothing on the Force is changed:

- it copies the add-in (`addin-crossfader/mpc_remote_addin.so`), its settings and the Force
  button profile (`buttons_force.conf`) to **`/tmp/fvc`** on the Force. `/tmp` is emptied
  when the Force restarts;
- it runs that add-in beside MPC on its own port (**6721**), so it never clashes with an
  add-in already installed on the Force (which usually sits on 6720);
- the panel copies its small light reader (`usbmon_reader`) to
  `/data/mpc-addins/remote/` the first time.

The app only talks to your Force (over SSH) and to your own PC (127.0.0.1). It sends
nothing anywhere else.

## Layouts

Top bar: **Full screen** (or F11; Esc leaves it), **Expander**, **Big screen**,
**All buttons**, **Settings**, **Diagnostics**.

- **Full machine view** (the default): the Force's top panel as on the hardware.
- **Expander**: the Force screen at full size in the middle, the control blocks at its
  left and the pads at its right. The knob displays are larger here and show each name
  in a large, smooth font.

Click **Expander** again to go back. The app remembers the last layout.

## Using it

- **Buttons and pads**: click. Right-click a button to keep it held.
- **SHIFT, SELECT, EDIT, COPY, DELETE, ASSIGN A / B**: one click holds them, like keeping
  your finger on them. An orange bar at the top says what is held. The next button you
  click is pressed together with it, then the hold lets go by itself. Pads, track buttons
  and Q-Links do not let it go (so COPY + pad + pad works). **Esc** releases everything.
- **Q-Links**: drag up / down on a knob, or use the mouse wheel over it. The knob is
  touched while it turns, as on the hardware.
- **Data dial**: drag up / down, or the mouse wheel over it. **- / +** are buttons.
- **Crossfader**: drag the cap.
- **Screen**: click and drag on it to touch the Force's screen.
- **Master volume**: an analogue knob on the Force; it is drawn but can't be turned from
  the PC.

## What comes back from the Force

- Button lights (black caps, the legend lights in its own colour; dim when the Force has
  it dim).
- Pad and track button colours, at the brightness the Force shows them.
- The 8 knob displays above the Q-Links.

## If something goes wrong

- **"HTTP 404: not found"**: the panel reached an older add-in instead of this one. Start
  with `START-FORCE-CONTROLLER.bat` (not the Python file directly), and make sure you run
  the newest copy of the folder.
- **"can't listen on 127.0.0.1:6720 (Address already in use)"** in the add-in window: an old
  start file was used. Run the start file from the newest folder (it uses 6721).
- **"Could not reach the MPC addin through SSH"**: the add-in window was closed, or the
  Force restarted. Run the start file again.
- **"Force address:" asked again**: `config.json` is missing (for example after unpacking
  into a new folder). Type the address once more.
- **A red bar saying a button "is not in the MPC profile"**: start with the start file; it
  hands the Force profile to the add-in every time.
- **Something stays held**: press **Esc**.
- **Don't run the start file from inside the zip**: Windows can't run programs from a zip.
  Choose *Extract all* first.

## Files

| File | What it is |
|---|---|
| `Force Virtual Controller.exe` | the program: starts the add-in on the Force and the panel |
| `force_launcher.py`, `build_force_exe.cmd` | its source and the script that makes it |
| `START-FORCE-CONTROLLER.bat` | starts the add-in on the Force and the panel (without the program) |
| `force_panel.py`, `force_layout.py`, `force_font5x7.py` | the Force panel |
| `akai_screen.py` | reads Akai's Remote Screen picture |
| `buttons_force.conf` | every Force button, pad and Q-Link with its MIDI number |
| `force/` | the panel art for both layouts |
| `force_icon.ico`, `force_icon.png` | the Force icon |
| `addin-crossfader/` | the add-in for the Force and the patch made to it |
| `config.json` | your settings (address, layout); made on first start, never shared |

## How the controls reach the Force

Every control is the MIDI message the Force's own panel sends (Akai's `force.json` from the
mpc-sdk, checked against the panel on a real Force). On a Force running MockbaMod, presses
are delivered to every listener of the panel's *Private* port, exactly as the panel does;
NAVIGATE and the arrows need that.
