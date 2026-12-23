# Virtual Q-Link side panel (MPC OS 3.11+)

The optional **Q-Link panel** is drawn as a dark side column beside the MPC panel, on the black
background to the right of the app's panel (it does not cover the virtual touch screen). The MPC's
own Q-Link panel can stay closed (freeing the hardware screen), while the controller still shows what
the Q-Links control and their current values. The app narrows the panel area slightly while the
column is shown so both fit side by side.

The current-bank view mirrors the MPC's own Q-Link panel: four circular value gauges with a red arc,
the target name under each ring and the value string below it (the red arc follows `GetPosition()`
0?127). The all-16 view lists the four banks with the same target/value text and small gauges.

Choose it in **Settings > Q-Link panel**:

- **Off** (default)
- **Current bank (4 Q-Links)** — the four slots of the active Q-Link bank
- **All 16 Q-Links (grouped by bank)** — all 16 slots in four bank groups

`qlink_panel` in `config.json` stores the choice as `off`, `bank` or `all`.

## How it gets the data

MPC OS 3.11's Lua controller-script API exposes Q-Link state without the panel being open:
`mpc.controlSurface.qlinks[i].TargetName.value`, `.ValueString.value` and `.GetPosition()` (16 slots
on an MPC One+). The helper is the read-only script `mvcQlinks.lua` at the repository root:

- It adds no MIDI mappings and consumes no MIDI; it only reads the Q-Link slots and prints
  `MVC_QLINK {json}` lines to the MPC's stdout/journal when the values change (and once a second as
  a heartbeat).
- Settings > Q-Link panel > **Install Q-Link helper on MPC** uploads `mvcQlinks.lua` and a generated
  `mvcQlinks.ini` into `/storage/MPC Documents/Devices/` over the existing root SSH connection.
  The `.ini` binds the script to the MPC's built-in MIDI port name found in
  `/proc/asound/seq/clients` (on an MPC One+ this is `MPC One + MPC Studio Live MIDI Port`).
- The app starts `ssh <mpc> journalctl -u acvs -n 0 -f -o cat` in the background and parses those
  lines. The helper prints only plain Q-Link values, never project data or files.

Requirements and one-time setup:

1. MPC OS 3.11 or later with **Preferences > Enhancements > Enable Enhancements** and
   **Unverified Controller Scripts** switched on (this is also needed for third-party Lua controller
   scripts in general).
2. Click **Install Q-Link helper on MPC** in Settings > Q-Link panel.
3. MPC scans controller scripts on start-up or when **Unverified Controller Scripts** is toggled off
   and on again: do either once after installing. Later changes to the panel setting take effect in
   the app immediately.

Without the helper (or before it has loaded), the selected panel shows a "Waiting for Q-Link
helper..." message. If the helper stops or the SSH journal stream drops, the app retries it.

## Notes / limits

- Verified on an MPC One+ (MPC OS 3.11.0.12): the script loaded with the internal port name above
  and returned all 16 Q-Link target names, value strings and positions without opening the Q-Link
  panel. Other MPC models need a port name that exists in `/proc/asound/seq/clients`; if detection
  fails, the generated `.ini` can be edited by hand.
- The current-bank view follows the app's Q-Link bank tracking (hardware Q-LINK button, bank LEDs /
  plugin-page highlight on MPC One). If the bank is not known, bank 1 is shown.
- **Force crossfader (not on MPC One):** the Force crossfader is absolute CC 32 on channel 1
  (0 = A, 127 = B). The Force panel can drag it (sent through the add-in `/set` route, with a `/cc`
  fallback for older builds), and hardware fader moves from `/input` now update the virtual cap too.
  The Q-Link side panel itself only shows Q-Link slots; the crossfader is a separate control.
- `mpc.filesystem.Write` is not exposed by the MPC 3.11 standalone build tested, so the helper uses
  the journal (`print`) rather than a file export.
- This does not show a screenshot of the MPC's own Q-Link panel; it draws a virtual panel from the
  live Q-Link state. The real panel's pixels are not rendered when it is closed.
- To remove the helper, delete `mvcQlinks.ini` and `mvcQlinks.lua` from the MPC's
  `MPC Documents/Devices` folder and reload scripts (or restart the MPC).
