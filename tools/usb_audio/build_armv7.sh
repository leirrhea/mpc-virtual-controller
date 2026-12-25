#!/bin/sh
# Cross-compile libmpc_usb32.so for MPC OS (armv7 hard-float, glibc 2.31 symbols).
# Requires zig (zig cc -target arm-linux-gnueabihf.2.31) on PATH, or ZIG=/path/to/zig.
# On this repo's Windows VM: ZIG="C:/tools/zig/zig-x86_64-windows-0.17.1/zig.exe" ./build_armv7.sh
# Upstream's Docker/gcc build is tools/build_armhf.sh in jacob-sabella/mpc-addin-usb-audio.
set -eu
cd "$(dirname "$0")"
ZIG=${ZIG:-zig}
OUT=build
mkdir -p "$OUT"
"$ZIG" cc -target arm-linux-gnueabihf.2.31 -std=c11 -D_GNU_SOURCE -O2 -fPIC \
  -shared -fvisibility=hidden -Wall -Wextra -Werror \
  -Wl,--as-needed -Wl,-z,relro,-z,now -Wl,--no-undefined \
  src/addin.c src/fwd.c src/alsa_api.c src/log.c src/config.c \
  src/chmap.c src/fmt.c src/drift.c src/gadget.c src/engtap.c \
  -ldl -lpthread -lm -o "$OUT/libmpc_usb32.so"
ls -l "$OUT/libmpc_usb32.so"
echo "built $OUT/libmpc_usb32.so (deploy with install_usb_audio.ps1)"
