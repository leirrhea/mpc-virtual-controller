# MPC Live III and Force models

The app can show three panels: the MPC One (unchanged), the **MPC Live III** and the **Akai Force**.

```
python mpc_virtual_controller.py --model live3 --direct --host <mpc-address>
python mpc_virtual_controller.py --model force --direct --host <force-address>
```

`--direct` talks to mpc-addin-remote at `<host>:6720` over the network instead of through an SSH
tunnel (for an addin set to `bind=0.0.0.0`). Without it the app opens the tunnel as before.
Upload the model's button profile once from **Diagnostics** (it sends `devices/<model>/buttons.conf`).

## How the panels are made

Upstream draws the MPC One from coordinates measured by hand on Akai's top-panel diagram. The new
models are generated instead:

| | MPC Live III | Force |
| --- | --- | --- |
| Layout | `devices/live3/layout.json`, from `tools/extract_live3_layout.py <user guide PDF>`: the guide's panel drawing is vector art; the tool redraws only the panel path (no callouts), renders it at 600 dpi and labels the enclosed regions, so every cap, pad, knob, LED and the screen get measured positions | `devices/force/layout.json`, from `tools/force_layout.py`: measured on the guide's raster panel picture; the pad, launch, display and knob grids are origin + pitch |
| Button profile | `devices/live3/buttons.conf` | `devices/force/buttons.conf` |
| Light map | `devices/live3/leds.json` | `devices/force/leds.json` |

Profiles and light maps come from `tools/gen_profiles.py <mpc-sdk checkout>`, using the controller-mode
MIDI maps in Akai's MPC SDK (github.com/inmusic-software/mpc-sdk, MIT). `tests/test_devices.py`
checks them against notes captured by hand on both devices. The user guides themselves are not part
of this repository; only the measured numbers are.

The look follows the hardware: black caps with their printing (name top left, Shift function in
red, step numbers above and step functions below the step row), screen enlarged to fill the
bezel, the Live III's speaker left out. Skins work as before; `cream` is the Live III retro
colourway.

## Lights

The Live III's kernel has no usbmon, so the upstream LED reader cannot work there. Instead the app
reads what the addin's `/leds` route reports (mpc-addin-remote with the surface-lights change):

- pads: Live III four LEDs per pad (corners), Force the whole pad;
- the Live III's step-button colours, the Force's track select and track assign colours;
- lit buttons: the cap's printed name lights up (dim / bright);
- Live III: the Q-Link bank dots (CC 90-93) and the touch strip's 25 lights (CC 57-81); the touch strip
  is draggable (press note, then the 14-bit position on CC 33/34 with `/set`; bottom = 0);
- Force: the 8 Q-Link displays from `/oleds`; the crossfader is draggable (`/set`, CC 32).

Without that addin route the panel works but stays unlit.

## Screen sharing, audio and recording

`--screen akai` takes the picture, touch and audio from the MPC's own screen sharing instead of the
addin's capture (MPC OS 3.10.1 or later: Preferences > Enhancements > Remote Screen; Share Audio for
sound). The app asks for the Remote Screen password once and keeps it in `config.json`. Buttons,
pads, knobs and lights still go through the addin. `rscreen.py` implements the protocol as documented
in Akai's MPC SDK (features/protocols/screen-sharing).

- **Audio** (toolbar, screen-sharing mode): plays the MPC's main output through `sounddevice`.
- **Record** (toolbar): an MP4 in `Videos/MPC Virtual Controller/` of the whole controller as shown:
  panel, live screen, lights, Q-Link displays and physical presses (`/input`), with the MPC's audio
  in screen-sharing mode. Frames are built in software (`App.compose_frame`), so the window can be
  any size or hidden. Needs ffmpeg on the PATH.
- **Physical presses**: buttons and pads held on the hardware are outlined, touched Q-Links ringed,
  knobs and the wheel spin (the addin's `/input`).
- **Screen press marks** (Settings): a mark where you touch the screen, also in recordings.
- **Connection info** (toolbar, screen-sharing mode): frames per second, data rate, picture quality,
  round trip and the audio codec. Audio arrives lossless when the MPC offers it (else PCM); frames
  use Zstd when `zstandard` (or Python 3.14) is there, else LZ4.
- **Audio output** (Settings): which output plays the MPC's audio.

## Tools

- `tools/render_panel.py <model> <out.png> [skin] [width] [demo]`: the app's panel artwork, offline,
  no Tk needed (`demo` paints made-up lights).
- `tools/preview_layout.py <layout.json> <out.png>`: a labelled wireframe of a layout.
- `tools/rscreen_shot.py <host> <out.png> [seconds] [--audio out.wav]`: screen sharing from the command line
  (password in `MPC_RSCREEN_PASSWORD`).
- `tools/press.py <host> <out-dir> NAME...`: press buttons through the app's connection code and save a
  screenshot after each.

## Tested

- Offline: 29 tests (18 upstream + 6 for the new models + 5 for screen sharing: fake server, lossless audio round trip, Zstd, LZ4).
- On an MPC Live III and a Force: screen, touch, buttons and pads; pad, step and button lights; the
  Force's Q-Link displays; screen sharing (picture, touch) on both and its audio on the Live III, played
  through a chosen output. On the Live III the app's Q-Link knobs light the same Q-Link on the MPC
  screen as the hardware ones, and dragging the touch strip works the right way up. The Force
  crossfader follows the app.
- The Windows exe (`build_exe.cmd`) builds with the new `devices/` folder bundled.

## Open

- Not yet tried by hand: a recording with sound, the press marks on hardware presses.

- Which of a Live III pad's four LED ids is which corner is a best guess (`pad_zone_image`).
- The Force crossfader's start position in the app is the middle, not the real fader's position.
- How MPC's button LED values map to dim / bright (`device_led_level`) is read from observation.
- State files (`pad_colors.json` etc.) are shared between models.
