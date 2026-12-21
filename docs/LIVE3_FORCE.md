# MPC Live III and Force panels

The app can show three panels: the MPC One (unchanged, the default), the **MPC Live III** and the
**Akai Force**.

```
python mpc_virtual_controller.py --model live3 --host <mpc-address>
python mpc_virtual_controller.py --model force --host <force-address>
```

On first connect the app checks whether the MPC Remote add-in knows the model's buttons and offers
to upload `devices/<model>/buttons.conf` (over SSH, replacing `/data/mpc-addins/remote/buttons.conf`).
It asks again after switching models, because the add-in then has the other model's profile.
Diagnostics > Upload profile does the same by hand.

### `--direct` (optional)

`--direct` talks to the add-in at `<host>:6720` with **plain HTTP over the network** instead of
through the SSH tunnel. It only works when the add-in is set to `bind=0.0.0.0`, and the add-in has
no login: anyone on that network can then see and drive the MPC. Use it on a trusted network only;
without `--direct` the app keeps the add-in on the MPC's loopback and tunnels it over SSH as before.
Uploading a profile still uses SSH either way.

`--direct` applies to that launch only and is never saved in `config.json`. While connected directly,
the link dot follows real reachability: a failed request turns it red, and a background `/info` probe
every couple of seconds turns it green again when the add-in answers (an HTTP error from an older
add-in without `/info` still counts as answering).

Both panels have a single layout: the toolbar `Expand` button (MPC One's wide layout)
is hidden for Live III and Force, and a saved `layout: wide` is ignored for them.
They also work with `--screen akai` (see `docs/REMOTE_SCREEN.md`); lights, displays
and the crossfader still come from the add-in routes above.

## How the panels are made

Upstream draws the MPC One from coordinates measured by hand on Akai's top-panel diagram. The new
models are generated:

| | MPC Live III | Force |
| --- | --- | --- |
| Layout | `devices/live3/layout.json`, from `tools/extract_live3_layout.py <user guide PDF>`: the guide's panel drawing is vector art; the tool redraws only the panel path (no callouts), renders it at 600 dpi and labels the enclosed regions, so every cap, pad, knob, LED and the screen get measured positions | `devices/force/layout.json`, from `tools/force_layout.py`: measured on the guide's raster panel picture; the pad, launch, display and knob grids are origin + pitch |
| Button profile | `devices/live3/buttons.conf` | `devices/force/buttons.conf` |
| Light map | `devices/live3/leds.json` | `devices/force/leds.json` |

Profiles and light maps come from `tools/gen_profiles.py <mpc-sdk checkout>`, using the
controller-mode MIDI maps in Akai's MPC SDK (github.com/inmusic-software/mpc-sdk, MIT).
`tests/test_devices.py` checks them against notes captured by hand on both devices. The user guides
are not part of this repository; only the measured numbers are.

The look follows the hardware: black caps with their printing (name top left, Shift function in
red, step numbers above and step functions below the step row), screen enlarged to fill the bezel,
the Live III's speaker left out. Skins work as before; `cream` is the Live III retro colourway.

## Lights, displays and hardware presses

The Live III's kernel has no usbmon, so the MPC One's LED reader cannot work there. For both new
models the app polls the add-in instead:

| Route | Used for |
| --- | --- |
| `/leds` | pad colours (Live III: four LEDs per pad, Force: the whole pad), Live III step colours, Force track select/assign colours, lit button names, Live III Q-Link bank dots and touch-strip lights |
| `/oleds` | the Force's 8 Q-Link displays |
| `/input` | physical presses and turns: the click trail's hardware layer (Settings > Click trail), knobs and the data wheel spin |
| `/set` | dragging the Force crossfader (CC 32) and the Live III touch strip (CC 33/34, 14-bit) |

These routes are in **jacob-sabella/mpc-addin-remote#12**. With an add-in without them the panel
still works (screen, touch, buttons, pads, knobs) but stays unlit; the status bar says so, and the
crossfader and strip report it when touched.

The MPC One keeps its usbmon LED reader, hardware listener and Q-Link bank detection; none of the
above runs for `--model one`.

## Tools

- `tools/render_panel.py <model> <out.png> [skin] [width] [demo]`: the app's panel artwork, offline,
  no Tk needed (`demo` paints made-up lights).
- `tools/preview_layout.py <layout.json> <out.png>`: a labelled wireframe of a layout.
- `tools/press.py <host> <out-dir> NAME...`: press buttons through the app's connection code and save a
  screenshot after each.

## Tested

- Offline: the device tests in `tests/test_devices.py` (layouts, profiles against hand captures, hit
  testing, overlaps, `/leds` and `/input` polling and light mapping, the profile check, the pad image
  cache).
- On an MPC Live III and a Force: screen, touch, buttons, pads, Q-Links; pad, step and button lights;
  the Force's Q-Link displays and crossfader; the Live III touch strip and Q-Link dots. On the Live III
  the app's Q-Link knobs light the same Q-Link on the MPC screen as the hardware ones.
- Hardware results on current `main` (`1fbef80`), reported by sd88me:
  - **MPC Live III:** Remote Screen 1280x800 with input offered; lossless 44.1 kHz stereo audio via
    `DesktopAudioPlayer` (waveOut), no errors; real ffmpeg recording H.264 1280x800 + AAC stereo
    44.1 kHz, 6 s; wrong password refused (`auth_failed` set, no retry); `_poll_device_state` against
    the real add-in: 16 pads lit, 44 button LEDs; app `--model live3 --direct --screen akai` ran 25 s
    connected with no errors.
  - **Akai Force (stock MPC OS 3.10.1):** same Remote Screen 1280x800, lossless 44.1 kHz stereo audio
    and 6 s real ffmpeg recording results; `_poll_device_state`: 22 pads lit, 34 button LEDs, 4 track
    colours, all 8 Q-Link displays with content.
  - Both used `mpc-addin-remote` with the routes from `jacob-sabella/mpc-addin-remote#12` (still open).
  - Not exercised by hand on these two devices: the toolbar Record button and the click trail.

## Force MIDI map notes

Compiled by sunskiefer's Force MIDI map (channels, notes and CCs), from Akai's map and
the Virtual Controller. `devices/force/buttons.conf` and `devices/force/leds.json`
match it; the only omitted entry was the data wheel touch sensor (Note 111 on channel
1, Akai calls it Keypad Enter), now added as `WHEEL-TOUCH` and sent when the virtual
data dial is clicked without turning.

Free numbers ? used numbers press, turn or light Force controls when they reach the
Force panel's own MIDI port (e.g. MockbaMod's Private port), so keep instrument MIDI
there on the free ones:

- channels **2?9** and **11?16**
- channel 1 notes: 6?8, 10, 12?34, 39?40, 50?51, 64?66, 68?72, 74?80, 104?110,
  119?121, 125?127
- channel 1 CCs: 6?8, 10, 12?15, 24?31, 33?34, 39?48, 50?51, 64?66, 68?72, 74?80,
  83?90, 96?99, 101?111, 119?121, 125?127
- channel 10 notes: 0?53 and 118?127 (54?117 are the 64 pads)

Other notes from the map:

- Pad rows are reversed from Akai's printed map on the real Force: the top row is
  notes 54?61 (verified by hardware capture and matching the profile here).
- Pads also send polyphonic pressure on channel 10, notes 54?117; the virtual pads
  send velocity only.
- Button LED values: 0 off, 1 dim, 3 full, 2/4 second colour. Every Force button LED
  has a dim state, and the MPC shows "off" as dim (1).
- Q-Link OLED displays 0?7 are shown; the MPC can also send display 16 on the Force
  (not shown here).
- Model ID in SysEx is 0x40. Force 2 (R1, no Force panel on USB) takes lights, pad
  colours and displays from a `/panel` helper; not supported here.

## Open

- Which of a Live III pad's four LED ids is which corner is a best guess (`pad_zone_image`).
- `device_led_level` draws Force second-colour LED values 2/4 as dim (second colour not
  modelled); the Live III dim / bright mapping is still read from observation.
- State files (`pad_colors.json` etc.) are shared between models.
