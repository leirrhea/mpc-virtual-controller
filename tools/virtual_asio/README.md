# MPC Virtual ASIO

`mpc_virtual_asio.dll` is a 64-bit ASIO driver that exposes the MPC engine's 32 output
channels (16 stereo pairs, Out 1/2 .. Out 31/32, 44.1 kHz) as 32 ASIO **input** channels,
so a DAW (REAPER, Live, ...) can record all MPC pairs while the MPC is in standalone mode.
Two silent output channels are provided for hosts that require outputs.

## How it works

```
MPC app: MpcTapAudio -> TapSharedPublisher -> Local\MPCVC-Tap (shared memory ring)
mpc_virtual_asio.dll: maps Local\MPCVC-Tap -> ASIO buffers at bufferSwitch()
```

* Shared memory layout (32-byte header + int16 ring, interleaved, channel 0 = Out 1 L):
  `magic 'MVS1' (u32)`, `writePos` (u32 frames, volatile), `ringFrames` (88200),
  `channels` (32), `rate` (44100), pad; then `int16 ring[ringFrames][32]`.
* The app publishes every 128-frame engine block as it arrives from the MPC tap
  (`MpcTapAudio.enable_asio_share()`, on by default on Windows) even if local playback
  of MPC audio is off - keep the app running and connected to the MPC while recording.
* The driver is self-clocked on the tap stream (the host's clock follows the MPC
  engine); if the tap goes silent for ~25 ms it falls back to wall-clock 44.1 kHz zero
  blocks so the host stays alive. Clock source in the ASIO control panel: "MPC engine tap".
* Threading model: in-process COM server. Instantiated via `CoCreateInstance(CLSID)`.

## Install / register

* Easiest: app Settings > Audio > **Register ASIO driver** (writes HKCU entries and asks
  for administrator rights once for the HKLM entries).
* Or right-click `register_asio.cmd` > Run as administrator.

Registry entries:

```
HKLM\SOFTWARE\ASIO\MPC Virtual ASIO   CLSID = {7A3C1B52-4E21-4C9A-9B1D-5A2F6E770142}
                                      Description = MPC Virtual ASIO (...)
HKLM\SOFTWARE\Classes\CLSID\{7A3C1B52-4E21-4C9A-9B1D-5A2F6E770142}\InprocServer32
                                      (default) = %LOCALAPPDATA%\MPC Virtual Controller\mpc_virtual_asio.dll
                                      ThreadingModel = Apartment
```
(plus the same under HKCU). DAWs that only enumerate `HKLM\SOFTWARE\ASIO` (REAPER) need the
machine-wide entry; `CoCreateInstance` also resolves the per-user CLSID registration.

## Build

`build_asio.cmd` (w64devkit g++) builds `mpc_virtual_asio.dll` and `asio_tap_probe.exe`.

## Test without an MPC

```
python tools/virtual_asio/feed_test_tone.py 20        (in one shell: synthetic 32-ch tones)
asio_tap_probe.exe {7A3C1B52-4E21-4C9A-9B1D-5A2F6E770142} out.wav 3 32 128
```
The probe opens the driver through COM like a DAW, records all inputs to a 32-channel
WAV and prints per-channel peak/RMS (channel c should show a tone at 200+100*c Hz).

With the app running and connected to the MPC, `MpcTapAudio` feeds the same shared
memory from the real engine tap, so the probe records the MPC's real Out 1..32.

## Notes / limits

* Fixed 44.1 kHz (the MPC engine rate); the host must run at 44.1 kHz.
* Buffer sizes 32..2048, preferred 128; latency reported = 2 blocks.
* Sample type offered: ASIOSTFloat32LSB (19).
* 32-bit DAWs need a separate x86 build (not included).
* Latency = MPC engine -> tap (SSH/nc) + 2 blocks of ring cushion; fine for recording,
  not meant for low-latency monitoring.
