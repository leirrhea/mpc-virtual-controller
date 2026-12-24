# Virtual Q-Link side panel and Project A/B crossfader (MPC OS 3.11+)

Two optional MPC OS 3.11 features live in **Settings > Q-Link panel**, both driven by the
small controller script `mvcQlinks.lua` at the repository root. They share the dark side
column on the black background beside the MPC panel (it does not cover the virtual touch
screen; the app narrows the panel area slightly while the column is shown).

- **Q-Link panel** (`qlink_panel`: Off / Current bank / All 16): the MPC's own Q-Link panel
  can stay closed while the controller shows what the Q-Links control and their values. The
  current-bank view mirrors the MPC Q-Link UI: four circular value gauges with a red arc, the
  target name under each ring and the value string below it (the red arc follows
  `GetPosition()` 0-127). The all-16 view fits all 16 Q-Links in the column as two columns
  of eight compact knobs (banks 1-2 on the left, banks 3-4 on the right), each ring with its
  target name and value beside it.
  The side-panel knobs are also **interactive**: drag any Q-Link ring/row up or down to twist
  that Q-Link (up increases, down decreases), in both Current bank and All 16 views. All 16
  slots can be turned independently without changing the MPC's selected Q-Link bank. The app
  sends CC 40..55 on channel 16 through the add-in's MCP `send_midi` to `mvcQlinks.lua`
  (64 + delta twists by delta), and CC 56..71 bracket the drag with `Touch()` start/end
  gestures. Each twist prints `MVC_QLINK_ONE` with the slot's real target/value/position; the
  ring moves immediately during a drag (a per-Q-Link scale learned from those positions) and
  reconciles with the helper state (Twist's position scale depends on the target). Reinstall the helper
  (Settings > Q-Link panel > Install Q-Link helper on MPC) and reload scripts after updating
  so the helper registers the new CCs.
- **Project A/B crossfader in the side column** (optional, `xfader_panel` in `config.json`,
  default off): a draggable card in the side column styled after the MPC's Project
  Crossfader screen (Crossfader 1):
  "CROSSFADER 1: SIDE A/B" header, A and B boxes (the side the handle leans to is filled
  light, like the MPC screen), a black track line, a tall white handle and the 0-127 value.
  When the Q-Link panel is also shown it sits at the bottom of the column; with the Q-Link
  panel off it fills the column. Dragging maps the position linearly to 0-127 (0 = all A,
  127 = all B); a double-click on the crossfader resets it to the middle (64).
  Independently of that optional card, when the MPC itself is on the **Q-Link Edit >
  Crossfader** page, dragging the A/B widget on the virtual touchscreen in the app always
  moves it: the app recognises that screen from the frame (bright A or B box at the fixed
  widget position and the black track) and intercepts the drag instead of sending touches.
  A double-click on the A/B widget resets it to the middle (64) too.
  Both need the helper installed and loaded.

## How it works

MPC OS 3.11's Lua controller-script API exposes:

- Q-Link state without the panel being open: `mpc.controlSurface.qlinks[i].TargetName.value`,
  `.ValueString.value` and `.GetPosition()` (16 slots on an MPC One+).
- The Project Crossfader: `mpc.force.crossfader.Move(position)`. Despite its namespace this
  object exists on the MPC One+ and moves the Project Crossfader (Crossfader 1, A/B) directly.
  The position is **normalised 0.0-1.0** (Lua API convention), not 0-127; 0.0 is all A, 1.0 is
  all B.

The helper `mvcQlinks.lua`:

- Is uploaded by **Install Q-Link helper on MPC** together with a generated `mvcQlinks.ini`
  into `/storage/MPC Documents/Devices/` (over the existing root SSH connection). The `.ini`
  binds it to the add-in's MIDI ports: `input=MPC Remote Out`, `output=MPC Remote In`.
- Every 250 ms reads the 16 Q-Link slots and prints `MVC_QLINK {json}` lines to the MPC
  journal when values change (and once a second as a heartbeat). The app follows the journal
  over SSH (`journalctl -u acvs -n 0 -f -o cat`) and draws the Q-Link panel.
- Maps MIDI **CC 20 on channel 16** (`AddCCToScript(15, 20)`; Lua channels are zero-based) and
  in `HandleMIDICC` calls `mpc.force.crossfader.Move(value / 127.0)`, printing `MVC_XFADER
  <value>` when it changes. The app sends that CC through the add-in's MCP `send_midi` tool
  (same SSH tunnel, no extra command per move); the add-in plays it into MPC on
  `MPC Remote Out`.
- Maps **CC 40..55** (twist) and **CC 56..71** (touch) on channel 16 to Q-Links 0..15 for the
  side-panel knobs: in `HandleMIDICC`, CC 40..55 with value `64 + delta` (delta -63..+63)
  calls `mpc.controlSurface.qlinks[index].Twist(delta)`, printing `MVC_QLINK_TWIST <index>
  <delta>` and `MVC_QLINK_ONE {...}` with the slot's fresh target/value/position (or
  `MVC_QLINK_TWIST_ERROR ...`); CC 56..71 calls `qlinks[index].Touch()` (gesture start/end,
  printed as `MVC_QLINK_TOUCH <index>`). On load it prints `MVC_QLINK_TWIST_READY base=40
  touch=56 count=16`. This works even when the MPC's physical bank is on a different group.

Requirements and one-time setup:

1. MPC OS 3.11 or later with **Preferences > Enhancements > Enable Enhancements** and
   **Unverified Controller Scripts** switched on (this is also needed for third-party Lua
   controller scripts in general).
2. Click **Install Q-Link helper on MPC** in Settings > Q-Link panel.
3. MPC scans controller scripts on start-up or when **Unverified Controller Scripts** is
   toggled off and on again: do either once after installing. Later changes to the panel
   settings take effect in the app immediately. The installer checks that the add-in's
   `MPC Remote Out` / `MPC Remote In` ports exist and warns if Enable Enhancements or
   Unverified Controller Scripts is still off.

Without the helper (or before it has loaded), the Q-Link panel shows a "Waiting for Q-Link
helper..." message. If the helper stops or the SSH journal stream drops, the app retries it.

## Notes / limits

- Verified on an MPC One+ (MPC OS 3.11.0.12): the helper loaded with `MPC Remote Out` /
  `MPC Remote In`, exported all 16 Q-Link targets/values/positions without opening the Q-Link
  panel, and CC 20 values 0/32/64/96/127 moved the Project Crossfader linearly (A end / 25 % /
  centre / 75 % / B end). The app's side-card drag, the on-screen A/B widget drag and the MCP
  `send_midi` bridge were verified live too. The side-panel Q-Link twist uses the same bridge:
  CC 40..55 reach `qlinks[index].Touch()` + `.Twist(delta)` (reinstall/reload the helper first).
- The A/B card and the on-screen drag send values while dragging; the last value is saved in
  `config.json` (`xfader_value`). Whenever the MPC shows the Q-Link Edit > Crossfader page,
  the app reads the handle position from the screen frames and re-syncs with changes made
  elsewhere (the Lua API itself has no getter). Dragging the screen widget sends no touch
  events to the MPC.
- Targets and values in the 2-column all-16 view wrap onto a second line when needed instead
  of being cut off.
- The current-bank Q-Link view follows the app's Q-Link bank tracking (hardware Q-LINK button,
  bank LEDs / plugin-page highlight on MPC One). If the bank is not known, bank 1 is shown.
- **Force hardware crossfader (different control):** the Force crossfader is absolute CC 32 on
  channel 1 (0 = A, 127 = B). The Force panel can drag it (sent through the add-in `/set`
  route, with a `/cc` fallback for older builds), and hardware fader moves from `/input` update
  the virtual cap too. MPC One / One+ has no physical crossfader or touch strip; the optional
  Project A/B crossfader above drives the MPC's own Project Crossfader instead.
- `mpc.filesystem.Read` and `Write` are not exposed by the MPC 3.11 standalone build tested, so
  the helper uses the journal (`print`) and the add-in MIDI port rather than files.
- This does not show a screenshot of the MPC's own Q-Link panel; it draws a virtual panel from
  the live Q-Link state. The real panel's pixels are not rendered when it is closed.
- For other MIDI controllers without the app, the same Project Crossfader control is
  available as a standalone generator/controller script (MPC OS 3.11):
  https://github.com/leirrhea/mpc-crossfader (same `mpc.force.crossfader.Move(value / 127.0)`
  call, verified on an MPC One+).
- To remove the helper, delete `mvcQlinks.ini` and `mvcQlinks.lua` from the MPC's
  `MPC Documents/Devices` folder and reload scripts (or restart the MPC).
