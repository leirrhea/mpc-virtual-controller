# asio_out

A small separate helper that plays raw stereo 16-bit little-endian PCM from stdin
on the first two output channels of an installed ASIO driver. MPC Virtual
Controller spawns it when an `ASIO: ...` output is selected.

**Licence:** GNU General Public License, version 3 or later (`COPYING.md`),
because the ASIO host interface definitions follow the public Steinberg ASIO SDK
API (GPL-3.0-or-later). It is a separate program: the app talks to it only
through stdin/stderr pipes. ASIO is a trademark of Steinberg Media Technologies
GmbH; no ASIO driver is included.

## Files

- `asio_out.c`: helper source (minimal IASIO COM vtable bindings, ring buffer,
  int16 -> driver sample-type conversion, mixer/interface setup).
- `bin/asio_out.exe`: prebuilt Windows x64 helper bundled in the app.
- `COPYING.md`: GPL-3.0 text.

## Protocol

```
asio_out.exe <CLSID> <sample-rate>
```

- stdin: interleaved stereo int16 little-endian PCM (closing stdin stops it).
- stderr: `READY rate=<hz> buffer=<frames> channels=<n> type0=<t> type1=<t> prefill=<frames>` on
  success, `ERROR <message>` on failure, and `DONE played=... underruns=... overruns=...`
  at exit.
- Output: the first two ASIO output channels. Other output channels are left
  untouched; input channels are not opened.
- Buffer: the driver's preferred buffer size is tried first (then 256/512/min
  fallbacks). A stereo ring buffer with a 300 ms limit feeds the ASIO callback; the
  helper waits for a 40 ms prefill (or EOF) before calling `ASIOStart`, so a jittery
  network source (MPC Remote Screen audio arrives in ~10 ms blocks with an initial
  burst) does not starve it. Excess frames are dropped to keep latency bounded, and
  underruns are zero-filled.
- stdin is read with `_read`, not stdio `fread`: `fread(8192)` on a pipe waits until
  the whole 8192 bytes (2048 frames = 46 ms) have arrived before returning, which
  buffered that much audio in the CRT and starved the ring while the app writes its
  128-frame records as they arrive (`_read` returns whatever is available).

## Build

From the repo root with w64devkit (gcc x86_64) on PATH:

```sh
gcc -O2 -Wall -Wextra -static -o third_party/asio/bin/asio_out.exe third_party/asio/asio_out.c -lole32 -luser32 -luuid
```
