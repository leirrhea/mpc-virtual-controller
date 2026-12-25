# MPC USB ASIO (standalone 64-bit ASIO driver)

`mpc_usb_asio.dll` is a self-contained ASIO driver for the MPC's 32-channel USB audio add-in
(`tools/usb_audio`). It opens the Windows USB Audio 2.0 endpoints directly through WASAPI; it
does **not** need the MPC Virtual Controller app, SSH, or the `Local\MPCVC-Tap` stream.

- **32 ASIO inputs (44.1 kHz, float32):** `Out 1/2 L/R` .. `Out 31/32 L/R`, from the two
  16-channel capture endpoints `MPC USB Audio` (Out 1/2..15/16) and `MPC USB Audio 2`
  (Out 17/18..31/32). A missing second endpoint just leaves inputs 17..32 silent.
- **6 ASIO outputs:** `In 3/4 L/R`, `In 5/6 L/R`, `In 7/8 L/R` go through the 6-channel
  playback endpoint `MPC USB Audio` into MPC inputs 3/4, 5/6, 7/8 (inputs 1/2 stay the
  hardware inputs). Nothing is sent when the host does not create output buffers.
- 44.1 kHz only (MPC engine rate), buffer sizes 32..2048, preferred 128, sample type
  `ASIOSTFloat32LSB`. 64-bit hosts only.
- Fixed latency/cushion: ~186 ms ring cushion (`cushionTarget 8192` frames) absorbs WASAPI
  jitter; if capture stops for 250 ms the driver feeds silence so the host stays alive.
  The driver retries missing endpoints every second (MPC reboot / USB reattach).

## Install / register

Right-click **`register_usb_asio.cmd` → Run as administrator** (it asks for elevation).
It copies `mpc_usb_asio.dll` to `%LOCALAPPDATA%\MPC USB ASIO\` and writes:

```
HKLM\SOFTWARE\ASIO\MPC USB ASIO   CLSID = {B7E4C2A1-9D63-4F1B-8A55-2C7E6F0D9A31}
HKLM\SOFTWARE\Classes\CLSID\{B7E4C2A1-...}\InprocServer32
HKCU\SOFTWARE\ASIO\MPC USB ASIO + HKCU\SOFTWARE\Classes\CLSID\...
```

`unregister_usb_asio.cmd` removes them again.

## Use

1. Install the MPC USB audio add-in (`tools/usb_audio`) and let the MPC boot with it; Windows
   shows `MPC USB Audio` (6 ch render) and two 16-ch capture endpoints.
2. In a DAW choose **MPC USB ASIO**, 44.1 kHz; inputs 1..32 are MPC Out 1/2..31/32, outputs
   1..6 are MPC In 3/4, 5/6, 7/8.
3. In **MixPlexus** add it as an ASIO device (32 inputs / 6 outputs); map inputs to logical
   channels or route returns to the MPC inputs. It can be an ASIO slave; if used as master it
   follows its own 44.1 kHz wall clock.

## Build / test

`build_usb_asio.cmd` (w64devkit g++) builds `mpc_usb_asio.dll` and `asio_usb_test.exe`.

Test against real hardware (from PowerShell, HKCU registration is enough for the probe):

```powershell
tools\usb_asio\register_usb_asio.cmd        # or register manually in HKCU for non-admin
tools\usb_asio\asio_usb_test.exe "{B7E4C2A1-9D63-4F1B-8A55-2C7E6F0D9A31}" 3 out.wav 0.15
```

`asio_usb_test.exe <clsid> <seconds> [out.wav|-] [out_amp]` records the 32 inputs and, when
`out_amp > 0`, plays 330 Hz into outputs 0/1, 550 Hz into 2/3 and 770 Hz into 4/5 (MPC inputs
3/4, 5/6, 7/8). `mpc_virtual_asio`'s `asio_tap_probe.exe <clsid> out.wav 3 32 128` also works.

## Notes / limits

- The two UAC2 functions are separate USB streams; `MPC USB Audio 2` can lag `MPC USB Audio`
  by a few milliseconds (same as the app's USB capture merge). The driver merges them in
  block order without automatic delay compensation; compensate in the DAW if exact phase
  between Out 1..16 and Out 17..32 matters.
- No 32-bit host build. No control panel. No automatic USB gadget reset (the MPC-side addin
  has no network channel here); if the Windows capture endpoint wedges, reattach the MPC USB
  device. The MPC Virtual Controller app's own USB capture watchdog handles that when the
  app is used.
- `MPC USB ASIO` and the app's `MPC Virtual ASIO` are independent and can be installed side
  by side.
