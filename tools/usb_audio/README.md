# MPC USB audio add-in (32-channel variant)

An `LD_PRELOAD` add-in for MPC OS standalone devices that makes the MPC act as a
class-compliant USB Audio Class 2.0 interface on its USB device port, next to its USB MIDI
port. Windows/macOS/Linux use their built-in USB audio driver; no kernel driver is needed.

This variant is a fork of [jacob-sabella/mpc-addin-usb-audio](https://github.com/jacob-sabella/mpc-addin-usb-audio)
(MIT, see `LICENSE`) with these changes:

- **32 capture channels in two UAC2 functions:** `MPC USB Audio` carries engine
  Out 1/2..15/16 (16 ch) and `MPC USB Audio 2` carries Out 17/18..31/32 (16 ch). The
  engine tap copies the 32 float engine output channels directly (no codec tap).
- **6-channel playback -> MPC inputs 3/4, 5/6, 7/8:** the primary playback endpoint has 6
  channels (`L34,R34,L56,R56,L78,R78`). A `MpcJuceFilter::processBlock` hook writes them
  into engine input channels 2..7 before the original callback runs; codec capture
  injection is off (`input_mode=off`) so inputs 1/2 stay the hardware inputs.
- USB serial `usb32p3` (forces Windows to re-enumerate changed endpoint formats).

The matching standalone Windows ASIO driver (`tools/usb_asio`, "MPC USB ASIO") opens both
capture endpoints and the 6-channel playback endpoint directly, so a DAW or MixPlexus can use
the MPC without the MPC Virtual Controller app or any SSH stream.

## Install on the MPC

Requirements: MPC OS 3.10.1+ (tested on MPC One+ OS 3.11), SSH access (root), the MPC app
launched by `acvs.service`. Not for Force, MPC Live II or MPC X (device port behind an
internal hub; see the upstream README).

From Windows PowerShell, next to these files:

```powershell
.\install_usb_audio.ps1 -MpcHost <mpc-ip>            # stage files + persistent systemd drop-in
.\install_usb_audio.ps1 -MpcHost <mpc-ip> -Restart   # also restart the MPC app to activate
```

The installer copies `libmpc_usb32.so`, `usbaudio.conf`, `launch.sh` and the remote helper
scripts to `/data/mpc-addins/usb32/`/`/tmp` (files staged as `.new`, old ones kept as
`.prev`), writes the systemd drop-in `91-mpc-usb-audio.conf` (in `/etc` when writable, else
in the writable upper layer under MPC OS 3.10.1+'s stacked read-only `/etc` overlay, i.e.
`/data/system/etc/overlay/systemd/system/acvs.service.d/`, with `drop_caches` so systemd sees
it; `/run` only as a last-resort non-persistent fallback), removes the volatile `/run`
prototype drop-ins, and runs `systemctl daemon-reload`. The existing `mpc-addins-reload.service`
boot unit reloads systemd after `/etc` is mounted so the drop-in is picked up after reboot.
The drop-in starts the MPC via `launch.sh`, which strips the stock `libmpc_usb_audio.so` from
`LD_PRELOAD` and prepends `libmpc_usb32.so`.

After the restart Windows sees the device as `USB32P3` with render `MPC USB Audio` (6 ch)
and capture `MPC USB Audio` + `MPC USB Audio 2` (16 ch each, float 44.1 kHz). If the USB
device does not come back in Windows, reattach the MPC USB device.

`.\uninstall_usb_audio.ps1 -MpcHost <mpc-ip> [-Restart]` removes the drop-in again (the
stock `libmpc_usb_audio.so` from the existing `90-mpc-addins.conf` is used on restart).

Log: `/data/mpc-addins/usb32/usbaudio.log`.

## Build

`src/` contains the add-in (`engtap.c/engtap.h` are the 32-ch engine tap + input hook).
Build for armv7 with zig (glibc <= 2.31 symbols):

```sh
ZIG=/path/to/zig ./build_armv7.sh      # -> build/libmpc_usb32.so
```

On this repo's Windows VM, zig is at `C:\tools\zig\zig-x86_64-windows-0.17.1\zig.exe`;
PowerShell:

```powershell
$env:ZIG = "C:\tools\zig\zig-x86_64-windows-0.17.1\zig.exe"
& "C:\tools\w64devkit\w64devkit\bin\bash.exe" tools/usb_audio/build_armv7.sh
```

## Configuration (`usbaudio.conf`)

See the comments in `usbaudio.conf`: `to_host` (Out 1/2..15/16), `to_host2`
(Out 17/18..31/32), `host_channels=6`, `serial=usb32p3`, `engine_tap=1`, `uac2_second=1`,
`own_gadget=mpcusbaudio`, `target_frames=512`, `max_ppm=3000`, `input_mode=off`.
