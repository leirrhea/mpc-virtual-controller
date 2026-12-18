#!/bin/sh
# Builds bin/linkaudio-rx-armv7: the same receiver as a static armv7 Linux binary,
# for MPC Virtual Controller's SSH fallback when LAN multicast is unavailable.
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
LINK_COMMIT=4f5be9939bd6d016758f021aa91f44440171ef2d
SRC=${LINK_SRC:-$HERE/.link-sdk}
ZIG=${ZIG:-zig}
if [ ! -d "$SRC/include/ableton" ]; then
    git clone -q https://github.com/Ableton/link.git "$SRC"
fi
git -C "$SRC" fetch -q origin "$LINK_COMMIT" 2>/dev/null || true
git -C "$SRC" checkout -q "$LINK_COMMIT"
git -C "$SRC" submodule update -q --init modules/asio-standalone
ASIO_VER=$(sed -n 's/^#define ASIO_VERSION \([0-9]*\).*/\1/p' "$SRC/modules/asio-standalone/include/asio/version.hpp")
ASIO_NS="link_asio_$((ASIO_VER / 100000))_$((ASIO_VER / 100 % 1000))_$((ASIO_VER % 100))"
mkdir -p "$HERE/bin"
"$ZIG" c++ -target arm-linux-musleabihf -std=c++17 -O2 -DNDEBUG \
    -I"$SRC/include" -I"$SRC/modules/asio-standalone/include" \
    -DASIO_STANDALONE=1 -DASIO_NO_TYPEID=1 -DASIO_VERSION_NAMESPACE="$ASIO_NS" \
    -DLINK_PLATFORM_UNIX=1 -DLINK_PLATFORM_LINUX=1 \
    "$HERE/main.cpp" -o "$HERE/bin/linkaudio-rx-armv7" -static -s -lpthread
ls -l "$HERE/bin/linkaudio-rx-armv7"
